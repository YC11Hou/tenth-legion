# SPDX-License-Identifier: MIT
"""the wake phrase through Doubao's end-to-end realtime voice model.

Fast tier only (the "good enough" version): the wake word opens one realtime session, microphone audio streams to it, its
own speech comes back as PCM and is played at once; its server-side VAD decides when he has finished, and when he
talks over it (ASRInfo) the playback is dropped on the spot. Once woken the session stays open until he ends it
(dismissal, brain.py) and is reopened if the server drops it, until mutual silence for
stay_idle_s closes it; with stay_open off, mutual silence for idle_s closes it. Each session's length goes into a usage ledger with a daily total.

Protocol: the vendor's official realtime_dialog demo (see the vendor's realtime dialog docs), framing
re-implemented over aiohttp (the service's vendored packages; no websockets package in this venv).
Config: config.local.json voice.doubao_realtime {api_key | app_id + access_key, speaker?, bot_name?, system_role?,
speaking_style?, idle_s?, daily_alert_min?}. Hooks for the slow tier: Session.say_text (ChatTTSText, event 500)
and Session.rag (ChatRAGText) let Claude's answer be spoken in the same voice.
"""
import asyncio
import gzip
import json
import os
import queue
import select
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parent.parent
for _p in (str(TENTHLEGION / "vendor"), str(TENTHLEGION)):
    if _p not in sys.path:
        sys.path.append(_p)

URL = "wss://openspeech.bytedance.com/api/v3/realtime/dialogue"
RESOURCE = "volc.speech.dialog"
APP_KEY = "PlgvMymc7f3tQnJ6"            # fixed value from the official doc
IN_RATE, OUT_RATE = 16000, 24000
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 persona and greeting in the interface language
REC_TZ = localtz.STORE
LEDGER = jvhome.own_state("doubao_realtime_usage.jsonl")
WAKE_CLIPS = jvhome.own_state("voicechat", "wake-clips")   # audio of wake attempts at / above threshold (wake.py)
DEFAULTS = {"speaker": "zh_male_yunzhou_jupiter_bigtts", "bot_name": "Tenth Legion", "idle_s": 8.0, "stay_open": True,
            "stay_idle_s": 120.0,       # stay_open still closes after this much mutual silence
            "half_duplex": "auto", "aec": True,
            "system_role": i18n.t("prompts.voice.realtime.system_role"),
            "speaking_style": i18n.t("prompts.voice.realtime.speaking_style"), "daily_alert_min": 60.0,
            "model": "1.2.1.1", "end_ms": 800,   # model 1.2.1.1 = O2.0, 2.2.0.0 = SC2.0; end_ms = pause that ends his turn
            "wake_cue": "Tink",         # system sound the moment the wake word is heard ("" = silent); 15 of 29 wakes he repeated it
            "wake_check": True,         # an ASR must hear the call before a wake opens the session (wakecheck.py)
            "greeting": i18n.t("prompts.voice.realtime.greeting")}   # said once when a wake opens the session, unless he is already talking
def _filled(d):
    from core import owner      # the owner's address in the persona and greeting (config `owner`)
    return {k: owner.fill(v) if isinstance(v, str) else v for k, v in d.items()}


DEFAULTS = _filled(DEFAULTS)
GREET_GRACE_S = 0.4        # after the wake word fires, the tail of "Tenth Legion" itself is not him talking on
GREET_RUN = 3              # this many 80 ms frames of speech in a row (local VAD) = he is already talking: no greeting
BACKLOG_WARN = 25          # queued mic items (~1 s in split mode) worth a log line: this process is falling behind
# client events
START_CONN, FINISH_CONN, START_SESS, FINISH_SESS, AUDIO, SAY_HELLO, TTS_TEXT, RAG_TEXT = 1, 2, 100, 102, 200, 300, 500, 502
# server events
SESS_STARTED, SESS_FINISHED, SESS_FAILED = 150, 152, 153
TTS_START, TTS_AUDIO, TTS_END = 350, 352, 359
ASR_INFO, ASR_TEXT, ASR_END = 450, 451, 459
CHAT_TEXT, CHAT_END = 550, 559


