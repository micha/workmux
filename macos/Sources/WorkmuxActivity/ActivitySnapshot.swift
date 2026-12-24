import Foundation

/// Host-projected sidebar states. A nil state has no visible activity row.
public enum ActivityState: String, Codable, CaseIterable, Sendable {
    case attention
    case working
    case finished
    case idle
}

public enum ActivityPhase: String, Codable, CaseIterable, Sendable {
    case working
    case waiting
    case idle
}

public enum ActivitySettlement: String, Codable, CaseIterable, Sendable {
    case completed
    case error
    case interrupted
}

public enum ActivityHealth: String, Codable, CaseIterable, Sendable {
    case current
    case stale
    case manual
}

/// Only verified team members have a role, independently of their report.
public enum ActivityRole: String, Codable, CaseIterable, Sendable {
    case lead
    case teammate1
    case teammate2
}

/// One reported or verified-team location, including hidden and stale reports.
/// Linked panes retain a separate record at every managed session location.
public struct ActivityAgent: Decodable, Equatable, Sendable {
    public let sessionID: String
    public let sessionName: String
    public let windowID: String
    public let windowIndex: Int
    public let windowName: String
    public let paneID: String
    public let paneIndex: Int?
    public let title: String?
    public let phase: ActivityPhase
    public let settlement: ActivitySettlement?
    public let health: ActivityHealth?
    public let role: ActivityRole?
    public let teamContext: Double?
    public let state: ActivityState?

    public var location: ActivityLocation {
        ActivityLocation(sessionID: sessionID, windowID: windowID, paneID: paneID)
    }

    public init(
        sessionID: String,
        sessionName: String,
        windowID: String,
        windowIndex: Int,
        windowName: String,
        paneID: String,
        paneIndex: Int?,
        title: String?,
        phase: ActivityPhase,
        settlement: ActivitySettlement?,
        health: ActivityHealth?,
        role: ActivityRole?,
        teamContext: Double?,
        state: ActivityState?
    ) throws {
        guard ActivityWire.isID(sessionID, prefix: 36),
              ActivityWire.isID(windowID, prefix: 64),
              ActivityWire.isID(paneID, prefix: 37),
              windowIndex >= 0,
              paneIndex.map({ $0 >= 0 }) ?? true,
              teamContext.map({ $0.isFinite && $0 >= 0 }) ?? true,
              phase == .idle || settlement == nil,
              role != nil || teamContext == nil,
              health != nil || role != nil,
              Self.hasConsistentFacts(phase: phase, settlement: settlement,
                                      health: health, role: role, state: state) else {
            throw SnapshotError.invalidSnapshot
        }
        self.sessionID = sessionID
        self.sessionName = ActivityWire.sanitized(sessionName)
        self.windowID = windowID
        self.windowIndex = windowIndex
        self.windowName = ActivityWire.sanitized(windowName)
        self.paneID = paneID
        self.paneIndex = paneIndex
        self.title = title.map(ActivityWire.sanitized)
        self.phase = phase
        self.settlement = settlement
        self.health = health
        self.role = role
        self.teamContext = teamContext
        self.state = state
    }

    /// Check only necessary local preconditions. In particular, valid facts do
    /// not require a visible row: host visibility and native alerts stay opaque.
    private static func hasConsistentFacts(
        phase: ActivityPhase,
        settlement: ActivitySettlement?,
        health: ActivityHealth?,
        role: ActivityRole?,
        state: ActivityState?
    ) -> Bool {
        if health == nil && (phase != .idle || settlement != nil) { return false }
        if health == .stale {
            guard phase != .idle,
                  state == nil || (role != nil && state == .idle) else { return false }
        }
        let currentReport = health == .current || health == .manual
        switch state {
        case nil:
            return true
        case .idle:
            return role != nil && (phase == .idle || health == .stale)
        case .working:
            return currentReport && phase == .working
        case .finished:
            return currentReport && phase == .idle && settlement == .completed
        case .attention:
            return currentReport && (phase == .waiting
                || (phase == .idle && (settlement == .error || settlement == .interrupted)))
        }
    }

