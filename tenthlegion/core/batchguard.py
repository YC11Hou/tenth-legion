# SPDX-License-Identifier: MIT
"""Batch guard: background work never sticks the Mac.

The governor decides which dispatched agents run; this guard watches what already runs, second by second, and presses the
source itself. WORKS is the one register of the service's heavy background work.
1. process `batchguard.py watch PID`, a child of the service (Keeper, ticked by core/starve.py) with raised priority and
 standard library only: it reads the kernel directly, so neither a stuck service nor a loaded Mac holds it up.
2. lines fseventsd CPU, CPU idle, pages a second taken out of the memory compressor or swapped out, MB available (LINES), some
 readings together (NEED) -> an episode.
3. source the unit that made most of what is short: file events under the folders it works in (files), CPU time (cpu), page faults or
 growth (mem). What comes back out of the compressor is the kernel's own count for each process (Meter): resident less grown read 0 for
 one that takes pages back while it asks for more (75 % of a burst, booked as "outside: claude"). Calls alone name a program that only reads: a grep was paused for another worktree's tests. A unit is a
 work of WORKS, a command an agent or the heartbeat runs with the browsers it opened, an agent's own session, or an unlisted child of
 the service. Each episode keeps what every owner took (owners), ours that is never pressed and his apps too (whose).
 Who writes is told by the place written to (wrote), not by who makes most calls: 12/26 the service's own state files stood as
 "outside AI Legion, most by tenthlegion_bot.py", and an app's plug-in, the largest writer, was not named at all.
4. steps lower -> pause (its source) -> all (every work, every busy unit) -> end (works that may simply run again),
 GAP_S apart while still over a line, so that one of ours stands within 10 s of the first reading over it, a wrong first guess
 included (M0007); files and memory start at pause, a lower priority hardly helps there. What he handed over in chat comes a step after
 everything else of ours that takes a tenth. A process with a lock file open goes on.
 Work is ended only while memory itself is short (short): a paused writer writes nothing, ending it calms no storm. In the nights of
 12/27 and 12/28 the night run was ended seven times for file storms with 3 GB and more left, mostly of somebody else's writing.
 Work stands a minute at most in a storm of files and wakes branch by branch, also while the storm goes on: that it did shows that
 work was not the writer, and it is not taken for it again in that storm (`clear`).
 A transcription he waits for (`awaited`: started from the chat, or by a job of his or one with priority) comes after everybody else
 (a recording of 41 min stopped 15 times, 729 s, with 3 GB free. Standing, its model was compressed; going on it
 took 2 GB back, which was the next burst). With memory left it stands only once a burst outlasts AWAIT_S, in a real shortage with
 the step after the others; REST_S at most each time, let go at the first calm, and it works AWAIT_RUN_S in between.
 Each step keeps what it did to the readings 2 s later (then, worked): standing still counts only when the paging went down.
 way While such a transcription runs or is queued, heavy work nobody waits for stands (`make_way`: the holder of the slot it needs, or a
 command over WAY_AGE_S old with WAY_CPU cores or WAY_MB), and goes on once it is over, crashed or did not get to start in
 WAY_WAIT_S. Not his, not awaited, no merge, no live step, nothing that sends (WAY_NEVER). Record: state/batchguard.way.jsonl.
5. calm paused units go on one at a time after CALM_S, twice as long each time the same one comes back.
Never touched: his apps, macOS, the service, chat lanes, the standing lines, the shared browsers, a restart of the service in progress.
Read only: `batchguard.py` (now, source, steps, last episodes), `batchguard.py works`, `batchguard.py hours START END [app]` (how often it
stuck between two times, for how long, what ours held, and with WeChat in front). Record: state/batchguard.json, all episodes of the last
days in state/batchguard.episodes.jsonl, a line a minute of who asks for how much memory in state/batchguard.mem.jsonl.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve()
if __package__:
    from . import steady
else:                                        # started with -I -S as a file of its own; appended: a module here never hides a system one
    sys.path.append(str(HERE.parent))
    import steady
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
    "releases": (r"\S*/techview/releases\.py tick", "ops.release_keeper", "may_start, 1 h at most", False),
    "app-build": (r"\S*/release/autoupdate\.py apply", "autoupdate", "heavylock (governor.over)", False),
    "drill": (r"\S*/core/batchguard\.py drill", "a drill by hand", "none", True),
}
FOLDERS = {"autopush": "Library/Caches/tenthlegion-push", "merge": "Library/Caches/tenthlegion-mergeq"}      # under the home folder; not in their command lines
TIMED = {"nightly", "nightfix", "merge"}          # run tests with second limits: lowered for a storm they come back; the other works start in the background themselves
GIT = re.compile(r"^(?:\S*/)?git\s")
BATCH = {name: re.compile(PY + w[0]) for name, w in WORKS.items()}
# And the live check after it: stopped, it reports its own 27 s of standing still as the service's (22, a good batch taken back).
RESTART = re.compile(r"/core/deploy\.py\b|/tools/smoke\.py\b|tenthlegionctl\s+(?:redeploy|restart)\b")      # stopped halfway it would leave the service down
SELF = re.compile(PY + r"\S*/core/batchguard\.py watch\b")
TESTED = re.compile(PY + r"(?:\S*/)?tests/(?:run|gate|\d+-[\w-]+/\S+)\.py\b")      # runs tests of ours
CLAUDE = re.compile(r"^\S*(?:/|^)(?:claude|codex)\s")
APP = re.compile(r"^/(?:System|usr/libexec)/|\.app/Contents/MacOS/(?!Python)")     # an app of his an agent happened to open
LANE = "--input-format stream-json"
HEARD = re.compile(r"/media\.py _whisper\b")
SPEECH = re.compile(r"/media\.py _whisper\b|(?:^|[/\s])(?:mlx_whisper|faster_whisper|whisperx?)(?:\s|$)")
SPEECH_SRC = re.compile(rb"^\s*(?:import|from)\s(?:[^\n#]*\W)?(?:mlx_whisper|faster_whisper|whisperx?|lightning_whisper_mlx)\b", re.M)
AUTO = re.compile(r"/Chrome Auto\.app/|/ms-playwright/")                 # browsers only agents use
SHARED = re.compile(r"/social-chrome\b|-jobhunt-comms\b")                      # one login many jobs or a standing line live on
HIS_SIM = re.compile(r"/(?:Simulator|Xcode)\.app/Contents/MacOS/(?:Simulator|Xcode)\b")      # its window is open: the simulator is his
HURT = re.compile(r"(?:macOS: |other: )?fseventsd$")                    # takes its own pages back whoever pushed them out: never a source by itself
ASKED = re.compile(r"\s(?:-p|--print)(?:\s|$)")                         # `claude -p`, one question and its answer
OURS = re.compile(r"(app|macOS|other): ")                              # what `whose` puts before everything that is not AI Legion's
OPEN = {"fix/mergeq-fsevents", "fix/stopgap-storm"}
MARK = "batchguard"
LINES = {"files": 50.0, "cpu": 8.0, "decomp": 8000.0, "swap": 1500.0, "avail": 700.0}     # as governor FSEV_TIGHT, DECOMP_TIGHT, PAGING_TIGHT; MB
NEED = {"files": 3, "cpu": 5, "mem": 4}      # readings over the line, less those under it
EVERY, STEP_S, CALM_S, HOLD_MAX_S, AGENT_MAX_S = 1.0, 4.0, 20.0, 300.0, 120.0
GAP_S = {"lower": 2.0, "pause": 3.0}         # to the next step, STEP_S after the others: 2 s show what a step does; work is ended no sooner than before
FRESH_S = 3.0                                # a count this old still tells what was taken since
WAKE_S, WAKE_LATE_S, SETTLE_S, MILD_MAX_S = 2.0, 5.0, 6.0, 60.0     # paused work wakes one branch at a time; with memory left it never stands longer than the last
AWAIT_S, AWAIT_RUN_S = 12.0, 12.0             # a transcription he waits for: how long a burst with memory left may last before it rests, how long it works between rests
REST_S = {"mild": 3.0, "short": 10.0}        # and rests at most: too short for its pages to be compressed; longer when memory itself is short
REST_CALM_S = 2.0                            # it goes on after this much calm
# Work nobody waits for makes way while such a transcription runs or stands in the queue ("pause something, let the quick one finish first").
WAY_LOOK_S, WAY_IDLE_S = 2.0, 5.0            # between looks, with and without one
WAY_CPU, WAY_MB = 1.0, 1000                  # heavy: this many cores, or this much memory while it is at work
WAY_AGE_S = 125.0                            # an agent's foreground command ends within 120 s: stopped it would be cut off by its own limit, its result lost
WAY_SHORT_S = 10.0                           # a voice message is over before anything else would have stood
WAY_GONE_S = 20.0                            # between two parts of one transcription; after it the others go on
WAY_WAIT_S, WAY_MAX_S = 150.0, 1800.0        # it stands no longer than this for one that does not get to start (heavylock SPEECH_WAIT_SEC), or in all
# Stopped halfway these lose or hold up something: what leaves this Mac, what goes live, a question to a model.
WAY_NEVER = re.compile(r"\bgit\b[^|;&]*\s(?:push|fetch|pull|clone|commit|merge|rebase)\b|/(?:mergeq|autopush|publicgate|sync|website|deploy|smoke|release|autoupdate)\.py\b|tenthlegionctl\b|/release/"
                       r"|(?:^|[\s/])(?:gh|curl|wget|scp|rsync|ssh|sftp|wrangler|altool|notarytool|twine|npm publish|claude|codex)\s|exportArchive|\bupload|\bsubmit|\bpublish")
IDLE_CPU = 0.05                              # of a core: a browser of ours using less is not being driven
SLOW_S = 30.0                                # an episode longer than this is a defect to repair
SHARE = 0.15                                 # of what all units made: less names no source
THIRD = 0.3                                  # while memory has room: with less, pausing it changes nothing (15 %, the burst went on 10 s)
PART = 0.1                                   # one that goes along with the source
PAGE = os.sysconf("SC_PAGE_SIZE")
MISREAD = 5                                  # a count this many times the Mac's own rate is a misread one (a bash at 99 %, 64 GB in 10 s)
NAP_S = 2.0                                  # waking work that takes pages back over the line goes on and rests by turns (28 s without a rest)
CRUMB = 0.03                                 # each of several that only together make a third (five agents, none with a tenth)
CRUNCH_N, CRUNCH_S = 3, 300.0                 # this many memory episodes within this long are one shortage of the whole Mac, over only once none came for as long
WATCHED, ASK_S, STUCK_S = "WeChat", 0.5, 3.0  # the app whose main thread is asked while it is in front, how often, and when it counts as stuck
NAMED_N, KEPT_N = 24, 12                     # processes named one by one in a reading, owners kept of a finished episode
KEEP_MB = 4                                  # of finished episodes on file
DRAIN_S = 20                               # fseventsd goes on this long with what was written before its writer was paused (18 s)
NOTE_S = 60.0                                # who asks for how much memory, on record this often
MARK_S = (5, 20)        # nothing of ours starts from 5 s before a 5-minute mark to 20 s after it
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
    """(pages taken out of the compressor, pages swapped out) since boot, the MB available now (free and inactive), and the MB all
 processes and the kernel ask for, file cache left out (as governor.asked_of)."""
    got, n = (ctypes.c_uint32 * 40)(), ctypes.c_uint(40)
    if _lib().host_statistics64(_host(), 4, got, ctypes.byref(n)) != 0:
        return 0, 0, 1e6, 0
    q = ctypes.cast(ctypes.byref(got, 24 * 4), ctypes.POINTER(ctypes.c_uint64))      # after 4 + 18 + 2 words
    mb = os.sysconf("SC_PAGE_SIZE") / (1 << 20)
    return q[0], q[3], (got[0] + got[2]) * mb, (got[35] + got[3] + q[6]) * mb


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


def born(pid) -> float:
    """When PID was started (epoch), now when unreadable."""
    b = (ctypes.c_uint32 * 34)()
    if _lib().proc_pidinfo(pid, 3, ctypes.c_uint64(0), b, 136) != 136:
        return time.time()
    return float(ctypes.cast(b, ctypes.POINTER(ctypes.c_uint64))[15])


def tick_rate(_c=[0.0]) -> float:
    """CPU ticks in a second of one core."""
    if not _c[0]:
        b = (ctypes.c_uint32 * 2)()
        _lib().mach_timebase_info(b)
        _c[0] = 1e9 * b[1] / b[0] if b[0] else 1e9
    return _c[0]


def loaded(pid) -> int:
    """Bytes PID has read from the disk since it started, 0 when unreadable."""
    q = (ctypes.c_uint64 * 20)()
    return q[18] if _lib().proc_pid_rusage(pid, 2, ctypes.byref(q)) == 0 else 0


def responsible(pid) -> int:
    """The process PID works for: the pages of a browser are started by launchd, not by it."""
    try:
        return _lib().responsibility_get_pid_responsible_for_pid(pid)
    except AttributeError:
        return pid


def decompressed() -> dict:
    """{pid: pages the kernel took out of the compressor for it since it started}, of every process root may read."""
    n = _lib().proc_listallpids(None, 0)
    ids, me = (ctypes.c_int * (n + 200))(), ctypes.c_uint.in_dll(_lib(), "mach_task_self_")
    out, b = {}, (ctypes.c_uint32 * 93)()
    for pid in ids[:_lib().proc_listallpids(ids, ctypes.sizeof(ids))]:
        port, size = ctypes.c_uint(0), ctypes.c_uint(93)
        if pid <= 0 or _lib().task_read_for_pid(me, pid, ctypes.byref(port)) != 0:
            continue
        if _lib().task_info(port, 22, b, ctypes.byref(size)) == 0 and size.value >= 87:      # TASK_VM_INFO, from revision 5 on
            out[pid] = b[86]
        _lib().mach_port_deallocate(me, port)
    return out


def meter():
    """`batchguard.py meter`, as root: a line in, the counts out. It reads only, and ends with the guard."""
    os.setpriority(os.PRIO_PROCESS, 0, -15)
    for _ in sys.stdin:
        print(json.dumps(decompressed()), flush=True)


class Meter:
    """The counts from the root helper, None when there is none (no sudo without a password): then the guard estimates as before."""
    def __init__(self, cmd=None):
        self.cmd = cmd or ["/usr/bin/sudo", "-n", sys.executable, "-I", "-S", str(HERE), "meter"]
        self.p, self.off, self.owed = None, 0.0, None

    def __call__(self, wait=0.5):
        """A late answer is let pass and the next one asked for; only a minute of silence ends the helper, for a minute (12/26: one answer
 late just when memory was short, and every sixth burst went by the estimate)."""
        now = time.monotonic()
        if now < self.off:
            return None
        try:
            if self.p is None or self.p.poll() is not None:
                self.p, wait = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL), 2.0
                self.owed = None
            if self.owed:
                since, got = self.owed
                got, done = self.answer(got, 0.0)
                self.owed = None if done else (since, got)
                if not done and now - since > 60:
                    raise OSError("no answer for a minute")
                if not done:
                    return None
            self.p.stdin.write(b"\n")
            self.p.stdin.flush()
            got, done = self.answer(b"", now + wait)
            if not done:
                self.owed = now, got
                return None
            return {int(p): n for p, n in json.loads(got).items()}
        except (OSError, ValueError):
            self.close()
            self.off = now + 60
            return None

    def answer(self, got, until) -> tuple:
        """(what came of a line until the time UNTIL, whether it is whole)."""
        fd = self.p.stdout.fileno()
        while not got.endswith(b"\n"):
            if not select.select([fd], [], [], max(0.0, until - time.monotonic()))[0]:
                return got, False
            more = os.read(fd, 1 << 16)
            if not more:
                raise OSError("it ended")
            got += more
        return got, True

    def close(self):
        self.owed = None
        if self.p:
            for f in (self.p.stdin, self.p.stdout):          # it ends when nobody asks any more
                try:
                    f.close()
                except OSError:
                    pass
            self.p = None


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
    """{pid: (parent, command)} of this user's processes;.stopped,.jobs {pid: job},.works {page of a browser: that browser}."""
    stopped, jobs, works = frozenset(), {}, {}


