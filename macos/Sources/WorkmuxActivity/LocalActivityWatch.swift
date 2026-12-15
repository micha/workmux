import Foundation
import Dispatch
import Darwin

/// Payload-free, bounded diagnostics. Stderr is drained but never retained.
public struct LocalWatchTermination: Equatable, Sendable {
    public enum Stream: Equatable, Sendable {
        case stdout
        case stderr
    }

    public enum Reason: Equatable, Sendable {
        case launchFailed
        case decodeFailed(SnapshotError)
        case endOfFile
        case exited(status: Int32)
        case signalled(signal: Int32)
        case readFailed(stream: Stream, code: Int32)
        case cancelled
    }

    public static let maximumDiagnosticBytes = 64 * 1024

    public let reason: Reason
    /// Saturates at `maximumDiagnosticBytes`; this is not a stored stderr tail.
    public let stderrByteCount: Int
    public let stderrTruncated: Bool
}

/// Owns exactly one local watch child. No retry, freshness policy or source ID.
///
/// Launching, pipe reads and decoding use a private control queue, never the UI
/// thread. Stdout and stderr have independent nonblocking read sources. Serial
/// callbacks use a separate queue with at most one read-batch in flight; stdout
/// pauses until that batch returns, while stderr and cancellation keep running.
/// Callbacks must be nonblocking and return promptly. An already in-flight
/// callback may outlive cancellation or failure; callers own connection identity
/// and late snapshot rejection. There is no growing delivery queue.
///
/// Retain the handle for the connection and await `cancelAndReap()` on removal
/// or shutdown. Dropping it requests cancellation as a last resort, but cannot
/// await cleanup. Cancelling a task in `waitForTermination()` also stops the child.
public final class LocalActivityWatch: @unchecked Sendable {
    private let state: LocalWatchState

    private init(state: LocalWatchState) {
        self.state = state
    }

    /// Returns immediately; even a launch failure is an asynchronous termination.
    public static func start(
        command: ActivityWatchCommand,
        onSnapshot: @escaping @Sendable (ActivitySnapshot) -> Void
    ) -> LocalActivityWatch {
        let state = LocalWatchState(command: command, onSnapshot: onSnapshot)
        let watch = LocalActivityWatch(state: state)
        state.queue.async { state.launch() }
        return watch
    }

    /// Completes only after the child is reaped and both read descriptors close.
    /// Multiple waiters receive the same result. Cancellation requests cleanup;
    /// it does not abandon the child or turn failure into an empty snapshot.
    public func waitForTermination() async -> LocalWatchTermination {
        let state = self.state
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                state.queue.async { state.addWaiter(continuation) }
            }
        } onCancel: {
            state.requestCancellation()
        }
    }

    /// Idempotently stops delivery, requests SIGTERM, escalates to SIGKILL after
    /// a short grace period, and waits for actual termination and pipe cleanup.
    public func cancelAndReap() async -> LocalWatchTermination {
        state.requestCancellation()
        return await waitForTermination()
    }

    deinit {
        state.requestCancellation()
    }
}

// All mutable state below belongs to `queue`. Dispatch source handlers read at
// most one 16 KiB chunk each, so busy stderr cannot monopolize stdout or control
// requests. No payload, raw Error, argv, environment or path enters diagnostics.
private final class LocalWatchState: @unchecked Sendable {
    let queue = DispatchQueue(label: "workmux.activity.local-watch", qos: .utility)
    private let command: ActivityWatchCommand
    private let deliveryQueue = DispatchQueue(label: "workmux.activity.local-watch.delivery", qos: .utility)
    private let deliveryGate = LocalWatchDeliveryGate()
    private var onSnapshot: (@Sendable (ActivitySnapshot) -> Void)?
    private let process = Process()
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var stdoutSource: DispatchSourceRead?
    private var stderrSource: DispatchSourceRead?
    private var openReadDescriptors = 0
    private var stdoutSuspended = false
    private var deliveryPending = false
    private var stdoutEnded = false
    private var stderrEnded = false
    private var framer = SnapshotFramer()
    private var launched = false
    private var processExited = false
    private var exitReason: LocalWatchTermination.Reason?
    private var reason: LocalWatchTermination.Reason?
    private var stopRequested = false
    private var result: LocalWatchTermination?
    private var stderrByteCount = 0
    private var stderrTruncated = false
    private var waiters: [CheckedContinuation<LocalWatchTermination, Never>] = []
    private var eofTimer: DispatchWorkItem?
    private var killTimer: DispatchWorkItem?
    private var drainTimer: DispatchWorkItem?

    init(command: ActivityWatchCommand, onSnapshot: @escaping @Sendable (ActivitySnapshot) -> Void) {
        self.command = command
        self.onSnapshot = onSnapshot
    }

