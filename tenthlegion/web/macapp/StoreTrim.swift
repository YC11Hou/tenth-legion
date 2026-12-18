// SPDX-License-Identifier: MIT
import Cocoa
import WebKit

// WebKit keeps one read of localStorage open for as long as a page of the site lives, so SQLite can never empty that store's
// write-ahead log: in TenthLegion.app, open for days, it reached 1 GB (12/17). A reload keeps the read; only a web view that is
// gone ends it. So once the log is big and nobody sees the window, the view is dropped and a new one takes its place.
// Kept in its own file so tests/4-ui/storetrim.swift drives this exact class.
@MainActor
final class StoreTrim {
    static let idle = "typeof pageIdle === 'function' && pageIdle() && !S.openTraces.size"
    let root: URL, limit: Int, hardLimit: Int
    private var busy = false

    init(root: URL, limit: Int = 64 << 20, hardLimit: Int = 512 << 20) { (self.root, self.limit, self.hardLimit) = (root, limit, hardLimit) }

    static var appRoot: URL { FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/WebKit/\(Bundle.main.bundleIdentifier ?? "-")/WebsiteData") }

    // Bytes in the largest localStorage log under root.
    func logSize() -> Int {
        guard let all = FileManager.default.enumerator(at: root, includingPropertiesForKeys: [.fileSizeKey]) else { return 0 }
        return all.compactMap { $0 as? URL }.filter { $0.lastPathComponent == "localstorage.sqlite3-wal" }
            .map { (try? $0.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0 }.max() ?? 0
    }

    // Past LIMIT while the window cannot be seen; past HARDLIMIT also when it can, as long as another app is in front.
    func due(_ size: Int, seen: Bool, active: Bool) -> Bool { !active && size > (seen ? hardLimit : limit) }

    // DROP puts an empty web view in the old one's place, OPEN loads the page in it; between them the log is watched until
    // WebKit has emptied it (10 s at most). The old view is never passed in: one reference held here would keep it alive.
    func run(seen: Bool, active: Bool, idle: () async -> Bool, drop: () -> Void, open: () -> Void) async {
        let size = logSize()
        guard !busy, due(size, seen: seen, active: active), await idle() else { return }
        busy = true
        defer { busy = false }
        drop()
        for _ in 0..<50 where logSize() >= size { try? await Task.sleep(nanoseconds: 200_000_000) }
        NSLog("Tenth Legion: localStorage log %d -> %d bytes", size, logSize())
        open()
    }
}
