# SPDX-License-Identifier: MIT
"""Batch guard: background work never sticks the Mac.

The governor decides which dispatched agents run; this guard watches what already runs, second by second, and presses the
source itself. WORKS is the one register of the service's heavy background work.
1. process `batchguard.py watch PID`, a child of the service (Keeper, ticked by core/starve.py) with raised priority and
 standard library only: it reads the kernel directly, so neither a stuck service nor a loaded Mac holds it up.
2. lines fseventsd CPU, CPU idle, pages a second taken out of the memory compressor or swapped out, MB available (LINES), some
 readings together (NEED) -> an episode.
3. source the unit that made most of what is short: file events under the folders it works in (files), CPU time (cpu), page faults or
 growth (mem). Calls alone name a program that only reads: a grep was paused for another worktree's tests. A unit is a
 work of WORKS, a command an agent or the heartbeat runs, or an unlisted child of the service.
4. steps lower -> pause (its source) -> all (every work, every busy unit) -> end (works that may simply run again),
 STEP_S apart while still over a line; files and memory start at pause, a lower priority hardly helps there. A process with a lock file open goes on.
5. calm paused units go on one at a time after CALM_S, twice as long each time the same one comes back.
Never touched: his apps, macOS, the service, chat lanes, any claude itself, a restart of the service in progress.
Read only: `batchguard.py` (now, source, steps, last episodes), `batchguard.py works`. Record: state/batchguard.json.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve()
log = logging.getLogger("tenthlegion")
PY = r"^\S*[Pp]ython[\d.]*\s+(?:-[A-Za-z]+\s+)*?"
# name: (command, who starts it, what it waits for before it starts, may be ended and run again)
WORKS = {
    "autopush": (r"-m tenthlegion\.core\.autopush round", "autopush.AutoPush", "governor.judge says room", False),
    "public-sync": (r"\S*/dev/public/sync\.py\b", "autopush.AutoPush (look), an autopush round", "may_start", False),
    "merge": (r"\S*/core/mergeq\.py round", "mergeq.Keeper", "the queue's hold file, kept by this guard; its tests: governor.over", False),
    "nightly": (r"\S*/tests/run\.py\b", "nightly.Nightly", "may_start; each unit: governor.Pace", True),
    "nightfix": (r"\S*/core/nightfix\.py\b", "nightly.Nightly", "may_start", True),
    "veil": (r"\S*/core/veil\.py sweep", "ops.veil_keeper", "may_start, 10 min at most", True),
    "disk": (r"\S*/core/disk\.py sweep", "disk.Watch", "may_start, unless the disk is low", False),
    "tokens": (r"\S*/core/tokens\.py tick", "ops.token_keeper", "may_start, 1 h at most", True),
    "app-build": (r"\S*/release/autoupdate\.py apply", "autoupdate", "heavylock (governor.over)", False),
    "drill": (r"\S*/core/batchguard\.py drill", "a drill by hand", "none", True),
}
FOLDERS = {"autopush": "Library/Caches/tenthlegion-push", "merge": "Library/Caches/tenthlegion-mergeq"}      # under the home folder; not in their command lines
BATCH = {name: re.compile(PY + w[0]) for name, w in WORKS.items()}
RESTART = re.compile(r"/core/deploy\.py\b|tenthlegionctl\s+(?:redeploy|restart)\b")      # stopped halfway it would leave the service down
SELF = re.compile(PY + r"\S*/core/batchguard\.py watch\b")
CLAUDE = re.compile(r"^\S*(?:/|^)(?:claude|codex)\s")
APP = re.compile(r"^/(?:System|usr/libexec)/|\.app/Contents/MacOS/(?!Python)")     # an app of his an agent happened to open
LANE = "--input-format stream-json"
OPEN = {"fix/mergeq-fsevents", "fix/stopgap-storm"}
MARK = "batchguard"
LINES = {"files": 50.0, "cpu": 8.0, "decomp": 8000.0, "swap": 1500.0, "avail": 700.0}     # as governor FSEV_TIGHT, DECOMP_TIGHT, PAGING_TIGHT; MB
NEED = {"files": 3, "cpu": 5, "mem": 4}      # readings over the line, less those under it
EVERY, STEP_S, CALM_S, HOLD_MAX_S, AGENT_MAX_S = 1.0, 4.0, 20.0, 300.0, 120.0
SLOW_S = 30.0                                # an episode longer than this is a defect to repair
SHARE = 0.15                                 # of what all units made: less names no source
THIRD = 0.3                                  # while memory has room: with less, pausing it changes nothing (15 %, the burst went on 10 s)
DRAIN_S = 20                               # fseventsd goes on this long with what was written before its writer was paused (18 s)
STALE_S = 15.0
STEPS = ("lower", "pause", "all", "end")


# ------------------------------------------------------------------ the kernel, without starting a process

def _lib(_c=[None]):
    if _c[0] is None:
        _c[0] = ctypes.CDLL("/usr/lib/libSystem.dylib")
        _c[0].mach_host_self.restype = ctypes.c_uint
    return _c[0]


def ticks():
    """[user, system, idle, nice] ticks of all cores since boot, None if unreadable."""
    got, n = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
    return list(got) if _lib().host_statistics(_host(), 3, got, ctypes.byref(n)) == 0 else None


def _host(_c=[0]):
    _c[0] = _c[0] or _lib().mach_host_self()
    return ctypes.c_uint(_c[0])


def pages() -> tuple:
    """(pages taken out of the compressor, pages swapped out) since boot, and the MB available now (free and inactive)."""
    got, n = (ctypes.c_uint32 * 40)(), ctypes.c_uint(40)
    if _lib().host_statistics64(_host(), 4, got, ctypes.byref(n)) != 0:
        return 0, 0, 1e6
    q = ctypes.cast(ctypes.byref(got, 24 * 4), ctypes.POINTER(ctypes.c_uint64))      # after 4 + 18 + 2 words
    return q[0], q[3], (got[0] + got[2]) * os.sysconf("SC_PAGE_SIZE") / (1 << 20)


def brief(pid):
    """(parent, stopped, name, uid) of PID, None when it is gone."""
    b = (ctypes.c_uint32 * 16)()
    if _lib().proc_pidinfo(pid, 13, ctypes.c_uint64(0), b, 64) != 64:
        return None
    return b[1], b[3] == 4, bytes(b)[16:32].split(b"\0")[0].decode("utf-8", "replace"), b[9]


def used(pid) -> tuple:
    """(unix system calls, CPU ticks, page faults) of PID since it started, its footprint and what of it is in memory (bytes), zeros when
 unreadable. A clone storm writes no bytes, only calls."""
    b = (ctypes.c_uint32 * 24)()
    if _lib().proc_pidinfo(pid, 4, ctypes.c_uint64(0), b, 96) != 96:
        return 0, 0, 0, 0, 0
    q, r = ctypes.cast(b, ctypes.POINTER(ctypes.c_uint64)), (ctypes.c_uint64 * 12)()
    _lib().proc_pid_rusage(pid, 0, ctypes.byref(r))
    return b[19], q[2] + q[3], b[13], r[9], q[1]


def argv(pid) -> tuple:
    """(command line, DISPATCH_JOB of its environment) of PID, own processes only."""
    n, mib = ctypes.c_size_t(1 << 18), (ctypes.c_int * 3)(1, 49, pid)
    buf = ctypes.create_string_buffer(n.value)
    if _lib().sysctl(mib, 3, buf, ctypes.byref(n), None, ctypes.c_size_t(0)) != 0 or n.value < 5:
        return "", ""
    raw = buf.raw[:n.value]
    count, rest = int.from_bytes(raw[:4], "little"), raw[4:].split(b"\0", 1)[-1].lstrip(b"\0")
    words = rest.split(b"\0")
    job = next((w[13:] for w in words[count:] if w.startswith(b"DISPATCH_JOB=")), b"")
    return " ".join(w.decode("utf-8", "replace") for w in words[:count])[:4000], job.decode("utf-8", "replace")


class Procs(dict):
    """{pid: (parent, command)} of this user's processes;.stopped,.jobs {pid: job}."""
    stopped, jobs = frozenset(), {}


