# SPDX-License-Identifier: MIT
"""The voice chat as a chat channel. Two ears feed it: "Hey Siri" on the iPhone (a Shortcut posting to the web server's
/api/voice/say, answered by ask) and the Mac listener (voicechat/listener.py, over a unix socket). Like the web page it
has no session of its own: spoken messages join the conversation of the channel it shares with (Discord by default).
Every reply is said as a short brief (voicechat/brief.py) and shown in full on that channel, with what the user said."""

import dataclasses
import logging
import os
import queue
import re
import socket
import sys
import threading
import time
import uuid

import ai
from core import home as jvhome  # noqa: E402 (the data root)
from core.claude import claude_env
from core import i18n, owner, localtz
from core.config import TENTHLEGION

from .base import Channel

sys.path.insert(0, str(TENTHLEGION))
from voicechat import brief, convo, protocol, quick as quick_layer, switch, talker as talker_layer  # noqa: E402

log = logging.getLogger("tenthlegion.channels.voice")


#: a spoken turn that states steps and asks for a check
CHECK_SCOPE = (i18n.t("prompts.voice_channel.check_scope"))

# was answered by stopping the listener and "type to say turn voice on and I will start it";
VOICE_OFF_SCOPE = (i18n.t("prompts.voice_channel.voice_off_scope", TENTHLEGION=TENTHLEGION))


