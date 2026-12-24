import Foundation
import WorkmuxActivity
import WorkmuxMenuPresentation

/// Validates complete configurations and serializes replacement and shutdown.
/// Each source independently supervises freshness, cleanup and retry.
@MainActor
public final class LocalMenuController {
    public private(set) var presentation = MenuPresentation()

    private let store: LocalSettingsStore
    private let onChange: @MainActor (MenuPresentation) -> Void
    private let runtime: SourceSupervisionRuntime
    private var sources: [LocalSource] = []
    private var states: [String: SourceState] = [:]
    private var connections: [String: Connection] = [:]
    private var lifecycleTask: Task<Void, Never>?
    private var shutdownTask: Task<Void, Never>?
    private var shuttingDown = false
    private var notice: String?

    private struct Connection: Sendable {
        let id: UUID
        let supervisor: SourceSupervisor
    }

    public convenience init(
        store: LocalSettingsStore = LocalSettingsStore(),
        onChange: @escaping @MainActor (MenuPresentation) -> Void = { _ in }
    ) {
        self.init(store: store, runtime: .continuous(), onChange: onChange)
    }

    init(store: LocalSettingsStore, runtime: SourceSupervisionRuntime,
         onChange: @escaping @MainActor (MenuPresentation) -> Void = { _ in }) {
        self.store = store
        self.runtime = runtime
        self.onChange = onChange
    }

    /// Called by the app's actual workspace wake notification. No unconditional
    /// restart: elapsed continuous time decides which sources need recovery.
    public func systemDidWake() {
        guard !shuttingDown else { return }
        for connection in connections.values { connection.supervisor.recheckFreshness() }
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

    /// A source-scoped user retry joins configuration changes and cleanup. Other
    /// sources keep their watcher identity and current data.
    public func retry(sourceID: String) async {
        guard !shuttingDown else { return }
        let previous = lifecycleTask
        let operation = Task { @MainActor [weak self] in
            await previous?.value
            guard let self, !self.shuttingDown else { return }
            self.connections[sourceID]?.supervisor.retryNow()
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
        sources = []
        states = [:]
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
            let id = UUID()
            let supervisor = SourceSupervisor(source: source, runtime: runtime) { [weak self] state in
                guard let self, !self.shuttingDown, self.connections[source.id]?.id == id else { return }
                self.states[source.id] = state
                self.publish()
            }
            connections[source.id] = Connection(id: id, supervisor: supervisor)
            supervisor.start()
        }
    }

    /// Keep ownership until reaping completes, but reject every old callback.
    private func invalidateConnections() {
        for connection in connections.values { connection.supervisor.deactivate() }
    }

    private func stopConnections() async {
        let old = Array(connections.values)
        connections.removeAll()
        await withTaskGroup(of: Void.self) { group in
            for connection in old {
                group.addTask { await connection.supervisor.stop() }
            }
        }
    }

    private func publish() {
        presentation = MenuPresentation(sources: sources.map {
            MenuSource(id: $0.id, label: $0.label, state: states[$0.id] ?? .connecting)
        }, notice: notice)
        onChange(presentation)
    }
}
