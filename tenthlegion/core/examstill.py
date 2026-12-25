#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""What already runs when his test or interview begins. What has yet to start asks
examtime.silence by itself (batchguard.may_start, the merge queue's hold, nightly.yields, deploy.take, ops stand_by); this
part is ticked by examtime.run_watch every WATCH_S and deals with what is under way:
 1. heavy work of the service (batchguard.WORKS): END ones are ended, their keeper runs them again afterwards; PAUSE ones
 stand still (SIGSTOP on the whole tree) and go on afterwards. A merge round stands still only while it tests, never
 while it writes the main checkout or restarts the service (batches leaves that one out);
 2. launchd helpers of this Mac that end an app, close windows or load the disk by the clock (HELPERS): unloaded for the time
 and loaded again. Only what this module took down is put back, also after a restart: state/exam-still.json is written first.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import batchguard, examtime, home  # noqa: E402
from core.config import log  # noqa: E402

END = {"veil", "tokens", "learn"}           # short and begun anew at no loss; learn may hold the lock his next message needs
PAUSE = {"autopush", "public-sync", "releases", "nightfix", "app-build", "merge"}
HELPERS = ()
TESTING = re.compile(r"/tests/")
AGENTS = Path.home() / "Library/LaunchAgents"


def _file() -> Path:
    return home.state("exam-still.json")


def _write(d):
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


class Mac:
    """The real processes and launchd; the tests hand in their own."""

    def table(self):
        return batchguard.table()

    def kill(self, pid, sig):
        try:
            os.kill(pid, sig)
        except OSError:
            pass

    def plists(self) -> dict:
        return {n: str(p) for n in HELPERS for p in sorted(AGENTS.glob(f"*.{n}.plist"))[:1]}

    def loaded(self, plist) -> bool:
        return self._ctl("print", f"gui/{os.getuid()}/{Path(plist).stem}")

    def unload(self, plist) -> bool:
        return self._ctl("bootout", f"gui/{os.getuid()}/{Path(plist).stem}") or not self.loaded(plist)

    def load(self, plist) -> bool:
        return self.loaded(plist) or not Path(plist).exists() or self._ctl("bootstrap", f"gui/{os.getuid()}", plist) or self.loaded(plist)

    @staticmethod
    def _ctl(*args) -> bool:
        try:
            return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def _quiet(d, mac, service):
    procs = mac.table()
    stopped = getattr(procs, "stopped", set())
    for root, (name, pids) in batchguard.batches(procs, service).items():
        if name in END:
            log.info("exam still: %s ended, it runs again afterwards", name)
            for p in pids:
                mac.kill(p, signal.SIGTERM)
                mac.kill(p, signal.SIGCONT)
        elif name in PAUSE and (name != "merge" or any(TESTING.search(procs[p][1]) for p in pids if p != root)):
            new = {str(p): procs[p][1][:200] for p in pids if p not in stopped}
            if new:
                if not any(str(p) in d["held"] for p in pids):
                    log.info("exam still: %s paused (%d processes)", name, len(pids))
                d["held"].update(new)
                _write(d)                           # on disk before the stop: a restart in between still sets them free
                for p in sorted(new, key=lambda p: int(p) != root):
                    mac.kill(int(p), signal.SIGSTOP)
    if not d.get("asked"):
        d.update(asked=True, helpers={**d["helpers"], **{n: p for n, p in mac.plists().items() if mac.loaded(p)}})
        _write(d)
        off = [n for n, p in d["helpers"].items() if mac.unload(p)]
        log.info("exam still: helpers unloaded: %s", ", ".join(off) or "none")


def _free(d, mac):
    procs = mac.table()
    for p, cmd in d["held"].items():
        if procs.get(int(p), (0, ""))[1][:200] == cmd:
            mac.kill(int(p), signal.SIGCONT)
    left = {n: p for n, p in d["helpers"].items() if not mac.load(p)}
    log.info("exam still: over, %d processes go on, helpers loaded again%s", len(d["held"]), f", still missing: {', '.join(left)}" if left else "")
    if left:
        _write({"held": {}, "helpers": left})
    else:
        _file().unlink(missing_ok=True)


def tick(now=None, mac=None, service=None):
    """One look; without a silence and without anything held it is one failed open."""
    on = examtime.silence(now)
    d = batchguard.read(_file())
    if not on and not d:
        return
    d.setdefault("held", {})
    d.setdefault("helpers", {})
    mac = mac or Mac()
    if on:
        _quiet(d, mac, service or os.getpid())
    else:
        _free(d, mac)
