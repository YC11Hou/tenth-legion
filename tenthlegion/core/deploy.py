#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Safe redeploy of the AI Legion service (ai.tenthlegion.bot): changed code goes live by itself, is read back, and rolls back.

Once a dispatched agent fixed Timeline code and reported "the new logic needs a service restart, I did
not restart it"; a one-off script (state/deferred_restart.sh) restarted it much later. The rule since: restart it
properly and quickly, every time, never leave it down. This module is that procedure, used by every agent that
changes code the service loads, and by the service's own code reloader (core/ops.py code_reloader).

1. Service side (imported by core/ops.py and core/main.py as core.deploy). Service.ready is called once the
 channels and threads are up and writes STATE/service.json {pid, started, ready_at, head}; Service.beat runs every
 few seconds from the code reloader and stamps beat / idle / stale; a process alive and ready for HEALTHY_SEC is
 recorded in STATE/last_good.json (the version rollback returns to). Service.take decides whether to restart now:
 1. no request: every loaded file that changed is committed and quiet for QUIET_S (as before), or committed changes
 have waited FORCE_AFTER_S on files another agent left uncommitted (those are loaded too, once quiet, after the
 import check);
 2. a redeploy request (STATE/redeploy.json, written by the CLI below): only the requester's own files must be
 committed; others' uncommitted files are waited on only while someone still writes them, and only
 until the request's deadline; own files equal to their commit are whole, so they need no quiet (12/23: 120 s of every restart),
 only a running version already up for HEALTHY_SEC (the one a rollback returns to); the chat must be idle until idle_by, after that a request restarts anyway (the
 chat session resumes after the restart).
 The reloader then runs the import check; a failure marks the request failed and keeps the running version.
 3. voice gap:
 the restart is already verified (import check, rollback) and the listener is its own process that keeps a
 sentence said meanwhile, so it only waits for a gap: while a spoken exchange is in flight or ended under
 voicechat/activity.py GRACE_S (1.5 s) ago, take says no whatever 1 and 2 decided, force_busy included, but
 never for longer than VOICE_DEFER_S (180 s) per pending restart; the wait, the restart and the new process each
 leave one line in STATE/logs/voice.log.
2. CLI (`./tenthlegionctl redeploy` = `python3 tenthlegion/core/deploy.py redeploy`), run by an agent after it committed:
 1. files: --files, else the.py files changed between the running service's head and HEAD; own files must be
 committed;
 2. import check with the service's python; a failure exits 2 and the running service is untouched;
 3. --after-pid PID waits for that process (e.g. the turn that asked) to exit;
 4. the restart: a request to a service that honours requests (fresh beat); else (old code, hung, not running)
 wait until no claude child of the service burns CPU (bounded) and `launchctl kickstart -k`; a request not
 taken within --wait-min is also kickstarted; a sentence in flight is waited out (a gap) before the request is
 written (a service still on old code would not wait for it) and before any kickstart, each wait capped at
 --voice-max-min (3 min), after which the switch goes ahead;
 5. read back: a new pid that launchd runs, its start time after the request, ready_at written by the new process,
 every deployed file older than that start, and the same pid still alive HEALTH_SEC later;
 5b. files under tenthlegion/voicechat/ also run the listener hand-over (voicectl start: self-test, new listener ready
 first, old one leaves in a gap; refused while listener code is uncommitted) and read back its new pid; a
 refused hand-over is caught up by the service itself (ListenerCatchup, from the code reloader) once that code
 is committed, and a hand-over never turns a listener that is off back on (VOICE_HANDOVER_ONLY);
 6. if the new process does not come up: rollback writes the last good version of the deployed files, commits
 only those paths, kickstarts, and reads back again (exit 3); if even that fails, exit 4 (launchd keeps
 relaunching, hb_doctor reports it).
 Exit 0 prints one line "restarted and loaded new code: ..." for the agent's report.
3. `status` prints the service record and the last good version; every step is logged to STATE/logs/redeploy.log.

