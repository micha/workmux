import Foundation

/// Routes workspace wake notifications to the main-actor controller without
/// importing AppKit into the runtime. The app supplies NSWorkspace's center and
/// notification name. Invalidating also rejects notifications already queued.
@MainActor
public final class WakeNotificationObserver {
    private let onWake: @MainActor () -> Void
    private var observation: WakeObservationToken?

    public init(
        center: NotificationCenter,
        name: Notification.Name,
        onWake: @escaping @MainActor () -> Void
    ) {
        self.onWake = onWake
        let token = center.addObserver(forName: name, object: nil, queue: nil) { [weak self] _ in
            // Workspace notifications need not be posted on the main actor.
            Task { @MainActor [weak self] in
                self?.deliver()
            }
        }
        observation = WakeObservationToken(center: center, token: token)
    }

    /// Call before shutdown begins; repeated invalidation is harmless.
    public func invalidate() {
        observation = nil
    }

    private func deliver() {
        guard observation != nil else { return }
        onWake()
    }
}

/// Cleanup needs no actor-isolated state. Keeping the non-Sendable Foundation
/// token here also avoids accessing it from a main-actor class's deinitializer.
private final class WakeObservationToken {
    private let center: NotificationCenter
    private let token: NSObjectProtocol

    init(center: NotificationCenter, token: NSObjectProtocol) {
        self.center = center
        self.token = token
    }

    deinit {
        center.removeObserver(token)
    }
}
