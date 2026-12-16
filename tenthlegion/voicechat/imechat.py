# SPDX-License-Identifier: MIT
"""the wake phrase on the Mac, a full-duplex spoken conversation (trigger "ime", README.md 2.7).

The wake word (openWakeWord, wake.py) opens a conversation and Tenth Legion answers at once (a short "I'm here" reply). From then on the
same shared microphone stream goes to an input method's online streaming recognizer (doubao.py, a pluggable streaming recognizer; the shipped stub falls back to Whisper) in the background: no window, no keyboard, nothing in the foreground. Silero VAD and the words so
far decide when he has finished a turn (turn.py); the turn goes to the Voice channel like any spoken request, and
Tenth Legion's lines are said with `say` while the recognizer keeps listening (full duplex: his words over Tenth Legion stop it).
When nobody has spoken for idle_s (3 s: neither he nor Tenth Legion, and no first line still awaited) the conversation
closes; slow work goes on and its lines are still spoken, but answering needs the wake word again.

Out of speakers Tenth Legion's own voice reaches the microphone and the recognizer writes it down too, so text that repeats
what Tenth Legion just said is cut out (echo) before it can stop Tenth Legion or be sent. One thread owns all state
(ImeChat.loop); the recognizer runs on its own asyncio thread and posts its words; tests drive it with fake parts.
"""
import functools
import asyncio
import os
import difflib
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from voicechat import convo, macaudio, protocol, turn
from voicechat.listener import Listener, heard
from core import i18n  # spoken lines in the interface language; recognizers take every pack


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


TENTHLEGION = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
ECHO_N = 3                 # a run of this many characters also in what Tenth Legion said recently is echo
ECHO_TAIL_S = 2.5          # a line's echo can still arrive this long after it ended (recognizer latency)
REOPEN = ("reply", "route")  # a turn's answer: after it is said he may answer back without the wake word
BACKCHANNEL = tuple(i18n.pattern("patterns.voice.imechat.backchannel").split("|"))
PRE_ROLL = 13              # frames (~1 s) kept before he starts talking, replayed into a fresh recognizer session
ASR_IDLE_S = 4.0           # the online recognizer stops answering after ~5-20 s of silence: restart it after this
MERGE_S = 3.0              # words that follow a turn this soon, before its answer is heard, are the same turn
RESUME_S = 2.0             # a barge-in followed by nothing to send this long was false: the cut line is said again
TALK_CAP_S = 8.0           # VAD speech with no new words this long no longer holds the conversation open (a TV)
LINK_WAIT_S = 12.0         # a turn taken while the service restarts is held this long for the link to come back
RESUME_OPEN_S = 300.0      # a listener restarted within this of an open conversation reopens it, no wake word
MEETING_APPS = ("com.bytedance.inputmethod.doubaoime", "com.tencent.inputmethod.wetype")  # his own dictation is no meeting


def core(text):
    return "".join(ch for ch in (text or "") if ch not in convo.PUNCT + "\n\t")


def strip_echo(text, spoken):
    """TEXT with every run of >= ECHO_N characters that also occurs in SPOKEN (Tenth Legion's recent lines) removed."""
    t, ref = core(text), core("".join(spoken))
    if t and t in ref:
        return ""                                   # a short echo (the "I'm here" reply) is shorter than ECHO_N but whole
    if len(t) < ECHO_N or not ref:
        return t
    keep, i = [], 0
    while i < len(t):
        n = 0
        while i + n < len(t) and t[i:i + n + 1] in ref:
            n += 1
        if n >= ECHO_N:
            i += n
        else:
            keep.append(t[i])
            i += 1
    return "".join(keep)


def others_recording(recorders=macaudio.recorders):
    """Apps recording other than input-method dictation: a meeting or call is on."""
    return [r for r in recorders() if r not in MEETING_APPS]


