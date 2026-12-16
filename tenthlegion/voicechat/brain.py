# SPDX-License-Identifier: MIT
"""The bridge between the fast voice (Doubao's realtime model, the "cerebellum") and the slow brain (Tenth Legion's Claude
main session) in the Mac conversation.

Designs it follows (RESEARCH.md 4, 6): Talker-Reasoner (DeepMind, arXiv 2410.08328): the talker keeps the
conversation going and never blocks on the reasoner, the reasoner's results are fed back as the talker's context;
OpenAI Realtime / Pipecat async function calls: a delegated request returns at once ("working on it in the background"), its result arrives
later as a new item the voice model turns into speech; LiveKit: nothing is said over the user, queued speech waits
for a gap and stale progress is dropped.

1. When: every finished user turn (Doubao's ASR end) is judged by needs_brain: his data, the computer, the web, a
 dispatch, a plan or analysis go to the brain; chat stays with Doubao. Doubao's own reply is the backstop: if it
 says it will hand something on ("I will have the background ...") and the turn was not sent, it is sent then.
2. Sending: slow.delegate(text, context) with the last few lines of the spoken conversation, so the brain knows what
 was said; the brain's reply, route notice and dispatch report come back through on_slow with that turn's id.
3. Speaking it: a result is said the moment it comes (the service sends the 🔊 line as it is written), or at his
 first pause if he is speaking, cutting any fast-tier line; Doubao's voice says it word for word (SayHello; Doubao once re-worded an English
 original). Reports and progress lines ("I'm looking at the mailbox") wait for a gap (RELAY_GAP_S), progress only when fresh.
4. Cancel: "never mind / not needed / cancel" while a turn is out mutes that turn (its results are not spoken) and tells the
 brain (slow.cancel); barge-in drops queued progress lines, never a queued result.
5. Context sync both ways: the brain gets the spoken dialogue with each request; Doubao gets each result as
 knowledge, so a follow-up question about it can be answered by Doubao itself.

Transport-free (fast / slow are small adapters), so tests drive it with fakes. Doubao 2.0 event ids from the official
doc (https://www.volcengine.com/docs/6561/1594356).
"""
import asyncio
import difflib
import functools
import re
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

from voicechat import addressee, convo, focus, merge, protocol
from core import home as jvhome  # noqa: E402 (the data root)
from core import owner  # the owner's address / profile in the persona (config `owner`)
from core import i18n  # interface language of the spoken lines and prompts; recognizers take every pack


@functools.lru_cache(maxsize=None)
def _rx(key):
    """The compiled recognizer of KEY over every language pack (packs do not change while running)."""
    return re.compile(i18n.pattern(key))


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


ASR_INFO, ASR_TEXT, ASR_END = 450, 451, 459
TTS_START, TTS_SAID, TTS_AUDIO, TTS_END = 350, 351, 352, 359
CHAT_TEXT, CHAT_END = 550, 559

REPORT_WAIT_S = 90.0       # a dispatch report waits this long at most while one of his turns is still with the brain
RESULT_START_S = 4.0       # a result handed to Doubao whose audio has not started by then is taken as not said
REDIAL_GAP_S = 8.0         # a deaf session is reopened at most this often (30 s dropped a whole reply)
DEAF_TRIES = 3             # a line Doubao gave no audio is tried this many times before it is left to the chat
RELAY_GAP_S = 0.6          # quiet this long (neither speaking) before a queued result is spoken
PROGRESS_FRESH_S = 6.0     # a progress line older than this is not worth saying any more
HISTORY = 16               # the brain gets the whole stretch around a mistake, not just his words

# Doubao's persona addition: it does not pretend to do what only the brain can, and it relays what the brain finds.
ROLE = (i18n.t("prompts.voice.brain.role"))
PERSONA = (i18n.t("prompts.voice.brain.persona"))
ROLE, PERSONA = owner.fill(ROLE), owner.fill(PERSONA)   # the owner's own words, from config `owner`
RECENT_CHARS = 500

BRAIN_WORDS = tuple(i18n.pattern("patterns.voice.brain.brain_words").split("|"))
CHAT_ONLY = tuple(i18n.pattern("patterns.voice.brain.chat_only").split("|"))
HOLD = tuple(i18n.t("server.voice.brain.hold").split("\n"))   # said word for word while the brain takes the turn
def hold_line(text, n=0):
    """A short holding line. It names the question only by its number, never by echoing his
 raw words: the echoed ASR was once heard back through the mic and fed a loop."""
    m = _rx("patterns.voice.brain.question_no").search(text or "")
    return i18n.t("server.voice.brain.hold_question", group=m.group(1)) if m else HOLD[n % len(HOLD)]


ECHO_TAIL_S = 1.5          # speech starting this soon after Doubao stops may still be its echo
ECHO_S = 20.0              # what Doubao said within this long can come back through the mic as an echo


def echo_of(text, spoken):
    """TEXT is mostly what Doubao just said (SPOKEN: its recent lines) heard back: drop it (an echo loop)."""
    t, ref = core(text), core("".join(spoken))
    if not t or not ref:
        return False
    if len(t) <= 3:
        return t in ref
    blocks = difflib.SequenceMatcher(None, t, ref, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 3) / len(t) >= 0.6


HANDOFF_SAID = tuple(i18n.pattern("patterns.voice.brain.handoff_said").split("|"))
CANCEL = tuple(i18n.pattern("patterns.voice.brain.cancel").split("|"))
PUNCT = '\uff0c,\u3002.\uff01!\uff1f?\u3001 ~\u2026'


def core(text):
    return "".join(ch for ch in (text or "") if ch not in PUNCT)


ACKS = tuple(i18n.pattern("patterns.voice.brain.acks").split("|"))
FEEDBACK = tuple(i18n.pattern("patterns.voice.brain.feedback").split("|"))
STEADY = tuple(i18n.t("server.voice.brain.steady").split("\n"))
STEADY_S, STEADY_MAX = 6.0, 1       # while the brain works: a line of its progress, else a steady line this often
#: talking a problem through, he pauses mid-step; after Doubao's own end of speech
# only a whole question is answered soon, a statement waits a long silence, a half sentence longer still
ASK_S, SAY_S, TRAIL_S = 1.5, 3.5, 6.0
CHECKS = tuple(i18n.pattern("patterns.voice.brain.checks").split("|"))   # is the line open: a chat
QUESTION = tuple(i18n.pattern("patterns.voice.brain.question").split("|"))
NOTED = i18n.t("server.voice.brain.noted")           # a statement or instruction handed on: acknowledged, no "let me check" / "still checking" for it


def looks_up(text):
    """A question or request the brain goes off to answer (a holding line fits), not a statement or instruction."""
    from voicechat import turn
    return turn.asks(text) or reads(text) or any(q in (text or "") for q in QUESTION)


WAKEISH = re.compile(i18n.pattern("patterns.voice.brain.wakeish"))
STOP = tuple(i18n.pattern("patterns.voice.brain.stop").split("|"))


def stops(text):
    """Spoken "stop / stop stop stop / be quiet / silence": silence now, no answer, nothing to the brain."""
    c = core(NAME_FIX.sub("", text or "")).lower()
    return bool(c) and len(c) <= 8 and (any(w in c for w in STOP[1:]) or bool(_rx("patterns.voice.brain.stop_bare").fullmatch(c)))


BACKCHANNEL = re.compile(i18n.pattern("patterns.voice.brain.backchannel"))


def backchannel(text):
    """A bare "mm / right / ok" while Tenth Legion speaks: listening, not cutting in."""
    return bool(BACKCHANNEL.match(core(text)))


