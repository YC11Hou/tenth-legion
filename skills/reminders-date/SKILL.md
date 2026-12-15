---
name: reminders-date
description: Create Apple Reminders with an explicit time zone and read them back. Use for every dated reminder.
---

# Reminders

## 1. Create

`swift skills/reminders-date/add_reminder.swift --title "Submit the form (due Friday 23:59)" --due "YYYY-MM-DD 23:59"`

1. `--due` is written in the user's time zone; pass `--tz Asia/Tokyo` for a time given in another one. Never convert by hand.
2. The list is `reminders_list` in `tenthlegion/config.local.json`.
3. Put the original time into the title and what to do into `--notes`.

## 2. Rules

1. Only matters with a date become reminders. Questions for the user are asked in the chat.
2. Tenth Legion adds and deletes reminders. Ticking one off is the user's own act: never do it.
3. Other scripts: `list_reminders.swift`, `delete_reminder.swift` (by id), `audit_reminders.swift` (finds wrong time zones).
