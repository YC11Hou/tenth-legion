# SPDX-License-Identifier: MIT
"""The iPhone app's own notifications without APNs: the Base hands a message to the app over the relay socket it
keeps open in the background (web/iosapp/KeepAlive.swift, only in the free-signed build), the app shows it as a local
notification and answers `notified` once Notification Center lists it (PROTOCOL.md 6.1).

1. send: one `notify` per device, then a wait of ACK_S for the answer. Only `shown` counts as delivered, so the
 iMessage goes out for everything else: app gone, suspended, notifications refused, answer lost.
2. No doubles: the app shows nothing after `until` (SHOW_S, well before the wait ends), and one message keeps one id,
 which replaces an earlier notification of the same id instead of adding a second.
3. alive: what the app reports about its life in the background (seconds, battery, CPU, locked) goes to
 state/link/keepalive.jsonl; `python3 tenthlegion/link/appnotice.py` prints one line per stay in the background.
Python 3.9 compatible.
"""
import asyncio
import hashlib
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("link")

SHOW_S = 8           # the app may still show it this long after it was sent...
ACK_S = 12           #... and the Base waits this long for the answer before the next channel takes it
LOG_CAP = 4 << 20    # keepalive.jsonl: past this size the older half goes
FIELDS = ("what", "at", "bg", "bat", "chg", "low", "cpu", "locked", "on", "lost", "pid", "err", "id", "shown", "why")


def notice_id(items: list) -> str:
    """The same for every try of one batch, so the app never lists it twice."""
    return "n-" + hashlib.sha256("|".join(str(i.get("id") or i.get("text")) for i in items).encode()).hexdigest()[:16]


class AppNotice:
    def __init__(self, base, root: Path, show_s: float = SHOW_S, ack_s: float = ACK_S):
        self.base, self.path = base, Path(root) / "keepalive.jsonl"
        self.show_s, self.ack_s = show_s, ack_s
        self.waiting = {}            # (dev, id) -> Future of the app's answer

    def able(self) -> list:
        """Devices whose build shows its own notifications and whose socket is up."""
        return [d["dev"] for d in self.base.store.read()["devices"].values() if d.get("local") and d["dev"] in self.base.online]

    async def send(self, devs: list, nid: str, title: str, body: str, conv: str) -> list:
        return list(await asyncio.gather(*(self.one(d, nid, title, body, conv) for d in devs)))

    async def one(self, dev: str, nid: str, title: str, body: str, conv: str) -> dict:
        key, t0 = (dev, nid), time.time()
        fut = self.waiting[key] = asyncio.get_running_loop().create_future()
        try:
            if not await self.base.to_device(dev, {"op": "notify", "id": nid, "title": title, "body": body, "conv": conv,
                                                   "until": t0 + self.show_s}):
                return {"dev": dev, "ok": False, "why": "relay down"}
            p = await asyncio.wait_for(fut, self.ack_s)
        except asyncio.TimeoutError:
            return {"dev": dev, "ok": False, "why": "no answer"}
        finally:
            self.waiting.pop(key, None)
        out = {"dev": dev, "ok": p.get("shown") is True, "ms": int((time.time() - t0) * 1000)}
        out.update({k: p[k] for k in ("why", "bg", "locked", "bat") if p.get(k) not in (None, "")})
        return out

    def notified(self, dev: str, p: dict):
        self.base.absence.heard(dev)
        self.note(dev, {**p, "what": "notified"})
        fut = self.waiting.get((dev, str(p.get("id"))))
        if fut is None:
            log.warning("notify: answer of %s for %s came after the wait: shown=%s", dev, p.get("id"), p.get("shown"))
        elif not fut.done():
            fut.set_result(p)

    def alive(self, dev: str, p: dict):
        if p.get("what") != "leave":        # sent 5 s late, maybe after the next `enter`
            self.base.absence.heard(dev, str(p.get("what")))
        self.note(dev, p)

    def note(self, dev: str, p: dict):
        row = {"t": round(time.time(), 1), "dev": dev, **{k: p[k] for k in FIELDS if k in p}}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > LOG_CAP:
                rows = self.path.read_text(encoding="utf-8").splitlines(True)
                self.path.write_text("".join(rows[len(rows) // 2:]), encoding="utf-8")
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            log.warning("keepalive log: %s", e)


def stays(rows: list) -> list:
    """One dict per stay in the background: start, seconds the app was last heard from, battery used, CPU, notices.
 `back`: he opened the app again, so the time is how long he was away, not how long the app lasted."""
    out, cur = [], {}
    for r in sorted(rows, key=lambda r: r.get("at") or r["t"]):     # `leave` is sent 5 s late, often after the next `enter`
        dev = r.get("dev")
        c = cur.get(dev)
        if r.get("what") == "enter" or c is None or c["pid"] != r.get("pid"):
            if r.get("what") == "leave":        # opened again in a new process: nothing known of this stay
                cur.pop(dev, None)
                continue
            c = cur[dev] = {"dev": dev, "start": r["t"] - (r.get("bg") or 0), "pid": r.get("pid"), "on": bool(r.get("on")),
                            "secs": 0, "bat0": r.get("bat"), "cpu0": r.get("cpu") or 0, "chg": False, "lost": 0,
                            "shown": 0, "failed": 0, "last_shown": None, "back": False, "closed": False}
            out.append(c)
        c["secs"], c["bat"], c["cpu"] = r.get("bg") or c["secs"], r.get("bat"), r.get("cpu") or 0
        c["chg"], c["lost"] = c["chg"] or bool(r.get("chg")), max(c["lost"], r.get("lost") or 0)
        if r.get("what") == "notified":
            c["shown" if r.get("shown") else "failed"] += 1
            if r.get("shown"):
                c["last_shown"] = r.get("bg")
        c["closed"] = c["closed"] or r.get("what") == "term"
        if r.get("what") == "leave":
            c["back"] = True
            cur.pop(dev, None)
    return out


def main() -> int:
    if str(Path(__file__).resolve().parents[1]) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core import home, localtz      # not link.store: its vendored crypto loads only in Python 3.9
    path = Path(os.environ.get("TENTHLEGION_LINK_DIR") or home.own_state("link")) / "keepalive.jsonl"
    try:
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError) as e:
        print(f"no record yet: {e}")
        return 1
    for s in stays(rows):
        at = datetime.fromtimestamp(s["start"], localtz.zone()).strftime("%m-%d %H:%M %Z")
        print(f"{at}  dev={s['dev']}  keepalive={'on' if s['on'] else 'off'}  alive {s['secs'] / 60:.1f} min"
              f"{' (he came back)' if s['back'] else ' (closed)' if s['closed'] else ''}  battery {s['bat0']}% -> {s.get('bat')}%"
              f"{' (charged)' if s['chg'] else ''}  cpu {s.get('cpu', 0) - s['cpu0']:.1f} s  audio restarts {s['lost']}"
              f"  shown {s['shown']}, not shown {s['failed']}"
              f"{'' if s['last_shown'] is None else ', last shown %.1f min in' % (s['last_shown'] / 60)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