_seen = {}


def table() -> Procs:
    n = _lib().proc_listallpids(None, 0)
    ids = (ctypes.c_int * (n + 200))()
    n = _lib().proc_listallpids(ids, ctypes.sizeof(ids))
    out, stopped, me = Procs(), set(), os.getuid()
    out.jobs, out.works = {}, {}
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
        if b[0] == 1 and "/com.apple.WebKit." in out[pid][1]:
            out.works[pid] = responsible(pid)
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
REPO = str(HERE.parents[2])
PYC = r"/Library/Caches/com\.apple\.python"      # python keeps the compiled copy of /a/b.py under <home>PYC/a/, a test's home included
TESTS = r"/private/var/folders/[^/]+/[^/]+/T/(?:jv[-_]|nameless-)[^/]+"      # the tests' throwaway folders
THROWN = re.compile(TESTS + "(?=/|$)")
TENTHLEGION = re.compile(rf"(?:(?:/.*{PYC})?{re.escape(REPO)}|{re.escape(HOME)}/Library/Caches/tenthlegion-[^/]+|{TESTS})(?=/|$)")
HEARD_N = 20                                 # file events heard that are enough to name the place, a second or two of a slow storm
HEARD_WELL = 100                             # enough to press one of ours for SHARE of them; with fewer it takes THIRD
# Places that say nothing of whose they are
WIDE = {"/", "/Users", "/private", "/private/tmp", "/private/var", HOME, *(f"{HOME}/{d}" for d in (
    "Desktop", "Desktop/Projects", "Library", "Library/Caches", "Library/Application Support"))}


def places(name, pids, procs, cwd) -> set:
    """The folders a unit works in: its processes' own, those its command lines name, and a work's known one."""
    out = {cwd(p) for p in pids} | {f"{HOME}/{FOLDERS[name]}" if name in FOLDERS else ""}
    for p in pids:
        out |= {f"{cwd(p)}/{w}" for w in re.findall(r"(?<![\w/.~-])\.claude/worktrees/[\w.-]+", procs[p][1])}     # `git worktree remove` from the main checkout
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


def place(d) -> str:
    """The folder D in words for the record: `AI Legion: writes in...` for our own, `writes in...` for anybody else's."""
    m = TENTHLEGION.match(d)
    if m:
        return "AI Legion: writes in " + (d[len(REPO) + 1:] or "its own folder" if m[0] == REPO else d.replace(HOME, "~"))[-90:]
    return f"writes in {d.replace(HOME, '~')[-90:]}"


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


def nested(procs, kids) -> dict:
    """{pid: (name, pids, kind)}, at most one: everything under a `claude -p` that another one asked, once a third stands below it. Told to hand each
 picture to a `claude -p`, each of them did so itself (248 started, 84 at once, 8 GB, a burst of 336 s with nobody
 to pause). A shell whose claude was taken from above it counts as one."""
    def asks(p):
        pp, cmd = procs[p]
        return bool(CLAUDE.match(cmd)) and LANE not in cmd and bool(ASKED.search(cmd[:300])) or pp == 1 and bool(re.match(r"\S*sh\s", cmd)) and "claude -p" in cmd
    ask, roots = {p for p in procs if asks(p)}, set()
    for p in ask:
        line, q = [p], procs[p][0]
        while q in procs and q not in line:
            line.append(q)
            q = procs[q][0]
        line = [q for q in line if q in ask]
        if len(line) >= 3:
            roots.add(line[-2])                  # the first one does what it was asked to and stays
    pids = sorted({q for r in roots for q in tree(r, kids)})
    return {min(roots): ("nested claude", pids, "tool")} if roots else {}


def under(pid, top, procs) -> bool:
    seen = set()
    while pid in procs and pid not in seen and pid != top:
        seen.add(pid)
        pid = procs[pid][0]
    return pid == top


QUEUED = re.compile(r"/heavylock\.py run\b")      # an agent's command in the heavy slot, not the dispatcher (left behind, it was nobody's, nothing could pause it)


def units(procs, service) -> dict:
    """{root pid: (name, pids, kind)}: kind work (batches), tool (one command under an agent's or the heartbeat's claude, or
 left behind by an agent, with the claudes and browsers it started), session (an agent's own claude) or child (an unlisted
 python the service started, a browser of an agent's, a simulator: lowered at most)."""
    kids, works = family(procs), getattr(procs, "works", {})
    out = {r: (n, pids, "work") for r, (n, pids) in batches(procs, service).items()}
    deep = nested(procs, kids)
    out.update(deep)
    deep = {p for _, pids, _ in deep.values() for p in pids}
    taken = {p for _, pids, _ in out.values() for p in pids}
    jobs = getattr(procs, "jobs", {})
    his = any(HIS_SIM.search(cmd) for _, cmd in procs.values())
    for p, (pp, cmd) in procs.items():
        if cmd.startswith("launchd_sim ") and not his:       # an agent's or a test's simulator, started by launchd (52 % on record as "other")
            out[p] = ("simulator", tree(p, kids), "child")
            taken.update(out[p][1])
            continue
        auto = AUTO.search(cmd.split(" -")[0])
        if p in taken or p == service or SELF.match(cmd) or CLAUDE.match(cmd) or APP.search(cmd.split(" -")[0]) and not auto:
            continue
        up, job = procs.get(pp, (0, ""))[1], jobs.get(p)
        if CLAUDE.match(up) and LANE not in up:
            name, kind = (f"agent {job}" if job else "heartbeat" if under(pp, service, procs) else "terminal session"), "tool"
        elif pp == 1 and job and ("/dispatch/" not in cmd[:300] or QUEUED.search(cmd[:300])):
            name, kind = f"agent {job}", "tool"
        elif pp == 1 and TESTED.match(cmd):                  # left its runner on purpose or outlived it (50: named, nobody to pause, 19 s)
            name, kind = f"tests {re.search(r'[^/ ]+[.]py', cmd)[0]}", "tool"
        elif pp == 1 and auto and not SHARED.search(cmd):
            name, kind = "browser", "child"
        elif HEARD.search(cmd[:400]):                        # started from the chat: nobody could pause it (143 s, 47 % of what was taken back)
            name, kind = "transcription", "tool"
        elif pp == service and re.match(PY, cmd):
            name, kind = "service child", "child"
        else:
            continue
        pids = [q for q in tree(p, kids) if jobs.get(q, job) == job and q not in deep]
        if service in pids or any(CLAUDE.match(procs[q][1]) and (not job or LANE in procs[q][1]) or RESTART.search(procs[q][1][:400]) for q in pids):
            continue
        out[p] = (f"{name}: {profile(cmd) if name == 'browser' else os.path.basename(cmd.split(None, 1)[0]) if cmd else '?'}", pids, kind)
    # a command under a claude another command started belongs to that command
    inner = {p for r, u in out.items() for p in u[1] if p != r}
    out = {r: u for r, u in out.items() if r not in inner}
    inner |= set(out)
    for p, (_, cmd) in procs.items():
        if jobs.get(p) and p not in inner and CLAUDE.match(cmd) and LANE not in cmd:
            out[p] = (f"agent {jobs[p]}: claude", [p], "session")
    for q, r in works.items():
        u = next((u for u in out.values() if r in u[1]), None)
        if u and q not in u[1]:
            u[1].append(q)
    return out


