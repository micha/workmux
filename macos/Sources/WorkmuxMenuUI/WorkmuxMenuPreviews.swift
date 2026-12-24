#if DEBUG
import SwiftUI
import WorkmuxActivity
import WorkmuxMenuPresentation

/// Synthetic activity is confined to DEBUG previews, never normal launch.
@MainActor
private struct WorkmuxMenuPreviews: PreviewProvider {
    static var previews: some View {
        Group {
            connectionPreviews
            activityPreviews
        }
    }

    private static var connectionPreviews: some View {
        Group {
            preview(MenuPresentation(), name: "No sources · Add Local or SSH")
            preview(MenuPresentation(sources: [
                MenuSource(id: "local", label: "Local", state: .connecting)
            ]), name: "Connecting · unknown counts")
            preview(MenuPresentation(sources: [
                MenuSource(id: "local", label: "Local", state: .retrying(
                    SourceFailure(reason: .timedOut, recovery: .retry), retryAt: .seconds(10)))
            ]), name: "Reconnecting · Retry Now")
            preview(MenuPresentation(sources: [
                MenuSource(id: "local", label: "Local", state: .intervention(
                    SourceFailure(reason: .unsupportedVersion, recovery: .update)))
            ]), name: "Incompatible · update guidance")
        }
    }

    private static var activityPreviews: some View {
        Group {
            preview(MenuPresentation(sources: [liveSource(agents: [])]), name: "Live · icon only")
            preview(MenuPresentation(sources: [liveSource(agents: [
                agent(0, title: "Idle team member · elevated context", state: .idle, context: 50),
                agent(1, title: "Idle team member · high context", state: .idle, context: 65)
            ])]), name: "Idle · undimmed context")
            preview(MenuPresentation(sources: [liveSource(agents: sampleAgents)]), name: "All activity · thresholds and fallback")
            preview(MenuPresentation(sources: [liveSource(agents: [], alerts: [nativeAlert])]), name: "Native window alert · no agent")
            preview(MenuPresentation(sources: [liveSource(agents: [
                agent(0, title: "Expired ordinary report", state: nil, stale: true),
                agent(1, title: "Expired team report", state: .idle, context: 65, stale: true)
            ], alerts: [nativeAlert])]), name: "Stale diagnostics · healthy source")
            preview(MenuPresentation(sources: [
                liveSource(agents: sampleAgents),
                MenuSource(id: "other", label: "Other source", state: .retrying(
                    SourceFailure(reason: .endOfFile, recovery: .retry), retryAt: .seconds(10)))
            ]), name: "Live activity · one unknown source")
            preview(MenuPresentation(sources: [liveSource(agents: (0..<150).map {
                agent($0, title: String(repeating: "長い題名 🧑🏽‍💻 café [literal] *text* · ", count: 8), state: .working)
            })]), name: "150 rows · long Unicode · scroll")
        }
    }

    private static func preview(_ presentation: MenuPresentation, name: String) -> some View {
        VStack(spacing: 12) {
            WorkmuxMenuLabel(presentation: presentation)
            WorkmuxMenuView(
                model: MenuModel(presentation: presentation),
                actions: MenuActions(
                    addLocal: {}, addSSH: {}, settings: {}, edit: { _ in }, retry: { _ in }, quit: {})
            )
        }
        .padding()
        .previewDisplayName(name)
    }

    private static var sampleAgents: [ActivityAgent] {
        [
            agent(0, title: "Review · 調査 🧑🏽‍💻", state: .attention, context: 49.999),
            agent(1, title: "Implement [literal] *title*", state: .working, context: 50),
            agent(2, title: nil, state: .finished, context: 64.999),
            agent(3, title: "Idle teammate", state: .idle, context: 65)
        ]
    }

    private static var nativeAlert: ActivityAlert {
        try! ActivityAlert(sessionID: "$1", sessionName: "Session · 開発", windowID: "@0",
                           windowIndex: 0, windowName: "Window with a native alert", visible: true)
    }

    private static func liveSource(agents: [ActivityAgent], alerts: [ActivityAlert] = []) -> MenuSource {
        MenuSource(
            id: "local",
            label: "Local · 開発 [literal]",
            state: .live(SourceActivity(
                id: SourceConnectionID(sourceID: "local"),
                snapshot: try! ActivitySnapshot(serverID: "preview-server", agents: agents, alerts: alerts)
            ))
        )
    }

    private static func agent(
        _ index: Int,
        title: String?,
        state: ActivityState?,
        context: Double? = nil,
        stale: Bool = false
    ) -> ActivityAgent {
        let phase: ActivityPhase = stale ? .working
            : state == .attention ? .waiting : state == .working ? .working : .idle
        let role: ActivityRole? = context != nil || state == .idle ? .teammate1 : nil
        // Constant, valid identifiers make preview fixture failures immediate.
        return try! ActivityAgent(
            sessionID: index < 75 ? "$1" : "$2",
            sessionName: index < 75 ? "Session · 開発" : "Second session · 🧪",
            windowID: "@\(index / 4)",
            windowIndex: index / 4,
            windowName: "Window fallback · \(index / 4)",
            paneID: "%\(index)",
            paneIndex: index % 4,
            title: title,
            phase: phase,
            settlement: state == .finished ? .completed : nil,
            health: stale ? .stale : state == .idle ? nil : .current,
            role: role,
            teamContext: context,
            state: state
        )
    }
}
#endif
