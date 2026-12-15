import Foundation

/// Activity states published by Workmux. Idle rows are verified team members.
public enum ActivityState: String, Codable, CaseIterable, Sendable {
    case attention
    case working
    case finished
    case idle
}

/// One visible location. Linked panes retain a separate row in each session.
public struct ActivityAgent: Decodable, Equatable, Sendable {
    public let sessionID: String
    public let sessionName: String
    public let windowID: String
    public let windowIndex: Int
    public let windowName: String
    public let paneID: String
    public let paneIndex: Int?
    public let title: String?
    public let state: ActivityState
    public let teamContext: Double?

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
        state: ActivityState,
        teamContext: Double?
    ) throws {
        guard Self.isID(sessionID, prefix: 36),
              Self.isID(windowID, prefix: 64),
              Self.isID(paneID, prefix: 37),
              windowIndex >= 0,
              paneIndex.map({ $0 >= 0 }) ?? true,
              teamContext.map({ $0.isFinite && $0 >= 0 }) ?? true else {
            throw SnapshotError.invalidSnapshot
        }
        self.sessionID = sessionID
        self.sessionName = Self.sanitized(sessionName)
        self.windowID = windowID
        self.windowIndex = windowIndex
        self.windowName = Self.sanitized(windowName)
        self.paneID = paneID
        self.paneIndex = paneIndex
        self.title = title.map(Self.sanitized)
        self.state = state
        self.teamContext = teamContext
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
        case state
        case teamContext = "team_context"
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        // Nullable values are required fields, not optional schema members.
        guard fields.contains(.paneIndex), fields.contains(.title),
              fields.contains(.teamContext) else {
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
            state: fields.decode(ActivityState.self, forKey: .state),
            teamContext: fields.decodeIfPresent(Double.self, forKey: .teamContext)
        )
    }

    private static func isID(_ value: String, prefix: UInt8) -> Bool {
        let bytes = value.utf8
        return bytes.first == prefix && bytes.count > 1
            && bytes.dropFirst().allSatisfy { (48...57).contains($0) }
    }

    private static func sanitized(_ value: String) -> String {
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

/// A complete version 1 replacement snapshot in producer order.
public struct ActivitySnapshot: Decodable, Equatable, Sendable {
    public let version: Int
    public let agents: [ActivityAgent]
    /// Visible native-alert window triangles, separate from agent states/counts.
    public let hasNativeAlerts: Bool

    public init(agents: [ActivityAgent], hasNativeAlerts: Bool = false) throws {
        var locations = Set<ActivityLocation>()
        for agent in agents {
            guard locations.insert(agent.location).inserted else {
                throw SnapshotError.duplicateLocation
            }
        }
        self.version = 1
        self.agents = agents
        self.hasNativeAlerts = hasNativeAlerts
    }

    private enum CodingKeys: String, CodingKey {
        case version
        case agents
        case hasNativeAlerts = "has_native_alerts"
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        let version = try fields.decode(Int.self, forKey: .version)
        guard version == 1 else {
            throw SnapshotError.unsupportedVersion(version)
        }
        try self.init(
            agents: fields.decode([ActivityAgent].self, forKey: .agents),
            hasNativeAlerts: fields.decode(Bool.self, forKey: .hasNativeAlerts))
    }
}
