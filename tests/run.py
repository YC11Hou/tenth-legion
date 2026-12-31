#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Single entry for the benchmarks: `tests/run.py [-j N] all | N [N...] | list`. All are free: no model calls, no live service.

Each benchmark is tests/<N>-<name>/run.py and picks its own interpreter (service python 3.9, Playwright python);
`all` runs every one even after a failure and ends with a summary table; the exit code is non-zero if any failed.
Several benchmarks run in parallel (-j caps one call, default MACHINE_MAX; -j 1 = one after another), slowest
first; the ones sharing a resource (GROUPS: the real Notes app, browsers; ALONE_IN) never overlap. Each run records which repo
files the benchmark's processes opened (tests/deptrace/) into tests/private/deps/<N>.txt for tests/affected.py, and
its time into tests/private/bench-times.json, and on a pass the content hash of those files (<N>.pass): with
--skip-fresh a benchmark whose inputs are byte-identical to its last green run is skipped (the git hooks use this).
A single benchmark with extra args runs in the foreground as before.
One benchmark never runs twice at once across processes: a second caller waits for the first and reuses its green
result on byte-identical inputs (shared). The limits hold for the whole Mac, not per call: every benchmark takes a
machine slot (MACHINE_MAX, TENTHLEGION_TESTS_MACHINE_JOBS) and its GROUPS slots from lock files shared by all concurrent
run.py processes (four agents' runs at once, load 205). How many run at once is this Mac's live
headroom, not a fixed number (a fixed 3 for the whole Mac
queued a whole affected set): MACHINE_FLOOR always may run, each one more only while the dispatch governor's own
judge (tenthlegion/dispatch/governor.py) says there is room for its measured peak memory (tests/private/bench-mem.json).
While the whole Mac asks for more memory than it has (past_total) one runs at a time, by night too.
Each benchmark runs in its own process group, swept when it ends or run.py is stopped, so no Playwright driver / browser outlives it (orphans from 11-27).
"""
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402
# Test servers listen on localhost: never send that through the macOS system proxy (the proxy app dropped them).
LOCAL = "127.0.0.1,localhost,::1"
# A git hook exports where its repo is; a benchmark's own `git init` / `git -C tmp` must never act on that repo
# (one run from a worktree hook set core.bare = true in the main repo's config).
GIT_REPO_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE")
BENCH = {p.name.split("-", 1)[0]: p for p in sorted(HERE.iterdir()) if p.is_dir() and p.name[:1].isdigit() and (p / "run.py").exists()}
# resource -> (benchmarks using it, how many of them may run at once)
GROUPS = {"notes": ({"1", "2", "17", "24"}, 1),    # real Notes.app: live reads, TenthLegionTest-* folders, call-count timing gates
          "browser": ({"4", "8", "10", "11", "12", "14", "15", "41"}, 5),   # pages of the run's one shared WebKit (page_browser)
          "speech": ({"16"}, 1),                     # real `say` / Whisper: the speech engine crashes under load
          "xcode": ({"33"}, 1)}                      # simulators + xcodebuild: one native bench at a time on the Mac
# benchmarks running at once on the whole Mac, across every concurrent run.py: up to MACHINE_MAX, beyond MACHINE_FLOOR
# only while the governor's judge sees room for one more (memory, pressure, swap, load per core: Mac-size relative)
MACHINE_MAX = int(os.environ.get("TENTHLEGION_TESTS_MACHINE_JOBS") or max(2, (os.cpu_count() or 4) // 2))
MACHINE_FLOOR = min(2, MACHINE_MAX)
RAMP_SEC = 20                    # a benchmark started this recently has not reached its peak: its estimate is held back
NEED_DEFAULT, NEED_CLAMP = {"browser": 1 << 30}, (300 << 20, 4 << 30)   # bytes, before a benchmark's peak is measured
sys.path.insert(0, str(ROOT / "tenthlegion" / "dispatch"))
import governor  # noqa: E402 (the one headroom judge: dispatched agents and tests weigh this Mac the same way)
# a benchmark that must have a whole group to itself. 4 was one while every page test launched its own browsers; now they
# share one browser and one budget of page tasks (page_jobs), so it runs beside the others (12/15: it held them back 150 s)
ALONE_IN = {}
# benchmarks that make real speech (say, Whisper, the live Doubao service): never run while the user sleeps
#; tenthlegion/core/nightly.py runs them in its day pass. TENTHLEGION_TESTS_LOUD=1 overrides.
LOUD, QUIET_HOURS = {"16"}, (23, 8)
sys.path.insert(0, str(ROOT / "tenthlegion" / "dispatch"))
import heavylock  # noqa: E402 (simulators / xcodebuild: one Mac-wide FIFO lock, shared with agents' own sim work)
import runlock  # noqa: E402 (one tests/run.py at a time on the whole Mac, every worktree)
# Mac-wide slot files live in the main checkout, so runs from a worktree count too (a worktree's
# run.py used its own tests/private/deps, saw none of main's runs, load 165 on 10 cores)
SLOTS = heavylock.DIR
XCODE = {"33"}                   # takes heavylock (not a GROUPS slot) before its other slots
# browser-driven page tests of one run (one run.py / front.py process) at a time on the whole Mac, before its other
# slots
PAGES = GROUPS["browser"][0] | {"16"}
PAGE_LOCK, PAGE_ENV = SLOTS / "slot-pages-0.lock", "TENTHLEGION_PAGE_SLOT_HELD"
_PAGE, _PAGE_MUTEX = {"fh": None, "n": 0}, threading.Lock()
PRIVATE = HERE / "private"
DEPS, TIMES, MEM = PRIVATE / "deps", PRIVATE / "bench-times.json", PRIVATE / "bench-mem.json"


PAGE_TOKENS_ENV = "TENTHLEGION_PAGE_TOKENS"   # the page tasks' own budget (make_tokens)
PAGE_WAIT = GROUPS["browser"][0]         # page benchmarks: their tasks mostly wait on timers and paint


def page_jobs(n):
    """Page tasks at once where N ordinary ones may run: one uses ~0.15 of a core (4-ui 12/15: 107 CPU s over 750 task s),
 but each WebKit worker brings its own renderer and GPU processes, so never more than three on the whole Mac."""
    return min(3, 2 * n)


BENCH_JOBS_ENV = "TENTHLEGION_BENCH_JOBS"   # how wide one benchmark's own pool may go (tests/common.py bench_jobs)


def bench_env(key):
    env = {k: v for k, v in os.environ.items() if k not in GIT_REPO_VARS}
    width = page_jobs(machine_cap()) if key in PAGE_WAIT else machine_cap()
    env.setdefault(BENCH_JOBS_ENV, str(width))   # its internal pools follow the Mac-wide cap (5, 2 at the Mac)
    if key in PAGE_WAIT and os.environ.get(PAGE_TOKENS_ENV):
        env[common.TOKENS_ENV] = os.environ[PAGE_TOKENS_ENV]
    for k in ("NO_PROXY", "no_proxy"):
        env[k] = ",".join(x for x in (env.get(k), LOCAL) if x)
    env.setdefault("TENTHLEGION_LOCAL_TZ", "UTC")   # benchmarks assume the record clock's zone
    env.setdefault("TZ", "UTC")   # and a system clock on the record zone: some cases stamp records with naive local time
    env.setdefault("TENTHLEGION_MATTERS", str(PRIVATE / "matters-bench.json"))   # matters ledger: never the live one
    env.setdefault("TENTHLEGION_MATTERS_READERS", "none")                         # and never his real SMS / mail / WeChat
    env.setdefault("TENTHLEGION_NET_BACKLOG", str(PRIVATE / f"netbacklog-{key}.json"))   # net backlog: never the live one
    env.setdefault("TENTHLEGION_REMINDERS", str(PRIVATE / f"reminders-{key}.json"))     # reminder ledger: never the live one
    env.setdefault("TENTHLEGION_DRAFTS", str(PRIVATE / f"drafts-{key}.json"))           # draft ledger: never his mailboxes
    env.setdefault("TENTHLEGION_QUIET_DIR", str(PRIVATE / f"quiet-{key}"))              # lines kept off the chat: never the live log
    if key in PAGES:
        env.setdefault(PAGE_ENV, str(os.getpid()))   # a nested run.py / front.py under it does not queue on our own slot
    trace = DEPS / f"{key}.d"
    if trace.exists():
        for f in trace.iterdir():
            f.unlink()
    env.update(TENTHLEGION_DEP_TRACE=str(trace), TENTHLEGION_DEP_ROOT=str(ROOT), **common.trace_env(str(SLOTS.parent / "gate" / "speed")),
               PYTHONPATH=os.pathsep.join(x for x in (str(HERE / "deptrace"), env.get("PYTHONPATH")) if x),
               PATH=common.direct_path(str(SLOTS.parent / "gate" / "speed"), env.get("PATH", os.defpath)))
    return env


def save_trace(key, ok):
    """Keep what benchmark KEY opened and ran this run as deps/KEY/<time>.txt (the newest three are read by
 tests/affected.py, so a code path one run happened to skip is still known)."""
    trace, runs = DEPS / f"{key}.d", DEPS / key
    lines = set()
    for f in trace.glob("*.txt") if trace.exists() else ():
        lines.update(l for l in f.read_text(errors="replace").splitlines() if l)
        f.unlink()
    if not lines:
        return
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{time.strftime('%Y%m%d-%H%M%S')}-{'pass' if ok else 'fail'}.txt").write_text("\n".join(sorted(lines)) + "\n")
    for old in sorted(runs.glob("*.txt"))[:-3]:
        old.unlink()


def load_times():
    try:
        return json.loads(TIMES.read_text())
    except (OSError, ValueError):
        return {}


def quiet_now():
    """True between QUIET_HOURS on the user's local clock (tenthlegion/core/localtz.py: config.local.json, not this run's
 pinned $TENTHLEGION_LOCAL_TZ), whatever the system zone."""
    sys.path.append(str(ROOT / "tenthlegion"))
    from core import localtz
    from datetime import datetime
    from zoneinfo import ZoneInfo
    h = datetime.now(ZoneInfo(localtz._from_config())).hour
    start, end = QUIET_HOURS
    return h >= start or h < end


def need(key):
    """Memory benchmark KEY takes at its peak: last measured (bench-mem.json), else its group's default, clamped."""
    try:
        got = json.loads(MEM.read_text()).get(BENCH[key].name)
    except (OSError, ValueError):
        got = None
    if not got:
        got = max([NEED_DEFAULT.get(g, NEED_CLAMP[0]) for g, (members, _) in GROUPS.items() if key in members] or [NEED_CLAMP[0]])
    return int(min(max(got, NEED_CLAMP[0]), NEED_CLAMP[1]))


