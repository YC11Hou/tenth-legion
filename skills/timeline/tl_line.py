#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Timeline document model (v2 table format, from week 2026-09-21): the single parser/renderer every Timeline script imports.

A day is one native Notes table, one task per row, four fixed columns:

 | Status | Planned | Actual | Task |
 | ● | 09:30-10:45 | 09:41-10:50 | Register and dispatch an agent to fill the online resume |
 | ⊘ | ✕ | 10:52-11:20 / 14:00-14:31 (one per line) | Check and submit resume (paused: waiting for HR) |
 | ○ | 13:30-14:10 | (empty) | Online assessment check |

 Status: one glyph, explicit, never inferred: ○ empty (not started) ◐ in progress (last segment open) ● done ⊘ paused
 Planned: HH:MM-HH:MM planned slot; ✕ when none (required on every ○ row from v2 on). A row re-slotted after its
 plan lapsed shows two lines, original then current: "09:30-10:30" / "→14:00-15:00" (from 2026-10-08)
 Actual: real execution segments, one per line, last may be open ("HH:MM-"); empty until started
 task text (trailing note); parentheses are free text and never carry the status
 on-time optional 5th column between Actual and Task, set on close: on time / grace / overrun / ✕ (no plan)

Rows are chronological: key = planned start, else first actual start, else bottom. Day layout:
 <div>Weekday (M/D)</div> -> table -> summary / review divs -> <div><br></div> (day separator)

Notes stores a table as <div><object><table>…</table></object><br></div>; we render exactly that skeleton so the
readback check in note_write.py (visible text per line) matches. `plaintext` shows a table as "￼", so every
reader must go through `parse_body` on the HTML body. Legacy v1 lines (`• <b>HH:MM-HH:MM</b> — name`, `○ name`)
and the short-lived v2 line form (`○ [slot] <b>segs</b> — name`) still parse; everything renders as a table.

 tl_line.py rows BODY DAY # list parsed rows of one day
 tl_line.py judge BODY DAY [NAME...] # (re)compute the on-time flag of closed rows (close does it automatically)
 tl_line.py start BODY DAY NAME HH:MM [--slot HH:MM-HH:MM] # ○/⊘ row → ◐ with a new open segment; unknown name → new row;
 # already ◐ → no-op at the same time, refused at another
 tl_line.py close BODY DAY HH:MM --status done|pause [--name NAME] [--note TEXT]
 tl_line.py drop BODY DAY NAME... # delete obsolete ○ rows (refuses ◐ ● ⊘)
 tl_line.py move BODY DAY NAME HH:MM-HH:MM # give one ○ row a new planned slot
 tl_line.py reflow BODY DAY [--now HH:MM] # re-slot displaced ○ rows (start/close run this on today automatically)
 tl_line.py render BODY [--merge DAY...] # canonical re-render (v1 → table); --merge joins split rows of a task
