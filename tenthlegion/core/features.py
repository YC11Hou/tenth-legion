#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Feature switches: heavy parts of Tenth Legion the user turns on and off with one tap (the wake phrase,
). Off ends everything that serves only that part; nothing is deleted.

One row in FEATURES gives a feature its switch in Settings (all four forms), GET /api/features, POST /api/features/<key>
and its words in chat. A row names
 ctl the command that takes start / stop: it does the work, checks itself, and exits 0 only once it is true
 status -> {"phase": off | starting | on | stopping | failed, "why",...}, read from what really runs
 memory measured MB while on, None = never measured (the page then says so)
The state belongs to the feature's own ctl (one copy); this module keeps none, except the command it is running now.

 python3 -m core.features list | room KEY (room: one line when opening KEY would squeeze this Mac, else nothing)
"""
import json
import logging
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

TENTHLEGION = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(TENTHLEGION))
from core import i18n  # noqa: E402

log = logging.getLogger("tenthlegion.features")
CTL_TIMEOUT_S = 240


@dataclass(frozen=True)
class Feature:
    key: str
    tab: str                                # section of the settings dialog it sits in (static/js/desk.js)
    ctl: tuple
    status: Callable[[], dict]
    memory: Optional[int] = None

    def text(self, part):
        return i18n.t(f"server.features.{self.key}.{part}")


def _hey_jarvis():
    from voicechat import switch
    return switch.status()


FEATURES = {f.key: f for f in (
    Feature("hey_jarvis", "voice", ("bash", str(TENTHLEGION / "voicechat" / "voicectl")), _hey_jarvis,
            memory=660),   # voice session 471 + fast voice 151 (footprint), listener about 40 (RSS)
)}


def room(f, measure=None):
    """Why opening F now would squeeze this Mac, '' when there is room."""
    from dispatch import governor
    try:
        why = governor.mem_tight((measure or governor.snapshot)(), (f.memory or 0) << 20)
    except Exception:
        log.exception("feature %s: memory not read", f.key)
        return ""
    if not why:
        return ""
    return i18n.t("server.features.tight", why=why, need=memory_text(f))


def memory_text(f):
    return i18n.t("server.features.memory", mb=f.memory) if f.memory else i18n.t("server.features.memory_unknown")


class Switches:
    """The service's side: which command runs now, and the last one's failure when the feature itself kept no reason."""

    def __init__(self, features=None, run=subprocess.run, measure=None):
        self.features = FEATURES if features is None else features
        self.run, self.measure = run, measure
        self.lock, self.doing, self.error = threading.Lock(), {}, {}

    def one(self, f):
        try:
            st = dict(f.status())
        except Exception as e:
            log.exception("feature %s: status not read", f.key)
            st = {"phase": "failed", "why": str(e)}
        doing = self.doing.get(f.key)
        if doing == "start" and st["phase"] != "on":
            st = {**st, "phase": "starting", "why": ""}
        elif doing == "stop" and st["phase"] != "off":
            st = {**st, "phase": "stopping", "why": ""}
        elif not doing and st["phase"] == "off" and self.error.get(f.key):
            st = {**st, "phase": "failed", "why": self.error[f.key]}
        return {"key": f.key, "tab": f.tab, "name": f.text("name"), "note": f.text("note"), "memory": memory_text(f),
                "phase": st["phase"], "why": st.get("why") or "", "on": st["phase"] in ("on", "starting")}

    def all(self):
        return [self.one(f) for f in self.features.values()]

    def set(self, key, on):
        """Start or stop KEY in the background; returns its state at once plus "warn" when this Mac is short of memory."""
        f = self.features[key]
        warn = room(f, self.measure) if on else ""
        with self.lock:
            now, doing = self.one(f), self.doing.get(key)
            if doing == ("start" if on else "stop") or (not doing and now["phase"] == ("on" if on else "off")):
                return {**now, "warn": ""}
            self.doing[key] = "start" if on else "stop"
            self.error.pop(key, None)
        threading.Thread(target=self._go, args=(f, self.doing[key]), name=f"feature-{key}", daemon=True).start()
        return {**self.one(f), "warn": warn}

    def _go(self, f, verb):
        log.info("feature %s: %s", f.key, verb)
        try:      # own session: a service restart half way does not take the command down with it
            r = self.run([*f.ctl, verb], capture_output=True, text=True, timeout=CTL_TIMEOUT_S, start_new_session=True)
            code, tail = r.returncode, ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or [""]
        except (OSError, subprocess.SubprocessError) as e:
            code, tail = 1, [str(e)]
        with self.lock:
            if self.doing.get(f.key) != verb:   # he changed his mind meanwhile: the later command speaks
                return
            del self.doing[f.key]
            if code:
                self.error[f.key] = tail[0][:300]
        log.info("feature %s: %s ended, exit %s %s", f.key, verb, code, tail[0][:200])


def named(text):
    """The feature a short typed order turns on or off, or None: such a message is Tenth Legion's own
 duty, never dispatched; the chat session runs the ctl (AGENTS.md)."""
    t = " ".join((text or "").split())
    if not t or len(t) > 60 or not re.search(i18n.pattern("patterns.features.verb"), t, re.I):
        return None
    return next((k for k in FEATURES if re.search(i18n.pattern(f"patterns.features.{k}"), t, re.I)), None)


def main(argv):
    if argv[:1] == ["room"] and len(argv) == 2 and argv[1] in FEATURES:
        why = room(FEATURES[argv[1]])
        if why:
            print(why)
        return 0
    if argv[:1] in ([], ["list"]):
        print(json.dumps(Switches().all(), ensure_ascii=False, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