def chitchat(text):
    """The only turns Doubao may answer itself: greetings, thanks, acknowledgements, checking the line,
 and a misheard wake word."""
    if WAKEISH.match(text or ""):
        return True
    t = _rx("patterns.voice.brain.wake_prefix").sub("", text or "")
    c = core(t)
    if not c:
        return True
    if (len(c) <= 14 and any(w in c for w in CHECKS)) or (len(c) <= 8 and c.endswith(_words("patterns.voice.brain.tag_end"))):
        return True
    return len(c) <= 6 and any(c.startswith(w) for w in CHAT_ONLY + ACKS) and not any(q in t for q in QUESTION)


def needs_brain(text):
    """Every turn that is not chitchat goes to the brain (Doubao may only read the brain's words, read
 its progress, and chat; facts, progress, explanations, feedback, anything to be done are the brain's)."""
    return not chitchat(text)


NAME_FIX = re.compile(i18n.pattern("patterns.voice.brain.name_fix"))
READ = tuple(i18n.pattern("patterns.voice.brain.read").split("|"))


def reads(text):
    """He wants something read out (a question, its options, an original text): the whole reply, word for word."""
    t = text or ""
    return any(w in t for w in READ) or bool(_rx("patterns.voice.brain.question_ref").search(t))


def trails(text):
    """Ends where a sentence goes on (turn.py's rule)."""
    from voicechat import turn
    return turn.trailing(text)


ASIDE_KEEP_S = 90.0        # a turn held as talk to the people around him is sent if he asks for it within this long
COMPANY_S = 600.0          # after the user says they were not talking to Tenth Legion, their turns may be for the people around them for this long
COMPANY_HINT = (i18n.t("prompts.voice.brain.company_hint"))
OWN_MAX = 24               # Doubao's own small talk longer than this, or containing the Chinese word for "background" or bracketed asides, is cut
REPORT_STALE_S = 300.0     # a dispatch report not said within this long is left to the chat, not read late
MARK = re.compile('\u3010[^\u3011]*\u3011|\\[[^\\]]*\\]')
BOSSES = re.compile(r"(?i)(" + re.escape(owner.address() or "\x00") + '[\uff0c,\u3001\\s]*){2,}')


def clean(text):
    """What is said aloud: no internal markers (the "background result, relay to the user" tag), no doubled form of address."""
    return BOSSES.sub(owner.address() + i18n.t("server.voice.brain.comma"), MARK.sub("", text or "")).strip()


def settle_s(text):
    """How long his silence after TEXT must last before the turn is taken (ASK_S / SAY_S / TRAIL_S)."""
    from voicechat import turn
    return TRAIL_S if turn.trailing(text) else ASK_S if turn.asks(text) else SAY_S


#: every way out says it before the session closes
BYE, BYE_S = i18n.t("server.voice.brain.bye"), 2.5
OFF_BYE = i18n.t("server.voice.brain.off_bye")
# the stand-by goodbye was handed to Doubao once and the session closed 2.5 s later while he talked on:
# never heard. The close now waits until it was really voiced: said again once he stops, handed again when no audio came
BYE_RETRY_S, BYE_TRIES, BYE_MAX_S = 3.0, 3, 12.0
# = close the conversation, the wake word stays
VOICE_OFF = re.compile(i18n.pattern("patterns.voice.brain.voice_off"))
BARE_OFF = re.compile(i18n.pattern("patterns.voice.brain.bare_off"))


def voice_off(text):
    """The user turns the voice off for now: phrasings like "turn voice off", "voice can be off for a while", "can you turn it off for now"."""
    c = core(NAME_FIX.sub("", text or ""))
    if not c or len(c) > 16 or _rx("patterns.voice.brain.not_off").search(c):
        return False
    return bool(VOICE_OFF.search(c) or BARE_OFF.match(c))


def dismisses(text):
    """The user sends Tenth Legion away: convo.dismissed plus "you can go now"-style phrasings."""
    t = NAME_FIX.sub("", text or "")
    if cancels(t):
        return False                                # "never mind, no need" calls a request off, it does not end the chat
    return voice_off(t) or convo.dismissed(t) or sleeps(t) or bool(_rx("patterns.voice.brain.dismiss_words").search(core(t))) and len(core(t)) <= 12 or farewell(t)


GO = re.compile(i18n.pattern("patterns.voice.brain.go"))
SHUT = re.compile(i18n.pattern("patterns.voice.brain.shut"))


TAG = re.compile(i18n.pattern("patterns.voice.brain.tag"))
TAIL_GO = re.compile(i18n.pattern("patterns.voice.brain.tail_go"))


def dismiss_tail(text):
    """(True, words before it) when the user's turn ends with a goodbye to Tenth Legion, a tag question after it allowed (went to the brain with a "one moment / checking" filler)."""
    parts = addressee.clauses(NAME_FIX.sub("", text or ""))
    while parts and TAG.match(parts[-1]):
        parts.pop()
    if parts and TAIL_GO.match(parts[-1]):
        rest = [c for c in parts[:-1] if not (GO.match(c) or SHUT.match(c) or TAIL_GO.match(c) or TAG.match(c))]
        return True, i18n.t("server.voice.brain.comma2").join(rest)
    return False, ""



FILLER = re.compile(i18n.pattern("patterns.voice.brain.filler"))


def dismiss_clause(text):
    """a goodbye clause anywhere in a turn whose other
 clauses only say it was not meant for Tenth Legion (or are fillers) ends the chat; any other content keeps it a turn."""
    parts = [c for c in addressee.clauses(NAME_FIX.sub("", text or "")) if not TAG.match(c)]
    go = [c for c in parts if GO.match(c) or TAIL_GO.match(c)]
    rest = [c for c in parts if c not in go and not FILLER.match(c)]
    return bool(go) and all(addressee.disowns(c) for c in rest)

def farewell(text):
    """Every clause is a goodbye or a shut-it-off, at least one a goodbye (went to the brain and its stale answer played on ~10 s)."""
    parts = addressee.clauses(text)
    return bool(parts) and any(GO.match(c) for c in parts) and all(GO.match(c) or SHUT.match(c) for c in parts)


# went to the brain with holding lines; going to bed ends the conversation at once
SLEEP = re.compile(i18n.pattern("patterns.voice.brain.sleep_head") + re.escape(owner.address() or "\x00") + i18n.pattern("patterns.voice.brain.sleep_tail"))


def sleeps(text):
    """Phrases like "go to sleep / I'm off to bed / good night / take a rest" said on their own."""
    c = core(text).lower()
    return bool(c) and len(c) <= 8 and bool(SLEEP.match(c))


def cancels(text):
    c = core(text)
    return bool(c) and len(c) <= 10 and any(w in c for w in CANCEL)


def data_type(data):
    """Doubao's tts_type of a TTS event: "default" = its own reply, "chat_tts_text" = words we gave it."""
    return data.get("tts_type", "default") if isinstance(data, dict) else "default"


