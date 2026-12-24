import Foundation
import WorkmuxActivity

/// A transport owns cleanup; supervision only replaces it after cleanup returns.
/// Local and fixed SSH commands share this same bounded watcher boundary.
struct SourceWatchHandle: Sendable {
    let waitForTermination: @Sendable () async -> LocalWatchTermination
    let cancelAndReap: @Sendable () async -> LocalWatchTermination
}

struct SourceSupervisionRuntime: Sendable {
    let now: @Sendable () -> Duration
    let sleepUntil: @Sendable (Duration) async throws -> Void
    let jitter: @Sendable () -> Double
    let startWatch: @Sendable (ActivityWatchCommand, @escaping @Sendable (ActivitySnapshot) -> Void) -> SourceWatchHandle
    var resolveSource: @Sendable (LocalSource) async throws -> ActivityWatchCommand = {
        try await SourceToolResolver().command(for: $0)
    }

    static func continuous() -> Self {
        let clock = ContinuousClock()
        let origin = clock.now
        return Self(
            now: { origin.duration(to: clock.now) },
            sleepUntil: { try await clock.sleep(until: origin.advanced(by: $0), tolerance: .zero) },
            jitter: { Double.random(in: 0...1) },
            startWatch: { command, receive in
                let watch = LocalActivityWatch.start(command: command, onSnapshot: receive)
                return SourceWatchHandle(
                    waitForTermination: { await watch.waitForTermination() },
                    cancelAndReap: { await watch.cancelAndReap() }
                )
            }
        )
    }
}

/// One independent source, one child, one bounded delivery slot and one timer.
/// Main-actor identity checks reject callbacks from invalidated connections.
@MainActor
final class SourceSupervisor {
    static let freshnessLimit: Duration = .seconds(30)

    private let source: LocalSource
    private let runtime: SourceSupervisionRuntime
    private let onState: @MainActor (SourceState) -> Void
    private var active = true
    private var connection: Connection?
    private var deadlineTask: Task<Void, Never>?
    private var recoveryTask: Task<Void, Never>?
    private var recoveryID: UUID?
    private var stopTask: Task<Void, Never>?
    private var consecutiveFailures = 0

    struct FailureObservation: Equatable, Sendable {
        let connectionID: SourceConnectionID
        let lastReceipt: Duration?
        let termination: LocalWatchTermination?
        let resolutionFailure: SourceToolResolutionError?
        let failure: SourceFailure
    }

    private(set) var lastFailure: FailureObservation?

    private struct Connection {
        let id: SourceConnectionID
        var watch: SourceWatchHandle?
        var preparation: Task<Void, Never>?
        let delivery: LatestSnapshotDelivery
        var lastReceipt: Duration
    }

    init(source: LocalSource, runtime: SourceSupervisionRuntime,
         onState: @escaping @MainActor (SourceState) -> Void) {
        self.source = source
        self.runtime = runtime
        self.onState = onState
    }

    func start() {
        guard active, connection == nil, recoveryTask == nil else { return }
        let id = SourceConnectionID(sourceID: source.id)
        let startedAt = runtime.now()
        let delivery = LatestSnapshotDelivery(
            now: runtime.now, startedAt: startedAt, freshnessLimit: Self.freshnessLimit
        ) { [weak self] snapshot, receivedAt, missedDeadline in
            self?.receive(snapshot, receivedAt: receivedAt, missedDeadline: missedDeadline, from: id)
        }
        connection = Connection(id: id, delivery: delivery, lastReceipt: startedAt)
        onState(.connecting)
        armDeadline(for: id, at: startedAt + Self.freshnessLimit)
        if let command = source.command {
            launchWatch(command, for: id)
        } else {
            let runtime = self.runtime
            let source = self.source
            connection?.preparation = Task { @MainActor [weak self] in
                do {
                    let command = try await runtime.resolveSource(source)
                    try Task.checkCancellation()
                    self?.launchWatch(command, for: id)
                } catch {
                    let failure = (error as? SourceToolResolutionError)
                        ?? (error is CancellationError ? .cancelled : .lookupFailed)
                    self?.failed(id, failure: Self.failure(for: failure), resolutionFailure: failure)
                }
            }
        }
    }

    private func launchWatch(_ command: ActivityWatchCommand, for id: SourceConnectionID) {
        guard active, var current = connection, current.id == id else { return }
        // A resolver returns only after its probe is reaped. The same connection
        // owns preparation and watch, so they can never overlap as children.
        let delivery = current.delivery
        let watch = runtime.startWatch(command) { delivery.offer($0) }
        current.watch = watch
        current.preparation = nil
        connection = current
        Task { @MainActor [weak self, watch] in
            let termination = await watch.waitForTermination()
            self?.failed(id, failure: Self.failure(for: termination.reason), termination: termination)
        }
    }

    /// ContinuousClock includes suspension. Waking checks elapsed receipt time,
    /// not producer timestamps, and never reconnects an otherwise fresh source.
    func recheckFreshness() {
        guard active, let id = connection?.id else { return }
        checkFreshness(id)
    }

