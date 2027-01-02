#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Mail he asked for: sent directly, or left as a draft only on his word.

a reply to a notice mail: the user asked for the mail to be sent without extra words, AI Legion only left a draft; the user then had to say "send it
send it, do not ask me": by default AI Legion sends mail the user asked for directly, unless the user explicitly says to leave it as a draft for review. / stay: covers only a mail the user asked for, never a mail AI Legion decides to send by itself.

1. mode(text): what the user's own words say about a mail: "draft" (write as draft / I will review / don't send yet: leave it in Drafts, never
 send), "send" (he asks for a mail to be written / sent / replied: send it and read back Sent Items), "" (nothing,
 a question, or only a report about mail). Draft wins over send in the same words; "no need to show me" is send.
2. line(said): the prompt line `outward.lines` hands a dispatched agent (MARK_SEND / MARK_DRAFT). MARK_DRAFT holds the
 job's mails; MARK_SEND only informs the agent, the hook reads his words themselves (3b).
3. hold(payload, items): the send hook's check (sendguard.pre). A mail goes out only on a basis that can be checked
; none found = denied:
 a. a chat lane: his own order in that very conversation within ORDER_S (his newest word about mail decides);
 b. a dispatched job: an order of his quoted in the job (or the job it continues) that stands word for word in his
 chat log, read there with the clause around it; a line an agent or a dispatch wrote by itself counts for nothing,
 while a "drafts only / do not send mail" written there always holds;
 c. a pending duty he handed over: his words kept on it, found in the chat log the same way;
 d. a standing permission of his in GRANTS (project, recipients, subject, what it never covers, his words and the
 file they stand in, read again at every send; one given for a single matter ends when the overseer closes it, one
 given to a standing line holds for that line's own rounds while he has it on (jobhunt mailed an
 application the morning after he had taken the line off).
 e. words under a, b and c let out only the mail they are about (mailmatch.py, 2026-12-23): each mail is held against
 his orders and the talk they answer; another matter or recipient is denied, no clear answer is Unsure.
 A record that is missing, damaged or empty, a mail that cannot be read in full: Unsure, denied. Every verdict goes to
 state/dispatch/mailgate.jsonl.
4. Release in context: after a hold, release(text) is his go-ahead in
 the same conversation when the talk just before it is about the drafts. It lifts the hold only for a draft he was
 shown there before the go-ahead (seen: recipients, subject and body in one AI Legion line); a later "don't send yet" takes it
 back. A draft that cannot be read stays held.
 Changed since he saw it (2026-12-24: he ordered a mail three times and was refused three times, two hours late): his
 go-ahead still covers that letter, to recipients he was shown, once mailmatch finds it to be the one he ordered. Said
 before any draft was shown, or naming a mail not among those shown, it is an order like any other (3a, 3e).
4b. Excluding something from the mail does not stop it: parted(text) removes phrases such as "don't send screenshots" or "no attachments" from the user's text before the text is
 read, and a mail still carrying such a picture or file is refused until it is taken out (kept_out). "Send only to X" narrows
 whom the release reaches. His standing rule about drafts (POLICY) orders and holds nothing. A reminder (CAUTION:
 "be sure not to send it to the wrong person") says nothing either; "don't send to X" (KEPT_FROM) keeps X off the recipients (kept_from), while
 "Do not send to X yet" and "don't send it to him", which may be the mail itself, still stop it.
5. RULE: the agent-side sentence in every dispatched job's system note.
6. order(text): what the user's words amount to for a mail: mode first, then "stop" ("don't send yet"), "send" ("you take care of the mail"),
 "go" ("OK to send now" / "move it to next week": an order only where the talk or the job is about a mail).
7. A tag asking for his listener's assent is no question (was read as one and
 the mail refused): untagged(sentence) takes "hao ba?", "hao ma?", "xing ba?", "OK?" (all meaning roughly "okay?") off an order or a hold, which is then read as if
 it had been said without. Behind anything else ("Is the email you sent all right?" / "You know how to send email, right?") the tag stays and the sentence is a question.
Any internal error refuses the mail (sendguard rule 10). Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz, owner  # noqa: E402 interface language, record clock, his name