class Brain:
    """Fed Doubao's events (on_doubao) and the brain's lines (on_slow); tick speaks what waits when there is a gap.
 FAST: say(text) word for word, relay(text) as knowledge. SLOW: delegate(text, context) -> turn id, cancel(tid)."""

    def __init__(self, fast, slow, clock=time.monotonic, log=lambda *_: None):
        self.fast, self.slow, self.clock, self.log = fast, slow, clock, log
        self.history, self.out, self.muted, self.asked = [], {}, set(), {}   # out: tid -> request, still open
        self.came = {}                      # tid -> when the service had its result text (wall clock): latency log
        self.audio_wait = None              # (text shown, handed to Doubao) of the result whose audio has not begun
        self.piece_of = None                # the turn whose 🔊 line is being said piece by piece
        self.answer_last = False            # the last line handed to Doubao was an answer, not a filler
        self.playing = lambda: False        # attach: the local player still has audio queued
        self.line_fn = None                 # attach: "open" / "soon" (being opened, redialled) / "closed"
        self.own_cut = False                # Doubao's current own reply was cut: its text stays out of the voice log
        self.lock = threading.RLock()       # Doubao's events and the service's lines arrive on different threads
        self.since = 0.0                    # when the last turn went to the brain
        self.pend, self.pend_at = "", 0.0   # his words waiting settle_s for more before they go to the brain
        self.pend_moved, self.pend_n = False, 0   # a piece of the pending turn moved the pointer / pieces in it
        self.own_ok = False                 # Doubao may voice its own reply to his last piece (chitchat, nothing pending)
        self.own_on = False                 # Doubao is voicing its own reply (TTS tts_type default, not ended)
        self.history_said = []              # results already said aloud (said_before)
        self.lines = []                     # (wall time, text) of history: which question the talk is on now
        self.focus_fn = None                # tests: a fixed focus instead of state/voicechat/focus.json
        self.end_at, self.end_fn = 0.0, None   # set by a dismissal: the session closes once the goodbye is said
        self.bye, self.bye_heard = None, -1e9  # the goodbye being said (say_bye) / when a goodbye was last really heard
        self.away = False                   # dismissed: nothing more is said (it would reopen the session) until he speaks
        self.spoke_at, self.steadies = 0.0, 0
        self.holds = 0
        self.results, self.progress = [], []                   # queued (tid, text) / (time, text)
        self.spoken = []                                       # (time, text) Doubao said: echo check
        self.bot_off_at, self.overlap = -9.0, False            # his speech began while Doubao spoke / just after
        self.reports = []                                      # queued dispatch reports (time, text)
        self.user_on = self.bot_on = False
        self.result_on = False              # Doubao is saying a brain result: nothing of the fast tier cuts it
        self.result_due = False             # a result was just handed to Doubao; its audio has not started yet
        self.saying, self.resaid, self.started, self.deaf_n = None, set(), False, {}   # the result last handed to Doubao / texts already re-queued once
        self.latest, self.last_tid = None, None   # the newest reply's turn / the turn of the line last handed to Doubao
        self.pieces, self.lost = [], []     # the newest reply's lines as they came / lines whose audio never came
        self.cut_by_him = None              # the result line the user's speech cut off: said again if that was only a filler acknowledgement
        self.redial_fn, self.redial_at = None, -99.0   # attach: reopen Doubao's session (it went deaf)
        self.tts_at = 0.0                   # last TTS event from Doubao: a "saying" state with none for long is stale
        self.quiet_since = clock()
        self.asr, self.bot, self.last_user, self.sent_last = "", "", "", False
        self.judge = None                   # attach: merge.Judge; None = a newer reply cuts the older at once
        self.spawn = lambda fn: threading.Thread(target=fn, daemon=True).start()
        self.merging, self.spawning = None, False   # a newer reply held while judged (merge.py) / its judge being started
        self.kept, self.chained = set(), set()      # older replies an append keeps ahead / newer ones appended behind
        self.chain_old = []                 # what the kept replies say: appended lines skip it
        self.aside_held = None              # (time, text) of a turn read as talk to the people around him (2.14)
        self.company_at = -1e9              # when the user last said they were not talking to Tenth Legion: people are around them

    # ------------------------------------------------------------ the fast voice's events
    def on_doubao(self, ev, data):
        with self.lock:
            self._doubao(ev, data)

    def _doubao(self, ev, data):
        if ev in (TTS_START, TTS_SAID, TTS_AUDIO, TTS_END):
            self.tts_at = self.clock()
        self.bye_event(ev, data)
        if ev == ASR_INFO:
            self.overlap = self.bot_on or self.clock() - self.bot_off_at < ECHO_TAIL_S
            self.user_on, self.own_ok = True, False
            if self.result_on and self.saying:      # his voice drops Doubao's audio: the line may be cut here
                self.cut_by_him = self.saying
            self.progress.clear()                   # he talks: stale progress is dropped, results wait
            if self.bot:                            # a cut reply (no CHAT_END) was once joined to the next one
                self.log(f"voice brain: Doubao's own reply cut: {self.bot!r}")
                self.bot, self.own_cut = "", False
        elif ev == ASR_TEXT and isinstance(data, dict):
            fin = [r.get("text", "") for r in data.get("results", []) if not r.get("is_interim")]
            if fin:
                self.asr = fin[-1]
        elif ev == ASR_END:
            self.user_on = False
            self.quiet_since = self.clock()
            text, self.asr = self.asr, ""
            cut, self.cut_by_him = self.cut_by_him, None
            if cut and text and backchannel(text) and not self.away and cut[0] not in self.muted:
                self.history_said = [x for x in self.history_said if x != clean(cut[1]).rstrip('\u3002.\uff01!')]
                self.results.insert(0, cut)         # only "mm": the cut line is said again, whole
                self.result_on = self.bot_on = False
                self.log(f"voice brain: his {text!r} was a backchannel, saying the cut line of {cut[0]} again")
                text = ""
            if text:
                self.on_user(text)
            if self.results:                        # an answer waiting is said at his first pause, no gap
                self._tick()
        elif ev == TTS_START:
            self.bot_on, self.result_due = True, False
            self.started = self.started or data_type(data) != "default"
            if self.audio_wait and data_type(data) != "default":
                shown, said = self.audio_wait
                self.audio_wait = None
                self.log(f"voice brain: result audio started {time.time() - shown:.2f}s after its text showed "
                         f"({time.time() - said:.2f}s after it was handed to Doubao)")
            # its own reply is tts_type "default", words we gave it "chat_tts_text"; audio comes before its text
            self.own_on = isinstance(data, dict) and data.get("tts_type", "default") == "default"
            if self.own_on and not self.own_ok:     # over him: cut before a sound
                self.requeue("Doubao's own reply was cut")   # the cut took our result with it
                self.mute()
            elif self.own_on:
                self.own_cut = False                # an own reply it may say (chitchat): its text is shown
        elif ev == TTS_SAID and isinstance(data, dict) and data.get("text"):
            self.spoken.append((self.clock(), data["text"]))
            self.log(f"voice brain: doubao read {len(data['text'])} chars: {data['text']}")   # what was really spoken
        elif ev == TTS_END and (self.result_due or self.result_on and not self.started):
            self.own_on = False                     # the end of a line the result cut (Doubao's own cut reply),
                                                    # not of the result: it stays "on", the watchdog says it again
        elif ev == TTS_END:
            self.bot_on, self.bot_off_at, self.own_on, self.result_on = False, self.clock(), False, False
            self.quiet_since = self.clock()
        elif ev == CHAT_TEXT and isinstance(data, dict):
            self.bot += data.get("content", "")
            if self.own_ok and ('\u3010' in self.bot or i18n.t("prompts.voice.brain.backend_word") in self.bot or len(core(self.bot)) > OWN_MAX):
                self.own_ok = False                 # its filler-acknowledgement reply dug up an earlier result: cut it
                self.mute()
        elif ev == CHAT_END:
            text, self.bot, self.own_cut = self.bot, "", False
            if text and self.own_ok:
                self.on_bot(text)
            elif text:                              # cut and never heard: kept out of the brain's context
                self.log(f"voice brain: Doubao's own reply cut: {text!r}")

    def note(self, who, text):
        self.history = (self.history + [i18n.t("prompts.voice.brain.history_line", who=who, join=' '.join(text.split()))])[-HISTORY:]
        self.lines = (self.lines + [(time.time(), text)])[-HISTORY:]

    def on_user(self, text):
        now = self.clock()
        self.spoken = [(at, t) for at, t in self.spoken if now - at < ECHO_S]
        if self.overlap and echo_of(text, [t for _, t in self.spoken]):
            self.log(f"voice brain: dropped an echo of Doubao's own words: {text!r}")
            return
        if self.away:                               # after the dismiss command, a follow-up "are you still there" got "I'm here"
            self.log(f"voice brain: dismissed, not answering {text!r} until the next wake word")
            return
        text = NAME_FIX.sub("Tenth Legion", text)        # ASR mishearings of "Tenth Legion" are the user calling Tenth Legion
        self.note(i18n.t("prompts.voice.brain.who_him"), text)
        self.last_user, self.sent_last = text, False
        d = addressee.disowns(text)                 #: the last answer is void now
        if d:
            self.void(f"{d[0]}: {text!r}")
            if d[0] == "aside":
                self.company_at, self.aside_held = now, None
                if not core(d[1]):
                    return
                text = self.last_user = d[1]        # the rest of his words is his turn
        elif self.aside_held and addressee.recalls(text) and now - self.aside_held[0] < ASIDE_KEEP_S:
            self.log(f"voice brain: {text!r}: the held turn was for Tenth Legion after all, sending it")
            text, self.aside_held = self.aside_held[1] + text, None
        if stops(text):                             # and it kept saying "I'm checking"
            for tid in self.owed():
                self.muted.add(tid)
            self.out.clear()
            self.results, self.reports, self.progress, self.pend = [], [], [], ""
            self.mute()
            self.log(f"voice brain: stopped by {text!r}: silent, nothing to the brain")
            return
        if cancels(text) and (self.out or self.results or self.merging):
            for tid in self.owed():
                self.muted.add(tid)
                self.slow.cancel(tid)
            self.out.clear()
            self.results = [r for r in self.results if r[0] not in self.muted]
            self.log(f"voice brain: cancelled on {text!r}")
            return
        off = voice_off(text) or bool(self.pend) and voice_off(self.pend + text)   # "turn it off for now?" + "voice."
        tail, before = dismiss_tail(text)
        if off or dismisses(text) or tail or dismiss_clause(text):          # ends the voice chat, never the brain's
            before = (self.pend + before) if tail else ""
            for tid in self.owed():
                self.muted.add(tid)                 # a late answer would reopen the session and talk on
            self.out.clear()
            self.results, self.reports, self.progress, self.pend = [], [], [], ""
            self.away = True
            self.say_bye(OFF_BYE if off else BYE)
            self.log(f"voice brain: dismissed by {text!r}")
            if len(core(before)) >= 4:              # "send it to me once you have read it" still reaches the brain, its answer stays in the chat
                self.send(before, hold=False)
            return
        if not self.pend and chitchat(text):        # a greeting / thanks on its own: Doubao answers it itself
            self.own_ok = True
            return
        # nothing is said at a pause; the pieces wait in pend until his silence fits what he said (settle_s)
        self.pend, self.pend_at, self.pend_n = self.pend + text, self.clock(), self.pend_n + 1
        self.pend_moved = bool(self.point(text)) or self.pend_moved   # "next question / question 8" move the pointer
        self.mute()
        self.log(f"voice brain: holding his words, waiting {settle_s(self.pend):.1f}s of silence: {text!r}")

    def take(self, text, moved, n=1):
        """His turn is over (settle_s of silence): hand it to the brain. Prepared material is the brain's reference only,
 never read out here; only the brain's own 🔊 lines are said."""
        if not needs_brain(text):
            return
        why = "" if addressee.recalls(text) else addressee.aside(text, self.last_bot())
        if why:                                     # a third party's words retold to someone nearby
            self.aside_held = (self.clock(), text)
            self.log(f"voice brain: not for Tenth Legion ({why}), held {ASIDE_KEEP_S:.0f}s in case he asks: {text!r}")
            return
        d = self.focus()
        hint, hold = "", True
        if self.clock() - self.company_at < COMPANY_S and not addressee.FOR_TENTHLEGION.search(text) \
                and not addressee.NAME.search(text) and not looks_up(text):
            hint, hold = COMPANY_HINT, False        # people around him: no holding line, the brain may stay silent
        if d.get("question") and focus.off_question(d["question"], text, self.since_move(d), d):
            self.log(f"voice brain: his talk names another question than the pointer ({d['question']})")
            hint = i18n.t("prompts.voice.brain.pointer_hint", question=d['question'])
        self.send(text, hold=hold, n=n, hint=hint)   # Doubao's own answer is cut, the holding line said now

    def focus(self):
        return self.focus_fn() if self.focus_fn else focus.load()

    def since_move(self, d, max_s=600):
        """The conversation's lines since the pointer last moved (at most MAX_S old): the talk the pointer must fit
."""
        moved_at = max([e.get("at", 0) for e in d.get("trail") or [] if e.get("q") == d.get("question")] or [0])
        since = max(moved_at, time.time() - max_s)
        return [t for at, t in self.lines if at >= since]

    def point(self, text):
        try:
            q = focus.point(text, self.focus())
        except Exception as e:                      # noqa: BLE001 (a bad focus file must not lose his turn)
            self.log(f"voice brain: focus pointer failed: {e}")
            return None
        if q:
            self.log(f"voice brain: pointer -> {q}")
        return q

    def hold(self, text):
        hold_fn = getattr(self.fast, "hold", None)
        if self.result_on and self.bot_on:          # the brain's answer is being said: no holding line over it
            return
        if hold_fn:
            self.answer_last = False
            fb, look = any(w in text for w in FEEDBACK), looks_up(text)   # an instruction got "one moment..." / "I'm checking"
            hold_fn(i18n.t("server.voice.brain.handed_tenthlegion") if fb else hold_line(text, self.holds) if look else NOTED)
            self.holds += 1
            self.spoke_at, self.steadies = self.clock(), 0 if look or fb else STEADY_MAX

    def owed(self):
        """Turns whose answer is still owed or waits to be said, the one being judged included."""
        return list(self.out) + [r[0] for r in self.results if r[0]] + ([self.merging["tid"]] if self.merging else [])

    def said_before(self, text):
        """TEXT was already said aloud (as a result) in this conversation: never read twice."""
        t = core(text)
        return any(t == core(x) or difflib.SequenceMatcher(None, t, core(x), autojunk=False).ratio() >= 0.85
                   for x in self.history_said)

    def silenced(self):
        """Doubao's audio is dropped while he speaks, and while it replies on its own to a turn it was not given."""
        with self.lock:
            return self.user_on or (self.own_on and (self.away or not self.own_ok))

    def mute(self):
        self.own_cut = True                         # whatever Doubao was saying on its own is cut
        fn = getattr(self.fast, "mute", None)
        if fn:
            fn()

    def go_away(self, bye=False):
        """Stand-by asked from outside (`activity.py standby`): like a dismissal, nothing more is said until he wakes it.
 BYE (an open session): the goodbye is said first and end_fn closes the session after it (the brain's sign-off was muted by away and the session closed in silence). True: the close is ours."""
        with self.lock:
            if self.away and self.end_at:
                return True                         # a goodbye is already being said, its close follows
            said = bye and self.end_fn is not None and not self.away and self.clock() - self.bye_heard >= 15
            for tid in self.owed():
                self.muted.add(tid)
            self.out.clear()
            self.results, self.reports, self.progress, self.pend = [], [], [], ""
            self.away = True
            if said:
                self.say_bye(BYE)
                self.log("voice brain: stand-by asked, saying goodbye before the session closes")
            return said

    def say_bye(self, text):
        """Hand the goodbye to Doubao. The session closes only once it was really heard (bye_closes), BYE_MAX_S at most."""
        hold_fn = getattr(self.fast, "hold", None)
        (hold_fn or self.fast.say)(text)
        now = self.clock()
        if self.bye is None:
            self.bye = {"text": text, "tries": 0}
            self.end_at = now + BYE_MAX_S
        self.bye.update(at=now, on=False, cut=False, done=None, tries=self.bye["tries"] + 1)

    def bye_event(self, ev, data):
        """Whether the goodbye is heard: its audio starts and ends with him silent. His voice drops what plays (silenced,
 the player's barge-in flush), so speech over it means it must be said again. Any goodbye heard counts for go_away."""
        if ev == TTS_SAID and isinstance(data, dict) and i18n.t("prompts.voice.brain.step_back_word") in (data.get("text") or "") and not self.silenced():
            self.bye_heard = self.clock()
        b = self.bye
        if b is None or b["done"] is not None:
            return
        if ev == ASR_INFO:
            b["cut"], b["on"] = True, False
        elif ev == TTS_START and data_type(data) != "default" and not self.user_on:
            b["on"] = True
        elif ev == TTS_END and b["on"] and not self.user_on:
            b["done"] = self.bye_heard = self.clock()

    def bye_closes(self, now):
        """The session may close: the goodbye was heard and has played out, or BYE_MAX_S passed. Meanwhile it is said
 again once he stops talking over it, or handed again when Doubao gave it no audio (BYE_TRIES in all)."""
        b = self.bye
        if b is None:
            return now >= self.end_at and (not self.bot_on or now >= self.end_at + BYE_S)
        if b["done"] is not None:
            return not self.bot_on and not self.playing()
        if now >= self.end_at:
            self.log(f"voice brain: goodbye never voiced after {b['tries']} tries, closing anyway")
            return True
        if not self.user_on and b["tries"] < BYE_TRIES and (b["cut"] or not b["on"] and now - b["at"] >= BYE_RETRY_S):
            self.log("voice brain: goodbye " + ("talked over, saying it again" if b["cut"] else "got no audio, handing it again"))
            self.say_bye(b["text"])
        return False

    def void(self, why):
        """His new words say the answer was not for him or is wrong (2.14): every answer owed, queued, being said or
 being judged is muted for good, the
 brain's turns still running are called off, and what he had pending is dropped."""
        ids = set(self.owed()) | {self.latest, self.last_tid} | self.kept | self.chained
        ids |= {self.saying[0]} if self.saying else set()
        ids.discard(None)
        for tid in ids:
            self.muted.add(tid)
            if tid in self.out:
                self.slow.cancel(tid)
        self.out.clear()
        self.results, self.progress, self.lost, self.pieces = [], [], [], []
        self.pend, self.pend_n, self.pend_moved = "", 0, False
        self.merging, self.kept, self.chained, self.chain_old = None, set(), set(), []
        self.saying, self.cut_by_him, self.audio_wait, self.latest, self.last_tid = None, None, None, None, None
        self.result_on = self.result_due = self.bot_on = self.answer_last = False
        self.steadies = STEADY_MAX                  # no "still checking" for a turn that is gone
        self.mute()
        self.log(f"voice brain: void ({why}): dropped {sorted(ids)}, nothing of them is said again")

    def last_bot(self):
        """What Tenth Legion said last in this conversation, before his latest words."""
        last = next((h for h in reversed(self.history) if not h.startswith(i18n.t("prompts.voice.brain.him_prefix"))), "")
        return last.split(i18n.t("prompts.voice.brain.history_sep"), 1)[-1]

    def on_bot(self, text):
        self.spoken.append((self.clock(), text))
        self.note(i18n.t("prompts.voice.brain.who_fast"), text)
        if not self.sent_last and not self.pend and self.last_user and any(w in text for w in HANDOFF_SAID):
            self.log("voice brain: Doubao handed it on in words; sending the turn")
            self.send(self.last_user, hold=False)

    def send(self, text, hold=True, n=1, hint=""):
        """Hand the turn to the brain. HOLD: Doubao's own answer is cut off at once (it would invent facts: it once
 made up "about halfway, another fifteen minutes") and a short holding line is said instead; the brain's answer follows."""
        if hold:
            self.hold(text)
        for old in list(self.out):                  # an earlier turn's late answer is still said, not muted
            self.out.pop(old, None)
        if self.results:                            # an answer on screen is still said; only a newer reply replaces it
            self.log(f"voice brain: keeping {len(self.results)} unsaid result(s) of earlier turns, said at his pause")
        context = "\n".join([focus.line(self.focus()) + hint] + self.history[:-n][-12:]).strip()   # minus this turn's N pieces
        tid = self.slow.delegate(text, context)
        self.sent_last = True
        if tid:
            self.out[tid] = self.asked[tid] = text
            self.since = self.clock()
            self.log(f"voice brain: -> brain {tid} {text!r}")

    # ------------------------------------------------------------ the brain's lines
    def on_slow(self, msg):
        """A line from the service: {"type": "speak", "kind": progress|quick|reply|route|report, "text", "turn"?}."""
        with self.lock:
            self._slow(msg)

    def _slow(self, msg):
        if msg.get("type") == "idle":               # the brain's turn ended with no reply (NO_REPLY): stop waiting
            if self.out:
                self.log(f"voice brain: brain ended without a reply, no more holding lines for {list(self.out)}")
            self.out.clear()
            return
        if msg.get("type") != "speak" or not msg.get("text"):
            return
        if msg["text"].strip() in ("NO_REPLY", 'NO_REPLY\u3002'):
            self.out.pop(msg.get("turn"), None)
            return
        kind, tid, text = msg.get("kind"), msg.get("turn"), msg["text"]
        covers = [t for t in msg.get("covers") or [] if t]
        if covers and tid in self.muted and any(t not in self.muted for t in covers):
            tid = next(t for t in covers if t not in self.muted)   # one reply answered his later piece too: it is live
        if tid in self.muted or self.away:
            if self.away:
                self.log(f"voice brain: dismissed, not saying a {kind} line (it stays in the chat)")
            return
        if kind in ("reply", "rest"):
            self.came.setdefault(tid, msg.get("shown") or msg.get("at") or 0.0)   # the first piece: when text showed
        for t in covers:
            self.out.pop(t, None)
        if kind == "rest":                          # the reply's rest after its 🔊 line, already said: only for reading
            if any(reads(self.asked.get(t, "")) for t in [tid] + covers) and not self.held_back(tid, text, True, []):
                self.results.append((tid, text, True))   # follows the line already said, never cuts it
        elif kind == "progress":
            self.progress.append((self.clock(), text))
        elif kind in ("reply", "route", "report"):
            if kind == "reply" and msg.get("full") and reads(self.asked.get(tid, "")) and msg["full"] not in text:
                text = i18n.t("server.voice.brain.joined", rstrip=text.rstrip('\u3002.'), full=msg['full'])   # the 🔊 line and the rest: a question in either is kept
            if kind == "report":
                self.reports.append((self.clock(), text))   # a job report once jumped ahead of the answer he waited for
            elif self.held_back(tid, text, bool(msg.get("part")), covers):
                pass                                # judged, kept ahead or appended (merge.py,)
            else:
                self.newest(tid)
                self.results.append((tid, text, bool(msg.get("part"))))
                if tid and tid == self.latest:
                    self.pieces.append(text)
            if kind != "route" and tid in self.out:
                self.out.pop(tid, None)
        self._tick()

    def waiting(self):
        """A brain answer is still owed or being said (60 s at most): no listener handover / restart in this gap."""
        with self.lock:
            asked = bool(self.out) and self.clock() - self.since < 60
            return asked or bool(self.results) or bool(self.merging) or self.result_on and self.bot_on or self.playing()

    def unsaid(self):
        """(turn, its lines) of the newest reply when part of it was never voiced, else (None, [])."""
        with self.lock:
            if self.latest is not None and self.latest in self.muted:
                return None, []                     # void (2.14): the next listener does not read it either
            ids = {self.latest} | self.kept
            left = [r for r in self.results + self.lost if r[0] in ids]
            cut = self.saying and self.saying[0] in ids and self.result_on and not self.started
            held = [line[1] for line in self.merging["lines"]] if self.merging else []
            pieces = list(self.pieces) + held
            return (self.latest, pieces) if (left or cut or held) and pieces else (None, [])

    def adopt(self, tid, texts):
        """A reply the previous listener could not voice: read here, whole, first thing."""
        with self.lock:
            self.latest = tid
            self.pieces = list(texts)
            self.results = [(tid, t, True) for t in texts]
            self.log(f"voice brain: took over {len(texts)} unvoiced line(s) of reply {tid} from the old listener")

    def tick(self):
        """Speak what waits once there is a gap: results first (as knowledge), else the freshest progress line."""
        with self.lock:
            self._tick()

    def newest(self, tid):
        """the reply that shows last is said whole; it replaces the unsaid
 lines of any other reply. No turn ranking: what the main chat shows newest is what is read."""
        if tid and tid != self.latest:
            self.pieces, self.lost, self.deaf_n = [], [], {}
            self.kept, self.chained, self.chain_old = set(), set(), []
            old = [r for r in self.results if r[0] and r[0] != tid]
            if old:
                self.log(f"voice brain: newer reply {tid} replaces {len(old)} unsaid line(s) of older turns")
            self.results = [r for r in self.results if not r[0] or r[0] == tid]
            self.latest = tid
        return True

    # ------------------------------------------------------------ a newer reply while an older one is said (merge.py)
    def old_live(self):
        """The newest reply (or one kept ahead of it) still has words queued or being said."""
        ids = {self.latest} | self.kept
        return self.latest is not None and (any(r[0] in ids for r in self.results)
                                            or bool(self.result_on and self.bot_on and self.saying and self.saying[0] in ids)
                                            or self.last_tid in ids and self.playing())

    def held_back(self, tid, text, part, covers):
        """A line the merge step takes: of the reply being judged (held), of an older reply kept ahead (queued before
 the appended ones), of an appended reply, or the first line of a newer reply arriving while the
 older is still said (judging starts; the older keeps playing). False: the old way (newest, said at once)."""
        m = self.merging
        if m and tid == m["tid"]:
            m["lines"].append((tid, text, part))
            return True
        if not tid:
            return False
        if tid in self.kept:
            i = next((k for k, r in enumerate(self.results) if r[0] in self.chained), len(self.results))
            self.results.insert(i, (tid, text, part))
            self.chain_old.append(text)
            return True
        if tid in self.chained:
            lines, dropped = merge.dedup([(tid, text, part)], self.chain_old)
            if dropped:
                self.log(f"voice merge: {tid} skips {len(dropped)} sentence(s) already said: {''.join(dropped)[:60]!r}")
            self.results.extend(lines)
            self.pieces.extend(line[1] for line in lines)
            return True
        if self.judge is None or tid == self.latest or not self.old_live():
            return False
        if m:                                       # a third reply: the second is settled first (append, never lost)
            self.settle("append", "", "a newer reply came while judging")
        old = self.latest
        self.merging = {"tid": tid, "old": old, "lines": [(tid, text, part)], "at": self.clock(), "asked": False,
                        "verdict": None}
        rule = merge.rules(text, old in (covers or []))
        self.log(f"voice merge: reply {tid} came while {old} is still said; "
                 + (f"rule: {rule[0]} ({rule[1]})" if rule else "judging, the older one keeps playing"))
        if rule:
            self.settle(rule[0], "same", rule[1])
        return True

    def merge_tick(self, now):
        m = self.merging
        if m["tid"] in self.muted:
            self.merging = None
            return
        if (self.line_fn() if self.line_fn else "open") == "closed":
            self.muted.add(m["tid"])                # the session closed: it stays in the chat, like any result
            self.merging = None
            return
        if m["verdict"]:
            self.settle(*m["verdict"])
        elif not self.old_live():
            self.settle("append", "", "the older answer finished first")   # no gap while waiting for a verdict
        elif now - m["at"] >= merge.JUDGE_TIMEOUT_S:
            self.settle("append", "", f"no verdict within {merge.JUDGE_TIMEOUT_S:.0f} s")
        elif not m["asked"] and (len(core("".join(x[1] for x in m["lines"]))) >= merge.GATHER_CHARS
                                 or now - m["at"] >= merge.GATHER_S):
            m["asked"] = True
            ids = {m["old"]} | self.kept
            left = [r[1] for r in self.results if r[0] in ids]
            said = [p for p in self.pieces if p not in left]
            args = (self.asked.get(m["old"], ""), "".join(said), "".join(left), self.asked.get(m["tid"], ""),
                    "".join(x[1] for x in m["lines"]))

            def run(m=m, args=args):
                try:
                    v = self.judge(*args)
                except Exception as e:              # noqa: BLE001 (a broken judge appends, never loses words)
                    v = ("append", "", f"judge crashed ({e})")
                with self.lock:
                    if self.merging is m:
                        m["verdict"] = v
                        if not self.spawning:
                            self._tick()
            self.spawning = True
            try:
                self.spawn(run)
            finally:
                self.spawning = False
            if m["verdict"] and self.merging is m:
                self.settle(*m["verdict"])

    def settle(self, verdict, kind, why):
        """Apply the verdict on the reply being judged. replace: the older reply's unsaid words are dropped and the new
 one is said at once, cutting it (the default). append: the older is said to its end, then the new one, minus
 what the older already says, opened by one bridge line."""
        m, self.merging = self.merging, None
        old, new, lines = m["old"], m["tid"], m["lines"]
        waited = self.clock() - m["at"]
        if verdict == "replace":
            for t in {old} | self.kept:
                self.muted.add(t)                   # its late lines are not said either
            self.newest(new)
            self.results.extend(lines)
            self.pieces = [line[1] for line in lines]
            self.log(f"voice merge: {new} replaces {old} ({why}, {waited:.1f} s), said now")
            return
        ids = {old} | self.kept
        self.chain_old = self.chain_old + [p for p in self.pieces if p not in self.chain_old] + [
            r[1] for r in self.results if r[0] in ids and r[1] not in self.pieces]
        kept, dropped = merge.dedup(lines, self.chain_old)
        if kept:
            tid, text, part = kept[0]
            kept[0] = (tid, merge.bridge(kind, self.asked.get(old, ""), self.asked.get(new, "")) + text, part)
        self.kept.add(old)
        self.chained.add(new)
        self.latest = new
        self.pieces = self.pieces + [line[1] for line in kept]
        self.results.extend(kept)
        self.log(f"voice merge: {new} appended after {old} ({why}, {waited:.1f} s)"
                 + (f", skipping {len(dropped)} sentence(s) already said: {''.join(dropped)[:60]!r}" if dropped else ""))

    def requeue(self, why, deaf=False):
        """The result being said was cut by us, not by him: it goes back to the front and is said whole (once). DEAF:
 Doubao gave it no audio at all, so the session is reopened at once (a session once went
 deaf three times right after its own reply was cut; resending into it never sounded)."""
        if not (self.result_on and self.saying) or self.user_on:
            return
        tid, text, part = self.saying
        self.saying, self.result_on, self.bot_on, self.result_due = None, False, False, False
        if tid in self.muted:                       # void (2.14) or cancelled: never said again
            return
        if deaf or text in self.resaid:
            n = self.deaf_n[text] = self.deaf_n.get(text, 0) + 1
            if self.redial_fn and n <= DEAF_TRIES:  # no audio twice: the session itself went deaf
                self.history_said = [x for x in self.history_said if x != clean(text).rstrip('\u3002.\uff01!')]
                self.results.insert(0, (tid, text, part))   # kept first in line, never dropped (it once was)
                if self.clock() - self.redial_at > REDIAL_GAP_S:
                    self.redial_at = self.clock()   # a fresh session says it
                    self.log(f"voice brain: Doubao gave no audio for {tid} twice, reopening its session to say it")
                    self.redial_fn()
                else:
                    self.log(f"voice brain: Doubao gave no audio for {tid}, session reopened "
                             f"{self.clock() - self.redial_at:.0f} s ago: kept first in line, tried again ({n}/{DEAF_TRIES})")
                return
            if text in self.resaid or self.redial_fn and n > DEAF_TRIES:
                self.lost.append((tid, text, part))   # tried enough: the successor listener may still read it
                return
        if tid != self.latest and tid is not None and tid not in self.kept:
            return
        self.resaid.add(text)
        self.history_said = [x for x in self.history_said if x != clean(text).rstrip('\u3002.\uff01!')]
        self.results.insert(0, (tid, text, part))
        self.log(f"voice brain: re-queued result {tid} ({why}), said again at the next gap")

    def say_result(self, now):
        """The next queued result, word for word (Doubao once re-worded an English original); a fast-tier line being
 said is cut for it (the text was once on screen while the voice stayed silent)."""
        tid, text, *part = self.results.pop(0)
        if tid and tid in self.muted:               # void (2.14): a line that slipped into the queue is not said
            return
        part = bool(part and part[0])               # a piece of a 🔊 line still being written (2.12)
        self.saying, self.started = (tid, text, part), False
        text = clean(text).rstrip('\u3002.\uff01!')
        if not core(text) or not part and self.said_before(text):
            self.log(f"voice brain: not saying result {tid} again (already said): {text[:40]!r}")
            return
        self.note(i18n.t("prompts.voice.brain.who_backend"), text)
        self.history_said = (self.history_said + [text])[-20:]
        at = self.came.pop(tid, 0.0)
        lag = f", {time.time() - at:.2f}s after its text showed" if at else ""
        self.log(f"voice brain: say result {tid} {len(text)} chars [{time.strftime('%H:%M:%S')}{lag}]")
        self.audio_wait = (at, time.time()) if at else None   # TTS_START logs when the voice really began
        # Doubao's TTS_END only means its audio was sent: a holding line may still be playing here, so a new result
        # always flushes and cuts (hold); the next piece of the same 🔊 line is queued right behind the last (say)
        follows = (self.answer_last and (tid is None or tid == self.last_tid or tid in self.chained)   # nor an appended one
                   and (part or self.bot_on or self.playing()))   # the same reply goes on; a newer one cuts what plays
        hold_fn = None if follows else getattr(self.fast, "hold", None)   # only a filler is cut, never an answer
        (hold_fn or self.fast.say)(text + ("" if text[-1:] in '\uff0c,\u3001\uff1a:\uff1b;\uff1f?' else i18n.t("server.voice.brain.period")))
        self.piece_of, self.answer_last, self.last_tid = (tid if part else None), True, tid
        self.result_due = bool(hold_fn)             # a line was cut: its TTS_END may still come before the result's
        self.bot_on, self.result_on, self.progress, self.spoke_at = True, True, [], now
        if self.judge is not None and hasattr(self.judge, "warm"):
            self.spawn(self.judge.warm)             # a second answer may come while this one is said: judge ready

    def speakable(self):
        """Only an open session is spoken into; nothing ever opens one but his wake word (a job report once reopened a
 closed session and kept it open 661 s). Closed: what waits stays in the chat only; being reopened: it waits."""
        line = self.line_fn() if self.line_fn else "open"
        if line == "closed" and (self.results or self.reports or self.progress):
            for r in self.results:
                if r[0]:
                    self.muted.add(r[0])
            self.log(f"voice brain: session closed, not saying {len(self.results) + len(self.reports)} line(s) "
                     f"(they stay in the chat)")
            self.results, self.reports, self.progress = [], [], []
        return line == "open"

    def _tick(self):
        now = self.clock()
        if self.end_at and self.bye_closes(now):
            self.end_at, self.bye = 0.0, None
            if self.end_fn:
                self.end_fn()
            return
        if self.away:
            self.merging = None
            return
        if self.merging:
            self.merge_tick(now)
        if self.result_due and now - self.spoke_at > RESULT_START_S:   # Doubao never started it: do not stay "on"
            self.result_due = False
            if not self.started and self.tts_at:    # a session that has spoken before: say it again
                self.requeue("its audio never came", deaf=True)
            self.result_on = self.bot_on = False
        if (self.result_on and self.bot_on and not self.playing()
                and now - max(self.tts_at, self.spoke_at) > RESULT_START_S):   # no TTS_END ever came
            self.log("voice brain: result state stale (no audio, no TTS event), released")
            if not self.started:
                self.requeue("its audio never came", deaf=True)
            self.result_on = self.bot_on = False
        busy = self.bot_on and self.result_on       # a SayHello replaces the one in flight, so a piece of the same
        after = self.results and (self.results[0][0] == self.last_tid or self.results[0][0] in self.chained)
        if self.results and not self.user_on and not (busy and after) and self.speakable():
            self.say_result(now)                    # reply waits for its TTS_END (the watchdog above frees a lost one);
                                                    # a new reply is said at once, cutting the old
        if self.pend and not self.user_on and now - self.pend_at >= settle_s(self.pend):
            text, moved, n = self.pend, self.pend_moved, self.pend_n
            self.pend, self.pend_moved, self.pend_n = "", False, 0
            self.take(text, moved, n)               # sent at once: the voice lane joins it to a turn in flight (2.11)
        if self.pend or self.user_on or self.bot_on or now - self.quiet_since < RELAY_GAP_S or not self.speakable():
            return
        self.reports = [r for r in self.reports if now - r[0] < REPORT_STALE_S]
        if not self.results and self.reports and (not self.out or now - self.reports[0][0] >= REPORT_WAIT_S):
            self.results.append((None, self.reports.pop(0)[1]))   # reports only after his own answers
        if self.results:
            self.say_result(now)
            return
        fresh = [t for at, t in self.progress if now - at < PROGRESS_FRESH_S]
        self.progress = []
        if fresh:
            self.fast.say(fresh[-1])
            self.bot_on, self.spoke_at, self.steadies, self.answer_last = True, now, 0, False
        elif self.out and now - self.spoke_at >= STEADY_S and self.steadies < STEADY_MAX:
            self.fast.say(STEADY[self.steadies % len(STEADY)])   # never silent while the brain works, no facts
            self.bot_on, self.spoke_at, self.steadies, self.answer_last = True, now, self.steadies + 1, False


