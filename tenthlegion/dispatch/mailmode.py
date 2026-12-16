#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Mail he asked for: sent directly, or left as a draft only on his word.

a reply to a notice mail: the user asked for the mail to be sent without extra words, Tenth Legion only left a draft; the user then had to say "send it
send it, do not ask me": by default Tenth Legion sends mail the user asked for directly, unless the user explicitly says to leave it as a draft for review. / stay: covers only a mail the user asked for, never a mail Tenth Legion decides to send by itself.

1. mode(text): what the user's own words say about a mail: "draft" (write as draft / I will review / don't send yet: leave it in Drafts, never
 send), "send" (he asks for a mail to be written / sent / replied: send it and read back Sent Items), "" (nothing,
 a question, or only a report about mail). Draft wins over send in the same words; "no need to show me" is send.
2. line(said): the prompt line `outward.lines` hands a dispatched agent (MARK_SEND / MARK_DRAFT), so the agent and
 the send hook both see it; the newest such line in the job (prompt, then follow-ups) decides.
3. hold(payload, items): the send hook's check (sendguard.pre): a mail send (mail MCP mail_send_draft confirm=true,
 a project's mail send script with --real) is denied while the job's newest line is MARK_DRAFT, or, in a chat lane, while the user's
 newest message about mail within RECENT_S says draft. Nothing else is ever denied here.
4. RULE: the agent-side sentence in every dispatched job's system note.
Any internal error allows the send (sendguard's own rule). Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

ROOT = Path(__file__).resolve().parents[2]
RECENT_S = 30 * 60
MARK_SEND = i18n.t("prompts.mailmode.mark_send")
MARK_DRAFT = i18n.t("prompts.mailmode.mark_draft")
RULE = (
    i18n.t("prompts.mailmode.note_a") + MARK_DRAFT + i18n.t("prompts.mailmode.note_b"))

MAIL = re.compile(i18n.pattern("patterns.mailmode.mail"), re.I)
DRAFT = re.compile(i18n.pattern("patterns.mailmode.draft"), re.I)
REVIEW = re.compile(i18n.pattern("patterns.mailmode.review"))
NO_REVIEW = re.compile(i18n.pattern("patterns.mailmode.no_review"))
SEND_VERB = re.compile(i18n.pattern("patterns.mailmode.send_verb"), re.I)
DIRECT = re.compile(i18n.pattern("patterns.mailmode.direct"), re.I)
REPORT = re.compile(i18n.pattern("patterns.mailmode.report"))
QUESTION = re.compile(i18n.pattern("patterns.mailmode.question"))
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"")
SENTENCE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]?")


def mode(text) -> str:
    """Rule 1: "draft", "send" or "" for his words TEXT."""
    t = QUOTED.sub("", str(text or ""))
    if not t.strip():
        return ""
    send = False
    for s in SENTENCE.findall(t):
        if NO_REVIEW.search(s) and (MAIL.search(t) or re.search(i18n.pattern("patterns.mailmode.send_char"), s)):
            send = True
            continue
        if DRAFT.search(s) or (MAIL.search(t) and REVIEW.search(s) and not QUESTION.search(s)):
            return "draft"
        if not MAIL.search(s) or QUESTION.search(s) or REPORT.search(s):
            continue
        if SEND_VERB.search(s) or DIRECT.search(s):
            send = True
    return "send" if send else ""


def line(said) -> str:
    """Rule 2: the dispatch prompt line for his words SAID, "" when they say nothing about a mail."""
    m = mode(said)
    if m == "draft":
        return i18n.t("prompts.mailmode.line_draft", MARK_DRAFT=MARK_DRAFT)
    if m == "send":
        return (i18n.t("prompts.mailmode.line_send", MARK_SEND=MARK_SEND))
    return ""


def job_mode(job: dict) -> str:
    """Rule 2: the newest line in a job's prompt and follow-ups: "draft", "send" or ""."""
    texts = [str(job.get("prompt") or "")] + [str(f.get("text") or "") for f in job.get("followups") or []]
    found = ""
    for text in texts:
        for ln in text.splitlines():
            if ln.startswith(MARK_DRAFT):
                found = "draft"
            elif ln.startswith(MARK_SEND):
                found = "send"
    return found


def chat_mode(now=None, chat=None) -> tuple:
    """Rule 3 (chat lanes): (mode, his words) of his newest message about mail within RECENT_S, ("", "") if none."""
    try:
        import livecheck  # noqa: E402 (same folder; chat log reader)
    except ImportError:
        from tenthlegion.dispatch import livecheck  # type: ignore
    now = time.time() if now is None else now
    path = chat or os.environ.get("MAILMODE_CHAT_FILE") or os.environ.get("OUTWARD_CHAT_FILE") or livecheck.CHAT_FILE
    for at, role, text in reversed(livecheck.messages(path)):
        if now - at > RECENT_S:
            break
        if role == "user":
            m = mode(text)
            if m:
                return m, " ".join(text.split())
    return "", ""


def _job(job_id: str) -> dict:
    state = os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch")
    try:
        return json.loads((Path(state) / f"{job_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def hold(payload: dict, items: list, now=None) -> str | None:
    """Rule 3: the deny reason for a mail send he asked to see as a draft first, else None."""
    if not any(str(i.get("rcpt") or "").startswith("mail") for i in items):
        return None
    job = os.environ.get("DISPATCH_JOB")
    if job:
        if job_mode(_job(job)) != "draft":
            return None
        said = i18n.t("prompts.mailmode.said_dispatch") + MARK_DRAFT + i18n.t("prompts.mailmode.close_quote")
    else:
        m, words = chat_mode(now)
        if m != "draft":
            return None
        said = i18n.t("prompts.mailmode.said_now", words=words[:80])
    return (i18n.t("prompts.mailmode.refuse", said=said))


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        print(f"{mode(arg) or '-'}\t{arg}")
