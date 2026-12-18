# SPDX-License-Identifier: MIT
"""Programs left running by a job or a test run that is over: ended, so their memory comes back.

Why: on with 6.1 of 7.2 GB swap in use, a test browser of a job that had ended 23 hours earlier,
page servers of a job gone for 20 hours and four test workers whose gate had died were all still alive. Measure: MB held
by processes of ended jobs (`strays.py` prints them, `--end` ends them).

What a job starts carries DISPATCH_JOB in its environment, and so do things that must stay: TenthLegion.app and Photos opened
by an agent, the shared automation Chrome, gpg's daemon. So a tag alone ends nothing. Ended is only what is an
interpreter or a test browser (PROGRAMS), and whose own program file or folder is a scratch place (SCRATCH), or which is
inline code, or a windowless browser on a throwaway profile (a Lighthouse Chrome stood for two days), and that for a reason:
 1. its job ended QUIET_SEC ago, no live job goes on in the same session, and the job has no open long-running watch; or
 2. it worked for a gate / test run (TENTHLEGION_GATE_HELD, TENTHLEGION_TESTRUN_HELD) whose process is gone, and nobody owns it.
Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

EVERY_SEC = 300
QUIET_SEC = 30 * 60
GRACE_SEC = 5.0
PROGRAMS = re.compile(r"(?:^|/)(?:python[\d.]*|node|bash|zsh|sh|chrome-headless-shell|headless_shell|ffmpeg|Playwright)$", re.I)
SCRATCH = ("/ms-playwright/", "/pw-browsers/", "/playwright/driver/", "/.claude/worktrees/", "/tests/private/", "/private/tmp/",
           "/private/var/folders/", "/var/folders/", "/scratchpad/")
HEADLESS = re.compile(r"\s--headless\b")                                             # a real Chrome too, when on a throwaway profile
PROFILE = re.compile(r"\s--user-data-dir=(?:/private)?/(?:tmp|var/folders)/")
JOB = re.compile(r"(?:^|\s)DISPATCH_JOB=(\S+)")
HELD = re.compile(r"(?:^|\s)TENTHLEGION_(?:GATE|TESTRUN)_HELD=(\d+)")
_LAST = [0.0]


def scan() -> dict:
    """pid -> {ppid, pgid, age, argv (no environment), job, held} of this user's processes."""
    def ps(*flags):
        out = subprocess.run(["ps", *flags, "-o", "pid=,ppid=,pgid=,etime=,command="], capture_output=True, text=True, errors="replace",
                             timeout=20).stdout
        return [f for f in (line.split(None, 4) for line in out.splitlines()) if len(f) == 5 and f[0].isdigit()]
    uid, plain = ["-U", str(os.getuid()), "-ww"], {}
    for pid, pp, pg, et, cmd in ps(*uid):
        plain[int(pid)] = {"ppid": int(pp), "pgid": int(pg), "age": seconds(et), "argv": cmd, "job": None, "held": None}
    for pid, _, _, _, cmd in ps("-E", *uid):
        row = plain.get(int(pid))
        if row and cmd.startswith(row["argv"]):
            env = cmd[len(row["argv"]):]
            job, held = JOB.findall(env), HELD.findall(env)
            row.update(job=job[-1] if job else None, held=int(held[-1]) if held else None)
    return plain


def seconds(etime) -> int:
    days, _, rest = etime.rpartition("-")
    n = 0
    for part in rest.split(":"):
        n = n * 60 + int(part)
    return n + int(days or 0) * 86400


def alive(pid) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def folder(pid) -> str:
    out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=20).stdout
    return next((line[1:] for line in out.splitlines() if line.startswith("n")), "")


def program(argv) -> str:
    """The executable of ARGV; a path with a blank in it (a Mac app) is cut there, so it is never one of PROGRAMS."""
    return argv.split(" ", 1)[0]


