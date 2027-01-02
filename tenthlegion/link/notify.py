# SPDX-License-Identifier: MIT
"""Phone notifications for new AI Legion messages.

One place decides how a new AI Legion chat message reaches each of his devices, per device like WeChat: only the device he is looking at AI Legion on is left out, the
others are notified (Mac App in front, iPhone app in the background → the iPhone gets it).
 1. APNs (link/apns.py) to every device with a push token, once link.apns is configured (the developer account): the
 app's own system push; it takes over by itself the moment the key and a token exist;
 2. Web Push (link/webpush.py) to every subscribed browser / home-screen web app: AI Legion's own system notification
 without a developer account; never while a native phone app is
 paired: its push is APNs only;
 3. the phone app itself (link/appnotice.py), while its free-signed build is kept alive in the background: the message
 goes over the relay, the app shows a local notification and confirms it; `link.notify.local: false` turns it off;
 4. his phone when none of them confirmed it and its app has really been away for a while (link/absence.py: the message
 waits for the app first, and the reason of every iMessage is logged): the bridge, iMessage from this Mac to his own number
 (link.notify.imessage_to in config.local.json), which Apple fans out to his iPhone as a normal banner. TEMPORARY
 fallback only: it does not give the app its own notification, which
 needs the APNs key of the Apple developer account (ledger M0004); once APNs reaches the phone the bridge stays unused.
In front (front): a paired app with fg and its socket alive, or a page (web/presence.py: desktop web, TenthLegion.app,
phone web, the iPhone app's page) tied to its device by paired id / session digest / iPhone UA. Messages close together (one turn) are merged into one notification; machine status lines (scheduler / liveness)
never notify. While he is in a test or an interview (core/examtime.py) nothing goes out: batches wait on disk and
become one notification that lists every one of them once it is over. Every send is read back from chat.db and logged in state/link/notify.jsonl.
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
from datetime import datetime
from pathlib import Path

from core import examtime, i18n, localtz  # interface language (tenthlegion/ is on sys.path wherever link runs)

from . import pushroute
from .appnotice import notice_id
from .webpush import WebPush

log = logging.getLogger("link")

QUIET_S = 8          # a batch goes out once no new message came for this long...
MAX_WAIT_S = 30      #... or this long after its first message
BACK_S = 2           # from the app's socket being up to its hello
ASK_AGAIN_S = 60     # an app that is connected but did not answer is asked again this often before the bridge takes over
RETRY_S, RETRY_MAX_S, GIVE_UP_S = 30, 600, 12 * 3600      # a batch no channel took (the network was away) goes out later
EXAM_LOOK_S = 5      # how often what waits for the end of a test is looked at
EXAM_ROWS, EXAM_CHARS = 30, 900   # its one notification: lines at most, and characters over all of them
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
    """The one-sentence conclusion a reply opens with, as plain text: markdown, links and code marks dropped; a
 line that ends no sentence takes the next part, up to the
 first sentence end (M0176: one line of this matter only, never another conversation's title)."""
    t = re.sub(r"```.*?```", " ", str(text or ""), flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[*_`#>|]+", "", t)
    parts = [p.strip() for p in re.split(r"(?<=[" + _chars("patterns.notify.sentence_end", "!?;") + r"])|\n+", t) if p and p.strip()]
    out = ""
    ends = tuple(_chars("patterns.notify.sentence_end", "!?;").replace("\\", ""))
    for p in parts[:3]:
        if out and (out.endswith(ends) or len(out) + len(p) > cap):
            break
        out += p if not out or out.endswith(tuple(_chars("patterns.notify.joined_end", "!?;:"))) else " " + p
    out = " ".join(out.split()) or " ".join(t.split())
    return out if len(out) <= cap else out[:cap - 1] + "…"


def is_noise(text: str) -> bool:
    return str(text or "").lstrip().startswith(NOISE)


def compose(items: list) -> tuple:
    """Only the current reply belongs in a preview. Conversation ids route taps, never supply display text."""
    if any(i.get("held") for i in items):
        return i18n.t("server.notify.title"), kept(items)
    if len(items) > 1 and any(i.get("parked") for i in items):
        return i18n.t("server.notify.title"), kept(items, "server.push.away")
    first = items[0]
    more = i18n.t("server.push.more", n=len(items) - 1) if len(items) > 1 else ""
    return i18n.t("server.notify.title"), preview(first.get("text")) + more


def kept(items: list, head: str = "") -> str:
    """Every message that waited for the end of a test or an interview, one line each with its time. One a script sent
 (full) stands in no chat: it is never left out and shows its whole text."""
    wide = max(28, min(PREVIEW, EXAM_CHARS // len(items)))
    full = [n for n, i in enumerate(items) if i.get("full")]
    rest = [n for n, i in enumerate(items) if not i.get("full")][:max(0, EXAM_ROWS - len(full))]
    rows = [items[n] for n in sorted(full + rest)]
    out = [i18n.t(head or ("server.push.exam_mixed" if full else "server.push.exam"), n=len(items))]
    for n, i in enumerate(rows, 1):
        at = datetime.fromtimestamp(i["at"], localtz.zone()).strftime("%H:%M ") if i.get("at") else ""
        out.append(f"{n}. {at}{' / '.join(str(i['text']).split(chr(10))) if i.get('full') else preview(i.get('text'), wide)}")
    if len(items) > len(rows):
        out.append(i18n.t("server.push.exam_more", n=len(items) - len(rows)))
    return "\n".join(out)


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
    """Batches new AI Legion messages and sends one notification per batch through APNs or the iMessage bridge."""

    def __init__(self, cfg: dict, base, state_dir: Path, bridge=None, clock=time.monotonic, webpush=None):
        self.cfg = cfg or {}
        self.base = base
        self.bridge = bridge or IMessage(str(self.cfg.get("imessage_to") or ""))
        self.webpush = webpush or WebPush(state_dir, self.cfg.get("webpush_subject"))
        self.enabled = self.cfg.get("enabled", True)
        self.quiet, self.max_wait = float(self.cfg.get("quiet_s", QUIET_S)), float(self.cfg.get("max_wait_s", MAX_WAIT_S))
        self.log_path = Path(state_dir) / "notify.jsonl"
        self.park_path = Path(state_dir) / "notify_parked.json"     # what waits for the phone's app, over a restart
        self.batch, self.first_at, self.last_at = [], 0.0, 0.0
        self.tries, self.hold = 0, 0.0   # sends of this batch that failed, and when the next may start
        self.seen = []
        self.clock = clock
        self.wake = None             # asyncio.Event made in run: Python 3.9 binds it to the loop at creation
        self.sent = []               # last results, for status
        self.absence = getattr(base, "absence", None)
        if self.absence:
            self.absence.on_back = self.app_back
        self.look_at = 0.0           # when what waits for the end of a test is looked at next

    def channel(self) -> str:
        """Which way the next notification goes first: apns (key + a device token), webpush (a subscription), imessage."""
        if not self.base.apns.ready() and any(d.get("push") for d in self.base.store.read()["devices"].values()):
            return "apns"
        if not self.webpush.ready() and not self.native():
            return "webpush"
        if set(self.local_devs()) & self.phone_devs():
            return "app"
        return "imessage" if not self.bridge.ready() else "none"

    def local_on(self) -> bool:
        return self.cfg.get("local", True) is not False

    def local_devs(self) -> list:
        """Devices whose app can show its own notification now (link/appnotice.py)."""
        notice = getattr(self.base, "appnotice", None)
        return notice.able() if notice and self.local_on() else []

    def native(self) -> bool:
        """A native phone app is paired: Web Push is not his route (pushroute.py rule 2)."""
        try:
            return bool(pushroute.native_phones(self.base.store.read()["devices"]))
        except (AttributeError, KeyError, TypeError):
            return False

    def watching(self) -> set:
        """Paired devices he is looking at AI Legion on (app in front and its socket alive)."""
        return set(self.base.foreground & self.base.online)

    async def pages_front(self) -> list:
        """AI Legion pages in front on any device (web/presence.py); unreachable → [] so a notification is never lost."""
        ask = getattr(self.base, "pages_front", None)
        if not ask:
            return []
        try:
            return list(await ask() or [])
        except Exception as e:      # the page server restarting must not hold notifications back
            log.info("notify: presence unreadable: %s", e)
            return []

    def phone_devs(self) -> set:
        try:
            return {d.get("dev") for d in pushroute.native_phones(self.base.store.read()["devices"])}
        except (AttributeError, KeyError, TypeError):
            return set()

    async def front(self) -> dict:
        """Where AI Legion is in front now: paired device ids, browser sessions, and whether that includes his phone. A page
 from before pages named their device (no dev / sess / who) is a phone when its form is, else it holds back only
 the subscriptions that cannot name theirs either."""
        pages = await self.pages_front()
        devs = self.watching() | {p.get("dev") for p in pages if p.get("dev")}
        phones = self.phone_devs()
        phone = bool(devs & phones) or any(str(p.get("who") or "").startswith(("iPhone", "iPad"))
                                           or (p.get("form") == "phone" and not (p.get("dev") or p.get("who")))
                                           for p in pages)
        return {"devs": devs, "sess": {p.get("sess") for p in pages if p.get("sess")}, "phone": phone,
                "legacy": any(not (p.get("dev") or p.get("sess")) for p in pages), "pages": pages}

    @staticmethod
    def sub_is_phone(sub: dict) -> bool:
        return sub.get("form") == "phone" or any(k in str(sub.get("ua") or "") for k in ("iPhone", "iPad"))

    def sub_wanted(self, sub: dict, fr: dict) -> bool:
        """A Web Push subscription is notified unless its own browser (session) shows AI Legion in front, or it is a phone's
 and the phone does; one kept before subscriptions named their session waits while any page is in front."""
        if not sub.get("sess"):
            return not (fr["pages"] or fr["devs"])
        return sub["sess"] not in fr["sess"] and not (fr["phone"] and self.sub_is_phone(sub))

    def add(self, item: dict):
        iid = item.get("id") or ""
        if not self.enabled or (iid and iid in self.seen) or is_noise(item.get("text")):
            return
        if iid:
            self.seen = (self.seen + [iid])[-200:]
        item = {**item, "got": item.get("got") or time.time()}
        now = self.clock()          # which device is in front is decided per device when the batch goes out
        if not self.batch:
            self.first_at = now
        self.batch.append(item)
        self.last_at = now
        if self.wake:
            self.wake.set()

    def due(self) -> bool:
        now = self.clock()
        return bool(self.batch) and now >= self.hold and (now - self.last_at >= self.quiet or now - self.first_at >= self.max_wait)

    def until_due(self, cap: float = 1.0) -> float:
        """Seconds until the waiting batch is due (at most CAP): it goes out at the time it is due, judged with the
 devices in front then, not up to a second later when the device he was reading on may have gone to the background."""
        if not self.batch:
            return cap
        at = max(self.hold, min(self.last_at + self.quiet, self.first_at + self.max_wait))
        return min(cap, max(0.02, at - self.clock()))

    def app_back(self):
        """The phone's app is there again: what waited for it goes out once its hello has said whether he looks at it."""
        if any(i.get("parked") for i in self.batch):
            self.hold = self.clock() + BACK_S
            if self.wake:
                self.wake.set()

    def busy(self) -> bool:
        """A message is on its way: no restart now. What waits for the phone's app is on disk and survives one."""
        return any(not i.get("parked") for i in self.batch)

    def keep_parked(self):
        rows = [i for i in self.batch if i.get("parked") and not i.get("held")]     # held: on disk already (examtime)
        try:
            if rows or self.park_path.exists():
                self.park_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.park_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"texted": self.absence.texted, "items": rows}, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.park_path)
        except OSError as e:
            log.warning("notify: waiting messages not kept on disk: %s", e)

    def restore(self):
        """After a restart: what waited for the phone's app, and when the last iMessage went out."""
        try:
            kept_ = json.loads(self.park_path.read_text(encoding="utf-8"))
            items, self.absence.texted = [dict(i) for i in kept_["items"]], float(kept_["texted"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        if items:
            self.batch, self.first_at = items + self.batch, self.clock()
            self.seen += [i["id"] for i in items if i.get("id")]

    async def gone(self, items: list, phones: set, asked: dict) -> dict:
        """Why the phone's app did not take ITEMS, and `wait`: seconds the bridge still leaves them to it (absence.py)."""
        devices = self.base.store.read()["devices"] if self.absence and self.local_on() else {}
        mine = [d for d in devices.values() if d.get("dev") in phones and d.get("local")]
        if not mine:
            return {"why": "no_app", "wait": 0}
        dev = max(mine, key=lambda d: d.get("last_seen") or 0)["dev"]
        said = (asked.get(dev) or {}).get("why")
        if dev in asked and said not in ("no answer", "relay down", "late"):
            return {"why": "refused", "said": said, "wait": 0}
        if dev in asked:
            self.absence.unanswered(dev)
        wait = self.absence.wait(dev, min(i.get("got") or time.time() for i in items))
        return {**await asyncio.to_thread(self.absence.why, dev), "wait": min(wait, ASK_AGAIN_S) if dev in asked else wait}

    async def park(self, items: list, reason: dict, wait: float) -> dict:
        """ITEMS stay until the app is back (app_back) or the bridge may take them; logged once per message."""
        new = [i for i in items if not i.get("parked")]
        self.batch, self.hold = [{**i, "parked": True} for i in items] + self.batch, self.clock() + wait
        rec = {"at": int(time.time()), "way": "waiting", "ok": True, "ids": [i.get("id") for i in new],
               "conv": items[0].get("conv") or "home", "n": len(items), "body": "", "reason": reason}
        if new:
            self.write(rec)
        await asyncio.to_thread(self.keep_parked)
        return rec

    async def flush(self) -> dict:
        """One notification per device not looking at AI Legion: APNs to each such device with a token, Web Push to each such
 browser (no native phone paired), and the iMessage bridge to his phone when nothing else reached it."""
        items, self.batch = self.batch, []
        if not items:
            return {}
        fr = await self.front()
        front_txt = json.dumps({"devs": sorted(fr["devs"]), "phone": fr["phone"], "pages": fr["pages"]}, ensure_ascii=False)
        phones = self.phone_devs()
        title, text = await asyncio.to_thread(compose, items)
        body = i18n.t("server.notify.body", title=title, text=text)
        conv, pid = items[0].get("conv") or "home", uuid.uuid4().hex[:12]
        out, ways, phone_done, aimed = [], [], fr["phone"], False
        if not self.base.apns.ready():
            only = [d["dev"] for d in self.base.store.read()["devices"].values() if d.get("push")
                    and d["dev"] not in fr["devs"] and not (fr["phone"] and d["dev"] in phones)]
            if only:
                aimed = True
                res = await self.base.push("reply", title, text, only=only, conv=conv)
                out.append({"way": "apns", "res": res})
                if any(r.get("ok") for r in res):
                    ways.append("apns")
                    phone_done = phone_done or any(r.get("ok") and r.get("dev") in phones for r in res)
                else:
                    log.info("notify: apns failed for every device, next channel takes it: %s", res)
        if not self.webpush.ready() and not self.native():
            want = [s for s in self.webpush.subs.read() if self.sub_wanted(s, fr)]
            if want:
                aimed = True
                keep = {s["endpoint"] for s in want}
                res = await self.webpush.push({"title": title, "body": text, "conv": conv, "tag": f"tenthlegion-{conv}",
                                               "n": len(items), "id": pid}, want=lambda s: s.get("endpoint") in keep)
                out.append({"way": "webpush", "res": res})
                if any(r.get("ok") for r in res):
                    ways.append("webpush")
                    phone_done = phone_done or any(r.get("ok") and (self.sub_is_phone(r) or not (r.get("form") or r.get("ua")))
                                                   for r in res)    # a browser of unknown kind may be the phone: as before
                else:
                    log.info("notify: web push reached no device, bridge takes it: %s", res)
        took = {r.get("dev") for o in out if o["way"] == "apns" for r in o["res"] if r.get("ok")}
        near = [d for d in self.local_devs() if d not in fr["devs"] and d not in took and not (d in phones and phone_done)]
        if near:
            res = await self.base.appnotice.send(near, notice_id(items), title, text, conv)
            seen = [r["dev"] for r in res if r.get("why") == "front"]      # opened meanwhile: he is reading it there
            aimed = aimed or len(seen) < len(res)
            out.append({"way": "app", "res": res})
            if any(r["ok"] for r in res):
                ways.append("app")
            phone_done = phone_done or any(r["dev"] in phones and (r["ok"] or r["dev"] in seen) for r in res)
        reason = None
        if not phone_done:          # TEMPORARY fallback until APNs reaches the phone (module docstring, step 4)
            aimed = True
            reason = await self.gone(items, phones, {x["dev"]: x for o in out if o["way"] == "app" for x in o["res"]})
            wait = reason.pop("wait")
            if wait > 0 and not ways:
                return await self.park(items, reason, wait)
            if self.bridge.ready():
                out.append({"way": "none", "missing": self.bridge.ready()})
            else:
                ok, detail = await asyncio.get_running_loop().run_in_executor(None, self.bridge.send, body)
                out.append({"way": "imessage", "ok": ok, "detail": detail})
                if ok:
                    ways.append("imessage")
                    if self.absence:
                        self.absence.texted = time.time()
                elif detail == "{}":    # went out but could not be read back: a second one would double it
                    ways.append("imessage?")
        if not aimed:               # every device he could get it on is the one he is looking at
            return self.record(items, "skipped", True, "in front: " + front_txt)
        detail = json.dumps({"front": {"devs": sorted(fr["devs"]), "phone": fr["phone"]}, "to": out}, ensure_ascii=False)
        if not ways:
            way = "none" if all(o["way"] == "none" for o in out) else (out[-1]["way"] if out else "none")
            return self.record(items, way, False, detail, body, reason=reason)
        way = "imessage" if "imessage" in ways or "imessage?" in ways else ways[0]
        return self.record(items, way, "imessage?" not in ways or len(ways) > 1, detail, body,
                           pid if "webpush" in ways else "", settle="imessage?" in ways, reason=reason)

    def record(self, items, way, ok, detail, body="", pid="", settle=False, reason=None) -> dict:
        rec = {"at": int(time.time()), "way": way, "ok": ok, "ids": [i.get("id") for i in items], **({"push_id": pid} if pid else {}),
               "conv": items[0].get("conv") or "home", "n": len(items), "body": body, "detail": detail[:600],
               **({"reason": reason} if reason else {})}
        self.sent = (self.sent + [rec])[-10:]
        self.again(items, ok or settle or way == "none" or detail == "{}")     # "{}": went out but could not be read back, a second one would double it
        self.write(rec)
        return rec

    def write(self, rec: dict):
        log.info("notify %s ok=%s n=%d %s%s", rec["way"], rec["ok"], rec["n"], json.dumps(rec["reason"]) + " " if rec.get("reason") else "",
                 rec.get("detail", "")[:200])
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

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
        self.restore()
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.until_due())
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                await self.turn()
            except Exception as e:      # a failed send never stops the loop
                log.warning("notify flush: %s", e)

    async def turn(self):
        """One look of the loop: a due batch goes out, or waits on disk while he is in a test or an interview; what waited
 goes out once that is over (after a restart too) and he is not reading AI Legion on his phone."""
        due = self.due()
        if not due and self.clock() < self.look_at:
            return
        self.look_at = self.clock() + EXAM_LOOK_S
        if await asyncio.to_thread(examtime.active):
            if due:
                await self.keep_back()
            return
        inside = {i.get("id") for i in self.batch}
        waiting = [{**i, "held": True} for i in await asyncio.to_thread(examtime.held) if i["id"] not in inside]
        if waiting and self.clock() >= self.hold and not (await self.front())["phone"]:
            if not self.batch:
                self.first_at = self.clock()
            self.batch = waiting + self.batch
            due = True
        if not due:
            return
        ids = [i["id"] for i in self.batch if i.get("held")]
        parked = any(i.get("parked") for i in self.batch)
        await self.flush()
        if parked:
            await asyncio.to_thread(self.keep_parked)
        left = {i.get("id") for i in self.batch}
        if ids and not left & set(ids):         # settled; one no channel took stays on disk and is tried again
            await asyncio.to_thread(examtime.clear, ids)

    async def keep_back(self):
        items, self.batch = self.batch, []
        if (await self.front())["phone"]:       # he is reading it there
            self.record(items, "skipped", True, "in front")
            return
        now = time.time()
        try:
            await asyncio.to_thread(examtime.hold, [{**i, "at": i.get("at") or now} for i in items])
        except OSError as e:
            self.batch, self.hold = items + self.batch, self.clock() + RETRY_S
            log.warning("notify: could not keep %d for the end of the test: %s", len(items), e)
            return
        self.record(items, "held", True, "a test or an interview is on")

    def status(self) -> dict:
        return {"channel": self.channel(), "enabled": self.enabled, "native_paired": self.native(), "bridge_missing": self.bridge.ready(),
                "webpush_subs": self.webpush.subs.public(), "webpush_acks": self.webpush.acks(time.time() - 86400)[-3:],
                "waiting": len(self.batch), "exam": examtime.active(), "held": len(examtime.held()), "last": self.sent[-3:]}