class Voice(Channel):
    name = "voice"
    CHAT = "voice"                           # the chat id spoken messages carry, so replies come back here

    def __init__(self, cfg, state_dir):
        vc = cfg.get("voice") or {}
        self.cfg = cfg
        self.share_with = vc.get("share_session_with", "discord")
        self.session_key = "voice"           # replaced by main with the shared channel's chat id
        self.mirror = None                   # set by build_channels: the channel that shows the full text
        self.web = None                      # set by build_channels: the web page, where voice turns also show
        self.web_turn = False                # this spoken turn holds the web page's "working" state, see web_progress
        self.path = protocol.socket_path(state_dir)
        self.state_dir = state_dir
        self.warm_lane = self.cool_lane = None   # set by ChatWorker.attach: its voice session, kept warm while wanted
        self.clients, self.waiters, self.lock = set(), [], threading.Lock()
        self.deliver = None                  # the chat worker's inbox, set when run starts
        self.first_s = float(vc.get("siri_first_s", 15))  # Hey Siri: the first line is back well inside the URL timeout
        self.next_s = float(vc.get("siri_next_s", 20))    # each later poll: a keep-alive line if nothing came by then
        self.turn_s = float(vc.get("siri_turn_s", 300))   # a Siri turn stops polling after this long
        self.turns = {}
        self.siri = convo.Conversation()     # the Shortcut's rounds: fragments joined, empties counted, dismissal ends it
        self.origin = "phone"                # where the latest spoken request came from: its replies are said there
        self.claude_bin = ai.bin("judge", cfg.get("claude_bin", "claude"))
        self.quick = quick_layer.Warm(self.claude_bin, claude_env) if vc.get("quick", True) else None
        # the Mac conversation's own fast dialogue loop (voicechat/talker.py); the phone keeps the one-line quick tier
        self.talker = talker_layer.Talker(self.claude_bin, claude_env, recent_path=jvhome.context("RECENT.md"),
                                          log=log.info) if vc.get("talker") else None   # on in config.local.json
        self.narrator = quick_layer.Narrator()
        self.brain_turn = None               # the Doubao fast voice's turn the main session is working on now
        self.aloud = quick_layer.Aloud()
        self.longstep = quick_layer.LongStep()  # a tool call still running after a few seconds: say what it waits on
        self.early = quick_layer.VoiceLine()  # the reply's 🔊 line, said piece by piece as it is written (2.12)
        self.early_said = ""                 # pieces of the 🔊 line already said this turn: the turn's end adds the rest
        self.open_turns = []                 # brain turns received since the last reply: one reply answers them all
        self.frags, self.frag_timer = [], None   # his ASR pieces not shown yet: the merged turn replaces them

    @property
    def chat_id(self):
        return None                          # broadcasts already reach the shared channel; only replies are spoken

    @property
    def heartbeat_chat_id(self):
        return None                          # heartbeat reports are never read aloud

    def probe(self):
        return f"voice: {self.path}"

    def push(self, msg, to=None):
        """TO: "phone" (Siri / call turns waiting here), "mac" (the listener on the socket), None both."""
        data = protocol.encode(msg)
        with self.lock:
            for w in self.waiters if to in (None, "phone") else ():
                w.put(msg)
            for c in list(self.clients) if to in (None, "mac") else ():
                try:
                    c.sendall(data)
                except OSError:
                    self.clients.discard(c)

    def speak(self, text, kind, turn=None, full=None, **extra):
        """A turn's lines are said only on the device he spoke into; dispatch reports go to every ear. TURN (the
 request id) lets the Mac drop the rest of a turn he cut off."""
        if text:
            if not turn and kind in ("reply", "route", "progress", "rest"):
                turn = self.open_turns[0] if self.open_turns else self.brain_turn   # the turn it answers, not the latest
            covers = [t for t in self.open_turns if t != turn] if kind in ("reply", "rest") else []
            msg = {"type": "speak", "text": text, "kind": kind, **({"turn": turn} if turn else {}),
                   **({"covers": covers} if covers else {}), "at": time.time(), **extra,
                   **({"full": full} if full and full != text else {})}   # the whole reply, for reading out
            self.push(msg, None if kind == "report" else self.origin)
            if self.talker and kind in ("reply", "report", "route"):
                self.talker.note(i18n.t("prompts.voice_channel.bg_label"), text)       # the slow layer's news joins the fast voice's context

    def show(self, method, *args):
        """Mirror to the shared channel (METHOD of Channel) so the full text is on screen, and to the web page's
 conversation marked as voice; a failure only logs."""
        for ch in {id(c): c for c in (self.mirror, self.web) if c}.values():
            try:
                getattr(ch, method)(ch.chat_id, *args, **({"voice": True} if ch is self.web else {}))
            except Exception:
                log.exception("voice mirror to %s failed", ch.name)

    def show_said(self, text):
        """What the user said: a quoted line on the shared channel, the user's own message (marked as voice) on the web page; the same
 words twice within 5 s (the Doubao voice log and its hand-over to the brain) are shown once."""
        last, self._said = getattr(self, "_said", ("", 0.0)), (text, time.time())
        if text == last[0] and time.time() - last[1] < 5:
            return
        if self.mirror and self.mirror is not self.web:
            try:
                self.mirror.send(self.mirror.chat_id, i18n.t("server.voice_channel.mirror_said", text=text))
            except Exception:
                log.exception("voice mirror to %s failed", self.mirror.name)
        if self.web:
            try:
                self.web.said(text)
            except Exception:
                log.exception("voice mirror to web failed")

    def log_turn(self, who, text):
        """One spoken line of the Doubao realtime voice (voicechat/realtime.py): his words as his voice message, its
 reply as a voice reply, the same way the old fast tier showed them; nothing goes to the main session."""
        if not text:
            return
        if who == "he":
            self.hold_frag(text)
        else:
            self.show("send", i18n.t("server.voice_channel.doubao_reply", text=text))

    FRAG_S = 10.0           # his pieces wait for the brain's merged turn (brain.TRAIL_S 6 s + its send) before showing

    def hold_frag(self, text):
        """two ASR pieces and their merged turn showed as three rows; pieces wait FRAG_S, the merged
 turn (think) replaces them, else they show joined as one row."""
        with self.lock:
            self.frags.append(text)
            if self.frag_timer:
                self.frag_timer.cancel()
            self.frag_timer = threading.Timer(self.FRAG_S, self.flush_frags)
            self.frag_timer.daemon = True
            self.frag_timer.start()

    def flush_frags(self, merged=None):
        """Show the waiting pieces as one row, or drop them when MERGED (the brain's turn) already holds them."""
        with self.lock:
            frags, self.frags = self.frags, []
            if self.frag_timer:
                self.frag_timer.cancel()
                self.frag_timer = None
        squash = lambda t: re.sub(r"\s", "", t or "")
        if frags and not (merged and all(squash(f) in squash(merged) for f in frags)):
            self.show_said("".join(frags))

    @staticmethod
    def with_brief(text, said):
        return text if brief.VOICE_LINE.search(text or "") or not said else f"🔊 {said}\n\n{text}"

    def say_reply(self, said, full, streamed=False, note=""):
        """The turn's reply: its 🔊 line was said already as it was written (progress), so only the rest is sent, for
 a turn that asked to have something read out; else the line itself. NOTE (memory saved / lesson saved) follows it."""
        if self.early_said and streamed:
            if full and full != said:
                self.speak(full, "rest")
        else:
            self.speak(said, "reply", full=full)
        if note and self.brain_turn and note not in said:
            self.speak(note, "reply", part=True)    # the same reply's last piece: queued behind the line
        self.early_said, self.open_turns = "", []

    def send(self, chat_id, text):
        if chat_id is None:
            return
        said = brief.whole_line(text) if self.brain_turn else brief.spoken(text)
        self.say_reply(said, brief.full(text), bool(brief.VOICE_LINE.search(text or "")), brief.memo(text))
        self.show("send", self.with_brief(text, said))

    def send_rich(self, chat_id, reply):
        if chat_id is None:
            return
        said = brief.whole_line(reply.plain()) if self.brain_turn else brief.spoken(reply.plain())
        self.say_reply(said, brief.full(reply.plain()), bool(brief.VOICE_LINE.search(reply.plain() or "")), brief.memo(reply.plain()))
        self.show("send_rich", dataclasses.replace(reply, text=self.with_brief(reply.text, said)))

    def send_report(self, chat_id, text, job, reply=None):
        self.speak(brief.report_brief(text, job), "report")
        self.show("send_report", text, job, *([reply] if reply is not None else []))

    def send_route(self, chat_id, text, rec, options):
        self.speak(brief.route_brief(text), "route")
        self.show("send_route", text, rec, options)

    def progress(self, chat_id, event):
        self.web_progress(event)
        if event.get("type") == "start":
            self.early.reset()
            self.early_said = ""
        for piece in self.early.feed(event):         # voice starts with the text, not after the line
            said = brief.clean(piece).strip()
            if said and self.brain_turn:
                self.early_said += said
                log.info("voice 🔊 piece %.2fs after its text showed: %s", time.time() - self.early.shown, said[:40])
                self.speak(said, "reply", part=True, shown=self.early.shown)
        for line in self.aloud.feed(event):
            self.narrator.note()
            self.speak(line, "progress")
        delay = self.longstep.watch(event)
        if delay is not None:
            self.long_later(event.get("id"), delay)
        if event.get("type") == "tool":
            self.speak(self.narrator.step(event), "progress")
        elif event.get("type") == "start":
            self.push({"type": "thinking"})
        elif event.get("type") == "end" and not event.get("has_reply"):
            self.open_turns = []
            self.push({"type": "idle"})

    def long_later(self, tid, delay):
        """Ask LongStep about tool TID after DELAY seconds; it says a line while the call still runs (no event comes
 from a blocking tool, so a timer has to)."""
        def fire():
            line, again = self.longstep.due(tid)
            if line:
                log.info("voice long step %s: %s", tid, line)
                self.narrator.note()
                self.speak(line, "progress")
            if again is not None:
                self.long_later(tid, again)
        t = threading.Timer(delay, fire)
        t.daemon = True
        t.start()

    def web_progress(self, event):
        """A spoken turn shows "Tenth Legion working" on the web page like a typed one; it takes the page's live turn only when no typed turn holds it, and gives it back at its end."""
        app = getattr(self.web, "app", None)
        if app is None:
            return
        kind = event.get("type")
        if kind == "start" and app.turn is None:
            self.web_turn = True
        if self.web_turn:
            try:
                self.web.progress(self.web.chat_id, event)
            except Exception:                       # noqa: BLE001 (the page must never break a spoken turn)
                log.exception("voice turn progress to the web page failed")
            if kind == "end":
                self.web_turn = False

    def download(self, att, dest_dir):
        raise ValueError("voice messages carry no attachments")

    def message(self, text, sender, mid=None, date=None):
        return {"channel": self.name, "chat_id": self.CHAT, "session_key": self.session_key,
                "message_id": str(mid or int(time.time() * 1000)), "sender_id": "voice", "sender": sender,
                "date": date or time.time(), "text": text, "quoted": None, "attachments": []}

    def think(self, text, sender, on_message, mid=None, date=None, context=""):
        """A turn the Doubao fast voice handed to the brain (voicechat/brain.py): straight to the main session, with
 what was just said aloud, so the brain answers in context; its spoken lines carry this turn's id."""
        self.origin, self.brain_turn = "mac", mid
        self.open_turns = (self.open_turns + [mid])[-6:] if mid else self.open_turns
        self.flush_frags(text)
        self.show_said(text)
        self.narrator.reset()
        self.aloud.reset()
        stamp = localtz.now().strftime("%H:%M")            # his wall clock (core/localtz.py)
        body = i18n.t("prompts.voice_channel.said_body", stamp=stamp, text=text)           # his words as said, for Tenth Legion to act on or assign
        body += i18n.t("prompts.voice_channel.said_context", context=context) if context else ""
        body += "\n\n" + CHECK_SCOPE
        body += "\n\n" + VOICE_OFF_SCOPE if re.search(i18n.pattern("patterns.voice_channel.voice_off"), text or "") else ""
        on_message(self.message(body, sender, mid, date))

    def fast(self, text, sender, on_message, mid=None, date=None):
        """A Mac turn: the fast voice answers at once, sentence by sentence (voicechat/talker.py); what needs tools or
 a dispatch it hands on in one sentence and the main session takes his words as before."""
        self.origin = "mac"
        self.show_said(text)
        tid = mid or uuid.uuid4().hex[:12]
        try:
            r = self.talker.turn(tid, text, lambda s: self.speak(s, "quick", tid))
        except Exception:                           # noqa: BLE001 (a broken fast voice must not lose his words)
            log.exception("voice talker failed")
            r = {"text": "", "handoff": True, "cancelled": False}
        log.info("voice talker first_ms=%s ms=%s handoff=%s cancelled=%s say=%r", r.get("first_ms"), r.get("ms"),
                 r.get("handoff"), r.get("cancelled"), r.get("text"))
        if r.get("text"):
            self.show("send", i18n.t("server.voice_channel.fast_reply", text=r['text']))
        if r.get("cancelled") and not r.get("handoff"):
            return
        if r.get("handoff") or not r.get("text"):
            self.narrator.reset()
            self.aloud.reset()
            on_message(self.message(text, sender, mid, date))
        else:
            self.push({"type": "idle", "turn": tid}, "mac")

    def take(self, text, sender, on_message, mid=None, date=None):
        """One spoken request: the fast model speaks first (voicechat/quick.py); a complete quick answer ends the turn
 there, anything else goes on to the main session with its holding line already said."""
        self.origin = "mac" if sender.endswith("(voice)") else "phone"
        self.show_said(text)
        q = self.quick(text, self.claude_bin, claude_env()) if self.quick else {"say": "", "final": False}
        log.info("voice quick final=%s ms=%s warm=%s cost=%s say=%r", q.get("final"), q.get("ms"), q.get("warm", False),
                 q.get("cost"), q.get("say"))
        if quick_layer.trusted(q, text):
            self.speak(q["say"], "reply")
            self.show("send", i18n.t("server.voice_channel.quick_reply", say=q['say']))
            return
        self.speak(q.get("say"), "quick")
        self.narrator.reset()
        self.aloud.reset()
        on_message(self.message(text, sender, mid, date))

    def ask(self, text, timeout=None, conversation=True):
        """Hey Siri: the first thing to say for TEXT, as soon as there is one; the Shortcut then calls next(id) while
 "mode" is "more" (holding line, progress, answer), dictates again on "listen" and stops on "bye", so one
 wake is one conversation until he dismisses Tenth Legion (convo.py). The phone call keeps its own Conversation."""
        if self.deliver is None:
            raise RuntimeError("voice channel is not running")
        if conversation:
            act, whole = self.siri.take(text)
            if act == "bye":
                if (text or "").strip():
                    self.show_said(text)
                self.show("send", f"🔊 {convo.BYE}")
                return {"id": "", "speak": convo.BYE, "done": True, "end": "yes", "mode": "bye"}
            if act != "send":
                return {"id": "", "speak": "", "done": True, "end": "yes", "mode": "listen"}
            text = whole
        tid, w = uuid.uuid4().hex[:12], queue.Queue()
        with self.lock:
            self.waiters.append(w)
            self.turns[tid] = {"q": w, "done": False, "born": time.time()}
        threading.Thread(target=self.take, args=(text, owner.sender("Siri"), self.deliver, tid), daemon=True).start()
        return {"id": tid, **self.collect(tid, timeout or self.first_s)}

    def next(self, tid, timeout=None):
        """What else to say in turn TID: blocks up to TIMEOUT for it; a quiet stretch says a keep-alive line."""
        if tid not in self.turns:
            return {"id": tid, "speak": "", "done": True, "end": "yes", "mode": "listen"}
        return {"id": tid, **self.collect(tid, timeout or self.next_s)}

    def collect(self, tid, timeout):
        t = self.turns[tid]
        said, end = [], time.time() + timeout
        while not t["done"]:
            left = end - time.time()
            if left <= 0 and said:
                break
            try:
                msg = t["q"].get(timeout=max(0.05, left))
            except queue.Empty:
                break
            if msg.get("type") == "speak":
                if not said:
                    end = min(end, time.time() + 0.3)              # what arrives together goes out together
                said.append(msg["text"])
                t["done"] = msg.get("kind") == "reply"
            elif msg.get("type") == "idle":
                t["done"] = True
        done = t["done"] or time.time() - t["born"] > self.turn_s
        if done:
            self.end_turn(tid)
        speak = "".join(said) or ("" if done else brief.STILL)
        return {"speak": speak, "done": done, "end": "yes" if done else "no", "mode": "listen" if done else "more"}

    def routed(self, chat_id, msg):
        """All of a Siri turn went to project agents: its route notice is queued already, so the phone stops polling."""
        with self.lock:
            t = self.turns.get(msg.get("message_id"))
        if t:
            t["q"].put({"type": "idle"})

    def end_turn(self, tid):
        with self.lock:
            t = self.turns.pop(tid, None)
            if t and t["q"] in self.waiters:
                self.waiters.remove(t["q"])

    def serve_client(self, conn, on_message):
        with self.lock:
            self.clients.add(conn)
        try:
            for msg in protocol.lines(conn):
                if msg.get("type") == "stop":
                    if self.talker:
                        self.talker.cancel(msg.get("id"))
                    if msg.get("id") and msg.get("id") == self.brain_turn:
                        self.brain_turn = None      # he called it off: its later lines are not that turn's any more
                    self.open_turns = [t for t in self.open_turns if t != msg.get("id")]
                    continue
                if msg.get("type") == "log":         # a Doubao realtime turn, shown in the voice log only
                    self.log_turn(msg.get("who"), (msg.get("text") or "").strip())
                    continue
                text = (msg.get("text") or "").strip() if msg.get("type") == "say" else ""
                if not text:
                    continue
                if msg.get("via") == "brain":
                    self.think(text, owner.sender("voice"), on_message, msg.get("id"), msg.get("date"), msg.get("context") or "")
                    continue
                go = self.fast if self.talker else self.take    # a thread each: a stop must reach a turn mid-stream
                threading.Thread(target=go, args=(text, owner.sender("voice"), on_message, msg.get("id"), msg.get("date")),
                                 name="voice-turn", daemon=True).start()
        finally:
            with self.lock:
                self.clients.discard(conn)
            conn.close()

    def keep_warm(self):
        while True:
            try:
                self.quick.keep()
            except Exception:
                log.exception("voice quick warm-up failed")
            time.sleep(60)

    def wanted(self):
        """the wake phrase is switched on (voicechat/switch.py): only then is anything kept running just for it."""
        return switch.wanted(self.state_dir)

    def call_open(self):
        """A phone call opens while the wake phrase is off: its session starts now, not at the first sentence."""
        if self.warm_lane and not self.wanted():
            threading.Thread(target=self.warm_lane, name="voice-lane-warm", daemon=True).start()

    def follow_switch(self, every=3.0):
        """Start and end what serves only the wake phrase (the Mac fast voice's primed processes, the always-on voice
 session) with the switch, without a service restart."""
        was = None
        while True:
            on = self.wanted()
            if on != was:
                try:
                    if self.talker:
                        self.talker.pool.keep() if on else self.talker.pool.close()
                    lane = None if was is None else self.warm_lane if on else self.cool_lane   # at start attach did it
                    if lane:
                        lane()
                    if was is not None:
                        log.info("the wake phrase switched %s: fast voice and voice session %s", "on" if on else "off",
                                 "warming" if on else "closed")
                except Exception:
                    log.exception("following the the wake phrase switch failed")
                was = on
            time.sleep(every)

    def run(self, on_message):
        self.deliver = on_message
        if isinstance(self.quick, quick_layer.Warm):
            threading.Thread(target=self.keep_warm, name="voice-warm", daemon=True).start()
        threading.Thread(target=self.follow_switch, name="voice-switch", daemon=True).start()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.path))
        os.chmod(self.path, 0o600)
        srv.listen(4)
        log.info("voice link listening on %s", self.path)
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=self.serve_client, args=(conn, on_message), name="voice-client", daemon=True).start()