    func launch() {
        let stdout = Pipe()
        let stderr = Pipe()
        stdoutPipe = stdout
        stderrPipe = stderr
        process.executableURL = command.executableURL
        process.arguments = command.arguments
        process.environment = command.environment
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = stdout
        process.standardError = stderr
        process.terminationHandler = { [self] child in
            // Foundation has observed/reaped this child before invoking the
            // termination handler. Do not block the pipe/control queue waiting.
            let status = child.terminationStatus
            let signalled = child.terminationReason == .uncaughtSignal
            queue.async { [self] in didExit(status: status, signalled: signalled) }
        }
        do {
            try makeNonblocking(stdout.fileHandleForReading)
            try makeNonblocking(stderr.fileHandleForReading)
            stdoutSource = makeSource(stdout.fileHandleForReading, stream: .stdout)
            stderrSource = makeSource(stderr.fileHandleForReading, stream: .stderr)
            try process.run()
            launched = true
        } catch {
            // Foundation launch errors can include private paths. Retain none.
            reason = .launchFailed
            processExited = true
            closeReaders()
            if stdoutSource == nil { try? stdout.fileHandleForReading.close() }
            if stderrSource == nil { try? stderr.fileHandleForReading.close() }
        }
        // The child owns its duplicated write descriptors after run(). Closing
        // our copies is essential to observe EOF (also on a failed launch).
        try? stdout.fileHandleForWriting.close()
        try? stderr.fileHandleForWriting.close()
        finishIfReady()
    }

    private func makeNonblocking(_ handle: FileHandle) throws {
        let flags = fcntl(handle.fileDescriptor, F_GETFL)
        guard flags >= 0, fcntl(handle.fileDescriptor, F_SETFL, flags | O_NONBLOCK) >= 0 else {
            throw PipeSetupFailure.failed
        }
    }

    private enum PipeSetupFailure: Error { case failed }

    private func makeSource(
        _ handle: FileHandle, stream: LocalWatchTermination.Stream
    ) -> DispatchSourceRead {
        let source = DispatchSource.makeReadSource(fileDescriptor: handle.fileDescriptor, queue: queue)
        openReadDescriptors += 1
        source.setEventHandler { [self] in readOnce(handle.fileDescriptor, stream: stream) }
        source.setCancelHandler { [self] in
            try? handle.close()
            openReadDescriptors -= 1
            finishIfReady()
        }
        source.resume()
        return source
    }

    private func readOnce(_ descriptor: Int32, stream: LocalWatchTermination.Stream) {
        guard result == nil else { return }
        if stream == .stdout && stdoutEnded || stream == .stderr && stderrEnded { return }
        var buffer = [UInt8](repeating: 0, count: 16 * 1024)
        let (count, readError) = buffer.withUnsafeMutableBytes { bytes -> (Int, Int32) in
            let count = Darwin.read(descriptor, bytes.baseAddress!, bytes.count)
            return (count, errno)
        }
        if count > 0 {
            if stream == .stderr {
                let available = LocalWatchTermination.maximumDiagnosticBytes - stderrByteCount
                stderrByteCount += min(available, count)
                stderrTruncated = stderrTruncated || count > available
            } else if reason == nil {
                do {
                    let snapshots = try framer.append(Data(buffer.prefix(count)))
                    deliver(snapshots)
                } catch let error as SnapshotError {
                    fail(.decodeFailed(error))
                } catch {
                    fail(.decodeFailed(.invalidSnapshot))
                }
            }
        } else if count == 0 {
            ended(stream)
        } else if readError != EAGAIN && readError != EWOULDBLOCK && readError != EINTR {
            fail(.readFailed(stream: stream, code: readError))
        }
    }

    private func deliver(_ snapshots: [ActivitySnapshot]) {
        guard !snapshots.isEmpty, let callback = onSnapshot else { return }
        stdoutSource?.suspend()
        stdoutSuspended = true
        deliveryPending = true
        let gate = deliveryGate
        // One block per bounded read, never one queued task per snapshot. The
        // control queue remains usable even if a client violates the callback
        // contract; cleanup does not wait for this block to return.
        deliveryQueue.async { [self] in
            for snapshot in snapshots {
                guard gate.isActive else { break }
                callback(snapshot)
            }
            queue.async { [self] in
                deliveryPending = false
                resumeStdout()
                if processExited { armDrainDeadline() }
                finishIfReady()
            }
        }
    }

    private func resumeStdout() {
        if stdoutSuspended {
            stdoutSuspended = false
            stdoutSource?.resume()
        }
    }

