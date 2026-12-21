# SPDX-License-Identifier: MIT
"""Control Center watch: frees the menu-bar Control Center panel when it is stuck closing, within seconds.

Incident 04-15:(also 12/19 19:4x): under a heavy load the panel took 0.8 s to present; the
second click on the icon came 13 ms after it was ordered front, ControlCenter logged "dismissing" and never "didDismiss".
For 101 s the panel stayed invisible while its full-screen gesture window took every click as a "tap outside", so the
volume could not be reached and clicks elsewhere were lost. It only came back by itself, or by restarting ControlCenter.

The unified log tells this apart from a panel he simply has open: one thread follows `log stream` (ControlCenter's own
`menu` category, a few lines per open), keeps each popup's state and, when a dismiss has waited STUCK_S with a later
tap swallowed (or LONG_S without one), ends this user's ControlCenter with SIGTERM (launchd starts it again in about a
second; no window opens, no other user's process is touched). At most MAX_PER_HOUR heals; each one is a tenthlegion.log
line and a row in state/ccwatch/heals.jsonl, never a chat message. `python3 tenthlegion/core/ccwatch.py status`.
"""
from __future__ import annotations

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
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import STATE_DIR  # noqa: E402

log = logging.getLogger("tenthlegion")

HOME = STATE_DIR / "ccwatch"
BIN = "/System/Library/CoreServices/ControlCenter.app/Contents/MacOS/ControlCenter"
PREDICATE = 'process == "ControlCenter" AND subsystem == "com.apple.controlcenter" AND category == "menu"'
STUCK_S = 5.0          # a dismiss this old with a later tap swallowed is stuck (normal: didDismiss after 0.3-0.4 s)
LONG_S = 20.0          #... or this old with no tap at all
COOLDOWN_S = 60.0
MAX_PER_HOUR = 4
LINE = re.compile(r"^([0-9A-F]{8}): (opening new popup|present|dismissing|Dismiss \S+ for tap outside|didDismiss)\b(?:.*shouldDismiss: (true|false))?")


class Popups:
    """Per (pid, popup id): when its dismiss started and how many taps were swallowed after it. Pure, clock passed in."""

    def __init__(self):
        self.open = {}

    def feed(self, pid, message, now):
        m = LINE.match(message or "")
        if not m:
            return None
        key, what = (pid, m.group(1)), m.group(2)
        if what in ("opening new popup", "present"):
            self.open.setdefault(key, {"since": None, "taps": 0, "opened": now})
        elif what == "didDismiss":
            self.open.pop(key, None)
        else:
            st = self.open.setdefault(key, {"since": None, "taps": 0, "opened": now})
            if st["since"] is None:
                if what == "dismissing" or m.group(3) == "true":
                    st["since"] = now
            elif what.startswith("Dismiss"):
                st["taps"] += 1
        return what

    def stuck(self, now):
        """[(pid, popup id, seconds, taps)] whose dismiss never finished."""
        out = []
        for (pid, pop), st in self.open.items():
            age = now - st["since"] if st["since"] is not None else 0.0
            if st["since"] is not None and ((age >= STUCK_S and st["taps"] >= 1) or age >= LONG_S):
                out.append((pid, pop, round(age, 1), st["taps"]))
        return out

    def forget(self, pid):
        for key in [k for k in self.open if k[0] == pid]:
            self.open.pop(key, None)