def settings():
    try:
        cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8"))["voice"]["doubao_realtime"]
    except (OSError, ValueError, KeyError):
        cfg = {}
    return _filled({**DEFAULTS, **cfg})


def frame(event, payload=b"", session=None, audio=False):
    """One client message: 4-byte header, event, optional session id, gzip payload (official protocol.py layout)."""
    head = bytes([0x11, (0b0010 if audio else 0b0001) << 4 | 0b0100, (0 if audio else 1) << 4 | 1, 0])
    body = gzip.compress(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    sid = b"" if session is None else len(session).to_bytes(4, "big") + session.encode()
    return head + event.to_bytes(4, "big") + sid + len(body).to_bytes(4, "big") + body


def parse(msg):
    """A server message as (event, payload); payload is dict, bytes (audio) or an error dict."""
    hsize, mtype, flags = msg[0] & 0x0F, msg[1] >> 4, msg[1] & 0x0F
    ser, comp, p = msg[2] >> 4, msg[2] & 0x0F, msg[hsize * 4:]
    if mtype == 0b1111:
        code, body = int.from_bytes(p[:4], "big"), p[8:]
        return -1, {"code": code, "error": (gzip.decompress(body) if comp == 1 else body).decode("utf-8", "replace")}
    if flags & 0b0010:
        p = p[4:]
    event = 0
    if flags & 0b0100:
        event, p = int.from_bytes(p[:4], "big"), p[4:]
    n = int.from_bytes(p[:4], "big", signed=True)
    if 0 <= n <= 64 and len(p) >= 8 + n:
        p = p[4 + n:]                                 # session id (connection-level events have none)
    body = p[4:4 + int.from_bytes(p[:4], "big")]
    if comp == 1:
        body = gzip.decompress(body)
    if ser == 1:
        try:
            return event, json.loads(body or b"{}")
        except ValueError:
            return event, {}
    return event, body


class Session:
    """One realtime session over one WebSocket; on_event(event, payload) is called from the asyncio thread."""

    def __init__(self, cfg, on_event):
        self.cfg, self.on_event = cfg, on_event
        self.sid, self.ws, self.http = str(uuid.uuid4()), None, None
        self.t_open = self.t_ready = 0.0

    async def start(self):
        import aiohttp
        self.t_open = time.monotonic()
        self.http = aiohttp.ClientSession()
        auth = ({"X-Api-Key": self.cfg["api_key"]} if self.cfg.get("api_key") else    # new console: one API key
                {"X-Api-App-ID": str(self.cfg["app_id"]), "X-Api-Access-Key": self.cfg["access_key"]})
        headers = {**auth, "X-Api-Resource-Id": RESOURCE, "X-Api-App-Key": APP_KEY, "X-Api-Connect-Id": str(uuid.uuid4())}
        self.ws = await self.http.ws_connect(URL, headers=headers, heartbeat=None, max_msg_size=0)
        await self.ws.send_bytes(frame(START_CONN, {}))
        await self.ws.receive()
        req = {"asr": {"extra": {"end_smooth_window_ms": int(self.cfg["end_ms"])}},
               "tts": {"speaker": self.cfg["speaker"],
                       "audio_config": {"channel": 1, "format": "pcm_s16le", "sample_rate": OUT_RATE}},
               "dialog": {"bot_name": self.cfg["bot_name"], "system_role": self.cfg["system_role"],
                          "speaking_style": self.cfg["speaking_style"],
                          "extra": {"strict_audit": False, "recv_timeout": 10, "input_mod": "audio",
                                    "model": self.cfg["model"]}}}
        await self.ws.send_bytes(frame(START_SESS, req, self.sid))
        while True:
            ev, data = parse((await self.ws.receive()).data)
            if ev == SESS_STARTED:
                break
            if ev in (-1, SESS_FAILED):
                raise RuntimeError(f"StartSession failed: {data}")
        self.t_ready = time.monotonic()
        return self

    async def recv_loop(self):
        import aiohttp
        async for m in self.ws:
            if m.type != aiohttp.WSMsgType.BINARY:
                break
            ev, data = parse(m.data)
            self.on_event(ev, data)
            if ev in (SESS_FINISHED, SESS_FAILED, -1):
                break

    async def audio(self, pcm):
        await self.ws.send_bytes(frame(AUDIO, pcm, self.sid, audio=True))

    async def say_text(self, text, start=True, end=True):
        await self.ws.send_bytes(frame(TTS_TEXT, {"start": start, "end": end, "content": text}, self.sid))

    async def rag(self, text):
        await self.ws.send_bytes(frame(RAG_TEXT, {"external_rag": text}, self.sid))

    async def close(self):
        try:
            if self.ws is not None and not self.ws.closed:
                await self.ws.send_bytes(frame(FINISH_SESS, {}, self.sid))
                await self.ws.send_bytes(frame(FINISH_CONN, {}))
                await self.ws.close()
        finally:
            if self.http is not None:
                await self.http.close()


GATE_TAIL_S = 0.8          # after Tenth Legion stops, the mic stays gated this long (the room's echo tail)
HEADSET = tuple(i18n.pattern("patterns.voice.realtime.headset").split("|"))


def default_devices():
    """CoreAudio's current default (input, output) device ids. PortAudio fixes its list when the process starts, so
 headphones plugged in later are never used until the listener restarts."""
    import ctypes
    import struct
    try:
        ca = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    except OSError:
        return None
    out = []
    for sel in (b"dIn ", b"dOut"):
        addr = struct.pack("III", int.from_bytes(sel, "big"), int.from_bytes(b"glob", "big"), 0)
        dev, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
        if ca.AudioObjectGetPropertyData(1, addr, 0, None, ctypes.byref(size), ctypes.byref(dev)):
            return None
        out.append(dev.value)
    return tuple(out)


class Player:
    """24 kHz s16le playback from a byte queue; flush drops everything not yet played (barge-in)."""

    def __init__(self, device=None):
        import sounddevice as sd
        self.buf, self.lock, self.played_at = bytearray(), threading.Lock(), 0.0
        try:
            name = sd.query_devices(device, "output")["name"]
        except Exception:                             # noqa: BLE001 - unknown: treat as a speaker (gate on)
            name = ""
        self.headset = any(w in name.lower() for w in HEADSET)
        self.stream = sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", blocksize=480,
                                         device=device, callback=self._fill)
        self.stream.start()

    def _fill(self, out, frames, t, status):
        n = frames * 2
        with self.lock:
            chunk, self.buf[:n] = bytes(self.buf[:n]), b""
        if chunk:
            self.played_at = time.monotonic()
        out[:len(chunk)] = chunk
        out[len(chunk):] = b"\x00" * (n - len(chunk))

    def feed(self, pcm):
        with self.lock:
            self.buf.extend(pcm)

    def flush(self):
        with self.lock:
            self.buf.clear()

    @property
    def busy(self):
        return bool(self.buf) or time.monotonic() - self.played_at < 0.15

    def close(self):
        self.stream.stop()
        self.stream.close()