def scratch(pid, argv, cwd=folder) -> bool:
    """PID is an interpreter or a test browser at work in a scratch place or on inline code."""
    if HEADLESS.search(argv) and PROFILE.search(argv):
        return True
    exe, rest = program(argv), argv.split()[1:]
    if not PROGRAMS.search(exe) or "/mcps/" in argv or "dispatch/dispatch.py" in argv or "dispatch/waiter.py" in argv:
        return False
    script = next((a for a in rest if not a.startswith("-")), "")
    if any(s in exe or s in script for s in SCRATCH) or "-c" in rest[:4]:
        return True
    return not script.startswith("/") and any(s in cwd(pid) + "/" for s in SCRATCH)


def over(jobs, watches, now) -> set:
    """Ids of the jobs whose leftovers nobody waits for any more."""
    live = {j.get("session") for j in jobs if j["status"] in ("queued", "running")} - {None}
    watched = {w.get("job") for w in watches}
    out = set()
    for j in jobs:
        if j["status"] in ("queued", "running") or j["id"] in watched or j.get("session") in live or not j.get("finished"):
            continue
        try:
            ended = datetime.fromisoformat(j["finished"]).replace(tzinfo=j.get("tz")).timestamp()
        except ValueError:
            continue
        if now - ended >= QUIET_SEC:
            out.add(j["id"])
    return out


def find(table, ended, cwd=folder, running=alive) -> list:
    """Pids to end, children before their parents."""
    kids = {}
    for p, r in table.items():
        kids.setdefault(r["ppid"], []).append(p)
    roots = [p for p, r in table.items() if r["job"] in ended or (r["held"] and r["ppid"] == 1 and r["age"] >= 600 and not running(r["held"])
                                                                and (r["job"] is None or r["job"] in ended))]
    out, seen = [], {os.getpid(), os.getppid()}

    def down(p):
        if p in seen or p not in table:
            return
        seen.add(p)
        for k in kids.get(p, []):
            down(k)
        r = table[p]
        if (r["job"] is None or r["job"] in ended) and scratch(p, r["argv"], cwd):
            out.append(p)
    for p in roots:
        down(p)
    return out


def end(pids, table, grace=GRACE_SEC, again=scan) -> list:
    """TERM, then KILL what is still the same program after GRACE seconds; returns the pids that are gone."""
    for p in pids:
        for s in (signal.SIGTERM, signal.SIGCONT):
            try:
                os.kill(p, s)
            except OSError:
                pass
    stop = time.time() + grace
    while time.time() < stop and any(alive(p) for p in pids):
        time.sleep(0.2)
    left = [p for p in pids if alive(p)]
    now = again() if left else {}
    for p in left:
        if now.get(p, {}).get("argv") == table[p]["argv"]:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
    time.sleep(0.2 if left else 0)
    return [p for p in pids if not alive(p)]


def sweep(d, dry=False, now=None, log=None) -> list:
    """One round over the jobs of dispatch module D: [(pid, job or None, age in s, command)] of what was ended."""
    import longrun
    now = time.time() if now is None else now
    table = scan()
    tagged = {r["job"] for r in table.values() if r["job"]}
    jobs = [dict(j, tz=d.TZ) for j in d.job_index()]
    known = {j["id"] for j in jobs}
    ended = over(jobs, longrun.watches(d.STATE), now) & tagged & known
    pids = find(table, ended)
    gone = pids if dry else end(pids, table)
    rows = [(p, table[p]["job"], table[p]["age"], table[p]["argv"][:160]) for p in gone]
    for p, job, age, cmd in rows if log else []:
        log(f"strays: ended pid {p} left by {job or 'a dead test run'} ({age // 60} min old): {' '.join(cmd.split())[:120]}")
    return rows


def due(now=None) -> bool:
    """True once every EVERY_SEC (the governor asks each tick)."""
    now = time.time() if now is None else now
    if now - _LAST[0] < EVERY_SEC:
        return False
    _LAST[0] = now
    return True


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dispatch
    for row in sweep(dispatch, dry="--end" not in sys.argv):
        print(*row)
