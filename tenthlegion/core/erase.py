#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""`tenthlegionctl erase-all`: delete all of this install's Tenth Legion data from this Mac and its relay. Cannot be undone.

 erase.py [--dry-run] [--confirm DELETE] [--without-relay] erase.py --check {"ok", "why"} for TenthLegion.app

Only ever the folder TENTHLEGION_HOME names (core/home.py), never data kept inside a source checkout: refusal says no to an
unset variable, a checkout, the home folder and the like. Order: typed DELETE, stop the launchd jobs that use this
folder, revoke every device and erase this Mac's room on the relay, then delete the known data entries; a file the user
put there stays.
"""
from __future__ import annotations

import asyncio
import json
import os
import plistlib
import pwd
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome, i18n  # noqa: E402

PHRASE = "DELETE"
KNOWN = ("state", "context", "skills", "modules", "config.local.json", "projects.local.json", "AGENTS.md", "demo.json", ".DS_Store")
BACKUPS = ("config.local.json", "projects.local.json")      # their copies (.bak,.tmp, dated) go too
SHARED = ("Desktop", "Documents", "Downloads", "Library", "Library/Application Support", "Library/Caches", "Applications",
          "Movies", "Music", "Pictures", "Public")
AGENTS = Path.home() / "Library" / "LaunchAgents"
ERASED_WAIT_S = 5


# ------------------------------------------------------------ may this folder be deleted?

def _chain(path: Path) -> list:
    """Identity (device, inode) of PATH and every folder above it: names cannot fool it (case, links, /tmp)."""
    real = Path(os.path.realpath(path))
    return [(s.st_dev, s.st_ino) for s in (p.stat() for p in [real, *real.parents])]


def refusal(root=None) -> str:
    """Why ROOT (default: TENTHLEGION_HOME) must not be deleted, as a message key; "" when it may be."""
    root = root if root is not None else jvhome.root()
    if root is None:
        return "unset"
    if root.is_symlink():
        return "link"
    if not root.is_dir():
        return "missing"
    real, me = Path(os.path.realpath(root)), _chain(root)[0]
    homes = [Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)]      # $HOME may be set to anything
    if any(me in _chain(h) for h in homes if h.exists()) or any((h / d).exists() and me == _chain(h / d)[0] for h in homes for d in SHARED):
        return "wide"
    if me in _chain(jvhome.WORKSPACE) or _chain(jvhome.WORKSPACE)[0] in _chain(root) or any((p / ".git").exists() for p in [real, *real.parents]):
        return "checkout"
    if root.stat().st_uid != os.getuid():
        return "owner"
    if not ((root / "config.local.json").is_file() or (root / "state" / "link").is_dir()):
        return "not_data"
    return ""


def entries(root: Path) -> tuple:
    """(what Tenth Legion put there, what it did not)."""
    mine, other = [], []
    for p in sorted(root.iterdir()):
        known = p.name in KNOWN or p.name.startswith(tuple(b + "." for b in BACKUPS)) or re.fullmatch(r"ai\.tenthlegion\.[\w.-]+\.plist", p.name)
        (mine if known else other).append(p)
    return mine, other


def size(path: Path) -> int:
    if path.is_symlink() or not path.is_dir():
        return path.lstat().st_size
    return sum(os.lstat(os.path.join(d, f)).st_size for d, _, files in os.walk(path) for f in files)


# ------------------------------------------------------------ launchd

def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def services(root: Path) -> list:
    """(label, definition file) of the jobs whose TENTHLEGION_HOME is ROOT; another install's jobs share the label names."""
    out = []
    for plist in sorted(AGENTS.glob("ai.tenthlegion.*.plist")) + sorted(root.glob("ai.tenthlegion.*.plist")):
        try:
            job = plistlib.loads(plist.read_bytes())
            home = (job.get("EnvironmentVariables") or {}).get(jvhome.ENV)
            if home and os.path.samefile(home, root):
                out.append((str(job["Label"]), plist))
        except (OSError, ValueError, KeyError, AttributeError, plistlib.InvalidFileException):
            continue
    return out


def unload(label: str, plist: Path) -> bool:
    """Stop one job and drop its definition; False when it is still loaded."""
    job = f"gui/{os.getuid()}/{label}"
    for i in range(50):
        shown = launchctl("print", job)
        path = re.search(r"^\s*path = (.+)$", shown.stdout or "", re.M)
        if shown.returncode != 0 or not path or not os.path.exists(path[1]) or not os.path.samefile(path[1], plist):
            plist.unlink(missing_ok=True)       # not loaded, or the name is another install's job
            return True
        if i == 0:
            launchctl("bootout", job)
        time.sleep(0.2)
    return False


