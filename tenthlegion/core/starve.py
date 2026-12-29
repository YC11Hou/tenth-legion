# SPDX-License-Identifier: MIT
"""Starvation watchdog: notices when the AI Legion service itself is starved of CPU / GIL and acts at once.

Incident load 434 on 10 cores, web posts retried 10 times, Discord's gateway "stopped
responding" three times, 8787 silent for 10-20 s, and nothing inside AI Legion noticed. This thread wakes every ~1 s
and samples three probes, each against its own line (cfg `starve`, env overrides TENTHLEGION_STARVE_<KEY>):

 lag scheduler / GIL oversleep of this thread's own 1 s sleep, and the web event loop's call_soon_threadsafe
 round trip (Web channel `.app.loop`), and how long a no-op waits in that loop's default thread pool (page,
 gzip, device-report work all queue there; a 10 s backlog with a healthy loop once went unseen);
 breach = `lag_count` samples over `lag_s` within `lag_window_s`
 web GET http://127.0.0.1:<web.port>/api/auth/state (no auth, cheap) every `web_every_s`, timeout `web_timeout_s`;
 breach = `web_count` probes in a row over `web_s` or failed
 discord the gateway client's heartbeat (client.latency, age of the last ACK, is_ready / is_closed) every
 `discord_every_s`; breach = `discord_count` samples in a row over `discord_s` / ack older than
 `discord_ack_s`, or not ready for `discord_down_s` once the process is up `min_uptime_s`; a breach of
 this probe alone counts only while load1 >= `discord_load_per_core` x cores (else it is the network)

 disk no starvation, but the same watch, alert path and record: free space, once a minute; under 5% of the
 disk (or `disk_gb`, if set) the rebuildable leftovers are swept by a child process and he is told (core/disk.py,
 2026-12-17 0.6 GB left)

 storm background work writing, computing or filling memory until the Mac sticks: core/batchguard.py, a process of its own kept alive here

 self not starvation but the opposite: the service's own CPU (os.times, this process only) every `self_every_s`
 over `self_window_s`; at >= `self_cpu` cores, at most once per `self_cooldown_s`, a ~`self_sample_s` sample
 names the hottest threads (Mach per-thread CPU + their innermost frame in AI Legion's own code) in one WARNING
 line, values `self_hot` and state/starve-stacks/cpu-<time>.txt; a record only: no episode, freeze or message
            

Mac sleep / wake is ignored: a wall-vs-monotonic jump over `sleep_jump_s` or an oversleep over `max_oversleep_s`
drops the sample, resets every counter and opens a `wake_grace_s` grace period.

A breach opens an episode, and what is done follows its kind (`kind`), since freezing agents only gives back CPU
(to 12-15 23:46: 11 of 12 alerts were pool threads waiting for one Apple Notes lock with 8787 answering in
3-43 ms; 12 agents were frozen and his phone messaged for nothing a freeze could release):
 cpu this thread itself overslept, or load1 >= `cpu_load_per_core` x cores: `freeze(why)` (the parent's
 emergency freeze of dispatched agents, returns [(origin, chat line)]) and the alert
 stuck the service waits on something of its own while the CPU has room: the alert, nobody is frozen
 pool only the thread pool is behind, for less than `pool_alert_s`: recorded with its stacks, nothing sent
An episode that turns worse is acted on again. The alert, at most one per `cooldown_s`: one chat line to every channel
(core.heartbeat.broadcast), an iMessage to `link.notify.imessage_to` (link.notify.IMessage, its own thread), a
WARNING `starve:...` log line. A cpu breach inside the cooldown freezes again but says nothing. An episode ends after
`recover_s` all green; an alerted one then sends a "service back to normal" notice with its duration. Every episode (cap 50) and the
latest values live in state/starve.json.

Where it is stuck (load 13, yet the web loop thread sat in a synchronous chat.jsonl rewrite,
found only by hand with lldb): whenever a probe sees a breach (the loop callback in flight over `lag_s`, this thread
oversleeping, 8787 failing) the Python stacks of every other thread are taken (sys._current_frames) while it is
stuck; the alert names the event loop thread's innermost frame and its innermost frame in AI Legion's own code
(file:line function) and the full dump is kept in state/starve-stacks/stack-<time>.txt.

Test hook (real alert path on the live service without starving the Mac): TENTHLEGION_STARVE_INJECT, or the file
state/starve.inject read every loop, holding e.g. `lag=5`, `web=timeout`, `web=7`, `discord=30`, `discord=down`, `disk=12`
(several separated by spaces / commas), optional `nofreeze` (skip the freeze call) and `ttl=90` (seconds; the file
is deleted once older than its ttl, default 120). Injected values replace the measured ones; the episode is
marked test and its lines start with "[test]".

CLI:
 python3 tenthlegion/core/starve.py status latest values, a live 8787 probe, the last episodes
 python3 tenthlegion/core/starve.py --test-alert CLI alert path: sends ONLY the iMessage (no channels, no freeze,
 those exist only inside the service) and records a test episode
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import sys
import threading
import time
import traceback
import urllib.request
from collections import Counter, deque
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import CONFIG_FILE, STATE_DIR  # noqa: E402
from core import batchguard, disk, examtime, i18n, outlet, steady  # noqa: E402

log = logging.getLogger("tenthlegion")

DEFAULTS = {
    "enabled": True, "tick_s": 1.0,
    "lag_s": 2.0, "lag_count": 2, "lag_window_s": 30.0,
    "web_every_s": 15.0, "web_timeout_s": 10.0, "web_s": 5.0, "web_count": 2,
    "discord_every_s": 5.0, "discord_s": 10.0, "discord_ack_s": 90.0, "discord_count": 2,
    "discord_down_s": 60.0, "discord_load_per_core": 2.0, "min_uptime_s": 120.0,
    "sleep_jump_s": 5.0, "max_oversleep_s": 120.0, "wake_grace_s": 120.0,
    "cpu_load_per_core": 2.0, "pool_alert_s": 15.0, "cooldown_s": 600.0, "recover_s": 120.0, "save_every_s": 15.0, "inject_ttl_s": 120.0,
    "disk_gb": 0.0, "disk_every_s": 60.0, "disk_retry_s": 1800.0, "disk_daily_s": 86400.0, "disk_again_s": 21600.0,
    "self_every_s": 10.0, "self_window_s": 60.0, "self_cpu": 0.6, "self_cooldown_s": 600.0, "self_sample_s": 2.0,
    "self_sample_n": 10,
}
KINDS = ("pool", "stuck", "cpu")          # mildest first, see kind
NAMES = {k: i18n.t("server.starve.name." + k) for k in ("lag", "web", "discord")}


def label(key) -> str:
    """NAMES[key] in the interface language (core/i18n.py)."""
    return i18n.t("server.starve.name." + key)
KEEP = 50


def settings(cfg: dict) -> dict:
    """DEFAULTS < cfg['starve'] < env TENTHLEGION_STARVE_<KEY>."""
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ((cfg or {}).get("starve") or {}).items() if k in DEFAULTS})
    for k, v in DEFAULTS.items():
        e = os.environ.get("TENTHLEGION_STARVE_" + k.upper())
        if e is not None:
            s[k] = e.lower() in ("1", "true", "yes") if isinstance(v, bool) else type(v)(float(e))
    return s


def parse_inject(text: str) -> dict:
    """'lag=5 web=timeout nofreeze ttl=60' -> {'lag': 5.0, 'web': None, 'nofreeze': True, 'ttl': 60.0}."""
    out = {}
    for tok in (text or "").replace(",", " ").split():
        k, _, v = tok.partition("=")
        k = k.strip().lower()
        if k == "nofreeze":
            out["nofreeze"] = True
        elif k in ("lag", "web", "discord", "disk", "ttl"):
            v = v.strip().lower()
            if k == "web" and v in ("timeout", "fail", ""):
                out[k] = None
            elif k == "discord" and v in ("down", ""):
                out[k] = "down"
            else:
                try:
                    out[k] = float(v)
                except ValueError:
                    pass
    return out


def http_probe(port: int, timeout: float) -> tuple:
    """(latency seconds or None, error text) of one GET on the local web server, never through a proxy."""
    t0 = time.monotonic()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/auth/state", timeout=timeout) as r:
            r.read(256)
        return time.monotonic() - t0, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"[:160]


def load_now() -> tuple:
    try:
        return os.getloadavg()[0], os.cpu_count() or 1
    except OSError:
        return 0.0, os.cpu_count() or 1


def hm(t: float) -> str:
    try:
        from core import localtz
        from datetime import datetime
        d = datetime.fromtimestamp(t, localtz.zone())
        return f"{d:%H:%M} {localtz.abbr(d)}"
    except Exception:
        return time.strftime("%H:%M", time.localtime(t))


def dur(s: float) -> str:
    s = int(max(0, s))
    return i18n.t("server.time.min_sec", m=s // 60, s=s % 60) if s >= 60 else i18n.t("server.time.sec", s=s)


def frame_at(frame) -> str:
    code = frame.f_code
    name = code.co_filename
    for base in (str(Path(__file__).resolve().parents[2]) + "/", str(Path.home()) + "/"):
        if name.startswith(base):
            name = name[len(base):]
            break
    return f"{name}:{frame.f_lineno} {code.co_name}"


def own_frame(frame, own=None) -> str:
    """Innermost frame of FRAME's stack in AI Legion's own code (not vendor / stdlib), else its innermost frame."""
    own = own or str(Path(__file__).resolve().parents[1]) + "/"
    f = frame
    while f is not None:
        if f.f_code.co_filename.startswith(own) and "/vendor/" not in f.f_code.co_filename:
            return frame_at(f)
        f = f.f_back
    return frame_at(frame) if frame is not None else "-"


def proc_cpu() -> float:
    """User + system CPU seconds of this process alone (children excluded)."""
    t = os.times()
    return t.user + t.system


class _TimeValue(ctypes.Structure):
    _fields_ = [("seconds", ctypes.c_int), ("microseconds", ctypes.c_int)]


class _BasicInfo(ctypes.Structure):
    _fields_ = [("user_time", _TimeValue), ("system_time", _TimeValue), ("cpu_usage", ctypes.c_int),
                ("policy", ctypes.c_int), ("run_state", ctypes.c_int), ("flags", ctypes.c_int),
                ("suspend_count", ctypes.c_int), ("sleep_time", ctypes.c_int)]


class _IdentInfo(ctypes.Structure):
    _fields_ = [("thread_id", ctypes.c_uint64), ("thread_handle", ctypes.c_uint64), ("dispatch_qaddr", ctypes.c_uint64)]


_MACH = {}


def _libsystem():
    """libSystem with argtypes set once; raises off macOS."""
    if "lib" not in _MACH:
        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        u32p = ctypes.POINTER(ctypes.c_uint32)
        lib.task_threads.argtypes = [ctypes.c_uint32, ctypes.POINTER(u32p), u32p]
        lib.thread_info.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, u32p]
        lib.mach_port_deallocate.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        lib.vm_deallocate.argtypes = [ctypes.c_uint32, ctypes.c_size_t, ctypes.c_size_t]
        for fn in (lib.task_threads, lib.thread_info, lib.mach_port_deallocate, lib.vm_deallocate):
            fn.restype = ctypes.c_int
        _MACH["lib"], _MACH["task"] = lib, ctypes.c_uint32.in_dll(lib, "mach_task_self_").value
    return _MACH["lib"], _MACH["task"]


def mach_thread_cpu() -> dict:
    """{64-bit thread id (= threading.Thread.native_id): user + system CPU seconds} of every thread of this process."""
    lib, task = _libsystem()
    arr, count = ctypes.POINTER(ctypes.c_uint32)(), ctypes.c_uint32(0)
    if lib.task_threads(task, ctypes.byref(arr), ctypes.byref(count)) != 0:
        raise OSError("task_threads failed")
    out = {}
    try:
        for i in range(count.value):
            port = arr[i]
            try:
                basic, ident = _BasicInfo(), _IdentInfo()
                n1 = ctypes.c_uint32(ctypes.sizeof(basic) // 4)
                n2 = ctypes.c_uint32(ctypes.sizeof(ident) // 4)
                if lib.thread_info(port, 3, ctypes.byref(basic), ctypes.byref(n1)) == 0 and \
                        lib.thread_info(port, 4, ctypes.byref(ident), ctypes.byref(n2)) == 0:
                    u, y = basic.user_time, basic.system_time
                    out[int(ident.thread_id)] = u.seconds + y.seconds + (u.microseconds + y.microseconds) / 1e6
            finally:
                lib.mach_port_deallocate(task, port)
    finally:
        lib.vm_deallocate(task, ctypes.cast(arr, ctypes.c_void_p).value or 0, count.value * ctypes.sizeof(ctypes.c_uint32))
    return out


IDLE_FRAMES = {"wait", "select", "poll", "_worker", "get", "sleep", "acquire", "accept", "control", "_recv_into", "readinto"}


def stacks(loop_tid=None, skip=None, workers=()) -> dict:
    """{"where", "text"}: every thread's Python stack but SKIP's; WHERE = the loop thread's innermost frame and, when
 different, its innermost frame in AI Legion's own code (not vendor / stdlib)."""
    frames = sys._current_frames()
    names = {t.ident: t.name for t in threading.enumerate()}
    own = str(Path(__file__).resolve().parents[1]) + "/"
    where, parts = "", []
    for tid, frame in sorted(frames.items(), key=lambda kv: kv[0] != loop_tid):
        if tid == skip:
            continue
        mark = "  <- event loop" if tid == loop_tid else ""
        parts.append(f"--- thread {names.get(tid, '?')} ({tid}){mark}\n" + "".join(traceback.format_stack(frame, limit=30)))
        if tid == loop_tid:
            inner, mine, f = frame_at(frame), "", frame
            while f is not None and not mine:
                if f.f_code.co_filename.startswith(own) and "/vendor/" not in f.f_code.co_filename:
                    mine = frame_at(f)
                f = f.f_back
            where = inner if not mine or mine == inner else f"{inner} ← {mine}"
    busy = []
    for tid in workers:                     # a pool backlog: name what its busy workers run, not the idle loop
        f = frames.get(tid)
        if f is None or f.f_code.co_name == "_worker":
            continue                        # idle worker waiting on its queue
        inner, mine = frame_at(f), ""
        while f is not None and not mine:
            if f.f_code.co_filename.startswith(own) and "/vendor/" not in f.f_code.co_filename:
                mine = frame_at(f)
            f = f.f_back
        busy.append(mine or inner)
    if busy:
        where = "pool: " + "; ".join(sorted(set(busy))[:3])
    return {"where": where, "text": "\n".join(parts)}


