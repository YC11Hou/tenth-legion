# SPDX-License-Identifier: MIT
"""What the phone was sent of the agents and what its drawer showed (the user his phone kept saying none
was running, and no log could say what it had on screen).

<state>/agentlist/<day>.jsonl, one object a line, days by the record clock, KEEP_DAYS of them:
 sent a list left for a phone: device, via (chat | jobs | event), n rows live, doing, agents [[id, phase]]
 shown the drawer's Agent group read off its own elements (static/js/phone.js `receipt`): device, shown_at, open, front,
 head numbers, agents [[id, state]], note (none | loading | lost | stale) + its words; beside it, read as it came in:
 server [[id, phase]] and procs {id: state of the agent's claude process, "" without one}
Only ids, states and the fixed note lines: no task text, no chat, no place. Compared by tools/agentlist_check.py.
"""
import datetime
import json
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402

log = logging.getLogger("tenthlegion.agentlog")
KEEP_DAYS, MAX_ROWS, MAX_ITEMS = 14, 200, 20
JOB_ID = re.compile(r"J[0-9A-Za-z-]{1,40}")
PHASES, NOTES = ("doing", "paused", "queued"), ("none", "loading", "lost", "stale")


def live(rows) -> list:
    """[[id, phase]] of the rows the drawer lists (js/jobs.js `listed`: begun, by jobs.py `phase`), in the panel's order."""
    return [[r["id"], r.get("phase") or "doing"] for r in rows
            if r.get("status") in ("running", "queued") and r.get("phase") != "queued" and r.get("kind") not in ("pending", "standing", "scheduled")]


def receipt(raw, now) -> dict:
    """One receipt of the page with only the known fields kept, or None. `ago` is the phone's own measure, so its clock does not matter."""
    if not isinstance(raw, dict) or not isinstance(raw.get("agents"), list):
        return None
    num = lambda v, top: min(max(v, 0), top) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else 0
    ago, note = num(raw.get("ago"), 7 * 86400e3) / 1000, raw.get("note")
    return {"shown_at": stamp(now - ago), "ago": round(ago, 1), "open": raw.get("open") is True, "front": raw.get("front") is True,
            "head": [int(num(x, 9999)) for x in raw.get("head") or [] if isinstance(x, int)][:3] if isinstance(raw.get("head"), list) else [],
            "agents": [[a[0], a[1]] for a in raw["agents"][:MAX_ROWS] if isinstance(a, list) and len(a) == 2 and isinstance(a[0], str) and JOB_ID.fullmatch(a[0]) and a[1] in PHASES],
            "note": note if note in NOTES else "", "words": str(raw.get("words") or "")[:40] if note in NOTES else ""}


def stamp(t) -> str:
    return datetime.datetime.fromtimestamp(t, localtz.STORE).isoformat(timespec="milliseconds")


def processes(records) -> dict:
    """{job id: ps state of its claude process ("T" stopped), "" when there is none}."""
    pids = {r["id"]: r.get("claude_pid") for r in records}
    ask = ",".join(str(p) for p in pids.values() if p)
    out = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ask], capture_output=True, text=True, timeout=10).stdout if ask else ""
    stat = dict(line.split()[:2] for line in out.splitlines() if len(line.split()) > 1)
    return {j: stat.get(str(p), "") for j, p in pids.items()}


class AgentLog:
    """Files only; every method blocks, the server runs them in its background pool."""

    def __init__(self, root):
        self.dir, self.lock, self.day = Path(root) / "agentlist", threading.Lock(), ""

    def write(self, lines) -> None:
        try:
            with self.lock:
                self.dir.mkdir(parents=True, exist_ok=True)
                day = stamp(time.time())[:10]
                with open(self.dir / f"{day}.jsonl", "a", encoding="utf-8") as f:
                    f.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines))
                if day != self.day:
                    self.day = day
                    for old in sorted(self.dir.glob("*.jsonl"))[:-KEEP_DAYS]:
                        old.unlink()
        except OSError as e:
            log.warning("agent list log: %s", e)

    def sent(self, device, via, agents, at) -> None:
        self.write([{"kind": "sent", "at": stamp(at), "device": device, "via": via, "n": len(agents),
                     "doing": sum(p == "doing" for _, p in agents), "agents": agents}])

    def shown(self, device, items, at, rows, named) -> int:
        """Keep the receipts in ITEMS (ROWS = the panel as it came in, None if unreadable; NAMED(ids) = their records); how many were kept."""
        got = [r for r in (receipt(x, at) for x in items[:MAX_ITEMS]) if r]
        if not got:
            return 0
        server, procs = None if rows is None else live(rows), {}
        try:
            procs = processes(named([j for j, _ in server or []]))
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("agent list receipt without the processes: %s", e)
        self.write([{"kind": "shown", "at": stamp(at), "device": device, **r, "server": server, "procs": procs} for r in got])
        return len(got)
