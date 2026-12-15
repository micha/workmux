import Darwin
import Foundation
import XCTest
@testable import WorkmuxActivity

final class LocalActivityWatchTests: XCTestCase {
    func testSpacedExecutableUsesExactArgvAndExplicitEnvironment() async throws {
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$@" > "$WM_TEST_DIRECTORY/argv"
            printf '%s\\n' "$PATH" "$WM_EXPLICIT" "${HOME-unset}" > "$WM_TEST_DIRECTORY/environment"
            """ + "\n" + FakeWatchExecutable.emit(try fixtureData("empty")))
        let selector = "/private/tmp/socket ;$(touch must-not-exist)"
        let command = try child.command(
            selector: .socket(selector), extraEnvironment: ["WM_EXPLICIT": "value ;$()"]
        )
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: command) { recorder.append($0) }
        let result = try await boundedTermination(watch)

        XCTAssertEqual(result.reason, .endOfFile)
        XCTAssertEqual(try String(contentsOf: child.directory.appendingPathComponent("argv"), encoding: .utf8),
                       "--socket=\(selector)\nagent\nwatch\n--json\n")
        XCTAssertEqual(try String(contentsOf: child.directory.appendingPathComponent("environment"), encoding: .utf8),
                       "/chosen GUI tools/bin:/usr/bin:/bin\nvalue ;$()\nunset\n")
        XCTAssertEqual(recorder.snapshots, try [SnapshotDecoder.decode(fixtureData("empty"))])
        XCTAssertTrue(recorder.callbacksWereSerialAndOffMain)
    }

    func testFragmentedUTF8AndConsecutiveCompleteSnapshotsPreserveOrder() async throws {
        let first = try fixtureData("multiple-linked")
        let second = try fixtureData("renamed-nullable")
        let empty = try fixtureData("empty")
        // Every scalar can be split across writes; the trailing frames may share a read.
        let script = first.map { FakeWatchExecutable.emit(Data([$0])) }.joined()
            + FakeWatchExecutable.emit(second + empty)
        let child = try FakeWatchExecutable(body: script)
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
        let result = try await boundedTermination(watch)

        XCTAssertEqual(result.reason, .endOfFile)
        XCTAssertEqual(recorder.snapshots, try [
            SnapshotDecoder.decode(first), SnapshotDecoder.decode(second), SnapshotDecoder.decode(empty)
        ])
        XCTAssertTrue(recorder.callbacksWereSerialAndOffMain)
    }

    func testBusyStderrIsDrainedWhileStdoutRemainsReadableAndDiagnosticsAreBounded() async throws {
        let wire = try fixtureData("multiple-linked")
        let script = FakeWatchExecutable.emit(wire) + """
            i=0
            while [ "$i" -lt 256 ]; do
                \(FakeWatchExecutable.emit(Data(repeating: 120, count: 1024), toStderr: true))
                i=$((i + 1))
            done
            """ + "\n" + FakeWatchExecutable.emit(wire)
        let child = try FakeWatchExecutable(body: script)
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
        let result = try await boundedTermination(watch)

        XCTAssertEqual(result.reason, .endOfFile)
        XCTAssertEqual(recorder.snapshots, try [SnapshotDecoder.decode(wire), SnapshotDecoder.decode(wire)])
        XCTAssertEqual(result.stderrByteCount, LocalWatchTermination.maximumDiagnosticBytes)
        XCTAssertTrue(result.stderrTruncated)
    }

    func testMissingExecutableIsTypedLaunchFailureWithoutSnapshots() async throws {
        let command = try ActivityWatchCommand(
            executableURL: FileManager.default.temporaryDirectory
                .appendingPathComponent("missing-workmux-\(UUID().uuidString)"),
            selector: .server("workmux"), environment: [:]
        )
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: command) { recorder.append($0) }
        let result = try await boundedTermination(watch)
        XCTAssertEqual(result.reason, .launchFailed)
        XCTAssertEqual(result.stderrByteCount, 0)
        XCTAssertFalse(result.stderrTruncated)
        XCTAssertTrue(recorder.snapshots.isEmpty)
        let repeated = try await boundedTermination(watch, cancelling: true)
        XCTAssertEqual(repeated, result)
    }

    func testMalformedAndTruncatedFramesAreTypedDecodeFailures() async throws {
        let invalid: [(Data, SnapshotError)] = [
            (Data("not JSON\n".utf8), .invalidSnapshot),
            (Data([0xFF, 10]), .invalidUTF8),
            (Data(try fixtureData("empty").dropLast()), .incompleteFrame)
        ]
        for (bytes, error) in invalid {
            let child = try FakeWatchExecutable(body: FakeWatchExecutable.emit(bytes))
            let recorder = SnapshotRecorder()
            let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
            let result = try await boundedTermination(watch)
            XCTAssertEqual(result.reason, .decodeFailed(error))
            XCTAssertTrue(recorder.snapshots.isEmpty)
            try assertReaped(child)
        }
    }

    func testOversizedFrameFailsAndStopsTheStillRunningProducer() async throws {
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            i=0
            while [ "$i" -lt 4097 ]; do
                \(FakeWatchExecutable.emit(Data(repeating: 32, count: 1024)))
                i=$((i + 1))
            done
            exec /bin/sleep 30
            """)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in
            XCTFail("An oversized unterminated frame is not a snapshot")
        }
        let result = try await boundedTermination(watch)
        XCTAssertEqual(result.reason, .decodeFailed(.frameTooLarge))
        try assertReaped(child)
    }

    func testNaturalEarlyExitAndSignalRemainDistinctFromEOF() async throws {
        for (body, expected) in [
            ("exit 7", LocalWatchTermination.Reason.exited(status: 7)),
            ("kill -TERM \"$$\"", LocalWatchTermination.Reason.signalled(signal: SIGTERM)),
            ("exit 0", LocalWatchTermination.Reason.endOfFile)
        ] {
            let child = try FakeWatchExecutable(body: body)
            let recorder = SnapshotRecorder()
            let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
            let result = try await boundedTermination(watch)
            XCTAssertEqual(result.reason, expected)
            XCTAssertTrue(recorder.snapshots.isEmpty)
            try assertReaped(child)
        }
    }

    func testValidSnapshotIsDeliveredBeforeNaturalNonzeroExitResult() async throws {
        let wire = try fixtureData("multiple-linked")
        let child = try FakeWatchExecutable(body: FakeWatchExecutable.emit(wire) + "exit 9")
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
        let result = try await boundedTermination(watch)
        XCTAssertEqual(result.reason, .exited(status: 9))
        XCTAssertEqual(recorder.snapshots, try [SnapshotDecoder.decode(wire)])
        try assertReaped(child)
    }

    func testConcurrentWaitersObserveTheSameReapedResult() async throws {
        let child = try FakeWatchExecutable(body: """
            printf ready > "$WM_TEST_DIRECTORY/ready"
            exec /bin/sleep 30
            """)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in }
        let first = TerminationRecorder()
        let second = TerminationRecorder()
        let firstDone = expectation(description: "first waiter")
        let secondDone = expectation(description: "second waiter")
        let firstTask = Task {
            first.set(await watch.waitForTermination())
            firstDone.fulfill()
        }
        let secondTask = Task {
            second.set(await watch.waitForTermination())
            secondDone.fulfill()
        }
        defer {
            firstTask.cancel()
            secondTask.cancel()
        }
        guard await waitForFile(child.directory.appendingPathComponent("ready")) else {
            _ = try await boundedTermination(watch, cancelling: true)
            return
        }
        let result = try await boundedTermination(watch, cancelling: true)
        await fulfillment(of: [firstDone, secondDone], timeout: 5)
        XCTAssertEqual(first.value, result)
        XCTAssertEqual(second.value, result)
        try assertReaped(child)
    }

    func testEOFWithStillRunningChildStopsAndReapsIt() async throws {
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            exec 1>&-
            exec /bin/sleep 30
            """)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in
            XCTFail("EOF must not fabricate an empty snapshot")
        }
        let result = try await boundedTermination(watch)
        XCTAssertEqual(result.reason, .endOfFile)
        try assertReaped(child)
    }

    func testCancellationWhileReadingPartialFrameIsIdempotentAndReaps() async throws {
        let wire = try fixtureData("empty")
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            """ + "\n" + FakeWatchExecutable.emit(wire) + FakeWatchExecutable.emit(Data([0xC3])) + """
            printf ready > "$WM_TEST_DIRECTORY/ready"
            exec /bin/sleep 30
            """)
        let recorder = SnapshotRecorder()
        let watch = LocalActivityWatch.start(command: try child.command()) { recorder.append($0) }
        guard await waitForFile(child.directory.appendingPathComponent("ready")) else {
            _ = try await boundedTermination(watch, cancelling: true)
            return
        }
        let result = try await boundedTermination(watch, cancelling: true)
        XCTAssertEqual(result.reason, .cancelled)
        let secondCancel = try await boundedTermination(watch, cancelling: true)
        let waited = try await boundedTermination(watch)
        XCTAssertEqual(secondCancel, result)
        XCTAssertEqual(waited, result)
        XCTAssertLessThanOrEqual(recorder.snapshots.count, 1)
        XCTAssertTrue(recorder.callbacksWereSerialAndOffMain)
        try assertReaped(child)
    }

    func testCancellationEscalatesWhenChildIgnoresTermination() async throws {
        let child = try FakeWatchExecutable(body: """
            trap '' TERM
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            printf ready > "$WM_TEST_DIRECTORY/ready"
            while :; do :; done
            """)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in
            XCTFail("A silent child must not produce snapshots")
        }
        guard await waitForFile(child.directory.appendingPathComponent("ready")) else {
            _ = try await boundedTermination(watch, cancelling: true)
            return
        }
        let result = try await boundedTermination(watch, cancelling: true)
        XCTAssertEqual(result.reason, .cancelled)
        try assertReaped(child)
    }

    func testBlockedCallbackCannotPreventCancellationAndReaping() async throws {
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            """ + "\n" + FakeWatchExecutable.emit(try fixtureData("empty")) + "exec /bin/sleep 30")
        let entered = expectation(description: "callback entered")
        let release = DispatchSemaphore(value: 0)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in
            entered.fulfill()
            release.wait()
        }
        defer { release.signal() }
        await fulfillment(of: [entered], timeout: 5)

        let result = try await boundedTermination(watch, cancelling: true)
        XCTAssertEqual(result.reason, .cancelled)
        try assertReaped(child)
    }

    func testCancellingAWaitingTaskAlsoStopsAndReapsTheChild() async throws {
        let child = try FakeWatchExecutable(body: """
            printf '%s\\n' "$$" > "$WM_TEST_DIRECTORY/pid"
            printf ready > "$WM_TEST_DIRECTORY/ready"
            exec /bin/sleep 30
            """)
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in }
        let waiter = Task { await watch.waitForTermination() }
        guard await waitForFile(child.directory.appendingPathComponent("ready")) else {
            _ = try await boundedTermination(watch, cancelling: true)
            return
        }
        waiter.cancel()
        let result = try await boundedTermination(watch)
        XCTAssertEqual(result.reason, .cancelled)
        try assertReaped(child)
    }

    func testImmediateCancellationIsSafeBeforeLaunchCompletes() async throws {
        let child = try FakeWatchExecutable(body: "exec /bin/sleep 30")
        let watch = LocalActivityWatch.start(command: try child.command()) { _ in }
        let result = try await boundedTermination(watch, cancelling: true)
        XCTAssertEqual(result.reason, .cancelled)
        let repeated = try await boundedTermination(watch)
        XCTAssertEqual(repeated, result)
    }

    func testIndependentRunsNeverReuseAPartialFramer() async throws {
        let first = try FakeWatchExecutable(body: FakeWatchExecutable.emit(Data([0xC3])))
        let broken = LocalActivityWatch.start(command: try first.command()) { _ in
            XCTFail("An unterminated scalar is not a snapshot")
        }
        let brokenResult = try await boundedTermination(broken)
        XCTAssertEqual(brokenResult.reason, .decodeFailed(.incompleteFrame))

        let wire = try fixtureData("empty")
        let second = try FakeWatchExecutable(body: FakeWatchExecutable.emit(wire))
        let recorder = SnapshotRecorder()
        let healthy = LocalActivityWatch.start(command: try second.command()) { recorder.append($0) }
        let healthyResult = try await boundedTermination(healthy)
        XCTAssertEqual(healthyResult.reason, .endOfFile)
        XCTAssertEqual(recorder.snapshots, try [SnapshotDecoder.decode(wire)])
    }

    /// An unstructured waiter lets XCTest observe a timeout without a structured
    /// task-group scope then waiting forever for a broken process implementation.
    /// Cancelling the observer also requests transport cleanup; never await it
    /// after a timeout. All fake hangs are otherwise disposable private children.
    private func boundedTermination(
        _ watch: LocalActivityWatch,
        cancelling: Bool = false,
        timeout: TimeInterval = 5,
        file: StaticString = #filePath,
        line: UInt = #line
    ) async throws -> LocalWatchTermination {
        let completed = expectation(description: "watch termination")
        let result = TerminationRecorder()
        let task = Task {
            let value: LocalWatchTermination
            if cancelling { value = await watch.cancelAndReap() }
            else { value = await watch.waitForTermination() }
            result.set(value)
            completed.fulfill()
        }
        await fulfillment(of: [completed], timeout: timeout)
        guard let value = result.value else {
            task.cancel()
            return try XCTUnwrap(result.value, "Watch did not terminate before deadline", file: file, line: line)
        }
        return value
    }

    private func waitForFile(
        _ url: URL,
        file: StaticString = #filePath,
        line: UInt = #line
    ) async -> Bool {
        let deadline = DispatchTime.now().uptimeNanoseconds + 5_000_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if FileManager.default.fileExists(atPath: url.path) { return true }
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("Fake child did not become ready", file: file, line: line)
        return false
    }

    private func assertReaped(
        _ child: FakeWatchExecutable,
        file: StaticString = #filePath,
        line: UInt = #line
    ) throws {
        let text = try String(contentsOf: child.directory.appendingPathComponent("pid"), encoding: .utf8)
        let pid = try XCTUnwrap(Int32(text.trimmingCharacters(in: .whitespacesAndNewlines)), file: file, line: line)
        errno = 0
        let result = Darwin.kill(pid, 0)
        let code = errno
        XCTAssertEqual(result, -1, file: file, line: line)
        XCTAssertEqual(code, ESRCH, "Child still exists after cancel-and-reap", file: file, line: line)
    }
}
