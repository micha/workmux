import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class LocalSettingsStoreTests: XCTestCase {
    func testMissingAndExplicitEmptySettingsDoNotInventSourcesOrWrite() throws {
        let fixture = try SettingsFixture()
        XCTAssertEqual(try fixture.store.load().sources, [])
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.url.path))
        try fixture.write(["sources": []])
        XCTAssertEqual(try fixture.store.load().sources, [])
    }

    func testFixedArgvAbsolutePathsAndCustomGUIPath() throws {
        let fixture = try SettingsFixture(environment: [
            "HOME": "/private/test home", "PATH": "/do/not/inherit", "TMUX": "ignored", "TMUX_PANE": "%1"
        ])
        var entry = fixture.entry
        entry["executable"] = "/private/tools with spaces/workmux ;$(not-a-shell)"
        entry["server"] = "-server ;$(literal)"
        entry["tmuxDirectory"] = "/private/custom tools ;$/bin"
        try fixture.write(["sources": [entry]])
        let source = try XCTUnwrap(fixture.store.load().sources.first)
        XCTAssertEqual(source.id, "mac")
        XCTAssertEqual(source.label, "Mac")
        XCTAssertEqual(source.kind, .local)
        XCTAssertEqual(source.command.executableURL.path, entry["executable"])
        XCTAssertEqual(source.command.arguments, ["--server=-server ;$(literal)", "agent", "watch", "--json"])
        XCTAssertEqual(source.command.environment["PATH"], "/private/custom tools ;$/bin:" + LocalSettingsStore.guiPath)
        XCTAssertEqual(source.command.environment["HOME"], "/private/test home")
        XCTAssertNil(source.command.environment["TMUX"])
        XCTAssertNil(source.command.environment["TMUX_PANE"])
    }

    func testSocketSelectorAndDeterministicBaselinePath() throws {
        let fixture = try SettingsFixture()
        var entry = fixture.entry
        entry.removeValue(forKey: "server")
        entry["socket"] = "/private/a socket ;$/tmux.sock"
        try fixture.write(["sources": [entry]])
        let source = try XCTUnwrap(fixture.store.load().sources.first)
        XCTAssertEqual(source.command.arguments, ["--socket=/private/a socket ;$/tmux.sock", "agent", "watch", "--json"])
        XCTAssertEqual(source.command.environment["PATH"], LocalSettingsStore.guiPath)
    }

    func testSSHOnlyConfigurationNeedsNoLocalWorkmuxOrTmuxInstallation() throws {
        let fixture = try SettingsFixture(environment: [
            "HOME": "/private/test home", "PATH": "/untrusted/path",
            "SSH_AUTH_SOCK": "/private/test agent", "TMUX": "ignored", "TMUX_PANE": "%1"
        ])
        let entry = [
            "id": "vm", "label": "VM", "kind": "ssh", "host": "trusted-vm",
            "executable": "/remote/not-installed-here/workmux", "server": "default"
        ]
        try fixture.write(["sources": [entry]])
        let source = try XCTUnwrap(fixture.store.load().sources.first)
        XCTAssertEqual(source.kind, .ssh)
        XCTAssertEqual(source.command.executableURL.path, "/usr/bin/ssh")
        XCTAssertEqual(Array(source.command.arguments.suffix(3)), [
            "--", "trusted-vm", "'/remote/not-installed-here/workmux' '--server=default' 'agent' 'watch' '--json'"
        ])
        XCTAssertEqual(source.command.environment["PATH"], LocalSettingsStore.guiPath)
        XCTAssertEqual(source.command.environment["HOME"], "/private/test home")
        XCTAssertEqual(source.command.environment["SSH_AUTH_SOCK"], "/private/test agent")
        XCTAssertNil(source.command.environment["TMUX"])
        XCTAssertNil(source.command.environment["TMUX_PANE"])
    }

    func testMixedSourcesPreserveOrderAndQuoteRemotePathsWithoutChangingLocalArguments() throws {
        let fixture = try SettingsFixture()
        let remote = [
            "id": "vm", "label": "VM", "kind": "ssh", "host": "trusted-vm",
            "executable": "/remote/tools 'quoted' ;$/workmux", "socket": "/run/a socket ;$.sock"
        ]
        try fixture.write(["sources": [fixture.entry, remote]])
        let sources = try fixture.store.load().sources
        XCTAssertEqual(sources.map(\.id), ["mac", "vm"])
        XCTAssertEqual(sources.map(\.kind), [.local, .ssh])
        XCTAssertEqual(sources[0].command.arguments, ["--server=default", "agent", "watch", "--json"])
        XCTAssertEqual(sources[1].command.arguments.last,
            "'/remote/tools '\\''quoted'\\'' ;$/workmux' '--socket=/run/a socket ;$.sock' 'agent' 'watch' '--json'")
    }

    func testRejectsInvalidSSHSettingsAndCrossKindFieldsWithoutReturningLocalPrefix() throws {
        let fixture = try SettingsFixture()
        let remote = [
            "id": "vm", "label": "VM", "kind": "ssh", "host": "trusted-vm",
            "executable": "/remote/bin/workmux", "server": "default"
        ]
        let mutations: [(inout [String: String]) -> Void] = [
            { $0.removeValue(forKey: "host") },
            { $0["host"] = "-Fmalicious" },
            { $0["host"] = "user@host" },
            { $0["host"] = "host:22" },
            { $0["host"] = "host extra" },
            { $0["host"] = "ssh://host" },
            { $0["host"] = "host;command" },
            { $0["host"] = "host\nother" },
            { $0["host"] = "höst" },
            { $0["host"] = "" },
            { $0["kind"] = "local" },
            { $0["kind"] = "other" },
            { $0["executable"] = "workmux" },
            { $0["executable"] = "~/bin/workmux" },
            { $0["executable"] = "/remote/work\u{0000}mux" },
            { $0.removeValue(forKey: "server") },
            { $0["socket"] = "/run/tmux.sock" },
            { $0.removeValue(forKey: "server"); $0["socket"] = "relative/socket" },
            { $0["server"] = "default\nother" },
            { $0["tmuxDirectory"] = "/remote/bin" }
        ]
        for mutate in mutations {
            var invalid = remote
            mutate(&invalid)
            try fixture.write(["sources": [fixture.entry, invalid]])
            XCTAssertThrowsError(try fixture.store.load()) {
                XCTAssertEqual($0 as? LocalSettingsError, .invalidSource)
            }
        }
    }

    func testRejectsDuplicateIDsAndLabels() throws {
        let fixture = try SettingsFixture()
        var duplicate = fixture.entry
        duplicate["label"] = "Other label"
        try fixture.write(["sources": [fixture.entry, duplicate]])
        XCTAssertThrowsError(try fixture.store.load()) { XCTAssertEqual($0 as? LocalSettingsError, .duplicateID) }
        duplicate["id"] = "other-id"
        duplicate["label"] = "Mac"
        try fixture.write(["sources": [fixture.entry, duplicate]])
        XCTAssertThrowsError(try fixture.store.load()) { XCTAssertEqual($0 as? LocalSettingsError, .duplicateLabel) }
    }

    func testRejectsInvalidSourceWithoutReturningValidPrefix() throws {
        let fixture = try SettingsFixture()
        let mutations: [(inout [String: String]) -> Void] = [
            { $0["kind"] = "ssh" },
            { $0["executable"] = "relative/workmux" },
            { $0["executable"] = "~/bin/workmux" },
            { $0.removeValue(forKey: "server") },
            { $0["socket"] = "/private/socket" },
            { $0.removeValue(forKey: "server"); $0["socket"] = "relative/socket" },
            { $0["server"] = "" },
            { $0["id"] = " " },
            { $0["label"] = " Mac " },
            { $0["label"] = "Mac\u{001b}[31m" },
            { $0["executable"] = "/bin/a\u{0000}b" },
            { $0["tmuxDirectory"] = "relative/bin" },
            { $0["tmuxDirectory"] = "/one:/two" }
        ]
        for mutate in mutations {
            var invalid = fixture.entry
            invalid["id"] = "second"
            invalid["label"] = "Second"
            mutate(&invalid)
            try fixture.write(["sources": [fixture.entry, invalid]])
            XCTAssertThrowsError(try fixture.store.load()) {
                XCTAssertEqual($0 as? LocalSettingsError, .invalidSource)
            }
        }
    }

    func testRejectsMalformedNullAndUnknownFields() throws {
        let fixture = try SettingsFixture()
        var nullSelector: [String: Any] = fixture.entry.reduce(into: [:]) { $0[$1.key] = $1.value }
        nullSelector["server"] = NSNull()
        let nullHost: [String: Any] = [
            "id": "vm", "label": "VM", "kind": "ssh", "host": NSNull(),
            "executable": "/remote/bin/workmux", "server": "default"
        ]
        let documents: [Any] = [
            [], ["sources": NSNull()], ["sources": [], "typo": true],
            ["sources": [["id": "x"]]],
            ["sources": [fixture.entry.merging(["typo": "value"]) { _, new in new }]],
            ["sources": [nullSelector]], ["sources": [nullHost]],
            ["sources": [fixture.entry.merging(["command": "arbitrary command"]) { _, new in new }]],
            ["sources": [fixture.entry.merging(["sshOptions": "-oStrictHostKeyChecking=no"]) { _, new in new }]]
        ]
        for document in documents {
            try fixture.write(document)
            XCTAssertThrowsError(try fixture.store.load()) {
                XCTAssertEqual($0 as? LocalSettingsError, .invalidFormat)
            }
        }
        try Data("{broken SECRET_PAYLOAD".utf8).write(to: fixture.url)
        XCTAssertThrowsError(try fixture.store.load()) {
            let error = $0 as? LocalSettingsError
            XCTAssertEqual(error, .invalidFormat)
            XCTAssertFalse(error!.userMessage.contains("SECRET_PAYLOAD"))
        }
    }

    func testBoundsFileAndSourceCount() throws {
        let fixture = try SettingsFixture()
        try Data(repeating: 0x20, count: LocalSettingsStore.maximumBytes + 1).write(to: fixture.url)
        XCTAssertThrowsError(try fixture.store.load()) { XCTAssertEqual($0 as? LocalSettingsError, .tooLarge) }
        let entries = (0...LocalSettingsStore.maximumSources).map { index -> [String: String] in
            var entry = fixture.entry
            entry["id"] = "source-\(index)"
            entry["label"] = "Source \(index)"
            return entry
        }
        try fixture.write(["sources": entries])
        XCTAssertThrowsError(try fixture.store.load()) { XCTAssertEqual($0 as? LocalSettingsError, .tooManySources) }
    }

    func testOpenSettingsCreatesOnlyEmptyFileAndPreservesEdits() throws {
        let fixture = try SettingsFixture()
        try fixture.store.createIfMissing()
        XCTAssertEqual(try fixture.store.load().sources, [])
        let edited = Data("edited invalid settings".utf8)
        try edited.write(to: fixture.url)
        try fixture.store.createIfMissing()
        XCTAssertEqual(try Data(contentsOf: fixture.url), edited)
    }

    func testDirectoryAtSettingsPathIsUnreadableAndNotReplaced() throws {
        let fixture = try SettingsFixture()
        try FileManager.default.createDirectory(at: fixture.url, withIntermediateDirectories: false)
        XCTAssertThrowsError(try fixture.store.load()) { XCTAssertEqual($0 as? LocalSettingsError, .unreadable) }
        try fixture.store.createIfMissing()
        XCTAssertTrue((try fixture.url.resourceValues(forKeys: [.isDirectoryKey])).isDirectory == true)
    }
}

private final class SettingsFixture {
    let directory: URL
    let url: URL
    let store: LocalSettingsStore
    let entry: [String: String] = [
        "id": "mac", "label": "Mac", "kind": "local", "executable": "/private/tools/workmux", "server": "default"
    ]

    init(environment: [String: String] = [:]) throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("Workmux M6 settings \(UUID())")
        url = directory.appendingPathComponent("sources.json")
        store = LocalSettingsStore(url: url, environment: environment)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    func write(_ document: Any) throws {
        try JSONSerialization.data(withJSONObject: document, options: [.fragmentsAllowed]).write(to: url)
    }

    deinit { try? FileManager.default.removeItem(at: directory) }
}
