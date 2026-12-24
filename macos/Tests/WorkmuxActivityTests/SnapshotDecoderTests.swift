import Foundation
import XCTest
@testable import WorkmuxActivity

final class SnapshotDecoderTests: XCTestCase {
    func testSharedProducerFixturesPreserveOrderFactsAndNullableValues() throws {
        let empty = try SnapshotDecoder.decode(fixtureData("empty"))
        XCTAssertEqual(empty.version, 2)
        XCTAssertEqual(empty.serverID, "1234567890abcdef1234567890abcdef")
        XCTAssertTrue(empty.agents.isEmpty)
        XCTAssertTrue(empty.alerts.isEmpty)

        let linked = try SnapshotDecoder.decode(fixtureData("multiple-linked"))
        XCTAssertEqual(linked.agents.count, 9)
        XCTAssertEqual(linked.agents.map(\.paneID), ["%7", "%8", "%9", "%10", "%12", "%7", "%8", "%9", "%10"])
        XCTAssertEqual(Set(linked.agents.compactMap(\.state)), Set(ActivityState.allCases))
        XCTAssertEqual(linked.agents[0].phase, .working)
        XCTAssertEqual(linked.agents[0].health, .current)
        XCTAssertEqual(linked.agents[0].role, .lead)
        XCTAssertNil(linked.agents[1].health)
        XCTAssertEqual(linked.agents[1].role, .teammate1)
        XCTAssertEqual(linked.agents[2].settlement, .completed)
        XCTAssertEqual(linked.agents[3].title, "review <literal> #[bold] café")
        XCTAssertEqual(linked.agents[2].teamContext, 64.99)
        XCTAssertEqual(linked.agents[4].teamContext, 65)
        XCTAssertNil(linked.agents[8].state)
        XCTAssertEqual(linked.agents[8].settlement, .error)
        XCTAssertEqual(linked.alerts.count, 1)
        XCTAssertFalse(linked.alerts[0].visible)
        XCTAssertEqual(linked.alerts[0].location, ActivityAlertLocation(sessionID: "$1", windowID: "@4"))

        let renamed = try SnapshotDecoder.decode(fixtureData("renamed-nullable"))
        XCTAssertEqual(renamed.agents[0].sessionName, "new")
        XCTAssertEqual(renamed.agents[0].windowName, "renamed")
        XCTAssertEqual(renamed.agents[0].windowIndex, 9)
        XCTAssertNil(renamed.agents[0].paneIndex)
        XCTAssertNil(renamed.agents[0].title)
        XCTAssertNil(renamed.agents[0].teamContext)
    }

    func testHiddenAndStaleReportsAndIndependentAlertVisibilityArePreserved() throws {
        let hidden = try SnapshotDecoder.decode(fixtureData("settled-cleared"))
        XCTAssertNil(hidden.agents[0].state)
        XCTAssertEqual(hidden.agents[0].phase, .idle)
        XCTAssertEqual(hidden.agents[0].settlement, .completed)
        XCTAssertTrue(hidden.alerts.isEmpty)

        let stale = try SnapshotDecoder.decode(fixtureData("stale"))
        XCTAssertEqual(stale.agents[0].phase, .working)
        XCTAssertEqual(stale.agents[0].health, .stale)
        XCTAssertNil(stale.agents[0].state)

        let team = try SnapshotDecoder.decode(fixtureData("stale-team"))
        XCTAssertEqual(team.agents[0].phase, .waiting)
        XCTAssertEqual(team.agents[0].health, .stale)
        XCTAssertEqual(team.agents[0].state, .idle)
        XCTAssertEqual(team.agents[0].role, .lead)
        XCTAssertEqual(team.agents[0].teamContext, 65)
        XCTAssertTrue(team.alerts[0].visible)

        let masked = try SnapshotDecoder.decode(fixtureData("working-bell"))
        XCTAssertEqual(masked.agents[0].state, .working)
        XCTAssertFalse(masked.alerts[0].visible)
        let native = try SnapshotDecoder.decode(fixtureData("native"))
        XCTAssertTrue(native.agents.isEmpty)
        XCTAssertTrue(native.alerts[0].visible)
    }

