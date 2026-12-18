# SPDX-License-Identifier: MIT
"""Irreversible outward actions: the one gate between the user's leaning and a send that cannot be taken back.

Once a passing remark of the user's (a leaning, not an instruction) made Tenth Legion dispatch a project
that same turn to cancel an appointment; the agent sent the cancellation and clicked decline on the other side's
portal. The user later wanted to reassess; it could not be undone. Since then such actions
are done only when he explicitly says so; a leaning
only changes internal arrangements (ledger, reminders, Timeline) and he is asked first.

1. actions(task): the irreversible outward actions a dispatched task asks for (cancel / decline an interview, decline
 an offer, withdraw, message HR or a company, click a reject button on a portal). Quoted text is ignored; a
 message the task only drafts is not a send.
2. explicit(said): the clauses of his own words this turn that tell the agent to do it (imperative, not negated, not
 a question or a maybe).
3. refusal(task, said, waived): why `dispatch.py run` / `follow` refuses, or "" to let it go out.
4. lines(said, waived): what the prompt carries so the agent can check for itself (his words, or the waiver).
5. RULE: the agent-side rule in every dispatched job's system note.
6. gated(text): what Tenth Legion may never start on its own, only on his
 explicit words: every action above, plus a real outward send (a message, a resume, a greeting, a questionnaire, a
 mail to HR / a company) and resuming a line the user paused. A held step "after sending is enabled, resume the
 outreach line and run one real send" (wording of another project's checklist, not the user's) went back into its
 project's session by itself while another project was asking the user whether to resume the line; the project
 lifted the pause and sent messages. pending.py / patrol.py / supervise.py call gated before anything goes back
 to an agent or into a checklist; GATE_RULE is the sentence their prompts carry.
7. Answer to Tenth Legion's own question (Tenth Legion asked whether to send a reschedule mail to an HR address and the
 user answered with a plain "fine"; the gate used to refuse that, since his message alone named no action).
 asked_before(said) reads, from the chat log itself (never
 Tenth Legion's wording of the task), the Tenth Legion line just before his message; question(asked) is the outward question in
 it; consent(said, asked) is the user's plain yes to it (ok / fine / yes / mm / go ahead ..., no negation, no leaning). Such a yes
 authorizes only what was asked: covers(task, q) needs the task's actions within the question's and its objects
 (mail addresses, names) named in the question. A bare "send" standing as its own word is an instruction by itself,
 a condition after it is handed on to the agent as a requirement.
8. A mail he asked for: his words asking for a mail to be written / sent /
 replied are the user's instruction for that one mail, sent directly; an explicit "leave it as a draft / I will review" lets a mail
 task go out as drafting only. lines hands the agent the line, which the send hook (sendguard) enforces.
9. The dispatch's own waiver line is no outward ask ("4054 fix the remaining UI issues and
 re-shoot", an internal UI fix, became "This step goes outward and cannot be taken back; it is done only if you say so explicitly" in his reminders, and a dead job's push became
 "decide whether to let it actually send outward", because the "Outward action: the dispatch states this task contains no outward irreversible action... send message to HR / company... do not send"
 line lines writes into every prompt was read as asking for those very sends). ours strips it before actions /
 gated read a text.
10. Where the promotion stops:
 promo_never(text) is a Tenth Legion / Bilibili / X outward step that is not the video itself (a comment, a direct
 message, a post on another platform): it is never sent and never put to him; pending.ask drops it with one line.
11. The video itself is allowed (same words): promo_video(text) names the platforms of a step about posting or editing
 the Bilibili / X video; pending.ask hands it to Tenth Legion to decide and send through the release gate, never with
 --no-outward and never to him.
Python 3.9 compatible (imported by dispatch.py).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

try:
    import mailmode  # noqa: E402 
except ImportError:
    from tenthlegion.dispatch import mailmode  # type: ignore

ANSWERED = i18n.t("prompts.outward.answered")
RULE = (
    i18n.t("prompts.outward.note"))

_OBJ_INTERVIEW = "(" + i18n.pattern("patterns.outward.obj_interview") + ")"
_OBJ_PARTY = "(" + i18n.pattern("patterns.outward.obj_party") + ")"
_GAP = r"[^\u3002\uff01!\uff1f?\uff1b;\n]{0,16}"


def _rx(key):
    """An action pattern from the language packs with {GAP} / {OBJ_INTERVIEW} / {OBJ_PARTY} filled in."""
    return re.compile(i18n.pattern(key).replace("{GAP}", _GAP).replace("{OBJ_INTERVIEW}", _OBJ_INTERVIEW)
                      .replace("{OBJ_PARTY}", _OBJ_PARTY), re.I)


ACT_HR = i18n.t("prompts.outward.act_hr")
ACTION = [
    (i18n.t("prompts.outward.act_cancel"), _rx("patterns.outward.act_cancel")),
    (i18n.t("prompts.outward.act_offer"), _rx("patterns.outward.act_offer")),
    (i18n.t("prompts.outward.act_withdraw"), _rx("patterns.outward.act_withdraw")),
    (ACT_HR, _rx("patterns.outward.act_hr")),
    (i18n.t("prompts.outward.act_button"), _rx("patterns.outward.act_button")),
    ("decline / cancel (English)", re.compile(
        r"\b(cancel|decline|reject|withdraw( from)?)\b[^.\n]{0,24}\b(interview|offer|application|process)\b", re.I)),
]
DRAFT_ONLY = re.compile(i18n.pattern("patterns.outward.draft_only"), re.I)
SENT = re.compile(i18n.pattern("patterns.outward.sent"), re.I)

EXPLICIT = re.compile(
    i18n.pattern("patterns.outward.explicit"),
    re.I)
HEDGED = re.compile(i18n.pattern("patterns.outward.hedged"))
LEANING = re.compile(i18n.pattern("patterns.outward.leaning"))
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"|`[^`\n]*`")
CLAUSE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]+[\uff1f?]?")
BARE = re.compile(r"(?:^|\s)(" + i18n.pattern("patterns.outward.bare") + r")(?=\s|$)")
# Rule 7: his yes to Tenth Legion's own outward question, and what that question asked.
AFFIRM = re.compile(i18n.pattern("patterns.outward.affirm"))
NO = re.compile(i18n.pattern("patterns.outward.no"))
ASK = re.compile(i18n.pattern("patterns.outward.ask"))
ASK_VERB = re.compile(i18n.pattern("patterns.outward.ask_verb"))
QUESTION_S = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]|[^\u3002\uff01!\uff1f?\uff1b;\n]*(?:" + i18n.pattern("patterns.outward.q_particle") + r")[^\u3002\uff01!\uff1f?\uff1b;\n]*")
MAILADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NAME4 = re.compile(r"(?=([\u4e00-\u9fff]{4}))")
GENERIC = set(i18n.pattern("patterns.outward.generic"))
CONDITION = re.compile(r"(" + i18n.pattern("patterns.outward.cond") + r")\s*(.+)$")
ASKED_MIN = 30              # a Tenth Legion line older than this before his message is not what he answered
SENTENCE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+")


# Rule 6: a real outward send and resuming a paused line; a wait for the other side's reply is neither.
SEND = re.compile(i18n.pattern("patterns.outward.send"), re.I)
PAUSED = re.compile(i18n.pattern("patterns.outward.paused"), re.I)
NOT_DONE = re.compile(i18n.pattern("patterns.outward.not_done"))
SEND_LABEL, PAUSED_LABEL = i18n.t("prompts.outward.send_label"), i18n.t("prompts.outward.paused_label")
GATE_RULE = (
    i18n.t("prompts.outward.gate_note"))


def _hits(rx, text) -> bool:
    """Whether RX matches TEXT in some clause, not negated, not a wait for the other side, not a draft only."""
    for c in CLAUSE.findall(QUOTED.sub("", str(text or ""))):
        for m in rx.finditer(c):
            if NOT_DONE.search(c[:m.start()][-8:]) or (DRAFT_ONLY.search(c) and not SENT.search(c)):
                continue
            return True
    return False


def _waiver_rx():
    """Rule 9: the waiver line lines writes, in every language, whatever reason it carries."""
    parts = []
    for code in i18n.LANGS:
        head, _, tail = i18n.t("prompts.outward.waived", code).partition("{join}")
        parts.append(re.escape(head) + r"[^\n]*?" + re.escape(tail) if tail else re.escape(head) + r"[^\n]*")
    return re.compile("|".join(parts))


WAIVER = _waiver_rx()
PROMO = re.compile(i18n.heard("patterns.outward.promo"), re.I)
PROMO_OTHER = re.compile(i18n.heard("patterns.outward.promo_other"), re.I)
FORBIDS = re.compile(i18n.heard("patterns.overseer.forbids"), re.I)
VIDEO_AT = {"bilibili": re.compile(i18n.heard("patterns.outward.video_bili"), re.I), "x": re.compile(i18n.heard("patterns.outward.video_x"), re.I)}
VIDEO_WORK = re.compile(i18n.heard("patterns.outward.video_work"), re.I)


def ours(text) -> str:
    """Rule 9: TEXT without the dispatch's own waiver line."""
    return WAIVER.sub("", str(text or ""))


