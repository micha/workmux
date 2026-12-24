import Foundation
import XCTest
@testable import WorkmuxActivity
@testable import WorkmuxMenuRuntime

final class SourceToolResolverTests: XCTestCase {
    private func source(kind: SourceKind = .ssh, executable: String? = nil,
                        tmuxDirectory: String? = nil, environment: [String: String] = [:]) throws -> LocalSource {
        try LocalSettingsStore(environment: environment).configuration(settings: [
            SourceSettings(id: "one", label: "One", kind: kind, executable: executable,
                           server: "default", tmuxDirectory: tmuxDirectory, host: kind == .ssh ? "devbox" : nil)
        ]).sources[0]
    }

    func testSSHOnlyResolvesChosenMachineAndPreservesRemotePathWithoutLocalTools() async throws {
        let recorder = ProbeCommandRecorder(result: ToolProbeResult(status: 0, output: Data("/remote/work mux\n/tmux\nworkmux-tool-path:/remote/env tools:/usr/bin\n".utf8)))
        let resolver = SourceToolResolver(run: { recorder.run($0) }, isExecutable: { _ in
            XCTFail("Remote discovery must never inspect local Workmux or tmux")
            return false
        })
        let command = try await resolver.command(for: source(environment: ["SSH_AUTH_SOCK": "/test agent", "SHELL": "/local/zsh"]))
        let probe = try XCTUnwrap(recorder.commands.first)
        XCTAssertEqual(probe.executableURL.path, "/usr/bin/ssh")
        XCTAssertEqual(probe.arguments[probe.arguments.count - 2], "devbox")
        XCTAssertEqual(Array(probe.arguments.dropLast()), Array(command.arguments.dropLast()))
        XCTAssertTrue(probe.arguments.last?.contains("command -v workmux") == true)
        XCTAssertTrue(probe.arguments.last?.contains("command -v tmux") == true)
        XCTAssertEqual(command.arguments.last,
                       "/bin/sh -c " + quote("PATH='/:/remote/env tools:/usr/bin' '/remote/work mux' '--server=default' 'agent' 'watch' '--json'"))
        XCTAssertEqual(command.environment["PATH"], LocalSettingsStore.guiPath)
        XCTAssertEqual(command.environment["SSH_AUTH_SOCK"], "/test agent")
    }

    func testExplicitScriptAndSocketNeverProbeOrRequireTmux() async throws {
        let settings = SourceSettings(id: "script", label: "Script", kind: .local,
                                      executable: "/not-installed/control watcher", socket: "/test/control")
        let source = try LocalSettingsStore(environment: [:]).configuration(settings: [settings]).sources[0]
        let resolver = SourceToolResolver(run: { _ in
            XCTFail("An explicit script must bypass discovery")
            throw SourceToolResolutionError.lookupFailed
        }, isExecutable: { _ in XCTFail("No tool probe for an explicit script"); return false })
        let command = try await resolver.command(for: source)
        XCTAssertEqual(command, source.command)
        XCTAssertEqual(command.arguments, ["--socket=/test/control", "agent", "watch", "--json"])
    }

    func testLocalLoginShellIsOneValidatedArgumentAndTmuxOverrideIsNotProbed() async throws {
        let recorder = ProbeCommandRecorder(result: ToolProbeResult(status: 0, output: Data("/chosen/workmux\nworkmux-tool-path:/user/login tools:/usr/bin\n".utf8)))
        let resolver = SourceToolResolver(run: { recorder.run($0) }, isExecutable: { ["/user/shell with spaces", "/chosen/workmux"].contains($0) })
        let command = try await resolver.command(for: source(kind: .local, tmuxDirectory: "/tmux tools ;$/bin",
                                                            environment: ["SHELL": "/user/shell with spaces"]))
        let probe = try XCTUnwrap(recorder.commands.first)
        XCTAssertEqual(probe.executableURL.path, "/user/shell with spaces")
        XCTAssertEqual(probe.arguments.first, "-lc")
        XCTAssertEqual(probe.arguments.count, 2)
        XCTAssertFalse(probe.arguments[1].contains("command -v tmux"))
        XCTAssertEqual(command.environment["PATH"], "/tmux tools ;$/bin:/user/login tools:/usr/bin")
    }

