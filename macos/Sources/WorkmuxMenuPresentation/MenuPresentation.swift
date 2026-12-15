import Foundation
import WorkmuxActivity

/// Connection state is supplied by the caller; presentation never starts work.
public enum MenuSourceState: Equatable, Sendable {
    case connecting
    case live(SourceActivity)
    case offline
}

/// One configured source, in configuration order. IDs must be unique per menu.
/// For live sources, id must match activity.id.sourceID. The caller owns source
/// validation and lifecycle; this layer does not repair inconsistent inputs.
public struct MenuSource: Identifiable, Equatable, Sendable {
    public let id: String
    public let label: String
    public let state: MenuSourceState

    public init(id: String, label: String, state: MenuSourceState) {
        self.id = id
        self.label = label
        self.state = state
    }

    public var activity: SourceActivity? {
        guard case let .live(activity) = state else { return nil }
        return activity
    }

    public var isLive: Bool { activity != nil }
    public var sessions: [ActivitySession] { activity?.sessions ?? [] }
    public var counts: ActivityCounts { activity?.counts ?? ActivityCounts() }
    public var hasNativeAlerts: Bool { activity?.snapshot.hasNativeAlerts ?? false }

    public var statusDescription: String {
        switch state {
        case .connecting: return "Connecting — counts unknown"
        case .live: return "Live"
        case .offline: return "Offline — counts unknown. Retrying automatically."
        }
    }
}

public enum MenuPresentationState: Equatable, Sendable {
    case noSources
    case connecting
    case offline
    case partiallyUnavailable
    case empty
    case idle
    case active
}

/// A pure replacement value suitable for updating an open or closed menu.
public struct MenuPresentation: Equatable, Sendable {
    public let sources: [MenuSource]
    /// Payload-free configuration or settings-opening feedback. Existing live
    /// sources remain visible when a replacement configuration is invalid.
    public let notice: String?

    public init(sources: [MenuSource] = [], notice: String? = nil) {
        self.sources = sources
        self.notice = notice
    }

    /// SourceActivity already deduplicates linked locations within each source.
    public var counts: ActivityCounts {
        sources.reduce(ActivityCounts()) { total, source in
            let current = source.counts
            return ActivityCounts(
                attention: total.attention + current.attention,
                working: total.working + current.working,
                finished: total.finished + current.finished)
        }
    }

    public var unknownSourceCount: Int { sources.filter { !$0.isLive }.count }
    public var hasNativeAlerts: Bool { sources.contains(where: { $0.hasNativeAlerts }) }

    public var state: MenuPresentationState {
        guard !sources.isEmpty else { return .noSources }
        guard sources.contains(where: { $0.isLive }) else {
            return sources.contains(where: {
                if case .connecting = $0.state { return true }
                return false
            }) ? .connecting : .offline
        }
        if unknownSourceCount > 0 { return .partiallyUnavailable }
        if counts.total > 0 || hasNativeAlerts { return .active }
        return sources.contains(where: { !($0.activity?.snapshot.agents.isEmpty ?? true) })
            ? .idle : .empty
    }

    /// The actual app icon always leads; activity categories are independent,
    /// binary indicators in working, attention/native-alert, finished order.
    /// Finished does not imply success. Use native images, not text/emoji glyphs.
    public var menuBarSystemImages: [String] {
        var images = ["rectangle.3.group"]
        let counts = counts
        if counts.working > 0 { images.append("heart.fill") }
        if counts.attention > 0 || hasNativeAlerts { images.append("triangle.fill") }
        if counts.finished > 0 { images.append("checkmark") }
        return images
    }

    /// Unavailable-source counts are separate from the binary activity symbols.
    /// A question mark means unknown counts, never zero agents on that source.
    public var menuBarUnknownText: String {
        unknownSourceCount > 0 ? "? \(unknownSourceCount)" : ""
    }

    /// Numeric activity totals for the expanded menu, not the menu-bar label.
    public var menuBarText: String {
        guard !sources.isEmpty else { return "Workmux" }
        var text = "Workmux"
        if sources.contains(where: { $0.isLive }) {
            let counts = counts
            text = "⚠ \(counts.attention)  ♥ \(counts.working)  ✓ \(counts.finished)"
        }
        if unknownSourceCount > 0 { text += "  ? \(unknownSourceCount)" }
        return text
    }