class SlowLink:
    """The brain over the Voice channel's socket (protocol.py): a turn goes as {"type": "say", "via": "brain"} so the
 service hands it straight to the main session (no fast tier of its own); every line back goes to on_line."""

    HOLD_S = 20.0           # a turn said while the service restarts is held this long and sent once the link is back

    def __init__(self, on_line, path=None):
        self.on_line, self.path, self.sock = on_line, path or protocol.socket_path(), None
        self.backlog, self.blk = [], threading.Lock()          # (time, msg) not sent while the link was down
        threading.Thread(target=self._keep, name="brain-link", daemon=True).start()

    def _keep(self):
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(self.path))
                self.sock = s
                self._flush()
                for msg in protocol.lines(s):
                    self.on_line(msg)
            except OSError:
                pass
            self.sock = None
            time.sleep(1)

    def _send(self, msg):
        try:
            self.sock.sendall(protocol.encode(msg))
            return True
        except (OSError, AttributeError):
            return False

    def _flush(self):
        with self.blk:
            held, self.backlog = [m for at, m in self.backlog if time.time() - at < self.HOLD_S], []
        for msg in held:
            self._send(msg)

    def delegate(self, text, context=""):
        """Hand a turn to the brain; while the link is down (a service restart, ~3 s) it is held and sent on reconnect
."""
        tid = uuid.uuid4().hex[:12]
        msg = {"type": "say", "id": tid, "text": text, "via": "brain", "context": context, "date": time.time()}
        if not self._send(msg):
            with self.blk:
                self.backlog.append((time.time(), msg))
        return tid

    def cancel(self, tid):
        self._send({"type": "stop", "id": tid})


