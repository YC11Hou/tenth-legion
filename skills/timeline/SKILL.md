---
name: timeline
description: Keep the user's time log and plan (one page a week, one section a day). Use when the user says what they start, finish, pause or plan.
---

# Timeline

## 1. Where it lives

1. On this Mac by default: one file a week in the data folder, `state/timeline/`. It works right after install and needs no app and no permission.
2. Optional: Apple Notes, one note a week in the folder named in `notes.timeline`. Only when the user chose it (`timeline.store` is `"notes"` in `config.local.json`).
3. The commands below are the same for both. Never edit a week file or a note by hand, and never switch the store unless the user asks: `python3 tenthlegion/core/onboard.py set timeline.store local` or `notes`, then `./tenthlegionctl restart`. Weeks already written stay where they are.

## 2. Commands

1. `python3 skills/timeline/tl_ops.py do ACTION name="..." [time=HH:MM] [date=YYYY-MM-DD]`: start, done, pause, add (a plan; `slot=HH:MM-HH:MM`), move (`slot=`), drop, log (`begin=` `end=`). `done` and `pause` also take `note="..."`.
2. `tl_ops.py day [DATE]` and `tl_ops.py week [DATE]` show the rows.
3. `tl_ops.py check` lists what is due; exit code 3 means nothing.
4. Writes are locked, checked against the current page and read back. "WRITE FAILED, note unchanged" means read again, then retry.

## 3. The user's template

`tl_ops.py template` prints what to record, the categories, whether a daily summary is wanted, and the working hours with the end of the day. Read it before writing a summary and before planning. It is kept under `timeline` in `config.local.json`; change a line with `python3 tenthlegion/core/onboard.py set timeline.record "..."` (also `timeline.categories`, `timeline.daily_summary`, `timeline.windows`), or in All settings on the page.

## 4. Rules

1. Take the time of the user's message as the start of what they say they are doing. Never guess a clock time.
2. Record facts in the user's words. Never invent a reason, and never mark something done that they did not say is done.
3. Never change rows the user wrote.

## 5. Heartbeat-driven closing duties

1. Run `python3 skills/timeline/tl_ops.py check` and handle each NEED line.
2. **summary**: read the day with `tl_ops.py section NOTE_ID "<day header>"`, then write one line with `tl_ops.py write-summary`: what got done, most important first, sorted by the template's categories when it has any, with the number of finished items in brackets. The review line is computed by the script.
3. **week-note**: `tl_ops.py create-week`.
4. Run `check` again; it must print SKIP.
