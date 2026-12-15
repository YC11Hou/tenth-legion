# MAP.md - whole-disk map: where the user's things live (snapshot YYYY-MM-DD)

> Copy to `context/MAP.md` (not in git: it holds this machine's real paths and private directory names). Loaded every session.
> Asked "where is X / where was it done before" -> check this file first, then read the matching directory; not here -> `mdfind` the whole disk (several spellings, file name + content), and add a row here as soon as it is found.

## 1. Frequently asked "where is" (look here first)

| Question | Where |
|---|---|
| (Example) Moving home: set the date, buy plane tickets, pack | `~/<affairs directory>/<moving project>/` (the current trip is at the top level; when done, move it into `archive/`) |
| (example) Travel itinerary | `~/<errands dir>/<travel project>/<YYYY-MM-DD_destination>/` |
| (example) Bank statements | `~/<bills dir>/Statements/` |

## 2. This repository

1. Structure: `CLAUDE.md` section 2; who loads which context file: `context/README.md`; dispatch routing table: `tenthlegion/dispatch/projects.local.json`.

## 3. Code project directories

| Directory | What it is |
|---|---|
| `<project>` | one-line purpose |

## 4. Life-admin directories

| Directory | What it is |
|---|---|
| `<dir>` | one-line purpose + key files |

## 5. Other locations

1. What the Apple Notes folders, the Reminders list and each mailbox are for.

## 6. Maintenance

1. A new directory was created, or a "where is" answer found it missing here -> add a row in the same turn and update the snapshot date in the title.
2. One line holds only "what it is + key files"; details stay in that directory's own README / CLAUDE.md.
3. Directory renamed, archived or cancelled -> update the matching row, leave no stale path.