ROOT = Path(__file__).resolve().parents[2]
RECENT_S = 30 * 60
ORDER_S = 2 * 3600         # his order in a chat covers the mails of that conversation this long
WORDS_S = 7 * 86400        # words quoted in a job were said within this before it (fence.his_words looks as far back)
SHORT_S = 3 * 3600         # and words too short to be told apart, within this
CHAIN = 6                  # jobs a continuation is followed back through
GRANTS = Path(__file__).with_name("mailgrants.json")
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
TAG = re.compile(i18n.pattern("patterns.mailmode.tag"))
TAG_VERB = re.compile(i18n.pattern("patterns.mailmode.tag_verb"))
TAG_DROP = re.compile(i18n.pattern("patterns.mailmode.tag_drop"))
TAG_MARK = re.compile(i18n.pattern("patterns.mailmode.tag_mark"))
TAG_MARK_TOLD = re.compile(i18n.pattern("patterns.mailmode.tag_mark_told"))
TAG_MARK_ABLE = re.compile(i18n.pattern("patterns.mailmode.tag_mark_able"))
TAG_NOT = re.compile(i18n.pattern("patterns.mailmode.tag_not"))
TAG_OPEN = re.compile(i18n.pattern("patterns.mailmode.tag_open"))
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
VERIFY_S = 10              # and whom a reply answers is looked up within this; not known in time = not told to the judge
PART = re.compile(i18n.pattern("patterns.mailmode.part"), re.I)
PART_NOUN = re.compile(i18n.pattern("patterns.mailmode.part_noun"), re.I)
PART_BEFORE = re.compile(i18n.pattern("patterns.mailmode.part_before"), re.I)
PART_AFTER = re.compile(i18n.pattern("patterns.mailmode.part_after"), re.I)
PART_SPLIT = re.compile(i18n.pattern("patterns.mailmode.part_split"), re.I)
PART_JOIN = re.compile(i18n.pattern("patterns.mailmode.part_join"), re.I)
PART_ALL = re.compile(i18n.pattern("patterns.mailmode.part_all"), re.I)
PART_IN = re.compile(i18n.pattern("patterns.mailmode.part_in"), re.I)
ONLY = re.compile(i18n.pattern("patterns.mailmode.only"), re.I)
WHOLE = re.compile(i18n.pattern("patterns.mailmode.whole"), re.I)
POLICY = re.compile(i18n.pattern("patterns.mailmode.policy"), re.I)
CAUTION = re.compile(i18n.pattern("patterns.mailmode.caution"), re.I)
KEPT_FROM = re.compile(i18n.pattern("patterns.mailmode.kept_from"), re.I)
KEPT_FROM_NOT = re.compile(i18n.pattern("patterns.mailmode.kept_from_not"), re.I)
KEPT_FROM_JOIN = re.compile(i18n.pattern("patterns.mailmode.kept_from_join"), re.I)
TITLE = re.compile(i18n.pattern("patterns.mailmode.title"), re.I)
FILE_KINDS = re.compile(i18n.pattern("patterns.mailmode.file_kinds"), re.I)
IMAGE_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|heic|bmp|tiff?)$", re.I)
NOT_TO = re.compile(i18n.pattern("patterns.mailmode.not_to"), re.I)
HANDLE = re.compile(i18n.pattern("patterns.mailmode.handle"), re.I)
HANDLE_NOT = re.compile(i18n.pattern("patterns.mailmode.handle_not"), re.I)
MOVE_DATE = re.compile(i18n.pattern("patterns.mailmode.move_date"), re.I)
BAN = re.compile(i18n.pattern("patterns.mailmode.ban"), re.I)
SAID_BY = re.compile(i18n.pattern("patterns.mailmode.said_by"), re.I)
CONTINUES = re.compile(r"J\d{8}-\d{6}-[0-9a-f]{4}")
COMMA = "\uff0c,"
EDGE = "\uff0c,\u3002\uff01!\uff1f?\uff1b;\n"
SENTENCE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]?")


def _part(text, clauses, n, pos):
    """The next clause piece (start, end) from POS in clause N that only keeps a picture or file out of the mail; (None,
 end) when the wording may be about the mail as well, None when there is none."""
    start, end = clauses[n]
    before, after = PART_BEFORE.search(text, pos, clauses[-1][1]), PART_AFTER.search(text, pos, end)
    if before and before.start() >= end:
        before = None
    m = min((x for x in (before, after) if x), key=lambda x: x.start(), default=None)
    if not m:
        return None
    head = text[pos:m.start()]
    cuts = [x.end() if GO.search(x.group(0)) else x.start() for x in PART_SPLIT.finditer(head)]
    k = max(cuts, default=0)
    sure = not any(rx.search(head[k:]) for rx in (MAIL, PART_JOIN, STOP))
    if m is before:
        was = text[slice(*clauses[n - 1])] if n else ""         # "the mail, and the screenshot, don't send"
        listed = MAIL.search(was) and not GO.search(was) and (PART_ALL.search(m.group("fill")) or not _bare(was))
        sure = sure and not listed and not (m.group("gap") and _bare(head))
    return (pos + k if sure else None), m.end()


def parted(text) -> tuple:
    """Rule 4b: (TEXT without the clauses that only keep a picture or attachment out of the mail, those clauses)."""
    text, out, cut, end = str(text or ""), [], [], 0
    for s in SENTENCE.finditer(text):
        clauses = [(s.start() + c.start(), s.start() + c.end()) for c in re.finditer("[^" + COMMA + "]+", s.group(0))]
        for n, (pos, _) in enumerate(clauses):
            pos = max(pos, end)
            while True:
                got = _part(text, clauses, n, pos)
                if not got:
                    break
                a, pos = got
                if a is not None:
                    out.append(text[end:a])
                    cut.append(text[a:pos].strip())
                    end = pos
    return " ".join(out + [text[end:]]), cut


def _whom(m) -> list:
    """The people a KEPT_FROM match names, [] when it says "him", "anyone", "not yet": that may be the mail itself."""
    who = (m.group("who") or m.group("whom") or "").strip()
    return [] if not who or KEPT_FROM_NOT.search(who) else [x for x in KEPT_FROM_JOIN.split(who) if x.strip()]


def _words(text) -> str:
    """TEXT as rules 1, 4 and 6 read it: no quotations, no word on what stays out of the mail or whom it does not go to,
 no reminder to send it right, no standing rule."""
    t = CAUTION.sub(" ", parted(QUOTED.sub("", str(text or "")))[0])
    return POLICY.sub("", KEPT_FROM.sub(lambda m: " " if _whom(m) else m.group(0), t))


def _sentences(text) -> list:
    return [untagged(s) for s in SENTENCE.findall(text)]


