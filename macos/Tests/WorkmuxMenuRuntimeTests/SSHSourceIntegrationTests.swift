import Foundation
import XCTest
import WorkmuxActivity
import WorkmuxMenuPresentation
@testable import WorkmuxMenuRuntime

final class SSHSourceIntegrationTests: XCTestCase {
    @MainActor
    func testSSHOnlyPreservesExactArgvAndUsesTheExistingSnapshotPipeline() async throws {
        let harness = try RuntimeTestHarness()
        let argumentsFile = harness.file("SSH argv")
        let fakeSSH = try harness.watcher("ssh-argv", body:
            "printf '%s\\0' \"$@\" > " + harness.quote(argumentsFile.path) + "\n"
            + RuntimeTestHarness.emit(try runtimeFixture("multiple-linked")) + "exec /bin/sleep 30")
        let remoteExecutable = "/remote/workmux tools/wm 'quoted' ;$(literal)"
        var source = harness.sshSource("remote", executable: remoteExecutable)
        source.removeValue(forKey: "server")
        source["socket"] = "/remote/a socket 'quoted' ;$(literal)/tmux.sock"
        try harness.writeSources([source])
        let fake = FakeSSHRuntime(executableURL: fakeSSH)
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: fake.runtime)
        await controller.reload()
        _ = await eventually { controller.presentation.sources.first?.isLive == true }
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 2)
        let commands = fake.commands
        XCTAssertEqual(commands.count, 1)
        let command = try XCTUnwrap(commands.first)
        XCTAssertEqual(command.executableURL.path, "/usr/bin/ssh")
        let actualArguments = try Data(contentsOf: argumentsFile).split(separator: 0)
            .map { String(decoding: $0, as: UTF8.self) }
        XCTAssertEqual(actualArguments, command.arguments)
        XCTAssertEqual(Array(command.arguments.suffix(2)), [
            "trusted-devbox",
            #"'/remote/workmux tools/wm '\''quoted'\'' ;$(literal)' '--socket=/remote/a socket '\''quoted'\'' ;$(literal)/tmux.sock' 'agent' 'watch' '--json'"#
        ])
        XCTAssertNil(command.environment["TMUX"])
        XCTAssertNil(command.environment["TMUX_PANE"])
        await controller.shutdown()
        try harness.assertReaped("ssh-argv")
    }

    @MainActor
    func testAbsentRemoteWorkmuxAndUnexpectedStdoutRecoverWithoutHidingLocalCounts() async throws {
        for (name, failure) in [
            ("absent-workmux", "printf 'private remote executable not found\\n' >&2\nexit 127\n"),
            ("unexpected-stdout", "printf 'private login banner, not JSON\\n'\nexec /bin/sleep 30\n")
        ] {
            let harness = try RuntimeTestHarness()
            let emit = RuntimeTestHarness.emit(try runtimeFixture("multiple-linked"))
            let local = try harness.watcher("local", body: emit + "exec /bin/sleep 30")
            let marker = harness.quote(harness.file("first SSH launch").path)
            let fakeSSH = try harness.watcher(name, body:
                "if [ ! -e " + marker + " ]; then\nprintf x > " + marker + "\n"
                + failure + "fi\n" + emit + "exec /bin/sleep 30")
            try harness.writeSources([
                harness.source("local", executable: local), harness.sshSource("remote")
            ])
            let fake = FakeSSHRuntime(executableURL: fakeSSH, localExecutableURLs: [local])
            let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: fake.runtime)
            await controller.reload()
            _ = await eventually {
                controller.presentation.sources.first?.isLive == true
                    && controller.presentation.sources.last?.state.isRetrying == true
            }
            let localID = controller.presentation.sources.first?.activity?.id
            XCTAssertEqual(controller.presentation.state, .partiallyUnavailable)
            XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
            XCTAssertEqual(controller.presentation.sources.last?.sessions.count, 0)
            XCTAssertFalse(controller.presentation.menuBarText.contains("private"))
            fake.clock.advance(by: .seconds(1))
            _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
            XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
            XCTAssertEqual(controller.presentation.sources.first?.activity?.id, localID)
            XCTAssertEqual(try harness.launches("local").count, 1)
            XCTAssertEqual(try harness.launches(name).count, 2)
            XCTAssertFalse(FileManager.default.fileExists(atPath: harness.file(name + ".overlap").path))
            await controller.shutdown()
            try harness.assertReaped("local")
            try harness.assertReaped(name)
        }
    }

    @MainActor
    func testFailedLocalSourcePreservesHealthySSHCountsAndRecoversIndependently() async throws {
        let harness = try RuntimeTestHarness()
        let emit = RuntimeTestHarness.emit(try runtimeFixture("multiple-linked"))
        let local = harness.file("late-local watcher ;$()")
        let fakeSSH = try harness.watcher("healthy-ssh", body: emit + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("local", executable: local), harness.sshSource("remote")])
        let fake = FakeSSHRuntime(executableURL: fakeSSH, localExecutableURLs: [local])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: fake.runtime)
        await controller.reload()
        _ = await eventually {
            controller.presentation.sources.first?.state.isRetrying == true
                && controller.presentation.sources.last?.isLive == true
        }
        let remoteID = controller.presentation.sources.last?.activity?.id
        XCTAssertEqual(controller.presentation.state, .partiallyUnavailable)
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(controller.presentation.sources.first?.sessions.count, 0)
        _ = try harness.watcher("late-local", body: emit + "exec /bin/sleep 30")
        fake.clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        XCTAssertEqual(controller.presentation.sources.last?.activity?.id, remoteID)
        XCTAssertEqual(try harness.launches("healthy-ssh").count, 1)
        XCTAssertEqual(try harness.launches("late-local").count, 1)
        await controller.shutdown()
        try harness.assertReaped("healthy-ssh")
        try harness.assertReaped("late-local")
    }

    @MainActor
    func testConnectionLossRemovesOnlyRemoteCountsAndRetriesAfterReaping() async throws {
        let harness = try RuntimeTestHarness()
        let emit = RuntimeTestHarness.emit(try runtimeFixture("multiple-linked"))
        let localUpdate = harness.quote(harness.file("local becomes empty").path)
        let local = try harness.watcher("local", body: emit
            + "while [ ! -e " + localUpdate + " ]; do /bin/sleep 0.01; done\n"
            + RuntimeTestHarness.emit(try runtimeFixture("empty")) + "exec /bin/sleep 30")
        let marker = harness.quote(harness.file("SSH has connected").path)
        let disconnect = harness.quote(harness.file("disconnect SSH").path)
        let fakeSSH = try harness.watcher("ssh-drop", body:
            "if [ ! -e " + marker + " ]; then\nprintf x > " + marker + "\n" + emit
            + "while [ ! -e " + disconnect + " ]; do /bin/sleep 0.01; done\n"
            + "printf 'private connection closed\\n' >&2\nexit 255\nfi\n"
            + emit + "exec /bin/sleep 30")
        try harness.writeSources([harness.source("local", executable: local), harness.sshSource("remote")])
        let fake = FakeSSHRuntime(executableURL: fakeSSH, localExecutableURLs: [local])
        let controller = LocalMenuController(store: LocalSettingsStore(url: harness.settingsURL), runtime: fake.runtime)
        await controller.reload()
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        let localID = controller.presentation.sources.first?.activity?.id
        let remoteID = controller.presentation.sources.last?.activity?.id
        // Identical fixture pane IDs are scoped to their configured source.
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 2, working: 2, finished: 2))
        try Data().write(to: harness.file("disconnect SSH"))
        _ = await eventually { controller.presentation.sources.last?.state.isRetrying == true }
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(controller.presentation.state, .partiallyUnavailable)
        XCTAssertEqual(controller.presentation.sources.last?.sessions.count, 0)
        try Data().write(to: harness.file("local becomes empty"))
        _ = await eventually { controller.presentation.counts.total == 0 }
        XCTAssertTrue(controller.presentation.sources.first?.isLive == true)
        fake.clock.advance(by: .seconds(1))
        _ = await eventually { controller.presentation.sources.allSatisfy(\.isLive) }
        XCTAssertEqual(controller.presentation.counts, ActivityCounts(attention: 1, working: 1, finished: 1))
        XCTAssertEqual(controller.presentation.sources.first?.activity?.id, localID)
        XCTAssertNotEqual(controller.presentation.sources.last?.activity?.id, remoteID)
        XCTAssertEqual(try harness.launches("local").count, 1)
        XCTAssertEqual(try harness.launches("ssh-drop").count, 2)
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.file("ssh-drop.overlap").path))
        await controller.shutdown()
        try harness.assertReaped("local")
        try harness.assertReaped("ssh-drop")
    }
}
