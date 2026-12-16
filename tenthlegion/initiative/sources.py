#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Where evidence lives beyond Tenth Legion's own records: mail and WeChat, read-only, text only, no model calls.

Two uses, one reader each:
 survey planner input: recent mail subjects (noise filtered) and the recent text of the WeChat chats that matter
 (named in config, plus any active group whose name matches a course-code pattern), each tagged with the
 handle a gap can cite in `where`
 agent a confined Initiative agent goes straight to the source a gap names, instead of searching widely:

 sources.py wechat WHO RANGE [--limit 400] [--page 1]
 one chat's newest text, `MM-DD HH:MM | sender | text`, a quoted reply
 with ` > <quoted sender> MM-DD HH:MM: <original>` under it; WHO = id or name part
 sources.py mail ID [--chars 4000] one mail's plain text (attachments only listed, never parsed)

Nothing here writes a file: the agent runs it under the sandbox, and the readers it reuses from skills/daily-check
are called only on their read paths. Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import timedelta
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402 text in the interface language; recognizers take every pack

DAILY = Path(__file__).resolve().parents[2] / "skills" / "daily-check"
if str(DAILY) not in sys.path:
    sys.path.insert(0, str(DAILY))

MAIL_LINES, CHAT_CHARS, CHATS_MAX = 80, 3500, 6


def mail_lines(hours, skip):
    """Inbox and sent subjects of the last HOURS, newest first, without alerts and newsletters (SKIP regex on sender)."""
    try:
        import mail_recent
        path = mail_recent.index_path()
        if not path:
            return [i18n.t("prompts.initiative.sources.no_index")]
        rx = re.compile(skip, re.I) if skip else None
        rows = [r for r in mail_recent.list_recent(path, hours, None, False, False)
                if not (rx and rx.search(r.split(" | ")[4] if r.count(" | ") >= 5 else r))]
        return [i18n.t("prompts.initiative.sources.mail_row", r=r) for r in rows[:MAIL_LINES]]
    except Exception as e:      # no Full Disk Access, Mail never set up: the survey goes on without mail
        return [i18n.t("prompts.initiative.sources.no_mail", str=str(e)[:80])]


def _api(path, **params):
    import wechat_images
    return wechat_images.api(path, **params)


def chat_text(talker, time_range, limit=400, chars=None, page=1):
    """The newest LIMIT messages of the range (chat-reader alone would give the oldest), quotes included, a note on top
 when older ones were left out; with CHARS, only the tail that fits."""
    import wechat_text
    every = wechat_text.fetch(_api, talker, time_range)
    msgs, cut = wechat_text.window(every, limit, page)
    mine, peer = wechat_text.self_ids(every), wechat_text.peer_names(_api, talker)
    lines = [wechat_text.line(m, wechat_text.body(m), talker, mine, peer=peer) for m in msgs]
    text = "\n".join(lines)
    if chars and len(text) > chars:
        text = "…\n" + text[-chars:]
    return (i18n.t("prompts.initiative.sources.cut", cut=cut) if cut else "") + text


def find_chat(who):
    """(talker, name) for an id or a unique part of a group / contact name; None when nothing or several match."""
    if re.fullmatch(r"(wxid_\w+|\w+@chatroom)", who):
        return who, who
    hits = [(g["name"], g.get("remark") or g.get("nickName") or g["name"])
            for g in (_api("/api/v1/chatroom", keyword=who, format="json") or {}).get("items", [])]
    hits += [(c["userName"], c.get("remark") or c.get("nickName") or c["userName"])
             for c in (_api("/api/v1/contact", keyword=who, format="json") or {}).get("items", [])]
    exact = [h for h in hits if h[1] == who]
    return (exact or hits)[0] if len(exact) == 1 or len(hits) == 1 else None


def wechat_lines(names, auto, now, days):
    """Recent text of the chats that matter: NAMES from config, plus active groups whose name matches AUTO."""
    try:
        since = (now - timedelta(days=days)).isoformat()
        picked, rx = [], re.compile(auto) if auto else None
        for n in names:
            hit = find_chat(n)
            if hit:
                picked.append(hit)
        sessions = (_api("/api/v1/session", format="json", limit=200) or {}).get("items", [])
        for s in sessions:
            name = s.get("remark") or s.get("nickName") or ""
            if (s.get("userName") or "").endswith("@chatroom") and rx and rx.search(name) and (s.get("nTime") or "") >= since[:19]:
                picked.append((s["userName"], name))
        out, seen = [], set()
        span = f"{(now - timedelta(days=days)).date()}~{now.date()}"
        for talker, name in picked:
            if talker in seen or len(seen) >= CHATS_MAX:
                continue
            seen.add(talker)
            text = chat_text(talker, span, chars=CHAT_CHARS)
            if text:
                out.append(i18n.t("prompts.initiative.sources.wechat_head", name=name, talker=talker, span=span, text=text))
        return out
    except Exception as e:      # chat-reader not running: the survey goes on without the chat app
        return [i18n.t("prompts.initiative.sources.no_wechat", str=str(e)[:80])]


def mail_body(rid, chars):
    import mail_recent
    mail_recent.describe_attachments = lambda items: ([i18n.t("prompts.initiative.sources.unparsed", n=n) for n, _ in items], 0.0)
    return mail_recent.body(rid, chars)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wechat"); w.add_argument("who"); w.add_argument("range"); w.add_argument("--limit", type=int, default=400)
    w.add_argument("--page", type=int, default=1)
    m = sub.add_parser("mail"); m.add_argument("id", type=int); m.add_argument("--chars", type=int, default=4000)
    a = ap.parse_args()
    if a.cmd == "wechat":
        hit = find_chat(a.who)
        if not hit:
            sys.exit(f"no single chat matches {a.who!r}")
        print(f"# {hit[1]} ({hit[0]}) {a.range}\n" + chat_text(hit[0], a.range, a.limit, page=max(a.page, 1)))
    else:
        text = mail_body(a.id, a.chars)
        if text is None:
            sys.exit(f"mail {a.id} not found on disk")
        print(text)


if __name__ == "__main__":
    main()
