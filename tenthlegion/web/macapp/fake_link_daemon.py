#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Fake link daemon for testing the Base manager in TenthLegion.app without the real tenthlegion/link service.

Serves the control-socket API (status / pair / approve / deny / devices / revoke, one JSON line each way) with
made-up devices and keys. Run: python3 fake_link_daemon.py SOCK [--pending] [--ttl 300] [--relay connected]
then start the app with TENTHLEGION_LINK_SOCK=SOCK.
"""
import argparse
import base64
import json
import os
import secrets
import socketserver
import threading
import time
import urllib.parse

ap = argparse.ArgumentParser()
ap.add_argument("sock")
ap.add_argument("--pending", action="store_true", help="start with one device waiting for approval")
ap.add_argument("--ttl", type=int, default=300)
ap.add_argument("--relay", default="connected")
args = ap.parse_args()

b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
lock = threading.Lock()
now = time.time()
S = {
    "host_id": "h_" + secrets.token_hex(8),
    "relay": "wss://relay.example.invalid",
    "hostpub": b64u(secrets.token_bytes(65)),
    "pair": None,
    "pending": [{"sid": "s1", "name": "iPad", "model": "iPad14,8", "code": "4817", "ts": now - 5}] if args.pending else [],
    "devices": [
        {"dev": "d_phone", "name": "iPhone", "model": "iPhone16,2", "role": "owner", "paired": now - 86400 * 2,
         "last_seen": now - 30, "online": True, "push": True, "app": "1.0 (3)"},
        {"dev": "d_mac", "name": "MacBook Air", "model": "Mac15,12", "role": "owner", "paired": now - 86400 * 5,
         "last_seen": now - 3 * 3600, "online": False, "push": False, "app": "1.0 (3)"},
    ],
}


def live_pair():
    p = S["pair"]
    if p and (p["expires"] > time.time() or S["pending"]):
        return p
    exp = int(time.time()) + args.ttl
    q = {"r": S["relay"], "h": S["host_id"], "k": S["hostpub"], "t": b64u(secrets.token_bytes(16)), "e": str(exp)}
    S["pair"] = {"url": "tenthlegion-pair://v1?" + urllib.parse.urlencode(q, safe=""), "expires": exp}
    return S["pair"]


def handle(req):
    cmd = req.get("cmd")
    if cmd == "status":
        return {"ok": True, "host_id": S["host_id"], "relay": S["relay"], "relay_state": args.relay,
                "devices_online": [d["dev"] for d in S["devices"] if d["online"]], "pending": S["pending"],
                "pair": S["pair"] if S["pair"] and S["pair"]["expires"] > time.time() else None}
    if cmd == "pair":
        return {"ok": True, **live_pair()}
    if cmd in ("approve", "deny"):
        hit = [p for p in S["pending"] if p["sid"] == req.get("sid")]
        if not hit:
            return {"ok": False, "error": "no such request"}
        S["pending"].remove(hit[0])
        if cmd == "approve":
            S["pair"] = None
            S["devices"].append({"dev": "d_" + secrets.token_hex(4), "name": hit[0]["name"], "model": hit[0]["model"],
                                 "role": "owner", "paired": time.time(), "last_seen": time.time(), "online": True,
                                 "push": False, "app": None})
        return {"ok": True}
    if cmd == "devices":
        return {"ok": True, "devices": S["devices"]}
    if cmd == "revoke":
        S["devices"] = [d for d in S["devices"] if d["dev"] != req.get("dev")]
        return {"ok": True}
    return {"ok": False, "error": f"unknown cmd {cmd!r}"}


class H(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            try:
                with lock:
                    out = handle(json.loads(line))
            except Exception as e:
                out = {"ok": False, "error": str(e)}
            self.wfile.write((json.dumps(out) + "\n").encode())


if os.path.exists(args.sock):
    os.unlink(args.sock)
srv = socketserver.ThreadingUnixStreamServer(args.sock, H)
print("fake link daemon on", args.sock, flush=True)
try:
    srv.serve_forever()
finally:
    os.unlink(args.sock)