    func testAllSharedValidFramesDecodeWithoutReordering() throws {
        let names = ["all", "empty", "error", "finished", "idle-native", "interrupted",
                     "many", "multiple-linked", "native-finished", "native", "question-bell",
                     "question", "red-amber", "renamed-nullable", "restarted", "settled-cleared",
                     "stale-team", "stale", "team-cleared", "working-bell", "working-finished",
                     "working-question", "working"]
        for name in names {
            let wire = try fixtureData(name)
            let snapshot = try SnapshotDecoder.decode(wire)
            let object = try XCTUnwrap(JSONSerialization.jsonObject(with: wire) as? [String: Any])
            let agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
            let alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
            XCTAssertEqual(snapshot.agents.map(\.paneID), agents.compactMap { $0["pane_id"] as? String }, name)
            XCTAssertEqual(snapshot.alerts.map(\.windowID), alerts.compactMap { $0["window_id"] as? String }, name)
        }
    }

    func testRawPayloadAndOneTerminatingLFAreAcceptedButEmbeddedLFAreNot() throws {
        let wire = try fixtureData("empty")
        let raw = Data(wire.dropLast())
        XCTAssertEqual(try SnapshotDecoder.decode(wire), try SnapshotDecoder.decode(raw))
        assertRejected(wire + Data([10]), as: .invalidSnapshot)
        assertRejected(raw + raw, as: .invalidSnapshot)
    }

    func testAdditiveFieldsOpaqueServerIdentityAndUncappedContextAreAccepted() throws {
        var object = try exampleObject()
        object["future_snapshot_field"] = ["enabled": true]
        object["server_id"] = "opaque-not-a-hex-token"
        var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
        agents[0]["future_agent_field"] = "ignored"
        agents[0]["team_context"] = 125
        agents[0]["health"] = "manual"
        object["agents"] = agents
        var alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
        alerts[0]["future_alert_field"] = 1
        object["alerts"] = alerts
        let decoded = try SnapshotDecoder.decode(encode(object))
        XCTAssertEqual(decoded.serverID, "opaque-not-a-hex-token")
        XCTAssertEqual(decoded.agents[0].teamContext, 125)
        XCTAssertEqual(decoded.agents[0].health, .manual)
    }

    func testLabelsAreLiteralAndControlsAreReplacedWithSpaces() throws {
        var object = try exampleObject()
        var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
        var alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
        let label = "literal <b> #[bold] π\u{0000}\n\u{001B}\u{007F}\u{009F}"
        for key in ["session_name", "window_name", "title"] {
            agents[0][key] = label
        }
        for key in ["session_name", "window_name"] {
            alerts[0][key] = label
        }
        object["agents"] = agents
        object["alerts"] = alerts
        let decoded = try SnapshotDecoder.decode(encode(object))
        let expected = "literal <b> #[bold] π     "
        XCTAssertEqual(decoded.agents[0].sessionName, expected)
        XCTAssertEqual(decoded.agents[0].windowName, expected)
        XCTAssertEqual(decoded.agents[0].title, expected)
        XCTAssertEqual(decoded.alerts[0].sessionName, expected)
        XCTAssertEqual(decoded.alerts[0].windowName, expected)
    }

