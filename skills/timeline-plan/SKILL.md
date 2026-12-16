---
name: timeline-plan
description: Plan the rest of the week in the user's time log from deadlines, open reminders and how long things really take. Use for the heartbeat planning step and when the user asks to plan a day or a week.
---

# Timeline plan

## 1. Before planning

1. Read the standing preferences: `python3 skills/preferences/pref_service.py context --scope timeline-plan`.
2. Read the user's template (`python3 skills/timeline/tl_ops.py template`: working hours, what to record), this week (`tl_ops.py week`) and the open and recently completed reminders. A completed reminder is done, whatever another file says.
3. Check trips (`python3 skills/timeline/tl_travel.py show`) and settled matters (`python3 skills/timeline/tl_locks.py list`): neither gets new rows.

## 2. Planning

1. Plan inside the working hours of the template. Work back from deadlines; put the hardest work where the user is usually at their best.
2. Estimate from how long similar rows took, not from hope, and leave gaps.
3. Add only open rows (○). Never change a row the user wrote, and never plan over a fixed appointment.
4. Move or drop only rows that Tenth Legion itself planned and that no longer hold.

## 3. Writing

Use `python3 skills/timeline/tl_ops.py do add|move|drop` (see `skills/timeline/SKILL.md`), then read the week back. Report what was added, moved and dropped, one line each. Change nothing when the plan still holds, and say so.
