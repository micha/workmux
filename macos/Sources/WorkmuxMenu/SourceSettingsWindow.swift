import AppKit
import Combine
import SwiftUI
import WorkmuxMenuRuntime

/// Settings are shown only for explicit menu actions, never during startup or
/// recovery. The status item and monitoring continue independently of this window.
@MainActor
final class SourceSettingsWindow: NSObject, NSWindowDelegate {
    private let controller: LocalMenuController
    private lazy var model = SettingsWindowModel(controller: controller)
    private var window: NSWindow?

    init(controller: LocalMenuController) { self.controller = controller }

    func add(kind: SourceKind) {
        model.editor.add(kind: kind)
        show()
    }

    func edit(sourceID: String) {
        model.editor.edit(sourceID: sourceID)
        show()
    }

    func show() {
        if window == nil {
            let created = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 760, height: 580),
                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                backing: .buffered, defer: false
            )
            created.title = "Workmux Settings"
            created.isReleasedWhenClosed = false
            // Let AppKit size the window. SwiftUI's minimum-size probe can
            // wrap the instructions at near-zero width and demand a very tall window.
            let content = NSHostingView(rootView: SourceSettingsRootView(model: model))
            content.sizingOptions = []
            created.contentView = content
            created.minSize = NSSize(width: 680, height: 520)
            created.delegate = self
            created.center()
            window = created
        }
        model.editor.showSettings()
        NSApplication.shared.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) { model.editor.close() }

    func shutdown() async {
        window?.orderOut(nil)
        await model.editor.shutdown()
    }
}

@MainActor
private final class SettingsWindowModel: ObservableObject {
    let objectWillChange = ObservableObjectPublisher()
    private let controller: LocalMenuController
    lazy var editor = SourceSettingsEditor(controller: controller) { [weak self] in
        self?.objectWillChange.send()
    }

    init(controller: LocalMenuController) { self.controller = controller }
}

@MainActor
private struct SourceSettingsRootView: View {
    @ObservedObject var model: SettingsWindowModel

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                Text("Sources").font(.headline)
                Button("Add Local") { model.editor.add(kind: .local) }
                Button("Add SSH") { model.editor.add(kind: .ssh) }
                if model.editor.canUndoRemoval {
                    Button("Undo Removal") { Task { await model.editor.undoRemoval() } }
                        .disabled(model.editor.isBusy)
                }
                Divider()
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(model.editor.sources) { source in
                            Button {
                                model.editor.edit(sourceID: source.id)
                            } label: {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(verbatim: source.label).lineLimit(2)
                                    Text(verbatim: source.kind == .local ? "Local" : source.host ?? "SSH")
                                        .font(.caption).foregroundColor(.secondary)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(8)
                                .background(model.editor.draft?.id == source.id ? Color.accentColor.opacity(0.15) : Color.clear)
                                .cornerRadius(6)
                            }
                            .buttonStyle(.plain)
                            HStack {
                                Button("Move Up") {
                                    Task { await model.editor.move(sourceID: source.id, offset: -1) }
                                }
                                .disabled(model.editor.isBusy || model.editor.sources.first?.id == source.id)
                                .accessibilityLabel(Text(verbatim: "Move \(source.label) up"))
                                Button("Move Down") {
                                    Task { await model.editor.move(sourceID: source.id, offset: 1) }
                                }
                                .disabled(model.editor.isBusy || model.editor.sources.last?.id == source.id)
                                .accessibilityLabel(Text(verbatim: "Move \(source.label) down"))
                            }
                            .font(.caption)
                            .padding(.horizontal, 8)
                        }
                    }
                }
            }
            .padding()
            .frame(width: 200)
            Divider()
            VStack(alignment: .leading, spacing: 12) {
                if model.editor.draft != nil {
                    SourceSettingsForm(model: model)
                } else {
                    Text("Add or edit a source").font(.title2)
                    Text("Choose Add Local for tmux on this Mac or Add SSH for a trusted host alias. Select a saved source to edit it.")
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer()
                }
                if let notice = model.editor.notice {
                    Text(verbatim: notice)
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel(Text(verbatim: notice))
                }
                if model.editor.isBusy {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("Applying settings…").font(.caption)
                    }
                }
            }
            .padding()
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }
}

