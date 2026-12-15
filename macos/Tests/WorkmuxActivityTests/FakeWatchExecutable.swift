import Foundation
@testable import WorkmuxActivity

/// Private, disposable executables: no tmux, installed Workmux or user settings.
/// A shell is used only to implement test children, never by the transport.
final class FakeWatchExecutable {
    let directory: URL
    let executableURL: URL

    init(body: String) throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(
            "Workmux M5 \(UUID().uuidString) ;$()", isDirectory: true
        )
        executableURL = directory.appendingPathComponent("fake watcher ;$()")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        do {
            let script = "#!/bin/sh\nset -eu\nprintf '%s\\n' \"$$\" > \"$WM_TEST_DIRECTORY/pid\"\n" + body + "\n"
            try Data(script.utf8).write(to: executableURL)
            try FileManager.default.setAttributes(
                [.posixPermissions: NSNumber(value: 0o700)], ofItemAtPath: executableURL.path
            )
        } catch {
            try? FileManager.default.removeItem(at: directory)
            throw error
        }
    }

    deinit {
        try? FileManager.default.removeItem(at: directory)
    }

    func command(
        selector: ActivityWatchCommand.Selector = .server("workmux"),
        extraEnvironment: [String: String] = [:]
    ) throws -> ActivityWatchCommand {
        var environment = [
            "PATH": "/chosen GUI tools/bin:/usr/bin:/bin",
            "WM_TEST_DIRECTORY": directory.path
        ]
        environment.merge(extraEnvironment) { _, replacement in replacement }
        return try ActivityWatchCommand(
            executableURL: executableURL, selector: selector, environment: environment
        )
    }

    /// POSIX printf %b accepts \0ddd octal escapes. Encode bytes, not scalars,
    /// so fixture Unicode and deliberately fragmented UTF-8 survive unchanged.
    static func emit(_ bytes: Data, toStderr: Bool = false) -> String {
        let encoded = bytes.map { "\\0" + String(repeating: "0", count: 3 - String($0, radix: 8).count)
            + String($0, radix: 8) }.joined()
        return "printf '%b' '" + encoded + "'" + (toStderr ? " >&2" : "") + "\n"
    }
}

final class TerminationRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: LocalWatchTermination?

    func set(_ result: LocalWatchTermination) {
        lock.lock()
        storage = result
        lock.unlock()
    }

    var value: LocalWatchTermination? {
        lock.lock()
        defer { lock.unlock() }
        return storage
    }
}

/// Test callbacks arrive on the transport's serial background queue.
final class SnapshotRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [ActivitySnapshot] = []
    private var mainThreadCallback = false
    private var activeCallback = false
    private var overlappingCallbacks = false

    func append(_ snapshot: ActivitySnapshot) {
        lock.lock()
        if activeCallback { overlappingCallbacks = true }
        activeCallback = true
        mainThreadCallback = mainThreadCallback || Thread.isMainThread
        storage.append(snapshot)
        lock.unlock()
        // Briefly make overlapping invocation observable without blocking launch.
        Thread.sleep(forTimeInterval: 0.001)
        lock.lock()
        activeCallback = false
        lock.unlock()
    }

    var snapshots: [ActivitySnapshot] {
        lock.lock()
        defer { lock.unlock() }
        return storage
    }

    var callbacksWereSerialAndOffMain: Bool {
        lock.lock()
        defer { lock.unlock() }
        return !mainThreadCallback && !overlappingCallbacks
    }
}
