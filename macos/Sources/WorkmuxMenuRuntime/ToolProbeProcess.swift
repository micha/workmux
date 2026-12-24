import Darwin
import Dispatch
import Foundation
import WorkmuxActivity

struct ToolProbeResult: Equatable, Sendable {
    let status: Int32
    let output: Data
}

/// One bounded probe child. Read fixed chunks before accumulating, discard
/// stderr, and return only after actual child exit and descriptor cleanup.
final class ToolProbeProcess: @unchecked Sendable {
    static let maximumOutputBytes = 16 * 1024

    static func run(_ command: ToolResolutionCommand, timeout: TimeInterval = 10,
                    onRelease: @escaping @Sendable () -> Void = {}) async throws -> ToolProbeResult {
        let state = ProbeState(command: command, timeout: timeout, onRelease: onRelease)
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                state.queue.async { state.launch(continuation) }
            }
        } onCancel: {
            state.cancel()
        }
    }
}

private final class ProbeState: @unchecked Sendable {
    let queue = DispatchQueue(label: "workmux.source-tool-probe", qos: .utility)
    private let command: ToolResolutionCommand
    private let timeout: TimeInterval
    private let onRelease: @Sendable () -> Void
    private let process = Process()
    private var pipes: [Pipe] = []
    private var readers: [DispatchSourceRead] = []
    private var ended = Set<Int>()
    private var openReaders = 0
    private var output = Data()
    private var launched = false
    private var exited = false
    private var stopRequested = false
    private var status: Int32 = 0
    private var failure: SourceToolResolutionError?
    private var result: Result<ToolProbeResult, SourceToolResolutionError>?
    private var continuation: CheckedContinuation<ToolProbeResult, Error>?
    private var deadline: DispatchWorkItem?
    private var killDeadline: DispatchWorkItem?
    private var drainDeadline: DispatchWorkItem?

    init(command: ToolResolutionCommand, timeout: TimeInterval, onRelease: @escaping @Sendable () -> Void) {
        self.command = command
        self.timeout = timeout
        self.onRelease = onRelease
    }

    deinit { onRelease() }

    func launch(_ continuation: CheckedContinuation<ToolProbeResult, Error>) {
        if let result { continuation.resume(with: result.mapError { $0 as Error }); return }
        self.continuation = continuation
        pipes = [Pipe(), Pipe()]
        process.executableURL = command.executableURL
        process.arguments = command.arguments
        process.environment = command.environment
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = pipes[0]
        process.standardError = pipes[1]
        process.terminationHandler = { [self] child in
            let exitStatus = child.terminationStatus
            queue.async { [self] in didExit(exitStatus) }
        }
        do {
            for (index, pipe) in pipes.enumerated() {
                let handle = pipe.fileHandleForReading
                let descriptor = handle.fileDescriptor
                let flags = fcntl(descriptor, F_GETFL)
                guard flags >= 0, fcntl(descriptor, F_SETFL, flags | O_NONBLOCK) >= 0 else {
                    throw SourceToolResolutionError.launchFailed
                }
                let source = DispatchSource.makeReadSource(fileDescriptor: descriptor, queue: queue)
                openReaders += 1
                source.setEventHandler { [self] in readOnce(index) }
                source.setCancelHandler { [self] in
                    try? handle.close()
                    openReaders -= 1
                    finishIfReady()
                }
                readers.append(source)
                source.resume()
            }
            try process.run()
            launched = true
            let timer = DispatchWorkItem { [weak self] in self?.fail(.timedOut) }
            deadline = timer
            queue.asyncAfter(deadline: .now() + timeout, execute: timer)
        } catch {
            failure = .launchFailed
            exited = true
            closeReaders()
            for pipe in pipes.dropFirst(readers.count) { try? pipe.fileHandleForReading.close() }
        }
        for pipe in pipes { try? pipe.fileHandleForWriting.close() }
        finishIfReady()
    }

    func cancel() {
        queue.async { [self] in
            guard result == nil else { return }
            if !launched && continuation == nil {
                result = .failure(.cancelled)
                return
            }
            fail(.cancelled)
        }
    }

    private func readOnce(_ index: Int) {
        guard result == nil, !ended.contains(index) else { return }
        var buffer = [UInt8](repeating: 0, count: 4096)
        let count = buffer.withUnsafeMutableBytes {
            Darwin.read(pipes[index].fileHandleForReading.fileDescriptor, $0.baseAddress!, $0.count)
        }
        if count > 0 {
            if index == 0 {
                guard count <= ToolProbeProcess.maximumOutputBytes - output.count else {
                    fail(.outputTooLarge)
                    return
                }
                output.append(contentsOf: buffer.prefix(count))
            }
        } else if count == 0 {
            ended.insert(index)
            readers[index].cancel()
        } else if errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR {
            fail(.lookupFailed)
        }
        finishIfReady()
    }

    private func didExit(_ status: Int32) {
        self.status = status
        exited = true
        killDeadline?.cancel()
        // Drain once immediately as well as through dispatch readiness. A child
        // may have exited before the read sources were first scheduled.
        for index in readers.indices { readOnce(index) }
        guard result == nil else { return }
        let timer = DispatchWorkItem { [weak self] in
            guard let self, self.openReaders > 0 else { return }
            self.fail(.lookupFailed)
        }
        drainDeadline = timer
        queue.asyncAfter(deadline: .now() + .seconds(1), execute: timer)
        finishIfReady()
    }

    private func fail(_ error: SourceToolResolutionError) {
        guard result == nil else { return }
        if failure == nil { failure = error }
        closeReaders()
        if launched, !exited, !stopRequested, process.isRunning {
            stopRequested = true
            process.terminate()
            let timer = DispatchWorkItem { [weak self] in
                guard let self else { return }
                if !self.exited, self.process.isRunning { _ = Darwin.kill(self.process.processIdentifier, SIGKILL) }
            }
            killDeadline = timer
            queue.asyncAfter(deadline: .now() + .milliseconds(250), execute: timer)
        }
        finishIfReady()
    }

    private func closeReaders() {
        for index in readers.indices where !ended.contains(index) {
            ended.insert(index)
            readers[index].cancel()
        }
    }

    private func finishIfReady() {
        guard result == nil, exited, openReaders == 0 else { return }
        deadline?.cancel()
        killDeadline?.cancel()
        drainDeadline?.cancel()
        deadline = nil
        killDeadline = nil
        drainDeadline = nil
        let value: Result<ToolProbeResult, SourceToolResolutionError>
        if let failure { value = .failure(failure) }
        else { value = .success(ToolProbeResult(status: status, output: output)) }
        result = value
        output = Data()
        process.terminationHandler = nil
        readers = []
        pipes = []
        continuation?.resume(with: value.mapError { $0 as Error })
        continuation = nil
    }
}
