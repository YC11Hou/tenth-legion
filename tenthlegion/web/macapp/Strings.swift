// SPDX-License-Identifier: MIT
// Interface strings of TenthLegion.app from i18n/<lang>/native.json (copied into Resources by build.sh, else read from the
// repo): the language the page last reported (native.js `lang`), else config.local.json `language`, else English.
import Foundation

enum Strings {
    static let langKey = "TenthLegionLang"
    static let langs = ["en", "zh-CN"]
    private static let tables: [String: [String: String]] = Dictionary(uniqueKeysWithValues: langs.map { ($0, load($0)) })

    static var lang: String {
        if let code = UserDefaults.standard.string(forKey: langKey), langs.contains(code) { return code }
        let config = URL(fileURLWithPath: tenthlegionData + "/config.local.json")
        if let data = try? Data(contentsOf: config),
           let cfg = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let code = cfg["language"] as? String, langs.contains(code) { return code }
        return "en"
    }

    private static func load(_ code: String) -> [String: String] {
        let bundled = Bundle.main.url(forResource: "native-\(code)", withExtension: "json")
        let repo = URL(fileURLWithPath: tenthlegionHome + "/tenthlegion/web/static/i18n/\(code)/native.json")
        for url in [bundled, repo].compactMap({ $0 }) {
            if let data = try? Data(contentsOf: url), let table = try? JSONSerialization.jsonObject(with: data) as? [String: String] {
                return table
            }
        }
        return [:]
    }

    static func text(_ key: String, _ vars: [String: Any] = [:]) -> String {
        var out = tables[lang]?[key] ?? tables["en"]?[key] ?? key
        for (name, value) in vars { out = out.replacingOccurrences(of: "{\(name)}", with: "\(value)") }
        return out
    }
}

/// The text of KEY in the interface language.
func L(_ key: String, _ vars: [String: Any] = [:]) -> String { Strings.text(key, vars) }
