# SPDX-License-Identifier: MIT
"""Nightly full benchmark run: commit / push gates run only the benchmarks a change touches (tests/affected.py), so
once a day the service runs the whole suite (tests/run.py, in parallel) and pushes failures to the chat.

Two passes a day, service time zone (config.local.json `nightly_tests`):
1. night (`at`..`until`, default 03:00-06:00): every benchmark except the loud ones;
2. day (`day_at`..`day_until`, default 08:30-12:00): the loud ones (`loud`, default ["16"]: real speech made with
 `say`, Whisper, the live Doubao service), never at night while the user sleeps.
A pass whose window the service missed is skipped that day. Each pass is a detached process (survives a service
restart) logging to tests/private/logs/nightly-<time>.log; state in state/nightly_tests.json. A failure is reported
once, after quiet hours end; a green pass only logs a line. A failed night is followed, still inside its window, by the
search for the commit that broke each benchmark and one repair job per such commit (core/nightfix.py); the report waits for it.
"""
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

from . import i18n, localtz, nightfix
from .config import STATE_DIR, WORKSPACE, log, read_json, write_json
from .heartbeat import broadcast

STATE_FILE = STATE_DIR / "nightly_tests.json"
LOG_DIR = WORKSPACE / "tests" / "private" / "logs"
TESTS = WORKSPACE / "tests"
DEFAULTS = {"enabled": True, "at": "03:00", "until": "06:00", "day_at": "08:30", "day_until": "12:00", "loud": ["16"]}


def alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)     # our own child: reap it once it ends
    except ChildProcessError:
        return True


def outcome(text):
    """(passed, failed names, failing check lines) from a tests/run.py log, or None while it has no summary."""
    if "======== summary" not in text:
        return (True, [], []) if "ALL PASS (only quiet-hours skips)" in text else None
    tail = text.split("======== summary", 1)[1]
    failed = re.findall(r"^FAIL\s+(\S+)", tail, re.M)
    lines = [l for l in text.splitlines() if l.startswith(("FAIL ", "DIFF "))][:8]
    return not failed, failed, lines


def benchmarks():
    return sorted((p.name.split("-", 1)[0] for p in TESTS.iterdir() if p.is_dir() and p.name[:1].isdigit()
                   and (p / "run.py").exists()), key=int)


class Nightly(threading.Thread):
    tz = property(lambda self: localtz.zone())   # the user's local zone, read live (core/localtz.py)

    def __init__(self, cfg, channels, every=60):
        super().__init__(name="nightly-tests", daemon=True)
        self.cfg, self.channels, self.every = cfg, channels, every
        self.conf = {**DEFAULTS, **(cfg.get("nightly_tests") or {})}

    def run(self):
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("nightly tests tick failed")
            time.sleep(self.every)

    def quiet(self, now):
        start, end = self.cfg.get("heartbeat", {}).get("quiet_hours", [0, 6])
        return start <= now.hour <= end

    def passes(self):
        """(name, window start, window end, benchmark keys) of each daily pass."""
        loud = [str(k) for k in self.conf.get("loud") or []]
        keys = benchmarks()
        out = [("night", self.conf["at"], self.conf["until"], [k for k in keys if k not in loud])]
        if [k for k in keys if k in loud]:
            out.append(("day", self.conf["day_at"], self.conf["day_until"], [k for k in keys if k in loud]))
        return out

    def tick(self, now=None):
        now = now or datetime.now(self.tz)
        state = read_json(STATE_FILE, {})
        if "pid" in state:                       # the one-pass format of the first version
            state = {"night": state}
        for name, start, end, keys in self.passes():
            st = state.get(name) or {}
            st = self.follow(st, now, state, end)
            today = now.strftime("%Y-%m-%d")
            if self.conf.get("enabled") and keys and st.get("date") != today and start <= now.strftime("%H:%M") < end \
                    and (st.get("finished") or not st.get("pid")):
                st = self.start_run(name, keys, today, now)
            state[name] = st
        write_json(STATE_FILE, state)

    def follow(self, st, now, state=None, end="00:00"):
        """Close a finished pass, look for what broke it, and report its failure once (outside quiet hours)."""
        state = {} if state is None else state
        if st.get("pid") and not st.get("finished"):
            text = (WORKSPACE / st["log"]).read_text(errors="replace") if (WORKSPACE / st["log"]).exists() else ""
            res = outcome(text)
            if res is None and alive(st["pid"]):
                return st
            ok, failed, lines = res if res else (False, ["(the run ended without a summary)"], [])
            st.update(finished=now.isoformat(timespec="seconds"), ok=ok, failed=failed, lines=lines)
            log.info("nightly tests %s %s: %s", st.get("pass"), st["date"], "all green" if ok else f"failed {failed}")
            until = now.replace(hour=int(end[:2]), minute=int(end[3:]), second=0, microsecond=0)
            try:
                nightfix.closed(state, st, text, WORKSPACE, until.timestamp())
            except Exception:                    # the pass stays closed and is reported without it
                log.exception("nightly tests: the search for the breaking commit did not start")
        if nightfix.collect(state, st, WORKSPACE, alive):
            return st
        if st.get("finished") and not st.get("ok") and not st.get("reported") and not self.quiet(now):
            what = i18n.t("server.nightly.night") if st.get("pass", "night") == "night" else i18n.t("server.nightly.voice")
            text = (i18n.t("server.nightly.failed", what=what, date=st['date'], n=len(st['failed']),
                           list=i18n.t("server.backlog.list_sep").join(st['failed']))
                    + "".join(f"  {l[:200]}\n" for l in st.get("lines", []))
                    + nightfix.report(st)
                    + i18n.t("server.nightly.log", log=st['log']))
            broadcast([c for c in self.channels if c.name != "web"] or self.channels, text)
            st["reported"] = now.isoformat(timespec="seconds")
        return st

    def start_run(self, name, keys, today, now):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            head = nightfix.git(WORKSPACE, "rev-parse", "HEAD")
        except Exception:                        # no head: the pass runs, only the search after a failure is off
            head = ""
        logf = LOG_DIR / f"nightly-{name}-{now.strftime('%Y%m%d-%H%M')}.log"
        with open(logf, "w") as out:
            p = subprocess.Popen([nightfix.PY, str(TESTS / "run.py"), *keys], cwd=str(WORKSPACE),
                                 stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        log.info("nightly tests %s started: pid %s, %s, log %s", name, p.pid, " ".join(keys), logf)
        return {"pass": name, "date": today, "pid": p.pid, "keys": keys, "started": now.isoformat(timespec="seconds"),
                "log": str(logf.relative_to(WORKSPACE)), "head": head}
