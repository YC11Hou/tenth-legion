# SPDX-License-Identifier: MIT
"""Inbox watch: new SMS / iMessage and mail that carry a deadline or ask the user to act reach the chat within a minute or two.

The hourly heartbeat alone is too slow for a message with a deadline.

1. Sources, read-only, every POLL_S: ~/Library/Messages/chat.db (SMS + iMessage, by ROWID watermark) and Mail.app's
 Envelope Index (inbox + junk of every account, by ROWID watermark; the same index skills/daily-check/mail_recent.py
 reads, opened read-only). Watermarks live in STATE_FILE, so a restart neither re-reports nor skips anything.
2. Rules first (no model): verification codes, marketing, our own self-notifications and newsletter-looking mail are
 skipped (never an account security alert: unusual sign-in, password changed); the same sender + subject again
 within an hour (a forwarded copy) is skipped as one; everything else is judged by one small no-tool `claude -p` call (router-sized), which returns push or not,
 a one-line point, the deadline (its own zone) and a next step. Deadlines are shown in both zones by core.localtz.
3. A candidate is written to the pending queue before it is judged (crash-safe). When the model cannot be reached
 (network), an item with a strong rule hit (background check / written test / interview / deadline ...) is still pushed at once from the rules alone;
 the rest wait in the queue and are judged and pushed as soon as the API answers (probe every POLL_S, a real call at
 least every RETRY_REAL_S). Channel sends are tracked per channel: one that failed is retried, one that took it is
 never sent again.
4. Mail whose content sits in an image or attachment (e.g. a results notice, the
 body only one image001.png, pushed as "body empty, please open the original" and "needs your action"):
 before the judge, its images / voice attachments are read into text by skills/daily-check/media.py, the same way
 mail_recent.py --body does (mail_media), and the judge decides from that. A notice with nothing for him to do
 (`action` false) is pushed as one short line "notice, no action needed", never "needs your action" or "open the original".
5. Our own operations (a job changes a password at the user's request and the vendor sends a notice): before an
 account notice (password changed, new sign-in / device, code, account information updated) is judged, it is held
 against the dispatched jobs running or ended within OWN_WINDOW_H and the chat in that window (own_action). Same
 account (an address / number the notice names) + same provider + an action of that kind + the time -> not pushed,
 one note in the session and in the heartbeat note. No match -> pushed as suspicious, with what we already checked
 and the one thing only the user can say, never "go and check yourself".
   In this order: an IP the notice names that core/egress.py has
 seen as this Mac's egress -> ours; an IP that is neither ours nor in any job's record -> a stranger, pushed; else the
 job's own tool calls (transcript + subagents, timestamped inside the window; the job log when there is none) that
 name the provider -> ours, without needing the account; the job's brief / the chat still need account + provider.
6. A push carries the conclusion and what he must do, never the original: only a sentence he has to read word for word
 (a deadline clause) is quoted, and only when it stands verbatim in the message; without the model, the sentences
 the rules hit are quoted instead of the whole text.
8. Job events on a trip: while a travel window is in force the judge is
 told the rule (dispatch/tripjob.py note), and compose backstops it in code: a recruiting interview / test whose
 date falls inside the window (tripjob.refuse over the text, the point and the deadline) is pushed as one
 conclusion line "on a trip, not attending or replying to this one (deferred, not given up)" with no "needs you", no decision deadline and no
 choice for him, also when the judge is unreachable; a notice with nothing to do and one dated after the trip pass.
 The session time is written in its own zone and in the user's local zone (e.g. the source-zone time followed by the local-zone time in parentheses),
 in the point and, for the rules-only push, as the session taken from the date inside the window after arrival.
7. De-duplication: every message key (chat.db guid / mail ROWID) is judged once (SEEN, kept KEEP_DAYS); the heartbeat's
 daily-check gets heartbeat_note: the items already pushed or still queued here, which it must not report again.
9. Echo of a matter in hand: once a message is judged, dispatch/echo.py
 matches it (case number, sender address, a reply's subject) against the recent dispatched work of exactly one
 project; a match is handed to that project's latest matched job,
 its superseded held steps are dropped (pending rule 22) and the push carries one line naming who took it
 (a message not pushed gets that line alone). A duplicate that matches is queued as not-to-push, so it is still
 handed over. No match, or several projects: behaviour unchanged.
10. The whole body, once per mail (a recruiter's invite: the text/plain part was only "New interview", the HTML
 beside it had and the link; both mailbox copies were pushed as "Could not read the specific interview time"): mail_text takes
 the part that says the most (mail_recent.best_text); a body Mail.app has not downloaded is read from the other
 mailbox's copy, else from Outlook itself through the mail MCP (outlook_text), else waited for (BODY_WAIT_S) and then
 pushed saying it was not read. Copies in two mailboxes share Mail's global message id and are one message; a second
 mail naming the same time and link within the hour adds nothing, the same subject with another time is a change.
 The event's own time and link are read from the text in code (event_of) and always stand in the push.
11. Already agreed (core/talks.py): when his own WeChat words settle that very time, the judge is told, the push says so
 and is a notice, unless the mail asks for something besides attending, confirming or replying.
12. Agreed beforehand (core/awaited.py; an awaited letter of intent was once pushed as "a notice, nothing to do" while the
 memory said to give him his three questions the moment it came): the judge gets what is agreed for an arrival (memory,
 ledger) with every message; a hit is always pushed, with the agreed wording itself in the same push, and what is left to
 do goes to the main session at once. A result he waits for (offer, letter of intent, contract) is never titled "nothing
 to do", hit or not, unless he has closed that company for good. Any other notice stays as it was.

Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:      # `python3 tenthlegion/core/inboxwatch.py...` runs the package copy
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import core.inboxwatch
    sys.exit(core.inboxwatch.main())

import ipaddress
import json
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import date, datetime

from . import awaited, backlog, deploy, egress, i18n, localtz, outlet, owner, talks
from .home import desk
import ai  # noqa: E402
import tripjob  # noqa: E402 
from .config import STATE_DIR, WORKSPACE, log, read_json, write_json

STATE_FILE = STATE_DIR / "inbox_watch.json"
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
POLL_S = 30
RETRY_REAL_S = 300          # a real model call is tried this often even while the probe says the API is down
MODEL = "sonnet"            # same class as the router's classifier (core/router.py ROUTER_MODEL)
TIMEOUT_S = 90
KEEP_DAYS = 7
MAX_AGE_H = 48              # catching up after a long stop: older arrivals are left to the heartbeat
MAX_TRIES = 3               # non-network judge failures before an item is left to the heartbeat
MAIL_BATCH = 40
BODY_WAIT_S = 180           # a mail whose body is not on this Mac yet is retried this long, then pushed as unread
BODY_MAX = 4000             # characters of a mail body kept and judged
_LOCK = threading.RLock()

def _chars(key):
    """The characters of a punctuation-class pattern key over every language pack."""
    return "".join(dict.fromkeys("".join(i18n.table(c).get(key) or "" for c in i18n.LANGS)))


OTP = re.compile(i18n.pattern("patterns.inboxwatch.otp"), re.I)
PROMO = re.compile(i18n.pattern("patterns.inboxwatch.promo"), re.I)
MAIL_NOISE = re.compile(r"no-?reply@(?!.*(zhaopin|mokahr|hotjob|beisen|51job|liepin|nowcoder|feishu|dayee|workday|"
                        r"greenhouse|lever|smartrecruiters|myworkday|successfactors|taleo|icims))|newsletter|marketing|"
                        r"promo|news@|digest@|notifications@github|@medium\.com|@linkedin\.com|@substack", re.I)
SECURITY = re.compile(i18n.pattern("patterns.inboxwatch.security"), re.I)
DUP_S = 3600                         # the same sender + subject again within an hour (a forwarded copy) is one message
STRONG = re.compile(i18n.pattern("patterns.inboxwatch.strong"), re.I)

SYSTEM = (i18n.t("prompts.inboxwatch.system"))
SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["push", "action", "point", "deadline_phrase", "deadline_iso", "deadline_zone", "next_step",
                       "quote", "event_iso", "link", "major", "awaited"],
          "properties": {"push": {"type": "boolean"}, "action": {"type": "boolean"}, "point": {"type": "string"},
                         "deadline_phrase": {"type": "string"}, "deadline_iso": {"type": "string"},
                         "deadline_zone": {"type": "string"}, "next_step": {"type": "string"},
                         "quote": {"type": "string"}, "event_iso": {"type": "string"}, "link": {"type": "string"},
                         "major": {"type": "boolean"},
                         "awaited": {"type": "array", "items": {
                             "type": "object", "additionalProperties": False, "required": ["id", "lines", "do"],
                             "properties": {"id": {"type": "string"}, "do": {"type": "string"},
                                            "lines": {"type": "array", "items": {"type": "integer"}}}}}}}
_STOPS = _chars("patterns.inboxwatch.stops")
PUNT = re.compile(rf"[^{_STOPS};]*(" + i18n.pattern("patterns.inboxwatch.punt") + rf")[^{_STOPS};]*[{_STOPS};]?", re.I)
SELFCHECK = re.compile(rf"[^{_STOPS};]*(" + i18n.pattern("patterns.inboxwatch.selfcheck") + rf")[^{_STOPS};]*[{_STOPS};]?",
                       re.I)
EVENT = re.compile(i18n.pattern("patterns.inboxwatch.event"), re.I)          # what an event's own time is the time of
BEFORE = re.compile(r"^\W{0,3}(?:" + i18n.pattern("patterns.inboxwatch.before") + r")", re.I)      # that clock is a deadline
MOVED = re.compile(i18n.pattern("patterns.inboxwatch.moved"), re.I)
ATTEND = re.compile(i18n.pattern("patterns.inboxwatch.attend"), re.I)        # a next step his agreement already covers
URL = re.compile(r"https?://[^\s<>\"'\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]+")
MEETING = re.compile(r"vc\.feishu|larksuite|meeting\.tencent|voovmeeting|zoom\.us|teams\.(?:microsoft|live)|meet\.google|"
                     r"dingtalk|webex", re.I)
OWN_WINDOW_H = 2                     # jobs ended / chat this long before an account notice can explain it
CHAT_LOG = STATE_DIR / "web" / "chat.jsonl"
NOTICE_KIND = (("password", re.compile(i18n.pattern("patterns.inboxwatch.password"), re.I)),
               ("signin", re.compile(i18n.pattern("patterns.inboxwatch.signin_notice"), re.I)),
               ("code", OTP))
KIND_ACT = {"password": re.compile(i18n.pattern("patterns.inboxwatch.password"), re.I),
            "signin": re.compile(i18n.pattern("patterns.inboxwatch.signin_act"), re.I),
            "code": re.compile(i18n.pattern("patterns.inboxwatch.code_act"), re.I),
            "update": re.compile(i18n.pattern("patterns.inboxwatch.update_act"), re.I)}
KIND_CN = {k: i18n.t("server.inboxwatch.kind_" + k) for k in ("password", "signin", "code", "update")}
_ALIAS = {k: tuple(i18n.pattern("patterns.inboxwatch.alias_" + k).split("|")) for k in ("apple", "microsoft", "google", "aliyun")}
PROVIDER = {"apple": ("apple", *_ALIAS["apple"], "icloud"), "microsoft": ("microsoft", *_ALIAS["microsoft"], "outlook", "hotmail", "live.com"),
            "google": ("google", *_ALIAS["google"], "gmail"), "live": ("microsoft", "outlook"), "outlook": ("microsoft", "outlook"),
            "alibabacloud": ("alibabacloud", "alibaba cloud", "aliyun", *_ALIAS["aliyun"]),
            "aliyun": ("alibabacloud", "alibaba cloud", "aliyun", *_ALIAS["aliyun"])}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\d*])\+?\d[\d -]{6,}\d(?![\d*])")
LABELED = re.compile(r"(?:" + i18n.pattern("patterns.inboxwatch.labeled") + r")\s*[:" + _chars("patterns.inboxwatch.colon")
                     + r"]\s*([A-Za-z][\w.@-]{2,39})", re.I)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{1,4}(?![\w:])", re.I)
ANY_ACT = re.compile("|".join(r.pattern for r in KIND_ACT.values()), re.I)


def _bl(name):
    """A function of the unified network backlog when this build has it, else None."""
    return getattr(backlog, name, None) if hasattr(backlog, "add_item") else None


def bl_keep(it, error):
    """Register a message whose judge could not reach the API as an `inbox` item of the network backlog."""
    add = _bl("add_item")
    if not add:
        return
    try:
        getattr(backlog, "KINDS", {}).setdefault("inbox", i18n.t("server.backlog.kind.inbox"))
        add("inbox", it["key"], error=str(error)[:200], source=f"inboxwatch.{it['source']}",
            summary=f"{LABEL.get(it['source'], it['source'])} {it.get('sender', '')}: {(it.get('text') or '')[:50]}",
            at=it.get("arrived"))
        if _bl("mark_down"):
            backlog.mark_down(str(error)[:200], via="inbox-judge")
    except Exception:
        log.exception("inbox watch: network backlog registration failed")


def bl_done(key, how):
    if _bl("resolve"):
        try:
            backlog.resolve(key, how)
        except Exception:
            log.exception("inbox watch: network backlog resolve failed")


class NetDown(Exception):
    """The judge could not reach the API (network), as opposed to a bad answer."""


# ---------- sources ----------

def _decode_attributed(blob):
    """Plain text of an NSAttributedString typedstream (chat.db attributedBody, used when text is NULL)."""
    if not blob:
        return ""
    i = blob.find(b"NSString")
    if i < 0:
        return ""
    seg = blob[i + 8:]
    j = seg.find(b"\x2b")
    if j < 0:
        return ""
    seg = seg[j + 1:]
    n, start = seg[0], 1
    if n == 0x81:
        n, start = int.from_bytes(seg[1:3], "little"), 3
    elif n == 0x82:
        n, start = int.from_bytes(seg[1:5], "little"), 5
    return seg[start:start + n].decode("utf-8", "replace")


def chat_rows(after, db=None):
    """New incoming chat.db messages with ROWID > AFTER: (rowid, item dict). Read-only, live WAL included."""
    con = sqlite3.connect(f"file:{db or CHAT_DB}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute(
            "select m.ROWID, m.guid, m.date, coalesce(h.id,''), coalesce(m.service,''), m.text, m.attributedBody, "
            "m.is_from_me, coalesce(m.item_type,0) from message m left join handle h on h.ROWID = m.handle_id "
            "where m.ROWID > ? order by m.ROWID", (after,)).fetchall()
    finally:
        con.close()
    out = []
    for rid, guid, date, handle, service, text, attr, mine, kind in rows:
        text = text or _decode_attributed(attr)
        if mine or kind or not (text or "").strip():
            out.append((rid, None))
            continue
        out.append((rid, {"key": f"chat:{guid}", "source": "sms" if service == "SMS" else "imessage",
                          "sender": handle, "subject": "", "text": text.strip(),
                          "arrived": date / 1e9 + 978307200 if date and date > 1e12 else (date or 0) + 978307200}))
    return out


def chat_max(db=None):
    con = sqlite3.connect(f"file:{db or CHAT_DB}?mode=ro", uri=True, timeout=5)
    try:
        return con.execute("select max(ROWID) from message").fetchone()[0] or 0
    finally:
        con.close()


def _mail_mod():
    d = str(WORKSPACE / "skills" / "daily-check")
    if d not in sys.path:
        sys.path.insert(0, d)
    import mail_recent
    return mail_recent


def mail_max(index=None):
    mr = _mail_mod()
    path = index or mr.index_path()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        return con.execute("select max(ROWID) from messages").fetchone()[0] or 0
    finally:
        con.close()


def mail_rows(after, index=None):
    """New inbox / junk mail with ROWID > AFTER: (rowid, item dict); body read for candidates only (later)."""
    mr = _mail_mod()
    path = index or mr.index_path()
    if not path:
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        gid = "m.global_message_id" if "global_message_id" in {c[1] for c in con.execute("pragma table_info(messages)")} else "0"
        rows = con.execute(
            "select m.ROWID, m.date_received, mb.url, coalesce(a.address,''), coalesce(a.comment,''), "
            f"coalesce(s.subject,''), m.deleted, {gid} from messages m left join labels l on l.message_id = m.ROWID "
            "join mailboxes mb on mb.ROWID in (m.mailbox, l.mailbox_id) join subjects s on s.ROWID = m.subject "
            "left join addresses a on a.ROWID = m.sender where m.ROWID > ? order by m.ROWID limit ?",
            (after, MAIL_BATCH * 4)).fetchall()
    finally:
        con.close()
    names, best = mr.account_names(), {}
    for rid, ts, url, addr, comment, subject, deleted, same in rows:
        keep = not deleted and not mr.SKIP_BOX.search(url) and not mr.SENT_BOX.search(url) and \
            (mr.INBOX_BOX.search(url) or mr.JUNK_BOX.search(url))
        cur = best.get(rid)
        if keep and (cur is None or cur.get("junk")):       # an inbox copy wins over a junk one
            uuid = url.split("//", 1)[1].split("/", 1)[0]
            best[rid] = {"key": f"mail:{rid}", "source": "mail", "rowid": rid,
                         "sender": f"{comment} <{addr}>" if comment else addr, "address": addr, "subject": subject,
                         "text": "", "arrived": ts or 0, "account": names.get(uuid, uuid[:8]),
                         "junk": bool(mr.JUNK_BOX.search(url)), "gid": same or 0}
        else:
            best.setdefault(rid, None)
    return sorted(best.items())[:MAIL_BATCH]


def _mail_message(rid):
    """(parsed message,.emlx path) of one mail ROWID, or (None, None) when its file is not on disk."""
    import email
    import email.policy
    found = _mail_mod().locate([rid]).get(rid)
    if not found:
        return None, None
    raw = open(found, "rb").read()
    head, _, rest = raw.partition(b"\n")
    return email.message_from_bytes(rest[:int(head.strip())], policy=email.policy.default), found


def mail_text(rid, limit=BODY_MAX):
    """Plain text of one mail from its local.emlx (attachments are read later by mail_media)."""
    try:
        msg, _ = _mail_message(rid)
        text = _mail_mod().best_text(msg) if msg is not None else ""
    except Exception:
        return ""
    return re.sub(r"\s+", " ", text).strip()[:limit]


def mail_whole(rid):
    """True when this Mac holds the mail's body (a short one is then really short, not a stub)."""
    try:
        msg, _ = _mail_message(rid)
        return msg is not None and not _mail_mod().missing_body(msg)
    except Exception:
        return False


