import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceSettingsSaveTests: XCTestCase {
    func testAtomicSaveRoundTripsEditableSettingsWithoutSerializingCommandsOrEnvironment() throws {
        let fixture = try SourceSaveFixture(nested: true, environment: [
            "HOME": "/private/test home", "PATH": "/not/inherited", "PRIVATE_TOKEN": "not serialized",
            "TMUX": "not selected", "TMUX_PANE": "%99"
        ])
        let settings = [
            SourceSettings(id: "local", label: "Local ; literal", kind: .local,
                           executable: "/private/tools 'quoted' ;$/workmux",
                           socket: "/private/a socket ;$.sock", tmuxDirectory: "/private/custom tools/bin"),
            SourceSettings(id: "ssh", label: "devbox", kind: .ssh,
                           executable: "/remote/not-installed-here/workmux", server: "default", host: "devbox")
        ]
        let candidate = try fixture.store.save(settings: settings)
        XCTAssertEqual(candidate.sources.map(\.settings), settings)
        XCTAssertEqual(try fixture.store.load(), candidate)
        XCTAssertEqual(candidate.sources.map(\.id), ["local", "ssh"])
        XCTAssertEqual(candidate.sources.map(\.kind), [.local, .ssh])
        let localCommand = try XCTUnwrap(candidate.sources[0].command)
        let sshCommand = try XCTUnwrap(candidate.sources[1].command)
        XCTAssertEqual(localCommand.environment["PATH"],
                       "/private/custom tools/bin:" + LocalSettingsStore.guiPath)
        XCTAssertNil(localCommand.environment["TMUX"])
        XCTAssertNil(localCommand.environment["TMUX_PANE"])
        XCTAssertEqual(sshCommand.executableURL.path, "/usr/bin/ssh")
        let data = try Data(contentsOf: fixture.url)
        let document = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(Set(document.keys), ["sources"])
        let entries = try XCTUnwrap(document["sources"] as? [[String: Any]])
        XCTAssertEqual(Set(entries[0].keys), ["id", "label", "kind", "executable", "socket", "tmuxDirectory"])
        XCTAssertEqual(Set(entries[1].keys), ["id", "label", "kind", "executable", "server", "host"])
        XCTAssertFalse(String(decoding: data, as: UTF8.self).contains("PRIVATE_TOKEN"))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: fixture.url.deletingLastPathComponent().path),
                       ["sources.json"])
    }

    func testConfigurationValidationIsReadOnlyAndLabelsDoNotChangeCommands() throws {
        let fixture = try SourceSaveFixture()
        var settings = fixture.local
        let original = try fixture.store.configuration(settings: [settings])
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.url.path))
        settings.label = "Renamed"
        let renamed = try fixture.store.configuration(settings: [settings])
        XCTAssertEqual(renamed.sources[0].command, original.sources[0].command)
        XCTAssertEqual(renamed.sources[0].label, "Renamed")
        XCTAssertEqual(renamed.sources[0].settings, settings)
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.url.path))
    }

    func testEveryInvalidCandidatePreservesTheExistingSettingsBytes() throws {
        let fixture = try SourceSaveFixture()
        let existing = try fixture.store.save(settings: [fixture.local])
        let before = try Data(contentsOf: fixture.url)
        let mutations: [(inout SourceSettings) -> Void] = [
            { $0.id = "local" },
            { $0.label = "Local" },
            { $0.label = " invalid " },
            { $0.executable = "relative/workmux" },
            { $0.server = nil },
            { $0.socket = "/private/also-a-selector" },
            { $0.tmuxDirectory = "/one:/two" },
            { $0.host = "not-local" },
            { $0.kind = .ssh; $0.host = "-option" },
            { $0.kind = .ssh; $0.host = "devbox"; $0.tmuxDirectory = "/remote/one:/remote/two" }
        ]
        for mutate in mutations {
            var invalid = fixture.local
            invalid.id = "second"
            invalid.label = "Second"
            mutate(&invalid)
            XCTAssertThrowsError(try fixture.store.save(settings: [fixture.local, invalid]))
            XCTAssertEqual(try Data(contentsOf: fixture.url), before)
            XCTAssertEqual(try fixture.store.load(), existing)
        }
    }

    func testSizeAndSourceLimitsAreValidatedBeforeWriting() throws {
        let fixture = try SourceSaveFixture()
        _ = try fixture.store.save(settings: [fixture.local])
        let before = try Data(contentsOf: fixture.url)
        var huge = fixture.local
        huge.executable = "/" + String(repeating: "x", count: LocalSettingsStore.maximumBytes)
        XCTAssertThrowsError(try fixture.store.save(settings: [huge])) {
            XCTAssertEqual($0 as? LocalSettingsError, .tooLarge)
        }
        let many = (0...LocalSettingsStore.maximumSources).map { index -> SourceSettings in
            var entry = fixture.local
            entry.id = "source-\(index)"
            entry.label = "Source \(index)"
            return entry
        }
        XCTAssertThrowsError(try fixture.store.save(settings: many)) {
            XCTAssertEqual($0 as? LocalSettingsError, .tooManySources)
        }
        XCTAssertEqual(try Data(contentsOf: fixture.url), before)
    }

    func testBlockedParentWriteFailsWithoutChangingTheBlocker() throws {
        let fixture = try SourceSaveFixture(nested: true)
        let parent = fixture.url.deletingLastPathComponent()
        let original = Data("private existing file".utf8)
        try original.write(to: parent)
        XCTAssertThrowsError(try fixture.store.save(settings: [fixture.local])) {
            XCTAssertEqual($0 as? LocalSettingsError, .cannotSave)
        }
        XCTAssertEqual(try Data(contentsOf: parent), original)
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.url.path))
    }

    func testDirectoryAndSymlinkDestinationsAreNeverReplaced() throws {
        let fixture = try SourceSaveFixture()
        try FileManager.default.createDirectory(at: fixture.url, withIntermediateDirectories: false)
        let marker = fixture.url.appendingPathComponent("keep")
        try Data("keep".utf8).write(to: marker)
        XCTAssertThrowsError(try fixture.store.save(settings: [fixture.local])) {
            XCTAssertEqual($0 as? LocalSettingsError, .cannotSave)
        }
        XCTAssertTrue(FileManager.default.fileExists(atPath: marker.path))
        try FileManager.default.removeItem(at: fixture.url)

        let target = fixture.directory.appendingPathComponent("target.json")
        let original = Data("edited private settings".utf8)
        try original.write(to: target)
        try FileManager.default.createSymbolicLink(at: fixture.url, withDestinationURL: target)
        XCTAssertThrowsError(try fixture.store.save(settings: [fixture.local])) {
            XCTAssertEqual($0 as? LocalSettingsError, .cannotSave)
        }
        XCTAssertEqual(try FileManager.default.destinationOfSymbolicLink(atPath: fixture.url.path), target.path)
        XCTAssertEqual(try Data(contentsOf: target), original)
        try FileManager.default.removeItem(at: target)
        XCTAssertThrowsError(try fixture.store.save(settings: [fixture.local])) {
            XCTAssertEqual($0 as? LocalSettingsError, .cannotSave)
        }
        XCTAssertEqual(try FileManager.default.destinationOfSymbolicLink(atPath: fixture.url.path), target.path)
    }

    func testExplicitSaveCanRepairMalformedSettingsAndPersistEmptyRemoval() throws {
        let fixture = try SourceSaveFixture()
        try Data("invalid private contents".utf8).write(to: fixture.url)
        let saved = try fixture.store.save(settings: [fixture.local])
        XCTAssertEqual(try fixture.store.load(), saved)
        XCTAssertEqual(try fixture.store.save(settings: []).sources, [])
        XCTAssertEqual(try fixture.store.load().sources, [])
    }
}

private final class SourceSaveFixture {
    let directory: URL
    let url: URL
    let store: LocalSettingsStore
    let local = SourceSettings(id: "local", label: "Local", kind: .local,
                               executable: "/not-installed/workmux", server: "default")

    init(nested: Bool = false, environment: [String: String] = [:]) throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("Workmux save \(UUID()) ;$()")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let parent = nested ? directory.appendingPathComponent("not-created-yet") : directory
        url = parent.appendingPathComponent("sources.json")
        store = LocalSettingsStore(url: url, environment: environment)
    }

    deinit { try? FileManager.default.removeItem(at: directory) }
}
