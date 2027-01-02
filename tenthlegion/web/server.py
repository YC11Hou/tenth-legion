# SPDX-License-Identifier: MIT
"""AI Legion web page: an HTTP adapter over the same services the CLI and Discord use.

 /api/timeline/* -> skills/timeline/tl_service.py (views, button actions, typed shorthand)
 /api/prefs -> skills/preferences/pref_service.py
 /api/projects -> dispatch/registry.py: the routing table (routing overview), shown on the memory page
 /api/heartbeat -> core/hb_report.py: the newest heartbeat round as report cards, read-only (Heartbeat tab)
 /api/initiative -> initiative/dashboard.py: free-time work now and before, its quota decisions, its latest two days of reports (Initiative view)
 /api/chat/commands -> web/commands.py: the slash commands Discord registers (built-ins + skills), for the palette
 /api/chat -> the shared AI Legion conversation (this page is a chat channel like Discord, see channels/web_page.py);
 /api/chat/upload saves attachments into state/media/<date>/, /api/media/<date>/<file> serves them,
 /api/chat/voice/live streams a held-to-talk recording to Doubao and its words back (voice.dictate)
 /api/voice/* -> voicechat/siri.py: /say answers the the wake phrase Shortcut, /shortcut downloads it to install on the phone;
 /meter streams the Mac ear's phase and mic level to the voice window (voicemeter.py)
 /api/jobs -> the chat's task panel: every dispatched agent from dispatch's own records (jobs.py), /api/jobs/<id>
 one job in full (task, progress or result, trace), /api/jobs/<id>/tty its raw terminal bytes,
 POST /api/jobs/<id>/answer the user's yes / no to an agent's permission dialog (dispatch/approval.py)
 /api/events -> server-sent events: new chat messages, live turn progress, dispatched jobs' live traces (jobs.py),
 the task panel when it changes, "the Timeline note changed", "a new heartbeat report"
 /api/incognito -> incognito.py: a chat that leaves nothing behind (own claude process, memory only, never chat.jsonl);
 POST opens a room, POST /<id> says, GET /<id>?v= long-polls, POST /end closes (also by sendBeacon)
 /api/route -> reroute a message the intent router (core/router.py) dispatched: same as `/reroute <id> <target>`
 /api/auth/* -> passkey login (auth.py); everything else under /api needs the session cookie

Runs inside the AI Legion process on 127.0.0.1 (aiohttp, its own thread and event loop); Tailscale Funnel
publishes it over HTTPS. Blocking work (osascript, file locks) runs in the default thread pool.
"""
from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import logging
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import web

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
WORKSPACE = TENTHLEGION.parent
for sub in ("skills/timeline", "skills/preferences", "tenthlegion/dispatch"):
    sys.path.insert(0, str(WORKSPACE / sub))
if str(TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(TENTHLEGION))
import pref_service   # noqa: E402
import dispatch       # noqa: E402 (the dispatch records behind the panel)
import registry       # noqa: E402 (the project routing table)
import notes_store    # noqa: E402
import tl_service     # noqa: E402

from core import home as jvhome  # noqa: E402 (the data root)
from core import hb_report  # noqa: E402 (also puts tenthlegion/initiative on sys.path)
from core import veil       # noqa: E402 
from core import secretgate  # noqa: E402 (passwords typed here are vaulted before chat.jsonl)
from core import chatai, convs      # noqa: E402 (the conversation index: recent chats)
from core import localtz    # noqa: E402 
from core import endpoints  # noqa: E402 (device endpoints: which device a message came from, where his phone is)
from core import owner      # noqa: E402 (the owner's name / address for user-visible strings, config `owner`)
from core import i18n       # noqa: E402 (interface language, config `language`: <meta jv-lang> for the page)
from core import features   # noqa: E402 (one-tap switches of heavy features in Settings: /api/features)
from core import timelimit  # noqa: E402
import dashboard as initiative_dashboard  # noqa: E402
from core.config import HEARTBEAT_REPORT_FILE, read_json  # noqa: E402

from auth import Auth, digest  # noqa: E402
import funnel         # noqa: E402
import tunnel         # noqa: E402 (upload side door: a free Cloudflare Quick Tunnel, README 4.2.14)
import firstpage      # noqa: E402 (a PDF's first page as a small picture)
import lean           # noqa: E402 (small image copies, file pieces, changed panel rows only)
import preview        # noqa: E402 (file cards: info and the signed link that opens a PDF in the system viewer)
import crashlog       # noqa: E402 (the native apps' crash / abnormal-exit reports: /api/client/crash)
from agentlog import AgentLog, live as live_agents  # noqa: E402
from presence import Presence  # noqa: E402 (pages in front: phone notifications wait, tenthlegion/link/notify.py)
from link import webpush       # noqa: E402 
import commands       # noqa: E402
import exectrace      # noqa: E402
from jobs import JobTraces  # noqa: E402
import voice           # noqa: E402 (hold to talk: voice.dictate; the call's Whisper: voice.VoiceWorker)
from voice import VoiceWorker  # noqa: E402
from voicechat import siri  # noqa: E402 (Hey Siri: the Shortcut's token)
import webindex       # noqa: E402 (index.html ready to send)
import call as phone_call  # noqa: E402 (the phone call: /api/voice/call)
import ai             # noqa: E402 (ai.service: who processes his messages)
import ai_api         # noqa: E402 (which AI runs AI Legion: /api/ai)
import report_api     # noqa: E402 ("Report this reply": /api/report)
import onboard_api    # noqa: E402 (first-run setup: /setup, /api/onboard)
import overseer_api   # noqa: E402 (the ledger panel: /api/overseer)
import modules_api    # noqa: E402 (the user's own modules: /api/modules, core/modules.py)
from voicemeter import VoiceMeter  # noqa: E402 (the voice window's live orb: /api/voice/meter)
from incognito import POLL_S as INCOGNITO_POLL_S, Incognito  # noqa: E402 (the incognito chat: /api/incognito)

log = logging.getLogger("tenthlegion.web")
TZ = localtz.STORE   # record clock: chat.jsonl stamps, media/<date>/ folders, the Initiative ledger; human-facing times read localtz
STATIC = HERE / "static"
COOKIE = "jv_session"
API_VERSION = 1                         # bumped when an older app (its bundled pages) could no longer work with this Base
CHAT_KEEP = 400
CONV_KEEP = 2000                        # messages one conversation log keeps (core/convs.py)
MEDIA = jvhome.state("media")   # where Discord attachments go too
MAX_UPLOAD = 20 * 1024 * 1024
MAX_ERROR = 64 << 10        # bytes of one page error report
SYNC_STEPS, BRIEF_STEPS = 6, 12     # steps per linked job in a catch-up / in a phone's history page (jobs.views_for)
MEDIA_FILE = re.compile(r"^/api/media/([^/]+)/([^/]+)$")   # a file itself (not /info): what a signed link may open
HASHED = re.compile(r"(rich|ini)-[0-9a-f]{12}\.(?!html?$|svg$)[a-z0-9]+")   # named after its content (core/rich.py, initiative/reports.py); a page's CSP may change


def link_gone():
    """The page a signed file link shows once it has expired."""
    return ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>{title}</title><body style="font:16px -apple-system,sans-serif;text-align:center;padding:30vh 16px 0">'
            '{body}</body>').format(title=i18n.t("server.web.link_gone_title"), body=i18n.t("server.web.link_gone_body"))


SANDBOX_CSP = "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms"   # = rich.js iframe sandbox
BURST_S = 1.5                           # fragments, files and bursts keep their full merge window
COMPLETE_S = 0.25                        # a standalone sentence still admits a quick correction


def burst_delay(messages):
    if len(messages) == 1 and not messages[0]["attachments"]:
        text = messages[0]["text"]
        if messages[0].get("timed"):        # seconds count: what he adds joins the running turn
            return min(COMPLETE_S, BURST_S)
        if text.endswith(("?", "!", ".", "\u3002", "\uff01", "\uff1f")) and not text.endswith(".."):
            return min(COMPLETE_S, BURST_S)
    return BURST_S
WEEK_LIST_SEC = 60                      # the week's Timeline note is looked up among all notes at least this often
TAIL_SENDER = i18n.t("server.timeline_watch.sender")   # must equal core.timeline_watch.SENDER (the chat prompt keys on it)
from exectrace import TRACE_KEEP, LIVE_KEEP, TEXT_KEEP, TEXT_LIVE  # noqa: E402,F401 (trace caps, see exectrace.py)
DELTA_EVERY = 0.2                       # streamed thinking / reply text is pushed to pages at most this often
BG_SAVE_S = 2.0                         # a background subagent's steps reach chat.jsonl at most this often (pages: at once)
RECHECK_S = 900                         # a lane starting again this soon without having ended is its own held reply's retry
BG_MAX_S = 3 * 3600                     # a background subagent silent this long is taken as gone (process dropped)
CHAT_PAGE = 120                         # messages GET /api/chat returns at most


def items_after(items, after):
    """The messages after the one with id AFTER (the log is append-only, so its order is the sequence), or None when
 AFTER is not among them (older than the log keeps): the caller sends a fresh page instead."""
    for i in range(len(items) - 1, -1, -1):
        if items[i].get("id") == after:
            return items[i + 1:]
    return None
POSTS_KEPT = 200                        # recent client message ids remembered, so a retried send is not delivered twice
UPLOAD_ID = re.compile(r"[0-9a-z]{8,40}")   # client-made id of one chunked upload
PARTS_KEPT_S = 86400                    # an upload abandoned half way is swept after this long
UPLOADS_KEPT = 200                      # finished chunked uploads remembered, so a lost last answer is answered again
REPEAT_S = 30                           # the same words again within this time are a second tap, not a second message
SQUEEZE = (".js", ".css", ".svg", ".html", ".webmanifest", ".json")   # static text worth gzipping


def tailscale_host() -> str:
    """This Mac's MagicDNS name (the Funnel host), e.g. mac.tailnet.ts.net."""
    for exe in ("tailscale", "/opt/homebrew/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=10).stdout
            return json.loads(out)["Self"]["DNSName"].rstrip(".")
        except Exception:
            continue
    return ""


DISK = "disk"    # ChatLog.lines version of a line read back from the file


# One ordered stream for conversation logs, their mirror and the index. Shutdown drains it.
_CHAT_IO = ThreadPoolExecutor(1, thread_name_prefix="web-chat-disk")
SECRET_SWEEP_S = 300            # chat records checked for known secrets this often (core.secretgate)


def _mark(raw) -> bytes:
    return hashlib.blake2b(raw.encode("utf-8", "surrogatepass"), digest_size=16).digest()


def _pack(line) -> bytes:
    return zlib.compress(line.encode("utf-8", "surrogatepass"), 1)


class ChatLog:
    """One conversation's messages (state/web/conv/<id>.jsonl): what was typed, replies to it, dispatch reports. New ones
 are appended; the file is rewritten only when an item changed in place (save) or past KEEP + KEEP / 4 (trimmed to
 KEEP). MIRROR: the chat.jsonl log of every conversation's newest CHAT_KEEP items (core/convs.py), fed the same item
 objects. ON_ADD: called with each new item (the conversation index moves it up, see WebApp.conv_added)."""

    def __init__(self, path: Path, keep=CHAT_KEEP, mirror=None, conv=None, on_add=None):
        self.path, self.keep, self.mirror, self.conv, self.on_add = path, keep, mirror, conv, on_add
        self.lock = threading.Lock()        # self.items
        self.added = self.written = 0
        self.lines = {}     # id -> (version, mark of the item, its disk line packed): whole texts here were 73 MB (M0007, 2026-12-29)
        self.pending = None
        self.rewriting = False
        self.repair = False
        try:
            lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            lines = []
        self.items = [json.loads(l) for l in lines]
        for x, l in zip(self.items, lines):     # what is on disk already: a rewrite keeps it, no veil pass (1.7 s on 2 MB)
            if json.dumps(x, ensure_ascii=False) == l:
                self.lines[x.get("id")] = (DISK, _mark(l), _pack(l))
        if mirror is not None:
            mirror.adopt(self.items)

    def add(self, role, text, **extra) -> dict:
        item = {"id": uuid.uuid4().hex[:12], "role": role, "text": text, "ts": datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S"),
                **({"conv": self.conv} if self.conv else {}), **{k: v for k, v in extra.items() if v}}
        self.push(item)
        if self.mirror is not None:
            self.mirror.push(item)
        if self.on_add:
            self._wait(_CHAT_IO.submit(self._notify, item))
        return item

    def _notify(self, item):
        try:
            self.on_add(item)
        except Exception:
            log.exception("conversation index update failed")

    @staticmethod
    def _wait(future):
        """Off the loop, wait for the write; on the loop or on the writer thread itself (a deadlock) never."""
        if threading.current_thread().name.startswith("web-chat-disk"):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            future.result()

    def push(self, item):
        """Publish in memory immediately. Serialize every disk operation outside the loop."""
        with self.lock:
            self.items.append(item)
            self.added += 1
            trim = len(self.items) > self.keep + self.keep // 4
            if trim:
                self.items = self.items[-self.keep:]
            self.pending = future = _CHAT_IO.submit(self._persist, self.added, item, trim)
        self._wait(future)

    def _persist(self, seq, item, trim):
        if seq <= self.written:
            return  # A queued rewrite already included this append.
        try:
            if trim or self.repair:
                self._write()
                return
            line = self.line(item, *self.codec())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self.written = seq
        except Exception:
            self.repair = True
            log.exception("chat log append failed, rebuilding from memory: %s", self.path)
            self._write()

    @staticmethod
    def codec():
        """(version, encode) for lines on disk: the veil codebook while it is loaded (codes on disk, plain in memory)."""
        try:
            from core import veil
        except ImportError:
            return None, None
        b = veil.book()
        return ((id(b), veil._book_mtime), veil.text) if b is not None else (None, None)

    def line(self, x, ver, enc):
        """X as its line on disk; the veil runs once per (codebook version, item content), not on every rewrite."""
        raw = json.dumps(x, ensure_ascii=False)
        hit, mark = self.lines.get(x.get("id")), _mark(raw)
        if hit and hit[0] in (ver, DISK) and hit[1] == mark:
            return zlib.decompress(hit[2]).decode("utf-8", "surrogatepass")
        out = enc(raw) if enc else raw
        self.lines[x.get("id")] = (ver, mark, _pack(out))
        return out

    def rewrite(self):
        with self.lock:
            if not self.rewriting:
                self.rewriting = True
                self.pending = _CHAT_IO.submit(self._rewrite)
            future = self.pending
        self._wait(future)

    def _rewrite(self):
        with self.lock:
            self.rewriting = False
        self._write()

    def flush(self):
        if self.pending is not None:
            self.pending.result()

    async def stored(self):
        future = self.pending
        if future is not None:
            if future.done() and future.exception() is not None:
                self.rewrite()
                future = self.pending
            await asyncio.shield(asyncio.wrap_future(future))

    def _write(self):
        with self.lock:
            snap, seq = list(self.items), self.added
        self.repair = True
        ver, enc = self.codec()
        while True:
            try:
                body = [self.line(x, ver, enc) for x in snap]
                break
            except RuntimeError:
                time.sleep(0.01)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(l + "\n" for l in body), encoding="utf-8")
        os.replace(tmp, self.path)
        self.written, self.repair = seq, False
        keep = {x.get("id") for x in snap}
        for k in [k for k in self.lines if k not in keep]:
            self.lines.pop(k, None)

    def scrub_secrets(self, store=None):
        """Known secrets (core.secretgate) out of the items in memory, then the file rewritten from them; writer thread only."""
        found = set()
        with self.lock:
            for x in self.items:
                found |= secretgate.scrub_obj(x, store)[1]
        self._write()
        return found

    def recode(self, stamp):
        """Phrases the codebook gained since this log's lines were written, coded from memory: the cached disk lines
 dropped so every line is coded again, then the file rewritten (sealed first); writer thread only."""
        try:
            data = self.path.read_bytes()
        except OSError:
            return "missing"
        b = veil.load()
        if b is None or not veil.patches(data, b):
            return "clean"
        veil.seal_copy(self.path, stamp, data)
        with self.lock:
            self.lines.clear()
        self._write()
        return "coded"

    def unveil(self, rows, stamp):
        """Queued veil reversals (core/veil.py unveil) in this log: memory first, then the file rewritten from it, so a
 later rewrite never writes the old codes back; writer thread only. Returns the rows with their verdicts."""
        out, b = [], veil.load()
        with self.lock:
            try:
                data = self.path.read_bytes()
            except OSError:
                return [{**r, "verdict": "missing"} for r in rows]
            new, fresh = bytearray(data), {}
            for r in rows:
                off, old, put = int(r["off"]), r["old"].encode(), r["new"].encode()
                why = veil.check_row(data, off, old, put, b) if b is not None else "no-codebook"
                if not why:
                    new[off:off + len(old)] = put
                    a, z = data.rfind(b"\n", 0, off) + 1, data.find(b"\n", off)
                    fresh[(a, z if z >= 0 else len(data))] = None
                out.append({**r, "verdict": why or "done"})
            if not fresh:
                return out
            veil.seal_copy(self.path, stamp, data)
            by_id = {}
            for a, z in fresh:
                try:
                    x = json.loads(bytes(new[a:z]).decode("utf-8"))
                except ValueError:
                    continue
                by_id[x.get("id")] = x
            self.items = [by_id.get(x.get("id"), x) for x in self.items]
            for k in by_id:
                self.lines.pop(k, None)
        if self.mirror is not None:
            self.mirror.adopt(list(by_id.values()))
            self.mirror._write()
        self._write()
        return out

    def adopt(self, items):
        """Items loaded from a conversation log replace their copies here, so a change in place reaches both files."""
        by_id = {x.get("id"): x for x in items}
        with self.lock:
            self.items = [by_id.get(x.get("id"), x) for x in self.items]

    def save(self):
        """Write the items as they are now (an item's trace changed in place: a background subagent's steps)."""
        self.rewrite()
        if self.mirror is not None:
            self.mirror.save()

    def settle_background(self, ids=None):
        """Background subagents left running in stored traces (service restarted, process dropped) read as interrupted."""
        hit = False
        for m in self.items:
            for x in ((m.get("trace") or {}).get("steps") or []) if ids is None or m["id"] in ids else []:
                if x.get("bg") and x.get("state") == "run":
                    x.update(state="err", out="Interrupted")
                    hit = True
        if hit:
            self.save()
        return hit


