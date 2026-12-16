# SPDX-License-Identifier: MIT
"""Second stage of the wake word: the Doubao IME's online ASR (doubao.py) must hear a call in the last seconds of audio.

openWakeWord's hey_jarvis model is trained on English; Mandarin chatter in the room can score as high as a real call
(peaks of 0.94 and 0.88, both 2/2 frames, during ordinary conversation nearby), and some
real calls hold the score for only two frames, so no threshold / patience separates them. So a wake from the model is
only a candidate: its clip (wake.py `recent`, ~3 s) is transcribed in ~0.5 s and the conversation opens only when the
text holds a call: a greeting ("hey / hi" or a Chinese equivalent) as a word, a Tenth Legion spelling, or a few English words and no Chinese.
Every real call in voice.log was transcribed that way ("Hey, Tenth Legion." / "Hey, Jerry." / "Hey, Javis." / "Hi, Joice."),
Mandarin chatter never is. When the ASR cannot answer (error, timeout) or hears no words the wake is accepted, so a
network fault never costs a real call.
"""
import asyncio
import re
import sys
import time
from pathlib import Path

from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # the call's words in every language pack

TENTHLEGION = Path(__file__).resolve().parents[1]
TIMEOUT_S = 1.5              # an ASR answer later than this is not waited for: the wake is accepted
CALL = re.compile(i18n.pattern("patterns.voice.wakecheck.call"), re.I)
SHORT_EN = 4                 # an all-English transcript this short is a misheard call ("He is always."), not chatter


def says_call(text):
    """True when TEXT (an ASR transcript) holds the call, however the name was misheard: a hey / Tenth Legion word, or a few
 English words and no Chinese (Mandarin chatter, the false wakes, always comes back as Chinese)."""
    text = text or ""
    if CALL.search(text):
        return True
    return not re.search(r"[\u3400-\u9fff]", text) and 0 < len(re.findall(r"[A-Za-z]+", text)) <= SHORT_EN


class AsrCheck:
    """check(pcm) -> (accept, text, why); PCM is 16 kHz mono int16 bytes."""

    def __init__(self, cred_path=None, url=None, timeout_s=TIMEOUT_S):
        for p in (str(TENTHLEGION / "vendor"), str(TENTHLEGION / "web")):
            if p not in sys.path:
                sys.path.append(p)                  # aiohttp lives with the service's vendored packages
        from voicechat import doubao
        self.doubao, self.url, self.timeout_s = doubao, url or doubao.WS_URL, timeout_s
        self.cred = cred_path or str(jvhome.own_state("voicechat", "doubao-credentials.json"))

    async def _text(self, pcm):
        d = self.doubao.Dictation(lambda kind, data: None, self.cred, url=self.url)
        try:
            await d.start()
            await d.feed(pcm)
            return await d.finish(timeout=self.timeout_s)
        finally:
            await d.close()

    async def check(self, pcm):
        t0 = time.monotonic()
        try:
            text = (await asyncio.wait_for(self._text(pcm), self.timeout_s + 0.5) or "").strip()
        except Exception as e:                      # noqa: BLE001 - any ASR fault accepts the wake
            return True, "", f"ASR unavailable ({type(e).__name__}), accepted"
        ms = (time.monotonic() - t0) * 1000
        if not re.search(r"\w", text):
            return True, text, f"no words heard ({ms:.0f} ms), accepted"
        ok = says_call(text)
        return ok, text, f"{'call heard' if ok else 'no call in it'} ({ms:.0f} ms)"