def profile(cmd) -> str:
    m = re.search(r"--user-data-dir=(.+?)(?: --|$)", cmd)
    return os.path.basename(m[1].rstrip("/")) if m else "playwright" if "ms-playwright" in cmd else "Chrome Auto"


def whose(pid, procs, found, service) -> str:
    """The owner of PID in words for the record: a unit, a part of AI Legion that is never pressed, `app: ` his, `macOS: ` or `other: `."""
    name = next((u[0] for u in found.values() if pid in u[1]), None)
    if name:
        return name
    seen = set()
    while pid not in seen:                       # up to whoever says whose it is
        seen.add(pid)
        pp, cmd = procs.get(pid, (0, ""))
        head, job = cmd.split(" -")[0], getattr(procs, "jobs", {}).get(pid)
        if pid == service:
            return "service"
        if cmd.startswith("launchd_sim "):
            return "app: Simulator"
        if LANE in cmd:
            return "chat lane"
        if AUTO.search(head):
            return f"browser: {profile(cmd)}" if "--type=" not in cmd or pp not in procs else whose(pp, procs, found, service)
        if job:
            return f"agent {job}"
        if "/TenthLegion.app/" in head:
            return "TenthLegion.app"
        if "/tenthlegion-workspace/" in cmd[:400] or "/mcps/" in cmd[:400] or "mcp-proxy" in cmd[:200]:
            return f"AI Legion: {called(cmd)}"
        app = re.match(r"/(?:System/)?Applications/(?:[^/]+/)?([^/]+)\.app/|.*?/([^/]+)\.app/Contents/", head)
        if app and "Python" not in app.groups() and not head.startswith("/System/Library/"):
            return f"app: {app[1] or app[2]}"
        up = getattr(procs, "works", {}).get(pid, pp)
        if up in procs and up > 1:
            pid = up
            continue
        break
    pp, cmd = procs.get(pid, (0, ""))
    name = called(cmd) if cmd else (brief(pid) or (0, 0, "gone"))[2]
    return ("macOS: " if not cmd or cmd.startswith(("/System/", "/usr/", "/Library/Apple/")) else "other: ") + name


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


class Screen:
    """The system's own answers about the app in front, read only: which one it is, and how long its main thread takes to say what it is."""
    def __init__(self):
        ptr, frame = ctypes.c_void_p, "/System/Library/Frameworks/%s.framework/%s"
        self.cf, self.ls, self.ax = (ctypes.CDLL(frame % (n, n)) for n in ("CoreFoundation", "CoreServices", "ApplicationServices"))
        cf, ls, ax = self.cf, self.ls, self.ax
        cf.CFStringCreateWithCString.restype = ls._LSCopyFrontApplication.restype = ls._LSCopyApplicationInformationItem.restype = ptr
        cf.CFStringCreateWithCString.argtypes, cf.CFRelease.argtypes = [ptr, ctypes.c_char_p, ctypes.c_uint32], [ptr]
        cf.CFStringGetCString.argtypes, cf.CFNumberGetValue.argtypes = [ptr, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32], [ptr, ctypes.c_long, ptr]
        ls._LSCopyFrontApplication.argtypes, ls._LSCopyApplicationInformationItem.argtypes = [ctypes.c_int], [ctypes.c_int, ptr, ptr]
        ax.AXUIElementCreateApplication.restype, ax.AXUIElementCreateApplication.argtypes = ptr, [ctypes.c_int]
        ax.AXUIElementSetMessagingTimeout.argtypes, ax.AXUIElementCopyAttributeValue.argtypes = [ptr, ctypes.c_float], [ptr, ptr, ctypes.POINTER(ptr)]
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        self.pid_key, self.path_key, self.role = (cf.CFStringCreateWithCString(None, w, 0x08000100) for w in (b"pid", b"LSBundlePath", b"AXRole"))

    def front(self) -> tuple:
        """(pid, bundle path) of the app in front; (0, "") when the system says there is none."""
        app = self.ls._LSCopyFrontApplication(-2)
        if not app:
            return 0, ""
        n, buf = ctypes.c_int(0), ctypes.create_string_buffer(1024)
        pid, path = (self.ls._LSCopyApplicationInformationItem(-2, app, k) for k in (self.pid_key, self.path_key))
        if pid:
            self.cf.CFNumberGetValue(pid, 3, ctypes.byref(n))
        ok = path and self.cf.CFStringGetCString(path, buf, 1024, 0x08000100)
        for x in (app, pid, path):
            if x:
                self.cf.CFRelease(x)
        return max(0, n.value), buf.value.decode("utf-8", "replace") if ok else ""

    def answer(self, pid) -> int:
        """Ask PID's main thread for its role, nothing of what it shows: 0 answered, -25204 not within STUCK_S. Never prompts for the permission."""
        if not self.ax.AXIsProcessTrusted():
            return -25211
        app, got = self.ax.AXUIElementCreateApplication(pid), ctypes.c_void_p()
        try:
            self.ax.AXUIElementSetMessagingTimeout(app, STUCK_S)
            return self.ax.AXUIElementCopyAttributeValue(app, self.role, ctypes.byref(got))
        finally:
            for x in (app, got.value):
                if x:
                    self.cf.CFRelease(x)


class Front:
    """The app he has in front, by its bundle's name; when unknown the name is "" and `why` says which of three it was: none in front, not
 readable, or an error. While it is WATCHED its main thread is asked every ASK_S. On a thread of its own: a reading never waits for it."""
    def __init__(self, home=None, screen=None, clock=time.monotonic, wall=time.time, start=True):
        self.name, self.why, self.home, self.clock, self.wall = "", "not asked yet", home, clock, wall
        self.screen, self.make, self.since, self.took, self.stuck, self.cpu = screen, screen is None, None, [], [], 0.0
        self.bad = {}
        if start:
            threading.Thread(target=self.run, daemon=True).start()

    def __call__(self) -> str:
        return self.name

    def run(self):
        while True:
            self.round()
            time.sleep(ASK_S)

    def round(self, cpu=time.thread_time):
        """A turn and its CPU, counted only while WATCHED is in front: 80 minutes of other apps stood in a line of 16 s."""
        t = cpu()
        try:
            self.turn()
        except Exception as e:                    # noqa: BLE001 (never the end of the thread)
            self.name, self.why = "", f"error: {e!r}"[:120]
        self.cpu = self.cpu + cpu() - t if self.name == WATCHED else 0.0

    def turn(self):
        if self.make:
            self.screen, self.make = Screen(), False
        self.name, self.why, pid = self.ask()
        if self.name == WATCHED:
            self.probe(pid)
        elif self.since is not None:             # he turned away while it was stuck: as long as it was seen
            self.unstuck(self.clock())
        if self.took and self.clock() - self.took[0][0] >= NOTE_S or self.took and self.name != WATCHED:
            self.write()

    def ask(self) -> tuple:
        """(name, why there is none, pid)."""
        try:
            pid, path = self.screen.front()
        except Exception as e:                    # noqa: BLE001
            return "", f"error: {e!r}"[:120], 0
        if not pid and not path:
            return "", "no app in front", 0
        name = os.path.basename(path.rstrip("/"))
        name = name[:-4] if name.endswith(".app") else name or (brief(pid) or (0, 0, ""))[2]      # no bundle: by its program
        return name, "" if name else f"not readable: pid {pid} without a path", pid

    def probe(self, pid):
        t = self.clock()
        code = self.screen.answer(pid)
        now = self.clock()
        if code not in (0, -25204):              # -25211 no permission, others: it ended or refused. No reading, on record as such
            self.bad[code] = self.bad.get(code, 0) + 1
            self.took.append((t, None))
            return
        self.took.append((t, now - t))
        if code or now - t >= STUCK_S:
            self.since = t if self.since is None else self.since
        if not code and self.since is not None:
            self.unstuck(now)

    def unstuck(self, now):
        self.stuck.append({"at": time.strftime("%H:%M:%S", time.localtime(self.wall() - (now - self.since))), "s": round(now - self.since, 1)})
        self.since = None

    def write(self):
        """A line for each minute it was in front: how many answers, how long they took, every stop over STUCK_S, and what asking cost."""
        ms = sorted(1000 * s for _, s in self.took if s is not None)
        row = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.wall())), "app": WATCHED, "asked": len(self.took), "answered": len(ms),
               "ms": [round(ms[int(q * (len(ms) - 1))], 1) for q in (0.5, 0.95, 1)] if ms else [], "stuck": self.stuck, "cpu_ms": round(1000 * self.cpu, 1),
               "span_s": round(self.clock() - self.took[0][0], 1), **({"no_answer": {str(k): n for k, n in self.bad.items()}} if self.bad else {})}
        self.took, self.stuck, self.bad, self.cpu = [], [], {}, 0.0
        if self.home:
            keep(Path(self.home) / "batchguard.front.jsonl", row)


def keep(f, row):
    """ROW at the end of F, which starts anew at KEEP_MB with the last one beside it."""
    try:
        if f.exists() and f.stat().st_size > KEEP_MB << 20:
            os.replace(f, f.with_suffix(".jsonl.1"))
        with open(f, "a") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        log.exception("batchguard: line not kept in %s", f.name)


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

def speaks(cmd, cwd=lambda: "") -> bool:
    """CMD transcribes: a whisper program, or a python script that imports whisper."""
    if SPEECH.search(cmd[:600]):
        return True
    m = re.match(PY + r"(\S+\.py)\b", cmd)
    try:
        with open(os.path.join(cwd() or "/", m[1]), "rb") as f:
            return bool(SPEECH_SRC.search(f.read(1 << 16)))
    except (OSError, TypeError):
        return False


def ranks(job, state) -> bool:
    """JOB is his or has priority, and no standing line or unasked work."""
    return ranked(read(Path(state) / "dispatch" / f"{job}.json"))


def ranked(d) -> bool:
    return bool(d.get("urgent") or d.get("asked")) and not d.get("standing") and not d.get("confine")


def from_chat(pid, procs) -> bool:
    """PID was started from the chat or by the service, not by the heartbeat's or a terminal's claude: what units names `transcription`."""
    seen = set()
    while pid in procs and pid not in seen:
        seen.add(pid)
        pid, cmd = procs[pid]
        if CLAUDE.match(cmd):
            return LANE in cmd
    return True


def waits_for(job="", state=None, pid=None, procs=None) -> bool:
    """He waits for the transcription about to start in JOB, or without one in the process PID: the same answer the guard gives once it
 runs (Guard.awaited), for who decides on its start (dispatch/heavylock.py)."""
    return ranks(job, state or state_dir()) if job else from_chat(pid or os.getpid(), table() if procs is None else procs)


def queued() -> dict:
    """heavylock.in_line: the transcriptions he waits for in its queues, and who holds a slot before them."""
    dispatch = str(HERE.parent.parent / "dispatch")
    if dispatch not in sys.path:
        sys.path.append(dispatch)
    import heavylock
    return heavylock.in_line()


def makes_way(pid, state=None, now=None) -> bool:
    """The guard keeps PID, or what it runs, standing for a transcription he waits for: it goes on by itself, so it is no frozen holder
 whose run is to be ended (heavylock.acquire, governor.frozen_holds)."""
    d = read(Path(state or state_dir()) / "batchguard.json")
    return (now or time.time()) - (d.get("at") or 0) <= STALE_S and any(h.get("way") and pid in h.get("pids", ()) for h in (d.get("held") or {}).values())