    public var accessibilityLabel: String {
        guard !sources.isEmpty else { return "Workmux. No sources configured." }
        var descriptions = ["Workmux"]
        if sources.contains(where: { $0.isLive }) {
            let counts = counts
            descriptions.append(
                "\(counts.attention) \(counts.attention == 1 ? "agent needs" : "agents need") attention, "
                + "\(counts.working) working, \(counts.finished) finished")
        }
        if hasNativeAlerts { descriptions.append("Native window alerts present") }
        if unknownSourceCount > 0 {
            descriptions.append(
                "\(unknownSourceCount) \(unknownSourceCount == 1 ? "source has" : "sources have") unknown counts")
        }
        return descriptions.joined(separator: ". ") + ". " + summary
    }

    public var summary: String {
        switch state {
        case .noSources: return "No sources configured. Monitoring is not started."
        case .connecting: return "Connecting. Agent counts are unknown."
        case .offline: return "Sources are offline. Agent counts are unknown. Retrying automatically."
        case .partiallyUnavailable:
            return "Some sources are unavailable or connecting. Counts include live sources only."
        case .empty: return "No visible agents."
        case .idle: return "Only idle team members are visible."
        case .active: return hasNativeAlerts ? "Live activity." : "Live agent activity."
        }
    }
}

/// Context color is separate from state and from dimmed idle text.
public enum MenuContextTone: Equatable, Sendable {
    case amber
    case red
}

public struct MenuRowPresentation: Identifiable, Equatable, Sendable {
    public let row: ActivityRow

    public init(row: ActivityRow) {
        self.row = row
    }

    public var id: ActivityRowID { row.id }

    /// Blank titles are not useful labels. Keep nonblank Unicode text literal.
    public var title: String {
        if let title = nonblank(row.agent.title) { return title }
        if let window = nonblank(row.agent.windowName) { return window }
        return "Pane \(row.agent.paneID)"
    }

    public var locationLabel: String {
        if let paneIndex = row.agent.paneIndex {
            return "\(row.agent.windowIndex).\(paneIndex)"
        }
        return "\(row.agent.windowIndex) · \(row.agent.paneID)"
    }

    public var stateSymbol: String {
        switch row.agent.state {
        case .attention: return "⚠"
        case .working: return "♥"
        case .finished: return "✓"
        case .idle: return ""
        }
    }

    public var stateDescription: String {
        switch row.agent.state {
        case .attention: return "Needs attention"
        case .working: return "Working"
        case .finished: return "Finished"
        case .idle: return "Idle team member"
        }
    }

    public var isDimmed: Bool { row.agent.state == .idle }

    public var contextTone: MenuContextTone? {
        switch row.agent.contextPressure {
        case .warning: return .amber
        case .critical: return .red
        case nil: return nil
        }
    }

    public var contextSymbol: String { contextTone == nil ? "" : "!" }

    public var contextDescription: String? {
        switch contextTone {
        case .amber: return "Elevated context usage (50 to less than 65 percent)"
        case .red: return "High context usage (65 percent or higher)"
        case nil: return nil
        }
    }

    public var accessibilityLabel: String {
        let pane = row.agent.paneIndex.map { String($0) } ?? row.agent.paneID
        var label = "\(stateDescription). \(title). Window \(row.agent.windowIndex), pane \(pane)."
        if let contextDescription { label += " \(contextDescription)." }
        if row.agent.state == .finished { label += " Finished is not a success indicator." }
        return label
    }

    /// Full labels remain available when the visible row is truncated.
    public var helpText: String {
        var text = accessibilityLabel
        text += "\nSession: \(row.agent.sessionName)"
        text += "\nWindow: \(row.agent.windowName)"
        text += "\nPane: \(row.agent.paneID)"
        return text
    }

    private func nonblank(_ value: String?) -> String? {
        guard let value, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }
        return value
    }
}
