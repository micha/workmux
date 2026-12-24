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
    case cannotSave

    public var userMessage: String {
        switch self {
        case .unreadable: return "Settings could not be read. The active configuration was kept."
        case .tooLarge: return "Settings exceed the 1 MiB limit. The active configuration was kept."
        case .invalidFormat: return "Settings must be a JSON object with a sources array and supported fields only. The active configuration was kept."
        case .invalidSource: return "Each source needs an ID, label, supported kind, and exactly one server or absolute socket selector. Optional tool paths must be absolute. SSH needs a trusted host alias. The active configuration was kept."
        case .duplicateID: return "Source IDs must be unique. The active configuration was kept."
        case .duplicateLabel: return "Source labels must be unique. The active configuration was kept."
        case .tooManySources: return "Settings allow at most 64 sources. The active configuration was kept."
        case .cannotSave: return "Settings could not be saved. The active configuration was kept."
        }
    }
}

public enum SourceKind: String, Codable, Equatable, Sendable {
    case local
    case ssh
}

public struct LocalSource: Equatable, Sendable {
    public let settings: SourceSettings
    /// Nil preserves automatic tool intent; each connection attempt resolves it
    /// afresh. An explicit executable bypasses discovery, including scripts.
    public let command: ActivityWatchCommand?
    public let environment: [String: String]

    public var id: String { settings.id }
    public var label: String { settings.label }
    public var kind: SourceKind { settings.kind }

    public init(settings: SourceSettings, command: ActivityWatchCommand?, environment: [String: String]? = nil) {
        self.settings = settings
        self.command = command
        self.environment = environment ?? command?.environment ?? [:]
    }

    func hasSameConnection(as other: LocalSource) -> Bool {
        settings.kind == other.settings.kind && settings.executable == other.settings.executable
            && settings.server == other.settings.server && settings.socket == other.settings.socket
            && settings.tmuxDirectory == other.settings.tmuxDirectory && settings.host == other.settings.host
            && environment == other.environment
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
        } catch LocalSettingsError.invalidSource {
            throw LocalSettingsError.invalidSource
        } catch {
            throw LocalSettingsError.invalidFormat
        }
        return try configuration(settings: document.sources)
    }

    /// Builds one complete candidate without reading, writing or probing tools.
    /// Unreachable hosts and missing executables are runtime concerns, not
    /// reasons to discard otherwise valid editable settings.
    public func configuration(settings: [SourceSettings]) throws -> LocalSourceConfiguration {
        guard settings.count <= Self.maximumSources else {
            throw LocalSettingsError.tooManySources
        }
        var ids = Set<String>()
        var labels = Set<String>()
        var sources: [LocalSource] = []
        for entry in settings {
            let kind = entry.kind
            guard validLabel(entry.id), validLabel(entry.label),
                  entry.executable.map(absolutePath) ?? true,
                  (entry.server != nil) != (entry.socket != nil) else {
                throw LocalSettingsError.invalidSource
            }
            if let server = entry.server, !validLabel(server) {
                throw LocalSettingsError.invalidSource
            }
            if let socket = entry.socket, !absolutePath(socket) {
                throw LocalSettingsError.invalidSource
            }
            if let directory = entry.tmuxDirectory,
               !absolutePath(directory) || directory.contains(":") {
                throw LocalSettingsError.invalidSource
            }
            switch kind {
            case .local:
                guard entry.host == nil else { throw LocalSettingsError.invalidSource }
            case .ssh:
                guard entry.host != nil else { throw LocalSettingsError.invalidSource }
            }
            guard ids.insert(entry.id).inserted else { throw LocalSettingsError.duplicateID }
            guard labels.insert(entry.label).inserted else { throw LocalSettingsError.duplicateLabel }
            var childEnvironment = environment
            childEnvironment["PATH"] = kind == .local
                ? entry.tmuxDirectory.map { $0 + ":" + Self.guiPath } ?? Self.guiPath : Self.guiPath
            // Do not let a Finder/terminal launch select an implicit tmux server.
            childEnvironment.removeValue(forKey: "TMUX")
            childEnvironment.removeValue(forKey: "TMUX_PANE")
            let selector: ActivityWatchCommand.Selector
            if let server = entry.server { selector = .server(server) }
            else { selector = .socket(entry.socket!) }
            let command: ActivityWatchCommand?
            do {
                // Validate the chosen alias even when automatic tools are not
                // available yet. Constructing this fixed probe never runs it.
                if kind == .ssh {
                    _ = try ToolResolutionCommand(sshHost: entry.host!, tools: [.workmux], environment: childEnvironment)
                }
                if let executable = entry.executable {
                    switch kind {
                    case .local:
                        command = try ActivityWatchCommand(
                            executableURL: URL(fileURLWithPath: executable),
                            selector: selector, environment: childEnvironment
                        )
                    case .ssh:
                        command = try ActivityWatchCommand(
                            sshHost: entry.host!, remoteExecutable: executable,
                            selector: selector, environment: childEnvironment,
                            tmuxDirectory: entry.tmuxDirectory
                        )
                    }
                } else {
                    command = nil
                }
            } catch {
                throw LocalSettingsError.invalidSource
            }
            sources.append(LocalSource(settings: entry, command: command, environment: childEnvironment))
        }
        _ = try encoded(settings: settings)
        return LocalSourceConfiguration(sources: sources)
    }

    /// Validates before touching disk and replaces the file atomically. Return
    /// the same candidate only after writing succeeds, so the caller can apply
    /// its connection diff without a second read or partial commit.
    public func save(settings: [SourceSettings]) throws -> LocalSourceConfiguration {
        let candidate = try configuration(settings: settings)
        let data = try encoded(settings: settings)
        do {
            do {
                let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
                guard attributes[.type] as? FileAttributeType == .typeRegular else {
                    throw LocalSettingsError.cannotSave
                }
            } catch let error as NSError where error.domain == NSCocoaErrorDomain
                && (error.code == CocoaError.fileReadNoSuchFile.rawValue
                    || error.code == CocoaError.fileNoSuchFile.rawValue) {
                // Missing is the normal first-save case. Never replace a
                // directory or symlink with a newly generated settings file.
            }
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            try data.write(to: url, options: .atomic)
        } catch {
            throw LocalSettingsError.cannotSave
        }
        return candidate
    }

    private func encoded(settings: [SourceSettings]) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let data: Data
        do { data = try encoder.encode(SourceDocument(sources: settings)) }
        catch { throw LocalSettingsError.invalidFormat }
        guard data.count <= Self.maximumBytes else { throw LocalSettingsError.tooLarge }
        return data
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

