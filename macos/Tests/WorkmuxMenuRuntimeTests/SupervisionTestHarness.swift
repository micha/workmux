import Foundation
@testable import WorkmuxActivity
@testable import WorkmuxMenuRuntime

extension SourceState {
    var isRetrying: Bool {
        if case .retrying = self { return true }
        return false
    }
}

/// Advances continuous elapsed time without wall-clock waits or real children.
final class SupervisionTestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var instant: Duration = .zero
    private var sleepers: [UUID: (Duration, CheckedContinuation<Void, Error>)] = [:]
    private var cancelled = Set<UUID>()

    var now: Duration {
        lock.lock(); defer { lock.unlock() }
        return instant
    }

    func advance(by amount: Duration) {
        lock.lock()
        instant += amount
        let ready = sleepers.filter { $0.value.0 <= instant }
        for id in ready.keys { sleepers.removeValue(forKey: id) }
        lock.unlock()
        for sleeper in ready.values { sleeper.1.resume() }
    }

    func sleep(until deadline: Duration) async throws {
        let id = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                lock.lock()
                let wasCancelled = cancelled.remove(id) != nil
                let ready = deadline <= instant
                if !wasCancelled && !ready { sleepers[id] = (deadline, continuation) }
                lock.unlock()
                if wasCancelled { continuation.resume(throwing: CancellationError()) }
                else if ready { continuation.resume() }
            }
        } onCancel: {
            self.cancel(id)
        }
    }

    private func cancel(_ id: UUID) {
        lock.lock()
        let sleeper = sleepers.removeValue(forKey: id)
        if sleeper == nil { cancelled.insert(id) }
        lock.unlock()
        sleeper?.1.resume(throwing: CancellationError())
    }
}

final class SupervisionTestWatch: @unchecked Sendable {
    let command: ActivityWatchCommand
    private let receive: @Sendable (ActivitySnapshot) -> Void
    private let lock = NSLock()
    private var termination: LocalWatchTermination?
    private var held = false
    private var cancellations = 0
    private var waiters: [CheckedContinuation<LocalWatchTermination, Never>] = []

    init(command: ActivityWatchCommand, receive: @escaping @Sendable (ActivitySnapshot) -> Void) {
        self.command = command
        self.receive = receive
    }

    var isReaped: Bool {
        lock.lock(); defer { lock.unlock() }
        return termination != nil
    }

    var cancellationCount: Int {
        lock.lock(); defer { lock.unlock() }
        return cancellations
    }

    func holdReaping() {
        lock.lock(); held = true; lock.unlock()
    }

    // Intentionally permits old callbacks after reap to test identity rejection.
    func emit(_ snapshot: ActivitySnapshot) { receive(snapshot) }

    func finish(_ reason: LocalWatchTermination.Reason = .endOfFile,
                stderrByteCount: Int = 0, stderrTruncated: Bool = false) {
        lock.lock()
        guard termination == nil else { lock.unlock(); return }
        let result = LocalWatchTermination(
            reason: reason, stderrByteCount: stderrByteCount, stderrTruncated: stderrTruncated
        )
        termination = result
        let pending = waiters
        waiters.removeAll()
        lock.unlock()
        for waiter in pending { waiter.resume(returning: result) }
    }

    private func wait() async -> LocalWatchTermination {
        await withCheckedContinuation { continuation in
            lock.lock()
            let result = termination
            if result == nil { waiters.append(continuation) }
            lock.unlock()
            if let result { continuation.resume(returning: result) }
        }
    }

    private func cancel() async -> LocalWatchTermination {
        let shouldFinish = requestCancellation()
        if shouldFinish { finish(.cancelled) }
        return await wait()
    }

    private func requestCancellation() -> Bool {
        lock.lock(); defer { lock.unlock() }
        cancellations += 1
        return !held
    }

    var handle: SourceWatchHandle {
        SourceWatchHandle(waitForTermination: { await self.wait() }, cancelAndReap: { await self.cancel() })
    }
}

final class SupervisionTestFactory: @unchecked Sendable {
    let clock = SupervisionTestClock()
    private let lock = NSLock()
    private var watches: [SupervisionTestWatch] = []
    private var overlaps = 0
    private let jitter: Double

    init(jitter: Double = 1) { self.jitter = jitter }

    var children: [SupervisionTestWatch] {
        lock.lock(); defer { lock.unlock() }
        return watches
    }

    var overlapCount: Int {
        lock.lock(); defer { lock.unlock() }
        return overlaps
    }

    var runtime: SourceSupervisionRuntime {
        SourceSupervisionRuntime(
            now: { self.clock.now },
            sleepUntil: { try await self.clock.sleep(until: $0) },
            jitter: { self.jitter },
            startWatch: { command, receive in self.start(command, receive: receive) }
        )
    }

    private func start(_ command: ActivityWatchCommand,
                       receive: @escaping @Sendable (ActivitySnapshot) -> Void) -> SourceWatchHandle {
        lock.lock(); defer { lock.unlock() }
        if watches.contains(where: { $0.command == command && !$0.isReaped }) { overlaps += 1 }
        let child = SupervisionTestWatch(command: command, receive: receive)
        watches.append(child)
        return child.handle
    }
}