_seen = {}


def table() -> Procs:
    n = _lib().proc_listallpids(None, 0)
    ids = (ctypes.c_int * (n + 200))()
    n = _lib().proc_listallpids(ids, ctypes.sizeof(ids))
    out, stopped, me = Procs(), set(), os.getuid()
    out.jobs = {}
    for pid in ids[:n]:
        b = brief(pid) if pid > 0 else None
        if not b or b[3] != me:
            continue
        key = (pid, b[2])
        n_read = _seen.get(key, ("", "", 0))[2]
        if n_read < 3:                           # again at first: between fork and exec it still shows its parent's words
            _seen[key] = (*argv(pid), n_read + 1)
        out[pid] = (b[0], _seen[key][0] or b[2])
        if _seen[key][1]:
            out.jobs[pid] = _seen[key][1]
        if b[1]:
            stopped.add(pid)
    for key in [k for k in _seen if k[0] not in out]:
        del _seen[key]
    out.stopped = stopped
    return out


class Fsevents:
    """fseventsd's %CPU between two calls: it belongs to root, so its CPU time comes from ps, one process at a time."""
    def __init__(self):
        self.pid = self.was = None

    def __call__(self):
        try:
            if not self.pid:
                rows = subprocess.run(["/bin/ps", "-Axo", "pid=,ucomm="], capture_output=True, text=True, timeout=5).stdout
                self.pid = next((r.split()[0] for r in rows.splitlines() if r.split()[1:2] == ["fseventsd"]), None)
            m = re.match(r"\s*(?:(\d+)-)?(?:(\d+):)?(\d+):([\d.]+)", subprocess.run(
                ["/bin/ps", "-o", "time=", "-p", self.pid or "0"], capture_output=True, text=True, timeout=5).stdout)
        except (OSError, subprocess.SubprocessError):
            m = None
        if not m:
            self.pid = self.was = None
            return 0.0
        d, h, mi, s = (float(x or 0) for x in m.groups())
        now, was = (time.monotonic(), ((d * 24 + h) * 60 + mi) * 60 + s), self.was
        self.was = now
        return max(0.0, 100 * (now[1] - was[1]) / max(0.2, now[0] - was[0])) if was else 0.0