def imessage_to(cfg: dict) -> str:
    return str((((cfg or {}).get("link") or {}).get("notify") or {}).get("imessage_to") or "")


def default_broadcast(channels, text):
    from core.heartbeat import broadcast
    text = outlet.gate(text, "starve")
    if text:
        broadcast(channels, text)


def default_imessage(to):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from link.notify import IMessage
    return IMessage(to)


def read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(path: Path, data: dict):
    try:
        steady.put(path, json.dumps(data, ensure_ascii=False, indent=1))
    except OSError:
        log.exception("starve: state write failed")


class Starve(threading.Thread):
    def __init__(self, cfg, channels, freeze=None, *, state_path=None, inject_path=None, broadcast=None, imessage=None,
                 clock=time.monotonic, wall=time.time, sleep=time.sleep, load=load_now, probe=http_probe, started=None, watch_disk=False,
                 cpu=proc_cpu, thread_cpu=mach_thread_cpu):
        super().__init__(name="starve", daemon=True)
        self.cfg, self.channels, self.freeze = cfg or {}, list(channels or []), freeze
        self.s = settings(self.cfg)
        self.state_path = Path(state_path) if state_path else STATE_DIR / "starve.json"
        self.inject_path = Path(inject_path) if inject_path else STATE_DIR / "starve.inject"
        self.broadcast = broadcast or default_broadcast
        self.imessage = imessage or default_imessage
        self.clock, self.wall, self.sleep, self.load, self.probe = clock, wall, sleep, load, probe
        self.cpu, self.thread_cpu = cpu, thread_cpu
        self.cpu_marks = deque()                   # (t, process CPU seconds) every self_every_s inside self_window_s
        self.cpu_next, self.cpu_hot_at, self.cpu_busy = 0.0, None, False
        self.port = int(((self.cfg.get("web") or {}).get("port")) or 8787)
        self.started = clock() if started is None else started
        self.lock = threading.RLock()
        self.lag_marks = deque()                   # (t, breaching, source) samples inside lag_window_s
        self.web_bad = self.dc_bad = 0
        self.dc_down_since = None
        self.values = {}                           # probe -> last sample, for starve.json / status
        self.active = {}                           # probe -> detail text of the current breach
        self.episode = None
        self.last_bad = self.last_alert = None
        self.grace_until = 0.0
        self.gen = 0                               # bumped on wake: late probe results from before are dropped
        self.loop_sent = None                      # (gen, t) of the call_soon_threadsafe probe in flight
        self.pool_sent = None                      # (gen, t) of the default-executor probe in flight
        self.web_inflight = False
        self.web_next = self.dc_next = self.save_next = 0.0
        self.inject = {}
        self.stack = None                          # {"where", "text"} taken while the latest breach was happening
        self.threads = []                          # alert threads, kept for tests
        self.disk = disk.Watch(self.s, self.say, self.state_path.parent) if watch_disk else None
        self.storm = batchguard.Keeper(STATE_DIR, self.port, relieve=relieve_memory, asked=start_short) if watch_disk and not state_path else None     # a test's own watchdog never acts on the live Mac
        old = read_state(self.state_path)
        self.episodes = list(old.get("episodes") or [])[-KEEP:]

    # ---------------------------------------------------------------- channel handles

    def web_loop(self):
        ch = next((c for c in self.channels if getattr(c, "name", "") == "web"), None)
        return getattr(getattr(ch, "app", None), "loop", None)

    def discord_client(self):
        ch = next((c for c in self.channels if getattr(c, "name", "") == "discord"), None)
        return getattr(ch, "client", None)

    # ---------------------------------------------------------------- loop

    def run(self):
        if not self.s["enabled"]:
            return
        log.info("starve: watchdog on (lag %ss, web %ss, discord %ss)", self.s["lag_s"], self.s["web_s"], self.s["discord_s"])
        while True:
            try:
                t0, w0 = self.clock(), self.wall()
                self.sleep(self.s["tick_s"])
                self.tick(t0, self.clock(), w0, self.wall())
            except Exception:
                log.exception("starve: tick failed")
                time.sleep(5)

    def tick(self, t0, t1, w0, w1):
        """One sample round: SLEPT -> reset; else sample lag / loop / web / discord as due, then judge."""
        over = (t1 - t0) - self.s["tick_s"]
        if (w1 - w0) - (t1 - t0) > self.s["sleep_jump_s"] or over > self.s["max_oversleep_s"]:
            self.woke(t1, over)
            return
        self.read_inject(t1)
        if t1 < self.grace_until:
            return
        if self.disk:
            self.disk.tick(t1, self.inject.get("disk"))
            self.values["disk"] = {"free_gb": self.disk.value}
        if self.storm:                             # the guard's own process kept alive
            try:
                self.storm.tick(t1)
            except Exception:
                log.exception("starve: batch guard failed")
        self.self_probe(t1)
        if over > self.s["lag_s"]:
            self.capture(self.web_loop())
        self.feed_lag(t1, self.inject.get("lag", max(0.0, over)), "thread")
        self.loop_probe(t1)
        self.pool_probe(t1)
        if t1 >= self.web_next and not self.web_inflight:
            self.web_next = t1 + self.s["web_every_s"]
            self.start_web(t1)
        if t1 >= self.dc_next:
            self.dc_next = t1 + self.s["discord_every_s"]
            self.sample_discord(t1)
        self.judge(t1)
        if t1 >= self.save_next:
            self.save_next = t1 + self.s["save_every_s"]
            self.save()

    def woke(self, now, over):
        log.info("starve: Mac sleep / wake seen (oversleep %.0fs), samples reset", over)
        self.gen += 1
        self.lag_marks.clear()
        self.web_bad = self.dc_bad = 0
        self.dc_down_since, self.loop_sent, self.web_inflight = None, None, False
        self.pool_sent = None
        self.cpu_marks.clear()
        self.grace_until = now + self.s["wake_grace_s"]
        self.web_next = self.dc_next = self.grace_until

    def read_inject(self, now):
        text = os.environ.get("TENTHLEGION_STARVE_INJECT", "")
        if not text and self.inject_path.exists():
            try:
                age = self.wall() - self.inject_path.stat().st_mtime
                text = self.inject_path.read_text(encoding="utf-8")
                if age > parse_inject(text).get("ttl", self.s["inject_ttl_s"]):
                    self.inject_path.unlink()
                    text = ""
            except OSError:
                text = ""
        self.inject = parse_inject(text)

    # ---------------------------------------------------------------- probes

    def feed_lag(self, now, lag, source):
        self.values["lag_" + source] = round(lag, 3)
        if now - self.started < self.s["min_uptime_s"] and not self.inject:
            return          # start-up (imports, logins, warm lanes) lags by itself: restart alerted on 2.5 s
        self.lag_marks.append((now, lag > self.s["lag_s"], source))
        while self.lag_marks and now - self.lag_marks[0][0] > self.s["lag_window_s"]:
            self.lag_marks.popleft()
        bad = sum(1 for _, b, _ in self.lag_marks if b)
        key = "lag"
        if bad >= self.s["lag_count"]:
            worst = max(self.values.get("lag_thread", 0), self.values.get("lag_loop", 0), self.values.get("lag_pool", 0), lag)
            self.active[key] = i18n.t("server.starve.lag", name=label(key), worst=f"{worst:.1f}", limit=f"{self.s['lag_s']:g}",
                                      window=f"{self.s['lag_window_s']:g}", bad=bad)
        elif not any(b for _, b, _ in self.lag_marks):
            self.active.pop(key, None)

    def loop_probe(self, now):
        """Event-loop lag: age of the call_soon_threadsafe callback in flight, or its measured round trip."""
        loop = self.web_loop()
        if loop is None or getattr(loop, "is_closed", lambda: False)():
            return
        if self.loop_sent is not None:
            age = now - self.loop_sent[1]
            if age > self.s["lag_s"]:
                self.capture(loop)
                self.feed_lag(now, self.inject.get("lag", age), "loop")
            return
        gen, sent = self.gen, now

        def back():
            if gen == self.gen and self.loop_sent is not None and self.loop_sent[1] == sent:
                self.values["lag_loop"] = round(self.clock() - sent, 3)
                self.loop_sent = None
        try:
            self.loop_sent = (gen, sent)
            loop.call_soon_threadsafe(back)
        except RuntimeError:
            self.loop_sent = None

    def pool_probe(self, now):
        """Thread-pool backlog: age of a no-op queued on the web loop's default executor, or its measured wait."""
        loop = self.web_loop()
        if loop is None or not hasattr(loop, "run_in_executor") or getattr(loop, "is_closed", lambda: False)():
            return
        if self.pool_sent is not None:
            age = now - self.pool_sent[1]
            if age > self.s["lag_s"]:
                self.capture(loop, pool=True)
                self.feed_lag(now, age, "pool")
            return
        gen, sent = self.gen, now

        def started():
            if gen == self.gen and self.pool_sent is not None and self.pool_sent[1] == sent:
                self.values["lag_pool"] = round(self.clock() - sent, 3)
                self.pool_sent = None

        def queue():
            try:
                loop.run_in_executor(None, started)
            except RuntimeError:
                self.pool_sent = None
        try:
            self.pool_sent = (gen, sent)
            loop.call_soon_threadsafe(queue)
        except RuntimeError:
            self.pool_sent = None

    def self_probe(self, now):
        """The service's own CPU share over self_window_s; over self_cpu (cooldown apart) names the hot threads."""
        if now < self.cpu_next:
            return
        self.cpu_next = now + self.s["self_every_s"]
        try:
            c = float(self.cpu())
        except Exception:
            return
        self.cpu_marks.append((now, c))
        while len(self.cpu_marks) > 1 and now - self.cpu_marks[1][0] >= self.s["self_window_s"]:
            self.cpu_marks.popleft()
        t0, c0 = self.cpu_marks[0]
        if now - t0 < self.s["self_window_s"]:
            return
        share = max(0.0, c - c0) / (now - t0)
        self.values["self_cpu"] = round(share, 2)
        if share < self.s["self_cpu"] or self.cpu_busy or now - self.started < self.s["min_uptime_s"]:
            return
        if self.cpu_hot_at is not None and now - self.cpu_hot_at < self.s["self_cooldown_s"]:
            return
        self.cpu_hot_at, self.cpu_busy = now, True
        t = threading.Thread(target=self.attribute, args=(share,), name="starve-cpu", daemon=True)
        self.threads.append(t)
        t.start()

    def attribute(self, share):
        """Sample per-thread CPU (Mach) and stacks for ~self_sample_s; log, record and dump the top 3 threads."""
        try:
            me, own = threading.get_ident(), str(Path(__file__).resolve().parents[1]) + "/"
            n = max(1, int(self.s["self_sample_n"]))
            seen = {}                               # ident -> Counter of where
            try:
                first, t0 = self.thread_cpu(), time.monotonic()
            except Exception as e:
                first, t0 = None, time.monotonic()
                log.info("starve: per-thread CPU unavailable (%s), stacks only", type(e).__name__)
            for _ in range(n):
                time.sleep(self.s["self_sample_s"] / n)
                for tid, frame in sys._current_frames().items():
                    if tid != me:
                        seen.setdefault(tid, Counter())[own_frame(frame, own)] += 1
            last = None
            if first is not None:
                try:
                    last = self.thread_cpu()
                except Exception:
                    log.info("starve: per-thread CPU failed on the second read, stacks only")
            span = max(1e-6, time.monotonic() - t0)
            py = {t.native_id: t for t in threading.enumerate() if getattr(t, "native_id", None) is not None}
            hot = []
            if first is not None and last is not None:
                for nid, sec in last.items():
                    t = py.get(nid)
                    where = seen.get(t.ident) if t is not None else None
                    hot.append({"thread": t.name if t is not None else f"native-{nid}",
                                "cpu": round(max(0.0, sec - first.get(nid, 0.0)) / span, 2),
                                "where": where.most_common(1)[0][0] if where else "-"})
                hot.sort(key=lambda h: -h["cpu"])
            else:
                names = {t.ident: t.name for t in threading.enumerate()}
                for tid, cnt in seen.items():
                    busy = sum(v for w, v in cnt.items() if w.rsplit(" ", 1)[-1] not in IDLE_FRAMES)
                    if busy:
                        hot.append({"thread": names.get(tid, str(tid)), "cpu": None, "where": cnt.most_common(1)[0][0],
                                    "busy": busy})
                hot.sort(key=lambda h: -h.pop("busy"))
            hot = hot[:3]
            body = "".join(f"{h['thread']} cpu {h['cpu']} at {h['where']}\n" for h in hot)
            text = f"service CPU {share:.2f} cores over {self.s['self_window_s']:g}s\n{body}\n" + stacks(skip=me)["text"]
            path = self.dump({"text": text}, "cpu")
            self.values.update(self_hot=hot, self_hot_at=self.wall(), self_hot_file=path)
            log.warning("starve: service CPU %.2f cores over %gs, hot: %s", share, self.s["self_window_s"],
                        "; ".join(f"{h['thread']} {h['cpu'] if h['cpu'] is not None else '?'} {h['where']}" for h in hot) or "-")
            self.save()
        except Exception:
            log.exception("starve: CPU attribution failed")
        finally:
            self.cpu_busy = False

    def capture(self, loop=None, pool=False):
        """Python stacks of every thread but this one, taken now (while it is stuck); WHERE = the event loop thread's
 innermost frame, plus its innermost frame in AI Legion's own code when that differs."""
        try:
            workers = [t.ident for t in getattr(getattr(loop, "_default_executor", None), "_threads", ())] if pool else []
            self.stack = dict(stacks(getattr(loop, "_thread_id", None), skip=threading.get_ident(), workers=workers),
                              at=self.clock())
        except Exception:
            log.exception("starve: stack capture failed")

    def start_web(self, now):
        if "web" in self.inject:
            self.feed_web(now, self.inject["web"], "injected")
            return
        self.web_inflight, gen = True, self.gen

        def run():
            lat, err = self.probe(self.port, self.s["web_timeout_s"])
            if lat is None or lat > self.s["web_s"]:
                self.capture(self.web_loop())
            with self.lock:
                if gen == self.gen:
                    self.web_inflight = False
                    self.feed_web(self.clock(), lat, err)
        threading.Thread(target=run, name="starve-web", daemon=True).start()

    def feed_web(self, now, latency, err=""):
        self.values["web"] = None if latency is None else round(latency, 3)
        self.values["web_err"] = err if latency is None else ""
        bad = (latency is None or latency > self.s["web_s"]) and (now - self.started >= self.s["min_uptime_s"] or bool(self.inject))
        self.web_bad = self.web_bad + 1 if bad else 0
        if self.web_bad >= self.s["web_count"]:
            what = i18n.t("server.starve.web_fail") if latency is None else f"{latency:.1f}s"
            self.active["web"] = i18n.t("server.starve.web", name=label("web"), what=what, limit=f"{self.s['web_s']:g}",
                                        bad=self.web_bad)
        elif not bad:
            self.active.pop("web", None)

    def sample_discord(self, now):
        inj = self.inject.get("discord")
        if inj == "down":
            return self.feed_discord(now, False, float("nan"), None)
        if inj is not None:
            return self.feed_discord(now, True, inj, None)
        client = self.discord_client()
        if client is None:
            return
        try:
            ready = client.is_ready() and not client.is_closed()
            lat = float(client.latency)
            ka = getattr(getattr(client, "ws", None), "_keep_alive", None)
            ack = time.perf_counter() - ka._last_ack if ka is not None and hasattr(ka, "_last_ack") else None
        except Exception:
            ready, lat, ack = False, float("nan"), None
        self.feed_discord(now, ready, lat, ack)

    def feed_discord(self, now, ready, latency, ack_age):
        finite = latency is not None and math.isfinite(latency)
        self.values["discord"] = round(latency, 3) if finite else None
        self.values["discord_ack_age"] = None if ack_age is None else round(ack_age, 1)
        self.values["discord_ready"] = bool(ready)
        if not ready:
            self.dc_bad = 0
            self.dc_down_since = self.dc_down_since if self.dc_down_since is not None else now
            down = now - self.dc_down_since
            if down >= self.s["discord_down_s"] and now - self.started >= self.s["min_uptime_s"]:
                self.active["discord"] = i18n.t("server.starve.discord_down", name=label("discord"), dur=dur(down),
                                                limit=f"{self.s['discord_down_s']:g}")
            return
        self.dc_down_since = None
        slow = (finite and latency > self.s["discord_s"]) or (ack_age is not None and ack_age > self.s["discord_ack_s"])
        self.dc_bad = self.dc_bad + 1 if slow else 0
        if self.dc_bad >= self.s["discord_count"]:
            what = (i18n.t("server.starve.discord_latency", secs=f"{latency:.1f}") if finite and latency > self.s["discord_s"]
                    else i18n.t("server.starve.discord_ack", secs=f"{ack_age:.0f}"))
            self.active["discord"] = i18n.t("server.starve.discord", name=label("discord"), what=what,
                                            limit=f"{self.s['discord_s']:g}", bad=self.dc_bad)
        elif not slow:
            self.active.pop("discord", None)

    # ---------------------------------------------------------------- episodes

    def starving(self):
        """Breaching probes that count: Discord alone counts only under a heavy load (else it is the network)."""
        act = dict(self.active)
        if list(act) == ["discord"]:
            l1, cores = self.load()
            if l1 < self.s["discord_load_per_core"] * cores:
                return {}
        return act

    def kind(self, act, now) -> str:
        """What the breach ACT is short of: "cpu" (a freeze gives it back), "stuck" (the service's own wait) or "pool"."""
        late = {src for _, b, src in self.lag_marks if b} if "lag" in act else set()
        waited = now - self.pool_sent[1] if self.pool_sent else 0.0
        if set(act) == {"lag"} and late == {"pool"}:     # this thread and the loop run on time, so the CPU is not short
            return "stuck" if waited >= self.s["pool_alert_s"] else "pool"
        l1, cores = self.load()
        return "cpu" if "thread" in late or l1 >= self.s["cpu_load_per_core"] * cores else "stuck"

    def judge(self, now):
        with self.lock:
            act = self.starving()
            if act:
                self.last_bad = now
                if self.episode is None:
                    self.open(now, act)
                else:
                    self.episode["probes"] = sorted(set(self.episode["probes"]) | set(act))
                    kind = self.kind(act, now)
                    if KINDS.index(kind) > KINDS.index(self.episode["kind"]):
                        self.episode.update(kind=kind, why=self.why(act))
                        self.react(now)
                return
            if self.episode is not None and now - (self.last_bad or now) >= self.s["recover_s"]:
                self.close(now)

    @staticmethod
    def why(act) -> str:
        return i18n.t("server.starve.why_sep").join(act[k] for k in sorted(act))

    def open(self, now, act):
        l1, cores = self.load()
        test, why = bool(self.inject), self.why(act)
        self.episode = {"start": self.wall(), "start_mono": now, "probes": sorted(act), "why": why, "load1": round(l1, 1),
                        "cores": cores, "kind": self.kind(act, now), "alerted": False, "test": test, "frozen": [], "values": dict(self.values)}
        st = self.stack if self.stack and now - self.stack["at"] <= self.s["lag_window_s"] + self.s["web_every_s"] else None
        if st:
            self.episode.update(where=st["where"], stack_file=self.dump(st))
        self.react(now)

    def react(self, now):
        """Do what the open episode's kind calls for: cpu = freeze and alert, stuck = alert, pool = only the record."""
        ep, nofreeze = self.episode, bool(self.inject.get("nofreeze"))
        alert = ep["kind"] != "pool" and not ep["alerted"] and (self.last_alert is None
                                                              or now - self.last_alert >= self.s["cooldown_s"])
        log.warning("starve: %s; load %.0f/%d cores; %s, %s; stuck at %s", ep["why"], ep["load1"], ep["cores"], ep["kind"],
                    "alert" if alert else "no alert", ep.get("where") or "-")
        if alert:
            ep["alerted"], self.last_alert = True, now
        if alert or ep["kind"] == "cpu":
            t = threading.Thread(target=self.alert, args=(ep, alert, nofreeze), name="starve-alert", daemon=True)
            self.threads.append(t)
            t.start()
        self.record(ep)

    def dump(self, st, prefix="stack") -> str:
        """Write the full stack dump beside starve.json; returns its path relative to the state folder."""
        folder = self.state_path.parent / "starve-stacks"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(self.wall()))}.txt"
            path.write_text(st["text"], encoding="utf-8")
            return str(path.relative_to(self.state_path.parent))
        except Exception:
            log.exception("starve: stack dump failed")
            return ""

    def alert(self, ep, loud, nofreeze):
        """Freeze (kind cpu), then one chat line + one iMessage when LOUD. Runs in its own thread."""
        tag = i18n.t("server.starve.test_tag") if ep["test"] else ""
        frozen, cpu = [], ep["kind"] == "cpu"
        if self.freeze is not None and cpu and not nofreeze:
            try:
                frozen = list(self.freeze(ep["why"]) or [])
            except Exception:
                log.exception("starve: freeze failed")
        with self.lock:
            ep["frozen"] = [str(o) for o, _ in frozen]
            self.save()
        if not loud:
            return
        what = i18n.t("server.starve.frozen", n=len(frozen), list=i18n.t("server.backlog.list_sep").join(
            str(o) for o, _ in frozen[:8])) if frozen else \
            i18n.t("server.starve." + ("test_nofreeze" if nofreeze else "none_frozen" if cpu else "not_cpu"))
        stuck = i18n.t("server.starve.stuck_at", where=ep['where'], file=ep.get('stack_file')) if ep.get("where") else ""
        text = i18n.t("server.starve.alert" if cpu else "server.starve.alert_stuck", tag=tag, at=hm(ep['start']), why=ep['why'], load=f"{ep['load1']:.0f}",
                      cores=ep['cores'], stuck=stuck, what=what)
        to = imessage_to(self.cfg)
        if to:
            t = threading.Thread(target=self.send_imessage, args=(to, text), name="starve-imessage", daemon=True)
            self.threads.append(t)
            t.start()
        try:
            self.broadcast(self.channels, outlet.process(text))
        except Exception:
            log.exception("starve: broadcast failed")

    def send_imessage(self, to, text):
        try:
            if examtime.active():           # told with the rest once his test or interview is over
                examtime.hold([{"text": text}])
                return
            ok, detail = self.imessage(to).send(text)
            (log.info if ok else log.warning)("starve: iMessage %s %s", "sent" if ok else "NOT sent", detail[:200])
        except Exception:
            log.exception("starve: iMessage failed")

    def close(self, now):
        ep, self.episode = self.episode, None
        took = now - ep["start_mono"]
        ep["end"], ep["duration_s"] = self.wall(), round(took, 1)
        log.warning("starve: recovered after %s (%s)", dur(took), ep["why"])
        self.record(ep)
        if ep["alerted"]:
            tag = i18n.t("server.starve.test_tag") if ep["test"] else ""
            text = i18n.t("server.starve.recovered", tag=tag, took=dur(took), start=hm(ep['start']), end=hm(ep['end']),
                          green=dur(self.s['recover_s']))
            t = threading.Thread(target=self.safe_broadcast, args=(outlet.process(text),), name="starve-recover", daemon=True)
            self.threads.append(t)
            t.start()

    def say(self, text, loud):
        """A line of the disk watch: LOUD (still short after the sweep, his files are what is left) to the chat and as an
 iMessage; a disk already swept clear is the watch's own work."""
        to = imessage_to(self.cfg) if loud else ""
        if to:
            self.send_imessage(to, text)
        self.safe_broadcast(outlet.ask(text) if loud else outlet.process(text))

    def safe_broadcast(self, text):
        try:
            self.broadcast(self.channels, text)
        except Exception:
            log.exception("starve: broadcast failed")

    def record(self, ep):
        if not any(e is ep for e in self.episodes):
            self.episodes.append(ep)
        self.episodes = self.episodes[-KEEP:]
        self.save()

    def save(self):
        l1, cores = self.load()
        with self.lock:
            eps = [{k: v for k, v in e.items() if k != "start_mono"} for e in self.episodes]
            data = {"at": self.wall(), "values": dict(self.values), "load1": round(l1, 1), "cores": cores,
                    "active": dict(self.active), "in_episode": bool(self.episode) and self.episode["kind"] == "cpu",   # governor, runlock: hold agents
                    "kind": self.episode["kind"] if self.episode else "", "episodes": eps}
        write_state(self.state_path, data)


