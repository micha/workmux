import Foundation

/// Errors deliberately omit wire payloads, which can contain sensitive labels.
public enum SnapshotError: Error, Equatable, Sendable {
    case frameTooLarge
    case invalidUTF8
    case invalidSnapshot
    case unsupportedVersion(Int)
    case duplicateLocation
    case incompleteFrame
    case streamFinished
}

/// Decodes a single compact UTF-8 snapshot, with or without its terminating LF.
public enum SnapshotDecoder {
    public static let maximumFrameBytes = 4 * 1024 * 1024

    public static func decode(_ frame: Data) throws -> ActivitySnapshot {
        let payload = frame.last == 10 ? frame.dropLast() : frame[...]
        guard payload.count <= maximumFrameBytes else {
            throw SnapshotError.frameTooLarge
        }
        guard !payload.contains(10) else {
            throw SnapshotError.invalidSnapshot
        }
        guard String(data: payload, encoding: .utf8) != nil else {
            throw SnapshotError.invalidUTF8
        }
        // JSONDecoder auto-detects UTF-16/32. Their ASCII syntax contains NUL
        // bytes, which are never legal unescaped UTF-8 JSON characters.
        guard !payload.contains(0) else {
            throw SnapshotError.invalidSnapshot
        }
        do {
            return try JSONDecoder().decode(ActivitySnapshot.self, from: payload)
        } catch let error as SnapshotError {
            throw error
        } catch {
            throw SnapshotError.invalidSnapshot
        }
    }
}