Python 3.9, stdlib only: runs as the service's module and as a plain script.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TENTHLEGION = Path(__file__).resolve().parent.parent
WORKSPACE = TENTHLEGION.parent
LABEL = os.environ.get("TENTHLEGION_LABEL") or "ai.tenthlegion.bot"
SERVICE_PY = os.environ.get("TENTHLEGION_PYTHON") or "/Library/Developer/CommandLineTools/usr/bin/python3"
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402
from core import steady  # noqa: E402 the beat is written every 5 s
TZ = localtz.STORE
STATE = jvhome.state()
QUIET_S = float(os.environ.get("DEPLOY_QUIET_S") or 120)          # a file written this recently may be half done
FORCE_AFTER_S = float(os.environ.get("DEPLOY_FORCE_AFTER_S") or 30 * 60)   # committed code never waits longer on others
HEALTHY_SEC = float(os.environ.get("DEPLOY_HEALTHY_SEC") or 30)  # up this long = a version that can start
HEALTH_SEC = float(os.environ.get("DEPLOY_HEALTH_SEC") or 20)    # read back: still the same pid this much later
READY_SEC = float(os.environ.get("DEPLOY_READY_SEC") or 120)     # a restarted service must be ready within this
BEAT_FRESH_SEC = 60
RELAUNCH_SEC = 15     # launchd brings a service that exited back within this (its own throttle is 10 s)
IMPORT_CHECK = ("import sys; sys.path[:0] = [{j!r}, {w!r}]; import core.main, channels, server"
                .format(j=str(TENTHLEGION), w=str(TENTHLEGION / "web")))
DONE_MARK = i18n.t("server.deploy.done_mark")
VOICE_MAX_MIN = float(os.environ.get("DEPLOY_VOICE_MAX_MIN") or 3)     # a CLI waits this long at most for a voice gap
VOICE_DEFER_S = float(os.environ.get("DEPLOY_VOICE_DEFER_S") or 180)   # the service defers one restart this long at most

if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from voicechat import activity  # noqa: E402 (stdlib only, shared with the voice processes)


def now() -> float:
    return time.time()


def talking(state=None, t=None) -> bool:
    """His Doubao conversation is open (the listener alive and beating): no listener hand-over until it closes, on his
 dismissal or 2 min of mutual silence."""
    rec, t = activity.last("doubao", state), t or time.time()
    return bool(rec and rec.get("open") and t - (rec.get("at") or 0) < activity.FRESH_S)


def hm(ts) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M:%S") if ts else "-"


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def git(ws, *args, check=False) -> str:
    r = subprocess.run(["git", "-C", str(ws)] + list(args), capture_output=True, text=True, timeout=60)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


class Paths:
    def __init__(self, state=STATE, workspace=WORKSPACE):
        self.state, self.ws = Path(state), Path(workspace)
        self.status, self.request, self.last_good = (self.state / n for n in ("service.json", "redeploy.json", "last_good.json"))
        self.log = self.state / "logs" / "redeploy.log"

    def note(self, text):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(TZ):%Y-%m-%d %H:%M:%S} {text}\n")


POLLED = {}        # name of a watch in this process -> its last poll; the beat carries it out, so a quiet poll writes no file


def last_poll(name, state=STATE):
    """(when the watch NAME last polled or None, when the service started), from the service record under STATE."""
    st = read(Path(state) / "service.json", {}) or {}
    return (st.get("polled") or {}).get(name), st.get("started") or 0


def in_exam(t=None) -> bool:
    from core import examtime
    return bool(examtime.silence(t))