    private func ended(_ stream: LocalWatchTermination.Stream) {
        if stream == .stderr {
            stderrEnded = true
            stderrSource?.cancel()
        } else {
            stdoutEnded = true
            resumeStdout()
            stdoutSource?.cancel()
            if reason == nil {
                do {
                    try framer.finish()
                    reason = .endOfFile
                } catch let error as SnapshotError {
                    fail(.decodeFailed(error))
                    return
                } catch {
                    fail(.decodeFailed(.invalidSnapshot))
                    return
                }
            }
            if !processExited {
                // EOF may arrive just before a natural nonzero exit. Observe it
                // briefly before stopping a child that closed stdout but hangs.
                let timer = DispatchWorkItem { [self] in
                    if !processExited { beginStop() }
                }
                eofTimer = timer
                queue.asyncAfter(deadline: .now() + .milliseconds(100), execute: timer)
            }
        }
        finishIfReady()
    }

    private func fail(_ failure: LocalWatchTermination.Reason) {
        if reason == nil || reason == .endOfFile { reason = failure }
        deliveryGate.deactivate()
        onSnapshot = nil
        closeReaders()
        beginStop()
        finishIfReady()
    }

    func requestCancellation() {
        deliveryGate.deactivate()
        queue.async { [self] in
            guard result == nil else { return }
            if reason == nil || reason == .endOfFile { reason = .cancelled }
            onSnapshot = nil
            closeReaders()
            beginStop()
            finishIfReady()
        }
    }

    private func closeReaders() {
        stdoutEnded = true
        stderrEnded = true
        resumeStdout()
        stdoutSource?.cancel()
        stderrSource?.cancel()
    }

    private func beginStop() {
        guard launched, !processExited, !stopRequested, process.isRunning else { return }
        stopRequested = true
        process.terminate()
        let timer = DispatchWorkItem { [self] in
            if !processExited && process.isRunning {
                _ = Darwin.kill(process.processIdentifier, SIGKILL)
            }
        }
        killTimer = timer
        queue.asyncAfter(deadline: .now() + .milliseconds(250), execute: timer)
    }

    private func didExit(status: Int32, signalled: Bool) {
        guard !processExited else { return }
        processExited = true
        if signalled { exitReason = .signalled(signal: status) }
        else if status != 0 { exitReason = .exited(status: status) }
        eofTimer?.cancel()
        killTimer?.cancel()
        armDrainDeadline()
        finishIfReady()
    }

    private func armDrainDeadline() {
        guard drainTimer == nil, !stdoutEnded || !stderrEnded else { return }
        // A descendant may retain a pipe after the owned child exits. Bound
        // actual pipe waiting, but do not mistake deliberate callback
        // backpressure for EOF or discard unread bytes as a clean completion.
        let timer = DispatchWorkItem { [self] in
            drainTimer = nil
            guard !deliveryPending else { return } // Rearmed when it returns.
            if !stdoutEnded { fail(.readFailed(stream: .stdout, code: ETIMEDOUT)) }
            else if !stderrEnded { fail(.readFailed(stream: .stderr, code: ETIMEDOUT)) }
        }
        drainTimer = timer
        queue.asyncAfter(deadline: .now() + .seconds(1), execute: timer)
    }

    private func finishIfReady() {
        guard result == nil, processExited, openReadDescriptors == 0 else { return }
        // Natural completion delivers accepted snapshots before its terminal
        // result. Explicit stop/failure never depends on a client callback.
        if deliveryPending && (reason == nil || reason == .endOfFile) { return }
        // Decode/read/cancel failures survive signals induced by our own stop.
        // Otherwise distinguish a naturally failed child from a clean EOF.
        var finalReason = reason ?? .endOfFile
        if reason == nil || reason == .endOfFile, let exitReason {
            switch exitReason {
            case .exited:
                finalReason = exitReason
            case .signalled where !stopRequested:
                finalReason = exitReason
            default:
                break
            }
        }
        let termination = LocalWatchTermination(
            reason: finalReason,
            stderrByteCount: stderrByteCount,
            stderrTruncated: stderrTruncated
        )
        result = termination
        deliveryGate.deactivate()
        onSnapshot = nil
        framer = SnapshotFramer()
        process.terminationHandler = nil
        stdoutSource = nil
        stderrSource = nil
        stdoutPipe = nil
        stderrPipe = nil
        eofTimer?.cancel()
        killTimer?.cancel()
        drainTimer?.cancel()
        eofTimer = nil
        killTimer = nil
        drainTimer = nil
        let pending = waiters
        waiters.removeAll()
        for waiter in pending { waiter.resume(returning: termination) }
    }

    func addWaiter(_ waiter: CheckedContinuation<LocalWatchTermination, Never>) {
        if let result { waiter.resume(returning: result) }
        else { waiters.append(waiter) }
    }
}
