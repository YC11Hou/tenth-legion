#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Live check: what a matter's own sources say NOW, read right before anything asks the user to act on it.

Why: blocked.py opened an app QR-login step; the user scanned it and confirmed the authorization, the running
agent wrote "authorised" into its log minutes later, the lookup it waited for showed done and the
mail went out; the 30-minute timer still made a "you need to log in by app scan" item in the important-matters list, and
it was deleted only when the job ended. Root cause: the
record and the matter's real state were two copies, and a timer fired from the record alone. This module is the one
reader of the live sources every nag reads just before it goes out (blocked tell / remind, pending asks, the patrol
digest, remindcheck's evidence):

1. His own words (his_words): his chat / voice messages after a moment, each with the AI Legion line just before and after
 it in the same conversation. A short "done, authorization succeeded" names its matter only through the AI Legion line it answers
 (before / before_at).
2. The user's "done" (his_done): a sentence saying the user did their step (paid / scanned / logged in / authorised / consent given / done ...),
 not about AI Legion's own work, not negated, not a question.
3. The agents' own progress (agent_lines): the main agent's narration in a job's stream-json log
 (<dispatch state>/<job>.log), read incrementally, also while the job is still running; passed is a sentence
 saying a login / authorization went through (authorized / login succeeded / status scanned-not-authorized -> authorized...).
 The same words describing a place to do something in report nothing (placed;
 2026-12-27 that half sentence of an instruction closed a login nobody had done). agent_notes is the same
 narration message by message: what a sentence is worth depends on the message it stands in (blocked rule 15).
4. Bigram overlap (overlap) ties a free step text to a sentence when no stronger anchor exists.
5. One sentence settles one question (answers; 2026-12-17 one done word about another matter closed four open
 questions: the line before it was another conversation's finished-video report, which shared "fixed" / "problem" / "went live" with
 their steps): the one his own words name, or, when they name nothing, the only question the AI Legion line right before
 it put to him (puts_one). When in doubt it stays open.
Python 3.9 compatible (imported by the AI Legion service and hb_doctor through blocked.py).
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE       # record clock of chat.jsonl and job files
ROOT = Path(__file__).resolve().parents[2]
CHAT_FILE = Path(os.environ.get("BLOCKED_CHAT_FILE") or jvhome.own_state("web", "chat.jsonl"))
CHAT_TAIL = 2_000_000
LOG_KEEP = 400                        # narration sentences kept per job log
NOTE_KEEP = 60                        # whole narration messages kept per job log
_LOCK = threading.Lock()
_CHAT, _LOGS = {}, {}                 # chat path -> (mtime, size, rows); log path -> {off, lines}

HIS_DONE = re.compile(i18n.pattern("patterns.livecheck.his_done"))
# A done word that is about a step on his own phone / face, enough without naming the matter when only one is open.
HIS_STEP = re.compile(i18n.pattern("patterns.livecheck.his_step"))
NOT_HIS = re.compile(i18n.pattern("patterns.livecheck.not_his"), re.I)
QUESTION = re.compile(i18n.pattern("patterns.livecheck.question"))
PASSED = re.compile(i18n.pattern("patterns.livecheck.passed"), re.I)
NOT_YET = re.compile(i18n.pattern("patterns.livecheck.not_yet"))
PLACE_AFTER = re.compile(i18n.pattern("patterns.livecheck.place_after"), re.I)     # signed in to Google "'s browser"
PLACE_BEFORE = re.compile(i18n.pattern("patterns.livecheck.place_before"), re.I)   # "in your" signed-in ...
SPLIT = re.compile(r"[\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]+")
CJK2 = re.compile(r"(?=([\u4e00-\u9fff]{2}))")
FILLER = re.compile(i18n.pattern("patterns.livecheck.filler"), re.I)     # words of an answer that name no matter
ASKS = re.compile(i18n.pattern("patterns.livecheck.asks"))                # a line asking something of him
ASKS_MORE = re.compile(i18n.pattern("patterns.livecheck.asks_more"))      # a question of its own beside it
LIST_ITEM = re.compile(r"^(?:[-*\u2022]|\d+[.)\u3001\uff0e])\s*\S")
RUN = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9][A-Za-z0-9.]*")
CONTEXT_S = 1800                      # a AI Legion line this recent can be the question his short answer is about
STOP2 = set(i18n.pattern("patterns.livecheck.stop").split("|"))


def _ts(iso) -> float:
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def messages(chat=None) -> list:
    """[(at, role, text)] of the chat log's tail, oldest first."""
    return [m[:3] for m in _rows(chat)]


