import Foundation
import XCTest
@testable import WorkmuxMenuRuntime

final class WakeNotificationObserverTests: XCTestCase {
    private let wakeName = Notification.Name("WorkmuxMenuTests.didWake")

    @MainActor
    func testOnlyConfiguredCenterAndNameDeliverWake() async {
        let center = NotificationCenter()
        var wakes = 0
        let observer = WakeNotificationObserver(center: center, name: wakeName) { wakes += 1 }
        defer { observer.invalidate() }

        center.post(name: Notification.Name("WorkmuxMenuTests.other"), object: nil)
        NotificationCenter().post(name: wakeName, object: nil)
        center.post(name: wakeName, object: nil)
        _ = await eventually { wakes == 1 }
        XCTAssertEqual(wakes, 1)

        center.post(name: wakeName, object: nil)
        _ = await eventually { wakes == 2 }
        XCTAssertEqual(wakes, 2)
    }

    @MainActor
    func testBackgroundNotificationDeliversToMainActor() async {
        let center = NotificationCenter()
        let name = wakeName
        var wakes = 0
        let observer = WakeNotificationObserver(center: center, name: name) { wakes += 1 }
        defer { observer.invalidate() }

        await Task.detached {
            center.post(name: name, object: nil)
        }.value
        _ = await eventually { wakes == 1 }
        XCTAssertEqual(wakes, 1)
    }

    @MainActor
    func testInvalidationRejectsQueuedWakeAndFutureNotifications() async {
        let center = NotificationCenter()
        var wakes = 0
        let observer = WakeNotificationObserver(center: center, name: wakeName) { wakes += 1 }

        // The callback is queued on this actor and cannot run before invalidate.
        center.post(name: wakeName, object: nil)
        observer.invalidate()
        observer.invalidate()
        center.post(name: wakeName, object: nil)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(wakes, 0)
    }

    @MainActor
    func testReleaseRemovesObservationWithoutRetainingOwnerOrQueuedWake() async {
        let center = NotificationCenter()
        var wakes = 0
        var observer: WakeNotificationObserver? = WakeNotificationObserver(
            center: center, name: wakeName
        ) { wakes += 1 }
        weak var released = observer

        center.post(name: wakeName, object: nil)
        observer = nil
        XCTAssertNil(released)
        center.post(name: wakeName, object: nil)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(wakes, 0)
    }
}
