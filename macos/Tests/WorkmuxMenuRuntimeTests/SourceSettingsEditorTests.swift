import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceSettingsEditorTests: XCTestCase {
    @MainActor
    func testOpeningSettingsDoesNotWriteOrInventSources() async {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.showSettings()
        XCTAssertEqual(editor.sources, [])
        XCTAssertNil(editor.draft)
        XCTAssertEqual(store.attempts.count, 0)
        await editor.shutdown()
    }

    @MainActor
    func testAddLocalGeneratesIdentityAndDefaultServerWithAutomaticTools() async throws {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.add(kind: .local)
        let first = try XCTUnwrap(editor.draft)
        XCTAssertNotNil(UUID(uuidString: first.id))
        XCTAssertEqual(first.label, "Test Mac")
        XCTAssertEqual(first.server, "default")
        XCTAssertEqual(first.selector, .server)
        XCTAssertEqual(first.executable, "")
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        XCTAssertEqual(store.settings.first?.id, first.id)
        XCTAssertEqual(store.settings.first?.server, "default")
        XCTAssertNil(store.settings.first?.executable)
        XCTAssertNil(store.settings.first?.host)
        editor.add(kind: .local)
        XCTAssertNotEqual(editor.draft?.id, first.id)
        XCTAssertEqual(editor.draft?.label, "Test Mac 2")
        await editor.shutdown()
    }

    @MainActor
    func testUnreachableSSHCanSaveWithoutAnyToolPathOrLocalInstallation() async throws {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.add(kind: .ssh)
        var draft = try XCTUnwrap(editor.draft)
        draft.host = "unreachable-devbox"
        editor.update(draft)
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        XCTAssertEqual(store.settings.count, 1)
        XCTAssertEqual(store.settings[0].kind, .ssh)
        XCTAssertEqual(store.settings[0].host, "unreachable-devbox")
        XCTAssertEqual(store.settings[0].label, "unreachable-devbox")
        XCTAssertNil(store.settings[0].executable)
        XCTAssertNil(store.settings[0].tmuxDirectory)
        XCTAssertEqual(editor.draft?.label, "unreachable-devbox")
        await editor.shutdown()
    }

    @MainActor
    func testInvalidFieldsStayInPlaceAndCanBeCorrectedWithoutSavingAPrefix() async throws {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.add(kind: .ssh)
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "bad\u{001b}label"
        draft.host = "-options"
        draft.executable = "relative/workmux"
        draft.server = ""
        draft.tmuxDirectory = "/one:/two"
        editor.update(draft)
        let rejected = await editor.saveDraft()
        XCTAssertFalse(rejected)
        XCTAssertEqual(editor.draft, draft)
        XCTAssertEqual(Set(editor.fieldErrors.keys), [.label, .host, .executable, .server, .tmuxDirectory])
        XCTAssertEqual(store.attempts.count, 0)

        draft.label = "devbox"
        draft.host = "devbox"
        draft.executable = "/remote/tools 'literal' ;$/workmux"
        draft.server = "default"
        draft.tmuxDirectory = "/remote/tmux tools/bin"
        editor.update(draft)
        XCTAssertEqual(editor.fieldErrors, [:])
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        XCTAssertEqual(store.settings.first?.executable, draft.executable)
        XCTAssertEqual(store.settings.first?.tmuxDirectory, draft.tmuxDirectory)
        await editor.shutdown()
    }

    @MainActor
    func testAdvancedSocketOverrideStoresExactlyOneSelectorAndLiteralPaths() async throws {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.add(kind: .local)
        var draft = try XCTUnwrap(editor.draft)
        draft.selector = .socket
        draft.socket = "/private/control file ;$()"
        draft.executable = "/private/fake watcher ;$()"
        editor.update(draft)
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        XCTAssertNil(store.settings.first?.server)
        XCTAssertEqual(store.settings.first?.socket, draft.socket)
        XCTAssertEqual(store.settings.first?.executable, draft.executable)
        XCTAssertNil(store.settings.first?.tmuxDirectory)
        await editor.shutdown()
    }

    @MainActor
    func testEditPreservesIdentityAndDuplicateLabelsAreMarkedInline() async throws {
        let store = EditorTestStore(settings: [local("one", "First"), local("two", "Second")])
        let editor = store.editor()
        editor.edit(sourceID: "two")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "First"
        editor.update(draft)
        let duplicate = await editor.saveDraft()
        XCTAssertFalse(duplicate)
        XCTAssertNotNil(editor.fieldErrors[.label])
        XCTAssertEqual(store.attempts.count, 0)
        draft.label = "Renamed"
        editor.update(draft)
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        XCTAssertEqual(store.settings.map(\.id), ["one", "two"])
        XCTAssertEqual(store.settings.map(\.label), ["First", "Renamed"])
        XCTAssertNil(store.settings[1].executable)
        await editor.shutdown()
    }

    @MainActor
    func testRemoveOffersUndoAndUndoPreservesSubsequentEdits() async throws {
        let store = EditorTestStore(settings: [local("one", "First"), local("two", "Second")])
        let editor = store.editor()
        editor.edit(sourceID: "one")
        let removed = await editor.remove(sourceID: "one")
        XCTAssertTrue(removed)
        XCTAssertEqual(store.settings.map(\.id), ["two"])
        XCTAssertNil(editor.draft)
        XCTAssertTrue(editor.canUndoRemoval)
        editor.edit(sourceID: "two")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "Edited after removal"
        editor.update(draft)
        let saved = await editor.saveDraft()
        XCTAssertTrue(saved)
        let restored = await editor.undoRemoval()
        XCTAssertTrue(restored)
        XCTAssertEqual(store.settings.map(\.id), ["one", "two"])
        XCTAssertEqual(store.settings.map(\.label), ["First", "Edited after removal"])
        XCTAssertFalse(editor.canUndoRemoval)
        XCTAssertEqual(editor.draft?.id, "two")
        await editor.shutdown()
    }

    @MainActor
    func testMoveBoundariesUnknownIDsAndUnsupportedOffsetsDoNotSave() async throws {
        let original = [local("one", "First"), local("two", "Second"), local("three", "Third")]
        let store = EditorTestStore(settings: original)
        let editor = store.editor()
        editor.edit(sourceID: "two")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "Unsaved label"
        editor.update(draft)
        for (id, offset) in [("one", -1), ("three", 1), ("missing", -1), ("two", 0), ("two", Int.max)] {
            let moved = await editor.move(sourceID: id, offset: offset)
            XCTAssertFalse(moved)
        }
        XCTAssertEqual(store.attempts.count, 0)
        XCTAssertEqual(store.settings, original)
        XCTAssertEqual(editor.draft, draft)
        await editor.shutdown()
    }

    @MainActor
    func testMoveUsesStableIDAndPreservesUnsavedDraftErrorsAndRemovalUndo() async throws {
        let store = EditorTestStore(settings: [local("one", "First"), local("two", "Second"), local("three", "Third")])
        let editor = store.editor()
        editor.edit(sourceID: "one")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "Third"
        editor.update(draft)
        let rejected = await editor.saveDraft()
        XCTAssertFalse(rejected)
        let errors = editor.fieldErrors
        let removed = await editor.remove(sourceID: "two")
        XCTAssertTrue(removed)
        XCTAssertTrue(editor.canUndoRemoval)

        let moved = await editor.move(sourceID: "three", offset: -1)
        XCTAssertTrue(moved)
        XCTAssertEqual(store.settings.map(\.id), ["three", "one"])
        XCTAssertEqual(store.attempts.last?.map(\.id), ["three", "one"])
        XCTAssertEqual(store.settings.map(\.label), ["Third", "First"])
        XCTAssertEqual(editor.draft, draft)
        XCTAssertEqual(editor.fieldErrors, errors)
        XCTAssertTrue(editor.canUndoRemoval)

        let restored = await editor.undoRemoval()
        XCTAssertTrue(restored)
        XCTAssertEqual(store.settings.map(\.id), ["three", "two", "one"])
        XCTAssertEqual(editor.draft, draft)
        XCTAssertEqual(editor.fieldErrors, errors)
        XCTAssertFalse(editor.canUndoRemoval)
        await editor.shutdown()
    }

    @MainActor
    func testMoveDownPersistsOrderAndFailedMoveKeepsDraftAndUndo() async throws {
        let store = EditorTestStore(settings: [local("one", "First"), local("two", "Second"), local("three", "Third")])
        let editor = store.editor()
        let moved = await editor.move(sourceID: "one", offset: 1)
        XCTAssertTrue(moved)
        XCTAssertEqual(store.settings.map(\.id), ["two", "one", "three"])
        let removed = await editor.remove(sourceID: "three")
        XCTAssertTrue(removed)
        editor.edit(sourceID: "one")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "Unsaved"
        editor.update(draft)
        store.acceptsSaves = false
        let failed = await editor.move(sourceID: "one", offset: -1)
        XCTAssertFalse(failed)
        XCTAssertEqual(store.settings.map(\.id), ["two", "one"])
        XCTAssertEqual(editor.draft, draft)
        XCTAssertTrue(editor.canUndoRemoval)
        XCTAssertNotNil(editor.notice)
        store.acceptsSaves = true
        let restored = await editor.undoRemoval()
        XCTAssertTrue(restored)
        XCTAssertEqual(store.settings.map(\.id), ["two", "one", "three"])
        XCTAssertEqual(editor.draft, draft)
        await editor.shutdown()
    }

    @MainActor
    func testFailedWriteKeepsTheDraftAndExistingConfiguration() async throws {
        let original = local("one", "First")
        let store = EditorTestStore(settings: [original])
        store.acceptsSaves = false
        let editor = store.editor()
        editor.edit(sourceID: "one")
        var draft = try XCTUnwrap(editor.draft)
        draft.label = "Unsaved"
        editor.update(draft)
        let saved = await editor.saveDraft()
        XCTAssertFalse(saved)
        XCTAssertEqual(store.settings, [original])
        XCTAssertEqual(editor.draft, draft)
        XCTAssertNotNil(editor.notice)
        let removed = await editor.remove(sourceID: "one")
        XCTAssertFalse(removed)
        XCTAssertFalse(editor.canUndoRemoval)
        XCTAssertEqual(store.settings, [original])
        await editor.shutdown()
    }

    @MainActor
    func testQueuedSaveForAnotherDraftDoesNotSaveTheNewSelection() async throws {
        let store = EditorTestStore()
        let editor = store.editor()
        editor.add(kind: .local)
        let queuedID = try XCTUnwrap(editor.draft?.id)
        editor.add(kind: .ssh)
        let newID = editor.draft?.id
        let saved = await editor.saveDraft(expectedSourceID: queuedID)
        XCTAssertFalse(saved)
        XCTAssertEqual(store.attempts.count, 0)
        XCTAssertEqual(editor.draft?.id, newID)
        XCTAssertEqual(editor.fieldErrors, [:])
        await editor.shutdown()
    }

    @MainActor
    func testSwitchingDraftWhileSaveFinishesDoesNotReplaceTheNewDraft() async throws {
        let store = EditorTestStore(settings: [local("one", "First")])
        store.holdsSaves = true
        let editor = store.editor()
        editor.edit(sourceID: "one")
        var value = try XCTUnwrap(editor.draft)
        value.label = "Committed edit"
        editor.update(value)
        let save = Task { await editor.saveDraft() }
        _ = await eventually { store.pendingSave != nil }
        editor.add(kind: .ssh)
        let newID = editor.draft?.id
        XCTAssertTrue(editor.isBusy)
        store.releaseSave()
        _ = await save.value
        XCTAssertFalse(editor.isBusy)
        XCTAssertEqual(editor.draft?.id, newID)
        XCTAssertEqual(editor.draft?.kind, .ssh)
        XCTAssertEqual(store.settings[0].label, "Committed edit")
        await editor.shutdown()
    }

    @MainActor
    func testCloseAndShutdownAwaitOutstandingSaveWithoutReopeningADraft() async throws {
        let store = EditorTestStore(settings: [local("one", "First")])
        store.holdsSaves = true
        let editor = store.editor()
        editor.edit(sourceID: "one")
        let save = Task { await editor.saveDraft() }
        _ = await eventually { store.pendingSave != nil }
        editor.close()
        XCTAssertNil(editor.draft)
        let shutdown = Task { await editor.shutdown() }
        await Task.yield()
        store.releaseSave()
        _ = await save.value
        await shutdown.value
        editor.add(kind: .local)
        XCTAssertNil(editor.draft)
        XCTAssertFalse(editor.isBusy)
        XCTAssertEqual(store.attempts.count, 1)
    }

    @MainActor
    func testConcurrentEditorAndControllerShutdownNeverLaunchesPendingReplacement() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        try harness.writeSources([harness.source("one", executable: harness.file("one"))])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: factory.runtime)
        await controller.reload()
        let child = factory.children[0]
        child.emit(try SnapshotDecoder.decode(runtimeFixture("working")))
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        let editor = SourceSettingsEditor(controller: controller, localLabel: "Test Mac")
        editor.edit(sourceID: "one")
        var draft = try XCTUnwrap(editor.draft)
        draft.server = "changed-server"
        editor.update(draft)
        child.holdReaping()
        let save = Task { await editor.saveDraft() }
        _ = await eventually { child.cancellationCount == 1 }

        async let editorCleanup: Void = editor.shutdown()
        let controllerCleanup = Task { await controller.shutdown() }
        _ = await eventually { controller.presentation.sources.isEmpty }
        child.finish(.cancelled)
        _ = await save.value
        await controllerCleanup.value
        await editorCleanup
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertTrue(child.isReaped)
        XCTAssertEqual(factory.overlapCount, 0)
        XCTAssertEqual(controller.presentation.counts.total, 0)
    }

    private func local(_ id: String, _ label: String) -> SourceSettings {
        SourceSettings(id: id, label: label, kind: .local, executable: nil, server: "default")
    }
}

@MainActor
private final class EditorTestStore {
    var settings: [SourceSettings]
    var attempts: [[SourceSettings]] = []
    var acceptsSaves = true
    var holdsSaves = false
    var pendingSave: CheckedContinuation<Void, Never>?

    init(settings: [SourceSettings] = []) { self.settings = settings }

    func editor() -> SourceSettingsEditor {
        SourceSettingsEditor(settings: { self.settings }, save: { await self.save($0) }, localLabel: "Test Mac")
    }

    func save(_ candidate: [SourceSettings]) async -> Bool {
        attempts.append(candidate)
        if holdsSaves { await withCheckedContinuation { pendingSave = $0 } }
        guard acceptsSaves else { return false }
        settings = candidate
        return true
    }

    func releaseSave() {
        holdsSaves = false
        let pending = pendingSave
        pendingSave = nil
        pending?.resume()
    }
}
