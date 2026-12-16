// SPDX-License-Identifier: MIT
// audit_reminders.swift — READ-ONLY. Lists every incomplete reminder with its
// dueDateComponents.timeZone, so wrong-timezone items can be spotted.
//
// swift audit_reminders.swift # all lists
// swift audit_reminders.swift <list name> # one list
//
// Lines are prefixed OK / BAD. OK = an explicit zone it was meant in: the record zone, another named zone or the user's
// local zone (tenthlegion/core/localtz.py); such a reminder fires at a fixed instant whatever the system zone is.
// BAD = nil (floats with the system zone) or America/New_York (created by `remindctl --due` or AppleScript and
// fires at the wrong absolute instant — see SKILL.md).
//
// This script NEVER writes. Fixing historical items is a separate, explicit decision.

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

let wanted = CommandLine.arguments.dropFirst().first

let store = EKEventStore()
let sem = DispatchSemaphore(value: 0)
var granted = false
store.requestFullAccessToReminders { g, _ in granted = g; sem.signal() }
sem.wait()
guard granted else { FileHandle.standardError.write("ERROR: Reminders access denied\n".data(using: .utf8)!); exit(1) }

var cals = store.calendars(for: .reminder)
if let w = wanted { cals = cals.filter { $0.title == w } }
guard !cals.isEmpty else { FileHandle.standardError.write("ERROR: no matching list\n".data(using: .utf8)!); exit(1) }

let sem2 = DispatchSemaphore(value: 0)
var items: [EKReminder] = []
store.fetchReminders(matching: store.predicateForReminders(in: cals)) { r in items = r ?? []; sem2.signal() }
sem2.wait()

let f = DateFormatter()
f.dateFormat = "yyyy-MM-dd HH:mm"
f.timeZone = TimeZone(identifier: recordZoneName())
let hereName = localZoneName()
let hf = DateFormatter()
hf.dateFormat = "yyyy-MM-dd HH:mm zzz"
hf.timeZone = TimeZone(identifier: hereName)
hf.locale = Locale(identifier: "en_AU")   // en_AU names zone abbreviations; en_US only says GMT+13
let meant: Set<String> = [recordZoneName(), "Asia/Shanghai", hereName]

var bad = 0
for r in items where !r.isCompleted {
    guard let c = r.dueDateComponents else {
        print("--  [\(r.calendar.title)] no due date        | \(r.title ?? "")")
        continue
    }
    let tz = c.timeZone?.identifier ?? "nil"
    let ok = meant.contains(tz)
    if !ok { bad += 1 }
    let fires = c.date.map { f.string(from: $0) } ?? "?"
    let local = hereName == recordZoneName() ? "" : " (= \(c.date.map { hf.string(from: $0) } ?? "?"))"
    print("\(ok ? "OK " : "BAD") [\(r.calendar.title)] tz=\(tz) fires=\(fires) \(recordAbbr)\(local) alarms=\(r.alarms?.count ?? 0) | \(r.title ?? "")")
}
print("\n\(bad) reminder(s) with a floating / unintended due timezone (OK zones: \(meant.sorted().joined(separator: ", "))).")