class Writes:
    """File events by folder since the last call, from a stream of its own that is open only while files are short."""
    def __init__(self):
        self.stream, self.got, self.libs = None, {}, None

    def __call__(self, on) -> dict:
        if on and not self.stream:
            self.open()
        if self.stream:
            cf, _, mode = self.libs
            while cf.CFRunLoopRunInMode(mode, ctypes.c_double(0.0), True) == 4:      # 4 = one source handled, there may be more
                pass
            if not on:
                self.close()
        out, self.got = self.got, {}
        return out

    def open(self):
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cs = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
        ptr, text = ctypes.c_void_p, ctypes.c_char_p
        cf.CFStringCreateWithCString.restype = cf.CFArrayCreate.restype = cf.CFRunLoopGetCurrent.restype = cs.FSEventStreamCreate.restype = ptr
        cf.CFStringCreateWithCString.argtypes, cf.CFArrayCreate.argtypes = [ptr, text, ctypes.c_uint32], [ptr, ptr, ctypes.c_long, ptr]
        cf.CFRunLoopRunInMode.argtypes = [ptr, ctypes.c_double, ctypes.c_bool]
        call = ctypes.CFUNCTYPE(None, ptr, ptr, ctypes.c_size_t, ctypes.POINTER(text), ptr, ptr)
        cs.FSEventStreamCreate.argtypes = [ptr, call, ptr, ptr, ctypes.c_uint64, ctypes.c_double, ctypes.c_uint32]
        cs.FSEventStreamScheduleWithRunLoop.argtypes = [ptr] * 3
        for f in (cs.FSEventStreamStart, cs.FSEventStreamStop, cs.FSEventStreamInvalidate, cs.FSEventStreamRelease):
            f.argtypes = [ptr]

        def heard(_stream, _info, n, paths, _flags, _ids):
            for i in range(n):
                d = os.path.dirname(paths[i]).decode("utf-8", "replace")
                self.got[d] = self.got.get(d, 0) + 1
        self.heard = call(heard)
        mode = ptr.in_dll(cf, "kCFRunLoopDefaultMode")
        root = (ptr * 1)(cf.CFStringCreateWithCString(None, b"/", 0x08000100))
        self.stream = cs.FSEventStreamCreate(None, self.heard, None, cf.CFArrayCreate(None, root, 1, None), 0xFFFFFFFFFFFFFFFF, 0.3, 0x12)   # each file, no delay
        self.libs = (cf, cs, mode)
        cs.FSEventStreamScheduleWithRunLoop(self.stream, cf.CFRunLoopGetCurrent(), mode)
        cs.FSEventStreamStart(self.stream)

    def close(self):
        for f in ("Stop", "Invalidate", "Release"):
            getattr(self.libs[1], "FSEventStream" + f)(self.stream)
        self.stream = None


def folder(pid) -> str:
    """The folder PID works in, '' when unreadable."""
    b = ctypes.create_string_buffer(2352)
    return b.raw[152:1176].split(b"\0")[0].decode("utf-8", "replace") if _lib().proc_pidinfo(pid, 9, ctypes.c_uint64(0), b, 2352) == 2352 else ""


# ------------------------------------------------------------------ whose work it is

HOME = str(Path.home())
# Places that say nothing of whose they are
WIDE = {"/", "/Users", "/private", "/private/tmp", "/private/var", HOME, *(f"{HOME}/{d}" for d in (
    "Desktop", "Desktop/Projects", "Library", "Library/Caches", "Library/Application Support"))}


def places(name, pids, procs, cwd) -> set:
    """The folders a unit works in: its processes' own, those its command lines name, and a work's known one."""
    out = {cwd(p) for p in pids} | {f"{HOME}/{FOLDERS[name]}" if name in FOLDERS else ""}
    for p in pids:
        out |= {re.sub(r"^/(tmp|var)/", r"/private/\1/", w.rstrip("/")) for w in re.findall(r"(?<![\w.~-])/[^\s\"'`=:;,|&<>()]+", procs[p][1])}
    return {d for d in out if d and d not in WIDE and (not d.startswith(f"{HOME}/.claude"))}


def called(cmd) -> str:
    """The short name of a command line; of a claude never its prompt, which holds paths and his words."""
    return "claude" if re.match(r"\S*/claude(\s|$)", cmd) else os.path.basename(cmd.split(" -")[0])[:60]


def owner(path, where):
    """The units working in the nearest folder above PATH; a worktree nobody works in is not the main checkout's."""
    while len(path) > 1 and path not in where:
        path = os.path.dirname(path)
        if path.endswith("/.claude/worktrees"):
            return ()
    return where.get(path, ())

def family(procs) -> dict:
    kids = {}
    for p, (pp, _) in procs.items():
        kids.setdefault(pp, []).append(p)
    return kids


def tree(root, kids, stop=()) -> list:
    out, todo = [], [root]
    while todo:
        q = todo.pop()
        out.append(q)
        todo += [k for k in kids.get(q, []) if k not in stop]
    return out


def batches(procs, service) -> dict:
    """{root pid: (name, [pids of its tree])}: works of WORKS the service started, or that outlived it (parent launchd)."""
    kids, out = family(procs), {}
    for p, (pp, cmd) in procs.items():
        name = next((n for n, rx in BATCH.items() if rx.match(cmd)), None) if pp in (1, service) and p != service else None
        if name:
            pids = tree(p, kids)
            if service not in pids and not any(RESTART.search(procs[q][1][:400]) for q in pids):
                out[p] = (name, pids)
    return out