class Asr:
    """The online recognizer on its own asyncio thread: start for a conversation, feed its audio, stop at the
 end. Words come back as ("asr", (gen, kind, data)) with kind partial / final / note / error; gen tells a stale
 conversation's words from the current one's."""

    def __init__(self, post, cred_path=None, url=None):
        for p in (str(TENTHLEGION / "vendor"), str(TENTHLEGION / "web")):
            if p not in sys.path:
                sys.path.append(p)                  # aiohttp lives with the service's vendored packages
        from voicechat import doubao
        self.doubao, self.post, self.url = doubao, post, url or doubao.WS_URL
        self.cred = cred_path or str(protocol.socket_path().parent / "doubao-credentials.json")
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="asr", daemon=True).start()
        self.d, self.gen = None, 0

    def start(self):
        self.gen += 1
        gen = self.gen
        d = self.doubao.Dictation(lambda kind, data: self.post(("asr", (gen, kind, data))), self.cred, url=self.url)
        self.d = d

        async def go():
            try:
                await d.start()
            except Exception as e:                  # noqa: BLE001 (any failure is reported, the conversation ends)
                self.post(("asr", (gen, "error", i18n.t("server.voice.imechat.asr_error", e=e))))
        asyncio.run_coroutine_threadsafe(go(), self.loop)
        return gen

    def feed(self, pcm):
        if self.d is not None:
            asyncio.run_coroutine_threadsafe(self.d.feed(pcm), self.loop)

    def stop(self):
        d, self.d = self.d, None
        if d is not None:
            asyncio.run_coroutine_threadsafe(d.close(), self.loop)


class NoWhisper:
    worker = None

    def warm(self):
        pass

    def transcribe(self, frames):
        pass


def silero():
    """Speech probability of one 80 ms frame (Silero VAD as shipped with openWakeWord, two 40 ms windows)."""
    from openwakeword.vad import VAD
    model = VAD()
    return lambda frame: float(model.predict(frame, frame_size=640))


class Mouth:
    """Speech through the long-lived synthesizer (mouth/, AVSpeechSynthesizer): a line starts within ~10 ms and stops
 at once, where `say` loads the voice again for every line (5.7-6.5 s for two characters on a busy Mac). Same face
 as listener.Speaker: say / ack / stop / cue, `proc` = the token of the line now playing, ("spoken", token) posted
 when it ends and ("voiced", token) when its first sound is out (for the timing log)."""
    BIN = HERE / "mouth" / "build" / "mouth"

    def __init__(self, post, acks=(), voice="Tingting"):
        from voicechat.listener import SOUNDS
        self.post, self.acks, self.n, self.sounds = post, list(acks), 0, SOUNDS
        self.p = subprocess.Popen([str(self.BIN), "--voice", voice], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1)
        self.tokens, self.proc, self.seq, self.lock = {}, None, 0, threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            tok = self.tokens.get(e.get("id"))
            if tok is None:
                continue
            if e.get("event") == "start":
                self.post(("voiced", tok))
            elif e.get("event") == "done":
                self.tokens.pop(e["id"], None)
                self.post(("spoken", tok))

    def _send(self, **msg):
        with self.lock:
            self.p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.p.stdin.flush()

    def say(self, text):
        self.stop()
        self.seq += 1
        self.proc = tok = object()
        self.tokens[self.seq] = tok
        self._send(say=text, id=self.seq)

    def ack(self):
        text = self.acks[self.n % len(self.acks)] if self.acks else i18n.t("server.voice.imechat.here")
        self.n += 1
        self.say(text)

    def stop(self):
        if self.tokens:
            self.tokens.clear()
            self._send(stop=True)

    def cue(self, name):
        subprocess.Popen(["afplay", f"/System/Library/Sounds/{self.sounds[name]}.aiff"])


