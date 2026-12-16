#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Publish the Tenth Legion web page with Tailscale Funnel: https://<this Mac's Tailscale name>/ -> 127.0.0.1:<port>.

 funnel.py on [PORT] write the serve config (HTTPS 443 -> local port, Funnel allowed), keep other entries
 funnel.py off remove only our entry
 funnel.py status print the serve config
 funnel.py check probe the public relay path; re-apply the config if it is broken (see heal)

Talks to the Tailscale daemon's LocalAPI directly (the same call `tailscale funnel` makes). The Mac App Store /
standalone app's CLI refuses serve writes unless its GUI is running ("CLIError 3"), so this avoids the CLI.
The tailnet must allow Funnel once: admin console -> DNS -> Enable HTTPS, then https://login.tailscale.com/f/funnel.
"""
import base64
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 (setup values: region)

TS_DIR = Path("/Library/Tailscale")
RESOLVERS = (("223.5.5.5", "8.8.8.8", "1.1.1.1", "9.9.9.9") if localtz.setting("region", "global") == "cn"
             else ("8.8.8.8", "1.1.1.1", "9.9.9.9", "223.5.5.5"))   # setup's region: one reachable there first
IP_BOUND_IF = 25                 # macOS: this socket leaves through that interface, whatever owns the default route
REAPPLY_EVERY = 1800             # off/on cuts every open page, so at most once per this many seconds
last_reapply = 0.0


def localapi(path, method="GET", body=None, headers=None):
    port = (TS_DIR / "ipnport").resolve().name if (TS_DIR / "ipnport").is_symlink() else (TS_DIR / "ipnport").read_text().strip()
    token = (TS_DIR / f"sameuserproof-{port}").read_text().strip()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/localapi/v0/{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Sec-Tailscale": "localapi", "Content-Type": "application/json",
                                          "Authorization": "Basic " + base64.b64encode(f":{token}".encode()).decode(), **(headers or {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never through the system proxy
    with opener.open(req, timeout=20) as r:
        return r.headers.get("Etag"), r.read().decode()


TAILNET_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def route(headers) -> str:
    """Which way a request proxied by `tailscale serve` came in: funnel (public relay), tailnet (direct) or local."""
    if headers.get("Tailscale-Funnel-Request"):
        return "funnel"
    xff = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if not xff:
        return "local"
    try:
        ip = ipaddress.ip_address(xff)
    except ValueError:
        return "funnel"
    return "tailnet" if any(ip in net for net in TAILNET_NETS) else "funnel"


def physical_link():
    """(interface, address) of the Wi-Fi / Ethernet link. A proxy or VPN may own the default route."""
    try:
        out = subprocess.run(["scutil", "--nwi"], capture_output=True, text=True, timeout=10).stdout
    except subprocess.TimeoutExpired:      # load ~300 on 10 cores: probe over the default route instead
        return None
    m = re.search(r"^\s*(en\d+)\s*:.*\n\s*address\s*:\s*([\d.]+)", out, re.M)
    return (m.group(1), m.group(2)) if m else None


def public_ips(host, link=None):
    """The Funnel relay addresses the rest of the internet sees (this Mac's own resolver answers with the tailnet IP)."""
    for resolver in RESOLVERS:
        bind = ["-b", link[1]] if link else []
        out = subprocess.run(["dig", "+short", "+time=3", "+tries=1", *bind, host, "@" + resolver], capture_output=True, text=True, timeout=10).stdout
        ips = [l for l in out.split() if re.fullmatch(r"[\d.]+", l) and l.count(".") == 3 and ipaddress.ip_address(l).is_global]
        if ips:
            return ips
    return []


def probe(host, ip, link=None, path="/api/auth/state"):
    """One HTTPS request through a relay over the bare link, as a phone connects -> ok | stale | unreachable."""
    raw = socket.socket()
    try:
        raw.settimeout(10)
        if link:
            raw.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, socket.if_nametoindex(link[0]))
        raw.connect((ip, 443))
    except OSError:
        raw.close()
        return "unreachable"
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            return "ok" if tls.recv(64).startswith(b"HTTP/1.1 200") else "stale"
    except (OSError, ssl.SSLError):
        return "stale"
    finally:
        raw.close()


def heal(port=8787):
    """Probe the relays like the phone does -> (state, detail). Re-apply the serve config (a network change can strand it)
 only when a relay answers but cannot reach us, and rarely: a dead path is not fixed by cutting open pages."""
    global last_reapply
    host = json.loads(localapi("status")[1])["Self"]["DNSName"].rstrip(".")
    conf = json.loads(localapi("serve-config")[1] or "{}")
    if not conf.get("AllowFunnel", {}).get(f"{host}:443"):
        return "off", "funnel not enabled"
    to = conf.get("Web", {}).get(f"{host}:443", {}).get("Handlers", {}).get("/", {}).get("Proxy", "")
    if to and not to.rstrip("/").endswith(f":{port}"):      # a second install on this Mac never takes over the first one's address
        return "other", f"funnel serves {to}, not this port; left alone"
    link = physical_link()
    ips = public_ips(host, link)
    if not ips:
        return "unknown", "public DNS gave no relay address (offline?)"
    seen = []
    for attempt in range(2):
        seen = [probe(host, ip, link) for ip in ips]
        if "ok" in seen:
            return "ok", f"relay ok via {', '.join(ips)}"
        time.sleep(5)
    if "stale" not in seen:
        return "unreachable", f"no connection to the relays {', '.join(ips)}; serve config left alone"
    if time.time() - last_reapply < REAPPLY_EVERY:
        return "broken", f"relay failing via {', '.join(ips)}; re-applied recently, left alone"
    last_reapply = time.time()
    apply("off", host)
    time.sleep(3)
    apply("on", host, port)
    time.sleep(8)
    healed = "ok" in [probe(host, ip, link) for ip in ips]
    return ("healed" if healed else "broken"), f"re-applied serve config; relay {'ok' if healed else 'still failing'} via {', '.join(ips)}"


def apply(cmd, host, port=8787):
    etag, raw = localapi("serve-config")
    cfg = json.loads(raw or "{}") or {}
    key = f"{host}:443"
    if cmd == "on":
        cfg.setdefault("TCP", {})["443"] = {"HTTPS": True}
        cfg.setdefault("Web", {})[key] = {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}
        cfg.setdefault("AllowFunnel", {})[key] = True
    elif cmd == "off":
        for section in ("Web", "AllowFunnel"):
            (cfg.get(section) or {}).pop(key, None)
        (cfg.get("TCP") or {}).pop("443", None)
    if cmd in ("on", "off"):
        localapi("serve-config", "POST", cfg, {"If-Match": etag or "*"})
        cfg = json.loads(localapi("serve-config")[1] or "{}")
    return cfg


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "check":
        state, detail = heal(int(sys.argv[2]) if len(sys.argv) > 2 else 8787)
        print(state, detail)
        sys.exit(0 if state in ("ok", "healed", "off") else 1)
    host = json.loads(localapi("status")[1])["Self"]["DNSName"].rstrip(".")
    key = f"{host}:443"
    cfg = apply(cmd, host, int(sys.argv[2]) if len(sys.argv) > 2 else 8787)
    print(json.dumps(cfg, indent=1))
    if cfg.get("AllowFunnel", {}).get(key):
        print(f"Funnel on: https://{host}/")


if __name__ == "__main__":
    main()
