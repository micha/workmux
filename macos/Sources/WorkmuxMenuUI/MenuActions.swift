/// UI actions are supplied by the app. Invoking one never mutates activity,
/// settings or transport state inside the view layer.
@MainActor
public struct MenuActions {
    public let addLocal: () -> Void
    public let addSSH: () -> Void
    public let settings: () -> Void
    public let edit: (String) -> Void
    public let retry: (String) -> Void
    public let quit: () -> Void

    public init(
        addLocal: @escaping () -> Void,
        addSSH: @escaping () -> Void,
        settings: @escaping () -> Void,
        edit: @escaping (String) -> Void,
        retry: @escaping (String) -> Void,
        quit: @escaping () -> Void
    ) {
        self.addLocal = addLocal
        self.addSSH = addSSH
        self.settings = settings
        self.edit = edit
        self.retry = retry
        self.quit = quit
    }
}
