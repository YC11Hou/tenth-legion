# SPDX-License-Identifier: MIT
"""Speech to text for the web page and the voice chat.

1. Hold to talk in the composer: `dictate` bridges the page's WebSocket
 (/api/chat/voice/live, mu-law PCM in, JSON words out) to voicechat/doubao.py, the Doubao IME's online streaming ASR:
 words show as they are said, each utterance is committed once its pause is heard, and there is no length limit.
 The page now uses Recordings instead (plain POSTs the iPhone app's relay carries, resumable on a weak
 network); dictate stays for pages loaded before that.
2. The phone call (web/call.py) and the Mac push-to-talk listener still use VoiceWorker: one local Whisper kept loaded
 while someone talks (skills/daily-check/media.py serve, started by the first clip, leaves after IDLE_S).
 TENTHLEGION_VOICE_PARSER replaces the parser in tests. Python 3.9 compatible.
"""
import asyncio
import audioop
import json
import re
import logging
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n, owner  # noqa: E402

log = logging.getLogger("tenthlegion.web.voice")
WORKSPACE = Path(__file__).resolve().parents[2]
PARSER = Path(os.environ.get("TENTHLEGION_VOICE_PARSER") or WORKSPACE / "skills" / "daily-check" / "media.py")
IDLE_S = 300
SHORT_BYTES = int(3.5 * 32000)             # 16 kHz int16: a command of a second, its lead-in and the pause that ends it
PASS_S = 30                                # one pass, the model load included
ONCE_S = 150                               # a one-shot run of the parser (60 s clip + model load + proofreading call)
ONCE_HINT = f"{owner.ref()} speaking to his personal assistant Tenth Legion (a voice turn: questions, tasks, names of his projects)."


