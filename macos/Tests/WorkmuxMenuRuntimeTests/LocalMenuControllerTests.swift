import Foundation
import XCTest
import WorkmuxActivity
import WorkmuxMenuPresentation
@testable import WorkmuxMenuRuntime

final class LocalMenuControllerTests: XCTestCase {
    @MainActor
    func testReportUpdatesMenuAndFailedSourceDoesNotHideHealthyLinkedCounts() async throws {
        let harness = try RuntimeTestHarness()
        let healthy = try harness.watcher("healthy", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        let broken = try harness.watcher("broken", body: "printf 'invalid JSON\\n'; exec /bin/sleep 30")
        try harness.writeSources([harness.source("healthy", executable: healthy), harness.source("broken", executable: broken)])
        var changes: [MenuPresentation] = []
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL)) { changes.append($0) }
        await controller.reload()
        let ready = await eventually { controller.presentation.state == .partiallyUnavailable
            && controller.presentation.sources.first?.isLive == true
            && controller.presentation.sources.last?.state == .offline }
        if ready {
            XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
            XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 2)
            XCTAssertEqual(controller.presentation.sources.first?.activity?.rows.count, 8)
            XCTAssertTrue(controller.presentation.menuBarText.contains("? 1"))
            XCTAssertTrue(changes.contains { $0.counts.working == 1 })
        }
        await controller.shutdown()
        try harness.assertReaped("healthy")
        try harness.assertReaped("broken")
    }

    @MainActor
    func testNativeAlertOnlyStreamUpdatesAndClearsWithoutAddingAgentCounts() async throws {
        let harness = try RuntimeTestHarness()
        let clear = harness.quote(harness.file("clear-alert").path)
        let child = try harness.watcher("native-alert", body:
            RuntimeTestHarness.emit(try runtimeFixture("native-alert-only"))
            + "while [ ! -e " + clear + " ]; do /bin/sleep 0.01; done\n"
            + RuntimeTestHarness.emit(try runtimeFixture("empty")) + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("native-alert", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        let ready = await eventually { controller.presentation.hasNativeAlerts }
        if ready {
            XCTAssertEqual(controller.presentation.menuBarSystemImages, ["rectangle.3.group", "triangle.fill"])
            XCTAssertEqual(controller.presentation.counts, ActivityCounts())
            XCTAssertEqual(controller.presentation.sources[0].sessions, [])
            XCTAssertEqual(controller.presentation.state, .active)
            XCTAssertTrue(controller.presentation.accessibilityLabel.contains("Native window alerts present"))
        }
        try Data().write(to: harness.file("clear-alert"))
        _ = await eventually { controller.presentation.state == .empty }
        XCTAssertFalse(controller.presentation.hasNativeAlerts)
        XCTAssertEqual(controller.presentation.menuBarSystemImages, ["rectangle.3.group"])
        XCTAssertEqual(try harness.launches("native-alert").count, 1)
        await controller.shutdown()
        try harness.assertReaped("native-alert")
    }

    @MainActor
    func testIdenticalPaneIDsOnTwoConfiguredSourcesCountIndependently() async throws {
        let harness = try RuntimeTestHarness()
        let body = RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30"
        let first = try harness.watcher("first", body: body)
        let second = try harness.watcher("second", body: body)
        try harness.writeSources([harness.source("first", executable: first), harness.source("second", executable: second)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        let ready = await eventually { controller.presentation.sources.filter(\.isLive).count == 2 }
        if ready {
            XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        }
        await controller.shutdown()
        try harness.assertReaped("first")
        try harness.assertReaped("second")
    }

    @MainActor
    func testInvalidReloadPreservesLiveChildAndConnection() async throws {
        let harness = try RuntimeTestHarness()
        let child = try harness.watcher("working", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("working", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        let ready = await eventually { controller.presentation.sources.first?.isLive == true }
        let original = controller.presentation.sources.first?.activity?.id
        try Data("not JSON, private path must not appear in feedback".utf8).write(to: harness.settingsURL)
        await controller.reload()
        if ready {
            XCTAssertEqual(controller.presentation.sources.first?.activity?.id, original)
            XCTAssertEqual(controller.presentation.counts.working, 1)
            XCTAssertEqual(try harness.launches("working").count, 1)
        }
        XCTAssertNotNil(controller.presentation.notice)
        XCTAssertFalse(controller.presentation.notice?.contains("private path") ?? true)
        await controller.shutdown()
        try harness.assertReaped("working")
    }

    @MainActor
    func testRepeatedReloadsReapBeforeReplacementAndUseNewConnectionIdentity() async throws {
        let harness = try RuntimeTestHarness()
        let child = try harness.watcher("worker", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("worker", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        let original = controller.presentation.sources.first?.activity?.id
        async let first: Void = controller.reload()
        async let second: Void = controller.reload()
        _ = await (first, second)
        let ready = await eventually { controller.presentation.sources.first?.isLive == true }
        if ready {
            XCTAssertNotEqual(controller.presentation.sources.first?.activity?.id, original)
            XCTAssertFalse(FileManager.default.fileExists(atPath: harness.file("worker.overlap").path))
        }
        await controller.shutdown()
        try harness.assertReaped("worker")
    }

    @MainActor
    func testLaunchFailureLeavesHealthySourceLive() async throws {
        let harness = try RuntimeTestHarness()
        let child = try harness.watcher("healthy", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        try harness.writeSources([
            harness.source("healthy", executable: child),
            harness.source("missing", executable: harness.file("missing executable"))
        ])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        let ready = await eventually { controller.presentation.sources.first?.isLive == true
            && controller.presentation.sources.last?.state == .offline }
        if ready {
            XCTAssertEqual(controller.presentation.state, .partiallyUnavailable)
            XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        }
        await controller.shutdown()
        try harness.assertReaped("healthy")
    }

    @MainActor
    func testValidEmptyReloadRemovesAndReapsExistingSource() async throws {
        let harness = try RuntimeTestHarness()
        let child = try harness.watcher("removed", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("removed", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        try harness.writeSources([])
        await controller.reload()
        XCTAssertEqual(controller.presentation.state, .noSources)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertTrue(controller.presentation.sources.isEmpty)
        try harness.assertReaped("removed")
        await controller.shutdown()
    }

    @MainActor
    func testShutdownDuringReloadReapsOldChildWithoutLaunchingReplacement() async throws {
        let harness = try RuntimeTestHarness()
        // Keep the stop boundary open until the transport's bounded SIGKILL.
        let child = try harness.watcher("racing", body: "trap '' TERM\n"
            + RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "while :; do :; done")
        try harness.writeSources([harness.source("racing", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        let reload = Task { await controller.reload() }
        _ = await eventually { controller.presentation.state == .connecting }
        await controller.shutdown()
        await reload.value
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(try harness.launches("racing").count, 1)
        try harness.assertReaped("racing")
    }

    @MainActor
    func testEOFRemovesPreviouslyLiveRowsAndCountsUntilAutomaticRetry() async throws {
        let harness = try RuntimeTestHarness()
        let finish = harness.quote(harness.file("finish").path)
        let child = try harness.watcher("ending", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked"))
            + "while [ ! -e " + finish + " ]; do /bin/sleep 0.01; done\n")
        try harness.writeSources([harness.source("ending", executable: child)])
        let clock = SupervisionTestClock()
        let runtime = SourceSupervisionRuntime(
            now: { clock.now }, sleepUntil: { try await clock.sleep(until: $0) },
            jitter: { 1 }, startWatch: SourceSupervisionRuntime.continuous().startWatch
        )
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        try Data().write(to: harness.file("finish"))
        let ended = await eventually { controller.presentation.state == .offline }
        if ended {
            XCTAssertEqual(controller.presentation.counts.total, 0)
            XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 0)
            XCTAssertEqual(try harness.launches("ending").count, 1)
        }
        // Hold the replacement open after the deterministic retry deadline.
        try FileManager.default.removeItem(at: harness.file("finish"))
        clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        XCTAssertEqual(try harness.launches("ending").count, 2)
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.file("ending.overlap").path))
        await controller.shutdown()
        try harness.assertReaped("ending")
    }

    @MainActor
    func testMalformedLiveStreamDropsCountsAndAutomaticallyRecovers() async throws {
        let harness = try RuntimeTestHarness()
        let marker = harness.quote(harness.file("first launch").path)
        let trigger = harness.quote(harness.file("malform").path)
        let emit = RuntimeTestHarness.emit(try runtimeFixture("multiple-linked"))
        let child = try harness.watcher("decode-retry", body:
            "if [ ! -e " + marker + " ]; then\n"
            + "printf x > " + marker + "\n" + emit
            + "while [ ! -e " + trigger + " ]; do /bin/sleep 0.01; done\n"
            + "printf 'invalid JSON\\n'\nexec /bin/sleep 30\nfi\n" + emit + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("one", executable: child)])
        let clock = SupervisionTestClock()
        let runtime = SourceSupervisionRuntime(
            now: { clock.now }, sleepUntil: { try await clock.sleep(until: $0) },
            jitter: { 1 }, startWatch: SourceSupervisionRuntime.continuous().startWatch
        )
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        await controller.reload()
        _ = await eventually { controller.presentation.counts.working == 1 }
        let original = controller.presentation.sources.first?.activity?.id
        try Data().write(to: harness.file("malform"))
        _ = await eventually { controller.presentation.state == .offline }
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 0)
        clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.counts.working == 1 }
        XCTAssertNotEqual(controller.presentation.sources.first?.activity?.id, original)
        XCTAssertEqual(try harness.launches("decode-retry").count, 2)
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.file("decode-retry.overlap").path))
        await controller.shutdown()
        try harness.assertReaped("decode-retry")
    }

    @MainActor
    func testMissingExecutableAutomaticallyRetriesAfterItBecomesAvailable() async throws {
        let harness = try RuntimeTestHarness()
        let executable = harness.file("launch-retry watcher ;$()")
        try harness.writeSources([harness.source("one", executable: executable)])
        let clock = SupervisionTestClock()
        let runtime = SourceSupervisionRuntime(
            now: { clock.now }, sleepUntil: { try await clock.sleep(until: $0) },
            jitter: { 1 }, startWatch: SourceSupervisionRuntime.continuous().startWatch
        )
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        await controller.reload()
        _ = await eventually { controller.presentation.state == .offline }
        _ = try harness.watcher("launch-retry", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.counts.working == 1 }
        XCTAssertEqual(try harness.launches("launch-retry").count, 1)
        await controller.shutdown()
        try harness.assertReaped("launch-retry")
    }

    @MainActor
    func testQuitReapsEveryChildAndDoesNotAllowAnotherReload() async throws {
        let harness = try RuntimeTestHarness()
        let child = try harness.watcher("quit", body:
            RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("quit", executable: child)])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        async let first: Void = controller.shutdown()
        async let second: Void = controller.shutdown()
        _ = await (first, second)
        await controller.reload()
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(try harness.launches("quit").count, 1)
        try harness.assertReaped("quit")
    }

    @MainActor
    func testMissingSettingsIsSetupOnlyAndCreatedOnlyByOpenSettingsAction() async throws {
        let harness = try RuntimeTestHarness()
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL))
        await controller.reload()
        XCTAssertEqual(controller.presentation.state, .noSources)
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.settingsURL.path))
        var opened: URL?
        controller.openSettings { opened = $0; return true }
        XCTAssertEqual(opened, harness.settingsURL)
        XCTAssertTrue(FileManager.default.fileExists(atPath: harness.settingsURL.path))
        await controller.reload()
        XCTAssertEqual(controller.presentation.state, .noSources)
        controller.openSettings { _ in false }
        XCTAssertNotNil(controller.presentation.notice)
        await controller.shutdown()
    }

    @MainActor
    func testSnapshotDeliveryKeepsOnlyLatestAndDiscardsPendingValuesAfterInvalidation() async throws {
        let first = try SnapshotDecoder.decode(runtimeFixture("multiple-linked"))
        let empty = try SnapshotDecoder.decode(runtimeFixture("empty"))
        var received: [ActivitySnapshot] = []
        let delivery = LatestSnapshotDelivery(now: { .zero }, startedAt: .zero,
                                               freshnessLimit: .seconds(30)) { snapshot, _, _ in
            received.append(snapshot)
        }
        for _ in 0..<10_000 { delivery.offer(first) }
        delivery.offer(empty)
        _ = await eventually { received.count == 1 }
        XCTAssertEqual(received, [empty])
        delivery.offer(first)
        // Timely valid receipt is available to failure/reset policy even before
        // its UI callback runs, and is retained across repeated invalidation.
        XCTAssertTrue(delivery.deactivate())
        XCTAssertTrue(delivery.deactivate())
        // The delivery task is queued on this actor; let it run after invalidation.
        await Task.yield()
        XCTAssertEqual(received, [empty])
    }
}
