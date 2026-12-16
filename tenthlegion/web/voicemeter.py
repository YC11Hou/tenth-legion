# SPDX-License-Identifier: MIT
"""GET /api/voice/meter: the Mac ear's live phase and mic level (voicechat/meter.py) as server-sent events, for the
voice window's orb (js/voicelog.js). The page opens the stream only while the window is open.

One thread receives the listener's datagrams and keeps the newest; each open stream sends it at most RATE times a
second, and {"s": "off"} once nothing has come for STALE_S (listener stopped, or another trigger without the meter).
The socket is bound on the first stream only, and never taken from another live server that already holds it (a test
server must not steal the service's meter).
"""
import asyncio
import json
import logging
import os
import socket
import threading
import time

from voicechat import meter

log = logging.getLogger("tenthlegion.web.voicemeter")
RATE = 15                   # events per second per stream at most (mic frames come at 12.5 a second)
STALE_S = 3.0               # no datagram this long: the ear is off
PING_S = 15.0               # keep-alive comment on a quiet stream


class VoiceMeter:
    def __init__(self, target=None):
        self.target = str(target or meter.path())
        self.last, self.at, self.seq = None, 0.0, 0
        self.started = False

    @staticmethod
    def held(target):
        """Another live process is bound to TARGET (a stale file left by a dead one refuses the connect)."""
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            probe.connect(target)
            return True
        except OSError:
            return False
        finally:
            probe.close()

    def start(self):
        """Bind the socket and receive in a daemon thread; a failure leaves the stream saying "off"."""
        if self.started:
            return
        self.started = True
        try:
            os.makedirs(os.path.dirname(self.target), exist_ok=True)
            if os.path.exists(self.target):
                if self.held(self.target):
                    log.warning("voice meter: %s is held by another server, not taken", self.target)
                    return
                os.unlink(self.target)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.bind(self.target)
            os.chmod(self.target, 0o600)
        except OSError as e:
            log.warning("voice meter: cannot bind %s: %s", self.target, e)
            return
        threading.Thread(target=self._recv, args=(sock,), name="voice-meter", daemon=True).start()

    def _recv(self, sock):
        while True:
            try:
                msg = json.loads(sock.recv(4096).decode())
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            if isinstance(msg, dict) and msg.get("s"):
                self.last, self.at = msg, time.monotonic()
                self.seq += 1

    def now(self):
        if self.last is None or time.monotonic() - self.at > STALE_S:
            return {"s": "off", "l": 0.0}
        return {"s": self.last.get("s"), "l": float(self.last.get("l") or 0.0)}

    async def stream(self, request):
        from aiohttp import web
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        self.start()
        seen, sent, quiet = -1, None, time.monotonic()
        try:
            await resp.write(b": meter\n\n")
            while True:
                cur = self.now()
                if self.seq != seen or cur != sent:
                    if cur != sent:
                        await resp.write(f"data: {json.dumps(cur)}\n\n".encode())
                        sent, quiet = cur, time.monotonic()
                    seen = self.seq
                elif time.monotonic() - quiet > PING_S:
                    await resp.write(b": ping\n\n")
                    quiet = time.monotonic()
                await asyncio.sleep(1 / RATE)
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        return resp
