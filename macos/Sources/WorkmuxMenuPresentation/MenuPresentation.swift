import Foundation
import WorkmuxActivity

/// One configured source, in configuration order. Supervision alone determines
/// connection state; presentation never starts work or infers retry policy.
public struct MenuSource: Identifiable, Equatable, Sendable {
    public let id: String
    public let label: String
    public let state: SourceState

    public init(id: String, label: String, state: SourceState) {
        self.id = id
        self.label = label
        self.state = state
    }

    public var activity: SourceActivity? {
        guard case let .live(activity) = state else { return nil }
        return activity
    }

    public var isLive: Bool { activity != nil }
    public var counts: ActivityCounts { activity?.counts ?? ActivityCounts() }

    public var failure: SourceFailure? {
        switch state {
        case .retrying(let failure, _), .intervention(let failure): return failure
        case .connecting, .live: return nil
        }
    }

    public var statusDescription: String {
        switch state {
        case .connecting: return "Connecting… — counts unknown"
        case .live: return "Live"
        case .retrying: return "Reconnecting… — counts unknown"
        case .intervention: return "Needs attention — counts unknown"
        }
    }

    public var failureDescription: String? {
        guard let failure else { return nil }
        switch failure.reason {
        case .launchFailed: return "Unable to launch watcher. Check the Workmux executable."
        case .workmuxNotFound: return "Workmux not found on the source. Check the executable path."
        case .tmuxNotFound: return "tmux not found on the source. Install tmux or correct its PATH."
        case .lookupFailed: return "Tool lookup failed. Check the connection and source settings."
        case .decodingFailed: return "Invalid activity data received."
        case .unsupportedVersion: return "Incompatible activity version. Update Workmux on the source and this app."
        case .timedOut: return "The source did not respond in time."
        case .endOfFile: return "The activity stream closed."
        case .exited(let status): return "Watcher exited (status \(status))."
        case .signalled(let signal): return "Watcher stopped (signal \(signal))."
        case .readFailed: return "Unable to read the activity stream."
        case .cancelled: return "Monitoring stopped."
        }
    }

    public var recoveryAction: SourceFailure.Recovery? { failure?.recovery }
    public var recoveryActionTitle: String? {
        switch recoveryAction {
        case .retry: return "Retry Now"
        case .edit: return "Edit Source…"
        case .update: return "Review Source…"
        case nil: return nil
        }
    }
    public var canRetry: Bool { !isLive }

    /// The two wire arrays each preserve host order. Merge their located rows
    /// by session name and window index, retaining agent order within a window.
    /// Hidden settlements are not rows; hidden stale reports remain diagnostics.
    public var sessions: [MenuSessionPresentation] {
        guard let activity else { return [] }
        let agents = activity.rows.map(MenuSessionEntry.agentRow)
        let diagnostics = activity.diagnostics.filter { $0.agent.state == nil }
            .map(MenuSessionEntry.diagnosticRow)
        let alerts = activity.alerts.map(MenuSessionEntry.alertRow)
        var order: [String] = []
        var names: [String: String] = [:]
        var grouped: [String: [MenuSessionEntry]] = [:]
        for entry in agents + diagnostics + alerts {
            if grouped[entry.sessionID] == nil {
                order.append(entry.sessionID)
                names[entry.sessionID] = entry.sessionName
            }
            grouped[entry.sessionID, default: []].append(entry)
        }
        // UTF-8 lexicographic order matches literal Unicode scalar order,
        // without locale collation or normalization of the producer's labels.
        order = order.enumerated().sorted {
            let left = names[$0.element]!, right = names[$1.element]!
            if left.utf8.elementsEqual(right.utf8) { return $0.offset < $1.offset }
            return left.utf8.lexicographicallyPrecedes(right.utf8)
        }.map(\.element)
        return order.map { sessionID in
            let entries = grouped[sessionID]!.enumerated().sorted {
                if $0.element.windowIndex != $1.element.windowIndex {
                    return $0.element.windowIndex < $1.element.windowIndex
                }
                // A native alert follows all agents at its window location.
                if $0.element.isAlert != $1.element.isAlert { return !$0.element.isAlert }
                return $0.offset < $1.offset
            }.map(\.element)
            return MenuSessionPresentation(
                id: ActivitySessionID(source: activity.id, serverID: activity.snapshot.serverID, sessionID: sessionID),
                name: names[sessionID]!, entries: entries)
        }
    }
}

public struct MenuSessionPresentation: Identifiable, Equatable, Sendable {
    public let id: ActivitySessionID
    public let name: String
    public let entries: [MenuSessionEntry]

