import Foundation

/// Connection lifecycle is independent of activity and presentation. Only a
/// live connection contributes data; every other state has unknown counts.
public enum SourceState: Equatable, Sendable {
    case connecting
    case live(SourceActivity)
    case retrying(SourceFailure, retryAt: Duration)
    case intervention(SourceFailure)
}

/// Payload-free failure facts and a user corrective action. Recovery is not
/// retry policy: for example, a launch failure can retry while offering Edit.
public struct SourceFailure: Equatable, Sendable {
    public enum Reason: Equatable, Sendable {
        case launchFailed
        case workmuxNotFound
        case tmuxNotFound
        case lookupFailed
        case decodingFailed
        case unsupportedVersion
        case timedOut
        case endOfFile
        case exited(status: Int32)
        case signalled(signal: Int32)
        case readFailed(stream: LocalWatchTermination.Stream, code: Int32)
        case cancelled
    }

    public enum Recovery: Equatable, Sendable {
        case retry
        case edit
        case update
    }

    public let reason: Reason
    public let recovery: Recovery

    public init(reason: Reason, recovery: Recovery) {
        self.reason = reason
        self.recovery = recovery
    }
}
