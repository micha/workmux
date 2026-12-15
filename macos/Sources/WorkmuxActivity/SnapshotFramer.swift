import Foundation

/// Incremental LF framing. Keep one instance per child connection.
///
/// Bytes are buffered before UTF-8 decoding so reads may split a scalar. Errors
/// are terminal: discard this instance instead of resynchronizing a bad stream.
public struct SnapshotFramer: Sendable {
    private var partial = Data()
    private var failure: SnapshotError?
    private var finished = false

    public init() {}

    /// A malformed line rejects the entire read; no partial batch is returned.
    public mutating func append(_ bytes: Data) throws -> [ActivitySnapshot] {
        if let failure {
            throw failure
        }
        guard !finished else {
            failure = .streamFinished
            throw SnapshotError.streamFinished
        }
        var snapshots: [ActivitySnapshot] = []
        do {
            for byte in bytes {
                if byte == 10 {
                    snapshots.append(try SnapshotDecoder.decode(partial))
                    partial.removeAll(keepingCapacity: true)
                } else {
                    guard partial.count < SnapshotDecoder.maximumFrameBytes else {
                        throw SnapshotError.frameTooLarge
                    }
                    partial.append(byte)
                }
            }
            return snapshots
        } catch let error as SnapshotError {
            failure = error
            partial.removeAll(keepingCapacity: false)
            throw error
        } catch {
            failure = .invalidSnapshot
            partial.removeAll(keepingCapacity: false)
            throw SnapshotError.invalidSnapshot
        }
    }

    /// EOF is valid only between LF-terminated frames, including an empty stream.
    public mutating func finish() throws {
        if let failure {
            throw failure
        }
        guard partial.isEmpty else {
            failure = .incompleteFrame
            partial.removeAll(keepingCapacity: false)
            throw SnapshotError.incompleteFrame
        }
        finished = true
    }
}