@MainActor
private struct SourceSettingsForm: View {
    @ObservedObject var model: SettingsWindowModel
    @State private var advanced = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Source Settings").font(.title2)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Picker("Connection", selection: kindBinding) {
                        Text("Local").tag(SourceKind.local.rawValue)
                        Text("SSH").tag(SourceKind.ssh.rawValue)
                    }
                    field("Label", keyPath: \.label, error: .label)
                    if model.editor.draft?.kind == .ssh {
                        field("SSH host alias", keyPath: \.host, error: .host)
                        Text("Use an existing alias from your SSH configuration. Leave Label blank to use the alias. Authentication and known hosts stay with SSH.")
                            .font(.caption).foregroundColor(.secondary)
                    }
                    if model.editor.draft?.selector == .server {
                        field("tmux server", keyPath: \.server, error: .server)
                        Text("default is the ordinary tmux server. Use workmux or another name for a custom server.")
                            .font(.caption).foregroundColor(.secondary)
                    }
                    DisclosureGroup("Advanced", isExpanded: $advanced) {
                        VStack(alignment: .leading, spacing: 12) {
                            field("Workmux executable", keyPath: \.executable, error: .executable)
                            Text("Leave blank to resolve Workmux automatically on the selected machine. A valid source can be saved while it is unreachable.")
                                .font(.caption).foregroundColor(.secondary)
                            Picker("Target", selection: selectorBinding) {
                                Text("Server name").tag(SourceSelectorKind.server.rawValue)
                                Text("Socket path").tag(SourceSelectorKind.socket.rawValue)
                            }
                            if model.editor.draft?.selector == .socket {
                                field("Absolute socket path", keyPath: \.socket, error: .socket)
                            }
                            field("tmux executable directory", keyPath: \.tmuxDirectory, error: .tmuxDirectory)
                            Text("Optional absolute directory on the selected machine. Paths are literal, not shell commands.")
                                .font(.caption).foregroundColor(.secondary)
                        }
                        .padding(.top, 8)
                    }
                }
                .textFieldStyle(.roundedBorder)
            }
            .disabled(model.editor.isBusy)
            Spacer(minLength: 0)
            HStack {
                if let id = model.editor.draft?.id, model.editor.sources.contains(where: { $0.id == id }) {
                    Button("Remove") { Task { await model.editor.remove(sourceID: id) } }
                        .disabled(model.editor.isBusy)
                }
                Spacer()
                Button("Save") {
                    guard let id = model.editor.draft?.id else { return }
                    Task { await model.editor.saveDraft(expectedSourceID: id) }
                }
                    .keyboardShortcut("s", modifiers: .command)
                    .disabled(model.editor.isBusy)
            }
        }
        .onChange(of: model.editor.fieldErrors) { errors in
            if errors[.executable] != nil || errors[.socket] != nil || errors[.tmuxDirectory] != nil {
                advanced = true
            }
        }
    }

    private func field(_ title: String, keyPath: WritableKeyPath<SourceDraft, String>,
                       error: SourceSettingsField) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption)
            TextField("", text: binding(keyPath))
                .accessibilityLabel(Text(title))
            if let message = model.editor.fieldErrors[error] {
                Text(verbatim: message).font(.caption).foregroundColor(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func binding(_ keyPath: WritableKeyPath<SourceDraft, String>) -> Binding<String> {
        Binding(get: { model.editor.draft?[keyPath: keyPath] ?? "" }, set: { value in
            guard var draft = model.editor.draft else { return }
            draft[keyPath: keyPath] = value
            model.editor.update(draft)
        })
    }

    private var kindBinding: Binding<String> {
        Binding(get: { model.editor.draft?.kind.rawValue ?? SourceKind.local.rawValue }, set: { value in
            guard var draft = model.editor.draft, let kind = SourceKind(rawValue: value) else { return }
            draft.kind = kind
            model.editor.update(draft)
        })
    }

    private var selectorBinding: Binding<String> {
        Binding(get: { model.editor.draft?.selector.rawValue ?? SourceSelectorKind.server.rawValue }, set: { value in
            guard var draft = model.editor.draft, let selector = SourceSelectorKind(rawValue: value) else { return }
            draft.selector = selector
            model.editor.update(draft)
        })
    }
}