    func testInvalidLocalShellFallsBackWithoutParsingArgumentsOrRunningOtherHosts() async throws {
        let recorder = ProbeCommandRecorder(result: ToolProbeResult(status: 0, output: Data("/workmux\n/tmux\nworkmux-tool-path:/usr/bin\n".utf8)))
        let resolver = SourceToolResolver(run: { recorder.run($0) }, isExecutable: { _ in true })
        _ = try await resolver.command(for: source(kind: .local, environment: ["SHELL": "zsh -lc injected"]))
        XCTAssertEqual(recorder.commands.count, 1)
        XCTAssertEqual(recorder.commands.first?.executableURL.path, "/bin/sh")
    }

    func testDisposableLoginShellInitializesPathThenDelegatesOnlyTheFixedProbe() async throws {
        let harness = try RuntimeTestHarness()
        let bin = harness.file("fake login tools ;$()")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        for name in ["workmux", "tmux"] {
            let path = bin.appendingPathComponent(name)
            try Data("#!/bin/sh\nexit 0\n".utf8).write(to: path)
            try FileManager.default.setAttributes([.posixPermissions: NSNumber(value: 0o700)], ofItemAtPath: path.path)
        }
        let loginPath = bin.path + ":/usr/bin:/bin"
        let shell = try harness.watcher("login-shell", body:
            "[ \"$1\" = -lc ] || exit 99\ncase \"$2\" in 'exec /bin/sh -c '*) ;; *) exit 98 ;; esac\n"
            + "PATH=" + quote(loginPath) + "; export PATH\nexec /bin/sh -c \"$2\"")
        let resolver = SourceToolResolver()
        let command = try await resolver.command(for: source(kind: .local, environment: ["SHELL": shell.path]))
        XCTAssertEqual(command.executableURL.path, bin.appendingPathComponent("workmux").path)
        XCTAssertEqual(command.environment["PATH"], bin.path + ":" + loginPath)
        try harness.assertReaped("login-shell")
    }

    func testKnownMissingRequiresExactFixedMarkerAndMatchingStatus() throws {
        let cases: [(Int32, String, SourceToolResolutionError)] = [
            (71, "workmux-tool-missing:workmux\n", .workmuxNotFound),
            (72, "workmux-tool-missing:tmux\n", .tmuxNotFound),
            (255, "workmux-tool-missing:workmux\n", .lookupFailed),
            (71, "login output\nworkmux-tool-missing:workmux\n", .lookupFailed),
            (72, "workmux-tool-missing:workmux\n", .lookupFailed),
            (255, "", .lookupFailed)
        ]
        for (status, output, expected) in cases {
            XCTAssertThrowsError(try SourceToolResolver.decode(ToolProbeResult(status: status, output: Data(output.utf8)),
                                                               tools: [.workmux, .tmux], tmuxOverride: nil)) {
                XCTAssertEqual($0 as? SourceToolResolutionError, expected)
            }
        }
    }

    func testProbeRejectsAliasesFunctionsExtraOutputControlsRelativePathsAndColonDirectories() throws {
        for output in [
            "workmux\n/usr/bin/tmux\nworkmux-tool-path:/usr/bin\n", "workmux is a function\n/usr/bin/tmux\nworkmux-tool-path:/usr/bin\n",
            "alias workmux='/path'\n/usr/bin/tmux\nworkmux-tool-path:/usr/bin\n", "/workmux\n/tmux\nextra\nworkmux-tool-path:/usr/bin\n",
            "/workmux\n/colon:path/tmux\nworkmux-tool-path:/usr/bin\n", "/workmux\n/has\tcontrol/tmux\nworkmux-tool-path:/usr/bin\n", "/workmux\n/tmux",
            "/workmux\n\nworkmux-tool-path:/usr/bin\n", "/workmux\nrelative/tmux\nworkmux-tool-path:/usr/bin\n"
        ] {
            XCTAssertThrowsError(try SourceToolResolver.decode(ToolProbeResult(status: 0, output: Data(output.utf8)),
                                                               tools: [.workmux, .tmux], tmuxOverride: nil)) {
                XCTAssertEqual($0 as? SourceToolResolutionError, .invalidOutput)
            }
        }
        XCTAssertThrowsError(try SourceToolResolver.decode(ToolProbeResult(status: 0, output: Data([0xff, 10])),
                                                           tools: [.workmux], tmuxOverride: "/tmux"))
        XCTAssertThrowsError(try SourceToolResolver.decode(ToolProbeResult(status: 0, output: Data(repeating: 65, count: 16 * 1024 + 1)),
                                                           tools: [.workmux], tmuxOverride: "/tmux")) {
            XCTAssertEqual($0 as? SourceToolResolutionError, .outputTooLarge)
        }
    }