def units(procs, service) -> dict:
    """{root pid: (name, pids, kind)}: kind work (batches), tool (one command under an agent's or the heartbeat's claude, or
 left behind by an agent) or child (an unlisted python the service started: lowered at most)."""
    kids = family(procs)
    out = {r: (n, pids, "work") for r, (n, pids) in batches(procs, service).items()}
    taken = {p for _, pids, _ in out.values() for p in pids}
    jobs = getattr(procs, "jobs", {})
    for p, (pp, cmd) in procs.items():
        if p in taken or p == service or SELF.match(cmd) or CLAUDE.match(cmd) or APP.search(cmd.split(" -")[0]):
            continue
        up = procs.get(pp, (0, ""))[1]
        if CLAUDE.match(up) and LANE not in up:
            name, kind = (f"agent {jobs[p]}" if jobs.get(p) else "heartbeat"), "tool"
        elif pp == 1 and jobs.get(p) and "/dispatch/" not in cmd[:300]:
            name, kind = f"agent {jobs[p]}", "tool"
        elif pp == service and re.match(PY, cmd):
            name, kind = "service child", "child"
        else:
            continue
        pids = tree(p, kids)
        if service in pids or any(CLAUDE.match(procs[q][1]) or RESTART.search(procs[q][1][:400]) for q in pids):
            continue
        out[p] = (f"{name}: {os.path.basename(cmd.split(None, 1)[0]) if cmd else '?'}", pids, kind)
    return out


def locked(pids) -> set:
    """Those of PIDS with a lock file or an open database journal: stopped there they would hold up others."""
    if not pids:
        return set()
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-w", "-Fpn", "-p", ",".join(map(str, pids))], capture_output=True, text=True,
                             timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    got, pid = set(), 0
    for line in out.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif re.search(r"(?:\.lock|-journal|-wal)$", line):
            got.add(pid)
    return got


def away() -> bool:
    """The screen is locked or asleep. How long the keyboard was still says nothing: he may be watching."""
    out = subprocess.run(["/usr/sbin/ioreg", "-n", "Root", "-d1"], capture_output=True, text=True, timeout=5).stdout
    if '"IOConsoleLocked" = Yes' in out:
        return True
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    return bool(cg.CGDisplayIsAsleep(cg.CGMainDisplayID()))


def health(port, timeout=0.8):
    """Seconds the service took to answer, None when it did not. Asked directly: his system proxy has no exception for
 127.0.0.1, so by urlopen's default it never answered and the first live episode stayed open."""
    t = time.monotonic()
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            r.read(200)
    except urllib.error.HTTPError:               # not signed in is an answer too
        pass
    except Exception:                            # noqa: BLE001 (any failure = no answer)
        return None
    return time.monotonic() - t


def lower(pid, on=True):
    os.setpriority(4, pid, 0x1000 if on else 0)     # PRIO_DARWIN_PROCESS, PRIO_DARWIN_BG


# ------------------------------------------------------------------ the guard

