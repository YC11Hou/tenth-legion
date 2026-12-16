# SPDX-License-Identifier: MIT
"""When a spoken request starts and ends, from the level of each 80 ms frame (pure Python, no audio library).

NoiseFloor follows the room's level while Tenth Legion is idle: the 20th percentile of the last ~4 s of frame RMS, so
speech in that window does not raise it. Endpointer, started at the wake word, calls a frame speech when its RMS is
above max(MIN_LEVEL, RATIO x floor) and silence below 0.7 of that (hysteresis). Speech must last START_FRAMES frames
to count (a click does not); the request ends after END_SILENCE_S of silence, is dropped if no speech comes within
START_TIMEOUT_S, and is cut at MAX_S.
"""
import math
from collections import deque

FRAME_S = 0.08
MIN_LEVEL = 0.01


def frames(seconds):
    """Whole frames covering at least SECONDS."""
    return math.ceil(seconds / FRAME_S - 1e-9)


def rms(samples) -> float:
    """RMS of int16 samples scaled to [-1, 1]; any sequence of numbers (numpy arrays included)."""
    n = len(samples)
    if not n:
        return 0.0
    try:
        import numpy as np
        a = np.asarray(samples, dtype=np.float32) / 32768.0
        return float(np.sqrt(np.mean(a * a)))
    except ImportError:
        return math.sqrt(sum((s / 32768.0) ** 2 for s in samples) / n)


class NoiseFloor:
    def __init__(self, window=50, quantile=0.2, initial=0.003):
        self.levels, self.quantile, self.initial = deque(maxlen=window), quantile, initial

    def update(self, level):
        self.levels.append(level)

    @property
    def value(self):
        if len(self.levels) < 5:
            return self.initial
        s = sorted(self.levels)
        return s[int(self.quantile * (len(s) - 1))]


class Endpointer:
    SPEECH_DONE, NO_SPEECH, TOO_LONG = "speech_done", "no_speech", "too_long"

    def __init__(self, floor=0.003, ratio=3.0, start_frames=2, end_silence_s=1.0, start_timeout_s=5.0, max_s=30.0):
        self.on = max(MIN_LEVEL, ratio * floor)
        self.off = 0.7 * self.on
        self.start_frames = start_frames
        self.end_frames = frames(end_silence_s)
        self.start_timeout = frames(start_timeout_s)
        self.max_frames = frames(max_s)
        self.n, self.loud, self.quiet, self.started = 0, 0, 0, False

    def feed(self, level):
        """One frame's RMS; returns None while the request goes on, else SPEECH_DONE / NO_SPEECH / TOO_LONG."""
        self.n += 1
        if not self.started:
            self.loud = self.loud + 1 if level >= self.on else 0
            if self.loud >= self.start_frames:
                self.started = True
            elif self.n >= self.start_timeout:
                return self.NO_SPEECH
        else:
            self.quiet = self.quiet + 1 if level < self.off else 0
            if self.quiet >= self.end_frames:
                return self.SPEECH_DONE
        if self.n >= self.max_frames:
            return self.TOO_LONG if self.started else self.NO_SPEECH
        return None
