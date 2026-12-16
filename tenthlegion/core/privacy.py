#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""macOS privacy permissions: granted from the command line, and the one place that may open System Settings.

On 06 local a setup test run by an agent really executed `open x-apple.systempreferences:...` and put
System Settings in front of the user. So:
 open_settings(anchor) the only call in this repository that opens System Settings; it refuses wherever
 TENTHLEGION_NO_SETTINGS is set: every agent, chat lane and test (guarded, tests/common.py), and
 on a Mac whose config says "open_system_settings": false, the service included (an agent
 that taps through the setup page acts inside the service). A refusal is one line in
 state/settings-opens.log, nothing on the screen
 guarded(env) ENV for a process that must never open it: that flag, and tools/shims/open first in PATH, which
 also stops an `open` made by a script or a subprocess (dispatch/settingsguard.py reads only
 the Bash command)
 grant(clients) Full Disk Access without any window: back up TCC.db, write the rows, reload tccd, read back;
 needs SIP off and sudo without a password

 privacy.py fda PATH... grant; exit 0 = read back granted, 3 = not possible on this Mac, nothing changed, 1 = failed
 privacy.py open ANCHOR open one pane for a user who just asked for it
Standard library only, Python 3.9: tenthlegionctl runs it before anything is installed.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
SHIMS = TENTHLEGION / "tools" / "shims"
FLAG = "TENTHLEGION_NO_SETTINGS"
LOG = Path(os.environ.get("TENTHLEGION_SETTINGS_LOG") or jvhome.own_state("settings-opens.log"))
TCC = Path("/Library/Application Support/com.apple.TCC/TCC.db")
FULL_DISK = "kTCCServiceSystemPolicyAllFiles"


class GrantError(RuntimeError):
    """A grant that was not written or could not be read back."""


def guarded(env) -> dict:
    """A copy of ENV in which nothing opens System Settings or shows a browser window (tools/shims/open, screen.py)."""
    try:
        from . import screen
    except ImportError:                          # run as a script by tenthlegionctl: no package around it
        import screen
    rest = [p for p in (env.get("PATH") or os.defpath).split(os.pathsep) if p != str(SHIMS)]
    return {**env, **screen.offscreen(env), FLAG: "1", "PATH": os.pathsep.join([str(SHIMS), *rest])}


def may_open() -> bool:
    """Whether this process may put System Settings on the screen: not under the flag, nor where the config says never."""
    if os.environ.get(FLAG):
        return False
    try:
        return json.loads(jvhome.config().read_text(encoding="utf-8")).get("open_system_settings") is not False
    except (OSError, ValueError, AttributeError):
        return True


def open_settings(anchor: str) -> bool:
    """Open the Privacy & Security pane ANCHOR (Privacy_AllFiles,...); False when refused (and logged) or failed."""
    url = f"x-apple.systempreferences:com.apple.preference.security?{anchor}"
    if not may_open():
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with LOG.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} job={os.environ.get('DISPATCH_JOB', '-')} not opened {url}\n")
        except OSError:
            pass
        return False
    return subprocess.run(["open", url], capture_output=True).returncode == 0


# ---------------------------------------------------------------- granting from the command line

def _run(*cmd) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)


def can_grant() -> bool:
    """SIP off and sudo without a password: TCC.db can be written from here."""
    try:
        return "disabled" in _run("csrutil", "status").stdout.lower() and _run("sudo", "-n", "true").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def database() -> Path:
    return Path(os.environ.get("TENTHLEGION_TCC_DB") or TCC)      # tests write to a throwaway copy


def _sql(query: str) -> str:
    r = _run("sudo", "-n", "sqlite3", str(database()), ".timeout 5000", query)
    if r.returncode:
        raise GrantError(r.stderr.strip() or "sqlite3 failed")
    return r.stdout.strip()


def _quoted(text) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def granted(client) -> bool:
    return _sql(f"select count(*) from access where service={_quoted(FULL_DISK)} and client={_quoted(client)} "
                "and client_type=1 and auth_value=2") != "0"


def _requirement(client) -> str:
    """The client's code requirement as an SQL blob (what macOS itself stores), NULL for an unsigned program."""
    said = re.search(r"designated => (.+)", _run("codesign", "-d", "-r-", client).stdout)
    if not said:
        return "NULL"
    r = subprocess.run(["csreq", "-r-", "-b", "/dev/stdout"], input=said.group(1).encode(), capture_output=True, timeout=30)
    return f"X'{r.stdout.hex()}'" if r.returncode == 0 and r.stdout else "NULL"


def backup() -> Path:
    """A copy of TCC.db in the git-ignored state folder, checked before anything is written."""
    out = jvhome.own_state("tcc-backup") / time.strftime("TCC-%Y%m%d-%H%M%S.db")
    out.parent.mkdir(parents=True, exist_ok=True)
    _sql(f".backup {_quoted(out)}")
    if not out.exists() or not out.stat().st_size:
        raise GrantError(f"no backup at {out}, nothing changed")
    return out


def grant(clients) -> list[str]:
    """Full Disk Access for the programs CLIENTS (real paths); one line per step, GrantError when one does not hold."""
    paths = [os.path.realpath(c) for c in clients]
    gone = [p for p in paths if not os.path.isfile(p)]
    if gone:
        raise GrantError("no such program: " + ", ".join(gone))
    todo = [p for p in paths if not granted(p)]
    lines = [f"already granted: {p}" for p in paths if p not in todo]
    if not todo:
        return lines
    lines.append(f"backup: {backup()}")
    for p in todo:
        _sql("insert or replace into access (service,client,client_type,auth_value,auth_reason,auth_version,csreq,flags) "
             f"values ({_quoted(FULL_DISK)},{_quoted(p)},1,2,4,1,{_requirement(p)},0)")
    _run("sudo", "-n", "killall", "tccd")      # launchd starts it again and it reads the new rows
    for p in todo:
        if not granted(p):
            raise GrantError(f"not there when read back: {p}")
        lines.append(f"granted and read back: {p}")
    return lines


def main(argv) -> int:
    if argv[:1] == ["fda"] and len(argv) > 1:
        if not can_grant():
            return 3
        try:
            print("\n".join(grant(argv[1:])))
            return 0
        except (GrantError, OSError, subprocess.SubprocessError) as e:
            print(f"Full Disk Access not granted: {e}", file=sys.stderr)
            return 1
    if argv[:1] == ["open"] and len(argv) == 2:
        return 0 if open_settings(argv[1]) else 1
    print("usage: privacy.py fda PATH... | open ANCHOR", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
