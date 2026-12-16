---
name: goals
description: The user's goals for a period they define themselves. Use when they set, change, log or finish a goal, ask how their goals stand, or want to start the next period.
---

# Goals

The user decides everything: how long a period is, how many goals it holds, what counts as done. Ask for what is missing. Never suggest or fill in a value they did not give.

## 1. Read

`./tenthlegionctl module data goals` prints `setup`, `today` and the lists. A goal without `period` belongs to the current period; its progress is the sum of `amount` in `log` where `goal` is its `id`.

## 2. Set up

All answers at once, also when one changes:

`./tenthlegionctl module data goals setup length=N unit=day|week|month start=YYYY-MM-DD limit=any`, or `limit=some most=N` for a limit. The last day is counted from these.

## 3. Adding, logging, finishing

1. With `limit=some`, count the goals of the current period first. At the limit, say so and add nothing.
2. Add: `./tenthlegionctl module data goals add goals name="..." judge=hand`, or `judge=number target=N unit="..."`, or `judge=words words="..."`.
3. Change or remove: `... change goals ID name="..."`, `... remove goals ID`.
4. Progress: `... add log goal=ID amount=N day=YYYY-MM-DD` for a number, otherwise `note="..."`. A correction is a negative amount.
5. Done or not: `... change goals ID done=true` (or `done=false`). Only the user decides this; a goal judged by a number is done once the number is reached.

## 4. The next period

Only when the user asks, with the first day they name. The page does it in one go under "Next period", with the goals they carry over. Point them there.