    func testEveryFieldIncludingNullableFieldsIsRequired() throws {
        let example = try exampleObject()
        for key in ["version", "server_id", "agents", "alerts"] {
            var object = example
            object.removeValue(forKey: key)
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        let agentKeys = ["session_id", "session_name", "window_id", "window_index", "window_name",
                         "pane_id", "pane_index", "title", "phase", "settlement", "health", "role",
                         "team_context", "state"]
        for key in agentKeys {
            var object = example
            var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
            agents[0].removeValue(forKey: key)
            object["agents"] = agents
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        for key in ["session_id", "session_name", "window_id", "window_index", "window_name", "visible"] {
            var object = example
            var alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
            alerts[0].removeValue(forKey: key)
            object["alerts"] = alerts
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
    }

    func testInvalidAgentTypesEnumsIDsRangesAndSchemaRelationsAreRejected() throws {
        let invalid: [(String, Any)] = [
            ("session_id", 1), ("session_id", "$"), ("session_id", "$١"),
            ("session_name", NSNull()), ("window_id", "%4"),
            ("window_index", "2"), ("window_index", -1), ("window_index", 1.5),
            ("window_index", true), ("window_name", []), ("pane_id", "%7x"),
            ("pane_index", -1), ("pane_index", false), ("title", 7),
            ("phase", "paused"), ("phase", NSNull()),
            ("settlement", "success"), ("settlement", "completed"),
            ("health", "failed"), ("role", "worker"),
            ("state", "busy"), ("state", 1),
            ("team_context", "53.5"), ("team_context", true), ("team_context", -0.1),
            ("role", NSNull()) // A context measurement requires a verified role.
        ]
        for (key, value) in invalid {
            var object = try exampleObject()
            var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
            agents[0][key] = value
            object["agents"] = agents
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        var object = try exampleObject()
        var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
        agents[0]["health"] = NSNull()
        agents[0]["role"] = NSNull()
        agents[0]["team_context"] = NSNull()
        object["agents"] = agents
        assertRejected(try encode(object), as: .invalidSnapshot)
    }

    func testContradictoryLocalFactsCannotContributeProjectedActivity() throws {
        let invalid: [(String, String?, String?, String?, String?)] = [
            ("working", nil, "stale", nil, "working"),
            ("waiting", nil, "stale", "lead", "attention"),
            ("idle", nil, "stale", "lead", nil),
            ("waiting", nil, nil, "lead", nil),
            ("idle", "completed", nil, "lead", "idle"),
            ("idle", nil, nil, "lead", "working"),
            ("idle", nil, "current", nil, "idle"),
            ("working", nil, "current", "lead", "idle"),
            ("waiting", nil, "current", nil, "working"),
            ("idle", "completed", "current", nil, "attention"),
            ("idle", "error", "current", nil, "finished"),
            ("working", nil, "manual", nil, "attention"),
            ("working", nil, "current", nil, "finished")
        ]
        for (phase, settlement, health, role, state) in invalid {
            assertRejected(try factsFrame(phase: phase, settlement: settlement, health: health,
                                          role: role, state: state), as: .invalidSnapshot)
        }
    }

    func testNecessaryFactChecksNeverRequireVisibilityOrInterpretAlerts() throws {
        let valid: [(String, String?, String?, String?, String?)] = [
            ("working", nil, "current", nil, nil),
            ("waiting", nil, "manual", nil, nil),
            ("idle", "completed", "current", nil, nil),
            ("working", nil, "stale", "lead", nil),
            ("waiting", nil, "stale", "lead", "idle"),
            ("idle", nil, nil, "lead", nil),
            ("idle", nil, nil, "lead", "idle"),
            ("idle", "completed", "current", nil, "finished"),
            ("idle", "error", "current", nil, "attention"),
            ("idle", "interrupted", "manual", nil, "attention")
        ]
        for (phase, settlement, health, role, state) in valid {
            let snapshot = try SnapshotDecoder.decode(factsFrame(
                phase: phase, settlement: settlement, health: health, role: role, state: state))
            XCTAssertTrue(snapshot.alerts.isEmpty) // The consumer does not redo alert filtering.
            XCTAssertEqual(snapshot.agents[0].state?.rawValue, state)
        }
    }

    func testInvalidTopLevelAndAlertFieldsAreRejected() throws {
        let invalidTopLevel: [(String, Any)] = [
            ("version", NSNull()), ("version", true), ("version", "2"),
            ("server_id", NSNull()), ("server_id", ""), ("server_id", 2),
            ("agents", NSNull()), ("agents", [:]), ("alerts", NSNull()), ("alerts", [:])
        ]
        for (key, value) in invalidTopLevel {
            var object = try exampleObject()
            object[key] = value
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        let invalid: [(String, Any)] = [
            ("session_id", "$"), ("session_id", 1), ("session_name", NSNull()),
            ("window_id", "@-1"), ("window_id", "@١"), ("window_index", -1),
            ("window_index", true), ("window_index", 1.5), ("window_name", []),
            ("visible", "yes"), ("visible", 1), ("visible", NSNull())
        ]
        for (key, value) in invalid {
            var object = try exampleObject()
            var alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
            alerts[0][key] = value
            object["alerts"] = alerts
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
    }

    func testUnsupportedVersionsAreCheckedBeforeTheBodyWithoutLegacyDecoding() throws {
        for version in [-1, 0, 1, 3] {
            // Deliberately omit all body fields: version failure takes priority.
            assertRejected(try encode(["version": version]), as: .unsupportedVersion(version))
        }
        assertRejected(try fixtureData("invalid/old-version"), as: .unsupportedVersion(1))
        assertRejected(try fixtureData("invalid/future-version"), as: .unsupportedVersion(3))
    }

    func testSharedInvalidFixturesRejectMalformedAndDuplicateLocations() throws {
        for name in ["bad-alert", "bad-health", "bad-location", "bad-phase", "bad-server",
                     "missing-alerts", "missing-title"] {
            assertRejected(try fixtureData("invalid/" + name), as: .invalidSnapshot)
        }
        for name in ["duplicate-agent", "duplicate-alert"] {
            assertRejected(try fixtureData("invalid/" + name), as: .duplicateLocation)
        }
        var object = try exampleObject()
        var alerts = try XCTUnwrap(object["alerts"] as? [[String: Any]])
        var duplicate = alerts[0]
        duplicate["visible"] = true
        duplicate["window_name"] = "renaming does not create another location"
        alerts.append(duplicate)
        object["alerts"] = alerts
        assertRejected(try encode(object), as: .duplicateLocation)
    }

    func testMalformedAndNonUTF8FramesAreRejectedWithoutPayloadDiagnostics() throws {
        for text in ["", "[]", "null", "{}", "{\"version\":2,\"agents\":[", "private secret"] {
            assertRejected(Data(text.utf8), as: .invalidSnapshot)
        }
        let invalidUTF8: [[UInt8]] = [[0xFF], [0xC3], [0xC0, 0xAF], [0xED, 0xA0, 0x80]]
        for bytes in invalidUTF8 {
            assertRejected(Data(bytes), as: .invalidUTF8)
        }
        let text = try XCTUnwrap(String(data: fixtureData("empty"), encoding: .utf8))
        for encoding in [String.Encoding.utf16LittleEndian, .utf16BigEndian, .utf32LittleEndian, .utf32BigEndian] {
            assertRejected(try XCTUnwrap(text.data(using: encoding)), as: .invalidSnapshot)
        }
        let wire = try XCTUnwrap(String(data: fixtureData("multiple-linked"), encoding: .utf8))
        for value in ["NaN", "Infinity", "1e9999"] {
            assertRejected(Data(wire.replacingOccurrences(of: "53.5", with: value).utf8), as: .invalidSnapshot)
        }
    }

    func testFrameLimitCountsUTF8BytesAndExcludesOnlyTheTerminatingLF() throws {
        var object = try exampleObject()
        var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
        agents[0]["title"] = ""
        object["agents"] = agents
        let overhead = try encode(object).count
        let available = SnapshotDecoder.maximumFrameBytes - overhead
        agents[0]["title"] = String(repeating: "π", count: available / 2)
            + String(repeating: "x", count: available % 2)
        object["agents"] = agents
        let payload = try encode(object)
        XCTAssertEqual(payload.count, SnapshotDecoder.maximumFrameBytes)
        XCTAssertNoThrow(try SnapshotDecoder.decode(payload))
        XCTAssertNoThrow(try SnapshotDecoder.decode(payload + Data([10])))
        assertRejected(payload + Data([32]), as: .frameTooLarge)
        assertRejected(payload + Data([32, 10]), as: .frameTooLarge)
    }

    private func factsFrame(
        phase: String, settlement: String?, health: String?, role: String?, state: String?
    ) throws -> Data {
        var object = try XCTUnwrap(JSONSerialization.jsonObject(with: fixtureData("renamed-nullable")) as? [String: Any])
        var agents = try XCTUnwrap(object["agents"] as? [[String: Any]])
        agents[0]["phase"] = phase
        for (key, value) in [("settlement", settlement), ("health", health), ("role", role), ("state", state)] {
            agents[0][key] = value.map { $0 as Any } ?? NSNull()
        }
        object["agents"] = agents
        return try encode(object)
    }

    private func exampleObject() throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: fixtureData("multiple-linked")) as? [String: Any])
    }

    private func encode(_ object: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    private func assertRejected(
        _ data: Data,
        as expected: SnapshotError,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        XCTAssertThrowsError(try SnapshotDecoder.decode(data), file: file, line: line) { error in
            XCTAssertEqual(error as? SnapshotError, expected, file: file, line: line)
        }
    }
}
