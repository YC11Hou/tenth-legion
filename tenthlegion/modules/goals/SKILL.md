---
name: goals
description: The user's goals for a period they define themselves, moved on by what they finish in their Timeline. Use when they set, change, log or finish a goal, ask how their goals stand or what counted, want to close a period or start the next one, or ask about an earlier one.
---

# Goals

The user decides everything: how long a period is, how many goals it holds, what counts as done. Ask for what is missing. Never suggest or fill in a value they did not give.

## 1. Read

`./tenthlegionctl module data goals` prints `setup`, `today`, the lists and `view`. Answer from `view`, do not count yourself:

1. `period`: `number`, first and last day, `day` of `days`, `state` (`waiting`, `running`, `over`).
2. `goals`: `value` of `target`, `met`, `rows` (the Timeline entries that counted, or `out` when the user took one out) and `log` (what was logged by hand). Name the entries when the user asks why.
3. `earlier`: the closed periods, newest first, each goal with its result and what counted then.

## 2. Set up

One sentence from the user is enough ("two weeks, at most four goals"). Ask only for what it leaves open: the length, a limit or none. The first day is today unless they name another. All answers at once, also when one changes:

`./tenthlegionctl module data goals setup length=N unit=day|week|month start=YYYY-MM-DD limit=any`, or `limit=some most=N`.

## 3. Goals

1. When `view.full` is true the user's own limit is reached: say so and add nothing.
2. Add: `./tenthlegionctl module data goals add goals name="..."` with one way to judge it:
 1. `judge=days target=N match="word, word"`: on how many days it was done;
 2. `judge=hours target=N match="..."` or `judge=times target=N match="..."`;
 3. `judge=number target=N unit="..."`: a number the user logs;
 4. `judge=words words="..."` or `judge=hand`: the user says when it is done.
3. `match` holds the words the user writes in the Timeline for it, with commas between. Finished entries with one of them count by themselves. Look at the Timeline for the words they really use.
4. Change or remove: `... change goals ID name="..."`, `... remove goals ID`.
5. Done or not, for `words` and `hand`: `... change goals ID done=true`. Only the user decides this.

## 4. What counts

1. Do not log what is in the Timeline already; it counts by itself.
2. By hand: `... add log goal=ID amount=N day=YYYY-MM-DD note="..."`. Days and times take `note` and `day`. A correction is a negative amount. Only days of the period count; `outside` marks the others.
3. An entry that should not count: `... add out goal=ID day=YYYY-MM-DD name="the entry's name"`. Count it again: `... remove out ITEM` with the `out` id from `rows`.

## 5. The end of a period

When `state` is `over`, or the user wants to end it early: show each goal with its result and what counted, and ask what is wrong and which goals go on. Then, in one go:

`./tenthlegionctl module data goals do close period=NUMBER next=YYYY-MM-DD reached=ID,ID carry=ID,ID`

`next` is the first day of the next period (`view.next` unless they name another), `reached` the goals they call reached (leave it out to keep the results as they are), `carry` the goals that go on. Never close a period by yourself.
