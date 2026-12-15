#if DEBUG
import SwiftUI
import WorkmuxActivity
import WorkmuxMenuPresentation

/// Synthetic activity is only used by these DEBUG previews. The app's entry
/// point always creates an empty MenuModel instead of selecting a demo.
@MainActor
private struct WorkmuxMenuPreviews: PreviewProvider {
    static var previews: some View {
        Group {
            preview(MenuPresentation(), name: "No sources · normal launch")
            preview(MenuPresentation(sources: [
                MenuSource(id: "local", label: "Local", state: .connecting)
            ]), name: "Connecting · unknown counts")
            preview(MenuPresentation(sources: [
                MenuSource(id: "local", label: "Local", state: .offline)
            ]), name: "Offline · unknown counts")
            preview(MenuPresentation(sources: [liveSource(agents: [])]), name: "Live · empty")
            preview(MenuPresentation(sources: [liveSource(agents: [
                agent(0, title: "Idle team member · elevated context", state: .idle, context: 50),
                agent(1, title: "Idle team member · high context", state: .idle, context: 65)
            ])]), name: "Idle · undimmed context")
            preview(MenuPresentation(sources: [liveSource(agents: sampleAgents)]), name: "Activity · thresholds and fallback")
            preview(MenuPresentation(sources: [
                liveSource(agents: sampleAgents),
                MenuSource(id: "other", label: "Other source", state: .offline)
            ]), name: "Partially unavailable")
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
                actions: MenuActions(openSettings: {}, reload: {}, quit: {})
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

    private static func liveSource(agents: [ActivityAgent]) -> MenuSource {
        MenuSource(
            id: "local",
            label: "Local · 開発 [literal]",
            state: .live(SourceActivity(
                id: SourceConnectionID(sourceID: "local"),
                snapshot: try! ActivitySnapshot(agents: agents)
            ))
        )
    }

    private static func agent(
        _ index: Int,
        title: String?,
        state: ActivityState,
        context: Double? = nil
    ) -> ActivityAgent {
        // Constant, valid identifiers keep failures in this harness immediate.
        try! ActivityAgent(
            sessionID: index < 75 ? "$1" : "$2",
            sessionName: index < 75 ? "Session · 開発" : "Second session · 🧪",
            windowID: "@\(index / 4)",
            windowIndex: index / 4,
            windowName: "Window fallback · \(index / 4)",
            paneID: "%\(index)",
            paneIndex: index % 4,
            title: title,
            state: state,
            teamContext: context
        )
    }
}
#endif
