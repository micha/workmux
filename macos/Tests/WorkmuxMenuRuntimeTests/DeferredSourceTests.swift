import Foundation
import XCTest
import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class DeferredSourceTests: XCTestCase {
    private func automatic(_ host: String = "unreachable-alias") -> SourceSettings {
        SourceSettings(id: "one", label: host, kind: .ssh, server: "default", host: host)
    }

    @MainActor
    func testUnreachableAliasWithoutOverridesSavesAndRetriesThenRecovers() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let gate = PendingToolResolution()
        var runtime = factory.runtime
        runtime.resolveSource = { try await gate.resolve($0) }
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        let saved = await controller.save(settings: [automatic()])
        XCTAssertTrue(saved)
        _ = await eventually { gate.sources.count == 1 }
        XCTAssertNil(controller.sourceSettings[0].executable)
        XCTAssertNil(try LocalSettingsStore(url: harness.settingsURL).load().sources[0].command)
        XCTAssertEqual(factory.children.count, 0)
        gate.fail(0, .lookupFailed)
        _ = await eventually { controller.presentation.sources.first?.state.isRetrying == true }
        guard case .retrying(let failure, _) = controller.presentation.sources.first?.state else {
            XCTFail("Expected a retryable unavailable source"); await controller.shutdown(); return
        }
        XCTAssertEqual(failure, SourceFailure(reason: .lookupFailed, recovery: .retry))
        factory.clock.advance(by: .seconds(1))
        _ = await eventually { gate.sources.count == 2 }
        gate.succeed(1)
        _ = await eventually { factory.children.count == 1 }
        factory.children[0].emit(try SnapshotDecoder.decode(runtimeFixture("working")))
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        XCTAssertEqual(factory.overlapCount, 0)
        await controller.shutdown()
    }

    @MainActor
    func testRepeatedRetryDuringPreparationWaitsForReapAndRejectsLateSuccess() async throws {
        let factory = SupervisionTestFactory()
        let gate = PendingToolResolution()
        var runtime = factory.runtime
        runtime.resolveSource = { try await gate.resolve($0) }
        let source = try LocalSettingsStore().configuration(settings: [automatic()]).sources[0]
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: source, runtime: runtime) { states.append($0) }
        supervisor.start()
        _ = await eventually { gate.sources.count == 1 }
        supervisor.retryNow()
        supervisor.retryNow()
        _ = await eventually { gate.cancellations > 0 }
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(gate.sources.count, 1)
        XCTAssertEqual(factory.children.count, 0)
        gate.succeed(0) // Cancelled resolver deliberately returns a late command.
        _ = await eventually { gate.sources.count == 2 }
        XCTAssertEqual(factory.children.count, 0)
        gate.succeed(1)
        _ = await eventually { factory.children.count == 1 }
        XCTAssertEqual(states.last, .connecting)
        XCTAssertEqual(factory.overlapCount, 0)
        await supervisor.stop()
    }

    @MainActor
    func testRemovalAndQuitJoinPreparationAndNeverLaunchItsLateCommand() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let gate = PendingToolResolution()
        var runtime = factory.runtime
        runtime.resolveSource = { try await gate.resolve($0) }
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        let saved = await controller.save(settings: [automatic()])
        XCTAssertTrue(saved)
        _ = await eventually { gate.sources.count == 1 }
        let removal = Task { await controller.save(settings: []) }
        _ = await eventually { controller.presentation.sources.isEmpty && gate.cancellations > 0 }
        let quit = Task { await controller.shutdown() }
        gate.succeed(0)
        _ = await removal.value
        await quit.value
        XCTAssertEqual(factory.children.count, 0)
        XCTAssertEqual(controller.presentation.counts.total, 0)
        factory.clock.advance(by: .seconds(100))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(gate.sources.count, 1)
    }

    @MainActor
    func testDeferredHostSelectorAndTmuxEditsCompareFullConnectionIntent() async throws {
        let harness = try RuntimeTestHarness()
        let factory = SupervisionTestFactory()
        let gate = PendingToolResolution()
        var runtime = factory.runtime
        runtime.resolveSource = { try await gate.resolve($0) }
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: runtime)
        let saved = await controller.save(settings: [automatic()])
        XCTAssertTrue(saved)
        _ = await eventually { gate.sources.count == 1 }
        let mutations: [(inout SourceSettings) -> Void] = [
            { $0.host = "other-alias" }, { $0.server = "other-server" },
            { $0.server = nil; $0.socket = "/different/socket" }, { $0.tmuxDirectory = "/remote/custom/bin" }
        ]
        for (index, mutate) in mutations.enumerated() {
            var settings = controller.sourceSettings
            mutate(&settings[0])
            let change = Task { await controller.save(settings: settings) }
            _ = await eventually { gate.cancellations > index }
            XCTAssertEqual(gate.sources.count, index + 1)
            gate.succeed(index)
            let changed = await change.value
            XCTAssertTrue(changed)
            _ = await eventually { gate.sources.count == index + 2 }
            XCTAssertEqual(gate.sources.last?.settings, settings[0])
        }
        XCTAssertEqual(factory.children.count, 0)
        let shutdown = Task { await controller.shutdown() }
        _ = await eventually { gate.cancellations == mutations.count + 1 }
        gate.succeed(mutations.count)
        await shutdown.value
        XCTAssertEqual(factory.children.count, 0)
    }

    @MainActor
    func testKnownToolFailureActionsAreNotGuessedForLookupFailures() async throws {
        for (error, expected) in [
            (SourceToolResolutionError.workmuxNotFound, SourceFailure(reason: .workmuxNotFound, recovery: .edit)),
            (.tmuxNotFound, SourceFailure(reason: .tmuxNotFound, recovery: .edit)),
            (.lookupFailed, SourceFailure(reason: .lookupFailed, recovery: .retry)),
            (.timedOut, SourceFailure(reason: .timedOut, recovery: .retry))
        ] {
            let factory = SupervisionTestFactory()
            var runtime = factory.runtime
            runtime.resolveSource = { _ in throw error }
            let source = try LocalSettingsStore().configuration(settings: [automatic()]).sources[0]
            var states: [SourceState] = []
            let supervisor = SourceSupervisor(source: source, runtime: runtime) { states.append($0) }
            supervisor.start()
            _ = await eventually { supervisor.lastFailure != nil }
            XCTAssertEqual(supervisor.lastFailure?.failure, expected)
            XCTAssertEqual(supervisor.lastFailure?.resolutionFailure, error)
            XCTAssertNil(supervisor.lastFailure?.termination)
            XCTAssertNil(supervisor.lastFailure?.lastReceipt)
            XCTAssertEqual(states.last, .retrying(expected, retryAt: .seconds(1)))
            XCTAssertEqual(factory.children.count, 0)
            await supervisor.stop()
        }
    }
}

