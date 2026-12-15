import AppKit
import SwiftUI
import WorkmuxMenuPresentation
import WorkmuxMenuUI

@main
@MainActor
struct WorkmuxMenuApp: App {
    // Normal launch is deliberately setup-only. M6 will supply explicitly
    // configured sources; sample activity exists only in DEBUG previews.
    @StateObject private var model = MenuModel()

    var body: some Scene {
        MenuBarExtra {
            WorkmuxMenuView(
                model: model,
                actions: MenuActions(quit: { NSApplication.shared.terminate(nil) })
            )
        } label: {
            WorkmuxMenuLabel(presentation: model.presentation)
        }
        .menuBarExtraStyle(.window)
    }
}
