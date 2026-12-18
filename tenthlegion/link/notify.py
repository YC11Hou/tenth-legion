# SPDX-License-Identifier: MIT
"""Phone notifications for new Tenth Legion messages.

One place decides how a new Tenth Legion chat message reaches his phone while no paired device has the app in front:
 1. APNs (link/apns.py) to every device with a push token, once link.apns is configured (the developer account);
 2. Web Push (link/webpush.py) to every subscribed browser / home-screen web app: Tenth Legion's own system notification
 without a developer account; never while a native phone app is
 paired: its push is APNs only;
 3. only when neither reached a device, the bridge: iMessage from this Mac to his own number
 (link.notify.imessage_to in config.local.json), which Apple fans out to his iPhone as a normal banner.
Nothing goes out while any device has Tenth Legion in front: a paired app (Base fg) or a page (web/presence.py: desktop
web, TenthLegion.app, phone web). Messages close together (one turn) are merged into one notification; machine status lines (scheduler / liveness)
never notify. Every send is read back from chat.db and logged in state/link/notify.jsonl.
"""
import asyncio
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from core import i18n  # interface language (tenthlegion/ is on sys.path wherever link runs)

from . import pushroute
from .webpush import WebPush

log = logging.getLogger("link")

QUIET_S = 8          # a batch goes out once no new message came for this long...
MAX_WAIT_S = 30      #... or this long after its first message
RETRY_S, RETRY_MAX_S, GIVE_UP_S = 30, 600, 12 * 3600      # a batch no channel took (the network was away) goes out later
PREVIEW = 120        # characters of the first one or two sentences
NOISE = ("⏸", "▶️", "▶", "🔁", "➡️", "↪️")   # governor / liveness / backlog status lines, ~140 a day
CHAT_DB = Path.home() / "Library/Messages/chat.db"

# Body stays in argv: AppleScript source read from stdin / -e is decoded as MacRoman and mangles Chinese.
_SCRIPTS = (
    'on run argv\n\ttell application "Messages"\n\t\tsend (item 1 of argv) to (a reference to chat id '
    '("iMessage;-;" & (item 2 of argv)))\n\tend tell\nend run',
    'on run argv\n\ttell application "Messages"\n\t\tset svc to 1st service whose service type = iMessage\n'
    '\t\tsend (item 1 of argv) to participant (item 2 of argv) of svc\n\tend tell\nend run',
)


def _chars(key, plain):
    """Punctuation of every language pack for a character class (pattern KEY), else the ASCII PLAIN."""
    got = i18n.pattern(key)
    return plain if got == "(?!)" else got