AEC_BIN = Path(__file__).resolve().parent / "aec" / "build" / "aec"
AEC_WARM_S = 6.0           # Tenth Legion audio played before Apple's canceller has converged (measured: ~3 s leaks)


class EchoIO:
    """Mic and speaker through aec/ (one AVAudioEngine with Apple voice processing, the FaceTime echo canceller):
 Tenth Legion's own voice is removed from the mic, so on a loudspeaker he can talk over it. Same face as
 Player (feed / flush / busy / played_at / headset / close); start(post) streams ("frame", int16[1280]) mic frames
 like listener.open_mic. Follows the system default input / output devices."""

    READY_S = 12.0      # Apple's audio engine can deadlock while it starts (12/23): past this the caller takes the plain mic

    def __init__(self, binary=AEC_BIN):
        self.p = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        said = select.select([self.p.stderr], [], [], self.READY_S)[0]
        line = self.p.stderr.readline().decode(errors="replace") if said else f"nothing said in {self.READY_S:.0f} s"
        if '"ready"' not in line:
            self.p.kill()
            code = self.p.wait()
            raise RuntimeError(f"aec helper did not start: {line.strip() or code}")
        self.lock, self.until, self.played, self.played_at, self.headset = threading.Lock(), 0.0, 0.0, 0.0, False

    def start(self, post):
        import numpy as np

        def read():
            while True:
                b = self.p.stdout.read(2560)
                if len(b) < 2560:
                    break
                post(("frame", np.frombuffer(b, dtype=np.int16).copy()))
        threading.Thread(target=read, name="aec-mic", daemon=True).start()
        return self

    def _send(self, kind, body=b""):
        with self.lock:
            self.p.stdin.write(kind + len(body).to_bytes(4, "little") + body)
            self.p.stdin.flush()

    def feed(self, pcm):
        now, secs = time.monotonic(), len(pcm) / 2 / OUT_RATE
        self.until = max(self.until, now) + secs        # when what is queued has finished playing
        self.played += secs
        self._send(b"A", bytes(pcm))

    def flush(self):
        self.until = 0.0
        self._send(b"F")

    @property
    def warm(self):
        return self.played >= AEC_WARM_S

    @property
    def buf(self):
        return b"x" if time.monotonic() < self.until else b""

    @property
    def busy(self):
        now = time.monotonic()
        if now < self.until:
            self.played_at = now
        return now < self.until + 0.15

    def stop(self):
        self.close()

    def close(self):
        if getattr(self, "raw", None) is not None:
            self.raw.stop()
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.terminate()