def promo_never(text) -> bool:
    """Rule 10: TEXT is a promotion step that would send something other than the Bilibili / X video."""
    t = QUOTED.sub("", ours(text))
    said = [c for c in CLAUSE.findall(t) if not FORBIDS.match(c.strip())]     # "Do not write comments" is no step to drop
    return bool(PROMO.search(t)) and any(_hits(PROMO_OTHER, c) for c in said)


def promo_video(text) -> list:
    """Rule 11: the platforms ("bilibili", "x") of a step about posting or editing the video there, which the user allowed
; [] for anything rule 10 drops or another place."""
    t = QUOTED.sub("", ours(text))
    if promo_never(t) or not VIDEO_WORK.search(t):
        return []
    return [p for p, rx in VIDEO_AT.items() if rx.search(t)]


def gated(text) -> list:
    """Rule 6: what in TEXT (a held step, a checklist item, a push) only the user's explicit words may start: labels."""
    text = ours(text)
    out = actions(text)
    if _hits(SEND, text):
        out.append(SEND_LABEL)
    if _hits(PAUSED, text):
        out.append(PAUSED_LABEL)
    return out


def _answered_rx() -> str:
    """The pattern of the answered-question line lines writes: the question text between its quotes."""
    head, tail = i18n.t("prompts.outward.answered_line").split("{q}", 1)
    return re.escape(head.replace("{ANSWERED}", ANSWERED)) + "(.*)" + re.escape(tail[:2])


