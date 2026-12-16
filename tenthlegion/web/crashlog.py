#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Crash and abnormal-exit reports from the native apps.

The iPhone app keeps a run record (start, every foreground / background switch, its bundle path) and a crash file its
signal / exception handlers write (LinkKit ExitLog.swift); MetricKit adds Apple's own diagnostics. On the next launch
anything unclean is POSTed to /api/client/crash (through the relay or the Funnel) and lands here:
 state/crash/reports/<record date>/<HHMMSS>-<kind>.json the report as sent, plus `cause` and matching phone actions
 state/crash/reports.jsonl one index line per report
Kinds: crash (signal / uncaught exception, with stack), metrickit (Apple's crash / hang diagnostic), reinstalled (a new
build replaced the running app), exit-fg (ended while in front without a crash: killed by a devicectl launch / install,
the watchdog or memory), exit-bg (reclaimed in the background, normal iOS). The cause names an agent's phone action
(dispatch/phoneguard.py ledger) around the exit when there is one.
CLI: crashlog.py list [--hours N] | show <file>. Python 3.9 compatible, stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402 record clock (config record_timezone)
STORE_TZ = localtz.STORE
KINDS = ("crash", "metrickit", "reinstalled", "exit-fg", "exit-bg")
MAX_BYTES = 2 << 20


def root() -> Path:
    return Path(os.environ.get("TENTHLEGION_CRASH_DIR") or jvhome.state("crash"))


def phone_actions(since: float, until: float) -> list:
    sys.path.insert(0, str(TENTHLEGION / "dispatch"))
    try:
        import phoneguard
        return phoneguard.actions(since, until)
    except Exception:
        return []


def cause(rep: dict) -> str:
    """One Chinese line: why the app went away."""
    kind = rep.get("kind")
    acts = rep.get("phone_actions") or []
    if kind == "crash":
        what = (rep.get("exception") or {}).get("name") or rep.get("signal") or "?"
        return i18n.t("server.crashlog.crash", what=what) + (i18n.t("server.crashlog.crash_reason", reason=(rep.get('exception') or {}).get('reason')) if (rep.get("exception") or {}).get("reason") else "")
    if kind == "metrickit":
        return i18n.t("server.crashlog.metrickit") + str(rep.get("summary") or i18n.t("server.crashlog.metrickit_see"))
    if acts:
        a = acts[-1]
        return i18n.t("server.crashlog.phone_action", v1=a.get('job') or '?', v3=a.get('command', '')[:120])
    if kind == "reinstalled":
        return i18n.t("server.crashlog.reinstalled")
    if kind == "exit-fg":
        return i18n.t("server.crashlog.exit_fg")
    return i18n.t("server.crashlog.exit_bg")


def save(rep: dict, received: float = None) -> dict:
    """Store one report; returns the index line written."""
    received = time.time() if received is None else received
    kind = rep.get("kind") if rep.get("kind") in KINDS else "exit-fg"
    rep = dict(rep, kind=kind, received=received)
    run = rep.get("run") or {}
    last = float(run.get("last") or run.get("start") or received - 600)
    rep["phone_actions"] = phone_actions(last - 120, float(rep.get("detected") or received) + 5)
    rep["cause"] = cause(rep)
    stamp = datetime.fromtimestamp(received, STORE_TZ)
    day = root() / "reports" / stamp.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"{stamp.strftime('%H%M%S')}-{kind}-{int(received * 1000) % 1000:03d}.json"
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    line = {"received": round(received, 3), "kind": kind, "cause": rep["cause"], "app": rep.get("app"),
            "device": rep.get("model"), "exit_at": run.get("last"), "file": str(path.relative_to(root()))}
    with (root() / "reports.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line


def accept(body) -> tuple:
    """(index line, None) or (None, error) for one POSTed body (a report or a list of reports)."""
    reps = body if isinstance(body, list) else [body]
    if not reps or not all(isinstance(r, dict) for r in reps) or len(json.dumps(body)) > MAX_BYTES:
        return None, "bad report"
    lines = [save(r) for r in reps[:20]]
    return lines, None


def rows(hours: float = 48) -> list:
    out, cut = [], time.time() - hours * 3600
    try:
        for raw in (root() / "reports.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            if float(r.get("received") or 0) >= cut:
                out.append(r)
    except OSError:
        pass
    return out


def local(ts) -> str:
    sys.path.insert(0, str(TENTHLEGION))
    try:
        from core import localtz
        dt = datetime.fromtimestamp(float(ts), localtz.zone())
        return dt.strftime("%m/%d %H:%M:%S ") + localtz.abbr(dt)
    except Exception:
        return datetime.fromtimestamp(float(ts), STORE_TZ).strftime("%m/%d %H:%M:%S ") + localtz.STORE_ABBR


def main(argv) -> int:
    if argv[:1] == ["list"]:
        hours = float(argv[argv.index("--hours") + 1]) if "--hours" in argv else 48
        for r in rows(hours):
            when = local(r["exit_at"]) if r.get("exit_at") else local(r["received"])
            print(f"{when}  {r['kind']:<11} {r.get('app') or '?':<12} {r['cause']}  [{r['file']}]")
        return 0
    if argv[:1] == ["show"] and len(argv) > 1:
        p = Path(argv[1])
        p = p if p.is_absolute() else root() / p
        print(p.read_text(encoding="utf-8"))
        return 0
    print(re.sub(r"\n\s*", "\n", "usage: crashlog.py list [--hours N] | show <file>"), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
