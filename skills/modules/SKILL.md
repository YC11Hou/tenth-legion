---
name: modules
description: Make or change one of the user's own modules, a page in the sidebar with its own data, assistant manual and timed steps. Use when the user wants a tracker, a log or a page of their own in the app, or asks to turn a module on or off.
---

# The user's own modules

Everything a module can be is in `docs/modules.md` (or `dev/public/overlay/docs/modules.md`, whichever exists). Read it first. Never edit a core file for a module.

## 1. Make one

1. Agree on what it holds: the lists, their fields and units, what the page shows. Ask for what is missing; do not put in targets, periods or rules the user did not name.
2. `./tenthlegionctl module new <id> "<Name>"` makes a working blank module and prints its folder. Write `module.json`, `page/` and `SKILL.md` there, in the user's language.
3. Declare only the permissions it needs. A page with data needs `data`, and `manual` for its own `SKILL.md`. Add `run` or `network` only if the user asked for something that cannot work without it.
4. `./tenthlegionctl module check <id>` until it says OK.

## 2. Turn it on

1. Show the user what `./tenthlegionctl module enable <id>` prints under "It may:".
2. Only after their yes: `./tenthlegionctl module enable <id> --yes`. The page then shows up by itself.
3. After a change to `module.json`, the manual or a program it is off until the user has agreed again, the same way.

## 3. Use one

`./tenthlegionctl module list` shows them. Each one that is on has its own manual in the skill list. Off: `./tenthlegionctl module disable <id>`; the data stays.
