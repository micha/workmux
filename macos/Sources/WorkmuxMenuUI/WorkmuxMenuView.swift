import AppKit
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

@MainActor
public struct WorkmuxMenuLabel: View {
    public let presentation: MenuPresentation

    public init(presentation: MenuPresentation) {
        self.presentation = presentation
    }

    public var body: some View {
        HStack(spacing: 4) {
            Image(nsImage: Self.botImage)
            if !presentation.menuBarText.isEmpty {
                Text(verbatim: presentation.menuBarText)
                    .monospacedDigit()
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: presentation.accessibilityLabel))
        .accessibilityIdentifier("workmux.menu-bar-label")
        .help(Text(verbatim: presentation.accessibilityLabel))
    }

    // MenuBarExtra can omit a custom Shape, leaving an empty label when idle.
    // Give it an Image and let the menu bar tint the template for each appearance.
    // Lucide Bot uses a 24-unit, top-left-origin view box (Resources/Lucide-ISC.txt).
    static let botImage: NSImage = {
        let image = NSImage(size: NSSize(width: 19, height: 19), flipped: true) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.saveGState()
            defer { context.restoreGState() }
            context.translateBy(x: rect.minX, y: rect.minY)
            context.scaleBy(x: rect.width / 24, y: rect.height / 24)
            context.setStrokeColor(CGColor(gray: 0, alpha: 1))
            context.setLineWidth(2)
            context.setLineCap(.round)
            context.setLineJoin(.round)

            context.move(to: CGPoint(x: 12, y: 8))
            context.addLine(to: CGPoint(x: 12, y: 4))
            context.addLine(to: CGPoint(x: 8, y: 4))
            context.addPath(CGPath(roundedRect: CGRect(x: 4, y: 8, width: 16, height: 12),
                                   cornerWidth: 2, cornerHeight: 2, transform: nil))
            for x: CGFloat in [2, 20] {
                context.move(to: CGPoint(x: x, y: 14))
                context.addLine(to: CGPoint(x: x + 2, y: 14))
            }
            for x: CGFloat in [9, 15] {
                context.move(to: CGPoint(x: x, y: 13))
                context.addLine(to: CGPoint(x: x, y: 15))
            }
            context.strokePath()
            return true
        }
        image.isTemplate = true
        return image
    }()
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
                if !model.presentation.sources.isEmpty {
                    Text(verbatim: model.presentation.countsDescription)
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(verbatim: model.presentation.summary)
                        .font(.caption)
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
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
                VStack(alignment: .leading, spacing: 10) {
                    Text("No sources configured")
                        .font(.headline)
                    Text("Add a local tmux server or connect to a host in your SSH configuration.")
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button("Add Local…", action: actions.addLocal)
                        Button("Add SSH…", action: actions.addSSH)
                    }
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

            // These controls stay reachable regardless of source count, long
            // labels, connection errors or the current scroll position.
            HStack {
                Button("Settings…", action: actions.settings)
                    .keyboardShortcut(",")
                Spacer(minLength: 8)
                Button("Quit Workmux", action: actions.quit)
                    .keyboardShortcut("q")
            }
            .padding()
        }
        .frame(width: 420)
        .accessibilityIdentifier("workmux.activity-menu")
    }

    private func sourceSection(_ source: MenuSource) -> some View {
        LazyVStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: source.label)
                    .font(.headline)
                    .lineLimit(2)
                    .help(Text(verbatim: source.label))
                Text(verbatim: source.statusDescription)
                    .font(.caption)
                    .foregroundColor(source.isLive ? .secondary : .primary)
                if let failure = source.failureDescription {
                    Text(verbatim: failure)
                        .font(.caption)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack {
                    if let action = source.recoveryAction, action != .retry,
                       let title = source.recoveryActionTitle {
                        Button(title) { performRecovery(action, sourceID: source.id) }
                    }
                    if source.canRetry {
                        Button("Retry Now") { actions.retry(source.id) }
                    }
                }
                .font(.caption)
            }

            if source.isLive && source.sessions.isEmpty {
                Text("No activity")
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
                    ForEach(session.entries) { entry in
                        switch entry {
                        case .agent(let row), .diagnostic(let row):
                            agentRow(row)
                        case .alert(let alert):
                            alertRow(alert)
                        }
                    }
                }
                .padding(.leading, 8)
            }
        }
    }

    private func performRecovery(_ recovery: SourceFailure.Recovery, sourceID: String) {
        switch recovery {
        case .retry: actions.retry(sourceID)
        case .edit, .update: actions.edit(sourceID)
        }
    }

    private func agentRow(_ row: MenuRowPresentation) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(verbatim: row.stateSymbol)
                .foregroundColor(activityColor(row.activityTone))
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
                Text(verbatim: "\(row.stateDescription) · \(row.locationLabel)")
                    .font(.caption)
                    .lineLimit(2)
                    .foregroundColor(.secondary)
                if let publisher = row.publisherDescription {
                    Text(verbatim: publisher)
                        .font(.caption)
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .opacity(row.isDimmed ? 0.55 : 1)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: row.accessibilityLabel))
        .help(Text(verbatim: row.helpText))
    }

    private func alertRow(_ alert: MenuAlertPresentation) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(verbatim: alert.stateSymbol)
                .foregroundColor(activityColor(alert.activityTone))
                .frame(width: 14)
            Color.clear.frame(width: 10, height: 1)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: alert.title)
                    .lineLimit(2)
                Text(verbatim: "Native window alert · \(alert.locationLabel)")
                    .font(.caption)
                    .foregroundColor(.secondary)
            }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: alert.accessibilityLabel))
        .help(Text(verbatim: alert.helpText))
    }

    private func activityColor(_ tone: MenuActivityTone?) -> Color {
        switch tone {
        case .amber: return .orange
        case .red: return .red
        case .green: return .green
        case nil: return .primary
        }
    }

    private func contextColor(_ tone: MenuContextTone?) -> Color {
        switch tone {
        case .amber: return .orange
        case .red: return .red
        case nil: return .primary
        }
    }
}
