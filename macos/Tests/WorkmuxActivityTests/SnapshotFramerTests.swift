import Foundation
import XCTest
@testable import WorkmuxActivity

final class SnapshotFramerTests: XCTestCase {
    func testEveryByteReadHandlesSplitUTF8AndEmitsOnlyAfterLF() throws {
        let wire = try fixtureData("multiple-linked")
        let expected = try SnapshotDecoder.decode(wire)
        var framer = SnapshotFramer()
        var received: [ActivitySnapshot] = []
        for (index, byte) in wire.enumerated() {
            let snapshots = try framer.append(Data([byte]))
            if index < wire.count - 1 {
                XCTAssertTrue(snapshots.isEmpty)
            }
            received.append(contentsOf: snapshots)
        }
        XCTAssertEqual(received, [expected])
        XCTAssertNoThrow(try framer.finish())
    }

    func testMultipleFramesPerReadAndPartialNextFramePreserveOrder() throws {
        let first = try fixtureData("multiple-linked")
        let second = try fixtureData("renamed-nullable")
        let third = try fixtureData("empty")
        var framer = SnapshotFramer()
        XCTAssertEqual(
            try framer.append(first + second + third),
            try [SnapshotDecoder.decode(first), SnapshotDecoder.decode(second), SnapshotDecoder.decode(third)]
        )
        XCTAssertNoThrow(try framer.finish())

        var split = SnapshotFramer()
        let middle = second.count / 2
        XCTAssertEqual(try split.append(first + Data(second.prefix(middle))),
                       try [SnapshotDecoder.decode(first)])
        XCTAssertEqual(try split.append(Data(second.dropFirst(middle)) + third),
                       try [SnapshotDecoder.decode(second), SnapshotDecoder.decode(third)])
        XCTAssertNoThrow(try split.finish())
    }

    func testEOFRejectsAnyUnterminatedPayloadIncludingAnOtherwiseValidObject() throws {
        for bytes in [Data(try fixtureData("empty").dropLast()), Data([0xC3])] {
            var framer = SnapshotFramer()
            XCTAssertTrue(try framer.append(bytes).isEmpty)
            XCTAssertThrowsError(try framer.finish()) { error in
                XCTAssertEqual(error as? SnapshotError, .incompleteFrame)
            }
            XCTAssertThrowsError(try framer.append(Data([10]))) { error in
                XCTAssertEqual(error as? SnapshotError, .incompleteFrame)
            }
            XCTAssertThrowsError(try framer.finish()) { error in
                XCTAssertEqual(error as? SnapshotError, .incompleteFrame)
            }
        }
    }

    func testMalformedBlankAndNonUTF8LinesAreTerminal() throws {
        let badLines: [(Data, SnapshotError)] = [
            (Data([10]), .invalidSnapshot),
            (Data("not JSON\n".utf8), .invalidSnapshot),
            (Data([0xFF, 10]), .invalidUTF8),
            (try fixtureData("invalid/old-version"), .unsupportedVersion(1)),
            (try fixtureData("invalid/future-version"), .unsupportedVersion(3)),
            (try fixtureData("invalid/duplicate-agent"), .duplicateLocation),
            (try fixtureData("invalid/duplicate-alert"), .duplicateLocation)
        ]
        for (wire, expected) in badLines {
            var framer = SnapshotFramer()
            XCTAssertThrowsError(try framer.append(wire)) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
            XCTAssertThrowsError(try framer.append(fixtureData("empty"))) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
            XCTAssertThrowsError(try framer.finish()) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
        }
    }

    func testInvalidLaterLineRejectsTheWholeReadWithoutPartialDelivery() throws {
        let invalid: [(Data, SnapshotError)] = [
            (Data("malformed\n".utf8), .invalidSnapshot),
            (Data([0xFF, 10]), .invalidUTF8),
            (try fixtureData("invalid/future-version"), .unsupportedVersion(3)),
            (try fixtureData("invalid/duplicate-alert"), .duplicateLocation)
        ]
        for (wire, expected) in invalid {
            var framer = SnapshotFramer()
            let read = try fixtureData("working") + fixtureData("empty") + wire
            XCTAssertThrowsError(try framer.append(read)) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
            XCTAssertThrowsError(try framer.append(fixtureData("empty"))) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
            XCTAssertThrowsError(try framer.finish()) { error in
                XCTAssertEqual(error as? SnapshotError, expected)
            }
        }
    }

    func testEmptyReadsAndEmptyStreamAreValidAndFinishClosesTheFramer() throws {
        var framer = SnapshotFramer()
        XCTAssertTrue(try framer.append(Data()).isEmpty)
        XCTAssertNoThrow(try framer.finish())
        XCTAssertNoThrow(try framer.finish())
        XCTAssertThrowsError(try framer.append(Data())) { error in
            XCTAssertEqual(error as? SnapshotError, .streamFinished)
        }
        XCTAssertThrowsError(try framer.finish()) { error in
            XCTAssertEqual(error as? SnapshotError, .streamFinished)
        }
    }

    func testExactByteLimitCanWaitForLFButTheNextPayloadByteFailsImmediately() throws {
        let empty = Data(try fixtureData("empty").dropLast())
        var payload = Data(repeating: 32, count: SnapshotDecoder.maximumFrameBytes - empty.count)
        payload.append(empty)
        XCTAssertEqual(payload.count, SnapshotDecoder.maximumFrameBytes)

        var exact = SnapshotFramer()
        XCTAssertTrue(try exact.append(payload).isEmpty)
        XCTAssertEqual(try exact.append(Data([10])), try [SnapshotDecoder.decode(empty)])
        XCTAssertNoThrow(try exact.finish())

        var oversized = SnapshotFramer()
        XCTAssertTrue(try oversized.append(payload).isEmpty)
        XCTAssertThrowsError(try oversized.append(Data([32]))) { error in
            XCTAssertEqual(error as? SnapshotError, .frameTooLarge)
        }
        XCTAssertThrowsError(try oversized.append(Data([10]))) { error in
            XCTAssertEqual(error as? SnapshotError, .frameTooLarge)
        }
        XCTAssertThrowsError(try oversized.finish()) { error in
            XCTAssertEqual(error as? SnapshotError, .frameTooLarge)
        }
    }
}