private struct SourceDocument: Codable {
    let sources: [SourceSettings]

    init(sources: [SourceSettings]) { self.sources = sources }

    init(from decoder: Decoder) throws {
        try requireKeys(decoder, allowed: ["sources"])
        let container = try decoder.container(keyedBy: Key.self)
        sources = try container.decode([SourceSettings].self, forKey: Key("sources"))
    }
}

/// Editable settings preserve intent separately from the fixed child command.
/// The JSON shape is the current source schema, not an executable template.
public struct SourceSettings: Codable, Equatable, Sendable, Identifiable {
    public var id: String
    public var label: String
    public var kind: SourceKind
    public var executable: String?
    public var server: String?
    public var socket: String?
    public var tmuxDirectory: String?
    public var host: String?

    public init(id: String, label: String, kind: SourceKind, executable: String? = nil,
                server: String? = nil, socket: String? = nil,
                tmuxDirectory: String? = nil, host: String? = nil) {
        self.id = id
        self.label = label
        self.kind = kind
        self.executable = executable
        self.server = server
        self.socket = socket
        self.tmuxDirectory = tmuxDirectory
        self.host = host
    }

    public init(from decoder: Decoder) throws {
        try requireKeys(decoder, allowed: [
            "id", "label", "kind", "executable", "server", "socket", "tmuxDirectory", "host"
        ])
        let container = try decoder.container(keyedBy: Key.self)
        id = try container.decode(String.self, forKey: Key("id"))
        label = try container.decode(String.self, forKey: Key("label"))
        guard let decodedKind = SourceKind(rawValue: try container.decode(String.self, forKey: Key("kind"))) else {
            throw LocalSettingsError.invalidSource
        }
        kind = decodedKind
        executable = container.contains(Key("executable"))
            ? try container.decode(String.self, forKey: Key("executable")) : nil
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
