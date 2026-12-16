# SPDX-License-Identifier: MIT
"""This Mac's public egress IPs, current and recent: the address a site sees when Tenth Legion or an agent signs in.

An account-security notice that names a source IP may name this Mac's own egress while an agent worked on that account. core/inboxwatch.py holds a notice's IPs against this record before it calls anything foreign.

1. Each refresh asks a few plain "what is my IP" services for IPv4 and IPv6, through the system proxy settings and
 directly (a proxy / VPN and the bare line can leave by different addresses); every address seen is kept with its
 first / last time in STATE_FILE for KEEP_DAYS.
2. refresh(max_age) calls out only when the last try is older than max_age; a failure (offline) is quiet and keeps the
 record as it is. The inbox watch refreshes every REFRESH_S and once more right before it judges a notice.
3. ours(ip, at) is true for an address seen within WINDOW_H of AT; an IPv6 matches on its /64 (privacy addresses
 rotate inside the prefix).

Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import ipaddress
import threading
import time
import urllib.request

from .config import STATE_DIR, read_json, write_json

STATE_FILE = STATE_DIR / "egress.json"
REFRESH_S = 600
WINDOW_H = 24
KEEP_DAYS = 7
TIMEOUT_S = 4
SOURCES = ("https://api.ipify.org", "https://checkip.amazonaws.com", "https://api6.ipify.org")
_LOCK = threading.Lock()


def _norm(ip):
    try:
        return str(ipaddress.ip_address(ip.strip().strip("[]")))
    except ValueError:
        return None


def _fetch(url, direct):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if direct else urllib.request.build_opener()
    try:
        with opener.open(url, timeout=TIMEOUT_S) as r:
            return _norm(r.read(64).decode("ascii", "replace"))
    except Exception:
        return None


def lookup():
    """Every public address this Mac leaves by right now (both paths, v4 and v6); empty when offline."""
    return sorted({ip for url in SOURCES for direct in (False, True) for ip in [_fetch(url, direct)] if ip})


def load(path=None):
    st = read_json(path or STATE_FILE, {})
    st.setdefault("ips", {})
    return st


def record(ips, now=None, path=None):
    """Add IPS as seen at NOW; drop addresses not seen for KEEP_DAYS."""
    now = now or time.time()
    with _LOCK:
        st = load(path)
        st["tried"] = now
        for ip in filter(None, map(_norm, ips)):
            e = st["ips"].setdefault(ip, {"first": now})
            e["last"] = now
        st["ips"] = {k: v for k, v in st["ips"].items() if now - v.get("last", 0) < KEEP_DAYS * 86400}
        write_json(path or STATE_FILE, st)
    return st


def refresh(max_age=REFRESH_S, path=None, fetch=None):
    """Look the egress up again when the last try is older than MAX_AGE seconds; returns the current record."""
    st = load(path)
    if time.time() - st.get("tried", 0) < max_age:
        return st
    return record((fetch or lookup)(), path=path)


def _same(a, b):
    x, y = ipaddress.ip_address(a), ipaddress.ip_address(b)
    if x.version != y.version:
        return False
    if x.version == 6:
        return ipaddress.ip_network(f"{x}/64", strict=False) == ipaddress.ip_network(f"{y}/64", strict=False)
    return x == y


def ours(ip, at=None, path=None):
    """True when IP is (in the /64 of) an egress address of this Mac seen within WINDOW_H of AT."""
    ip, at = _norm(ip or ""), at or time.time()
    if not ip:
        return False
    for known, e in load(path)["ips"].items():
        if e.get("first", 0) - WINDOW_H * 3600 <= at <= e.get("last", 0) + WINDOW_H * 3600 and _same(ip, known):
            return True
    return False