class Guard:
    """One reading a tick(now). Everything it measures or does is passed in, so a test plays a storm in a second."""

    def __init__(self, home, service, *, fsev=None, cpu=ticks, vm=pages, procs=table, use=used, kill=os.kill, low=lower, busy=locked,
                 front=None, wall=time.time, writes=None, cwd=folder, meter=None, fore=None, disk=None, queue=None, since=born):
        self.file, self.service = Path(home) / "batchguard.json", service
        self.fsev, self.cpu, self.vm, self.procs, self.use = fsev or Fsevents(), cpu, vm, procs, use
        self.kill, self.low, self.busy, self.front, self.wall = kill, low, busy, front or (lambda: 0.0), wall
        self.was = self.marks = self.last = None
        self.made, self.by, self.sizes = {}, None, []
        self.writes, self.cwd, self.paths = writes or (lambda on: {}), cwd, {}
        self.hot, self.first, self.ep, self.good, self.calm_at, self.saved = {}, None, None, 0, None, 0.0
        self.values, self.held, self.lowered, self.times = {}, {}, {}, {}
        self.fore, self.base, self.noted = fore or (lambda: ""), 0, None
        self.disk, self.disks = disk or (lambda pid: 0), None
        self.meter, self.exact, self.lines_of, self.asked = meter or (lambda: None), False, {}, {}
        self.counted, self.counted_at, self.now, self.hits = None, -1e9, 0.0, {}
        self.speaks, self.ranks, self.rested = {}, {}, -1e9
        self.queue, self.since, self.way, self.way_at, self.way_cpu = queue or dict, since, None, -1e9, None
        old = read(self.file)
        self.episodes = (old.get("episodes") or [])[-50:]
        self.crunch, self.bursts = old.get("crunch") or None, []
        for r, h in (old.get("held") or {}).items():       # stopped before the guard was started anew
            if h.get("cmd"):
                self.held[int(r)] = dict({"kind": "work", "for": CALM_S}, **{k: v for k, v in dict(h, at=None).items() if k != "left"})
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
        before, self.now = self.was, now
        self.values = v = self.read(now)
        bad = self.over(v, lines)
        hot = {k: min(NEED[k], self.hot.get(k, 0) + 1) if k in bad else self.hot.get(k, 0) - 1 for k in NEED}
        self.hits = {k: n for k, n in self.hits.items() if k in self.hot}       # an episode that ended took its count with it
        self.hot = {k: n for k, n in hot.items() if n > 0}     # one reading below the line does not start it over
        self.hits = {k: self.hits.get(k, 0) + (k in bad) for k in self.hot}     # nor does it put it off (36: found after 11 s)
        if self.hot and self.first is None:
            self.base = (before or self.was)[2][0]
        self.first = (now if self.first is None else self.first) if self.hot else None
        kind = next((k for k in bad if self.hits[k] >= NEED[k]), None)
        if self.hot or self.ep:                  # in between too: every look needs the one before it
            k = kind or bad[0] if bad else self.ep["kind"] if self.ep else max(self.hot, key=self.hot.get)
            self.look("grown" if k == "mem" and v["avail"] < lines["avail"] else k)
            if self.by != 2 and "mem" in bad:    # files first, memory next: the turn found nobody (12/26: 14 bursts named nothing)
                self.counted, self.counted_at = self.meter(), now
        else:
            self.marks, self.paths, self.disks = None, {}, None
            self.writes(False)
            if not self.sizes or now - self.sizes[-1][0] >= 15:
                self.sizes = self.sizes[-1:] + [(now, {p: self.use(p)[3] for p in self.procs()})]
        if kind and not self.ep:
            self.begin(now, kind)
        if self.ep:
            self.press(now, bad, kind)
        elif self.crunch and self.wall() - self.crunch["last"] >= CRUNCH_S:
            self.eased(now)
        self.calm_at = None if bad or self.ep else now if self.calm_at is None else self.calm_at
        self.make_way(now)
        self.release(now)
        if self.noted is None or now - self.noted[0] >= NOTE_S:
            self.note(now)
        if now - self.saved >= 5:
            self.save(now)

    def note(self, now):
        """A line a minute of who asks for how much memory, whether it sticks or not: what `hours` compares."""
        was, self.noted = self.noted, (now, self.was[2][0])
        procs, sums = self.procs(), {"ours": 0, "his": 0, "macOS": 0, "other": 0}
        found = units(procs, self.service)
        for p in procs:
            side = OURS.match(whose(p, procs, found, self.service))
            sums[{"app": "his"}.get(side[1], side[1]) if side else "ours"] += self.use(p)[3]
        agents = {n for p, n in getattr(procs, "jobs", {}).items() if n and p in procs and CLAUDE.match(procs[p][1])}
        self.keep({"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.wall())), "front": self.fore(), **self.unseen(), "agents": len(agents),
                   "asked_mb": round(self.was[2][3]) if len(self.was[2]) > 3 else 0, **{f"{k}_mb": round(n / 2 ** 20) for k, n in sums.items()},
                   "back_mb": self.back(was[1]) if was else 0}, "batchguard.mem.jsonl")

    def unseen(self) -> dict:
        """Why no app in front is named (455 minutes of "" that could mean three things)."""
        return {} if self.fore() else {"front_why": getattr(self.fore, "why", "") or "unknown"}

    def back(self, since) -> int:
        """MB taken out of the compressor on the whole Mac since the count SINCE."""
        return round(max(0, self.was[2][0] - since) * os.sysconf("SC_PAGE_SIZE") / 2 ** 20)

    def look(self, kind):
        """What each unit made since the last reading, and the biggest process of all."""
        procs = self.procs()
        found = {r: u for r, u in units(procs, self.service).items() if not self.standing(getattr(procs, "jobs", {}).get(r))}
        by = {"files": 0, "cpu": 1, "mem": 2, "grown": 3}[kind]
        spent = {p: self.use(p) for p in procs}
        old = self.marks or {}
        count = self.meter() if by == 2 else None
        seen = self.counted if self.now - self.counted_at <= FRESH_S else None
        if count is not None:
            self.counted, self.counted_at = count, self.now
            count = count if seen is not None or not self.marks else None        # nothing to compare it with yet: the estimate, this once
        most = MISREAD * max(self.values["decomp"], self.lines["decomp"]) if by == 2 else 0      # no process takes back more than the whole Mac did
        same = self.marks and self.by == by and (by != 2 or self.exact == (count is not None))      # pages and bytes do not add up
        was = self.made if same else {}          # the last few seconds count too: work comes in bursts
        if by == 3:                              # growth since the calm 15 to 30 s ago; a process born since counts whole
            self.sizes = self.sizes or [(time.monotonic(), {p: s[3] for p, s in spent.items()})]     # started in the middle of it
            base = self.sizes[0][1]
            made = {p: max(0, s[3] - base.get(p, 0)) for p, s in spent.items()}
        elif by == 2 and count is not None:      # the kernel's own count; it starts from nothing when a process turns into another program
            new = {p: n - (seen[p] if seen.get(p, n + 1) <= n else 0) if seen is not None else 0 for p, n in count.items()}
            made = {p: (n if n <= most else 0) + 0.7 * was.get(p, 0) for p, n in new.items()}
        elif by == 2:                            # out of the compressor: more in memory, not more of its own; faults also count fresh and shared pages
            new = {p: max(0, s[4] - old[p][4] - max(0, s[3] - old[p][3])) if p in old else 0 for p, s in spent.items()}
            made = {p: (n if n <= most * PAGE else 0) + 0.7 * was.get(p, 0) for p, n in new.items()}      # 15: a 2 MB shell at 98 % hid the rest, 46 s
        else:
            made = {p: ((s[by] - old[p][by]) & 0xffffffff if p in old else 0) + 0.7 * was.get(p, 0) for p, s in spent.items()}
        self.made, self.exact = made, count is not None
        self.spent = {p: (s[1] - old[p][1]) & 0xffffffffffffffff for p, s in spent.items() if p in old}
        self.marks, self.by = spent, by
        rate = {r: sum(made.get(p, 0) for p in u[1]) for r, u in found.items()}
        top = max(made, key=made.get, default=0)
        self.last = {"procs": procs, "units": found, "rate": rate, "all": max(1, sum(made.values())),
                     "top": (called(procs[top][1]) if top in procs else (brief(top) or (0, 0, "gone"))[2], made[top]) if made.get(top) else ("", 0)}
        self.last["owners"] = self.owners(procs, found, made)
        if by == 2:
            self.last["readers"] = self.readers(procs, found)
        fresh = self.writes(by == 0)
        self.last["fresh"] = fresh
        self.paths = {d: n for d, n in ((d, fresh.get(d, 0) + 0.7 * self.paths.get(d, 0)) for d in {*fresh, *self.paths}) if n >= 1} if by == 0 else {}
        if sum(self.paths.values()) >= HEARD_N:  # heard enough to say who writes (16: at 25 events a second 100 never came together, 22 s)
            self.writers(procs, found, rate, made)

    def standing(self, job) -> bool:
        """JOB is a round of a standing line, or its session has not come up yet (governor.up: paused then, it is started
 over): named in the record, never pressed."""
        if job and job not in self.lines_of:
            d = read(self.file.parent / "dispatch" / f"{job}.json")
            if d and not d.get("standing") and not any(d.get(k) for k in ("began", "model", "pace")):
                return True                      # asked again next time
            self.lines_of[job] = bool(d.get("standing"))
        return bool(job) and self.lines_of[job]

    def after_others(self, srcs) -> list:
        """SRCS, or in place of what he handed over in chat (governor.his) the others of ours that take a tenth: his own goes only with
 the next step, if the Mac is still over the line."""
        us, rate, jobs = self.last["units"], self.last["rate"], getattr(self.last["procs"], "jobs", {})

        def his(r):
            job = jobs.get(r)
            if job and job not in self.asked:
                self.asked[job] = bool(read(self.file.parent / "dispatch" / f"{job}.json").get("asked"))
            return bool(job) and self.asked[job]
        if not any(his(r) for r in srcs):
            return srcs
        others = [r for r in us if r not in self.held and us[r][2] != "child" and not his(r) and rate[r] >= PART * self.last["all"]]
        return sorted(others, key=rate.get, reverse=True) or srcs

    def speech(self, pid, cmd) -> bool:
        """PID transcribes: by its command, or a python script that imports whisper (the agents' own xx_tx.py)."""
        if (pid, cmd) not in self.speaks:
            hit = speaks(cmd, lambda: self.cwd(pid))
            self.speaks = {k: v for k, v in list(self.speaks.items())[-200:]}
            self.speaks[pid, cmd] = hit
        return self.speaks[pid, cmd]

    def ranked(self, job) -> bool:
        """JOB is his or has priority. Read anew every few seconds: `dispatch.py prio` comes while it runs."""
        at, yes = self.ranks.get(job, (-1e9, False))
        if self.now - at >= 5:
            yes = ranks(job, self.file.parent)
            self.ranks[job] = (self.now, yes)
        return yes

    def awaited(self, name, pids, procs) -> bool:
        """The unit NAME is a transcription he waits for: one the chat started, or one in a job of his or with priority."""
        if name.startswith("transcription"):
            return True
        jobs = getattr(procs, "jobs", {})
        job = next((jobs[p] for p in pids if jobs.get(p)), None)
        return bool(job) and self.ranked(job) and any(self.speech(p, procs[p][1]) for p in pids if p in procs)

    def waited(self, r) -> bool:
        name, pids, _ = self.last["units"][r]
        return self.awaited(name, pids, self.last["procs"])

    def idle(self, r) -> bool:
        """The browser R is not being driven: next to no CPU since the last looks (a second apart)."""
        return sum(self.spent.get(p, 0) for p in self.last["units"][r][1]) < IDLE_CPU * tick_rate()

    def in_its_place(self, srcs, now) -> list:
        """SRCS without a transcription he waits for: the others of ours that take a little instead, itself only when there is nobody
 else and the burst goes on. [] = wait."""
        mine = [r for r in srcs if self.waited(r)]
        if not mine:
            return srcs
        us, rate, ep = self.last["units"], self.last["rate"], self.ep
        part = CRUMB if ep["kind"] == "mem" and not self.mild("mem") else PART
        others = [r for r in us if r not in self.held and rate[r] >= part * self.last["all"] and not self.waited(r) and (r not in self.lowered or us[r][2] != "child")
                  and (us[r][2] != "child" or us[r][0].startswith("browser"))]
        if others:
            return sorted(others, key=rate.get, reverse=True)
        late = now - ep["t0"] >= AWAIT_S if self.mild(ep["kind"]) else True
        return mine if late and now - self.rested >= AWAIT_RUN_S else []

    def owners(self, procs, found, made) -> dict:
        """{owner: what it made}, the biggest two dozen processes by name, the rest by whose they are."""
        out, most = {}, sorted((p for p in made if made[p] > 0), key=made.get, reverse=True)
        for p in most[:NAMED_N]:
            name = whose(p, procs, found, self.service)
            out[name] = out.get(name, 0) + made[p]
        rest = {p: made[p] for p in most[NAMED_N:]}
        for r, u in found.items():               # a unit of many small processes is one owner all the same
            small = sum(rest.pop(p, 0) for p in u[1])
            if small:
                out[u[0]] = out.get(u[0], 0) + small
        for p, n in rest.items():
            side = OURS.match(whose(p, procs, found, self.service))
            name = f"{side[1] if side else 'AI Legion'}: small ones"
            out[name] = out.get(name, 0) + n
        return out

    def grew(self) -> dict:
        """{owner: MB it holds more than in the calm 15 to 30 s before}: whoever pushed the others' pages out, who takes none back itself."""
        if not self.sizes or not self.marks:
            return {}
        base, out = self.sizes[0][1], {}
        for p, u in self.marks.items():
            n = u[3] - base.get(p, 0)
            if n >= 10 << 20:
                name = whose(p, self.last["procs"], self.last["units"], self.service)
                out[name] = out.get(name, 0) + n
        return {k: n >> 20 for k, n in sorted(out.items(), key=lambda x: -x[1])[:5]}

    def readers(self, procs, found) -> dict:
        """{owner: bytes read from the disk since the last look}. Files read by the gigabyte push everybody's memory out, and the reader takes
 no page back itself: `claude -p /usage`, 7.2 GB each quarter hour, stood as "outside, a little from each"."""
        old, out = self.disks, {}
        self.disks = {p: self.disk(p) for p in procs}
        for p, n in self.disks.items() if old is not None else ():
            n -= old.get(p, 0)
            if n > 0:
                name = whose(p, procs, found, self.service)
                out[name] = out.get(name, 0) + n
        return out

    def writers(self, procs, found, rate, made):
        """Who writes where the events are; among several in one folder, the one that made most calls."""
        where, by = {}, dict.fromkeys(found, 0)
        for r, (name, pids, _) in found.items():
            for d in places(name, pids, procs, self.cwd):
                where.setdefault(d, set()).add(r)
        where.setdefault(self.cwd(self.service), set()).add(None)           # the service itself: no unit
        tests = {r for r, u in found.items() if any(TESTED.match(procs[p][1]) for p in u[1] if p in procs)}
        calls = {**rate, None: made.get(self.service, 0)}
        for d, n in self.paths.items():
            who = max(owner(d, where) or (tests if THROWN.match(d) else ()), key=calls.get, default=None)
            if who is not None:
                by[who] += n
        most = max(self.paths, key=self.paths.get)
        self.last.update(rate=by, all=max(1, sum(self.paths.values())), top=(f"writes in {most.replace(HOME, '~')}"[-90:], self.paths[most]))

    def source(self, part=SHARE):
        """The unheld unit that made most, when it made a fair part of what all processes did; None otherwise."""
        rate = {r: n for r, n in self.last["rate"].items() if r not in self.held and r not in self.ep["clear"]}
        top = max(rate, key=rate.get, default=None)
        return top if top is not None and rate[top] >= part * self.last["all"] and rate[top] > 0 else None

    def together(self, src) -> list:
        """SRC with the others that make a tenth or more; with SRC None, those with a CRUMB when they make a third together. By the kernel's
 count only: an estimate that names three may be wrong three times."""
        if not self.exact:
            return [src] if src is not None else []
        us, all_ = self.last["units"], self.last["all"]
        rate = {r: n for r, n in self.last["rate"].items() if r not in self.held and us[r][2] != "child"}
        big = sorted((r for r in rate if rate[r] >= (PART if src is not None else CRUMB) * all_), key=rate.get, reverse=True)
        if src is None:
            return big if big and sum(rate[r] for r in big) >= THIRD * all_ else []
        return [src, *(r for r in big if r != src)]

    # ---------------------------------------------------------------- an episode

    def stamp(self, now=None) -> str:
        back = 0 if now is None else self.was[0] - now
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.wall() - back))

    def begin(self, now, kind):
        self.good = 0
        self.ep = {"kind": kind, "start": self.stamp(self.first), "t0": self.first, "values": self.values, "source": "", "steps": [], "seen_s": round(now - self.first, 1), "found_s": None, "stopped_s": None,
                   "pressed_s": None, "recovered_s": None, "step": -1, "at": None, "owners": {}, "read_mb": {}, "wrote": {}, "clear": [], "front": self.fore(), **self.unseen(), "front_made": [0, 0]}
        log.warning("batchguard: %s over the line: %s", kind, self.values)
        if kind == "mem":
            self.ep["grew_mb"] = self.grew()
            self.count()

    def count(self):
        """Bursts one after another are one shortage: nobody has a third of it, the Mac is asked for more than it has
 (91 bursts, each on record as recovered, 82 times nothing to press). dispatch/governor.py relieve
 ends processes of ours for it, sessions kept, while `crunch` stands in the guard's file."""
        t = self.wall()
        self.bursts = [b for b in self.bursts if t - b[0] <= CRUNCH_S] + [[t, 0.0]]
        if self.crunch:
            self.crunch.update(n=self.crunch["n"] + 1, last=t)
        elif len(self.bursts) >= CRUNCH_N:
            self.crunch = {"at": self.bursts[0][0], "n": len(self.bursts), "over_s": sum(b[1] for b in self.bursts), "last": t}
            log.warning("batchguard: %d bursts within %.0f s: short of memory as a whole", len(self.bursts), t - self.bursts[0][0])
        self.save(self.first)

    def eased(self, now):
        c, self.crunch, self.bursts = self.crunch, None, []
        self.keep({"kind": "crunch", "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(c["at"])), "n": c["n"], "over_s": round(c["over_s"], 1),
                   "recovered_s": round(c["last"] - c["at"], 1)})
        log.warning("batchguard: the shortage is over: %d bursts in %.0f s", c["n"], c["last"] - c["at"])
        self.save(now)

    def press(self, now, bad, kind):
        ep = self.ep
        after = lambda: round(now - ep["t0"], 1)
        self.effect(now)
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
        for name, n in self.last["owners"].items():
            ep["owners"][name] = ep["owners"].get(name, 0) + n
        for name, n in self.last.get("readers", {}).items():
            ep["read_mb"][name] = ep["read_mb"].get(name, 0) + n
        for d, n in self.last["fresh"].items():
            ep["wrote"][d] = ep["wrote"].get(d, 0) + n
        ep["exact"] = self.exact
        if ep["front"] and kind == "mem":        # what the app he looks at took back, however small beside the rest
            procs, found, made = self.last["procs"], self.last["units"], self.made
            ep["front_made"][0] += sum(n for p, n in made.items() if n > 0 and whose(p, procs, found, self.service) == f"app: {ep['front']}")
            ep["front_made"][1] += self.last["all"]
        self.again(kind)
        if self.wakes(kind or ep["kind"], after()):
            return
        if kind is None or ep["at"] is not None and now - ep["at"] < GAP_S.get(STEPS[min(ep["step"], 3)], STEP_S):
            return
        if not self.last["top"][0] and not ep.get("blind"):          # who takes it is not measured yet: with the next reading
            ep["blind"] = True
            return
        ep["kind"] = kind if ep["step"] < 0 else ep["kind"]
        mild = self.mild(ep["kind"])
        faint = ep["kind"] == "files" and HEARD_N <= sum(self.paths.values()) < HEARD_WELL
        src = self.source(THIRD if mild or faint else SHARE)
        srcs = self.together(src) if ep["kind"] == "mem" else [src] if src is not None else []
        src = srcs[0] if srcs else None
        if mild and ep["steps"] and self.values["decomp"] < 0.5 * ep["steps"][-1]["values"]["decomp"] and (src is None or now - ep["at"] < STEP_S):
            return                               # going down: a further step would only hit others, unless one of ours came late and keeps
                                                 # it up (a simulator, 82 % of a burst of 21 s, untouched)
        if src is None and self.drains(now) or self.ebbs(now):
            return
        if ep["found_s"] is None:
            ep["found_s"] = after()
            ep["source"] = self.last["units"][src][0] if src else self.own()
            ep["unit"] = src is not None
            ep["outside"] = "" if ep["source"] else self.others()
        first = src
        srcs = self.in_its_place(self.after_others(srcs), now)
        src = srcs[0] if srcs else None
        if first is not None and self.waited(first) and first != src:
            ep["spared"] = self.last["units"][first][0]
            if src is None:                      # nobody else to press: it goes on, and nobody small is hit for it
                return
        step = max(ep["step"] + 1, 0 if ep["kind"] == "cpu" else 1)
        if src is None:                          # no source of ours: give his work all the room there is
            step = max(step, 2)
        elif step == 0 and src in self.lowered:
            step = 1
        elif mild:                               # another one of ours goes on taking pages back: it is next, not everybody a little
            step = 1
        elif step > 2 and self.last["units"][src][2] != "child" and not (self.mild(kind) and self.last["rate"][src] < THIRD * self.last["all"]):
            # found late, never stopped yet: ending others leaves it running (41); pages only coming back take a third, as ever (01:43:56)
            step = 1
        if step > 2 and (mild or ep["kind"] == "files" and not self.short()):      # nothing is short that ending gives back (2.9 and 3.6 GB left)
            return
        ep["at"], ep["step"] = now, min(step, len(STEPS))
        if step >= len(STEPS):
            return
        began = time.monotonic()
        ep["steps"].append({"at": self.stamp(), "s": after(), "step": STEPS[step], "on": self.do(STEPS[step], srcs or [None], now, mild),
                            "took": round(time.monotonic() - began, 2), "values": self.values, "heard": round(sum(self.paths.values())),
                            "share": round(sum(self.last["rate"][r] for r in srcs) / self.last["all"], 2), "top": self.last["top"][0]})
        h = self.held.get(src)
        if ep["stopped_s"] is None and h and not set(h["pids"]) <= set(h.get("keep", ())):
            ep["stopped_s"] = round(after() + ep["steps"][-1]["took"], 1)
        log.warning("batchguard: %s %s after %.1f s: %s", STEPS[step], ep["steps"][-1]["on"], after(), self.values)
        self.save(now)

    def short(self) -> bool:
        """Memory itself is short, the one thing that ending paused work gives back."""
        return self.values["avail"] < self.lines["avail"] or self.values["swap"] >= self.lines["swap"]

    def mild(self, kind) -> bool:
        """Room left: pages only come back."""
        return kind == "mem" and self.values["avail"] >= self.lines["avail"] and self.values["swap"] < self.lines["swap"]

    def wakes(self, kind, after) -> bool:
        """What was paused is waking and takes its own pages back: pausing it again would only have it take them once more
."""
        r = next((r for r, h in self.held.items() if "left" in h and self.last["rate"].get(r, 0) >= THIRD * self.last["all"]), None)
        if r is None or not self.mild(kind):
            return False
        if self.ep["found_s"] is None:
            self.ep.update(found_s=after, source=self.held[r]["name"])
        return True

    def places(self) -> dict:
        """{place in words: events heard there} of this file storm."""
        out = {}
        for d, n in self.ep["wrote"].items():
            out[place(d)] = out.get(place(d), 0) + n
        return out

    def own(self) -> str:
        """Ours that took most although it is never pressed (the service, a lane, a shared browser); '' when most is not ours."""
        if self.ep["kind"] == "files":
            if sum(self.ep["wrote"].values()) >= HEARD_N:
                return written(self.places())[0]
            name = max(self.ep["owners"], key=self.ep["owners"].get, default="")      # too little heard: by the calls made
            return "" if not name or OURS.match(name) else f"{name if name.startswith('AI Legion') else f'AI Legion: {name}'}, by its calls"
        name = max(self.last["owners"], key=self.last["owners"].get, default="") if self.exact else ""
        return name if name and not OURS.match(name) and self.last["owners"][name] >= SHARE * self.last["all"] else ""

    def others(self) -> str:
        """What is not ours and took most, in words: the place written to most once enough was heard, else the busiest process.
 In a file storm the busiest of all of it: that of the last second was the service itself (21)."""
        top = "" if HURT.match(self.last["top"][0]) else self.last["top"][0]
        if self.ep["kind"] != "files":
            return top
        if sum(self.ep["wrote"].values()) >= HEARD_N:
            return written(self.places())[1]
        calls = {k: n for k, n in self.ep["owners"].items() if OURS.match(k) and not HURT.match(k)}
        return OURS.sub("", max(calls, key=calls.get), count=1) if calls else top

    def effect(self, now, ended=False):
        """What the last step did, 2 s later: it worked when what was short went down by half."""
        ep = self.ep
        last = ep["steps"][-1] if ep["steps"] else None
        if last and "then" not in last and (ended or now - ep["at"] >= 2):
            key = "decomp" if last["values"]["decomp"] >= self.lines["decomp"] or ep["kind"] == "mem" else ep["kind"]
            if key in ("decomp", "files"):
                last["then"] = {"decomp": self.values["decomp"], "files": self.values["files"], "avail": self.values["avail"]}
                last["worked"] = bool(last["on"]) and self.values[key] <= 0.5 * last["values"][key]

    def drains(self, now) -> bool:
        """The writer stands paused and nobody else is heard writing: only its backlog is left, a further step would hit others."""
        others = sum(self.paths.values()) - sum(n for r, n in self.last["rate"].items() if r in self.held)
        return self.ep["kind"] == "files" and self.ep["step"] == 1 and bool(self.held) and now - self.ep["at"] < DRAIN_S \
            and (others < 100 or sum(self.paths.values()) < 100)

    def ebbs(self, now) -> bool:
        """The writer stands paused and fseventsd is down by half: whoever is heard writing now did not make the storm (a drill of an agent's tests were stopped beside it). Not for long: a second real writer stands within 10 s too."""
        ep = self.ep
        return ep["kind"] == "files" and ep["step"] == 1 and bool(self.held) and now - ep["at"] < DRAIN_S / 3 \
            and self.values["files"] <= 0.5 * ep["steps"][-1]["values"]["files"]

    def do(self, step, srcs, now, mild=False) -> list:
        us, rate, src = self.last["units"], self.last["rate"], srcs[0]
        if step == "lower":
            return [self.slow(src)]
        if step == "pause":
            rests = lambda r: us[r][2] != "child" or us[r][0].startswith("browser") and self.ep.get("spared") and self.idle(r)
            return [self.stop(r, now, mild) if rests(r) else self.slow(r) for r in srcs]
        if step == "all":
            # pages only coming back: standing still helps nobody (bursts gone in 4 s, a merge batch with 5 to 20 % stood 110 s each time)
            if mild:
                return [self.slow(r) for r in sorted(us) if r not in self.held and rate[r] >= SHARE * self.last["all"] and not self.waited(r)]
            busy = {r for r, u in us.items() if r not in self.held and (u[2] == "work" or rate[r] >= 0.05 * self.last["all"])}
            beside = self.ep["kind"] == "files" and not self.short()      # a storm that is not theirs: a short stop, never doubled
            busy = {r for r in busy if r in srcs or not self.waited(r)}
            return [self.stop(r, now, beside and r not in srcs) if us[r][2] == "work" or r in srcs and us[r][2] in ("tool", "session") else self.slow(r) for r in sorted(busy)]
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

    def stop(self, r, now, mild=False) -> str:
        name, pids, kind = self.last["units"][r]
        self.send(pids, signal.SIGSTOP)
        keep = self.busy(pids)
        self.send(keep, signal.SIGCONT)
        for p in keep:
            try:
                self.low(p)
            except OSError:
                pass
        if keep:                                 # these went on, lowered: they come back like any other
            self.lowered.setdefault(r, {"name": name, "pids": sorted(keep), "cmd": self.last["procs"][r][1][:200]})
        n, at = self.times.get(name, (0, 0))
        n = n + 1 if now - at < 900 else 1
        self.times[name] = (n, now)
        self.held[r] = {"name": name, "kind": kind, "pids": pids, "keep": sorted(keep), "cmd": self.last["procs"][r][1][:200], "at": now, "who": self.who(pids),
                        "since": self.stamp(), "for": CALM_S if mild else min(HOLD_MAX_S, CALM_S * 2 ** (n - 1)), "mild": mild}
        if self.waited(r):
            self.held[r].update({"await": True, "for": REST_CALM_S, "rest": REST_S["mild" if mild else "short"]})
        elif kind == "child":
            self.held[r]["rest"] = CALM_S        # a browser: a call to it waits no longer than this
        return name + (" (lowered, holds a lock)" if set(pids) <= set(keep) else "")

    def who(self, pids, procs=None) -> dict:
        """{pid: [its command, when it was started]}: what was paused is let go also when the one that started it has ended meanwhile."""
        procs = self.last["procs"] if procs is None else procs
        return {str(p): [procs[p][1][:200], self.since(p)] for p in pids if p in procs}

    def same_one(self, p, was, procs) -> bool:
        """P is the process noted at the pause, no reused pid. One stopped between fork and exec shows other words later but was
 started at the same moment (by its words alone it stood for good, and the night run with it for 31 min)."""
        if p not in procs:
            return False
        cmd, at = was if isinstance(was, (list, tuple)) else (was, None)
        return procs[p][1][:200] == cmd or at is not None and abs(self.since(p) - at) < 0.001

    def again(self, kind):
        """Still over a line: what is paused stays so, also what it started since and what somebody else let go."""
        procs = self.last["procs"]
        for r, h in list(self.held.items()):
            if "left" in h:                      # waking: in a real shortage it is a unit like any other again, judged by what it makes
                if kind and not self.mild(kind) and (kind != "files" or self.short() or r not in self.ep["clear"] and self.last["rate"].get(r, 0) >= SHARE * self.last["all"]):
                    self.send([*h.get("up", ()), *(p for g in h["left"] for p in g)], signal.SIGCONT)
                    del self.held[r]
                continue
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
        self.effect(now, True)
        if self.ep["kind"] == "files" and self.ep["found_s"] is not None and not self.ep.get("unit"):      # by all that was heard, not its first two seconds
            self.ep["source"] = self.own()
            self.ep["outside"] = "" if self.ep["source"] else self.others()
        elif self.ep["kind"] != "files" and not self.ep.get("unit") and sum(self.ep["owners"].values()) > 0:
            self.ep["source"], self.ep["outside"] = named(self.ep["owners"], self.exact)
        ep = {k: v for k, v in self.ep.items() if k not in ("t0", "at", "step", "front_made", "unit", "blind", "clear")}
        wrote = ep.pop("wrote")
        if ep["kind"] == "files":                # few events and a busy fseventsd: each one costs it much, not their number
            ep["events"], sums = sum(wrote.values()), self.places()
            ep["wrote"] = {k: round(n / ep["events"], 3) for k, n in sorted(sums.items(), key=lambda x: -x[1])[:8]}
            ep["tenthlegion_wrote"] = round(sum(n for d, n in wrote.items() if TENTHLEGION.match(d)) / ep["events"], 3) if wrote else 0
        ep["over_s"] = ep["recovered_s"]
        ep["slow"] = ep["over_s"] > SLOW_S
        mine, all_ = self.ep["front_made"]
        ep["back_mb"] = self.back(self.base)
        ep["front_mb"] = round(ep["back_mb"] * mine / all_) if all_ else 0
        if ep["kind"] == "mem" and self.bursts:
            self.bursts[-1][1] = ep["over_s"]
        if self.crunch and ep["kind"] == "mem":  # one burst of a shortage that goes on is no recovery
            self.crunch.update(last=self.wall(), over_s=self.crunch["over_s"] + ep["over_s"])
            ep["recovered_s"] = None
        if ep["kind"] != "files":
            ep["parts"] = parts(ep["owners"])
        whole = sum(ep["owners"].values()) or 1
        ep["owners"] = {k: round(n / whole, 3) for k, n in sorted(ep["owners"].items(), key=lambda x: -x[1])[:KEPT_N]}
        ep["read_mb"] = {k: n >> 20 for k, n in sorted(ep["read_mb"].items(), key=lambda x: -x[1])[:5] if n >= 1 << 20}
        self.episodes = [*self.episodes, ep][-50:]
        self.keep(ep)
        self.ep, self.first, self.hot = None, None, {}          # the next one counts from its own first reading
        log.warning("batchguard: over after %.1f s (source %s, steps %s)%s", ep["over_s"], ep["source"] or f"outside AI Legion: {ep.get('outside')}",
                    [s["step"] for s in ep["steps"]], " SLOW: a defect to repair" if ep["slow"] else "")
        self.save(now)

    def keep(self, ep, name="batchguard.episodes.jsonl"):
        """All episodes of the last days: 50 of them were gone within the hour (12/23), and with them what a repair is checked against."""
        keep(self.file.with_name(name), ep)

    # ---------------------------------------------------------------- making way

    def make_way(self, now):
        """Heavy work nobody waits for stands while a transcription he waits for runs, or stands in the queue and may start any moment.
 The same stop, the same record and the same waking as in a burst; only what ends it differs (release)."""
        if now - self.way_at < (WAY_LOOK_S if self.way else WAY_IDLE_S):
            return
        self.way_at = now
        try:
            line = self.queue()
        except Exception as e:                   # noqa: BLE001 (the queue cannot be read: what runs still counts)
            log.warning("batchguard: heavy queue not read: %r", e)
            line = {}
        procs = self.procs()
        found = {r: u for r, u in units(procs, self.service).items() if not self.standing(getattr(procs, "jobs", {}).get(r))}
        runs = [p for r, (name, pids, _) in found.items() if self.awaited(name, pids, procs) for p in pids if p in procs
                and self.speech(p, procs[p][1]) and not re.search(r"/media\.py (?!_whisper)", procs[p][1]) and self.age(p) >= WAY_SHORT_S]
        waits = [p for p in line.get("waits", ()) if p in procs]
        if runs or waits:
            if not self.way or runs and not self.way["ran"]:
                self.way = {"for": (runs or waits)[0], "ran": bool(runs), "since": now}
                self.say_way("transcription he waits for " + ("runs" if runs else "is queued"), self.way["for"], procs)
            self.way["last"] = now
        elif not self.way:
            self.way_cpu = None
            return
        elif now - self.way["last"] >= WAY_GONE_S:
            self.say_way("transcription he waits for is over", self.way["for"], {})
            self.way, self.way_cpu = None, None
            return
        spent = {p: self.use(p) for p in procs}
        was, self.way_cpu = self.way_cpu, (now, spent)
        if not self.stands(now) or not (runs or waits):
            return
        jobs, ahead = getattr(procs, "jobs", {}), set(line.get("holds", ()))
        for r, (name, pids, kind) in found.items():
            h = self.held.get(r)
            if h and h.get("way") and not self.yields(name, pids, kind, procs, jobs):
                h["his"] = True                  # `dispatch.py prio` came for it meanwhile
            elif h and h.get("way"):             # let go by somebody else, or with children of its own by now
                h["pids"] = pids
                h["who"] = {**h.get("who", {}), **self.who(pids, procs)}
                self.send([p for p in pids if p not in getattr(procs, "stopped", ()) and p not in h.get("keep", ())], signal.SIGSTOP)
            before = bool(ahead & set(pids))
            if h or not self.yields(name, pids, kind, procs, jobs):
                if h and before and "left" not in h and not h.get("await") and self.yields(name, pids, kind, procs, jobs):
                    h["way"] = True              # standing for a burst already: the slot it holds may be passed now
                continue
            if not before and (self.age(r) < WAY_AGE_S or not self.heavy(pids, spent, was, now)):
                continue
            self.last = {**(self.last or {}), "units": {**(self.last or {}).get("units", {}), r: (name, pids, kind)}, "procs": procs}
            self.stop(r, now)
            self.held[r]["way"] = True
            self.held[r].pop("rest", None)
            self.say_way("paused " + name + (", it holds the slot" if before else ""), r, procs)
            self.save(now)

    def age(self, pid) -> float:
        return self.wall() - self.since(pid)

    def stands(self, now) -> bool:
        return now - self.way["since"] < (WAY_MAX_S if self.way["ran"] else WAY_WAIT_S)

    def yields(self, name, pids, kind, procs, jobs) -> bool:
        """The unit may stand for it: no work of his, none he waits for, nothing that is lost or felt outside when it stops."""
        if kind == "work" and not WORKS.get(name, (0, 0, 0, False))[3] or kind not in ("work", "tool") or name.startswith(("terminal session", "transcription")):
            return False
        return not any(self.ranked(jobs[p]) for p in pids if jobs.get(p)) and not any(WAY_NEVER.search(procs[p][1]) for p in pids if p in procs)

    def heavy(self, pids, spent, was, now) -> bool:
        if not was or now <= was[0]:
            return False
        cores = sum(max(0, spent[p][1] - (was[1][p][1] if p in was[1] else 0)) for p in pids if p in spent) / tick_rate() / (now - was[0])
        return cores >= WAY_CPU or cores >= IDLE_CPU and sum(spent[p][3] for p in pids if p in spent) >= WAY_MB << 20

    def say_way(self, what, pid, procs):
        row = {"at": self.stamp(), "what": what, "pid": pid, "cmd": procs.get(pid, (0, ""))[1][:200], "avail_mb": self.values.get("avail"), "idle": self.values.get("idle")}
        log.warning("batchguard: making way: %s (pid %s): %s", what, pid, self.values)
        self.keep(row, "batchguard.way.jsonl")

    # ---------------------------------------------------------------- letting go

    def is_awaited(self, h, now) -> bool:
        """What stands or is lowered is a transcription he waits for, by now: priority may have come after the step."""
        if not h.get("await") and now - h.get("asked", -1e9) >= 5:
            self.ranks.clear()                   # asked anew: two waits of 5 s would add up
            h.update({"asked": now, "await": self.awaited(h["name"], h["pids"], self.last["procs"] if self.last else self.procs())})
        return bool(h.get("await"))

    def release(self, now):
        for r, h in list(self.lowered.items()):  # one he waits for is back at full speed at the first calm
            if self.calm_at is not None and now - self.calm_at >= REST_CALM_S and self.is_awaited(h, now):
                self.full_speed(r, h, self.procs())
                del self.lowered[r]
        for r, h in list(self.held.items()):
            if self.is_awaited(h, now):
                h.setdefault("rest", REST_S["short"])
                h["for"] = REST_CALM_S
            if "left" in h and h.get("await"):   # priority came while it was waking by turns
                self.send([*h.get("up", ()), *(p for g in h["left"] for p in g)], signal.SIGCONT)
                del self.held[r]
                self.rested = now
                continue
            if "left" in h:
                self.next_up(r, h, now)
                continue
            h["at"] = now if h["at"] is None else h["at"]
            if h.get("way"):
                if self.way and self.stands(now) and not h.get("await") and not h.get("his"):
                    continue
                del h["way"]                     # from here like any other: branch by branch, once the Mac is calm
                h.update({"at": now, "for": 0.0, "mild": True})
                self.say_way("resumed " + h["name"], r, self.procs())
            quiet = self.calm_at is not None and now - self.calm_at >= h["for"]
            stands = h["kind"] == "work" and self.ep and self.ep["kind"] == "files" and not self.short()      # and the storm goes on: it is not the one that writes
            if not quiet and now - h["at"] < (h["rest"] if "rest" in h else MILD_MAX_S if h.get("mild") or stands else AGENT_MAX_S if h["kind"] in ("tool", "session") else HOLD_MAX_S):
                continue
            procs = self.procs()
            same = {int(p) for p, was in h.get("who", {}).items() if self.same_one(int(p), was, procs)}
            if procs.get(r, (0, ""))[1][:200] == h["cmd"]:
                same |= {p for p in {*tree(r, family(procs)), *h["pids"]} if p in procs}
            if h.get("await"):                   # it stood too short to lose its pages: all of it goes on at once
                self.send(sorted(same), signal.SIGCONT)
                del self.held[r]
                self.rested = now
                log.warning("batchguard: resumed %s (pid %s), he waits for it: %s", h["name"], r, self.values)
                self.save(now)
                continue
            if stands and not quiet:
                self.ep["clear"].append(r)
            h.update(left=self.branches(r, same, procs), woke=None, on=now, up=[], nap=None)
            self.calm_at = now if quiet else self.calm_at
            log.warning("batchguard: resumed %s (pid %s): %s", h["name"], r, self.values)
            self.next_up(r, h, now)
            self.save(now)
            return
        if self.lowered and not self.held and self.calm_at is not None and now - self.calm_at >= 3 * CALM_S:
            procs = self.procs()
            for r, h in self.lowered.items():
                if h["name"].split(":")[0] not in WORKS or h["name"] in TIMED:      # the night run crawled on till its end
                    self.full_speed(r, h, procs)
            self.lowered = {}

    def full_speed(self, r, h, procs):
        if procs.get(r, (0, ""))[1][:200] != h["cmd"]:
            return
        log.warning("batchguard: %s (pid %s) is back at full speed", h["name"], r)
        for p in [p for p in tree(r, family(procs)) if not GIT.match(procs.get(p, (0, ""))[1])]:       # the queue's own git runs lowered on purpose
            try:
                self.low(p, False)
            except OSError:
                pass

    def next_up(self, r, h, now):
        """One bad record never ends the readings (11:03-11:13: each failed at its end, nothing was saved, the guard was started again every minute)."""
        try:
            self.wake(r, h, now)
        except Exception:
            log.exception("batchguard: %s could not be woken in turn, all of it goes on", h.get("name"))
            self.send([*h.get("up", ()), *h.get("pids", ()), *(p for g in h["left"] for p in g)], signal.SIGCONT)
            self.held.pop(r, None)

    def branches(self, r, pids, procs) -> list:
        """PIDS of the paused tree R in the order they wake: the stem down to where it forks, then each branch by itself."""
        kids, stem, left = family(procs), [], set(pids)
        q = r if r in left else None
        while q is not None:
            stem.append(q)
            down = [k for k in kids.get(q, []) if k in left]
            q = down[0] if len(down) == 1 else None
        left -= set(stem)
        roots = [p for p in sorted(left) if procs[p][0] not in left]
        return [g for g in [stem, *([p for p in tree(p, kids) if p in left] for p in roots)] if g]

    def wake(self, r, h, now):
        """The next branch goes on once the last one has its pages back, WAKE_LATE_S later whatever the readings say.
 Those awake rest every other NAP_S while they alone keep the Mac over the line: they lose no page by it."""
        if h.get("nap") is not None:
            if now - h["nap"] >= NAP_S:
                self.send(h["up"], signal.SIGCONT)
                h.update(nap=None, on=now)
            return
        if h.get("up") and self.by == 2 and self.values["decomp"] >= self.lines["decomp"] and self.mild("mem") and now - h["on"] >= NAP_S + (h["on"] == h["woke"]) \
                and self.last["rate"].get(r, 0) >= THIRD * self.last["all"]:
            self.send(h["up"], signal.SIGSTOP)
            h["nap"] = now
            return
        if h["woke"] is not None and now - h["woke"] < WAKE_S or h["left"] and h["woke"] is not None \
                and self.values["decomp"] >= 0.5 * self.lines["decomp"] and now - h["woke"] < WAKE_LATE_S:
            return
        if h["left"]:
            procs = self.procs()
            go = [p for p in h["left"].pop(0) if p in procs and self.same_one(p, h.get("who", {}).get(str(p), procs[p][1][:200]), procs)]
            self.send(go, signal.SIGCONT)
            h.update(woke=now, on=now, up=[*h.get("up", ()), *(p for p in go if p in h["pids"] and p not in h.get("keep", ()))])
        elif h["woke"] is None or now - h["on"] >= SETTLE_S and self.values["decomp"] < 0.5 * self.lines["decomp"] or now - h["woke"] >= MILD_MAX_S:
            del self.held[r]
            log.warning("batchguard: %s is awake (pid %s): %s", h["name"], r, self.values)
            self.save(now)

    def save(self, now):
        self.saved = now
        steady.put(self.file, json.dumps({"at": self.wall(), "pid": os.getpid(), "values": self.values, "episode": self.ep, "crunch": self.crunch, "held": self.held,
                                          "lowered": self.lowered, "episodes": self.episodes}, ensure_ascii=False, indent=1))


