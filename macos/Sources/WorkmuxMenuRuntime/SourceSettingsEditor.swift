import Foundation
import WorkmuxActivity

public enum SourceSettingsField: String, Hashable, Sendable {
    case label, host, executable, server, socket, tmuxDirectory
}

public enum SourceSelectorKind: String, CaseIterable, Sendable {
    case server, socket
}

/// Unsaved text remains separate from validated, persisted connection settings.
public struct SourceDraft: Equatable, Sendable, Identifiable {
    public let id: String
    public var kind: SourceKind
    public var label: String
    public var host: String
    public var executable: String
    public var selector: SourceSelectorKind
    public var server: String
    public var socket: String
    public var tmuxDirectory: String

    public init(kind: SourceKind, label: String = "") {
        id = UUID().uuidString.lowercased()
        self.kind = kind
        self.label = label
        host = ""
        executable = ""
        selector = .server
        server = "default"
        socket = ""
        tmuxDirectory = ""
    }

    public init(settings: SourceSettings) {
        id = settings.id
        kind = settings.kind
        label = settings.label
        host = settings.host ?? ""
        executable = settings.executable ?? ""
        selector = settings.socket == nil ? .server : .socket
        server = settings.server ?? "default"
        socket = settings.socket ?? ""
        tmuxDirectory = settings.tmuxDirectory ?? ""
    }

    public var suggestedLabel: String { kind == .ssh ? host : "Mac" }

    fileprivate var settings: SourceSettings {
        SourceSettings(id: id, label: label.isEmpty ? suggestedLabel : label, kind: kind,
                       executable: executable.isEmpty ? nil : executable,
                       server: selector == .server ? server : nil,
                       socket: selector == .socket ? socket : nil,
                       tmuxDirectory: tmuxDirectory.isEmpty ? nil : tmuxDirectory,
                       host: kind == .ssh ? host : nil)
    }
}

/// One editor operation at a time, independent of menu presentation. Closing or
/// switching drafts rejects late completions from replacing another draft.
/// The app owns the window and adapts onChange to its observation mechanism.
@MainActor
public final class SourceSettingsEditor {
    public private(set) var draft: SourceDraft?
    public private(set) var fieldErrors: [SourceSettingsField: String] = [:]
    public private(set) var notice: String?
    public private(set) var isBusy = false
    public var sources: [SourceSettings] { readSettings() }
    public var canUndoRemoval: Bool { removed != nil }

    private let readSettings: @MainActor () -> [SourceSettings]
    private let saveSettings: @MainActor ([SourceSettings]) async -> Bool
    private let localLabel: String
    private let onChange: @MainActor () -> Void
    private var generation = UUID()
    private var editingExisting = false
    private var operation: Task<Bool, Never>?
    private var shuttingDown = false
    private var removed: (settings: SourceSettings, index: Int)?

    public convenience init(controller: LocalMenuController,
                            localLabel: String = ProcessInfo.processInfo.hostName,
                            onChange: @escaping @MainActor () -> Void = {}) {
        self.init(settings: { controller.sourceSettings },
                  save: { await controller.save(settings: $0) },
                  localLabel: localLabel, onChange: onChange)
    }

    init(settings: @escaping @MainActor () -> [SourceSettings],
         save: @escaping @MainActor ([SourceSettings]) async -> Bool,
         localLabel: String = "Mac", onChange: @escaping @MainActor () -> Void = {}) {
        readSettings = settings
        saveSettings = save
        self.localLabel = localLabel
        self.onChange = onChange
    }

    public func add(kind: SourceKind) {
        guard !shuttingDown else { return }
        invalidateDraft()
        let base = localLabel.isEmpty ? "Mac" : localLabel
        var label = base
        var suffix = 2
        while sources.contains(where: { $0.label == label }) {
            label = "\(base) \(suffix)"
            suffix += 1
        }
        draft = SourceDraft(kind: kind, label: kind == .local ? label : "")
        editingExisting = false
        onChange()
    }

    public func edit(sourceID: String) {
        guard !shuttingDown, let source = sources.first(where: { $0.id == sourceID }) else { return }
        invalidateDraft()
        draft = SourceDraft(settings: source)
        editingExisting = true
        onChange()
    }

    public func update(_ value: SourceDraft) {
        guard !shuttingDown, !isBusy, value.id == draft?.id else { return }
        draft = value
        fieldErrors = [:]
        notice = nil
        onChange()
    }

    /// No file creation, default source, host enumeration or tool discovery is
    /// performed merely by opening Settings.
    public func showSettings() {
        guard !shuttingDown else { return }
        onChange()
    }

    public func close() {
        invalidateDraft()
        draft = nil
        onChange()
    }

    @discardableResult
    public func saveDraft(expectedSourceID: String? = nil) async -> Bool {
        guard let value = draft, !shuttingDown,
              expectedSourceID.map({ $0 == value.id }) ?? true else { return false }
        let expectedGeneration = generation
        let existing = editingExisting
        return await run { [self] in
            await performSave(value, existing: existing, generation: expectedGeneration)
        }
    }