def outlook_text(item, limit=BODY_MAX, timeout=60):
    """The same mail's body from Outlook through the mail MCP ("" when Outlook does not hold it); raises when unreadable."""
    import draftcheck
    mail = draftcheck.Mail()
    cut = threading.Timer(timeout, lambda: mail.p.kill())       # its reads block: a hung server must not stop the watch
    cut.daemon = True
    cut.start()
    try:
        for m in mail.call("mail_find_messages", top=25).get("messages") or []:
            got = datetime.fromisoformat(str(m.get("received") or "1970-01-01T00:00:00Z").replace("Z", "+00:00")).timestamp()
            if (m.get("subject") or "").strip() == (item.get("subject") or "").strip() and abs(got - item["arrived"]) < 900:
                doc = mail.call("mail_get_message", message_id=m["id"]).get("body_html") or ""
                return re.sub(r"\s+", " ", _mail_mod().html_text(doc)).strip()[:limit]
        return ""
    finally:
        cut.cancel()
        mail.close()


def mail_media(rid):
    """Images / voice attachments of one mail read into text lines through media.py, exactly as mail_recent --body
 does (same selection, same md5 cache); raises NetDown when a reading failed for the network, so it is retried."""
    mr = _mail_mod()
    msg, found = _mail_message(rid)
    if msg is None:
        return []
    items = mr.attachments(msg, found, rid)
    if not items:
        return []
    lines, cost = mr.describe_attachments(items)
    failed = [x for x in lines if re.search(i18n.pattern("patterns.inboxwatch.unparsed"), x)]
    if failed and any(backlog.NET.search(x) for x in failed):
        raise NetDown(failed[0][:200])
    log.info("inbox watch: mail %s attachments read (%d lines, $%.3f)", rid, len(lines), cost)
    return [x.strip() for x in lines]


