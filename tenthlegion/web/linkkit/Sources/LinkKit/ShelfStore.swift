// SPDX-License-Identifier: MIT
import CryptoKit
import Foundation

/// The chat's files kept on the phone: a file once
/// here opens without the Mac; one that stopped half way goes on from its last byte. One folder a file: `meta.json`, `part`
/// while it comes, then the file under the name its card shows (the share sheet takes the name from it).
public final class ShelfStore: @unchecked Sendable {
    public struct Meta: Codable, Equatable {
        public var path: String
        public var name = ""                // the finished file's name in its folder, "" while it is not whole
        public var title = ""               // the name its card shows, for a download taken up by a later launch
        public var total = 0
        public var etag = "", modified = ""
        public var convs: [String] = []     // conversations that show it; the last one deleted takes the file along
        public var wanted = false           // he tapped it: finished even after he closed it or the app
        public var used = Date()
    }

    public enum Begin: Equatable { case from(Int), refused }

    public let dir: URL
    public let limit: Int
    private let fm = FileManager.default
    private let lock = NSRecursiveLock()
    private var writing: [String: FileHandle] = [:]
    private var coming: [String: Coming] = [:]

    /// What the answer said of a version still on its way.
    private struct Coming {
        let total: Int, etag: String, modified: String
        func into(_ m: inout Meta) { m.total = total; m.etag = etag; m.modified = modified }
    }

    public init(dir: URL, limit: Int) {
        self.dir = dir
        self.limit = limit
        makeRoot()
    }