def _rows(chat=None) -> list:
    """[(at, role, text, conversation)] of the chat log's tail, oldest first; re-read only when the file changed."""
    p = Path(chat or CHAT_FILE)
    try:
        s = p.stat()
    except OSError:
        return []
    with _LOCK:
        hit = _CHAT.get(str(p))
        if hit and hit[0] == s.st_mtime and hit[1] == s.st_size:
            return hit[2]
    try:
        with open(p, "rb") as fh:
            fh.seek(max(0, s.st_size - CHAT_TAIL))
            rows = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in rows:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        at = _ts(m.get("ts")) if isinstance(m, dict) else 0.0
        if at and m.get("text"):
            out.append((at, m.get("role"), str(m["text"]), m.get("conv") or "home"))
    with _LOCK:
        _CHAT[str(p)] = (s.st_mtime, s.st_size, out)
    return out


def his_words(since, chat=None) -> list:
    """His own messages after SINCE, each with the AI Legion lines just before and after it in
 its own conversation: [{at, src, own, before, before_at, after, text}], oldest first."""
    msgs = _rows(chat)
    out = []
    for i, (at, role, text, conv) in enumerate(msgs):
        if role != "user" or at < since:
            continue
        b = next(((a, t) for a, r, t, c in reversed(msgs[:i]) if r != "user" and c == conv), (0.0, ""))
        after = next((t for _, r, t, c in msgs[i + 1:] if r != "user" and c == conv), "")
        out.append({"at": at, "src": i18n.t("server.livecheck.src_said"), "own": text, "before": b[1], "before_at": b[0], "after": after,
                    "text": i18n.t("prompts.livecheck.his_text", text=text, b=b[1][-400:], after=after[:400])})
    return out


def his_done(sentence, step_only=False) -> str:
    """The done phrase in which he says he did his step ("" if none); STEP_ONLY: only a phone / face step word."""
    s = " ".join(str(sentence or "").split())
    if not s or QUESTION.search(s):
        return ""
    for m in HIS_DONE.finditer(s):
        if NOT_HIS.search(s[:m.start()]):
            continue
        if step_only and not HIS_STEP.search(s):
            return ""
        return m.group(0)
    return ""


def sentences(text) -> list:
    return [x.strip() for x in SPLIT.split(str(text or "")) if x.strip()]


def agent_lines(state, jid) -> list:
    """The main agent's own narration in <STATE>/<JID>.log, as sentences, oldest first (read incrementally)."""
    return _narration(state, jid, "lines")


def agent_notes(state, jid) -> list:
    """The same narration, each message whole, oldest first."""
    return _narration(state, jid, "notes")


