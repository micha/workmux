import Foundation
@testable import WorkmuxActivity
@testable import WorkmuxMenuRuntime

/// Runs only disposable private executables. The production SSH argv and
/// environment are preserved, but system SSH is never started by these tests.
final class FakeSSHRuntime: @unchecked Sendable {
    let clock = SupervisionTestClock()
    private let executableURL: URL
    private let localExecutablePaths: Set<String>
    private let lock = NSLock()
    private var storage: [ActivityWatchCommand] = []

    init(executableURL: URL, localExecutableURLs: [URL] = []) {
        self.executableURL = executableURL
        self.localExecutablePaths = Set(localExecutableURLs.map(\.path))
    }

    var commands: [ActivityWatchCommand] {
        lock.lock(); defer { lock.unlock() }
        return storage
    }

    var runtime: SourceSupervisionRuntime {
        SourceSupervisionRuntime(
            now: { self.clock.now },
            sleepUntil: { try await self.clock.sleep(until: $0) },
            jitter: { 1 },
            startWatch: { command, receive in self.start(command, receive: receive) }
        )
    }

    private func start(_ command: ActivityWatchCommand,
                       receive: @escaping @Sendable (ActivitySnapshot) -> Void) -> SourceWatchHandle {
        lock.lock()
        storage.append(command)
        lock.unlock()
        // Only explicitly allowlisted private local fixtures run unchanged.
        // Even an incorrect system SSH path must never reach Process in a test.
        let effective: ActivityWatchCommand
        if localExecutablePaths.contains(command.executableURL.path) {
            effective = command
        } else {
            effective = ActivityWatchCommand(
                executableURL: executableURL, arguments: command.arguments,
                environment: command.environment
            )
        }
        let watch = LocalActivityWatch.start(command: effective, onSnapshot: receive)
        return SourceWatchHandle(
            waitForTermination: { _ = await watch.waitForTermination() },
            cancelAndReap: { _ = await watch.cancelAndReap() }
        )
    }
}

extension RuntimeTestHarness {
    func sshSource(_ id: String, host: String = "trusted-devbox",
                   executable: String = "/remote/tools/workmux") -> [String: String] {
        ["id": id, "label": "Source " + id, "kind": "ssh", "host": host,
         "executable": executable, "server": "default"]
    }
}
