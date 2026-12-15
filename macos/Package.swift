// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "WorkmuxMenu",
    platforms: [.macOS(.v13)],
    products: [
        .library(name: "WorkmuxActivity", targets: ["WorkmuxActivity"]),
        .executable(name: "WorkmuxMenu", targets: ["WorkmuxMenu"])
    ],
    targets: [
        .target(name: "WorkmuxActivity"),
        .target(name: "WorkmuxMenuPresentation", dependencies: ["WorkmuxActivity"]),
        .target(
            name: "WorkmuxMenuUI",
            dependencies: ["WorkmuxActivity", "WorkmuxMenuPresentation"]
        ),
        .executableTarget(
            name: "WorkmuxMenu",
            dependencies: ["WorkmuxMenuUI", "WorkmuxMenuPresentation"]
        ),
        .testTarget(name: "WorkmuxActivityTests", dependencies: ["WorkmuxActivity"]),
        .testTarget(
            name: "WorkmuxMenuPresentationTests",
            dependencies: ["WorkmuxActivity", "WorkmuxMenuPresentation"]
        )
    ]
)