def authorized(prompt) -> bool:
    """Whether a job's request carries the user's own explicit instruction this turn (the "the user's words this turn" line, or the user's
 yes to the Tenth Legion question on the line after it, rule 7)."""
    said = " ".join(re.findall(owner.rx() + r" (?:" + i18n.pattern("patterns.outward.said_label") + r")[:\uff1a] ?(.*)", str(prompt or "")))
    asked = " ".join(re.findall(_answered_rx(), str(prompt or "")))
    return bool(explicit(said, i18n.t("prompts.outward.asked_q", asked=asked) if asked else ""))


def actions(task) -> list:
    """Labels of the irreversible outward actions TASK asks for, in ACTION order, each once."""
    found = []
    for s in SENTENCE.findall(QUOTED.sub("", ours(task))):
        for label, rx in ACTION:
            if label in found or not rx.search(s):
                continue
            if label == ACT_HR and DRAFT_ONLY.search(s) and not SENT.search(s):
                continue
            found.append(label)
    return [label for label, _ in ACTION if label in found]


def explicit(said, asked="") -> list:
    """The clauses of the user's own words SAID that tell the agent to do it now; with ASKED (the Tenth Legion line he
 answered, rule 7) also his plain yes to the outward question in it."""
    out = []
    for c in CLAUSE.findall(str(said or "")):
        m = EXPLICIT.search(c) or BARE.search(c)
        if m and not HEDGED.search(c[:m.start()]) and not re.search(r"[\uff1f?]\s*$", c):
            out.append(c.strip())
    if not out and mailmode.mode(said) == "send":    # rule 8: his asking for a mail is his word for that mail
        out.append(" ".join(str(said).split()))
    return out or consent(said, asked)


def question(asked) -> str:
    """Rule 7: the outward question in Tenth Legion's line ASKED, "" when it asked none."""
    for q in QUESTION_S.findall(str(asked or "")):
        if ASK.search(q) and ASK_VERB.search(QUOTED.sub("", q)):
            return " ".join(q.replace("**", "").split()).strip("*-\uff1a ")
    return ""


def consent(said, asked) -> list:
    """Rule 7: [the user's words] when SAID is a plain yes (ok / fine / good / mm / send it) to the outward question in ASKED: not
 negated, not a leaning, not itself a question; [] otherwise."""
    s = " ".join(str(said or "").split())
    if not s or not question(asked) or not AFFIRM.search(s) or NO.search(s) or LEANING.search(s) \
            or re.search(r"[\uff1f?]\s*$|(?:" + i18n.pattern("patterns.outward.q_particle") + r")\s*$", s):
        return []
    return [s]


