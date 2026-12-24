import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceSupervisorTests: XCTestCase {
    @MainActor
    private func configured(_ harness: RuntimeTestHarness, _ factory: SupervisionTestFactory,
                            ids: [String] = ["one"],
                            onChange: @escaping @MainActor () -> Void = {}) async throws -> LocalMenuController {
        try harness.writeSources(ids.map { harness.source($0, executable: harness.file($0)) })
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: factory.runtime) { _ in
            onChange()
        }
        await controller.reload()
        return controller
    }

    @MainActor
    func testFirstFrameDeadlineRemovesCountsAndWaitsForReapBeforeRetry() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let old = factory.children[0]
        old.holdReaping()
        factory.clock.advance(by: .seconds(29))
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.state, .connecting)
        factory.clock.advance(by: .seconds(1))
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.state, .offline)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        _ = await eventually { old.cancellationCount == 1 }
        factory.clock.advance(by: .seconds(100))
        controller.systemDidWake()
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 1)
        old.finish()
        _ = await eventually { factory.children.count == 2 }
        XCTAssertEqual(factory.overlapCount, 0)
        old.emit(try SnapshotDecoder.decode(runtimeFixture("multiple-linked")))
        await Task.yield()
        XCTAssertEqual(controller.presentation.counts.total, 0)
        await controller.shutdown()
    }

    @MainActor
    func testTimerExpiresLiveSnapshotAndEmptyFramesRenewDeadline() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let child = factory.children[0]
        child.emit(try SnapshotDecoder.decode(runtimeFixture("multiple-linked")))
        _ = await eventually { controller.presentation.counts.working == 1 }
        factory.clock.advance(by: .seconds(20))
        child.emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        _ = await eventually { controller.presentation.sources.first?.isLive == true && controller.presentation.counts.total == 0 }
        factory.clock.advance(by: .seconds(29))
        controller.systemDidWake()
        XCTAssertTrue(controller.presentation.sources.first?.isLive == true)
        factory.clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.state == .offline }
        XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 0)
        await controller.shutdown()
    }

    @MainActor
    func testDelayedFirstFrameAndPostHeartbeatGapCannotRescueExpiredConnection() async throws {
        for firstFrame in [true, false] {
            let harness = try RuntimeTestHarness()
            let factory = SupervisionTestFactory()
            let controller = try await configured(harness, factory)
            let child = factory.children[0]
            let snapshot = try SnapshotDecoder.decode(runtimeFixture("multiple-linked"))
            if !firstFrame {
                child.emit(snapshot)
                _ = await eventually { controller.presentation.counts.working == 1 }
            }
            // No actor suspension: the queued timer cannot enforce the deadline
            // before this late callback. Receipt-gap metadata must enforce it.
            factory.clock.advance(by: .seconds(31))
            child.emit(snapshot)
            // Replacing the late frame must not erase the missed deadline.
            factory.clock.advance(by: .seconds(1))
            child.emit(snapshot)
            controller.systemDidWake()
            XCTAssertEqual(controller.presentation.state, .offline)
            XCTAssertEqual(controller.presentation.counts.total, 0)
            await controller.shutdown()
        }
    }

    @MainActor
    func testCoalescedHeartbeatsUseReceiptTimeAndWakeKeepsFreshConnection() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let child = factory.children[0]
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("multiple-linked"))
        // Simulate the UI actor busy for a minute while valid frames continue.
        for _ in 0..<6 {
            factory.clock.advance(by: .seconds(10))
            child.emit(snapshot)
        }
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.counts.working, 1)
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertEqual(child.cancellationCount, 0)
        // A queued frame's old timestamp is not refreshed when the actor wakes.
        factory.clock.advance(by: .seconds(30))
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.state, .offline)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        await controller.shutdown()
    }

    @MainActor
    func testBackoffIsExponentialCappedAndDoesNotStorm() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        for (index, delay) in [1, 2, 4, 8, 16, 30, 30].enumerated() {
            factory.children[index].finish()
            _ = await eventually { controller.presentation.state == .offline }
            factory.clock.advance(by: .seconds(Double(delay)) - .milliseconds(1))
            for _ in 0..<10 { await Task.yield() }
            XCTAssertEqual(factory.children.count, index + 1)
            factory.clock.advance(by: .milliseconds(1))
            _ = await eventually { factory.children.count == index + 2 }
        }
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
    }

    @MainActor
    func testJitterLowerBoundAndValidEmptySnapshotResetBackoff() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory(jitter: 0)
        let controller = try await configured(harness, factory)
        for (index, delay) in [500, 1000, 2000].enumerated() {
            factory.children[index].finish()
            _ = await eventually { controller.presentation.state == .offline }
            factory.clock.advance(by: .milliseconds(Int64(delay)))
            _ = await eventually { factory.children.count == index + 2 }
        }
        factory.children[3].emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        factory.children[3].finish()
        _ = await eventually { controller.presentation.state == .offline }
        factory.clock.advance(by: .milliseconds(499))
        await Task.yield()
        XCTAssertEqual(factory.children.count, 4)
        factory.clock.advance(by: .milliseconds(1))
        _ = await eventually { factory.children.count == 5 }
        await controller.shutdown()
    }

    @MainActor
    func testQueuedValidReceiptResetsBackoffEvenBeforeUIDelivery() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        factory.children[0].finish()
        _ = await eventually { controller.presentation.state == .offline }
        factory.clock.advance(by: .seconds(1))
        _ = await eventually { factory.children.count == 2 }
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("empty"))
        factory.children[1].emit(snapshot)
        // Force synchronous expiry of a connection whose valid empty frame is
        // still queued. Receipt, not UI dispatch, resets its previous failure.
        factory.clock.advance(by: .seconds(30))
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.state, .offline)
        factory.clock.advance(by: .seconds(1))
        _ = await eventually { factory.children.count == 3 }
        await controller.shutdown()
    }

    @MainActor
    func testOneSourceRestartsWhileAnotherContinuesUpdating() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory, ids: ["one", "two"])
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("multiple-linked"))
        factory.children[0].emit(snapshot)
        factory.children[1].emit(snapshot)
        _ = await eventually { controller.presentation.counts.working == 2 }
        let healthyID = controller.presentation.sources[1].activity?.id
        factory.children[0].finish()
        _ = await eventually { controller.presentation.state == .partiallyUnavailable }
        XCTAssertEqual(controller.presentation.counts.working, 1)
        factory.children[1].emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        _ = await eventually { controller.presentation.counts.total == 0 }
        factory.clock.advance(by: .seconds(1))
        _ = await eventually { factory.children.count == 3 }
        factory.children[2].emit(snapshot)
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        XCTAssertEqual(controller.presentation.sources[1].activity?.id, healthyID)
        XCTAssertEqual(controller.presentation.counts.working, 1)
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
    }

    @MainActor
    func testUnchangedReloadPreservesRetryAndRemovalRejectsOldCallbacks() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("multiple-linked"))
        let old = factory.children[0]
        old.finish()
        _ = await eventually { controller.presentation.state == .offline }
        async let first: Void = controller.reload()
        async let second: Void = controller.reload()
        _ = await (first, second)
        XCTAssertEqual(factory.children.count, 1)
        old.emit(snapshot)
        await Task.yield()
        XCTAssertEqual(controller.presentation.counts.total, 0)
        await controller.retry(sourceID: "one")
        _ = await eventually { factory.children.count == 2 }
        factory.children[1].emit(snapshot)
        _ = await eventually { controller.presentation.counts.working == 1 }
        try harness.writeSources([])
        await controller.reload()
        factory.clock.advance(by: .seconds(1000))
        controller.systemDidWake()
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertEqual(controller.presentation.state, .noSources)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(factory.overlapCount, 0)
        XCTAssertTrue(factory.children.allSatisfy(\.isReaped))
        await controller.shutdown()
    }

    @MainActor
    func testRepeatedReloadsWaitForRecoveryReapingBeforeReplacing() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let old = factory.children[0]
        old.holdReaping()
        factory.clock.advance(by: .seconds(30))
        controller.systemDidWake()
        _ = await eventually { old.cancellationCount == 1 }
        try harness.writeSources([harness.source("one", executable: harness.file("changed-one"))])
        let first = Task { await controller.reload() }
        let second = Task { await controller.reload() }
        _ = await eventually { controller.presentation.state == .connecting }
        factory.clock.advance(by: .seconds(100))
        controller.systemDidWake()
        old.emit(try SnapshotDecoder.decode(runtimeFixture("multiple-linked")))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        old.finish()
        await first.value
        await second.value
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
        XCTAssertTrue(factory.children.allSatisfy(\.isReaped))
    }

    @MainActor
    func testShutdownDuringRecoveryReapingNeverLaunchesReplacement() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        var publications = 0
        let controller = try await configured(harness, factory, onChange: { publications += 1 })
        let old = factory.children[0]
        old.holdReaping()
        factory.clock.advance(by: .seconds(30))
        controller.systemDidWake()
        _ = await eventually { old.cancellationCount == 1 }
        let beforeShutdown = publications
        let shutdown = Task { await controller.shutdown() }
        _ = await eventually { publications > beforeShutdown }
        factory.clock.advance(by: .seconds(100))
        old.emit(try SnapshotDecoder.decode(runtimeFixture("multiple-linked")))
        controller.systemDidWake()
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(factory.children.count, 1)
        old.finish()
        await shutdown.value
        await controller.reload()
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertTrue(old.isReaped)
    }
}