SAY_HELLO, TEXT_QUERY, INTERRUPT = 300, 501, 515


class DoubaoFast:
    """The fast-voice side for realtime.Session (2.0). Measured with no question of his pending:
 ChatRAGText (502) and ChatTTSText (500) make it say nothing; ChatTextQuery (501) makes it answer a text turn in its
 own words and voice (first words 0.5 s, first audio 0.9 s) and SayHello (300) says a text word for word (0.3 s).
 So relay = 501 (the result, asking it to tell him), say = 300. Thread-safe: runs on the session's asyncio loop;
 with no session the line is dropped unless OPEN (async) is given; attach gives none (a job report once reopened
 a closed session), so only his wake word opens one."""

    def __init__(self, session_fn, loop, open_fn=None, flush=None):
        self.session_fn, self.loop, self.open_fn, self.flush = session_fn, loop, open_fn, flush

    def _run(self, coro_fn):
        async def go():
            s = self.session_fn()
            if s is None and self.open_fn is not None:
                await self.open_fn()
                s = self.session_fn()
            if s is not None:
                await coro_fn(s)
        asyncio.run_coroutine_threadsafe(go(), self.loop)

    @staticmethod
    def _event(event, text):
        from voicechat.realtime import frame
        return lambda s: s.ws.send_bytes(frame(event, {"content": text}, s.sid))

    def say(self, text):
        self._run(self._event(SAY_HELLO, text))

    def relay(self, text):
        self._run(self._event(TEXT_QUERY, text))

    def mute(self):
        """Cut off Doubao's own reply (ClientInterrupt) and drop what is queued to play."""
        from voicechat.realtime import frame
        if self.flush:
            self.flush()

        async def go(s):
            await s.ws.send_bytes(frame(INTERRUPT, {}, s.sid))
        self._run(go)

    def hold(self, text):
        """Cut off Doubao's own reply (ClientInterrupt), drop what is queued to play, say TEXT word for word."""
        from voicechat.realtime import frame
        if self.flush:
            self.flush()

        async def go(s):
            await s.ws.send_bytes(frame(INTERRUPT, {}, s.sid))
            await s.ws.send_bytes(frame(SAY_HELLO, {"content": text}, s.sid))
        self._run(go)


