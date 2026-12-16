#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Upload side door: a free Cloudflare Quick Tunnel (no account, no domain) that carries only upload pieces.

The page still opens and logs in on the Tailscale name (Funnel); its pieces go through the tunnel, several times faster on a
slow relay. The tunnel host answers nothing but POST /api/chat/upload/chunk with a token
the logged-in page got over Funnel (server.py guard). The address changes on every start, so the page asks for it.

 python3 tunnel.py start one tunnel in the foreground and print its address (manual check)
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
HOST_SUFFIX = ".trycloudflare.com"
PATH = "/api/chat/upload/chunk"
TOKEN_TTL = 12 * 3600
_KEY = secrets.token_bytes(32)          # per process: a restart also changes the tunnel address, so the page asks again


def token(now=None) -> str:
    exp = str(int((now or time.time()) + TOKEN_TTL))
    mac = hmac.new(_KEY, f"upload:{exp}".encode(), hashlib.sha256).digest()[:18]
    return f"{exp}.{base64.urlsafe_b64encode(mac).decode()}"


def token_ok(tok, now=None) -> bool:
    try:
        exp, _ = (tok or "").split(".", 1)
        return int(exp) > (now or time.time()) and hmac.compare_digest(tok, token(int(exp) - TOKEN_TTL))
    except ValueError:
        return False


def on_tunnel(headers) -> bool:
    """Came through Cloudflare: its edge adds Cf-Ray; a forged one only narrows what the request may do."""
    return bool(headers.get("Cf-Ray")) or (headers.get("Host") or "").split(":")[0].lower().endswith(HOST_SUFFIX)


def en0_address():
    """The Wi-Fi / Ethernet address: cloudflared must leave over the bare link, a proxy or VPN breaks its edge link."""
    out = subprocess.run(["ipconfig", "getifaddr", "en0"], capture_output=True, text=True, timeout=5).stdout.strip()
    return out or None


class QuickTunnel:
    """One cloudflared child kept alive: restarted when it dies or the bare link's address changes."""

    def __init__(self, port: int, state_dir: Path, exe=None):
        self.port, self.exe = port, exe or shutil.which("cloudflared") or "/opt/homebrew/bin/cloudflared"
        self.pidfile = Path(state_dir) / "web" / "upload-tunnel.pid"
        self.proc, self.url, self.bound, self.ready = None, "", None, False

    def available(self) -> bool:
        return Path(self.exe).is_file()

    def current(self) -> str:
        return self.url if self.ready and self.proc and self.proc.poll() is None else ""

    def reap_stale(self):
        """A previous Tenth Legion process may have left its cloudflared behind: stop that one pid, only if it is cloudflared."""
        try:
            pid = int(self.pidfile.read_text())
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
            if "cloudflared" in cmd and f"127.0.0.1:{self.port}" in cmd:
                os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            pass

    def start(self):
        self.stop()
        self.reap_stale()
        self.bound = en0_address()
        if not self.bound:
            return
        cmd = [self.exe, "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--protocol", "http2",
               "--edge-bind-address", self.bound, "--no-autoupdate"]
        self.url, self.ready = "", False
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.pidfile.parent.mkdir(parents=True, exist_ok=True)
        self.pidfile.write_text(str(self.proc.pid))
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for line in proc.stderr:
            m = URL_RE.search(line)
            if m and proc is self.proc:
                self.url = m.group(0)
            if "Registered tunnel connection" in line and proc is self.proc:
                self.ready = True

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.url, self.ready = None, "", False

    def tick(self) -> str:
        """Called every minute: restart on death or a new bare-link address -> what happened, '' when nothing did."""
        if not self.available():
            return ""
        if self.proc is None or self.proc.poll() is not None:
            self.start()
            return "started" if self.proc else "no bare link"
        if en0_address() != self.bound:
            self.start()
            return "restarted: link address changed"
        return ""


if __name__ == "__main__":
    import sys
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    from core import home as jvhome
    t = QuickTunnel(8787, jvhome.own_state())
    t.start()
    for _ in range(30):
        if t.current():
            break
        time.sleep(1)
    print(t.current() or "no tunnel")
    t.stop()
