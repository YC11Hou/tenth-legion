// SPDX-License-Identifier: MIT
// reminder_ids.swift — read or delete reminders by their EventKit id (calendarItemIdentifier). Never completes anything.
//
// swift reminder_ids.swift state <list> ID... one line per id: ID<TAB>live|completed|gone|elsewhere<TAB>title<TAB>notes
// swift reminder_ids.swift delete <list> ID... deletes the ids that are live in <list>, then prints `state` lines,
// `deleted` for one it removed and a fresh store no longer finds
// swift reminder_ids.swift live <list> every incomplete reminder of <list>: ID<TAB>live<TAB>title<TAB>notes
//
// Used by tenthlegion/dispatch/remindcheck.py (reminder check). A title can be edited by the user; the id cannot, so the reminders
// Tenth Legion built are followed by id. `gone` = no such reminder (deleted); `elsewhere` = it now sits in another list,
// which is his move and is never deleted here. Tabs / newlines inside a title or note are printed as spaces.

import EventKit
import Foundation

let args = Array(CommandLine.arguments.dropFirst())
guard args.count >= 2, ["state", "delete", "live"].contains(args[0]) else {
    print("usage: reminder_ids.swift state|delete <list> ID... | live <list>"); exit(2)
}
let mode = args[0], listName = args[1], ids = Array(args.dropFirst(2))

// GATE: a test or a worktree copy of this script never deletes a real reminder (four from
// tests/7-dispatch/blocked_cases.py stood in his list). The service and the agents use the main checkout's script.
if mode == "delete", ProcessInfo.processInfo.environment["TENTHLEGION_NO_REMINDERS"] == "1"
    || URL(fileURLWithPath: #filePath).standardized.path.contains("/.claude/worktrees/") {
    print("ERROR: REFUSED: a test or a worktree copy never deletes a real reminder")
    exit(5)
}

let store = EKEventStore()
let sem = DispatchSemaphore(value: 0); var granted = false
store.requestFullAccessToReminders { ok, _ in granted = ok; sem.signal() }
sem.wait(); guard granted else { print("ERROR: no reminders access"); exit(1) }
guard let cal = store.calendars(for: .reminder).first(where: { $0.title == listName }) else {
    print("ERROR: list not found: \(listName)"); exit(1)
}

func flat(_ s: String?) -> String {
    return (s ?? "").replacingOccurrences(of: "\t", with: " ").replacingOccurrences(of: "\n", with: " ")
        .replacingOccurrences(of: "\r", with: " ")
}

func state(_ id: String) -> (String, EKReminder?) {
    guard let r = store.calendarItem(withIdentifier: id) as? EKReminder else { return ("gone", nil) }
    if r.calendar?.calendarIdentifier != cal.calendarIdentifier { return ("elsewhere", r) }
    return (r.isCompleted ? "completed" : "live", r)
}

if mode == "live" {
    let pred = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: [cal])
    var found: [EKReminder] = []
    let s2 = DispatchSemaphore(value: 0)
    store.fetchReminders(matching: pred) { rs in found = rs ?? []; s2.signal() }
    s2.wait()
    for r in found { print("\(r.calendarItemIdentifier)\tlive\t\(flat(r.title))\t\(flat(r.notes))") }
    exit(0)
}

var removed = Set<String>()
if mode == "delete" {
    var n = 0
    for id in ids {
        let (s, r) = state(id)
        if s == "live", let r = r, (try? store.remove(r, commit: false)) != nil { removed.insert(id); n += 1 }
    }
    if n > 0 {
        do { try store.commit() } catch { print("ERROR: commit failed: \(error)"); exit(1) }
    }
    store.refreshSourcesIfNecessary()
    store.reset()
}

for id in ids {
    let (s, r) = state(id)
    print("\(id)\t\(s == "gone" && removed.contains(id) ? "deleted" : s)\t\(flat(r?.title))\t\(flat(r?.notes))")
}
