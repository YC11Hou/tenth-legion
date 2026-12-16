# SPDX-License-Identifier: MIT
"""End of turn: when has he finished saying what he wants (README.md 2.7, RESEARCH.md 0 and 3).

Two signals, as the cascaded voice agents do it (Pipecat smart-turn after Silero, LiveKit's turn detector over the
transcript): the acoustic one, Silero VAD's speech probability per frame (openWakeWord ships the model), says he has
gone quiet; the text one, the words so far, says whether the sentence sounds finished. A finished-sounding sentence
ends the turn after SHORT_S of quiet; one that trails off ("and then", "that is", "because", a comma) waits LONG_S, so a
thinking pause mid-sentence is not cut. Pure Python; the VAD model is passed in.
"""
import functools
import re

from voicechat import convo
from core import i18n  # recognizer words of every language pack


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


ON, OFF = 0.5, 0.35          # speech starts at ON for START frames, ends below OFF (hysteresis)
START = 2
SHORT_S, LONG_S = 0.8, 2.0    # one sentence must not come out in pieces; the 0.3 s filler covers the wait
SETTLE_S = 0.5             # without the recognizer's final, its words must stand still this long (they lag the voice)
TRAIL = tuple(i18n.pattern("patterns.voice.turn.trail").split("|"))
OPEN_PUNCT = ('\uff0c', ",", '\u3001', '\uff1a', ":", "…", "——")
# the recognizer puts a full stop after these too, yet a sentence never ends on them
STRONG_TRAIL = tuple(i18n.pattern("patterns.voice.turn.strong_trail").split("|"))
CLOSE_PUNCT = ('\u3002', '\uff1f', "?", '\uff01', "!")


def trailing(text):
    """True when TEXT stops where a sentence goes on (a conjunction, a filler, a comma) or is too short to be one."""
    t = (text or "").strip()
    if not t:
        return True
    if t.endswith(CLOSE_PUNCT):
        return not t.endswith(('\uff1f', "?")) and t.rstrip('\u3002\uff01!').endswith(STRONG_TRAIL)
    if t.endswith(OPEN_PUNCT):
        return True
    c = "".join(ch for ch in t if ch not in convo.PUNCT)
    if c in _words("patterns.voice.turn.one_word"):
        return False                                # a whole one-word answer, not a fragment
    return len(c) <= 1 or any(c.endswith(w) for w in TRAIL)


ASK_END = tuple(i18n.pattern("patterns.voice.turn.ask_end").split("|"))
ASK_WORDS = tuple(i18n.pattern("patterns.voice.turn.ask_words").split("|"))
ASK_START = tuple(i18n.pattern("patterns.voice.turn.ask_start").split("|"))   # a request


def asks(text):
    """True when TEXT is a whole question or request: the one kind of turn answered soon."""
    t = (text or "").strip()
    if trailing(t):
        return False
    c = "".join(ch for ch in t if ch not in convo.PUNCT)
    last = re.split('[\uff0c,\u3002\uff1b;]', t.rstrip('\u3002\uff01!'))[-1]       # "..., how do I do question three": a question word in the last clause
    return (t.endswith(('\uff1f', "?")) or c.endswith(ASK_END) or any(w in last for w in ASK_WORDS)
            or any(re.sub(r"(?i)^\W*(hey)?\W*(tenthlegion)?\W*", "", x).startswith(ASK_START) for x in (c, last.strip())))


def hold_s(text, short_s=SHORT_S, long_s=LONG_S):
    return long_s if trailing(text) else short_s


class Turn:
    """Fed one VAD probability per frame; done(text) once he has been quiet long enough for what he has said."""

    def __init__(self, clock, short_s=SHORT_S, long_s=LONG_S):
        self.clock, self.short_s, self.long_s = clock, short_s, long_s
        self.speaking, self.run, self.quiet_since, self.voice_at, self.seen = False, 0, None, 0.0, False

    def feed(self, prob):
        now = self.clock()
        if prob >= ON:
            self.run += 1
            self.voice_at = now
            if self.run >= START:
                self.speaking, self.quiet_since, self.seen = True, None, True
        elif prob < OFF:
            self.run = 0
            if self.speaking:
                self.speaking, self.quiet_since = False, now
        return self.speaking

    def quiet_for(self):
        if self.speaking:
            return 0.0
        return self.clock() - (self.quiet_since if self.quiet_since is not None else self.voice_at)

    def done(self, text, final, still_s):
        """His turn is over: quiet for the pause TEXT calls for, and the words caught up with the voice: FINAL (the
 recognizer finalised the last piece, with its punctuation) or, without it, unchanged for SETTLE_S and the pause
 SETTLE_S longer."""
        if not text.strip() or self.speaking:
            return False
        hold, q = hold_s(text, self.short_s, self.long_s), self.quiet_for()
        return q >= hold and (final or (still_s >= SETTLE_S and q >= hold + SETTLE_S))

    def touch(self):
        """New words arrived: if the VAD has not heard this utterance (a quiet voice), the words stand in for it."""
        if not self.seen:
            self.voice_at = self.clock()

    def reset(self):
        """A new utterance begins (the last one was taken)."""
        self.run, self.seen = 0, self.speaking
        self.quiet_since = None if self.speaking else self.clock()
        self.voice_at = self.clock()
