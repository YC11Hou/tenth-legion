# SPDX-License-Identifier: MIT
"""The voice chat's ear and mouth, run in the user's login session (./tenthlegionctl voice...): microphone -> wake word ->
spoken request -> Whisper -> the Voice channel in the service; spoken briefs coming back are said with macOS `say`.

One thread owns all state (Listener.loop); the microphone, the service link, transcription and speech only post
events to its queue, so the state machine below is the whole behaviour and tests drive it with fake parts.

The wake word opens a conversation and Tenth Legion answers at once (a short "I'm here" reply, pre-rendered so it starts in ~0.1 s). Inside
it the ear never closes (full duplex): what he says while Tenth Legion thinks is sent as one more message, his voice over
Tenth Legion stops it (barge-in, echo-aware via duplex.py), and session_idle_s with nothing said, spoken or awaited closes
it; a stop word closes it at once. Outside a conversation only the wake word is heard, so talk in the room is never
sent; briefs that arrive then (a dispatched job finishing) are still spoken. Run with voicechat/.venv (README.md 4).

That wake-word ear is trigger "wake". The default, trigger "hotkey" (PushToTalk, README.md 2.5), never listens on its
own: the microphone is opened only while the push-to-talk key is held and closed the moment it is released, and while
another app is recording (a meeting) replies come as notifications instead of out of the speakers.
"""
import argparse
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
sys.path[:0] = [str(TENTHLEGION), str(TENTHLEGION / "web")]
from voicechat import activity, convo, duplex, endpoint, handover, macaudio, protocol  # noqa: E402
from voicechat.wake import FRAME, RATE  # noqa: E402
from voicechat import meter  # noqa: E402
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 spoken lines in the interface language; recognizers take every pack

# Whisper's stock phrases for silence or noise; a transcript made only of these is nothing heard.
HALLUCINATIONS = tuple(i18n.pattern("patterns.voice.listener.hallucinations").split("|"))
STOP_WORDS = tuple(i18n.pattern("patterns.voice.listener.stop_words").split("|"))
WAKE_ECHO = tuple(i18n.pattern("patterns.voice.listener.wake_echo").split("|"))
SOUNDS = {"wake": "Tink", "sent": "Pop", "miss": "Basso", "close": "Bottle"}
DEFAULTS = {"threshold": 0.5, "patience": 2, "tts_voice": "Tingting", "tts_rate": 200, "input_device": None,
            "ack": list(i18n.t("server.voice.listener.acks").split("\n")), "session_idle_s": 600.0, "barge_in": True, "echo": "auto",
            "end_silence_s": 1.0, "start_timeout_s": 5.0, "max_s": 30.0, "reply_timeout_s": 180.0,
            "trigger": "hotkey", "hotkey": "ctrl+option+j", "min_hold_s": 0.35, "max_hold_s": 30.0,
            "ime_end_s": 0.8, "ime_trail_s": 2.0, "ime_idle_s": 0, "ime_quick_wait_s": 8.0, "ime_fill": i18n.t("server.voice.listener.fill"),
            "ime_fill_s": 0.3}


def load_settings():
    try:
        cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8")).get("voice") or {}
    except (OSError, ValueError):
        cfg = {}
    return {**DEFAULTS, **{k: v for k, v in cfg.items() if k in DEFAULTS}}


def heard(text, acks=()):
    """The request in a transcript: the wake phrase's and the ack's echo trimmed off; '' when only hallucination or
 noise is left."""
    t = " ".join((text or "").split())
    low = t.lower()
    for w in tuple(a.rstrip('\u3002.') for a in acks) + WAKE_ECHO:
        while low.startswith(w):
            t, low = t[len(w):].lstrip(' \uff0c,\u3002.!\uff01'), low[len(w):].lstrip(' \uff0c,\u3002.!\uff01')
    core = "".join(ch for ch in t if ch not in '\uff0c,\u3002.\uff01!\uff1f?\u3001 ')
    if not core or (any(h in t for h in HALLUCINATIONS) and len(t) < 16) or (len(core) < 2 and core not in STOP_WORDS):
        return ""                                   # a lone syllable is a noise fragment, unless it is the Chinese word for "stop"
    return t


# ---------------------------------------------------------------- real parts (each replaced by a fake in tests)

