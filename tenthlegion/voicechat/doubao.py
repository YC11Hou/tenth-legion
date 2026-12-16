# SPDX-License-Identifier: MIT
"""Streaming speech recognition backend (optional, not included in this repository).

The private build talks to a third-party streaming ASR service here. This public build ships only the interface: every
recording reports the backend as unavailable at once, so the callers fall back to the local Whisper transcription
(web/voice.py Recording, voicechat/imechat.py, voicechat/wakecheck.py). Drop in your own module with the same interface
(Dictation with start / feed / finish / close, text, partial, failed) to plug in a streaming recogniser."""
import asyncio

WS_URL = ""
CONNECT_S, FINISH_S = 10.0, 8.0


class DoubaoError(Exception):
    """The streaming backend is unavailable or failed."""


class Dictation:
    """Same interface as a real streaming recogniser; start() fails, so callers use their Whisper fallback."""

    def __init__(self, on_event, cred_path=None, url=WS_URL, http=None):
        self.on_event, self.url = on_event, url
        self.pieces, self.segs = [], []
        self.closing, self.failed, self.finished = False, None, asyncio.Event()

    @property
    def text(self):
        return "".join(self.pieces)

    @property
    def partial(self):
        return ""

    async def start(self):
        self.failed = "streaming speech backend not installed"
        self.finished.set()
        raise DoubaoError(self.failed)

    async def feed(self, pcm):
        return None

    async def finish(self, timeout=FINISH_S):
        self.finished.set()
        return self.text

    async def close(self):
        self.closing = True
        self.finished.set()
