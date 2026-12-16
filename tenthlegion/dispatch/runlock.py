#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Mac-wide test run lock: one tests/run.py at a time on this whole Mac, every worktree included.

five tests/run.py from four agents ran at once (their machine slots let up to 8 benchmarks
through while the governor saw "room"), 33-native booted a simulator again each time one run was stopped, load 434 on
10 cores, and the Tenth Legion service starved (chat posts retried 10 times, Discord dropped twice, 8787 silent 10-20 s).

1. One lock file for the Mac, plus a side lane (SIDE) only a run estimated under SIDE_MAX_SEC may take, only while
 the user is away, the governor's judge says room and the service is not starving (side_ok) (queue ordered by estimated finish: queued at + the run's estimated seconds, EST from
 tests/run.py; heavylock.tickets): <main checkout>/tests/private/deps/slot-testrun.lock (heavylock.DIR, shared by every
 worktree), FIFO tickets in testrun-queue/ (heavylock.acquire with this lock and queue). A frozen waiter keeps its
 place but never blocks the head.
2. Everything a run starts runs under it: benchmark 33 takes the heavy lock inside the run, so at most one test run
 and at most one simulator exist; a nested run.py / front.py under a held run (HELD_ENV) passes straight through.
3. Gate: the run starts only while the Mac is under the governor's severe line and LOAD_MAX and the starvation self-check
 (core/starve.py, state/starve.json `in_episode`) is quiet; after GATE_MAX_SEC it goes ahead unless the load is still
 past LOAD_MAX (then after GATE_LAST_SEC), memory pressure is critical or the service is starving.
4. No respawn of an orphan: a ticket whose dispatched job (DISPATCH_JOB) has ended or is frozen never takes the lock
 (ended: the run exits 3 instead of starting; frozen: it is skipped at the head), so stopping one run does not
 start a stale one behind it.
5. A run whose job is frozen while others queue is ended by the governor (heavylock.revoke with this lock), its
 benchmarks swept by run.py's own SIGTERM handler.
CLI: runlock.py status. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import heavylock  # noqa: E402
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

LOCK = heavylock.DIR / "slot-testrun.lock"
QUEUE = heavylock.DIR / "testrun-queue"
HELD_ENV = "TENTHLEGION_TESTRUN_HELD"
GATE_MAX_SEC = float(os.environ.get("TENTHLEGION_TESTRUN_GATE_MAX") or 900)
GATE_LAST_SEC = 4 * GATE_MAX_SEC             # past LOAD_MAX it waits on until here, then goes (each start inside is paced anyway)
STATE = jvhome.state()
STARVE = STATE / "starve.json"
JOBS = STATE / "dispatch"


def starving() -> str:
    """Why the service is starving now (core/starve.py's record), '' when it is not."""
    try:
        st = json.loads(STARVE.read_text())
    except (OSError, ValueError):
        return ""
    if not st.get("in_episode"):
        return ""
    return "; ".join((st.get("active") or {}).values()) or str(((st.get("episodes") or [{}])[-1]).get("why") or "starving")