def untagged(s) -> str:
    """Rule 7: sentence S without the tag at its end when an order or a hold stands before it, else S as it is."""
    m = TAG.search(s)
    rest = s[:m.start()].rstrip() if m else ""
    if not rest:
        return s
    if any(rx.search(rest) for rx in (REVIEW, NOT_TO, STOP, DRAFT)):
        return rest
    if TAG_OPEN.search(rest):
        return s
    kind = m.lastgroup
    paused = rest[-1] == "\u5427" or (kind != "able" and s[len(rest)] in COMMA + " ")
    marks = {"told": (TAG_MARK, TAG_MARK_TOLD), "asked": (TAG_MARK,), "able": (TAG_MARK_ABLE,)}[kind]
    for c in CLAUSE.findall(rest):
        c = c.strip()
        if TAG_NOT.search(c) or not TAG_VERB.search(TAG_DROP.sub("", c)):
            continue
        if paused or any(rx.search(TAG_DROP.sub("", c)) for rx in marks):
            return rest
    return s


def mode(text) -> str:
    """Rule 1: "draft", "send" or "" for his words TEXT."""
    t = _words(text)
    if not t.strip():
        return ""
    send = False
    for s in _sentences(t):
        if NO_REVIEW.search(s) and (MAIL.search(t) or re.search(i18n.pattern("patterns.mailmode.send_char"), s)):
            send = True
            continue
        if DRAFT.search(s) or (MAIL.search(t) and REVIEW.search(s) and not QUESTION.search(s)):
            return "draft"
        if MAIL.search(t) and any(NOT_TO.search(c) and not OTHER.search(c) for c in CLAUSE.findall(s)) and not QUESTION.search(s):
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


def _bare(text) -> str:
    """TEXT without the filler words around it: what is left names something ("" = nothing named)."""
    t, was = str(text), None
    while t != was:
        was, t = t, FILL_TAIL.sub("", FILL_HEAD.sub("", t)).strip()
    return re.sub(r"^\W+|\W+$", "", t)


def release(text):
    """Rule 4: None, or what the go-ahead TEXT names ([] = the drafts as a whole, ["SomeBank"] = only that one). Any
 negation, condition, question about sending or other thing to send (a video, WeChat) in it makes it none."""
    t = LOOKED.sub("", _words(text))
    if OTHER.search(t) or STOP.search(t) or UNLESS.search(t) or REVIEW.search(t):
        return None
    named, go = [], False
    for s in _sentences(t):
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


def order(text) -> str:
    """Rule 6: "send", "draft", "stop", "go" or "" for his words TEXT."""
    m = mode(text)
    if m:
        return m
    t = _words(text)
    if STOP.search(t) and not OTHER.search(t):
        return "stop"
    asking = lambda s: QUESTION.search(s) or ASKING.search(s) or REPORT.search(s)
    if any(MAIL.search(s) and HANDLE.search(s) and not HANDLE_NOT.search(s) and not asking(s) for s in _sentences(t)):
        return "send"
    if release(t) is not None or any(MOVE_DATE.search(s) and not asking(s) for s in _sentences(t)):
        return "go"
    return ""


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


class Unsure(Exception):
    """No verdict can be reached; its text is the key of the reason."""


def _stamp(ts) -> float:
    try:
        return datetime.fromisoformat(str(ts)[:19]).replace(tzinfo=localtz.STORE).timestamp()
    except ValueError:
        return 0.0


def _chat_file(chat=None) -> Path:
    import livecheck
    return Path(chat or os.environ.get("MAILMODE_CHAT_FILE") or os.environ.get("OUTWARD_CHAT_FILE") or livecheck.CHAT_FILE)


def _lines(path, conv):
    """(rows [(at, role, text, conversation)], times after which a line could not be read) of one log."""
    rows, bad = [], []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            m = json.loads(ln)
            at = _stamp(m["ts"])
        except (ValueError, KeyError, TypeError):
            if ln.strip():
                bad.append(rows[-1][0] if rows else 0.0)
            continue
        if at and m.get("text"):
            rows.append((at, m.get("role"), str(m["text"]), m.get("conv") or conv))
    return rows, bad


def talk(chat=None, every=False):
    """(rows, bad) of the chat log, oldest first; EVERY adds each conversation's own log, which reaches further back
 than the mirror of the latest lines. Unsure when the log is missing, unreadable or holds nothing."""
    path = _chat_file(chat)
    try:
        rows, bad = _lines(path, "home")
        if bad:                                 # a line being written this moment reads whole a little later
            time.sleep(0.3)
            rows, bad = _lines(path, "home")
        more = sorted(path.with_name("conv").glob("*.jsonl")) if every else []
        for f in more:
            rows += _lines(f, f.stem)[0]
    except OSError:
        raise Unsure("chat") from None
    if not rows:
        raise Unsure("chat")
    seen_, out = set(), []
    for r in sorted(rows, key=lambda r: r[0]):
        key = (int(r[0]), r[1], r[2][:200])
        if key not in seen_:
            seen_.add(key)
            out.append(r)
    return out, bad


def _more(cur, m, at, text, conv) -> list:
    """The orders standing once TEXT is said: those before it too, unless it or the last word was a hold."""
    return ((cur or {}).get("orders") or []) + [(at, text, conv)] if m == "send" else []


