// reminders_between.swift - READ-ONLY: reminders of one list due or completed between two dates (inclusive) on the user's
// local calendar (tenthlegion/core/localtz.py; the Cycle and Timeline days are his).
//
// swift reminders_between.swift YYYY-MM-DD YYYY-MM-DD [list=<list name>]
//
// One line per reminder: <local date>\t<done|open>\t<title>; the date is the completion day when done, else the due day.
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
let recordAbbr: String = {
    let fixed = ["Asia/Singapore": "SGT", "Asia/Shanghai": "CST", "Asia/Hong_Kong": "HKT", "Asia/Taipei": "CST"]
    let z = recordZoneName()
    return fixed[z] ?? TimeZone(identifier: z)?.abbreviation() ?? z
}()

let args = Array(CommandLine.arguments.dropFirst())
guard args.count >= 2 else { FileHandle.standardError.write("usage: FROM TO [list]\n".data(using: .utf8)!); exit(2) }
let listName = args.count > 2 ? args[2] : (configValue("reminders_list") ?? "Tenth Legion")
let tz = TimeZone(identifier: localZoneName())!
let day = DateFormatter(); day.dateFormat = "yyyy-MM-dd"; day.timeZone = tz
guard let from = day.date(from: args[0]), let toDay = day.date(from: args[1]) else { exit(2) }
let to = toDay.addingTimeInterval(86400)

let store = EKEventStore()
let sem = DispatchSemaphore(value: 0); var granted = false
store.requestFullAccessToReminders { g, _ in granted = g; sem.signal() }
sem.wait()
guard granted else { FileHandle.standardError.write("ERROR: Reminders access denied\n".data(using: .utf8)!); exit(1) }
let cals = store.calendars(for: .reminder).filter { $0.title == listName }
guard !cals.isEmpty else { FileHandle.standardError.write("ERROR: no list named \(listName)\n".data(using: .utf8)!); exit(1) }

func fetch(_ p: NSPredicate) -> [EKReminder] {
    let s = DispatchSemaphore(value: 0); var out: [EKReminder] = []
    store.fetchReminders(matching: p) { out = $0 ?? []; s.signal() }
    s.wait(); return out
}
var seen = Set<String>()
let open = fetch(store.predicateForIncompleteReminders(withDueDateStarting: from, ending: to, calendars: cals))
let done = fetch(store.predicateForCompletedReminders(withCompletionDateStarting: from, ending: to, calendars: cals))
for r in done + open where seen.insert(r.calendarItemIdentifier).inserted {
    let when = r.isCompleted ? r.completionDate : r.dueDateComponents?.date
    guard let w = when else { continue }
    let title = (r.title ?? "").replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: "\t", with: " ")
    print("\(day.string(from: w))\t\(r.isCompleted ? "done" : "open")\t\(title)")
}