def job_state(job_id) -> str:
    """'live' / 'frozen' / 'ended' for a dispatched job id, 'live' for anything else (a terminal session's run)."""
    if not job_id or not str(job_id).startswith("J"):
        return "live"
    try:
        job = json.loads((JOBS / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        return "live"
    if job.get("status") not in ("queued", "running"):
        return "ended"
    return "frozen" if (job.get("paused") or {}).get("kind") in ("run", "park") else "live"


def gate(started, say) -> bool:
    """True when a test run may start now: the service is not starving and the Mac is not past the governor's severe
 line (load per core at LOAD_SEVERE, memory critical, swap full) nor LOAD_MAX. Not on mere 'tight': the lane already admits one
 run, and waiting on tight while agents themselves keep the load up stalled the whole queue (10 waiting,
 lane idle). After GATE_MAX_SEC only the load line, memory pressure critical or starvation still hold it, the load line
 no longer than GATE_LAST_SEC."""
    if os.environ.get("TENTHLEGION_HEAVY_GOV") == "0":
        return True                          # benchmarks of the lock itself: the order is under test
    why = starving()
    if not why:
        try:
            import governor
            snap = governor.snapshot()
            hot = snap["load1"] >= governor.LOAD_MAX * max(1, snap["ncpu"])
            why = governor.severe_why(snap) or (f"load {snap['load1']:.0f} on {snap['ncpu']} cores" if hot else "")
            if not why:
                return True
            if time.time() - started >= (GATE_LAST_SEC if hot else GATE_MAX_SEC) and snap.get("level") != 4:
                say(f"runlock: waited {(time.time() - started) / 60:.0f} min for the Mac to cool down; going ahead ({why})")
                return True
        except Exception:                    # noqa: BLE001 (no judge -> never block forever)
            return True
    say(f"runlock: Mac busy ({why}); the test run waits")
    return False


AWAY_MIN = 20                                # minutes with no keyboard / mouse input = he is away from the Mac
NATIVE = {"33"}                              # benchmarks that boot iOS simulators (~200 processes, load near 400)


def hid_idle_min():
    """Minutes since the last keyboard / mouse input on this Mac (None if unreadable)."""
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r'"HIDIdleTime" = (\d+)', out)
        return int(m.group(1)) / 6e10 if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def native_hold(idle=None, snap=None) -> str:
    """Why a simulator benchmark must not start now ('' = it may): only while the user is away from the Mac and the
 Mac has room (a test run's 33-native booted ~200 simulator
 processes, load 393, while he sat at the Mac). TENTHLEGION_RUN_33=1 (he asked for it now) overrides."""
    if os.environ.get("TENTHLEGION_RUN_33") == "1":
        return ""
    idle = hid_idle_min() if idle is None else idle
    if idle is not None and idle < AWAY_MIN:
        return f"{owner.ref()} is at the Mac (last input {idle:.0f} min ago)"
    try:
        import governor
        snap = snap or governor.snapshot()
        return heavylock.busy(snap)
    except Exception:                        # noqa: BLE001 (no judge: his presence alone decides)
        return ""


SIDE = heavylock.DIR / "slot-testrun-side.lock"   # the second, short-run-only lane
SIDE_MAX_SEC = 120                                # a run estimated under this may take it
SIDE_EVERY = 30                                   # how often a queued short run looks at the side lane again
KEYS = heavylock.DIR / "testrun-keys"             # <pid>.json: the benchmarks a queued or running tests/run.py covers


def note_keys(keys):
    """Record which benchmarks this run covers (read by superseded; removed at exit)."""
    import atexit
    KEYS.mkdir(parents=True, exist_ok=True)
    path = KEYS / f"{os.getpid()}.json"
    path.write_text(json.dumps({"keys": sorted(set(keys)), "ts": time.time()}))
    atexit.register(lambda: path.unlink(missing_ok=True))


def keys_of(pid):
    try:
        return set(json.loads((KEYS / f"{int(pid)}.json").read_text())["keys"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def superseded(owner, pid=None):
    """A newer run of the same dispatched job, queued or running, whose benchmarks cover this waiting run's: its pid, else
 None. It tests the same or newer files, so this one would only repeat it (one job once had 5 full runs queued)."""
    pid = pid or os.getpid()
    mine = keys_of(pid)
    if not owner.startswith("J") or not mine:
        return None
    try:
        since = json.loads((KEYS / f"{pid}.json").read_text())["ts"]
    except (OSError, ValueError, KeyError):
        return None
    others = [t for t in heavylock.tickets(QUEUE)] + [h for h in (heavylock.holder(LOCK), heavylock.holder(SIDE)) if h]
    for t in others:
        other = t.get("pid")
        if t.get("owner") != owner or other in (None, pid) or not heavylock._alive(other):
            continue
        theirs = keys_of(other)
        try:
            newer = json.loads((KEYS / f"{int(other)}.json").read_text())["ts"] > since
        except (OSError, ValueError, KeyError, TypeError):
            newer = False
        if theirs and newer and mine <= theirs:
            return other
    return None


def side_ok(est, idle=None, snap=None) -> bool:
    """True when a short run (EST seconds) may use the side lane beside the holder: estimated under SIDE_MAX_SEC, Mr
 the user is away from the Mac, the governor's judge says room, and the service is not starving."""
    if not est or est >= SIDE_MAX_SEC or os.environ.get("TENTHLEGION_HEAVY_GOV") == "0" or starving():
        return False                         # (HEAVY_GOV=0: benchmarks of the lane itself, the order is under test)
    idle = hid_idle_min() if idle is None else idle
    if idle is None or idle < AWAY_MIN:
        return False
    try:
        import governor
        snap = snap or governor.snapshot()
        return governor.judge(snap)[0] == "room"
    except Exception:                        # noqa: BLE001 (no judge: no second lane)
        return False


def take_side(label, owner):
    """The side lane's lock file if free now (holder written into it), else None."""
    import fcntl
    fh = open(SIDE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate(0)
    fh.write(json.dumps({"pid": os.getpid(), "owner": owner, "label": label, "since": time.time(), "lane": "side"}))
    fh.flush()
    return fh


def acquire(label, say=None, est=None, keys=None):
    """Queue for and take the Mac's test run lock; returns the locked file (hold it for the whole run), or None when
 this process may go straight on (nested under a held run). Exits 3 when the owning job ended meanwhile."""
    if os.environ.get(HELD_ENV):
        return None
    say = say or (lambda m: (sys.stdout.write(m + "\n"), sys.stdout.flush()))
    owner = os.environ.get("DISPATCH_JOB") or f"pid{os.getppid()}"
    side, last, by = [], [0.0], []
    keys and note_keys(keys)

    def covered():
        """True once a newer run of the same job covers these benchmarks (checked every poll while queued)."""
        other = keys and superseded(owner)
        other and by.append(other)
        return bool(other)

    def try_side():
        """Take the side lane if this short run may now (checked on joining and every SIDE_EVERY s while queued)."""
        if time.time() - last[0] < SIDE_EVERY:
            return False
        last[0] = time.time()
        fh = side_ok(est) and job_state(owner) == "live" and take_side(label, owner)
        if fh:
            side.append(fh)
            say(f"runlock: short run (~{est:.0f} s) takes the side lane beside the holder (he is away, the Mac has room)")
        return bool(fh)
    if not try_side():
        fh = heavylock.acquire(label, owner=owner, say=say, lock=LOCK, queue=QUEUE, clear=lambda _say: None,
                               gate=lambda started, tell: job_state(owner) == "live" and gate(started, tell),
                               stay=lambda: job_state(owner) != "ended" and not covered() and not try_side(), est=est)
    fh = side[0] if side else fh
    if fh is None and by:
        say(f"runlock: superseded: the newer run pid {by[0]} of job {owner} covers these benchmarks ({' '.join(sorted(keys, key=str))}) "
            f"on the same or newer files; read its result, this queued run does not start")
        sys.exit(3)
    if fh is None:
        say(f"runlock: job {owner} has ended; this queued test run does not start")
        sys.exit(3)
    os.environ[HELD_ENV] = str(os.getpid())   # benchmarks and nested runners inherit it
    return fh


def status_line() -> str:
    h, line = heavylock.holder(LOCK), heavylock.tickets(QUEUE)
    who = (i18n.t("server.runlock.holder", owner=h.get('owner') or 'pid ' + str(h.get('pid')), label=h.get('label', ''), strftime=time.strftime('%H:%M', time.localtime(h.get('since') or time.time())))) if h else i18n.t("server.runlock.idle")
    side = heavylock.holder(SIDE)
    return i18n.t("server.runlock.status", who=who, len=len(line)) + \
        (i18n.t("server.runlock.queue", join=', '.join((t['owner'] for t in line))) if line else "") + \
        (i18n.t("server.runlock.side", owner=side.get('owner'), label=side.get('label', '')) if side else "")


if __name__ == "__main__":
    print(status_line())
