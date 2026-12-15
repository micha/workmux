// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "WorkmuxMenu",
    platforms: [.macOS(.v13)],
    products: [
        .library(name: "WorkmuxActivity", targets: ["WorkmuxActivity"])
    ],
    targets: [
        .target(name: "WorkmuxActivity"),
        .testTarget(name: "WorkmuxActivityTests", dependencies: ["WorkmuxActivity"])
    ]
)