All body commands print the FULL new body to stdout; never write a partial body back.
The commands are thin adapters: the actions themselves live in tl_service.py, shared with the web page.
"""
from __future__ import annotations

import argparse, html, re, sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import localtz  # noqa: E402 the user's local zone: the Timeline is his wall clock
from core import timeline_conf  # noqa: E402 the user's working hours
from core import i18n  # noqa: E402 the note format's words: written in the interface language, read in any pack's


def _packs():
    return [i18n.lang()] + [c for c in i18n.LANGS if c != i18n.lang()]


def every(key):
    """A note-format fragment from every pack, the interface language first: notes written in any language still parse."""
    return "|".join(dict.fromkeys(f for f in (i18n.t(key, code=c) for c in _packs()) if f)) or "(?!)"


GLYPH = {"todo": "○", "running": "◐", "done": "●", "paused": "⊘"}
STATUS = {v: k for k, v in GLYPH.items()}
NO_SLOT = "✕"
HEADER = tuple(i18n.t("server.timeline.line.header").split("\n"))
STATE_HEADS = {i18n.t("server.timeline.line.header", code=c).split("\n")[0] for c in i18n.LANGS}   # a header row in any pack's words
FLAG_HEADER = i18n.t("server.timeline.line.flag_header")
ON_TIME, GRACE, LATE = i18n.t("server.timeline.line.on_time"), i18n.t("server.timeline.line.grace"), i18n.t("server.timeline.line.late")
FLAG_OF = {i18n.t(k, code=c): i18n.t(k) for k in ("server.timeline.line.on_time", "server.timeline.line.grace", "server.timeline.line.late") for c in i18n.LANGS}
DAY_HDR_RE = re.compile(r"<div>(?:<[^>]+>)*((?:" + every("patterns.timeline.line.weekday") + r") \(\d{1,2}/\d{1,2}\))(?:<[^>]+>)*</div>")
TABLE_RE = re.compile(r"(?:<div>)?<object>\s*<table.*?</table>\s*</object>(?:<br>)?(?:</div>)?|<table.*?</table>", re.S)
TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
LINE_ROW_RE = re.compile(
    r"^<div>([○◐●⊘•])\s*(?:\[(\d{2}:\d{2}-\d{2}:\d{2}|--)\]\s*)?(?:<b>([^<]*)</b>\s*)?(?:—\s*)?(.*?)(?:<br>)?</div>$")
SLOT_RE = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")
MOVED_RE = re.compile(r"^→\s*(\d{2}:\d{2}-\d{2}:\d{2})$")
SEG_RE = re.compile(r"^(\d{2}:\d{2})-(\d{2}:\d{2})?$")
DONE_AT_RE = re.compile(r"^-(\d{2}:\d{2})$")   # finished without a start: only the moment it was marked done
PAREN_RE = re.compile('[\uff08(][^\uff08\uff09()]*[\uff09)]')
PLACEHOLDER = i18n.t("server.timeline.line.placeholder")
PLACEHOLDERS = {i18n.t("server.timeline.line.placeholder", code=c) for c in i18n.LANGS}
# Rows Tenth Legion writes by itself for matters that popped up (tenthlegion/core/timeline_auto.py): "<matter> (<details>; auto-recorded)"
# since the marker change (the marker closes the details bracket), "<title> (auto-recorded · <source>)" before.
# They are background work beside the user's own: never an obstacle in reflow, never filling an idle hole in the review line.
AUTO_RE = re.compile(every("patterns.timeline.line.auto"))


class AnyRx:
    """A recognizer whose groups differ by language: the interface language's pattern, plus (EVERY, for note formats)
 every other pack's; search / match return the first hit, sub applies each in turn (an empty value takes no part)."""

    def __init__(self, key, flags=0, every=False):
        frags = (i18n.t(key, code=c) for c in (_packs() if every else [i18n.lang()]))
        self.rxs = [re.compile(f, flags) for f in dict.fromkeys(f for f in frags if f)]

    def search(self, text):
        return next((m for m in (r.search(text) for r in self.rxs) if m), None)

    def match(self, text):
        return next((m for m in (r.match(text) for r in self.rxs) if m), None)

    def sub(self, repl, text):
        for r in self.rxs:
            text = r.sub(repl, text)
        return text


def marks(key):
    """A note marker (the summary or review label) in every pack's words, for readers; writers use i18n.t(key)."""
    return tuple(dict.fromkeys(i18n.t(key, code=c) for c in _packs()))


@dataclass
class Row:
    status: str
    slot: str | None
    segs: list = field(default_factory=list)   # [(start, end_or_None)]
    name: str = ""
    flag: str = ""                             # on-time column: ON_TIME / GRACE / LATE / NO_SLOT, "" = not judged
    plan: str | None = None                    # original slot kept when the row was re-slotted after it lapsed
    done_at: str | None = None                 # ● marked done without ever being started: no segment, no start time

    @property
    def base(self):
        return self.plan or self.slot

    @property
    def open(self):
        return bool(self.segs) and self.segs[-1][1] is None

    @property
    def key(self):
        t = self.slot[:5] if self.slot else (self.segs[0][0] if self.segs else self.done_at)
        return None if t is None else hm(t)

    def minutes(self):
        return sum(max(0, hm(b) - hm(a)) for a, b in self.segs if b)


