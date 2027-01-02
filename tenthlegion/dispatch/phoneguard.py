#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""No agent kills or replaces the AI Legion app on the user's own iPhone while he is using it.

Once the phone held no AI Legion crash report at all; the "crashes" were agents' own commands: a cold-start
measurement ran `devicectl device process launch --terminate-existing` on his iPhone several times in a few minutes,
and several jobs reinstalled the dev build (`iosapp/build.sh`, `devicectl device install app`), each of
which kills the running app. Called by procguard.py (every dispatched job) and guard.py (chat lanes) on every Bash call:
 1. launching, terminating or signalling a process on a physical device (`devicectl device process
 launch|terminate|signal|sendMemoryWarning`) is denied: it closes or pops up the app on his phone; read his own
 launches from the Base instead (tenthlegion.log `coldstart`, crashlog.py list);
 2. installing or uninstalling on the iPhone (`devicectl device install|uninstall app`, `iosapp/build.sh` device
 build, `tenthlegionctl ios`) is denied while the app is in front on his phone (the Base's `fg` record, link.json);
 autoupdate.py installs it by itself once he has left the app.
Every allowed install is noted in state/crash/device_actions.jsonl, so an exit report (crashlog.py) can name it.
Any internal error allows the call (never wedge an agent). Python 3.9 compatible, stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
LEDGER = jvhome.own_state("crash", "device_actions.jsonl")
FG_FRESH = 6 * 3600          # a foreground record older than this (a phone that vanished in front) no longer counts
VERBS = {"launch", "terminate", "signal", "sendMemoryWarning", "resume", "suspend"}
RUNNERS = {"bash", "sh", "zsh", "exec", "--", "nohup", "time", "caffeinate"}
SIM_FLAGS = {"--sim", "--sim-test", "--project"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?:\n|$)", re.S)


def link_file() -> Path:
    return Path(os.environ.get("TENTHLEGION_LINK_FILE") or jvhome.own_state("link", "link.json"))


def in_use(now: float = None):
    """(True, device name, since) when the AI Legion app is in front on a paired phone, per the Base's record."""
    now = time.time() if now is None else now
    try:
        devices = json.loads(link_file().read_text(encoding="utf-8")).get("devices") or {}
    except (OSError, ValueError):
        return False, "", None
    for d in devices.values():
        if d.get("fg") and d.get("online", True) and now - float(d.get("fg_at") or 0) < FG_FRESH:
            return True, d.get("name") or "iPhone", d.get("fg_at")
    return False, "", None


def touches_phone(command: str):
    """'process', 'install' or None: what COMMAND would do to the app on a physical iPhone. Only real command words
 count: heredoc bodies, commit messages and other quoted text never do; a `bash -c "…"` string is read as a command."""
    if not any(k in command for k in ("devicectl", "build.sh", "tenthlegionctl", "autoupdate")):
        return None
    sys.path.insert(0, str(HERE))
    from procguard import segments
    try:
        parts = segments(HEREDOC.sub("\n", command))
    except ValueError:
        return None
    in_ios = "iosapp" in command
    found = None
    for words in parts:
        names = [os.path.basename(w) for w in words]
        for i, w in enumerate(words):
            if names[i] in ("bash", "sh", "zsh") and i + 2 < len(words) and words[i + 1] == "-c":
                inner = touches_phone(words[i + 2])
                if inner == "process":
                    return inner
                found = found or inner
            rest = words[i + 1:]
            if names[i] == "devicectl" and rest[:2] == ["device", "process"] and len(rest) > 2 and rest[2] in VERBS:
                return "process"
            if names[i] == "devicectl" and len(rest) > 2 and rest[0] == "device" and rest[1] in ("install", "uninstall") and rest[2] == "app":
                found = found or "install"
            if names[i] == "build.sh" and in_ios and (i == 0 or names[i - 1] in RUNNERS) and not SIM_FLAGS & set(rest):
                found = found or "install"
            if names[i] == "tenthlegionctl" and rest[:1] == ["ios"] and not SIM_FLAGS & set(rest):
                found = found or "install"
            if names[i] == "autoupdate.py" and rest[:2] == ["apply", "ios"]:
                found = found or "install"
    return found


def verdict(command: str, now: float = None, record: bool = True):
    """None to allow, or the reason COMMAND is denied; an allowed install is noted in the ledger when RECORD."""
    try:
        kind = touches_phone(command)
        if not kind:
            return None
        if kind == "process":
            return (i18n.t("prompts.phoneguard.launch"))
        busy, name, since = in_use(now)
        if busy:
            at = time.strftime("%H:%M", time.localtime(float(since))) if since else "?"
            return (i18n.t("prompts.phoneguard.install", name=name, at=at))
        if record:
            note(command)
    except Exception as e:                      # noqa: BLE001 (fail open)
        print(f"tenthlegion phoneguard error (allowing): {e!r}", file=sys.stderr)
    return None


def note(command: str, who: str = None):
    """Append one allowed phone action to the ledger crash reports are matched against."""
    path = Path(os.environ.get("TENTHLEGION_DEVICE_ACTIONS") or LEDGER)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps({"ts": time.time(), "job": who or os.environ.get("DISPATCH_JOB", "") or "chat",
                                "command": command[:300] if not os.environ.get("TENTHLEGION_UNKEPT") else "(incognito)"}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def actions(since: float, until: float) -> list:
    """Allowed phone actions between SINCE and UNTIL (epoch seconds)."""
    path = Path(os.environ.get("TENTHLEGION_DEVICE_ACTIONS") or LEDGER)
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                a = json.loads(line)
            except ValueError:
                continue
            if since <= float(a.get("ts") or 0) <= until:
                out.append(a)
    except OSError:
        pass
    return out


def main(argv) -> int:
    if argv[:1] == ["status"]:
        busy, name, since = in_use()
        print(f"in_use={'yes' if busy else 'no'}" + (f" device={name} since={time.strftime('%H:%M:%S', time.localtime(float(since)))}"
                                                     if busy and since else ""))
        return 0
    if argv[:1] == ["check"] and len(argv) > 1:
        print(verdict(argv[1], record=False) or "allow")
        return 0
    print("usage: phoneguard.py status | check '<command>'", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
