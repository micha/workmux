import Foundation
import XCTest
@testable import WorkmuxActivity

final class LocalWatchCommandTests: XCTestCase {
    func testServerArgumentsAreFixedAndValuesAreNeverShellQuoted() throws {
        let executable = URL(fileURLWithPath: "/Applications/Workmux Tools/workmux ;$()")
        let environment = ["PATH": "/opt/tmux tools/bin:/usr/bin:/bin", "CUSTOM": "value ;$()"]
        let command = try LocalWatchCommand(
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
        let command = try LocalWatchCommand(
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
            XCTAssertThrowsError(try LocalWatchCommand(
                executableURL: url, selector: .server("workmux"), environment: [:]
            )) { error in
                XCTAssertEqual(error as? LocalWatchCommandError, .invalidExecutableURL)
            }
        }
    }

    func testEmptyAndNULSelectorsAndRelativeSocketPathsAreRejected() throws {
        let executable = URL(fileURLWithPath: "/usr/local/bin/workmux")
        let invalid: [(LocalWatchCommand.Selector, LocalWatchCommandError)] = [
            (.server(""), .invalidServerName),
            (.server("work\0mux"), .invalidServerName),
            (.socket(""), .invalidSocketPath),
            (.socket("relative/socket"), .invalidSocketPath),
            (.socket("/tmp/socket\0suffix"), .invalidSocketPath)
        ]
        for (selector, expected) in invalid {
            XCTAssertThrowsError(try LocalWatchCommand(
                executableURL: executable, selector: selector, environment: [:]
            )) { error in
                XCTAssertEqual(error as? LocalWatchCommandError, expected)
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
            XCTAssertThrowsError(try LocalWatchCommand(
                executableURL: URL(fileURLWithPath: "/usr/local/bin/workmux"),
                selector: .server("workmux"),
                environment: environment
            )) { error in
                XCTAssertEqual(error as? LocalWatchCommandError, .invalidEnvironment)
            }
        }
    }
}
