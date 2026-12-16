#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only view of recent Apple Mail straight from Mail.app's on-disk index. No AppleScript, no Mail process.

Why: `every message... whose date received > cutoff` makes Mail walk every mailbox over Apple Events and
stalls for minutes while it syncs; a snapshot of the SQLite index answers in well under a second.

Usage:
 mail_recent.py [--hours 36] [--grep REGEX] [--sent-only] [--all-boxes] [--junk]
 one line per message: ID | local time | IN/SENT/JUNK | account | sender | subject
 default = inbox + sent of every account; --all-boxes adds archived/labelled mail; --junk adds spam/junk
 (never trash/drafts); ends with a sync line, plus WARNING lines when this local copy is not current
 mail_recent.py --health only the sync check: exit 0 current, 3 stale (Mail.app stopped / an account offline)
 mail_recent.py --body ID [ID...] [--limit 2500] plain text of each message (from the local.emlx file), then
 its attachments: images and voice parsed through media.py (cached by content md5), others listed by name;
 several IDs share one disk walk and print as "=== ID" blocks (pass them together, never loop one per call)
Account display names come from config.local.json next to this script ({"mail_accounts": {UUID: name}});
unknown accounts show the first 8 chars of their UUID. Needs Full Disk Access.
Exit codes: 0 ok, 2 index / message file not found (report it; never read that as "no mail"), 3 --health stale.
Outlook comes in through Mail.app's own Exchange sync, so this works when Microsoft Graph (the mail MCP) is down.
"""
import argparse
import email
import email.policy
import glob
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
MAIL_ROOT = os.path.expanduser("~/Library/Mail")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 attachment labels in the interface language
REC_TZ = localtz.STORE
SKIP_BOX = re.compile(r"trash|draft|deleted|%E8%8D%89%E7%A8%BF|%E5%B7%B2%E5%88%A0%E9%99%A4|%E5%8F%91%E4%BB%B6%E7%AE%B1", re.I)
JUNK_BOX = re.compile(r"spam|junk|%E5%9E%83%E5%9C%BE", re.I)
INDEX_STALE_H = 3      # Mail.app rewrites the index on every sync; older than this = it stopped syncing
ACCOUNT_STALE_H = 48   # no message at all (sent included) for this long = that account may be offline in Mail.app
SENT_BOX = re.compile(r"/sent|%E5%B7%B2%E5%8F%91%E9%80%81", re.I)
INBOX_BOX = re.compile(r"/INBOX$|%E6%94%B6%E4%BB%B6%E7%AE%B1$", re.I)


def account_names():
    try:
        return json.load(open(jvhome.skill("daily-check", "config.local.json"), encoding="utf-8")).get("mail_accounts", {})
    except (OSError, ValueError):
        return {}


def index_path():
    hits = sorted(glob.glob(os.path.join(MAIL_ROOT, "V*", "MailData", "Envelope Index")))
    return hits[-1] if hits else None


def open_snapshot(path):
    # Copy db + WAL + SHM so the live Mail process is never blocked and un-checkpointed rows are included.
    tmp = tempfile.mkdtemp(prefix="mail_ei_")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            shutil.copy2(path + suffix, os.path.join(tmp, "ei.db" + suffix))
    return sqlite3.connect(os.path.join(tmp, "ei.db")), tmp


def list_recent(path, hours, pattern, sent_only, all_boxes, junk=False):
    conn, tmp = open_snapshot(path)
    try:
        newest = {}
        for url, ts in conn.execute("select mb.url, max(m.date_received) from messages m "
                                    "join mailboxes mb on mb.ROWID = m.mailbox group by mb.url"):
            uuid = url.split("//", 1)[1].split("/", 1)[0]
            newest[uuid] = max(newest.get(uuid, 0), ts or 0)
        cutoff = int((datetime.now() - timedelta(hours=hours)).timestamp())
        # Exchange keeps inbox mail in its inbox; Gmail keeps it in All Mail and marks INBOX through labels.
        rows = conn.execute(
            "select distinct m.ROWID, m.date_received, mb.url, coalesce(a.address,''), coalesce(a.comment,''), coalesce(s.subject,'') "
            "from messages m left join labels l on l.message_id = m.ROWID "
            "join mailboxes mb on mb.ROWID in (m.mailbox, l.mailbox_id) "
            "join subjects s on s.ROWID = m.subject left join addresses a on a.ROWID = m.sender "
            "where m.date_received > ? and m.deleted = 0 order by m.date_received desc", (cutoff,)).fetchall()
    finally:
        conn.close()
        shutil.rmtree(tmp, ignore_errors=True)
    names, rx = account_names(), (re.compile(pattern, re.I) if pattern else None)
    seen, out = set(), []
    # A copy outside junk (e.g. the Outlook inbox) wins over the same mail in another account's junk.
    for rid, ts, url, addr, comment, subject in sorted(rows, key=lambda r: bool(JUNK_BOX.search(r[2]))):
        is_junk = bool(JUNK_BOX.search(url))
        if SKIP_BOX.search(url) or (is_junk and not junk):
            continue
        sent, inbox = bool(SENT_BOX.search(url)), bool(INBOX_BOX.search(url))
        if not (sent or inbox or is_junk or all_boxes) or (sent_only and not sent):
            continue
        uuid = url.split("//", 1)[1].split("/", 1)[0]
        sender = f"{comment} <{addr}>" if comment else addr
        kind = "JUNK" if is_junk else ("SENT" if sent else ("IN  " if inbox else "ALL "))
        line = (rid, datetime.fromtimestamp(ts, REC_TZ).strftime("%m-%d %H:%M"), kind,
                names.get(uuid, uuid[:8]), sender[:40], subject[:90])
        key = (line[1], addr, subject)
        if key in seen or (rx and not rx.search(f"{sender} {subject}")):
            continue
        seen.add(key)
        out.append((ts, " | ".join(str(x) for x in line)))
    return [line for _, line in sorted(out, key=lambda x: -x[0])], newest


def sync_health(path, newest):
    """Lines on whether this local copy is current: Mail.app running, index still written, each account recent."""
    now, warns, info = datetime.now().timestamp(), [], []
    if subprocess.run(["pgrep", "-x", "Mail"], capture_output=True).returncode != 0:
        warns.append("Mail.app is not running: the index is frozen, new mail is missing (start it: open -g -a Mail)")
    touched = max(os.path.getmtime(p) for p in (path, path + "-wal") if os.path.exists(p))
    if now - touched > INDEX_STALE_H * 3600:
        warns.append(f"index last written {(now - touched) / 3600:.1f}h ago: Mail.app has stopped syncing")
    names = account_names()
    for uuid, ts in sorted(newest.items(), key=lambda kv: -kv[1]):
        name = names.get(uuid, uuid[:8])
        info.append(f"{name} {datetime.fromtimestamp(ts, REC_TZ).strftime('%m-%d %H:%M')}")
        if name in names.values() and now - ts > ACCOUNT_STALE_H * 3600:
            warns.append(f"{name}: no message for {(now - ts) / 3600:.0f}h, the account may be offline in Mail.app")
    return warns, "newest per account: " + ", ".join(info)


IMAGE_MIN_BYTES = 15000   # smaller images are logos, signatures and tracking pixels
MAX_MEDIA = 6             # parsed attachments per message; the rest are only listed


def attachments(msg, emlx, rid):
    """(name, bytes) for every attachment: parts inside the.emlx plus the Attachments/<id>/ dir Mail keeps beside it."""
    out = []
    for part in msg.iter_attachments():
        data = part.get_payload(decode=True) or b""
        if data:
            out.append((part.get_filename() or part.get_content_type(), data))
    side = os.path.join(os.path.dirname(os.path.dirname(emlx)), "Attachments", str(rid))
    for f in sorted(glob.glob(os.path.join(side, "*", "*"))):
        if os.path.isfile(f):
            out.append((os.path.basename(f), open(f, "rb").read()))
    seen, uniq = set(), []
    for name, data in out:
        if data not in seen:
            seen.add(data)
            uniq.append((name, data))
    return uniq


VOICE_BUDGET = 90   # s per voice attachment: --body runs in an agent's foreground; a longer recording resumes next run


def describe_attachments(items):
    import media
    lines, parsed, cost = [], 0, 0.0
    for name, data in items:
        is_img = media.is_image(data[:12])
        is_audio = re.search(r"\.(silk|amr|mp3|m4a|wav|aac|ogg|opus)$", name, re.I) is not None
        if (is_img and len(data) >= IMAGE_MIN_BYTES or is_audio) and parsed < MAX_MEDIA:
            parsed += 1
            with tempfile.NamedTemporaryFile(suffix=os.path.splitext(name)[1] or ".bin") as tmp:
                tmp.write(data); tmp.flush()
                try:
                    fields, c, _ = media.parse_file(tmp.name, "image" if is_img else "audio",
                                                    hint=f"A voice attachment ({name}) of an email.",
                                                    budget=None if is_img else VOICE_BUDGET)
                    cost += c
                    lines.append(i18n.t("server.daily.mail.media_line", v=i18n.t('server.daily.mail.image_kind', kind=fields['kind']) if is_img else i18n.t('server.daily.mail.voice'), name=name, summary=fields['summary']))
                except Exception as e:
                    lines.append(i18n.t("server.daily.mail.media_failed", v=i18n.t('server.daily.mail.image') if is_img else i18n.t('server.daily.mail.voice'), name=name, str=str(e)[:240 if 'unfinished' in str(e) else 120]))
        else:
            lines.append(i18n.t("server.daily.mail.attachment", name=name, v=len(data) // 1024))
    return lines, cost


def locate(rids):
    # One walk of ~/Library/Mail for every id (each walk takes 2-3 s); first hit per id wins, as before.
    expr = []
    for rid in rids:
        expr += ["-o", "-name", f"{rid}.emlx", "-o", "-name", f"{rid}.partial.emlx"]
    hits = {}
    for path in subprocess.run(["find", MAIL_ROOT] + expr[1:], capture_output=True, text=True).stdout.splitlines():
        rid = int(os.path.basename(path).split(".")[0])
        hits.setdefault(rid, path)
    return hits


def html_text(doc):
    """Readable text of an HTML body, one line per run of markup."""
    text = re.sub(r"(?is)<!--.*?-->|<(script|style).*?</\1>", "", doc)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\xa0]+", " ", text)).strip()


def best_text(msg):
    """The body that says the most. Moka's text/plain part is only a three-character stub while the HTML beside it holds
 the interview's date and link, so the plain part wins only when it is no such stub."""
    def read(kind):
        part = msg.get_body(preferencelist=(kind,))
        try:
            return part.get_content() if part else ""
        except (LookupError, KeyError, ValueError):        # an unknown charset or a broken part
            return ""
    plain, rich = read("plain"), html_text(read("html"))
    plain = re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\xa0]+", " ", plain)).strip()
    size = lambda x: len(re.sub(r"\s+", "", x))
    return rich if size(rich) > 2 * size(plain) else plain


