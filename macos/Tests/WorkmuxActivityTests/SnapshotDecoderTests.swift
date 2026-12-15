import Foundation
import XCTest
@testable import WorkmuxActivity

final class SnapshotDecoderTests: XCTestCase {
    func testSharedProducerFixturesPreserveOrderLabelsAndNullableValues() throws {
        let empty = try SnapshotDecoder.decode(fixtureData("empty"))
        XCTAssertEqual(empty.version, 1)
        XCTAssertTrue(empty.agents.isEmpty)
        XCTAssertFalse(empty.hasNativeAlerts)
        let nativeAlerts = try SnapshotDecoder.decode(fixtureData("native-alert-only"))
        XCTAssertTrue(nativeAlerts.hasNativeAlerts)
        XCTAssertTrue(nativeAlerts.agents.isEmpty)

        let linked = try SnapshotDecoder.decode(fixtureData("multiple-linked"))
        XCTAssertEqual(linked.agents.count, 8)
        XCTAssertEqual(linked.agents.map(\.paneID), ["%7", "%8", "%9", "%10", "%12", "%7", "%8", "%9"])
        XCTAssertEqual(Set(linked.agents.map(\.state)), Set(ActivityState.allCases))
        XCTAssertEqual(linked.agents[3].title, "review <literal> #[bold] café")
        XCTAssertEqual(linked.agents[2].teamContext, 64.99)
        XCTAssertEqual(linked.agents[4].teamContext, 65)

        let renamed = try SnapshotDecoder.decode(fixtureData("renamed-nullable"))
        XCTAssertEqual(renamed.agents[0].sessionName, "renamed α")
        XCTAssertNil(renamed.agents[0].paneIndex)
        XCTAssertNil(renamed.agents[0].title)
        XCTAssertNil(renamed.agents[0].teamContext)
    }

    func testRawPayloadAndOneTerminatingLFAreAcceptedButEmbeddedLFAreNot() throws {
        let wire = try fixtureData("empty")
        let raw = Data(wire.dropLast())
        XCTAssertEqual(try SnapshotDecoder.decode(wire), try SnapshotDecoder.decode(raw))
        assertRejected(wire + Data([10]), as: .invalidSnapshot)
        assertRejected(raw + raw, as: .invalidSnapshot)
    }

    func testAdditiveFieldsAreIgnoredAndContextIsNotCappedAtOneHundred() throws {
        var object = try exampleObject()
        object["future_snapshot_field"] = ["enabled": true]
        var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
        rows[0]["future_agent_field"] = "ignored"
        rows[0]["team_context"] = 125
        object["agents"] = rows
        let decoded = try SnapshotDecoder.decode(encode(object))
        XCTAssertEqual(decoded.agents[0].teamContext, 125)
    }

    func testLabelsAreLiteralAndControlsAreReplacedWithSpaces() throws {
        var object = try exampleObject()
        var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
        let label = "literal <b> #[bold] π\u{0000}\n\u{001B}\u{007F}\u{009F}"
        for key in ["session_name", "window_name", "title"] {
            rows[0][key] = label
        }
        object["agents"] = rows
        let row = try SnapshotDecoder.decode(encode(object)).agents[0]
        XCTAssertEqual(row.sessionName, "literal <b> #[bold] π     ")
        XCTAssertEqual(row.windowName, row.sessionName)
        XCTAssertEqual(row.title, row.sessionName)
    }

