# SPDX-License-Identifier: MIT
"""An answer he put a time limit on goes out as soon as it is written.

he had 20 seconds before an interview. The answer stood after 14.5 s and reached him after 53.9: the source
check sent it back twice (23.1 s) and the look at learned rules once more (13.9 s). seconds finds a limit put on the answer
itself; a wait, a length of something to make, a time from now or somebody else's time is none. With a limit the reply paths
(chat.py) skip every check that costs a model round: secrets, the guards on tool calls and what code can mend by itself stay.
What the skipped checks would have asked about is looked up after the answer is out, and only a wrong fact or something important
still missing brings one more line.

Looking things up before writing took 13 to 25 s of 20 (2026-12-26, four questions on the real model), and nothing ended a lookup
that hung. Clock counts from his message: at stop_at the running lookup is ended and the answer written from what is known, and
just before the limit whatever stands written goes out.

The words are resources (`patterns.timelimit.*`), read per language: <D> in them stands for an amount with its unit.
"""
import logging
import re
import threading
import time

from . import i18n

MAX_S = 120             # above this the usual checks (about 40 s on that day) fit into the limit
TEXT_MAX = 600          # a longer message is mostly material, pasted or dictated
WRITE_S = 7.0           # kept for the answer once lookups stop: it stood 4.9 to 6 s after one was ended
PRESS_S = 6.0           # to begin the answer once a lookup is back: it did after 2.1 to 5 s, and one cut off sooner thinks all over again
COLD_S = 6.0            # a model asked anew needs this long: later than that one with its lookup back is left to write, the line is the end
SEND_S = 1.0            # kept for handing the text over
_built = {}
log = logging.getLogger("tenthlegion")
# A call that changes something is never ended half way: the answer goes out beside it.
ACTS = re.compile(r"(?:\b(?:dispatch|\w*_service|cli|mergeq|tl_\w+)\.py|tenthlegionctl)\b(?!\s+(?:find|show|list|check|status|tail|stale|updates|projects|tz|load|day|week)\b)|"
                  r"add_reminder|note_write|osascript|send|\btrash\b|"
                  r"\b(?:rm|mv|cp|tee|mkdir|touch|kill|launchctl|ssh|scp|rsync)\b|\bgit\s+(?:-C\s+\S+\s+)?(?:commit|push|merge|add|tag|worktree)\b|"
                  r"\bcurl\b[^|;]*\s-(?:X|d|F)|\bsed\s+-i|(?<![0-9&=<-])>{1,2}(?!\s*(?:/dev/null|[&=]))")
ACT_TOOLS = re.compile(r"send|create|update|delete|publish|upload|start_chat|exchange|comment|click|type|press|navigate|Edit|Write|Agent|Task", re.I)


def _rules(code):
    """Compiled patterns of one language pack, rebuilt when the pack changes."""
    raw = {k: i18n.table(code).get("patterns.timelimit." + k) or "" for k in
           ("numbers", "second", "minute", "give", "ask", "asked", "alone", "wants", "makes", "not", "quoted")}
    hit = _built.get(code)
    if hit and hit[0] == raw:
        return hit[1]
    numbers = dict(p.split("=") for p in raw["numbers"].split())
    words = "|".join(re.escape(w) for w in sorted(numbers, key=len, reverse=True))
    span = rf"(?<![\d.])(\d{{1,4}}|{words})[\s-]*({raw['second']}|{raw['minute']})"
    build = lambda k: re.compile(raw[k].replace("<D>", span) or "(?!)", re.I)
    out = {k: build(k) for k in raw if k not in ("numbers", "second", "minute")}
    out["bare"] = re.compile(rf"\s*{span}\w?\s*", re.I)
    out.update(numbers=numbers, minute=re.compile(raw["minute"] or "(?!)", re.I))
    _built[code] = (raw, out)
    return out


