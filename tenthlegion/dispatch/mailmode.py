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
4. Release in context: after a hold, release(text) is his go-ahead in
 the same conversation when the talk just before it is about the drafts. It lifts the hold only for a draft he was
 shown there before the go-ahead (seen: recipients, subject and body in one Tenth Legion line); a later "don't send yet" takes it
 back. A draft that cannot be read stays held.
5. RULE: the agent-side sentence in every dispatched job's system note.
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
OTHER = re.compile(i18n.pattern("patterns.mailmode.other"), re.I)
STOP = re.compile(i18n.pattern("patterns.mailmode.stop"), re.I)
UNLESS = re.compile(i18n.pattern("patterns.mailmode.unless"), re.I)
LOOKED = re.compile(i18n.pattern("patterns.mailmode.looked"), re.I)
GO = re.compile(i18n.pattern("patterns.mailmode.go"), re.I)
ASKING = re.compile(i18n.pattern("patterns.mailmode.asking"), re.I)
SENT_ALREADY = re.compile(i18n.pattern("patterns.mailmode.sent_already"), re.I)
EDIT_FIRST = re.compile(i18n.pattern("patterns.mailmode.edit_first"), re.I)
FILL = i18n.pattern("patterns.mailmode.fill")
FILL_HEAD = re.compile(r"^[\s\W]*(?:" + FILL + r")", re.I)
FILL_TAIL = re.compile(r"(?:" + FILL + r")[\s\W]*$", re.I)
CLAUSE = re.compile(r"[^\uff0c,\u3001\u3002\uff01!\uff1f?\uff1b;\n]+")
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SHOWN_S = 24 * 3600        # a draft pasted longer ago than this is no longer one he has just looked at
SAME_BODY = 0.85           # share of the draft's 4-character runs that stood in what he saw or in his own words
READ_S = 25                # the draft is read through the mail MCP within this, well inside the hook's own timeout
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


def _bare(text) -> str:
    """TEXT without the filler words around it: what is left names something ("" = nothing named)."""
    t, was = str(text), None
    while t != was:
        was, t = t, FILL_TAIL.sub("", FILL_HEAD.sub("", t)).strip()
    return re.sub(r"^\W+|\W+$", "", t)


def release(text):
    """Rule 4: None, or what the go-ahead TEXT names ([] = the drafts as a whole, ["SomeBank"] = only that one). Any
 negation, condition, question about sending or other thing to send (a video, WeChat) in it makes it none."""
    t = LOOKED.sub("", QUOTED.sub("", str(text or "")))
    if OTHER.search(t) or STOP.search(t) or UNLESS.search(t) or REVIEW.search(t):
        return None
    named, go = [], False
    for s in SENTENCE.findall(t):
        if not GO.search(s):
            continue
        if QUESTION.search(s) or ASKING.search(s):
            return None
        for c in CLAUSE.findall(s):
            m = GO.search(c)
            if not m or SENT_ALREADY.search(c):
                continue
            go = True
            named += [x for x in (_bare(EDIT_FIRST.sub("", c[:m.start()])), _bare(c[m.end():])) if x]
    return named if go else None


def _about_mail(rows) -> bool:
    """Rule 4: whether the talk just before his words (ROWS, one conversation, oldest first) is about the drafts: the
 nearest line about mail or about another thing to send decides, by its questions when it asks any."""
    for _, _, text, _ in reversed(rows):
        t = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))
        asked = " ".join(x for x in SENTENCE.findall(t) if x[-1] in "\uff1f?")
        for part in (asked, t):
            mail, other = bool(MAIL.search(part) or DRAFT.search(part)), bool(OTHER.search(part))
            if mail or other:
                return mail and not other
    return False


def standing(now=None, chat=None, window=RECENT_S) -> dict:
    """Rules 3, 4: {conversation: {mode, words, at, go}} from his messages of the last WINDOW seconds. go = his standing
 release after a hold: {named, shown: the Tenth Legion lines carrying a mail address before it, his: his words so far}."""
    try:
        import livecheck  # noqa: E402 (same folder; chat log reader)
    except ImportError:
        from tenthlegion.dispatch import livecheck  # type: ignore
    now = time.time() if now is None else now
    path = chat or os.environ.get("MAILMODE_CHAT_FILE") or os.environ.get("OUTWARD_CHAT_FILE") or livecheck.CHAT_FILE
    talks, out = {}, {}
    for row in livecheck._rows(path):
        at, role, text, conv = row
        before = talks.setdefault(conv, [])
        if role == "user" and now - at <= window:
            cur, words = out.get(conv), " ".join(text.split())
            shown = [r[2] for r in before if r[1] != "user" and at - r[0] <= SHOWN_S and ADDRESS.search(r[2])]
            named = release(text) if shown and (cur or DRAFT.search(text)) else None
            m = mode(text)
            if named is not None and (not cur or cur["mode"] == "draft") and _about_mail(before):
                his = [r[2] for r in before if r[1] == "user" and at - r[0] <= SHOWN_S] + [text]
                out[conv] = {"mode": "draft" if cur else "", "words": words, "at": at,
                             "go": {"named": named, "shown": shown, "his": his}}
            elif m:
                out[conv] = {"mode": m, "words": words, "at": at, "go": None}
            elif cur and cur["go"] and STOP.search(QUOTED.sub("", text)) and not OTHER.search(text):
                out[conv] = {"mode": "draft", "words": words, "at": at, "go": None}
        before.append(row)
    return {c: v for c, v in out.items() if v["mode"]}


