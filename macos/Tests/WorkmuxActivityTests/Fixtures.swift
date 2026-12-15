import Foundation

// Read the producer's files directly; do not maintain a second schema or copy.
func fixtureData(_ name: String) throws -> Data {
    let repository = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent() // WorkmuxActivityTests
        .deletingLastPathComponent() // Tests
        .deletingLastPathComponent() // macos
        .deletingLastPathComponent() // repository
    return try Data(contentsOf: repository
        .appendingPathComponent("tests/fixtures/activity")
        .appendingPathComponent(name + ".json"))
}
