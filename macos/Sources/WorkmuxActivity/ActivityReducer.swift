import Foundation

/// Context pressure is independent of activity and does not affect counts.
public enum ContextPressure: Equatable, Sendable {
    case warning
    case critical

    public static func classify(_ percentage: Double?) -> ContextPressure? {
        guard let percentage, percentage.isFinite else { return nil }
        if percentage >= 65 { return .critical }
        if percentage >= 50 { return .warning }
        return nil
    }
}

extension ActivityAgent {
    public var contextPressure: ContextPressure? {
        ContextPressure.classify(teamContext)
    }
}

public struct ActivityCounts: Equatable, Sendable {
    public let attention: Int
    public let working: Int
    public let finished: Int

    public init(attention: Int = 0, working: Int = 0, finished: Int = 0) {
        self.attention = attention
        self.working = working
        self.finished = finished
    }

    public var total: Int { attention + working + finished }
}

public struct ActivityRow: Identifiable, Equatable, Sendable {
    public let id: ActivityRowID
    public let agent: ActivityAgent
}

public struct ActivityAlertRow: Identifiable, Equatable, Sendable {
    public let id: ActivityAlertRowID
    public let alert: ActivityAlert
}

public struct ActivitySession: Identifiable, Equatable, Sendable {
    public let id: ActivitySessionID
    public let name: String
    public let rows: [ActivityRow]
}

/// One complete source snapshot. Rows retain the producer's sidebar order.
public struct SourceActivity: Identifiable, Equatable, Sendable {
    public let id: SourceConnectionID
    public let snapshot: ActivitySnapshot

    public init(id: SourceConnectionID, snapshot: ActivitySnapshot) {
        self.id = id
        self.snapshot = snapshot
    }

    /// Render the host's projection, not a second interpretation of its facts.
    public var rows: [ActivityRow] {
        snapshot.agents.filter { $0.state != nil }.map(row)
    }

    /// Stale reports explain publisher health without making a source unknown.
    /// A verified idle team member can occur in both rows and diagnostics.
    public var diagnostics: [ActivityRow] {
        snapshot.agents.filter { $0.health == .stale }.map(row)
    }

    /// Masked alerts remain in snapshot.alerts, but never add a visible triangle.
    public var alerts: [ActivityAlertRow] {
        snapshot.alerts.filter(\.visible).map {
            ActivityAlertRow(
                id: ActivityAlertRowID(source: id, serverID: snapshot.serverID, location: $0.location),
                alert: $0)
        }
    }

    private func row(_ agent: ActivityAgent) -> ActivityRow {
        ActivityRow(
            id: ActivityRowID(source: id, serverID: snapshot.serverID, location: agent.location),
            agent: agent)
    }

    /// Group locations by session without sorting mutable names or indexes.
    public var sessions: [ActivitySession] {
        var order: [String] = []
        var names: [String: String] = [:]
        var grouped: [String: [ActivityRow]] = [:]
        for row in rows {
            let sessionID = row.agent.sessionID
            if grouped[sessionID] == nil {
                order.append(sessionID)
                names[sessionID] = row.agent.sessionName
            }
            grouped[sessionID, default: []].append(row)
        }
        return order.map {
            ActivitySession(
                id: ActivitySessionID(source: id, serverID: snapshot.serverID, sessionID: $0),
                name: names[$0]!,
                rows: grouped[$0]!
            )
        }
    }

    /// Linked locations count once per pane, using the strongest live state.
    public var counts: ActivityCounts {
        var states: [ActivityPaneID: ActivityState] = [:]
        for agent in snapshot.agents {
            guard let state = agent.state else { continue }
            let pane = ActivityPaneID(source: id, serverID: snapshot.serverID, paneID: agent.paneID)
            if let previous = states[pane], previous.priority >= state.priority {
                continue
            }
            states[pane] = state
        }
        var attention = 0
        var working = 0
        var finished = 0
        for state in states.values {
            switch state {
            case .attention: attention += 1
            case .working: working += 1
            case .finished: finished += 1
            case .idle: break
            }
        }
        return ActivityCounts(attention: attention, working: working, finished: finished)
    }
}

extension ActivityState {
    fileprivate var priority: Int {
        switch self {
        case .attention: return 3
        case .working: return 2
        case .finished: return 1
        case .idle: return 0
        }
    }
}

/// A pure value reducer, with one current connection per configured source ID.
/// Connection lifecycle, freshness and rejection of late callbacks belong to the
/// caller. Remove unavailable sources here so they cannot contribute live counts.
public struct ActivityReducer: Equatable, Sendable {
    public private(set) var sources: [SourceActivity] = []

    public init() {}

    /// Replace the whole source atomically, including transitions to empty.
    public mutating func replace(_ snapshot: ActivitySnapshot, for source: SourceConnectionID) {
        let replacement = SourceActivity(id: source, snapshot: snapshot)
        if let index = sources.firstIndex(where: { $0.id.sourceID == source.sourceID }) {
            sources[index] = replacement
        } else {
            sources.append(replacement)
        }
    }

    public mutating func remove(sourceID: String) {
        sources.removeAll { $0.id.sourceID == sourceID }
    }

    public var counts: ActivityCounts {
        let counts = sources.map(\.counts)
        return ActivityCounts(
            attention: counts.reduce(0) { $0 + $1.attention },
            working: counts.reduce(0) { $0 + $1.working },
            finished: counts.reduce(0) { $0 + $1.finished }
        )
    }
}