def _names(text) -> set:
    t = QUOTED.sub(lambda m: m.group(0)[1:-1], str(text or ""))
    return {g for g in NAME4.findall(t) if not set(g) & GENERIC}


def covers(task, q) -> bool:
    """Rule 7: whether a yes to question Q reaches TASK: its actions are what Q asked and it names Q's object (every
 mail address it names is in Q, and it shares a mail address or a 4-character name with Q)."""
    asked_acts = set(actions(q)) | ({ACT_HR} if re.search(i18n.pattern("patterns.outward.reply_verb"), q) else set())
    if not set(actions(task)) <= asked_acts:
        return False
    mails_t, mails_q = set(MAILADDR.findall(task.lower())), set(MAILADDR.findall(q.lower()))
    if mails_t - mails_q:
        return False
    return bool(mails_t & mails_q) or bool(_names(task) & _names(q))


def asked_before(said, chat=None) -> str:
    """Rule 7: the Tenth Legion line just before his chat / voice message SAID in the chat log (within ASKED_MIN), "" if his
 message is not there. Read from the log itself, so Tenth Legion's own wording can never stand in for it."""
    want = re.sub(r"\s+", "", str(said or ""))
    if not want:
        return ""
    try:
        import livecheck  # noqa: E402 (same folder; chat log reader)
    except ImportError:
        from tenthlegion.dispatch import livecheck  # type: ignore
    msgs = livecheck.messages(chat or os.environ.get("OUTWARD_CHAT_FILE") or livecheck.CHAT_FILE)
    for i in range(len(msgs) - 1, -1, -1):
        at, role, text = msgs[i]
        own = re.sub(r"\s+", "", text)
        if role != "user" or not own or not (own in want or want in own):
            continue
        prev = next(((a, t) for a, r, t in reversed(msgs[:i]) if r != "user"), None)
        return prev[1] if prev and at - prev[0] <= ASKED_MIN * 60 else ""
    return ""


def refusal(task, said=None, waived="", asked="") -> str:
    """Why this dispatch must not go out, or "" when it may (no outward action, waived, his explicit words, or his
 yes to Tenth Legion's outward question ASKED that covers this very task, rule 7)."""
    acts = actions(task)
    if not acts or (waived or "").strip() or explicit(said):
        return ""
    if mailmode.mode(said) == "draft" and set(acts) <= {ACT_HR}:
        return ""                                    # rule 8: drafting only; the send hook keeps it in Drafts
    if consent(said, asked):
        if covers(str(task), question(asked)):
            return ""
        return (i18n.t("prompts.outward.yes_other", join=' '.join(str(said).split())[:80], question=question(asked)[:160], join2=i18n.t("prompts.outward.join").join(acts)))
    what = i18n.t("prompts.outward.join").join(acts)
    ask = (i18n.t("prompts.outward.ask_first"))
    tail = (" If the task sends nothing outward (it only discusses, drafts or records such a matter), run again with "
            "--no-outward \"why it sends nothing\".")
    if not str(said or "").strip():
        return (i18n.t("prompts.outward.no_said", what=what, ask=ask, tail=tail))
    kind = "only show a leaning" if LEANING.search(str(said)) else "give no explicit instruction to do it"
    return (i18n.t("prompts.outward.weak_said", what=what, join=' '.join(str(said).split())[:120], kind=kind, ask=ask, tail=tail))


def lines(said=None, waived="", asked="") -> list:
    """Prompt lines that let the agent check itself: his words this turn (with the Tenth Legion question they answer,
 rule 7), or the dispatch's waiver."""
    out = []
    if str(said or "").strip():
        out.append(i18n.t("prompts.outward.said_line", join=' '.join(str(said).split())))
        q = question(asked) if consent(said, asked) and not explicit(said) else ""
        if q:
            out.append(i18n.t("prompts.outward.answered_line", ANSWERED=ANSWERED, q=q))
        cond = [m.group(0).strip() for c in explicit(said, asked) for m in [CONDITION.search(c)] if m]
        if cond:
            out.append(i18n.t("prompts.outward.conditions", join=i18n.t("prompts.outward.sep").join(cond)))
        mail = mailmode.line(said)
        if mail:
            out.append(mail)
    if (waived or "").strip():
        out.append(i18n.t("prompts.outward.waived", join=' '.join(waived.split())))
    return out
