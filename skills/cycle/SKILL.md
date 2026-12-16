---
name: cycle
description: Three-day goal cycles in Apple Notes: status, evidence, settling and opening the next one. Use when the user talks about goals or a cycle is due.
---

# Cycle

## 1. What a cycle is

Three days (Monday to Wednesday or Thursday to Saturday) with up to three goals, settled on the last day, kept in the Notes folder named in `notes.cycle` of the config (default "Cycle").

## 2. Commands

`python3 skills/cycle/cycle_service.py` with `start --goal "NAME | what counts as done"` (the very first cycle, with the goals the user names; it makes the folder), `status`, `check`, `evidence --cycle N`, `settle --cycle N --goal "goal=pass|fail|note"`, `create-next`. Writes are read back.

## 3. Automatic settle and create-next

1. `check`: exit code 3 means nothing is due.
2. **settle**: read the rules note in that folder, then `evidence`. The numbers are evidence, not the verdict: judge each goal by the rules and give one line of reason. Leave out `--conclusion`; for a missed goal the script looks for a substitute, then this month's exemption, then records a fail.
3. **create-next**: opens the next cycle with the same goals; the user can change them until the end of the next day.
4. Run `check` again and report each goal with its reason.