# ---------- rules and judge ----------

def rule(item, ignore=()):
    """'skip:<why>' | 'strong' | 'judge' for one new message, before any model call."""
    who, text = (item.get("sender") or "").lower(), f"{item.get('subject', '')}\n{item.get('text', '')}"
    if any(x and x.lower() in who for x in ignore):
        return "skip:self"
    if item["source"] == "mail" and SECURITY.search(item.get("subject") or ""):
        return "judge"                   # account security alerts are never filtered as newsletters; the model checks them
    if OTP.search(text) and not event_of(item):         # an interview's meeting passcode is no login code
        return "skip:otp"
    strong = bool(STRONG.search(text))
    if item["source"] == "mail" and MAIL_NOISE.search(who) and not strong:
        return "skip:newsletter"
    if PROMO.search(text) and not strong:
        return "skip:promo"
    return "strong" if strong else "judge"


def zone_of(item):
    s = item.get("sender") or ""
    cn = re.match(r"^(\+?86|106|10086|10010|10000|95\d{3})", s) or re.search(i18n.pattern("patterns.inboxwatch.han"), item.get("text") or "")
    return "Asia/Shanghai" if cn else localtz.name()


# ---------- our own operations ----------

def notice_kind(item):
    """'password' | 'signin' | 'code' | 'update' for an account security notice, else None."""
    text = f"{item.get('subject', '')}\n{item.get('text', '')}"
    if not SECURITY.search(text) and not (OTP.search(text) and KIND_ACT["signin"].search(text)):
        return None
    return next((k for k, rx in NOTICE_KIND if rx.search(text)), "update")


def account_ids(item):
    """Addresses / numbers the notice names as the account (the sender's own address excluded)."""
    text = f"{item.get('subject', '')}\n{item.get('text', '')}\n" + "\n".join(item.get("media") or [])
    own = (item.get("address") or "").lower()
    ids = {e.lower().rstrip(".") for e in EMAIL.findall(text)} - {own}
    ids |= {re.sub(r"[ -]", "", p) for p in PHONE.findall(text) if len(re.sub(r"\D", "", p)) >= 8}
    ids |= {m.rstrip(".") for m in LABELED.findall(text) if "@" not in m and m.lower() != own}
    return sorted(i for i in ids if not re.search(r"no-?reply|support|appleid@|security@", i))


def provider_words(item):
    """Names a job or chat would use for the notice's provider (apple -> apple / the Chinese name for Apple / icloud)."""
    addr = (item.get("address") or "").lower() or (EMAIL.findall(item.get("sender") or "") or [""])[0].lower()
    labels = addr.split("@", 1)[1].split(".")[:-1] if "@" in addr else []
    root = labels[-1] if labels else ""
    words = set(PROVIDER.get(root, (root,) if len(root) > 2 else ()))
    tag = re.match(i18n.pattern("patterns.inboxwatch.sms_tag"), item.get("text") or "")
    if tag:
        words.add(tag.group(1).lower())
    words |= {w for k, v in PROVIDER.items() if k in (item.get("sender") or "").lower() for w in v}
    return sorted(words)


def notice_ips(item):
    """Public IPs the notice names as where the sign-in / call came from."""
    text = f"{item.get('subject', '')}\n{item.get('text', '')}\n" + "\n".join(item.get("media") or [])
    out = []
    for raw in IPV4.findall(text) + IPV6.findall(text):
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if ip.is_global and str(ip) not in out:
            out.append(str(ip))
    return out


def _stamp(iso):
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=localtz.STORE).timestamp() if iso else None
    except ValueError:
        return None