def _narration(state, jid, kind) -> list:
    p = Path(state) / f"{jid}.log"
    try:
        size = p.stat().st_size
    except OSError:
        return []
    with _LOCK:
        c = _LOGS.get(str(p))
        if c is None or size < c["off"]:
            c = _LOGS[str(p)] = {"off": 0, "lines": [], "notes": []}
        if size > c["off"]:
            try:
                with open(p, "rb") as f:
                    f.seek(c["off"])
                    data = f.read(size - c["off"])
            except OSError:
                return list(c[kind])
            end = data.rfind(b"\n") + 1
            c["off"] += end
            for line in data[:end].splitlines():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("type") != "assistant" or d.get("parent_tool_use_id"):
                    continue
                for b in (d.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text":
                        c["lines"] += sentences(b.get("text"))
                        c["notes"].append(str(b.get("text") or ""))
            del c["lines"][:-LOG_KEEP], c["notes"][:-NOTE_KEEP]
        return list(c[kind])


def placed(s, m) -> bool:
    """The done words M of sentence S only describe a place or a tool: nothing happened."""
    return bool(PLACE_AFTER.search(s[m.end():]) or PLACE_BEFORE.search(s[:m.start()]))


def passed(sentence) -> str:
    """The phrase in an agent's sentence saying a login / authorization went through ("" if none)."""
    s = str(sentence or "")
    for m in PASSED.finditer(s):
        if not NOT_YET.search(s[max(0, m.start() - 4):m.start()]) and not QUESTION.search(s) and not placed(s, m):
            return m.group(0)
    return ""


def _shared(a, b) -> set:
    return {x for x in CJK2.findall(str(a or "")) if x not in STOP2 and x in str(b or "")}


def overlap(a, b) -> int:
    """How many distinct CJK word pairs of A appear in B."""
    return len(_shared(a, b))


def names_else(text, known) -> str:
    """The word by which a done sentence is about something not in KNOWN ("" when it names nothing of its own)."""
    known = str(known or "").lower()
    for run in RUN.findall(FILLER.sub(" ", HIS_DONE.sub(" ", str(text or "")))):
        cjk = "\u4e00" <= run[0] <= "\u9fff"
        if cjk and (run in known or any(p in known for p in CJK2.findall(run))):
            continue
        if not cjk and re.search(rf"(?<![a-z0-9]){re.escape(run.lower())}(?![a-z0-9])", known):
            continue
        return run
    return ""


def clause(text, s) -> str:
    """Sentence S with what its full sentence in TEXT said before it."""
    i = str(text).find(s)
    return re.split(r"[\u3002\uff01!\uff1f?\uff1b;\n]", text[:i])[-1] + s if i >= 0 else s


def puts_one(ctx, named, others=()) -> bool:
    """The AI Legion line CTX puts exactly one question to him, the one NAMED(line) recognizes: no other open matter
 (OTHERS, each a predicate over the text), no second question, not one row among several."""
    lines = [x.strip() for x in str(ctx or "").splitlines() if x.strip()]
    hits = [i for i, x in enumerate(lines) if named(x)]
    rows = [i for i, x in enumerate(lines) if LIST_ITEM.match(x)]
    if not hits or any(o(ctx) for o in others) or (len(rows) > 1 and all(i in rows for i in hits)):
        return False
    return any(ASKS.search(x) for i in hits for x in lines[i:i + 2]) and \
        not any(ASKS_MORE.search(x) for i, x in enumerate(lines) if i not in hits)


def answers(w, step, others=()) -> str:
    """The sentence of his message W (his_words) that says the step STEP is done, "" if none (rule 5)."""
    rest = [o for o in others if o != step]

    def rival(text):
        mine = _shared(step, text)
        return any(len(x) >= 2 and not x < mine for x in (_shared(o, text) for o in rest))
    for s in sentences(w["own"]):
        if not his_done(s):
            continue
        if overlap(step, s) >= 2:
            if not rival(s):
                return s
        elif w["at"] - w["before_at"] <= CONTEXT_S and not names_else(clause(w["own"], s), step) \
                and puts_one(w["before"], lambda x: overlap(step, x) >= 2, [rival]):
            return s
    return ""


DONE = re.compile(i18n.pattern("patterns.livecheck.done"))
STILL = re.compile(i18n.pattern("patterns.livecheck.still"))


def _shared_jobs(state):
    """dispatch.py when it is loaded and reads STATE: its index and decoded records are shared, nothing is parsed twice."""
    d = sys.modules.get("dispatch")
    return d if hasattr(d, "jobs_named") and Path(state) == d.STATE else None


def jobs_since(state, since, session=None) -> list:
    """Job records (running or ended) in STATE touched since SINCE (minus an hour), only those of SESSION when given."""
    d = _shared_jobs(state)
    if d:                       # 2026-12-22: five asks a minute each parsed ~800 records again
        return d.jobs_named([r["id"] for r in d.job_index() if r["mtime"] >= since - 3600 and session in (None, r["session"])])
    out = []
    for p in Path(state).glob("J*.json"):
        try:
            if p.stat().st_mtime < since - 3600:
                continue
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def _done_in(s) -> bool:
    if STILL.search(s) or QUESTION.search(s):
        return False
    return any(not NOT_YET.search(s[max(0, m.start() - 4):m.start()]) and not placed(s, m) for m in DONE.finditer(s))


def settled(state, step, since, session="", chat=None, jobs=None, others=()) -> str:
    """Why the step STEP (asked of him at SINCE) is no longer on him, read live ("" = still is): a sentence of his that
 answers it and none of the OTHERS put to him (answers), or an agent of the same SESSION that started after SINCE
 (running or ended) wrote that it went through. Ties are two shared word pairs (overlap)."""
    for w in reversed(his_words(since, chat)):
        s = answers(w, step, others)
        if s:
            return i18n.t("server.livecheck.he_said", s=s[:100])
    if not session:
        return ""
    for job in jobs if jobs is not None else jobs_since(state, since, session):
        if job.get("session") != session or _ts(job.get("started") or job.get("created")) < since:
            continue
        for s in reversed(agent_lines(state, job.get("id") or "")):
            if overlap(step, s) >= 2 and (_done_in(s) or passed(s)):
                return i18n.t("server.livecheck.progress", id=job.get('id'), s=s[:100])
    return ""
