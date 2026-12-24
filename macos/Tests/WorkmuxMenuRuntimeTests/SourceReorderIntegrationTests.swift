import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceReorderIntegrationTests: XCTestCase {
    @MainActor
    func testReorderingPersistsWithoutRestartingAndPreservesUnsavedDraftAndRemovalUndo() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        try harness.writeSources(["one", "two", "three"].map {
            harness.source($0, executable: harness.file($0))
        })
        let store = LocalSettingsStore(url: harness.settingsURL)
        let controller = LocalMenuController(store: store, runtime: factory.runtime)
        await controller.reload()
        let working = try SnapshotDecoder.decode(runtimeFixture("working"))
        for child in factory.children { child.emit(working) }
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        let editor = SourceSettingsEditor(controller: controller)
        let removed = await editor.remove(sourceID: "three")
        XCTAssertTrue(removed)
        XCTAssertTrue(factory.children[2].isReaped)
        let identities = controller.presentation.sources.compactMap { $0.activity?.id }
        editor.edit(sourceID: "one")
        var unsaved = try XCTUnwrap(editor.draft)
        unsaved.label = "Unsaved label stays in editor"
        editor.update(unsaved)

        let moved = await editor.move(sourceID: "one", offset: 1)
        XCTAssertTrue(moved)
        XCTAssertEqual(try store.load().sources.map(\.id), ["two", "one"])
        XCTAssertEqual(controller.presentation.sources.map(\.id), ["two", "one"])
        XCTAssertEqual(controller.presentation.sources.compactMap { $0.activity?.id }, Array(identities.reversed()))
        XCTAssertEqual(controller.presentation.counts.working, 2)
        XCTAssertEqual(factory.children.count, 3)
        XCTAssertEqual(factory.children[0].cancellationCount, 0)
        XCTAssertEqual(factory.children[1].cancellationCount, 0)
        XCTAssertEqual(editor.draft, unsaved)
        XCTAssertTrue(editor.canUndoRemoval)
        XCTAssertEqual(controller.sourceSettings.last?.label, "Source one")

        let restored = await editor.undoRemoval()
        XCTAssertTrue(restored)
        XCTAssertEqual(try store.load().sources.map(\.id), ["two", "one", "three"])
        XCTAssertEqual(editor.draft, unsaved)
        XCTAssertFalse(editor.canUndoRemoval)
        XCTAssertEqual(factory.children.count, 4) // Only the restored source starts.
        XCTAssertEqual(factory.children[0].cancellationCount, 0)
        XCTAssertEqual(factory.children[1].cancellationCount, 0)
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
        await editor.shutdown()
        XCTAssertTrue(factory.children.allSatisfy(\.isReaped))
    }
}