def said_how(how):
    """How the words came into the box, as the page saw it (voice.js source): "hold:<recording>" or "keys:<kinds of input>".
 For the log only: a spoken command is told from a typed one there."""
    how = str(how or "")
    return how if re.fullmatch(r"(?:hold|keys):[\w,:-]{0,90}", how, re.ASCII) else ""


class Room:
    """One conversation as the page sees it (core/convs.py): its log, its live turn card, its burst of typed messages,
 the background subagents still reporting into its replies. The main conversation is `home`; WebApp forwards its old
 single-chat attributes (turn, chat, progress, post_reply...) to that one, so the main chat behaves as before."""

    def __init__(self, app, conv, chat):
        self.app, self.conv, self.chat = app, conv, chat
        self.turn = None                # the running AI Legion turn: an exectrace.new trace; see progress
        self.turn_lock = threading.Lock()
        self.done_trace = None          # trace of the turn that just ended, attached to the reply that follows
        self.lanes = set()              # lanes with a turn in the live card ("main", "spare1"...), see progress
        self.turn_seen = 0.0            # last event folded into the live card, see progress (recheck)
        self.done_turn = None           #... and its live form, kept while its background subagents still run
        self.bg = {}                    # step id of a background subagent (or a step under it) -> its reply's item id
        self.bg_turns = {}              # that item id -> {"turn": live trace, "secs": turn length, "seen": last event}
        self.bg_save_due = False
        self.burst, self.burst_timer = [], None
        self.deltas, self.delta_due = {}, False
        self.titled = conv == convs.HOME   # a naming call is running for this conversation, see conv_added

    SHARED = ("loop", "jobs", "cfg", "media_path", "media_kind")

    def __getattr__(self, name):
        if name not in Room.SHARED:
            raise AttributeError(name)
        return getattr(self.app, name)     # the app's plumbing every room shares

    @property
    def chat_id(self):
        """The chat id its messages carry: "web" for the main conversation (as before), else the conversation id."""
        return "web" if self.conv == convs.HOME else self.conv

    def publish(self, event):
        self.app.publish({**event, "conv": self.conv})

    def prepare_chat(self, text, atts):
        files = [(self.media_path(a["id"]), str(a.get("name") or "")[:120]) for a in atts]
        text = secretgate.inbound(text, self.conv)
        return text, files, bool(timelimit.seconds(text))

    def post_chat(self, text, atts=(), cid="", origin=None, *, prepared=None):
        """Show the message at once; deliver it to AI Legion now if a turn is running (it is folded into that turn) or it
 is a command, else after a short delay so a quick burst of messages becomes one prompt. CID: the page outbox's id,
 stored on the item so its pending bubble is matched and a resend is known after a restart. ORIGIN: the device it
 was typed on and where his phone was then (WebApp.origin_of), read by core/chat.py envelope. Loop thread only."""
        text, files, timed = prepared if prepared is not None else self.prepare_chat(text, atts)
        busy = self.turn is not None
        shown = [{"url": f"/api/media/{p.parent.name}/{p.name}", "name": n or p.name, "kind": self.media_kind(p.name)} for p, n in files]
        item = self.chat.add("user", text, atts=shown, inserted=busy, cid=cid)
        self.publish({"type": "chat", "item": item})
        msg = {"channel": "web", "chat_id": self.chat_id, "conv": self.conv, "session_key": None, "message_id": item["id"],
               "sender_id": "web", "sender": owner.sender("web"), "date": time.time(), "text": text, "quoted": None,
               "attachments": [{"kind": self.media_kind(p.name), "ref": str(p), "name": n or p.name} for p, n in files]}
        if timed:
            msg["timed"] = True
        if origin:
            msg.update(origin)
        if busy or text.startswith("/") or not self.loop:
            self.flush_burst()
            self.deliver(msg)
        else:
            self.burst.append(msg)
            if self.burst_timer:
                self.burst_timer.cancel()
            self.burst_timer = self.loop.call_later(burst_delay(self.burst), self.flush_burst)
        return item

    def flush_burst(self):
        if self.burst_timer:
            self.burst_timer.cancel()
            self.burst_timer = None
        msgs, self.burst = self.burst, []
        if msgs:
            self.deliver({**msgs[-1], "date": msgs[0]["date"], "text": "\n\n".join(m["text"] for m in msgs if m["text"]),
                          "attachments": [a for m in msgs for a in m["attachments"]]})

    def deliver(self, msg):
        if self.app.on_message:
            self.app.on_message({**msg, "chat_id": self.chat_id, "conv": self.conv})

    def post_said(self, text):
        """What the user said to AI Legion by voice (channels.voice_channel), shown as the user's own message marked as voice."""
        item = self.chat.add("user", secretgate.inbound(text, self.conv, remember=False), voice=True)
        self.publish({"type": "chat", "item": item})

    def post_reply(self, text, rich=None, source=None, voice=False, nopush=False):
        """A AI Legion message; the reply that ends a turn carries that turn's trace (any thread). RICH lists its media
 (core.rich, rendered by static/js/rich.js); TEXT then holds `![caption](rich:N)` placeholders. VOICE: said in
 a voice turn, marked 'voice'; it never takes a typed turn's trace. NOPUSH: no device notification."""
        trace = turn = None
        if not voice and not nopush:
            with self.turn_lock:
                trace, self.done_trace = self.done_trace, None
                turn, self.done_turn = self.done_turn, None
        if trace and trace["steps"] and trace["steps"][-1]["kind"] == "text" and not trace["steps"][-1].get("parent") \
                and (source or text).strip().startswith(trace["steps"][-1]["text"][:200]):
            gone = trace["steps"].pop()   # the final assistant text is the reply itself
            if gone.get("t") is not None:
                trace["mind"] = gone["t"]   # when the answer began: "thought for N s" counts up to it, as ChatGPT does
            if turn:
                turn["steps"] = [x for x in turn["steps"] if x["id"] != gone["id"]]
        item = self.chat.add("tenthlegion", text, trace=trace, rich=rich, voice=voice, nopush=nopush)
        if turn and trace:
            with self.turn_lock:
                self._hold_bg(item, turn)
        self.publish({"type": "chat", "item": item})

    def post_report(self, text, job, rich=None, source=None, voice=False):
        """A finished dispatch job's report (dispatch watcher thread): carries that job's own trace, not AI Legion's. RICH:
 the report files it attaches (core.rich media, TEXT then holds their placeholders), as post_reply."""
        head, trace = self.jobs.final(job["id"])
        item = self.chat.add("tenthlegion", text, trace=trace if trace and trace["steps"] else None, job=head, voice=voice,
                             rich=rich)
        self.publish({"type": "chat", "item": item})

    def post_route(self, text, rec, options, voice=False):
        """The router's notice (core.router): where a message went, with reroute buttons (POST /api/route)."""
        try:
            every = [p["name"] for p in registry.projects()]
        except Exception:
            every = []
        route = {"id": rec["id"], "options": options, "all": every,
                 "hops": [{k: h.get(k) for k in ("project", "job", "seq", "mode")} for h in rec["hops"]]}
        item = self.chat.add("tenthlegion", text, route=route, voice=voice)
        self.publish({"type": "chat", "item": item})

    def turn_alive(self):
        """The worker's typing tick: a turn running without a start event (e.g. it began on Discord) still shows."""
        if self.turn is None:
            self.progress({"type": "start"})

    def progress(self, ev):
        """Fold one channels.base.Channel.progress event into the live turn and push the change to every open page.
 A spare lane's events carry "lane" (core/chat.py Brain.own_ids): they share the one live card with the main
 turn, never reset or end it, and its reply takes only its own steps (a spare start wiped the main card).
 A lane that starts again without having ended is a reply check (core/chat.py check_*) handing its held answer
 back for a rewrite: the card goes on and the page is told "recheck", the text on screen stays."""
        kind, lane = ev.get("type"), ev.get("lane") or "main"
        with self.turn_lock:
            seen, self.turn_seen = self.turn_seen, time.time()
            if kind != "delta":
                self._flush_deltas()       # keep streamed text ahead of whatever comes next
            if kind != "end" and self._fold_bg(ev):
                return
            if kind == "end" and self.turn is not None and self.lanes - {lane}:
                self._end_lane(lane, ev)
                return
            if kind == "end":
                self.lanes = set()
                t, self.turn = self.turn, None
                if t and ev.get("has_reply"):
                    exectrace.mark_unthought(t)
                self.done_trace = self.trace_of(t) if t and ev.get("has_reply") else None
                self.done_turn = t if self.done_trace else None
                self.publish({"type": "turn", "op": "end", "has_reply": bool(ev.get("has_reply"))})
                return
            if self.turn is None and kind in ("tool_done", "tool_bg", "delta", "step_close"):
                return
            if kind == "start" and self.turn is not None and lane in self.lanes and self.turn_seen - seen < RECHECK_S:
                self.publish({"type": "turn", "op": "recheck", "lane": lane})
                return
            if kind == "start" and self.turn is not None and self.lanes - {lane}:
                self.lanes.add(lane)       # another lane joins the running card
                return
            if kind == "start":
                self._expire_bg()
            if kind == "start" or self.turn is None:
                self.turn = exectrace.new()
                self.lanes = {lane}
                self.publish({"type": "turn", "op": "start", "turn": self.turn_view()})
                if kind == "start":
                    return
            self.lanes.add(lane)
            step = self.fold(self.turn, ev)
            if step is not None and lane != "main" and kind in ("tool", "step", "step_open"):
                step.setdefault("lane", lane)
            if kind == "delta" and step:
                self.deltas[ev["id"]] = self.deltas.get(ev["id"], "") + ev["text"]
                if not self.delta_due and self.loop:
                    self.delta_due = True
                    self.loop.call_soon_threadsafe(self.loop.call_later, DELTA_EVERY, self.flush_deltas)
            elif step:
                for jid in (step.get("jobs") or []) if kind == "tool_done" else []:
                    self.jobs.track(jid)     # publishes the job before the step that links to it
                self.publish({"type": "turn", "op": "step", "step": step, "n": self.turn["n"]})

    def _end_lane(self, lane, ev):
        """One lane's turn ended while another still runs in the same card: its steps leave the card for its reply's
 trace (attached by post_reply as usual), the card goes on with the rest. The page is told "lane_end" and keeps
 that lane's text until its reply lands (a "start" here redrew the card without it first,). Called
 under turn_lock."""
        self.lanes.discard(lane)
        mine = (lambda st: st.get("lane") == lane) if lane != "main" else (lambda st: not st.get("lane"))
        own = [st for st in self.turn["steps"] if mine(st)]
        self.turn["steps"] = [st for st in self.turn["steps"] if not mine(st)]
        part = dict(self.turn, steps=own, n=sum(1 for st in own if st.get("kind") in ("tool", "agent")))
        if ev.get("has_reply"):
            exectrace.mark_unthought(part)
        self.done_trace = self.trace_of(part) if ev.get("has_reply") else None
        self.done_turn = part if self.done_trace else None
        self.turn["n"] = sum(1 for st in self.turn["steps"] if st.get("kind") in ("tool", "agent"))
        self.publish({"type": "turn", "op": "lane_end", "lane": lane, "has_reply": bool(ev.get("has_reply")),
                      "n": self.turn["n"]})

    def _fold_bg(self, ev):
        """A step of a background subagent whose turn already ended goes into that reply's trace, not a new live card.
 Called under turn_lock; True when the event was taken."""
        iid = self.bg.get(ev.get("parent")) or self.bg.get(ev.get("id"))
        rec = iid and self.bg_turns.get(iid)
        item = rec and next((x for x in reversed(self.chat.items) if x["id"] == iid), None)
        if not item:
            return False
        st = self.fold(rec["turn"], ev)
        if st:
            self.bg[st["id"]] = iid
        rec["seen"] = time.time()
        item["trace"] = self.trace_of(rec["turn"], rec["secs"])
        if not exectrace.running_agents(rec["turn"]):
            self._drop_bg(iid)
        self.publish({"type": "chat", "item": item})
        self._save_bg_soon(at_once=iid not in self.bg_turns)
        return True

    def _hold_bg(self, item, turn):
        """The reply's turn left background subagents running: keep its live trace so their later steps land in it."""
        roots = exectrace.running_agents(turn)
        if not roots:
            return
        self.bg_turns[item["id"]] = {"turn": turn, "secs": (item.get("trace") or {}).get("secs"), "seen": time.time()}
        for sid in exectrace.owned_by(turn, roots):
            self.bg[sid] = item["id"]

    def _drop_bg(self, iid):
        self.bg_turns.pop(iid, None)
        self.bg = {k: v for k, v in self.bg.items() if v != iid}

    def _expire_bg(self):
        for iid in [i for i, r in self.bg_turns.items() if time.time() - r["seen"] > BG_MAX_S]:
            self._drop_bg(iid)
            if self.chat.settle_background({iid}):
                item = next((x for x in self.chat.items if x["id"] == iid), None)
                if item:
                    self.publish({"type": "chat", "item": item})

    def _save_bg_soon(self, at_once=False):
        if at_once or not self.loop:
            self.chat.save()
        elif not self.bg_save_due:
            self.bg_save_due = True
            self.loop.call_soon_threadsafe(self.loop.call_later, BG_SAVE_S, self._save_bg)

    def _save_bg(self):
        self.bg_save_due = False
        self.chat.save()

    def flush_deltas(self):
        with self.turn_lock:
            self._flush_deltas()

    def _flush_deltas(self):
        for sid, text in self.deltas.items():
            self.publish({"type": "turn", "op": "delta", "id": sid, "text": text})
        self.deltas, self.delta_due = {}, False

    fold = staticmethod(exectrace.fold)

    def turn_view(self):
        t = self.turn
        return t and {"started": t["started"], "now": time.time(), "n": t["n"], "actor": t["actor"], "steps": t["steps"][-200:]}

    trace_of = staticmethod(exectrace.compact)

    def outage_notice(self, body):
        """The page could not reach this Mac (static/js/reach.js; the user out with his phone while the
 Mac was offline): once the messages that waited on his device have arrived, one line says how
 long it was cut and which ones are being answered now. Written once per message id (repeats from another tab or
 a lost answer add nothing); starts with the network-restored marker so the backlog audit reads it as a notice, not an answer."""
        try:
            down, up = float(body["down"]) / 1000, float(body["up"]) / 1000
        except (KeyError, TypeError, ValueError):
            raise ValueError(i18n.t("server.web.bad_request"))
        told = {c for m in self.chat.items if m.get("notice") == "outage" for c in m.get("cids") or []}
        got = {m["cid"]: m for m in self.chat.items if m.get("role") == "user" and m.get("cid")}
        rows = []
        for e in body.get("items") or []:
            cid = str((e or {}).get("cid") or "")[:64] if isinstance(e, dict) else ""
            if cid in got and cid not in told and cid not in (c for _, c, _ in rows):
                try:
                    at = float(e.get("at") or 0) / 1000 or down
                except (TypeError, ValueError):
                    at = down
                rows.append((at, cid, got[cid]))
        if not rows:
            return None
        rows.sort(key=lambda r: r[0])

        def clock(t):
            d = datetime.fromtimestamp(t, localtz.zone())
            return f"{d:%H:%M} {localtz.abbr(d)}"
        here = i18n.t("ui.reach.devHere")
        dev = here if body.get("dev") == here else i18n.t("ui.reach.devPhone")
        who = i18n.t("server.web.outage_phone" if body.get("kind") == "phone" else "server.web.outage_mac", dev=dev)
        said = i18n.t("server.web.outage_sep").join(
            i18n.t("server.web.outage_item", at=clock(t), text=" ".join((m.get("text") or "").split())[:24]
                   or i18n.t("server.web.outage_attachment")) for t, _, m in rows)
        text = i18n.t("server.web.outage_back", who=who, mins=max(1, round((up - down) / 60)), down=clock(down),
                      up=clock(up), dev=dev, n=len(rows), said=said)
        item = self.chat.add("tenthlegion", text, notice="outage", cids=[c for _, c, _ in rows])
        self.publish({"type": "chat", "item": item})
        log.info("outage notice: %d queued messages, down %.0f s", len(rows), up - down)
        return item


