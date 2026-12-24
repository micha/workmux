import AppKit
import XCTest
@testable import WorkmuxMenuUI

final class MenuBarIconTests: XCTestCase {
    // Check the native image without starting an app or opening a menu.
    @MainActor
    func testBotHasVisibleStrokesOnATransparentTemplate() async throws {
        let image = WorkmuxMenuLabel.botImage
        XCTAssertTrue(image.isTemplate)
        let raster = try XCTUnwrap(image.cgImage(forProposedRect: nil, context: nil, hints: nil))
        let bitmap = NSBitmapImageRep(cgImage: raster)
        var ink = 0
        for y in 0..<bitmap.pixelsHigh {
            for x in 0..<bitmap.pixelsWide {
                let color = try XCTUnwrap(bitmap.colorAt(x: x, y: y))
                if color.alphaComponent > 0.5 { ink += 1 }
            }
        }
        let area = bitmap.pixelsWide * bitmap.pixelsHigh
        XCTAssertGreaterThan(ink, area / 10)
        XCTAssertLessThan(ink, area / 2)
    }
}
