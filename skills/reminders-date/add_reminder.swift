// SPDX-License-Identifier: MIT
// add_reminder.swift — canonical way to create an Apple Reminder for the user.
//
// WHY THIS EXISTS
// The system clock need not be the user's zone (it may be another zone than the user's usual one, and
// away he is elsewhere: his zone is `timezone` in tenthlegion/config.local.json, see tenthlegion/core/localtz.py).
// Every other path (`remindctl add --due "..."`, AppleScript `set due date of r to...`)
// parses the wall-clock string in the SYSTEM timezone and stores
// dueDateComponents.timeZone = America/New_York, so a reminder typed as
// "" actually fires — 12 hours LATE, i.e.
// after the deadline it was supposed to protect.
// EventKit is the ONLY API that lets us set dueDateComponents.timeZone explicitly.
//
// USAGE
// swift add_reminder.swift --title "..." --due "YYYY-MM-DD HH:MM" [options]
//
// --title <string> required. MUST contain the wall time with its zone label, e.g. "... deadline local 9/18(Fri) 23:59"
// (e.g. "... <zone> M/D(weekday) 15:30"), because the Reminders app renders due times
// in the device's zone; without the label the list is unreadable.
// --due <string> required. "YYYY-MM-DD HH:MM" written DIRECTLY in --tz. Do NOT convert by hand.
// --list <string> default "important matters" (the reminders list name)
// --notes <string> what to actually do + which file to copy from. Optional but strongly encouraged.
// --tz <string> default: the user's local zone (tenthlegion/core/localtz.py: $TENTHLEGION_LOCAL_TZ, else `timezone`
// in tenthlegion/config.local.json, else the system zone). Pass it when --due is written in
// another zone (an interview time given in another country's time -> that zone; a time computed on the
// record clock -> config record_timezone), and say so. The instant is exact either way.
// --priority none|low|medium|high default none
// --dry-run print what would be created, write nothing.
// --allow-abandoned skip the abandoned-company gate.
// --allow-agent skip the selfdo gate: agent paperwork and trip job events (only when the user himself asked
// for this reminder).
// --judged for dispatch/pending.py only: it weighed whether the step is his, skip the gate below.
//
// GATES: ../../tenthlegion/dispatch/selfdo.py `plan` decides, before anything is written, whether a step is the agent's own
// paperwork or a job event inside a travel window (config `travel`); both are never reminders.
//
// LEDGER: a reminder written and read back is recorded by id in../../tenthlegion/dispatch/remindcheck.py (reminder check), which
// deletes it (never completes it) once the matter is done, rerouted, given up or settled.
//
// EXIT CODES: 0 ok, 1 error, 3 refused (abandoned company), 4 refused (agent paperwork, or a job event on a trip),
// 5 refused (a test, or the copy of this script in a worktree).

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
let hereName = localZoneName()

// The Reminders list for dated important items: config `reminders_list` (first-run setup), else "AI Legion".
func configuredList() -> String {
    let data = ProcessInfo.processInfo.environment["TENTHLEGION_HOME"] ?? ""      // the data root (tenthlegion/core/home.py)
    let cfg = !data.isEmpty ? URL(fileURLWithPath: data + "/config.local.json") : URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../tenthlegion/config.local.json").standardized
    if let d = try? Data(contentsOf: cfg), let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
       let l = j["reminders_list"] as? String, !l.isEmpty { return l }
    return "AI Legion"
}

// ---------- arg parsing ----------
var args = Array(CommandLine.arguments.dropFirst())
var opts: [String: String] = [:]
var dryRun = false
var allowAbandoned = false
var allowAgent = false
var judged = false
var i = 0
while i < args.count {
    let a = args[i]
    if a == "--dry-run" { dryRun = true; i += 1; continue }
    if a == "--allow-abandoned" { allowAbandoned = true; i += 1; continue }
    if a == "--allow-agent" { allowAgent = true; i += 1; continue }
    if a == "--judged" { judged = true; i += 1; continue }
    guard a.hasPrefix("--"), i + 1 < args.count else {
        FileHandle.standardError.write("ERROR: bad argument \(a)\n".data(using: .utf8)!)
        exit(1)
    }
    opts[String(a.dropFirst(2))] = args[i + 1]
    i += 2
}

