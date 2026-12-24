import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuPresentation

final class MenuPresentationTests: XCTestCase {
    func testEverySharedCaseMatchesGlyphsCountsAndIndependentUnknownSources() throws {
        let cases = try JSONDecoder().decode([MenuFixtureCase].self, from: fixtureData("cases"))
        for item in cases {
            let menu: MenuPresentation
            if let frame = item.frame {
                menu = MenuPresentation(sources: [try source(fixture: String(frame.dropLast(5)))])
            } else {
                menu = MenuPresentation(sources: [unavailable()])
            }
            XCTAssertEqual(menu.activityGlyphs, item.glyphs, item.name)
            XCTAssertEqual(menu.counts, item.counts.value, item.name)
            XCTAssertEqual(menu.unknownSourceCount, item.unknown, item.name)
            XCTAssertEqual(menu.menuBarText, item.unknown > 0 ? "? \(item.unknown)" : item.glyphs, item.name)
        }
    }

    func testAllEightClosedItemCombinationsHaveFixedOrderAndNoActivityCounts() throws {
        let names = ["empty", "working", "question", "finished", "working-question",
                     "working-finished", "native-finished", "all"]
        let expected = ["", "♥", "▲", "✓", "♥ ▲", "♥ ✓", "▲ ✓", "♥ ▲ ✓"]
        for (name, glyphs) in zip(names, expected) {
            let menu = MenuPresentation(sources: [try source(fixture: name)])
            XCTAssertEqual(menu.menuBarText, glyphs, name)
            XCTAssertFalse(menu.menuBarText.contains("0"), name)
            let duplicated = MenuPresentation(sources: [try source(id: "a", fixture: name),
                                                        try source(id: "b", fixture: name)])
            XCTAssertEqual(duplicated.menuBarText, glyphs, name)
        }
        let many = MenuPresentation(sources: [try source(fixture: "many")])
        XCTAssertEqual(many.menuBarText, "♥")
        XCTAssertEqual(many.counts.working, 20)
    }

    func testIconOnlyClearingAndUnavailableTransitionsAreIndependent() throws {
        XCTAssertEqual(MenuPresentation().menuBarText, "") // The view retains the app icon.
        var menu = MenuPresentation(sources: [try source(fixture: "all")])
        XCTAssertEqual(menu.menuBarText, "♥ ▲ ✓")
        menu = MenuPresentation(sources: [try source(fixture: "empty")])
        XCTAssertEqual(menu.menuBarText, "")
        XCTAssertEqual(menu.state, .empty)
        menu = MenuPresentation(sources: [try source(fixture: "working"), unavailable(id: "other")])
        XCTAssertEqual(menu.menuBarText, "♥ ? 1")
        XCTAssertEqual(menu.counts, ActivityCounts(working: 1))
        XCTAssertEqual(menu.state, .partiallyUnavailable)
        menu = MenuPresentation(sources: [try source(fixture: "working"), try source(id: "other", fixture: "empty")])
        XCTAssertEqual(menu.menuBarText, "♥")
        menu = MenuPresentation(sources: [unavailable(), unavailable(id: "other")])
        XCTAssertEqual(menu.menuBarText, "? 2")
        XCTAssertEqual(menu.counts, ActivityCounts())
        XCTAssertTrue(menu.sources.allSatisfy { $0.sessions.isEmpty })
        menu = MenuPresentation(sources: [try source(fixture: "empty"), try source(id: "other", fixture: "empty")])
        XCTAssertEqual(menu.menuBarText, "")
    }