    /// Readable only while the phone is unlocked, but a download under way goes on behind the lock; never in a backup.
    private func makeRoot() {
        #if os(iOS)
        let guarded: [FileAttributeKey: Any] = [.protectionKey: FileProtectionType.completeUnlessOpen]
        #else
        let guarded: [FileAttributeKey: Any] = [:]
        #endif
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: guarded)
        try? fm.setAttributes(guarded, ofItemAtPath: dir.path)
        var root = dir, values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? root.setResourceValues(values)
    }

    // MARK: names

    /// One file of the Mac: its path without what only says how to show it (signature, viewer page, display name).
    public static func path(of url: URL) -> String {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return url.path }
        let keep = (parts.percentEncodedQuery ?? "").split(separator: "&").filter { q in
            !["sig", "view", "as", "dl"].contains(String(q.prefix { $0 != "=" }))
        }
        return parts.percentEncodedPath + (keep.isEmpty ? "" : "?" + keep.joined(separator: "&"))
    }

    /// `rich-<first 12 of the content's sha1>.<ext>` (core/rich.py): other content has another name, so it is never asked again.
    public static func contentHash(_ path: String) -> String? {
        let file = path.prefix { $0 != "?" }.split(separator: "/").last.map(String.init) ?? ""
        guard file.hasPrefix("rich-") else { return nil }
        let hash = file.dropFirst(5).prefix { $0 != "." }
        return hash.count == 12 && hash.allSatisfy(\.isHexDigit) ? String(hash).lowercased() : nil
    }

    /// Where the Mac has the picture of a PDF's first page: `1` = sharp, `2` = quick (web/firstpage.py). nil: not a PDF.
    public static func picture(of path: String, _ which: String) -> String? {
        guard (path.prefix { $0 != "?" } as Substring).lowercased().hasSuffix(".pdf"), !isPicture(path) else { return nil }
        return path + (path.contains("?") ? "&" : "?") + "first=" + which
    }

    public static func isPicture(_ path: String) -> Bool { file(ofPicture: path) != nil }

    public static func file(ofPicture path: String) -> String? {
        for tail in ["first=1", "first=2"] where path.hasSuffix("?" + tail) || path.hasSuffix("&" + tail) { return String(path.dropLast(tail.count + 1)) }
        return nil
    }

    /// A name the file system takes (255 bytes at most), always with the stored file's own extension.
    public static func safeName(_ wanted: String, path: String) -> String {
        let file = path.prefix { $0 != "?" }.split(separator: "/").last.map(String.init)?.removingPercentEncoding ?? "file"
        let ext = (file as NSString).pathExtension
        var base = wanted.components(separatedBy: CharacterSet(charactersIn: "/\\:").union(.controlCharacters)).joined(separator: "_")
            .trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: ".")))
        if base.isEmpty { base = (file as NSString).deletingPathExtension }
        if !ext.isEmpty, (base as NSString).pathExtension.lowercased() == ext.lowercased() { base = (base as NSString).deletingPathExtension }
        while base.utf8.count > 200 { base.removeLast() }
        return ext.isEmpty ? base : "\(base).\(ext)"
    }

    private func folder(_ path: String) -> URL {
        let id = SHA256.hash(data: Data(path.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined()
        return dir.appendingPathComponent(id, isDirectory: true)
    }

    private func size(_ url: URL) -> Int { ((try? fm.attributesOfItem(atPath: url.path))?[.size] as? Int) ?? 0 }

    // MARK: what is here

    public func meta(_ path: String) -> Meta? {
        lock.withLock {
            (try? Data(contentsOf: folder(path).appendingPathComponent("meta.json"))).flatMap { try? JSONDecoder().decode(Meta.self, from: $0) }
        }
    }

    private func put(_ m: Meta) {
        guard let data = try? JSONEncoder().encode(m) else { return }
        try? data.write(to: folder(m.path).appendingPathComponent("meta.json"), options: .atomic)
    }

    public func all() -> [Meta] {
        lock.withLock {
            ((try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? []).compactMap {
                (try? Data(contentsOf: $0.appendingPathComponent("meta.json"))).flatMap { try? JSONDecoder().decode(Meta.self, from: $0) }
            }
        }
    }

    /// The whole file, under the name asked for; nil when it is not (all) here.
    public func file(_ path: String, as name: String? = nil) -> URL? {
        lock.withLock {
            guard var m = meta(path), !m.name.isEmpty else { return nil }
            var at = folder(path).appendingPathComponent(m.name)
            guard fm.fileExists(atPath: at.path), m.total == 0 || size(at) == m.total else { return nil }
            if let name {
                let new = Self.safeName(name, path: path), to = folder(path).appendingPathComponent(new)
                if new != m.name, (try? fm.moveItem(at: at, to: to)) != nil { m.name = new; at = to }
            }
            m.used = Date()
            put(m)
            return at
        }
    }

    /// The length of what is being fetched.
    public func total(_ path: String) -> Int { lock.withLock { coming[path]?.total ?? meta(path)?.total ?? 0 } }

    public func partial(_ path: String) -> Int { size(folder(path).appendingPathComponent("part")) }

    /// Says who shows the file and whether he asked for it; makes its folder.
    public func note(_ path: String, conv: String = "", wanted: Bool? = nil, title: String? = nil) {
        lock.withLock {
            try? fm.createDirectory(at: folder(path), withIntermediateDirectories: true)
            var m = meta(path) ?? Meta(path: path)
            let before = m
            if !conv.isEmpty, !m.convs.contains(conv) { m.convs.append(conv) }
            if let title { m.title = title }
            if let wanted { m.wanted = wanted; if wanted { m.used = Date() } }
            if m != before || before.total == 0 { put(m) }
        }
    }

    // MARK: a download

    /// What to ask for: the rest of a half file (only if it is still the same one), or whether the copy here is still current.
    public func headers(_ path: String) -> [String: String] {
        lock.withLock {
            guard let m = meta(path) else { return [:] }
            if !m.name.isEmpty, !m.etag.isEmpty { return ["If-None-Match": m.etag] }
            let have = partial(path)
            guard have > 0, m.total > have else { return [:] }
            var h = ["Range": "bytes=\(have)-"]
            if !m.modified.isEmpty { h["If-Range"] = m.modified }
            return h
        }
    }

    /// The answer's head: 206 that fits what is here goes on behind it, 200 starts over, anything else is refused.
    public func begin(_ path: String, status: Int, headers: [String: String]) -> Begin {
        lock.withLock {
            let head = Dictionary(headers.map { ($0.key.lowercased(), $0.value) }, uniquingKeysWith: { a, _ in a })
            guard status == 200 || status == 206 else { return .refused }
            note(path)
            guard var m = meta(path) else { return .refused }
            let part = folder(path).appendingPathComponent("part"), length = Int(head["x-link-length"] ?? "") ?? 0
            var have = 0
            if status == 206 {
                let range = (head["content-range"] ?? "").replacingOccurrences(of: "bytes ", with: "").split(separator: "/")
                let from = range.first.flatMap { Int($0.prefix { $0 != "-" }) }, total = range.count == 2 ? Int(range[1]) : nil
                have = partial(path)
                guard from == have, total == m.total, m.etag.isEmpty || head["etag"] == nil || head["etag"] == m.etag else {
                    try? fm.removeItem(at: part)
                    return .refused
                }
            } else {
                let new = Coming(total: length, etag: head["etag"] ?? "", modified: head["last-modified"] ?? "")
                // A newer version of a file that is here: the old one stays whole, and known as the old one, until the new one is.
                if m.name.isEmpty { new.into(&m); put(m) } else { coming[path] = new }
                fm.createFile(atPath: part.path, contents: nil)
            }
            try? writing.removeValue(forKey: path)?.close()
            guard let h = try? FileHandle(forWritingTo: part) else { return .refused }
            _ = try? h.seekToEnd()
            writing[path] = h
            return .from(have)
        }
    }

    public func append(_ path: String, _ data: Data) throws {
        try lock.withLock { try writing[path]?.write(contentsOf: data) }
    }

    /// The download stopped for now; what came stays.
    public func pause(_ path: String) { lock.withLock { try? writing.removeValue(forKey: path)?.close() } }

    /// All of it came: checked against its length and its hash, then under its name. nil = damaged, thrown away.
    public func finish(_ path: String, as name: String) -> URL? {
        lock.withLock {
            pause(path)
            guard var m = meta(path) else { return nil }
            let part = folder(path).appendingPathComponent("part")
            coming.removeValue(forKey: path)?.into(&m)
            guard m.total == 0 || size(part) == m.total, sound(part, path) else {
                try? fm.removeItem(at: part)
                return nil
            }
            let old = m.name, new = Self.safeName(name, path: path), to = folder(path).appendingPathComponent(new)
            if !old.isEmpty { try? fm.removeItem(at: folder(path).appendingPathComponent(old)) }
            try? fm.removeItem(at: to)
            guard (try? fm.moveItem(at: part, to: to)) != nil else { return nil }
            m.name = new
            m.total = size(to)
            m.wanted = false
            m.used = Date()
            put(m)
            return to
        }
    }

    private func sound(_ part: URL, _ path: String) -> Bool {
        guard !Self.isPicture(path), let hash = Self.contentHash(path), let h = try? FileHandle(forReadingFrom: part) else { return true }
        defer { try? h.close() }
        var sum = Insecure.SHA1()
        while let d = try? h.read(upToCount: 1 << 20), !d.isEmpty { sum.update(data: d) }
        return sum.finalize().map { String(format: "%02x", $0) }.joined().hasPrefix(hash)
    }

    // MARK: letting go

    public func remove(_ path: String) {
        lock.withLock { pause(path); try? fm.removeItem(at: folder(path)) }
    }

    /// A conversation was deleted: its files go, unless another one shows them too.
    public func forget(conv: String) { drop { $0 == conv } }

    /// The conversations that still exist (one may have been deleted on another device).
    public func keep(convs: Set<String>) { drop { !convs.contains($0) } }

    private func drop(_ gone: (String) -> Bool) {
        lock.withLock {
            for var m in all() where m.convs.contains(where: gone) {
                m.convs.removeAll(where: gone)
                m.convs.isEmpty ? remove(m.path) : put(m)
            }
        }
    }

    public func clear() {
        lock.withLock {
            writing.values.forEach { try? $0.close() }
            writing = [:]
            coming = [:]
            try? fm.removeItem(at: dir)
            makeRoot()
        }
    }

    public var bytes: Int { all().reduce(0) { $0 + size(folder($1.path).appendingPathComponent($1.name.isEmpty ? "part" : $1.name)) } }

    /// Past the limit the files not opened for longest go, never the one in `keeping`.
    public func trim(keeping: String? = nil) {
        lock.withLock {
            var total = bytes
            for m in all().sorted(by: { $0.used < $1.used }) where total > limit && m.path != keeping && writing[m.path] == nil {
                total -= size(folder(m.path).appendingPathComponent(m.name.isEmpty ? "part" : m.name))
                remove(m.path)
            }
        }
    }
}