KEEP_OPEN_S = 180.0        # while a turn is with the brain, the fast voice's session stays open up to this long


def persona(rows_fn=None, recent_path=None):
    """Doubao's system role, rebuilt for every session: who it is, what he is doing now (his Timeline ◐ row), today's
 recent work, and the hand-off rules."""
    tenthlegion = Path(__file__).resolve().parents[1]
    parts = [owner.fill(PERSONA)]
    try:
        if rows_fn is None:
            sys.path[:0] = [p for p in (str(tenthlegion), str(tenthlegion / "dispatch")) if p not in sys.path]
            from dispatch import frontgate
            rows_fn = frontgate.cached_rows
        rows = rows_fn()
        if rows:
            parts.append(i18n.t("prompts.voice.brain.doing_now", join=i18n.t("prompts.voice.brain.list_sep").join(rows)))
    except Exception:                               # noqa: BLE001 (no Timeline: the persona still stands)
        pass
    try:
        text = Path(recent_path or jvhome.context("RECENT.md")).read_text(encoding="utf-8")
        today = text.split("## 1.", 1)[1].split("## 2.", 1)[0] if "## 1." in text else ""
        if today.strip():
            parts.append(i18n.t("prompts.voice.brain.today_summary") + " ".join(today.split())[:RECENT_CHARS])
    except OSError:
        pass
    f = focus.line()
    if f:
        parts.append(f)
    parts.append(owner.fill(ROLE))
    return "".join(parts)