    func testLinkedLocationsCountOnceButEveryVisibleCategoryStillContributes() throws {
        let linked = MenuPresentation(sources: [try source(fixture: "multiple-linked")])
        XCTAssertEqual(linked.sources[0].sessions.flatMap(\.rows).count, 8)
        XCTAssertEqual(linked.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(linked.countsDescription, "1 working · 1 needs attention · 1 finished")
        let agents = try [agent(state: .working), agent(sessionID: "$2", state: .attention)]
        let menu = presentation(try snapshot(agents: agents))
        XCTAssertEqual(menu.counts, ActivityCounts(attention: 1))
        XCTAssertEqual(menu.menuBarText, "♥ ▲")
        let separateSources = MenuPresentation(sources: [try source(id: "a", fixture: "multiple-linked"),
                                                          try source(id: "b", fixture: "multiple-linked")])
        XCTAssertEqual(separateSources.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        XCTAssertEqual(separateSources.menuBarText, "♥ ▲ ✓")
    }

    func testNativeAlertsAreWindowOnlyAmberRowsAndNeverAgentCounts() throws {
        let native = MenuPresentation(sources: [try source(fixture: "native")])
        XCTAssertEqual(native.state, .active)
        XCTAssertEqual(native.counts.total, 0)
        XCTAssertEqual(native.windowAlertCount, 1)
        let session = try XCTUnwrap(native.sources[0].sessions.first)
        XCTAssertTrue(session.rows.isEmpty)
        let row = MenuAlertPresentation(row: try XCTUnwrap(session.alerts.first))
        XCTAssertEqual(row.stateSymbol, "▲")
        XCTAssertEqual(row.activityTone, .amber)
        XCTAssertEqual(row.locationLabel, "Window 2")
        XCTAssertTrue(row.accessibilityLabel.contains("Native window alert"))
        XCTAssertFalse(row.accessibilityLabel.lowercased().contains("pane"))
        XCTAssertTrue(native.accessibilityLabel.contains("1 native window alert"))
        XCTAssertTrue(native.accessibilityLabel.contains("0 agents need attention"))

        let idle = MenuPresentation(sources: [try source(fixture: "idle-native")])
        XCTAssertEqual(idle.counts.total, 0)
        XCTAssertEqual(idle.sources[0].sessions[0].entries.map(entryKind), ["agent", "agent", "alert"])
        let both = MenuPresentation(sources: [try source(fixture: "red-amber")])
        XCTAssertEqual(both.menuBarText, "▲")
        let entries = both.sources[0].sessions.flatMap(\.entries)
        XCTAssertEqual(entries.map(entryKind), ["agent", "alert"])
        if case .agent(let red) = entries[0] { XCTAssertEqual(red.activityTone, .red) }
        else { XCTFail("Expected red attention agent") }
    }

    func testMaskedAlertsNeverAddGlyphOrCountOrExpandedAlertRow() throws {
        for (name, glyph) in [("working-bell", "♥"), ("finished", "✓"), ("question-bell", "▲")] {
            let menu = MenuPresentation(sources: [try source(fixture: name)])
            XCTAssertFalse(try fixture(name).alerts.isEmpty)
            XCTAssertEqual(menu.menuBarText, glyph)
            XCTAssertEqual(menu.windowAlertCount, 0)
            XCTAssertTrue(menu.sources[0].sessions.flatMap(\.alerts).isEmpty)
        }
    }

    func testStalePublisherDiagnosticsAreLiveSourceHealthNotUnknownWork() throws {
        let stale = MenuPresentation(sources: [try source(fixture: "stale")])
        XCTAssertEqual(stale.unknownSourceCount, 0)
        XCTAssertEqual(stale.menuBarText, "")
        XCTAssertEqual(stale.counts.total, 0)
        XCTAssertEqual(stale.stalePublisherCount, 1)
        XCTAssertEqual(stale.sources[0].sessions.count, 1)
        XCTAssertTrue(stale.sources[0].sessions[0].rows.isEmpty)
        XCTAssertEqual(stale.sources[0].sessions[0].diagnostics.count, 1)
        XCTAssertTrue(stale.accessibilityLabel.contains("1 stale publisher report"))
        XCTAssertTrue(stale.summary.contains("Stale publisher"))
        if case .diagnostic(let row) = stale.sources[0].sessions[0].entries[0] {
            XCTAssertEqual(row.stateSymbol, "")
            XCTAssertEqual(row.stateDescription, "Stale publisher report")
            XCTAssertNotNil(row.publisherDescription)
        } else { XCTFail("Expected diagnostic, not work") }

        let team = MenuPresentation(sources: [try source(fixture: "stale-team")])
        XCTAssertEqual(team.menuBarText, "▲") // The separate visible native alert.
        XCTAssertEqual(team.counts.total, 0)
        XCTAssertEqual(team.unknownSourceCount, 0)
        XCTAssertEqual(team.sources[0].sessions[0].entries.map(entryKind), ["agent", "alert"])
        XCTAssertEqual(team.sources[0].sessions[0].diagnostics.count, 0) // No duplicate idle team row.
        let row = MenuRowPresentation(row: team.sources[0].sessions[0].rows[0])
        XCTAssertTrue(row.isDimmed)
        XCTAssertEqual(row.contextTone, .red)
        XCTAssertNotNil(row.publisherDescription)
    }

    func testHiddenSettlementsNeverAppearButTheirSnapshotFactsRemain() throws {
        let cleared = MenuPresentation(sources: [try source(fixture: "settled-cleared")])
        XCTAssertEqual(cleared.menuBarText, "")
        XCTAssertTrue(cleared.sources[0].sessions.isEmpty)
        XCTAssertEqual(cleared.sources[0].activity?.snapshot.agents.count, 1)
        XCTAssertEqual(cleared.sources[0].activity?.snapshot.agents[0].settlement, .completed)
    }

    func testSessionMergeIncludesAlertOnlyAndStaleOnlyGroupsInHostOrder() throws {
        let agents = try [
            agent(sessionID: "$2", sessionName: "backend", windowID: "@2", windowIndex: 1, paneID: "%2", state: .idle),
            agent(sessionID: "$2", sessionName: "backend", windowID: "@2", windowIndex: 1, paneID: "%3", state: .working),
            agent(sessionID: "$2", sessionName: "backend", windowID: "@4", windowIndex: 3, paneID: "%4", state: .working),
            agent(sessionID: "$4", sessionName: "stale only", paneID: "%5", state: nil, health: .stale)
        ]
        let alerts = try [alert(sessionID: "$1", sessionName: "amber only", windowIndex: 0),
                          alert(sessionID: "$2", sessionName: "backend", windowID: "@3", windowIndex: 2)]
        let menu = presentation(try snapshot(agents: agents, alerts: alerts))
        let sessions = menu.sources[0].sessions
        XCTAssertEqual(sessions.map(\.name), ["amber only", "backend", "stale only"])
        XCTAssertEqual(sessions.map(\.id.sessionID), ["$1", "$2", "$4"])
        XCTAssertEqual(sessions[1].entries.map(entryKind), ["agent", "agent", "alert", "agent"])
        XCTAssertEqual(sessions[1].rows.map(\.agent.paneID), ["%2", "%3", "%4"])
        XCTAssertEqual(sessions[2].diagnostics.map(\.agent.paneID), ["%5"])
    }

    func testSourceConfigurationOrderAndLiteralDuplicateLabelsKeepStableIdentity() throws {
        let first = try source(id: "z", label: "[literal] *name*", fixture: "multiple-linked")
        let second = try source(id: "a", label: "[literal] *name*", fixture: "renamed-nullable")
        let menu = MenuPresentation(sources: [first, second])
        XCTAssertEqual(menu.sources.map(\.id), ["z", "a"])
        XCTAssertNotEqual(menu.sources[0].sessions[0].id, menu.sources[1].sessions[0].id)
        let renamed = MenuSource(id: first.id, label: "Renamed 👩🏽‍💻", state: first.state)
        XCTAssertEqual(renamed.sessions.map(\.id), first.sessions.map(\.id))
        XCTAssertEqual(renamed.sessions.flatMap(\.rows).map(\.id), first.sessions.flatMap(\.rows).map(\.id))
        XCTAssertEqual(renamed.label, "Renamed 👩🏽‍💻")
    }

    func testSourceStatesAndRecoveryActionsUseDomainFactsWithoutInferringPolicy() {
        let launch = SourceFailure(reason: .launchFailed, recovery: .edit)
        let mismatch = SourceFailure(reason: .unsupportedVersion, recovery: .update)
        let states: [(SourceState, String, String?)] = [
            (.connecting, "Connecting", nil),
            (.retrying(launch, retryAt: .seconds(2)), "Reconnecting", "Edit Source…"),
            (.intervention(mismatch), "Needs attention", "Review Source…"),
            (.intervention(SourceFailure(reason: .decodingFailed, recovery: .retry)), "Needs attention", "Retry Now")
        ]
        for (state, status, action) in states {
            let source = MenuSource(id: "remote", label: "devbox", state: state)
            XCTAssertTrue(source.statusDescription.contains(status))
            XCTAssertTrue(source.statusDescription.contains("counts unknown"))
            XCTAssertEqual(source.recoveryActionTitle, action)
            XCTAssertTrue(source.canRetry)
            XCTAssertNil(source.activity)
            XCTAssertEqual(source.counts.total, 0)
            XCTAssertTrue(source.sessions.isEmpty)
            XCTAssertEqual(MenuPresentation(sources: [source]).countsDescription, "Agent counts unknown")
        }
        let update = MenuSource(id: "a", label: "A", state: .intervention(mismatch))
        XCTAssertTrue(update.failureDescription?.contains("Update Workmux on the source and this app") == true)
        XCTAssertFalse(update.failureDescription?.lowercased().contains("authentication") == true)
    }

    func testEveryTypedFailureHasPayloadFreeExplanationAndOneRecoveryAction() {
        let reasons: [SourceFailure.Reason] = [.launchFailed, .workmuxNotFound, .tmuxNotFound,
            .lookupFailed, .decodingFailed, .unsupportedVersion,
            .timedOut, .endOfFile, .exited(status: 255), .signalled(signal: 15),
            .readFailed(stream: .stderr, code: 5), .cancelled]
        for reason in reasons {
            let source = MenuSource(id: "id", label: "private label", state: .retrying(
                SourceFailure(reason: reason, recovery: .retry), retryAt: .seconds(1)))
            XCTAssertFalse(source.failureDescription?.isEmpty ?? true)
            XCTAssertFalse(source.failureDescription?.contains("private label") ?? true)
            XCTAssertFalse(source.failureDescription?.lowercased().contains("authentication") ?? true)
            XCTAssertEqual(source.recoveryAction, .retry)
            XCTAssertEqual(source.recoveryActionTitle, "Retry Now")
        }
    }

    func testKnownMissingToolsAndUnknownLookupExplainOnlyVerifiedFacts() throws {
        let cases: [(SourceFailure.Reason, SourceFailure.Recovery, String, String)] = [
            (.workmuxNotFound, .edit, "Workmux not found on the source. Check the executable path.", "Edit Source…"),
            (.tmuxNotFound, .edit, "tmux not found on the source. Install tmux or correct its PATH.", "Edit Source…"),
            (.lookupFailed, .retry, "Tool lookup failed. Check the connection and source settings.", "Retry Now")
        ]
        for (reason, recovery, description, action) in cases {
            let state = SourceState.retrying(SourceFailure(reason: reason, recovery: recovery), retryAt: .seconds(5))
            let failed = MenuSource(id: "other", label: "Private source label", state: state)
            let menu = MenuPresentation(sources: [try source(fixture: "working"), failed])
            XCTAssertEqual(failed.failureDescription, description)
            XCTAssertEqual(failed.recoveryActionTitle, action)
            XCTAssertEqual(failed.recoveryAction, recovery)
            XCTAssertEqual(failed.state, state)
            XCTAssertTrue(failed.statusDescription.contains("Reconnecting"))
            XCTAssertFalse(description.lowercased().contains("authentication"))
            XCTAssertFalse(description.contains("Private source label"))
            XCTAssertEqual(menu.menuBarText, "♥ ? 1")
            XCTAssertEqual(menu.counts, ActivityCounts(working: 1))
            XCTAssertTrue(failed.sessions.isEmpty)
        }
    }

    func testTimeoutExplanationDoesNotClaimAWatchSpecificDeadline() {
        let failed = MenuSource(id: "source", label: "Source", state: .retrying(
            SourceFailure(reason: .timedOut, recovery: .retry), retryAt: .seconds(1)))
        XCTAssertEqual(failed.failureDescription, "The source did not respond in time.")
        XCTAssertEqual(failed.recoveryActionTitle, "Retry Now")
        XCTAssertFalse(failed.failureDescription?.contains("30") ?? true)
    }

    func testNoSourcesIdleAndLiveEmptyRemainAccessibleDistinctStates() throws {
        let noSources = MenuPresentation()
        let empty = MenuPresentation(sources: [try source(fixture: "empty")])
        let idle = MenuPresentation(sources: [try source(fixture: "team-cleared")])
        XCTAssertEqual(noSources.state, .noSources)
        XCTAssertEqual(empty.state, .empty)
        XCTAssertEqual(idle.state, .idle)
        XCTAssertEqual(noSources.menuBarText, empty.menuBarText)
        XCTAssertEqual(empty.menuBarText, idle.menuBarText)
        XCTAssertEqual(noSources.accessibilityLabel, "Workmux. No sources configured.")
        XCTAssertNotEqual(empty.accessibilityLabel, idle.accessibilityLabel)
        XCTAssertTrue(idle.accessibilityLabel.contains("idle team members"))
        let menu = MenuPresentation(sources: [try source(fixture: "working")], notice: "Invalid settings. Monitoring unchanged.")
        XCTAssertEqual(menu.menuBarText, "♥")
        XCTAssertNotNil(menu.notice)
    }

    func testFinishedAttentionAndIdleWordingTonesAndAccessibility() throws {
        let cases: [(ActivityState, String, String, MenuActivityTone?, Bool)] = [
            (.attention, "Needs attention", "▲", .red, false),
            (.working, "Working", "♥", nil, false),
            (.finished, "Finished", "✓", .green, false),
            (.idle, "Idle team member", "", nil, true)
        ]
        for (state, description, symbol, tone, dimmed) in cases {
            let row = try row(state: state)
            XCTAssertEqual(row.stateDescription, description)
            XCTAssertEqual(row.stateSymbol, symbol)
            XCTAssertEqual(row.activityTone, tone)
            XCTAssertEqual(row.isDimmed, dimmed)
            XCTAssertTrue(row.accessibilityLabel.contains(description))
        }
        let finished = try row(state: .finished)
        XCTAssertFalse(finished.accessibilityLabel.contains("success"))
        XCTAssertFalse(finished.helpText.contains("success"))
    }

    func testContextThresholdsRemainIndependentOfActivityAndIdleDimming() throws {
        let cases: [(Double?, MenuContextTone?)] = [(nil, nil), (0, nil), (49.99, nil),
            (50, .amber), (64.99, .amber), (65, .red), (100, .red), (125, .red)]
        for state in ActivityState.allCases {
            for (percentage, tone) in cases {
                let row = try row(state: state, teamContext: percentage)
                XCTAssertEqual(row.contextTone, tone)
                XCTAssertEqual(row.contextSymbol, tone == nil ? "" : "!")
                XCTAssertEqual(row.isDimmed, state == .idle)
                XCTAssertEqual(row.row.agent.state, state)
                XCTAssertEqual(row.contextDescription == nil, tone == nil)
            }
        }
        XCTAssertTrue(try row(teamContext: 50).accessibilityLabel.contains("50 to less than 65 percent"))
        XCTAssertTrue(try row(teamContext: 65).accessibilityLabel.contains("65 percent or higher"))
    }

    func testLiteralLongLabelsFallbackAndUnknownPaneIndex() throws {
        let title = String(repeating: "修正 👩🏽‍💻 e\u{301} [review](literal) *text* ", count: 30)
        let long = try row(title: title)
        XCTAssertEqual(long.title, title)
        XCTAssertTrue(long.accessibilityLabel.contains(title))
        XCTAssertTrue(long.helpText.contains(title))
        for title in [nil, "", "   ", "\t\n"] as [String?] {
            XCTAssertEqual(try row(title: title, windowName: "review").title, "review")
        }
        XCTAssertEqual(try row(title: nil, windowName: " ").title, "Pane %7")
        let known = try row(paneIndex: 3), unknown = try row(paneIndex: nil)
        XCTAssertEqual(known.locationLabel, "2.3")
        XCTAssertEqual(unknown.locationLabel, "2 · %7")
        XCTAssertTrue(unknown.accessibilityLabel.contains("pane %7"))
        XCTAssertEqual(known.id, unknown.id)
    }

    func testManyRowsAndDuplicateSessionNamesNeverLoseIdentitiesOrOrder() throws {
        let label = String(repeating: "開発 🧑🏽‍💻 café [literal] *text* · ", count: 12)
        let agents = try (0..<150).map { index in
            try agent(sessionID: index < 75 ? "$1" : "$2", sessionName: label,
                      windowID: "@\(index / 3)", windowIndex: index / 3, paneID: "%\(index)",
                      title: "\(label)\(index)", state: .working)
        }
        let menu = presentation(try snapshot(agents: agents), label: label)
        let sessions = menu.sources[0].sessions
        let rows = sessions.flatMap(\.rows)
        XCTAssertEqual(sessions.map(\.name), [label, label])
        XCTAssertEqual(sessions.map(\.id.sessionID), ["$1", "$2"])
        XCTAssertEqual(rows.count, 150)
        XCTAssertEqual(Set(rows.map(\.id)).count, 150)
        XCTAssertEqual(rows.map(\.agent.paneID), (0..<150).map { "%\($0)" })
        XCTAssertEqual(MenuRowPresentation(row: rows[149]).title, "\(label)149")
        XCTAssertEqual(menu.counts.working, 150)
        XCTAssertEqual(menu.menuBarText, "♥")
    }

    private func unavailable(id: String = "local") -> MenuSource {
        MenuSource(id: id, label: "Unavailable", state: .retrying(
            SourceFailure(reason: .endOfFile, recovery: .retry), retryAt: .seconds(1)))
    }
    private func connection(_ id: String) -> SourceConnectionID {
        SourceConnectionID(sourceID: id, connectionID: UUID(uuidString: "00000000-0000-0000-0000-000000000001")!)
    }
    private func source(id: String = "local", label: String = "Mac", fixture name: String) throws -> MenuSource {
        MenuSource(id: id, label: label, state: .live(SourceActivity(id: connection(id), snapshot: try fixture(name))))
    }
    private func presentation(_ snapshot: ActivitySnapshot, label: String = "Mac") -> MenuPresentation {
        MenuPresentation(sources: [MenuSource(id: "local", label: label,
            state: .live(SourceActivity(id: connection("local"), snapshot: snapshot)))])
    }
    private func snapshot(agents: [ActivityAgent], alerts: [ActivityAlert] = []) throws -> ActivitySnapshot {
        try ActivitySnapshot(serverID: "synthetic server", agents: agents, alerts: alerts)
    }
    private func fixture(_ name: String) throws -> ActivitySnapshot { try SnapshotDecoder.decode(fixtureData(name)) }
    private func fixtureData(_ name: String) throws -> Data {
        let repository = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        return try Data(contentsOf: repository.appendingPathComponent("tests/fixtures/activity").appendingPathComponent(name + ".json"))
    }
    private func row(state: ActivityState = .working, title: String? = "Agent", windowName: String = "Window",
                     paneIndex: Int? = 1, teamContext: Double? = nil) throws -> MenuRowPresentation {
        let value = try agent(windowName: windowName, title: title, paneIndex: paneIndex, state: state, teamContext: teamContext)
        return MenuRowPresentation(row: SourceActivity(id: connection("local"), snapshot: try snapshot(agents: [value])).rows[0])
    }
    private func agent(sessionID: String = "$1", sessionName: String = "backend", windowID: String = "@4",
                       windowIndex: Int = 2, windowName: String = "Window", paneID: String = "%7",
                       title: String? = "Agent", paneIndex: Int? = 1, state: ActivityState?,
                       health: ActivityHealth? = .current, teamContext: Double? = nil) throws -> ActivityAgent {
        try ActivityAgent(sessionID: sessionID, sessionName: sessionName, windowID: windowID,
            windowIndex: windowIndex, windowName: windowName, paneID: paneID, paneIndex: paneIndex, title: title,
            phase: state == .working || health == .stale ? .working : state == .attention ? .waiting : .idle,
            settlement: state == .finished ? .completed : nil, health: health, role: .lead,
            teamContext: teamContext, state: state)
    }
    private func alert(sessionID: String, sessionName: String, windowID: String = "@1", windowIndex: Int) throws -> ActivityAlert {
        try ActivityAlert(sessionID: sessionID, sessionName: sessionName, windowID: windowID,
                          windowIndex: windowIndex, windowName: "Alert window", visible: true)
    }
    private func entryKind(_ entry: MenuSessionEntry) -> String {
        switch entry { case .agent: return "agent"; case .alert: return "alert"; case .diagnostic: return "diagnostic" }
    }
}

private struct MenuFixtureCase: Decodable {
    let name: String
    let frame: String?
    let glyphs: String
    let counts: Counts
    let unknown: Int
    struct Counts: Decodable {
        let attention: Int
        let working: Int
        let finished: Int
        var value: ActivityCounts { ActivityCounts(attention: attention, working: working, finished: finished) }
    }
}