    func testLoginPathRecordIsExactControlFreeAndQuotedAsOneRemoteValue() async throws {
        let loginPath = "/env 'quoted' ;$(literal):/usr/bin"
        let recorder = ProbeCommandRecorder(result: ToolProbeResult(status: 0,
            output: Data(("/workmux\n/tmux\nworkmux-tool-path:" + loginPath + "\n").utf8)))
        let resolver = SourceToolResolver(run: { recorder.run($0) }, isExecutable: { _ in false })
        let command = try await resolver.command(for: source())
        let operation = "PATH=" + quote("/:" + loginPath) + " '/workmux' '--server=default' 'agent' 'watch' '--json'"
        XCTAssertEqual(command.arguments.last, "/bin/sh -c " + quote(operation))
        let probe = try XCTUnwrap(recorder.commands.first)
        XCTAssertTrue(probe.arguments.last?.hasPrefix("/bin/sh -c ") == true)
        XCTAssertTrue(probe.arguments.last?.contains("exec /bin/sh -c") == true)
        XCTAssertTrue(probe.arguments.last?.contains("workmux-tool-path:") == true)
        for record in ["PATH:/usr/bin", "workmux-tool-path:/has\tcontrol", "workmux-tool-path:/has\u{7f}control",
                       "workmux-tool-path:/one\nworkmux-tool-path:/two", "workmux-tool-path:/one\nextra"] {
            XCTAssertThrowsError(try SourceToolResolver.decode(ToolProbeResult(status: 0,
                output: Data(("/workmux\n/tmux\n" + record + "\n").utf8)), tools: [.workmux, .tmux], tmuxOverride: nil)) {
                XCTAssertEqual($0 as? SourceToolResolutionError, .invalidOutput)
            }
        }
    }

    private func quote(_ text: String) -> String { "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'" }

    func testSSHDirectoryAndPathsAreSeparatelyQuotedAndColonOverrideIsRejected() throws {
        let command = try ActivityWatchCommand(sshHost: "devbox", remoteExecutable: "/tools/a 'quoted' ;$/workmux",
                                               selector: .socket("/a socket ;$.sock"), environment: [:],
                                               tmuxDirectory: "/tmux 'quoted' ;$/bin")
        let operation = #"PATH='/tmux '\''quoted'\'' ;$/bin':"$PATH" '/tools/a '\''quoted'\'' ;$/workmux' '--socket=/a socket ;$.sock' 'agent' 'watch' '--json'"#
        XCTAssertEqual(command.arguments.last, "/bin/sh -c " + quote(operation))
        for directory in ["relative", "/one:/two", "/has\ncontrol"] {
            XCTAssertThrowsError(try ActivityWatchCommand(sshHost: "devbox", remoteExecutable: "/workmux",
                                                          selector: .server("default"), environment: [:], tmuxDirectory: directory))
        }
        XCTAssertThrowsError(try ToolResolutionCommand(sshHost: "-option", tools: [.workmux], environment: [:]))
    }
}

private final class ProbeCommandRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [ToolResolutionCommand] = []
    private let result: ToolProbeResult
    init(result: ToolProbeResult) { self.result = result }
    var commands: [ToolResolutionCommand] { lock.lock(); defer { lock.unlock() }; return storage }
    func run(_ command: ToolResolutionCommand) -> ToolProbeResult {
        lock.lock(); storage.append(command); lock.unlock()
        return result
    }
}
