import Foundation
import XCTest
@testable import WorkmuxActivity

final class ActivityWatchCommandTests: XCTestCase {
    func testServerArgumentsAreFixedAndValuesAreNeverShellQuoted() throws {
        let executable = URL(fileURLWithPath: "/Applications/Workmux Tools/workmux ;$()")
        let environment = ["PATH": "/opt/tmux tools/bin:/usr/bin:/bin", "CUSTOM": "value ;$()"]
        let command = try ActivityWatchCommand(
            executableURL: executable,
            selector: .server("- server ;$(not-a-command)"),
            environment: environment
        )
        XCTAssertEqual(command.executableURL, executable)
        XCTAssertEqual(command.arguments, [
            "--server=- server ;$(not-a-command)", "agent", "watch", "--json"
        ])
        XCTAssertEqual(command.environment, environment)
    }

    func testSocketArgumentsPreserveTheWholeAbsolutePath() throws {
        let command = try ActivityWatchCommand(
            executableURL: URL(fileURLWithPath: "/not-installed/workmux"),
            selector: .socket("/private/tmp/tmux socket ;$()/socket"),
            environment: [:]
        )
        XCTAssertEqual(command.arguments, [
            "--socket=/private/tmp/tmux socket ;$()/socket", "agent", "watch", "--json"
        ])
        XCTAssertEqual(command.environment, [:])
    }

    func testInvalidExecutableURLsAreRejectedWithoutCheckingInstallation() throws {
        for value in [
            "https://example.invalid/workmux",
            "file:relative-workmux",
            "file://other-machine/usr/bin/workmux",
            "file://user@localhost/usr/bin/workmux",
            "file://localhost:123/usr/bin/workmux",
            "file:///usr/bin/workmux?query",
            "file:///usr/bin/workmux#fragment",
            "file:///usr/bin/workmux%00hidden"
        ] {
            let url = try XCTUnwrap(URL(string: value))
            XCTAssertThrowsError(try ActivityWatchCommand(
                executableURL: url, selector: .server("workmux"), environment: [:]
            )) { error in
                XCTAssertEqual(error as? ActivityWatchCommandError, .invalidExecutableURL)
            }
        }
    }

    func testEmptyAndNULSelectorsAndRelativeSocketPathsAreRejected() throws {
        let executable = URL(fileURLWithPath: "/usr/local/bin/workmux")
        let invalid: [(ActivityWatchCommand.Selector, ActivityWatchCommandError)] = [
            (.server(""), .invalidServerName),
            (.server("work\0mux"), .invalidServerName),
            (.socket(""), .invalidSocketPath),
            (.socket("relative/socket"), .invalidSocketPath),
            (.socket("/tmp/socket\0suffix"), .invalidSocketPath)
        ]
        for (selector, expected) in invalid {
            XCTAssertThrowsError(try ActivityWatchCommand(
                executableURL: executable, selector: selector, environment: [:]
            )) { error in
                XCTAssertEqual(error as? ActivityWatchCommandError, expected)
            }
        }
    }

    func testEnvironmentIsExplicitAndCannotContainExecveInvalidEntries() throws {
        for environment in [
            ["": "value"],
            ["BAD=KEY": "value"],
            ["BAD\0KEY": "value"],
            ["KEY": "value\0suffix"]
        ] {
            XCTAssertThrowsError(try ActivityWatchCommand(
                executableURL: URL(fileURLWithPath: "/usr/local/bin/workmux"),
                selector: .server("workmux"), environment: environment
            )) { error in
                XCTAssertEqual(error as? ActivityWatchCommandError, .invalidEnvironment)
            }
            XCTAssertThrowsError(try ActivityWatchCommand(
                sshHost: "devbox", remoteExecutable: "/opt/bin/workmux",
                selector: .server("default"), environment: environment
            )) { error in
                XCTAssertEqual(error as? ActivityWatchCommandError, .invalidEnvironment)
            }
        }
    }

