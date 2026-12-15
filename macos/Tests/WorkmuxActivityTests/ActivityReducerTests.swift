import Foundation
import XCTest
@testable import WorkmuxActivity

final class ActivityReducerTests: XCTestCase {
    private let local = SourceConnectionID(
        sourceID: "local", connectionID: UUID(uuidString: "00000000-0000-0000-0000-000000000001")!)
    private let remote = SourceConnectionID(
        sourceID: "remote", connectionID: UUID(uuidString: "00000000-0000-0000-0000-000000000002")!)

    private func fixture(_ name: String) throws -> ActivitySnapshot {
        try SnapshotDecoder.decode(fixtureData(name))
    }

    func testLinkedFixturesRetainLocationsButCountPanesOnce() throws {
        let snapshot = try fixture("multiple-linked")
        let source = SourceActivity(id: local, snapshot: snapshot)
        XCTAssertEqual(source.rows.count, 8)
        XCTAssertEqual(Set(source.rows.map(\.id)).count, 8)
        XCTAssertEqual(source.rows.map(\.agent), snapshot.agents)
        XCTAssertEqual(source.sessions.map(\.id.sessionID), ["$1", "$3"])
        XCTAssertEqual(source.sessions.map(\.name), ["backend", "mirror"])
        XCTAssertEqual(source.sessions.map { $0.rows.count }, [5, 3])
        XCTAssertEqual(source.sessions[0].rows.map(\.agent.paneID), ["%7", "%8", "%9", "%10", "%12"])
        XCTAssertEqual(source.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(source.counts.total, 3)
    }

    func testReplacementAndEmptySnapshotDoNotRetainOldActivity() throws {
        var reducer = ActivityReducer()
        XCTAssertEqual(reducer.sources, [])
        XCTAssertEqual(reducer.counts, ActivityCounts())
        reducer.replace(try fixture("multiple-linked"), for: local)
        reducer.replace(try fixture("renamed-nullable"), for: local)
        XCTAssertEqual(reducer.sources.count, 1)
        XCTAssertEqual(reducer.sources[0].rows.count, 1)
        XCTAssertEqual(reducer.counts, ActivityCounts(working: 1))
        reducer.replace(try fixture("empty"), for: local)
        XCTAssertEqual(reducer.sources.count, 1) // Empty is reachable, not unavailable.
        XCTAssertEqual(reducer.sources[0].rows, [])
        XCTAssertEqual(reducer.sources[0].sessions, [])
        XCTAssertEqual(reducer.counts, ActivityCounts())
    }

    func testIdenticalPaneIDsOnTwoSourcesCountIndependently() throws {
        let snapshot = try fixture("multiple-linked")
        var reducer = ActivityReducer()
        reducer.replace(snapshot, for: local)
        reducer.replace(snapshot, for: remote)
        XCTAssertEqual(reducer.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        XCTAssertNotEqual(reducer.sources[0].rows[0].id, reducer.sources[1].rows[0].id)
        XCTAssertNotEqual(reducer.sources[0].sessions[0].id, reducer.sources[1].sessions[0].id)
        reducer.remove(sourceID: local.sourceID)
        XCTAssertEqual(reducer.sources.map(\.id), [remote])
        XCTAssertEqual(reducer.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        reducer.remove(sourceID: "missing")
        XCTAssertEqual(reducer.sources.count, 1)
        reducer.remove(sourceID: remote.sourceID)
        XCTAssertEqual(reducer.counts, ActivityCounts())
    }

    func testNamesIndexesAndNullableLabelsNeverChangeIdentity() throws {
        let before = SourceActivity(id: local, snapshot: try fixture("multiple-linked"))
        let after = SourceActivity(id: local, snapshot: try fixture("renamed-nullable"))
        XCTAssertEqual(before.rows[0].id, after.rows[0].id)
        XCTAssertEqual(before.sessions[0].id, after.sessions[0].id)
        XCTAssertNotEqual(before.rows[0].agent.sessionName, after.rows[0].agent.sessionName)
        XCTAssertNotEqual(before.rows[0].agent.windowIndex, after.rows[0].agent.windowIndex)
        XCTAssertNil(after.rows[0].agent.paneIndex)
        XCTAssertNil(after.rows[0].agent.title)
        XCTAssertNil(after.rows[0].agent.teamContext)
        XCTAssertNotEqual(before.rows[0].id, before.rows[5].id) // Linked location.
    }

    func testNewConnectionReplacesSourceAndRescopesAllIdentities() throws {
        let snapshot = try fixture("renamed-nullable")
        let next = SourceConnectionID(
            sourceID: local.sourceID,
            connectionID: UUID(uuidString: "00000000-0000-0000-0000-000000000003")!)
        var reducer = ActivityReducer()
        reducer.replace(snapshot, for: local)
        reducer.replace(snapshot, for: remote)
        let previous = reducer.sources[0]
        reducer.replace(snapshot, for: next)
        XCTAssertEqual(reducer.sources.map(\.id), [next, remote])
        XCTAssertEqual(reducer.counts, ActivityCounts(working: 2))
        XCTAssertNotEqual(previous.rows[0].id, reducer.sources[0].rows[0].id)
        XCTAssertNotEqual(previous.sessions[0].id, reducer.sources[0].sessions[0].id)
        XCTAssertNotEqual(
            ActivityPaneID(source: local, paneID: "%7"),
            ActivityPaneID(source: next, paneID: "%7"))
    }

    func testLinkedStatePrecedenceIsIndependentOfOrder() throws {
        let ranked: [ActivityState] = [.idle, .finished, .working, .attention]
        for (leftIndex, left) in ranked.enumerated() {
            for (rightIndex, right) in ranked.enumerated() {
                let winner = ranked[max(leftIndex, rightIndex)]
                let snapshot = try linkedSnapshot(states: [left, right])
                let source = SourceActivity(id: local, snapshot: snapshot)
                XCTAssertEqual(source.rows.count, 2)
                XCTAssertEqual(source.counts, ActivityCounts(
                    attention: winner == .attention ? 1 : 0,
                    working: winner == .working ? 1 : 0,
                    finished: winner == .finished ? 1 : 0))
            }
        }
    }

    func testIdleContextPressureIsSeparateFromCounts() throws {
        let source = SourceActivity(id: local, snapshot: try fixture("multiple-linked"))
        XCTAssertEqual(source.rows[0].agent.contextPressure, .warning)
        XCTAssertEqual(source.rows[1].agent.state, .idle)
        XCTAssertEqual(source.rows[1].agent.contextPressure, .warning) // 50%
        XCTAssertEqual(source.rows[2].agent.contextPressure, .warning) // 64.99%
        XCTAssertNil(source.rows[3].agent.contextPressure) // Unknown
        XCTAssertEqual(source.rows[4].agent.state, .idle)
        XCTAssertEqual(source.rows[4].agent.contextPressure, .critical) // 65%
        XCTAssertNil(ContextPressure.classify(nil))
        XCTAssertNil(ContextPressure.classify(0))
        XCTAssertNil(ContextPressure.classify(49.99))
        XCTAssertEqual(ContextPressure.classify(50), .warning)
        XCTAssertEqual(ContextPressure.classify(64.99), .warning)
        XCTAssertEqual(ContextPressure.classify(65), .critical)
        XCTAssertEqual(ContextPressure.classify(125), .critical)
        XCTAssertNil(ContextPressure.classify(.infinity))
        XCTAssertNil(ContextPressure.classify(.nan))
        XCTAssertEqual(source.counts.total, 3)
    }

    private func linkedSnapshot(states: [ActivityState]) throws -> ActivitySnapshot {
        let object = try JSONSerialization.jsonObject(with: fixtureData("renamed-nullable")) as! [String: Any]
        let original = (object["agents"] as! [[String: Any]])[0]
        let rows = states.enumerated().map { index, state -> [String: Any] in
            var row = original
            row["session_id"] = "$\(index + 1)"
            row["state"] = state.rawValue
            return row
        }
        return try SnapshotDecoder.decode(JSONSerialization.data(withJSONObject: [
            "version": 1, "has_native_alerts": false, "agents": rows]))
    }
}
