# SPDX-License-Identifier: MIT
"""Slash commands offered by the web composer: exactly the set Discord registers, from the same two sources.

 built-ins -> channels.SLASH_COMMANDS (+ /restart's compact choice, channels.RESTART_MODE_DESC)
 skills -> channels.registered_skills(channels.skill_commands(workspace))

Skills are re-read only when a SKILL.md is added, removed or edited (mtime signature), so a new skill shows up
on the next palette open without a restart, while Discord still picks it up at its next start.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import channels  # noqa: E402

_lock = threading.Lock()
_cache: dict = {"sig": None, "items": []}


def _signature(workspace: Path) -> tuple:
    files = sorted(workspace.glob("skills/*/SKILL.md")) + sorted(Path.home().glob(".claude/skills/*/SKILL.md"))
    out = []
    for f in files:
        try:
            out.append((str(f), f.stat().st_mtime_ns))
        except OSError:
            continue
    return tuple(out)


def listing(workspace) -> list[dict]:
    """[{name, desc, kind: builtin|skill, arg, options}] in Discord's registration order."""
    workspace = Path(workspace).expanduser()
    sig = _signature(workspace)
    with _lock:
        if _cache["sig"] == sig:
            return _cache["items"]
        items = [{"name": name, "desc": desc, "kind": "builtin",
                  "arg": channels.RESTART_MODE_DESC if name == "restart" else "",
                  "options": ["compact"] if name == "restart" else []}
                 for name, desc in channels.SLASH_COMMANDS]
        items += [{"name": name, "desc": desc, "kind": "skill", "arg": channels.SKILL_ARG_DESC, "options": []}
                  for name, desc in channels.registered_skills(channels.skill_commands(workspace))]
        _cache.update(sig=sig, items=items)
        return items