def chat_mode(now=None, chat=None) -> tuple:
    """Rule 3 (chat lanes): (mode, his words) of his newest message about mail within RECENT_S, ("", "") if none; a
 release (rule 4) reads "send", though hold lets out only the drafts he saw."""
    new = max(standing(now, chat).values(), key=lambda v: v["at"], default=None)
    return ("send" if new["go"] else new["mode"], new["words"]) if new else ("", "")


def _conversation(session_id) -> str:
    """The conversation a chat lane's session belongs to (sessions.json key, lane suffix dropped); "" if unknown."""
    try:
        for key, s in json.loads(jvhome.state("sessions.json").read_text(encoding="utf-8")).items():
            if session_id and s.get("id") == session_id:
                conv = key.split("#", 1)[0]
                return conv if conv.startswith("c_") else "home"
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def read_draft(draft_id) -> dict:
    """The Outlook draft as the mail MCP reads it, {} when it cannot be read within READ_S."""
    import threading
    got = {}

    def work():
        try:
            import draftcheck
            box = draftcheck.Mail()
            try:
                got.update(box.call("mail_get_draft", draft_id=draft_id))
            finally:
                box.close()
        except Exception as e:                  # noqa: BLE001 (unreadable = held)
            print(f"tenthlegion mailmode: draft not read: {e!r}", file=sys.stderr)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(READ_S)
    return dict(got) if not t.is_alive() and got.get("isDraft") else {}


def _flat(text) -> str:
    return re.sub(r"[\s>*`_|]+", "", str(text or "")).lower()


def _body(html) -> str:
    """The draft's own text, above the quoted original."""
    import html as h
    from draftcheck import QUOTE
    text = re.sub(r"(?is)<(style|head)[^>]*>.*?</\1>", "", str(html or ""))
    text = h.unescape(re.sub(r"(?s)<[^>]+>", "\n", text))
    m = QUOTE.search(text)
    return text[:m.start()] if m else text


def _heading(line, to) -> str:
    """What a pasted draft is called: the lines from the one above its recipient, up to the quoted body."""
    rows = [x for x in line.splitlines() if x.strip()]
    i = next((n for n, x in enumerate(rows) if any(a in x.lower() for a in to)), 0)
    head = rows[max(0, i - 1):i + 1]
    return "\n".join(x for x in head if not x.lstrip().startswith(">"))


def seen(draft, go) -> bool:
    """Rule 4: whether release GO reaches DRAFT: one line shown to him before it carries all its recipients, its subject
 and its body (his own wording changes aside), and it is the one he named, if he named any."""
    to = [str(a).lower() for k in ("to", "cc", "bcc") for a in draft.get(k) or []]
    subject, body = _flat(draft.get("subject")), _flat(_body(draft.get("body_html")))
    if not to or not subject or len(body) < 4:
        return False
    runs = {body[i:i + 4] for i in range(len(body) - 3)}
    for line in go["shown"]:
        if not set(to) <= {a.lower() for a in ADDRESS.findall(line)} or subject not in _flat(line):
            continue
        known = _flat(line) + "\n" + "\n".join(_flat(x) for x in go["his"])
        if sum(r in known for r in runs) < SAME_BODY * len(runs):
            continue
        name = _flat(_heading(line, to)) + "\n" + subject + "\n" + body
        if not go["named"] or any(len(_flat(n)) > 1 and _flat(n) in name for n in go["named"]):
            return True
    return False


def released(items, states) -> bool:
    """Rule 4: whether every mail among ITEMS is a draft one of STATES' releases reaches."""
    goes = [v["go"] for v in states if v["go"]]
    mails = [str(i.get("rcpt") or "") for i in items if str(i.get("rcpt") or "").startswith("mail")]
    if not goes or not all(m.startswith("mail-draft:") for m in mails):
        return False
    for m in mails:
        draft = read_draft(m.split(":", 1)[1])
        if not draft or not any(seen(draft, g) for g in goes):
            return False
    return True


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
        if job_mode(_job(job)) != "draft" or released(items, list(standing(now, window=SHOWN_S).values())):
            return None
        said = i18n.t("prompts.mailmode.said_dispatch") + MARK_DRAFT + i18n.t("prompts.mailmode.close_quote")
    else:
        talks = standing(now)
        new = max(talks.values(), key=lambda v: v["at"], default=None)
        own = talks.get(_conversation(payload.get("session_id")))      # another chat's words never lift this one's hold
        held = next((v for v in (own, new) if v and v["mode"] == "draft"), None)
        if not held or released(items, list(talks.values())):
            return None
        if held["go"]:
            return i18n.t("prompts.mailmode.refuse_unseen", words=held["words"][:80])
        said = i18n.t("prompts.mailmode.said_now", words=held["words"][:80])
    return (i18n.t("prompts.mailmode.refuse", said=said))


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        print(f"{mode(arg) or '-'}\t{arg}")