@dataclass
class Day:
    header: str
    rows: list = field(default_factory=list)
    extras: list = field(default_factory=list)   # raw <div> lines after the table: the summary and review lines, anything unknown


@dataclass
class Doc:
    head: list                                    # raw lines before the first day (title + blank)
    days: list


def is_auto(r):
    return bool(AUTO_RE.search(r.name))


def hm(t):
    return int(t[:2]) * 60 + int(t[3:])


def norm(name):
    return re.sub(r"\s+", "", PAREN_RE.sub("", html.unescape(name))).strip('\uff1a:\uff0c,\u3002 ')


def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\u2060", "").strip()


def cell_lines(cell):
    cell = re.sub(r"</div>\s*<div[^>]*>|<br\s*/?>", "\n", cell)
    return [l for l in (strip_tags(x) for x in cell.split("\n")) if l]


def parse_segs(lines):
    segs = []
    for s in lines:
        for part in s.split(","):
            m = SEG_RE.match(part.strip())
            if m:
                segs.append((m.group(1), m.group(2)))
    return segs


def parse_done_at(lines):
    return next((m.group(1) for m in (DONE_AT_RE.match(l.strip()) for l in lines) if m), None)


def row_from_cells(cells):
    if len(cells) < 4:
        return None
    st, sl, ac, *rest = (cell_lines(c) for c in cells[:5])
    fl, nm = rest if len(rest) == 2 else ([], rest[0])
    if st[:1] and st[0] in STATE_HEADS:
        return None
    status = STATUS.get(st[0][0] if st else "○", "todo")
    slot = sl[0] if sl and SLOT_RE.match(sl[0]) else None
    moved = MOVED_RE.match(sl[1]) if slot and len(sl) > 1 else None
    plan, slot = (slot, moved.group(1)) if moved else (None, slot)
    return Row(status, slot, parse_segs(ac), "".join(nm), FLAG_OF.get("".join(fl), "".join(fl)), plan, parse_done_at(ac))   # notes rendered before 2026-09-24 split the task into paragraphs


def parse_line_row(line):
    m = LINE_ROW_RE.match(line.strip())
    if not m:
        return None
    glyph, slot, segtxt, name = m.groups()
    segs = parse_segs([segtxt or ""])
    if segtxt and segtxt.strip() and not segs:
        return None
    name = name.strip()
    if glyph == "•":
        status = "todo" if not segs else ("running" if segs[-1][1] is None else ("paused" if "⏸" in name else "done"))
    else:
        status = STATUS[glyph]
    return Row(status, slot if slot and SLOT_RE.match(slot) else None, segs, name)


def parse_body(body):
    heads = list(DAY_HDR_RE.finditer(body))
    head = body[: heads[0].start()].rstrip("\n").split("\n") if heads else body.split("\n")
    days = []
    for i, m in enumerate(heads):
        sec = body[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(body)]
        day = Day(m.group(1))
        for t in TABLE_RE.findall(sec):
            for tr in TR_RE.findall(t):
                r = row_from_cells(TD_RE.findall(tr))
                if r:
                    day.rows.append(r)
        rest = TABLE_RE.sub("\n", sec)
        for line in rest.split("\n"):
            line = re.sub(r"<br></div>$", "</div>", line.strip())
            if not line or line in ("<div><br></div>", "<div></div>"):
                continue
            r = parse_line_row(line)
            if r:
                day.rows.append(r)
            else:
                day.extras.append(line)
        days.append(day)
    return Doc([l for l in head if l.strip()] if heads else head, days)


def esc(s):
    return s if "<" in s else html.escape(s, quote=False)


# Notes ignores width attributes on import and sizes each column from the character count of its longest
# paragraph, capped at ~2.5x the minimum (measured). Invisible U+2060 in the header therefore pins
# the task column at that cap on every day; each header cell gets one so all cells share the fallback line height.
FILLER, TASK_FILL = "\u2060", 240


