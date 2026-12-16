// SPDX-License-Identifier: MIT
// Delete incomplete reminders whose title contains a given substring. Never marks anything complete.
// Usage: swift delete_reminder.swift <list> <title-substring> [--yes]
import EventKit
import Foundation

let args = CommandLine.arguments
guard args.count >= 3 else { print("usage: delete_reminder.swift <list> <title-substring> [--yes]"); exit(2) }
let listName = args[1], needle = args[2], confirmed = args.contains("--yes")

// GATE: a test or a worktree copy of this script never deletes a real reminder (four from
// tests/7-dispatch/blocked_cases.py stood in his list). The service and the agents use the main checkout's script.
if confirmed, ProcessInfo.processInfo.environment["TENTHLEGION_NO_REMINDERS"] == "1"
    || URL(fileURLWithPath: #filePath).standardized.path.contains("/.claude/worktrees/") {
    print("REFUSED: a test or a worktree copy never deletes a real reminder")
    exit(5)
}

let store = EKEventStore()
let sem = DispatchSemaphore(value: 0); var granted = false
store.requestFullAccessToReminders { ok, _ in granted = ok; sem.signal() }
sem.wait(); guard granted else { print("no reminders access"); exit(1) }

guard let cal = store.calendars(for: .reminder).first(where: { $0.title == listName }) else {
    print("list not found: \(listName)"); exit(1)
}
let pred = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: [cal])
var found: [EKReminder] = []
let sem2 = DispatchSemaphore(value: 0)
store.fetchReminders(matching: pred) { rs in found = (rs ?? []).filter { ($0.title ?? "").contains(needle) }; sem2.signal() }
sem2.wait()

for r in found { print("MATCH: \(r.title ?? "")") }
guard confirmed else { print("dry-run: \(found.count) match(es); pass --yes to delete"); exit(0) }
for r in found { try! store.remove(r, commit: false) }
try! store.commit()
print("deleted \(found.count)")