def named(owners, exact=True) -> tuple:
    """(source, outside) of a burst of memory or CPU by all that was taken in it, not by the one reading that found it: the biggest owner with
 a name of its own. When none has a fair share (a third, by the estimate) many take a little: whose they are together, and which took most.
 fseventsd is left out, and what it took: it is hit like everybody (12/27: 422 bursts were laid on it alone)."""
    owners = {k: n for k, n in owners.items() if not HURT.match(k)}
    all_ = sum(owners.values())
    if all_ <= 0:
        return "", ""
    known = {k: n for k, n in owners.items() if not k.endswith("small ones")} or owners
    top = max(known, key=known.get)
    if known[top] < (SHARE if exact else THIRD) * all_:
        sides = {}
        for k, n in owners.items():
            side = OURS.match(k)
            sides[side[1] if side else "AI Legion"] = sides.get(side[1] if side else "AI Legion", 0) + n
        side = max(sides, key=sides.get)
        mine = {k: n for k, n in known.items() if (OURS.match(k) or ("", "AI Legion"))[1] == side}
        name = f"{side}: many together" + (f", {OURS.sub('', max(mine, key=mine.get), count=1)} most" if mine else "")
        return (name, "") if side == "AI Legion" else ("", name)
    return ("", OURS.sub("", top, count=1)) if OURS.match(top) else (top, "")