class Guard:
    """One reading a tick(now). Everything it measures or does is passed in, so a test plays a storm in a second."""

    def __init__(self, home, service, *, fsev=None, cpu=ticks, vm=pages, procs=table, use=used, kill=os.kill, low=lower, busy=locked,
                 front=None, wall=time.time, writes=None, cwd=folder):
        self.file, self.service = Path(home) / "batchguard.json", service
        self.fsev, self.cpu, self.vm, self.procs, self.use = fsev or Fsevents(), cpu, vm, procs, use
        self.kill, self.low, self.busy, self.front, self.wall = kill, low, busy, front or (lambda: 0.0), wall
        self.was = self.marks = self.last = None
        self.made, self.by, self.sizes = {}, None, []
        self.writes, self.cwd, self.paths = writes or (lambda on: {}), cwd, {}
        self.hot, self.first, self.ep, self.good, self.calm_at, self.saved = {}, None, None, 0, None, 0.0
        self.values, self.held, self.lowered, self.times = {}, {}, {}, {}
        old = read(self.file)
        self.episodes = (old.get("episodes") or [])[-50:]
        for r, h in (old.get("held") or {}).items():       # stopped before the guard was started anew
            if h.get("cmd"):
                self.held[int(r)] = dict({"kind": "work", "for": CALM_S}, **dict(h, at=None))
        for r, h in (old.get("lowered") or {}).items():
            self.lowered[int(r)] = h

    # ---------------------------------------------------------------- reading

    def read(self, now) -> dict:
        t, v = self.cpu(), self.vm()
        out = {"files": round(self.fsev() or 0.0, 1), "idle": 100.0, "decomp": 0.0, "swap": 0.0, "avail": round(v[2])}
        if self.was:
            sec = max(0.2, now - self.was[0])
            d = [(b - a) & 0xffffffff for a, b in zip(self.was[1] or [], t or [])]
            out["idle"] = round(100.0 * d[2] / sum(d), 1) if sum(d) else 100.0
            out["decomp"], out["swap"] = (round(max(0, b - a) / sec) for a, b in zip(self.was[2][:2], v))
        self.was = (now, t, v)
        return out

    def over(self, v, lines) -> list:
        """What is short now, the most telling first: a storm of files or memory also eats CPU."""
        return [k for k, bad in (("files", v["files"] >= lines["files"]), ("mem", v["decomp"] >= lines["decomp"] or v["swap"] >= lines["swap"] or v["avail"] < lines["avail"]),
                                 ("cpu", v["idle"] < lines["cpu"])) if bad]

    def tick(self, now, lines=None):
        """LINES: other lines, for a drill with a small storm."""
        self.lines = lines = {**LINES, **(lines or {})}
        self.values = v = self.read(now)
        bad = self.over(v, lines)
        hot = {k: min(NEED[k], self.hot.get(k, 0) + 1) if k in bad else self.hot.get(k, 0) - 1 for k in NEED}
        self.hot = {k: n for k, n in hot.items() if n > 0}     # one reading below the line does not start it over
        self.first = (now if self.first is None else self.first) if self.hot else None
        kind = next((k for k in bad if self.hot[k] >= NEED[k]), None)
        if bad or self.ep:
            k = kind or bad[0] if bad else self.ep["kind"]
            self.look("grown" if k == "mem" and v["avail"] < lines["avail"] else k)
        else:
            self.marks, self.paths = None, {}
            self.writes(False)
            if not self.sizes or now - self.sizes[-1][0] >= 15:
                self.sizes = self.sizes[-1:] + [(now, {p: self.use(p)[3] for p in self.procs()})]
        if kind and not self.ep:
            self.begin(now, kind)
        if self.ep:
            self.press(now, bad, kind)
        self.calm_at = None if bad or self.ep else now if self.calm_at is None else self.calm_at
        self.release(now)
        if now - self.saved >= 5:
            self.save(now)

    def look(self, kind):
        """What each unit made since the last reading, and the biggest process of all."""
        procs = self.procs()
        found = units(procs, self.service)
        by = {"files": 0, "cpu": 1, "mem": 2, "grown": 3}[kind]
        spent = {p: self.use(p) for p in procs}
        old = self.marks or {}
        was = self.made if self.marks and self.by == by else {}      # the last few seconds count too: work comes in bursts
        if by == 3:                              # growth since the calm 15 to 30 s ago; a process born since counts whole
            self.sizes = self.sizes or [(time.monotonic(), {p: s[3] for p, s in spent.items()})]     # started in the middle of it
            base = self.sizes[0][1]
            made = {p: max(0, s[3] - base.get(p, 0)) for p, s in spent.items()}
        elif by == 2:                            # out of the compressor: more in memory, not more of its own; faults also count fresh and shared pages
            made = {p: (max(0, s[4] - old[p][4] - max(0, s[3] - old[p][3])) if p in old else 0) + 0.7 * was.get(p, 0) for p, s in spent.items()}
        else:
            made = {p: ((s[by] - old[p][by]) & 0xffffffff if p in old else 0) + 0.7 * was.get(p, 0) for p, s in spent.items()}
        self.made = made
        self.marks, self.by = spent, by
        rate = {r: sum(made.get(p, 0) for p in u[1]) for r, u in found.items()}
        top = max(made, key=made.get, default=0)
        self.last = {"procs": procs, "units": found, "rate": rate, "all": max(1, sum(made.values())),
                     "top": (called(procs[top][1]), made[top]) if made.get(top) else ("", 0)}
        fresh = self.writes(by == 0)
        self.paths = {d: n for d, n in ((d, fresh.get(d, 0) + 0.7 * self.paths.get(d, 0)) for d in {*fresh, *self.paths}) if n >= 1} if by == 0 else {}
        if sum(self.paths.values()) >= 100:      # heard enough to say who writes
            self.writers(procs, found, rate, made)

    def writers(self, procs, found, rate, made):
        """Who writes where the events are; among several in one folder, the one that made most calls."""
        where, by = {}, dict.fromkeys(found, 0)
        for r, (name, pids, _) in found.items():
            for d in places(name, pids, procs, self.cwd):
                where.setdefault(d, set()).add(r)
        where.setdefault(self.cwd(self.service), set()).add(None)           # the service itself: no unit
        calls = {**rate, None: made.get(self.service, 0)}
        for d, n in self.paths.items():
            who = max(owner(d, where), key=calls.get, default=None)
            if who is not None:
                by[who] += n
        most = max(self.paths, key=self.paths.get)
        self.last.update(rate=by, all=max(1, sum(self.paths.values())), top=(f"writes in {most.replace(HOME, '~')}"[-90:], self.paths[most]))

    def source(self, part=SHARE):
        """The unheld unit that made most, when it made a fair part of what all processes did; None otherwise."""
        rate = {r: n for r, n in self.last["rate"].items() if r not in self.held}
        top = max(rate, key=rate.get, default=None)
        return top if top is not None and rate[top] >= part * self.last["all"] and rate[top] > 0 else None

    # ---------------------------------------------------------------- an episode

    def stamp(self, now=None) -> str:
        back = 0 if now is None else self.was[0] - now
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.wall() - back))

    def begin(self, now, kind):
        self.good = 0
        self.ep = {"kind": kind, "start": self.stamp(self.first), "t0": self.first, "values": self.values, "source": "", "steps": [], "found_s": None,
                   "pressed_s": None, "recovered_s": None, "step": -1, "at": None}
        log.warning("batchguard: %s over the line: %s", kind, self.values)

    def press(self, now, bad, kind):
        ep = self.ep
        after = lambda: round(now - ep["t0"], 1)
        if not bad:
            if ep["pressed_s"] is None:
                ep["pressed_s"] = after()
            lag = self.front()
            self.good = self.good + 1 if lag is not None and lag < 0.5 else 0
            late = after() > SLOW_S and after() - ep["pressed_s"] >= 10       # nothing left to press: it ends, on record as a defect
            if self.good >= 2 or late:
                ep["recovered_s"] = after()
                self.end(now)
            return
        self.good, ep["pressed_s"] = 0, None
        self.again()
        if kind is None or ep["at"] is not None and now - ep["at"] < STEP_S:
            return
        ep["kind"] = kind if ep["step"] < 0 else ep["kind"]
        mild = ep["kind"] == "mem" and self.values["avail"] >= self.lines["avail"] and self.values["swap"] < self.lines["swap"]     # room left: pages only come back
        if mild and ep["steps"] and self.values["decomp"] < 0.5 * ep["steps"][-1]["values"]["decomp"]:
            return                               # already going down: a further step would only hit others
        src = self.source(THIRD if mild else SHARE)
        if src is None and self.drains(now):
            return
        if ep["found_s"] is None:
            ep["found_s"] = after()
            ep["source"] = self.last["units"][src][0] if src else ""
            ep["outside"] = "" if src else self.last["top"][0]
        step = max(ep["step"] + 1, 0 if ep["kind"] == "cpu" else 1)
        if src is None:                          # no source of ours: give his work all the room there is
            step = max(step, 2)
        elif step == 0 and src in self.lowered:
            step = 1
        if mild and src is None and step > 2:    # hundreds of processes a little each, or an app of his: nothing more of ours would help
            return
        ep["at"], ep["step"] = now, min(step, len(STEPS))
        if step >= len(STEPS):
            return
        ep["steps"].append({"at": self.stamp(), "s": after(), "step": STEPS[step], "on": self.do(STEPS[step], src, now, mild), "values": self.values,
                            "share": round(self.last["rate"][src] / self.last["all"], 2) if src else 0, "top": self.last["top"][0]})
        log.warning("batchguard: %s %s after %.1f s: %s", STEPS[step], ep["steps"][-1]["on"], after(), self.values)
        self.save(now)

    def drains(self, now) -> bool:
        """The writer stands paused and nobody else is heard writing: only its backlog is left, a further step would hit others."""
        others = sum(self.paths.values()) - sum(n for r, n in self.last["rate"].items() if r in self.held)
        return self.ep["kind"] == "files" and self.ep["step"] == 1 and bool(self.held) and now - self.ep["at"] < DRAIN_S \
            and (others < 100 or sum(self.paths.values()) < 100)

    def do(self, step, src, now, mild=False) -> list:
        us, rate = self.last["units"], self.last["rate"]
        if step == "lower":
            return [self.slow(src)]
        if step == "pause":
            return [self.slow(src) if us[src][2] == "child" else self.stop(src, now)]
        if step == "all":
            # pages only coming back: standing still helps nobody (bursts gone in 4 s, a merge batch with 5 to 20 % stood 110 s each time)
            if mild:
                return [self.slow(r) for r in sorted(us) if r not in self.held and rate[r] >= SHARE * self.last["all"]]
            busy = {r for r, u in us.items() if r not in self.held and (u[2] == "work" or rate[r] >= 0.05 * self.last["all"])}
            return [self.stop(r, now) if us[r][2] == "work" or r == src and us[r][2] == "tool" else self.slow(r) for r in sorted(busy)]
        out = []
        for r, h in list(self.held.items()):
            if h["kind"] == "work" and WORKS.get(h["name"], (0, 0, 0, False))[3]:
                self.send(h["pids"], signal.SIGTERM)
                self.send(h["pids"], signal.SIGCONT)          # a stopped process ends only once it goes on
                del self.held[r]
                out.append(h["name"])
        return out

    def slow(self, r) -> str:
        name, pids, _ = self.last["units"][r]
        for p in pids:
            try:
                self.low(p)
            except OSError:
                pass
        self.lowered[r] = {"name": name, "pids": pids, "cmd": self.last["procs"][r][1][:200]}
        return name + " (lowered)"

    def stop(self, r, now) -> str:
        name, pids, kind = self.last["units"][r]
        self.send(pids, signal.SIGSTOP)
        keep = self.busy(pids)
        self.send(keep, signal.SIGCONT)
        for p in keep:
            try:
                self.low(p)
            except OSError:
                pass
        n, at = self.times.get(name, (0, 0))
        n = n + 1 if now - at < 900 else 1
        self.times[name] = (n, now)
        self.held[r] = {"name": name, "kind": kind, "pids": pids, "keep": sorted(keep), "cmd": self.last["procs"][r][1][:200], "at": now, "who": self.who(pids),
                        "for": min(HOLD_MAX_S, CALM_S * 2 ** (n - 1))}
        return name + (" (lowered, holds a lock)" if set(pids) <= set(keep) else "")

    def who(self, pids) -> dict:
        """{pid: its command}: what was paused is let go also when the one that started it has ended meanwhile."""
        return {str(p): self.last["procs"][p][1][:200] for p in pids if p in self.last["procs"]}

    def again(self):
        """Still over a line: what is paused stays so, also what it started since and what somebody else let go."""
        procs = self.last["procs"]
        for r, h in self.held.items():
            if r in self.last["units"]:
                h["pids"] = self.last["units"][r][1]
                h["who"] = {**h.get("who", {}), **self.who(h["pids"])}
                self.send([p for p in h["pids"] if p not in getattr(procs, "stopped", ()) and p not in h.get("keep", ())], signal.SIGSTOP)

    def send(self, pids, sig):
        for p in pids:
            try:
                self.kill(p, sig)
            except OSError:
                pass

    def end(self, now):
        ep = {k: v for k, v in self.ep.items() if k not in ("t0", "at", "step")}
        ep["slow"] = ep["recovered_s"] > SLOW_S
        self.episodes = [*self.episodes, ep][-50:]
        self.ep, self.first, self.hot = None, None, {}          # the next one counts from its own first reading
        log.warning("batchguard: over after %.1f s (source %s, steps %s)%s", ep["recovered_s"], ep["source"] or f"outside Tenth Legion: {ep.get('outside')}",
                    [s["step"] for s in ep["steps"]], " SLOW: a defect to repair" if ep["slow"] else "")
        self.save(now)

    # ---------------------------------------------------------------- letting go

    def release(self, now):
        for r, h in list(self.held.items()):
            h["at"] = now if h["at"] is None else h["at"]
            quiet = self.calm_at is not None and now - self.calm_at >= h["for"]
            if not quiet and now - h["at"] < (AGENT_MAX_S if h["kind"] == "tool" else HOLD_MAX_S):
                continue
            procs = self.procs()
            same = {int(p) for p, cmd in h.get("who", {}).items() if procs.get(int(p), (0, ""))[1][:200] == cmd}     # never a reused pid
            if procs.get(r, (0, ""))[1][:200] == h["cmd"]:
                same |= {p for p in {*tree(r, family(procs)), *h["pids"]} if p in procs}
            self.send(sorted(same), signal.SIGCONT)
            del self.held[r]
            self.calm_at = now if quiet else self.calm_at
            log.warning("batchguard: resumed %s (pid %s): %s", h["name"], r, self.values)
            self.save(now)
            return
        if self.lowered and not self.held and self.calm_at is not None and now - self.calm_at >= 3 * CALM_S:
            procs = self.procs()
            for r, h in self.lowered.items():
                if procs.get(r, (0, ""))[1][:200] == h["cmd"] and not h["name"].split(":")[0] in WORKS:     # works are background anyway
                    for p in tree(r, family(procs)):
                        try:
                            self.low(p, False)
                        except OSError:
                            pass
            self.lowered = {}

    def save(self, now):
        self.saved = now
        tmp = self.file.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"at": self.wall(), "pid": os.getpid(), "values": self.values, "episode": self.ep, "held": self.held,
                                   "lowered": self.lowered, "episodes": self.episodes}, ensure_ascii=False, indent=1))
        os.replace(tmp, self.file)