def gzip_off_loop(resp):
    """Gzip a response with any body over 32 KB deflated in the loop's executor, never on the event loop (1.1 MB chat syncs compressed in-loop held every send's ack 8-15 s while the Mac was idle)."""
    resp.enable_compression()
    if isinstance(resp, web.Response):
        resp._zlib_executor_size = 32 * 1024        # aiohttp's zlib_executor_size, settable only through the constructor


def versioned_index() -> bytes:
    """index.html ready to send (webindex.py); STATIC is read at call time."""
    return webindex.index(STATIC)


def ui_version():
    return webindex.ui_version(STATIC)


class WebApp:
    def __init__(self, cfg: dict, state_dir: Path):
        w = cfg.get("web") or {}
        self.port = int(w.get("port", 8787))
        self.local = f"http://localhost:{self.port}"   # where a first visit on this Mac lands (passkeys need a name, not an IP)
        host = w.get("host") or (urlsplit(w["origin"]).hostname if w.get("origin") else tailscale_host())
        self.origin = w.get("origin") or (f"https://{host}" if host else self.local)
        self.auth = Auth(state_dir, rp_id=host or "localhost", origin=self.origin, user_name=owner.name("AI Legion user"),
                         local=self.local)
        preview.init(state_dir)         # the signed PDF links' key, kept across restarts
        self.tunnel = tunnel.QuickTunnel(self.port, state_dir) if w.get("upload_tunnel") else None
        self.web_dir = Path(state_dir)
        self.gate_store = (self.web_dir.parent if self.web_dir.name == "web" else self.web_dir) / "secretgate"
        secretgate.scrub_web(self.web_dir, self.gate_store)   # known secrets out of the records before any is loaded
        self.convs = convs.Store(state_dir)   # the conversation index (recent chats), core/convs.py
        self.mirror = ChatLog(state_dir / "chat.jsonl")   # every conversation's newest items, for the modules reading it
        self.rooms = {}                 # conversation id -> Room, loaded on first use, see room
        self.on_message = None          # set by channels.web_page.Web.run: feeds the chat workers (core/convhub.py)
        self.loop = None
        self.on_purge = None            # set by core/convhub.py: a purged conversation's session goes too
        self.home = self.room(convs.HOME)
        self.posts = {}                 # client message id -> the answer it got, see taken
        self.last_post = None           # (words + attachments, when, answer) of the newest message, see taken
        self.uploads = {}               # chunked upload id -> its file, see chat_chunk
        self.voice = VoiceWorker()      # the Whisper kept loaded while someone talks on a phone call, see voice_call
        self.switches = features.Switches()      # Settings: one-tap switches of heavy features
        self.voice_channel = None       # channels.Voice when the voice channel is on (channels.build_channels), see voice_say
        self.tts = None                 # call.Tts, made by the first phone call
        self.meter = VoiceMeter()       # the Mac ear's phase and mic level, see voicemeter.py
        self.incognito = Incognito(cfg)  # incognito rooms, memory only (incognito.py)
        self.state_root = state_dir.parent
        self.recs = voice.Recordings(self.state_root / "voicechat" / "doubao-credentials.json", whisper=self.voice.final,
                                     clip_dir=self.state_root / "voicechat" / "rec")   # hold to talk over requests
        self.endpoints = endpoints.for_page(state_dir)   # live: state/endpoints; a test page: its own dir
        self.presence = Presence()
        self.agentlog = AgentLog(Path(state_dir).parent if Path(state_dir).name == "web" else state_dir)   # live: state/agentlist
        self.page_errors = crashlog.PageErrors()     # its `tell` is set by core/main.py: a new one is looked into
        self.push_dir = Path(os.environ.get("TENTHLEGION_LINK_DIR") or (Path(state_dir).parent if Path(state_dir).name == "web" else Path(state_dir)) / "link")   # live: the Base's state/link
        self.workspace = cfg.get("workspace") or str(WORKSPACE)
        self.heartbeat_cfg = cfg.get("heartbeat") or {}
        self.cfg = cfg
        self.subscribers = set()        # asyncio.Queue per open /api/events stream
        self.jobs = JobTraces(state_dir, self.publish)   # dispatched agents' live traces, see watch_jobs
        self.panel_key = None           # last task panel pushed, see watch_jobs
        self.panel_due = set()          # streams opened since: each is owed the current panel even if it never changes
        # own thread pools (a send's ack queued 10-30 s in the shared default pool behind the
        # pollers and a phone's cold-start burst): background polling never takes a request's thread, an ack never waits
        self.bg_pool = ThreadPoolExecutor(4, thread_name_prefix="web-bg")
        self.ack_pool = ThreadPoolExecutor(2, thread_name_prefix="web-ack")
        self.auth_pool = ThreadPoolExecutor(2, thread_name_prefix="web-auth")
        self.stamps = {}                # week start -> (note id, stamp) open pages were last told about, see saw_note
        self.reads = {}                 # (fn, args) -> [read running, read queued behind it], see shared

    # ------------------------------------------------------------ conversations (core/convs.py)

    def room(self, conv=None) -> Room:
        """The Room of conversation CONV (None / "web" / unknown chat ids: the main one), loaded on first use."""
        conv = conv if conv and convs.ID.match(str(conv)) else convs.HOME
        r = self.rooms.get(conv)
        if r is None:
            if conv != convs.HOME and not self.convs.get(conv):
                raise KeyError(conv)
            chat = ChatLog(self.convs.log_path(conv), keep=CONV_KEEP, mirror=self.mirror, conv=conv,
                           on_add=lambda item, c=conv: self.conv_added(c, item))
            chat.settle_background()   # no subagent of a previous service run is still reporting
            r = self.rooms[conv] = Room(self, conv, chat)
        return r

    async def request_room(self, conv):
        if not conv or not convs.ID.match(str(conv)):
            return self.home
        return self.rooms.get(conv) or await self.shared(self.room, conv)

    def room_for(self, chat_id):
        """The room a channel send addressed to CHAT_ID lands in (channels.web_page.Web): a conversation id, else main."""
        try:
            return self.room(chat_id)
        except KeyError:
            log.warning("chat id %s names no conversation, sent to the main one", chat_id)
            return self.home

    def conv_added(self, conv, item):
        """A new message in CONV: it moves to the top of Recent; a reply names it when convs.title_due says so (the first
 reply, a conversation grown well past its last naming, a new stretch after a pause, a failed naming retried),
 from the whole conversation by one model call in a thread, never on the loop; every open page is told."""
        row = self.convs.touch(conv, item.get("ts"), talk=not convs.notice(item), his=item.get("role") == "user")
        r = self.rooms.get(conv)
        why = convs.title_due(row) if row and r and item.get("role") == "tenthlegion" and not convs.notice(item) else ""
        if why and not r.titled:
            r.titled = True
            threading.Thread(target=self.name_conv, args=(conv, why), name=f"conv-title-{conv}", daemon=True).start()
        self.publish({"type": "convs"})

    def name_conv(self, conv, why=""):
        try:
            before, after, _ = self.convs.name(conv, self.cfg.get("claude_bin") or "claude", reason=why,
                                               model=self.cfg.get("conv_title_model") or convs.TITLE_MODEL)
        except Exception:
            log.exception("conversation %s naming failed", conv)
            before = after = None
        finally:
            r = self.rooms.get(conv)
            if r is not None and conv != convs.HOME:
                r.titled = False
        if after != before:
            self.publish({"type": "convs"})

    def title_sweep(self):
        """Once at start, off the loop: rows never written in are dropped, a conversation with messages still called
 A "New chat" (its naming never ran, or failed before a restart) is named now, and one that drifted under older naming
 rules (once per change of the rules) or was asked for by `retitle ID... --ask` is named afresh, one after another."""
        try:
            self.convs.prune_empty()
            for c in self.convs.all():
                if c["id"] != convs.HOME and int(c.get("n") or 0) and c.get("title_auto", True) \
                        and convs.placeholder(c.get("title")):
                    self.name_conv(c["id"], "sweep")
                elif convs.rule_due(self.convs, c):
                    self.name_conv(c["id"], convs.RETITLE)
            while convs.asked(self.convs):
                cid, *rest = convs.asked(self.convs)
                convs.ask(self.convs, rest)
                c = self.convs.get(cid)
                if c and c.get("title_auto", True) and not c.get("archived_at"):
                    self.name_conv(cid, convs.RETITLE)
        except Exception:
            log.exception("conversation title sweep failed")
        self.publish({"type": "convs"})

    def conv_view(self, c):
        live = self.rooms.get(c["id"])
        return {**c, "title": convs.shown_title(c), "busy": bool(live and live.turn is not None), "ai": chatai.of(c["id"])}

    async def conv_list(self, request):
        archived = request.query.get("archived") in ("1", "true")
        keep = request.query.get("keep") or None
        rows = await self.blocking(lambda: self.convs.listing(archived=archived, keep=keep))
        return web.json_response({"items": [self.conv_view(c) for c in rows], "ais": chatai.offers()})

    async def conv_create(self, request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        item = await self.blocking(self.convs.create, str(body.get("title") or ""))
        self.room(item["id"])
        return web.json_response({"item": item})

    async def conv_change(self, request):
        cid, body = request.match_info["id"], await request.json()
        try:
            if "title" in body:
                item = await self.blocking(self.convs.rename, cid, str(body.get("title") or ""))
            elif "ai" in body:          # his switch in this conversation (core/chatai.py); what is missing comes back as the error
                item = await self.blocking(self.convs.get, cid)
                if not item:
                    raise KeyError(cid)
                await self.blocking(chatai.switch, cid, str(body.get("ai") or ""))
                item = self.conv_view(item)
            elif body.get("archived") is True:
                item = await self.blocking(self.convs.archive, cid)
                chatai.switch(cid, "")
            elif body.get("archived") is False:
                item = await self.blocking(self.convs.restore, cid)
            else:
                raise ValueError(i18n.t("server.web.bad_request"))
        except KeyError:
            return web.json_response({"error": i18n.t("server.web.no_conv")}, status=404)
        except (ValueError, chatai.NotReady) as e:
            return web.json_response({"error": str(e)}, status=400)
        self.publish({"type": "convs"})
        return web.json_response({"item": item})

    async def conv_delete(self, request):
        cid = request.match_info["id"]
        try:
            item = await asyncio.get_running_loop().run_in_executor(_CHAT_IO, self.convs.purge, cid)
        except KeyError:
            return web.json_response({"error": i18n.t("server.web.no_conv")}, status=404)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        self.rooms.pop(cid, None)
        if self.on_purge:
            self.on_purge(cid)
        self.publish({"type": "convs"})
        return web.json_response({"ok": True, "item": item})

    async def conv_search(self, request):
        q = (request.query.get("q") or "").strip()[:100]
        return web.json_response({"items": await self.blocking(self.convs.search, q)})

    # ------------------------------------------------------------ plumbing

    def publish(self, event: dict):
        """Thread-safe: push one event to every open page."""
        if not self.loop:
            return
        for q in list(self.subscribers):
            self.loop.call_soon_threadsafe(q.put_nowait, event)

    async def blocking(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def shared(self, fn, *args):
        """BLOCKING for a slow read many pages ask for at once: one runs, one more waits behind it, and every caller meanwhile
 shares that waiting one (it starts after they asked, so it never misses a write they know of). 2026-12-15: 13 equal
 Timeline week reads queued on one note's lock, filled the default pool and set off nine starvation alerts."""
        key = (fn, args)
        slot = self.reads.setdefault(key, [None, None])
        if slot[0] is None or slot[0].done():
            slot[:] = [slot[1], None]
        if slot[0] is None:
            at, before = 0, None
        else:
            at, before = 1, slot[0]

        async def read():
            if before is not None:
                await asyncio.wait([before])
            return await self.blocking(fn, *args)

        def over(task):
            task.cancelled() or task.exception()      # fetched here too: every caller may have gone
            if self.reads.get(key) is slot and all(t is None or t.done() for t in slot):
                self.reads.pop(key)
        if slot[at] is None:
            slot[at] = asyncio.ensure_future(read())
            slot[at].add_done_callback(over)
        return await asyncio.shield(slot[at])          # one page leaving never cancels the others' read

    async def background(self, fn, *args):
        """BLOCKING for the watch_* pollers: their own pool, so request handlers never queue behind them."""
        return await asyncio.get_running_loop().run_in_executor(self.bg_pool, fn, *args)

    @staticmethod
    def timed(marks, fn, *args):
        """Run FN, appending monotonic start and end times to MARKS (a caller's view of executor queue vs work)."""
        marks.append(time.monotonic())
        try:
            return fn(*args)
        finally:
            marks.append(time.monotonic())

    @web.middleware
    async def guard(self, request, handler):
        path = request.path
        if tunnel.on_tunnel(request.headers):
            return await self.side_door(request, handler)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin not in (self.origin, self.local) and not origin.startswith("http://127.0.0.1"):
                return web.json_response({"error": i18n.t("server.web.bad_origin")}, status=403)
        if path.startswith("/api/") and not path.startswith("/api/auth/"):
            siri_ok = path in (siri.PATH, siri.NEXT_PATH) and siri.token_ok(request.headers.get(siri.HEADER), self.state_root)
            sig = request.query.get("sig") or request.headers.get(preview.SIG_HEADER)
            m = request.method == "GET" and sig is not None and MEDIA_FILE.match(path)
            link_ok = bool(m) and preview.signed_ok(f"{m[1]}/{m[2]}", sig)   # one file, no cookie
            # the session file is read (and renewed) off the loop: receipts on the ack pool, the rest on a pool of its
            # own, never the shared default one the slow page reads fill (2026-12-15: 13 Timeline reads held it)
            pool = self.ack_pool if path in ("/api/chat", "/api/health") else self.auth_pool
            if not siri_ok and not link_ok and not await asyncio.get_running_loop().run_in_executor(
                    pool, self.auth.check, request.cookies.get(COOKIE)):
                if m:   # an outdated signed link opens in a cookieless window: say so instead of a blank JSON page
                    return web.Response(text=link_gone(), content_type="text/html", status=401)
                return web.json_response({"error": i18n.t("server.web.login_required")}, status=401)
        try:
            resp = await handler(request)
            token = request.cookies.get(COOKIE)
            if path == "/api/timeline/week" and token and isinstance(resp, web.Response):
                self.session_cookie(resp, token, request)   # keep the browser cookie in step with the sliding server expiry
            if path.startswith("/static/"):   # a stamped URL changes with the file (versioned_index): no round trip at all
                resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query.get("v") else "no-cache"
            self.squeeze(request, resp)
            return resp
        except tl_service.NoWeek as e:
            return web.json_response({"error": str(e), "empty": True}, status=404)
        except (tl_service.ActionError, pref_service.PrefError, PermissionError,
                ValueError, KeyError) as e:
            return web.json_response({"error": str(e)}, status=400)

    async def side_door(self, request, handler):
        """The Quick Tunnel host: upload pieces with a token from the logged-in page, nothing else (README 4.2.14)."""
        cors = {"Access-Control-Allow-Origin": self.origin, "Access-Control-Allow-Methods": "POST",
                "Access-Control-Max-Age": "86400", "Vary": "Origin"}
        if request.path != tunnel.PATH:
            return web.Response(status=404)
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=cors)
        if request.method != "POST" or request.headers.get("Origin") not in (self.origin, None) or not tunnel.token_ok(request.query.get("t")):
            return web.json_response({"error": i18n.t("server.web.forbidden")}, status=403, headers=cors)
        try:
            resp = await handler(request)
        except ValueError as e:
            resp = web.json_response({"error": str(e)}, status=400)
        resp.headers.update(cors)
        return resp

    async def upload_route(self, request):
        """Where the page sends upload pieces: the tunnel address + a token, or '' (then the page's own origin)."""
        base = self.tunnel.current() if self.tunnel else ""
        return web.json_response({"base": base, "token": tunnel.token()})

    @staticmethod
    def squeeze(request, resp):
        """Gzip text answers: the phone-to-relay leg can be slow."""
        if resp.prepared or resp.status != 200:     # /api/events is already streaming
            return
        # A revalidation may become 304 in prepare, and aiohttp then sends an empty deflate body that corrupts the next keep-alive answer
        if isinstance(resp, web.FileResponse) and (request.headers.get("If-None-Match") or request.headers.get("If-Modified-Since")):
            return
        if request.path == "/" or request.path.endswith(SQUEEZE) or (resp.content_type or "") == "application/json":
            gzip_off_loop(resp)

    def session_cookie(self, resp, token, request):
        """Secure behind https; not on this Mac's http://localhost page, where Safari would drop it."""
        resp.set_cookie(COOKIE, token, max_age=90 * 86400, httponly=True,
                        secure=self.origin.startswith("https") and f"http://{request.host}" != self.local,
                        samesite="Lax", path="/")
        return resp

    # ------------------------------------------------------------ auth

    async def auth_state(self, request):
        token = request.cookies.get(COOKIE)

        def snapshot():
            authed = self.auth.check(token)
            boot = modules_api.boot() if authed and modules_api.some() else {}
            return {**self.auth.state(), **boot, "authed": authed, "tz": localtz.name(), "tz_abbr": localtz.abbr()}

        return web.json_response({**await self.blocking(snapshot), "via": funnel.route(request.headers)})

    async def about(self, request):
        """Settings "About": the commit the service runs and when it started (service.json, core/deploy.py) and the front end's
 version, so the page (and TenthLegion.app's snapshot) can read back that it runs the newest build (12/9 readback).
 api_version and ai_service are what a store build of the app checks (API_VERSION, ai.service)."""
        svc = read_json(self.state_root / "service.json", {}) or {}
        t = svc.get("ready_at") or svc.get("started")
        up = datetime.fromtimestamp(t, localtz.zone()) if t else None
        return web.json_response({"head": (svc.get("head") or "")[:7], "ui": ui_version(),
                                  "api_version": API_VERSION, "ai_service": ai.service(),
                                  "up": f"{up.month}/{up.day} {up:%H:%M} {localtz.abbr(up)}" if up else ""})

    async def page_data(self, request):
        """The page head as data, for the App Store iPhone app, whose page files come from its own bundle (iosapp/Front.swift)."""
        return web.json_response(webindex.page_head())

    async def auth_register_options(self, request):
        body = await request.json()
        return web.json_response(self.auth.register_options(body.get("code", ""), request.headers.get("Origin")))

    async def auth_register_verify(self, request):
        body = await request.json()
        token = self.auth.register_verify(body["nonce"], body["credential"], body.get("label") or "device",
                                          request.headers.get("Origin"))
        return self.session_cookie(web.json_response({"ok": True, "setup": onboard_api.pending(True)}), token, request)

    async def auth_login_options(self, request):
        return web.json_response(self.auth.login_options(request.headers.get("Origin")))

    async def auth_login_verify(self, request):
        body = await request.json()
        token = self.auth.login_verify(body["nonce"], body["credential"], request.headers.get("Origin"))
        return self.session_cookie(web.json_response({"ok": True, "setup": onboard_api.pending(True)}), token, request)

    async def auth_logout(self, request):
        self.auth.end_session(request.cookies.get(COOKIE))
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------ timeline

    @staticmethod
    def day_arg(request) -> date:
        d = request.query.get("date")
        return date.fromisoformat(d) if d else localtz.now().date()

    async def timeline_week(self, request):
        view = await self.shared(tl_service.week_view, self.day_arg(request))
        self.saw_note(view["note"]["start"], view["note"]["id"], view["note"]["stamp"])
        return web.json_response(view)

    async def timeline_stamp(self, request):
        return web.json_response({"stamp": await self.blocking(tl_service.note_stamp, self.day_arg(request))})

    async def timeline_action(self, request):
        body = await request.json()
        day = date.fromisoformat(body.get("date") or localtz.now().date().isoformat())
        args = dict(body.get("args") or {})
        if body["action"] in ("start", "done", "pause") and not args.get("time"):
            args["time"] = localtz.now().strftime("%H:%M")   # a button press means "now" (his wall clock)
        lines = await self.blocking(tl_service.perform, body["action"], day, args)
        self.hand_tail_note(body["action"], day, args, lines)
        view = await self.blocking(tl_service.week_view, day)
        self.saw_note(view["note"]["start"], view["note"]["id"], view["note"]["stamp"])
        return web.json_response({"ok": True, "lines": lines, "week": view})

    def hand_tail_note(self, action, day, args, lines):
        """A closing note typed on the page always reaches AI Legion after the write, as a "Timeline details" message
 (same sender as core/timeline_watch, which skips tool writes): he judges it, acts on requests, else NO_REPLY."""
        note = (args.get("note") or "").strip()
        if action not in ("done", "pause") or not note:
            return
        kind = i18n.t("server.web.tail_done" if action == "done" else "server.web.tail_pause")
        row = args.get("name") or i18n.t("server.web.tail_latest")
        text = i18n.t("server.web.tail_note", who=owner.name(i18n.t("server.web.owner_fallback")), day=f"{day:%m/%d}",
                      row=row, kind=kind, note=note,
                      result=i18n.t("server.web.outage_sep").join(lines) or i18n.t("server.web.tail_none"))
        self.deliver({"channel": "web", "chat_id": "web", "session_key": None, "message_id": f"timeline-{uuid.uuid4().hex[:8]}",
                      "sender_id": "timeline", "sender": TAIL_SENDER, "date": time.time(), "text": text,
                      "quoted": None, "attachments": []})

    async def timeline_say(self, request):
        """Typed shorthand: plain forms run directly; anything else goes to AI Legion as an ordinary chat message."""
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            raise ValueError(i18n.t("server.web.empty"))
        day = date.fromisoformat(body.get("date") or localtz.now().date().isoformat())
        cid = str(body.get("cid") or "")[:64]
        log.info("say post cid=%s try=%s via=%s", cid, body.get("try"), request.headers.get("X-Forwarded-For", "local"))
        known = self.repeat_of(cid, text, ())
        if known:
            return web.json_response({**known, "dup": True})
        self.taken(cid, text, (), {"ok": True})
        try:
            parsed = tl_service.parse_say(text, localtz.now())
            if parsed:
                action, args = parsed
                lines = await self.blocking(tl_service.perform, action, day, args)
                self.hand_tail_note(action, day, args, lines)
                view = await self.blocking(tl_service.week_view, day)
                self.saw_note(view["note"]["start"], view["note"]["id"], view["note"]["stamp"])
                return web.json_response({"ok": True, "via": "direct", "action": action, "args": args, "lines": lines, "week": view})
            self.post_chat(text if day == localtz.now().date() else i18n.t("server.web.that_day", day=f"{day:%m/%d}") + text)
        except Exception:
            self.untake(cid)
            raise
        return web.json_response({"ok": True, "via": "tenthlegion"})

    # ------------------------------------------------------------ preferences

    async def prefs(self, request):
        db = await self.blocking(pref_service.load)
        return web.json_response({"items": db["items"], "categories": dict(pref_service.CATEGORIES.items()), "scopes": pref_service.SCOPES})

    async def heartbeat(self, request):
        raw = await self.blocking(read_json, HEARTBEAT_REPORT_FILE, None)
        return web.json_response(await self.blocking(hb_report.view, raw, self.heartbeat_cfg, localtz.now()))

    async def initiative(self, request):
        def build():
            v = initiative_dashboard.view(self.cfg, datetime.now(TZ), localtz.zone())
            initiative_dashboard.reports.stage(v["reports"], MEDIA, TZ)   # opened with the chat's file viewer
            v["reports"]["abbr"] = localtz.abbr()
            return v
        return web.json_response(await self.blocking(build))

    async def projects(self, request):
        return web.json_response(await self.blocking(registry.rows))

    async def prefs_change(self, request):
        b = await request.json()
        op = b.get("op")
        if op == "add":
            item = await self.blocking(lambda: pref_service.add(b["category"], b["rule"], b.get("quote", ""), i18n.t("server.web.pref_source"),
                                                                 b.get("scopes") or None, b.get("impact", ""), b.get("supersedes") or []))
        elif op == "edit":
            item = await self.blocking(lambda: pref_service.edit(b["id"], rule=b.get("rule"), category=b.get("category"),
                                                                  scopes=b.get("scopes"), impact=b.get("impact")))
        elif op == "retire":
            item = await self.blocking(pref_service.retire, b["id"], b.get("reason", i18n.t("server.web.pref_retired")))
        else:
            raise ValueError(i18n.t("server.web.bad_request"))
        return web.json_response({"ok": True, "item": item})

    async def features_get(self, request):
        """Settings: every feature switch and what really runs (core/features.py)."""
        return web.json_response({"items": await self.blocking(self.switches.all)})

    async def features_set(self, request):
        key, on = request.match_info["key"], (await request.json()).get("on")
        if key not in self.switches.features or not isinstance(on, bool):
            return web.json_response({"ok": False, "error": i18n.t("server.web.unknown_choice", value=key)}, status=400)
        return web.json_response({"ok": True, "item": await self.blocking(self.switches.set, key, on)})

    async def set_language(self, request):
        """Settings: the interface language (config.local.json `language`), every other key and the file's style kept."""
        code = (await request.json()).get("language")
        if code not in i18n.LANGS:
            return web.json_response({"ok": False, "error": i18n.t("server.web.unknown_choice", value=code)}, status=400)

        def write():
            try:
                cfg = json.loads(i18n.CONFIG.read_text(encoding="utf-8"))
            except FileNotFoundError:
                cfg = {}
            cfg["language"] = code
            tmp = i18n.CONFIG.with_name(i18n.CONFIG.name + ".tmp")
            tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            if i18n.CONFIG.exists():
                os.chmod(tmp, i18n.CONFIG.stat().st_mode & 0o7777)
            os.replace(tmp, i18n.CONFIG)
        await self.blocking(write)
        return web.json_response({"ok": True, "language": code})

    # ------------------------------------------------------------ chat

    @staticmethod
    def media_path(ref) -> Path:
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})/([A-Za-z0-9][A-Za-z0-9._-]{0,120})", str(ref or ""))
        p = (MEDIA / m.group(1) / m.group(2)).resolve() if m else None
        if not p or MEDIA.resolve() not in p.parents or not p.is_file():
            raise ValueError(i18n.t("server.web.no_attachment"))
        return p

    @staticmethod
    def media_kind(name) -> str:
        t = mimetypes.guess_type(name)[0] or ""
        return "Image" if t.startswith("image/") else "Audio" if t.startswith("audio/") else "Video" if t.startswith("video/") else "File"

    def repeat_of(self, cid, text, atts):
        """The answer already given if this message was taken before: same client id (a retry) or same words just now
 under a new id (a second tap, or iOS dictation putting the words back). Every dock route goes through here."""
        if cid and cid in self.posts:
            return self.posts[cid]
        hit = cid and next((m for log_ in (self.mirror, *[r.chat for r in self.rooms.values()])
                            for m in reversed(log_.items) if m.get("cid") == cid), None)
        if hit:                         # taken before a service restart: the page's outbox resends after hours offline
            return {"ok": True, "item": hit}
        key, last = (text, tuple(str(a.get("id")) for a in atts)), self.last_post
        return last[2] if last and last[0] == key and time.monotonic() - last[1] < REPEAT_S else None

    def taken(self, cid, text, atts, answer):
        """Remember a message before anything can yield, so a repeat arriving mid-way is dropped too."""
        self.last_post = ((text, tuple(str(a.get("id")) for a in atts)), time.monotonic(), answer)
        if cid:
            self.posts[cid] = answer
            for old in list(self.posts)[:-POSTS_KEPT]:
                del self.posts[old]

    def untake(self, cid):
        """The action failed: the same words may be tried again at once."""
        self.posts.pop(cid, None)
        self.last_post = None

    async def route_change(self, request):
        """One tap on a router notice: the same `/reroute <id> <target>` command Discord's buttons send."""
        body = await request.json()
        rid, target = str(body.get("id") or ""), str(body.get("target") or "")
        if not re.fullmatch(r"[0-9a-f]{8}", rid) or not re.fullmatch(r"[\w.\- ]{1,64}", target):
            raise ValueError(i18n.t("server.web.bad_request"))
        self.deliver({"channel": "web", "chat_id": "web", "session_key": None, "message_id": uuid.uuid4().hex[:12],
                      "sender_id": "web", "sender": owner.sender("web"), "date": time.time(),
                      "text": f"/reroute {rid} {target.replace(' ', '')}", "quoted": None, "attachments": []})
        return web.json_response({"ok": True})


    @staticmethod
    def who(request) -> str:
        """Which route and device a request came by, for delivery records (the App's replies once left no trace)."""
        ua = request.headers.get("User-Agent", "")
        kind = next((k for k, m in (("iPhone", "iPhone"), ("Mac", "Macintosh"), ("base", "aiohttp")) if m in ua), "other")
        return f"via={request.headers.get('X-Forwarded-For', 'local')} ua={kind}"

    async def health(self, request):
        """Authenticated event-loop liveness, independent of model or connector readiness."""
        return web.json_response({"ok": True})

    async def chat_list(self, request):
        try:
            limit = max(1, min(CHAT_PAGE, int(request.query.get("limit") or CHAT_PAGE)))
        except ValueError:
            limit = CHAT_PAGE
        try:
            room = await self.request_room(request.query.get("conv"))
        except KeyError:
            return web.json_response({"error": i18n.t("server.web.no_conv"), "gone": True}, status=404)
        # ?after=<id>: catch-up by sequence (the page calls it on every return to the foreground, network back, event
        # stream open or lost, own message sent): only what came after its newest message, no panel, a few hundred bytes
        #.
        after = request.query.get("after") or ""
        new = items_after(room.chat.items, after) if after else None
        if new and (before := request.query.get("before")):      # a page of the backlog between the two messages the device holds
            new = new[:next((i for i, m in enumerate(new) if m.get("id") == before), 0)]
        items = new[-limit:] if new is not None else room.chat.items[-limit:]
        t0 = time.monotonic()
        tail = SYNC_STEPS if new is not None else BRIEF_STEPS if request.query.get("brief") == "1" else None
        near = room.chat.items[-40:] + [{"trace": room.turn}] if tail else []
        jobs = await self.blocking(self.jobs.views_for, items, tail, near) if items else {}
        out = {"items": lean.lite(items) if request.query.get("lite") == "1" else items, "turn": room.turn_view(), "pending": bool(room.burst), "jobs": jobs, "conv": room.conv}
        if new is not None:
            out.update(after=after, more=len(new) > limit, left=len(new) - len(items))
        else:
            out.update(reset=bool(after), **({"panel": await self.blocking(self.jobs.panel)} if request.query.get("panel") != "0" else {}))
            if "panel" in out:
                self.agents_sent(request, "chat", out["panel"])
        resp = web.json_response(out)
        if (who := self.who(request)).endswith("iPhone"):
            log.info("chat %s %s n=%d last=%s %s left=%d bytes=%d ms=%d", "sync" if new is not None else "list", who, len(items),
                     items[-1].get("id") if items else "-", items[-1].get("ts") if items else "-", out.get("left", 0),
                     len(resp.body), (time.monotonic() - t0) * 1000)
        gzip_off_loop(resp)   # ~1 MB of history gzips ~6x over the Funnel / a phone's mobile data (the relay deflates itself)
        return resp

    async def chat_trace(self, request):
        """The whole trace of one message a `lite` answer sent folded (lean.lite), asked for when its card is read."""
        try:
            room = await self.request_room(request.query.get("conv"))
        except KeyError:
            return web.json_response({"error": i18n.t("server.web.no_conv"), "gone": True}, status=404)
        mid = request.query.get("id") or ""
        item = next((m for m in reversed(room.chat.items) if m.get("id") == mid), None) or {}
        resp = web.json_response({"id": mid, "steps": (item.get("trace") or {}).get("steps") or []})
        gzip_off_loop(resp)
        return resp

    async def jobs_panel(self, request):
        rows = await self.blocking(self.jobs.panel)
        self.agents_sent(request, "jobs", rows)
        return web.json_response({"items": rows})

    def phone_of(self, request) -> str:
        """The device behind a phone's request: its paired id, else its session's digest (agentlog.py)."""
        token = request.cookies.get(COOKIE) or ""
        label = self.auth.label(token)
        return label[5:] if label.startswith("link:") else f"session-{digest(token)[:8]}"

    def agents_sent(self, request, via, rows):
        """One log line for a list that goes to a phone, written in the background: never waited for, never in its way."""
        if self.who(request).endswith("iPhone"):
            agents, at = live_agents(rows), time.time()
            self.bg_pool.submit(lambda: self.agentlog.sent(self.phone_of(request), via, agents, at))

    async def agents_shown(self, request):
        """POST /api/client/agents {items}: what a phone's drawer showed of the agents (static/js/phone.js), kept beside the panel read at once."""
        try:
            items = (await request.json()).get("items")
        except (ValueError, AttributeError):
            items = None
        if not isinstance(items, list):
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        at = time.time()
        try:
            rows = await self.background(self.jobs.panel)
        except Exception as e:      # the receipt is kept whatever the panel met
            rows = log.warning("agent list receipt without the server's side: %s", e)
        self.bg_pool.submit(lambda: self.agentlog.shown(self.phone_of(request), items, at, rows, dispatch.jobs_named))
        return web.json_response({"ok": True})

    async def job_detail(self, request):
        job = await self.blocking(self.jobs.detail, request.match_info["id"])
        return web.json_response({"job": job}) if job else web.json_response({"error": "no such job"}, status=404)

    async def job_tty(self, request):
        """A terminal job's raw PTY bytes from ?from=N (or, with ?tail=N, from the line starting within the last N
 bytes), as written (dispatch/terminal.py); X-Tty-From = where they start, X-Tty-Size = whole file. ?digest=1
 opens a recording: the same screen without its spinner redraws (jobs.tty_digest); &warm=1 = only if that is cheap,
 else 204."""
        try:
            off = max(0, int(request.query.get("from") or 0))
            tail = max(0, int(request.query.get("tail") or 0))
        except ValueError:
            off, tail = 0, 0
        jid, headers = request.match_info["id"], {"Cache-Control": "no-store"}
        if "digest" in request.query:   # X-Tty-Next = where this recording goes on with ?from=
            got = await self.blocking(self.jobs.tty_digest, jid, tail, "warm" in request.query)
            if got is None and "warm" in request.query:
                return web.Response(status=204, headers=headers)      # not cheap to make now: an open asks for it itself
            if got is None:
                return web.json_response({"error": i18n.t("server.web.no_terminal")}, status=404)
            data, nxt, size, off, grid = got
            headers["X-Tty-Next"] = str(nxt)
        else:
            got = await self.blocking(self.jobs.tty_chunk, jid, off, tail)
            if got is None:
                return web.json_response({"error": i18n.t("server.web.no_terminal")}, status=404)
            data, size, off, grid = got
        headers.update({"X-Tty-Size": str(size), "X-Tty-From": str(off)})
        if grid:        # a recording cut to its tail: the grid its first byte was printed at
            headers["X-Tty-Grid"] = f"{grid[0]}x{grid[1]}"
        resp = web.Response(body=data, content_type="application/octet-stream", headers=headers)
        gzip_off_loop(resp)   # spinner redraws: a whole recording gzips ~25x, so a page can load all of it
        return resp

    async def job_tty_size(self, request):
        """The page's terminal box fits COLS x ROWS: pass it to the running job's PTY (dispatch.work_terminal)."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        ok = await self.blocking(self.jobs.ask_size, request.match_info["id"], body.get("cols"), body.get("rows"),
                                 bool(body.get("phone")))
        return web.json_response({"ok": ok}, status=200 if ok else 409)

    async def job_answer(self, request):
        """the user's answer (yes / no) to the permission dialog a running agent shows (dispatch/approval.py)."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        ok = await self.blocking(self.jobs.answer, request.match_info["id"], str(body.get("choice") or ""))
        return web.json_response({"ok": ok}, status=200 if ok else 409)

    async def duplicate_receipt(self, known, room):
        original = self.rooms.get(known.get("item", {}).get("conv"), room)
        await asyncio.gather(original.chat.stored(), self.mirror.stored())
        return web.json_response({**known, "dup": True})

    async def chat_post(self, request):
        body = await request.json()
        text = (body.get("text") or "").strip()
        atts = body.get("attachments") or []
        if not text and not atts:
            raise ValueError(i18n.t("server.web.empty"))
        if not isinstance(atts, list) or len(atts) > 10:
            raise ValueError(i18n.t("server.web.max_files", n=10))
        cid = str(body.get("cid") or "")[:64]
        how = said_how(body.get("how"))
        log.info("chat post cid=%s try=%s via=%s how=%s", cid, body.get("try"), request.headers.get("X-Forwarded-For", "local"), how or "-")
        try:
            room = await self.request_room(body.get("conv"))
        except KeyError:                # deleted meanwhile (another device): the words still reach AI Legion, in the main chat
            room = self.home
        known = self.repeat_of(cid, text, atts)
        if known:
            return await self.duplicate_receipt(known, room)
        t0, ran = time.monotonic(), []

        def prepare():
            return self.origin_of(request, body), room.prepare_chat(text, atts)

        origin, prepared = await asyncio.get_running_loop().run_in_executor(self.ack_pool, self.timed, ran, prepare)
        if time.monotonic() - t0 > 1:     # a slow ack: was it the thread pool's queue or the work itself 
            log.warning("chat post cid=%s held %.1fs before storing (pool wait %.1fs, origin %.1fs)", cid,
                        time.monotonic() - t0, ran[0] - t0 if ran else -1, ran[1] - ran[0] if len(ran) > 1 else -1)
        known = self.repeat_of(cid, text, atts)
        if known:
            return await self.duplicate_receipt(known, room)
        answer = {"ok": True, "item": room.post_chat(text, atts, cid, {**(origin or {}), "how": how}, prepared=prepared)}
        self.taken(cid, text, atts, answer)
        await asyncio.gather(room.chat.stored(), self.mirror.stored())
        log.info("chat post cid=%s receipt %.0f ms", cid, (time.monotonic() - t0) * 1000)   #: the live receipt, read from the log
        return web.json_response(answer)

    async def chat_outage(self, request):
        body = await request.json()
        for c in self.outage_convs(body):       # a conversation not open yet is read and packed off the loop
            try:
                await self.request_room(c)
            except KeyError:
                pass
        return web.json_response({"ok": True, "item": self.outage_notice(body)})

    def outage_convs(self, body):
        """The conversations the queued messages landed in: the mirror says where each went."""
        cids = {str(e.get("cid")) for e in body.get("items") or [] if isinstance(e, dict) and e.get("cid")}
        where = []
        for m in self.mirror.items:
            c = m.get("conv") or convs.HOME
            if m.get("cid") in cids and c not in where:
                where.append(c)
        return where or [convs.HOME]

    def outage_notice(self, body):
        """Room.outage_notice in every conversation the queued messages landed in."""
        out = None
        for c in self.outage_convs(body):
            try:
                item = self.room(c).outage_notice(body)
            except KeyError:
                continue
            out = out or item
        return out

    # ------------------------------------------------------------ incognito chat (incognito.py)

    async def incognito_open(self, request):
        return web.json_response(await self.blocking(self.incognito.open))

    async def incognito_say(self, request):
        body = await request.json()
        return web.json_response(await self.blocking(self.incognito.say, request.match_info["id"], body.get("text"), body.get("files") or ()))

    async def incognito_file(self, request):
        """{"id", "name"} of a finished chat upload: it becomes this room's own file (web/incognito.py keep)."""
        return web.json_response(await self.blocking(self.incognito.keep, request.match_info["id"], await request.json()))

    async def incognito_ai(self, request):
        """{"ai": id | ""}: this room's next message goes to that AI (core/chatai.py), "" = the default."""
        body = await request.json()
        try:
            return web.json_response(await self.blocking(self.incognito.switch, request.match_info["id"], str(body.get("ai") or "")))
        except chatai.NotReady as e:
            return web.json_response({"error": str(e)}, status=409)

    async def incognito_poll(self, request):
        """Answers as soon as the room changed past ?v=, else after INCOGNITO_POLL_S with the same view."""
        try:
            v = int(request.query.get("v") or -1)
        except ValueError:
            v = -1
        deadline = time.monotonic() + INCOGNITO_POLL_S
        while True:
            room = self.incognito.get(request.match_info["id"])
            if room.v != v or time.monotonic() > deadline:
                return web.json_response(room.view())
            await asyncio.sleep(0.4)

    async def incognito_end(self, request):
        try:
            body = json.loads(await request.text() or "{}")
        except ValueError:
            body = {}
        await self.blocking(self.incognito.end, body.get("id"))
        return web.json_response({"ok": True})

    async def chat_commands(self, request):
        return web.json_response({"items": await self.blocking(commands.listing, self.workspace)})

    # ------------------------------------------------------------ device endpoints (core/endpoints.py)

    def endpoint_of(self, request, client):
        """The endpoint behind this request: its session (a paired phone's is labelled link:<device>) + the page's form."""
        token = request.cookies.get(COOKIE) or ""
        label = self.auth.label(token)
        dev = {}
        if label.startswith("link:"):
            dev = (read_json(self.state_root / "link" / "link.json", {}).get("devices") or {}).get(label[5:]) or {}
        return self.endpoints.identify(digest(token), label, client if isinstance(client, dict) else {}, dev)

    def origin_of(self, request, body):
        """A typed message's device and his phone's position when it was typed: the outbox carries the fix it had then
 (`fix`), so a message queued offline still says where it was written. Never fails the message itself."""
        try:
            ep = self.endpoint_of(request, body.get("client"))
            where = None
            if isinstance(body.get("fix"), dict) and ep.get("mobile"):
                try:
                    val = self.endpoints.report(ep["id"], "location", body["fix"])
                    if "lat" in val:    # where it was typed, even if it waited offline and a newer fix came since
                        where = endpoints.view(ep, val, now=(body.get("typed") or time.time() * 1000) / 1000)
                except (endpoints.Rejected, TypeError) as e:
                    log.info("device fix with message refused (%s): %s", ep["id"], e)
            where = where or self.endpoints.whereabouts()
            return {"device": endpoints.device_meta(ep), "where": endpoints.location_meta(where)}
        except Exception as e:      # the message matters more than its metadata
            log.warning("device origin failed: %s", e)
            return None

    async def device_report(self, request):
        """POST /api/device/report {client, location?}: a page says which device it is; a phone adds its system
 location fix or the permission's state (static/js/device.js, fed by the iPhone app's LocationSense)."""
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        ep = await self.blocking(self.endpoint_of, request, body.get("client"))
        out = {"ok": True, "endpoint": endpoints.device_meta(ep), "mobile": ep.get("mobile")}
        for cap in endpoints.CAPS:
            if isinstance(body.get(cap), dict):
                try:
                    val = await self.blocking(self.endpoints.report, ep["id"], cap, body[cap])
                    out[cap] = "ok"
                    if "lat" in val:
                        log.info("device report %s %s ±%sm age=%ss status=%s", ep["id"], cap, val["acc"],
                                 int(time.time() - val["at"] / 1000), val["status"])   # the place stays in the sealed store
                    else:
                        log.info("device report %s %s status=%s", ep["id"], cap, val["status"])
                except endpoints.Rejected as e:
                    out[cap] = f"refused: {e}"
                    log.info("device report %s %s refused: %s", ep["id"], cap, e)
        return web.json_response(out)

    async def presence_report(self, request):
        """POST /api/presence {page, front, conv, form}: this page is (no longer) in front (static/js/presence.js); the
 device it is on (paired id, session digest, iPhone / Mac) lets the Base hold back only that device's notification."""
        try:
            body = await request.json()
        except ConnectionError:   # a reload cut the report short: the next page reports again
            return web.Response(status=499)
        except ValueError:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        token = request.cookies.get(COOKIE) or ""
        label = await self.blocking(self.auth.label, token) if token else ""      # a file read: off the event loop
        ua = request.headers.get("User-Agent", "")
        kind = next((k for k, m in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Mac", "Macintosh")) if m in ua), "")
        self.presence.report(body.get("page"), body.get("front"), body.get("conv"), body.get("form"), kind,
                             dev=label[5:] if label.startswith("link:") else "", sess=digest(token)[:12] if token else "")
        return web.json_response({"ok": True})

    async def presence_now(self, request):
        """GET /api/presence: pages in front now; the Base skips a phone notification while any is."""
        return web.json_response({"front": self.presence.front()})

    async def push_body(self, request):
        try:
            body = await request.json()
        except (ConnectionError, ValueError):
            return None
        return body if isinstance(body, dict) else None

    async def push_key(self, request):
        """GET /api/push/key: the VAPID public key a page subscribes with (static/js/push.js)."""
        key = await self.blocking(webpush.Keys(self.push_dir).public)
        return web.json_response({"key": key, "subs": len(webpush.Subs(self.push_dir).read())})

    async def push_sub(self, request):
        """POST /api/push/sub {sub, form, standalone}: keep this browser's subscription; the Base pushes to it."""
        body = await self.push_body(request)
        if body is None:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        rec = webpush.Subs(self.push_dir).add(body.get("sub"), body.get("form"), body.get("standalone"),
                                              request.headers.get("User-Agent", ""),   # ValueError -> 400 in guard
                                              sess=digest(request.cookies[COOKIE])[:12] if request.cookies.get(COOKIE) else "")   # its page's presence key
        log.info("push: subscribed %s form=%s standalone=%s", rec["endpoint"].split("/")[2], rec["form"], rec["standalone"])
        return web.json_response({"ok": True})

    async def push_unsub(self, request):
        body = await self.push_body(request) or {}
        return web.json_response({"ok": webpush.Subs(self.push_dir).remove(str(body.get("endpoint") or ""))})

    async def push_subs(self, request):
        return web.json_response({"subs": webpush.Subs(self.push_dir).public()})

    async def push_ack(self, request):
        """POST /api/push/ack {id, event}: the service worker showed (or he tapped) a push: delivery read back."""
        body = await self.push_body(request)
        if body is None:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        rec = webpush.ack(self.push_dir, body, request.headers.get("User-Agent", ""))
        log.info("push: ack %s %s", rec["id"], rec["event"])
        return web.json_response({"ok": True})

    async def device_where(self, request):
        """GET /api/device: this page's endpoint and where his phone last was (the same block AI Legion sees)."""
        ep = await self.blocking(self.endpoint_of, request, {"shell": request.query.get("shell", ""), "form": request.query.get("form", "")})
        return web.json_response({"endpoint": endpoints.device_meta(ep),
                                  "where": endpoints.location_meta(await self.blocking(self.endpoints.whereabouts))})

    async def client_metrics(self, request):
        """Viewport or foreground reply measurements, processed outside the event loop."""
        try:
            body = await request.json()
        except ConnectionError:
            return web.Response(status=499)
        except ValueError:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        ok = await self.blocking(self.record_metrics, body)
        return web.json_response({"ok": ok}, status=200 if ok else 400)

    # Phone foreground / send receipts keep only numbers, opaque ids and fixed words (no text, no device details).
    TRACE_KINDS = ("stream", "send", "confirmed", "feedback", "updated", "chat-open")
    TRACE_INTS = ("ms", "tap", "queue", "up", "net", "tries", "atts", "gap", "elapsed", "stall",
                  "at", "away", "won", "draw", "added", "shown", "n")
    TRACE_WORDS = ("Mac", "iPhone", "sync", "http", "front", "background", "beat",
                   "down", "reconnect", "open", "cold", "reload", "foreground", "store", "store-reset", "server")

    @staticmethod
    def record_metrics(body):
        if not isinstance(body, dict):
            return False
        if body.get("kind") == "replyTiming":
            times = [body.get(k) for k in ("ack", "first", "done")]
            # Only numeric durations and the server's opaque message id. No text or device details.
            if (set(body) != {"kind", "id", "ack", "first", "done"}
                    or not re.fullmatch("[0-9a-f]{12}", str(body.get("id")))
                    or any(type(v) is not int or not 0 <= v <= 86400000 for i, v in enumerate(times) if i != 1 or v is not None)):
                return False
        elif body.get("kind") in WebApp.TRACE_KINDS:
            data = {k: body[k] for k in WebApp.TRACE_INTS if type(body.get(k)) is int}
            data["kind"] = body["kind"]
            for key in ("cid", "sid"):
                val = body.get(key)
                if isinstance(val, str) and len(val) <= 48 and val.isascii() and val.isalnum():
                    data[key] = val
            for key in ("dev", "via", "open", "event"):
                if body.get(key) in WebApp.TRACE_WORDS:
                    data[key] = body[key]
            body = data
        log.info("client metrics %s", json.dumps(body, ensure_ascii=False)[:800])
        return True

    async def client_crash(self, request):
        """A native app's crash / abnormal-exit report(s) from its last run."""
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": i18n.t("server.web.bad_request")}, status=400)
        lines, err = crashlog.accept(body)
        if err:
            return web.json_response({"error": err}, status=400)
        for line in lines:
            log.info("client crash %s", json.dumps(line, ensure_ascii=False)[:400])
        return web.json_response({"ok": True, "saved": len(lines)})

    async def client_error(self, request):
        """An error of the page itself (static/js/errors.js), written down off the event loop (crashlog.py PageErrors)."""
        raw = b""
        async for part in request.content.iter_chunked(8192):      # a slow link brings it in pieces
            raw += part
            if len(raw) > MAX_ERROR:
                break
        try:
            body = json.loads(raw) if 0 < len(raw) <= MAX_ERROR else None
        except ValueError:
            body = None
        line, how = await asyncio.get_running_loop().run_in_executor(self.bg_pool, self.page_error, request, body)
        return web.json_response({"ok": how != "bad", "how": how}, status=400 if how == "bad" else 200)

    def page_error(self, request, body):
        label = self.auth.label(request.cookies.get(COOKIE) or "") or ""
        line, how = self.page_errors.add(body, device="paired" if label.startswith("link:") else "web")
        if line:
            log.warning("page error %s", json.dumps(line, ensure_ascii=False))
        return line, how

    async def chat_upload(self, request):
        """multipart/form-data, one or more `file` parts; each is saved under state/media/<record-clock date>/."""
        reader = await request.multipart()
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        out = []
        while True:
            part = await reader.next()
            if part is None:
                break
            if not part.filename:
                continue
            dest, size = self.media_dest(day, part.filename), 0
            with open(dest, "wb") as f:
                while True:
                    chunk = await part.read_chunk()
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        f.close()
                        dest.unlink(missing_ok=True)
                        raise ValueError(i18n.t("server.web.too_big", name=part.filename, mb=20))
                    f.write(chunk)
            out.append(self.media_file(dest, part.filename, size))
        if not out:
            raise ValueError(i18n.t("server.web.no_attachment"))
        return web.json_response({"ok": True, "files": out})

    def media_dest(self, day, filename):
        ext = Path(filename).suffix.lower()
        name = f"{int(time.time())}_web{uuid.uuid4().hex[:8]}{ext if re.fullmatch(r'[.][a-z0-9]{1,8}', ext) else ''}"
        (MEDIA / day).mkdir(parents=True, exist_ok=True)
        return MEDIA / day / name

    def media_file(self, dest, filename, size):
        day, name = dest.parent.name, dest.name
        return {"id": f"{day}/{name}", "name": filename[:120], "kind": self.media_kind(name), "size": size, "url": f"/api/media/{day}/{name}"}

    @staticmethod
    def put_piece(part, at, data):
        """Write DATA at offset AT of the part file (resending overwrites); a gap writes nothing and gives the file's size."""
        part.parent.mkdir(parents=True, exist_ok=True)
        size = part.stat().st_size if part.exists() else 0
        if at > size:
            return size
        with open(part, "r+b" if part.exists() else "wb") as f:
            f.seek(at)
            f.truncate()
            f.write(data)
        return None

    async def chat_chunk(self, request):
        """One piece of an upload, for the phone's narrow path (tenthlegion/README.md 4.2.7): a dropped connection costs one
 piece, not the whole file. `at` is where it starts; resending a piece overwrites it, a gap answers 409 + size."""
        q = request.query
        uid, name = q.get("id", ""), q.get("name") or "file"
        if not UPLOAD_ID.fullmatch(uid):
            raise ValueError(i18n.t("server.web.bad_request"))
        if uid in self.uploads:         # the file is whole, only the answer to the last piece was lost
            return web.json_response({"ok": True, "files": [self.uploads[uid]]})
        if q.get("ask") == "1":         # after a cut piece: how much is here, so a piece that did land is not sent again
            part = MEDIA / ".parts" / uid
            try:
                size = (await self.blocking(part.stat)).st_size
            except FileNotFoundError:
                size = 0
            # The final piece may have completed while the worker looked up the offset.
            if uid in self.uploads:
                return web.json_response({"ok": True, "files": [self.uploads[uid]]})
            return web.json_response({"ok": True, "size": size})
        at, data = int(q.get("at", "0")), await request.read()
        if at + len(data) > MAX_UPLOAD:
            raise ValueError(i18n.t("server.web.too_big", name=name, mb=20))
        if not data and q.get("last") != "1":   # body lost on the way: answer, never loop on 409; outbox retries later
            raise ValueError(i18n.t("server.web.piece_empty"))
        part = MEDIA / ".parts" / uid
        gap = self.put_piece(part, at, data)
        if gap is not None:
            return web.json_response({"error": "gap", "size": gap}, status=409)
        if q.get("last") != "1":
            return web.json_response({"ok": True, "size": at + len(data)})
        dest = self.media_dest(datetime.now(TZ).strftime("%Y-%m-%d"), name)
        part.replace(dest)
        self.uploads[uid] = self.media_file(dest, name, at + len(data))
        for old in list(self.uploads)[:-UPLOADS_KEPT]:
            del self.uploads[old]
        for p in part.parent.iterdir():
            if time.time() - p.stat().st_mtime > PARTS_KEPT_S:
                p.unlink(missing_ok=True)
        return web.json_response({"ok": True, "files": [self.uploads[uid]]})

    async def chat_voice_live(self, request):
        """Hold to talk (static/js/voice.js): one recording, mu-law in, Doubao's words out as they are said (voice.dictate).
 No length limit: each utterance is committed as its pause is heard."""
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        await voice.dictate(ws, request.query.get("codec", "ulaw8k"), self.state_root / "voicechat" / "doubao-credentials.json")
        if not ws.closed:
            await ws.close()
        return ws

    async def chat_voice_rec(self, request):
        """Hold to talk over plain requests (voice.Recordings): the iPhone app reaches the Mac only through the relay's
 request frames, so no WebSocket; numbered pieces, resent until acknowledged, words in every answer."""
        body = await request.read() if request.match_info["op"] == "audio" else b""
        code, out = await self.recs.handle(request.match_info["op"], request.query, body, self.who(request))
        return web.json_response(out, status=code)

    async def voice_say(self, request):
        """Hey Siri (voicechat/siri.py Shortcut): {"text"} -> {"speak": the short brief Siri says, "done"}; the full reply is
 shown on Discord as for any voice message. Opened by a session or by the Shortcut's own token (guard)."""
        if not self.voice_channel:
            return web.json_response({"error": i18n.t("server.web.voice_off"), "speak": i18n.t("server.web.voice_off")}, status=503)
        body = await request.json()
        text = " ".join(str(body.get("text") or "").split())
        return web.json_response(await self.blocking(self.voice_channel.ask, text[:2000]))   # empty: counted, listen again

    async def voice_next(self, request):
        """Hey Siri, after voice_say: {"id"} -> the next thing to say in that turn, until "end" is "yes"."""
        if not self.voice_channel:
            return web.json_response({"speak": "", "done": True, "end": "yes", "mode": "bye"})
        body = await request.json()
        return web.json_response(await self.blocking(self.voice_channel.next, str(body.get("id") or "")))

    async def voice_shortcut(self, request):
        """The signed the wake phrase Shortcut for installing from the phone's own AI Legion page (README voicechat 4 item 2.2).
 Session only: the file carries the Siri token, and that token opens nothing but /api/voice/say (guard)."""
        p = self.state_root / "voicechat" / f"{siri.NAME}.shortcut"
        if not p.is_file():
            return web.json_response({"error": i18n.t("server.web.no_shortcut")}, status=404)
        return web.FileResponse(p, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                            "Content-Type": "application/octet-stream",
                                            "Content-Disposition": f'attachment; filename="{siri.NAME}.shortcut"'})

    async def voice_call(self, request):
        """The phone call (web/call.py, static/js/call.js): PCM in, AI Legion's voice out, over one WebSocket."""
        if not self.voice_channel:
            return web.json_response({"error": i18n.t("server.web.voice_off")}, status=503)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        loop = asyncio.get_running_loop()

        def send(msg):
            def go():
                if not ws.closed:
                    asyncio.ensure_future(ws.send_json(msg))
            loop.call_soon_threadsafe(go)

        def send_bin(data):
            def go():
                if not ws.closed:
                    asyncio.ensure_future(ws.send_bytes(data))
            loop.call_soon_threadsafe(go)
        if self.tts is None:
            voice, rate = phone_call.env_voice(self.cfg)
            self.tts = phone_call.Tts(voice, rate, cache_dir=phone_call.clip_dir(self.state_root))
        from voicechat.listener import heard
        vc = self.cfg.get("voice") or {}
        c = phone_call.Call(send, self.voice.final, lambda t: self.voice_channel.ask(t, conversation=False),
                            self.voice_channel.next, self.tts,
                            heard=heard, clip_dir=phone_call.clip_dir(self.state_root), codec=request.query.get("codec"),
                            send_audio=lambda meta, audio: send_bin(phone_call.frame_audio(meta, audio)),
                            ack=bool(vc.get("call_ack", False)), backchannel=bool(vc.get("backchannel", True)), keep=self.voice_channel.siri.keep)
        pcm = asyncio.Queue()
        threading.Thread(target=lambda: [c.feed(b) for b in iter(lambda: asyncio.run_coroutine_threadsafe(
            pcm.get(), loop).result(), None)], name="call-feed", daemon=True).start()
        self.voice_channel.call_open()
        log.info("call open via=%s", request.headers.get("X-Forwarded-For", "local"))
        send({"type": "ready"})
        try:
            async for m in ws:
                if m.type == web.WSMsgType.BINARY:
                    pcm.put_nowait(m.data)
                elif m.type == web.WSMsgType.TEXT:
                    try:
                        c.control(json.loads(m.data))
                    except ValueError:
                        pass
        finally:
            pcm.put_nowait(None)
            c.close()
        return ws

    async def media(self, request):
        p = self.media_path(f"{request.match_info['day']}/{request.match_info['name']}")
        headers = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
        if request.query.get("s") in ("v", "f") and p.suffix.lower() in lean.VIDEO_TYPES:      # js/clips.js: a video's parts / the copy they are in
            info = await asyncio.get_running_loop().run_in_executor(lean.COVERS, lean.stream, p)
            if request.query["s"] == "v":
                return web.json_response({**info, "size": p.stat().st_size, "mime": mimetypes.guess_type(p.name)[0]})
            return web.FileResponse(lean.streamed(p), headers={**headers, "Content-Type": "video/mp4"}) if info else \
                web.json_response({"error": i18n.t("server.web.not_found")}, status=404)
        if request.query.get("first") in firstpage.MOST:        # the phone's picture of a PDF's first page
            made = firstpage.job(p, request.query["first"])
            pic = made and await asyncio.wrap_future(made)
            if not pic:
                return web.json_response({"error": i18n.t("server.web.not_found")}, status=404)
            headers["Cache-Control"] = "private, max-age=31536000, immutable" if HASHED.fullmatch(p.name) else "private, no-cache"
            return web.FileResponse(pic, headers={**headers, "Content-Type": "image/avif"})
        if "at" in request.query or request.query.get("s") in lean.COPIES:      # js/pics.js: an image's small copy / one piece of a file
            try:
                pool = lean.COVERS if request.query.get("s") in lean.COPIES and p.suffix.lower() in lean.VIDEO_TYPES else None
                data, total, kind, own = await asyncio.get_running_loop().run_in_executor(pool, lean.piece, p, request.query)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                return web.json_response({"error": str(e)}, status=400 if isinstance(e, ValueError) else 500)
            if p.suffix.lower() in (".html", ".htm", ".svg"):
                headers["Content-Security-Policy"] = SANDBOX_CSP
            return web.Response(body=data, content_type=kind, headers={**headers, "X-Total": str(total), **({"X-Original": "1"} if own else {})})
        # below the file itself goes out: kept for good when its name is its content's hash, else asked about each time (304)
        if HASHED.fullmatch(p.name):
            headers["Cache-Control"] = "private, max-age=31536000, immutable"
        elif not p.name.startswith(("rich-", "ini-")):
            headers["Cache-Control"] = "private, no-cache"
        if p.suffix.lower() in (".html", ".htm", ".svg"):
            headers["Content-Security-Policy"] = SANDBOX_CSP    # scripts in a page never run as this origin
        if request.query.get("dl") or request.query.get("as"):  # save button (dl=1) / system viewer: named after the caption
            name = re.sub(r'[\x00-\x1f/\\"]', "_", request.query.get("as") or p.name)[:150]
            if not name.lower().endswith(p.suffix.lower()):
                name += p.suffix
            kind = "attachment" if request.query.get("dl") else "inline"
            headers["Content-Disposition"] = f"{kind}; filename*=UTF-8''{quote(name)}"
        if p.suffix.lower() == ".pdf":
            if request.query.get("view"):   # the signed link's first stop: progress, then the system viewer (preview.py)
                title = re.sub(r"\.pdf$", "", request.query.get("as") or p.name, flags=re.I)
                qs = "&".join(x for x in request.query_string.split("&") if x and not x.startswith("view="))
                page = preview.loader_html(title, await self.blocking(preview.info, p), f"{request.path}?{qs}")
                return web.Response(text=page, content_type="text/html", headers={
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
                                               "style-src 'unsafe-inline'; connect-src 'self'"})
            gz = None
            if "gzip" in request.headers.get("Accept-Encoding", "").lower() and "Range" not in request.headers:
                gz = await self.blocking(preview.packed, p)
            if gz:
                headers.update({"Content-Type": "application/pdf", "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
                return web.FileResponse(gz, headers=headers)
        return web.FileResponse(p, headers=headers)

    async def media_info(self, request):
        """GET /api/media/<day>/<file>/info: what a file card shows (type, size, PDF pages) and how it previews; a PDF
 also gets "open", a signed link to the file that works without the cookie (the phone's system viewer)."""
        try:
            p = self.media_path(f"{request.match_info['day']}/{request.match_info['name']}")
        except ValueError:
            return web.json_response({"error": i18n.t("server.web.not_found")}, status=404)
        out = dict(await self.blocking(preview.info, p))
        if out.get("preview") == "pdf":
            firstpage.warm(p)           # an older message's file: its card is on a screen
            ref = f"{p.parent.name}/{p.name}"
            out["open"] = f"/api/media/{quote(p.parent.name)}/{quote(p.name)}?sig={preview.sign(ref)}&view=1"
            out["open_web"] = self.origin + out["open"]   # the iPhone app's relay page hands this one to Safari
            out["open_until"] = int(time.time()) + preview.LINK_TTL_S
        return web.json_response(out)

    async def events(self, request):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no"})
        try:
            await resp.prepare(request)
        except (ConnectionResetError, RuntimeError):   # the page left before the headers went out
            return resp
        q = asyncio.Queue()
        self.subscribers.add(q)
        panel = lean.PanelFeed(request.query.get("d") == "1", self.jobs.panel_key)
        self.panel_due.add(q)
        who = self.who(request)
        phone = who.endswith("iPhone")     # delivery record for the phone's pages (App / Safari), 
        told = None
        if phone:
            log.info("events open %s", who)
        try:
            await resp.write(b": hello\n\n")
            ui = lambda mods: f"data: {json.dumps({'type': 'ui', 'v': ui_version(), 'lang': i18n.lang(), **mods})}\n\n".encode()
            await resp.write(ui(await self.blocking(modules_api.stamp) if modules_api.some() else {}))
            ui_at = time.monotonic()
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20)
                    rows = ev["items"] if ev.get("type") == "jobs" else None
                    if rows is not None:
                        ev = panel.event(ev)
                    await resp.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                    if phone and rows is not None and (now := live_agents(rows)) != told:     # a clock or a brief moving is no new list
                        told = now
                        self.agents_sent(request, "event", rows)
                    if phone and ev.get("type") == "chat":
                        log.info("events delivered %s id=%s", who, (ev.get("item") or {}).get("id", "-"))
                except asyncio.TimeoutError:
                    pass
                # Also the keep-alive ping; sent every 20 s even under steady traffic (16 agents' steps never left the stream
                # quiet for 20 s, so an open page never saw a front-end fix,).
                if time.monotonic() - ui_at >= 20:
                    await resp.write(ui(await self.blocking(modules_api.stamp) if modules_api.some() else {}))
                    ui_at = time.monotonic()
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            self.subscribers.discard(q)
            self.panel_due.discard(q)
            if phone:
                log.info("events closed %s", who)
        return resp

    async def watch_funnel(self):
        """Every 5 min probe the public Funnel path the phone uses and re-apply the config when a network change broke it."""
        last = None
        while True:
            await asyncio.sleep(300)
            try:
                state, detail = await self.background(funnel.heal, self.port)
            except Exception as e:
                state, detail = "error", repr(e)
            if state in ("healed", "broken", "error") or (state != last and last is not None):
                log.warning("funnel %s: %s", state, detail) if state != "ok" else log.info("funnel ok again: %s", detail)
            last = state

    def scrub_secrets(self):
        """One pass over the chat records on the writer thread: a file still holding a known secret is cleaned through
 the ChatLog that owns it (memory first, then the file), or in place when no log of this service has it loaded."""
        store = self.gate_store
        if not secretgate.known(store) or not secretgate.ready(store):
            return set()
        owners = {log_.path: log_ for log_ in [*[r.chat for r in list(self.rooms.values())], self.mirror]}
        found = set()
        for p in secretgate.web_files(self.web_dir):
            owner = owners.get(p)
            if owner is None:
                found |= secretgate.scrub_file(p, store)
            elif secretgate.file_has(p, store):
                got = owner.scrub_secrets(store)
                log.warning("secretgate: %s cleaned in memory and on disk (%s)", p.name, ",".join(sorted(got)) or "file only")
                found |= got
        return found

    def unveil_records(self):
        """Veil reversals an agent queued for the chat logs it may not write (core/veil.py queue): each through the log
 that holds it in memory (ChatLog.unveil), or in place when none of this service has it loaded; writer thread only."""
        rows = veil.queued()
        if not rows:
            return []
        owners = {os.path.realpath(log_.path): log_ for log_ in [*[r.chat for r in list(self.rooms.values())], self.mirror]}
        stamp, done = datetime.now().strftime("%Y%m%d-%H%M%S") + "-unveil", []
        for path in sorted({r["path"] for r in rows}):
            owner = owners.get(os.path.realpath(path))
            if any(r.get("recode") for r in rows if r["path"] == path):
                v = owner.recode(stamp) if owner else dict(veil.recode([path]))[path]
                done.append({"path": path, "recode": True, "verdict": v})
            mine = [r for r in rows if r["path"] == path and not r.get("recode")]
            if mine:
                done += owner.unveil(mine, stamp) if owner else veil.unveil(mine, stamp)["rows"]
        veil.settle(rows, done)
        n = sum(r["verdict"] == "done" for r in done)
        log.info("veil: %d of %d queued phrases put back in the chat records", n, len(done))
        return done

    async def watch_secrets(self, every=SECRET_SWEEP_S):
        """Every EVERY seconds, the chat records are checked for known secrets (core.secretgate) on the writer thread, and
 veil reversals queued for them are put back (unveil_records)."""
        while True:
            await asyncio.sleep(every)
            try:
                await asyncio.get_running_loop().run_in_executor(_CHAT_IO, self.scrub_secrets)
            except Exception:
                log.exception("secretgate: chat record pass failed")
            try:
                await asyncio.get_running_loop().run_in_executor(_CHAT_IO, self.unveil_records)
            except Exception:
                log.exception("veil: queued reversals failed")

    async def watch_tunnel(self):
        """Keep the upload Quick Tunnel up: started at once, then checked every minute (dead child, new link address)."""
        if not self.tunnel or not self.tunnel.available():
            return
        atexit.register(self.tunnel.stop)
        while True:
            try:
                what = await self.background(self.tunnel.tick)
            except Exception as e:
                what = f"error {e!r}"
            if what:
                log.info("upload tunnel %s", what)
            await asyncio.sleep(60)

    async def watch_jobs(self):
        """Every second while a dispatched job is running, tail its log into its trace; every 10 s look for new ones.
 Every 2 s while a page is open, push the task panel if any job appeared, changed status or ended; a stream just
 opened gets it within a second, changed or not (the user frozen agents change nothing for hours and
 his phone, its one /api/jobs lost, kept showing none). A failed read leaves it owed for the next tick."""
        tick = 0
        while True:
            await asyncio.sleep(1)
            tick += 1
            try:
                if self.jobs.active() or tick % 10 == 0:
                    await self.background(self.jobs.poll, tick % 10 == 0)
                if self.subscribers and (tick % 2 == 0 or self.panel_due):
                    due = set(self.panel_due)       # opened before this read: what it returns is current for them
                    rows = await self.background(self.jobs.panel)
                    key, ev = self.jobs.panel_key(rows), {"type": "jobs", "items": rows}
                    if key != self.panel_key:
                        self.panel_key = key
                        self.publish(ev)
                    else:
                        for q in due & self.subscribers:
                            q.put_nowait(ev)
                    self.panel_due -= due
            except Exception:
                log.exception("job watcher tick failed")

    def saw_note(self, week, nid, stamp):
        """Every read of a week note goes through here: a stamp that differs from the one pages were last told about
 is pushed to every open page, the device that made the change included. Recording it silently instead (the
 old code) meant a write from one device was never announced to the other. Keyed by
 week, not note id: when note_write replaces a broken note the week moves to a new id, and keying by id took
 that as a first sighting, so pages kept the gutted read forever."""
        if not week or not nid or not stamp:
            return
        old, self.stamps[week] = self.stamps.get(week), (nid, stamp)
        if old is not None and old != (nid, stamp):
            self.publish({"type": "timeline", "note": nid, "stamp": stamp})

    def this_week(self):
        """(week, note id, stamp) of today's week note. Listing all notes on every 5 s poll doubled its Notes calls
 (2026-12-14 lag), so they are listed again only when today leaves the week, the note's stamp moved (a broken note
 is replaced under a new id while its old id still reads) or WEEK_LIST_SEC passed (a deleted note reads too).
 While the Notes database has not been written since, Notes is not asked at all (2026-12-16: 28% of a core)."""
        today, (n, stamp, at, was) = localtz.now().date(), getattr(self, "_week_note", None) or (None, "", 0, "")
        mark = notes_store.mark()           # before the read: a write during it shows at the next poll
        self._week_note = None              # a failed read lists again next time
        if n and n["start"] <= today <= n["end"] and time.monotonic() - at < WEEK_LIST_SEC \
                and (mark and mark == was or tl_service.stamp_of(n["id"]) == stamp):
            self._week_note = (n, stamp, at, mark)
            return n["start"].isoformat(), n["id"], stamp
        n = tl_service.note_for(tl_service.list_notes(), today)
        if not n:
            return None, None, ""
        stamp = tl_service.stamp_of(n["id"])
        self._week_note = (n, stamp, time.monotonic(), mark)
        return n["start"].isoformat(), n["id"], stamp

    def polled(self, week, nid, stamp):
        """A poll that found no note for this week is remembered, so the week's first row is news to open pages too."""
        if not nid:
            today = localtz.now().date()
            self.stamps.setdefault((today - timedelta(days=today.weekday())).isoformat(), ("", ""))
        self.saw_note(week, nid, stamp)

    async def watch_timeline(self):
        """While a page is open, poll this week's note every 5 s, so a change made outside the page (Discord,
 heartbeat, Notes itself) reaches it too."""
        while True:
            await asyncio.sleep(5)
            if not self.subscribers:
                continue
            try:
                self.polled(*await self.background(self.this_week))
            except Exception:
                continue

    # ------------------------------------------------------------ app

    async def service_worker(self, request):
        """static/sw.js at the root scope (a worker only controls pages under its own path), stamped with offline.html's
 mtime so a changed offline page installs a new worker (README 4.2.16)."""
        text = (STATIC / "sw.js").read_text(encoding="utf-8").replace(
            "__V__", str(int((STATIC / "offline.html").stat().st_mtime)))
        return web.Response(text=text, content_type="application/javascript", headers={"Cache-Control": "no-cache"})

    async def index(self, request):
        if onboard_api.pending(bool(self.auth.check(request.cookies.get(COOKIE)))):
            raise web.HTTPFound("/setup")
        return web.Response(body=await self.blocking(versioned_index), content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-cache"})

    def app(self):
        app = web.Application(middlewares=[self.guard], client_max_size=MAX_UPLOAD + 1024 * 1024)
        r = app.router
        r.add_get("/", self.index)
        r.add_get("/sw.js", self.service_worker)
        r.add_get("/api/health", self.health)
        r.add_get("/api/auth/state", self.auth_state)
        r.add_get("/api/about", self.about)
        r.add_get("/api/page", self.page_data)
        r.add_post("/api/auth/register/options", self.auth_register_options)
        r.add_post("/api/auth/register/verify", self.auth_register_verify)
        r.add_post("/api/auth/login/options", self.auth_login_options)
        r.add_post("/api/auth/login/verify", self.auth_login_verify)
        r.add_post("/api/auth/logout", self.auth_logout)
        r.add_get("/api/timeline/week", self.timeline_week)
        r.add_get("/api/timeline/stamp", self.timeline_stamp)
        r.add_post("/api/timeline/action", self.timeline_action)
        r.add_post("/api/timeline/say", self.timeline_say)
        r.add_get("/api/prefs", self.prefs)
        r.add_post("/api/prefs", self.prefs_change)
        r.add_post("/api/settings/language", self.set_language)
        r.add_get("/api/features", self.features_get)
        r.add_post("/api/features/{key}", self.features_set)
        r.add_get("/api/projects", self.projects)
        r.add_get("/api/heartbeat", self.heartbeat)
        r.add_get("/api/initiative", self.initiative)
        r.add_get("/api/conversations", self.conv_list)
        r.add_post("/api/conversations", self.conv_create)
        r.add_get("/api/conversations/search", self.conv_search)
        r.add_patch("/api/conversations/{id}", self.conv_change)
        r.add_delete("/api/conversations/{id}", self.conv_delete)
        r.add_get("/api/chat", self.chat_list)
        r.add_get("/api/chat/trace", self.chat_trace)
        r.add_post("/api/chat", self.chat_post)
        r.add_post("/api/chat/outage", self.chat_outage)
        r.add_post("/api/chat/upload", self.chat_upload)
        r.add_post("/api/chat/upload/chunk", self.chat_chunk)
        r.add_get("/api/chat/upload/route", self.upload_route)
        r.add_get("/api/chat/voice/live", self.chat_voice_live)
        r.add_post("/api/chat/voice/rec/{op}", self.chat_voice_rec)
        r.add_post(siri.PATH, self.voice_say)
        r.add_post(siri.NEXT_PATH, self.voice_next)
        r.add_get("/api/voice/shortcut", self.voice_shortcut)
        r.add_get("/api/voice/call", self.voice_call)
        r.add_get("/api/voice/meter", self.meter.stream)
        r.add_get("/api/chat/commands", self.chat_commands)
        r.add_post("/api/client/metrics", self.client_metrics)
        r.add_post("/api/client/agents", self.agents_shown)
        r.add_post("/api/device/report", self.device_report)
        r.add_get("/api/device", self.device_where)
        r.add_post("/api/presence", self.presence_report)
        r.add_get("/api/presence", self.presence_now)
        r.add_get("/api/push/key", self.push_key)
        r.add_post("/api/push/sub", self.push_sub)
        r.add_post("/api/push/unsub", self.push_unsub)
        r.add_get("/api/push/subs", self.push_subs)
        r.add_post("/api/push/ack", self.push_ack)
        r.add_post("/api/client/crash", self.client_crash)
        r.add_post("/api/client/error", self.client_error)
        r.add_get("/api/media/{day}/{name}", self.media)
        r.add_get("/api/media/{day}/{name}/info", self.media_info)
        r.add_get("/api/jobs", self.jobs_panel)
        r.add_post("/api/route", self.route_change)
        r.add_post("/api/incognito", self.incognito_open)
        r.add_post("/api/incognito/end", self.incognito_end)
        r.add_post("/api/incognito/{id}", self.incognito_say)
        r.add_post("/api/incognito/{id}/ai", self.incognito_ai)
        r.add_post("/api/incognito/{id}/file", self.incognito_file)
        r.add_get("/api/incognito/{id}", self.incognito_poll)
        r.add_get("/api/jobs/{id}", self.job_detail)
        r.add_get("/api/jobs/{id}/tty", self.job_tty)
        r.add_post("/api/jobs/{id}/tty/size", self.job_tty_size)
        r.add_post("/api/jobs/{id}/answer", self.job_answer)
        r.add_get("/api/events", self.events)
        onboard_api.wire(r, self.blocking)
        ai_api.wire(r, self.blocking)
        overseer_api.wire(r, self.blocking)
        modules_api.wire(r, self.blocking)
        report_api.wire(r, self.blocking, self.mirror.path.parent, self.cfg)
        r.add_static("/static/", STATIC, append_version=True)
        return app

    def adopt_main_chat(self):
        """Only in the process serving the page: the single main
 chat becomes conversation `home`, or messages it lacks are filled in (core/convs.py migrate); home reloaded."""
        if self.convs.migrate(self.mirror.path):
            self.rooms.pop(convs.HOME, None)
            self.home = self.room(convs.HOME)

    def serve_forever(self):
        """Blocking: run the server on its own event loop (called from the channel's receiver thread)."""
        self.adopt_main_chat()
        threading.Thread(target=self.title_sweep, name="conv-title-sweep", daemon=True).start()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        runner = web.AppRunner(self.app(), access_log=None)
        self.loop.run_until_complete(runner.setup())
        self.loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", self.port).start())
        log.info("web page on http://127.0.0.1:%s (public origin %s)", self.port, self.origin)
        self.loop.create_task(self.watch_timeline())
        self.loop.create_task(self.watch_funnel())
        self.loop.create_task(self.watch_tunnel())
        self.loop.create_task(self.watch_jobs())
        self.loop.create_task(self.watch_secrets())
        self.loop.run_forever()


# The main conversation's state and actions, as WebApp had them before there were several (tests and callers unchanged).
HOME_ATTRS = ("chat", "turn", "turn_lock", "done_trace", "lanes", "turn_seen", "done_turn", "bg", "bg_turns",
              "bg_save_due", "burst", "burst_timer", "deltas", "delta_due")
HOME_CALLS = ("post_chat", "flush_burst", "deliver", "post_said", "post_reply", "post_report", "post_route", "turn_alive",
              "progress", "flush_deltas", "turn_view")


def _forward(name, call):
    if call:
        return lambda self, *a, **k: getattr(self.home, name)(*a, **k)
    return property(lambda self: getattr(self.home, name), lambda self, v: setattr(self.home, name, v))


for _n in HOME_ATTRS:
    setattr(WebApp, _n, _forward(_n, False))
for _n in HOME_CALLS:
    setattr(WebApp, _n, _forward(_n, True))