def parts(owners) -> dict:
    """{AI Legion, app, macOS, other, fseventsd: its share of all that was taken}, the largest first."""
    all_, out = sum(owners.values()) or 1, {}
    for k, n in owners.items():
        side = OURS.match(k)
        side = "fseventsd" if HURT.match(k) else side[1] if side else "AI Legion"
        out[side] = out.get(side, 0) + n / all_
    return {k: round(n, 3) for k, n in sorted(out.items(), key=lambda x: -x[1])}


def sourced(e) -> bool:
    """Is it known whom the finished episode E came from? fseventsd alone is nobody; many together count when half of what was
 taken, fseventsd's own part aside, stands under a name or a side (his apps, macOS, AI Legion)."""
    name, own = e.get("source") or e.get("outside") or "", e.get("owners") or {}
    if not name or HURT.match(name) or name.endswith("fseventsd most"):
        return False
    if "many together" not in name and not name.endswith("small ones"):
        return True
    rest = 1 - sum(n for k, n in own.items() if HURT.match(k))
    return sum(n for k, n in own.items() if not HURT.match(k) and k != "other: many small ones") >= 0.5 * rest


def written(places) -> tuple:
    """(source, outside) of a file storm by the places written to: ours when all of AI Legion's together is the largest writer."""
    ours, rest = ({k: n for k, n in places.items() if k.startswith("AI Legion: ") == mine} for mine in (True, False))
    most = max(rest, key=rest.get, default="")
    return (max(ours, key=ours.get), "") if ours and sum(ours.values()) >= rest.get(most, 0) else ("", most)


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
    g, last = Guard(home, service, front=lambda: health(port), writes=Writes(), meter=Meter(), fore=Front(home), disk=loaded, queue=queued), time.monotonic()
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


