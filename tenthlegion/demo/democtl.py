# SPDX-License-Identifier: MIT
"""`tenthlegionctl demo...`: the demo Base for App Review (README.md). Off unless started here, never started at login.

start [--relay URL] run it (launchd job ai.tenthlegion.demo, its file inside the demo's own folder, so a restart of the Mac leaves it off)
stop end it; its folder stays, so the pairing code in the review notes still works after the next start
status running or not, relay, devices, memory
payload [--new] [--png FILE] the pairing code text (JVDemoPairing in the app, the QR in the review notes); --new replaces it
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
sys.path.insert(0, str(TENTHLEGION))
from core import home as jvhome  # noqa: E402

LABEL = os.environ.get("TENTHLEGION_DEMO_LABEL") or "ai.tenthlegion.demo"
PY = os.environ.get("TENTHLEGION_PYTHON") or "/Library/Developer/CommandLineTools/usr/bin/python3"
MARK = "demo.json"


def owner_cfg() -> dict:
    """From the owner's configuration only the relay address and the optional `demo` block (relay, home, port)."""
    try:
        cfg = json.loads(jvhome.config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    d = dict(cfg.get("demo") or {})
    d.setdefault("relay", (cfg.get("link") or {}).get("relay") or "")
    return d


def folder(d: dict) -> Path:
    raw = os.environ.get("TENTHLEGION_DEMO_HOME") or d.get("home") or "~/Library/Application Support/Tenth Legion Demo"
    return Path(os.path.abspath(os.path.expanduser(raw)))


def prepare(home: Path, d: dict, relay: str):
    """The demo's own folder and neutral configuration; a folder that is not a demo's is never taken over."""
    if home.exists() and any(home.iterdir()) and not (home / MARK).is_file():
        sys.exit(f"{home} holds something else; choose another folder (config demo.home)")
    own = jvhome.root()
    if own and (home == own or home in own.parents or own in home.parents):
        sys.exit(f"{home} overlaps this Mac's own Tenth Legion data")
    (home / "state" / "logs").mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    (home / MARK).write_text(json.dumps({"demo": True}) + "\n", encoding="utf-8")
    zone = d.get("timezone") or "America/Los_Angeles"
    (home / "config.local.json").write_text(json.dumps({
        "language": "en", "timezone": zone, "record_timezone": zone, "channels": [], "owner": {"name": "", "address": ""},
        "link": {"relay": relay, "port": int(d.get("port") or 0)}}, indent=2) + "\n", encoding="utf-8")


def child_env(home: Path) -> dict:
    """Only what the process needs: nothing of the caller's environment (keys, test overrides) reaches it."""
    return {"TENTHLEGION_HOME": str(home), "HOME": str(Path.home()), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8", "PYTHONUNBUFFERED": "1"}


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain() -> str:
    return f"gui/{os.getuid()}"


def pid() -> int:
    m = re.search(r"^\tpid = (\d+)", launchctl("print", f"{domain()}/{LABEL}").stdout, re.M)
    return int(m.group(1)) if m else 0


def ask(home: Path, cmd: dict) -> dict:
    """One question to the running demo over its own socket (link/linkctl.py ask)."""
    os.environ["TENTHLEGION_LINK_DIR"] = str(home / "state" / "link")
    from link.linkctl import ask as linkask
    return linkask(cmd)


def unload():
    launchctl("bootout", f"{domain()}/{LABEL}")
    for _ in range(50):
        if launchctl("print", f"{domain()}/{LABEL}").returncode != 0:
            return True
        time.sleep(0.2)
    return False


def start(home: Path, d: dict, relay: str) -> int:
    if not relay:
        print("no relay: set link.relay (or demo.relay) in config.local.json, or pass --relay URL")
        return 1
    prepare(home, d, relay)
    unload()
    log = str(home / "state" / "logs" / "demo.log")
    plist = home / f"{LABEL}.plist"             # not in ~/Library/LaunchAgents: nothing starts it at login
    plist.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [PY, str(HERE / "base.py")], "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
        "WorkingDirectory": str(home), "StandardOutPath": log, "StandardErrorPath": log, "EnvironmentVariables": child_env(home)}))
    r = launchctl("bootstrap", domain(), str(plist))
    if r.returncode:
        print(r.stderr.strip() or "launchctl bootstrap failed")
        return 1
    for _ in range(40):
        if ask(home, {"cmd": "status"}).get("relay_state") == "connected":
            break
        time.sleep(0.5)
    return status(home)


def status(home: Path) -> int:
    p = pid()
    if not p:
        print(f"demo: off ({home})")
        return 1
    s, devs = ask(home, {"cmd": "status"}), ask(home, {"cmd": "devices"}).get("devices") or []
    rss = subprocess.run(["ps", "-o", "rss=", "-p", str(p)], capture_output=True, text=True).stdout.strip()
    print(f"demo: on (pid {p}, {int(rss or 0) // 1024} MB), relay {s.get('relay')} {s.get('relay_state')}, "
          f"{len(devs)} device(s), {sum(x['online'] for x in devs)} online\nfolder: {home}")
    return 0 if s.get("relay_state") == "connected" else 1


def payload(home: Path, argv) -> int:
    if not (home / MARK).is_file():
        print("never started: ./tenthlegionctl demo start")
        return 1
    os.environ["TENTHLEGION_LINK_DIR"] = str(home / "state" / "link")
    from demo.base import DemoStore
    from link import crypto
    store = DemoStore()
    relay = json.loads((home / "config.local.json").read_text(encoding="utf-8"))["link"]["relay"]
    if "--new" in argv:                         # whoever holds the old code can no longer pair; paired devices stay
        with store.edit() as data:
            data["tokens"] = []
    tok = store.live_token()
    url = crypto.pair_url(relay, store.host_pub(), crypto.unb64u(tok["token"]), tok["expires"])
    print(url)
    if "--png" in argv:
        from link.linkctl import qr_png
        qr_png(url, argv[argv.index("--png") + 1])
    print(f"valid until {time.strftime('%Y-%m-%d', time.localtime(tok['expires']))}", file=sys.stderr)
    return 0


def main(argv) -> int:
    cmd, d = argv[0] if argv else "status", owner_cfg()
    home = folder(d)
    if cmd == "start":
        return start(home, d, argv[argv.index("--relay") + 1] if "--relay" in argv else d["relay"])
    if cmd == "stop":
        ok = unload()
        print("demo: off" if ok else f"demo: {LABEL} is still loaded")
        return 0 if ok else 1
    if cmd == "status":
        return status(home)
    if cmd == "payload":
        return payload(home, argv[1:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