def given(text):
    """Every time he gives this answer, in seconds, in the order said."""
    text = (text or "").strip()
    if not text or len(text) > TEXT_MAX:
        return []
    found, bare = [], []
    for code in i18n.LANGS:
        r = _rules(code)
        said = r["quoted"].sub(" ", text)
        answer = bool(r["wants"].search(said)) and not r["makes"].search(said)
        for clause in re.split(r"[\uff0c\u3002\uff01\uff1f\uff1b,!?;\n]+|\.(?!\d)", said):
            for m, to in ((r["give"].search(clause), found), (r["ask"].search(clause), found), (r["asked"].search(clause), found),
                          (answer and r["alone"].fullmatch(clause.strip()), found), (r["bare"].fullmatch(clause), bare)):
                if m and not r["not"].search(clause[:m.start(m.lastindex - 1)]):
                    n, unit = m.group(m.lastindex - 1).lower(), m.group(m.lastindex)     # a pattern may hold <D> twice
                    to.append(float(r["numbers"].get(n, n)) * (60 if r["minute"].fullmatch(unit) else 1))
    return found + [n for n in bare if found and n < max(found)]     # a time by itself says something only beside a limit


def seconds(text):
    """The longest time he gives this answer, in seconds, or None: no limit, or one the usual checks fit into."""
    found = given(text)
    return max(found) if found and 0 < max(found) <= MAX_S else None


def of(said, at):
    """{"limit", "aim", "at"} for a message received AT (epoch) whose answer has a limit, else None. "10 seconds, at most 20 seconds": the
 aim is 10, the limit 20."""
    found = given(said) if at else []
    limit = max(found, default=0)
    return {"limit": limit, "aim": min(found), "at": at} if 0 < limit <= MAX_S else None


def stop_at(q):
    """Seconds after his message at which looking things up ends."""
    return max(q["limit"] * 0.4, q["limit"] - WRITE_S)


def acts(name, inp):
    """This tool call may change something (or nobody can tell): it is not ended half way."""
    if name == "Bash":
        return bool(ACTS.search(str((inp or {}).get("command") or "")))
    return bool(ACT_TOOLS.search((name or "").rsplit("__", 1)[-1]))


def whole_lines(text):
    """TEXT up to the last sentence or line that is complete, "" when none is."""
    ends = [m.end() for m in re.finditer(r"[\u3002\uff01\uff1f\uff1b]+[\u201d\u300d\uff09*]*|[.!?](?=\s)|\n", text or "")]
    return text[:ends[-1]].strip() if ends else ""