    /// User retry is independent of backoff and intervention. Invalidate before
    /// suspension, then join any in-progress cleanup before starting one child.
    func retryNow() {
        guard active else { return }
        let old = connection
        old?.delivery.deactivate()
        old?.preparation?.cancel()
        connection = nil
        deadlineTask?.cancel()
        let previous = recoveryTask
        previous?.cancel()
        let operationID = UUID()
        recoveryID = operationID
        onState(.connecting)
        recoveryTask = Task { @MainActor [weak self] in
            await previous?.value
            if let old { await Self.cleanup(old) }
            guard let self, self.active, self.recoveryID == operationID,
                  !Task.isCancelled else { return }
            self.recoveryTask = nil
            self.recoveryID = nil
            self.start()
        }
    }

    /// Synchronous invalidation precedes every suspension during replacement.
    func deactivate() {
        active = false
        connection?.delivery.deactivate()
        connection?.preparation?.cancel()
        deadlineTask?.cancel()
        recoveryTask?.cancel()
    }

    func stop() async {
        if let stopTask { await stopTask.value; return }
        deactivate()
        let recovery = recoveryTask
        let current = connection
        let operation = Task {
            // Recovery may already be reaping a failed child. Cancellation never
            // abandons that await, and a replacement cannot start after deactivate.
            await recovery?.value
            if let current { await Self.cleanup(current) }
        }
        stopTask = operation
        await operation.value
        connection = nil
    }

    private static func cleanup(_ connection: Connection) async {
        await connection.preparation?.value
        if let watch = connection.watch { _ = await watch.cancelAndReap() }
    }

    private func receive(_ snapshot: ActivitySnapshot, receivedAt: Duration,
                         missedDeadline: Bool, from id: SourceConnectionID) {
        guard active, var current = connection, current.id == id else { return }
        guard receivedAt >= current.lastReceipt else { return }
        guard !missedDeadline else { failed(id, failure: Self.timeout); return }
        guard runtime.now() - receivedAt < Self.freshnessLimit else {
            // A newer callback may have refreshed the slot after this value was
            // taken. Decide expiry atomically with the producer, not this value.
            checkFreshness(id)
            return
        }
        current.lastReceipt = receivedAt
        connection = current
        consecutiveFailures = 0
        onState(.live(SourceActivity(id: id, snapshot: snapshot)))
        armDeadline(for: id, at: receivedAt + Self.freshnessLimit)
    }

    private func armDeadline(for id: SourceConnectionID, at deadline: Duration) {
        deadlineTask?.cancel()
        let runtime = self.runtime
        deadlineTask = Task { @MainActor [weak self] in
            do {
                try await runtime.sleepUntil(deadline)
                try Task.checkCancellation()
            } catch { return }
            self?.checkFreshness(id)
        }
    }

    private func checkFreshness(_ id: SourceConnectionID) {
        guard active, let current = connection, current.id == id else { return }
        // A valid frame may be waiting for the main actor. Consume its bounded
        // slot before deciding freshness; its receipt time was captured off-actor.
        current.delivery.deliverPending()
        guard active, let latest = connection, latest.id == id else { return }
        if let deadline = latest.delivery.nextDeadlineIfFresh() {
            armDeadline(for: id, at: deadline)
        } else {
            failed(id, failure: Self.timeout)
        }
    }

    private static let timeout = SourceFailure(reason: .timedOut, recovery: .retry)

    private static func failure(for reason: LocalWatchTermination.Reason) -> SourceFailure {
        switch reason {
        case .launchFailed: return SourceFailure(reason: .launchFailed, recovery: .edit)
        case .decodeFailed(.unsupportedVersion):
            return SourceFailure(reason: .unsupportedVersion, recovery: .update)
        case .decodeFailed: return SourceFailure(reason: .decodingFailed, recovery: .retry)
        case .endOfFile: return SourceFailure(reason: .endOfFile, recovery: .retry)
        case .exited(let status): return SourceFailure(reason: .exited(status: status), recovery: .retry)
        case .signalled(let signal): return SourceFailure(reason: .signalled(signal: signal), recovery: .retry)
        case .readFailed(let stream, let code):
            return SourceFailure(reason: .readFailed(stream: stream, code: code), recovery: .retry)
        case .cancelled: return SourceFailure(reason: .cancelled, recovery: .retry)
        }
    }

    private static func failure(for error: SourceToolResolutionError) -> SourceFailure {
        switch error {
        case .workmuxNotFound: return SourceFailure(reason: .workmuxNotFound, recovery: .edit)
        case .tmuxNotFound: return SourceFailure(reason: .tmuxNotFound, recovery: .edit)
        case .timedOut: return timeout
        case .launchFailed: return SourceFailure(reason: .launchFailed, recovery: .edit)
        case .cancelled: return SourceFailure(reason: .cancelled, recovery: .retry)
        case .invalidHost: return SourceFailure(reason: .lookupFailed, recovery: .edit)
        case .lookupFailed, .invalidOutput, .outputTooLarge:
            return SourceFailure(reason: .lookupFailed, recovery: .retry)
        }
    }