guard let title = opts["title"], !title.isEmpty else {
    FileHandle.standardError.write("ERROR: --title is required\n".data(using: .utf8)!); exit(1)
}
guard let due = opts["due"] else {
    FileHandle.standardError.write("ERROR: --due \"YYYY-MM-DD HH:MM\" (in --tz, default \(hereName)) is required\n".data(using: .utf8)!); exit(1)
}
let listName = opts["list"] ?? configuredList()
let tzName = opts["tz"] ?? hereName           // <-- the whole point of this script: an explicit zone, never nil
let notes = opts["notes"]
let priorityName = (opts["priority"] ?? "none").lowercased()

guard let tz = TimeZone(identifier: tzName) else {
    FileHandle.standardError.write("ERROR: unknown timezone \(tzName)\n".data(using: .utf8)!); exit(1)
}

// ---------- parse "YYYY-MM-DD HH:MM" as literal wall time in `tz` ----------
// Deliberately NOT using Date parsing + conversion: we want the components verbatim.
let parts = due.split(separator: " ")
guard parts.count == 2 else {
    FileHandle.standardError.write("ERROR: --due must be \"YYYY-MM-DD HH:MM\"\n".data(using: .utf8)!); exit(1)
}
let dparts = parts[0].split(separator: "-").compactMap { Int($0) }
let tparts = parts[1].split(separator: ":").compactMap { Int($0) }
guard dparts.count == 3, tparts.count == 2 else {
    FileHandle.standardError.write("ERROR: --due must be \"YYYY-MM-DD HH:MM\"\n".data(using: .utf8)!); exit(1)
}

var c = DateComponents()
c.calendar = Calendar(identifier: .gregorian)   // REQUIRED: without it c.date is nil and the alarm crashes
c.timeZone = tz                                 // REQUIRED: the fix. Never leave this nil (nil => system = New York)
c.year = dparts[0]; c.month = dparts[1]; c.day = dparts[2]
c.hour = tparts[0]; c.minute = tparts[1]

guard let fireDate = c.date else {
    FileHandle.standardError.write("ERROR: --due did not resolve to a real date\n".data(using: .utf8)!); exit(1)
}

let here = DateFormatter()
here.dateFormat = "yyyy-MM-dd HH:mm (EEE) zzz"
here.timeZone = TimeZone(identifier: hereName)
here.locale = Locale(identifier: "en_AU")   // en_AU names zone abbreviations; en_US only says GMT+13
let local = DateFormatter()
local.dateFormat = "yyyy-MM-dd HH:mm"
local.timeZone = TimeZone.current

print("title      : \(title)")
print("list       : \(listName)")
print("due tz     : \(tzName)")
print("due (wall) : \(due)")
print("fires here : \(here.string(from: fireDate)) [the owner's zone \(hereName)]")
print("fires local: \(local.string(from: fireDate)) [\(TimeZone.current.identifier)]")

// ---------- abandoned-company gate (the given-up verdict wins over any mail / SMS that re-invites) ----------
if !allowAbandoned {
    let gate = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../daily-check/abandoned.py").standardized
    if FileManager.default.fileExists(atPath: gate.path) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", gate.path, "check", title + " " + (notes ?? "")]
        let out = Pipe(); p.standardOutput = out
        try? p.run(); p.waitUntilExit()
        if p.terminationStatus == 3 {
            let why = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            FileHandle.standardError.write("REFUSED: company given up in jobhunt, no reminder written.\n\(why)".data(using: .utf8)!)
            exit(3)
        }
    } else {
        FileHandle.standardError.write("WARN: abandon gate missing at \(gate.path); not checked\n".data(using: .utf8)!)
    }
}

// ---------- selfdo gate: a form the agent fills or a job event on a trip ----------
if !allowAgent {
    let gate = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../tenthlegion/dispatch/selfdo.py").standardized
    if FileManager.default.fileExists(atPath: gate.path) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", gate.path, "plan", "--due", due, "--tz", tzName] + (judged ? ["--judged"] : []) + [title + "\n" + (notes ?? "")]
        let out = Pipe(); p.standardOutput = out
        try? p.run(); p.waitUntilExit()
        if p.terminationStatus == 4 {
            let why = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            FileHandle.standardError.write("REFUSED: not a reminder for the owner, no reminder written.\n\(why)".data(using: .utf8)!)
            exit(4)
        }
    } else {
        FileHandle.standardError.write("WARN: self-do gate missing at \(gate.path); not checked\n".data(using: .utf8)!)
    }
}

if dryRun { print("DRY RUN — nothing written."); exit(0) }