    func testRequiredFieldsIncludingNullableFieldsMustBePresent() throws {
        let example = try exampleObject()
        for key in ["version", "agents", "has_native_alerts"] {
            var object = example
            object.removeValue(forKey: key)
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        let required = ["session_id", "session_name", "window_id", "window_index",
                        "window_name", "pane_id", "pane_index", "title", "state", "team_context"]
        for key in required {
            var object = example
            var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
            rows[0].removeValue(forKey: key)
            object["agents"] = rows
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
    }

    func testInvalidFieldTypesStatesIDsAndRangesAreRejected() throws {
        let invalid: [(String, Any)] = [
            ("session_id", 1), ("session_id", "$"), ("session_id", "$١"),
            ("session_name", NSNull()), ("window_id", "%4"),
            ("window_index", "2"), ("window_index", -1), ("window_index", 1.5),
            ("window_index", true), ("window_name", []), ("pane_id", "%7x"),
            ("pane_index", -1), ("pane_index", false), ("title", 7),
            ("state", "busy"), ("state", NSNull()), ("team_context", "53.5"),
            ("team_context", true), ("team_context", -0.1)
        ]
        for (key, value) in invalid {
            var object = try exampleObject()
            var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
            rows[0][key] = value
            object["agents"] = rows
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        for key in ["version", "agents", "has_native_alerts"] {
            var object = try exampleObject()
            object[key] = NSNull()
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
    }

    func testNativeAlertPresenceRequiresABooleanAndReplacesAtomically() throws {
        for value in [0, 1, "true", [], NSNull()] as [Any] {
            var object = try exampleObject()
            object["has_native_alerts"] = value
            assertRejected(try encode(object), as: .invalidSnapshot)
        }
        var object = try exampleObject()
        object["has_native_alerts"] = true
        let active = try SnapshotDecoder.decode(encode(object))
        object["has_native_alerts"] = false
        let cleared = try SnapshotDecoder.decode(encode(object))
        XCTAssertTrue(active.hasNativeAlerts)
        XCTAssertFalse(cleared.hasNativeAlerts)
        XCTAssertEqual(active.agents, cleared.agents)
        XCTAssertNotEqual(active, cleared)
    }

    func testUnsupportedVersionsAndDuplicateLocationsAreRejected() throws {
        for version in [0, 2] {
            var object = try exampleObject()
            object["version"] = version
            assertRejected(try encode(object), as: .unsupportedVersion(version))
        }
        var object = try exampleObject()
        var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
        var duplicate = rows[0]
        duplicate["title"] = "different label does not make another location"
        rows.append(duplicate)
        object["agents"] = rows
        assertRejected(try encode(object), as: .duplicateLocation)
    }

    func testMalformedAndNonUTF8FramesAreRejectedWithoutPayloadDiagnostics() throws {
        for text in ["", "[]", "null", "{}", "{\"version\":1,\"agents\":[", "private secret"] {
            assertRejected(Data(text.utf8), as: .invalidSnapshot)
        }
        assertRejected(Data([0xFF]), as: .invalidUTF8)
        assertRejected(Data([0xC3]), as: .invalidUTF8)
        let text = "{\"version\":1,\"agents\":[]}"
        assertRejected(try XCTUnwrap(text.data(using: .utf16LittleEndian)), as: .invalidSnapshot)
        let nonfinite = try fixtureData("multiple-linked")
        let wire = try XCTUnwrap(String(data: nonfinite, encoding: .utf8))
        for value in ["NaN", "Infinity", "1e9999"] {
            assertRejected(Data(wire.replacingOccurrences(of: "53.5", with: value).utf8), as: .invalidSnapshot)
        }
    }

    func testFrameLimitCountsUTF8BytesAndExcludesOnlyTheTerminatingLF() throws {
        var object = try exampleObject()
        var rows = try XCTUnwrap(object["agents"] as? [[String: Any]])
        rows[0]["title"] = ""
        object["agents"] = rows
        let overhead = try encode(object).count
        let available = SnapshotDecoder.maximumFrameBytes - overhead
        rows[0]["title"] = String(repeating: "π", count: available / 2)
            + String(repeating: "x", count: available % 2)
        object["agents"] = rows
        let payload = try encode(object)
        XCTAssertEqual(payload.count, SnapshotDecoder.maximumFrameBytes)
        XCTAssertNoThrow(try SnapshotDecoder.decode(payload))
        XCTAssertNoThrow(try SnapshotDecoder.decode(payload + Data([10])))
        assertRejected(payload + Data([32]), as: .frameTooLarge)
        assertRejected(payload + Data([32, 10]), as: .frameTooLarge)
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