def save_need(key, peak):
    """Keep KEY's measured peak (bytes) for the next admission; written whole and replaced (several runs write it)."""
    try:
        data = json.loads(MEM.read_text())
    except (OSError, ValueError):
        data = {}
    data[BENCH[key].name] = int(peak)
    tmp = MEM.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, MEM)


_SNAP = {"at": 0.0, "snap": None}
_SNAP_LOCK = threading.Lock()


def snapshot():
    """The governor's view of this Mac, shared by all waiting threads for a few seconds (it takes ~1 s of iostat)."""
    with _SNAP_LOCK:
        if time.time() - _SNAP["at"] > 3 or _SNAP["snap"] is None:
            _SNAP.update(snap=governor.snapshot(), at=time.time())
        return _SNAP["snap"]


def machine_holders(mine=()):
    """(started, need) of every Mac-wide slot held now by a live, unfrozen benchmark other than MINE (from the slot
 files; a holder from before need was written counts with the smallest estimate)."""
    out = []
    for i in range(MACHINE_MAX):
        path = SLOTS / f"slot-machine-{i}.lock"
        if path in mine:
            continue
        try:
            with open(path, "a+") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    continue                                    # free (released at close)
                except BlockingIOError:
                    fh.seek(0)
                    words = fh.read().split()
        except OSError:
            continue
        st = subprocess.run(["ps", "-o", "stat=", "-p", words[0]], capture_output=True, text=True).stdout.split() \
            if words and words[0].isdigit() and words[0] != str(os.getpid()) else []
        if st and all(x.startswith("T") for x in st):
            continue                                            # frozen by the governor: uses no CPU
        out.append((float(words[2]) if len(words) > 2 else 0.0, int(words[1]) if len(words) > 1 else NEED_CLAMP[0]))
    return out


