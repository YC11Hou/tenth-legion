# SPDX-License-Identifier: MIT
"""Did he already agree to this time in WeChat? Used by core/inboxwatch.py before a push asks him to (rule 11).

An invite mail for a time already settled in a chat is not his to handle again. Read-only, no model:

1. times(text, base): every full date + time in TEXT, relative words resolved against BASE (its own zone).
2. chats(item): his one-to-one WeChat chats of the last DAYS whose contact name stands in the message (company or
 person), through the same chat-reader readers as wechat_chat.py. Groups never count.
3. agreed(item, when): his own line that settles WHEN: he names that time as a statement, or says yes to the other
 side's proposal of it. A question, a refusal, or anything later that moves it from either side means not agreed.
When in doubt the answer is None, and the message stays his to handle. Python 3.9 compatible.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime, timedelta

from . import i18n
from .config import WORKSPACE

DAYS = 14
_P = {k: i18n.pattern("patterns.talks." + k) for k in (
    "day_mark", "month_mark", "today", "tomorrow", "after", "weekday", "weekdays", "am", "noon", "pm", "hour", "half",
    "quarter", "digits", "yes", "no", "ask", "generic", "han")}
NUM = rf"(?:\d{{1,2}}|[{_P['digits']}]{{1,3}})"
DAY = re.compile(rf"(?:(?P<y>\d{{4}})\s*(?:[-/.]|{_P['month_mark']})\s*)?(?<![\d:])(?P<m>\d{{1,2}})\s*(?:[-/]|{_P['month_mark']})\s*"
                 rf"(?P<d>\d{{1,2}})(?![\d:])\s*(?:{_P['day_mark']})?|(?P<t0>{_P['today']})|(?P<t1>{_P['tomorrow']})|"
                 rf"(?P<t2>{_P['after']})|{_P['weekday']}", re.I)
CLOCK = re.compile(rf"(?<![\d:])(?P<h>\d{{1,2}})\s*[:\uff1a]\s*(?P<mi>\d{{2}})(?!\d)|(?P<hn>{NUM})\s*(?:{_P['hour']})"
                   rf"(?:(?P<half>{_P['half']})|(?P<q>{_P['quarter']})|(?P<mn>\d{{2}}))?", re.I)
AM, NOON, PM = (re.compile(_P[k], re.I) for k in ("am", "noon", "pm"))
YES, NO, ASK = re.compile(rf"^\W*(?:{_P['yes']})", re.I), re.compile(_P["no"], re.I), re.compile(_P["ask"], re.I)
FAR = 60                # a clock further than this from its date is not read together with it


def _num(s):
    if s.isdigit():
        return int(s)
    d = {c: i for i, c in enumerate(_P["digits"][:10])}
    d[_P["digits"][11:12]] = 2
    ten = _P["digits"][10:11]
    if ten in s:
        a, b = s.split(ten, 1)
        return (d.get(a, 1) if a else 1) * 10 + (d.get(b, 0) if b else 0)
    return d.get(s, 99)


def _date(m, base):
    if m.group("m"):
        y, mo, d = int(m.group("y") or base.year), int(m.group("m")), int(m.group("d"))
        try:
            out = date(y, mo, d)
            return date(y + 1, mo, d) if not m.group("y") and (base.date() - out).days > 180 else out
        except ValueError:
            return None
    for k, n in (("t0", 0), ("t1", 1), ("t2", 2)):
        if m.group(k):
            return base.date() + timedelta(days=n)
    n = _P["weekdays"].find(m.group("wd")) % 7
    monday = base.date() - timedelta(days=base.weekday())
    weeks = len(m.group("next") or "")
    out = monday + timedelta(days=n, weeks=weeks)
    return out if weeks or out >= base.date() else out + timedelta(weeks=1)


def times(text, base):
    """Aware datetimes named in TEXT with both a day and a clock time, in order, resolved against BASE."""
    return [t for t, _ in spans(text, base)]


def spans(text, base):
    """times with each one's place: [(datetime, (start of the day, end of the clock))]."""
    text, days, out = text or "", [], []
    for m in DAY.finditer(text):
        if m.groupdict().get("wd") and days and days[-1][2] and m.start() - days[-1][1] <= 6:
            days[-1] = (days[-1][0], m.end(), True, days[-1][3])     # the weekday beside a date only repeats it
            continue
        days.append((m.start(), m.end(), bool(m.group("m")), _date(m, base)))
    for c in CLOCK.finditer(text):
        near = [d for d in days if d[0] <= c.start() and c.start() - d[1] <= FAR]
        if not near or not near[-1][3]:
            continue
        h, mi = (int(c.group("h")), int(c.group("mi"))) if c.group("h") else (
            _num(c.group("hn")), 30 if c.group("half") else 15 if c.group("q") else int(c.group("mn") or 0))
        said = text[near[-1][0]:c.start()]
        if PM.search(said) and h < 12 or NOON.search(said) and h < 3:
            h += 12
        elif c.group("hn") and 1 <= h <= 6 and not AM.search(said):
            h += 12                                                 # a bare spoken "three o'clock" is the afternoon
        if h < 24 and mi < 60:
            d = near[-1][3]
            out.append((datetime(d.year, d.month, d.day, h, mi, tzinfo=base.tzinfo), (near[-1][0], c.end())))
    return out


