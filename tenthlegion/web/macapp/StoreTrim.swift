// SPDX-License-Identifier: MIT
import Cocoa
import WebKit

// WebKit keeps one read of localStorage open for as long as a page of the site lives, so SQLite can never empty that store's
// write-ahead log: in TenthLegion.app, open for days, it reached 1 GB (12/17). A reload keeps the read; only a web view that is
// gone ends it. So once the log is big and nobody sees the window, the view is dropped and a new one takes its place.
// A page open for hours holds memory a reload does not give back either (12/24: 754 MB, reloaded an hour before): past
// PAGELIMIT it is dropped the same way, only while nobody sees the window.
// Kept in its own file so tests/4-ui/storetrim.swift drives this exact class.
@MainActor
final class StoreTrim {
    static let idle = "typeof pageIdle === 'function' && pageIdle() && !S.openTraces.size"
    let root: URL, limit: Int, hardLimit: Int
    static let pageLimit = 500 << 20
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

    // What the page's own process holds, compressed memory included; 0 when it cannot be read.
    static func pageBytes(_ web: WKWebView) -> Int {
        let key = "_webProcessIdentifier"
        guard web.responds(to: NSSelectorFromString(key)), let pid = web.value(forKey: key) as? Int32, pid > 0 else { return 0 }
        var info = rusage_info_v4()
        let rc = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: rusage_info_t?.self, capacity: 1) { proc_pid_rusage(pid, RUSAGE_INFO_V4, $0) }
        }
        return rc == 0 ? Int(info.ri_phys_footprint) : 0
    }

    // DROP puts an empty web view in the old one's place, OPEN loads the page in it; between them the log is watched until
    // WebKit has emptied it (10 s at most). The old view is never passed in: one reference held here would keep it alive.
    func run(seen: Bool, active: Bool, page: Int = 0, idle: () async -> Bool, drop: () -> Void, open: () -> Void) async {
        let size = logSize()
        let big = page > Self.pageLimit && !seen && !active
        guard !busy, big || due(size, seen: seen, active: active), await idle() else { return }
        busy = true
        defer { busy = false }
        drop()
        for _ in 0..<50 where size > 0 && logSize() >= size { try? await Task.sleep(nanoseconds: 200_000_000) }
        NSLog("AI Legion: localStorage log %d -> %d bytes, page held %d MB", size, logSize(), page >> 20)
        open()
    }
}