def _reach(cur, named, text) -> list:
    """Rule 4: which drafts his release reaches once TEXT is said, a release of his still standing taken into account."""
    was = cur["go"]["named"] if cur and cur["go"] else None
    if was is None or (named and ONLY.search(text)):
        return named
    if not named:
        return [] if any(WHOLE.search(s) for s in SENTENCE.findall(_words(text)) if GO.search(s)) else was
    return was and was + named


def standing(now=None, chat=None, window=RECENT_S, rows=None) -> dict:
    """Rules 3, 4: {conversation: {mode, words, at, go}} from his messages of the last WINDOW seconds. go = his standing
 release after a hold: {named, shown: the AI Legion lines carrying a mail address before it, his: his words so far}."""
    now = time.time() if now is None else now
    if rows is None:
        try:
            rows = talk(chat)[0]
        except Unsure:
            rows = []
    talks, out = {}, {}
    for row in rows:
        at, role, text, conv = row
        before = talks.setdefault(conv, [])
        if role == "user" and now - at <= window:
            cur, words = out.get(conv), " ".join(text.split())
            shown = [r[2] for r in before if r[1] != "user" and at - r[0] <= SHOWN_S and ADDRESS.search(r[2])]
            named = release(text) if shown and (cur or DRAFT.search(text)) else None
            m, o = mode(text), order(text)
            if named and m == "send" and not any(_flat(n) in _flat(s) for n in named for s in shown):
                named = None                    # a mail he names that was never shown: an order, not a release
            if named is not None and (not cur or cur["mode"] == "draft") and _about_mail(before):
                his = [r[2] for r in before if r[1] == "user" and at - r[0] <= SHOWN_S] + [text]
                out[conv] = {"mode": "draft" if cur else "send", "words": words, "at": at,
                             "go": {"named": _reach(cur, named, text), "shown": shown, "his": his}, "orders": _more(cur, "send", at, text, conv)}
            elif m:
                out[conv] = {"mode": m, "words": words, "at": at, "go": None, "orders": _more(cur, m, at, text, conv)}
            elif cur and o == "stop":
                out[conv] = {"mode": "draft", "words": words, "at": at, "go": None}
            elif o == "send" or (o == "go" and (not cur or cur["mode"] == "send" or (not shown and release(text) is not None)) and _about_mail(before)):
                out[conv] = {"mode": "send", "words": words, "at": at, "go": None, "bare": o == "go",
                             "orders": _more(cur, "send", at, text, conv)}
        before.append(row)
    return out


def _held_elsewhere(own, talks):
    """The hold a bare "send them" of OWN leaves standing: naming no mail, it is not about drafts held in another chat."""
    return next((v for v in talks.values() if v["mode"] == "draft"), None) if own and own.get("bare") else None


def chat_mode(now=None, chat=None) -> tuple:
    """Rule 3 (chat lanes): (mode, his words) of his newest message about mail within RECENT_S, ("", "") if none; a
 release (rule 4) reads "send", though hold lets out only the drafts he saw."""
    talks = standing(now, chat)
    new = max(talks.values(), key=lambda v: v["at"], default=None)
    new = _held_elsewhere(new, talks) or new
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


def _mailbox(tool, draft_id, within) -> dict:
    """What a read-only tool of the mail MCP says about a draft, {} when it gives nothing WITHIN seconds."""
    import threading
    got = {}

    def work():
        try:
            import draftcheck
            box = draftcheck.Mail()
            try:
                got.update(box.call(tool, draft_id=draft_id))
            finally:
                box.close()
        except Exception as e:                  # noqa: BLE001 (unreadable = held)
            print(f"tenthlegion mailmode: draft not read: {e!r}", file=sys.stderr)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(within)
    return dict(got) if not t.is_alive() else {}


def read_draft(draft_id) -> dict:
    """The Outlook draft as the mail MCP reads it, {} when it cannot be read within READ_S."""
    got = _mailbox("mail_get_draft", draft_id, READ_S)
    return got if got.get("isDraft") else {}


def to_sender(draft_id) -> bool:
    """Whether the mailbox itself confirms that a reply goes only to the address the mail it answers asks replies to."""
    got = _mailbox("mail_verify_draft", draft_id, VERIFY_S)
    return any(c.get("name") == "to_is_original_sender" and c.get("status") == "pass" for c in got.get("checks") or [])


def _flat(text) -> str:
    return re.sub(r"[\s>*`_|]+", "", str(text or "")).lower()


def _text(html) -> str:
    import html as h
    text = re.sub(r"(?is)<(style|head)[^>]*>.*?</\1>", "", str(html or ""))
    return h.unescape(re.sub(r"(?s)<[^>]+>", "\n", text))


def _body(html) -> str:
    """The draft's own text, above the quoted original."""
    from draftcheck import QUOTE
    text = _text(html)
    m = QUOTE.search(text)
    return text[:m.start()] if m else text


def _heading(line, to) -> str:
    """What a pasted draft is called: the lines from the one above its recipient, up to the quoted body."""
    rows = [x for x in line.splitlines() if x.strip()]
    i = next((n for n, x in enumerate(rows) if any(a in x.lower() for a in to)), 0)
    head = rows[max(0, i - 1):i + 1]
    return "\n".join(x for x in head if not x.lstrip().startswith(">"))


