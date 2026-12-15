import Foundation

/// The only state shared by the control and callback queues. A callback that
/// has already passed this gate is in flight and may finish after cancellation.
final class LocalWatchDeliveryGate: @unchecked Sendable {
    private let lock = NSLock()
    private var active = true

    var isActive: Bool {
        lock.lock()
        defer { lock.unlock() }
        return active
    }

    func deactivate() {
        lock.lock()
        active = false
        lock.unlock()
    }
}
