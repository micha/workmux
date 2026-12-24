import Foundation
import XCTest
@testable import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class ToolProbeProcessTests: XCTestCase {
    private func command(_ executable: URL) -> ToolResolutionCommand {
        ToolResolutionCommand(executableURL: executable, arguments: [], environment: ["PATH": "/usr/bin:/bin"])
    }

    func testFakeProbeReturnsBoundedStdoutAndDiscardsStderrAfterReaping() async throws {
        let harness = try RuntimeTestHarness()
        let executable = try harness.watcher("probe", body:
            "printf 'private diagnostics not retained\\n' >&2\nprintf '/fake/workmux\\n/fake/tmux\\n'\nexit 0")
        let result = try await ToolProbeProcess.run(command(executable))
        XCTAssertEqual(result, ToolProbeResult(status: 0, output: Data("/fake/workmux\n/fake/tmux\n".utf8)))
        try harness.assertReaped("probe")
    }

    func testOversizeOutputAndTimeoutStopAndReapTheProbe() async throws {
        for (name, body, timeout, expected) in [
            ("oversized-probe", "while :; do printf '0123456789012345678901234567890123456789012345678901234567890123456789'; done", 5.0,
             SourceToolResolutionError.outputTooLarge),
            ("silent-probe", "trap '' TERM\nwhile :; do :; done", 0.1, .timedOut)
        ] {
            let harness = try RuntimeTestHarness()
            let executable = try harness.watcher(name, body: body)
            do {
                _ = try await ToolProbeProcess.run(command(executable), timeout: timeout)
                XCTFail("Probe must fail")
            } catch {
                XCTAssertEqual(error as? SourceToolResolutionError, expected)
            }
            try harness.assertReaped(name)
        }
    }

    func testRepeatedCompletedAndTimedOutProbesReleaseTheirStateAndCapturedBytes() async throws {
        let harness = try RuntimeTestHarness()
        let completed = try harness.watcher("release-completed", body: "printf '/fake/workmux\\n'\nexit 0")
        let timeout = try harness.watcher("release-timeout", body: "trap '' TERM\nwhile :; do :; done")
        let releases = ProbeReleaseCounter()
        for _ in 0..<3 {
            _ = try await ToolProbeProcess.run(command(completed), onRelease: { releases.increment() })
        }
        for _ in 0..<2 {
            do {
                _ = try await ToolProbeProcess.run(command(timeout), timeout: 0.1, onRelease: { releases.increment() })
                XCTFail("Expected timeout")
            } catch { XCTAssertEqual(error as? SourceToolResolutionError, .timedOut) }
        }
        _ = await eventually { releases.count == 5 }
        try harness.assertReaped("release-completed")
        try harness.assertReaped("release-timeout")
    }

    func testCancellationWaitsForChildReapAndNeverReturnsPrivateOutput() async throws {
        let harness = try RuntimeTestHarness()
        let executable = try harness.watcher("cancel-probe", body: "trap '' TERM\nwhile :; do :; done")
        let command = command(executable)
        let task = Task { try await ToolProbeProcess.run(command) }
        let deadline = Date().addingTimeInterval(5)
        while !FileManager.default.fileExists(atPath: harness.file("cancel-probe.pid").path), Date() < deadline {
            try await Task.sleep(nanoseconds: 1_000_000)
        }
        task.cancel()
        do {
            _ = try await task.value
            XCTFail("Cancelled probe must fail")
        } catch {
            XCTAssertEqual(error as? SourceToolResolutionError, .cancelled)
        }
        try harness.assertReaped("cancel-probe")
    }
}

private final class ProbeReleaseCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var value = 0
    var count: Int { lock.lock(); defer { lock.unlock() }; return value }
    func increment() { lock.lock(); value += 1; lock.unlock() }
}
