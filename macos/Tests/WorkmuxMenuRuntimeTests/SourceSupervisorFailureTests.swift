import Foundation
import XCTest
@testable import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceSupervisorFailureTests: XCTestCase {
    private func source(_ id: String = "one") throws -> LocalSource {
        LocalSource(settings: SourceSettings(
            id: id, label: "Source " + id, kind: .local,
            executable: "/not-installed/" + id, server: "default"
        ), command: try ActivityWatchCommand(
            executableURL: URL(fileURLWithPath: "/not-installed/" + id),
            selector: .server("default"), environment: [:]
        ))
    }

    private func activity(_ state: SourceState?) -> SourceActivity? {
        guard case .live(let value) = state else { return nil }
        return value
    }

    @MainActor
    func testTypedTransientFailuresRetainDiagnosticsAndHaveSeparateCorrectiveActions() async throws {
        let cases: [(LocalWatchTermination.Reason, SourceFailure.Reason, SourceFailure.Recovery)] = [
            (.launchFailed, .launchFailed, .edit),
            (.decodeFailed(.invalidSnapshot), .decodingFailed, .retry),
            (.decodeFailed(.frameTooLarge), .decodingFailed, .retry),
            (.decodeFailed(.invalidUTF8), .decodingFailed, .retry),
            (.decodeFailed(.duplicateLocation), .decodingFailed, .retry),
            (.decodeFailed(.incompleteFrame), .decodingFailed, .retry),
            (.decodeFailed(.streamFinished), .decodingFailed, .retry),
            (.endOfFile, .endOfFile, .retry),
            (.exited(status: 255), .exited(status: 255), .retry),
            (.signalled(signal: 15), .signalled(signal: 15), .retry),
            (.readFailed(stream: .stdout, code: 5), .readFailed(stream: .stdout, code: 5), .retry),
            (.readFailed(stream: .stderr, code: 9), .readFailed(stream: .stderr, code: 9), .retry),
            (.cancelled, .cancelled, .retry)
        ]
        for (terminationReason, reason, recovery) in cases {
            let factory = SupervisionTestFactory()
            factory.clock.advance(by: .seconds(7))
            var states: [SourceState] = []
            let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
            supervisor.start()
            let child = factory.children[0]
            child.finish(terminationReason, stderrByteCount: 17, stderrTruncated: true)
            _ = await eventually { supervisor.lastFailure != nil }

            let failure = SourceFailure(reason: reason, recovery: recovery)
            XCTAssertEqual(states.last, .retrying(failure, retryAt: .seconds(8)))
            XCTAssertEqual(supervisor.lastFailure?.failure, failure)
            XCTAssertEqual(supervisor.lastFailure?.connectionID.sourceID, "one")
            XCTAssertNil(supervisor.lastFailure?.lastReceipt)
            XCTAssertEqual(supervisor.lastFailure?.termination, LocalWatchTermination(
                reason: terminationReason, stderrByteCount: 17, stderrTruncated: true
            ))
            // An SSH-style exit status is preserved, never classified as an
            // authentication error from status or discarded stderr.
            XCTAssertEqual(factory.children.count, 1)
            await supervisor.stop()
            XCTAssertTrue(child.isReaped)
        }
    }

    @MainActor
    func testUnsupportedVersionRequiresInterventionUntilExplicitRetry() async throws {
        let factory = SupervisionTestFactory()
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        let old = factory.children[0]
        old.finish(.decodeFailed(.unsupportedVersion(47)))
        let expected = SourceFailure(reason: .unsupportedVersion, recovery: .update)
        _ = await eventually { states.last == .intervention(expected) }
        XCTAssertEqual(supervisor.lastFailure?.termination?.reason, .decodeFailed(.unsupportedVersion(47)))
        XCTAssertNil(supervisor.lastFailure?.lastReceipt)
        let oldID = supervisor.lastFailure?.connectionID

        factory.clock.advance(by: .seconds(1_000))
        supervisor.recheckFreshness()
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertEqual(states.last, .intervention(expected))

        supervisor.retryNow()
        _ = await eventually { factory.children.count == 2 }
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("empty"))
        factory.children[1].emit(snapshot)
        _ = await eventually { self.activity(states.last) != nil }
        XCTAssertNotEqual(activity(states.last)?.id, oldID)
        XCTAssertEqual(activity(states.last)?.snapshot, snapshot)
        XCTAssertEqual(factory.overlapCount, 0)
        await supervisor.stop()
    }

    @MainActor
    func testFirstFrameTimeoutHasNoValidReceipt() async throws {
        let factory = SupervisionTestFactory()
        factory.clock.advance(by: .seconds(7))
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        factory.clock.advance(by: .seconds(30))
        supervisor.recheckFreshness()
        let expected = SourceFailure(reason: .timedOut, recovery: .retry)
        XCTAssertEqual(states.last, .retrying(expected, retryAt: .seconds(38)))
        XCTAssertEqual(supervisor.lastFailure?.connectionID.sourceID, "one")
        XCTAssertNil(supervisor.lastFailure?.lastReceipt)
        XCTAssertNil(supervisor.lastFailure?.termination)
        await supervisor.stop()
    }

    @MainActor
    func testTimeoutRetainsReceiptAndGenerationWithoutInventingTransportFailure() async throws {
        let factory = SupervisionTestFactory()
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        factory.clock.advance(by: .seconds(5))
        factory.children[0].emit(try SnapshotDecoder.decode(runtimeFixture("working")))
        _ = await eventually { self.activity(states.last) != nil }
        let oldID = activity(states.last)?.id

        factory.clock.advance(by: .seconds(30))
        supervisor.recheckFreshness()
        let expected = SourceFailure(reason: .timedOut, recovery: .retry)
        XCTAssertEqual(states.last, .retrying(expected, retryAt: .seconds(36)))
        XCTAssertEqual(supervisor.lastFailure?.failure, expected)
        XCTAssertEqual(supervisor.lastFailure?.connectionID, oldID)
        XCTAssertEqual(supervisor.lastFailure?.lastReceipt, .seconds(5))
        XCTAssertNil(supervisor.lastFailure?.termination)
        XCTAssertNil(activity(states.last))
        await supervisor.stop()
    }

    @MainActor
    func testRetryNowImmediatelyInvalidatesLiveDataAndWaitsForReaping() async throws {
        let factory = SupervisionTestFactory()
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        let old = factory.children[0]
        let snapshot = try SnapshotDecoder.decode(runtimeFixture("working"))
        old.emit(snapshot)
        _ = await eventually { self.activity(states.last) != nil }
        let originalID = activity(states.last)?.id
        old.holdReaping()

        supervisor.retryNow()
        supervisor.retryNow()
        XCTAssertNil(activity(states.last))
        _ = await eventually { old.cancellationCount == 1 }
        factory.clock.advance(by: .seconds(100))
        old.emit(snapshot)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertNil(activity(states.last))
        XCTAssertEqual(factory.children.count, 1)

        old.finish(.cancelled)
        _ = await eventually { factory.children.count == 2 }
        factory.children[1].emit(snapshot)
        _ = await eventually { self.activity(states.last) != nil }
        XCTAssertNotEqual(activity(states.last)?.id, originalID)
        old.emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        await Task.yield()
        XCTAssertEqual(activity(states.last)?.snapshot, snapshot)
        XCTAssertEqual(factory.overlapCount, 0)
        await supervisor.stop()
    }

    @MainActor
    func testRetryNowBypassesBackoffWithoutLeavingAnOldRetryTimer() async throws {
        let factory = SupervisionTestFactory()
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        factory.children[0].finish(.exited(status: 1))
        _ = await eventually { supervisor.lastFailure != nil }
        supervisor.retryNow()
        _ = await eventually { factory.children.count == 2 }
        XCTAssertEqual(factory.clock.now, .zero)
        factory.children[1].emit(try SnapshotDecoder.decode(runtimeFixture("empty")))
        _ = await eventually { self.activity(states.last) != nil }
        let id = activity(states.last)?.id
        factory.clock.advance(by: .seconds(1))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 2)
        XCTAssertEqual(activity(states.last)?.id, id)
        XCTAssertEqual(factory.overlapCount, 0)
        await supervisor.stop()
    }

    @MainActor
    func testFailureAndRetryKeepAnotherSourceLiveAndAcceptingSnapshots() async throws {
        let factory = SupervisionTestFactory()
        var firstStates: [SourceState] = []
        var healthyStates: [SourceState] = []
        let first = SourceSupervisor(source: try source("first"), runtime: factory.runtime) { firstStates.append($0) }
        let healthy = SourceSupervisor(source: try source("healthy"), runtime: factory.runtime) { healthyStates.append($0) }
        first.start()
        healthy.start()
        let working = try SnapshotDecoder.decode(runtimeFixture("working"))
        factory.children[0].emit(working)
        factory.children[1].emit(working)
        _ = await eventually { self.activity(firstStates.last) != nil && self.activity(healthyStates.last) != nil }
        let healthyID = activity(healthyStates.last)?.id
        let healthyChild = factory.children[1]

        factory.children[0].finish(.decodeFailed(.unsupportedVersion(1)))
        _ = await eventually { first.lastFailure != nil }
        XCTAssertNil(activity(firstStates.last))
        XCTAssertEqual(activity(healthyStates.last)?.id, healthyID)
        XCTAssertEqual(activity(healthyStates.last)?.snapshot, working)
        XCTAssertEqual(healthyChild.cancellationCount, 0)

        let empty = try SnapshotDecoder.decode(runtimeFixture("empty"))
        healthyChild.emit(empty)
        _ = await eventually { self.activity(healthyStates.last)?.snapshot == empty }
        first.retryNow()
        _ = await eventually { factory.children.count == 3 }
        XCTAssertEqual(activity(healthyStates.last)?.id, healthyID)
        XCTAssertEqual(healthyChild.cancellationCount, 0)
        XCTAssertEqual(factory.overlapCount, 0)
        await first.stop()
        await healthy.stop()
    }

    @MainActor
    func testStopDuringRetryReapingIsQuietAndNeverStartsReplacement() async throws {
        let factory = SupervisionTestFactory()
        var states: [SourceState] = []
        let supervisor = SourceSupervisor(source: try source(), runtime: factory.runtime) { states.append($0) }
        supervisor.start()
        let child = factory.children[0]
        child.holdReaping()
        supervisor.retryNow()
        _ = await eventually { child.cancellationCount == 1 }
        let count = states.count
        let stop = Task { await supervisor.stop() }
        await Task.yield()
        factory.clock.advance(by: .seconds(1_000))
        child.emit(try SnapshotDecoder.decode(runtimeFixture("working")))
        child.finish(.cancelled)
        await stop.value
        supervisor.retryNow()
        supervisor.recheckFreshness()
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(factory.children.count, 1)
        XCTAssertEqual(states.count, count)
        XCTAssertNil(supervisor.lastFailure)
        XCTAssertTrue(child.isReaped)
    }
}
