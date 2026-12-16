# SPDX-License-Identifier: MIT
"""Full duplex: when the microphone may count speech while Tenth Legion itself is talking (pure Python, no audio library).

Whether Tenth Legion's voice can reach the microphone decides everything. Into headphones it cannot, so his speech over
Tenth Legion counts at the normal threshold. Out of speakers it does: BargeIn then learns the echo's level during the first
GRACE_S of each utterance (the 90th percentile of frame RMS) and counts a frame as his voice only when it is RATIO
times louder than that, for START_FRAMES frames in a row. Which output is in use is read from system_profiler
(OutputWatcher, every POLL_S), since AirPods come and go while the listener runs.
"""
import json
import subprocess
import threading
import time

from core import i18n  # device words of every language pack

HEADPHONE_WORDS = tuple(i18n.pattern("patterns.voice.duplex.headphone_words").split("|"))
SPEAKER_WORDS = tuple(i18n.pattern("patterns.voice.duplex.speaker_words").split("|"))


def output_kind(items):
    """'headphones' or 'speakers' for system_profiler's SPAudioDataType items (the default output decides)."""
    for it in items or []:
        if it.get("coreaudio_default_audio_output_device") != "spaudio_yes":
            continue
        name = str(it.get("_name", "")).lower()
        transport = str(it.get("coreaudio_device_transport", ""))
        if any(w in name for w in SPEAKER_WORDS) or transport.endswith(("builtin", "hdmi", "displayport", "airplay")):
            return "speakers"
        if any(w in name for w in HEADPHONE_WORDS) or transport.endswith("bluetooth"):
            return "headphones"
        return "speakers"
    return "speakers"


class OutputWatcher:
    """The current output kind, refreshed in the background; a fixed MODE ('headphones' / 'speakers') skips polling."""
    POLL_S = 30

    def __init__(self, mode="auto"):
        self.kind = mode if mode in ("headphones", "speakers") else "speakers"
        if mode == "auto":
            self.refresh()
            threading.Thread(target=self._poll, daemon=True).start()

    def refresh(self):
        try:
            out = subprocess.run(["system_profiler", "SPAudioDataType", "-json"], capture_output=True, text=True, timeout=10)
            self.kind = output_kind(json.loads(out.stdout).get("SPAudioDataType", [{}])[0].get("_items"))
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            pass

    def _poll(self):
        while True:
            time.sleep(self.POLL_S)
            self.refresh()


class BargeIn:
    """Fed one frame's RMS while Tenth Legion speaks; True once his voice is heard over it."""
    GRACE_S, RATIO, START_FRAMES, FRAME_S = 0.4, 2.5, 4, 0.08

    def __init__(self, base_on, kind):
        self.base_on, self.kind = base_on, kind
        self.echo, self.loud, self.n = [], 0, 0

    @property
    def threshold(self):
        if self.kind == "headphones" or not self.echo:
            return self.base_on
        s = sorted(self.echo)
        return max(self.base_on, self.RATIO * s[int(0.9 * (len(s) - 1))])

    def feed(self, level):
        self.n += 1
        if self.kind == "speakers" and self.n * self.FRAME_S <= self.GRACE_S:
            self.echo.append(level)
            return False
        self.loud = self.loud + 1 if level >= self.threshold else 0
        return self.loud >= (self.START_FRAMES if self.kind == "speakers" else 2)
