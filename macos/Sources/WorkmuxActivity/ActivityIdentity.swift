import Foundation

/// A tmux location. Labels and indexes never participate in identity.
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

/// Create a new value for each connection; never persist activity identities.
public struct SourceConnectionID: Hashable, Sendable {
    public let sourceID: String
    public let connectionID: UUID

    public init(sourceID: String, connectionID: UUID = UUID()) {
        self.sourceID = sourceID
        self.connectionID = connectionID
    }
}

public struct ActivityRowID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let location: ActivityLocation

    public init(source: SourceConnectionID, location: ActivityLocation) {
        self.source = source
        self.location = location
    }
}

public struct ActivitySessionID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let sessionID: String

    public init(source: SourceConnectionID, sessionID: String) {
        self.source = source
        self.sessionID = sessionID
    }
}

public struct ActivityPaneID: Hashable, Sendable {
    public let source: SourceConnectionID
    public let paneID: String

    public init(source: SourceConnectionID, paneID: String) {
        self.source = source
        self.paneID = paneID
    }
}