def ended(name, since, state=None) -> str:
    """When the guard ended NAME after SINCE (epoch), '' when it did not: such a run did not fail, it was taken away."""
    d = read(Path(state or state_dir()) / "batchguard.json")
    for e in [*(d.get("episodes") or []), d.get("episode") or {}]:
        for s in e.get("steps") or []:
            if s.get("step") == "end" and name in (s.get("on") or []) and time.mktime(time.strptime(s["at"], "%Y-%m-%d %H:%M:%S")) >= since - 1:
                return s["at"]
    return ""


def holding(job, state=None, now=None) -> str:
    """What the guard keeps from running at full speed for JOB now, in one line for `dispatch.py prio / resume`: its own commands, and
 a transcription started from the chat, which may be the one JOB waits for. The governor's word alone was taken for all of it."""
    d = read(Path(state or state_dir()) / "batchguard.json")
    if (now or time.time()) - (d.get("at") or 0) > STALE_S:
        return "batchguard: no fresh reading, unknown whether it holds any of its processes (python3 tenthlegion/core/batchguard.py)"
    out = []
    for key, what in (("held", "stopped"), ("lowered", "lowered")):
        for r, h in (d.get(key) or {}).items():
            name = h.get("name") or ""
            mine = re.match(rf"agent {re.escape(job)}\b", name)
            if not mine and not name.startswith("transcription"):
                continue
            how = "waking" if key == "held" and "left" in h else what
            limit = f", {h.get('rest') or REST_S['short']:.0f} s at most" if how == "stopped" and h.get("await") else ""
            out.append(f"{name} (pid {r}{'' if mine else ', started from the chat'}) {how}" + (f" since {h['since'][11:]}" if h.get("since") else "") + limit)
    return "batchguard: " + ("still holds " + "; ".join(out) if out else "holds none of its processes")


