# SPDX-License-Identifier: MIT
"""A phone call with Tenth Legion (the user the phone is only a microphone and a speaker, everything else
runs on the Mac, and it must be a real conversation: the user can cut in while Tenth Legion talks, Tenth Legion backchannels while the user speaks).

The page (static/js/call.js) streams 16 kHz mono int16 PCM over a WebSocket (/api/voice/call) and plays what comes
back. Here, per call: the room's noise floor and an Endpointer (voicechat/endpoint.py) cut each utterance out of the
stream, Whisper (web/voice.py, the same worker hold-to-talk uses) turns it into text, the text goes into the shared
conversation through the Voice channel exactly like a Siri turn (Voice.ask / Voice.next: quick line, progress,
answer), and every line Tenth Legion says is synthesised with macOS `say` and sent back as AAC. Listening never stops:
an utterance that starts while Tenth Legion is speaking is a barge-in, the page has already stopped the audio on its own
detector (no network round trip) and the server drops what is still queued. Python 3.9 compatible.
"""
import audioop
import base64
import json
import logging
import re
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from array import array
from collections import deque
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402

log = logging.getLogger("tenthlegion.web.call")

RATE, FRAME_S = 16000, 0.08
FRAME_BYTES = int(RATE * FRAME_S) * 2
PREROLL_S = 0.4                 # kept before the detected start, so the first syllable is not cut off
SPEC_FRAMES = 9                 # after 0.72 s of quiet Whisper starts on the clip so far, before the end is certain
MIN_VOICED_S = 0.3              # loud time an utterance needs before it is transcribed
END_SILENCE_S = 1.1             # a natural pause (a filler like "um...") is shorter; the iOS dictation stopped at ~0.5 s
BACKCHANNEL = (i18n.t("server.call.backchannel"),)          # never a bare "ok": a string of them sounds like brushing the user off
ACKS = (i18n.t("server.call.backchannel"), i18n.t("server.call.ack_ok"))
GREET = i18n.t("server.call.greet")                 # said as soon as the call opens, so "Hey Siri, Tenth Legion" is answered at once
BC_AFTER_S, BC_GAP_S, BC_PAUSE = 8.0, 7.0, (5, 10)     # one "mm" in a 0.4-0.8 s pause of a turn already 8 s long


STRAY = re.compile(r"[\uff21-\uff3a\uff41-\uff5a]")   # Whisper large-v3-turbo writes a lone full-width "B" for some pauses


def clean(text):
    return STRAY.sub("", text or "").strip()


class Ulaw8k:
    """The page's wire format (call.js): 8 kHz G.711 mu-law, 8 KB/s. The phone-to-Mac leg runs at 9-35 KB/s
 (the Mac and the Funnel relay can be far apart), too slow for raw 16 kHz PCM (32 KB/s);
 Whisper is as accurate on it (95.0% vs 94.0% on the benchmark sentences). Decoded back to 16 kHz int16."""

    def __init__(self):
        self.state = None

    def __call__(self, data: bytes) -> bytes:
        pcm, self.state = audioop.ratecv(audioop.ulaw2lin(data, 2), 2, 1, 8000, RATE, self.state)
        return pcm


def level(pcm: bytes) -> float:
    """RMS of int16 little-endian PCM scaled to [-1, 1]."""
    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not a:
        return 0.0
    return (sum(x * x for x in a) / len(a)) ** 0.5 / 32768.0


class Tts:
    """macOS `say` to AAC; short fixed lines are made once and kept."""

    def __init__(self, voice="Tingting", rate=200, cache_dir=None, run=subprocess.run):
        self.voice, self.rate, self.run = voice, rate, run
        self.dir = Path(cache_dir or tempfile.gettempdir())
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cache, self.lock = {}, threading.Lock()

    def __call__(self, text, keep=False) -> bytes:
        if keep and text in self.cache:
            return self.cache[text]
        tmp = self.dir / f"tts-{uuid.uuid4().hex[:10]}"
        aiff, m4a = tmp.with_suffix(".aiff"), tmp.with_suffix(".m4a")
        try:
            self.run(["say", "-v", self.voice, "-r", str(self.rate), "-o", str(aiff), text], check=True, timeout=30,
                     capture_output=True)
            self.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "16000", str(aiff), str(m4a)], check=True,
                     timeout=30, capture_output=True)
            data = m4a.read_bytes()
        finally:
            for f in (aiff, m4a):
                try:
                    f.unlink()
                except OSError:
                    pass
        if keep:
            with self.lock:
                self.cache[text] = data
        return data


