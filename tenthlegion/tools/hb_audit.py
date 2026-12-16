#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Token-free efficiency audit of heartbeat runs, used as a heartbeat `precheck`.

Reads tenthlegion.log (step, session id, turns, cost, duration) and each run's Claude transcript
(slow or failing tool calls), writes state/hb_audit_report.md, and decides whether a fixer
run is worth its tokens.

Usage:
 hb_audit.py check [--every-days 3] [--window-days 3] exit 0 = due AND anomalies found (start the fixer)
 exit 1 = not due, or due but healthy (no tokens spent)
 hb_audit.py report [--window-days 3] always write + print the report, never touches the schedule
 hb_audit.py done stamp the audit as finished (the fixer calls this last)
"""
import argparse
import json
import re
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # tenthlegion/
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
from core import home as jvhome  # noqa: E402 (the data root)
LOG = jvhome.own_state("logs", "tenthlegion.log")
STATE = jvhome.own_state("hb_audit.json")
REPORT = jvhome.own_state("hb_audit_report.md")
PROJECTS = Path.home() / ".claude" / "projects"

SLOW_CALL_S = 20
COST_RATIO = 1.6
DUR_RATIO = 2.5
MIN_EXCESS_USD = 0.5

START = re.compile(r"^(\S+ \S+),\d+ INFO heartbeat claude start cwd=(\S+) resume=\S+ session=(\S+) prompt='([^\\']*)")
DONE = re.compile(r"^(\S+ \S+),\d+ INFO heartbeat claude done rc=(\S+) turns=(\S+) cost=(\S+) dur=(\d+)ms")
TIMEOUT = re.compile(r"^(\S+ \S+),\d+ ERROR heartbeat claude timed out")


def parse_log(since):
    # Heartbeat steps run sequentially on one thread, so a done/timeout line closes the latest start.
    runs, open_run = [], None
    for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        m = START.match(line)
        if m:
            ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            head = m.group(4).strip()
            step = "heartbeat-md" if "HEARTBEAT.md" in head[:60] else (head.split()[0][:40] if head.startswith("/") else head[:24] or "?")
            open_run = {"ts": ts, "cwd": m.group(2), "session": m.group(3), "step": step}
            continue
        if open_run is None:
            continue
        m = DONE.match(line)
        if m:
            open_run.update(rc=m.group(2), turns=int(m.group(3)) if m.group(3).isdigit() else 0,
                            cost=float(m.group(4)) if m.group(4) not in ("None", "") else 0.0,
                            dur=int(m.group(5)) / 1000, timed_out=False)
        elif TIMEOUT.match(line):
            open_run.update(rc="timeout", turns=0, cost=0.0, dur=0.0, timed_out=True)
        else:
            continue
        if open_run["ts"] >= since:
            runs.append(open_run)
        open_run = None
    return runs


def transcript_findings(run):
    # Pair each tool_use with its tool_result by id; wall time between them is the call's latency.
    path = PROJECTS / re.sub(r"[^A-Za-z0-9]", "-", run["cwd"]) / f"{run['session']}.jsonl"
    slow, errors, pending = [], 0, {}
    if not path.exists():
        return slow, errors
    for line in path.open(encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        content = (d.get("message") or {}).get("content")
        if not isinstance(content, list) or not d.get("timestamp"):
            continue
        ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00"))
        for b in content:
            if b.get("type") == "tool_use":
                i = b.get("input") or {}
                cmd = i.get("command") or i.get("file_path") or json.dumps(i, ensure_ascii=False)
                pending[b["id"]] = (ts, b.get("name", "?"), " ".join(str(cmd).split())[:160])
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                t0, name, cmd = pending.pop(b["tool_use_id"])
                secs = (ts - t0).total_seconds()
                if b.get("is_error"):
                    errors += 1
                if secs >= SLOW_CALL_S:
                    slow.append((secs, name, cmd))
    return sorted(slow, reverse=True), errors


def build_report(window_days):
    since = datetime.now() - timedelta(days=window_days)
    runs = parse_log(since)
    by_step = {}
    for r in runs:
        by_step.setdefault(r["step"], []).append(r)
    lines = [f"# Heartbeat efficiency audit — last {window_days} day(s), {len(runs)} run(s)", ""]
    anomalies = 0
    for step, rs in sorted(by_step.items()):
        costs = [r["cost"] for r in rs if r["cost"]]
        durs = [r["dur"] for r in rs if r["dur"]]
        med_c = statistics.median(costs) if costs else 0.0
        med_d = statistics.median(durs) if durs else 0.0
        lines.append(f"## {step} — {len(rs)} runs | cost median ${med_c:.2f}, total ${sum(costs):.2f} | "
                     f"duration median {med_d:.0f}s | turns median {statistics.median([r['turns'] for r in rs]):.0f}")
        flagged = []
        for r in rs:
            why = []
            if r["timed_out"]:
                why.append("timed out")
            if med_c and r["cost"] > COST_RATIO * med_c and r["cost"] - med_c > MIN_EXCESS_USD:
                why.append(f"cost ${r['cost']:.2f} = {r['cost'] / med_c:.1f}x median")
            if med_d and r["dur"] > DUR_RATIO * med_d and r["dur"] > 120:
                why.append(f"duration {r['dur']:.0f}s = {r['dur'] / med_d:.1f}x median")
            slow, errors = transcript_findings(r)
            if slow:
                why.append(f"{len(slow)} tool call(s) >= {SLOW_CALL_S}s, {sum(s[0] for s in slow):.0f}s total")
            if errors >= 3:
                why.append(f"{errors} failed tool calls")
            if why:
                flagged.append((r, why, slow))
        anomalies += len(flagged)
        if not flagged:
            lines.append("- healthy")
        for r, why, slow in flagged[-8:]:
            lines.append(f"- {r['ts']:%m-%d %H:%M} session `{r['session']}` ({r['turns']} turns, ${r['cost']:.2f}, {r['dur']:.0f}s): " + "; ".join(why))
            for secs, name, cmd in slow[:4]:
                lines.append(f"    - {secs:.0f}s {name}: `{cmd}`")
        lines.append("")
    lines.append(f"ANOMALIES: {anomalies}")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return anomalies, "\n".join(lines)


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def stamp(note):
    STATE.write_text(json.dumps({"last_audit": datetime.now().isoformat(timespec="seconds"), "note": note}), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check", "report", "done"])
    ap.add_argument("--every-days", type=float, default=3)
    ap.add_argument("--window-days", type=float, default=3)
    a = ap.parse_args()

    if a.mode == "done":
        stamp("fixer finished")
        return 0
    if a.mode == "report":
        print(build_report(a.window_days)[1])
        return 0
    last = load_state().get("last_audit")
    if last and datetime.now() - datetime.fromisoformat(last) < timedelta(days=a.every_days):
        return 1
    anomalies, _ = build_report(a.window_days)
    if anomalies == 0:
        stamp("healthy, no fixer needed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
