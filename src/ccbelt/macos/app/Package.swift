// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "CCBelt",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(name: "CCBelt", path: "Sources/CCBelt")
    ]
)
