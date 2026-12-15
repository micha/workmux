import Foundation
import WorkmuxActivity
import WorkmuxMenuPresentation

/// M6's explicit local lifecycle: reload replaces a validated configuration and
/// Quit waits for owned children. Retry and heartbeat policy belong to M7.
@MainActor
public final class LocalMenuController {
    public private(set) var presentation = MenuPresentation()

    private let store: LocalSettingsStore
    private let onChange: @MainActor (MenuPresentation) -> Void
    private var sources: [LocalSource] = []
    private var states: [String: MenuSourceState] = [:]
    private var connections: [String: Connection] = [:]
    private var lifecycleTask: Task<Void, Never>?
    private var shutdownTask: Task<Void, Never>?
    private var shuttingDown = false
    private var notice: String?

    private struct Connection: Sendable {
        let id: SourceConnectionID
        let watch: LocalActivityWatch
        let delivery: LatestSnapshotDelivery
    }

    public init(
        store: LocalSettingsStore = LocalSettingsStore(),
        onChange: @escaping @MainActor (MenuPresentation) -> Void = { _ in }
    ) {
        self.store = store
        self.onChange = onChange
    }

    /// The complete file is validated before any working child is disturbed.
    /// Concurrent requests serialize, including the stop-and-reap boundary.
    public func reload() async {
        guard !shuttingDown else { return }
        let previous = lifecycleTask
        let operation = Task { @MainActor [weak self] in
            await previous?.value
            guard let self, !self.shuttingDown else { return }
            await self.performReload()
        }
        lifecycleTask = operation
        await operation.value
    }

    /// Creates an empty settings file only on this explicit user action. The
    /// opener is injected so this Foundation layer never depends on AppKit.
    public func openSettings(using open: (URL) -> Bool) {
        guard !shuttingDown else { return }
        do {
            try store.createIfMissing()
            if !open(store.url) {
                notice = "Unable to open settings. Open sources.json in a text editor, then Reload."
            }
        } catch {
            notice = (error as? LocalSettingsError)?.userMessage
                ?? "Unable to open settings. Existing monitoring is unchanged."
        }
        publish()
    }

    /// Invalidates callbacks immediately, then waits for any in-progress reload
    /// and every child to finish cleanup. Repeated shutdown calls join one task.
    public func shutdown() async {
        if let shutdownTask {
            await shutdownTask.value
            return
        }
        shuttingDown = true
        invalidateConnections()
        for source in sources { states[source.id] = .offline }
        publish()
        let previous = lifecycleTask
        let operation = Task { @MainActor [self] in
            await previous?.value
            await stopConnections()
        }
        shutdownTask = operation
        await operation.value
    }

    private func performReload() async {
        let configuration: LocalSourceConfiguration
        do {
            configuration = try store.load()
        } catch {
            notice = (error as? LocalSettingsError)?.userMessage
                ?? "Unable to read settings. Existing monitoring is unchanged."
            publish()
            return
        }

        notice = nil
        invalidateConnections()
        sources = configuration.sources
        states = Dictionary(uniqueKeysWithValues: sources.map { ($0.id, .connecting) })
        publish()
        await stopConnections()
        guard !shuttingDown else { return }

        for source in sources {
            let id = SourceConnectionID(sourceID: source.id)
            let delivery = LatestSnapshotDelivery { [weak self] snapshot in
                self?.receive(snapshot, from: id)
            }
            let watch = LocalActivityWatch.start(command: source.command) { snapshot in
                delivery.offer(snapshot)
            }
            connections[source.id] = Connection(id: id, watch: watch, delivery: delivery)
            Task { @MainActor [weak self, watch] in
                _ = await watch.waitForTermination()
                self?.terminated(id)
            }
        }
    }

    private func receive(_ snapshot: ActivitySnapshot, from id: SourceConnectionID) {
        guard !shuttingDown, connections[id.sourceID]?.id == id else { return }
        states[id.sourceID] = .live(SourceActivity(id: id, snapshot: snapshot))
        publish()
    }

    private func terminated(_ id: SourceConnectionID) {
        guard !shuttingDown, let connection = connections[id.sourceID], connection.id == id else { return }
        connection.delivery.deactivate()
        connections.removeValue(forKey: id.sourceID)
        states[id.sourceID] = .offline
        publish()
    }

    /// Keep ownership until reaping completes, but reject every old callback.
    private func invalidateConnections() {
        for connection in connections.values { connection.delivery.deactivate() }
    }

    private func stopConnections() async {
        let old = Array(connections.values)
        connections.removeAll()
        await withTaskGroup(of: Void.self) { group in
            for connection in old {
                group.addTask { _ = await connection.watch.cancelAndReap() }
            }
        }
    }

    private func publish() {
        presentation = MenuPresentation(sources: sources.map {
            MenuSource(id: $0.id, label: $0.label, state: states[$0.id] ?? .offline)
        }, notice: notice)
        onChange(presentation)
    }
}

/// Full snapshots can replace each other while the main actor is busy. Keep
/// only the newest value and one scheduled delivery, never one Task per frame.
final class LatestSnapshotDelivery: @unchecked Sendable {
    private let lock = NSLock()
    private let receive: @MainActor @Sendable (ActivitySnapshot) -> Void
    private var latest: ActivitySnapshot?
    private var scheduled = false
    private var active = true

    init(receive: @escaping @MainActor @Sendable (ActivitySnapshot) -> Void) {
        self.receive = receive
    }

    func offer(_ snapshot: ActivitySnapshot) {
        lock.lock()
        guard active else { lock.unlock(); return }
        latest = snapshot
        let shouldSchedule = !scheduled
        scheduled = true
        lock.unlock()
        if shouldSchedule {
            Task { @MainActor [self] in drain() }
        }
    }

    func deactivate() {
        lock.lock()
        active = false
        latest = nil
        lock.unlock()
    }

    @MainActor
    private func drain() {
        if let snapshot = takeLatest() { receive(snapshot) }
    }

    private func takeLatest() -> ActivitySnapshot? {
        lock.lock()
        defer { lock.unlock() }
        scheduled = false
        defer { latest = nil }
        return active ? latest : nil
    }
}
