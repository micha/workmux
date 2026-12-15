import Foundation
import WorkmuxActivity

/// Payload-free failures: never expose paths, JSON, environment or raw errors.
public enum LocalSettingsError: Error, Equatable, Sendable {
    case unreadable
    case tooLarge
    case invalidFormat
    case invalidSource
    case duplicateID
    case duplicateLabel
    case tooManySources
    case cannotCreate

    public var userMessage: String {
        switch self {
        case .unreadable: return "Settings could not be read. The active configuration was kept."
        case .tooLarge: return "Settings exceed the 1 MiB limit. The active configuration was kept."
        case .invalidFormat: return "Settings must be a JSON object with a sources array and supported fields only. The active configuration was kept."
        case .invalidSource: return "Each source needs an ID, label, supported kind, absolute executable, and exactly one server or absolute socket selector. SSH needs a trusted host alias; tmuxDirectory is local-only. The active configuration was kept."
        case .duplicateID: return "Source IDs must be unique. The active configuration was kept."
        case .duplicateLabel: return "Source labels must be unique. The active configuration was kept."
        case .tooManySources: return "Settings allow at most 64 sources. The active configuration was kept."
        case .cannotCreate: return "The settings file could not be created or opened."
        }
    }
}

public enum SourceKind: String, Equatable, Sendable {
    case local
    case ssh
}

public struct LocalSource: Equatable, Sendable {
    public let id: String
    public let label: String
    public let kind: SourceKind
    public let command: ActivityWatchCommand

    public init(id: String, label: String, kind: SourceKind = .local, command: ActivityWatchCommand) {
        self.id = id
        self.label = label
        self.kind = kind
        self.command = command
    }
}

public struct LocalSourceConfiguration: Equatable, Sendable {
    public let sources: [LocalSource]

    public init(sources: [LocalSource] = []) {
        self.sources = sources
    }
}

/// Explicit local and trusted-SSH sources. Loading never writes, discovers hosts
/// or servers, or changes the active configuration; only a full result commits.
public struct LocalSettingsStore: Sendable {
    public static let maximumBytes = 1024 * 1024
    public static let maximumSources = 64
    public static let guiPath = "/usr/bin:/bin:/usr/sbin:/sbin"

    public static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/WorkmuxMenu", isDirectory: true)
            .appendingPathComponent("sources.json")
    }

    public let url: URL
    private let environment: [String: String]

    public init(
        url: URL = LocalSettingsStore.defaultURL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) {
        self.url = url
        self.environment = environment
    }

    /// A missing file is setup-only, not an implicit default source. All other
    /// read/decode/validation failures throw before returning any source.
    public func load() throws -> LocalSourceConfiguration {
        let attributes: [FileAttributeKey: Any]
        do {
            attributes = try FileManager.default.attributesOfItem(atPath: url.path)
        } catch let error as NSError where error.domain == NSCocoaErrorDomain
            && (error.code == CocoaError.fileReadNoSuchFile.rawValue
                || error.code == CocoaError.fileNoSuchFile.rawValue) {
            return LocalSourceConfiguration()
        } catch {
            throw LocalSettingsError.unreadable
        }
        guard attributes[.type] as? FileAttributeType == .typeRegular else {
            throw LocalSettingsError.unreadable
        }
        if let size = attributes[.size] as? NSNumber, size.int64Value > Self.maximumBytes {
            throw LocalSettingsError.tooLarge
        }
        let data: Data
        do {
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            data = try handle.read(upToCount: Self.maximumBytes + 1) ?? Data()
        } catch {
            throw LocalSettingsError.unreadable
        }
        guard data.count <= Self.maximumBytes else { throw LocalSettingsError.tooLarge }
        let document: SourceDocument
        do {
            document = try JSONDecoder().decode(SourceDocument.self, from: data)
        } catch {
            throw LocalSettingsError.invalidFormat
        }
        guard document.sources.count <= Self.maximumSources else {
            throw LocalSettingsError.tooManySources
        }
        var ids = Set<String>()
        var labels = Set<String>()
        var sources: [LocalSource] = []
        for entry in document.sources {
            guard validLabel(entry.id), validLabel(entry.label),
                  let kind = SourceKind(rawValue: entry.kind), absolutePath(entry.executable),
                  (entry.server != nil) != (entry.socket != nil) else {
                throw LocalSettingsError.invalidSource
            }
            if let server = entry.server, !validLabel(server) {
                throw LocalSettingsError.invalidSource
            }
            if let socket = entry.socket, !absolutePath(socket) {
                throw LocalSettingsError.invalidSource
            }
            switch kind {
            case .local:
                guard entry.host == nil else { throw LocalSettingsError.invalidSource }
                if let directory = entry.tmuxDirectory,
                   !absolutePath(directory) || directory.contains(":") {
                    throw LocalSettingsError.invalidSource
                }
            case .ssh:
                guard entry.host != nil, entry.tmuxDirectory == nil else {
                    throw LocalSettingsError.invalidSource
                }
            }
            guard ids.insert(entry.id).inserted else { throw LocalSettingsError.duplicateID }
            guard labels.insert(entry.label).inserted else { throw LocalSettingsError.duplicateLabel }
            var childEnvironment = environment
            childEnvironment["PATH"] = entry.tmuxDirectory.map { $0 + ":" + Self.guiPath } ?? Self.guiPath
            // Do not let a Finder/terminal launch select an implicit tmux server.
            childEnvironment.removeValue(forKey: "TMUX")
            childEnvironment.removeValue(forKey: "TMUX_PANE")
            let selector: ActivityWatchCommand.Selector
            if let server = entry.server { selector = .server(server) }
            else { selector = .socket(entry.socket!) }
            let command: ActivityWatchCommand
            do {
                switch kind {
                case .local:
                    command = try ActivityWatchCommand(
                        executableURL: URL(fileURLWithPath: entry.executable),
                        selector: selector, environment: childEnvironment
                    )
                case .ssh:
                    command = try ActivityWatchCommand(
                        sshHost: entry.host!, remoteExecutable: entry.executable,
                        selector: selector, environment: childEnvironment
                    )
                }
            } catch {
                throw LocalSettingsError.invalidSource
            }
            sources.append(LocalSource(id: entry.id, label: entry.label, kind: kind, command: command))
        }
        return LocalSourceConfiguration(sources: sources)
    }

    /// Used only by the explicit Open Settings action. Never replace an existing
    /// file (including an edited or invalid one), even if another writer races us.
    public func createIfMissing() throws {
        do {
            // lstat-style attributes also preserve a dangling settings symlink.
            if (try? FileManager.default.attributesOfItem(atPath: url.path)) != nil { return }
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            do {
                try Data("{\n  \"sources\": []\n}\n".utf8).write(to: url, options: .withoutOverwriting)
            } catch let error as NSError where error.domain == NSCocoaErrorDomain
                && error.code == CocoaError.fileWriteFileExists.rawValue {
                return
            }
        } catch {
            throw LocalSettingsError.cannotCreate
        }
    }

    private func validLabel(_ value: String) -> Bool {
        !value.isEmpty && value == value.trimmingCharacters(in: .whitespacesAndNewlines)
            && !value.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }

    private func absolutePath(_ value: String) -> Bool {
        value.hasPrefix("/")
            && !value.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }
}