class Service:
    """The running service's side: its record, its last good version, and the restart decision."""

    def __init__(self, started, paths=None, pid=None):
        self.p, self.started, self.pid = paths or Paths(), started, pid or os.getpid()
        self.blocked_since = None
        self.voice_held = None       # the voice reason the pending restart is deferred on (logged once per episode)
        self.exam_at = None          # the last look that found him in a test or an interview
        self.voice_since = None      # when this pending restart first waited for a voice gap

    def ready(self):
        head = git(self.p.ws, "rev-parse", "HEAD")
        write(self.p.status, {"pid": self.pid, "started": self.started, "ready_at": now(), "head": head, "beat": now(),
                              "idle": None, "stale": [], "deploy": 1})
        req = read(self.p.request)
        # asked while the old process was already going down by itself: this one started after it, on these very files
        met = self.request() and self.started >= req.get("requested", 0) and \
            all(_mtime(self.p.ws / f) <= self.started for f in req.get("files") or [])
        if req and (met or req.get("state") == "restarting") and req.get("old_pid") != self.pid:
            write(self.p.request, dict(req, state="up", new_pid=self.pid, up_at=now()))
        self.p.note(f"service up: pid {self.pid}, head {head[:10]}")
        activity.note(i18n.t("server.deploy.service_up", pid=self.pid, head=head[:10]), self.p.state)

    def beat(self, idle, stale=()):
        st = read(self.p.status, {}) or {}
        if st.get("pid") != self.pid:
            return
        t = now()
        st.update(beat=t, idle=bool(idle), stale=sorted(stale))
        if POLLED:
            st["polled"] = dict(POLLED)
        steady.put(self.p.status, json.dumps(st, ensure_ascii=False, indent=1))
        good = read(self.p.last_good, {}) or {}
        if st.get("ready_at") and t - st["ready_at"] >= HEALTHY_SEC and good.get("pid") != self.pid:
            write(self.p.last_good, {"head": st.get("head"), "pid": self.pid, "started": self.started, "at": t})

    def request(self):
        req = read(self.p.request)
        fresh = req and req.get("state") == "pending" and now() - req.get("requested", 0) < 2 * 3600
        return req if fresh else None    # a request whose CLI died long ago is not acted on

    def take(self, stale, dirty, t=None):
        """Restart now? STALE {rel: mtime} = loaded files changed on disk, DIRTY = uncommitted rel paths among them and
 the request's files. Returns (go, why, req, force_busy). A voice conversation vetoes any yes (rule 3), and
 so does his test or interview, for as long as it lasts (examtime.silence, 2026-12-25)."""
        if self.exam_wait(t):
            return False, "his test or interview", self.request(), False
        go, why, req, force = self._decide(stale, dirty, t)
        if not go:
            return go, why, req, force
        held = self.voice_wait(t)
        if held:
            if not self.voice_held:
                self.p.note(f"restart waits for a voice gap: {held} ({why})")
                activity.note(i18n.t("server.deploy.wait_sentence", why=why, held=held), self.p.state)
            self.voice_held = held
            return False, "voice gap: " + held, req, False
        if self.voice_since:
            why += "; switching in a voice gap" if not activity.hold(state=self.p.state, t=t) else \
                f"; no voice gap in {int(VOICE_DEFER_S)} s, switching anyway (the listener holds his words)"
        return go, why, req, force

    def exam_wait(self, t=None) -> bool:
        """In his test or interview nothing restarts, and a request keeps the time it has left for afterwards."""
        t = t or now()
        if not in_exam(t):
            self.exam_at = None
            return False
        req = self.request()
        if req:
            gone = max(0.0, t - max(self.exam_at or t, req["requested"]))
            write(self.p.request, dict(req, **{k: req[k] + gone for k in ("requested", "deadline", "idle_by") if k in req}))
        self.exam_at = t
        return True

    def voice_wait(self, t=None):
        """The voice reason to wait now, or None: a gap, or this restart already waited VOICE_DEFER_S."""
        t = t or now()
        held = activity.hold(state=self.p.state, t=t)
        if not held:
            return None
        self.voice_since = self.voice_since or t
        return held if t - self.voice_since < VOICE_DEFER_S else None

    def _decide(self, stale, dirty, t=None):
        t = t or now()
        req = self.request()
        if req:
            own = set(req.get("files") or [])
            if own & set(dirty):
                return False, "own files not committed: " + ", ".join(sorted(own & set(dirty))), req, False
            if t - self.started < 3 * HEALTHY_SEC and (read(self.p.last_good, {}) or {}).get("pid") != self.pid:     # a rollback would go past it
                return False, "the running version is not proven yet", req, False
            busy = [f for f in stale if f not in own and f in dirty and t - stale[f] < QUIET_S]
            if busy and t < req.get("deadline", 0):
                return False, "another agent is still writing " + ", ".join(busy), req, False
            return True, "redeploy request " + req.get("id", "?"), req, t >= req.get("idle_by", 1e18)
        if not stale:
            self.blocked_since = None
            return False, "", None, False
        if t - max(stale.values()) < QUIET_S:
            return False, "changed files written too recently", None, False
        others = [f for f in stale if f in dirty]
        if not others:
            self.blocked_since = None
            return True, "committed changes", None, False
        if len(others) == len(stale):
            return False, "only uncommitted changes", None, False
        self.blocked_since = self.blocked_since or t
        if t - self.blocked_since >= FORCE_AFTER_S:
            return True, (f"committed changes waited {int((t - self.blocked_since) // 60)} min on uncommitted "
                          + ", ".join(sorted(others))), None, False
        return False, "waiting on uncommitted " + ", ".join(sorted(others)), None, False

    def restarting(self, req, why):
        self.p.note(f"restarting pid {self.pid}: {why}")
        waited = i18n.t("server.deploy.in_gap") if self.voice_held else i18n.t("server.deploy.no_voice")
        activity.note(i18n.t("server.deploy.restarting", pid=self.pid, why=why, waited=waited),
                      self.p.state)
        self.voice_held = self.voice_since = None
        if req:
            write(self.p.request, dict(req, state="restarting", old_pid=self.pid, at=now(), why=why))

    def refused(self, req, err):
        self.p.note(f"import check failed, keeping pid {self.pid}: {err[-300:]}")
        if req:
            write(self.p.request, dict(req, state="failed", error=err[-1500:], at=now()))