    private enum CodingKeys: String, CodingKey {
        case sessionID = "session_id"
        case sessionName = "session_name"
        case windowID = "window_id"
        case windowIndex = "window_index"
        case windowName = "window_name"
        case paneID = "pane_id"
        case paneIndex = "pane_index"
        case title
        case phase
        case settlement
        case health
        case role
        case teamContext = "team_context"
        case state
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        // Null is a value, not permission to omit a member of the schema.
        guard fields.contains(.paneIndex), fields.contains(.title),
              fields.contains(.settlement), fields.contains(.health),
              fields.contains(.role), fields.contains(.teamContext),
              fields.contains(.state) else {
            throw SnapshotError.invalidSnapshot
        }
        try self.init(
            sessionID: fields.decode(String.self, forKey: .sessionID),
            sessionName: fields.decode(String.self, forKey: .sessionName),
            windowID: fields.decode(String.self, forKey: .windowID),
            windowIndex: fields.decode(Int.self, forKey: .windowIndex),
            windowName: fields.decode(String.self, forKey: .windowName),
            paneID: fields.decode(String.self, forKey: .paneID),
            paneIndex: fields.decodeIfPresent(Int.self, forKey: .paneIndex),
            title: fields.decodeIfPresent(String.self, forKey: .title),
            phase: fields.decode(ActivityPhase.self, forKey: .phase),
            settlement: fields.decodeIfPresent(ActivitySettlement.self, forKey: .settlement),
            health: fields.decodeIfPresent(ActivityHealth.self, forKey: .health),
            role: fields.decodeIfPresent(ActivityRole.self, forKey: .role),
            teamContext: fields.decodeIfPresent(Double.self, forKey: .teamContext),
            state: fields.decodeIfPresent(ActivityState.self, forKey: .state)
        )
    }
}

/// A native window alert. Visibility is supplied by the host, not inferred from
/// an agent's phase or settlement. Masked alerts remain present with false.
public struct ActivityAlert: Decodable, Equatable, Sendable {
    public let sessionID: String
    public let sessionName: String
    public let windowID: String
    public let windowIndex: Int
    public let windowName: String
    public let visible: Bool

    public var location: ActivityAlertLocation {
        ActivityAlertLocation(sessionID: sessionID, windowID: windowID)
    }

    public init(
        sessionID: String,
        sessionName: String,
        windowID: String,
        windowIndex: Int,
        windowName: String,
        visible: Bool
    ) throws {
        guard ActivityWire.isID(sessionID, prefix: 36),
              ActivityWire.isID(windowID, prefix: 64),
              windowIndex >= 0 else {
            throw SnapshotError.invalidSnapshot
        }
        self.sessionID = sessionID
        self.sessionName = ActivityWire.sanitized(sessionName)
        self.windowID = windowID
        self.windowIndex = windowIndex
        self.windowName = ActivityWire.sanitized(windowName)
        self.visible = visible
    }

    private enum CodingKeys: String, CodingKey {
        case sessionID = "session_id"
        case sessionName = "session_name"
        case windowID = "window_id"
        case windowIndex = "window_index"
        case windowName = "window_name"
        case visible
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        try self.init(
            sessionID: fields.decode(String.self, forKey: .sessionID),
            sessionName: fields.decode(String.self, forKey: .sessionName),
            windowID: fields.decode(String.self, forKey: .windowID),
            windowIndex: fields.decode(Int.self, forKey: .windowIndex),
            windowName: fields.decode(String.self, forKey: .windowName),
            visible: fields.decode(Bool.self, forKey: .visible)
        )
    }
}

/// A complete version 2 replacement snapshot in host order.
public struct ActivitySnapshot: Decodable, Equatable, Sendable {
    public let version: Int
    public let serverID: String
    public let agents: [ActivityAgent]
    public let alerts: [ActivityAlert]

    public init(serverID: String, agents: [ActivityAgent], alerts: [ActivityAlert]) throws {
        guard !serverID.isEmpty else {
            throw SnapshotError.invalidSnapshot
        }
        var agentLocations = Set<ActivityLocation>()
        for agent in agents {
            guard agentLocations.insert(agent.location).inserted else {
                throw SnapshotError.duplicateLocation
            }
        }
        var alertLocations = Set<ActivityAlertLocation>()
        for alert in alerts {
            guard alertLocations.insert(alert.location).inserted else {
                throw SnapshotError.duplicateLocation
            }
        }
        self.version = 2
        self.serverID = serverID
        self.agents = agents
        self.alerts = alerts
    }

    private enum CodingKeys: String, CodingKey {
        case version
        case serverID = "server_id"
        case agents
        case alerts
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        let version = try fields.decode(Int.self, forKey: .version)
        // Identify an incompatible producer before inspecting its body.
        guard version == 2 else {
            throw SnapshotError.unsupportedVersion(version)
        }
        try self.init(
            serverID: fields.decode(String.self, forKey: .serverID),
            agents: fields.decode([ActivityAgent].self, forKey: .agents),
            alerts: fields.decode([ActivityAlert].self, forKey: .alerts)
        )
    }
}

private enum ActivityWire {
    static func isID(_ value: String, prefix: UInt8) -> Bool {
        let bytes = value.utf8
        return bytes.first == prefix && bytes.count > 1
            && bytes.dropFirst().allSatisfy { (48...57).contains($0) }
    }

    static func sanitized(_ value: String) -> String {
        var result = String.UnicodeScalarView()
        for scalar in value.unicodeScalars {
            switch scalar.value {
            case 0...31, 127...159:
                result.append(" ")
            default:
                result.append(scalar)
            }
        }
        return String(result)
    }
}