def base_answers(root: Path) -> bool:
    """Whether a connector of this folder still runs (started by hand)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    with s:
        try:
            s.connect(str(root / "state" / "link" / "link.sock"))
            return True
        except OSError:
            return False


# ------------------------------------------------------------ relay

def relays(root: Path) -> list:
    """The relay addresses this install used; none when it never had a relay identity."""
    if not (root / "state" / "link" / "host_key.pem").is_file():
        return []
    try:
        link = json.loads((root / "config.local.json").read_text(encoding="utf-8")).get("link") or {}
    except (OSError, ValueError, AttributeError):
        return []
    return list(dict.fromkeys(u for u in [link.get("relay"), *(link.get("relays") or [])] if u))


async def erase_room(url: str, store, doc: dict) -> str:
    """Revoke the devices and erase the room at one relay: "erased", "revoked" (a relay that does not know erase), "unreachable"."""
    from link import crypto
    import aiohttp
    done = "unreachable"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10)) as http:
            async with http.ws_connect(f"{url.rstrip('/')}/v1/host/{store.host_id()}", max_msg_size=2 * 1024 * 1024) as ws:
                n = (await ws.receive_json(timeout=10))["n"]
                sig = crypto.sign(store.host_key(), crypto.relay_challenge_msg("host", store.host_id(), n))
                await ws.send_json({"t": "auth", "pub": crypto.b64u(store.host_pub()), "sig": crypto.b64u(sig)})
                if (await ws.receive_json(timeout=10)).get("t") != "ready":
                    return done
                for frame in ({"t": "revoked", "list": doc}, {"t": "push", "tokens": []}, {"t": "erase"}):
                    await ws.send_json(frame)
                done, end = "revoked", time.monotonic() + ERASED_WAIT_S
                while time.monotonic() < end:
                    f = await ws.receive_json(timeout=max(0.1, end - time.monotonic()))
                    if f.get("t") == "erased":
                        return "erased"
                    if f.get("t") == "msg" and f.get("id") is not None:       # empties an older relay's mailbox as well
                        await ws.send_json({"t": "ack", "id": f["id"]})
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    return done


def revoke_all(root: Path, urls: list) -> dict:
    from link.store import Store
    store = Store(root / "state" / "link")
    for dev in list(store.read()["devices"]):
        store.revoke(dev)
    doc = store.revocation_doc()

    async def every():
        return {u: await erase_room(u, store, doc) for u in urls}
    return asyncio.run(every())


async def reachable(url: str) -> bool:
    from link import crypto  # noqa: F401 (puts tenthlegion/vendor on sys.path)
    import aiohttp
    http_url = re.sub(r"^ws", "http", url.rstrip("/")) + "/v1/status/" + "a" * 16
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http, http.get(http_url) as r:
            return r.status < 500
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return False


# ------------------------------------------------------------ the command

def delete(root: Path) -> list:
    """Delete the known entries, never through a link; returns what could not be deleted."""
    left = []
    for p in entries(root)[0]:
        try:
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        except OSError as e:
            left.append(f"{p}: {e.strerror or e}")
    if not any(root.iterdir()):
        root.rmdir()
    return left


def main(argv, ask=input, tty=None) -> int:
    code = i18n.lang()       # the setting itself is deleted on the way

    def say(key, **kw):
        print(i18n.t(f"server.erase.{key}", code, **kw), flush=True)
    root, why = jvhome.root(), refusal()
    if argv == ["--check"]:
        print(json.dumps({"ok": not why, "why": i18n.t(f"server.erase.no.{why}", code, path=root or "") if why else ""}, ensure_ascii=False))
        return 0
    args, phrase = list(argv), None
    if "--confirm" in args[:-1]:
        i = args.index("--confirm")
        phrase = args[i + 1]
        del args[i:i + 2]
    if set(args) - {"--dry-run", "--without-relay"}:
        print(__doc__)
        return 2
    if why:
        say("refused", why=i18n.t(f"server.erase.no.{why}", code, path=root or ""))
        return 3
    mine, other = entries(root)
    jobs, urls = services(root), relays(root)
    devices = 0
    if (root / "state/link/link.json").is_file():
        devices = len(json.loads((root / "state/link/link.json").read_text(encoding="utf-8")).get("devices") or {})
    say("plan", path=root)
    for p in mine:
        print(f"  - {p.name}{'/' if p.is_dir() else ''}  {size(p) / 1e6:.1f} MB")
    for label, _ in jobs:
        print("  - " + i18n.t("server.erase.job", code, label=label))
    print("  - " + i18n.t("server.erase.devices", code, n=devices))
    for u in urls:
        print("  - " + i18n.t("server.erase.room", code, url=u))
    for p in other:
        print("  · " + i18n.t("server.erase.kept", code, name=p.name))
    say("outside")
    if "--dry-run" in args:
        say("dry")
        return 0
    if phrase is None:
        if not (sys.stdin.isatty() if tty is None else tty):
            say("needs_confirm", phrase=PHRASE)
            return 3
        phrase = ask(i18n.t("server.erase.ask", code, phrase=PHRASE) + " ")
    if phrase.strip() != PHRASE:
        say("cancelled")
        return 3
    if "--without-relay" in args:
        urls = []
    for u in urls:
        if not asyncio.run(reachable(u)):
            say("no_relay", url=u)
            return 4
    for label, plist in jobs:
        if not unload(label, plist):
            say("still_loaded", label=label)
            return 5
    if base_answers(root):
        say("still_running")
        return 5
    for u, how in (revoke_all(root, urls) if urls else {}).items():
        say(f"relay_{how}", url=u)
    if refusal():            # asked again: minutes may have passed since the first look
        say("refused", why=i18n.t(f"server.erase.no.{refusal()}", code, path=root))
        return 3
    left = delete(root)
    for line in left:
        say("not_deleted", what=line)
    say("partly" if left else "done", path=root)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
