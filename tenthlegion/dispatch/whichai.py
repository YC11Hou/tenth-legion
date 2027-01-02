# SPDX-License-Identifier: MIT
"""Which AI a task given out in a conversation runs on, when the install has a second one (a `named` catalogue row).

He, a conversation he switched to that AI gives its tasks to it as well, without naming it each time.
Every other conversation, an agent, a timed round and the service's own work stay on the default. Two limits:

1. A job already at work keeps its AI; one that goes on after its end follows the conversation.
2. A task an agent of the default AI declined is not handed to the other one for that: it stays on the default unless he
 names the other AI for it after the refusal. A refusal is read from how the job's answer opens; taking too much for one
 only keeps the default, and the receipt says so.
"""
from __future__ import annotations

import re
from datetime import datetime

import ai
import twice
from core import i18n, localtz

ENV = "TENTHLEGION_CHAT_AI"       # set for the claude of a conversation switched to that AI (core/claude.py ClaudeStream)
DAY = 24 * 3600
HEAD = 400
NEAR = 0.3                   # shared 3-grams of two requests of one chat: another matter 0.08 (median), the same one reworded about 0.4
DECLINED = re.compile(
    "\u6211\u4e0d(?:\u4f1a|\u80fd|\u60f3|\u53ef\u4ee5)?(?:\u53bb)?(?:\u505a|\u5e2e|\u63a5|\u5199(?!\u6210)|\u529e|\u534f\u52a9|\u6267\u884c)|\u62d2\u7edd(?:\u6267\u884c|\u534f\u52a9|\u505a)"
    "|\u4e0d(?:\u80fd|\u4f1a|\u4e88)(?:\u534f\u52a9|\u5e2e\u4f60|\u6267\u884c)|\u4e0d\u505a\u8fd9(?:\u5355|\u4ef6|\u4e8b)"
    r"|\bI(?:'m| am)? ?(?:can't|cannot|can\u2019t|won't|won\u2019t|will not|not able to|unable to|not going to)(?: \w+)? (?:help|assist|do|comply|carry|continue|create|provide|write)"
    r"|\bI (?:must |have to )?(?:decline|refuse)|\bdeclined? (?:to|this)|usage policy", re.I)


class Pick(str):
    """The AI for a task. OWN: his words name it for this task, said AT; else the conversation runs on it."""
    own, at = False, ""


def pick(pid, own=False, at="") -> Pick:
    out = Pick(pid)
    out.own, out.at = own, at
    return out


def declined(job) -> bool:
    return bool(job) and not job.get("ai") and job.get("status") in ("done", "failed") and bool(DECLINED.search(str(job.get("result") or "")[:HEAD]))


def request(text) -> str:
    """TEXT without the three points every dispatch carries, which are alike in all of them."""
    for k in ("background", "problem", "goal"):
        text = (text or "").split("\n" + i18n.t("prompts.dispatch.brief_line", label=i18n.t("prompts.dispatch.brief_" + k), join=""))[0]
    return twice.rest(text)


def refused(text, before, jobs, now, chat="") -> dict:
    """The job that declined what TEXT asks: BEFORE, which it goes on from, or one of the last day; {} when none did."""
    if declined(before):
        return before
    for j in jobs:
        if twice.ago(j.get("finished"), now) > DAY or not declined(j):
            continue
        old, near = j.get("prompt") or "", chat and (j.get("origin") or {}).get("chat_id") == chat
        if twice.repeats(text, old) or twice.same_words(text, old) or (near and twice.alike(request(text), request(old)) >= NEAR):
            return j
    return {}


def settle(on, text, before, jobs, now, chat="") -> tuple:
    """(the AI the task really gets: an id, "default", or None as it was asked; the id of the job that declined it, or "")."""
    if not isinstance(on, Pick):
        return on, ""
    no = refused(text, before, jobs, now, chat)
    if no and not (on.own and on.at[:19] > str(no.get("finished") or "")[:19]):
        return None if before else "default", no["id"]
    return str(on), ""


def now() -> str:
    return datetime.now(localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def name(pid="") -> str:
    """PID as it is shown; the default AI with the program behind it."""
    rows = ai.store.catalog.PROVIDERS
    if pid:
        return (rows.get(pid) or {}).get("name") or str(pid)
    return i18n.t("server.dispatch.ai_default", name=(rows.get(ai.store.route("dispatch").provider) or {}).get("name") or "?")


def shown(job) -> str:
    """The AI of JOB for the line he reads in the chat; "" in an install with one AI only."""
    return name(job.get("ai") or "") if ai.store.catalog.named() else ""


def receipt(job, on=None, live=False) -> str:
    """What `run` / `follow` say of JOB's AI to the chat session, which tells him. ON: what was asked for; LIVE: JOB was at work already."""
    got, line = job.get("ai") or "", f"AI: {name(job.get('ai') or '')}"
    if live:
        return line + ("; it is at work and keeps its AI" if isinstance(on, Pick) and got != on else "")
    if job.get("ai_kept"):
        return line + (f"; {job['ai_kept']} declined this task, so it does not go to {name(str(on or ''))} by itself: only his own words "
                       "naming that AI for it, said after the refusal, do that")
    return line + ("; this conversation is switched to it" if isinstance(on, Pick) and not on.own and got == on else "")
