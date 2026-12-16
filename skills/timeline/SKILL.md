---
name: timeline
description: Keep the user's time log in Apple Notes (one note a week, one section a day). Use when the user says what they start, finish, pause or plan.
---

# Timeline

## 1. Where it lives

The Notes folder named in `notes.timeline` of `tenthlegion/config.local.json`: one note per week, one section per day. Every action goes through the service layer; never type into the note by hand.

## 2. Commands

1. `python3 skills/timeline/tl_service.py --help` lists the actions (start, finish, pause, add, move) and views.
2. `python3 skills/timeline/tl_ops.py check` lists what is due; exit code 3 means nothing.
3. Writes are locked, checked against the current note and read back. "WRITE FAILED, note unchanged" means read again, then retry.

## 3. Rules

1. Take the time of the user's message as the start of what they say they are doing. Never guess a clock time.
2. Record facts in the user's words. Never invent a reason, and never mark something done that they did not say is done.
3. Never change rows the user wrote.

## 4. Heartbeat-driven closing duties

1. Run `python3 skills/timeline/tl_ops.py check` and handle each NEED line.
2. **summary**: read the day with `tl_ops.py section NOTE_ID "<day header>"`, then write one line with `tl_ops.py write-summary`: what got done, most important first, with the number of finished items in brackets. The review line is computed by the script.
3. **week-note**: `tl_ops.py create-week` (the first time it also makes the Notes folder).
4. Run `check` again; it must print SKIP.
