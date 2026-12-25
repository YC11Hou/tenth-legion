# SPDX-License-Identifier: MIT
"""One spoken conversation, the same on every ear: once started it keeps listening after
each answer and only ends when the user dismisses AI Legion ("you may go", "dismissed", "end"...). Used by the Siri
Shortcut loop (channels/voice_channel.py), the phone call (web/call.py) and the Mac listener (listener.py).
Pure stdlib, Python 3.9.
"""
import time

from core import i18n  # spoken words in the interface language; recognizers take every pack

DISMISS = tuple(i18n.pattern("patterns.voice.convo.dismiss").split("|"))
# Said on their own (after an optional "ok / mm / then"), these end it too; inside a sentence they do not
ALONE = tuple(i18n.pattern("patterns.voice.convo.alone").split("|"))
LEAD = tuple(i18n.pattern("patterns.voice.convo.lead").split("|"))
QUESTION = tuple(i18n.pattern("patterns.voice.convo.question").split("|"))
BYE = i18n.t("server.voice.convo.bye")   # every way out says "I'll step back"
FILLERS = tuple(i18n.pattern("patterns.voice.convo.fillers").split("|"))
CARRY_S = 20.0         # a fragment is joined to what he says next within this long
EMPTY_LIMIT = 4        # this many rounds in a row with nothing said end the conversation (he walked away)
PUNCT = '\uff0c,\u3002.\uff01!\uff1f?\u3001 ~\u2026'


def core(text):
    return "".join(ch for ch in (text or "") if ch not in PUNCT)


def dismissed(text):
    """He is sending AI Legion away: a short utterance with a dismiss phrase in it (not a long sentence mentioning one)."""
    c = core(text)
    if not c or len(c) > 12 or any(q in c for q in QUESTION):
        return False
    if any(w in c for w in DISMISS):
        return True
    c = c.removesuffix(i18n.pattern("patterns.voice.convo.thanks_you")).removesuffix(i18n.pattern("patterns.voice.convo.thanks"))
    return c in ALONE or any(c.startswith(lead) and c[len(lead):] in ALONE for lead in LEAD)


def fragment(text):
    """A dictation cut at the user's first pause (a filler like "um"): nothing to answer yet, keep it for the next words."""
    c = core(text)
    return bool(c) and (c in FILLERS or len(c) <= 1)


class Conversation:
    """Per ear: joins fragments to the next words, counts empty rounds, says when to stop listening."""

    def __init__(self, clock=time.time, keep=None):
        self.keep = keep or (lambda text: False)        # words of a goodbye that mean something else just now
        self.clock, self.carry, self.carry_at, self.empty = clock, "", 0.0, 0

    def take(self, text):
        """-> ("bye", "") / ("wait", "") / ("empty", "") / ("send", the text to send, with a held fragment in front)."""
        text = " ".join((text or "").split())
        if not core(text):
            self.empty += 1
            return ("bye", "") if self.empty >= EMPTY_LIMIT else ("empty", "")
        self.empty = 0
        if dismissed(text) and not self.keep(text):
            self.carry = ""
            return "bye", ""
        if self.carry and self.clock() - self.carry_at > CARRY_S:
            self.carry = ""
        if fragment(text):
            self.carry, self.carry_at = (self.carry + text).strip(), self.clock()
            return "wait", ""
        whole, self.carry = (self.carry + text).strip(), ""
        return "send", whole
