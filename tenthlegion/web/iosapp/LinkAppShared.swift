// SPDX-License-Identifier: MIT
// Shared by the app and its notification extension: where the link keys live and how a time is shown to him.
import Foundation

enum LinkApp {
    static let info = Bundle.main.infoDictionary ?? [:]

    /// $(AppIdentifierPrefix)<bundle>.shared from the build; empty or unexpanded in unsigned builds.
    static var keychainGroup: String? {
        let group = info["TenthLegionKeychainGroup"] as? String ?? ""
        return group.isEmpty || group.hasPrefix(".") ? nil : group
    }

    /// The shared keychain; an unsigned simulator build has no keychain entitlement, so it keeps the items in a
    /// private folder of the app container instead (never on a device).
    static func makeStore() -> LinkStore {
        let keychain = KeychainStore(service: "tenthlegion.link", accessGroup: keychainGroup)
        do {
            try keychain.set("link.probe", Data([1]))
            try keychain.delete("link.probe")
            return keychain
        } catch {
            #if targetEnvironment(simulator)
            let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent("link", isDirectory: true)
            if let files = try? FileStore(folder: dir) { return files }
            #endif
            return keychain
        }
    }

    /// "" in the phone's zone; tries locales until one names the zone by letters rather than GMT+13.
    static func timeLabel(_ date: Date, zone: TimeZone = .current) -> String {
        let candidates = [Locale.current.identifier, "en_AU", "en_GB", "en_US", "en_SG"]
        var fallback = ""
        for id in candidates {
            let f = DateFormatter()
            f.locale = Locale(identifier: id)
            f.timeZone = zone
            f.dateFormat = "HH:mm zzz"
            let text = f.string(from: date)
            if fallback.isEmpty { fallback = text }
            if !text.contains("GMT") && !text.contains("UTC") { return text }
        }
        return fallback
    }

    /// Adds the day when it is not today: "".
    static func sinceLabel(_ date: Date, now: Date = Date(), zone: TimeZone = .current) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = zone
        if cal.isDate(date, inSameDayAs: now) { return timeLabel(date, zone: zone) }
        let parts = cal.dateComponents([.month, .day], from: date)
        return "\(parts.month ?? 0)/\(parts.day ?? 0) " + timeLabel(date, zone: zone)
    }
}

/// Interface strings from i18n/<lang>/native.json (bundled as native-<lang>.json by build.sh): the language the page
/// last reported (native.js `lang`), else Chinese when the device prefers it, else English. `{name}` placeholders.
enum Strings {
    static let langKey = "TenthLegionLang"
    static let langs = ["en", "zh-CN"]
    private static let tables: [String: [String: String]] = Dictionary(uniqueKeysWithValues: langs.map { ($0, load($0)) })

    static var lang: String {
        if let code = UserDefaults.standard.string(forKey: langKey), langs.contains(code) { return code }
        return (Locale.preferredLanguages.first ?? "").hasPrefix("zh") ? "zh-CN" : "en"
    }

    private static func load(_ code: String) -> [String: String] {
        guard let url = Bundle.main.url(forResource: "native-\(code)", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let table = try? JSONSerialization.jsonObject(with: data) as? [String: String] else { return [:] }
        return table
    }

    static func text(_ key: String, _ vars: [String: Any] = [:]) -> String {
        var out = tables[lang]?[key] ?? tables["en"]?[key] ?? key
        for (name, value) in vars { out = out.replacingOccurrences(of: "{\(name)}", with: "\(value)") }
        return out
    }
}

/// The text of KEY in the interface language.
func L(_ key: String, _ vars: [String: Any] = [:]) -> String { Strings.text(key, vars) }
