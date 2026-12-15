import SwiftUI
import WorkmuxActivity
import WorkmuxMenuPresentation

/// The app replaces this value on the main actor as sources change. This layer
/// does not read settings, launch children, or retain unavailable activity.
@MainActor
public final class MenuModel: ObservableObject {
    @Published public var presentation: MenuPresentation

    public init(presentation: MenuPresentation = MenuPresentation()) {
        self.presentation = presentation
    }
}

/// Lifecycle actions belong to the app, not to the presentation or row views.
@MainActor
public struct MenuActions {
    public var openSettings: (() -> Void)?
    public var reload: (() -> Void)?
    public var quit: () -> Void

    public init(
        openSettings: (() -> Void)? = nil,
        reload: (() -> Void)? = nil,
        quit: @escaping () -> Void
    ) {
        self.openSettings = openSettings
        self.reload = reload
        self.quit = quit
    }
}

@MainActor
public struct WorkmuxMenuLabel: View {
    public let presentation: MenuPresentation

    public init(presentation: MenuPresentation) {
        self.presentation = presentation
    }

    public var body: some View {
        HStack(spacing: 4) {
            ForEach(presentation.menuBarSystemImages, id: \.self) { systemImage in
                Image(systemName: systemImage)
            }
            if !presentation.menuBarUnknownText.isEmpty {
                Text(verbatim: presentation.menuBarUnknownText)
                    .monospacedDigit()
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: presentation.accessibilityLabel))
        .help(Text(verbatim: presentation.accessibilityLabel))
    }
}

@MainActor
public struct WorkmuxMenuView: View {
    @ObservedObject private var model: MenuModel
    private let actions: MenuActions

    public init(model: MenuModel, actions: MenuActions) {
        self.model = model
        self.actions = actions
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Workmux Activity")
                    .font(.headline)
                Text(verbatim: model.presentation.summary)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(verbatim: model.presentation.menuBarText)
                    .font(.caption.monospacedDigit())
                    .foregroundColor(.secondary)
                    .accessibilityLabel(Text(verbatim: model.presentation.accessibilityLabel))
                if let notice = model.presentation.notice {
                    Text(verbatim: notice)
                        .font(.caption)
                        .foregroundColor(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding()

            Divider()

            if model.presentation.sources.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("No sources configured")
                        .font(.headline)
                    Text("Choose Open Settings…, add an explicit local source, save the file, then Reload. Workmux does not discover or monitor servers automatically.")
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding()
            } else {
                ScrollView(.vertical) {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        ForEach(model.presentation.sources) { source in
                            sourceSection(source)
                        }
                    }
                    .padding()
                }
                .frame(height: 360)
            }

            Divider()

            // Keep lifecycle controls outside the scrolling content so errors
            // and arbitrarily many rows cannot hide Quit.
            HStack {
                if let openSettings = actions.openSettings {
                    Button("Open Settings…", action: openSettings)
                }
                if let reload = actions.reload {
                    Button("Reload", action: reload)
                }
                Spacer(minLength: 8)
                Button("Quit Workmux", action: actions.quit)
                    .keyboardShortcut("q")
            }
            .padding()
        }
        .frame(width: 420)
    }

    private func sourceSection(_ source: MenuSource) -> some View {
        LazyVStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: source.label)
                    .font(.headline)
                    .lineLimit(2)
                    .help(Text(verbatim: source.label))
                Text(verbatim: source.statusDescription)
                    .font(.caption)
                    .foregroundColor(source.isLive ? .secondary : .primary)
                if source.hasNativeAlerts {
                    Text("Native window alerts present")
                        .font(.caption)
                }
            }
            .accessibilityElement(children: .combine)

            if source.isLive && source.sessions.isEmpty {
                Text("No visible agents")
                    .foregroundColor(.secondary)
            }

            ForEach(source.sessions) { session in
                let name = session.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? "Session \(session.id.sessionID)" : session.name
                LazyVStack(alignment: .leading, spacing: 6) {
                    Text(verbatim: name)
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(2)
                        .help(Text(verbatim: name))
                        .accessibilityAddTraits(.isHeader)
                    ForEach(session.rows) { row in
                        agentRow(MenuRowPresentation(row: row))
                    }
                }
                .padding(.leading, 8)
            }
        }
    }

    private func agentRow(_ row: MenuRowPresentation) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(verbatim: row.stateSymbol)
                .frame(width: 14)
                .opacity(row.isDimmed ? 0.55 : 1)
            // Context pressure has its own gutter and is never dimmed with an
            // idle row. It does not replace or recolor the activity symbol.
            Text(verbatim: row.contextSymbol)
                .font(.headline)
                .foregroundColor(contextColor(row.contextTone))
                .frame(width: 10)
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: row.title)
                    .lineLimit(2)
                Text(verbatim: row.locationLabel)
                    .font(.caption)
                    .lineLimit(2)
                    .foregroundColor(.secondary)
            }
            .opacity(row.isDimmed ? 0.55 : 1)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: row.accessibilityLabel))
        .help(Text(verbatim: row.helpText))
    }

    private func contextColor(_ tone: MenuContextTone?) -> Color {
        switch tone {
        case .amber: return .orange
        case .red: return .red
        case nil: return .primary
        }
    }
}