class ImeChat(Listener):
    """The wake word opens a conversation, online ASR is its ear, idle_s of mutual silence closes it."""

    def __init__(self, wake, settings, asr=None, vad=None, recorders=macaudio.recorders, **kw):
        kw.setdefault("recognizer", NoWhisper())    # the online recognizer transcribes; no Whisper in this mode
        if "speaker" not in kw and Mouth.BIN.exists():
            box = []
            kw["speaker"] = Mouth(lambda ev: box[0](ev), settings["ack"], settings["tts_voice"])
        else:
            box = None
        super().__init__(wake, settings, **kw)
        if box is not None:
            box.append(self.q.put)
        self.asr = asr or Asr(self.q.put)
        self.vad = vad or silero()
        self.recorders = recorders
        self.turn = turn.Turn(self.clock, settings["ime_end_s"], settings["ime_trail_s"])
        self.gen = 0
        self.finals, self.partial, self.used, self.skip = [], "", 0, 0
        self.changed, self.sent_at, self.waiting_first, self.started_at, self.ready = 0.0, 0.0, False, 0.0, False
        self.spoken, self.current, self.cut, self.cut_at = [], "", "", 0.0
        self.taken = self.taken_raw = ""   # a piece sent while still a partial, until its final arrives
        self.owed = 0.0            # when the conversation closed with an answer still to come (0: none)
        self.answered = True       # the latest turn sent has had its answer (reply or route notice)
        self.turn_id, self.dead, self.filled = None, set(), False
        self.last_req, self.heard_answer = "", False    # the turn's words; whether any of its answer was said
        self.spoke_again = False   # the VAD heard him after the last turn went out
        self.ring, self.voice_end = [], 0.0     # pre-roll frames; when his last stretch of speech ended
        self.resumed_at = 0.0      # when he first spoke again after the last turn went out
        self.answer_done = True    # the last turn's answer was said to the end (not cut off by him)
        self.timing = {}           # this turn's moments (time.time) for the voice.log timing line
        self.fill_tok = self.line_tok = None

    # ------------------------------------------------------------ state
    @property
    def state(self):
        if self.speaking:
            return self.SPEAKING
        if not self.conv:
            return self.IDLE
        return self.WAITING if self.waiting_first else self.LISTENING

    def beyond_taken(self, text):
        """A revision of the piece already sent as a partial is not new
 speech: only what goes past it counts."""
        if not self.skip or len(core(self.taken)) < 4:
            return text
        m = difflib.SequenceMatcher(None, self.taken, text, autojunk=False)
        blocks = [b for b in m.get_matching_blocks() if b.size]
        if not blocks or blocks[0].a > 2 or blocks[0].b > 2 or sum(b.size for b in blocks) < 0.7 * len(self.taken):
            return text                             # not a revision anchored at its start: new speech, kept whole
        last = blocks[-1]                           # where the sent piece ends inside the revised text
        end = min(len(text), last.b + last.size + (len(self.taken) - last.a - last.size))
        rest = text[end:].lstrip('\uff0c,\u3002.\uff1f?\uff01! ')
        return rest if len(core(rest)) >= 2 else ""

    def exchange(self):
        """A spoken exchange is under way: he or Tenth Legion is talking, words wait to be sent or answered. An always-open
 conversation that is only listening to silence is not one (restarts may go ahead, voicechat/activity.py)."""
        return bool(self.speaking or self.pending or self.awaiting or self.waiting_first or self.changed
                    or self.turn.speaking or getattr(self, "held", None))

    def resume(self, prev):
        """PREV = this listener's last activity record (activity.last): a conversation that was open when the old
 process stopped is opened again silently, so a listener restart does not end it."""
        if prev and prev.get("open") and prev.get("pid") != os.getpid() and time.time() - prev.get("at", 0) < RESUME_OPEN_S:
            self.log("voice: listener restarted, conversation kept open (no wake word needed)")
            self.open()

    def fresh(self):
        """What he has said since the last turn was taken: finished pieces plus the piece still being recognized."""
        return "".join(self.finals[self.used:]) + self.partial

    def remember(self, text):
        """TEXT starts playing; its echo is matched until ECHO_TAIL_S after it ends (end time None while playing)."""
        now = self.clock()
        self.spoken = [(e, s) for e, s in self.spoken if e is not None and now - e < ECHO_TAIL_S] + [(None, text)]

    def ended(self):
        now = self.clock()
        self.spoken = [(now if e is None else e, s) for e, s in self.spoken]

    def mine(self, text):
        """TEXT without Tenth Legion's own voice in it (only out of speakers can that reach the mic)."""
        if self.output.kind == "headphones":
            return core(text)
        now = self.clock()
        return strip_echo(text, [s for e, s in self.spoken if e is None or now - e < ECHO_TAIL_S])

    # ------------------------------------------------------------ conversation
    def open(self):
        if not self.conv:
            self.log("voice: conversation open (online ASR)")
        self.owed = 0.0
        self.conv, self.last, self.started_at, self.ready = True, self.clock(), self.clock(), False
        self.finals, self.partial, self.used, self.skip, self.changed = [], "", 0, 0, 0.0
        self.waiting_first = False
        self.turn.reset()
        self.gen = self.asr.start()

    def close(self, cue="close"):
        if self.conv:
            self.log("voice: conversation closed")
            self.asr.stop()
            self.owed = self.clock() if not self.answered and cue == "close" else 0.0
        self.conv, self.waiting_first = False, False
        if cue:
            self.speaker.cue(cue)

    def on_wake(self):
        if self.speaking and self.output.kind != "headphones":
            return                                  # out of speakers that may be Tenth Legion's own voice saying its name
        if self.speaking:
            self.interrupt()
        elif self.conv:
            return
        if others_recording(self.recorders) and self.output.kind != "headphones":
            return self.log("voice: wake ignored, another app is recording (meeting)")
        self.open()
        self.speaker.ack()
        self.speaking = True                        # the ack: the idle clock waits until it is said
        self.remember(" ".join(self.s["ack"]))

    def on_frame(self, frame):
        woke = self.wake.feed(frame) and (not self.conv or self.speaking)
        if woke:
            self.on_wake()
        if not self.conv or woke:
            return
        was = self.turn.speaking
        talking = self.turn.feed(self.vad(frame))
        if talking and not was and self.voice_end and self.clock() - self.voice_end >= ASR_IDLE_S:
            self.restart_asr()                      # long quiet: a fresh session, with the second before he spoke
        else:
            self.asr.feed(bytes(frame))
        self.ring = (self.ring + [frame])[-PRE_ROLL:]
        if was and not talking:
            self.voice_end = self.clock()
        if talking and self.turn_id and not self.spoke_again:
            self.spoke_again, self.resumed_at = True, self.clock()
        if talking and (not self.changed or self.clock() - self.changed < TALK_CAP_S):
            self.last = self.clock()
        if talking and self.speaking and self.output.kind == "headphones" and self.s["barge_in"] and self.turn.run >= 3:
            self.cut_in()                            # in headphones his voice alone is proof enough

    def restart_asr(self):
        """after a long silence the old session no longer answers and the client
 only noticed 5 s into his speech, replaying just the last 3 s; now a new session starts the moment he does."""
        self.log("voice: speech after a long quiet: fresh recognizer session with pre-roll")
        self.asr.stop()
        self.gen = self.asr.start()
        self.partial, self.skip, self.taken, self.taken_raw = "", 0, "", ""
        for f in self.ring:
            self.asr.feed(bytes(f))

    def cut_in(self):
        self.log("voice: barge-in")
        self.cut, self.cut_at = self.current, self.clock()
        self.interrupt()
        self.ended()
        if self.turn_id and self.cut:
            self.answer_done = False
            self.dead.add(self.turn_id)             # the rest of that answer is dropped and its generation stopped
            stop = getattr(self.link, "stop", None)
            if stop:
                stop(self.turn_id)

    def speak_next(self):
        if self.pending and not self.speaking:
            text = self.pending.pop(0)
            self.speaking, self.current = True, text
            self.remember(text)
            self.speaker.say(text)
            if self.line_tok == "next" and self.turn_id:
                self.line_tok = self.speaker.proc

    def fill(self):
        """He has just stopped and the sentence sounds finished: a short sound at once (ime_fill), long before any
 model can answer; the fast voice's first sentence follows it."""
        self.filled = True
        self.timing = {"end": time.time() - self.turn.quiet_for(), "fill": time.time()}
        self.remember(self.s["ime_fill"])
        self.speaking, self.current = True, ""
        self.speaker.say(self.s["ime_fill"])
        self.fill_tok = self.speaker.proc

    def on_voiced(self, tok):
        if tok is self.fill_tok and "fill_voice" not in self.timing:
            self.timing["fill_voice"] = time.time()
        if tok is self.line_tok and "voice" not in self.timing:
            self.timing["voice"] = time.time()
            self.log_timing()

    def log_timing(self):
        t = self.timing
        ms = lambda a, b: f"{int((t[b] - t[a]) * 1000)}ms" if a in t and b in t else "-"
        self.log(f"voice: timing turn={self.turn_id} end->decide {ms('end', 'decide')} | end->first sound "
                 f"{ms('end', 'fill_voice')} (fill) | decide->first text {ms('decide', 'text')} | text->voice "
                 f"{ms('text', 'voice')} | end->answer voice {ms('end', 'voice')}")

    def on_spoken(self):
        self.speaking, self.last = False, self.clock()
        self.ended()
        self.speak_next()

    # ------------------------------------------------------------ the ear
    def on_asr(self, gen, kind, data):
        if gen != self.gen or not self.conv:
            return
        if kind == "error":
            self.log(f"voice: recognizer stopped: {data}")
            self.pending.append(i18n.t("server.voice.imechat.asr_lost"))
            self.close(cue=None)
            return self.speak_next()
        if kind == "partial":
            self.ready = True
            self.partial = self.beyond_taken(data or "")
        elif kind == "final":
            self.ready = True
            text = (data or {}).get("text") or ""
            if self.skip:
                rest = self.beyond_taken(text)      # its words were already sent while still a partial
                self.skip -= 1
                if not self.skip:
                    self.taken = self.taken_raw = ""
                if rest and core(rest):
                    self.finals.append(rest)        # only what he said past the piece already sent
            else:
                self.finals.append(text)
            self.partial = ""
        else:
            return
        said = self.mine(self.fresh())
        if not said:
            return                                  # only Tenth Legion's echo so far
        self.turn.touch()
        self.changed = self.last = self.clock()
        if self.speaking and self.s["barge_in"]:
            if len(said) >= (2 if self.output.kind == "headphones" else 4) and said not in BACKCHANNEL:
                self.cut_in()

    def take_turn(self):
        """He finished a turn: what he said since the last one goes out (or ends the conversation)."""
        raw, spoke_end = self.fresh(), time.time() - self.turn.quiet_for()
        if not self.filled:
            self.timing = {}
        self.filled = False
        self.taken = self.taken_raw + self.partial if self.skip else self.partial   # the sent piece still open
        self.taken_raw = self.taken
        self.used, self.skip = len(self.finals), self.skip + (1 if self.partial else 0)
        self.partial, self.changed = "", 0.0
        self.turn.reset()
        said = self.mine(raw)
        said = raw if said == core(raw) else said     # keep his punctuation unless echo was cut out
        req = heard(said, self.s["ack"]) if core(said) else ""
        self.log(f"voice: turn {raw!r} -> {req!r}")
        if not req or core(req) in BACKCHANNEL:
            return
        if convo.dismissed(req) or core(req) in _words("patterns.voice.imechat.stop"):
            self.interrupt()
            self.pending.append(convo.BYE)
            self.close(cue=None)
            return self.speak_next()
        if others_recording(self.recorders) and self.output.kind != "headphones":
            self.log(f"voice: another app is recording (meeting): not sending {req!r}")
            return
        self.cut, self.answered = "", False
        if self.continues():
            req = self.last_req + req                # he went on before hearing an answer: one turn, sent again
            self.log(f"voice: continued turn -> {req!r}")
        self.send(req, spoke_end)

    def send(self, req, spoke_end):
        old, tid = self.turn_id, self.link.say(req)
        self.last_req, self.heard_answer, self.spoke_again, self.answer_done = req, False, False, True
        if not tid:
            self.held = (req, spoke_end, self.clock())   # the service is restarting: sent once the link is back
            self.log(f"voice: service link down, turn held up to {LINK_WAIT_S:g} s: {req!r}")
            return
        if old and old not in self.dead:
            self.dead.add(old)                      # he spoke again before it finished: its late lines are stale
            stop = getattr(self.link, "stop", None)
            if stop:
                stop(old)
        self.turn_id = tid if isinstance(tid, str) else None
        self.timing.setdefault("end", spoke_end)
        self.timing["decide"] = time.time()
        self.awaiting += 1
        self.since = self.sent_at = self.clock()
        self.waiting_first = True

    def continues(self):
        """He went on with the same thing: he spoke again soon after the last piece went out, before its answer was
 said to the end (unheard, or cut off by him). A long account with pauses becomes one turn, sent whole."""
        if not (self.turn_id and self.spoke_again):
            return False
        unanswered = (not self.heard_answer and self.turn_id not in self.dead) or not self.answer_done
        return unanswered and self.resumed_at - self.sent_at < MERGE_S + 4.0 * (not self.answer_done)

    def on_link(self, msg):
        if msg.get("type") == "connected" and getattr(self, "held", None):
            req, spoke_end, _ = self.held
            self.held = None
            self.log("voice: service link back, sending the held turn")
            return self.send(req, spoke_end)
        if msg.get("turn") and msg["turn"] in self.dead:
            return                                  # a line of a turn he cut off or talked past
        if msg.get("type") == "speak" and msg.get("turn") == self.turn_id:
            self.heard_answer = True
        if msg.get("type") == "speak" and msg.get("turn") == self.turn_id and "text" not in self.timing:
            self.timing["text"] = time.time()
            self.line_tok = "next"
        if msg.get("type") in ("speak", "idle"):
            self.waiting_first = False
        reopen = (msg.get("type") == "speak" and msg.get("kind") in REOPEN and msg.get("text") and not self.conv
                  and self.owed and self.clock() - self.owed < self.s["reply_timeout_s"])
        if msg.get("type") == "idle" or msg.get("kind") in REOPEN:
            self.answered = True
        if reopen:
            self.log("voice: the answer came after the conversation closed: listening again while it is said")
            self.open()                             # he answers back within idle_s of it ending, no wake word
        super().on_link(msg)

    def tick(self):
        now = self.clock()
        if self.awaiting and now - self.since > self.s["reply_timeout_s"]:
            self.awaiting = 0
        if self.waiting_first and now - self.sent_at > self.s["ime_quick_wait_s"]:
            self.waiting_first = False
        if getattr(self, "held", None) and now - self.held[2] > LINK_WAIT_S:
            self.held = None
            self.pending.append(i18n.t("server.voice.imechat.no_service"))
            self.speak_next()
        if self.cut and not self.turn.speaking and not self.changed and now - self.cut_at >= RESUME_S:
            self.log("voice: false barge-in, saying the cut line again")
            self.pending.insert(0, self.cut)
            self.cut = ""
            self.speak_next()
        if not self.conv:
            return
        if (self.s["ime_fill"] and self.changed and not self.filled and not self.speaking and not self.turn.speaking
                and self.turn.quiet_for() >= self.s["ime_fill_s"] and not turn.trailing(self.fresh())
                and core(self.mine(self.fresh()))):
            if not self.continues():
                self.fill()                         # a sound at once; the words go out once they stand still
        if self.changed and self.turn.done(self.fresh(), not self.partial, now - self.changed):
            self.take_turn()
        if not self.conv:
            return
        talking = self.speaking or self.pending or self.waiting_first or self.changed or self.turn.speaking
        idle = self.s["ime_idle_s"]                 # 0: open until he ends it
        if idle and not talking and now - self.last >= idle:
            self.close()

    def handle(self, ev):
        if ev[0] == "voiced":
            return self.on_voiced(ev[1])
        if ev[0] == "asr":
            self.on_asr(*ev[1])
            self.tick()
            self.show()
        else:
            super().handle(ev)

    def loop(self):
        while True:
            try:
                self.handle(self.q.get(timeout=0.1))
            except queue.Empty:
                self.tick()
                self.show()


def check(settings):
    """The VAD loads and the online recognizer opens a session: printed like listener.check."""
    ok = True
    try:
        silero()
        print("ok   Silero VAD loads (end of turn)")
    except Exception as e:                          # noqa: BLE001
        ok = False
        print(f"FAIL Silero VAD: {e}")
    got = queue.Queue()
    try:
        a = Asr(got.put)
        a.start()
        a.feed(b"\0\0" * 16000)
        try:
            ev = got.get(timeout=6)[1]
            ok = ok and ev[1] != "error"
            print(("ok   " if ev[1] != "error" else "FAIL ") + f"online recognizer answered: {ev[1]} {ev[2]!r}")
        except queue.Empty:
            print("ok   online recognizer: no error in 6 s (silence gives no words)")
        a.stop()
    except Exception as e:                          # noqa: BLE001
        ok = False
        print(f"FAIL online recognizer: {e}")
    return 0 if ok else 1