# The merge queue's batch and an agent's quick gate (tests/gate.py) never run beside whole benchmarks (the
# night run and a batch at once, load 163): while one holds its lock no benchmark starts here, what runs ends first.
YIELD_MAX = 1800                 # a gate holding its lock this long is hung: the run goes on beside it
COOL_SEC = 300                   # a lone benchmark waits this long for the load to fall, then runs anyway
GATE_ENV = "TENTHLEGION_GATE_HELD"


def gate_holder():
    """Pid of the live, unfrozen tests/gate.py or merge round holding a gate lock on this Mac, '' when there is none."""
    if os.environ.get(GATE_ENV):
        return ""
    d = Path(os.environ.get("TENTHLEGION_GATE_DIR") or SLOTS.parent / "gate")
    for p in sorted(d.glob("slot-gate-*.lock")):
        try:
            with open(p) as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    continue
                except BlockingIOError:
                    pid = fh.read().strip()
        except OSError:
            continue
        st = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip() if pid.isdigit() else ""
        if st and not st.startswith("T"):
            return pid
    return ""


def yield_to_gate(say, what, every=2.0):
    """Wait while a gate runs, saying so with the time when it starts and ends; returns the seconds waited."""
    t0, pid = time.time(), gate_holder()
    if not pid:
        return 0.0
    say(f"run: {time.strftime('%H:%M:%S')} {what} queues: the merge queue's tests are running (pid {pid})")
    while gate_holder():
        if time.time() - t0 >= YIELD_MAX:
            say(f"run: {time.strftime('%H:%M:%S')} {what} waited {YIELD_MAX / 60:.0f} min for that gate; going on beside it")
            break
        time.sleep(every)
    else:
        say(f"run: {time.strftime('%H:%M:%S')} {what} goes on after {time.time() - t0:.0f} s in the queue")
    return time.time() - t0


idle_min = runlock.hid_idle_min       # minutes since his last keyboard / mouse input (None = unknown); tests pin it