class VoiceWorker:
    def __init__(self):
        self.proc, self.timer = None, None
        self.lock = threading.Lock()
        self.words = ""                    # commands added to Whisper's prompt for a clip as short as one of them

    def request(self, clip) -> dict:
        """A longer clip keeps the plain prompt: with the commands in it "mingtian qu kailu" (going to clear the way tomorrow) came back as the identical-sounding "mingtian qu kailu" (going to start recording tomorrow)."""
        short = self.words and Path(clip).stat().st_size <= SHORT_BYTES
        return {"path": str(clip), **({"words": self.words} if short else {})}

    def stop(self):
        with self.lock:
            if self.proc:
                self.proc.kill()
                self.proc.wait()
                self.proc = None

    def _ask(self, clip) -> str:
        with self.lock:
            if self.timer:
                self.timer.cancel()
            if not self.proc or self.proc.poll() is not None:
                self.proc = subprocess.Popen([sys.executable, str(PARSER), "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL)
            p = self.proc
            try:
                p.stdin.write(json.dumps(self.request(clip)).encode() + b"\n")
                p.stdin.flush()
                if not select.select([p.stdout], [], [], PASS_S)[0]:
                    raise OSError("whisper pass timed out")
                line = p.stdout.readline()
                if not line:
                    raise OSError("whisper worker exited")
                return json.loads(line).get("text") or ""
            except (OSError, ValueError):
                p.kill()
                p.wait()
                self.proc = None
                raise
            finally:
                self.timer = threading.Timer(IDLE_S, self.stop)
                self.timer.daemon = True
                self.timer.start()

    def partial(self, clip) -> str:
        """The words so far; a pass that fails only leaves the shown text as it was."""
        try:
            return self._ask(clip)
        except (OSError, ValueError) as e:
            log.warning("partial transcript failed: %s", e)
            return ""

    def final(self, clip) -> str:
        """The whole clip's words; the worker gone wrong falls back to a one-shot run. ValueError = shown to the page."""
        try:
            return self._ask(clip)
        except (OSError, ValueError) as e:
            log.warning("voice worker failed, one-shot: %s", e)
        try:
            r = subprocess.run([sys.executable, str(PARSER), "audio", str(clip), "--hint", ONCE_HINT],
                               capture_output=True, text=True, timeout=ONCE_S)
        except subprocess.TimeoutExpired:
            raise ValueError(i18n.t("server.voice.transcribe_timeout")) from None
        if r.returncode:
            log.warning("transcribe failed: %s", r.stderr[-300:])
            raise ValueError(i18n.t("server.voice.transcribe_failed"))
        return r.stdout.strip()


# ---------- hold to talk: live dictation through Doubao ----------

CODECS = {"ulaw8k": 8000, "ulaw16k": 16000}
IDLE_AUDIO_S = 30          # a page that stops sending (and never says end) is let go
CJK_DIGIT = re.compile(r"(?<=[\u3400-\u9fff\u3000-\u303f\uff00-\uffef]) (?=[0-9])|(?<=[0-9]) (?=[\u3400-\u9fff])")


def tidy(text):
    """Doubao writes "3 pm" with spaces; typed Chinese has no spaces between a digit and a character."""
    return CJK_DIGIT.sub("", text or "")


class Ulaw:
    """The page's wire format: mu-law at 8 or 16 kHz (8 / 16 KB/s, the phone's uplink can be as slow as 9 KB/s);
 decoded to the 16 kHz int16 Doubao takes. The page may step down to 8 kHz mid-recording when its send queue grows."""

    def __init__(self, codec):
        self.set(codec)

    def set(self, codec):
        self.rate, self.state = CODECS.get(codec, 8000), None

    def __call__(self, data):
        pcm = audioop.ulaw2lin(data, 2)
        if self.rate != 16000:
            pcm, self.state = audioop.ratecv(pcm, 2, 1, self.rate, 16000, self.state)
        return pcm


async def dictate(ws, codec, cred_path, url=None):
    """One held-to-talk recording over an open aiohttp WebSocket.

 Page -> here: binary mu-law frames; {"type": "end"} to finish, {"type": "cancel"}, {"type": "codec", "codec"}.
 Here -> page: {"type": "ready"}, {"type": "partial", "text"}, {"type": "final", "n", "text"} (n = piece number, so a
 repeat overwrites instead of adding), {"type": "note", "text"} (reconnecting; "" clears it), {"type": "error", "text"}
 (stopped: the pieces already sent stay), {"type": "done", "text": every piece joined}."""
    from aiohttp import WSMsgType
    from voicechat import doubao      # here, not at the top: the listener imports this file in a venv without aiohttp
    out, ready = asyncio.Queue(), False

    def on_event(kind, data):
        if kind == "final":
            out.put_nowait({"type": "final", "n": data["n"], "text": tidy(data["text"])})
        else:
            out.put_nowait({"type": kind, "text": tidy(data) if kind == "partial" else data})

    async def sender():
        while True:
            m = await out.get()
            if m is None or ws.closed:
                return
            await ws.send_json(m)
    send_task = asyncio.ensure_future(sender())
    d = doubao.Dictation(on_event, os.environ.get("TENTHLEGION_DOUBAO_CREDS") or cred_path,     # both env: a fake server in tests
                         url=url or os.environ.get("TENTHLEGION_DOUBAO_URL") or doubao.WS_URL)
    decode = Ulaw(codec)
    started = asyncio.ensure_future(d.start())
    t0 = time.time()
    try:
        while True:
            if started.done() and started.exception() is not None:
                e = started.exception()
                log.warning("doubao start failed: %s", e)
                on_event("error", i18n.t("server.voice.doubao_down", e=e))
                break
            if started.done() and not ready:
                ready = True
                on_event("ready", "")
            try:
                m = await asyncio.wait_for(ws.receive(), 0.5)
            except asyncio.TimeoutError:
                if time.time() - t0 > IDLE_AUDIO_S:
                    on_event("error", i18n.t("server.voice.no_audio"))
                    break
                continue
            if m.type == WSMsgType.BINARY:
                t0 = time.time()
                await d.feed(decode(m.data))
            elif m.type == WSMsgType.TEXT:
                try:
                    c = json.loads(m.data)
                except ValueError:
                    continue
                if c.get("type") == "codec":
                    decode.set(c.get("codec"))
                elif c.get("type") == "cancel":
                    break
                elif c.get("type") == "end":
                    if not started.done():
                        await asyncio.wait([started], timeout=doubao.CONNECT_S)
                    if started.done() and started.exception() is None:
                        text = await d.finish()
                    else:
                        text = d.text
                    out.put_nowait({"type": "done", "text": tidy(text), "error": d.failed or ""})
                    break
            else:
                break          # the page went away
    finally:
        if not started.done():
            started.cancel()
        await d.close()        # idempotent: also frees the HTTP session of a start that failed
        out.put_nowait(None)
        try:
            await asyncio.wait_for(send_task, 5)
        except (asyncio.TimeoutError, Exception):
            send_task.cancel()


# ---------- hold to talk over plain requests: resumable, kept on the device until its words are back ----------
# the iPhone app's page lives at tenthlegion://app and
# reaches the Mac only through the relay's request / response frames (link/PROTOCOL.md 5: WebSocket endpoints are not
# carried), so dictate's WebSocket never left the phone. A recording is now numbered audio pieces POSTed one request at a
# time (any route: relay, Funnel, LAN); each answer acknowledges how far the Mac has it and carries the words so far. A
# piece lost on the way is sent again, a recording the Mac no longer knows is sent again from the start, and one Doubao
# could not finish is transcribed whole by the local Whisper.

REC_ID = re.compile(r"[A-Za-z0-9_-]{8,48}")
REC_IDLE_S = 180         # not heard from this long: closed (the device still holds the audio and sends it again)
REC_WARM_S = 10          # opened at the first touch and never fed
REC_KEEP_S = 300         # a finished recording's answer, for a device whose /end answer was lost
REC_WAIT_S = 8.0         # how long one /end request waits for the last words
PIECE_BYTES = 3200       # fed to Doubao 100 ms at a time, also when a backlog arrives at once
PACE = 6.0               # a backlog (pieces resent after a gap) goes to Doubao at most this much faster than real time:
                         # all at once, its stall check could take it for a dead session (seen live: 19.7 s in 5 s, same words)


class Recording:
    """One held-to-talk recording on the Mac: audio pieces in order (seq), Doubao's words, the whole PCM for a fallback."""

    def __init__(self, rid, cred_path, url=None, whisper=None, clip_dir=None):
        from voicechat import doubao
        self.rid, self.whisper, self.clip_dir = rid, whisper, clip_dir
        self.next, self.decode, self.codec = 0, Ulaw("ulaw16k"), "ulaw16k"
        self.pcm = bytearray()
        self.finals, self.partial, self.note, self.error = {}, "", "", ""
        self.text, self.via = None, ""
        self.t0 = self.seen = time.time()
        self.stats = {"reqs": 0, "repeats": 0, "gaps": 0, "restarted": False}
        self.lock = asyncio.Lock()
        self.ending = None
        self.q = asyncio.Queue()
        self.d = doubao.Dictation(self._event, os.environ.get("TENTHLEGION_DOUBAO_CREDS") or cred_path,
                                  url=url or os.environ.get("TENTHLEGION_DOUBAO_URL") or doubao.WS_URL)
        self.started = asyncio.ensure_future(self.d.start())
        self.pacer = asyncio.ensure_future(self._pace())

    async def _pace(self):
        while True:
            pcm = await self.q.get()
            try:
                await self.d.feed(pcm)
            except Exception:          # one piece Doubao refused must not stop the rest
                log.exception("dictation %s feed", self.rid)
            finally:
                self.q.task_done()
            await asyncio.sleep(len(pcm) / 32000 / PACE)

    def _event(self, kind, data):
        if kind == "partial":
            self.partial = tidy(data)
        elif kind == "final":
            self.finals[data["n"]] = tidy(data["text"])
            self.partial = ""
        elif kind == "note":
            self.note = data or ""
        elif kind == "error":
            self.error = data or ""

    @property
    def secs(self):
        return round(len(self.pcm) / 32000, 1)

    def state(self):
        s = {"id": self.rid, "next": self.next, "finals": [self.finals[k] for k in sorted(self.finals)],
             "partial": self.partial, "note": self.note, "error": self.error}
        if self.text is not None:
            s.update(done=True, text=self.text)
        return s

    async def feed(self, seq, codec, lens, body):
        """Pieces seq, seq+1,... (their byte lengths in lens) in one body; ones the Mac has are skipped, a gap is refused."""
        async with self.lock:
            self.seen = time.time()
            self.stats["reqs"] += 1
            if sum(lens) != len(body):
                raise ValueError(i18n.t("server.voice.piece_lost"))
            if seq > self.next:
                self.stats["gaps"] += 1
                return False
            if self.text is not None:
                return True
            at = 0
            for i, n in enumerate(lens):
                chunk, at = body[at:at + n], at + n
                if seq + i < self.next:
                    self.stats["repeats"] += 1
                    continue
                if codec != self.codec:
                    self.codec = codec
                    self.decode.set(codec)
                pcm = self.decode(chunk)
                self.pcm += pcm
                for k in range(0, len(pcm), PIECE_BYTES):
                    self.q.put_nowait(bytes(pcm[k:k + PIECE_BYTES]))
                self.next = seq + i + 1
            return True

    async def end(self, total):
        """Once every piece is in: the last words fixed (Doubao), or the whole clip through Whisper when Doubao failed."""
        self.seen = time.time()
        if self.text is None and self.next >= total and self.ending is None:
            self.ending = asyncio.ensure_future(self._finish())
        if self.ending is not None:
            await asyncio.wait([self.ending], timeout=REC_WAIT_S)
        return self.state()

    async def _finish(self):
        from voicechat import doubao
        if not self.started.done():
            await asyncio.wait([self.started], timeout=doubao.CONNECT_S)
        ok = self.started.done() and not self.started.cancelled() and self.started.exception() is None
        if ok:
            await self.q.join()
        self.pacer.cancel()
        text = tidy(await self.d.finish()) if ok and not self.d.failed else ""
        failed = (not ok) or bool(self.d.failed)
        if not ok:
            self.error = self.error or i18n.t("server.voice.doubao_down_why", v1=self.started.exception() if self.started.done() and not self.started.cancelled() else i18n.t("server.voice.timeout_word"))
        how = "doubao"
        if failed and self.pcm and self.whisper:
            got = await asyncio.get_running_loop().run_in_executor(None, self._whisper)
            if got is not None:
                text, how, self.error = got, "whisper", ""
        if failed and how == "doubao":
            text = tidy(self.d.text + self.d.partial) or "".join(self.finals[k] for k in sorted(self.finals)) + self.partial
        await self.d.close()
        self.finals, self.partial, self.text = {}, "", text
        self.stats["how"] = how
        log.info("dictation %s end %s secs=%s reqs=%d repeats=%d gaps=%d restarted=%s how=%s chars=%d error=%s ms=%d",
                 self.rid, self.via, self.secs, self.stats["reqs"], self.stats["repeats"], self.stats["gaps"],
                 self.stats["restarted"], how, len(text), self.error or "-", (time.time() - self.t0) * 1000)

    def _whisper(self):
        """Doubao could not give the words: the local Whisper."""
        import wave
        if not self.clip_dir:
            return None
        self.clip_dir.mkdir(parents=True, exist_ok=True)
        clip = self.clip_dir / f"{self.rid}.wav"
        try:
            with wave.open(str(clip), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(self.pcm))
            return tidy(self.whisper(clip))
        except (OSError, ValueError) as e:
            log.warning("dictation %s whisper fallback failed: %s", self.rid, e)
            self.error = self.error or i18n.t("server.voice.local_failed", e=e)
            return None
        finally:
            clip.unlink(missing_ok=True)

    async def close(self):
        if not self.started.done():
            self.started.cancel()
        self.pacer.cancel()
        await self.d.close()


class Recordings:
    """Every recording the Mac holds, by the id the device gave it (web/server.py chat_voice_rec is the adapter)."""

    def __init__(self, cred_path, whisper=None, clip_dir=None, url=None):
        self.cred_path, self.whisper, self.clip_dir, self.url = cred_path, whisper, clip_dir, url
        self.recs, self.sweeper = {}, None

    async def sweep(self):
        # Idle recordings are let go on a timer too: an unused warm-up held its Doubao socket 47 min.
        while self.recs:
            await asyncio.sleep(REC_WARM_S / 2)
            await self.reap()
        self.sweeper = None

    async def reap(self):
        now = time.time()
        for rid, r in list(self.recs.items()):
            idle = now - r.seen
            if (r.text is not None and idle > REC_KEEP_S) or (r.text is None and r.ending is None and
                                                              (idle > REC_IDLE_S or (r.next == 0 and idle > REC_WARM_S))):
                del self.recs[rid]
                if r.text is None and r.next == 0:
                    log.info("dictation %s warm-up unused, closed after %.0f s (%s)", rid, idle, r.via)
                elif r.text is None:
                    log.info("dictation %s let go after %.0f s silent (%s secs=%s): the device sends it again", rid, idle, r.via, r.secs)
                await r.close()

    def get(self, rid, via, make=True):
        if not REC_ID.fullmatch(rid or ""):
            raise ValueError("bad recording id")
        r = self.recs.get(rid)
        if r is None and make:
            r = self.recs[rid] = Recording(rid, self.cred_path, self.url, self.whisper, self.clip_dir)
            r.via = via
            log.info("dictation %s open %s", rid, via)
            if self.sweeper is None:
                self.sweeper = asyncio.ensure_future(self.sweep())
        return r

    async def handle(self, op, q, body, via):
        """op: open (warm up Doubao at the first touch) / audio (pieces) / end (the last words) / cancel. Returns (status, json)."""
        await self.reap()
        rid = q.get("id", "")
        if op == "cancel":
            r = self.recs.pop(rid, None) if REC_ID.fullmatch(rid) else None
            if r is not None:
                log.info("dictation %s cancelled %s secs=%s", rid, via, r.secs)
                await r.close()
            return 200, {"ok": True}
        r = self.get(rid, via)
        if q.get("again") == "1":       # the device sends it again from the start: the Mac had let it go or restarted
            r.stats["restarted"] = True
        if op == "open":
            return 200, r.state()
        if op == "audio":
            lens = [int(x) for x in (q.get("lens") or "").split(",") if x]
            codec = q.get("codec") if q.get("codec") in CODECS else "ulaw16k"
            ok = await r.feed(int(q.get("seq", "0")), codec, lens, body)
            return (200 if ok else 409), r.state()
        if op == "end":
            total = int(q.get("total", "0"))
            if r.next < total:
                return 409, r.state()
            return 200, await r.end(total)
        raise ValueError(f"unknown op {op}")
