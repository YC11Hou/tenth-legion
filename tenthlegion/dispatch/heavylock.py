#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Heavy native lock: iOS simulators, xcodebuild and XCUITest run for one agent at a time on this Mac.

load 165 / 182 on 10 cores, swap 5.4 / 6.0 GB. Two UI agents (desk-ui
worktree and main) ran simulators, xcodebuild and the whole benchmark set at once; tests/run.py's "Mac-wide" slot
locks lived in each checkout's own tests/private/deps, so a worktree never saw the main checkout's runs at all.

1. One lock file for the whole Mac: <main checkout>/tests/private/deps/slot-xcode-0.lock, the same file tests/run.py's
 `xcode` group takes (so benchmark 33 and an agent's own simulator work queue on one line), shared by every worktree.
2. FIFO queue: a waiter writes a ticket (heavy-queue/<owner>.json, owner = DISPATCH_JOB or the pid) and takes the lock
 only when its ticket is the oldest live one; flock alone is not first-come-first-served.
3. Governor measures: the holder starts only while busy finds the Mac able to take NEED more (the governor's
 snapshot, reserve, over), at most GOV_WAIT_SEC, then anyway unless pressure is critical.
4. Entry points: `run -- CMD…` (holds for one command; run it with run_in_background when it may queue), `hold
 [--minutes N]` (a lease for several Bash calls: a detached holder keeps the lock until `release`, the TTL, or the
 owner's claude process ends), `release`, `status`, `mine` (exit 0 if this job holds it: waitguard rule 6),
 `bootable` (exit 0 if this process runs under the lock: tools/shims/xcrun, what a script boots out of the hook's sight).
5. Whoever gets the lock finds every simulator slimmed (simslim.py): a stock boot starts ~200 processes at once.
6. A frozen holder keeps nothing: the
 governor ends its run when it pauses it, and the next waiter does so itself after FROZEN_LOOKS looks.
7. A transcription he waits for (batchguard.waits_for, ten minutes in this queue with 3.0 GB available, then it
 ran at 2.2 GB and the Mac did not stick) stands before the others and starts by what it really takes (speech_busy). While memory is
 short the service makes room for it (make_room). A real shortage holds it; everything else keeps rules 2 and 3.
8. It does not wait for a holder nobody waits for either ("pause something, let the quick one finish first"): the batch guard
 stops that one (batchguard.make_way), it keeps the lock, and the transcription starts in the slot beside it (aside). Such a holder is
 not frozen in the sense of rule 6; it goes on by itself once the transcription is over or gone. A lease does not hold it up either.
Python 3.9 compatible (service python and the hooks).
"""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent


def main_root(start: Path = HERE.parents[1]) -> Path:
    """The main checkout of this repo, also when START is inside a linked worktree (.git is then a file)."""
    git = start / ".git"
    if git.is_file():
        try:
            gitdir = Path(git.read_text().split("gitdir:", 1)[1].strip())
            if not gitdir.is_absolute():
                gitdir = (start / gitdir).resolve()
            return gitdir.parents[1].parent        # <main>/.git/worktrees/<name> -> <main>
        except (IndexError, OSError):
            return start
    return start


DIR = Path(os.environ.get("TENTHLEGION_HEAVY_DIR") or main_root() / "tests" / "private" / "deps")
LOCK = DIR / "slot-xcode-0.lock"
QUEUE = DIR / "heavy-queue"
HELD_ENV = "HEAVYLOCK_HELD"          # set for the command run under the lock: tests/run.py does not take it again
NEED = 3 << 29                       # a booted simulator or an xcodebuild, bytes (~1.5 GB)
GOV_WAIT_SEC = 600
# Measured and with mlx-whisper large: its footprint is 2.54 GB, the Mac's available memory falls by 1.51 and
# 1.65 GB at most, the rest comes out of caches. In 622 bursts of memory (12/27-12/29) available never was under 1.7 GB.
SPEECH_NEED = 1700 << 20
SPEECH_LEFT = 1000 << 20             # must stay beside it; the guard calls 700 MB a shortage (batchguard LINES)
SPEECH_FLOOR = 700 << 20             # after SPEECH_WAIT_SEC: only a real shortage holds it
SPEECH_WAIT_SEC = 120                # of the 375 storms these bursts make up 95 % were over by then (median 12 s)
SPEECH_FRESH = 30                    # a wish for room older than this has nobody behind it any more
ROOM_GAP_SEC = 10                    # between two agents ended for it: what the first one gave shows first
FG_WAIT_SEC = 100                    # `hold` waits this long in the foreground, then exits 75 (still queued)
POLL = 2.0
SECOND = 76                          # `run`: the same recording is transcribed already, nothing started
FROZEN_LOOKS = 10                    # looks in a row at a frozen holder, past the governor's next round, before a waiter ends its run


def _alive(pid) -> bool:
    """PID runs or is stopped; a zombie (ended, not yet reaped because its parent is frozen) is dead: as a queue head
 it held the test lane idle with ten waiting."""
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return not out.strip().startswith("Z")


def stopped(pid) -> bool:
    """PID is SIGSTOPped (state T): frozen by the governor, by hand or from a terminal."""
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return False
    return "T" in out.strip()[:1]


def owner_claude() -> int:
    """Pid of the agent process (claude, or the codex app-server of a job on Codex) this call runs under, or our parent."""
    pid = os.getppid()
    for _ in range(12):
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True).stdout.split(None, 1)
        if len(out) < 2:
            break
        if os.path.basename(out[1].strip()) in ("claude", "codex"):     # a job on Codex runs under AI Legion's own codex app-server
            return pid
        if out[0] in ("0", "1"):
            break
        pid = int(out[0])
    return os.getppid()


def owner_id() -> str:
    return os.environ.get("DISPATCH_JOB") or f"pid{owner_claude()}"


def holder(lock=None) -> dict | None:
    """Who holds LOCK (default the heavy lock) now ({pid, owner, label, since, lease}) or None when it is free."""
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(lock or LOCK, "a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                fh.seek(0)
                text = fh.read().strip()
    except OSError:
        return None
    try:
        info = json.loads(text)
        if not isinstance(info, dict):      # a bare pid parses as a JSON number
            raise ValueError(text)
    except ValueError:                      # tests/run.py writes only its pid
        info = {"pid": int(text.split()[0]) if text.split() and text.split()[0].isdigit() else 0,
                "owner": "", "label": "tests/run.py 33"}
    return info


def holder_job() -> str:
    h = holder() or {}
    return str(h.get("owner") or "")


def tickets(queue=None) -> list:
    """Live queue tickets by estimated finish (queued at + eta seconds; eta null = 0; any ticket without the key = plain FIFO), so a one-minute test
 run is not held for hours behind 40-minute ones, while an old long one still goes before later short ones
; dead ones are removed."""
    queue = queue or QUEUE
    queue.mkdir(parents=True, exist_ok=True)
    out = []
    for p in queue.glob("*.json"):
        try:
            t = json.loads(p.read_text())
        except (ValueError, OSError):
            p.unlink(missing_ok=True)
            continue
        if not _alive(t.get("pid")):
            p.unlink(missing_ok=True)
            continue
        out.append(dict(t, path=str(p)))
    # a running waiter on older code orders by ts alone, so all do (deadlock); a frozen one takes nothing
    # and must not turn the whole line FIFO (one frozen for hours once held 10-min runs behind an 80-min one)
    if any("eta" not in t and not stopped(t.get("pid")) for t in out):
        return sorted(out, key=lambda t: (not t.get("first"), t.get("ts", 0)))
    return sorted(out, key=lambda t: (not t.get("first"), t.get("ts", 0) + float(t.get("eta") or 0), t.get("ts", 0)))


def _ticket(owner, label, pid, queue=None, est=None, first=False) -> Path:
    queue = queue or QUEUE
    path = queue / f"{owner}-{pid}.json"                   # one per waiting process: a job and its subagents queue apart
    queue.mkdir(parents=True, exist_ok=True)
    try:
        ts = json.loads(path.read_text()).get("ts")         # keep our place across `hold` retries
    except (ValueError, OSError):
        ts = None
    inlane = bool(os.environ.get("TENTHLEGION_TESTRUN_HELD"))  # a test run's own 33: lane_busy never holds it
    path.write_text(json.dumps({"owner": owner, "label": label, "pid": pid, "ts": ts or time.time(), "eta": est,
                                "inlane": inlane, **({"first": True, "job": os.environ.get("DISPATCH_JOB") or ""} if first else {})}))
    return path


def _note(path, **fields):
    """Add FIELDS to our own ticket, whole or not at all: a reader removes one it finds half written."""
    try:
        t = json.loads(path.read_text())
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**t, **fields}))
        tmp.replace(path)
    except (OSError, ValueError):
        pass


def awaited(argv=None) -> bool:
    """He waits for ARGV (None: a transcription, media.py's own turn): it transcribes, by the load gate's or the guard's reading of
 the command, and the guard's own judgement says he waits for whoever starts it."""
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        from core import batchguard
        if argv is not None:
            import loadgate
            line = argv[2] if len(argv) > 2 and argv[1] == "-c" and os.path.basename(argv[0]) in ("sh", "bash", "zsh") else " ".join(argv)
            kinds = [h["kind"] for h in loadgate.classify(line)]          # what runs beside it takes more than the figures below
            if kinds != ["transcription"] and (kinds or not batchguard.speaks(line, os.getcwd)):
                return False
        return batchguard.waits_for(os.environ.get("DISPATCH_JOB") or "")
    except Exception as e:                               # noqa: BLE001 (then it queues like any other)
        print(f"heavylock: not known whether he waits for it ({e!r})", file=sys.stderr)
        return False


def speech_busy(snap, late=False) -> tuple:
    """(why a transcription he waits for cannot start now, "" = it can; MB it lacks). LATE: it waited SPEECH_WAIT_SEC, only a real
 shortage still holds it: critical pressure, swapping, less left than the guard's own line, or no cores."""
    import governor
    short = max(0, SPEECH_NEED + (SPEECH_FLOOR if late else SPEECH_LEFT) - int(snap["avail"]))
    if short:
        return f"available memory {snap['avail'] / (1 << 30):.1f} GB", (short >> 20) + 1
    # over without its line of free memory, which is meant for every kind of batch; LATE without storms that pass, beside room for it
    why = governor.over({k: v for k, v in snap.items() if k not in (("avail", "decomp", "fsevents") if late else ("avail",))})
    return why, int(why.startswith(("memory", "paging")))


def _speech_ok(started, say, ticket) -> bool:
    """The gate of a transcription he waits for. What it lacks goes on its ticket, for the service to make room. The rule for all
 (_gov_ok) stays behind it, so it never waits longer than any other."""
    if os.environ.get("TENTHLEGION_HEAVY_GOV") == "0":
        return True
    try:
        sys.path.insert(0, str(HERE))
        import governor
        why, short = speech_busy(governor.snapshot(), time.time() - started >= SPEECH_WAIT_SEC)
    except Exception:                        # noqa: BLE001 (no judge -> never block forever)
        return True
    if not why:
        return True
    _note(ticket, short=short, looked=time.time())
    say(f"heavylock: he waits for this one, first in the queue; room is being made ({why})")
    return time.time() - started >= GOV_WAIT_SEC and _gov_ok(started, say)


def wanting() -> dict:
    """The ticket of a transcription he waits for that lacks memory to start now, {} when there is none."""
    now = time.time()
    return next((t for q in (QUEUE, DIR / "whisper-queue") if q.is_dir() for t in tickets(q)
                 if t.get("first") and t.get("short") and now - t.get("looked", 0) <= SPEECH_FRESH and not stopped(t.get("pid"))), {})


def aside(lock) -> Path:
    """The slot beside LOCK, for a transcription he waits for alone: its holder stands meanwhile and keeps LOCK (batchguard.make_way)."""
    lock = Path(lock)
    return lock.with_name(lock.stem + "-aside.lock")


def in_line() -> dict:
    """{"waits": [pid], "holds": [pid]}: transcriptions he waits for in a queue, and who holds the slot before them. Asked by the guard
 every few seconds, so no process is started for it."""
    out = {"waits": [], "holds": []}
    for lock, queue in ((LOCK, QUEUE), (DIR / "slot-whisper-0.lock", DIR / "whisper-queue")):
        first = []
        for p in queue.glob("*.json") if queue.is_dir() else ():
            try:
                t = json.loads(p.read_text())
                if t.get("first"):
                    os.kill(int(t["pid"]), 0)
                    first.append(int(t["pid"]))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
        if first:
            out["waits"] += first
            out["holds"] += [int(h["pid"]) for h in [holder(lock) or {}] if h.get("pid")]
    return out


def _makes_way(pid) -> bool:
    try:
        from core import batchguard
        return bool(pid) and batchguard.makes_way(int(pid))
    except Exception:                        # noqa: BLE001 (not known: the rules without it)
        return False


def make_room(d, table=None, _last=[0.0]) -> list:
    """Memory for the transcription he waits for: idle browsers of ended sessions are closed, frozen agents ended, then one agent at
 work every ROOM_GAP_SEC, the largest first, until it has what it lacks. Sessions are kept and go on by themselves (governor.park).
 Never one of his, one with priority, one at a question or its own job (governor.movable)."""
    t = wanting()
    gov = d.governor
    if not t or not gov.enabled():
        return []
    tbl, now = gov.process_table() if table is None else table, time.time()
    if not tbl:
        return []
    jobs = gov._jobs(d)
    if table is None:
        gov.close_browsers(gov.idle_browsers(tbl, jobs, now))
    can = [j for j in gov.movable(jobs, tbl, now) if gov.lower(j) and not gov.urgent(j) and j["id"] not in (t.get("job"), t.get("owner"))]
    due, why = [j for j in can if gov.paused(j)], i18n.t("server.gov.awaited", mb=t["short"])
    up = [j for j in can if not gov.paused(j)]
    if not due and up and now - _last[0] >= ROOM_GAP_SEC:
        _last[0] = now
        due = [gov.pause(d, up[0], why, tbl)]
    return gov.park_all(d, [j for j in due if not gov.finishing(j, tbl, now)], why, tbl)


def busy(snap) -> str:
    """Why this Mac cannot take one more simulator / xcodebuild run now ("" = it can), with the governor's own
 measures and lines: available memory under its reserve + NEED, else the line every batch start shares (governor.over:
 pressure, paging, load, CPU idle). How full swap is says nothing (it stays high long after the load is gone)."""
    import governor
    if snap["avail"] < governor.reserve(snap) + NEED:
        return f"available memory {snap['avail'] / (1 << 30):.1f} GB"
    return governor.over(snap)


def _gov_ok(started, say) -> bool:
    """True when the governor's measures let a heavy run start (busy is empty), or it waited GOV_WAIT_SEC already
 and memory is not at the danger line."""
    if os.environ.get("TENTHLEGION_HEAVY_GOV") == "0":
        return True                          # benchmarks: the order is under test, not this Mac's load
    try:
        sys.path.insert(0, str(HERE))
        import governor
        snap = governor.snapshot()
        why = busy(snap)
    except Exception:                        # noqa: BLE001 (no judge -> never block forever)
        return True
    if not why:
        return True
    if time.time() - started >= GOV_WAIT_SEC and snap.get("level") != 4:
        say(f"heavylock: waited {GOV_WAIT_SEC // 60} min for the Mac to cool down; going ahead once the slot is free ({why})")
        return True
    say(f"heavylock: Mac busy ({why}); the heavy run waits")
    return False


LANE = DIR / "slot-testrun.lock"   # runlock.LOCK: the Mac's one tests/run.py lane
GATE = Path(os.environ.get("TENTHLEGION_GATE_DIR") or main_root() / "tests/private/gate")   # tests/gate.py gate_dir: its slot-gate-*.lock
LANE_WAIT_SEC = 1800               # a simulator job waits this long at most for a running test lane to end


def lane_busy(started=None) -> str:
    """Why simulators must not start beside a running tests/run.py ("" = they may): the lane holder's benchmarks and a
 booting simulator together drove load to 100-449 (repros run beside test runs).
 The same for a batch of the merge queue, whose gate holds its own lock and not the lane (found 2026-12-17).
 A run's own 33 (it holds the lane, HELD_ENV set) passes; after LANE_WAIT_SEC the load gate alone decides."""
    if os.environ.get("TENTHLEGION_TESTRUN_HELD") or os.environ.get("TENTHLEGION_HEAVY_GOV") == "0":
        return ""
    if started is not None and time.time() - started >= LANE_WAIT_SEC:
        return ""
    if any(holder(p) for p in sorted(GATE.glob("slot-gate-*.lock"))):
        return "the merge queue's gate is testing a batch"
    h = holder(LANE)
    return f"test lane in use by {h.get('owner') or 'pid ' + str(h.get('pid'))} ({h.get('label', '')[:60]})" if h else ""


def _sim_gate(started, say) -> bool:
    """The simulator lock's gate: no running test lane beside it, then the governor's load measures (_gov_ok)."""
    why = lane_busy(started)
    if why:
        say(f"heavylock: {why}; the simulator run waits for it (at most {LANE_WAIT_SEC // 60} min)")
        return False
    return _gov_ok(started, say)


def _clear_sims(say):
    """Shut down simulators the previous holder left booted: an idle booted iOS simulator still runs ~190 processes, and
 one left after a lease ran beside the next holder's. Off for a scratch DIR."""
    if os.environ.get("TENTHLEGION_HEAVY_DIR"):
        return
    try:
        out = subprocess.run(["xcrun", "simctl", "list", "devices", "booted", "-j"], capture_output=True, text=True,
                             timeout=30).stdout
        booted = [d["name"] for ds in json.loads(out or "{}").get("devices", {}).values() for d in ds
                  if d.get("state") == "Booted"]
        if booted:
            subprocess.run(["xcrun", "simctl", "shutdown", "all"], capture_output=True, timeout=120)
            say(f"heavylock: shut down the simulators the previous holder left booted: {', '.join(booted)}")
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _slim_sims():
    """Simulators boot without the services nothing here uses (simslim.py); off for a scratch DIR, never in the way."""
    if os.environ.get("TENTHLEGION_HEAVY_DIR"):
        return
    try:
        sys.path.insert(0, str(HERE))
        import simslim
        simslim.slim_all()
    except Exception:                        # noqa: BLE001 (a boot with every service is slower, not wrong)
        pass


def _beside(lock, h, say):
    """The slot beside LOCK, open and locked, when its holder H stands for this one or is a lease (it keeps the slot between commands; what
 runs under it is judged by itself), else None."""
    if not (h.get("lease") or _makes_way(h.get("pid"))):
        return None
    fh = open(aside(lock), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate(0)
    say(f"heavylock: {h.get('owner') or h.get('pid')} ({h.get('label', '')[:60]}) keeps the slot and makes way; this one starts beside it")
    return fh


def acquire(label, owner=None, pid=None, wait=None, say=None, lock=None, queue=None, gate=None, clear=None, stay=None,
            est=None, first=None):
    """Queue and take LOCK (default the heavy lock; GATE = the governor check, CLEAR = what to tidy after another
 holder, STAY = checked every poll: False gives up, FIRST = whether he waits for this transcription, asked again every
 10 s since `dispatch.py prio` may come meanwhile: then it goes first, by its own gate). Returns the open, locked file, or None after WAIT seconds
 (still queued) or once STAY says no. A frozen waiter (state T) keeps
 its place but never blocks the head: the oldest waiter that runs goes first."""
    say = say or (lambda m: (sys.stderr.write(m + "\n"), sys.stderr.flush()))
    owner, pid = owner or owner_id(), pid or os.getpid()
    gate = gate or (_sim_gate if lock is None else _gov_ok)
    lock, queue, clear = lock or LOCK, queue or QUEUE, clear or _clear_sims
    ahead, asked = bool(first and first()), time.time()
    ticket = _ticket(owner, label, pid, queue, est, ahead)
    t0, said, last_gov, gov_ok, still = time.time(), set(), 0.0, False, (0, 0)

    def once(m):
        if m not in said:
            said.add(m)
            say(m)
    while True:
        if stay is not None and not stay():
            ticket.unlink(missing_ok=True)
            return None
        if first and not ahead and time.time() - asked > 10:
            ahead, asked = bool(first()), time.time()
            if ahead:
                _note(ticket, first=True, job=os.environ.get("DISPATCH_JOB") or "")
                last_gov = 0.0
        line = tickets(queue)
        head = [t for t in line if t["path"] == str(ticket) or not stopped(t.get("pid"))]
        if lock == LOCK and os.environ.get("TENTHLEGION_TESTRUN_HELD") and holder(LANE):
            # the lane holder's own 33 goes before simulator jobs that wait for that same lane (12/15 09:1x: each waited on the other)
            head = [t for t in head if t["path"] == str(ticket) or t.get("inlane")]
        if not head or head[0]["path"] == str(ticket):
            if time.time() - last_gov > 10:
                tell = lambda m: once(m.split(" (")[0])          # live figures: said once
                gov_ok, last_gov = _speech_ok(t0, tell, ticket) if ahead else gate(t0, tell), time.time()
            if gov_ok:
                fh = open(lock, "a+")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    fh.close()
                    h = (holder(lock) if lock == LOCK or ahead else None) or {}      # the test lane is the governor's alone
                    side = _beside(lock, h, once) if ahead else None
                    if side:
                        side.write(json.dumps({"pid": pid, "owner": owner, "label": label, "since": time.time()}))
                        side.flush()
                        ticket.unlink(missing_ok=True)
                        return side
                    ice = h.get("pid") if h and lock == LOCK and stopped(h.get("pid")) and not _makes_way(h.get("pid")) else 0
                    still = (ice, still[1] + 1 if ice and ice == still[0] else int(bool(ice)))
                    if still[1] >= FROZEN_LOOKS:             # it cannot let go by itself
                        once(f"heavylock: the holder {h.get('owner') or h.get('pid')} is frozen; its run is ended, the slot is yours")
                        revoke(lock, f"frozen while {owner} waits")
                        still = (0, 0)
                        continue
                else:
                    fh.seek(0)
                    prev = fh.read()
                    if owner not in prev:
                        clear(once)
                    if lock == LOCK:
                        _slim_sims()
                    fh.seek(0)
                    fh.truncate(0)
                    fh.write(json.dumps({"pid": pid, "owner": owner, "label": label, "since": time.time()}))
                    fh.flush()
                    ticket.unlink(missing_ok=True)
                    return fh
        h, names = holder(lock) or {}, [t["path"] for t in line]
        once(f"heavylock: queued #{names.index(str(ticket)) + 1 if str(ticket) in names else '?'} of {len(line)}; held by "
             f"{h.get('owner') or h.get('pid') or 'nobody'} ({h.get('label', '')})")
        if wait is not None and time.time() - t0 >= wait:
            return None
        time.sleep(POLL)


def _tree(pid) -> list:
    """PID and its descendants (one ps call)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return [pid]
    kids = {}
    for line in out.split("\n"):
        f = line.split()
        if len(f) == 2 and f[0].isdigit() and f[1].isdigit():
            kids.setdefault(int(f[1]), []).append(int(f[0]))
    out_, todo = [], [pid]
    while todo:
        p = todo.pop()
        out_.append(p)
        todo += kids.get(p, [])
    return out_


REVOKED = DIR / "revoked.jsonl"


def revoke(lock=None, why="") -> dict:
    """End the run holding LOCK (default the heavy lock): its owner is frozen while others queue, and a stopped holder
 either stalls the queue or, once continued, starts simulators on a Mac frozen for load (c3c8).
 SIGTERM to the holder (heavylock run / tests/run.py / a lease forward or sweep their children), SIGCONT so it can
 act on it, SIGKILL what is left after 6 s; the flock goes with the process. Returns the holder record or {}."""
    h = holder(lock) or {}
    pid = int(h.get("pid") or 0)
    if not pid or not _alive(pid) or pid == os.getpid():
        return {}
    pids = _tree(pid)
    for sig, targets in ((signal.SIGTERM, [pid]), (signal.SIGCONT, pids)):
        for p in targets:
            try:
                os.kill(p, sig)
            except OSError:
                pass
    end = time.time() + 6
    while time.time() < end and _alive(pid):
        time.sleep(0.2)
    for p in pids if _alive(pid) else []:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    try:
        with open(REVOKED, "a") as f:
            f.write(json.dumps({"at": time.time(), "lock": Path(lock or LOCK).name, "why": why, **h}) + "\n")
    except OSError:
        pass
    return h


def locks_itself(argv) -> bool:
    """CMD is a tests/run.py that takes this lock itself, inside its test lane. Wrapped, it would hold the simulators while
 queueing for the lane, and a lane holder with 33 would wait for the simulators: neither ends."""
    for a in argv[:3]:
        p = Path(a)
        if p.name == "run.py" and p.absolute().parent.name == "tests":
            try:
                return "heavylock.acquire" in p.read_text(encoding="utf-8")
            except OSError:
                return False
    return False


def _second(argv) -> str:
    """Why ARGV is a second transcription of one recording (recording.py), '' otherwise or when that cannot be told."""
    if not any("whisper" in a or ".py" in a for a in argv):
        return ""
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import recording
        return recording.again(" ".join(argv))
    except Exception as e:                               # noqa: BLE001 (never in the way of the run)
        print(f"heavylock: same recording not checked ({e!r})", file=sys.stderr)
        return ""


def cmd_run(argv) -> int:
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    if not argv:
        print("usage: heavylock.py run -- CMD [ARGS…]", file=sys.stderr)
        return 2
    if mine() or locks_itself(argv):
        return subprocess.call(argv)                     # this job already holds a lease, or CMD queues by itself
    fh = acquire(" ".join(argv)[:160], first=lambda: awaited(argv))
    why = _second(argv)
    if why:                                              # somebody began on it while this one waited
        fh.close()
        print(f"heavylock: not started, {why}", file=sys.stderr, flush=True)
        return SECOND
    print(f"heavylock: got the Mac's heavy slot ({time.strftime('%H:%M:%S')}); running", file=sys.stderr, flush=True)
    env = dict(os.environ, **{HELD_ENV: str(LOCK)})
    p = subprocess.Popen(argv, env=env)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda s, _f: (p.send_signal(s), None))
    try:
        return p.wait()
    finally:
        fh.close()


def cmd_hold(minutes) -> int:
    owner, claude = owner_id(), owner_claude()
    h = holder() or {}
    if h.get("owner") == owner and _alive(h.get("pid")):
        print(f"heavylock: this job already holds the heavy slot (since {time.strftime('%H:%M', time.localtime(h.get('since', 0)))})")
        return 0
    fh = acquire(f"lease {minutes} min", owner=owner, pid=claude, wait=FG_WAIT_SEC)
    if fh is None:
        print("heavylock: still queued; run the same `hold` again (your place is kept) or wrap single commands "
              "with `heavylock.py run --` in the background")
        return 75
    print(f"heavylock: heavy slot held for {owner} until release, {minutes} min, or its claude ends", flush=True)
    if os.fork():                                         # parent: the lease is handed to the detached child
        os._exit(0)
    os.setsid()
    if os.fork():
        os._exit(0)
    null = os.open(os.devnull, os.O_RDWR)                 # let the caller's pipes close (a captured `hold` returns)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    fh.seek(0)
    fh.truncate(0)
    fh.write(json.dumps({"pid": os.getpid(), "owner": owner, "label": f"lease {minutes} min", "since": time.time(),
                         "lease": True, "claude": claude}))
    fh.flush()
    end = time.time() + minutes * 60
    while time.time() < end and _alive(claude):
        time.sleep(5)
    os._exit(0)


def cmd_release() -> int:
    h = holder() or {}
    if h.get("lease") and h.get("owner") == owner_id():
        os.kill(int(h["pid"]), signal.SIGTERM)
        print("heavylock: released")
        return 0
    print("heavylock: this job holds no lease")
    return 1


def mine() -> bool:
    h = holder() or {}
    # only a lease is shared with the job's own later calls; a single `run` is never joined by a sibling process
    return bool(h.get("owner")) and h.get("lease") and h.get("owner") == os.environ.get("DISPATCH_JOB") and _alive(h.get("pid"))


def bootable() -> bool:
    """This process may boot a simulator: under `run`, in the job that holds the lease, or started by the holder itself
 (tests/run.py 33 writes its own pid)."""
    if os.environ.get(HELD_ENV) or mine():
        return True
    top, pid = int((holder() or {}).get("pid") or 0), os.getpid()
    for _ in range(20):
        if pid == top:
            return True
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not out.isdigit() or out in ("0", "1"):
            return False
        pid = int(out)
    return False


def status_line() -> str:
    h, line = holder(), tickets()
    if not h and not line:
        return i18n.t("server.heavylock.idle_line")
    who = (i18n.t("server.heavylock.holder", owner=h.get('owner') or 'pid ' + str(h.get('pid')), label=h.get('label', ''), strftime=time.strftime('%H:%M', time.localtime(h.get('since') or time.time())))) if h else i18n.t("server.heavylock.idle")
    return i18n.t("server.heavylock.status", who=who, len=len(line)) + \
        (i18n.t("server.heavylock.queue", join=', '.join((t['owner'] for t in line))) if line else "")


def main(argv) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "run":
        return cmd_run(argv[1:])
    if cmd == "hold":
        mins = int(argv[argv.index("--minutes") + 1]) if "--minutes" in argv else 20
        return cmd_hold(max(1, min(mins, 120)))
    if cmd == "release":
        return cmd_release()
    if cmd == "mine":
        return 0 if mine() else 1
    if cmd == "bootable":
        ok = bootable()
        ok and _slim_sims()                  # a device created since the lock was taken
        return 0 if ok else 1
    if cmd == "status":
        print(status_line())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
