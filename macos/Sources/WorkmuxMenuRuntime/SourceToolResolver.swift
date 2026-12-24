import Foundation
import WorkmuxActivity

/// Diagnostics never retain probe bytes, shell output, hosts or paths.
public enum SourceToolResolutionError: Error, Equatable, Sendable {
    case invalidHost
    case launchFailed
    case timedOut
    case outputTooLarge
    case workmuxNotFound
    case tmuxNotFound
    case lookupFailed
    case invalidOutput
    case cancelled
}

struct SourceToolResolution: Equatable, Sendable {
    let executable: String
    let tmuxDirectory: String
    let loginPath: String
}

/// Automatic intent is resolved afresh on each supervisor connection attempt.
/// An explicit executable is already a complete launch (possibly a script),
/// so it bypasses all discovery; an explicit tmux directory is never probed.
struct SourceToolResolver: Sendable {
    let run: @Sendable (ToolResolutionCommand) async throws -> ToolProbeResult
    let isExecutable: @Sendable (String) -> Bool

    init(run: @escaping @Sendable (ToolResolutionCommand) async throws -> ToolProbeResult = {
        try await ToolProbeProcess.run($0)
    }, isExecutable: @escaping @Sendable (String) -> Bool = {
        var directory = ObjCBool(false)
        return FileManager.default.fileExists(atPath: $0, isDirectory: &directory)
            && !directory.boolValue && FileManager.default.isExecutableFile(atPath: $0)
    }) {
        self.run = run
        self.isExecutable = isExecutable
    }

    func command(for source: LocalSource) async throws -> ActivityWatchCommand {
        if let command = source.command { return command }
        let settings = source.settings
        let tools: [ToolResolutionCommand.Tool] = settings.tmuxDirectory == nil ? [.workmux, .tmux] : [.workmux]
        let probe: ToolResolutionCommand
        switch settings.kind {
        case .local:
            let value = source.environment["SHELL"] ?? "/bin/sh"
            let shell = Self.absolutePath(value) && isExecutable(value) ? value : "/bin/sh"
            probe = try ToolResolutionCommand(loginShellURL: URL(fileURLWithPath: shell), tools: tools,
                                              environment: source.environment)
        case .ssh:
            guard let host = settings.host else { throw SourceToolResolutionError.invalidHost }
            do {
                probe = try ToolResolutionCommand(sshHost: host, tools: tools, environment: source.environment)
            } catch {
                throw SourceToolResolutionError.invalidHost
            }
        }
        let result = try await run(probe)
        try Task.checkCancellation()
        let resolved = try Self.decode(result, tools: tools, tmuxOverride: settings.tmuxDirectory)
        if settings.kind == .local {
            guard isExecutable(resolved.executable) else { throw SourceToolResolutionError.invalidOutput }
            // The remote machine alone verifies remote tools. Never inspect its
            // resolved paths on the Mac (SSH-only needs no local installation).
            if tools.contains(.tmux) {
                let paths = String(decoding: result.output, as: UTF8.self).split(separator: "\n")
                guard paths.count == tools.count + 1, isExecutable(String(paths[tools.firstIndex(of: .tmux)!])) else {
                    throw SourceToolResolutionError.invalidOutput
                }
            }
        }
        let selector: ActivityWatchCommand.Selector = settings.socket.map { .socket($0) } ?? .server(settings.server!)
        switch settings.kind {
        case .local:
            var environment = source.environment
            environment["PATH"] = resolved.tmuxDirectory + ":" + resolved.loginPath
            return try ActivityWatchCommand(executableURL: URL(fileURLWithPath: resolved.executable),
                                            selector: selector, environment: environment)
        case .ssh:
            return try ActivityWatchCommand(sshHost: settings.host!, remoteExecutable: resolved.executable,
                                            selector: selector, environment: source.environment,
                                            tmuxDirectory: resolved.tmuxDirectory, remotePath: resolved.loginPath)
        }
    }

    static func decode(_ result: ToolProbeResult, tools: [ToolResolutionCommand.Tool],
                       tmuxOverride: String?) throws -> SourceToolResolution {
        guard result.output.count <= ToolProbeProcess.maximumOutputBytes else {
            throw SourceToolResolutionError.outputTooLarge
        }
        // Missing is known only from an exact fixed marker AND matching status.
        // Exit 255, stderr and arbitrary login output never imply authentication
        // failure or prove that either executable is absent.
        if result.status == 71, tools.contains(.workmux),
           result.output == Data("workmux-tool-missing:workmux\n".utf8) {
            throw SourceToolResolutionError.workmuxNotFound
        }
        if result.status == 72, tools.contains(.tmux),
           result.output == Data("workmux-tool-missing:tmux\n".utf8) {
            throw SourceToolResolutionError.tmuxNotFound
        }
        guard result.status == 0 else { throw SourceToolResolutionError.lookupFailed }
        guard let text = String(data: result.output, encoding: .utf8), text.hasSuffix("\n") else {
            throw SourceToolResolutionError.invalidOutput
        }
        let lines = text.dropLast().components(separatedBy: "\n")
        let pathTag = "workmux-tool-path:"
        guard lines.count == tools.count + 1, lines.prefix(tools.count).allSatisfy(absolutePath),
              let pathRecord = lines.last, pathRecord.hasPrefix(pathTag),
              let workmux = tools.firstIndex(of: .workmux) else {
            throw SourceToolResolutionError.invalidOutput
        }
        let loginPath = String(pathRecord.dropFirst(pathTag.count))
        guard !loginPath.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
            throw SourceToolResolutionError.invalidOutput
        }
        let directory: String
        if let tmuxOverride { directory = tmuxOverride }
        else if let index = tools.firstIndex(of: .tmux) {
            directory = (lines[index] as NSString).deletingLastPathComponent
        } else {
            throw SourceToolResolutionError.invalidOutput
        }
        guard absolutePath(directory), !directory.contains(":") else {
            throw SourceToolResolutionError.invalidOutput
        }
        return SourceToolResolution(executable: lines[workmux], tmuxDirectory: directory, loginPath: loginPath)
    }

    private static func absolutePath(_ value: String) -> Bool {
        value.hasPrefix("/") && !value.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }
}