def missing_body(msg):
    """True when Mail.app has not downloaded a text part yet (it keeps the part's header and leaves the content out)."""
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html") and not part.is_attachment() and \
                not (part.get_payload(decode=True) or b"").strip() and \
                (part["X-Apple-Content-Length"] or part.get_content_type() == "text/html"):
            return True
    return False


def body(rid, limit, found=None):
    found = found or locate([rid]).get(rid)
    if not found:
        return None
    raw = open(found, "rb").read()
    # An.emlx file is "<byte count>\n" + RFC 822 message + trailing plist.
    head, _, rest = raw.partition(b"\n")
    msg = email.message_from_bytes(rest[:int(head.strip())], policy=email.policy.default)
    text = best_text(msg)
    out = f"From: {msg['from']}\nTo: {msg['to']}\nDate: {msg['date']}\nSubject: {msg['subject']}\n\n{text[:limit]}"
    items = attachments(msg, found, rid)
    if items:
        lines, cost = describe_attachments(items)
        out += f"\n\nAttachments ({len(items)}, parsed via media.py, ${cost:.3f} now):\n" + "\n".join(lines)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=36)
    ap.add_argument("--grep")
    ap.add_argument("--sent-only", action="store_true")
    ap.add_argument("--all-boxes", action="store_true")
    ap.add_argument("--junk", action="store_true")
    ap.add_argument("--health", action="store_true")
    ap.add_argument("--body", type=int, nargs="+", metavar="ID")
    ap.add_argument("--limit", type=int, default=2500)
    a = ap.parse_args()

    if a.body:
        hits, rc = locate(a.body), 0
        for rid in a.body:
            if len(a.body) > 1:
                print(f"=== {rid}", flush=True)
            text = body(rid, a.limit, hits.get(rid))
            if text is None:
                print(f"ERROR: message file for id {rid} not found on disk (not downloaded yet?)", file=sys.stderr, flush=True)
                rc = 2
                continue
            print(text, flush=True)
        return rc
    path = index_path()
    if not path:
        print("ERROR: Mail envelope index not found", file=sys.stderr)
        return 2
    lines, newest = list_recent(path, a.hours, a.grep, a.sent_only, a.all_boxes, a.junk)
    warns, info = sync_health(path, newest)
    if a.health:
        print("\n".join([info] + [f"WARNING: {w}" for w in warns]))
        return 3 if warns else 0
    print(f"== Mail last {a.hours:g}h | {len(lines)} message(s); read one with --body ID")
    print("\n".join(lines))
    print("\n".join([f"WARNING: {w}" for w in warns] + [f"== sync: {info}"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