def preview(text: str, cap: int = PREVIEW) -> str:
    """The first one or two sentences of a message as plain text (markdown, links and code marks dropped)."""
    t = re.sub(r"```.*?```", " ", str(text or ""), flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[*_`#>|]+", "", t)
    parts = [p.strip() for p in re.split(r"(?<=[" + _chars("patterns.notify.sentence_end", "!?;") + r"])|\n+", t) if p and p.strip()]
    out = ""
    for p in parts[:2]:
        if out and len(out) + len(p) > cap:
            break
        out += p if not out or out.endswith(tuple(_chars("patterns.notify.joined_end", "!?;:"))) else " " + p
    out = " ".join(out.split()) or " ".join(t.split())
    return out if len(out) <= cap else out[:cap - 1] + "…"


def is_noise(text: str) -> bool:
    return str(text or "").lstrip().startswith(NOISE)


def compose(items: list, titles: dict = None) -> tuple:
    """(title, body) of one notification for a batch: who / which conversation, the first message's opening and
 how many more came with it."""
    first = items[0]
    conv = first.get("conv") or "home"
    where = (titles or {}).get(conv) if conv != "home" else None
    more = i18n.t("server.push.more", n=len(items) - 1) if len(items) > 1 else ""
    return (f"Tenth Legion · {where}" if where else "Tenth Legion"), preview(first.get("text")) + more


class IMessage:
    """Send to his own number and read the send back from chat.db (osascript success alone proves nothing)."""

    def __init__(self, to: str, db: Path = CHAT_DB):
        self.to, self.db = to, db

    def ready(self) -> list:
        return [] if self.to else ["link.notify.imessage_to"]

    def max_rowid(self) -> int:
        try:
            con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=3)
            try:
                return con.execute("select max(ROWID) from message").fetchone()[0] or 0
            finally:
                con.close()
        except sqlite3.Error:
            return 0

    def readback(self, after: int, body: str, wait_s: float = 10.0) -> dict:
        """The sent row (is_from_me=1) and Apple's fan-out copy (is_from_me=0) of BODY after ROWID AFTER."""
        found, end = {}, time.time() + wait_s
        while time.time() < end:
            try:
                con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=3)
                try:
                    rows = con.execute("select ROWID, is_from_me, is_sent, is_delivered, error from message "
                                       "where ROWID > ? and (text = ? or (is_from_me = 1 and text is null))",
                                       (after, body)).fetchall()
                finally:
                    con.close()
            except sqlite3.Error as e:
                return {"error": str(e)}
            for rid, me, sent, delivered, err in rows:
                found["sent" if me else "copy"] = {"rowid": rid, "sent": sent, "delivered": delivered, "error": err}
            if "copy" in found or (found.get("sent") or {}).get("error"):
                break
            time.sleep(1)
        return found

    def send(self, body: str) -> tuple:
        """(ok, detail). ok only when chat.db shows the message went out without an error."""
        if not self.to:
            return False, "no link.notify.imessage_to"
        before, errs = self.max_rowid(), []
        for src in _SCRIPTS:
            fd, path = tempfile.mkstemp(suffix=".applescript")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(src)
                p = subprocess.run(["/usr/bin/osascript", path, body, self.to], capture_output=True, text=True,
                                   timeout=45)
            except subprocess.TimeoutExpired:
                errs.append("osascript timeout")
                continue
            finally:
                Path(path).unlink(missing_ok=True)
            if p.returncode == 0:
                rb = self.readback(before, body)
                sent = rb.get("sent") or {}
                ok = bool(rb.get("copy")) or (sent and not sent.get("error"))
                return bool(ok), json.dumps(rb, ensure_ascii=False)
            errs.append((p.stderr or p.stdout).strip()[:200])
        return False, " | ".join(errs)


class Notifier:
    """Batches new Tenth Legion messages and sends one notification per batch through APNs or the iMessage bridge."""

    def __init__(self, cfg: dict, base, state_dir: Path, bridge=None, clock=time.monotonic, webpush=None):
        self.cfg = cfg or {}
        self.base = base
        self.bridge = bridge or IMessage(str(self.cfg.get("imessage_to") or ""))
        self.webpush = webpush or WebPush(state_dir, self.cfg.get("webpush_subject"))
        self.enabled = self.cfg.get("enabled", True)
        self.quiet, self.max_wait = float(self.cfg.get("quiet_s", QUIET_S)), float(self.cfg.get("max_wait_s", MAX_WAIT_S))
        self.log_path = Path(state_dir) / "notify.jsonl"
        self.batch, self.first_at, self.last_at = [], 0.0, 0.0
        self.tries, self.hold = 0, 0.0   # sends of this batch that failed, and when the next may start
        self.seen = []
        self.clock = clock
        self.wake = None             # asyncio.Event made in run: Python 3.9 binds it to the loop at creation
        self.sent = []               # last results, for status

    def channel(self) -> str:
        """Which way the next notification goes first: apns (key + a device token), webpush (a subscription), imessage."""
        if not self.base.apns.ready() and any(d.get("push") for d in self.base.store.read()["devices"].values()):
            return "apns"
        if not self.webpush.ready() and not self.native():
            return "webpush"
        return "imessage" if not self.bridge.ready() else "none"

    def native(self) -> bool:
        """A native phone app is paired: Web Push is not his route (pushroute.py rule 2)."""
        try:
            return bool(pushroute.native_phones(self.base.store.read()["devices"]))
        except (AttributeError, KeyError, TypeError):
            return False

    def watching(self) -> bool:
        """He is looking at Tenth Legion on a paired device (app in front and its socket alive)."""
        return bool(self.base.foreground & self.base.online)

    async def pages_front(self) -> list:
        """Tenth Legion pages in front on any device (web/presence.py); unreachable → [] so a notification is never lost."""
        ask = getattr(self.base, "pages_front", None)
        if not ask:
            return []
        try:
            return list(await ask() or [])
        except Exception as e:      # the page server restarting must not hold notifications back
            log.info("notify: presence unreadable: %s", e)
            return []

    def add(self, item: dict):
        iid = item.get("id") or ""
        if not self.enabled or (iid and iid in self.seen) or is_noise(item.get("text")):
            return
        if iid:
            self.seen = (self.seen + [iid])[-200:]
        if self.watching():
            return
        now = self.clock()
        if not self.batch:
            self.first_at = now
        self.batch.append(item)
        self.last_at = now
        if self.wake:
            self.wake.set()

    def due(self) -> bool:
        now = self.clock()
        return bool(self.batch) and now >= self.hold and (now - self.last_at >= self.quiet or now - self.first_at >= self.max_wait)

    async def flush(self) -> dict:
        items, self.batch = self.batch, []
        if not items:
            return {}
        if self.watching():          # he opened the app while the batch waited: he is reading it there
            return self.record(items, "skipped", True, "app in front")
        pages = await self.pages_front()
        if pages:                    # a Tenth Legion page is in front on some device (desktop web, TenthLegion.app, phone web)
            return self.record(items, "skipped", True, "page in front: " + json.dumps(pages, ensure_ascii=False))
        title, text = compose(items, self.titles())
        body = i18n.t("server.notify.body", title=title, text=text)
        way, conv, pid = self.channel(), items[0].get("conv") or "home", uuid.uuid4().hex[:12]
        if way == "apns":
            res = await self.base.push("reply", title, text, conv=conv)
            if any(r.get("ok") for r in res):
                return self.record(items, "apns", True, json.dumps(res, ensure_ascii=False), body)
            log.info("notify: apns failed for every device, next channel takes it: %s", res)
        if not self.webpush.ready() and not self.native():
            res = await self.webpush.push({"title": title, "body": text, "conv": conv, "tag": f"tenthlegion-{conv}",
                                           "n": len(items), "id": pid})
            if any(r.get("ok") for r in res):
                return self.record(items, "webpush", True, json.dumps(res, ensure_ascii=False), body, pid)
            log.info("notify: web push reached no device, bridge takes it: %s", res)
        if self.bridge.ready():
            return self.record(items, "none", False, "no channel: " + ", ".join(self.bridge.ready()), body)
        ok, detail = await asyncio.get_running_loop().run_in_executor(None, self.bridge.send, body)
        return self.record(items, "imessage", ok, detail, body)

    def titles(self) -> dict:
        try:
            idx = json.loads((Path(self.base.sessions.state_web) / "conversations.json").read_text(encoding="utf-8"))
            return {c.get("id"): c.get("title") for c in idx.get("items", []) if isinstance(c, dict)}
        except (OSError, ValueError, AttributeError):
            return {}

    def record(self, items, way, ok, detail, body="", pid="") -> dict:
        rec = {"at": int(time.time()), "way": way, "ok": ok, "ids": [i.get("id") for i in items], **({"push_id": pid} if pid else {}),
               "conv": items[0].get("conv") or "home", "n": len(items), "body": body, "detail": detail[:600]}
        self.sent = (self.sent + [rec])[-10:]
        self.again(items, ok or way == "none" or detail == "{}")     # "{}": went out but could not be read back, a second one would double it
        log.info("notify %s ok=%s n=%d %s", way, ok, len(items), detail[:200])
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return rec

    def again(self, items, settled):
        """Put a batch that reached no device back in front, with a growing pause, until it is twelve hours old."""
        now = self.clock()
        if settled or now - self.first_at > GIVE_UP_S:
            self.tries, self.hold = 0, 0.0
            if self.batch:
                self.first_at = now
            return
        self.batch, self.tries = items + self.batch, self.tries + 1
        self.hold = now + min(RETRY_MAX_S, RETRY_S * 2 ** (self.tries - 1))

    async def run(self):
        self.wake = asyncio.Event()
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            if self.due():
                try:
                    await self.flush()
                except Exception as e:      # a failed send never stops the loop
                    log.warning("notify flush: %s", e)

    def status(self) -> dict:
        return {"channel": self.channel(), "enabled": self.enabled, "native_paired": self.native(), "bridge_missing": self.bridge.ready(),
                "webpush_subs": self.webpush.subs.public(), "webpush_acks": self.webpush.acks(time.time() - 86400)[-3:],
                "waiting": len(self.batch), "last": self.sent[-3:]}
