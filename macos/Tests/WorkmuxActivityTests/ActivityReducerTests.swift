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

    func testEverySharedCasePreservesHostVisibilityOrderAndCounts() throws {
        let cases = try JSONDecoder().decode([ActivityFixtureCase].self, from: fixtureData("cases"))
        for item in cases {
            guard let frame = item.frame else { continue } // A failed read supplies no snapshot.
            let snapshot = try fixture(String(frame.dropLast(5)))
            let source = SourceActivity(id: local, snapshot: snapshot)
            XCTAssertEqual(source.rows.map(\.agent), snapshot.agents.filter { $0.state != nil }, item.name)
            XCTAssertEqual(source.alerts.map(\.alert), snapshot.alerts.filter(\.visible), item.name)
            XCTAssertEqual(source.diagnostics.map(\.agent), snapshot.agents.filter { $0.health == .stale }, item.name)
            XCTAssertEqual(source.counts, item.counts.activityCounts, item.name)
            XCTAssertEqual(Set(source.rows.map(\.id)).count, source.rows.count, item.name)
            XCTAssertEqual(Set(source.alerts.map(\.id)).count, source.alerts.count, item.name)
            XCTAssertEqual(source.snapshot, snapshot, item.name) // Hidden and masked facts survive.
        }
    }

    func testLinkedFixturesRetainLocationsButCountPanesOnce() throws {
        let snapshot = try fixture("multiple-linked")
        let source = SourceActivity(id: local, snapshot: snapshot)
        XCTAssertEqual(snapshot.agents.count, 9) // Includes a hidden linked settlement.
        XCTAssertEqual(source.rows.count, 8)
        XCTAssertEqual(Set(source.rows.map(\.id)).count, 8)
        XCTAssertEqual(source.sessions.map(\.id.sessionID), ["$1", "$3"])
        XCTAssertEqual(source.sessions.map(\.name), ["backend", "mirror"])
        XCTAssertEqual(source.sessions.map { $0.rows.count }, [5, 3])
        XCTAssertEqual(source.sessions[0].rows.map(\.agent.paneID), ["%7", "%8", "%9", "%10", "%12"])
        XCTAssertEqual(source.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(source.counts.total, 3)
        XCTAssertEqual(snapshot.alerts.count, 1)
        XCTAssertTrue(source.alerts.isEmpty) // A masked bell does not add another category.
    }

    func testReplacementAndEmptySnapshotDoNotRetainOldFacts() throws {
        var reducer = ActivityReducer()
        XCTAssertEqual(reducer.sources, [])
        XCTAssertEqual(reducer.counts, ActivityCounts())
        reducer.replace(try fixture("multiple-linked"), for: local)
        reducer.replace(try fixture("renamed-nullable"), for: local)
        XCTAssertEqual(reducer.sources.count, 1)
        XCTAssertEqual(reducer.sources[0].rows.count, 1)
        XCTAssertEqual(reducer.counts, ActivityCounts(working: 1))
        reducer.replace(try fixture("native"), for: local)
        XCTAssertEqual(reducer.sources[0].alerts.count, 1)
        reducer.replace(try fixture("stale"), for: local)
        XCTAssertEqual(reducer.sources[0].diagnostics.count, 1)
        reducer.replace(try fixture("empty"), for: local)
        XCTAssertEqual(reducer.sources.count, 1) // Empty is reachable, not unavailable.
        XCTAssertEqual(reducer.sources[0].snapshot.agents, [])
        XCTAssertEqual(reducer.sources[0].rows, [])
        XCTAssertEqual(reducer.sources[0].alerts, [])
        XCTAssertEqual(reducer.sources[0].diagnostics, [])
        XCTAssertEqual(reducer.sources[0].sessions, [])
        XCTAssertEqual(reducer.counts, ActivityCounts())
    }

    func testRejectedFrameCannotPartiallyReplaceCurrentSource() throws {
        var reducer = ActivityReducer()
        reducer.replace(try fixture("working"), for: local)
        let previous = reducer
        XCTAssertThrowsError(try reducer.replace(fixture("invalid/duplicate-agent"), for: local))
        XCTAssertEqual(reducer, previous)
        XCTAssertThrowsError(try reducer.replace(fixture("invalid/duplicate-alert"), for: local))
        XCTAssertEqual(reducer, previous)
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
        let snapshot = try fixture("working")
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
            ActivityPaneID(source: local, serverID: snapshot.serverID, paneID: "%7"),
            ActivityPaneID(source: next, serverID: snapshot.serverID, paneID: "%7"))
        let native = try fixture("native")
        XCTAssertNotEqual(SourceActivity(id: local, snapshot: native).alerts[0].id,
                          SourceActivity(id: next, snapshot: native).alerts[0].id)
    }

    func testServerReplacementOnSameConnectionRescopesEveryIdentity() throws {
        let old = try fixture("working")
        let restarted = try fixture("restarted")
        var reducer = ActivityReducer()
        reducer.replace(old, for: local)
        let previous = reducer.sources[0]
        reducer.replace(restarted, for: local)
        let current = reducer.sources[0]
        XCTAssertEqual(current.id, previous.id) // Connection did not change.
        XCTAssertNotEqual(current.rows[0].id, previous.rows[0].id)
        XCTAssertNotEqual(current.sessions[0].id, previous.sessions[0].id)
        XCTAssertNotEqual(ActivityPaneID(source: local, serverID: old.serverID, paneID: "%7"),
                          ActivityPaneID(source: local, serverID: restarted.serverID, paneID: "%7"))
        XCTAssertEqual(reducer.counts, ActivityCounts(attention: 1))
        let native = try fixture("native")
        let replacedNative = try ActivitySnapshot(serverID: restarted.serverID, agents: [], alerts: native.alerts)
        XCTAssertNotEqual(SourceActivity(id: local, snapshot: native).alerts[0].id,
                          SourceActivity(id: local, snapshot: replacedNative).alerts[0].id)
    }

    func testLinkedStatePrecedenceIncludingHiddenIsIndependentOfOrder() throws {
        let ranked: [ActivityState?] = [nil, .idle, .finished, .working, .attention]
        for (leftIndex, left) in ranked.enumerated() {
            for (rightIndex, right) in ranked.enumerated() {
                let winner = ranked[max(leftIndex, rightIndex)]
                let source = SourceActivity(id: local, snapshot: try linkedSnapshot(states: [left, right]))
                XCTAssertEqual(source.snapshot.agents.count, 2)
                XCTAssertEqual(source.rows.count, [left, right].compactMap { $0 }.count)
                XCTAssertEqual(source.counts, ActivityCounts(
                    attention: winner == .attention ? 1 : 0,
                    working: winner == .working ? 1 : 0,
                    finished: winner == .finished ? 1 : 0))
            }
        }
    }

    func testStaleReportsStayDiagnosticAndDoNotMakeLiveWork() throws {
        let ordinary = SourceActivity(id: local, snapshot: try fixture("stale"))
        XCTAssertTrue(ordinary.rows.isEmpty)
        XCTAssertEqual(ordinary.diagnostics.count, 1)
        XCTAssertEqual(ordinary.snapshot.agents[0].phase, .working)
        XCTAssertEqual(ordinary.counts, ActivityCounts())
        let team = SourceActivity(id: local, snapshot: try fixture("stale-team"))
        XCTAssertEqual(team.rows.count, 1)
        XCTAssertEqual(team.rows[0].agent.state, .idle)
        XCTAssertEqual(team.rows[0].agent.contextPressure, .critical)
        XCTAssertEqual(team.diagnostics.count, 1)
        XCTAssertEqual(team.alerts.count, 1)
        XCTAssertEqual(team.counts, ActivityCounts())
    }

    func testContextPressureIsSeparateFromCounts() throws {
        let source = SourceActivity(id: local, snapshot: try fixture("multiple-linked"))
        XCTAssertEqual(source.rows[0].agent.contextPressure, .warning)
        XCTAssertEqual(source.rows[1].agent.state, .idle)
        XCTAssertEqual(source.rows[1].agent.contextPressure, .warning)
        XCTAssertEqual(source.rows[2].agent.contextPressure, .warning)
        XCTAssertNil(source.rows[3].agent.contextPressure)
        XCTAssertEqual(source.rows[4].agent.contextPressure, .critical)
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

    private func linkedSnapshot(states: [ActivityState?]) throws -> ActivitySnapshot {
        var object = try JSONSerialization.jsonObject(with: fixtureData("renamed-nullable")) as! [String: Any]
        let original = (object["agents"] as! [[String: Any]])[0]
        object["agents"] = states.enumerated().map { index, state -> [String: Any] in
            var row = original
            row["session_id"] = "$\(index + 1)"
            row["state"] = state.map { $0.rawValue as Any } ?? NSNull()
            row["phase"] = state == .working ? "working" : state == .attention ? "waiting" : "idle"
            row["settlement"] = state == .finished ? "completed" : NSNull()
            row["role"] = state == .idle ? "lead" : NSNull()
            return row
        }
        return try SnapshotDecoder.decode(JSONSerialization.data(withJSONObject: object))
    }
}

private struct ActivityFixtureCase: Decodable {
    let name: String
    let frame: String?
    let counts: Counts

    struct Counts: Decodable {
        let working: Int
        let attention: Int
        let finished: Int

        var activityCounts: ActivityCounts {
            ActivityCounts(attention: attention, working: working, finished: finished)
        }
    }
}
