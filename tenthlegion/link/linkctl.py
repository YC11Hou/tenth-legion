# SPDX-License-Identifier: MIT
"""`tenthlegionctl link...`: the Base connector's command line (README 9 in tenthlegion/link/README.md).

run (foreground) | start / stop / restart (launchd agent ai.tenthlegion.link) | status | pair [--png FILE] | approve SID |
deny SID | devices | revoke DEV | push-test [TEXT] | notify-test [TEXT] (one phone notification now, APNs or
the iMessage bridge, tenthlegion/link/notify.py) | deploy-relay [--dry-run] [--replace] (your own relay on your own free
Cloudflare account, deploy_relay.py). Everything except run / start / stop talks to the running
connector over state/link/link.sock.
"""
import json
import os
import plistlib
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
sys.path.insert(0, str(TENTHLEGION))
from link.store import default_dir  # noqa: E402
from core import home as jvhome, i18n  # noqa: E402 (data root, interface language)

LABEL = "ai.tenthlegion.link"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
PY = os.environ.get("TENTHLEGION_PYTHON") or "/Library/Developer/CommandLineTools/usr/bin/python3"


def ask(cmd: dict, timeout=20) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(default_dir() / "link.sock"))
    except OSError:
        return {"ok": False, "error": i18n.t("server.link.not_running")}
    with s:
        s.sendall((json.dumps(cmd) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            piece = s.recv(65536)
            if not piece:
                break
            buf += piece
    return json.loads(buf or b'{"ok":false,"error":"empty answer"}')


def write_plist():
    log = jvhome.own_state("logs", "link.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    plist = {"Label": LABEL, "ProgramArguments": [PY, str(HERE / "base.py")], "RunAtLoad": True, "KeepAlive": True,
             "ThrottleInterval": 10, "WorkingDirectory": str(TENTHLEGION), "StandardOutPath": str(log),
             "StandardErrorPath": str(log), "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "LANG": "en_US.UTF-8",
                                                                     "HOME": str(Path.home()), **jvhome.env()}}
    PLIST.write_bytes(plistlib.dumps(plist))


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain():
    return f"gui/{os.getuid()}"


def qr_png(url: str, out: str):
    """Render the pairing URL as a QR PNG with CoreImage (no extra packages)."""
    code = ('import CoreImage;import AppKit;let f=CIFilter(name:"CIQRCodeGenerator")!;'
            'f.setValue(CommandLine.arguments[1].data(using:.utf8),forKey:"inputMessage");f.setValue("M",forKey:"inputCorrectionLevel");'
            'let i=f.outputImage!.transformed(by:CGAffineTransform(scaleX:12,y:12));let r=NSBitmapImageRep(ciImage:i);'
            'try! r.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:CommandLine.arguments[2]))')
    src = default_dir() / "qr.swift"
    src.write_text(code, encoding="utf-8")
    subprocess.run(["swift", str(src), url, out], check=True, capture_output=True)


def show(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1))
    return 0 if obj.get("ok", True) else 1


def main(argv) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "run":
        from link import base
        base.main()
        return 0
    if cmd in ("start", "restart"):
        write_plist()
        launchctl("bootout", f"{domain()}/{LABEL}")
        for _ in range(50):    # bootout returns before the old process is gone; bootstrap would fail meanwhile
            if launchctl("print", f"{domain()}/{LABEL}").returncode != 0:
                break
            time.sleep(0.2)
        r = launchctl("bootstrap", domain(), str(PLIST))
        time.sleep(2)
        print(r.stderr.strip() or f"started {LABEL}")
        return show(ask({"cmd": "status"}))
    if cmd == "stop":
        launchctl("bootout", f"{domain()}/{LABEL}")
        PLIST.unlink(missing_ok=True)
        print(f"stopped {LABEL}")
        return 0
    if cmd == "status":
        return show(ask({"cmd": "status"}))
    if cmd == "pair":
        out = ask({"cmd": "pair"})
        if out.get("ok") and "--png" in argv:
            png = argv[argv.index("--png") + 1]
            qr_png(out["url"], png)
            out["png"] = png
        return show(out)
    if cmd in ("approve", "deny") and len(argv) > 1:
        return show(ask({"cmd": cmd, "sid": argv[1]}))
    if cmd == "devices":
        return show(ask({"cmd": "devices"}))
    if cmd == "revoke" and len(argv) > 1:
        return show(ask({"cmd": "revoke", "dev": argv[1]}))
    if cmd == "notify-test":
        return show(ask({"cmd": "notify", "body": " ".join(argv[1:]) or i18n.t("server.link.notify_test")}, timeout=90))
    if cmd == "push-test":
        return show(ask({"cmd": "push", "kind": "reply", "body": " ".join(argv[1:]) or i18n.t("server.link.push_test")}, timeout=60))
    if cmd == "deploy-relay":
        from link import deploy_relay
        from link.store import Store
        running = lambda: launchctl("print", f"{domain()}/{LABEL}").returncode == 0
        return deploy_relay.main(argv[1:], restart=lambda: running() and main(["restart"]) == 0, host_id=lambda: Store().host_id())
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
