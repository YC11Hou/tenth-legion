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

1. His own words (his_words): his chat / voice messages after a moment, each with the Tenth Legion line just before and after
 it. A short "done, authorized" names its matter only through the Tenth Legion line it answers (before / before_at).
2. The user's "done" (his_done): a sentence saying the user did their step (paid / scanned / logged in / authorised / consent given / done ...),
 not about Tenth Legion's own work, not negated, not a question.
3. The agents' own progress (agent_lines): the main agent's narration in a job's stream-json log
 (<dispatch state>/<job>.log), read incrementally, also while the job is still running; passed is a sentence
 saying a login / authorization went through (authorized / login succeeded / status scanned-not-authorized -> authorized...).
4. Bigram overlap (overlap) ties a free step text to a sentence when no stronger anchor exists.
Python 3.9 compatible (imported by the Tenth Legion service and hb_doctor through blocked.py).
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
_LOCK = threading.Lock()
_CHAT, _LOGS = {}, {}                 # chat path -> (mtime, size, rows); log path -> {off, lines}

HIS_DONE = re.compile(i18n.pattern("patterns.livecheck.his_done"))
# A done word that is about a step on his own phone / face, enough without naming the matter when only one is open.
HIS_STEP = re.compile(i18n.pattern("patterns.livecheck.his_step"))
NOT_HIS = re.compile(i18n.pattern("patterns.livecheck.not_his"), re.I)
QUESTION = re.compile(i18n.pattern("patterns.livecheck.question"))
PASSED = re.compile(i18n.pattern("patterns.livecheck.passed"), re.I)
NOT_YET = re.compile(i18n.pattern("patterns.livecheck.not_yet"))
SPLIT = re.compile(r"[\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]+")
CJK2 = re.compile(r"(?=([\u4e00-\u9fff]{2}))")
STOP2 = set(i18n.pattern("patterns.livecheck.stop").split("|"))


def _ts(iso) -> float:
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def messages(chat=None) -> list:
    """[(at, role, text)] of the chat log's tail, oldest first; re-read only when the file changed."""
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
            out.append((at, m.get("role"), str(m["text"])))
    with _LOCK:
        _CHAT[str(p)] = (s.st_mtime, s.st_size, out)
    return out


def his_words(since, chat=None) -> list:
    """His own messages after SINCE, each with the Tenth Legion lines just before and after it:
 [{at, src, own, before, before_at, after, text}], oldest first."""
    msgs = messages(chat)
    out = []
    for i, (at, role, text) in enumerate(msgs):
        if role != "user" or at < since:
            continue
        b = next(((a, t) for a, r, t in reversed(msgs[:i]) if r != "user"), (0.0, ""))
        after = next((t for _, r, t in msgs[i + 1:] if r != "user"), "")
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
    p = Path(state) / f"{jid}.log"
    try:
        size = p.stat().st_size
    except OSError:
        return []
    with _LOCK:
        c = _LOGS.get(str(p))
        if c is None or size < c["off"]:
            c = _LOGS[str(p)] = {"off": 0, "lines": []}
        if size > c["off"]:
            try:
                with open(p, "rb") as f:
                    f.seek(c["off"])
                    data = f.read(size - c["off"])
            except OSError:
                return list(c["lines"])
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
            del c["lines"][:-LOG_KEEP]
        return list(c["lines"])


def passed(sentence) -> str:
    """The phrase in an agent's sentence saying a login / authorization went through ("" if none)."""
    s = str(sentence or "")
    for m in PASSED.finditer(s):
        if not NOT_YET.search(s[max(0, m.start() - 4):m.start()]) and not QUESTION.search(s):
            return m.group(0)
    return ""


def overlap(a, b) -> int:
    """How many distinct CJK word pairs of A appear in B."""
    return len({x for x in CJK2.findall(str(a or "")) if x not in STOP2 and x in str(b or "")})


DONE = re.compile(i18n.pattern("patterns.livecheck.done"))
STILL = re.compile(i18n.pattern("patterns.livecheck.still"))


def jobs_since(state, since) -> list:
    """Job records (running or ended) in STATE touched since SINCE (minus an hour)."""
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
    return any(not NOT_YET.search(s[max(0, m.start() - 4):m.start()]) for m in DONE.finditer(s))


def settled(state, step, since, session="", chat=None, jobs=None) -> str:
    """Why the step STEP (asked of him at SINCE) is no longer on him, read live ("" = still is): his own words naming it
 (or answering a Tenth Legion line within 30 minutes that names it) say he did it, or an agent of the same SESSION that
 started after SINCE (running or ended) wrote that it went through. Ties are two shared word pairs (overlap)."""
    for w in reversed(his_words(since, chat)):
        ctx = w["before"] if w["at"] - w["before_at"] <= 1800 else ""
        for s in sentences(w["own"]):
            if (overlap(step, s) >= 2 or overlap(step, ctx) >= 2) and his_done(s):
                return i18n.t("server.livecheck.he_said", s=s[:100])
    if not session:
        return ""
    for job in jobs if jobs is not None else jobs_since(state, since):
        if job.get("session") != session or _ts(job.get("started") or job.get("created")) < since:
            continue
        for s in reversed(agent_lines(state, job.get("id") or "")):
            if overlap(step, s) >= 2 and (_done_in(s) or passed(s)):
                return i18n.t("server.livecheck.progress", id=job.get('id'), s=s[:100])
    return ""
