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
Dispatched work goes first: a pass neither starts nor goes on while a job waits for room (`yields`);
one that runs is ended, not paused, and what it had not finished is run again once there is room, inside its window.
The simulators (33) go first and alone, when there is room for them (`order`): beside the others there never was. A pass the
guard took away (batchguard.ended) did not fail: what it left is run again and costs no try.
"""
import fcntl
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime

from . import batchguard, i18n, localtz, nightfix, outlet
from .config import STATE_DIR, WORKSPACE, log, read_json, write_json
from .heartbeat import broadcast

STATE_FILE = STATE_DIR / "nightly_tests.json"
LOG_DIR = WORKSPACE / "tests" / "private" / "logs"
TESTS = WORKSPACE / "tests"
DEFAULTS = {"enabled": True, "at": "03:00", "until": "06:00", "day_at": "08:30", "day_until": "12:00", "loud": ["16"]}


RUN_DIR = re.compile(r"\(log (\S+)/[^/\s]+\.log\)")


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


RETRIES = 3                     # re-runs of groups that left no result, per pass and night
NATIVE = {"33"}                 # simulator benchmarks: re-run only once runlock.native_hold says there is room
NATIVE_LOOK_S = 60              # how often the room for them is looked at: at night it comes and goes within minutes (12/23: 4.9 to 3.3 GB)
SETTLE_S = 10 * 60              # after a start of the service the jobs held over it go first (the day pass took 2.7 GB in the first second)
SILENT_S = 1800                 # no line from any of its benchmarks this long: hung (one was, 4.4 GB held for three hours)
LATE_S = 1800                   # and a pass still running this long after its window is ended: he is up
END_S = 10                      # a pass told to end sweeps its own benchmarks within this, else it is killed
WAITED_S = 60                   # a job in the line this long ends a pass that runs
NATIVE_WAIT_S = 10 * 60          # the night begins with them alone: this long is waited for their room, then the others go (12/28: 0.05 GB short)
NATIVE_WAITED_S = 5 * 60        # beside the simulators alone a job counts as waiting only this late: their own start holds it for up to 130 s 
CALM_LOAD, CALM_S = 0.3, 5 * 60    # x cores: their start adds 1.25 (4.1 -> 16.7 on ten), the red line is 1.6; so long is waited for that, no longer
STOOD_S = 10 * 60               # a job of his that got no room this long with no test of ours running is not waiting for ours 
NATIVE_LEFT_S = 45 * 60         # a re-run with the simulators (33) starts only this long before the window ends: never into his morning


def benchmarks():
    return sorted((p.name.split("-", 1)[0] for p in TESTS.iterdir() if p.is_dir() and p.name[:1].isdigit()
                   and (p / "run.py").exists()), key=int)


class Nightly(threading.Thread):
    tz = property(lambda self: localtz.zone())   # the user's local zone, read live (core/localtz.py)

    def __init__(self, cfg, channels, every=60):
        super().__init__(name="nightly-tests", daemon=True)
        self.cfg, self.channels, self.every = cfg, channels, every
        self.conf = {**DEFAULTS, **(cfg.get("nightly_tests") or {})}
        self.alone = bool(os.environ.get("TENTHLEGION_NO_SETTINGS"))      # a test: never held by the live line of jobs
        self.born = 0.0 if self.alone else time.time()
        self.beside, self.told = [], ""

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

    def native_hold(self):
        """Why the simulators may not start now ('' = they may), the same judge tests/run.py defers them by."""
        where = str(WORKSPACE / "tenthlegion" / "dispatch")
        try:
            if where not in sys.path:
                sys.path.insert(0, where)
            import runlock
            return runlock.native_hold()
        except Exception:                        # noqa: BLE001 (no judge: try, tests/run.py still defers)
            return ""

    def order(self, name, keys, now, start):
        """(benchmarks pass NAME starts with, why the simulators are not among them): the simulators alone while there is room
 for them, none at all while that is waited for, else all the others; what is left follows at once."""
        native = [k for k in keys if k in NATIVE]
        if name != "night" or not native or len(native) == len(keys):
            return keys, ""
        hold = self.native_hold()
        opened = now.replace(hour=int(start[:2]), minute=int(start[3:]), second=0, microsecond=0)
        if not hold:
            load = self.load()
            return ([], f"load {load:.1f} settles first") if load > CALM_LOAD and (now - opened).total_seconds() < CALM_S else (native, "")
        return [] if (now - opened).total_seconds() < NATIVE_WAIT_S else [k for k in keys if k not in NATIVE], hold

    def load(self):
        """Load of the last minute per core."""
        return 0.0 if self.alone else os.getloadavg()[0] / (os.cpu_count() or 1)

    def room(self):
        return batchguard.may_start("nightly", 3 * 3600)[0]

    def line(self):
        """(dispatched jobs waiting for room, memory pressure level), (None, 1) when it cannot be read."""
        if self.alone:
            return [], 1
        where = str(WORKSPACE / "tenthlegion" / "dispatch")
        try:
            if where not in sys.path:
                sys.path.insert(0, where)
            import dispatch
            import governor
            live = dispatch.jobs_named([j["id"] for j in dispatch.job_index() if j.get("status") in ("queued", "running")])
            level = int(governor._sysctl("kern.memorystatus_vm_pressure_level", "1") or 1)
            return [dict(j, his=governor.his(j)) for j in live if governor.waiting(j) and not governor.initiative(j)], level
        except Exception:                        # noqa: BLE001 (unreadable: a start waits, a pass that runs goes on)
            log.exception("nightly tests: the line of jobs could not be read")
            return None, 1

    def yields(self, name, run=None):
        """Why pass NAME makes way for dispatched work, '' when it need not: by day for any job in the line and for a
 memory warning, at night only for one the user handed over himself; always in his test or interview. RUN is the one
 that runs, None before a start. A job that stood STOOD_S while none of ours ran is short of something else: the
 night goes on beside exactly those (`beside`), any other still ends it."""
        running = run is not None
        if batchguard.in_exam(time.time()):
            return "his test or interview"
        if not running and time.time() - self.born < SETTLE_S:
            return "the service has just started"
        jobs, level = self.line()
        if jobs is None:
            return "" if running else "the line of jobs cannot be read"
        now = time.time()
        waited = lambda j: now - ((j.get("paused") or {}).get("since_ts") or now)      # noqa: E731
        late = NATIVE_WAITED_S if running and set(run.get("keys") or ["?"]) <= NATIVE else WAITED_S
        jobs = [j for j in jobs if (name == "day" or j["his"]) and (not running or waited(j) >= late and j["id"] not in (run.get("beside") or []))]
        if not running:
            self.beside = [j["id"] for j in jobs] if name == "night" and all(waited(j) >= STOOD_S for j in jobs) else []
            jobs = [] if self.beside else jobs
        if jobs:
            return f"{len(jobs)} job(s) wait for room, first {jobs[0]['id']}"
        return "memory pressure warning" if name == "day" and level >= 2 else ""

    def free(self, name):
        """Pass NAME may start now; what holds it is logged once per reason (12/31: three hours of silence)."""
        why = "" if self.room() else "the guard gives no room"
        why = why or self.yields(name)
        if why != self.told:
            log.info("nightly tests %s: %s", name, f"held: {why}" if why else "no longer held")
            self.told = why
        return not why

    def stuck(self, run, now, end) -> str:
        """Why RUN ends without waiting further: every benchmark of it silent for SILENT_S, or its window (until END) over for LATE_S."""
        last = datetime.fromisoformat(run["started"]).replace(tzinfo=now.tzinfo) if run.get("started") else now
        close = last.replace(hour=int(end[:2]), minute=int(end[3:]), second=0, microsecond=0)
        if last < close and (now - close).total_seconds() >= LATE_S:
            return f"its window closed at {end}"
        path = WORKSPACE / run["log"]
        logs = [path, *(f for d in set(RUN_DIR.findall(path.read_text(errors="replace"))) for f in (WORKSPACE / d).glob("*.log"))] if path.exists() else []
        still = now.timestamp() - max((f.stat().st_mtime for f in logs), default=now.timestamp())
        return f"nothing written for {still / 60:.0f} min" if still >= SILENT_S else ""

    def end(self, pid):
        """End a pass with everything it started, stopped or not: its memory comes back, which a pause never gives."""
        import heavylock                         # tenthlegion/dispatch/, on the path since line
        pids = heavylock._tree(pid)
        for sig, group in ((signal.SIGTERM, [pid]), (signal.SIGCONT, pids)):
            for p in group:
                self.kill(p, sig)
        t = time.time() + END_S
        while time.time() < t and alive(pid):
            time.sleep(0.2)
        for p in pids if alive(pid) else []:
            self.kill(p, signal.SIGKILL)

    @staticmethod
    def kill(pid, sig):
        try:
            os.kill(pid, sig)
        except OSError:
            pass

    def tick(self, now=None):
        now = now or datetime.now(self.tz)
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with STATE_FILE.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._tick(now)

    def _tick(self, now):
        state = read_json(STATE_FILE, {})
        if "pid" in state:                       # the one-pass format of the first version
            state = {"night": state}
        for name, start, end, keys in self.passes():
            st = state.get(name) or {}
            window = self.conf.get("enabled") and start <= now.strftime("%H:%M") < end
            st = self.follow(st, now, state, end, window, keys)
            today = now.strftime("%Y-%m-%d")
            if window and keys and st.get("date") != today \
                    and (st.get("finished") or not st.get("pid")) and self.free(name):
                go, hold = self.order(name, keys, now, start)
                if go:
                    st = self.start_run(name, go, today, now)
                    if self.beside:
                        st["beside"] = self.beside
                    if len(go) < len(keys):
                        st["missing"] = keys
                    if hold:
                        st["held"] = hold
                    state[name] = st
                    write_json(STATE_FILE, state)
            state[name] = st
        write_json(STATE_FILE, state)

    def follow(self, st, now, state=None, end="00:00", window=False, allowed=()):
        """Keep the original manifest. A failure counts as executed, a deferral never does."""
        state = {} if state is None else state
        attempts = [st, *st.get("retries", [])]
        run = attempts[-1]
        stamp = now.isoformat(timespec="seconds")
        if st.get("pid") and not st.get("finished") and not run.get("closed"):
            path = WORKSPACE / run["log"]
            if run.get("keys") and alive(run["pid"]):
                gave = self.yields(st.get("pass", "night"), run=run)
                why = gave or self.stuck(run, now, end)
                if not why:
                    return st
                log.info("nightly tests %s ended: %s", st.get("pass"), why)
                self.end(run["pid"])
                run["yielded"] = gave
                st["held"] = why
            text = path.read_text(errors="replace") if path.exists() else ""
            res = outcome(text)
            if not run.get("keys") and res is None and alive(run["pid"]):
                return st
            # A killed runner can have end lines but no summary, or a partial summary.
            rows = {name: word == "PASS" for name, word in nightfix.DONE_RE.findall(text)}
            rows.update(nightfix.results(text))
            done = {k.split("-", 1)[0] for k in rows}
            missing = [k for k in st.get("missing", run.get("keys", [])) if k not in done] \
                if not (res and res[0] and not rows) else []      # only quiet-hours skips: nothing is missing
            failed = [k for k, passed in rows.items() if not passed]
            if not res and not missing and not run.get("yielded"):
                failed.append("(the run ended without a summary)")
            run.update(closed=stamp, missing=missing)
            if not rows and set(re.findall(r"^run: (\d+)-\S+ DEFERRED: ", text, re.M)) >= set(run.get("keys") or ["?"]):
                run["deferred"] = True           # the room was gone again by the time it started: no try was made
            cut = "" if res or not run.get("started") else batchguard.ended("nightly", datetime.fromisoformat(run["started"]).timestamp(), STATE_FILE.parent)
            if cut:
                run["cut"] = cut
                st["held"] = f"the guard ended it at {cut[11:]}: memory was short"
            if run.get("yielded") or cut:        # made way: what it had not finished is no failure and costs no try
                run["deferred"] = True
                failed = [k for k in failed if k in nightfix.results(text) or k in dict(nightfix.DONE_RE.findall(text))]
            st.update(missing=missing, incomplete=bool(missing), ok=False,
                      failed=list(dict.fromkeys(st.get("failed", []) + failed)),
                      lines=(st.get("lines", []) + (res[2] if res else []))[:8])
            if missing:
                log.warning("nightly tests incomplete: %s missing %s", run["log"], missing)
                left = run.get("keys") and not set(run["keys"]) & set(missing)       # all it was started with is done: the others' turn, no second try
                st["planned"] = bool(left)
                st["retry_at"] = now.timestamp() + (0 if left else 300)     # a group just deferred (he is at the Mac) is not tried again at once
            if missing:                          # it takes the one test run's place: after the last group, not between two (9.5 min)
                run["search"] = True
            else:
                self.search(state, run, text, now, end)
        if st.get("closed") and not st.get("finished"):
            pending = [k for k in st["missing"] if k in allowed]
            left = (now.replace(hour=int(end[:2]), minute=int(end[3:]), second=0, microsecond=0) - now).total_seconds()
            if left < NATIVE_LEFT_S:             # too late for the simulators only (49 other groups were given up with them)
                pending = [k for k in pending if k not in NATIVE]
            if pending and window and st["date"] == now.date().isoformat() and len([r for r in st.get("retries", []) if not r.get("deferred") and not r.get("planned")]) < RETRIES:
                if now.timestamp() >= st["retry_at"] and self.free(st["pass"]):
                    hold = self.native_hold() if NATIVE & set(pending) else ""
                    if hold:                     # no room for the simulators yet: never burn a retry on a sure deferral
                        if not st.get("held"):
                            log.info("nightly retry of %s waits for room: %s", pending, hold)
                        st.update(held=hold, retry_at=now.timestamp() + NATIVE_LOOK_S)
                        pending = [k for k in pending if k not in NATIVE]   # the rest need no room: they go now
                        if not pending:
                            state[st["pass"]] = st
                            write_json(STATE_FILE, state)
                            return st
                    elif st["pass"] == "night" and NATIVE & set(pending) and not set(pending) <= NATIVE:      # alone, as the night begins; ended twice, last
                        first = sum(set(r.get("keys") or ["?"]) <= NATIVE for r in attempts) < 2
                        pending = [k for k in pending if (k in NATIVE) == first]
                    try:
                        retry = self.start_run(st["pass"], pending, st["date"], now)
                    except OSError:
                        st["retry_at"] = now.timestamp() + 300
                        log.exception("nightly retry could not start: %s", pending)
                        return st
                    retry["keys"] = pending
                    if self.beside:
                        retry["beside"] = self.beside
                    if st.pop("planned", False):
                        retry["planned"] = True
                    if not hold:
                        st.pop("held", None)
                    st.setdefault("retries", []).append(retry)
                    state[st["pass"]] = st
                    write_json(STATE_FILE, state)
                return st
            for r in [r for r in attempts if r.pop("search", None)]:
                path = WORKSPACE / r["log"]
                self.search(state, r, path.read_text(errors="replace") if path.exists() else "", now, end)
            st.update(finished=stamp, ok=not st["failed"] and not st["incomplete"])
            log.info("nightly tests %s %s: failed=%s missing=%s", st.get("pass"), st["date"], st["failed"], st["missing"])
        if any(nightfix.collect(state, r, WORKSPACE, alive) for r in attempts):
            return st
        if st.get("finished") and not st.get("ok") and not st.get("reported") and not self.quiet(now):
            what = i18n.t("server.nightly.night") if st.get("pass", "night") == "night" else i18n.t("server.nightly.voice")
            text = ((i18n.t("server.nightly.failed", what=what, date=st['date'], n=len(st['failed']),
                            list=i18n.t("server.backlog.list_sep").join(st['failed'])) if st['failed']
                     else i18n.t("server.nightly.gaps", what=what, date=st['date']))
                    + "".join(f"  {l[:200]}\n" for l in st.get("lines", []))
                    + (i18n.t("server.nightly.incomplete", keys=", ".join(st["missing"])) if st.get("missing") else "")
                    + (i18n.t("server.nightly.held", why=st["held"]) if st.get("missing") and st.get("held") else "")
                    + "".join(nightfix.report(r) for r in attempts)
                    + i18n.t("server.nightly.log", log=", ".join(r["log"] for r in attempts)))
            text = outlet.gate(outlet.process(text), "nightly")         # found and repaired by nightfix.py, not by him
            if text:
                broadcast([c for c in self.channels if c.name != "web"] or self.channels, text)
            st["reported"] = now.isoformat(timespec="seconds")
        return st

    def search(self, state, run, text, now, end):
        """Look for the commit behind what failed in RUN (core/nightfix.py), while the window is open."""
        until = now.replace(hour=int(end[:2]), minute=int(end[3:]), second=0, microsecond=0)
        try:
            nightfix.closed(state, run, text, WORKSPACE, until.timestamp())
        except Exception:                        # noqa: BLE001 (the report goes out without it)
            log.exception("nightly tests: the search for the breaking commit did not start")

    def start_run(self, name, keys, today, now):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            head = nightfix.git(WORKSPACE, "rev-parse", "HEAD")
        except Exception:                        # no head: the pass runs, only the search after a failure is off
            head = ""
        logf = LOG_DIR / f"nightly-{name}-{now.strftime('%Y%m%d-%H%M')}.log"
        if logf.exists():
            logf = logf.with_suffix(f".retry-{time.time_ns()}.log")
        end = now.replace(hour=int(self.conf["until"][:2]), minute=int(self.conf["until"][3:]), second=0, microsecond=0)
        with open(logf, "x") as out:
            p = subprocess.Popen([nightfix.PY, str(TESTS / "run.py"), *keys], cwd=str(WORKSPACE),
                                 env={**os.environ, "TENTHLEGION_NIGHT_RUN": str(end.timestamp()) if name == "night" else ""}, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        log.info("nightly tests %s started: pid %s, %s, log %s", name, p.pid, " ".join(keys), logf)
        return {"pass": name, "date": today, "pid": p.pid, "keys": keys, "started": now.isoformat(timespec="seconds"),
                "log": str(logf.relative_to(WORKSPACE)), "head": head}
