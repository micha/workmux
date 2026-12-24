import Foundation

/// Fixed chosen-machine tool lookup, never a caller-supplied shell template.
/// It shares the watch command's trusted SSH policy and separately quoted argv.
public struct ToolResolutionCommand: Equatable, Sendable {
    public enum Tool: String, Equatable, Sendable {
        case workmux
        case tmux
    }

    public let executableURL: URL
    public let arguments: [String]
    public let environment: [String: String]

    public init(loginShellURL: URL, tools: [Tool], environment: [String: String]) throws {
        // Reuse exactly the executable/environment validation of direct watch.
        _ = try ActivityWatchCommand(executableURL: loginShellURL, selector: .server("default"), environment: environment)
        self.executableURL = loginShellURL
        // Let the user's login shell initialize PATH, then delegate POSIX
        // syntax to sh (the login shell itself may be fish or another shell).
        self.arguments = ["-lc", "exec /bin/sh -c " + ActivityWatchCommand.shellQuote(try Self.probe(tools))]
        self.environment = environment
    }

    public init(sshHost: String, tools: [Tool], environment: [String: String]) throws {
        try ActivityWatchCommand.validateSSHHost(sshHost)
        try ActivityWatchCommand.validateEnvironment(environment)
        let probe = try Self.probe(tools)
        let loginCommand = "exec /bin/sh -c " + ActivityWatchCommand.shellQuote(probe)
        let chooseShell = "wm_shell=${SHELL:-/bin/sh}; "
            + "case \"$wm_shell\" in /*) ;; *) wm_shell=/bin/sh ;; esac; "
            + "case \"$wm_shell\" in *[[:cntrl:]]*) wm_shell=/bin/sh ;; esac; "
            + "[ -f \"$wm_shell\" ] && [ -x \"$wm_shell\" ] || wm_shell=/bin/sh; "
            + "exec \"$wm_shell\" -lc " + ActivityWatchCommand.shellQuote(loginCommand)
        let remote = "/bin/sh -c " + ActivityWatchCommand.shellQuote(chooseShell)
        self.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
        self.arguments = ActivityWatchCommand.sshArguments(host: sshHost, remoteCommand: remote)
        self.environment = environment
    }

    private static func probe(_ tools: [Tool]) throws -> String {
        guard !tools.isEmpty, Set(tools.map(\.rawValue)).count == tools.count else {
            throw ActivityWatchCommandError.invalidRemoteExecutable
        }
        let lookups = tools.map { tool in
            let name = tool.rawValue
            let code = tool == .workmux ? 71 : 72
            return "wm_" + name + "=$(command -v " + name
                + ") || { printf '%s\\n' 'workmux-tool-missing:" + name + "'; exit " + String(code) + "; }; "
        }.joined()
        return lookups + "printf '%s\\n' " + tools.map { "\"$wm_" + $0.rawValue + "\"" }.joined(separator: " ")
            + "; printf 'workmux-tool-path:%s\\n' \"$PATH\""
    }

    // Test seam: production callers can construct only the fixed operations.
    init(executableURL: URL, arguments: [String], environment: [String: String]) {
        self.executableURL = executableURL
        self.arguments = arguments
        self.environment = environment
    }
}