def named(name, hay):
    """A contact NAME whose own part (generic words such as HR aside) stands in HAY."""
    parts = re.findall(rf"{_P['han']}{{2,}}|[a-z]{{4,}}", re.sub(_P["generic"], " ", (name or "").lower()))
    return any(p in hay for p in parts)


def chats(item, now, api=None):
    """[[chat-reader message,...],...]: his one-to-one chats with whoever ITEM is from, oldest message first."""
    if api is None and os.environ.get("TENTHLEGION_MATTERS_READERS") == "none":       # benchmarks never read his real chats
        return []
    d = str(WORKSPACE / "skills" / "daily-check")
    if d not in sys.path:
        sys.path.insert(0, d)
    import wechat_text
    if api is None:
        import wechat_images
        api = wechat_images.api
    since = datetime.fromtimestamp(now) - timedelta(days=DAYS)
    span = f"{since.date()}~{datetime.fromtimestamp(now).date() + timedelta(days=1)}"
    hay = " ".join(str(item.get(k) or "") for k in ("sender", "subject", "text")).lower()
    out = []
    for s in (api("/api/v1/session", format="json", limit=200) or {}).get("items") or []:
        who = s.get("userName") or ""
        if who.endswith("@chatroom") or who.startswith("gh_") or (s.get("nTime") or "")[:10] < str(since.date()):
            continue
        if any(named(s.get(k), hay) for k in ("remark", "nickName")):
            out.append([dict(m, text=wechat_text.body(m)) for m in wechat_text.fetch(api, who, span) if m.get("type") in (1, 49)])
    return out


def settled(msgs, when):
    """The message of his that settles WHEN in one chat, or None (rule 3)."""
    offer, done = None, None
    for m in msgs:
        text, mine = " ".join((m.get("text") or "").split()), bool(m.get("isSelf"))
        base = datetime.fromisoformat(m["time"]).astimezone(when.tzinfo)
        named_times = [t for t in times(text, base) if t > base]
        ask, no = bool(ASK.search(text)), bool(NO.search(text))
        if when in named_times:
            if no:
                offer = done = None
            elif mine and not ask:
                done = m
            elif not done:
                offer = mine, m
        elif named_times or no:                  # another time, or a refusal, after it: no longer settled
            offer = done = None
        elif not done and offer and offer[0] != mine and YES.search(text) and not ask:
            done = m if mine else offer[1]
    return done


def agreed(item, when, now, api=None):
    """{"at": aware datetime, "text": his words} when he agreed to the aware datetime WHEN in WeChat, else None."""
    for msgs in chats(item, now, api):
        m = settled([m for m in msgs if datetime.fromisoformat(m["time"]).timestamp() <= now], when)
        if m:
            return {"at": datetime.fromisoformat(m["time"]).timestamp(), "text": " ".join(m["text"].split())[:60]}
    return None
