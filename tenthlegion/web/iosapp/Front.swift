// SPDX-License-Identifier: MIT
// The App Store build's own front end (App Review 2.5.2): page files come from the app bundle (front/static, staged by
// bundle_front.py), the Mac only supplies data. Foundation only, so tests/38-release compiles it for the Mac and
// compares the rendered page with the server's. The dev build (Front.on == false) never asks here.
import Foundation

/// What the page's <head> carries about this Mac, as data (GET /api/page); kept on the phone for the next cold start.
struct PageHead: Codable, Equatable {
    var name = "", address = "", lang = "en", recordTZ = "Asia/Singapore"

    init() {}

    init(json: [String: Any]) {
        name = json["name"] as? String ?? ""
        address = json["address"] as? String ?? ""
        let code = json["lang"] as? String ?? ""
        lang = Front.langs.contains(code) ? code : "en"
        recordTZ = json["record_tz"] as? String ?? recordTZ
    }
}

enum Front {
    static let langs = ["en", "zh-CN"]
    static let on = Bundle.main.object(forInfoDictionaryKey: "JVPublic") as? String == "1"
    static let apiMin = Int(Bundle.main.object(forInfoDictionaryKey: "JVFrontApiMin") as? String ?? "") ?? 0
    static let root = Bundle.main.bundleURL.appendingPathComponent("front/static", isDirectory: true)

    struct File { let status: Int, type: String, body: Data }

    /// True when only the Mac can answer (its data); everything else is a page file and is never asked of it.
    static func isData(_ path: String) -> Bool { path.hasPrefix("/api/") }

    static func isPage(_ path: String) -> Bool { path.isEmpty || path == "/" }

    /// A bundled file for PATH; 404 for anything this build does not ship.
    static func file(_ path: String, root: URL = root) -> File {
        let none = File(status: 404, type: "text/plain", body: Data("not in this app".utf8))
        let rel = path == "/setup" || path == "/setup/all" ? "onboard.html" : path.hasPrefix("/static/") ? String(path.dropFirst(8)) : ""
        guard !rel.isEmpty, !rel.split(separator: "/").contains(".."),
              let body = try? Data(contentsOf: root.appendingPathComponent(rel)) else { return none }
        return File(status: 200, type: type(rel), body: body)
    }

    static func type(_ name: String) -> String {
        switch (name as NSString).pathExtension {
        case "html": return "text/html; charset=utf-8"
        case "js": return "text/javascript; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "json": return "application/json"
        case "svg": return "image/svg+xml"
        case "png": return "image/png"
        case "webmanifest": return "application/manifest+json"
        default: return "application/octet-stream"
        }
    }

    /// index.html as server.versioned_index serves it, minus the ?v= stamps: owner metas, {{ui.*}} and {{lang}}, inlined strings.
    static func page(_ head: PageHead, root: URL = root) -> Data? {
        guard var html = try? String(contentsOf: root.appendingPathComponent("index.html"), encoding: .utf8) else { return nil }
        let raw = (try? String(contentsOf: root.appendingPathComponent("i18n/\(head.lang)/ui.json"), encoding: .utf8)) ?? "{}"
        let ui = (try? JSONSerialization.jsonObject(with: Data(raw.utf8))) as? [String: String] ?? [:]
        let metas = [("jv-owner-name", head.name), ("jv-owner-address", head.address), ("jv-lang", head.lang), ("jv-record-tz", head.recordTZ)]
            .map { "<meta name=\"\($0)\" content=\"\(escape($1).replacingOccurrences(of: "'", with: "&#x27;"))\">" }.joined()
        html = fill(html, ui).replacingOccurrences(of: "{{lang}}", with: head.lang)
        if let end = html.range(of: "</head>") { html.insert(contentsOf: metas, at: end.lowerBound) }
        let tag = "<script src=\"/static/js/i18n.js"
        let blob = "{\"lang\": \"\(head.lang)\", \"ui\": \(raw)}".replacingOccurrences(of: "</", with: "<\\/")
        if let at = html.range(of: tag) { html.insert(contentsOf: "<script>window.JV_I18N=\(blob);</script>", at: at.lowerBound) }
        return Data(html.utf8)
    }

    private static func fill(_ html: String, _ ui: [String: String]) -> String {
        let rx = try! NSRegularExpression(pattern: #"\{\{(ui\.[\w.]+)\}\}"#)
        var out = "", last = html.startIndex
        for m in rx.matches(in: html, range: NSRange(html.startIndex..., in: html)) {
            guard let all = Range(m.range, in: html), let key = Range(m.range(at: 1), in: html) else { continue }
            out += html[last..<all.lowerBound] + escape(ui[String(html[key])] ?? String(html[key]))
            last = all.upperBound
        }
        return out + html[last...]
    }

    private static func escape(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;").replacingOccurrences(of: "\"", with: "&quot;")
    }
}