// GATE: a test or a worktree copy of this script never writes a real reminder (four from
// tests/7-dispatch/blocked_cases.py stood in his list). The service and the agents use the main checkout's script.
if ProcessInfo.processInfo.environment["TENTHLEGION_NO_REMINDERS"] == "1"
    || URL(fileURLWithPath: #filePath).standardized.path.contains("/.claude/worktrees/") {
    FileHandle.standardError.write("REFUSED: a test or a worktree copy never writes a real reminder.\n".data(using: .utf8)!)
    exit(5)
}

// ---------- write ----------
let store = EKEventStore()
let sem = DispatchSemaphore(value: 0)
var granted = false
store.requestFullAccessToReminders { g, _ in granted = g; sem.signal() }   // macOS 14+
sem.wait()
guard granted else {
    FileHandle.standardError.write("ERROR: Reminders access denied\n".data(using: .utf8)!); exit(1)
}

// The list chosen in first-run setup is made the first time it is needed; any other missing name is a mistake.
func madeList() -> EKCalendar? {
    guard listName == configuredList(), let source = store.defaultCalendarForNewReminders()?.source else { return nil }
    let new = EKCalendar(for: .reminder, eventStore: store)
    new.title = listName
    new.source = source
    do { try store.saveCalendar(new, commit: true) } catch { return nil }
    return store.calendars(for: .reminder).first { $0.title == listName }
}
guard let cal = store.calendars(for: .reminder).first(where: { $0.title == listName }) ?? madeList() else {
    let have = store.calendars(for: .reminder).map { $0.title }.joined(separator: ", ")
    FileHandle.standardError.write("ERROR: list \"\(listName)\" not found. Have: \(have)\n".data(using: .utf8)!); exit(1)
}

let r = EKReminder(eventStore: store)
r.calendar = cal
r.title = title
if let n = notes { r.notes = n }
switch priorityName {
case "high": r.priority = 1
case "medium": r.priority = 5
case "low": r.priority = 9
default: r.priority = 0
}
r.dueDateComponents = c
r.addAlarm(EKAlarm(absoluteDate: fireDate))   // REQUIRED: absolute instant, timezone-independent,
                                              // guarantees the notification actually fires

do { try store.save(r, commit: true) } catch {
    FileHandle.standardError.write("ERROR: save failed: \(error)\n".data(using: .utf8)!); exit(1)
}

// ---------- read back and verify (never trust the write) ----------
guard let back = store.calendarItem(withIdentifier: r.calendarItemIdentifier) as? EKReminder,
      let bc = back.dueDateComponents else {
    FileHandle.standardError.write("ERROR: saved but could not read back\n".data(using: .utf8)!); exit(1)
}
let backTz = bc.timeZone?.identifier ?? "nil"
print("---- READBACK ----")
print("id         : \(back.calendarItemIdentifier)")
print("title      : \(back.title ?? "")")
print("tz         : \(backTz)")
print("components : \(bc.year ?? 0)-\(bc.month ?? 0)-\(bc.day ?? 0) \(bc.hour ?? 0):\(String(format: "%02d", bc.minute ?? 0))")
print("fires here : \(bc.date.map { here.string(from: $0) } ?? "?")")
print("alarms     : \(back.alarms?.count ?? 0)")

if backTz != tzName {
    FileHandle.standardError.write("FAIL: timezone came back as \(backTz), expected \(tzName)\n".data(using: .utf8)!); exit(1)
}
if (back.alarms?.count ?? 0) < 1 {
    FileHandle.standardError.write("FAIL: no alarm attached\n".data(using: .utf8)!); exit(1)
}

// ---------- ledger: every reminder AI Legion builds is followed and deleted once stale (tenthlegion/dispatch/remindcheck.py) ----------
let ledger = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
    .appendingPathComponent("../../tenthlegion/dispatch/remindcheck.py").standardized
if FileManager.default.fileExists(atPath: ledger.path) {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    p.arguments = ["python3", ledger.path, "record", "--id", back.calendarItemIdentifier, "--title", back.title ?? title,
                   "--notes", notes ?? "", "--due", due, "--tz", tzName, "--list", listName,
                   "--project", URL(fileURLWithPath: FileManager.default.currentDirectoryPath).lastPathComponent]
    p.standardOutput = FileHandle.nullDevice
    try? p.run(); p.waitUntilExit()
    if p.terminationStatus != 0 {
        FileHandle.standardError.write("WARN: reminder written but not recorded in the reminder ledger\n".data(using: .utf8)!)
    }
}
print("OK")