class Speaker:
    """macOS `say` for briefs, `afplay` for cues and the wake ack; one utterance at a time, stoppable. `say` takes
 ~1.7 s to start, so the ack phrases are rendered to files once and played the moment the wake word is heard."""

    def __init__(self, voice, rate, post, acks=()):
        self.voice, self.rate, self.post, self.proc = voice, rate, post, None
        self.acks, self.n = list(acks), 0
        self.dir = protocol.socket_path().parent / "tts"
        threading.Thread(target=self.prepare, daemon=True).start()

    def clip(self, text):
        return self.dir / f"{self.voice}-{self.rate}-{uuid.uuid5(uuid.NAMESPACE_URL, text).hex[:12]}.aiff"

    def prepare(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        for t in self.acks:
            if not self.clip(t).exists():
                subprocess.run(["say", "-v", self.voice, "-r", str(self.rate), "-o", str(self.clip(t)), t])

    def _play(self, cmd):
        self.stop()
        self.proc = p = subprocess.Popen(cmd)
        threading.Thread(target=lambda: (p.wait(), self.post(("spoken", p))), daemon=True).start()

    def say(self, text):
        self._play(["say", "-v", self.voice, "-r", str(self.rate), text])

    def ack(self):
        if not self.acks:
            return self.cue("wake")
        text = self.acks[self.n % len(self.acks)]
        self.n += 1
        f = self.clip(text)
        self._play(["afplay", str(f)] if f.exists() else ["say", "-v", self.voice, "-r", str(self.rate), text])

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def cue(self, name):
        subprocess.Popen(["afplay", f"/System/Library/Sounds/{SOUNDS[name]}.aiff"])


class Recognizer:
    """Whisper large-v3-turbo kept loaded by the page's voice worker (web/voice.py, the one Whisper process)."""

    def __init__(self, post):
        from voice import VoiceWorker
        self.worker, self.post = VoiceWorker(), post
        self.dir = Path(protocol.socket_path().parent / "clips")

    def warm(self):
        threading.Thread(target=self._run, args=([b"\0\0" * (RATE // 2)], None), daemon=True).start()

    def transcribe(self, frames):
        threading.Thread(target=self._run, args=(frames, "heard"), daemon=True).start()

    def _run(self, frames, event):
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(suffix=".wav", dir=self.dir)
        os.close(fd)
        try:
            with wave.open(name, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(b"".join(bytes(f) for f in frames))
            text = self.worker.final(name) if event else self.worker.partial(name)
        except Exception as e:
            text = ""
            print(f"voice: transcription failed: {e}", file=sys.stderr)
        finally:
            os.unlink(name)
        if event:
            self.post((event, text))


class Link:
    """Client end of protocol.py; reconnects every 3 s, so the service may restart under it."""

    def __init__(self, post, path=None):
        self.post, self.path, self.sock = post, Path(path or protocol.socket_path()), None
        threading.Thread(target=self._keep, daemon=True).start()

    def _keep(self):
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(self.path))
                self.sock = s
                self.post(("link", {"type": "connected"}))
                for msg in protocol.lines(s):
                    self.post(("link", msg))
            except OSError:
                pass
            self.sock = None
            time.sleep(3)

    @property
    def up(self):
        return self.sock is not None

    def say(self, text):
        """Send one request; returns its id (truthy) or False."""
        tid = uuid.uuid4().hex[:12]
        try:
            self.sock.sendall(protocol.encode({"type": "say", "id": tid, "text": text, "date": time.time()}))
            return tid
        except (OSError, AttributeError):
            return False

    def stop(self, tid):
        """He cut that turn off: the service stops generating it."""
        try:
            self.sock.sendall(protocol.encode({"type": "stop", "id": tid}))
        except (OSError, AttributeError):
            pass


MIC_FLAGS = {"overflow": 0}   # PortAudio input overflows since start: audio lost before Python saw it (load)


def open_mic(post, device=None):
    """Shared CoreAudio input (never hog mode, the device's sample rate left alone: PortAudio converts), so a meeting
 app on the same microphone keeps its audio untouched."""
    import sounddevice as sd

    def callback(data, n, t, status):
        if status and status.input_overflow:
            MIC_FLAGS["overflow"] += 1
        post(("frame", data[:, 0].copy()))
    stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME, device=device,
                            extra_settings=sd.CoreAudioSettings(change_device_parameters=False), callback=callback)
    stream.start()
    return stream


class Mic:
    """The push-to-talk input: a stream exists only between open and close."""

    def __init__(self, post, device=None):
        self.post, self.device, self.stream = post, device, None

    def open(self):
        if self.stream is None:
            self.stream = open_mic(self.post, self.device)

    def close(self):
        s, self.stream = self.stream, None
        if s is not None:
            s.stop()
            s.close()


def notify(text):
    """A macOS banner instead of speech; text goes as an argv item so Chinese survives (no MacRoman decoding)."""
    subprocess.Popen(["osascript", "-e", "on run argv\ndisplay notification (item 1 of argv) with title \"Tenth Legion\"\nend run",
                      text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- the state machine

class Listener:
    """Mouth (speaking or not) and ear (an utterance being caught or not) run side by side inside a conversation."""
    IDLE, LISTENING, TRANSCRIBING, WAITING, SPEAKING = "idle", "listening", "transcribing", "waiting", "speaking"
    PRE_ROLL = 4                    # frames kept before speech starts, so its first syllable is not cut

    def __init__(self, wake, settings, speaker=None, recognizer=None, link=None, clock=time.monotonic, log=print,
                 output=None):
        self.q = queue.Queue()
        self.s, self.wake, self.clock, self.log = settings, wake, clock, log
        self.speaker = speaker or Speaker(settings["tts_voice"], settings["tts_rate"], self.q.put, settings["ack"])
        self.recognizer = recognizer or Recognizer(self.q.put)
        self.link = link or Link(self.q.put)
        self.output = output or duplex.OutputWatcher(settings["echo"])
        self.floor = endpoint.NoiseFloor()
        self.conv, self.speaking, self.ep, self.frames, self.barge = False, False, None, [], None
        self.pending, self.awaiting, self.transcribing = [], 0, 0
        self.first, self.since, self.last, self.acks = False, 0.0, 0.0, 0
        self.shown = self.IDLE
        self.beacon = None              # activity.Beacon, set by main: switches wait while exchange is true
        self.retire = None              # handover.Retire, set by main: a new listener is taking over

    @property
    def state(self):
        if self.speaking:
            return self.SPEAKING
        if not self.conv:
            return self.IDLE
        if self.ep and self.ep.started:
            return self.LISTENING
        if self.transcribing:
            return self.TRANSCRIBING
        return self.WAITING if self.awaiting else self.LISTENING

    def show(self):
        if self.state != self.shown:
            self.log(f"voice: {self.shown} -> {self.state}")
            self.shown = self.state
        if self.beacon:
            self.beacon.beat(self.exchange(), self.conv)
        if self.retire and self.retire.due(self.exchange()):
            os._exit(0)                 # its successor is up and listening (handover.py); this is a gap

    def exchange(self):
        """A spoken exchange is under way (restarts of the service or this listener wait, voicechat/activity.py)."""
        return self.state != self.IDLE

    def arm(self, first=False):
        """A fresh ear: right after the wake word it gives up after start_timeout_s, later the conversation's own
 idle timer ends it."""
        self.first, self.frames = first, []
        self.ep = endpoint.Endpointer(self.floor.value, end_silence_s=self.s["end_silence_s"], max_s=self.s["max_s"],
                                      start_timeout_s=self.s["start_timeout_s"] if first else 10 ** 6)

    def open(self):
        if not self.conv:
            self.log("voice: conversation open")
        self.conv, self.last = True, self.clock()
        self.arm(first=True)

    def close(self, cue="close"):
        if self.conv:
            self.log("voice: conversation closed")
        self.conv, self.ep, self.frames, self.first = False, None, [], False
        if cue:
            self.speaker.cue(cue)

    def speak_next(self):
        if self.pending and not self.speaking and not (self.ep and self.ep.started):
            self.speaking, self.barge = True, duplex.BargeIn(self.ep.on if self.ep else endpoint.MIN_LEVEL, self.output.kind)
            self.speaker.say(self.pending.pop(0))

    def interrupt(self):
        self.speaker.stop()
        self.pending.clear()
        self.speaking, self.barge = False, None

    def on_wake(self):
        if self.speaking:
            self.interrupt()
        elif self.conv:
            return                                  # inside a conversation the name is just part of what he says
        self.open()
        self.speaker.ack()
        self.acks += 1
        if self.output.kind == "speakers":         # the ack would reach the mic: it is heard through BargeIn like a brief
            self.speaking, self.barge = True, duplex.BargeIn(self.ep.on, "speakers")
        self.recognizer.warm()

    def on_frame(self, frame):
        level = endpoint.rms(frame)
        if self.wake.feed(frame) and (not self.conv or self.speaking):
            return self.on_wake()
        if not self.conv:
            if not self.speaking:
                self.floor.update(level)
            return
        self.frames.append(frame)
        if self.speaking and not self.ep.started:
            del self.frames[:-self.PRE_ROLL]
            if not (self.s["barge_in"] and self.barge.feed(level)):
                return
            self.interrupt()                        # his voice over Tenth Legion: Tenth Legion stops, the ear takes it from here
            self.ep.started = True
            self.log("voice: barge-in")
        end = self.ep.feed(level)
        if not self.ep.started:
            del self.frames[:-self.PRE_ROLL]
            self.floor.update(level)
        if end == endpoint.Endpointer.NO_SPEECH:
            if self.first and not (self.awaiting or self.transcribing or self.pending):
                return self.close("miss")
            return self.arm()
        if end:
            self.transcribing += 1
            self.recognizer.transcribe(self.frames)
            self.last = self.clock()
            self.arm()
            self.speak_next()

    def on_heard(self, text):
        self.transcribing = max(0, self.transcribing - 1)
        if not self.conv:
            return                                  # closed (stop word) while this clip was still being transcribed
        req = heard(text, self.s["ack"])
        self.log(f"voice: heard {text!r} -> {req!r}")
        if not req:
            if self.first or not (self.awaiting or self.pending):
                self.speaker.cue("miss")
            return
        self.first, self.last = False, self.clock()
        if any(req.rstrip('\u3002\uff01!.') == w for w in STOP_WORDS) or convo.dismissed(req):
            self.interrupt()
            self.awaiting = 0
            self.speaker.say(convo.BYE)             # the same goodbye as the phone (convo.py)
            return self.close()
        if not self.link.say(req):
            self.pending.append(i18n.t("server.voice.listener.no_service"))
            return self.speak_next()
        self.speaker.cue("sent")
        self.awaiting += 1
        self.since = self.clock()

    def on_link(self, msg):
        kind = msg.get("type")
        if kind == "speak" and msg.get("text"):
            if msg.get("kind") == "reply":
                self.awaiting = max(0, self.awaiting - 1)
            self.pending.append(msg["text"])
            self.speak_next()
        elif kind == "idle":
            self.awaiting = 0

    def on_spoken(self):
        self.speaking, self.barge, self.last = False, None, self.clock()
        self.speak_next()

    def tick(self):
        now = self.clock()
        if self.awaiting and now - self.since > self.s["reply_timeout_s"]:
            self.awaiting = 0
        busy = self.speaking or self.awaiting or self.transcribing or self.pending or (self.ep and self.ep.started)
        if self.conv and not busy and not self.first and now - self.last > self.s["session_idle_s"]:
            self.close()

    def handle(self, ev):
        kind, data = ev
        if kind == "frame":
            self.on_frame(data)
        elif kind == "heard":
            self.on_heard(data)
        elif kind == "link":
            self.on_link(data)
        elif kind == "spoken" and data is self.speaker.proc:
            self.on_spoken()
        self.tick()
        self.show()
        meter.feed(self, data if kind == "frame" else None)   # the voice window's live orb (meter.py)

    def loop(self):
        while True:
            try:
                self.handle(self.q.get(timeout=1))
            except queue.Empty:
                self.tick()
                self.show()


class PushToTalk(Listener):
    """Hold the key to talk, release to send. The mic is open only while the key is held; pressing while Tenth Legion speaks
 stops it (a short tap is just that, a stop). Replies are spoken when no other app is recording, else, unless the
 sound goes into headphones, shown as a notification so nothing reaches a meeting through its microphone."""
    VOICED_FRAMES = 4               # 0.32 s of speech

    def __init__(self, settings, mic=None, busy=None, notify=notify, **kw):
        super().__init__(None, settings, **kw)
        self.mic = mic or Mic(self.q.put, settings["input_device"])
        self.busy, self.notify = busy or macaudio.recorders, notify
        self.held, self.t0, self.levels = False, 0.0, []
        say, cue = self.speaker.say, self.speaker.cue           # cues and the goodbye obey the meeting rule too
        self.speaker.cue = lambda name: None if self.quiet_now() else cue(name)
        self.speaker.say = lambda text: self.notify(text) if self.quiet_now() else say(text)

    @property
    def state(self):
        s = super().state
        return self.LISTENING if self.held else self.IDLE if s == self.LISTENING else s

    def quiet_now(self):
        """True when Tenth Legion must not make a sound: another app records and the output is not headphones."""
        return bool(self.busy()) and self.output.kind != "headphones"

    def on_press(self):
        if self.held:
            return self.on_release()                # hot keys do not repeat: a second down means the up was lost
        if self.speaking or self.pending:
            self.interrupt()
        self.held, self.t0, self.levels, self.frames, self.first = True, self.clock(), [], [], False
        self.conv, self.last = True, self.clock()
        try:
            self.mic.open()
            self.log(f"voice: mic open in {self.clock() - self.t0:.2f} s")
        except Exception as e:
            self.held = False
            self.log(f"voice: microphone failed: {e}")
            return self.speaker.cue("miss")
        self.recognizer.warm()
        self.speaker.cue("wake")

    def on_release(self):
        if not self.held:
            return
        self.held = False
        self.mic.close()
        dur, voiced = self.clock() - self.t0, self.voiced()
        if dur < self.s["min_hold_s"] or voiced < self.VOICED_FRAMES:
            self.log(f"voice: released after {dur:.2f} s, {voiced} voiced frames: nothing to send")
            return self.speak_next()
        self.transcribing += 1
        self.recognizer.transcribe(self.frames)
        self.frames = []

    def voiced(self):
        """Frames clearly above the clip's own floor (its quietest fifth, capped so steady speech still counts): room
 noise or a key click alone never reaches Whisper, which would turn it into a made-up sentence."""
        if not self.levels:
            return 0
        floor = min(max(sorted(self.levels)[len(self.levels) // 5], 0.003), endpoint.MIN_LEVEL)
        on = max(endpoint.MIN_LEVEL, 3 * floor)
        return sum(1 for v in self.levels if v >= on)

    def on_frame(self, frame):
        if not self.held:
            return
        self.frames.append(frame)
        self.levels.append(endpoint.rms(frame))
        if self.clock() - self.t0 > self.s["max_hold_s"]:
            self.on_release()                       # a stuck key never keeps the mic open

    def on_link(self, msg):
        if msg.get("hush") and self.quiet_now():    # a recorder command's line: no banner on a screen he may be sharing
            msg = {"type": "idle"}
        super().on_link(msg)

    def speak_next(self):
        if self.held or not self.pending or self.speaking:
            return
        if self.quiet_now():
            text = " ".join(self.pending)
            self.pending.clear()
            self.log("voice: another app is recording, reply shown as a notification")
            return self.notify(text)
        super().speak_next()

    def tick(self):
        if self.awaiting and self.clock() - self.since > self.s["reply_timeout_s"]:
            self.awaiting = 0                       # no idle close: nothing is listening between presses anyway

    def handle(self, ev):
        if ev[0] == "press":
            self.on_press()
        elif ev[0] == "release":
            self.on_release()
        else:
            return super().handle(ev)
        self.tick()
        self.show()


# ---------------------------------------------------------------- command line

def check(settings):
    """Every part the listener needs, without listening: trigger (hotkey or wake model), microphone, service link."""
    ok = True
    if settings["trigger"] == "hotkey":
        try:
            from voicechat.hotkey import Hotkey
            Hotkey(settings["hotkey"], lambda: None, lambda: None).register().unregister()
            print(f"ok   push-to-talk key {settings['hotkey']} registers (no wake word, mic closed until held)")
        except Exception as e:
            ok = False
            print(f"FAIL push-to-talk key: {e}  (set voice.hotkey in config.local.json)")
        rec = macaudio.recorders()
        print(f"ok   apps recording now: {', '.join(rec) if rec else 'none'}")
    else:
        try:
            from voicechat.wake import WakeWord
            WakeWord(settings["threshold"], settings["patience"])
            print("ok   wake word model hey_jarvis loads")
        except Exception as e:
            ok = False
            print(f"FAIL wake word model: {e}  (create voicechat/.venv, see voicechat/README.md 4)")
        if settings["trigger"] == "ime":
            from voicechat import imechat
            ok = imechat.check(settings) == 0 and ok
    try:
        import sounddevice as sd
        dev = sd.query_devices(input_device(settings["input_device"]), "input")   # same fallback as when it runs
        print(f"ok   microphone: {dev['name']}")
    except Exception as e:
        ok = False
        print(f"FAIL microphone: {e}")
    path = protocol.socket_path()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(str(path))
        print(f"ok   service link {path}")
    except OSError as e:
        ok = False
        print(f"FAIL service link {path}: {e}  (add \"voice\" to channels in config.local.json, restart Tenth Legion)")
    finally:
        s.close()
    v = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
    has = any(line.startswith(settings["tts_voice"] + " ") for line in v.splitlines())
    print(("ok   " if has else "FAIL ") + f"TTS voice {settings['tts_voice']}")
    return 0 if ok and has else 1


def input_device(want):
    """The input to open: WANT as an index or a name fragment, else the system default (None)."""
    import sounddevice as sd
    if want is None or isinstance(want, int):
        return want
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and str(want).lower() in d["name"].lower():
            return i
    print(f"voice: no input device matching {want!r}, using the system default", file=sys.stderr, flush=True)
    return None                                     # an unplugged USB mic must not crash-loop the agent


def mic_probe(settings, device=None, seconds=2.0):
    """Record SECONDS and print the level as JSON. A denied microphone (TCC) or a closed MacBook lid records exact zeros,
 it does not fail, so peak 0 is the signal."""
    import sounddevice as sd
    dev = input_device(device if device is not None else settings["input_device"])
    a = sd.rec(int(seconds * RATE), samplerate=RATE, channels=1, dtype="int16", device=dev)
    sd.wait()
    name = sd.query_devices(dev if dev is not None else sd.default.device[0])["name"]
    peak = int(abs(a).max())
    print(json.dumps({"device": name, "peak": peak, "rms": round(endpoint.rms(a[:, 0]), 5), "heard": peak > 0},
                     ensure_ascii=False), flush=True)
    return 0 if peak else 1


def run_push_to_talk(settings):
    """The state machine on a worker thread, the Carbon hot key loop on the main thread (it must own it)."""
    import signal
    from voicechat.hotkey import Hotkey
    signal.signal(signal.SIGINT, signal.SIG_DFL)    # the Carbon loop never returns to Python's own Ctrl-C handling
    lis = PushToTalk(settings)
    lis.beacon = activity.Beacon("mac")
    lis.mic.device = input_device(settings["input_device"])
    handover.standby(handover.drain_queue(lis.q))  # an older listener: it leaves on SIGTERM, then this one starts
    key = Hotkey(settings["hotkey"], lambda: lis.q.put(("press", None)), lambda: lis.q.put(("release", None)))
    key.register()
    threading.Thread(target=lis.loop, daemon=True).start()
    print(f"voice: push-to-talk on {settings['hotkey']} (microphone closed until the key is held), Ctrl-C to quit",
          flush=True)
    key.run()
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["run", "check", "mic"], nargs="?", default="run")
    ap.add_argument("device", nargs="?", help="mic: input device index or name fragment")
    args = ap.parse_args()
    settings = load_settings()
    if args.cmd == "check":
        return check(settings)
    if args.cmd == "mic":
        return mic_probe(settings, int(args.device) if (args.device or "").isdigit() else args.device)
    if settings["trigger"] == "hotkey":
        return run_push_to_talk(settings)
    if settings["trigger"] == "doubao":             # the wake phrase through Doubao's realtime voice model (realtime.py)
        from voicechat.realtime import main as realtime_main
        return realtime_main()
    from voicechat.wake import WakeWord
    wake = WakeWord(settings["threshold"], settings["patience"])
    if settings["trigger"] == "ime":                # the wake phrase + WeChat input method dictation (README.md 2.7)
        from voicechat.imechat import ImeChat
        lis = ImeChat(wake, settings)
    else:
        lis = Listener(wake, settings)
    stream = open_mic(lis.q.put, input_device(settings["input_device"]))
    handover.standby(handover.drain_queue(lis.q))  # an older listener still answering: take over when it leaves
    lis.retire = handover.Retire()
    if settings["trigger"] == "ime":
        lis.resume(activity.last("mac"))            # its open conversation stays open here, no wake word
    lis.beacon = activity.Beacon("mac")
    print(f"voice: listening for 'the wake phrase' (threshold {settings['threshold']}, {settings['trigger']}), Ctrl-C to quit",
          flush=True)
    try:
        lis.loop()
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
        if getattr(lis.recognizer, "worker", None):
            lis.recognizer.worker.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