def seen(draft, go, changed=False) -> bool:
    """Rule 4: whether release GO reaches DRAFT: one line shown to him before it carries all its recipients, its subject
 and its body (his own wording changes aside), and it is the one he named, if he named any. CHANGED asks only for the
 recipients and the name: the letter itself is then for mailmatch to judge."""
    to = [str(a).lower() for k in ("to", "cc", "bcc") for a in draft.get(k) or []]
    subject, body = _flat(draft.get("subject")), _flat(_body(draft.get("body_html")))
    if not to or not subject or len(body) < 4:
        return False
    runs = {body[i:i + 4] for i in range(len(body) - 3)}
    for line in go["shown"]:
        if not set(to) <= {a.lower() for a in ADDRESS.findall(line)} or (subject not in _flat(line) and not changed):
            continue
        known = _flat(line) + "\n" + "\n".join(_flat(x) for x in go["his"])
        if not changed and sum(r in known for r in runs) < SAME_BODY * len(runs):
            continue
        name = _flat(_heading(line, to)) + "\n" + subject + "\n" + body
        if not go["named"] or any(len(_flat(n)) > 1 and _flat(n) in name for n in go["named"]):
            return True
    return False


def _mail_of(item) -> dict:
    """The mail an item sends, as a draft reads: from the command itself, else the Outlook draft; {} when unreadable."""
    if item.get("mail") is not None:
        m = item["mail"]
        return m if m.get("to") and m.get("body_html") else {}
    if "draft" not in item:
        item["draft"] = read_draft(item["rcpt"].split(":", 1)[1]) if item["rcpt"].startswith("mail-draft:") else {}
    return item["draft"]


def _carried(item) -> tuple:
    """(names of the pictures in a mail's own part and among its files, names of its other files)."""
    m = _mail_of(item)
    own = _body(re.sub(r"(?is)<img\b[^>]*>", " \ue000 ", str(m.get("body_html") or "")))
    files = [os.path.basename(str(f)) for f in m.get("attach") or []]
    more = [a for a in m.get("attachments") or [] if not a.get("isInline")]
    pics = ["<img>"] * own.count("\ue000") + [f for f in files if IMAGE_FILE.search(f)]
    pics += [str(a.get("name")) for a in more if IMAGE_FILE.search(str(a.get("name"))) or str(a.get("contentType")).startswith("image/")]
    return pics, [f for f in files + [str(a.get("name")) for a in more] if f not in pics]


def _kinds(text) -> set:
    """The kinds of document TEXT names (a CV, a transcript,...)."""
    return {m.lastgroup for m in FILE_KINDS.finditer(text)}


def kept_out(items, texts) -> str:
    """Rule 4b: the deny reason when a mail of ITEMS carries what TEXTS (his, oldest first) keep out, else ""."""
    barred = {}
    for text in texts:
        rest, cut = parted(QUOTED.sub("", text))
        if any(PART_IN.search(s) and not QUESTION.search(s) for s in _sentences(rest)):
            barred = {}
        for c in cut:
            if not OTHER.search(c):
                every = [x.group(0) for x in PART_NOUN.finditer(c)]
                barred.update({"file": c, "kinds": _kinds(c)} if any(PART.search(x) for x in every) else {})
                barred.update({"picture": c} if any(not PART.search(x) for x in every) else {})
    for i in items if barred else []:
        if not _mail_of(i):
            raise Unsure("mail")
        pics, files = _carried(i)
        words = barred.get("picture") if pics else ""
        kinds = barred.get("kinds")             # a CV kept out: a file plainly named as something else may stay
        attached = [f for f in files + [p for p in pics if p != "<img>"] if not kinds or not _kinds(f) or _kinds(f) & kinds]
        words = words or (barred.get("file") if attached else "")
        if words:
            return i18n.t("prompts.mailmode.refuse_part", words=words[:80], files=", ".join((pics if words == barred.get("picture") else attached)[:5]))
    return ""


def kept_names(texts) -> dict:
    """Rule 4b: {name: his words} of everyone TEXTS (his, oldest first) keep the mail from; a later "send it to X" lifts X."""
    barred = {}
    for text in texts:
        t = CAUTION.sub(" ", parted(QUOTED.sub("", text))[0])
        rest = KEPT_FROM.sub(" ", t)
        barred = {n: w for n, w in barred.items() if not any(n in s and SEND_VERB.search(s) and not (QUESTION.search(s) or STOP.search(s)) for s in _sentences(rest))}
        barred.update({n: m.group(0).strip() for m in KEPT_FROM.finditer(t) for n in _whom(m)})
    return barred


def kept_from(items, names, orders) -> str:
    """Rule 4b: the deny reason when a mail of ITEMS goes, or by its greeting or his own ORDERS may go, to one of NAMES.
 Whom an address belongs to is mailmatch's to tell, which is given the NAMES as well."""
    said = _flat(" ".join(KEPT_FROM.sub(" ", o[1]) for o in orders))
    for i in items if names else []:
        m = _mail_of(i)
        if not m:
            raise Unsure("mail")
        to = " ".join(str(a) for k in ("to", "cc", "bcc") for a in m.get(k) or []).lower()
        greeting = _flat(next((x for x in _body(m.get("body_html")).splitlines() if x.strip()), ""))
        for name, words in names.items():
            flat, own = _flat(name), _flat(TITLE.sub("", name))
            marks = {flat} | ({own} if len(own) > 1 else set()) | {own[n:n + 2] for n in range(len(own) - 1) if not own.isascii()}
            if any(k in x for k in marks if k for x in (to, greeting, said)):
                return i18n.t("prompts.mailmode.refuse_person", words=words[:80], who=name[:40])
    return ""


def limits(mails, texts, orders) -> tuple:
    """Rule 4b for MAILS under his words TEXTS: (deny reason or "", the names he keeps the mail from)."""
    names = kept_names(texts)
    return kept_out(mails, texts) or kept_from(mails, names, orders), names