    private func failed(_ id: SourceConnectionID, failure: SourceFailure,
                        termination: LocalWatchTermination? = nil,
                        resolutionFailure: SourceToolResolutionError? = nil) {
        guard active, let old = connection, old.id == id else { return }
        // Receipt can precede termination even when its UI delivery is queued.
        if old.delivery.deactivate() { consecutiveFailures = 0 }
        lastFailure = FailureObservation(connectionID: id,
                                        lastReceipt: old.delivery.lastReceiptTime,
                                        termination: termination, resolutionFailure: resolutionFailure, failure: failure)
        old.preparation?.cancel()
        connection = nil
        deadlineTask?.cancel()
        consecutiveFailures = min(consecutiveFailures + 1, 7)
        let ceiling = min(30.0, pow(2.0, Double(consecutiveFailures - 1)))
        let sample = runtime.jitter()
        let jitter = sample.isFinite ? min(1, max(0, sample)) : 1
        let retryAt = runtime.now() + .seconds(ceiling * (0.5 + 0.5 * jitter))
        let needsIntervention = failure.reason == .unsupportedVersion
        // Remove rows/counts before waiting for child cleanup. A version mismatch
        // is persistent until the user updates or explicitly requests a retry.
        onState(needsIntervention ? .intervention(failure) : .retrying(failure, retryAt: retryAt))
        let runtime = self.runtime
        let operationID = UUID()
        recoveryID = operationID
        recoveryTask = Task { @MainActor [weak self] in
            await Self.cleanup(old)
            guard let self, self.active, self.recoveryID == operationID,
                  !Task.isCancelled else { return }
            if !needsIntervention {
                do {
                    try await runtime.sleepUntil(retryAt)
                    try Task.checkCancellation()
                } catch { return }
            }
            guard self.active, self.recoveryID == operationID else { return }
            self.recoveryTask = nil
            self.recoveryID = nil
            if !needsIntervention { self.start() }
        }
    }
}

/// Full snapshots replace each other while the main actor is busy. Receipt time
/// travels with the single newest value; there is never one queued Task per frame.
final class LatestSnapshotDelivery: @unchecked Sendable {
    private let lock = NSLock()
    private let now: @Sendable () -> Duration
    private let receive: @MainActor @Sendable (ActivitySnapshot, Duration, Bool) -> Void
    private let freshnessLimit: Duration
    private var lastReceipt: Duration
    private var lastValidReceipt: Duration?
    private var missedDeadline = false
    private var hasValidReceipt = false
    private var latest: (ActivitySnapshot, Duration, Bool)?
    private var scheduled = false
    private var active = true

    init(now: @escaping @Sendable () -> Duration, startedAt: Duration,
         freshnessLimit: Duration,
         receive: @escaping @MainActor @Sendable (ActivitySnapshot, Duration, Bool) -> Void) {
        self.now = now
        self.lastReceipt = startedAt
        self.freshnessLimit = freshnessLimit
        self.receive = receive
    }

    func offer(_ snapshot: ActivitySnapshot) {
        lock.lock()
        guard active else { lock.unlock(); return }
        let receivedAt = now()
        // Remember deadline violations even when later frames replace this one.
        // Conversely, frequent coalesced heartbeats keep a busy UI's stream fresh.
        missedDeadline = missedDeadline || receivedAt - lastReceipt >= freshnessLimit
        if !missedDeadline {
            hasValidReceipt = true
            lastValidReceipt = receivedAt
        }
        lastReceipt = receivedAt
        latest = (snapshot, receivedAt, missedDeadline)
        let shouldSchedule = !scheduled
        scheduled = true
        lock.unlock()
        if shouldSchedule { Task { @MainActor [self] in drainScheduled() } }
    }

    var lastReceiptTime: Duration? {
        lock.lock()
        defer { lock.unlock() }
        return lastValidReceipt
    }

    @discardableResult
    func deactivate() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        active = false
        latest = nil
        return hasValidReceipt
    }

    /// Freshness and invalidation share the producer's lock. A timely callback
    /// racing the main actor's check either refreshes the deadline first or is
    /// rejected after expiry; it cannot be silently lost between those steps.
    func nextDeadlineIfFresh() -> Duration? {
        lock.lock()
        defer { lock.unlock() }
        let deadline = lastReceipt + freshnessLimit
        guard active, !missedDeadline, now() < deadline else {
            active = false
            latest = nil
            return nil
        }
        return deadline
    }

    @MainActor
    func deliverPending() {
        deliver(takeLatest(clearScheduled: false))
    }

    @MainActor
    private func drainScheduled() {
        deliver(takeLatest(clearScheduled: true))
    }

    @MainActor
    private func deliver(_ value: (ActivitySnapshot, Duration, Bool)?) {
        if let (snapshot, receivedAt, missedDeadline) = value { receive(snapshot, receivedAt, missedDeadline) }
    }

    private func takeLatest(clearScheduled: Bool) -> (ActivitySnapshot, Duration, Bool)? {
        lock.lock()
        defer { lock.unlock() }
        if clearScheduled { scheduled = false }
        defer { latest = nil }
        return active ? latest : nil
    }
}