private struct SourceDocument: Decodable {
    let sources: [SourceEntry]

    init(from decoder: Decoder) throws {
        try requireKeys(decoder, allowed: ["sources"])
        let container = try decoder.container(keyedBy: Key.self)
        sources = try container.decode([SourceEntry].self, forKey: Key("sources"))
    }
}

private struct SourceEntry: Decodable {
    let id: String
    let label: String
    let kind: String
    let executable: String
    let server: String?
    let socket: String?
    let tmuxDirectory: String?
    let host: String?

    init(from decoder: Decoder) throws {
        try requireKeys(decoder, allowed: [
            "id", "label", "kind", "executable", "server", "socket", "tmuxDirectory", "host"
        ])
        let container = try decoder.container(keyedBy: Key.self)
        id = try container.decode(String.self, forKey: Key("id"))
        label = try container.decode(String.self, forKey: Key("label"))
        kind = try container.decode(String.self, forKey: Key("kind"))
        executable = try container.decode(String.self, forKey: Key("executable"))
        // Present-but-null selectors are mistakes, not an omitted selector.
        if container.contains(Key("server")) {
            server = try container.decode(String.self, forKey: Key("server"))
        } else {
            server = nil
        }
        if container.contains(Key("socket")) {
            socket = try container.decode(String.self, forKey: Key("socket"))
        } else {
            socket = nil
        }
        if container.contains(Key("tmuxDirectory")) {
            tmuxDirectory = try container.decode(String.self, forKey: Key("tmuxDirectory"))
        } else {
            tmuxDirectory = nil
        }
        if container.contains(Key("host")) {
            host = try container.decode(String.self, forKey: Key("host"))
        } else {
            host = nil
        }
    }
}

private struct Key: CodingKey {
    let stringValue: String
    let intValue: Int? = nil
    init(_ value: String) { stringValue = value }
    init?(stringValue: String) { self.init(stringValue) }
    init?(intValue: Int) { return nil }
}

private func requireKeys(_ decoder: Decoder, allowed: Set<String>) throws {
    let container = try decoder.container(keyedBy: Key.self)
    guard container.allKeys.allSatisfy({ allowed.contains($0.stringValue) }) else {
        throw LocalSettingsError.invalidFormat
    }
}