    @discardableResult
    public func remove(sourceID: String) async -> Bool {
        guard !shuttingDown else { return false }
        return await run { [self] in
            var candidate = sources
            guard let index = candidate.firstIndex(where: { $0.id == sourceID }) else { return false }
            let source = candidate.remove(at: index)
            guard !Task.isCancelled, await saveSettings(candidate) else {
                if !Task.isCancelled { notice = "The source could not be removed. Existing monitoring was kept." }
                return false
            }
            removed = (source, index)
            if draft?.id == sourceID {
                draft = nil
                editingExisting = false
                fieldErrors = [:]
            }
            notice = "Source removed. Undo is available."
            return true
        }
    }

    /// Move the current stable source, not a rendered index. Reordering never
    /// replaces the unsaved form or consumes the most recent removal's Undo.
    @discardableResult
    public func move(sourceID: String, offset: Int) async -> Bool {
        guard !shuttingDown, offset == -1 || offset == 1 else { return false }
        return await run { [self] in
            var candidate = sources
            guard let index = candidate.firstIndex(where: { $0.id == sourceID }) else { return false }
            let destination = index + offset
            guard candidate.indices.contains(destination) else { return false }
            candidate.swapAt(index, destination)
            guard !Task.isCancelled, await saveSettings(candidate) else {
                if !Task.isCancelled { notice = "The source order could not be saved. Existing monitoring was kept." }
                return false
            }
            return true
        }
    }

    @discardableResult
    public func undoRemoval() async -> Bool {
        guard !shuttingDown, let removed else { return false }
        return await run { [self] in
            var candidate = sources
            guard !candidate.contains(where: { $0.id == removed.settings.id }) else {
                notice = "That source already exists. Existing settings were kept."
                return false
            }
            candidate.insert(removed.settings, at: min(removed.index, candidate.count))
            guard !Task.isCancelled, await saveSettings(candidate) else {
                if !Task.isCancelled { notice = "The source could not be restored. Existing monitoring was kept." }
                return false
            }
            self.removed = nil
            notice = nil
            return true
        }
    }

    public func shutdown() async {
        shuttingDown = true
        invalidateDraft()
        let pending = operation
        _ = await pending?.value
    }

    private func invalidateDraft() {
        generation = UUID()
        operation?.cancel()
        fieldErrors = [:]
        notice = nil
    }

    private func run(_ action: @escaping @MainActor () async -> Bool) async -> Bool {
        guard !isBusy, !shuttingDown else { return false }
        isBusy = true
        notice = nil
        onChange()
        let task = Task { @MainActor in await action() }
        operation = task
        let result = await task.value
        operation = nil
        isBusy = false
        if !shuttingDown { onChange() }
        return result
    }

    private func performSave(_ value: SourceDraft, existing: Bool, generation expected: UUID) async -> Bool {
        guard !Task.isCancelled, generation == expected else { return false }
        var errors = validationErrors(value)
        let current = sources
        if current.contains(where: { $0.id != value.id && $0.label == value.settings.label }) {
            errors[.label] = "Choose a unique source label."
        }
        guard errors.isEmpty else {
            fieldErrors = errors
            return false
        }
        if existing && !current.contains(where: { $0.id == value.id }) {
            notice = "This source no longer exists. Add a source to create a new connection."
            return false
        }
        guard !Task.isCancelled, generation == expected else { return false }
        var candidate = sources
        if let index = candidate.firstIndex(where: { $0.id == value.id }) { candidate[index] = value.settings }
        else { candidate.append(value.settings) }
        guard await saveSettings(candidate) else {
            if generation == expected {
                notice = "Settings could not be saved. Existing monitoring was kept."
            }
            return false
        }
        if generation == expected {
            draft = SourceDraft(settings: value.settings)
            editingExisting = true
            fieldErrors = [:]
            notice = nil
        }
        return true
    }

    private func validationErrors(_ value: SourceDraft) -> [SourceSettingsField: String] {
        func literal(_ text: String) -> Bool {
            !text.isEmpty && text == text.trimmingCharacters(in: .whitespacesAndNewlines)
                && !text.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
        }
        func path(_ text: String) -> Bool {
            text.hasPrefix("/") && !text.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
        }
        var errors: [SourceSettingsField: String] = [:]
        if !literal(value.settings.label) { errors[.label] = "Enter a nonempty label without leading, trailing or control characters." }
        if value.kind == .ssh {
            do {
                _ = try ToolResolutionCommand(sshHost: value.host, tools: [.workmux], environment: [:])
            } catch { errors[.host] = "Enter an existing SSH host alias, without options or user@host." }
        }
        if !value.executable.isEmpty && !path(value.executable) { errors[.executable] = "Use an absolute executable path." }
        if value.selector == .server && !literal(value.server) { errors[.server] = "Enter a nonempty tmux server name." }
        if value.selector == .socket && !path(value.socket) { errors[.socket] = "Use an absolute socket path." }
        if !value.tmuxDirectory.isEmpty && (!path(value.tmuxDirectory) || value.tmuxDirectory.contains(":")) {
            errors[.tmuxDirectory] = "Use one absolute directory without a colon."
        }
        return errors
    }
}