def _near(rows, conv, orders) -> list:
    """His words in CONV from RECENT_S before the newest of ORDERS on: what they keep out is kept out of those mails."""
    since = max((o[0] for o in orders), default=0.0) - RECENT_S
    return [r[2] for r in rows if r[1] == "user" and r[3] == conv and r[0] >= since] if orders else []


def released(items, states) -> bool:
    """Rule 4: whether every mail among ITEMS is a draft one of STATES' releases reaches."""
    goes = [v["go"] for v in states if v["go"]]
    mails = [i for i in items if str(i.get("rcpt") or "").startswith("mail")]
    if not goes:
        return False
    for i in mails:
        draft = _mail_of(i)
        if not draft or not any(seen(draft, g) for g in goes):
            return False
    return True


def _state_dir() -> Path:
    return Path(os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch"))


def _job(job_id: str) -> dict:
    """The job's record; Unsure when it is missing, damaged or not this job's."""
    try:
        job = json.loads((_state_dir() / f"{job_id}.json").read_text(encoding="utf-8"))
        if job["id"] == job_id and str(job["prompt"]).strip():
            return job
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Unsure("job")


def _texts(job) -> list:
    """[(at, text)] of everything JOB was told, the jobs it continues first."""
    chain, ids = [job], {job["id"]}
    while len(chain) < CHAIN:
        m = CONTINUES.search(str(chain[0]["prompt"])[:200])
        if not m or m.group(0) in ids:
            break
        ids.add(m.group(0))
        try:
            chain.insert(0, _job(m.group(0)))
        except Unsure:
            break
    out = []
    for j in chain:
        rows = [(j.get("created"), j["prompt"])] + [(f.get("at") or j.get("created"), f.get("text")) for f in j.get("followups") or []]
        out += [(_stamp(at), str(text or "")) for at, text in rows]
    if not all(at for at, _ in out):
        raise Unsure("job")
    return out


def quoted(text) -> list:
    """The pieces of TEXT put forward as the user's own words: the "<name> exact words this turn" lines, a line signed "(...exact words...)", and
 quotations that follow "exact words", "he said" or a clock time."""
    label = re.compile(owner.rx() + r"[^\n:\uff1a]{0,20}(?:" + i18n.pattern("patterns.outward.said_label") + r")[:\uff1a] ?(.*)")
    out = []
    for ln in text.splitlines():
        m = label.search(ln)
        signed = re.match(r"(.{4,}?)[\uff08(][^\uff08(\uff09)]*(?:" + i18n.pattern("patterns.mailmode.signed") + r")[^\uff08(\uff09)]*[\uff09)]\s*$", ln)
        for part in ([m.group(1)] if m else []) + ([signed.group(1)] if signed else []):
            out += re.split(r" / |[\uff1b;]", re.sub(r"[\uff08(][^\uff08(\uff09)]*\d[^\uff08(\uff09)]*[\uff09)]", "", part))
        end, took = -9, False
        for q in QUOTED.finditer(ln):
            took = bool(SAID_BY.search(ln[max(0, q.start() - 40):q.start()])) or (took and q.start() - end <= 3)
            end = q.end()
            out += [q.group(0)[1:-1]] if took else []
    return [x.strip() for x in out if x.strip()]


def _spoken(piece, at, his):
    """(when, the clause of his message around PIECE) of the newest message of HIS that holds PIECE word for word, said
 before AT; None when he never said it."""
    want = [c for c in piece.lower() if c.isalnum()]
    back = WORDS_S if len(want) >= 6 else SHORT_S
    for when, text in reversed(his):
        if not want or not at - back <= when <= at + 600:
            continue
        pos = [i for i, c in enumerate(text) if c.isalnum()]
        k = "".join(text[i].lower() for i in pos).find("".join(want)) if len(text.lower()) == len(text) else -1
        if k < 0:
            continue
        i, j = pos[k], pos[k + len(want) - 1] + 1
        while i > 0 and text[i - 1] not in EDGE:
            i -= 1
        while j < len(text) and text[j - 1] not in EDGE:
            j += 1
        return when, text[i:j]
    return None


def job_order(job, rows) -> dict:
    """Rule 3b: {mode, words, at, quoted, orders, task}: what JOB's texts come to, the newest order of his or hold
 deciding; orders = his orders since the last hold, task = the texts that quote them, said = all found words of his."""
    his = [(at, text) for at, role, text, _ in rows if role == "user"]
    got = {"mode": "", "words": "", "at": 0.0, "quoted": "", "orders": [], "task": "", "said": []}
    for at, text in _texts(job):
        for piece in quoted(text):
            said = _spoken(piece, at, his)
            if not said:
                got["quoted"] = piece
                continue
            got["said"].append(piece)
            o = max((order(said[1]), order(piece)), key=lambda x: ("", "go", "send", "stop", "draft").index(x))
            if o == "go" and not MAIL.search(text) or (o == "stop" and not (GO.search(piece) or MAIL.search(piece))):
                continue
            if o:
                got.update(mode="draft" if o in ("stop", "draft") else "send", words=piece, at=said[0])
                conv = next((c for t, role, said_, c in rows if t == said[0] and role == "user" and said[1] in said_), "home")
                one = (said[0], said[1].strip(), conv)
                got["orders"] = [] if got["mode"] == "draft" else got["orders"] + [one] * (one not in got["orders"])
                got["task"] = got["task"] if text in got["task"] else (got["task"] + "\n" + text).strip()
        ban = next((ln for ln in text.splitlines() if ln.startswith(MARK_DRAFT) or BAN.search(QUOTED.sub("", ln))), "")
        if ban:
            got.update(mode="draft", words=(BAN.search(ban) or re.match(r".*", ban)).group(0), at=at, orders=[])
    return got


def _flat_has(path, words) -> bool:
    keep = lambda t: "".join(c for c in t if c.isalnum())
    try:
        return bool(keep(words)) and keep(words) in keep(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False


def _going_on(path) -> bool:
    """Whether the overseer's record of a matter is there and not closed."""
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))["closed"] is None
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _line_on(line, job, now) -> bool:
    """Whether JOB is a round of the standing LINE and he has that line on (standing.py keeps the record)."""
    try:
        row = json.loads((_state_dir() / "standing.json").read_text(encoding="utf-8"))[line]
        return job.get("standing") == line and isinstance(row, dict) and row.get("on", True) is not False and not (row.get("paused_until") and _stamp(row["paused_until"]) > now)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def grant(job, items, now) -> str:
    """Rule 3d: the id of the standing permission that covers every mail of ITEMS, "" when one is not covered."""
    try:
        table = json.loads(Path(os.environ.get("MAILMODE_GRANTS") or GRANTS).read_text(encoding="utf-8"))["grants"]
    except (OSError, ValueError, KeyError):
        return ""
    for g in table:
        if g["project"] != job.get("project") or now > _stamp(g["until"] + "T23:59:59") or not _flat_has(g["source"], g["words"]):
            continue
        if g.get("matter") and not _going_on(g["matter"]) or g.get("line") and not _line_on(g["line"], job, now):
            continue
        ok = True
        for i in items:
            m = _mail_of(i)
            who = [str(a) for k in ("to", "cc", "bcc") for a in m.get(k) or []]
            subject, body = str(m.get("subject") or ""), _body(m.get("body_html"))
            ok = ok and bool(who and body.strip() and all(re.search(g["to"], a, re.I) for a in who) and re.search(g["subject"], subject, re.I)
                             and not re.search(g["never_subject"], subject, re.I) and not re.search(g["never_body"], body, re.I))
        if ok:
            return g["id"]
    return ""


