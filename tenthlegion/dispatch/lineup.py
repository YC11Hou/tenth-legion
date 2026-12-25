# SPDX-License-Identifier: MIT
"""The order of the one line of waiting agents (governor.py 14), by the matter each job belongs to, not by when it was sent.

the line went by priority and age only, so a job one
requirement short of closing its matter waited behind new work. The order now:
 1. Ahead of all, as before: he waits on it at hand, never-freeze jobs, what he handed over himself, projects marked high.
 He waits on it at hand first, then what he handed over in the last half hour and is short or has not begun, the short one
 first (governor.hand, quick, fresh; M0195: mcps stood ninth behind urgent work from 01:00-10:33, c811, 15 min of work, behind work of hours), then the rest.
 2. The rest by stage of the matter: closing (nothing open, only checking left; or one requirement open with three
 made) -> half (something made, or this job has begun) -> new. AI Legion's own work stands half a stage lower.
 3. Waiting counts: a stage is worth STEP_S of it. The key is `created + stages x STEP_S`, a fixed moment, so nobody
 waits behind an endless flow of later arrivals and the order does not flap.
 4. One matter, one place: every further job of a matter stands one stage lower per job of it running or ahead of it.
 5. Initiative's unasked work last.
Stages come from the overseer's index.json (view.index keeps it), read again only when it changed; a job not in it yet is
found by the matter id in its dispatch reason, and without a matter it counts by itself. Only the order is decided here:
caps, room and freezes stay in governor.py. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from core import home as jvhome
from core import i18n, localtz

# Half of the jobs that were not urgent waited more than 6.5 h (18 jobs, 2026-12-15 to 12-17).
STEP_S = float(os.environ.get("DISPATCH_LINE_STEP_H") or 6) * 3600
CLOSING, HALF, NEW = range(3)
URGENT, HIGH, REST, IDLE = range(4)
MADE_MIN = 3                    # made beside the last open requirement, for a matter to count as closing
MATTER_RE = re.compile(r"^overseer (M\d+)\b")
_cache = {"sig": None, "rows": {}, "of": {}}


def _index() -> tuple:
    """({matter id: row}, {live job id: matter id}) of the overseer's index; the last good one while it is unreadable."""
    p = Path(os.environ.get("TENTHLEGION_OVERSEER_DIR") or jvhome.state() / "overseer") / "index.json"
    try:
        st = p.stat()
        sig = (str(p), st.st_mtime_ns, st.st_size)
        if sig != _cache["sig"]:
            rows = {r["id"]: r for r in json.loads(p.read_text(encoding="utf-8"))["rows"]}
            of = {j["id"]: i for i, r in rows.items() if not r.get("closed") for j in r.get("jobs") or []}   # a closed one keeps its chain
            _cache.update(sig=sig, rows=rows, of=of)
    except FileNotFoundError:
        return {}, {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return _cache["rows"], _cache["of"]


def _matter(job, rows, of):
    """The open matter JOB works on: its index row, {"id"} alone when the index does not show it yet, else None."""
    said = MATTER_RE.match((job.get("decision") or {}).get("why") or "")
    mid = of.get(job["id"]) or (said and said.group(1))
    row = rows.get(mid) or ({"id": mid} if mid else None)
    return None if row and row.get("closed") else row


def _counts(row) -> tuple:
    """(open, made) requirements; an index written before these were in it says only met / total."""
    made = row.get("made", row.get("met", 0))
    return row.get("open", row.get("total", 0) - made), made


def stage(job, row) -> int:
    """How near to closed the matter in ROW is, at least half when JOB itself has begun or goes on in a session."""
    left, made = _counts(row or {})
    if made and (not left or left == 1 and made >= MADE_MIN):
        return CLOSING
    return HALF if made or job.get("started") or (job.get("decision") or {}).get("kind") == "follow" else NEW


def _created(job) -> float:
    try:
        return datetime.fromisoformat(job["created"]).replace(tzinfo=localtz.STORE).timestamp()
    except (KeyError, TypeError, ValueError):
        return time.time()


def order(jobs, lead, held) -> dict:
    """{job id: {key, stage, kind, row, after, since}} of JOBS (live ones), smaller key first. LEAD(job) -> (not at hand,
 not pinned, tier); HELD(job) -> "line" (waits for room), "other" (waits for a job or the gate) or "" (running)."""
    rows, of = _index()
    out, groups = {}, {}
    for j in jobs:
        hand, pin, tier = lead(j)
        row, at = _matter(j, rows, of), _created(j)
        s = stage(j, row)
        kind = URGENT if tier <= 0 else HIGH if tier == 1 else IDLE if tier >= 4 else REST
        due = at + (s + (tier == 3 or bool(row and row.get("inner"))) / 2) * STEP_S
        out[j["id"]] = {"key": (hand, pin, kind, due, j["created"], j["id"]), "stage": s, "kind": kind, "row": row, "after": 0, "since": at}
        groups.setdefault(row["id"] if row else j["id"], []).append(j)
    for js in groups.values():
        running = sum(not held(j) for j in js)
        line = sorted((j for j in js if held(j)), key=lambda j: (held(j) != "line", out[j["id"]]["key"]))
        for n, j in enumerate(line, running):
            e = out[j["id"]]
            e["after"], k = n, e["key"]
            e["key"] = k[:3] + (k[3] + n * STEP_S,) + k[4:]
    return out


def why(e, now=None) -> str:
    """Why a job stands where it does, in words: its class or stage, the matter, how long ago it was sent, the jobs of it before this one."""
    hand, pin = e["key"][:2]
    row, (left, _) = e["row"] or {}, _counts(e["row"] or {})
    name = " ".join(x for x in (row.get("id"), row.get("title")) if x) or i18n.t("server.line.no_matter")
    by_stage = {CLOSING: "closing" if left else "verify", HALF: "half", NEW: "new"}[e["stage"]]
    what = "hand" if not hand else "pinned" if not pin else {URGENT: "urgent", HIGH: "high", IDLE: "idle"}.get(e["kind"], by_stage)
    hours = max(0.0, ((time.time() if now is None else now) - e["since"]) / 3600)
    return i18n.t(f"server.line.{what}", name=name, n=left) + i18n.t("server.line.sent", hours=f"{hours:.1f}") \
        + (i18n.t("server.line.after", n=e["after"]) if e["after"] else "")