def td(lines, bold=False, align=None):
    tag = f'<td align="{align}">' if align else "<td>"
    if not lines:
        return tag + "<br></td>"
    return tag + "".join(f"<div>{'<b>' if bold else ''}{esc(l)}{'</b>' if bold else ''}</div>\n" for l in lines) + "</td>"


def render_row(r, flagged=False):
    segs = [f"{a}-{b or ''}" for a, b in r.segs] or ([f"-{r.done_at}"] if r.done_at else [])
    slot = [r.plan, "→" + r.slot] if r.plan and r.slot and r.plan != r.slot else [r.slot or NO_SLOT]
    cells = [[GLYPH[r.status]], slot, segs, [r.name]]
    if flagged:
        cells.insert(3, [r.flag] if r.flag else [])
    return "<tr>" + "".join(td(c, align="center") for c in cells) + "</tr>"


def render_day(day):
    out = [f"<div>{day.header}</div>"]
    if day.rows:
        out.append('<div><object><table cellspacing="0" cellpadding="0">\n<tbody>')
        flagged = any(r.flag for r in day.rows)   # days before the on-time rule keep their 4-column table
        heads = list(HEADER[:3]) + [FLAG_HEADER] * flagged + [HEADER[3]]
        fills = [FILLER] * (len(heads) - 1) + [FILLER * TASK_FILL]
        out.append("<tr>" + "".join(td([h + f], bold=True, align="center") for h, f in zip(heads, fills)) + "</tr>")
        out.extend(render_row(r, flagged) for r in day.rows)
        out.append("</tbody>\n</table></object><br></div>")
    out.extend(day.extras)
    return "\n".join(out)


def render_body(doc):
    parts = list(doc.head)
    if parts and parts[-1] != "<div><br></div>" and doc.days:
        parts.append("<div><br></div>")
    for i, d in enumerate(doc.days):
        if i:
            parts.append("<div><br></div>")
        parts.append(render_day(d))
    return "\n".join(parts)


def day_part(header):
    """The "(M/D)" of a day header: a note written in another language pack has the same date part."""
    i = header.rfind(" (")
    return header[i:] if i >= 0 else header


def day_in(doc, header):
    """The day of DOC that HEADER names, also when the note was written in another interface language; None without one."""
    return next((d for d in doc.days if day_part(d.header) == day_part(header)), None)


def find_day(doc, day):
    hit = [d for d in doc.days if d.header == day] or [d for d in doc.days if day_part(d.header) == day_part(day)]
    if len(hit) != 1:
        sys.exit(f"day header {day!r} found {len(hit)} times (need exactly 1)")
    return hit[0]


def insert_row(day, row):
    """Insert chronologically; None-key rows go to the bottom; the seeded placeholder is dropped."""
    day.rows = [r for r in day.rows if r.name not in PLACEHOLDERS]
    pos = 0
    for i, r in enumerate(day.rows):
        if row.key is None or (r.key is not None and r.key <= row.key):
            pos = i + 1
    day.rows.insert(pos, row)


def sort_rows(day):
    day.rows.sort(key=lambda r: (r.key if r.key is not None else 10**6))


def find_rows(day, name, statuses=None):
    rows = [r for r in day.rows if not statuses or r.status in statuses]
    exact = [r for r in rows if r.name == name or norm(r.name) == norm(name)]
    if exact:
        return exact
    n = norm(name)
    return [r for r in rows if n and (n in norm(r.name) or norm(r.name) in n)]


def load(path):
    return parse_body(open(path, encoding="utf-8").read())


def emit(doc):
    sys.stdout.write(render_body(doc))


# Single source of the work day for every planner (tl_line reflow, timeline-plan tl_slot/tl_plan).
# Config timeline.windows; the day ends with the last one.
WINDOWS = timeline_conf.windows()
DAY_END = WINDOWS[-1][1]
GAP, RUN_MIN, RUN_AHEAD, MIN_FIT = 5, 30, 15, 15
FIXED_RE = re.compile(i18n.pattern("patterns.timeline.line.fixed"))


