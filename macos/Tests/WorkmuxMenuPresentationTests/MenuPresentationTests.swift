import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuPresentation

final class MenuPresentationTests: XCTestCase {
    func testNoSourcesIsNotAnEmptyLiveSnapshot() throws {
        let unconfigured = MenuPresentation()
        let empty = MenuPresentation(sources: [try source(fixture: "empty")])

        XCTAssertEqual(unconfigured.state, .noSources)
        XCTAssertEqual(unconfigured.menuBarText, "Workmux")
        XCTAssertEqual(unconfigured.accessibilityLabel, "Workmux. No sources configured.")
        XCTAssertTrue(unconfigured.summary.contains("Monitoring is not started"))
        XCTAssertEqual(empty.state, .empty)
        XCTAssertEqual(empty.menuBarText, "⚠ 0  ♥ 0  ✓ 0")
        XCTAssertEqual(empty.unknownSourceCount, 0)
        XCTAssertEqual(empty.summary, "No visible agents.")
    }

    func testMenuBarImagesAreBinaryIndependentAndInFixedOrder() throws {
        let cases: [(Int, Int, Int, [String])] = [
            (0, 0, 0, ["rectangle.3.group"]),
            (0, 1, 0, ["rectangle.3.group", "heart.fill"]),
            (1, 0, 0, ["rectangle.3.group", "triangle.fill"]),
            (0, 0, 1, ["rectangle.3.group", "checkmark"]),
            (1, 1, 0, ["rectangle.3.group", "heart.fill", "triangle.fill"]),
            (0, 1, 1, ["rectangle.3.group", "heart.fill", "checkmark"]),
            (1, 0, 1, ["rectangle.3.group", "triangle.fill", "checkmark"]),
            (1, 1, 1, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        ]
        for (attention, working, finished, images) in cases {
            for multiplicity in [1, 8] {
                // Snapshot order deliberately differs from label order.
                let states = Array(repeating: ActivityState.attention, count: attention * multiplicity)
                    + Array(repeating: ActivityState.finished, count: finished * multiplicity)
                    + Array(repeating: ActivityState.working, count: working * multiplicity)
                let menu = MenuPresentation(sources: [try source(states: states)])
                XCTAssertEqual(menu.menuBarSystemImages, images)
                XCTAssertEqual(menu.menuBarUnknownText, "")
                XCTAssertEqual(menu.counts, ActivityCounts(
                    attention: attention * multiplicity, working: working * multiplicity,
                    finished: finished * multiplicity))
                XCTAssertEqual(menu.menuBarText,
                               "⚠ \(attention * multiplicity)  ♥ \(working * multiplicity)  ✓ \(finished * multiplicity)")
                XCTAssertTrue(menu.accessibilityLabel.contains("\(working * multiplicity) working"))
                XCTAssertTrue(menu.accessibilityLabel.contains("\(finished * multiplicity) finished"))
            }
        }
    }

    func testNativeAlertsShareOneTriangleWithAttentionWithoutBecomingAgents() throws {
        let cases: [(Int, Int, Int, [String])] = [
            (0, 0, 0, ["rectangle.3.group", "triangle.fill"]),
            (1, 0, 0, ["rectangle.3.group", "triangle.fill"]),
            (0, 1, 0, ["rectangle.3.group", "heart.fill", "triangle.fill"]),
            (0, 0, 1, ["rectangle.3.group", "triangle.fill", "checkmark"]),
            (1, 1, 0, ["rectangle.3.group", "heart.fill", "triangle.fill"]),
            (1, 0, 1, ["rectangle.3.group", "triangle.fill", "checkmark"]),
            (0, 1, 1, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"]),
            (1, 1, 1, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        ]
        for (attention, working, finished, images) in cases {
            for multiplicity in [1, 8] {
                let states = Array(repeating: ActivityState.attention, count: attention * multiplicity)
                    + Array(repeating: ActivityState.finished, count: finished * multiplicity)
                    + Array(repeating: ActivityState.working, count: working * multiplicity)
                let menu = MenuPresentation(sources: [
                    try source(states: states, hasNativeAlerts: true),
                    try source(id: "another-alert", states: [], hasNativeAlerts: true)
                ])
                XCTAssertEqual(menu.menuBarSystemImages, images)
                XCTAssertEqual(menu.counts, ActivityCounts(
                    attention: attention * multiplicity, working: working * multiplicity,
                    finished: finished * multiplicity))
                XCTAssertEqual(menu.menuBarText,
                               "⚠ \(attention * multiplicity)  ♥ \(working * multiplicity)  ✓ \(finished * multiplicity)")
                XCTAssertTrue(menu.accessibilityLabel.contains("Native window alerts present"))
                XCTAssertTrue(menu.accessibilityLabel.contains("\(working * multiplicity) working"))
                XCTAssertEqual(menu.state, .active)
            }
        }
    }

    func testNativeOnlyAndIdleTeamAlertsClearOnReplacementAndFailure() throws {
        let native = try source(fixture: "native-alert-only")
        var menu = MenuPresentation(sources: [native])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "triangle.fill"])
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertTrue(menu.sources[0].sessions.isEmpty)
        XCTAssertTrue(menu.hasNativeAlerts)
        XCTAssertEqual(menu.summary, "Live activity.")
        XCTAssertTrue(menu.accessibilityLabel.contains("0 agents need attention"))
        XCTAssertTrue(menu.accessibilityLabel.contains("Native window alerts present"))

        menu = MenuPresentation(sources: [try source(states: [.idle], teamContext: 75, hasNativeAlerts: true)])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "triangle.fill"])
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertEqual(menu.sources[0].sessions.flatMap(\.rows).count, 1)
        XCTAssertEqual(menu.state, .active)

