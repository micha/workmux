import Foundation

/// A tmux pane location. Labels and indexes never participate in identity.
public struct ActivityLocation: Hashable, Sendable {
    public let sessionID: String
    public let windowID: String
    public let paneID: String

    public init(sessionID: String, windowID: String, paneID: String) {
        self.sessionID = sessionID
        self.windowID = windowID
        self.paneID = paneID
    }
}

/// Native alerts identify a window location, never a particular pane.
public struct ActivityAlertLocation: Hashable, Sendable {
    public let sessionID: String
    public let windowID: String

    public init(sessionID: String, windowID: String) {
        self.sessionID = sessionID
        self.windowID = windowID
    }
}

/// Create a new value for each connection; never persist activity identities.
public struct SourceConnectionID: Hashable, Sendable {
    public let sourceID: String
    public let connectionID: UUID

    public init(sourceID: String, connectionID: UUID = UUID()) {
        self.sourceID = sourceID
        self.connectionID = connectionID
    }
}

/// The server incarnation also scopes identity when a server changes on an
/// otherwise live connection. Mutable labels and indexes are deliberately absent.
public struct ActivityRowID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let serverID: String
    public let location: ActivityLocation

    public init(source: SourceConnectionID, serverID: String, location: ActivityLocation) {
        self.source = source
        self.serverID = serverID
        self.location = location
    }
}

public struct ActivityAlertRowID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let serverID: String
    public let location: ActivityAlertLocation

    public init(source: SourceConnectionID, serverID: String, location: ActivityAlertLocation) {
        self.source = source
        self.serverID = serverID
        self.location = location
    }
}

public struct ActivitySessionID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let serverID: String
    public let sessionID: String

    public init(source: SourceConnectionID, serverID: String, sessionID: String) {
        self.source = source
        self.serverID = serverID
        self.sessionID = sessionID
    }
}

public struct ActivityPaneID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let serverID: String
    public let paneID: String

    public init(source: SourceConnectionID, serverID: String, paneID: String) {
        self.source = source
        self.serverID = serverID
        self.paneID = paneID
    }
}
