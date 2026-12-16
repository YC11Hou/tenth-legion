# SPDX-License-Identifier: MIT
"""Wake word the wake phrase: openWakeWord's pretrained hey_jarvis model (ONNX, runs on CPU in about 1 ms per frame).

openWakeWord turns 80 ms frames of 16 kHz audio into mel features, a shared speech embedding, then a small classifier
whose score is the chance the last ~1.5 s ended in the phrase. A trigger needs PATIENCE frames in a row at or above
THRESHOLD, then the model's buffers are reset and further triggers wait COOLDOWN_S, so one phrase wakes once.
Every attempt (frames scoring at least NEAR in a row) is summarised in `attempt` when it ends or fires, so a missed
the wake phrase can be told apart from one never heard (several calls before it woke). With clip_dir
the last CLIP_S of audio of every attempt that reached the threshold is kept as a WAV (newest CLIP_KEEP), so false and
missed wakes can be replayed when tuning (two false wakes once left only their peak scores).
"""
import collections
import time
import wave
from datetime import datetime
from pathlib import Path

RATE = 16000
FRAME = 1280                 # 80 ms, the frame openWakeWord is trained on
MODEL = "hey_jarvis"
NEAR = 0.15                  # a score this high is an attempt worth logging, even when it never reaches the threshold
CLIP_S = 3.0                 # audio kept (ring): the ~1.5 s phrase window plus context, for clips and wakecheck.py
CLIP_KEEP = 40               # saved attempt clips kept (oldest deleted)


class WakeWord:
    def __init__(self, threshold=0.5, patience=2, cooldown_s=2.0, model=None, clock=time.monotonic, clip_dir=None):
        if model is None:
            from openwakeword import utils
            from openwakeword.model import Model
            utils.download_models([MODEL])          # no-op once the files are in the package's resources
            model = Model(wakeword_models=[MODEL], inference_framework="onnx")
        self.model, self.threshold, self.patience, self.cooldown_s, self.clock = model, threshold, patience, cooldown_s, clock
        self.run, self.quiet_until, self.score = 0, 0.0, 0.0
        self.attempt, self._cur = None, None   # last finished attempt (dict), the one in progress
        self.clip_dir = Path(clip_dir) if clip_dir else None
        self.ring = collections.deque(maxlen=int(CLIP_S * RATE / FRAME))

    def feed(self, frame) -> bool:
        """One FRAME of int16 samples; True exactly once per detected phrase."""
        if frame is not None:
            self.ring.append(bytes(frame))
        t0 = time.perf_counter()
        self.score = float(self.model.predict(frame).get(MODEL, 0.0))
        self._track((time.perf_counter() - t0) * 1000)
        if self.clock() < self.quiet_until:
            return False
        self.run = self.run + 1 if self.score >= self.threshold else 0
        if self.run < self.patience:
            return False
        self._end(fired=True)
        self.reset()
        self.quiet_until = self.clock() + self.cooldown_s
        return True

    def _track(self, ms):
        c = self._cur
        if self.score < NEAR:
            if c is not None:
                self._end(fired=False)
            return
        if c is None:
            c = self._cur = {"peak": 0.0, "frames": 0, "hits": 0, "best_run": 0, "run": 0, "max_ms": 0.0,
                             "cooling": self.clock() < self.quiet_until, "trace": []}
        hit = self.score >= self.threshold
        c["run"] = c["run"] + 1 if hit else 0
        c["peak"], c["frames"], c["hits"] = max(c["peak"], self.score), c["frames"] + 1, c["hits"] + hit
        c["best_run"], c["max_ms"] = max(c["best_run"], c["run"]), max(c["max_ms"], ms)
        c["trace"].append(round(self.score, 2))

    def _end(self, fired):
        c, self._cur = self._cur, None
        if c is not None:
            c.pop("run")
            self.attempt = {**c, "fired": fired, "threshold": self.threshold, "patience": self.patience,
                            "clip": self._save(c, fired) if c["peak"] >= self.threshold else None}

    def recent(self):
        """The last CLIP_S of audio fed (16 kHz int16 bytes): what wakecheck.py transcribes after a trigger."""
        return b"".join(self.ring)

    def _save(self, c, fired):
        """The attempt's last CLIP_S of audio as a 16 kHz WAV in clip_dir; its name, or None (never raises)."""
        if self.clip_dir is None or not self.ring:
            return None
        try:
            self.clip_dir.mkdir(parents=True, exist_ok=True)
            name = f"{datetime.now():%Y%m%d-%H%M%S}-{'fired' if fired else 'miss'}-{c['peak']:.2f}.wav"
            with wave.open(str(self.clip_dir / name), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(b"".join(self.ring))
            for old in sorted(self.clip_dir.glob("*.wav"))[:-CLIP_KEEP]:
                old.unlink()
            return name
        except OSError:
            return None

    def reset(self):
        self.run, self._cur = 0, None
        self.model.reset()