/// A pending lookup models a child that notices cancellation but has not been
/// reaped yet. Success after cancellation deliberately tests generation fencing.
private final class PendingToolResolution: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [LocalSource] = []
    private var pending: [Int: CheckedContinuation<ActivityWatchCommand, Error>] = [:]
    private var cancellationCount = 0
    var sources: [LocalSource] { lock.lock(); defer { lock.unlock() }; return storage }
    var cancellations: Int { lock.lock(); defer { lock.unlock() }; return cancellationCount }

    func resolve(_ source: LocalSource) async throws -> ActivityWatchCommand {
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                lock.lock()
                let index = storage.count
                storage.append(source)
                pending[index] = continuation
                lock.unlock()
            }
        } onCancel: {
            self.cancelled()
        }
    }

    private func cancelled() { lock.lock(); cancellationCount += 1; lock.unlock() }

    func succeed(_ index: Int) {
        lock.lock()
        let source = storage[index]
        let continuation = pending.removeValue(forKey: index)
        lock.unlock()
        let selector: ActivityWatchCommand.Selector = source.settings.socket.map { .socket($0) }
            ?? .server(source.settings.server!)
        let command = try! ActivityWatchCommand(executableURL: URL(fileURLWithPath: "/resolved/fake-workmux"),
                                                selector: selector, environment: source.environment)
        continuation?.resume(returning: command)
    }

    func fail(_ index: Int, _ error: SourceToolResolutionError) {
        lock.lock(); let continuation = pending.removeValue(forKey: index); lock.unlock()
        continuation?.resume(throwing: error)
    }
}