    func testSSHUsesExactlyTheNoninteractiveSystemCommandAndOneQuotedRemoteOperation() throws {
        let environment = ["SSH_AUTH_SOCK": "/private/agent socket", "HOME": "/private/test home"]
        let command = try ActivityWatchCommand(
            sshHost: "devbox-team_1", remoteExecutable: "/opt/Workmux tools/workmux",
            selector: .server("-default ;$(literal)"), environment: environment
        )
        XCTAssertEqual(command.executableURL.path, "/usr/bin/ssh")
        XCTAssertEqual(command.arguments, [
            "-T", "-n",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "UpdateHostKeys=no",
            "-o", "VerifyHostKeyDNS=no",
            "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no",
            "-o", "NumberOfPasswordPrompts=0",
            "-o", "ClearAllForwardings=yes",
            "-o", "ForwardAgent=no",
            "-o", "ForwardX11=no",
            "-o", "PermitLocalCommand=no",
            "-o", "RemoteCommand=none",
            "-o", "ControlMaster=no",
            "-o", "ControlPath=none",
            "-o", "ControlPersist=no",
            "-o", "ForkAfterAuthentication=no",
            "-o", "ConnectTimeout=10",
            "-o", "ConnectionAttempts=1",
            "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=2",
            "--", "devbox-team_1",
            "'/opt/Workmux tools/workmux' '--server=-default ;$(literal)' 'agent' 'watch' '--json'"
        ])
        XCTAssertEqual(command.environment, environment)
    }

    func testSSHRemoteShellQuotingRoundTripsSpacesQuotesAndMetacharactersWithoutExecution() throws {
        let executable = "/remote/tools 'quoted' ;$(printf injected)/workmux"
        let socket = "/run/team's socket ;$HOME $(printf injected).sock"
        let command = try ActivityWatchCommand(
            sshHost: "devbox", remoteExecutable: executable,
            selector: .socket(socket), environment: [:]
        )
        let remote = try XCTUnwrap(command.arguments.last)
        XCTAssertEqual(remote,
            "'/remote/tools '\\''quoted'\\'' ;$(printf injected)/workmux' '--socket=/run/team'\\''s socket ;$HOME $(printf injected).sock' 'agent' 'watch' '--json'")

        // Only local shell builtins run. The remote executable is a literal
        // argument to `set`, never invoked; no SSH, accounts or network involved.
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = ["-c", "set -- " + remote + "; printf '%s\\0' \"$@\""]
        process.environment = [:]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        try process.run()
        try output.fileHandleForWriting.close()
        let bytes = output.fileHandleForReading.readDataToEndOfFile()
        try output.fileHandleForReading.close()
        process.waitUntilExit()
        XCTAssertEqual(process.terminationStatus, 0)
        XCTAssertEqual(bytes.split(separator: 0).map { String(decoding: $0, as: UTF8.self) }, [
            executable, "--socket=" + socket, "agent", "watch", "--json"
        ])
    }

    func testSSHRejectsOptionLikeAmbiguousAndNonAliasHosts() throws {
        for host in [
            "", "-devbox", "--", " devbox", "dev box", "devbox ",
            "user@devbox", "devbox:22", "ssh://devbox", "devbox/alias",
            "devbox;command", "devbox\nx", "dé v", "_devbox", ".devbox",
            "*", "[::1]", "devbox=other", "devbox\0hidden"
        ] {
            XCTAssertThrowsError(try ActivityWatchCommand(
                sshHost: host, remoteExecutable: "/opt/bin/workmux",
                selector: .server("default"), environment: [:]
            )) { XCTAssertEqual($0 as? ActivityWatchCommandError, .invalidSSHHost) }
        }
        for host in ["devbox", "DEV_01.example-test", "1", "127.0.0.1"] {
            XCTAssertNoThrow(try ActivityWatchCommand(
                sshHost: host, remoteExecutable: "/opt/bin/workmux",
                selector: .server("default"), environment: [:]
            ))
        }
    }

    func testSSHRejectsNonabsoluteExecutablesAndInvalidRemoteSelectors() throws {
        for executable in ["", "workmux", "~/bin/workmux", "relative/workmux", "/tool\0x", "/tool\nx"] {
            XCTAssertThrowsError(try ActivityWatchCommand(
                sshHost: "devbox", remoteExecutable: executable,
                selector: .server("default"), environment: [:]
            )) { XCTAssertEqual($0 as? ActivityWatchCommandError, .invalidRemoteExecutable) }
        }
        let invalid: [(ActivityWatchCommand.Selector, ActivityWatchCommandError)] = [
            (.server(""), .invalidServerName), (.server("name\nother"), .invalidServerName),
            (.socket("relative/socket"), .invalidSocketPath),
            (.socket("/run/socket\nother"), .invalidSocketPath)
        ]
        for (selector, expected) in invalid {
            XCTAssertThrowsError(try ActivityWatchCommand(
                sshHost: "devbox", remoteExecutable: "/opt/bin/workmux",
                selector: selector, environment: [:]
            )) { XCTAssertEqual($0 as? ActivityWatchCommandError, expected) }
        }
    }
}
