// swift-tools-version:5.9
// SPDX-License-Identifier: MIT
// LinkKit: the Circle (device) side of the Tenth Legion Link protocol (tenthlegion/link/PROTOCOL.md), shared by the iPhone app,
// its notification extension and TenthLegion.app. The same Sources/LinkKit files are compiled straight into those targets.
import PackageDescription

let package = Package(
    name: "LinkKit",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [
        .library(name: "LinkKit", targets: ["LinkKit"]),
        .executable(name: "linkprobe", targets: ["linkprobe"]),
    ],
    targets: [
        .target(name: "LinkKit"),
        .executableTarget(name: "linkprobe", dependencies: ["LinkKit"]),
        .testTarget(name: "LinkKitTests", dependencies: ["LinkKit"]),
    ]
)