    public var rows: [ActivityRow] {
        entries.compactMap { if case .agent(let row) = $0 { return row.row }; return nil }
    }
    public var alerts: [ActivityAlertRow] {
        entries.compactMap { if case .alert(let row) = $0 { return row.row }; return nil }
    }
    public var diagnostics: [ActivityRow] {
        entries.compactMap { if case .diagnostic(let row) = $0 { return row.row }; return nil }
    }
}

public enum MenuSessionEntry: Identifiable, Equatable, Sendable {
    case agent(MenuRowPresentation)
    case alert(MenuAlertPresentation)
    case diagnostic(MenuRowPresentation)

    public enum ID: Hashable, Sendable {
        case agent(ActivityRowID)
        case alert(ActivityAlertRowID)
        case diagnostic(ActivityRowID)
    }
    public var id: ID {
        switch self {
        case .agent(let row): return .agent(row.id)
        case .alert(let row): return .alert(row.id)
        case .diagnostic(let row): return .diagnostic(row.id)
        }
    }

    fileprivate static func agentRow(_ row: ActivityRow) -> Self { .agent(MenuRowPresentation(row: row)) }
    fileprivate static func diagnosticRow(_ row: ActivityRow) -> Self { .diagnostic(MenuRowPresentation(row: row)) }
    fileprivate static func alertRow(_ row: ActivityAlertRow) -> Self { .alert(MenuAlertPresentation(row: row)) }
    fileprivate var sessionID: String {
        switch self {
        case .agent(let row), .diagnostic(let row): return row.row.agent.sessionID
        case .alert(let row): return row.row.alert.sessionID
        }
    }
    fileprivate var sessionName: String {
        switch self {
        case .agent(let row), .diagnostic(let row): return row.row.agent.sessionName
        case .alert(let row): return row.row.alert.sessionName
        }
    }
    fileprivate var windowIndex: Int {
        switch self {
        case .agent(let row), .diagnostic(let row): return row.row.agent.windowIndex
        case .alert(let row): return row.row.alert.windowIndex
        }
    }
    fileprivate var isAlert: Bool { if case .alert = self { return true }; return false }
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
    /// Payload-free settings feedback never replaces healthy source activity.
    public let notice: String?

    public init(sources: [MenuSource] = [], notice: String? = nil) {
        self.sources = sources
        self.notice = notice
    }

    public var counts: ActivityCounts {
        sources.reduce(ActivityCounts()) { total, source in
            let current = source.counts
            return ActivityCounts(attention: total.attention + current.attention,
                                  working: total.working + current.working,
                                  finished: total.finished + current.finished)
        }
    }
    public var unknownSourceCount: Int { sources.filter { !$0.isLive }.count }
    public var windowAlertCount: Int { sources.reduce(0) { $0 + ($1.activity?.alerts.count ?? 0) } }
    public var stalePublisherCount: Int {
        sources.reduce(0) { total, source in
            total + Set(source.activity?.diagnostics.map { $0.agent.paneID } ?? []).count
        }
    }

    /// Glyph presence follows every visible category, not the strongest state
    /// used for unique-pane counts, and never the presence of a masked alert.
    public var activityGlyphs: String {
        let rows = sources.flatMap { $0.activity?.rows ?? [] }
        var symbols: [String] = []
        if rows.contains(where: { $0.agent.state == .working }) { symbols.append("♥") }
        if rows.contains(where: { $0.agent.state == .attention }) || windowAlertCount > 0 { symbols.append("▲") }
        if rows.contains(where: { $0.agent.state == .finished }) { symbols.append("✓") }
        return symbols.joined(separator: " ")
    }

    /// The view always supplies the app icon, including when this text is empty.
    public var menuBarText: String {
        [activityGlyphs, unknownSourceCount > 0 ? "? \(unknownSourceCount)" : ""]
            .filter { !$0.isEmpty }.joined(separator: " ")
    }

    public var state: MenuPresentationState {
        guard !sources.isEmpty else { return .noSources }
        guard sources.contains(where: \.isLive) else {
            return sources.contains(where: {
                if case .connecting = $0.state { return true }; return false
            }) ? .connecting : .offline
        }
        if unknownSourceCount > 0 { return .partiallyUnavailable }
        if !activityGlyphs.isEmpty { return .active }
        return sources.contains(where: { !($0.activity?.rows.isEmpty ?? true) }) ? .idle : .empty
    }

