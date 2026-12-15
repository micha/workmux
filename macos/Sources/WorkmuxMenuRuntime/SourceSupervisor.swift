import Foundation
import WorkmuxActivity
import WorkmuxMenuPresentation

/// A transport owns cleanup; supervision only replaces it after cleanup returns.
/// M8 can supply a fixed SSH command through this same bounded watcher boundary.
struct SourceWatchHandle: Sendable {
    let waitForTermination: @Sendable () async -> Void
    let cancelAndReap: @Sendable () async -> Void
}

struct SourceSupervisionRuntime: Sendable {
    let now: @Sendable () -> Duration
    let sleepUntil: @Sendable (Duration) async throws -> Void
    let jitter: @Sendable () -> Double
    let startWatch: @Sendable (LocalWatchCommand, @escaping @Sendable (ActivitySnapshot) -> Void) -> SourceWatchHandle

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
                    waitForTermination: { _ = await watch.waitForTermination() },
                    cancelAndReap: { _ = await watch.cancelAndReap() }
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
    private let onState: @MainActor (MenuSourceState) -> Void
    private var active = true
    private var connection: Connection?
    private var deadlineTask: Task<Void, Never>?
    private var recoveryTask: Task<Void, Never>?
    private var stopTask: Task<Void, Never>?
    private var consecutiveFailures = 0

    private struct Connection {
        let id: SourceConnectionID
        let watch: SourceWatchHandle
        let delivery: LatestSnapshotDelivery
        var lastReceipt: Duration
    }

    init(source: LocalSource, runtime: SourceSupervisionRuntime,
         onState: @escaping @MainActor (MenuSourceState) -> Void) {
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
        let watch = runtime.startWatch(source.command) { delivery.offer($0) }
        connection = Connection(id: id, watch: watch, delivery: delivery, lastReceipt: startedAt)
        onState(.connecting)
        armDeadline(for: id, at: startedAt + Self.freshnessLimit)
        Task { @MainActor [weak self, watch] in
            await watch.waitForTermination()
            self?.failed(id)
        }
    }

    /// ContinuousClock includes suspension. Waking checks elapsed receipt time,
    /// not producer timestamps, and never reconnects an otherwise fresh source.
    func recheckFreshness() {
        guard active, let id = connection?.id else { return }
        checkFreshness(id)
    }

    /// Synchronous invalidation precedes every suspension during replacement.
    func deactivate() {
        active = false
        connection?.delivery.deactivate()
        deadlineTask?.cancel()
        recoveryTask?.cancel()
    }

    func stop() async {
        if let stopTask { await stopTask.value; return }
        deactivate()
        let recovery = recoveryTask
        let watch = connection?.watch
        let operation = Task {
            // Recovery may already be reaping a failed child. Cancellation never
            // abandons that await, and a replacement cannot start after deactivate.
            await recovery?.value
            if let watch { await watch.cancelAndReap() }
        }
        stopTask = operation
        await operation.value
        connection = nil
    }

    private func receive(_ snapshot: ActivitySnapshot, receivedAt: Duration,
                         missedDeadline: Bool, from id: SourceConnectionID) {
        guard active, var current = connection, current.id == id else { return }
        guard receivedAt >= current.lastReceipt else { return }
        guard !missedDeadline else { failed(id); return }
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
            failed(id)
        }
    }

    private func failed(_ id: SourceConnectionID) {
        guard active, let old = connection, old.id == id else { return }
        // Receipt can precede termination even when its UI delivery is queued.
        if old.delivery.deactivate() { consecutiveFailures = 0 }
        connection = nil
        deadlineTask?.cancel()
        onState(.offline) // Remove stale rows/counts before waiting for cleanup.
        consecutiveFailures = min(consecutiveFailures + 1, 7)
        let ceiling = min(30.0, pow(2.0, Double(consecutiveFailures - 1)))
        let sample = runtime.jitter()
        let jitter = sample.isFinite ? min(1, max(0, sample)) : 1
        let retryAt = runtime.now() + .seconds(ceiling * (0.5 + 0.5 * jitter))
        let runtime = self.runtime
        recoveryTask = Task { @MainActor [weak self, watch = old.watch] in
            await watch.cancelAndReap()
            do {
                try Task.checkCancellation()
                try await runtime.sleepUntil(retryAt)
                try Task.checkCancellation()
            } catch { return }
            guard let self, self.active else { return }
            self.recoveryTask = nil
            self.start()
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
        if !missedDeadline { hasValidReceipt = true }
        lastReceipt = receivedAt
        latest = (snapshot, receivedAt, missedDeadline)
        let shouldSchedule = !scheduled
        scheduled = true
        lock.unlock()
        if shouldSchedule { Task { @MainActor [self] in drainScheduled() } }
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
