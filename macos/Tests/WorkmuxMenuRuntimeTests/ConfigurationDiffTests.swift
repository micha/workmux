import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class ConfigurationDiffTests: XCTestCase {
    @MainActor
    private func configured(_ harness: RuntimeTestHarness, _ factory: SupervisionTestFactory,
                            ids: [String] = ["one", "two"]) async throws -> LocalMenuController {
        try harness.writeSources(ids.map { harness.source($0, executable: harness.file($0)) })
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: factory.runtime)
        await controller.reload()
        let working = try SnapshotDecoder.decode(runtimeFixture("working"))
        for child in factory.children { child.emit(working) }
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        return controller
    }

    @MainActor
    func testRenameReorderAndNoOpSavePreserveWatchersAndLiveIdentity() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let identities = Dictionary(uniqueKeysWithValues: controller.presentation.sources.map { ($0.id, $0.activity?.id) })
        var settings = Array(controller.sourceSettings.reversed())
        settings[0].label = "Renamed remote-looking label ;$()"
        let saved = await controller.save(settings: settings)
        XCTAssertTrue(saved)
        XCTAssertEqual(controller.presentation.sources.map(\.id), ["two", "one"])
        XCTAssertEqual(controller.presentation.sources[0].label, settings[0].label)
        for source in controller.presentation.sources {
            XCTAssertEqual(source.activity?.id, identities[source.id]!)
            XCTAssertTrue(source.isLive)
        }
        let noOpSaved = await controller.save(settings: settings)
        XCTAssertTrue(noOpSaved)
        await controller.reload()
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertTrue(factory.children.allSatisfy { $0.cancellationCount == 0 })
        XCTAssertEqual(try LocalSettingsStore(url: harness.settingsURL).load().sources.map(\.settings), settings)
        await controller.shutdown()
    }

    @MainActor
    func testConnectionEditReapsOnlyChangedChildWhileHealthySourceKeepsUpdating() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let changed = factory.children[0]
        let healthy = factory.children[1]
        let healthyID = controller.presentation.sources[1].activity?.id
        changed.holdReaping()
        var settings = controller.sourceSettings
        settings[0].server = "new-server"
        let save = Task { await controller.save(settings: settings) }
        _ = await eventually { changed.cancellationCount == 1 }
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertFalse(controller.presentation.sources[0].isLive)
        XCTAssertEqual(controller.presentation.sources[1].activity?.id, healthyID)
        changed.emit(try SnapshotDecoder.decode(runtimeFixture("working")))
        healthy.emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        _ = await eventually { controller.presentation.sources[1].activity?.snapshot.agents.isEmpty == true }
        XCTAssertFalse(controller.presentation.sources[0].isLive)
        XCTAssertEqual(healthy.cancellationCount, 0)
        changed.finish(.cancelled)
        let saved = await save.value
        XCTAssertTrue(saved)
        XCTAssertEqual(factory.children.count, 3)
        XCTAssertEqual(controller.presentation.sources[1].activity?.id, healthyID)
        XCTAssertEqual(factory.children[2].command.arguments.first, "--server=new-server")
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
    }

    @MainActor
    func testAdditionAndRemovalApplyOneDiffAndLateRemovedCallbacksAreIgnored() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let removed = factory.children[0]
        let kept = factory.children[1]
        let keptID = controller.presentation.sources[1].activity?.id
        var added = controller.sourceSettings[0]
        added.id = "three"
        added.label = "Source three"
        added.executable = harness.file("three").path
        let saved = await controller.save(settings: [controller.sourceSettings[1], added])
        XCTAssertTrue(saved)
        XCTAssertTrue(removed.isReaped)
        XCTAssertEqual(kept.cancellationCount, 0)
        XCTAssertEqual(factory.children.count, 3)
        XCTAssertEqual(controller.presentation.sources.map(\.id), ["two", "three"])
        XCTAssertEqual(controller.presentation.sources[0].activity?.id, keptID)
        removed.emit(try SnapshotDecoder.decode(runtimeFixture("all")))
        await Task.yield()
        XCTAssertEqual(controller.presentation.sources.map(\.id), ["two", "three"])
        XCTAssertEqual(controller.presentation.counts.working, 1)
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
    }

    @MainActor
    func testValidationAndAtomicWriteFailuresPreserveAllMonitoring() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let identities = controller.presentation.sources.compactMap { $0.activity?.id }
        let originalBytes = try Data(contentsOf: harness.settingsURL)
        var invalid = controller.sourceSettings
        invalid[1].id = invalid[0].id
        let invalidSaved = await controller.save(settings: invalid)
        XCTAssertFalse(invalidSaved)
        XCTAssertEqual(try Data(contentsOf: harness.settingsURL), originalBytes)
        XCTAssertEqual(controller.presentation.sources.compactMap { $0.activity?.id }, identities)
        XCTAssertTrue(factory.children.allSatisfy { $0.cancellationCount == 0 })

        try FileManager.default.removeItem(at: harness.settingsURL)
        try FileManager.default.createDirectory(at: harness.settingsURL, withIntermediateDirectories: false)
        var valid = controller.sourceSettings
        valid[0].label = "Not committed"
        let writeSaved = await controller.save(settings: valid)
        XCTAssertFalse(writeSaved)
        XCTAssertEqual(controller.presentation.sources.compactMap { $0.activity?.id }, identities)
        XCTAssertEqual(controller.sourceSettings[0].label, "Source one")
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertTrue(factory.children.allSatisfy { $0.cancellationCount == 0 })
        XCTAssertNotNil(controller.presentation.notice)
        await controller.shutdown()
    }

    @MainActor
    func testRetryRemovalAndQuitDuringReplacementNeverStartOverlappingChildren() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let controller = try await configured(harness, factory)
        let old = factory.children[0]
        old.holdReaping()
        var settings = controller.sourceSettings
        settings[0].server = "changed"
        let edit = Task { await controller.save(settings: settings) }
        _ = await eventually { old.cancellationCount == 1 }
        let retry = Task { await controller.retry(sourceID: "one") }
        let remove = Task { await controller.save(settings: []) }
        let shutdown = Task { await controller.shutdown() }
        _ = await eventually { controller.presentation.sources.isEmpty }
        old.emit(try SnapshotDecoder.decode(runtimeFixture("all")))
        old.finish(.cancelled)
        _ = await edit.value
        await retry.value
        _ = await remove.value
        await shutdown.value
        factory.clock.advance(by: .seconds(1_000))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertTrue(factory.children.allSatisfy(\.isReaped))
        XCTAssertEqual(controller.presentation.counts.total, 0)
        XCTAssertEqual(factory.overlapCount, 0)
    }
}