class Clock:
    """The time limit Q of one answer while it is written. STOP(prompt) ends the running step and has the answer written now,
 LINE(text) sends TEXT before the limit; both run on this clock's own threads or the stream's, never on an event loop."""

    def __init__(self, q, stop, line=None):
        self.q, self.stop, self.line = q, stop, line
        self.lock = threading.Lock()
        self.calls, self.cut = {}, {}       # open tool calls and those ended before they finished, {id: label}
        self.text, self.writing, self.sent, self.over, self.closed, self.asked = "", None, None, False, False, 0.0
        self.whole, self.beat = False, 0.0  # the text written so far is a finished block; when the last lookup came back
        self.timers = []

    def _later(self, left, fn):
        t = threading.Timer(max(0.0, left), fn)
        t.daemon = True
        self.timers.append(t)
        t.start()

    def start(self):
        self.beat = time.time()
        for at, fn in ((stop_at(self.q), self._stop), (self.q["limit"] - SEND_S, self._line)):
            left = self.q["at"] + at - time.time()
            if fn == self._line and (not self.line or left <= 0):       # it came in too late to be answered in time
                continue
            self._later(left, fn)

    def seen(self, ev):
        """One progress event of the turn (core/stream.py). Text before a tool call is no answer yet."""
        kind, ask = ev.get("type"), False
        with self.lock:
            if kind == "tool":
                label = str(ev.get("arg") or ev.get("label") or ev.get("name") or "")[:120]
                if ev.get("id") in self.cut:        # told again in full once its input is known
                    self.cut[ev.get("id")] = label
                    return
                self.calls[ev.get("id")] = label
                self.text, self.whole, ask = "", False, self.over
            elif kind in ("tool_done", "tool_bg"):
                self.calls.pop(ev.get("id"), None)
                self.beat = time.time()
                ask = self.over and bool(self.calls)     # what acted has finished, a lookup beside it still runs
            elif kind == "step_open" and ev.get("kind") == "text" and not ev.get("parent"):
                self.text, self.whole, self.writing = "", False, ev.get("id")
            elif kind == "delta" and ev.get("id") == self.writing:
                self.text += ev.get("text") or ""
            elif kind in ("step", "step_close") and ev.get("kind") == "text" and not ev.get("parent"):
                self.text, self.whole = ev.get("text") or self.text, True
        if ask:                     # a new lookup after the time for them is over
            self._stop()

    def _stop(self):
        """End the lookups that run, or a model call that has not begun the answer; one that writes it is left alone."""
        with self.lock:
            self.over = True
            if self.closed or self.sent is not None or not self.calls and (self.text or self.asked):
                return
            due, last = self.beat + PRESS_S, self.q["at"] + self.q["limit"] - COLD_S
            if not self.calls and due > time.time():
                if due <= last:
                    self._later(due + 0.01 - time.time(), self._stop)
                return
            if not self.stop(stop_note(self.q)):
                return
            self.cut.update(self.calls)
            self.calls, self.asked = {}, time.time()
        log.info("time limit %g s: answer asked for now, after %.1f s", self.q["limit"], time.time() - self.q["at"])

    def _line(self):
        with self.lock:
            if self.closed or self.sent is not None:
                return
            text = self.text.strip() if self.whole else whole_lines(self.text)
            try:                        # under the lock: close then knows for certain whether it went out
                out = self.line(text if text and self.whole else at_line(text))
            except Exception:               # noqa: BLE001
                log.exception("time limit: the text at the line was not sent")
                return
            if not out:
                return
            self.sent, self.over = text, False      # what is left of the turn may look things up again
            log.info("time limit %g s: %d characters sent at %.1f s, the turn goes on", self.q["limit"], len(text), time.time() - self.q["at"])

    def close(self):
        """The turn's answer is there (or the turn is gone): what the line already sent, None when nothing went out."""
        with self.lock:
            self.closed = True
        for t in self.timers:
            t.cancel()
        return self.sent


FENCE = re.compile(r"^[ \t]*```", re.M)


def torn(text):
    """TEXT ends inside a block to copy."""
    return len(FENCE.findall(text or "")) % 2 == 1


def rest(sent, reply):
    """What of REPLY is still to be told once SENT, its beginning, went out; the whole of it when it was written anew or SENT
 broke off inside a block he copies as one."""
    left = reply if torn(sent) else reply.strip()[len(sent):] if sent and reply.strip().startswith(sent) else reply
    left = left.strip()
    left = "\n" + left if left.startswith("```") else left        # a block to copy opens on a line of its own
    return i18n.t("server.timelimit.more", text=left) if left else ""


def at_line(text):
    """What goes out at the line: the complete sentences written so far, or that nothing is certain yet."""
    return i18n.t("server.timelimit.part", text=text + "\n```" * torn(text)) if text else i18n.t("server.timelimit.nothing")


def note(q):
    return i18n.t("prompts.timelimit.note", limit=f"{q['limit']:g}", aim=f"{q['aim']:g}", stop=f"{stop_at(q):.0f}",
                  gone=f"{max(0.0, time.time() - q['at']):.0f}")


def stop_note(q):
    return i18n.t("prompts.timelimit.stop", limit=f"{q['limit']:g}", left=f"{max(1.0, q['limit'] - SEND_S - (time.time() - q['at'])):.0f}")


def unverified(reply):
    """The answer itself says something in it was not checked."""
    return any(w in reply.lower() for w in i18n.pattern("patterns.timelimit.unverified").split("|"))


def row(kind, what):
    return i18n.t("prompts.timelimit.row_" + kind, what=" ".join(str(what).split()))


def recheck(q, doubts):
    """What the session is told once the answer is out: the points no check has looked at yet."""
    return i18n.t("prompts.timelimit.recheck", limit=f"{q['limit']:g}", rows="\n".join(f"- {d}" for d in doubts[:6]))