def _mtime(path) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


class Launchd:
    """The real service manager; tests swap in a fake with the same three calls."""

    def __init__(self, label=LABEL):
        self.target = f"gui/{os.getuid()}/{label}"

    def pid(self):
        r = subprocess.run(["launchctl", "print", self.target], capture_output=True, text=True, timeout=15)
        m = re.search(r"^\s*pid = (\d+)", r.stdout, re.M)
        return int(m.group(1)) if m else None

    def kick(self):
        subprocess.run(["launchctl", "kickstart", "-k", self.target], capture_output=True, text=True, timeout=30)

    def started(self, pid):
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                           env=dict(os.environ, LC_ALL="C", TZ=localtz.STORE_NAME))
        try:
            return datetime.strptime(" ".join(r.stdout.split()), "%a %b %d %H:%M:%S %Y").replace(tzinfo=TZ).timestamp()
        except ValueError:
            return None

    def busy(self, pid):
        """A claude child of the service burning CPU means a chat turn is running (streams idle at ~0 %)."""
        r = subprocess.run(["ps", "-axo", "ppid=,pcpu=,command="], capture_output=True, text=True, timeout=10)
        for line in r.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[0] == str(pid) and "bin/claude" in parts[2] and float(parts[1]) > 3:
                return True
        return False


class ListenerCatchup:
    """Committed listener code the running listener has not loaded goes live by a hand-over as soon as it can.

 Redeploys once reported ✅ while the hand-over was refused on another agent's uncommitted
 tenthlegion/voicechat file, and nothing retried, so the user kept talking to old code (turns held, not honoured)
 held turns) although the fixes were committed. The service's code reloader calls tick every few seconds: when the
 listener started before the last commit touching tenthlegion/voicechat/*.py, that tree is clean and no sentence is in
 flight (or VOICE_DEFER_S has passed), it runs `voicectl start` with VOICE_HANDOVER_ONLY=1 (hand-over only: never
 starts a listener that is off). One try per commit; voice turned off (stopped.json) is never touched."""

    LABELS = ("ai.tenthlegion.voice", "ai.tenthlegion.voice.b")
    GLOB = "tenthlegion/voicechat/*.py"

    def __init__(self, state=None, workspace=WORKSPACE, every=30.0, clock=time.time, launchd=Launchd, run=subprocess.run,
                 voicectl=None, background=True):
        self.state = Path(state or STATE)
        self.ws, self.every, self.clock, self.run, self.background = Path(workspace), every, clock, run, background
        self.labels = [launchd(l) for l in self.LABELS]
        self.voicectl = voicectl or TENTHLEGION / "voicechat" / "voicectl"
        self.next_at, self.tried, self.waiting, self.held_since, self.busy = 0.0, None, None, None, False

    def listener_started(self):
        """Start time of the running listener (either label), or None when none runs."""
        for ld in self.labels:
            pid = ld.pid()
            if pid:
                return ld.started(pid)
        return None

    def git(self, *args):
        r = self.run(["git", "--no-optional-locks", "-C", str(self.ws)] + list(args), capture_output=True, text=True,
                     timeout=30)
        return (r.stdout or "").strip()

    def tick(self):
        """One check (rate-limited to EVERY s); returns what it did, for logs and tests."""
        t = self.clock()
        if self.busy or t < self.next_at:
            return None
        self.next_at = t + self.every
        if (self.state / "voicechat" / "stopped.json").exists():
            return "off"
        started = self.listener_started()
        committed = int(self.git("log", "-1", "--format=%ct", "--", self.GLOB) or 0)
        if not started or not committed or committed <= started or committed == self.tried:
            self.held_since = None
            return "current"
        dirty = self.git("status", "--porcelain", "--", self.GLOB)
        if dirty:
            if self.waiting != committed:
                self.waiting = committed
                activity.note(i18n.t("server.deploy.listener_dirty", files=" ".join(
                    l[3:] for l in dirty.splitlines())), state=self.state)
            return "dirty"
        if talking(self.state, t):
            if self.waiting != ("talking", committed):
                self.waiting = ("talking", committed)
                activity.note(i18n.t("server.deploy.listener_talking"), state=self.state)
            return "talking"
        held = activity.hold(state=self.state, t=t)
        self.held_since = (self.held_since or t) if held else None
        if held and t - self.held_since < VOICE_DEFER_S:
            return "voice"
        self.tried, self.held_since = committed, None
        activity.note(i18n.t("server.deploy.listener_behind", started=hm(started), committed=hm(committed)),
                      state=self.state)
        if self.background:
            import threading
            self.busy = True
            threading.Thread(target=self.hand_over, daemon=True).start()
        else:
            self.hand_over()
        return "handover"

    def hand_over(self):
        try:
            env = dict(os.environ, VOICE_HANDOVER_ONLY="1", TENTHLEGION_STATE_DIR=str(self.state))
            env.pop("DISPATCH_JOB", None)
            self.run(["bash", str(self.voicectl), "start"], capture_output=True, text=True, timeout=300, env=env)
        except Exception as e:  # noqa: BLE001 - a failed try is logged by voicectl; the next commit tries again
            activity.note(i18n.t("server.deploy.handover_failed", e=e), state=self.state)
        finally:
            self.busy = False