        menu = MenuPresentation(sources: [try source(fixture: "empty")])
        XCTAssertFalse(menu.hasNativeAlerts)
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertFalse(menu.accessibilityLabel.contains("Native window alerts present"))
        XCTAssertEqual(menu.state, .empty)

        menu = MenuPresentation(sources: [native, MenuSource(id: "other", label: "Other", state: .offline)])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "triangle.fill"])
        XCTAssertEqual(menu.menuBarUnknownText, "? 1")
        XCTAssertEqual(menu.state, .partiallyUnavailable)
        menu = MenuPresentation(sources: [MenuSource(id: native.id, label: native.label, state: .offline)])
        XCTAssertFalse(menu.hasNativeAlerts)
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertEqual(menu.menuBarUnknownText, "? 1")
        XCTAssertEqual(menu.state, .offline)
    }

    func testMenuBarKeepsOnlyAppIconForUnconfiguredEmptyAndIdleStates() throws {
        let idle = try source(states: [.idle], teamContext: 75)
        for menu in [
            MenuPresentation(),
            MenuPresentation(sources: [try source(fixture: "empty")]),
            MenuPresentation(sources: [idle])
        ] {
            XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
            XCTAssertEqual(menu.menuBarUnknownText, "")
        }
        XCTAssertEqual(idle.counts.total, 0)
        XCTAssertEqual(idle.sessions.flatMap(\.rows).count, 1)
        XCTAssertEqual(MenuRowPresentation(row: idle.sessions[0].rows[0]).contextTone, .red)
    }

    func testMenuBarUnknownMarkerIsSeparateFromBinaryActivityImages() throws {
        let unknown = [
            MenuSource(id: "offline", label: "Offline host", state: .offline),
            MenuSource(id: "connecting", label: "Connecting host", state: .connecting)
        ]
        let menu = MenuPresentation(sources: [try source(states: [.attention, .finished, .working])] + unknown)
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        XCTAssertEqual(menu.menuBarUnknownText, "? 2")
        XCTAssertEqual(menu.menuBarText, "⚠ 1  ♥ 1  ✓ 1  ? 2")
        XCTAssertTrue(menu.accessibilityLabel.contains("2 sources have unknown counts"))
        XCTAssertEqual(menu.state, .partiallyUnavailable)

        let unavailable = MenuPresentation(sources: unknown)
        XCTAssertEqual(unavailable.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertEqual(unavailable.menuBarUnknownText, "? 2")
        XCTAssertEqual(unavailable.menuBarText, "Workmux  ? 2")
        XCTAssertEqual(unavailable.state, .connecting)
    }

    func testMenuBarImagesClearOnZeroReplacementAndSourceFailure() throws {
        let live = try source(states: [.working, .attention, .finished])
        var menu = MenuPresentation(sources: [live])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        menu = MenuPresentation(sources: [try source(states: [])])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertEqual(menu.menuBarUnknownText, "")
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertEqual(menu.state, .empty)

        menu = MenuPresentation(sources: [live])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        menu = MenuPresentation(sources: [MenuSource(id: live.id, label: live.label, state: .offline)])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertEqual(menu.menuBarUnknownText, "? 1")
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertEqual(menu.sources[0].sessions, [])
        XCTAssertEqual(menu.state, .offline)
    }

    func testMenuBarAggregatesCategoriesAcrossSourcesWithoutRepeatingImages() throws {
        let menu = MenuPresentation(sources: [
            try source(id: "attention", states: [.attention, .attention]),
            try source(id: "finished", states: [.finished, .finished, .finished, .finished]),
            try source(id: "working", states: [.working, .working, .working])
        ])
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        XCTAssertEqual(menu.menuBarUnknownText, "")
        XCTAssertEqual(menu.counts, ActivityCounts(attention: 2, working: 3, finished: 4))
        XCTAssertEqual(menu.menuBarText, "⚠ 2  ♥ 3  ✓ 4")
        XCTAssertTrue(menu.accessibilityLabel.contains("2 agents need attention, 3 working, 4 finished"))
    }

    func testCountLabelsUseUniqueLivePanesNotLinkedLocations() throws {
        let menu = MenuPresentation(sources: [try source(fixture: "multiple-linked")])
        XCTAssertEqual(menu.sources[0].sessions.flatMap(\.rows).count, 8)
        XCTAssertEqual(menu.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(menu.state, .active)
        XCTAssertEqual(menu.menuBarText, "⚠ 1  ♥ 1  ✓ 1")
        XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group", "heart.fill", "triangle.fill", "checkmark"])
        XCTAssertEqual(menu.accessibilityLabel, "Workmux. 1 agent needs attention, 1 working, 1 finished. Live agent activity.")
    }

    func testIdenticalPaneIDsOnDifferentSourcesCountSeparately() throws {
        let menu = MenuPresentation(sources: [
            try source(id: "local", label: "Mac", fixture: "multiple-linked"),
            try source(id: "remote", label: "devbox", fixture: "multiple-linked")
        ])
        XCTAssertEqual(menu.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        XCTAssertEqual(menu.menuBarText, "⚠ 2  ♥ 2  ✓ 2")
        XCTAssertTrue(menu.accessibilityLabel.contains("2 agents need attention"))
        XCTAssertNotEqual(menu.sources[0].sessions[0].id, menu.sources[1].sessions[0].id)
    }

    func testConnectingAndOfflineAreUnknownNotZero() {
        for state in [MenuSourceState.connecting, .offline] {
            let menu = MenuPresentation(sources: [MenuSource(id: "remote", label: "devbox", state: state)])
            XCTAssertEqual(menu.counts, ActivityCounts())
            XCTAssertEqual(menu.unknownSourceCount, 1)
            XCTAssertEqual(menu.menuBarText, "Workmux  ? 1")
            XCTAssertEqual(menu.menuBarSystemImages, ["rectangle.3.group"])
            XCTAssertEqual(menu.menuBarUnknownText, "? 1")
            XCTAssertFalse(menu.menuBarText.contains("✓ 0"))
            XCTAssertTrue(menu.accessibilityLabel.hasPrefix("Workmux. 1 source has unknown counts."))
            XCTAssertTrue(menu.accessibilityLabel.contains(menu.summary))
            XCTAssertTrue(menu.summary.contains("unknown"))
            XCTAssertTrue(menu.sources[0].statusDescription.contains("counts unknown"))
            XCTAssertNil(menu.sources[0].activity)
            XCTAssertEqual(menu.sources[0].sessions, [])
        }
        XCTAssertEqual(MenuPresentation(sources: [MenuSource(id: "a", label: "A", state: .connecting)]).state, .connecting)
        XCTAssertEqual(MenuPresentation(sources: [MenuSource(id: "a", label: "A", state: .offline)]).state, .offline)
    }

    func testAccessibleLabelsDistinguishConnectionAndZeroCountStates() throws {
        let connecting = MenuPresentation(sources: [MenuSource(id: "a", label: "A", state: .connecting)])
        let offline = MenuPresentation(sources: [MenuSource(id: "a", label: "A", state: .offline)])
        XCTAssertNotEqual(connecting.accessibilityLabel, offline.accessibilityLabel)
        XCTAssertTrue(connecting.accessibilityLabel.contains("Connecting"))
        XCTAssertTrue(offline.accessibilityLabel.contains("offline"))
        XCTAssertTrue(offline.accessibilityLabel.contains("Retrying automatically"))
        XCTAssertEqual(offline.sources[0].statusDescription,
                       "Offline — counts unknown. Retrying automatically.")
        XCTAssertFalse(offline.sources[0].statusDescription.contains("Reload"))

        let idleAgents = try fixture("multiple-linked").agents.filter { $0.state == .idle }
        let idleActivity = SourceActivity(id: connection("a"), snapshot: try ActivitySnapshot(agents: idleAgents))
        let idle = MenuPresentation(sources: [MenuSource(id: "a", label: "A", state: .live(idleActivity))])
        let empty = MenuPresentation(sources: [try source(fixture: "empty")])
        XCTAssertEqual(idle.menuBarText, empty.menuBarText)
        XCTAssertNotEqual(idle.accessibilityLabel, empty.accessibilityLabel)
        XCTAssertTrue(idle.accessibilityLabel.contains("idle team members"))
        XCTAssertTrue(empty.accessibilityLabel.contains("No visible agents"))
    }

    func testPartialAvailabilityKeepsHealthyCountsAndUnknownMarker() throws {
        let menu = MenuPresentation(sources: [
            try source(fixture: "multiple-linked"),
            MenuSource(id: "offline", label: "buildbox", state: .offline),
            MenuSource(id: "connecting", label: "devbox", state: .connecting)
        ])
        XCTAssertEqual(menu.state, .partiallyUnavailable)
        XCTAssertEqual(menu.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(menu.unknownSourceCount, 2)
        XCTAssertEqual(menu.menuBarText, "⚠ 1  ♥ 1  ✓ 1  ? 2")
        XCTAssertTrue(menu.accessibilityLabel.contains("2 sources have unknown counts"))
        XCTAssertTrue(menu.summary.contains("live sources only"))
    }

    func testReplacingLiveStateWithOfflineDropsAllRowsAndCounts() throws {
        let live = try source(fixture: "multiple-linked")
        var menu = MenuPresentation(sources: [live])
        XCTAssertEqual(menu.counts.total, 3)
        menu = MenuPresentation(sources: [MenuSource(id: live.id, label: live.label, state: .offline)])
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertEqual(menu.sources[0].sessions, [])
        XCTAssertEqual(menu.state, .offline)
        XCTAssertEqual(menu.unknownSourceCount, 1)
    }

    func testIdleRowsAreVisibleButDoNotProduceCounts() throws {
        let agents = try fixture("multiple-linked").agents.filter { $0.state == .idle }
        let activity = SourceActivity(id: connection("idle"), snapshot: try ActivitySnapshot(agents: agents))
        let menu = MenuPresentation(sources: [MenuSource(id: "idle", label: "Mac", state: .live(activity))])
        XCTAssertEqual(menu.state, .idle)
        XCTAssertEqual(menu.counts.total, 0)
        XCTAssertFalse(menu.sources[0].sessions.flatMap(\.rows).isEmpty)
        XCTAssertTrue(menu.summary.contains("idle team members"))
    }

    func testSourceAndSessionOrderAndStableIDsArePreserved() throws {
        let first = try source(id: "z", label: "Z", fixture: "multiple-linked")
        let second = try source(id: "a", label: "A", fixture: "renamed-nullable")
        let menu = MenuPresentation(sources: [first, second])
        XCTAssertEqual(menu.sources.map(\.id), ["z", "a"])
        XCTAssertEqual(menu.sources[0].sessions.map(\.id.sessionID), ["$1", "$3"])
        XCTAssertEqual(menu.sources[0].sessions.map(\.name), ["backend", "mirror"])
        let originalRows = first.activity!.rows
        XCTAssertEqual(menu.sources[0].sessions.flatMap(\.rows).map(\.id), originalRows.map(\.id))
        XCTAssertEqual(menu.sources[0].statusDescription, "Live")
    }

    func testStateDescriptionsSymbolsAndIdleDimming() throws {
        let expected: [(ActivityState, String, String, Bool)] = [
            (.attention, "Needs attention", "⚠", false),
            (.working, "Working", "♥", false),
            (.finished, "Finished", "✓", false),
            (.idle, "Idle team member", "", true)
        ]
        for (state, description, symbol, dimmed) in expected {
            let row = try row(state: state)
            XCTAssertEqual(row.stateDescription, description)
            XCTAssertEqual(row.stateSymbol, symbol)
            XCTAssertEqual(row.isDimmed, dimmed)
            XCTAssertTrue(row.accessibilityLabel.contains(description))
            XCTAssertNil(row.contextTone)
            XCTAssertEqual(row.contextSymbol, "")
            XCTAssertNil(row.contextDescription)
        }
        XCTAssertTrue(try row(state: .finished).helpText.contains("not a success indicator"))
        XCTAssertTrue(try row(state: .finished).accessibilityLabel.contains("not a success indicator"))
    }

    func testContextThresholdsAndToneAreIndependentOfActivity() throws {
        let cases: [(Double?, MenuContextTone?)] = [
            (nil, nil), (0, nil), (49.99, nil), (50, .amber),
            (64.99, .amber), (65, .red), (100, .red), (125, .red)
        ]
        for state in ActivityState.allCases {
            for (percentage, tone) in cases {
                let row = try row(state: state, teamContext: percentage)
                XCTAssertEqual(row.contextTone, tone)
                XCTAssertEqual(row.contextSymbol, tone == nil ? "" : "!")
                XCTAssertEqual(row.isDimmed, state == .idle)
                XCTAssertEqual(row.row.agent.state, state)
                if tone == nil {
                    XCTAssertNil(row.contextDescription)
                    XCTAssertFalse(row.accessibilityLabel.contains("context usage"))
                } else {
                    XCTAssertNotNil(row.contextDescription)
                    XCTAssertTrue(row.accessibilityLabel.contains(row.contextDescription!))
                }
            }
        }
        XCTAssertEqual(try row(teamContext: 50).contextDescription,
                       "Elevated context usage (50 to less than 65 percent)")
        XCTAssertEqual(try row(teamContext: 65).contextDescription,
                       "High context usage (65 percent or higher)")
    }

    func testTitleFallbackHandlesNullEmptyAndWhitespace() throws {
        for title in [nil, "", "   ", "\t\n"] as [String?] {
            XCTAssertEqual(try row(title: title, windowName: "review").title, "review")
        }
        for window in ["", "   ", "\t\n"] {
            XCTAssertEqual(try row(title: nil, windowName: window).title, "Pane %7")
        }
        XCTAssertEqual(try row(title: "  explicit title  ", windowName: "review").title, "  explicit title  ")
    }

    func testUnknownPaneIndexUsesStablePaneIDInPresentation() throws {
        let known = try row(paneIndex: 3)
        let unknown = try row(paneIndex: nil)
        XCTAssertEqual(known.locationLabel, "2.3")
        XCTAssertEqual(unknown.locationLabel, "2 · %7")
        XCTAssertTrue(unknown.accessibilityLabel.contains("pane %7"))
        XCTAssertEqual(known.id, unknown.id)
    }

    func testLongUnicodeAndMarkdownRemainLiteralAndAvailableToAccessibility() throws {
        let title = String(repeating: "修正 👩🏽‍💻 e\u{301} [review](literal) *text* ", count: 30)
        let row = try row(title: title)
        XCTAssertEqual(row.title, title)
        XCTAssertTrue(row.accessibilityLabel.contains(title))
        XCTAssertTrue(row.helpText.contains(title))
        XCTAssertEqual(row.id.location.paneID, "%7")
        let source = MenuSource(id: "literal", label: "[Mac](literal) *name*", state: .connecting)
        XCTAssertEqual(source.label, "[Mac](literal) *name*")
    }

    func testManyRowsKeepAllIdentitiesOrderAndLongUnicodeGroupLabels() throws {
        let label = String(repeating: "開発 🧑🏽‍💻 café [literal] *text* · ", count: 12)
        let agents = try (0..<150).map { index in
            try ActivityAgent(
                sessionID: index < 75 ? "$1" : "$2", sessionName: label,
                windowID: "@\(index / 3)", windowIndex: index / 3,
                windowName: "Window \(index / 3)", paneID: "%\(index)", paneIndex: index % 3,
                title: "\(label)\(index)", state: .working, teamContext: nil)
        }
        let activity = SourceActivity(id: connection("many"), snapshot: try ActivitySnapshot(agents: agents))
        let menu = MenuPresentation(sources: [MenuSource(id: "many", label: label, state: .live(activity))])
        let rows = menu.sources[0].sessions.flatMap(\.rows)
        XCTAssertEqual(menu.sources[0].label, label)
        XCTAssertEqual(menu.sources[0].sessions.map(\.name), [label, label])
        XCTAssertEqual(menu.sources[0].sessions.map(\.id.sessionID), ["$1", "$2"])
        XCTAssertEqual(rows.count, 150)
        XCTAssertEqual(Set(rows.map(\.id)).count, 150)
        XCTAssertEqual(rows.map(\.id), activity.rows.map(\.id))
        XCTAssertEqual(rows.map(\.agent.paneID), (0..<150).map { "%\($0)" })
        XCTAssertEqual(MenuRowPresentation(row: rows[149]).title, "\(label)149")
        XCTAssertEqual(menu.counts, ActivityCounts(working: 150))
    }

    private func connection(_ sourceID: String) -> SourceConnectionID {
        SourceConnectionID(sourceID: sourceID,
                           connectionID: UUID(uuidString: "00000000-0000-0000-0000-000000000001")!)
    }

    private func source(id: String = "local", label: String = "Mac", fixture name: String) throws -> MenuSource {
        let activity = SourceActivity(id: connection(id), snapshot: try fixture(name))
        return MenuSource(id: id, label: label, state: .live(activity))
    }

    private func source(
        id: String = "local", states: [ActivityState], teamContext: Double? = nil,
        hasNativeAlerts: Bool = false
    ) throws -> MenuSource {
        let agents = try states.enumerated().map { index, state in
            try ActivityAgent(
                sessionID: "$1", sessionName: "backend", windowID: "@1", windowIndex: 1,
                windowName: "Agents", paneID: "%\(index)", paneIndex: index,
                title: "Agent \(index)", state: state, teamContext: teamContext)
        }
        let activity = SourceActivity(id: connection(id), snapshot: try ActivitySnapshot(
            agents: agents, hasNativeAlerts: hasNativeAlerts))
        return MenuSource(id: id, label: id, state: .live(activity))
    }

    private func fixture(_ name: String) throws -> ActivitySnapshot {
        // Reuse producer fixtures, not a second JSON schema or fixture copy.
        let repository = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        let data = try Data(contentsOf: repository
            .appendingPathComponent("tests/fixtures/activity")
            .appendingPathComponent(name + ".json"))
        return try SnapshotDecoder.decode(data)
    }

    private func row(
        state: ActivityState = .working,
        title: String? = "Agent",
        windowName: String = "Window",
        paneIndex: Int? = 1,
        teamContext: Double? = nil
    ) throws -> MenuRowPresentation {
        let agent = try ActivityAgent(
            sessionID: "$1", sessionName: "backend", windowID: "@4", windowIndex: 2,
            windowName: windowName, paneID: "%7", paneIndex: paneIndex,
            title: title, state: state, teamContext: teamContext)
        let activity = SourceActivity(id: connection("local"), snapshot: try ActivitySnapshot(agents: [agent]))
        return MenuRowPresentation(row: activity.rows[0])
    }
}