def make_judge(log):
    """The replace-or-append judge for a live conversation (tests swap this for a fake: no claude process)."""
    return merge.Judge(log=log)


def attach(chat, slow=None, log=None, role=persona):
    """Put the brain behind a realtime.RealtimeChat (the Doubao fast voice; the existing slow
 hand-off and feedback, swap the fast layer). Its events also feed the Brain, its tick also ticks the Brain and
 keeps the session open while a turn is with the brain, and Doubao's persona gets ROLE. Returns the Brain."""
    log = log or chat.log
    open0 = chat._open

    async def open2():
        b.away = False                              # a new session (the wake word): it may speak again
        chat.cfg = {**chat.cfg, "system_role": role()}   # fresh context for every session
        await open0()
    chat._open = open2
    chat.cfg = {**chat.cfg, "system_role": role()}
    box = []
    b = Brain(DoubaoFast(lambda: chat.sess, chat.loop, None,   # never opens a session: only his wake word does
                         lambda: chat.player.flush() if chat.player is not None else None),
              slow or SlowLink(lambda m: box[0].on_slow(m)), clock=chat.clock, log=log)
    b.playing = lambda: bool(getattr(chat, "player", None) is not None and chat.player.busy)
    b.judge = make_judge(log)                       # a newer reply while one is said: replace or append (README 2.13)
    b.line_fn = lambda: ("open" if chat.sess is not None else
                         "soon" if getattr(chat, "opening", False) or getattr(chat, "keep", False) else "closed")
    box.append(b)
    on_event, tick = chat.on_event, chat.tick

    def on_event2(ev, data):
        if ev == TTS_AUDIO and b.silenced():
            return                                  # nothing is played over him, nor Doubao's own unasked reply
        on_event(ev, data)
        b.on_doubao(ev, data)


    flush0 = getattr(chat, "flush_reply", None)

    def flush2():
        if (b.silenced() or b.own_cut) and getattr(chat, "reply_text", ""):   # flushed after its cut "I see your text but did not hear your voice"
            log(f"voice brain: cut reply kept out of the voice log: {chat.reply_text!r}")
            chat.reply_text = ""
        flush0()
    if flush0:
        chat.flush_reply = flush2

    def tick2():
        with b.lock:
            waiting = bool(b.out) and chat.clock() - b.since < KEEP_OPEN_S
        if waiting and chat.sess is not None:
            chat.last = chat.clock()                # the answer is coming: do not close the session under it
        tick()
        b.tick()
        if b.judge is not None:
            b.judge.reap()
    chat.on_event, chat.tick = on_event2, tick2
    b.end_fn = lambda: chat.close("dismissed")   # a dismissal closes the session: back to waiting for the wake phrase

    def redial():                                   # drop the deaf session; tick reopens it, no wake word
        s = chat.sess
        chat.sess, chat.keep, chat.retry_at = None, True, 0.0
        if s is not None:
            asyncio.run_coroutine_threadsafe(s.close(), chat.loop)
    b.redial_fn = redial
    chat.brain = b
    return b