def read(path) -> dict:
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def drill_lines(home) -> dict:
    """state/batchguard.drill, e.g. `files=10 cpu=50 decomp=3000 ttl=90`: other lines for a drill, gone after ttl seconds."""
    f = Path(home) / "batchguard.drill"
    try:
        got = {k: float(v) for k, _, v in (w.partition("=") for w in f.read_text().split())}
        if time.time() - f.stat().st_mtime > min(300, got.pop("ttl", 120)):
            f.unlink()
            return {}
        return {k: v for k, v in got.items() if k in LINES}
    except (OSError, ValueError):
        return {}


def watch(service, home, port):
    """The guard's own process: ends with the service and lets everything paused go on; ended itself, the next one does that."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    g, last = Guard(home, service, front=lambda: health(port), writes=Writes()), time.monotonic()
    while os.getppid() == service:
        now = time.monotonic()
        if now - last > 30:                      # the Mac slept: what was read before says nothing
            g.was = g.marks = g.first = None
            g.hot, g.ep = {}, None
        last = now
        try:
            g.tick(now, drill_lines(home))
        except Exception:                        # noqa: BLE001 (one bad reading never ends the watch)
            log.exception("batchguard: tick failed")
        time.sleep(max(0.2, EVERY - (time.monotonic() - now)))
    for h in g.held.values():                    # nobody is left to let them go
        g.send(h["pids"], signal.SIGCONT)
    g.held = {}
    g.save(time.monotonic())


# ------------------------------------------------------------------ in the service

def state_dir() -> Path:
    if str(HERE.parent.parent) not in sys.path:
        sys.path.insert(0, str(HERE.parent.parent))
    from core.config import STATE_DIR
    return STATE_DIR


_since = {}


def may_start(name, patience=None, state=None, now=None) -> tuple:
    """(ok, why not) for a work of WORKS about to start: no episode going on, nothing paused, and room by the governor's
 batch lines. After PATIENCE seconds of waiting only an episode still holds it. For worker threads, never the event loop."""
    if state is None and os.environ.get("TENTHLEGION_NO_SETTINGS"):     # a test or an agent: never held by the live guard's word
        return True, ""
    now = now or time.time()
    d = read(Path(state or state_dir()) / "batchguard.json")
    if now - (d.get("at") or 0) > STALE_S:
        d = {}
    why = f"episode: {d['episode'].get('source') or d['episode'].get('kind')}" if d.get("episode") else ""
    if not why and d:
        v, held = d.get("values") or {}, [h["name"] for h in (d.get("held") or {}).values()]
        why = ("paused: " + ", ".join(held) if held else f"fseventsd {v['files']:.0f}% CPU" if v.get("files", 0) >= LINES["files"] * 0.6
               else f"memory compressor {v['decomp']:.0f} pages/s" if v.get("decomp", 0) >= LINES["decomp"] * 0.6
               else f"swapping {v['swap']:.0f} pages/s" if v.get("swap", 0) >= LINES["swap"] else f"CPU {v['idle']:.0f}% idle" if v.get("idle", 100) < 20 else "")
        since = _since.setdefault(name, now)
        if why and patience is not None and now - since >= patience:
            why = ""
    if not why:
        _since.pop(name, None)
    return not why, why


class Keeper:
    """Ticked by core/starve.py: keeps the guard's process alive and the merge queue's hold in step with it."""

    def __init__(self, home, port=8787, start=None, gone=away, queue=None, wall=time.time):
        self.home, self.port, self.start, self.gone, self.queue, self.wall = Path(home), port, start or self.spawn, gone, queue, wall
        self.proc, self.next, self.born = None, 0.0, 0.0

    def tick(self, now):
        if now < self.next:
            return
        self.next = now + 5
        alive = self.proc is not None and self.proc.poll() is None
        if alive and now - self.born > 60 and self.wall() - (read(self.home / "batchguard.json").get("at") or 0) > 45:
            log.warning("batchguard: no reading for 45 s, started again")
            self.proc.kill()
            alive = False
        if not alive:
            self.proc, self.born = self.start(), now
        self.merges()

    def spawn(self):
        with open(self.home / "logs" / "batchguard.log", "a") as out:
            p = subprocess.Popen([sys.executable, "-I", "-S", str(HERE), "watch", str(os.getpid()), str(self.home), str(self.port)],
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/renice", "-n", "-15", "-p", str(p.pid)], capture_output=True, timeout=10)
        log.info("batchguard: guard started, pid %s", p.pid)
        return p

    def merges(self):
        """While the queue still builds inside the watched repository (no KEPT_TREES) a batch runs only with the screen locked
 or asleep; in any case none starts during an episode. A hold somebody else made is left alone."""
        if self.queue is None:
            from core import mergeq
            self.queue = mergeq
        q, hold = self.queue, Path(self.queue.STATE) / "hold"
        kept = hasattr(q, "KEPT_TREES")
        waiting = {r.get("branch") for r in q.items() if r["status"] == "queued"} if not kept else set()
        mine = hold.exists() and hold.read_text().strip() == MARK
        d = read(self.home / "batchguard.json")
        want = bool(d.get("episode") or d.get("held")) and self.wall() - (d.get("at") or 0) <= STALE_S \
            or not kept and not waiting & OPEN and not self.gone()
        if want and not hold.exists():
            hold.parent.mkdir(parents=True, exist_ok=True)
            hold.write_text(MARK)
        elif mine and not want:
            hold.unlink(missing_ok=True)
        if want != mine:
            log.info("batchguard: merge batches %s", "wait" if want else "may run")


# ------------------------------------------------------------------ drills and the read-only commands

def drill(kind, folder="", seconds=25.0, size=0):
    """A small storm bounded in time and size: `files` rewrites SIZE small files under FOLDER, `cpu` keeps SIZE cores busy,
 `mem` takes SIZE MB (1000 at most, and only with 1.5 GB more than that available) and keeps them."""
    end = time.time() + min(60.0, float(seconds))
    if kind == "files":
        d, n = Path(folder) / f"drill-{os.getpid()}", min(1000, int(size) or 300)
        d.mkdir(parents=True)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            while time.time() < end:
                for i in range(n):
                    (d / f"{i}.tmp").write_text(str(i))
                    (d / f"{i}.tmp").unlink()
        finally:
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    elif kind == "cpu":
        for _ in range(min(6, int(size) or 3) - 1):
            if os.fork() == 0:
                break
        while time.time() < end:
            pass
    elif kind == "mem":
        n, kept = min(1000, int(size) or 600), []
        if pages()[2] < n + 1500:
            sys.exit("not enough memory available for a drill")
        while time.time() < end:
            if len(kept) * 50 < n:
                kept.append(bytearray(os.urandom(1 << 20) * 50))
            time.sleep(0.2)


def told(home) -> str:
    """What the chat reads when he says the Mac is stuck: now, the source, what was done, the last episodes."""
    d = read(Path(home) / "batchguard.json")
    age = time.time() - (d.get("at") or 0)
    v = d.get("values") or {}
    out = [f"guard: {'running' if age <= STALE_S else f'NOT running, last reading {age:.0f} s ago'} (pid {d.get('pid')})"]
    if v:
        out.append(f"now: fseventsd {v['files']:.0f}% CPU, CPU {v['idle']:.0f}% idle, compressor {v['decomp']:.0f} pages/s, swapped out {v['swap']:.0f} pages/s, {v['avail'] / 1024:.1f} GB available")
    for h in (d.get("held") or {}).values():
        out.append(f"paused: {h['name']}")
    one = lambda e: (f"{e['start']} {e['kind']}: source {e['source'] or 'outside Tenth Legion, most by ' + (e.get('outside') or '?')}; found {e['found_s']} s, pressed "
                     f"{e['pressed_s']} s, recovered {e['recovered_s']} s; " + ("; ".join(f"{s['step']} {', '.join(s['on'])} at {s['s']} s" for s in e["steps"]) or "no step")
                     + ("  ** over 30 s: a defect **" if e.get("slow") else ""))
    out.append("episode now: " + (one(d["episode"]) if d.get("episode") else "none"))
    out += ["last episodes:"] + [one(e) for e in reversed((d.get("episodes") or [])[-5:])] if d.get("episodes") else []
    g = Guard(Path("/nonexistent"), service_pid(home))
    g.read(0)
    g.look("cpu")
    time.sleep(1)
    g.look("cpu")
    base = (ctypes.c_uint32 * 2)()
    _lib().mach_timebase_info(base)
    most = {r: n for r, n in g.last["rate"].items() if n >= 1}
    out += ["busiest of ours this second:"] + [f"{100 * n * base[0] / base[1] / 1e9:.0f}% {g.last['units'][r][0]} (pid {r})"
                                              for r, n in sorted(most.items(), key=lambda x: -x[1])[:5]]
    out.append(f"busiest process: {g.last['top'][0]} {100 * g.last['top'][1] * base[0] / base[1] / 1e9:.0f}%")
    return "\n".join(out)


def service_pid(home) -> int:
    return int(read(Path(home) / "service.json").get("pid") or 0)


def main(a):
    if a[:1] == ["watch"]:
        watch(int(a[1]), Path(a[2]), int(a[3]))
    elif a[:1] == ["drill"]:
        drill(*a[1:5])
    elif a[:1] == ["works"]:
        print("\n".join(f"{n}: started by {w[1]}; before it starts: {w[2]}; " + ("ended" if w[3] else "stays paused") + " when pausing is not enough" for n, w in WORKS.items()))
    else:
        print(told(state_dir()))


if __name__ == "__main__":
    main(sys.argv[1:])