def _calls(lines, lo, hi, stamped):
    """Tool-call inputs and assistant text of transcript / stream-json LINES (inside LO..HI when STAMPED)."""
    out = []
    for line in lines:
        if '"assistant"' not in line or ('"tool_use"' not in line and '"text"' not in line):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if stamped:
            try:
                t = datetime.fromisoformat(str(r.get("timestamp", "")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if not lo <= t <= hi:
                continue
        for c in ((r.get("message") or {}).get("content") or []) if isinstance(r, dict) else []:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                out.append(f"{c.get('name')} {json.dumps(c.get('input'), ensure_ascii=False)}")
            elif isinstance(c, dict) and c.get("type") == "text":
                out.append(c.get("text") or "")
    return out


def _tail_lines(path, limit=16_000_000):
    with open(path, "rb") as fh:
        fh.seek(max(0, path.stat().st_size - limit))
        return fh.read().decode("utf-8", "replace").splitlines()


def _job_activity(job, lo, hi):
    """What the job's agent itself did between LO and HI: its tool calls and words, from the Claude Code transcript and
 its subagents' (timestamped); the job's stream-json log when there is no transcript."""
    import dispatch
    import terminal
    out = []
    if job.get("cwd") and job.get("session"):
        main = terminal.transcript_path(job["cwd"], job["session"])
        files = [main] + sorted((main.with_suffix("") / "subagents").glob("*.jsonl"))
        for f in files:
            try:
                if f.exists() and f.stat().st_mtime >= lo:
                    out += _calls(_tail_lines(f), lo, hi, True)
            except OSError:
                continue
        if any(f.exists() for f in files):
            return "\n".join(out)
    log_file = dispatch.STATE / f"{job['id']}.log"
    try:
        return "\n".join(_calls(_tail_lines(log_file, 4_000_000), lo, hi, False)) if log_file.exists() else ""
    except OSError:
        return ""


def _job_records(arrived, now):
    """(ref, brief, activity) of every dispatched job live at ARRIVED or ended within OWN_WINDOW_H before it: brief =
 prompt / result / follow-ups, activity = its own tool calls in that window."""
    import dispatch
    cut = arrived - OWN_WINDOW_H * 3600
    for j in dispatch.recent_jobs((time.time() - cut) / 3600 + 1):
        start, end = _stamp(j.get("created")), _stamp(j.get("finished"))
        if start is None or start > arrived + 120:
            continue
        if end is None and j.get("status") not in ("running", "queued", "held", "paused", "waiting"):
            continue
        if end is not None and end < cut:
            continue
        text = "\n".join([j.get("project") or "", j.get("cwd") or "", j.get("prompt") or "", j.get("result") or "",
                          j.get("progress") or ""] + [f.get("text") or "" for f in j.get("followups") or []])
        yield (i18n.t("server.inboxwatch.job_ref", id=j['id'], project=j.get('project'), seq=j.get('seq', '')), text,
               _job_activity(j, cut, arrived + 120))


def _chat_record(arrived, path=None):
    """('chat', text) of the chat in the OWN_WINDOW_H before ARRIVED (both sides), or None."""
    path = Path(path or CHAT_LOG)
    if not path.exists():
        return None
    with open(path, "rb") as fh:
        fh.seek(max(0, path.stat().st_size - 4_000_000))
        raw = fh.read().decode("utf-8", "replace").splitlines()
    lo, hi, out = arrived - OWN_WINDOW_H * 3600, arrived + 120, []
    for line in raw:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = _stamp(r.get("ts"))
        if t is not None and lo <= t <= hi and r.get("text"):
            out.append(r["text"])
    return (i18n.t("server.inboxwatch.chat_ref"), "\n".join(out)) if out else None


def _shown(ids, fallback):
    """The account id to show: a named one (letters) before a bare number the phone pattern caught."""
    return next((i for i in ids if re.search(r"[A-Za-z]", i)), ids[0] if ids else fallback)


def own_action(item, kind=None, now=None, chat_log=None, egress_file=None):
    """The job / chat of ours that explains this account notice: {'ref', 'kind', 'account'}, or None. In order: an IP
 the notice names is this Mac's egress -> ours; a named IP neither ours nor in any job's record -> not ours; a job's
 own tool calls in the window name the provider -> ours; the job's brief or the chat name the same account and
 provider with an action of that kind -> ours. A notice naming no account is explained only by tool calls."""
    kind = kind or notice_kind(item)
    if not kind:
        return None
    ids, words, ips = account_ids(item), provider_words(item), notice_ips(item)
    mine = next((ip for ip in ips if egress.ours(ip, item["arrived"], egress_file)), None)
    if mine:
        return {"ref": i18n.t("server.inboxwatch.egress_ref", mine=mine), "kind": kind, "account": _shown(ids, mine)}
    if not words:
        return None
    records = [(ref, brief, act) for ref, brief, act in _job_records(item["arrived"], now or time.time())]
    chat = _chat_record(item["arrived"], chat_log)
    if chat:
        records.append((chat[0], chat[1], ""))
    if ips and not any(ip in f"{brief}\n{act}" for ip in ips for _, brief, act in records):
        return None
    for ref, brief, act in records:
        low = act.lower()
        acc = next((i for i in ids if i.lower() in low), None)
        if act and any(w in low for w in words) and ANY_ACT.search(act):
            return {"ref": ref, "kind": kind, "account": acc or _shown(ids, i18n.t("server.inboxwatch.no_account"))}
    for ref, brief, act in records:
        text = f"{brief}\n{act}"
        low = text.lower()
        acc = next((i for i in ids if i.lower() in low), None)
        if acc and any(w in low for w in words) and KIND_ACT[kind].search(text):
            return {"ref": ref, "kind": kind, "account": acc}
    return None


def quoted(item, quote):
    """QUOTE when it stands verbatim in the message (whitespace aside), else ''."""
    norm = lambda x: re.sub(r"\s+", "", x or "")
    q = (quote or "").strip().strip(_chars("patterns.inboxwatch.quotes") + "\"“”")
    hay = norm(f"{item.get('subject', '')}{item.get('text', '')}{''.join(item.get('media') or [])}")
    return q if q and len(q) <= 200 and norm(q) in hay else ""


def rule_lines(item, n=2):
    """Without the model: the sentences the strong rules hit, verbatim, instead of the whole message."""
    parts = re.split(r"(?<=[" + _chars("patterns.inboxwatch.sent_end") + r"!?;])\s*|\n+", item.get("text") or "")
    hits = [p.strip() for p in parts if p.strip() and STRONG.search(p)]
    return [h[:120] + ("…" if len(h) > 120 else "") for h in hits[:n]]


def judge(item, cfg):
    """One small claude -p call; returns the schema dict, raises NetDown when the API is unreachable."""
    arrived = datetime.fromtimestamp(item["arrived"], localtz.resolve(zone_of(item)))
    request = (f"Arrival: {arrived:%Y-%m-%d %H:%M} ({zone_of(item)}, {i18n.t('prompts.inboxwatch.week_prefix') + localtz.weekday(arrived)})\n"
               f"Channel: {item['source']}\nFrom: {item.get('sender', '')}\nSubject: {item.get('subject', '')}\n"
               f"Text:\n{(item.get('text') or '')[:BODY_MAX]}")
    if item.get("media"):
        request += "\nAttachments (already read into text for you):\n" + "\n".join(item["media"])[:3000]
    if item.get("unread"):
        request += i18n.t("prompts.inboxwatch.unread")
    if item.get("agreed"):
        request += i18n.t("prompts.inboxwatch.agreed", said=item["agreed"]["text"])
    trip = tripjob.note()
    if trip:                    #: never put a trip interview / test to the user as a choice
        request += ("\n" + trip + i18n.t("prompts.inboxwatch.trip_rule"))
    request += awaited.brief(item.get("standing"))
    if item.get("security"):
        request += ("\nChecked by the system: no AI Legion job running or ended in the last 2 h and no chat in that window "
                    "touched this account, so it was not AI Legion's own operation.")
    cmd =[ai.bin("judge", cfg["claude_bin"]), "-p", request, "--effort", "medium", "--model", (cfg.get("inbox_watch") or {}).get("model", MODEL),
           "--tools", "", "--strict-mcp-config", "--system-prompt", owner.fill(SYSTEM), "--no-session-persistence",
           "--disable-slash-commands", "--output-format", "json", "--json-schema", json.dumps(SCHEMA)]
    from .claude import claude_env
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    try:
        r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise NetDown("judge timed out")
    raw = (r.stdout or "").strip()
    try:
        data = json.loads(raw.splitlines()[-1])
    except (ValueError, IndexError):
        blob = raw + (r.stderr or "")
        if backlog.NET.search(blob):
            raise NetDown(blob[:200])
        raise ValueError(f"judge output unreadable: {blob[:200]}")
    res = data.get("result") or ""
    if data.get("is_error") and (backlog.net_down(res) or backlog.NET.search(res)):
        raise NetDown(res[:200])
    out = data.get("structured_output")
    if out is None:
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    log.info("inbox watch judge %s push=%s cost=%s", item["key"], out.get("push"), data.get("total_cost_usd"))
    return out


def event_of(item, verdict=None):
    """{"iso", "zone", "link"} of the interview / test this message sets, its time standing in the message itself, or None."""
    if item.get("security") or not item.get("arrived"):
        return None
    v = verdict or {}
    zone = (v.get("deadline_zone") or "").strip() or "Asia/Shanghai"
    text = "\n".join([item.get("subject") or "", item.get("text") or "", *(item.get("media") or [])])
    try:
        base = datetime.fromtimestamp(item["arrived"], localtz.resolve(zone))
    except Exception:
        zone, base = "Asia/Shanghai", datetime.fromtimestamp(item["arrived"], localtz.resolve("Asia/Shanghai"))
    if not EVENT.search(text):
        return None
    ahead = [(t, at) for t, at in talks.spans(text, base) if t > base]
    said = (v.get("event_iso") or "").strip()[:16]
    when = next((t for t, _ in ahead if f"{t:%Y-%m-%d %H:%M}" == said), None) or next(
        (t for t, (lo, hi) in ahead if EVENT.search(text[max(0, lo - 30):hi]) and not BEFORE.search(text[hi:hi + 8])), None)
    if when is None:
        return None
    urls = URL.findall(text)
    link = next((u for u in urls if u == (v.get("link") or "").strip()), None) or next((u for u in urls if MEETING.search(u)), "")
    return {"iso": f"{when:%Y-%m-%d %H:%M}", "zone": zone, "link": link.rstrip(".,;)")}


def event_at(ev):
    return localtz.parse(ev["iso"], ev["zone"])


def event_when(ev):
    """The event's time in its own zone and on his clock, his written out also when both read the same (K-time-1)."""
    text, here = localtz.both(ev["iso"], ev["zone"]), localtz.to_local(event_at(ev))
    if localtz.cn() in text:
        return text
    return i18n.t("server.localtz.both", head=text, cn=localtz.cn(), md=localtz.md(here))


def settled_step(item, step):
    """STEP when it still stands once he has agreed to the time; "" when it only says attend / confirm / reply."""
    return "" if item.get("agreed") and ATTEND.search(step or "") else step


def event_lines(item, verdict):
    """The event's time (both zones), its link and, when he already agreed, his own words."""
    ev = event_of(item, verdict)
    lines = [i18n.t("server.inboxwatch.event", when=event_when(ev))] if ev else []
    if ev and ev["link"]:
        lines.append(i18n.t("server.inboxwatch.link", link=ev["link"]))
    if item.get("agreed"):
        at = localtz.to_local(datetime.fromtimestamp(item["agreed"]["at"], localtz.STORE))
        lines.append(i18n.t("server.inboxwatch.agreed", at=f"{localtz.md(at)} {localtz.abbr()}", text=item["agreed"]["text"]))
    if item.get("unread"):
        lines.append(i18n.t("server.inboxwatch.unread"))
    return lines


def deadline_line(v):
    iso, z = (v.get("deadline_iso") or "").strip(), (v.get("deadline_zone") or "").strip() or "Asia/Shanghai"
    phrase = (v.get("deadline_phrase") or "").strip()
    if not iso:
        return phrase
    try:
        both = localtz.both(iso, z)
    except Exception:
        return phrase or iso
    return f"{phrase} → {both}" if phrase else both


LABEL = {"sms": i18n.t("server.inboxwatch.label_sms"), "imessage": "iMessage", "mail": i18n.t("server.inboxwatch.label_mail")}
TRIP_LINE = i18n.t("server.inboxwatch.trip_line")
SLOT = re.compile(i18n.pattern("patterns.inboxwatch.slot"))


def two_zones(text, item, verdict=None):
    """Every outside date + time in TEXT written in its own zone and the user's, e.g. "<source zone> M/D(weekday) 19:00
 (shown in the user's local time too); the zone is the judge's deadline_zone, else the senders' default zone."""
    z = ((verdict or {}).get("deadline_zone") or "").strip() or "Asia/Shanghai"
    year = datetime.fromtimestamp(item["arrived"]).year

    def sub(m):
        try:
            return localtz.both(f"{m.group(1) or year}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {m.group(4):0>5}", z)
        except Exception:
            return m.group(0)
    return SLOT.sub(sub, text or "")
_CLAUSE = _chars("patterns.inboxwatch.clause_stops")
DECIDE = re.compile(rf"[^{_CLAUSE};,]*(" + i18n.pattern("patterns.inboxwatch.decide") + rf")[^{_CLAUSE};,]*[{_CLAUSE};,]?")


def trip_job(item, verdict=None):
    """The travel window a recruiting interview / test in this message falls in, else None. A notice with
 nothing to do (action false and no decision asked) and account alerts never count."""
    if item.get("security"):
        return None
    v = verdict or {}
    text = " ".join(str(x or "") for x in (item.get("subject"), item.get("text"), v.get("point"), v.get("next_step")))
    if v and v.get("action") is False and not tripjob.asks(text) and not DECIDE.search(str(v.get("point") or "")):
        return None
    return tripjob.refuse(text, (v.get("deadline_iso") or "").strip() or None,
                          (v.get("deadline_zone") or "").strip() or ("Asia/Shanghai" if v.get("deadline_iso") else None))


def awaited_lines(item):
    """What was agreed for this arrival, in the agreed wording, and what the main session has taken up."""
    out = []
    for h in item.get("hits") or []:
        if h["give"]:
            out += [i18n.t("server.inboxwatch.awaited", title=h["title"]), *h["give"]]
        if h.get("woke"):
            out.append(i18n.t("server.inboxwatch.awaited_do", do=h["do"]) if h["do"] else i18n.t("server.inboxwatch.awaited_on", title=h["title"]))
    return out


def compose(item, verdict=None):
    """The push, and under it what was agreed for this very arrival (rule 12)."""
    return "\n".join([_compose(item, verdict), *awaited_lines(item)])


def _compose(item, verdict=None):
    """The chat text for one pushed message: the conclusion, when (both zones), deadline, what he must do; never the
 original, only a sentence he must read word for word (verbatim in the message)."""
    arrived = datetime.fromtimestamp(item["arrived"], localtz.resolve(zone_of(item)))
    when = localtz.both(arrived.replace(tzinfo=None), zone_of(item)) if zone_of(item) != localtz.name() else \
        f"{localtz.cn()} {localtz.md(localtz.to_local(arrived))}"
    who = item.get("sender", "")
    tag = re.match(i18n.pattern("patterns.inboxwatch.sms_tag"), item.get("text") or "")
    if tag and item["source"] != "mail":
        who = i18n.t("server.inboxwatch.sms_who", tag=tag.group(1), who=who)
    trip = trip_job(item, verdict)
    clean = lambda x: SELFCHECK.sub("", PUNT.sub("", x or "")).strip()
    step = "" if item.get("security") else settled_step(item, clean((verdict or {}).get("next_step")))
    notice = not item.get("security") and (bool(verdict) and verdict.get("action") is False or bool(item.get("agreed")) and not step)
    result = bool(item.get("hits")) or awaited.major(item, verdict)
    title = i18n.t("server.inboxwatch.title_security") if item.get("security") else i18n.t("server.inboxwatch.title_trip") if trip else \
        i18n.t("server.inboxwatch.title_result") if notice and result else i18n.t("server.inboxwatch.title_notice") if notice else i18n.t("server.inboxwatch.title_action")
    head = i18n.t("server.inboxwatch.head", icon='⚠️' if item.get('security') else '📩', title=title, label=LABEL.get(item['source'], item['source']), who=who)
    if item["source"] == "mail":
        head += i18n.t("server.inboxwatch.mail_account", account=item.get('account', ''),
                       junk=i18n.t("server.inboxwatch.junk") if item.get('junk') else '')
    point = clean((verdict or {}).get("point"))
    if item.get("agreed"):
        point = DECIDE.sub("", point).strip(" ," + _chars("patterns.inboxwatch.trim"))
    if item.get("unread") and not item.get("media"):     # judged from the subject alone: nothing said about the body holds
        point = item.get("subject") or ""
    facts = event_lines(item, verdict)
    quote = quoted(item, (verdict or {}).get("quote"))
    if trip:                    #: one conclusion, never "you need to do this", a decision deadline or a choice for the user
        fact = two_zones(DECIDE.sub("", point).strip(" ," + _chars("patterns.inboxwatch.trim")), item, verdict) or item.get("subject") or i18n.t("server.inboxwatch.trip_fallback")
        lines = [head, i18n.t("server.inboxwatch.arrived", when=when), i18n.t("server.inboxwatch.trip_point", fact=fact, trip_line=TRIP_LINE)]
        if not SLOT.search(point):      # the rules-only push (or a point without the time): the session from the text
            year = datetime.fromtimestamp(item["arrived"]).year
            z = localtz.resolve(((verdict or {}).get("deadline_zone") or "").strip() or "Asia/Shanghai")
            def ahead(m):
                try:
                    d = date(int(m.group(1) or year), int(m.group(2)), int(m.group(3)))
                    at = datetime(d.year, d.month, d.day, *map(int, m.group(4).split(":")), tzinfo=z)
                except ValueError:
                    return False
                return at.timestamp() > item["arrived"] and bool(tripjob.window_of(d))
            m = next((m for m in SLOT.finditer(item.get("text") or "") if ahead(m)), None)
            if m:               # the session inside the window, after arrival: never a quoted reply header's stamp
                lines.insert(2, i18n.t("server.inboxwatch.session", slot=two_zones(m.group(0), item, verdict)))
        return "\n".join(lines)
    if notice:                  # a notice is one conclusion line, no next step and no original dump
        lines = [head, i18n.t("server.inboxwatch.point", point=point or item.get('subject', ''))] + facts
        if quote:
            lines.append(i18n.t("server.inboxwatch.quote", quote=quote))
        if result and step:
            lines.append(i18n.t("server.inboxwatch.next", step=step))
        return "\n".join(lines)
    lines = [head, i18n.t("server.inboxwatch.arrived", when=when)]
    if verdict:
        if point:
            lines.append(i18n.t("server.inboxwatch.point", point=point))
        lines += facts
        dl = deadline_line(verdict)
        if dl and (verdict.get("deadline_iso") or "").strip() != ((event_of(item, verdict) or {}).get("iso") or "-"):
            lines.append(i18n.t("server.inboxwatch.deadline", dl=dl))
        if quote:
            lines.append(i18n.t("server.inboxwatch.quote", quote=quote))
        if step:
            lines.append(i18n.t("server.inboxwatch.todo", step=step))
    else:
        hits = rule_lines(item)
        lines.append(i18n.t("server.inboxwatch.point", point=item.get('subject') or i18n.t("server.inboxwatch.no_model")))
        lines += facts + [i18n.t("server.inboxwatch.quote_rule", h=h) for h in hits]
    if item.get("security"):
        ips = i18n.t("server.inboxwatch.list_sep").join(notice_ips(item)[:2])
        lines.append(i18n.t("server.inboxwatch.checked", ip=i18n.t("server.inboxwatch.checked_ip", ips=ips) if ips else '',
                            hours=OWN_WINDOW_H, kind=KIND_CN.get(item['security'], '')))
        lines.append(i18n.t("server.inboxwatch.security_todo"))
    elif item.get("subject") and verdict:
        lines.append(i18n.t("server.inboxwatch.subject", subject=item['subject']))
    return "\n".join(lines)


# ---------- state ----------

def load(path=None):
    st = read_json(path or STATE_FILE, {})
    st.setdefault("seen", {})
    st.setdefault("pending", [])
    st.setdefault("pushed", [])
    st.setdefault("own", [])
    return st


def save(st, path=None):
    cut = time.time() - KEEP_DAYS * 86400
    st["seen"] = {k: v for k, v in st["seen"].items() if v.get("at", 0) >= cut}
    st["sigs"] = {k: v for k, v in st.get("sigs", {}).items() if v >= time.time() - DUP_S}
    st["sig_event"] = {k: v for k, v in st.get("sig_event", {}).items() if k in st["sigs"]}
    st["mails"] = {k: v for k, v in st.get("mails", {}).items() if v.get("at", 0) >= cut}
    st["pushed"] = [p for p in st["pushed"] if p.get("pushed_at", 0) >= cut][-300:]
    # kept by when we recorded it, not by the mail's age: a late or replayed mail judged ours must still reach the
    # heartbeat note, or the daily check reports it again (12/15: a 12/7 mail was dropped on the save that recorded it)
    st["own"] = [p for p in st.get("own", []) if p.get("at", p.get("arrived", 0)) >= cut][-100:]
    write_json(path or STATE_FILE, st, again=True)


def pending(path=None):
    """Messages kept until the model / channels can be reached (the network backlog of this module)."""
    with _LOCK:
        return list(load(path)["pending"])


def heartbeat_note(hours=36, path=None):
    """For the heartbeat's daily-check: what this watch already pushed or is about to, so it is not reported twice."""
    with _LOCK:
        st = load(path)
    cut = time.time() - hours * 3600
    rows = [(p, i18n.t("server.inboxwatch.how_pushed")) for p in st["pushed"] if p.get("arrived", 0) >= cut] + \
           [(p, i18n.t("server.inboxwatch.how_queued")) for p in st["pending"] if p.get("arrived", 0) >= cut] + \
           [(p, i18n.t("server.inboxwatch.how_own", own=p.get('own', ''))) for p in st.get("own", []) if p.get("arrived", 0) >= cut]
    if not rows:
        return ""
    out = [i18n.t("prompts.inboxwatch.heartbeat_head")]
    for p, how in rows:
        at = localtz.md(localtz.to_local(datetime.fromtimestamp(p["arrived"], localtz.STORE)))
        out.append(f"- {how} | {LABEL.get(p.get('source'), p.get('source'))} | {at} {localtz.abbr()} | "
                   f"{(p.get('sender') or '')[:40]} | {(p.get('subject') or p.get('text') or '')[:60]}")
    return "\n".join(out)


def catch_up(path=None, chat_db=None, mail_index=None):
    """Move both watermarks to the newest message without judging or pushing anything: before the watch is turned on again
 after a stop, so days of old mail are not pushed at once. Only while no watch runs (it holds its own copy per poll)."""
    with _LOCK:
        st = load(path)
        old = st.get("chat_rowid"), st.get("mail_rowid")
        st["chat_rowid"], st["mail_rowid"] = chat_max(chat_db), mail_max(mail_index)
        save(st, path)
    return old, (st["chat_rowid"], st["mail_rowid"])


# ---------- the watch ----------

class InboxWatch(threading.Thread):
    def __init__(self, cfg, channels, note=None, state_file=None, chat_db=None, mail_index=None, judge_fn=None,
                 online_fn=None, clock=time.time, media_fn=None, own_fn=None, egress_fn=None, echo=None,
                 original_fn=None, agreed_fn=None, standing_fn=None, settled_fn=None, wake_fn=None):
        super().__init__(name="inbox-watch", daemon=True)
        conf = cfg.get("inbox_watch") or {}
        self.cfg, self.note = cfg, note
        self.channels = [c for c in channels if c.name != "voice"]
        self.state_file, self.chat_db, self.mail_index = state_file or STATE_FILE, chat_db, mail_index
        self.judge_fn = judge_fn or (lambda item: judge(item, cfg))
        self.media_fn = media_fn or mail_media
        self.own_fn = own_fn or own_action
        self.egress_fn = egress_fn or (egress.refresh if state_file is None else (lambda max_age: None))  # tests: offline
        live = state_file is None                # tests read neither his Outlook nor his WeChat unless they ask for it
        self.original_fn = original_fn or (outlook_text if live else None)
        self.agreed_fn = agreed_fn or ((lambda item, when: talks.agreed(item, when, now=self.clock())) if live else None)
        self.standing_fn = standing_fn or (awaited.standing if live else None)      # rule 12: his real memory and ledger
        self.settled_fn = settled_fn or (awaited.settled if live else None)
        self.wake_fn = wake_fn or (awaited.wake if live else None)
        self.egress_at = 0.0
        self.online_fn = online_fn or (backlog.is_up if _bl("is_up") else backlog.online)
        self.drain_lock = threading.Lock()      # the backlog keeper's handler and this thread never push twice
        self.ignore = list(conf.get("ignore_senders", []))
        self.use_mail = conf.get("mail", True)
        self.poll = conf.get("poll_s", POLL_S)
        self.clock = clock
        self.last_real = 0.0
        self.echo = echo if echo is not None else state_file is None     # tests: off unless given (rule 9)

    def settle(self, bl_item):
        """Handler of the network backlog's `inbox` kind: once it says the network is up, push that message now."""
        self.drain(only=bl_item.get("key"))
        return "wait" if any(p["key"] == bl_item.get("key") for p in pending(self.state_file)) else "done"

    def run(self):
        if _bl("register"):
            backlog.register("inbox", self.settle)
        log.info("inbox watch on: chat.db + mail every %ss", self.poll)
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("inbox watch tick failed")
            time.sleep(self.poll)

    def tick(self):
        """One poll: collect new messages, judge and push what is due. Returns the items pushed this tick."""
        if time.time() - self.egress_at >= egress.REFRESH_S:     # this Mac's egress IPs, off the poll's path
            self.egress_at = time.time()
            threading.Thread(target=self._egress, name="egress-refresh", daemon=True).start()
        with _LOCK:
            st = load(self.state_file)
            self.collect(st)
            save(st, self.state_file)
        deploy.POLLED["inbox"] = time.time()      # save leaves an unchanged file alone: its mtime is no sign of life
        return self.drain()

    def collect(self, st):
        """New arrivals since the watermarks go through the rules; candidates join the pending queue."""
        now = self.clock()
        if "chat_rowid" not in st:          # first start: watch from now on, never backfill the past
            st["chat_rowid"] = chat_max(self.chat_db)
        new = chat_rows(st["chat_rowid"], self.chat_db)
        if self.use_mail:
            try:
                if "mail_rowid" not in st:
                    st["mail_rowid"] = mail_max(self.mail_index)
                new += [(("mail", r), i) for r, i in mail_rows(st["mail_rowid"], self.mail_index)]
            except Exception:
                log.exception("inbox watch: mail index read failed")
        for rid, item in new:
            if isinstance(rid, tuple):
                st["mail_rowid"] = max(st["mail_rowid"], rid[1])
            else:
                st["chat_rowid"] = max(st["chat_rowid"], rid)
            if not item or item["key"] in st["seen"]:
                continue
            sig = f"{item.get('address', '')}|{item.get('subject', '')}".lower() if item["source"] == "mail" else ""
            sigs = st.setdefault("sigs", {})
            if item.get("gid"):                 # rule 10: the same mail in another mailbox
                first = st.setdefault("mails", {}).setdefault(str(item["gid"]), {"at": now, "key": item["key"]})
                if first["key"] != item["key"]:
                    st["seen"][item["key"]] = {"at": now, "verdict": "skip:copy", "of": first["key"]}
                    for p in st["pending"]:
                        if p["key"] == first["key"]:
                            p["copies"] = [*p.get("copies", []), item["rowid"]]
                    continue
            if sig and now - sigs.get(sig, 0) < DUP_S and not self.moved(st, sig, item):
                self.body(item)
                if now - item["arrived"] > MAX_AGE_H * 3600 or not self.echo_of(item):
                    st["seen"][item["key"]] = {"at": now, "verdict": "skip:dup"}
                    continue
                st["seen"][item["key"]] = {"at": now, "verdict": "echo:dup"}      # rule 9: not pushed, handed over
                item.update(rule_hit="dup", verdict={"push": False, "point": "dup"}, queued=now, tries=0, delivered={})
                st["pending"].append(item)
                continue
            if sig:
                sigs[sig] = now
            if now - item["arrived"] > MAX_AGE_H * 3600:
                st["seen"][item["key"]] = {"at": now, "verdict": "skip:old"}
                continue
            self.body(item)
            if sig:
                st.setdefault("sig_event", {})[sig] = (event_of(item) or {}).get("iso")
            verdict = rule(item, self.ignore)
            st["seen"][item["key"]] = {"at": now, "verdict": verdict}
            if verdict.startswith("skip"):
                continue
            item.update(rule_hit=verdict, queued=now, tries=0, delivered={})
            st["pending"].append(item)
            log.info("inbox watch: %s from %s queued (%s)", item["key"], item.get("sender"), verdict)

    def moved(self, st, sig, item):
        """The same sender + subject again, but naming another time: a change, never a duplicate."""
        self.body(item)
        was, now = st.get("sig_event", {}).get(sig), (event_of(item) or {}).get("iso")
        return bool(was and now and was != now)

    def fill(self, it):
        """Rule 10: IT's body when this Mac has only a stub of it. False while it is still worth waiting for."""
        if it["source"] != "mail" or not it.get("rowid") or it.get("filled") or not self.original_fn:
            return True
        best = it.get("text") or ""
        for rid in [it["rowid"], *it.get("copies", [])]:
            text = mail_text(rid)
            best = text if len(text) > len(best) else best
            if mail_whole(rid):
                it["filled"] = True
                break
        else:
            try:
                text = self.original_fn(it) or ""
            except Exception as e:
                log.warning("inbox watch: Outlook original of %s unreadable: %s", it["key"], e)
                text = ""
            it["filled"] = bool(text)
            best = text if len(text) > len(best) else best
        it["text"] = best
        if not it["filled"]:
            if self.clock() - it.get("queued", 0) < BODY_WAIT_S:
                return False
            it["filled"] = it["unread"] = True
        if it.get("rule_hit") == "judge" and rule(it, self.ignore) == "strong":
            it["rule_hit"] = "strong"
        return True

    def settle_time(self, it, verdict=None):
        """Rule 11: note on IT that he already agreed to this very time. True when that is new."""
        ev = event_of(it, verdict)
        if it.get("agreed") or not ev or not self.agreed_fn or it.get("agreed_asked") == ev["iso"] or \
                MOVED.search(f"{it.get('subject') or ''} {(verdict or {}).get('point') or ''}"):
            return False
        it["agreed_asked"] = ev["iso"]
        try:
            it["agreed"] = self.agreed_fn(it, event_at(ev))
        except Exception as e:
            log.warning("inbox watch: WeChat unreadable for %s: %s", it["key"], e)
        return bool(it.get("agreed"))

    def agreed_before(self, it):
        """Rule 12, before the judge: what is agreed for an arrival now, and whether he has closed this company for good."""
        try:
            if self.standing_fn:
                with _LOCK:
                    done = load(self.state_file).get("awaited", {})
                it["standing"] = self.standing_fn(done)
            if self.settled_fn:
                it["settled"] = self.settled_fn(f"{it.get('subject') or ''}\n{it.get('text') or ''}")
        except Exception:
            log.exception("inbox watch: agreements unreadable for %s", it["key"])

    def keep_agreed(self, it, v):
        """Rule 12, once per message: the agreements it meets; one is always pushed, what is left to do is given out."""
        if "hits" in it:
            return
        it["hits"] = [] if it.get("security") else awaited.hits(v, it.get("standing")) if v is not None else awaited.sure(it, it.get("standing"))
        it.pop("standing", None)
        if v is not None and (it["hits"] or v.get("major") and not it.get("settled") and not it.get("security")):
            v["push"] = True
        self.update(it)                 # kept first: a service that dies here must not give the same step out twice
        for h in it["hits"]:
            log.info("inbox watch: %s is what was agreed on: %s %s", it["key"], h["kind"], h["key"])
            if self.wake_fn and (h["kind"] == "ledger" or h["do"]):
                try:
                    h["woke"] = bool(self.wake_fn(it, h))
                except Exception:
                    log.exception("inbox watch: %s not handed to the main session", h["key"])
        if it["hits"]:
            self.update(it)

    def told(self, it, ev):
        """This very event (time and link) was pushed from another mail of the same subject within the hour."""
        with _LOCK:
            return any(p.get("event") == ev and p.get("subject") == it.get("subject") and
                       self.clock() - p.get("pushed_at", 0) < DUP_S for p in load(self.state_file)["pushed"])

    @staticmethod
    def body(item):
        if item["source"] == "mail" and not item.get("text"):
            try:
                item["text"] = mail_text(item["rowid"])
            except Exception:
                log.exception("inbox watch: mail body %s", item["rowid"])

    def _echo(self):
        if self.echo is True:
            import echo
            return echo
        return self.echo

    def echo_of(self, it):
        """Rule 9: the one project's matter IT answers (dispatch/echo.py match), or None."""
        if not self.echo:
            return None
        try:
            return self._echo().match(it)
        except Exception:
            log.exception("inbox watch: matter match failed for %s", it["key"])
            return None

    def hand(self, it):
        """Rule 9: hand IT to the project whose matter it answers, once; returns the chat line or None."""
        if "handed" not in it:
            r = None
            if self.echo and not it.get("security"):
                at = localtz.md(localtz.to_local(datetime.fromtimestamp(it["arrived"], localtz.STORE)))
                try:
                    r = self._echo().hand_over(it, None, at_text=f"{at} {localtz.abbr()}")
                except Exception:
                    log.exception("inbox watch: hand-over failed for %s", it["key"])
            it["handed"] = r
            self.update(it)
            if r:
                log.info("inbox watch: %s handed to %s %s", it["key"], r.get("project"), r.get("job"))
        return (it["handed"] or {}).get("line")

    def tell(self, line):
        told = outlet.gate(outlet.process(line), "inboxwatch")      # handed over and going on: nothing for him in it
        for ch in self.channels if told else []:
            try:
                ch.send(ch.chat_id, told)
            except Exception as e:
                log.warning("inbox watch: %s send failed for a hand-over line: %s", ch.name, e)
        if self.note:
            try:
                self.note(f"[Runtime: inbox watch (core/inboxwatch.py) handed an incoming message to the project that "
                          f"has the matter in hand; {owner.ref()} was not told: {line}]")
            except Exception:
                log.exception("inbox watch: session note failed")

    def reachable(self):
        if self.clock() - self.last_real >= RETRY_REAL_S:
            return True
        try:
            return bool(self.online_fn())
        except Exception:
            return False

    def drain(self, only=None):
        """Judge and push every pending item (or the one keyed ONLY) that can go now; the rest stay queued."""
        with self.drain_lock:
            return self._drain(only)

    def _drain(self, only):
        with _LOCK:
            items = [p for p in load(self.state_file)["pending"] if only is None or p["key"] == only]
        done, net_ok = [], None
        for it in items:
            if only is None:
                deploy.POLLED["inbox"] = time.time()      # a poll with many messages to judge is still at work
            if "verdict" not in it:
                if it.get("net_wait") and net_ok is None:
                    net_ok = self.reachable()
                if it.get("net_wait") and not net_ok:
                    continue
                if self.ours(it):
                    continue
                if not self.fill(it):
                    self.update(it)
                    continue
                self.settle_time(it)
                self.agreed_before(it)
                try:
                    self.last_real = self.clock()
                    if it["source"] == "mail" and "media" not in it and it.get("rowid"):
                        try:
                            it["media"] = self.media_fn(it["rowid"])
                        except NetDown:
                            raise
                        except Exception:
                            log.exception("inbox watch: attachments of %s unreadable", it["key"])
                            it["media"] = []
                    verdict = self.judge_fn(it)
                    if self.settle_time(it, verdict):        # only the judge could read the time: ask again, knowing it
                        verdict = self.judge_fn(it)
                    if it.get("agreed") and MOVED.search(str((verdict or {}).get("point") or "")):
                        it.pop("agreed")
                    it["verdict"] = verdict
                    if it.pop("net_wait", None) and _bl("mark_up"):
                        backlog.mark_up("call")
                except NetDown as e:
                    log.warning("inbox watch: judge unreachable for %s: %s", it["key"], e)
                    it.setdefault("net_wait", self.clock())
                    net_ok = False
                    it["backlogged"] = True
                    bl_keep(it, e)
                    if it.get("rule_hit") == "strong":
                        it["verdict"] = None        # push the rules' version now, the network may come back late
                except Exception as e:
                    it["tries"] = it.get("tries", 0) + 1
                    log.warning("inbox watch: judge failed for %s (%d): %s", it["key"], it["tries"], e)
                    if it["tries"] >= MAX_TRIES:
                        it["verdict"] = None if it.get("rule_hit") == "strong" else {"push": False, "point": "unjudged"}
                if "verdict" not in it:
                    self.update(it)
                    continue
            v = it["verdict"]
            self.keep_agreed(it, v)
            line = self.hand(it)
            if v is not None and not v.get("push"):
                if line:
                    self.tell(line)
                self.finish(it, pushed=False)
                continue
            it["event"] = event_of(it, v)
            if it["event"] and it["event"]["link"] and not it["delivered"] and self.told(it, it["event"]):
                self.finish(it, pushed=False)
                continue
            text = outlet.gate(outlet.message(compose(it, v) + (f"\n{outlet.clean(line)}" if line else "")), "inboxwatch")
            for ch in self.channels:
                if ch.name in it["delivered"]:
                    continue
                try:
                    ch.send(ch.chat_id, text)
                    it["delivered"][ch.name] = self.clock()
                except Exception as e:
                    log.warning("inbox watch: %s send failed for %s: %s", ch.name, it["key"], e)
            if it["delivered"] and len(it["delivered"]) == len(self.channels):
                it["pushed_at"] = min(it["delivered"].values())
                self.finish(it, pushed=True, text=text)
                done.append(it)
            else:
                self.update(it)
        return done

    def _egress(self, max_age=egress.REFRESH_S):
        try:
            self.egress_fn(max_age)
        except Exception:
            log.exception("inbox watch: egress refresh failed")

    def ours(self, it):
        """An account notice our own job / chat explains: recorded and noted, not pushed (True). Otherwise it is
 marked `security` (pushed as not ours) when it is one."""
        kind = notice_kind(it)
        if not kind:
            return False
        self._egress(120)                 # the IP the notice names is held against this Mac's egress as of now
        try:
            own = self.own_fn(it, kind)
        except Exception:
            log.exception("inbox watch: own-operation check failed for %s", it["key"])
            own = None
        if not own:
            it["security"] = kind
            return False
        at = localtz.md(localtz.to_local(datetime.fromtimestamp(it["arrived"], localtz.STORE)))
        line = i18n.t("server.inboxwatch.own_line", sender=it.get('sender', ''),
                      subject=it.get('subject') or (it.get('text') or '')[:40], at=at, abbr=localtz.abbr(),
                      kind=KIND_CN.get(kind, kind), account=own['account'], ref=own['ref'])
        with _LOCK:
            st = load(self.state_file)
            st["pending"] = [p for p in st["pending"] if p["key"] != it["key"]]
            st["seen"].setdefault(it["key"], {"at": self.clock()})["verdict"] = f"own:{own['ref']}"
            st["own"].append({"key": it["key"], "source": it["source"], "sender": it.get("sender"),
                              "subject": it.get("subject"), "arrived": it["arrived"], "own": own["ref"],
                              "kind": kind, "account": own["account"], "at": self.clock()})
            save(st, self.state_file)
        if it.get("backlogged"):
            bl_done(it["key"], f"own operation: {own['ref']}")
        log.info("inbox watch: %s is our own operation (%s), not pushed", it["key"], own["ref"])
        if self.note:
            try:
                self.note(f"[Runtime: inbox watch (core/inboxwatch.py) held back an account notice because it matches "
                          f"our own operation; not pushed to {owner.ref()}, do not raise it unasked: {line}]")
            except Exception:
                log.exception("inbox watch: session note failed")
        return True

    @staticmethod
    def kept(it):
        """For the session note: the memory agreements this push kept, or could not hand on."""
        rows = [h for h in it.get("hits") or [] if h["kind"] == "memory"]
        return "".join(f"; the agreement \"{h['title']}\" in context/MEMORY.md is met by it, mark it there" +
                       (f", still yours to do: {h['do']}" if h["do"] and not h.get("woke") else "") for h in rows)

    def update(self, it):
        with _LOCK:
            st = load(self.state_file)
            st["pending"] = [it if p["key"] == it["key"] else p for p in st["pending"]]
            save(st, self.state_file)

    def finish(self, it, pushed, text=""):
        with _LOCK:
            st = load(self.state_file)
            st["pending"] = [p for p in st["pending"] if p["key"] != it["key"]]
            seen = st["seen"].setdefault(it["key"], {"at": self.clock()})
            if seen.get("verdict") != "echo:dup":
                seen["verdict"] = "pushed" if pushed else "judged:no"
            if it.get("handed"):
                seen["handed"] = {k: it["handed"].get(k) for k in ("project", "job", "dropped")}
            if pushed:
                st["pushed"].append({k: it.get(k) for k in ("key", "source", "sender", "subject", "arrived",
                                                            "pushed_at", "delivered", "event")}
                                    | {"text": (it.get("text") or "")[:200]})
                for h in it.get("hits") or []:
                    if not h["every"]:
                        st.setdefault("awaited", {})[h["key"]] = {"at": self.clock(), "by": it["key"]}
            save(st, self.state_file)
        if it.get("backlogged"):
            bl_done(it["key"], "pushed" if pushed else "judged: no push")
        if pushed:
            lag = it["pushed_at"] - it["arrived"]
            log.info("inbox watch: pushed %s (%s) %.0fs after arrival", it["key"], it.get("sender"), lag)
            if self.note:
                try:
                    self.note(f"[Runtime: inbox watch (core/inboxwatch.py) just pushed this incoming message to {owner.ref()} "
                              f"in the chat; he has it, do not repeat it unasked{self.kept(it)}:\n{text}]")
                except Exception:
                    log.exception("inbox watch: session note failed")


def replay(rowid, cfg, channels, db=None, mail=False, standing_fn=None):
    """Re-run one chat.db message (or, with MAIL, one Mail ROWID) through rules -> attachments -> judge -> push as if it
 had just arrived (tests, drills). What is agreed is read, but nothing is handed to the main session."""
    if mail:
        rows = [i for r, i in mail_rows(rowid - 1, db) if r == rowid and i]
        if rows:
            rows[0]["text"] = mail_text(rowid)
    else:
        rows = [i for r, i in chat_rows(rowid - 1, db) if r == rowid and i]
    if not rows:
        raise SystemExit(f"{'Mail' if mail else 'chat.db'} ROWID {rowid} not found or not an incoming message")
    item = dict(rows[0], arrived=time.time(), key=f"replay:{rowid}:{int(time.time())}")
    tmp = Path(tempfile.mkdtemp(prefix="inboxwatch-replay-")) / "state.json"
    w = InboxWatch(cfg, channels, state_file=tmp, original_fn=outlook_text,
                   agreed_fn=lambda it, when: talks.agreed(it, when, now=time.time()),
                   standing_fn=standing_fn or awaited.standing, settled_fn=awaited.settled)
    item.update(rule_hit=rule(item, w.ignore), queued=time.time(), tries=0, delivered={})
    write_json(tmp, {"seen": {}, "pending": [item], "pushed": [], "chat_rowid": 1 << 62, "mail_rowid": 1 << 62})
    w.use_mail = False
    t0 = time.time()
    done = w.drain()
    return item, done, time.time() - t0


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="inbox watch: state, queue, heartbeat note, replay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("pending")
    sub.add_parser("note")
    sub.add_parser("catchup", help="skip everything up to now, push nothing: before turning a stopped watch on again")
    rp = sub.add_parser("replay", help="judge one chat.db message (--mail: Mail ROWID) as if new; prints the push "
                                       "(no channel send)")
    rp.add_argument("rowid", type=int)
    rp.add_argument("--mail", action="store_true")
    rp.add_argument("--memory", help="read the agreements from this copy of MEMORY.md (as it stood then), no ledger")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        st = load()
        print(json.dumps({"chat_rowid": st.get("chat_rowid"), "mail_rowid": st.get("mail_rowid"),
                          "seen": len(st["seen"]), "pending": len(st["pending"]), "pushed": len(st["pushed"]),
                          "last_pushed": st["pushed"][-3:]}, ensure_ascii=False, indent=2))
    elif a.cmd == "pending":
        for p in pending():
            print(f"{p['key']} | {p.get('sender')} | net_wait={bool(p.get('net_wait'))} | {(p.get('text') or '')[:60]}")
    elif a.cmd == "catchup":
        if time.time() - (deploy.last_poll("inbox", STATE_FILE.parent)[0] or 0) < 3 * POLL_S:
            print("the watch is running (it polled just now): nothing to catch up")
            return 1
        old, new = catch_up()
        print(f"chat {old[0]} -> {new[0]}, mail {old[1]} -> {new[1]}, nothing pushed")
    elif a.cmd == "note":
        print(heartbeat_note())
    elif a.cmd == "replay":
        from .config import load_config

        class Capture:
            name, chat_id, sent = "capture", "capture", []

            def send(self, chat_id, text):
                self.sent.append((time.time(), text))
        cap = Capture()
        then = None
        if a.memory:
            rows = [dict(e, id=f"A{n}") for n, e in enumerate(awaited.from_memory(Path(a.memory).read_text(encoding="utf-8")), 1)]
            then = lambda done: rows
        item, done, dur = replay(a.rowid, load_config(), [cap], mail=a.mail, standing_fn=then)
        print(f"injected {datetime.fromtimestamp(item['arrived'], localtz.zone()):%H:%M:%S} -> pushed "
              f"{datetime.fromtimestamp(cap.sent[0][0], localtz.zone()):%H:%M:%S} ({dur:.1f}s)\n" if cap.sent else
              f"not pushed ({dur:.1f}s)")
        for _, text in cap.sent:
            print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