def freeze_agents(why) -> list:
    """The service's freeze callable: the governor's emergency freeze of every dispatched agent that may be frozen."""
    import dispatch     # tenthlegion/dispatch is on the service's sys.path (core/ops.py imports it the same way)
    lines = dispatch.governor.emergency(dispatch, why)
    head, opening = i18n.t("server.gov.emergency_marker"), i18n.t("server.gov.emergency_open")
    return [(line.split(head, 1)[-1].split(opening, 1)[0], line) for _, line in lines]   # (agent label, its line)


def start_short() -> bool:
    try:
        import heavylock
        return bool(heavylock.wanting())
    except Exception:
        log.exception("starve: the heavy queue cannot be read")
        return False


def relieve_memory():
    """The Mac is asked for more memory than it has (batchguard `crunch`), or a transcription he waits for lacks it to start
 (heavylock.make_room): processes of ours are ended, sessions kept."""
    import dispatch
    import heavylock
    try:
        for _, line in dispatch.governor.relieve(dispatch) + heavylock.make_room(dispatch):
            log.warning("starve: %s", line)
    except Exception:
        log.exception("starve: no memory given back")


# -------------------------------------------------------------------- CLI

def status(path: Path, cfg: dict):
    st = read_state(path)
    port = int(((cfg.get("web") or {}).get("port")) or 8787)
    lat, err = http_probe(port, 10)
    l1, cores = load_now()
    print(f"now: load {l1:.1f}/{cores} cores; live GET 127.0.0.1:{port}/api/auth/state "
          + (f"{lat:.3f}s" if lat is not None else f"FAILED {err}"))
    if not st:
        print(f"no record yet at {path}")
        return
    print(f"record of {hm(st.get('at', 0))} ({time.time() - st.get('at', 0):.0f}s ago), in episode: {st.get('kind') or '-'}")
    vals = st.get("values", {})
    print("values: " + json.dumps({k: v for k, v in vals.items() if not k.startswith("self_hot")}, ensure_ascii=False))
    if vals.get("self_cpu") is not None:
        print(f"own CPU: {vals['self_cpu']} cores over the last window")
    if vals.get("self_hot"):
        print(f"hot threads at {hm(vals.get('self_hot_at') or 0)} ({vals.get('self_hot_file') or '-'}):")
        for h in vals["self_hot"]:
            print(f"  {h.get('thread')} cpu {h.get('cpu')} at {h.get('where')}")
    if st.get("active"):
        print("breaching: " + "; ".join(st["active"].values()))
    for e in (st.get("episodes") or [])[-8:]:
        span = f"{hm(e['start'])} - " + (hm(e["end"]) + f" ({dur(e.get('duration_s', 0))})" if e.get("end") else "ongoing")
        flags = ("test " if e.get("test") else "") + ("alerted" if e.get("alerted") else "silent")
        print(f"  {span} [{flags}] load {e.get('load1')}/{e.get('cores')} frozen {len(e.get('frozen') or [])}: {e.get('why')}")


