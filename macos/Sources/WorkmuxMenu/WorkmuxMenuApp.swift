import AppKit
import SwiftUI
import WorkmuxMenuPresentation
import WorkmuxMenuRuntime
import WorkmuxMenuUI

@main
@MainActor
struct WorkmuxMenuApp: App {
    @NSApplicationDelegateAdaptor(WorkmuxMenuDelegate.self) private var delegate

    var body: some Scene {
        MenuBarExtra {
            WorkmuxMenuView(model: delegate.model, actions: delegate.actions)
        } label: {
            LiveMenuLabel(model: delegate.model)
        }
        .menuBarExtraStyle(.window)
    }
}

/// Observe the same model outside the popover so closed-menu counts update.
@MainActor
private struct LiveMenuLabel: View {
    @ObservedObject var model: MenuModel

    var body: some View {
        WorkmuxMenuLabel(presentation: model.presentation)
    }
}

@MainActor
private final class WorkmuxMenuDelegate: NSObject, NSApplicationDelegate {
    let model = MenuModel()
    private var terminating = false
    private var wakeObserver: WakeNotificationObserver?
    private lazy var controller = LocalMenuController { [weak model = self.model] presentation in
        model?.presentation = presentation
    }

    var actions: MenuActions {
        MenuActions(
            openSettings: { [weak self] in
                self?.controller.openSettings { NSWorkspace.shared.open($0) }
            },
            reload: { [weak self] in
                guard let self else { return }
                Task { await self.controller.reload() }
            },
            quit: { NSApplication.shared.terminate(nil) }
        )
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        wakeObserver = WakeNotificationObserver(
            center: NSWorkspace.shared.notificationCenter,
            name: NSWorkspace.didWakeNotification
        ) { [weak self] in
            self?.controller.systemDidWake()
        }
        Task { await controller.reload() }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !terminating else { return .terminateLater }
        terminating = true
        wakeObserver?.invalidate()
        wakeObserver = nil
        Task {
            await controller.shutdown()
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
}
