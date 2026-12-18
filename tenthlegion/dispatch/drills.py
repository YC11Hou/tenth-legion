# SPDX-License-Identifier: MIT
"""Drills of the notices other tools send Tenth Legion: `dispatch.py run... --drill`.

A tool that tells Tenth Legion something by dispatching a job (publish-mcp's daily login check: a lost Bilibili / X login
becomes a re-login job) can rehearse that path for real: the same command, the same gates (handed_brief), only the
last step differs. Nothing starts, nothing reaches the chat or the user; the notice is kept as one receipt line in
`<state>/drills.jsonl`, marked as a drill, so a drill proves the notice arrived. `dispatch.py drills [--last N]` reads them.
"""
from __future__ import annotations

import fcntl
import json
import sys
from datetime import datetime
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402

FILE = "drills.jsonl"
MARK = i18n.t("server.drills.mark")      # a receipt is marked with this word, in the interface language


def receive(state: Path, project: str, prompt: str, text: str, at: datetime) -> dict:
    """Keep one drill receipt; returns it."""
    state.mkdir(parents=True, exist_ok=True)
    r = {"at": at.strftime("%Y-%m-%d %H:%M:%S"), "mark": MARK, "project": project,
         "prompt": prompt.strip(), "brief_chars": len(text)}
    with open(state / FILE, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return r


def receipts(state: Path, last: int = 20) -> list:
    p = state / FILE
    if not p.exists():
        return []
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return rows[-last:]


def line(r: dict) -> str:
    return f"[{r['mark']}] {r['at']} local → {r['project']}: {r['prompt'][:200]}"