def machine_cap(idle=None):
    """Benchmarks allowed at once on the Mac now: MACHINE_MAX, halved while the user is at the Mac (input within
 runlock.AWAY_MIN), at least one."""
    idle = idle_min() if idle is None else idle
    return max(1, MACHINE_MAX // 2) if idle is not None and idle < runlock.AWAY_MIN else MACHINE_MAX


NIGHT_ENV = "TENTHLEGION_NIGHT_RUN"         # when the night pass's window ends (tenthlegion/core/nightly.py)
LEFT = set()                           # benchmarks of this run not finished yet


def night_left() -> float:
    """Seconds the night pass still has; 0 for any other run and past the window."""
    try:
        return max(0.0, float(os.environ.get(NIGHT_ENV) or 0) - time.time())
    except ValueError:
        return 0.0


def behind() -> bool:
    """The night pass would not get through before its window ends, one benchmark at a time: only then it may go wider."""
    left = night_left()
    if not left:
        return False
    try:
        cost = json.loads(COST.read_text())
    except (OSError, ValueError):
        cost = {}
    return sum((cost.get(BENCH[k].name) or {}).get("wall", 60) for k in list(LEFT)) > left


def past_total(snap) -> bool:
    """The whole Mac asks for more memory than the governor's line: one benchmark at a time, at night too
."""
    return (snap.get("asked") or 0) > governor.DEMAND_FULL * snap.get("total", 0)


def night_wait() -> str:
    """Why the night pass's next benchmark waits: pages coming back, a pause of the guard, a clock mark; after COOL_SEC
 only an episode or the mark still holds it, and nothing does once the pass is behind."""
    if not night_left() or behind():
        return ""
    str(ROOT / "tenthlegion") in sys.path or sys.path.append(str(ROOT / "tenthlegion"))
    from core import batchguard
    return batchguard.may_start("nightly", COOL_SEC, state=batchguard.state_dir())[1]


def admit(key, others, snap=None, waited=COOL_SEC):
    """True if one more benchmark (KEY) may start beside OTHERS ((started, need) of the running ones): never past the
 governor's load line (a lone one after WAITED COOL_SEC), under MACHINE_FLOOR whatever the memory, else only while the governor judges there is room for KEY's memory, counting the memory the
 ones started in the last RAMP_SEC have yet to take. The same for the line of the whole Mac: five groups
 of the night began at once under it, ours went from 5.5 to 11.7 GB in a minute and the guard ended the pass."""
    if len(others) >= machine_cap():
        return False
    snap = dict(snap or snapshot())
    if governor.over(dict(snap, level=1, paging=0.0)) and (others or waited < COOL_SEC):      # CPU only: memory is judged below
        return False
    coming = sum(n for t, n in others if time.time() - t < RAMP_SEC)
    if past_total(dict(snap, asked=(snap.get("asked") or 0) + (coming + need(key) if others and snap.get("asked") else 0))) and len(others) >= (MACHINE_FLOOR if behind() else 1):
        return False
    if len(others) < min(MACHINE_FLOOR, machine_cap()):
        return True
    if heavylock.busy(snap):          # load per core past LOAD_HIGH too, not only memory
        return False
    snap["avail"] -= coming
    return governor.judge(snap, need(key))[0] == "room"


def fingerprint(key):
    """Content hash of every file benchmark KEY depends on (tests/affected.py deps), or None without a trace."""
    sys.path.insert(0, str(HERE))
    import affected
    if affected.trace(key) is None:
        return None
    h = hashlib.sha1()
    for f in sorted(affected.deps(key)):
        p = ROOT / f
        h.update(f.encode() + b"\0" + (hashlib.sha1(p.read_bytes()).digest() if p.is_file() else b"-"))
    return h.hexdigest()


def fresh(key):
    """True if KEY last passed on byte-identical inputs (its.pass file holds the same fingerprint)."""
    p = DEPS / f"{key}.pass"
    try:
        return p.exists() and json.loads(p.read_text())["fp"] == fingerprint(key)
    except (ValueError, KeyError, OSError):
        return False


def _take(path):
    """Lock PATH without waiting and write our pid into it; returns the open file, or (None, holder frozen?) when busy.
 A holder the governor froze (SIGSTOP, state T) would block every other run until it resumes (agents frozen to make room for a test run held the very locks that run waited on), so it counts as absent."""
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.seek(0)
        pid = (fh.read().split() or [""])[0]
        fh.close()
        # A sibling thread holds the lock. A stopped process cannot execute this probe.
        if pid == str(os.getpid()):
            return None, False
        if not pid.isdigit():      # a holder from before pids were written: every other process with it open
            pid = ",".join(x for x in subprocess.run(["lsof", "-t", str(path)], capture_output=True, text=True).stdout.split()
                           if x != str(os.getpid()))
        st = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.split() if pid else []
        return None, bool(st) and all(x.startswith("T") for x in st)
    fh.truncate(0)
    fh.write(str(os.getpid()))
    fh.flush()
    return fh, False


def shared(key, log=None):
    """Hold KEY's cross-process lock; if another run of KEY was going, wait for it and reuse its green result when it
 passed on these exact inputs (several agents ran 16 / 7 / 1 at once, load 248). Returns
 (lock file, reused?)."""
    DEPS.mkdir(parents=True, exist_ok=True)
    noted = False
    while True:
        fh, frozen = _take(DEPS / f"{key}.lock")
        if fh:
            return fh, noted and fresh(key)
        if frozen:
            note = f"run: {BENCH[key].name}: the other run holding it is frozen (governor) -> running here anyway\n"
            (sys.stdout.write(note), sys.stdout.flush()) if log is None else open(log, "a").write(note)
            return None, False
        if not noted:
            note = f"run: {BENCH[key].name} is already running in another process -> waiting to share its result\n"
            (sys.stdout.write(note), sys.stdout.flush()) if log is None else Path(log).write_text(note)
            noted = True
        time.sleep(2)


def slots(key, log=None):
    """Take KEY's Mac-wide slots (one machine slot + one per GROUPS entry, all of a group it is ALONE_IN) at once,
 never holding some while waiting for others (no deadlock between run.py processes). Returns the open lock files."""
    want = [("machine", MACHINE_MAX, 1)] + [(g, cap, cap if ALONE_IN.get(key) == g else 1)
                                             for g, (members, cap) in GROUPS.items() if key in members and g != "xcode"]
    want += [(g, cap, cap) for g in set(ALONE_IN.values()) if ALONE_IN.get(key) == g and key not in GROUPS[g][0]]
    noted, t0 = False, time.time()
    live = lambda m: (sys.stdout.write(m + "\n"), sys.stdout.flush(), log and open(log, "a").write(m + "\n"))
    while True:
        t0 += yield_to_gate(live, BENCH[key].name)
        held, mine, why = [], {}, "other runs hold its group"
        for name, cap, count in want:
            got, free = [], 0
            for i in range(cap):
                path = SLOTS / f"slot-{name}-{i}.lock"
                fh, frozen = _take(path)
                got += [fh] if fh else []
                mine.update({path: fh} if fh and name == "machine" else {})
                free += 1 if fh or frozen else 0          # a frozen holder uses no CPU: its slot counts as free
                if free == count:
                    break
            held += got
            if free < count:
                break
        else:
            others = machine_holders(set(mine))
            calm = night_wait()
            if gate_holder():                             # it took its lock since: both sides take theirs, then look
                why = "the merge queue's tests come first"
            elif calm:
                why = calm
            elif admit(key, others, waited=time.time() - t0):
                for fh in mine.values():                  # what admission of the next one counts this one as
                    fh.truncate(0)
                    fh.write(f"{os.getpid()} {need(key)} {time.time():.0f}")
                    fh.flush()
                if noted:
                    note = f"run: {BENCH[key].name} starts ({len(others) + 1} benchmarks running on this Mac)\n"
                    (sys.stdout.write(note), sys.stdout.flush()) if log is None else open(log, "a").write(note)
                return held
            else:
                line = governor.over(snapshot())
                why = f"no headroom for one more beside {len(others)} running (" + (line or "memory / swap / load, governor judge") + ")"
        for fh in held:
            fh.close()
        if not noted:
            note = f"run: {BENCH[key].name} waits for a free test slot on this Mac ({why})\n"
            (sys.stdout.write(note), sys.stdout.flush()) if log is None else open(log, "a").write(note)
            noted = True
        time.sleep(1)


def _page_release():
    with _PAGE_MUTEX:
        _PAGE["n"] -= 1
        if not _PAGE["n"] and _PAGE["fh"]:
            _PAGE["fh"].close()
            _PAGE["fh"] = None


def page_slot(what, say):
    """Take the Mac-wide page-test slot for WHAT (shared by this process's threads; skipped under a holder's child).
 SAY gets one line naming the holder while it waits; a governor-frozen holder counts as absent. Returns release."""
    if os.environ.get(PAGE_ENV):
        return lambda: None
    SLOTS.mkdir(parents=True, exist_ok=True)
    noted = False
    while True:
        with _PAGE_MUTEX:
            if _PAGE["n"]:
                _PAGE["n"] += 1
                return _page_release
            fh, frozen = _take(PAGE_LOCK)
            if fh:
                fh.truncate(0)
                fh.write(f"{os.getpid()} {time.time():.0f} {os.environ.get('DISPATCH_JOB') or '-'}@{ROOT.name} {what}")
                fh.flush()
            if fh or frozen:
                if frozen:
                    say(f"run: page-test slot holder is frozen (governor) -> {what} runs anyway")
                elif noted:
                    say(f"run: page-test slot taken by {what}")
                _PAGE.update(fh=fh, n=1)
                return _page_release
        if not noted:
            try:
                pid, since, owner, held = (PAGE_LOCK.read_text().split(None, 3) + ["?"] * 4)[:4]
                since = time.strftime("%H:%M:%S", time.localtime(int(since)))
            except (OSError, ValueError):
                pid, since, owner, held = "?", "?", "?", "?"
            say(f"run: {what} waiting for page-test slot held by {owner} ({held}, pid {pid}, since {since})")
            noted = True
        time.sleep(2)


LIVE = {}     # process group of each benchmark running now -> its runaways (pid -> start stamp) seen so far


def sweep(pgid):
    """End whatever a benchmark's process group still holds (a Playwright driver, a test server), and every descendant
 that left the group by setsid (a `wrangler dev` relay): a SIGTERM kills the test before its finally, and four such
 relays lived on 2.4 days holding 1.7 GB."""
    kin = LIVE.pop(pgid, None) or {}
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(0.5)
    if kin:
        now = {pid: (pg, at) for pid, _pp, pg, _r, at in ps_rows()}
        for pid, at in kin.items():
            if pid in now and now[pid][1] == at:     # still the process seen, not a reused pid
                try:
                    os.killpg(now[pid][0], signal.SIGKILL) if now[pid][0] == pid else os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def stop(signum, _frame):
    for pgid in list(LIVE):
        sweep(pgid)
    sys.exit(128 + signum)


def run_one(key, args, log=None):
    d = BENCH[key]
    t0 = time.time()
    lock, reused = shared(key, log) if not args else (None, False)
    if reused and lock:
        lock.close()
        msg = f"run: {d.name} passed in the other run on these exact files -> shared, not run again\n"
        (sys.stdout.write(msg), sys.stdout.flush()) if log is None else open(log, "a").write(msg)
        return 0, time.time() - t0
    heavy = heavylock.acquire(f"tests/run.py {key}", say=(lambda m: (sys.stdout.write(m + "\n"), sys.stdout.flush())) if log is None
                              else (lambda m: open(log, "a").write(m + "\n"))) \
        if key in XCODE and not args and not os.environ.get(heavylock.HELD_ENV) and not heavylock.mine() else None
    # the page-slot wait is printed live also in a parallel run (its log is shown only when the benchmark ends)
    page = page_slot(f"tests/run.py {key}", lambda m: (sys.stdout.write(m + "\n"), sys.stdout.flush(),
                                                       log and open(log, "a").write(m + "\n"))) if key in PAGES else None
    try:
        held = slots(key, log) + ([heavy] if heavy else [])
    except BaseException:
        page and page()
        raise
    try:
        return _run_one(key, args, log, d, t0)
    finally:
        for fh in held + ([lock] if lock else []):
            fh.close()
        page and page()


def ps_rows() -> list:
    """[(pid, ppid, pgid, rss KB, start stamp)] of every process now."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,rss=,lstart="], capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines():
        f = line.split(None, 4)
        if len(f) == 5 and f[0].isdigit():
            rows.append((int(f[0]), int(f[1]), int(f[2]), int(f[3]), f[4].strip()))
    return rows


def group_rss(pgid, procs=None):
    """Resident memory (bytes) of every process in group PGID now; PROCS (a one-item list) keeps the largest count.
 Descendants of the group's leader that left it (setsid) are kept in LIVE[pgid] for sweep."""
    rows = ps_rows()
    mine = [r for _p, _pp, g, r, _a in rows if g == pgid]
    if procs is not None:
        procs[0] = max(procs[0], len(mine))
    kin = LIVE.get(pgid)
    if kin is not None:
        kids, start, group = {}, {p: a for p, _pp, _g, _r, a in rows}, {p: g for p, _pp, g, _r, _a in rows}
        for p, pp, _g, _r, _a in rows:
            kids.setdefault(pp, []).append(p)
        todo, seen = [pgid], set()
        while todo:
            p = todo.pop()
            if p not in seen:
                seen.add(p)
                todo += kids.get(p, [])
        kin.update({p: start[p] for p in seen if group.get(p, pgid) != pgid})
    return sum(mine) * 1024


COST = PRIVATE / "bench-cost.json"


COST_LOCK = threading.Lock()


def save_cost(key, secs, cpu, procs, peak):
    """Measured cost of KEY's last run (wall s, CPU s of its process tree, peak processes, peak MB) in bench-cost.json.
 Benchmarks end in parallel threads and other run.py processes: one lock here, a temp file per thread and process,
 and a failure only logged (a shared temp name raced, the thread died, run_parallel hung 50 min)."""
    with COST_LOCK:
        try:
            try:
                data = json.loads(COST.read_text())
            except (OSError, ValueError):
                data = {}
            data[BENCH[key].name] = {"wall": round(secs, 1), "cpu": round(cpu, 1), "procs": procs,
                                     "cores": round(cpu / max(secs, 0.1), 2), "mb": round(peak / 2**20),
                                     "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            tmp = COST.with_name(f"{COST.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.replace(tmp, COST)
        except OSError as e:
            print(f"run: cost of {BENCH[key].name} not recorded ({e})", flush=True)


HUNG, HUNG_SEC, HUNG_CPU = -999, 600, 1.0   # call's word for it; no line written and under this much CPU for so long


def used(pgid):
    """CPU seconds so far of the processes in group PGID and of those that left it (LIVE)."""
    kin, total = LIVE.get(pgid) or {}, 0.0
    for line in subprocess.run(["ps", "-axo", "pid=,pgid=,time="], capture_output=True, text=True).stdout.splitlines():
        pid, group, spent = line.split(None, 2)
        if int(group) == pgid or int(pid) in kin:
            m, sec = spent.strip().rsplit(":", 1)        # macOS: minutes:seconds, the minutes go on past 60
            total += int(m) * 60 + float(sec)
    return total


class Still:
    """Whether a benchmark that writes to OUT stands still: looked at every EVERY seconds; time in which this run itself
 was stopped does not count."""
    EVERY = 60

    def __init__(self, out):
        self.out, self.seen = out, None
        self.at = self.since = self.due = time.time()

    def hung(self, pgid):
        now = time.time()
        gap, self.at = now - self.at, now
        if gap > 5:                                  # call asks ten times a second: we were paused, or the Mac slept
            self.since += gap
        if now < self.due:
            return False
        self.due = now + self.EVERY
        size, cpu = os.fstat(self.out.fileno()).st_size, used(pgid)
        if self.seen is None or size != self.seen[0] or abs(cpu - self.seen[1]) >= HUNG_CPU:
            self.seen, self.since = (size, cpu), now
        return now - self.since >= HUNG_SEC


def call(cmd, peak=None, cost=None, still=None, **kw):
    """subprocess.call in a new process group that is swept when the benchmark ends; PEAK (a one-item list) gets the
 group's highest resident memory, sampled every 2 s; COST (a dict) gets the tree's CPU seconds (wait4 rusage:
 the child and every descendant reaped below it) and the largest process count seen."""
    p = subprocess.Popen(cmd, start_new_session=True, **kw)
    LIVE[p.pid] = {}
    step, procs, start = 0.5, [1], time.time()   # first samples early: a short run (or a loaded Mac) still gets one
    due = start + step
    try:
        while True:   # the exit is seen within 0.1 s; memory keeps the 0.5 / 1 / 2 s sampling schedule
            pid, status, ru = os.wait4(p.pid, os.WNOHANG)
            if pid:
                p.returncode = os.waitstatus_to_exitcode(status)
                if cost is not None:
                    cost.update(cpu=ru.ru_utime + ru.ru_stime, procs=procs[0], wall=time.time() - start)
                return p.returncode
            if still and still.hung(p.pid):
                return HUNG                          # no cost kept: it measures the wait, not the benchmark
            time.sleep(0.1)
            if time.time() >= due:
                step = min(2, step * 2)
                due = time.time() + step
                rss = group_rss(p.pid, procs)    # also notes descendants that left the group, for sweep
                if peak is not None:
                    peak[0] = max(peak[0], rss)
    finally:
        sweep(p.pid)


# background QoS for every benchmark but the page tests (their 60-80 ms animation / touch checks fail on efficiency
# cores); with nice 15 this keeps the service and his apps ahead of a test run
TASKPOLICY = "/usr/sbin/taskpolicy"


def make_tokens(n):
    """The worker budget all benchmarks of this run share (tests/common.take_slot): N slot files in a dir of its own, its
 path in the env the benchmarks inherit, and page_jobs(N) more for page tasks; a nested run keeps its parent's."""
    if os.environ.get(common.TOKENS_ENV):
        return
    import atexit
    import shutil
    d = PRIVATE / "bench-tokens" / str(os.getpid())
    shutil.rmtree(d, ignore_errors=True)
    for sub, width in ((d, n), (d / "pages", page_jobs(n))):
        sub.mkdir(parents=True)
        for i in range(max(1, width)):
            (sub / f"slot-{i}").touch()
    os.environ[common.TOKENS_ENV], os.environ[PAGE_TOKENS_ENV] = str(d), str(d / "pages")
    atexit.register(shutil.rmtree, d, True)


def pace_tokens(stop, pace=None, every=1.0):
    """Until STOP is set, shrink the run's worker budget while the Mac is over the governor's line and widen it again
 after: one free token per reading is taken out of the pools, at least one is left in each, work going on is not touched."""
    pace, held = pace or governor.Pace(), {}
    dirs = [Path(os.environ[k]) for k in (common.TOKENS_ENV, PAGE_TOKENS_ENV) if os.environ.get(k)]
    while not stop.wait(every):
        why = pace.room(0 if behind() else 1)[1]
        for d in dirs:
            mine, all_ = held.setdefault(d, []), sorted(d.glob("slot-*"))
            if not why:
                mine and mine.pop().close()
            elif len(mine) < len(all_) - 1:
                for p in all_:
                    fh = open(p, "a+")
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        fh.close()
                        continue
                    mine.append(fh)
                    break
    [fh.close() for x in held.values() for fh in x]


def page_browser(keys):
    """Start the one WebKit every page benchmark of this run connects to (its address in the env they inherit); without
 it, or if it does not start, each launches its own as before."""
    sys.path.insert(0, str(HERE / "4-ui"))
    import harness
    if not PAGE_WAIT & set(keys) or os.environ.get(harness.WS_ENV["webkit"]) or not Path(harness.PW_PY).exists():
        return
    import atexit
    srv = harness.BrowserServer("webkit", python=harness.PW_PY)
    atexit.register(srv.stop)
    if srv.ws:
        os.environ[harness.WS_ENV["webkit"]] = srv.ws
    else:
        print("run: the shared WebKit did not start; each page benchmark launches its own", flush=True)


def qos(key, cmd):
    """CMD run at utility QoS (taskpolicy -c utility) unless KEY is a page test or taskpolicy cannot run; the same for
 merge-gate units and nightly benchmarks (darwin background, -b, also throttles disk and overran the gate budget)."""
    if key in PAGES or not os.path.isfile(TASKPOLICY) or not os.access(TASKPOLICY, os.X_OK):
        return cmd
    return [TASKPOLICY, "-c", "utility", *cmd]


def _run_one(key, args, log, d, t0):
    peak, cost = [0], {}
    if log is None:
        print(f"\n######## {d.name}", flush=True)
        rc = call(qos(key, [sys.executable, str(d / "run.py")] + args), peak, cost, cwd=str(ROOT), env=bench_env(key))
    else:
        with open(log, "a") as out:                  # "a": keeps the wait notes written before it started
            out.write(f"\n######## {d.name}\n")
            out.flush()
            for again in (True, False):
                rc = call(qos(key, [sys.executable, str(d / "run.py")] + args), peak, cost, None if key in XCODE else Still(out), cwd=str(ROOT), env=bench_env(key),
                          stdout=out, stderr=subprocess.STDOUT)
                if rc != HUNG:
                    break
                note = f"run: {time.strftime('%H:%M:%S')} {d.name} stood still for {HUNG_SEC // 60} min (nothing written, no CPU): ended" + (", run once more" if again else "")
                print(note, flush=True)
                out.write(note + "\n")
                out.flush()
            out.write(f"cost {d.name}: wall {cost.get('wall', 0):.1f}s (queue excluded), cpu {cost.get('cpu', 0):.1f}s, peak {cost.get('procs', 0)} processes, "
                      f"peak {peak[0] / 2**20:.0f} MB\n")
    if peak[0] and not args:
        save_need(key, peak[0])
    if cost and not args:
        save_cost(key, cost["wall"], cost["cpu"], cost["procs"], peak[0])
    save_trace(key, rc == 0)
    if rc == 0 and not args:
        (DEPS / f"{key}.pass").write_text(json.dumps({"fp": fingerprint(key), "at": time.strftime("%Y-%m-%d %H:%M:%S")}))
    else:
        (DEPS / f"{key}.pass").unlink(missing_ok=True)
    return rc, time.time() - t0


def run_parallel(keys, jobs):
    """Run KEYS with at most JOBS at once and GROUPS limits, slowest first; print each one's output when it ends."""
    times = load_times()
    todo = sorted(keys, key=lambda k: (k in XCODE, -times.get(BENCH[k].name, 30)))   # simulators last, alone
    stamp = time.strftime("%Y%m%d-%H%M%S")
    logs = PRIVATE / "logs" / f"run-{stamp}"
    logs.mkdir(parents=True, exist_ok=True)
    lock, done, running, results = threading.Condition(), [], set(), {}
    LEFT.update(keys)

    def fits(k):
        # a simulator benchmark runs with nothing else of this run beside it (33 booting next to 4 / 7 / 8, load 449)
        if (k in XCODE and running) or running & XCODE:
            return False
        for r in [k] + list(running):
            g = ALONE_IN.get(r)
            if g and any(x != r and x in GROUPS[g][0] for x in running | {k}):
                return False
        return all(sum(r in members for r in running) < cap for members, cap in GROUPS.values() if k in members)

    def worker(k):
        log = logs / f"{BENCH[k].name}.log"
        t0 = time.time()
        try:
            rc, secs = run_one(k, [], log)
        except Exception as e:               # noqa: BLE001 (a runner error fails this one, never hangs the whole run)
            with open(log, "a") as out:
                out.write(f"\nrun: runner error for {BENCH[k].name}: {e!r}\n")
            rc, secs = 1, time.time() - t0
        with lock:
            results[k] = (rc, secs)
            running.discard(k)
            LEFT.discard(k)
            sys.stdout.write(log.read_text(errors="replace"))
            print(f"-------- {BENCH[k].name}: {'PASS' if rc == 0 else 'FAIL'} in {secs:.1f}s (log {os.path.relpath(log, ROOT)})", flush=True)
            done.append(k)
            lock.notify_all()

    with lock:
        while todo or running:
            pick = next((k for k in todo if fits(k)), None) if len(running) < jobs else None
            if pick is None:
                lock.wait()
                continue
            todo.remove(pick)
            running.add(pick)
            threading.Thread(target=worker, args=(pick,), daemon=True).start()
    return [(k,) + results[k] for k in keys]


UNKNOWN_SEC = 600
NIGHT = range(0, 6)          # hours in which a dispatched agent may still start whole benchmarks


def by_day(env, hour=None) -> bool:
    """True when a dispatched agent asks for whole benchmarks by day: 2026-12-15 eleven of them queued for the one lane."""
    hour = time.localtime().tm_hour if hour is None else hour
    return bool(env.get("DISPATCH_JOB")) and hour not in NIGHT and not any(
        env.get(k) for k in ("TENTHLEGION_FULL_TESTS", "TENTHLEGION_RUN_33", runlock.HELD_ENV, PAGE_ENV))


def estimate(keys):
    """Seconds a run of KEYS should take: their last pass times spread over machine_cap at once, never less than the
 longest one; the test lane orders waiting runs by it (runlock / heavylock.tickets). A benchmark never timed counts
 UNKNOWN_SEC, so a run without history never passes for short (a fresh worktree's 9 took the side lane)."""
    times = load_times()
    secs = [times.get(BENCH[k].name, UNKNOWN_SEC) for k in keys]
    return round(max(max(secs, default=0), sum(secs) / max(1, min(len(secs), machine_cap()))))


def main():
    argv = sys.argv[1:]
    jobs, skip_fresh = None, False
    while argv[:1] in (["-j"], ["--skip-fresh"]):
        if argv[0] == "--skip-fresh":
            skip_fresh, argv = True, argv[1:]
        elif len(argv) > 1:
            jobs, argv = max(1, int(argv[1])), argv[2:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__ + "\nbenchmarks: " + ", ".join(p.name for p in BENCH.values()))
        return 2
    if argv[0] == "list":
        print("\n".join(p.name for p in BENCH.values()))
        return 0
    if argv[0] in ("all", "free"):
        keys, extra = list(BENCH), []
    else:
        n = next((i for i, a in enumerate(argv) if a not in BENCH), len(argv))
        keys, extra = argv[:n], argv[n:]
        if not keys or (extra and len(keys) > 1):
            print(f"usage: run.py [-j N] all | N [N ...] | N [args for that benchmark]; have {list(BENCH)}")
            return 2
    if by_day(os.environ):
        print("run: whole benchmarks run at night (core/nightly.py), not from a dispatched agent by day (the user "
              "testing must take far less time than developing).\n     Your change: `python3 tests/gate.py` (only the cases it touches, 60 s at "
              "most), commit, then\n     `python3 tenthlegion/core/mergeq.py submit --title \"...\"` and end your turn: the merge queue tests and "
              "ships it with the others.\n TENTHLEGION_FULL_TESTS=1 only when the user asks for a whole benchmark now.")
        return 3
    DEPS.mkdir(parents=True, exist_ok=True)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    if quiet_now() and not os.environ.get("TENTHLEGION_TESTS_LOUD"):
        for k in [k for k in keys if k in LOUD]:
            print(f"run: {BENCH[k].name} SKIPPED: real speech is not run between {QUIET_HOURS[0]}:00 and {QUIET_HOURS[1]}:00 his local time "
                  f"; the nightly day pass (08:30) runs it", flush=True)
            keys.remove(k)
        if not keys:
            print("ALL PASS (only quiet-hours skips)")
            return 0
    if skip_fresh and not extra:
        for k in [k for k in keys if fresh(k)]:
            at = json.loads((DEPS / f"{k}.pass").read_text()).get("at")
            print(f"run: {BENCH[k].name} already passed at {at} on these exact files -> skipped", flush=True)
            keys.remove(k)
        if not keys:
            print("ALL PASS (nothing changed since the last green runs)")
            return 0
    hold = runlock.native_hold() if runlock.NATIVE & set(keys) else ""
    for k in [k for k in keys if k in runlock.NATIVE and hold]:
        print(f"run: {BENCH[k].name} DEFERRED: {hold}; simulators run only while he is away and the Mac has room "
              f"(the nightly pass runs it; TENTHLEGION_RUN_33=1 when he asks for it now)", flush=True)
        keys.remove(k)
        (DEPS / f"{k}.deferred").write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "why": hold}) + "\n")
    if not keys:
        print("ALL PASS (only the simulator benchmark, deferred until he is away)")
        return 0
    # batch priority (nice 15, benchmarks inherit it; not PRIO_DARWIN_BG: on efficiency cores the page tests' 60 ms
    # animation checks fail), then the Mac's one test run lane (a nested run.py under a held run passes straight through)
    os.setpriority(os.PRIO_PROCESS, 0, max(15, os.getpriority(os.PRIO_PROCESS, 0)))
    run_lock = runlock.acquire("tests/run.py " + " ".join(sys.argv[1:])[:120], est=estimate(keys),  # noqa: F841 (held until exit)
                               keys=None if extra else keys)
    yield_to_gate(lambda m: print(m, flush=True), "this run")
    jobs = min(jobs or MACHINE_MAX, machine_cap())
    if not os.environ.get(common.TOKENS_ENV):
        make_tokens(jobs)
        threading.Thread(target=pace_tokens, args=(threading.Event(),), daemon=True).start()
    page_browser(keys)
    t0 = time.time()
    if len(keys) == 1 or jobs == 1:
        results = [(k,) + run_one(k, extra) for k in keys]
    else:
        print(f"run: {len(keys)} benchmarks, up to {jobs} at once", flush=True)
        results = run_parallel(keys, jobs)
    times = load_times()
    times.update({BENCH[k].name: round(secs, 1) for k, rc, secs in results if rc == 0 and not extra})
    TIMES.write_text(json.dumps(times, indent=1, sort_keys=True) + "\n")
    print("\n======== summary")
    for k, rc, secs in results:
        print(f"{'PASS' if rc == 0 else 'FAIL'}  {BENCH[k].name:<14} {secs:6.1f}s" + ("" if rc == 0 else f"  (exit {rc})"))
    failed = [BENCH[k].name for k, rc, _ in results if rc]
    print(f"wall {time.time() - t0:.1f}s")
    print("ALL PASS" if not failed else f"{len(failed)} FAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