class Failed(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


class Deployer:
    def __init__(self, paths=None, launchd=None, python=SERVICE_PY, import_check=IMPORT_CHECK, out=print, poll=2.0,
                 voice_max_min=None):
        self.p, self.ld, self.out, self.poll = paths or Paths(), launchd or Launchd(), out, poll
        self.voice_max_min = VOICE_MAX_MIN if voice_max_min is None else voice_max_min
        self.voicectl = TENTHLEGION / "voicechat" / "voicectl" if self.p.ws == WORKSPACE else None   # tests: no real listener
        self.python = python if Path(python).exists() else sys.executable
        self.import_check = import_check

    def say(self, text):
        self.p.note(text)
        self.out(text)

    def files(self, given):
        st = read(self.p.status, {}) or {}
        if given:
            return sorted({os.path.relpath(Path(f).resolve(), self.p.ws.resolve()) if os.path.isabs(f) else f for f in given})
        out = set(st.get("stale") or [])
        if st.get("head"):
            out |= {f for f in git(self.p.ws, "diff", "--name-only", st["head"], "HEAD", "--", "*.py").splitlines() if f}
        return sorted(f for f in out if f.endswith(".py") and not f.startswith(("tests/", "dev/")) and (self.p.ws / f).exists())

    def check_import(self):
        r = subprocess.run([self.python, "-c", self.import_check], cwd=str(TENTHLEGION if self.p.ws == WORKSPACE else self.p.ws),
                           capture_output=True, text=True, timeout=180)
        return r.returncode == 0, (r.stderr or r.stdout)[-1500:]

    def service_fresh(self):
        st = read(self.p.status, {}) or {}
        return st if st.get("deploy") and pid_alive(st.get("pid")) and now() - st.get("beat", 0) < BEAT_FRESH_SEC else None

    def voice_clear(self, why):
        """Wait for a gap between spoken sentences (one voice.log line when it starts and when it ends), at most
 voice_max_min: the switch is verified, so after that it goes ahead."""
        if not activity.wait(why, self.voice_max_min, self.p.state, poll=min(self.poll, 0.2), out=self.say):
            self.say(i18n.t("server.deploy.no_gap", voice_max_min=self.voice_max_min))

    def redeploy(self, files=None, after_pid=None, wait_min=25, deadline_min=10, idle_min=20, restart=False):
        own = self.files(files)
        dirty = [l[3:] for l in subprocess.run(["git", "-C", str(self.p.ws), "--no-optional-locks", "status", "--porcelain",
                                                 "--", *own], capture_output=True, text=True, timeout=60).stdout.splitlines()
                 if l.strip()] if own else []     # unstripped: porcelain's first column may be a space
        if dirty:
            raise Failed(2, i18n.t("server.deploy.commit_first", files=", ".join(dirty)))
        if not own and not restart:
            st = self.service_fresh()
            if st and st.get("head") == git(self.p.ws, "rev-parse", "HEAD"):
                return self.say(i18n.t("server.deploy.no_restart_needed", pid=st['pid'], started=hm(st['started']), head=st['head'][:10]))
        ok, err = self.check_import()
        if not ok:
            raise Failed(2, i18n.t("server.deploy.import_failed", err=err[-600:]))
        self.say(i18n.t("server.deploy.import_ok", files=', '.join(own) or i18n.t("server.deploy.none_restart")))
        if after_pid:
            self.say(i18n.t("server.deploy.wait_exit", after_pid=after_pid))
            while pid_alive(after_pid):
                time.sleep(self.poll)
        self.voice_clear("redeploy " + (", ".join(own) or "--restart"))   # before the request: an old service ignores voice
        old, t0 = self.settled_pid(), now()
        st = self.service_fresh()
        if st and old == st.get("pid") and own and not restart and self.loaded(st, own):
            return self.say(self.line(None, old, st, st.get("started"), own, i18n.t("server.deploy.self_restarted")) + self.listener_handover(own))
        if st and old:
            self._request(own, old, t0, wait_min, deadline_min, idle_min)
        else:
            self._kick_when_idle(old, idle_min)
        try:
            return self.say(self.confirm(old, t0, own) + self.listener_handover(own))
        except Failed as e:
            self.say(i18n.t("server.deploy.no_new_process", e=e))
        changed, good = self.rollback(own)
        self.ld.kick()
        try:
            line = self.confirm(None, now(), [])
        except Failed as e:
            raise Failed(4, i18n.t("server.deploy.rollback_failed", good=good[:10], e=e))
        raise Failed(3, i18n.t("server.deploy.rolled_back", files=', '.join(changed) or i18n.t("server.deploy.none_rollback"),
                               good=good[:10], line=line))

    def loaded(self, st, own) -> bool:
        """The running service already has OWN: each file unchanged since it started, and its last commit is in the
 head it started on (a file committed after the start does not count; it once gave a false ✅)."""
        head = st.get("head")
        for f in own:
            if _mtime(self.p.ws / f) >= st.get("started", 0):
                return False
            last = git(self.p.ws, "log", "-1", "--format=%H", "--", f)
            if last and (not head or subprocess.run(["git", "-C", str(self.p.ws), "merge-base", "--is-ancestor", last, head],
                                                    capture_output=True).returncode):
                return False
        return True

    def listener_handover(self, own) -> str:
        """Files the voice listener loads (its own launchd process) go live by a hand-over (voicechat/handover.py via
 voicectl start): new listener ready first, old one leaves in a gap. Returns a readback clause for the line."""
        if not any(f.startswith("tenthlegion/voicechat/") for f in own) or self.voicectl is None:
            return ""
        if (self.p.state / "voicechat" / "stopped.json").exists():   # turned off (voicectl stop): stays off
            return i18n.t("server.deploy.listener_off")
        if talking(self.p.state):                # never mid-conversation; ListenerCatchup hands over after it
            return i18n.t("server.deploy.listener_deferred")
        before = (read(self.p.state / "voicechat" / "listener.pid", {}) or {}).get("pid")
        r = subprocess.run(["bash", str(self.voicectl), "start"], capture_output=True, text=True, timeout=300,
                           env=dict(os.environ, VOICE_HANDOVER_ONLY="1"))   # a hand-over never turns voice on
        after, until = before, time.time() + 30
        while r.returncode == 0 and after == before and time.time() < until:   # the new one writes it on takeover
            time.sleep(1)
            after = (read(self.p.state / "voicechat" / "listener.pid", {}) or {}).get("pid")
        tail = (r.stdout or r.stderr).strip().splitlines()[-1:] or [""]
        if r.returncode == 0 and after and after != before and pid_alive(after):
            return i18n.t("server.deploy.listener_handed", before=before or '-', after=after)
        if r.returncode == 3:                   # others' uncommitted listener files: ListenerCatchup hands over later
            return i18n.t("server.deploy.listener_deferred_warn", tail=tail[0][:160])
        return i18n.t("server.deploy.listener_not_handed", tail=tail[0][:200])

    def settled_pid(self, secs=45, young=20):
        """launchd's pid, waiting out a relaunch in progress: no pid yet, or a process started under YOUNG seconds ago
 that has not written its service record (it is still importing; live it was kicked a second time)."""
        end = now() + secs
        while True:
            pid = self.ld.pid()
            st = read(self.p.status, {}) or {}
            began = self.ld.started(pid) if pid else None
            settled = pid and (st.get("pid") == pid or not began or now() - began >= young)
            if settled or now() >= end:
                return pid
            time.sleep(self.poll)

    def _request(self, own, old, t0, wait_min, deadline_min, idle_min):
        rid = uuid.uuid4().hex[:8]
        write(self.p.request, {"id": rid, "state": "pending", "files": own, "requested": t0, "by": os.environ.get("DISPATCH_JOB", ""),
                               "deadline": t0 + deadline_min * 60, "idle_by": t0 + idle_min * 60})
        self.say(i18n.t("server.deploy.requested", rid=rid, old=old))
        voice_end = None
        while now() - t0 < wait_min * 60 or (voice_end is not None and now() < voice_end):
            if activity.hold(state=self.p.state):     # the service defers on voice: that time does not count
                if voice_end is None:
                    self.say(i18n.t("server.deploy.voice_gap", voice_max_min=self.voice_max_min))
                    voice_end = now() + self.voice_max_min * 60
                if now() < voice_end:
                    t0 = max(t0, now() - wait_min * 60 + 60)
            if in_exam(now()):                          # nor does his test or interview, however long
                t0 = now()
            req = read(self.p.request, {}) or {}
            if req.get("id") != rid:
                break
            if req.get("state") == "failed":
                raise Failed(2, i18n.t("server.deploy.service_import_failed", error=req.get('error', '')[-600:]))
            if req.get("state") in ("restarting", "up") or self.ld.pid() not in (old, None):
                return
            if not self.service_fresh():
                # the service may have taken the request and gone down since it was read above (this process stalled in
                # between): a kick now would kill its successor and roll a good version back (23:35)
                again = read(self.p.request, {}) or {}
                if again.get("id") == rid and again.get("state") != "pending" or self.ld.pid() not in (old, None):
                    continue
                if self.relaunched(old):
                    return
                self.say(i18n.t("server.deploy.heartbeat_stopped"))
                break
            time.sleep(self.poll)
        else:
            self.say(i18n.t("server.deploy.not_taken", wait_min=wait_min))
        self.voice_clear(i18n.t("server.deploy.kickstart_why", rid=rid))
        self.ld.kick()

    def relaunched(self, old) -> bool:
        """OLD exited without taking the request (it was already restarting itself on the same commit,): give
 launchd RELAUNCH_SEC to bring its successor up. False while OLD still runs (hung) or when nobody comes."""
        end = now() + RELAUNCH_SEC
        while not pid_alive(old) and now() < end:
            if self.ld.pid() not in (old, None):
                return True
            time.sleep(min(self.poll, 0.5))
        return False

    def _kick_when_idle(self, old, idle_min):
        """Old code, a hung or stopped service: wait (bounded) until no chat turn runs, then kickstart."""
        end, calm = now() + idle_min * 60, 0
        while old and now() < end and calm < 2:
            calm = 0 if self.ld.busy(old) else calm + 1
            if calm < 2:
                time.sleep(max(self.poll, 5) if calm == 0 else self.poll)
        self.voice_clear(i18n.t("server.deploy.kickstart_refused"))
        self.say(i18n.t("server.deploy.not_accepting",
                        state=i18n.t("server.deploy.idle") if calm >= 2 else i18n.t("server.deploy.due")))
        self.ld.kick()

    def confirm(self, old, t0, own) -> str:
        end, pid, ready = now() + READY_SEC, None, 0
        while True:             # look once more after the deadline: a deploy frozen past it must still see the service
            pid = self.ld.pid()
            st = read(self.p.status, {}) or {}
            if pid and pid != old and st.get("pid") == pid and st.get("ready_at", 0) >= t0 - 1:
                ready = st.get("ready_at", 0)
                break
            if now() >= end:
                raise Failed(3, i18n.t("server.deploy.not_ready", secs=int(READY_SEC), pid=pid))
            time.sleep(self.poll)
        time.sleep(HEALTH_SEC)
        st = read(self.p.status, {}) or {}
        how = ""
        if self.ld.pid() != pid or not pid_alive(pid) or st.get("pid") != pid:
            # this deploy was frozen (SIGSTOP) in the wait above while another redeploy replaced
            # the new process; resumed, it took that for a crash, "rolled back" and restarted a healthy service again.
            # Only a redeploy request that is up on exactly that process counts; a crash relaunched by KeepAlive fails.
            # This deploy's own request counts too (>=): asked while another one's restart was under way, it took that
            # one's process for its own and then replaced it itself (a good release rolled back).
            later, req = self.ld.pid(), read(self.p.request, {}) or {}
            if not (later and later != pid and pid_alive(later) and st.get("pid") == later
                    and st.get("ready_at", 0) > ready and req.get("requested", 0) >= t0
                    and req.get("state") == "up" and req.get("new_pid") == later):
                raise Failed(3, i18n.t("server.deploy.exited_again", pid=pid, secs=int(HEALTH_SEC)))
            pid, how = later, i18n.t("server.deploy.replaced", id=req.get('id', '?'), later=later)
        began = self.ld.started(pid) or st.get("started") or 0
        stale = [f for f in own if _mtime(self.p.ws / f) > began + 1]
        if stale:
            raise Failed(3, i18n.t("server.deploy.unfinished_files") + ", ".join(stale))
        return self.line(old, pid, st, began, own, how)

    def line(self, old, pid, st, began, own, how="") -> str:
        alive = i18n.t("server.deploy.alive_after", secs=HEALTH_SEC) if old is not None or not how else i18n.t("server.deploy.alive")
        return (i18n.t("server.deploy.done_line", mark=DONE_MARK, how=i18n.t("server.deploy.how", how=how) if how else '',
                       old=old or '-', pid=pid, began=hm(began), ready=hm(st.get('ready_at')), head=str(st.get('head'))[:10],
                       alive=alive)
                + (i18n.t("server.deploy.loaded", n=len(own)) if own else ""))

    def rollback(self, own):
        good = (read(self.p.last_good, {}) or {}).get("head")
        if not good:
            raise Failed(4, i18n.t("server.deploy.no_good"))
        changed = []
        for f in own:
            if subprocess.run(["git", "-C", str(self.p.ws), "diff", "--quiet", good, "HEAD", "--", f]).returncode == 0:
                continue
            r = subprocess.run(["git", "-C", str(self.p.ws), "show", f"{good}:{f}"], capture_output=True, timeout=30)
            if r.returncode:
                continue        # a file new since the good version: the old code never imports it
            (self.p.ws / f).write_bytes(r.stdout)
            changed.append(f)
        if changed:
            msg = (i18n.t("server.deploy.revert_title", good=good[:10])
                   + "\n".join(i18n.t("server.deploy.revert_item", i=i, f=f, good=good[:10])
                               for i, f in enumerate(changed, 1)))
            git(self.p.ws, "add", "--", *changed, check=True)
            git(self.p.ws, "commit", "--no-verify", "-q", "-m", msg, "--", *changed, check=True)
        self.say(i18n.t("server.deploy.rollback_say", files=', '.join(changed) or i18n.t("server.deploy.none_same"), good=good[:10]))
        return changed, good


def status_text(paths=None) -> str:
    p = paths or Paths()
    st, good, req = read(p.status, {}) or {}, read(p.last_good, {}) or {}, read(p.request, {}) or {}
    alive = "alive" if pid_alive(st.get("pid")) else "GONE"
    return (f"service pid {st.get('pid')} ({alive}) started {hm(st.get('started'))} ready {hm(st.get('ready_at'))} "
            f"beat {hm(st.get('beat'))} idle {st.get('idle')} head {str(st.get('head'))[:10]}\n"
            f"last good {str(good.get('head'))[:10]} (pid {good.get('pid')}, {hm(good.get('at'))})\n"
            f"last request {req.get('id', '-')} {req.get('state', '-')} {hm(req.get('requested'))} files {req.get('files', [])}"
            + (f" stale {st['stale']}" if st.get("stale") else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("redeploy", help="restart the service safely so committed code is loaded, read back, roll back")
    r.add_argument("--files", nargs="*", help="files this change deploys (default: .py changed since the service's head)")
    r.add_argument("--after-pid", type=int, help="wait for this process (the turn that asked) to exit first")
    r.add_argument("--wait-min", type=float, default=25, help="how long the service may take to honour the request")
    r.add_argument("--deadline-min", type=float, default=10, help="others' half-written files are waited on this long")
    r.add_argument("--idle-min", type=float, default=20, help="a busy chat is waited on this long, then restarted anyway")
    r.add_argument("--restart", action="store_true", help="restart even when nothing changed")
    r.add_argument("--voice-max-min", type=float, default=VOICE_MAX_MIN,
                   help="a sentence in flight is waited on this long at most for a gap, then the switch goes ahead")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(status_text())
        return 0
    try:
        Deployer(voice_max_min=a.voice_max_min).redeploy(a.files, a.after_pid, a.wait_min, a.deadline_min, a.idle_min,
                                                         a.restart)
        return 0
    except Failed as e:
        Paths().note(f"FAILED ({e.code}): {e}")
        print(("⚠️ " if e.code == 3 else "❌ ") + str(e))
        return e.code


if __name__ == "__main__":
    sys.exit(main())
