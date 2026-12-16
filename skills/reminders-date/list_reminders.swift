// SPDX-License-Identifier: MIT
// list_reminders.swift — READ-ONLY listing of one Reminders list via EventKit (~1 s; AppleScript
// `whose completed is false` stalls for minutes when Reminders is busy).
//
// swift list_reminders.swift [list=<list name>] [days=14]
//
// Prints two sections, both of which callers must read:
// == incomplete: incomplete reminders due within `days` (plus undated ones), with the due date's own time zone;
// the instant is printed in the record clock's zone (a stable format other scripts parse) and, while the user's local zone
// (tenthlegion/core/localtz.py) differs, followed by " = M/D HH:MM <zone abbr>" on his wall clock
// == completed: reminders completed in the last `days` days - completed means done, never plan them again

import EventKit
import Foundation

// the user's local zone, the one setting (tenthlegion/core/localtz.py): $TENTHLEGION_LOCAL_TZ, else config `timezone`.
func localZoneName() -> String {
    if let e = ProcessInfo.processInfo.environment["TENTHLEGION_LOCAL_TZ"], TimeZone(identifier: e) != nil { return e }
    let data = ProcessInfo.processInfo.environment["TENTHLEGION_HOME"] ?? ""      // the data root (tenthlegion/core/home.py)
    let cfg = !data.isEmpty ? URL(fileURLWithPath: data + "/config.local.json") : URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../tenthlegion/config.local.json").standardized
    if let d = try? Data(contentsOf: cfg), let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
       let z = j["timezone"] as? String, TimeZone(identifier: z) != nil { return z }
    return TimeZone.current.identifier
}

// The record clock (config `record_timezone`, else this Mac's zone) and its short label.
func configValue(_ key: String) -> String? {
    let data = ProcessInfo.processInfo.environment["TENTHLEGION_HOME"] ?? ""      // the data root (tenthlegion/core/home.py)
    let cfg = !data.isEmpty ? URL(fileURLWithPath: data + "/config.local.json") : URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../tenthlegion/config.local.json").standardized
    guard let d = try? Data(contentsOf: cfg), let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
          let v = j[key] as? String, !v.isEmpty else { return nil }
    return v
}
func recordZoneName() -> String {
    if let z = configValue("record_timezone"), TimeZone(identifier: z) != nil { return z }
    return TimeZone.current.identifier
}
// A line of the interface language (config `language`, tenthlegion/core/i18n.py packs), English when missing; {name} filled.
func tr(_ key: String, _ args: [String: String]) -> String {
    let base = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../tenthlegion/web/static/i18n").standardized
    func pack(_ lang: String) -> [String: Any] {
        guard let d = try? Data(contentsOf: base.appendingPathComponent(lang).appendingPathComponent("server.skills.json")),
              let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] else { return [:] }
        return j
    }
    var text = (pack(configValue("language") ?? "en")[key] ?? pack("en")[key]) as? String ?? key
    for (k, v) in args { text = text.replacingOccurrences(of: "{" + k + "}", with: v) }
    return text
}
let recordAbbr: String = {
    let fixed = ["Asia/Singapore": "SGT", "Asia/Shanghai": "CST", "Asia/Hong_Kong": "HKT", "Asia/Taipei": "CST"]
    let z = recordZoneName()
    return fixed[z] ?? TimeZone(identifier: z)?.abbreviation() ?? z
}()

let args = Array(CommandLine.arguments.dropFirst())
let listName = args.first ?? configValue("reminders_list") ?? "Tenth Legion"
let days = Int(args.dropFirst().first ?? "14") ?? 14

let store = EKEventStore()
let sem = DispatchSemaphore(value: 0)
var granted = false
store.requestFullAccessToReminders { g, _ in granted = g; sem.signal() }
sem.wait()
guard granted else { FileHandle.standardError.write("ERROR: Reminders access denied\n".data(using: .utf8)!); exit(1) }
let cals = store.calendars(for: .reminder).filter { $0.title == listName }
guard !cals.isEmpty else { FileHandle.standardError.write("ERROR: no list named \(listName)\n".data(using: .utf8)!); exit(1) }

func fetch(_ p: NSPredicate) -> [EKReminder] {
    let s = DispatchSemaphore(value: 0)
    var out: [EKReminder] = []
    store.fetchReminders(matching: p) { out = $0 ?? []; s.signal() }
    s.wait()
    return out
}

let f = DateFormatter()
f.dateFormat = "yyyy-MM-dd HH:mm"
f.timeZone = TimeZone(identifier: recordZoneName())
let here = TimeZone(identifier: localZoneName())!
let hf = DateFormatter()
hf.dateFormat = "M/d HH:mm zzz"
hf.timeZone = here
hf.locale = Locale(identifier: "en_AU")   // en_AU names zone abbreviations; en_US only says GMT+13
func due(_ r: EKReminder) -> String {
    guard let c = r.dueDateComponents, let d = c.date else { return "no due" }
    let local = here.identifier == recordZoneName() ? "" : " = " + hf.string(from: d)
    return f.string(from: d) + " " + recordAbbr + " (tz=" + (c.timeZone?.identifier ?? "nil") + ")" + local
}

let horizon = Calendar.current.date(byAdding: .day, value: days, to: Date())!
let open = fetch(store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: horizon, calendars: cals))
    .sorted { ($0.dueDateComponents?.date ?? .distantFuture) < ($1.dueDateComponents?.date ?? .distantFuture) }
print(tr("server.reminders.list_open", ["days": String(days), "n": String(open.count)]))
for r in open { print("[ ] \(due(r)) | \(r.title ?? "")") }

let since = Calendar.current.date(byAdding: .day, value: -days, to: Date())!
let done = fetch(store.predicateForCompletedReminders(withCompletionDateStarting: since, ending: nil, calendars: cals))
    .sorted { ($0.completionDate ?? .distantPast) > ($1.completionDate ?? .distantPast) }
print("\n" + tr("server.reminders.list_done", ["days": String(days), "n": String(done.count)]))
for r in done { print("[x] done \(r.completionDate.map { f.string(from: $0) } ?? "?") | due \(due(r)) | \(r.title ?? "")") }