    public var countsDescription: String {
        guard sources.contains(where: \.isLive) else {
            return sources.isEmpty ? "No sources configured" : "Agent counts unknown"
        }
        let counts = counts
        return "\(counts.working) working · \(counts.attention) needs attention · \(counts.finished) finished"
    }

    public var accessibilityLabel: String {
        guard !sources.isEmpty else { return "Workmux. No sources configured." }
        var descriptions = ["Workmux"]
        if sources.contains(where: \.isLive) {
            let counts = counts
            descriptions.append("\(counts.attention) \(counts.attention == 1 ? "agent needs" : "agents need") attention, "
                                + "\(counts.working) working, \(counts.finished) finished")
            if windowAlertCount > 0 {
                descriptions.append("\(windowAlertCount) native window \(windowAlertCount == 1 ? "alert" : "alerts")")
            }
            if stalePublisherCount > 0 {
                descriptions.append("\(stalePublisherCount) stale publisher \(stalePublisherCount == 1 ? "report" : "reports")")
            }
        }
        if unknownSourceCount > 0 {
            descriptions.append("\(unknownSourceCount) \(unknownSourceCount == 1 ? "source has" : "sources have") unknown counts")
        }
        return descriptions.joined(separator: ". ") + ". " + summary
    }

    public var summary: String {
        switch state {
        case .noSources: return "No sources configured. Monitoring is not started."
        case .connecting: return "Connecting. Agent counts are unknown."
        case .offline: return "Sources are unavailable. Agent counts are unknown."
        case .partiallyUnavailable: return "Some sources are unavailable or connecting. Counts include live sources only."
        case .empty: return stalePublisherCount > 0 ? "No live agent activity. Stale publisher reports are shown below." : "No visible activity."
        case .idle: return "Only idle team members are visible."
        case .active: return "Live activity."
        }
    }
}

public enum MenuActivityTone: Equatable, Sendable {
    case amber
    case red
    case green
}

public enum MenuContextTone: Equatable, Sendable {
    case amber
    case red
}

public struct MenuRowPresentation: Identifiable, Equatable, Sendable {
    public let row: ActivityRow
    public init(row: ActivityRow) { self.row = row }
    public var id: ActivityRowID { row.id }

    public var title: String {
        if let title = nonblank(row.agent.title) { return title }
        if let window = nonblank(row.agent.windowName) { return window }
        return "Pane \(row.agent.paneID)"
    }
    public var locationLabel: String {
        if let paneIndex = row.agent.paneIndex { return "\(row.agent.windowIndex).\(paneIndex)" }
        return "\(row.agent.windowIndex) · \(row.agent.paneID)"
    }
    public var stateSymbol: String {
        switch row.agent.state {
        case .attention: return "▲"
        case .working: return "♥"
        case .finished: return "✓"
        case .idle, nil: return ""
        }
    }
    public var stateDescription: String {
        switch row.agent.state {
        case .attention: return "Needs attention"
        case .working: return "Working"
        case .finished: return "Finished"
        case .idle: return "Idle team member"
        case nil: return row.agent.health == .stale ? "Stale publisher report" : "Hidden report"
        }
    }
    public var activityTone: MenuActivityTone? {
        switch row.agent.state {
        case .attention: return .red
        case .finished: return .green
        case .working, .idle, nil: return nil
        }
    }
    public var isDimmed: Bool { row.agent.state == .idle }
    public var publisherDescription: String? {
        row.agent.health == .stale ? "Publisher report expired; not counted as live work." : nil
    }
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
        if let publisherDescription { label += " \(publisherDescription)" }
        if let contextDescription { label += " \(contextDescription)." }
        return label
    }
    public var helpText: String {
        accessibilityLabel + "\nSession: \(row.agent.sessionName)\nWindow: \(row.agent.windowName)\nPane: \(row.agent.paneID)"
    }
}

public struct MenuAlertPresentation: Identifiable, Equatable, Sendable {
    public let row: ActivityAlertRow
    public init(row: ActivityAlertRow) { self.row = row }
    public var id: ActivityAlertRowID { row.id }
    public var title: String { nonblank(row.alert.windowName) ?? "Window \(row.alert.windowID)" }
    public var locationLabel: String { "Window \(row.alert.windowIndex)" }
    public var stateSymbol: String { "▲" }
    public var activityTone: MenuActivityTone { .amber }
    public var accessibilityLabel: String { "Native window alert. \(title). \(locationLabel)." }
    public var helpText: String { accessibilityLabel + "\nSession: \(row.alert.sessionName)\nWindow: \(row.alert.windowID)" }
}

private func nonblank(_ value: String?) -> String? {
    guard let value, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return value
}