def _told(item) -> dict:
    """What a mail's log line keeps for mailcheck.py to know the same mail by at the place that sends it."""
    m = item.get("mail") or item.get("draft") or {}
    return {"to": sorted(str(a).lower() for k in ("to", "cc", "bcc") for a in m.get(k) or []), "subject": _flat(m.get("subject")),
            "body": _flat(_body(m.get("body_html")))[:4000], "files": sorted(n for part in _carried(item) for n in part)} if m else {}


def record(payload, items, verdict, why):
    """One line per verdict in mailgate.jsonl; a log that cannot be written never turns a refusal into a send."""
    items = [] if os.environ.get("TENTHLEGION_UNKEPT") else items          # an incognito chat: the verdict, not the mail
    row = {"at": datetime.now(localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S"), "verdict": verdict, "why": str(why)[:300],
           "job": os.environ.get("DISPATCH_JOB") or "", "session": str(payload.get("session_id") or "")[:8],
           "mails": [{"rcpt": str(i.get("rcpt"))[:120], "digest": i.get("digest"), "label": i.get("label"),
                      **_told(i)} for i in items]}
    try:
        with open(_state_dir() / "mailgate.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"tenthlegion mailmode: verdict not recorded: {e!r}", file=sys.stderr)


def matched(mails, orders, rows, task="", names=()) -> str:
    """Rule 3e: "" when each of MAILS is one that ORDERS of his ask for, else the deny reason; Unsure when unclear."""
    import mailmatch
    asked = []
    for i in mails:
        m = _mail_of(i)
        if not m:
            raise Unsure("mail")
        whole, own = _text(m.get("body_html")), _body(m.get("body_html"))
        asked.append({"to": [str(a) for a in m.get("to") or []], "cc": [str(a) for k in ("cc", "bcc") for a in m.get(k) or []],
                      "subject": str(m.get("subject") or ""), "body": own, "answers": whole[len(own):].strip(),
                      "to_sender": str(i["rcpt"]).startswith("mail-draft:") and str(m.get("subject") or "").lower().startswith("re:")
                      and to_sender(i["rcpt"].split(":", 1)[1]),
                      "files": [n for part in _carried(i) for n in part]})
    ok, why = mailmatch.match(asked, orders, rows, task, names)
    if ok is None:
        raise Unsure("match")
    return "" if ok else i18n.t("prompts.mailmode.refuse_other", words=" / ".join(o[1] for o in orders)[-120:], why=why)


def unsure(why) -> str:
    return i18n.t("prompts.mailmode.refuse_unsure", why=i18n.t("server.mailmode.why_" + why))


def hold(payload: dict, items: list, now=None) -> str | None:
    """Rule 3: the deny reason for a mail send without a basis, else None."""
    mails = [i for i in items if str(i.get("rcpt") or "").startswith("mail")]
    if not mails:
        return None
    try:
        why, basis = judge(payload, mails, time.time() if now is None else now)
    except Unsure as e:
        why, basis = unsure(str(e)), ""
    if why:
        record(payload, mails, "deny", why)
        return why
    mails[0]["basis"] = basis                   # logged by sendguard.pre once the ledger lets it out too
    return None


def judge(payload, mails, now) -> tuple:
    """(deny reason, "") or ("", the basis)."""
    blind = next((i["unclear"] for i in mails if i.get("unclear")), "")
    if blind:
        return i18n.t("prompts.mailmode.refuse_unclear", why=blind), ""
    job, duty = os.environ.get("DISPATCH_JOB"), os.environ.get("TENTHLEGION_WECHAT_DUTY")
    if job:
        return _judge_job(_job(job), mails, now)
    if duty:
        return _judge_duty(duty, mails, now)
    conv = _conversation(payload.get("session_id"))
    if not conv:
        return i18n.t("prompts.mailmode.refuse_none", where=i18n.t("server.mailmode.no_chat")), ""
    rows, bad = talk()
    talks = standing(now, window=ORDER_S, rows=rows)
    own, new = talks.get(conv), max(talks.values(), key=lambda v: v["at"], default=None)
    held = next((v for v in (own, new) if v and v["mode"] == "draft" and (v is own or not v["go"])), None)     # another chat's words never lift this one's hold
    held = held or _held_elsewhere(own, talks)
    out, names = limits(mails, _near(rows, conv, own["orders"]), own["orders"]) if own and own.get("orders") else ("", {})
    if (held or not own or own["go"]) and released(mails, list(talks.values())):
        out = out or (matched(mails, own["orders"], rows, names=names) if names else "")
        return out, "" if out else "released: " + next(v["words"] for v in talks.values() if v["go"])[:80]
    if held and held["go"]:
        if not all(_mail_of(i) and seen(_mail_of(i), held["go"], changed=True) for i in mails):
            return i18n.t("prompts.mailmode.refuse_unseen", words=held["words"][:80]), ""
        held = None
    if held:
        return i18n.t("prompts.mailmode.refuse", said=i18n.t("prompts.mailmode.said_now", words=held["words"][:80])), ""
    if not own or not (own["mode"] == "send" or own["go"]):
        return i18n.t("prompts.mailmode.refuse_none", where=i18n.t("server.mailmode.this_chat")), ""
    if any(t >= own["at"] for t in bad):        # a line after his order cannot be read: it may be his "stop"
        raise Unsure("chat")
    other = out or matched(mails, own["orders"], rows, names=names)
    return (other, "") if other else ("", "his words: " + own["words"][:80])


def _judge_job(job, mails, now) -> tuple:
    rows, bad = talk(every=True)
    got = job_order(job, rows)
    talks = standing(now, window=SHOWN_S, rows=rows)
    conv = str((job.get("origin") or {}).get("chat_id") or "")
    later = talks.get(conv if conv.startswith("c_") else "home") if conv else None
    if later and later["mode"] == "draft" and not later["go"] and got["mode"] == "send" and later["at"] > max(got["at"], _texts(job)[-1][0]):
        got = {**later, "quoted": ""}
    if got["mode"] == "send":
        if any(t >= got["at"] for t in bad):
            raise Unsure("chat")
        g = grant(job, mails, now)
        if g:
            return "", "grant: " + g
        out, names = limits(mails, got["said"], got["orders"])
        other = out or matched(mails, got["orders"], rows, got["task"], names)
        return (other, "") if other else ("", "his words: " + got["words"][:80])
    if released(mails, list(talks.values())):
        for c, v in talks.items():
            out, names = limits(mails, _near(rows, c, v["orders"]), v["orders"]) if v["go"] else ("", {})
            out = out or (matched(mails, v["orders"], rows, names=names) if names else "")
            if out:
                return out, ""
        return "", "released: " + next(v["words"] for v in talks.values() if v["go"])[:80]
    if got["mode"] == "draft":
        said = i18n.t("prompts.mailmode.said_dispatch") + got["words"][:80] + i18n.t("prompts.mailmode.close_quote")
        return i18n.t("prompts.mailmode.refuse", said=said), ""
    g = grant(job, mails, now)
    if g:
        return "", "grant: " + g
    where = i18n.t("server.mailmode.unproven", words=got["quoted"][:60]) if got["quoted"] else i18n.t("server.mailmode.this_job")
    return i18n.t("prompts.mailmode.refuse_none", where=where), ""


def _judge_duty(duty, mails, now) -> tuple:
    """Rule 3c: a step he handed to AI Legion, its words read again in the chat log."""
    import pending
    try:
        item = pending.load(_state_dir(), duty) if re.fullmatch(r"[\w-]+", duty) else {}
        job = _job(item["job"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Unsure("job") from None
    rows = talk(every=True)[0]
    his = [(at, text) for at, role, text, _ in rows if role == "user"]
    if item.get("status") == "doing" and item.get("kind") == "authorized":
        for w in set(item.get("his_words") or []) & set(pending.authorized(item, job)):
            said = _spoken(w, now, his)
            o = order(said[1]) if said else ""
            if o == "send" or (o == "go" and MAIL.search(str(item.get("step")) + w)):
                conv = next((c for t, role, _, c in rows if t == said[0] and role == "user"), "home")
                orders = [(said[0], said[1].strip(), conv)]
                out, names = limits(mails, _near(rows, conv, orders), orders)
                other = out or matched(mails, orders, rows, str(item.get("step")), names)
                return (other, "") if other else ("", "his words: " + w[:80])
    return i18n.t("prompts.mailmode.refuse_none", where=i18n.t("server.mailmode.this_job")), ""


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        print(f"{mode(arg) or '-'}\t{arg}")