def record_usage(seconds, log=print, alert_min=60.0):
    """Append one session to the ledger; return today's total minutes and log a warning past alert_min."""
    today = datetime.now(REC_TZ).strftime("%Y-%m-%d")
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"day": today, "at": datetime.now(REC_TZ).strftime("%H:%M:%S"), "s": round(seconds, 1)}) + "\n")
    total = sum(json.loads(l)["s"] for l in LEDGER.read_text(encoding="utf-8").splitlines()
                if l.strip() and json.loads(l).get("day") == today) / 60
    log(f"voice: doubao session {seconds:.1f}s, today {total:.1f} min" +
        (f" ⚠️ over daily alert {alert_min:.0f} min" if total >= alert_min else ""))
    return total


class RealtimeChat:
    """Wake word → one Doubao realtime session; mic frames in, its voice out; open until he ends it (stay_open)."""

    def __init__(self, wake, cfg=None, player=None, log=print, clock=time.monotonic):
        self.wake, self.cfg, self.log, self.clock = wake, cfg or settings(), log, clock
        self.q, self.player = queue.Queue(), player
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.sess, self.opening, self.last, self.timing = None, False, 0.0, {}
        self.retry_at, self.fails, self.redial = 0.0, 0, False
        self.devices, self.dev_at = default_devices(), 0.0   # a change (headphones in / out) restarts the listener
        self.split = False          # True with EchoIO: wake word on the raw mic, the session on the echo-cancelled one
        self.keep = False           # woken and not dismissed: stays open, reopened if the server drops it
        self.beacon = None          # activity.Beacon, set by main: switches wait for a gap between sentences
        self.retire = None          # handover.Retire, set by main
        self.brain = None           # brain.Brain, set by brain.attach
        self.standby_at = 0.0       # last look for an `activity.py standby` request
        self.transcript = None      # (who, text) -> None, set by main: each turn into the voice log (m.voice)
        self.heard_text, self.reply_text = "", ""
        self.frames, self.backlog_at = None, 0.0   # the mic queue run drains; last "falling behind" line
        self.checker = None         # wakecheck.AsrCheck, set by main: second stage of the wake word
        self.vad = None             # frame -> speech probability (Silero), set by main: is he talking before the greeting
        self.woke_at, self.talk_run, self.talked = 0.0, 0, False   # since the wake word fired: his speech heard locally
        self.greet = False          # a wake (not a redial / hand-over) is opening the session: greet him once

    def run(self, frames):
        """FRAMES: a queue of ("frame", int16 array) items (listener.open_mic posts these)."""
        from voicechat import meter
        self.frames = frames
        while True:
            try:
                kind, data = frames.get(timeout=0.5)
            except queue.Empty:
                kind = None
            if kind == ("wake" if self.split else "frame"):
                self.hear(data)                        # the raw mic: is he already talking before the greeting
            if kind == "frame":
                self.on_frame(data, wake=not self.split)
            elif kind == "wake" and self.sess is None and not self.opening:   # raw mic: only the wake word
                self.on_frame(data)
            self.tick()
            meter.feed(self, data if kind == "frame" else None)   # the voice window's live orb (meter.py)
            if frames.qsize() >= BACKLOG_WARN and self.clock() - self.backlog_at > 30:
                self.backlog_at = self.clock()
                self.log(f"voice: [{datetime.now(REC_TZ):%H:%M:%S}] mic queue {frames.qsize()} items behind "
                         f"(~{self.lag(frames.qsize()):.1f} s): this process is not keeping up (load?)")

    def lag(self, items):
        """Seconds of audio waiting in the queue: 80 ms items, two streams (raw + echo-cancelled) in split mode."""
        return items * (0.04 if self.split else 0.08)

    def on_frame(self, frame_, wake=True):
        woke = wake and self.wake.feed(frame_)
        if wake:
            self.note_wake()
        if woke and self.sess is None and not self.opening:
            self.opening = True
            self.woke_at, self.talk_run, self.talked = self.clock(), 0, False
            asyncio.run_coroutine_threadsafe(self._confirm(self.wake.recent() if self.checker else None), self.loop)
            return
        if self.sess is not None:
            if self.gated():                           # Tenth Legion is speaking: its own voice must not reach the ASR
                frame_ = frame_ * 0
            asyncio.run_coroutine_threadsafe(self.sess.audio(bytes(frame_)), self.loop)

    def hear(self, frame_):
        """Between the wake word and the greeting, local VAD on the raw mic: GREET_RUN frames of speech after the
 call's own tail mean he went straight on talking, so the greeting must not be said over him."""
        if self.vad is None or not self.woke_at or self.sess is not None or self.talked:
            return
        if self.clock() - self.woke_at < GREET_GRACE_S:
            return
        try:
            self.talk_run = self.talk_run + 1 if self.vad(frame_) >= 0.5 else 0
        except Exception:                             # noqa: BLE001 - no VAD verdict: the greeting goes ahead
            return
        self.talked = self.talk_run >= GREET_RUN

    async def _greet(self, s):
        """Once per wake: SayHello (300) has the session say the greeting word for word in its own voice. Skipped when
 he already went on talking; if he starts during it, ASR_INFO drops it (on_event, brain.silenced)."""
        text, self.greet, self.woke_at = (self.cfg.get("greeting") or "").strip(), False, 0.0
        if not text:
            return
        if self.talked:
            return self.log("voice: greeting skipped, he is already talking")
        await s.ws.send_bytes(frame(SAY_HELLO, {"content": text}, s.sid))
        self.log(f"voice: [{datetime.now(REC_TZ):%H:%M:%S}] greeted {text!r}")
        self.record("tenthlegion", text)

    async def _confirm(self, clip):
        """A wake from the model opens the session only once the ASR has heard the call in CLIP (wakecheck.py)."""
        if clip is not None:
            ok, text, why = await self.checker.check(clip)
            self.log(f"voice: [{datetime.now(REC_TZ):%H:%M:%S}] wake {'confirmed' if ok else 'REJECTED'} by ASR: {why}, "
                     f"heard {text!r}")
            if not ok:
                self.opening, self.woke_at = False, 0.0
                return
        self.last, self.keep, self.greet = self.clock(), True, True
        self.cue()
        await self._open()

    def note_wake(self):
        """One timestamped line per wake attempt, fired or missed: peak score, frames at / above the threshold against
 the patience needed, session state, queue backlog, mic overflows (he once had to call several times)."""
        a = getattr(self.wake, "attempt", None)
        if not a:
            return
        self.wake.attempt = None
        state = "open" if self.sess is not None else "opening" if self.opening else "idle"
        backlog = self.frames.qsize() if self.frames is not None else 0
        lost = sys.modules["voicechat.listener"].MIC_FLAGS["overflow"] if "voicechat.listener" in sys.modules else 0
        self.log(f"voice: [{datetime.now(REC_TZ):%H:%M:%S}] wake {'FIRED' if a['fired'] else 'miss'} peak {a['peak']:.2f}"
                 f" (threshold {a['threshold']}), {a['hits']}/{a['frames']} frames >= threshold, best run "
                 f"{a['best_run']}/{a['patience']}, session {state}{', in cooldown' if a['cooling'] else ''}, queue "
                 f"{backlog} items (~{self.lag(backlog):.1f} s behind), scoring {a['max_ms']:.0f} ms max/frame, "
                 f"mic overflows {lost}, trace {a.get('trace')}" + (f", clip {a['clip']}" if a.get("clip") else ""))

    def cue(self):
        """The wake word was heard: a short system sound, since the session itself stays silent until he speaks."""
        name = self.cfg.get("wake_cue")
        if name:
            try:
                subprocess.Popen(["afplay", f"/System/Library/Sounds/{name}.aiff"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def gated(self):
        """Half duplex while Tenth Legion speaks on a loudspeaker and GATE_TAIL_S after (its voice once came back through
 the mic, was taken as his and answered: a loop). With a headset (half_duplex "auto") he can still barge in."""
        mode, p = self.cfg.get("half_duplex", "auto"), self.player
        if not mode or p is None or (mode == "auto" and (getattr(p, "headset", False) or getattr(p, "warm", False))):
            return False                               # a headset, or the echo canceller has converged: full duplex
        return bool(getattr(p, "buf", b"")) or time.monotonic() - getattr(p, "played_at", 0.0) < GATE_TAIL_S

    def tick(self):
        busy = self.player is not None and self.player.busy
        if busy:
            self.last = self.clock()
        quiet = self.clock() - self.last > self.idle_limit()
        if self.sess is not None and quiet:
            self.close()
        elif self.keep and self.sess is None and not self.opening and quiet:
            self.keep = False                         # dropped during a long silence: wait for the wake word
            self.log("voice: doubao session dropped while idle, not reopening")
        elif self.keep and self.sess is None and not self.opening and self.clock() >= self.retry_at:
            self.opening, self.redial = True, True    # dropped under him: reopen, no wake word
            self.log("voice: doubao session dropped, reopening (he never ended it)")
            asyncio.run_coroutine_threadsafe(self._open(), self.loop)
        t = self.timing                               # in flight: he speaks, his answer is awaited or being said
        flight = busy or self.opening or ("speech" in t and ("asr_end" not in t or (
            "first_audio" not in t and self.clock() - t["asr_end"] < 10)))
        owed = self.brain is not None and self.brain.waiting()   # a handover in the gap before the
        flight = flight or owed                                    # brain's answer lost it: still in flight
        if self.clock() - self.standby_at > 1:   # `activity.py standby`
            self.standby_at = self.clock()
            from voicechat import activity
            if activity.standby_asked():               # a late answer must not reopen it; goodbye said first
                if self.brain is None or not self.brain.go_away(bye=self.sess is not None):
                    self.close("standby")
        if self.beacon:
            self.beacon.beat(flight, self.sess is not None)
        if self.devices and not flight and self.clock() - self.dev_at > 2:
            self.dev_at = self.clock()
            now_dev = default_devices()
            if now_dev and now_dev != self.devices:     # launchd starts a fresh one that sees the new device
                self.log(f"voice: default audio device changed {self.devices} -> {now_dev}, restarting the listener")
                self.flush_reply()
                if self.beacon:
                    self.beacon.resume(self.keep and self.sess is not None)
                if self.sess is not None:              # the session dies with this process: keep it in the ledger
                    record_usage(self.clock() - self.sess.t_open, self.log, self.cfg["daily_alert_min"])
                os._exit(0)
        talking = self.sess is not None or self.opening   # an open conversation is never handed over
        if self.retire and self.retire.due(flight, owed, talking):   # a new listener is up (handover.py): leave now
            if self.brain is not None:
                from voicechat import handover
                handover.leave_note(*self.brain.unsaid())      # its last reply not fully voiced: the successor reads it
            self.close()
            os._exit(0)

    def idle_limit(self):
        """Mutual silence that ends the conversation: stay_idle_s once woken (stay_open), else idle_s."""
        return float(self.cfg.get("stay_idle_s", 120.0) if self.cfg.get("stay_open") else self.cfg["idle_s"])

    async def _open(self):
        try:
            if self.player is None:
                self.player = Player()
            s = await Session(self.cfg, self.on_event).start()
            self.sess, self.fails = s, 0
            if not self.redial:                       # a redial after a server drop keeps the silence clock running
                self.last = self.clock()
            self.log(f"voice: doubao session open ({(s.t_ready - s.t_open) * 1000:.0f} ms)")
            self.loop.create_task(s.recv_loop()).add_done_callback(lambda _t, s=s: self._dropped(s))
            if self.greet:
                await self._greet(s)
        except Exception as e:                        # noqa: BLE001 - any failure leaves the ear idle
            self.log(f"voice: doubao open failed: {e}")
            self.fails, self.retry_at = self.fails + 1, self.clock() + 5
            if self.fails >= 6:                       # the service is down: stop retrying, the wake word reopens
                self.keep = False
        finally:
            self.opening = self.redial = False

    def on_event(self, ev, data):
        now = self.clock()
        if ev == ASR_INFO:                            # he started talking: drop whatever Tenth Legion is still saying
            if self.player is not None and self.player.busy:
                self.player.flush()
                self.log("voice: barge-in")
            self.timing = {"speech": now}
            self.flush_reply()
        elif ev == ASR_END:
            self.timing["asr_end"] = now
            self.record("he", self.heard_text)
            self.heard_text = ""
        elif ev == ASR_TEXT and isinstance(data, dict):
            res = data.get("results") or []
            if res:
                self.heard_text = res[-1].get("text", "") or self.heard_text
        elif ev == TTS_AUDIO and isinstance(data, bytes):
            if "first_audio" not in self.timing and "asr_end" in self.timing:
                self.timing["first_audio"] = now
                self.log(f"voice: timing asr_end→first_audio {(now - self.timing['asr_end']) * 1000:.0f} ms")
            if self.player is not None:
                self.player.feed(data)
        elif ev == CHAT_TEXT and isinstance(data, dict):
            self.reply_text += data.get("content", "")
        elif ev == CHAT_END:
            self.flush_reply()
        elif ev in (-1, SESS_FAILED):
            self.log(f"voice: doubao error {data}")
            self.loop.call_soon_threadsafe(lambda: None)
        self.last = now

    def record(self, who, text):
        text = (text or "").strip()
        if text:
            self.log(f"voice: {'heard' if who == 'he' else 'doubao says'} {text}")
            if self.transcript:
                self.transcript(who, text)

    def flush_reply(self):
        """Doubao's reply so far (whole, or cut short by his barge-in) as one voice-log line."""
        self.record("tenthlegion", self.reply_text)
        self.reply_text = ""

    def _dropped(self, s):
        """The server ended S (error, its own timeout): forget it; tick reopens while he has not ended it."""
        if self.sess is s:
            self.sess = None
            record_usage(self.clock() - s.t_open, self.log, self.cfg["daily_alert_min"])
            self.log("voice: doubao session ended by the server")

    def close(self, why="idle"):
        """End the conversation (his dismissal, or mutual silence past idle_limit): back to waiting for the wake word."""
        self.keep, self.greet, self.woke_at = False, False, 0.0
        self.flush_reply()
        s, self.sess = self.sess, None
        if s is None:
            return
        if self.split and hasattr(self.wake, "reset"):   # not fed while the session was open: drop the stale audio
            self.wake.reset()
        asyncio.run_coroutine_threadsafe(s.close(), self.loop)
        record_usage(self.clock() - s.t_open, self.log, self.cfg["daily_alert_min"])
        self.log(f"voice: doubao session closed ({why})")


def transcript_link():
    """Each turn to the service as {"type": "log"}; voice_channel shows it in the voice log like the old fast tier."""
    from voicechat import protocol
    from voicechat.listener import Link
    link = Link(lambda _m: None)

    def send(who, text):
        try:
            link.sock.sendall(protocol.encode({"type": "log", "who": who, "text": text, "date": time.time()}))
        except (OSError, AttributeError):
            pass
    return send


def handed_open(took, prev, now=None):
    """Reopen the conversation here: only when this process took over from a live listener (TOOK, its pid) whose
 session was open, or from its own restart on an audio-device change ("resume"); a start after a stop, a crash or
 his dismissal waits for the wake phrase."""
    now = time.time() if now is None else now
    if not (prev and prev.get("open") and now - prev.get("at", 0) < 300):
        return False
    return bool(took and prev.get("pid") == took or prev.get("resume") and prev.get("pid") != os.getpid())


def main():
    cfg = settings()
    if not cfg.get("api_key") and not (cfg.get("app_id") and cfg.get("access_key")):
        print("voice: fill config.local.json voice.doubao_realtime.api_key (or app_id + access_key)", file=sys.stderr)
        return 2
    from voicechat.listener import open_mic, load_settings, input_device
    from voicechat.wake import WakeWord
    s = load_settings()
    chat = RealtimeChat(WakeWord(s["threshold"], s["patience"], clip_dir=WAKE_CLIPS), cfg)
    from voicechat import activity
    if cfg.get("wake_check", True):
        from voicechat.wakecheck import AsrCheck
        chat.checker = AsrCheck()
    try:                                              # Silero as shipped with openWakeWord: speech before the greeting
        from openwakeword.vad import VAD
        _vad = VAD()
        chat.vad = lambda f: float(_vad.predict(f, frame_size=640))
    except Exception as e:                            # noqa: BLE001 - without it the greeting is always said
        print(f"voice: no local VAD for the greeting ({e})", flush=True)
    chat.beacon = activity.Beacon("doubao")
    chat.transcript = transcript_link()
    if cfg.get("brain", True):                        # the slow layer behind it: Tenth Legion's main session (brain.py)
        from voicechat import brain
        brain.attach(chat)
    frames = queue.Queue()
    stream = None
    if cfg.get("aec") and AEC_BIN.exists():             # echo-cancelled mic + speaker
        try:
            chat.player = stream = EchoIO().start(frames.put)
            print("voice: echo cancellation on (Apple voice processing, system default devices)", flush=True)
        except Exception as e:                        # noqa: BLE001 - fall back to the plain mic and the gate
            print(f"voice: echo cancellation unavailable ({e}), plain mic + half-duplex gate", flush=True)
    if stream is None:
        stream = open_mic(frames.put, input_device(s["input_device"]))
    else:                                             # Apple's voice processing levels and filters the voice: the
        chat.split = True                             # wake word scored ~0 on it, so it keeps the raw mic
        raw = open_mic(lambda item: frames.put(("wake", item[1])), input_device(s["input_device"]))
        stream.raw = raw
    from voicechat import handover
    took = handover.standby(handover.drain_queue(frames))   # an older listener still answering: take over when it leaves
    chat.retire = handover.Retire()
    activity.standby_asked()                          # a request left for a listener that is gone
    note = handover.take_note() if took else None     # the old one's unvoiced reply is read here, whole
    if note and chat.brain is not None:
        chat.brain.adopt(note.get("tid"), note["texts"])
    if handed_open(took, activity.last("doubao")) or note:   # its session was open: open one here too, no wake word
        print("voice: listener handed over, doubao session reopened (no wake word needed)", flush=True)
        chat.opening, chat.last, chat.keep = True, chat.clock(), True
        asyncio.run_coroutine_threadsafe(chat._open(), chat.loop)
    print("voice: listening for 'the wake phrase' (doubao realtime), Ctrl-C to quit", flush=True)
    try:
        chat.run(frames)
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
        chat.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
