import Darwin
import Foundation
import XCTest

/// Tests use private executable files and settings, never tmux or user files.
final class RuntimeTestHarness {
    let directory: URL
    let settingsURL: URL

    init() throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(
            "Workmux M6 \(UUID().uuidString) ;$()", isDirectory: true
        )
        settingsURL = directory.appendingPathComponent("sources.json")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    deinit { try? FileManager.default.removeItem(at: directory) }

    func file(_ name: String) -> URL { directory.appendingPathComponent(name) }

    func watcher(_ name: String, body: String) throws -> URL {
        let executable = file(name + " watcher ;$()")
        let pid = quote(file(name + ".pid").path)
        let log = quote(file(name + ".launches").path)
        let overlap = quote(file(name + ".overlap").path)
        let script = """
            #!/bin/sh
            set -eu
            if [ -f \(pid) ]; then
                previous=$(/bin/cat \(pid))
                if kill -0 "$previous" 2>/dev/null; then printf overlap > \(overlap); fi
            fi
            printf '%s\\n' "$$" > \(pid)
            printf '%s\\n' "$$" >> \(log)
            \(body)
            """ + "\n"
        try Data(script.utf8).write(to: executable)
        try FileManager.default.setAttributes([.posixPermissions: NSNumber(value: 0o700)], ofItemAtPath: executable.path)
        return executable
    }

    func source(_ id: String, executable: URL) -> [String: String] {
        ["id": id, "label": "Source " + id, "kind": "local", "executable": executable.path, "server": "default"]
    }

    func writeSources(_ sources: [[String: String]]) throws {
        let data = try JSONSerialization.data(withJSONObject: ["sources": sources], options: [.sortedKeys])
        try data.write(to: settingsURL, options: [.atomic])
    }

    func launches(_ name: String) throws -> [Int32] {
        try String(contentsOf: file(name + ".launches"), encoding: .utf8)
            .split(separator: "\n").map { Int32($0)! }
    }

    func assertReaped(_ name: String, file: StaticString = #filePath, line: UInt = #line) throws {
        for pid in try launches(name) {
            errno = 0
            XCTAssertEqual(Darwin.kill(pid, 0), -1, "Watcher \(pid) is still live", file: file, line: line)
            XCTAssertEqual(errno, ESRCH, "Watcher \(pid) was not reaped", file: file, line: line)
        }
    }

    func quote(_ text: String) -> String { "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'" }

    static func emit(_ bytes: Data) -> String {
        let encoded = bytes.map { byte in
            "\\0" + String(repeating: "0", count: 3 - String(byte, radix: 8).count) + String(byte, radix: 8)
        }.joined()
        return "printf '%b' '" + encoded + "'\n"
    }
}

func runtimeFixture(_ name: String) throws -> Data {
    let repository = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()
    return try Data(contentsOf: repository.appendingPathComponent("tests/fixtures/activity/" + name + ".json"))
}

@MainActor
func eventually(
    file: StaticString = #filePath, line: UInt = #line,
    _ predicate: @MainActor () -> Bool
) async -> Bool {
    let deadline = Date().addingTimeInterval(5)
    while Date() < deadline {
        if predicate() { return true }
        try? await Task.sleep(nanoseconds: 10_000_000)
    }
    XCTFail("Timed out waiting for private watcher state", file: file, line: line)
    return false
}
