import Foundation

/// Validation failures never include executable paths, hosts, selectors or environment values.
public enum ActivityWatchCommandError: Error, Equatable, Sendable {
    case invalidExecutableURL
    case invalidServerName
    case invalidSocketPath
    case invalidEnvironment
    case invalidSSHHost
    case invalidRemoteExecutable
}

/// A fixed activity operation, executed as one local child without a local shell.
///
/// The local initializer runs Workmux directly. The SSH initializer runs system
/// SSH with one separately shell-quoted remote command. Neither accepts command
/// templates or caller-supplied SSH options. The complete child environment is
/// explicit; nothing is inherited implicitly by the transport.
public struct ActivityWatchCommand: Equatable, Sendable {
    public enum Selector: Equatable, Sendable {
        case server(String)
        case socket(String)
    }

    public let executableURL: URL
    public let arguments: [String]
    public let environment: [String: String]

    public init(
        executableURL: URL,
        selector: Selector,
        environment: [String: String]
    ) throws {
        guard executableURL.isFileURL,
              executableURL.baseURL == nil,
              executableURL.path.hasPrefix("/"),
              executableURL.host.map({ $0.isEmpty || $0 == "localhost" }) ?? true,
              executableURL.user == nil,
              executableURL.password == nil,
              executableURL.port == nil,
              executableURL.query == nil,
              executableURL.fragment == nil,
              !executableURL.path.utf8.contains(0) else {
            throw ActivityWatchCommandError.invalidExecutableURL
        }
        let argument = try Self.selectorArgument(selector)
        try Self.validateEnvironment(environment)
        self.init(executableURL: executableURL,
                  arguments: [argument, "agent", "watch", "--json"],
                  environment: environment)
    }

    public init(
        sshHost: String,
        remoteExecutable: String,
        selector: Selector,
        environment: [String: String]
    ) throws {
        // A config alias only: no options, user@host, port, URI, wildcard,
        // whitespace, shell syntax or ambiguous non-ASCII spelling.
        let bytes = Array(sshHost.utf8)
        func alphanumeric(_ value: UInt8) -> Bool {
            (65...90).contains(value) || (97...122).contains(value)
                || (48...57).contains(value)
        }
        guard let first = bytes.first, alphanumeric(first),
              bytes.allSatisfy({ alphanumeric($0) || [45, 46, 95].contains($0) }) else {
            throw ActivityWatchCommandError.invalidSSHHost
        }
        guard remoteExecutable.hasPrefix("/"), !Self.hasControls(remoteExecutable) else {
            throw ActivityWatchCommandError.invalidRemoteExecutable
        }
        switch selector {
        case .server(let name):
            guard !Self.hasControls(name) else { throw ActivityWatchCommandError.invalidServerName }
        case .socket(let path):
            guard !Self.hasControls(path) else { throw ActivityWatchCommandError.invalidSocketPath }
        }
        let argument = try Self.selectorArgument(selector)
        try Self.validateEnvironment(environment)
        let remoteCommand = [remoteExecutable, argument, "agent", "watch", "--json"]
            .map(Self.shellQuote).joined(separator: " ")
        self.init(
            executableURL: URL(fileURLWithPath: "/usr/bin/ssh"),
            arguments: [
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
                "--", sshHost, remoteCommand
            ],
            environment: environment
        )
    }

    // Internal transport-test seam. Production callers can construct only one
    // of the fixed operations above; settings never accept raw argv or SSH paths.
    init(executableURL: URL, arguments: [String], environment: [String: String]) {
        self.executableURL = executableURL
        self.arguments = arguments
        self.environment = environment
    }

    private static func selectorArgument(_ selector: Selector) throws -> String {
        switch selector {
        case .server(let name):
            guard !name.isEmpty, !name.utf8.contains(0) else {
                throw ActivityWatchCommandError.invalidServerName
            }
            // The equals form preserves even a server name beginning with "-".
            return "--server=" + name
        case .socket(let path):
            guard path.hasPrefix("/"), !path.utf8.contains(0) else {
                throw ActivityWatchCommandError.invalidSocketPath
            }
            return "--socket=" + path
        }
    }

    private static func validateEnvironment(_ environment: [String: String]) throws {
        guard environment.allSatisfy({ key, value in
            !key.isEmpty && !key.contains("=") && !key.utf8.contains(0)
                && !value.utf8.contains(0)
        }) else {
            throw ActivityWatchCommandError.invalidEnvironment
        }
    }

    private static func hasControls(_ value: String) -> Bool {
        value.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }

    private static func shellQuote(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}