def own_controlcenter(pid):
    """True only for this user's ControlCenter process (never another session's, never anything else)."""
    try:
        out = subprocess.run(["/bin/ps", "-p", str(int(pid)), "-o", "uid=,comm="], capture_output=True, text=True, timeout=5).stdout.split(None, 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return len(out) == 2 and out[0] == str(os.getuid()) and out[1].strip() == BIN


class Healer:
    """Ends a stuck ControlCenter within the rate limits; kill / check / clock injectable for tests."""

    def __init__(self, home=None, kill=None, check=None, clock=time.time):
        self.home = Path(home or HOME)
        self.kill = kill or (lambda pid: os.kill(pid, signal.SIGTERM))
        self.check = check or own_controlcenter
        self.clock = clock
        self.done = []

    def heal(self, pid, pop, age, taps):
        now = self.clock()
        self.done = [t for t in self.done if now - t < 3600]
        why = None
        if self.done and now - self.done[-1] < COOLDOWN_S:
            why = "cooldown"
        elif len(self.done) >= MAX_PER_HOUR:
            why = "hourly limit"
        elif not self.check(pid):
            why = "not this user's ControlCenter"
        row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "pid": pid, "popup": pop, "stuck_s": age, "taps": taps,
               "action": "skip: " + why if why else "SIGTERM"}
        if not why:
            try:
                self.kill(pid)
                self.done.append(now)
            except OSError as e:
                row["action"] = f"failed: {e}"
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / "heals.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        log.warning("ccwatch: Control Center panel %s of pid %s stuck closing %.1f s (%d taps swallowed): %s", pop, pid, age, taps, row["action"])
        return row


class CCWatch(threading.Thread):
    """Follows ControlCenter's menu log and heals a stuck panel; restarts the stream with a back-off if it ends."""

    def __init__(self, cfg=None, home=None, command=None, healer=None):
        super().__init__(name="ccwatch", daemon=True)
        self.cfg = (cfg or {}).get("ccwatch") or {}
        self.home = Path(home or HOME)
        self.command = command or ["/usr/bin/nice", "-n", "10", "/usr/bin/log", "stream", "--style", "ndjson", "--level", "info", "--predicate", PREDICATE]
        self.healer = healer or Healer(self.home)
        self.popups = Popups()
        self.stats = {"lines": 0, "events": 0, "heals": 0, "stream": "starting"}
        self.stop = threading.Event()

    def save(self):
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.home / "status.json.tmp"
        tmp.write_text(json.dumps(dict(self.stats, at=time.strftime("%Y-%m-%dT%H:%M:%S")), ensure_ascii=False))
        tmp.replace(self.home / "status.json")

    def line(self, raw, now):
        """One ndjson line of the stream; returns the event name it recognised, or None."""
        try:
            d = json.loads(raw)
        except ValueError:
            return None
        self.stats["lines"] += 1
        what = self.popups.feed(d.get("processID"), d.get("eventMessage"), now)
        if what:
            self.stats["events"] += 1
        return what

    def tick(self, now):
        for pid, pop, age, taps in self.popups.stuck(now):
            row = self.healer.heal(pid, pop, age, taps)
            if row["action"] == "SIGTERM":
                self.stats["heals"] += 1
            self.popups.forget(pid)

    def follow(self):
        proc = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.stats["stream"] = "on"
        self.save()
        last_save = time.monotonic()
        try:
            while not self.stop.is_set():
                ready, _, _ = select.select([proc.stdout], [], [], 1.0)
                if ready:
                    raw = proc.stdout.readline()
                    if not raw:
                        break
                    self.line(raw, time.time())
                self.tick(time.time())
                if time.monotonic() - last_save > 60:
                    self.save()
                    last_save = time.monotonic()
        finally:
            if proc.poll() is None:
                proc.terminate()
            err = (proc.stderr.read() or "").strip()[:200] if proc.stderr else ""
            self.stats["stream"] = f"ended: {err}" if err else "ended"
            self.save()

    def run(self):
        if self.cfg.get("enabled", False) is not True or not Path("/usr/bin/log").exists():
            return
        wait = 10
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.follow()
            except Exception:
                log.exception("ccwatch stream failed")
            if time.monotonic() - started > 600:
                wait = 10
            self.stop.wait(wait)
            wait = min(wait * 2, 900)


def status(home=None):
    home = Path(home or HOME)
    st = json.loads((home / "status.json").read_text()) if (home / "status.json").exists() else {}
    heals = (home / "heals.jsonl").read_text().splitlines()[-5:] if (home / "heals.jsonl").exists() else []
    return {"status": st, "recent_heals": [json.loads(x) for x in heals]}


if __name__ == "__main__":
    if sys.argv[1:2] == ["status"]:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    else:
        print(__doc__)