_since = {}


def at_mark(now) -> bool:
    """The seconds round a clock mark (00,:05,...) when the timers of the system and of every app go off together:
 49 of 251 episodes began within 12 s of one (chance: 10), and 7 of the 9 on the hour in the
 very second our own heartbeat started there."""
    return now % 300 >= 300 - MARK_S[0] or now % 300 < MARK_S[1]


def in_exam(now) -> bool:
    """Is he in a written test or an interview (core/examtime.py)? Imported here: the guard's own process knows nothing of the service."""
    state_dir()                 # puts tenthlegion/ on the path
    from core import examtime
    return bool(examtime.silence(now))


def may_start(name, patience=None, state=None, now=None) -> tuple:
    """(ok, why not) for a work of WORKS about to start: no episode going on, nothing paused, and room by the governor's
 batch lines. After PATIENCE seconds of waiting only an episode, or the ~25 s of a clock mark, still holds it. For worker threads, never the event loop."""
    if state is None and os.environ.get("TENTHLEGION_NO_SETTINGS"):     # a test or an agent: never held by the live guard's word
        return True, ""
    now = now or time.time()
    if name != "heartbeat" and in_exam(now):                       # the heartbeat asks for itself: a round of his own runs
        return False, "his test or interview"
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
    why = why or ("clock mark" if at_mark(now) else "")
    if not why:
        _since.pop(name, None)
    return not why, why


class Keeper:
    """Ticked by core/starve.py: keeps the guard's process alive and the merge queue's hold in step with it."""

    def __init__(self, home, port=8787, start=None, gone=away, queue=None, wall=time.time, relieve=None, asked=lambda: False):
        self.relieve, self.relief, self.asked = relieve, None, asked       # ASKED: a transcription he waits for lacks the memory to start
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
        if self.relieve and (read(self.home / "batchguard.json").get("crunch") or self.asked()) and not (self.relief and self.relief.is_alive()):
            self.relief = threading.Thread(target=self.relieve, name="memory-relief", daemon=True)
            self.relief.start()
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
 or asleep; in any case none starts during an episode or in his test or interview. A hold somebody else made is left alone."""
        if self.queue is None:
            from core import mergeq
            self.queue = mergeq
        q, hold = self.queue, Path(self.queue.STATE) / "hold"
        kept = hasattr(q, "KEPT_TREES")
        waiting = {r.get("branch") for r in q.items() if r["status"] == "queued"} if not kept else set()
        mine = hold.exists() and hold.read_text().strip() == MARK
        d = read(self.home / "batchguard.json")
        want = bool(d.get("episode") or d.get("held")) and self.wall() - (d.get("at") or 0) <= STALE_S \
            or in_exam(self.wall()) or not kept and not waiting & OPEN and not self.gone()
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
                    (d / f"{i}.tmp").write_text(str(i))          # the same files again: a new one each time stays with fseventsd for good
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
    one = lambda e: (f"{e['start']} {e['kind']}: source {e['source'] or 'outside AI Legion, most by ' + (e.get('outside') or '?')}; found {e['found_s']} s, pressed "
                     f"{e['pressed_s']} s, {'recovered %s s' % e['recovered_s'] if e['recovered_s'] is not None else 'over the line %s s, not recovered' % e.get('over_s')}; " + ("; ".join(f"{s['step']} {', '.join(s['on'])} at {s['s']} s" for s in e["steps"]) or "no step")
                     + ("; taken back by " + ", ".join(f"{k} {100 * n:.0f}%" for k, n in e["parts"].items()) if e.get("parts") else "")
                     + "".join(f"; {k} had grown by {n} MB just before" for k, n in list((e.get("grew_mb") or {}).items())[:1] if n >= 100)
                     + "".join(f"; {k} read {n} MB from the disk" for k, n in list((e.get("read_mb") or {}).items())[:1] if n >= 500)
                     + (f"; {e['events']} file events, {100 * e['tenthlegion_wrote']:.0f}% of them AI Legion's" if "tenthlegion_wrote" in e else "")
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


def hours(home, start, end, app="WeChat") -> str:
    """How the Mac did from START to END ("YYYY-MM-DD HH:MM", the Mac's clock), from the guard's records only: bursts, those over 10 s,
 the longest, what ours held, and the bursts while APP was in front. Reads, writes nothing."""
    a, b = (datetime.strptime(x, "%Y-%m-%d %H:%M") for x in (start, end))
    if b <= a:
        raise SystemExit("END must be after START")

    def rows(name, key):
        for f in (Path(home) / f"{name}.jsonl.1", Path(home) / f"{name}.jsonl"):
            for line in f.read_text(errors="replace").splitlines() if f.exists() else ():
                try:
                    r = json.loads(line)
                    if a <= datetime.strptime(r[key], "%Y-%m-%d %H:%M:%S") < b:
                        yield r
                except (ValueError, KeyError, TypeError):
                    continue
    eps, notes = [e for e in rows("batchguard.episodes", "start") if e.get("kind") != "crunch"], list(rows("batchguard.mem", "at"))
    over = lambda es: [e.get("over_s") or e.get("recovered_s") or 0 for e in es]   # noqa: E731
    mean = lambda k: f"{sum(n.get(k, 0) for n in notes) / len(notes):.0f}" if notes else "no record"   # noqa: E731
    span, secs = (b - a).total_seconds() / 3600, over(eps)
    known, mine = [e for e in eps if "front" in e], [e for e in eps if e.get("front") == app]
    out = [f"{start} - {end} ({time.strftime('%Z')}), {span:g} h; {len(notes)} of {span * 60:.0f} minutes on record",
           f"bursts: {len(eps)}, {len(eps) / span:.1f} an hour, {sum(secs) / span:.0f} s an hour",
           f"over 10 s: {sum(s > 10 for s in secs)}, {sum(s > 10 for s in secs) / span:.1f} an hour; longest {max(secs, default=0):.1f} s",
           f"MB held, mean: ours {mean('ours_mb')}, his apps {mean('his_mb')}; the whole Mac asked for {mean('asked_mb')}; agents {'no record' if not notes else round(sum(n['agents'] for n in notes) / len(notes), 1)}",
           f"source known: {sum(map(sourced, eps))} of {len(eps)}",
           f"{app} in front: {sum(n.get('front') == app for n in notes)} min; bursts {len(mine)}, longest {max(over(mine), default=0):.1f} s, "
           f"{sum(e.get('front_mb') or 0 for e in mine)} MB taken back by {app}, {sum(e.get('back_mb') or 0 for e in mine)} MB by the whole Mac"
           + (f" ({len(eps) - len(known)} bursts from before the app in front was kept)" if len(known) < len(eps) else "")]
    asked = [r for r in rows("batchguard.front", "at") if r.get("app") == app]
    stuck = [s["s"] for r in asked for s in r["stuck"] if s["s"] > STUCK_S]
    out.append(f"{app}'s main thread: asked {sum(r['asked'] for r in asked)} times, answered {sum(r['answered'] for r in asked)}, slowest answer "
               f"{max((r['ms'][2] for r in asked if r['ms']), default=0):.0f} ms; stuck over {STUCK_S:g} s: {len(stuck)}, longest {max(stuck, default=0):.1f} s; "
               f"asking took {sum(r['cpu_ms'] for r in asked):.0f} ms of CPU in {sum(r['span_s'] for r in asked) / 60:.0f} min" if asked
               else f"{app}'s main thread: not asked, it was not in front")
    blank = [n.get("front_why") or "no reason kept" for n in notes if not n.get("front")]
    if blank:
        out.append("no app in front named: " + ", ".join(f"{blank.count(w)} min {w}" for w in sorted(set(blank))))
    return "\n".join(out)


def service_pid(home) -> int:
    return int(read(Path(home) / "service.json").get("pid") or 0)


def main(a):
    if a[:1] == ["watch"]:
        watch(int(a[1]), Path(a[2]), int(a[3]))
    elif a[:1] == ["drill"]:
        drill(*a[1:5])
    elif a[:1] == ["meter"]:
        meter()
    elif a[:1] == ["hours"]:
        if len(a) not in (3, 4):
            raise SystemExit('batchguard.py hours "" "" [app]')
        print(hours(state_dir(), *a[1:4]))
    elif a[:1] == ["works"]:
        print("\n".join(f"{n}: started by {w[1]}; before it starts: {w[2]}; " + ("ended" if w[3] else "stays paused") + " when pausing is not enough" for n, w in WORKS.items()))
    else:
        print(told(state_dir()))


if __name__ == "__main__":
    main(sys.argv[1:])
