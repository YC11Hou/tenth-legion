# SPDX-License-Identifier: MIT
"""Who sends on WeChat what a dispatched job makes: AI Legion, on the user's own words, never the agent.

2026-12-25: a file he wanted on his WeChat "once it is done" was handed to an agent with "you send it"; no dispatched
agent may (wechatguard.authorized), and nobody was told, so the finished file waited for a send no one owned. This module
settles the owner when the work is handed out and keeps it until it is sent; whether a send passes stays with
wechatguard alone.

1. orders(text): his quoted words in a request or follow-up that order a WeChat send.
2. note(text, project): the line dispatch.submit / follow add for the agent: it sends nothing, AI Legion does. It
 repeats his words, so they stay with a continued session too. heard: the same for the chat session, printed by
 `run` / `follow`; it says at once when nobody could send (no contact named, no words of his).
3. claim(it, job): a leftover step that is this send becomes AI Legion's own (pending rule 16), whoever the verdict gave it to.
4. owed(state, job, left): the same step when a finished job's verdict did not list it. One order gives one step; none
 when he took it back, and none for AI Legion's own code, where such words are the subject, not an order.
Python 3.9 compatible.
"""
from __future__ import annotations

import re

import pending
import wechatguard
from pending import i18n

TASK = re.compile(i18n.heard("patterns.wechatguard.order"), re.I)
SAID = re.compile("^.*?" + i18n.pattern("patterns.outward.said_label") + r"[^\S\n]*[\uff1a:]\s*([^\n]+)$", re.M)
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d")
GATE = re.compile(i18n.heard("patterns.wechatguard.gate"), re.I)


def orders(text) -> list:
    """His words in TEXT that order a WeChat send, each once; none where the language pack cannot tell a quotation."""
    if pending.QUOTE.pattern == "(?!)":
        return []
    said = pending.QUOTE.findall(text or "") + [m for m in SAID.findall(text or "") if "\u300c" not in m]
    return list(dict.fromkeys(w for w in (" ".join(x.split()) for x in said) if wechatguard.order(w)))


def _told(text, project) -> tuple:
    """(kind, his words quoted) of the WeChat send TEXT asks for; ("", "") when it asks for none."""
    words = orders(text)
    if not words and not TASK.search(QUOTED.sub("", text or "")) or wechatguard.stops(QUOTED.sub("", text or "")) and not words:
        return "", ""
    if not words or project in pending.OWN_PROJECTS:
        return "unsaid", ""
    kind = "sent" if any(map(wechatguard.named, words)) else "unnamed"
    return kind, "".join(f"\u300c{w}\u300d" for w in words)


def note(text, project) -> str:
    kind, said = _told(text, project)
    if not kind or i18n.t("prompts.wechatduty.mark") in text:
        return ""
    return "\n" + i18n.t("prompts.wechatduty." + kind, said=said)


def heard(text, project) -> str:
    kind, said = _told(text, project)
    return i18n.t("prompts.wechatduty.heard_" + kind, said=said) if kind else ""


def _words(job) -> list:
    """The orders JOB carries that name a contact, within pending's AUTH_HOURS."""
    if job.get("project") in pending.OWN_PROJECTS:
        return []
    return [w for w in dict.fromkeys(pending.his_words(job)) if wechatguard.order(w) and wechatguard.named(w)]


def _step(what, words, job) -> dict:
    """AI Legion's step in a wording the grant check (pending.authorized) reads as his; {} when it does not hold."""
    said = "".join(f"\u300c{w[:80]}\u300d" for w in words[-2:])
    for w in (what, i18n.t("prompts.wechatduty.what")):
        x = {"step": i18n.t("prompts.wechatduty.step", said=said, what=w)[:300], "blocked_on": ""}
        if w and pending.authorized(x, job):
            return {**x, "who": "tenthlegion", "kind": "authorized", "his_words": words[-3:], "question": "", "options": []}
    return {}


def ours(x) -> bool:
    return bool(TASK.search(x.get("step") or ""))


def claim(it, job) -> dict:
    """The fields that make leftover IT AI Legion's; {} when it is no WeChat send of his, is done, or waits on something real."""
    if it["who"] == "done" or not ours(it) or it["blocked_on"] and not GATE.search(it["blocked_on"]):
        return {}
    words = _words(job)
    return _step(it["step"], words, job) if words else {}


def owed(state, job, left):
    """The step for an order no leftover names, else None."""
    if job.get("status") != "done" or (job.get("supervise") or {}).get("verdict") not in ("done", None) or any(map(ours, left)):
        return None
    held = [it for it in pending.items(state, None) if it.get("kind") == "authorized" and it["status"] != "dropped"]
    words = [w for w in _words(job) if not any(        # the same words said again later are a new order
        w in (it.get("his_words") or []) and pending.stamp(it.get("created")) >= pending.said_at(job, [w]) for it in held)]
    if not words or wechatguard.taken_back(words, job.get("origin"), pending.said_at(job, words)):
        return None
    return _step("", words, job) or None