def test_alert(path: Path, cfg: dict) -> int:
    """The CLI alert path: iMessage + record only; channels and the freeze exist only inside the service."""
    to = imessage_to(cfg)
    l1, cores = load_now()
    text = i18n.t("server.starve.test_alert", at=hm(time.time()), load=f"{l1:.0f}", cores=cores)
    ok, detail = default_imessage(to).send(text) if to else (False, "no link.notify.imessage_to")
    st = read_state(path)
    eps = list(st.get("episodes") or [])
    eps.append({"start": time.time(), "end": time.time(), "duration_s": 0, "probes": [], "why": "CLI --test-alert",
                "load1": round(l1, 1), "cores": cores, "alerted": True, "test": True, "frozen": [], "imessage_ok": ok})
    st["episodes"] = eps[-KEEP:]
    write_state(path, st)
    print(f"iMessage {'sent' if ok else 'NOT sent'}: {detail[:300]}")
    print(f"recorded in {path} (chat broadcast and freeze are not part of the CLI path)")
    return 0 if ok else 1


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="AI Legion starvation watchdog")
    ap.add_argument("cmd", nargs="?", default="status", choices=["status"])
    ap.add_argument("--test-alert", action="store_true", help="send the iMessage alert once and record a test episode")
    a = ap.parse_args(argv)
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    path = STATE_DIR / "starve.json"
    if a.test_alert:
        return test_alert(path, cfg)
    status(path, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