def fmt(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def rec_now():
    """Now on the user's wall clock (core/localtz.py; the configured home zone unless the user is away). The old name is kept as the one
 every caller goes through, so a test that freezes tl_line.sgt_now freezes them all."""
    return localtz.now()


def local_now():
    return rec_now()


def is_today(day):
    n = rec_now(); return day.header.endswith(f"({n.month}/{n.day})")


def reslot(day, r, new, force=False):
    """Change a ○ row's slot; its first lapsed slot survives as r.plan so the review can still see what was planned.
 Kept when forced (reflow: the plan broke) or when the old slot had already started on today's clock."""
    if r.slot and not r.plan and (force or (is_today(day) and hm(r.slot[:5]) < now_min())):
        r.plan = r.slot
    r.slot = new
    if r.plan == r.slot:
        r.plan = None


def now_min():
    n = rec_now(); return n.hour * 60 + n.minute


def reflow(day, now):
    """Re-slot ○ rows whose plan is already past or collides with real work; started/finished rows are never touched.

 A running row is assumed to occupy at least RUN_MIN minutes and to continue RUN_AHEAD minutes past now.
 Displaced rows keep their order and planned length and go to the first free gap after now inside WINDOWS;
 if no gap is long enough, the row is shortened into the largest gap of >= MIN_FIT minutes and >= half its length.
 Rows that still do not fit are KEPT (tomorrow's carry re-plans them): lack of room is never a reason to delete.
 Rows outside the windows or with a fixed time (exam, interview, flight) are reported, never moved."""
    busy = []
    for r in day.rows:
        if is_auto(r):
            continue
        for x, y in r.segs:
            busy.append((hm(x), hm(y) if y else max(hm(x) + RUN_MIN, now + RUN_AHEAD)))
    in_win = lambda a, b: any(w0 <= a and b <= w1 for w0, w1 in WINDOWS)
    clash = lambda a, b: next((y for x, y in busy if x < b and a < y), None)
    displaced, notes = [], []
    for r in day.rows:
        if r.status != "todo" or not r.slot:
            continue
        a, b = hm(r.slot[:5]), hm(r.slot[6:])
        if a >= now and clash(a, b) is None:
            continue
        if FIXED_RE.search(r.name) or not in_win(a, b):
            notes.append(f"reflow: FIXED, not moved, needs a decision: [{r.slot}] {r.name}")
        else:
            displaced.append(r)
    for r in day.rows:   # rows that stay put are obstacles for the displaced ones
        if r.status == "todo" and r.slot and r not in displaced:
            busy.append((hm(r.slot[:5]), hm(r.slot[6:])))
    cursor = now + GAP
    for r in sorted(displaced, key=lambda r: hm(r.slot[:5])):
        need, old, placed = hm(r.slot[6:]) - hm(r.slot[:5]), r.slot, None
        gaps = free_gaps(busy, cursor)
        placed = next(((a, a + need) for a, b in gaps if b - a >= need), None)
        if not placed:
            a, b = max(gaps, key=lambda g: g[1] - g[0], default=(0, 0))
            if b - a >= max(MIN_FIT, need // 2):
                placed = (a, b)
        if not placed:
            notes.append(f"reflow: NO ROOM today, KEEP the row (carry moves it tomorrow; never drop it): [{old}] {r.name}")
            continue
        reslot(day, r, f"{fmt(placed[0])}-{fmt(placed[1])}", force=True); busy.append(placed); cursor = placed[1] + GAP
        short = f" (shortened {need}->{placed[1] - placed[0]} min)" if placed[1] - placed[0] < need else ""
        notes.append(f"reflow: moved {r.name}: {old} -> {r.slot}{short}")
    sort_rows(day)
    return notes


def free_gaps(busy, start):
    """Free intervals inside WINDOWS from start on, GAP minutes clear of every busy interval."""
    out = []
    for w0, w1 in WINDOWS:
        t = max(w0, start)
        for x, y in sorted(busy):
            if y + GAP <= t or x >= w1:
                continue
            if x - GAP > t:
                out.append((t, min(x - GAP, w1)))
            t = max(t, y + GAP)
        if t < w1:
            out.append((t, w1))
    return [(a, b) for a, b in out if b > a]


# Punctuality: a row is on time when its first actual start and last actual end are each at most
# TOLERANCE minutes after its planned slot (early is fine); the first late row of a day is GRACE, every later one LATE.
TOLERANCE = 2
FLAG_FROM = datetime(2026, 10, 6, 10, 7, tzinfo=localtz.STORE)   # the rule starts with the 2nd task of 10/6


def day_date(day):
    """Calendar date of a day header; the year is the one that puts it nearest to today (headers carry no year)."""
    m, d = map(int, re.search(r"\((\d{1,2})/(\d{1,2})\)", day.header).groups())
    today = rec_now().date()
    return min((today.replace(year=y, month=m, day=d) for y in (today.year - 1, today.year, today.year + 1)),
               key=lambda x: abs((x - today).days))


#: an interview running past its slot is the other side's doing, so its end is never late.
# Written tests (written exams / online tests) are often self-paced, so they count only when the row states the session window itself.
INTERVIEW_RE = re.compile(i18n.pattern("patterns.timeline.line.interview"))
EXAM_RE = re.compile(i18n.pattern("patterns.timeline.line.exam"))
SESSION_WINDOW_RE = re.compile(i18n.pattern("patterns.timeline.line.session_window"))
NOT_SESSION_RE = re.compile(i18n.pattern("patterns.timeline.line.not_session"))


def other_side_session(r):
    """An interview (or a written test with a stated window) itself, not the prep, lookup or confirmation around it."""
    if NOT_SESSION_RE.search(r.name):
        return False
    core = short_name(r)
    return bool(INTERVIEW_RE.search(core) or EXAM_RE.search(core) and SESSION_WINDOW_RE.search(r.name))


def lateness(r):
    """(start delay, end delay) in minutes against the planned slot; None when the row has no plan or is not closed.
 The end delay of an other-side session counts as 0."""
    if not r.slot or not r.segs or r.open:
        return None
    end = 0 if other_side_session(r) else hm(r.segs[-1][1]) - hm(r.slot[6:])
    return hm(r.segs[0][0]) - hm(r.slot[:5]), end


def judge(day, row):
    """Set row.flag; GRACE goes to the day's first late row, so a re-closed row keeps the grace it already holds."""
    if not row.segs or row.open:
        return
    start = datetime.combine(day_date(day), datetime.strptime(row.segs[0][0], "%H:%M").time(), FLAG_FROM.tzinfo)
    if start < FLAG_FROM:
        return
    late = lateness(row)
    if late is None:
        row.flag = NO_SLOT
    elif max(late) <= TOLERANCE:
        row.flag = ON_TIME
    else:
        row.flag = LATE if any(r.flag == GRACE for r in day.rows if r is not row) else GRACE


IDLE_MIN = 15   # idle stretches and gaps between planned slots shorter than this are ordinary switching time


SEP_CHAR, COMMA_CHAR = i18n.t("server.timeline.line.review_sep_char"), i18n.t("server.timeline.line.comma_char")
LIST_SEP = i18n.t("server.timeline.line.list_sep")
START_END = tuple(i18n.t("server.timeline.line.start_end").split("\n"))
CONT_RE = re.compile(every("patterns.timeline.line.cont"))
PAUSED_TAILS = {i18n.t("server.timeline.line.paused_tail", code=c) for c in i18n.LANGS} - {""}


def short_name(r):
    return PAREN_RE.sub("", r.name).strip().replace(SEP_CHAR, COMMA_CHAR)   # a full-width semicolon separates the parts of the review line


def idle_text(day, until=None):
    """The idle part of the review line, measured against the ORIGINAL schedule (row.base), not the reflowed one:
 'N idle gaps: 09:30-11:40 (originally A -> done at 14:05, B -> not done), ...'. Planned time in which no row had an actual segment;
 reflow moving the work elsewhere keeps the day honest going forward but does not erase the hole."""
    if day_date(day) > rec_now().date():
        return ""
    planned = sorted((hm(r.base[:5]), hm(r.base[6:])) for r in day.rows if r.base and not r.done_at)   # done, time unknown
    blocks = []
    for a, b in planned:
        if blocks and a - blocks[-1][1] < IDLE_MIN:
            blocks[-1][1] = max(blocks[-1][1], b)
        else:
            blocks.append([a, b])
    if until is None and is_today(day):
        until = now_min()
    worked = sorted((hm(x), hm(y) if y else (until or hm(x))) for r in day.rows if not is_auto(r) for x, y in r.segs)
    holes = []
    for a, b in blocks:
        b = min(b, until) if until is not None else b
        for x, y in worked:
            if y <= a or x >= b:
                continue
            if x - a >= IDLE_MIN:
                holes.append((a, x))
            a = max(a, y)
        if b - a >= IDLE_MIN:
            holes.append((a, b))
    items = []
    for a, b in holes:
        fate = []
        for r in day.rows:
            if not r.base or not (hm(r.base[:5]) < b and a < hm(r.base[6:])):
                continue
            later = [x for x, _ in r.segs if hm(x) >= b]
            fate.append(i18n.t("server.timeline.line.fate_later", short_name=short_name(r), later=later[0]) if later else
                        i18n.t("server.timeline.line.fate_never", short_name=short_name(r)) if not r.segs else short_name(r))
        items.append(f"{fmt(a)}-{fmt(b)}" + (i18n.t("server.timeline.line.fate_list", join=LIST_SEP.join(fate)) if fate else ""))
    return i18n.t("server.timeline.line.idle_head", len=len(items)) + LIST_SEP.join(items) if items else ""


def overtime_text(day):
    """The overtime part of the review line: 'N rows overtime: A (started x late, ended y min late), ...'; empty when nothing is LATE."""
    items = []
    for r in day.rows:
        if r.flag != LATE:
            continue
        late = lateness(r) or (0, 0)
        parts = [i18n.t("server.timeline.line.late_part", k=k, v=v) for k, v in zip(START_END, late) if v > TOLERANCE]
        items.append(i18n.t("server.timeline.line.late_item", short_name=short_name(r), join=LIST_SEP.join(parts)))
    return i18n.t("server.timeline.line.late_head", len=len(items)) + LIST_SEP.join(items) if items else ""


def review_text(day):
    """Generated part of the review line: idle stretches against the original plan, then overtime rows, joined by a semicolon."""
    return i18n.t("server.timeline.line.review_sep").join(p for p in (idle_text(day), overtime_text(day)) if p)


def stale_elsewhere(doc, day, row):
    """A one-off task just finished but still planned on another day (e.g. a carried-over exam): candidate to drop.
 Names planned on 2+ other days are recurring (job applications, practice review) and not reported."""
    n = norm(row.name)
    hits = [(d, r) for d in doc.days if d is not day for r in d.rows if r.status == "todo" and norm(r.name) == n]
    return [f"stale? {d.header} ○ [{r.slot or NO_SLOT}] {r.name}" for d, r in hits] if len(hits) == 1 else []


def auto_reflow(doc, day, extra=()):
    if is_today(day):
        n = rec_now(); extra = list(extra) + reflow(day, n.hour * 60 + n.minute)
    for line in extra:
        sys.stderr.write(line + "\n")


def _run(action, a, *args, **kw):
    """Load BODY, apply one tl_service action, print the full new body; refusals exit 1 with the message."""
    import tl_service   # lazy: tl_service imports this module
    doc = tl_service.tl_line.load(a.body)
    try:
        action(tl_service)(doc, *args, log=lambda line: sys.stderr.write(line + "\n"), **kw)
    except tl_service.ActionError as e:
        sys.exit(str(e))
    sys.stdout.write(tl_service.tl_line.render_body(doc))


def cmd_reflow(a):
    _run(lambda s: s.reflow, a, a.day, a.now)


def cmd_rows(a):
    day = find_day(load(a.body), a.day)
    for i, r in enumerate(day.rows):
        segs = ", ".join(f"{x}-{y or ''}" for x, y in r.segs) or (f"-{r.done_at}" if r.done_at else "-")
        slot = f"{r.plan}→{r.slot}" if r.plan else (r.slot or NO_SLOT)
        print(f"{i}\t{r.status:7}\t{slot:11}\t{segs:24}\t{r.flag or '-':3}\t{r.name}")


def cmd_start(a):
    _run(lambda s: s.start, a, a.day, a.name, a.time, a.slot)


def cmd_close(a):
    _run(lambda s: s.close, a, a.day, a.time, a.status, a.name, a.note)


def cmd_judge(a):
    _run(lambda s: s.judge, a, a.day, a.names)


def cmd_drop(a):
    _run(lambda s: s.drop, a, a.day, a.names)


def cmd_move(a):
    _run(lambda s: s.move, a, a.day, a.name, a.slot)


def merge_day(day):
    """v1 -> v2 one-off: rows of the same task split by continue/pause marks become one row with several segments."""
    groups = {}
    for r in day.rows:
        r.name = CONT_RE.sub("", r.name)
        groups.setdefault(norm(r.name), []).append(r)
    merged = []
    for rs in groups.values():
        if len(rs) == 1 or any(not r.segs for r in rs):
            merged.extend(rs); continue
        rs.sort(key=lambda r: hm(r.segs[0][0]))
        base = PAREN_RE.sub("", rs[0].name)
        info = [p for r in rs for p in PAREN_RE.findall(r.name) if not re.match('[\uff08(]\\s*[\u23f8\u2705]', p)]
        tails = [p for r in rs for p in PAREN_RE.findall(r.name) if re.match('[\uff08(]\\s*[\u23f8\u2705]', p) and p not in PAUSED_TAILS]
        keep = list(dict.fromkeys(info + tails))
        merged.append(Row(rs[-1].status, rs[0].slot, [sg for r in rs for sg in r.segs], base + "".join(keep)))
    day.rows = merged
    sort_rows(day)


def cmd_render(a):
    _run(lambda s: lambda doc, days, log: s.merge(doc, days), a, a.merge)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("rows"); q.add_argument("body"); q.add_argument("day"); q.set_defaults(f=cmd_rows)
    q = sub.add_parser("start"); q.add_argument("body"); q.add_argument("day"); q.add_argument("name"); q.add_argument("time")
    q.add_argument("--slot"); q.set_defaults(f=cmd_start)
    q = sub.add_parser("close"); q.add_argument("body"); q.add_argument("day"); q.add_argument("time")
    q.add_argument("--status", choices=["done", "pause"], required=True); q.add_argument("--name"); q.add_argument("--note")
    q.set_defaults(f=cmd_close)
    q = sub.add_parser("judge"); q.add_argument("body"); q.add_argument("day"); q.add_argument("names", nargs="*")
    q.set_defaults(f=cmd_judge)
    q = sub.add_parser("drop"); q.add_argument("body"); q.add_argument("day"); q.add_argument("names", nargs="+")
    q.set_defaults(f=cmd_drop)
    q = sub.add_parser("move"); q.add_argument("body"); q.add_argument("day"); q.add_argument("name"); q.add_argument("slot")
    q.set_defaults(f=cmd_move)
    q = sub.add_parser("reflow"); q.add_argument("body"); q.add_argument("day"); q.add_argument("--now")
    q.set_defaults(f=cmd_reflow)
    q = sub.add_parser("render"); q.add_argument("body"); q.add_argument("--merge", nargs="*"); q.set_defaults(f=cmd_render)
    a = p.parse_args(); a.f(a)


if __name__ == "__main__":
    main()