class Call:
    """One call. feed takes PCM from the page; send(dict) goes back to it. transcribe(wav path) -> text,
 ask(text) / next(id) are Voice.ask / Voice.next, tts(text, keep) -> audio bytes, heard(text) -> cleaned text."""

    def __init__(self, send, transcribe, ask, next_, tts, heard=lambda t: t.strip(), clip_dir=None, clock=time.time,
                 codec=None, send_audio=None, ack=False, backchannel=True):
        from voicechat import convo, endpoint
        self.ep_mod, self.convo_mod = endpoint, convo
        self.convo = convo.Conversation(clock)
        self.send, self.transcribe, self.ask, self.next, self.tts, self.heard = send, transcribe, ask, next_, tts, heard
        self.send_audio = send_audio or (lambda meta, audio: send({**meta, "b64": base64.b64encode(audio).decode()}))
        self.clock = clock
        self.dir = Path(clip_dir or tempfile.gettempdir())
        self.dir.mkdir(parents=True, exist_ok=True)
        self.buf = b""
        self.decode = Ulaw8k() if codec == "ulaw8k" else None
        self.ack_on, self.bc_on, self.bc_done = ack, backchannel, False   # voice.call_ack / voice.backchannel
        self.floor = endpoint.NoiseFloor()
        self.pre = deque(maxlen=endpoint.frames(PREROLL_S))
        self.ep, self.clip, self.started_at, self.last_bc, self.quiet, self.announced = None, [], 0.0, -1e9, 0, False
        self.n, self.loud = 0, 0         # frames seen (the stream's own clock), loud frames in this utterance
        self.spec = None                 # a Whisper pass started early on the clip so far: {"len", "done", "text"}
        self.playing = False            # the page says whether it is playing Tenth Legion's voice right now
        self.out = queue.Queue()        # (turn, text) lines to say, in order
        self.epoch = 0                  # bumped by a barge-in: lines queued before it are dropped
        self.closed = False
        from voicechat import activity
        self.beacon = activity.Beacon("call")
        self.stats = {"utterances": 0, "barge": 0, "sent": 0, "empty": 0}
        threading.Thread(target=self.speaker, name="call-speak", daemon=True).start()
        threading.Thread(target=self.warm, name="call-warm", daemon=True).start()

    def warm(self):
        """Greet, then make the short lines before they are needed, so the first "mm" is as quick as the rest."""
        self.say_now(GREET, kind="greet")
        for t in ACKS + BACKCHANNEL:
            try:
                self.tts(t, True)
            except Exception:
                return

    # ---------------------------------------------------------------- input

    def feed(self, data: bytes):
        self.beacon.beat(not self.closed, not self.closed)    # a live call holds service restarts (activity.py)
        self.buf += self.decode(data) if self.decode else data
        while len(self.buf) >= FRAME_BYTES:
            frame, self.buf = self.buf[:FRAME_BYTES], self.buf[FRAME_BYTES:]
            self.frame(frame)

    def frame(self, frame):
        lv = level(frame)
        self.n += 1
        if self.ep is None:
            self.pre.append(frame)
            self.floor.update(lv)
            on = max(self.ep_mod.MIN_LEVEL, 3.0 * self.floor.value)
            if lv >= on:
                self.ep = self.ep_mod.Endpointer(floor=self.floor.value, end_silence_s=END_SILENCE_S,
                                                 start_timeout_s=1.0, max_s=60.0)
                self.clip, self.started_at, self.quiet, self.announced, self.loud = list(self.pre), self.now(), 0, False, 0
                self.bc_done = False
                self.ep.feed(lv)
            return
        self.clip.append(frame)
        end = self.ep.feed(lv)
        self.loud += lv >= self.ep.on
        if self.ep.started:
            self.quiet = self.quiet + 1 if lv < self.ep.off else 0
            if self.quiet == 0:
                self.spec = None                    # he went on talking: an early pass is no good any more
            elif self.quiet == SPEC_FRAMES and self.loud * FRAME_S >= MIN_VOICED_S:
                self.speculate()
            if not self.announced:
                self.announced = True
                self.began()
            self.backchannel()
        if end is None:
            return
        ep, clip, spec = self.ep, self.clip, self.spec
        self.ep, self.clip, self.spec = None, [], None
        self.pre.clear()
        if end == self.ep_mod.Endpointer.NO_SPEECH or not ep.started:
            return
        voiced = self.loud * FRAME_S
        if voiced < MIN_VOICED_S:
            return                                  # a click or a cough: not worth a Whisper pass
        threading.Thread(target=self.utterance, args=(b"".join(clip), voiced, spec), name="call-utt", daemon=True).start()

    def speculate(self):
        spec = {"len": len(self.clip), "done": threading.Event(), "text": None}
        self.spec = spec
        pcm = b"".join(self.clip)

        def run():
            try:
                spec["text"] = self.whisper(pcm)
            except Exception as e:
                log.warning("call early transcribe failed: %s", e)
            spec["done"].set()
        threading.Thread(target=run, name="call-spec", daemon=True).start()

    def whisper(self, pcm):
        path = self.dir / f"call-{uuid.uuid4().hex[:10]}.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm)
        try:
            return self.transcribe(path) or ""
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def now(self):
        return self.n * FRAME_S

    def began(self):
        """Speech has really started: if Tenth Legion is talking, it is a barge-in (the page already went quiet)."""
        self.send({"type": "listening"})
        if self.playing or not self.out.empty():
            self.barge()

    def barge(self):
        self.epoch += 1
        self.stats["barge"] += 1
        self.playing = False
        self.send({"type": "stop"})

    def backchannel(self):
        """A short "mm" in a pause of a long turn: the user hears Tenth Legion is following (the phone's echo cancelling keeps it
 out of the microphone)."""
        now = self.now()
        lo, hi = BC_PAUSE
        if (self.bc_on and not self.bc_done and lo <= self.quiet <= hi and now - self.started_at >= BC_AFTER_S
                and now - self.last_bc >= BC_GAP_S and not self.playing):
            self.last_bc, self.bc_done = now, True              # at most once per utterance
            self.stats["backchannel"] = self.stats.get("backchannel", 0) + 1
            self.say_now(BACKCHANNEL[int(now) % len(BACKCHANNEL)], kind="backchannel")

    def utterance(self, pcm, voiced=1.0, spec=None):
        self.stats["utterances"] += 1
        if self.ack_on and voiced >= 0.5:       # off by default: the reply itself is the answer
            self.stats["ack"] = self.stats.get("ack", 0) + 1
            self.say_now(ACKS[self.stats["utterances"] % len(ACKS)], kind="ack")
        t0 = self.clock()
        raw = None
        if spec and spec["done"].wait(30) and spec["text"] is not None:
            raw, self.stats["early"] = spec["text"], self.stats.get("early", 0) + 1   # nothing loud came after it
        try:
            text = self.heard(clean(raw if raw is not None else self.whisper(pcm)))
        except Exception as e:
            log.warning("call transcribe failed: %s", e)
            text = ""
        self.send({"type": "heard", "text": text, "ms": int((self.clock() - t0) * 1000), "early": raw is not None})
        if not text:
            self.stats["empty"] += 1                # noise in a call is not "he went quiet": the call stays open
            return
        act, whole = self.convo.take(text)
        if act == "bye":
            self.queue_line(self.convo_mod.BYE)
            self.send({"type": "bye"})              # the page hangs up once the goodbye has been played
            return
        if act != "send":
            return                                  # "um" filler: held, joined to what the user says next
        self.stats["sent"] += 1
        self.turn(whole)

    def turn(self, text):
        """The text into the conversation like a Siri turn; every line said goes to the speaker in order."""
        try:
            r = self.ask(text)
        except Exception as e:
            log.warning("call ask failed: %s", e)
            self.queue_line(i18n.t("server.call.ask_failed"))
            return
        epoch = self.epoch
        while True:
            if r.get("speak") and not (self.epoch != epoch and r.get("end") != "yes"):
                self.queue_line(r["speak"])
            if r.get("end") == "yes" or self.closed:
                return
            r = self.next(r["id"])

    # ---------------------------------------------------------------- output

    def queue_line(self, text):
        self.out.put((self.epoch, text))

    def say_now(self, text, kind):
        try:
            self.send_audio({"type": "audio", "kind": kind, "text": text}, self.tts(text, True))
        except Exception as e:
            log.warning("call tts failed: %s", e)

    def speaker(self):
        while not self.closed:
            try:
                epoch, text = self.out.get(timeout=0.5)
            except queue.Empty:
                continue
            if epoch != self.epoch:
                continue                                    # he cut in after it was queued
            try:
                audio = self.tts(text)
            except Exception as e:
                log.warning("call tts failed: %s", e)
                continue
            if epoch == self.epoch:
                self.send_audio({"type": "audio", "kind": "say", "text": text}, audio)

    def control(self, msg):
        """A JSON message from the page: {"type": "playing", "on"} / {"type": "barged", "ms"} / {"type": "bye"}."""
        t = msg.get("type")
        if t == "playing":
            self.playing = bool(msg.get("on"))
        elif t == "barged":
            self.epoch += 1
            self.stats["barge"] += 1
            self.playing = False
            log.info("call barge-in on the phone after %s ms", msg.get("ms"))
        elif t == "bye":
            self.close()

    def close(self):
        self.closed = True
        self.beacon.beat(False)
        log.info("call closed: %s", self.stats)


def frame_audio(meta, audio) -> bytes:
    """One binary WebSocket message: b"JVA1", 4-byte big-endian JSON length, the JSON, the AAC bytes (no base64:
 the Mac-to-phone leg is as slow as the other way)."""
    head = json.dumps(meta, ensure_ascii=False).encode()
    return b"JVA1" + len(head).to_bytes(4, "big") + head + audio


def clip_dir(state_root) -> Path:
    return Path(state_root) / "media" / ".call"


def env_voice(cfg):
    vc = (cfg or {}).get("voice") or {}
    return vc.get("tts_voice", "Tingting"), int(vc.get("tts_rate", 200))

