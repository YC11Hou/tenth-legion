---
name: preferences
description: Turn what the user says into standing preferences that every plan and agent follows. Use when a message states how they want things done from now on, or corrects something.
---

# Preferences

## 1. What counts

1. A lasting inclination ("from now on", "always", "never", a correction that would apply next time) is a preference.
2. A one-off wish is not. Do it, and do not store it.
3. Do not stretch their words: store what was said, with the quote.

## 2. Commands

1. `python3 skills/preferences/pref_service.py list` shows the active ones.
2. `add --category priority|gating|scope|habits --rule "..." --quote "..." --scope <scope>` stores one; `--supersedes P3` when it replaces an older one.
3. `edit ID`, `retire ID --reason "..."`.

`context/PREFERENCES.md` is generated from the store; never edit it by hand. Tell the user in one line what was stored.
