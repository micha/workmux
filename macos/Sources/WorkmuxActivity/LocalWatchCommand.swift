import Foundation

/// Validation failures never include executable paths, selectors or environment values.
public enum LocalWatchCommandError: Error, Equatable, Sendable {
    case invalidExecutableURL
    case invalidServerName
    case invalidSocketPath
    case invalidEnvironment
}

/// The one fixed local operation supported by the activity transport.
///
/// Executables are not looked up on PATH and no shell is involved. The caller
/// supplies the entire child environment, including a PATH that can find tmux
/// when launching from a GUI. Nothing is inherited implicitly.
public struct LocalWatchCommand: Equatable, Sendable {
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
            throw LocalWatchCommandError.invalidExecutableURL
        }

        let selectorArgument: String
        switch selector {
        case .server(let name):
            guard !name.isEmpty, !name.utf8.contains(0) else {
                throw LocalWatchCommandError.invalidServerName
            }
            selectorArgument = "--server=" + name
        case .socket(let path):
            guard path.hasPrefix("/"), !path.utf8.contains(0) else {
                throw LocalWatchCommandError.invalidSocketPath
            }
            selectorArgument = "--socket=" + path
        }
        guard environment.allSatisfy({ key, value in
            !key.isEmpty && !key.contains("=") && !key.utf8.contains(0)
                && !value.utf8.contains(0)
        }) else {
            throw LocalWatchCommandError.invalidEnvironment
        }

        self.executableURL = executableURL
        // The equals form preserves even a server name beginning with "-".
        self.arguments = [selectorArgument, "agent", "watch", "--json"]
        self.environment = environment
    }
}
