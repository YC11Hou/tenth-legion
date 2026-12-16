# SPDX-License-Identifier: MIT
"""The live meter the voice window draws (web/voicemeter.py -> js/voicelog.js): what the ear is doing and how loud the mic is.

listener -> service: one datagram per mic frame on a unix socket beside link.sock, {"s": phase, "l": level 0..1, "t": epoch}.
Fire and forget: nobody listening (service down, no window open) costs one failed sendto, and the listener's own
state is only read, never changed. Phases: idle (waiting for the wake phrase), listening, hearing (his voice right now),
thinking (a turn sent, its answer not yet heard), speaking (Tenth Legion is saying a line).
Python 3.9, stdlib only (both halves import it).
"""
import json
import math
import socket
import time

from voicechat import endpoint, protocol

NAME = "meter.sock"
THINK_CAP_S = 10.0           # a Doubao turn with no voice back this long is no longer "thinking" (as realtime.tick)
FLOOR_DB, TOP_DB = -58.0, -18.0     # dBFS mapped to level 0 and 1: room hum stays near 0, normal speech fills it


def path(state_dir=None):
    return protocol.socket_path(state_dir).with_name(NAME)


def level(frame):
    r = endpoint.rms(frame)
    if r <= 0:
        return 0.0
    return round(min(1.0, max(0.0, (20 * math.log10(r) - FLOOR_DB) / (TOP_DB - FLOOR_DB))), 3)


def realtime_phase(chat):
    """realtime.RealtimeChat (trigger "doubao"): its player, session and the turn's timing marks."""
    player, t = getattr(chat, "player", None), getattr(chat, "timing", None) or {}
    if player is not None and getattr(player, "busy", False):
        return "speaking"
    if getattr(chat, "sess", None) is None and not getattr(chat, "opening", False):
        return "idle"
    if "speech" in t and "asr_end" not in t:
        return "hearing"
    clock = getattr(chat, "clock", time.monotonic)
    if "asr_end" in t and "first_audio" not in t and clock() - t["asr_end"] < THINK_CAP_S:
        return "thinking"
    return "listening"


def phase(lis):
    """The phase of a Listener (or ImeChat, or RealtimeChat) read from its state; getattr keeps any variant safe."""
    if hasattr(lis, "sess"):
        return realtime_phase(lis)
    g = lambda name, default=None: getattr(lis, name, default)
    if g("speaking"):
        return "speaking"
    ep, turn = g("ep"), g("turn")
    if g("conv") and ((turn is not None and getattr(turn, "speaking", False)) or (ep is not None and getattr(ep, "started", False))):
        return "hearing"
    if g("waiting_first") or g("awaiting", 0) or g("transcribing", 0):
        return "thinking"
    return "listening" if g("conv") else "idle"


class Sender:
    def __init__(self, target=None):
        self.target, self.sock, self.last = str(target or path()), None, None

    def send(self, msg):
        try:
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self.sock.setblocking(False)
            self.sock.sendto(json.dumps(msg).encode(), self.target)
        except OSError:
            pass                    # no receiver or a full buffer: the meter is best effort

    def feed(self, lis, frame=None):
        """After each listener event: every mic frame sends its level, other events only a phase change."""
        try:
            s = phase(lis)
            if frame is None and s == self.last:
                return
            self.last = s
            self.send({"s": s, "l": level(frame) if frame is not None else 0.0, "t": round(time.time(), 3)})
        except Exception:           # noqa: BLE001 (the meter must never break the ear)
            pass


_sender = None


def feed(lis, frame=None):
    global _sender
    if _sender is None:
        _sender = Sender()
    _sender.feed(lis, frame)
