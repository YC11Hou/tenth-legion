#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Timeline application service: every Timeline action and view is implemented once, here.

Adapters only translate their input and format the output:
 tl_line.py / tl_ops.py CLI used by the /timeline skill and the heartbeat (arguments and output unchanged)
 tenthlegion/web the interactive page (JSON in, JSON out)

Layers inside this module:
 document actions pure transforms on a parsed tl_line.Doc (start, close, drop, move, reflow, judge, summary)
 note access find week notes, read bodies (notes_store.py: local week files or Apple Notes)
 transactions one action = one locked read -> transform -> guarded write -> readback (note_write.py)
 views structured snapshots of a day / week for display

Parsing and rendering stay in tl_line.py; writing stays in note_write.py. Python 3.9 compatible because the
Tenth Legion service (Apple CLT python) imports it.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "notes-ops"))
import note_write  # noqa: E402 the single write path for note bodies (lock + freshness + readback)
import notes_store  # noqa: E402 where the week notes are kept
import tl_line     # noqa: E402 document model
from core import i18n, owner, timeline_conf  # noqa: E402 on sys.path via tl_line; note words written in the interface language, read in every pack's

TZ = tl_line.localtz.zone()   # his zone when this process loaded; live reads go through tl_line.sgt_now
FOLDER = note_write.timeline_folder()   # TL_FOLDER in tests: a throwaway folder
# (?!<bracket>): notes note_write.recreate retired (DEAD_PREFIX) keep their week title after the prefix.
TITLE_RE = tl_line.AnyRx("patterns.timeline.svc.title", every=True)
DAY_RE = re.compile(r"<div>((?:" + tl_line.every("patterns.timeline.line.weekday") + r") \(\d{1,2}/\d{1,2}\))(?:<br>)?</div>")
REVIEW_RE = tl_line.AnyRx("patterns.timeline.svc.review_gen", every=True)   # generated parts, regenerated every time


class ActionError(Exception):
    """An action refused or failed; the message is what the CLI prints before exiting 1."""


class NoWeek(ActionError):
    """No week note covers the day: nothing is wrong, the log has not been started (a new user) or the week is not made yet."""

    def __init__(self):
        super().__init__(i18n.t("server.timeline.week.none"))


def _quiet(_line):
    pass


# ---------------------------------------------------------------- document actions

def find_day(doc, day):
    hit = [d for d in doc.days if d.header == day] or [d for d in doc.days if tl_line.day_part(d.header) == tl_line.day_part(day)]
    if len(hit) != 1:
        raise ActionError(i18n.t("server.timeline.err.day", day=repr(day), n=len(hit)))
    return hit[0]


def auto_reflow(day, extra=(), log=_quiet):
    if tl_line.is_today(day):
        n = tl_line.rec_now()
        extra = list(extra) + tl_line.reflow(day, n.hour * 60 + n.minute)
    for line in extra:
        log(line)


def start(doc, day_header, name, time, slot=None, log=_quiet):
    """○/⊘ row matching NAME -> ◐ with a new open segment; no match -> new ◐ row at its chronological place.
 A task has at most one open row: starting one that is already running is a no-op at the same time (a double
 press, two adapters at once) and refused at another time, never a second ◐ row."""
    day = find_day(doc, day_header)
    same = lambda rows: [r for r in rows if tl_line.norm(r.name) == tl_line.norm(name)]
    planned = same(r for r in day.rows if r.status in ("todo", "paused"))
    running = same(r for r in day.rows if r.status == "running") if planned else tl_line.find_rows(day, name, {"running"})
    if running:
        r = running[0]
        if len(running) == 1 and r.segs[-1][0] == time:
            log(f"start: already running since {time} → {r.name}")
            return
        raise ActionError(i18n.t("server.timeline.err.running", at=r.segs[-1][0], name=r.name))
    hits = tl_line.find_rows(day, name, {"todo", "paused"})
    if len(hits) > 1:
        raise ActionError(i18n.t("server.timeline.err.ambiguous", rows=" | ".join(r.name for r in hits), who=owner.ref()))
    if hits:
        r = hits[0]
        r.status, r.segs = "running", r.segs + [(time, None)]
        if slot:
            r.slot = slot
        day.rows.remove(r)
        tl_line.insert_row(day, r)
        log(f"start: resumed/converted row → {r.name}")
    else:
        tl_line.insert_row(day, tl_line.Row("running", slot, [(time, None)], name))
        log(f"start: new row → {name}")
    auto_reflow(day, log=log)


def collapse_open(day, rows, log=_quiet):
    """Several open rows of one task (written before start enforced one): keep the planned one, fold the others'
 segments into it, earliest open start wins; returns the kept row."""
    keep = next((r for r in rows if r.slot), rows[0])
    closed = [sg for r in rows for sg in r.segs if sg[1]]
    opened = min((r.segs[-1][0] for r in rows), key=tl_line.hm)
    keep.segs = sorted(set(closed), key=lambda sg: tl_line.hm(sg[0])) + [(opened, None)]
    for r in rows:
        if r is not keep:
            day.rows.remove(r)
    log(f"close: merged {len(rows)} open rows of one task → {keep.name}")
    return keep


PAUSE_LEN_RE = tl_line.AnyRx("patterns.timeline.svc.pause_len")
RESUMED_AT_RE = tl_line.AnyRx("patterns.timeline.svc.resumed_at")
TIME_HINT_RE = re.compile(i18n.pattern("patterns.timeline.svc.time_hint"))
DONE_NOTE, PAUSED_NOTE = "server.timeline.svc.done_note", "server.timeline.svc.paused_note"
PAUSED_TAIL = i18n.t("server.timeline.line.paused_tail")


def note_times(r, note, log=_quiet):
    """Apply a time correction stated in a closing note to the last segment ("actually it only paused 6 minutes" -> it resumed
 6 min after the previous segment ended; "continued at 14:42" -> it resumed at 14:42); free text is left alone."""
    begin, end = r.segs[-1]
    prev_end = tl_line.hm(r.segs[-2][1]) if len(r.segs) > 1 else None
    new, m = None, PAUSE_LEN_RE.search(note)
    if m and prev_end is not None:
        new = prev_end + int(m.group(1))
    elif (m := RESUMED_AT_RE.search(note)):
        new = int(m.group(1)) * 60 + int(m.group(2))
    if new is None:
        if TIME_HINT_RE.search(note):
            log(f"note: no time correction recognised, kept as text only → {note}")
        return
    if not (prev_end or 0) <= new <= tl_line.hm(end):
        raise ActionError(i18n.t("server.timeline.err.outside", at=tl_line.fmt(new), begin=tl_line.fmt(prev_end or 0), end=end, note=note))
    r.segs[-1] = (tl_line.fmt(new), end)
    log(f"note: segment start {begin} → {tl_line.fmt(new)}")


def close(doc, day_header, time, status, name=None, note=None, log=_quiet):
    """Close the open row (the latest started one unless NAME is given): status 'done' (●) or 'pause' (⊘).
 'done' with NAME also takes a ○ row that was never started (done directly); that row, and one started and
 closed in the same minute, records only the moment it was marked done (replaces an earlier backfill)."""
    day = find_day(doc, day_header)
    if name:
        hits = tl_line.find_rows(day, name, {"running"})
        if len(hits) > 1 and len({tl_line.norm(r.name) for r in hits}) == 1:
            hits = [collapse_open(day, hits, log)]
    else:
        hits = sorted((r for r in day.rows if r.status == "running"), key=lambda r: tl_line.hm(r.segs[-1][0]))[-1:]
    if not hits and name and status == "done":
        hits = tl_line.find_rows(day, name, {"todo"})[:2]
        if len(hits) == 1:
            return done_directly(doc, day, hits[0], time, note, log)
    if len(hits) != 1:
        raise ActionError(i18n.t("server.timeline.err.one_open", n=len(hits), rows=" | ".join(r.name for r in hits)))
    r = hits[0]
    if tl_line.hm(time) < tl_line.hm(r.segs[-1][0]):
        raise ActionError(i18n.t("server.timeline.err.end_before", end=time, start=r.segs[-1][0]))
    if status == "done" and r.segs == [(time, None)]:
        r.segs = []
        return done_directly(doc, day, r, time, note, log)
    r.segs[-1] = (r.segs[-1][0], time)
    if note:
        note_times(r, note, log)
    r.status = "done" if status == "done" else "paused"
    if r.status == "done":
        r.name = r.name.replace(PAUSED_TAIL, "")
    tl_line.judge(day, r)
    if r.flag:
        log(f"judge: {r.name} -> {r.flag} {tl_line.lateness(r) or ''}")
    if note:
        r.name += i18n.t(DONE_NOTE, note=note) if status == "done" else i18n.t(PAUSED_NOTE, note=note)
    elif status == "pause":
        r.name += PAUSED_TAIL
    auto_reflow(day, tl_line.stale_elsewhere(doc, day, r) if r.status == "done" else (), log=log)


def done_directly(doc, day, r, time, note=None, log=_quiet):
    """Done mark with only the moment it was marked done: no start is invented and the row gets no on-time flag."""
    r.status, r.done_at = "done", time
    if note:
        r.name += i18n.t(DONE_NOTE, note=note)
    log(f"close: done without a start at {time} → {r.name}")
    auto_reflow(day, tl_line.stale_elsewhere(doc, day, r), log=log)


def reopen(doc, day_header, name, end, note, log=_quiet):
    """Undo a pause written by the voice recorder (core/timeline_voice.py) when he talks on within the break: the ⊘ row NAME
 whose last segment ends at END and whose name ends with "(paused: NOTE)" runs again from that segment's start."""
    day = find_day(doc, day_header)
    tail = i18n.t(PAUSED_NOTE, note=note)
    hits = [r for r in day.rows if r.status == "paused" and r.name.endswith(tail) and r.segs and r.segs[-1][1] == end
            and plan_name(r.name[:-len(tail)]).strip() == plan_name(name).strip()]
    if len(hits) != 1:
        raise ActionError(i18n.t("server.timeline.err.no_paused", end=end, tail=tail, name=name))
    r = hits[0]
    r.name, r.status, r.segs[-1] = r.name[:-len(tail)], "running", (r.segs[-1][0], None)
    log(f"reopen: {r.name} running again since {r.segs[-1][0]}")


def judge(doc, day_header, names=(), log=_quiet):
    """Recompute flags of closed rows in chronological order (backfill / repair); untouched rows keep theirs."""
    day = find_day(doc, day_header)
    wanted = {tl_line.norm(n) for n in names}
    rows = sorted((r for r in day.rows if r.segs and not r.open), key=lambda r: tl_line.hm(r.segs[0][0]))
    rows = [r for r in rows if not wanted or tl_line.norm(r.name) in wanted]
    for r in rows:
        r.flag = ""
    for r in rows:
        tl_line.judge(day, r)
        log(f"judge: {r.name} -> {r.flag or '(exempt)'} {tl_line.lateness(r) or ''}")


def drop(doc, day_header, names, log=_quiet):
    """Delete obsolete ○ rows; rows that were started/finished are history and never deleted."""
    day = find_day(doc, day_header)
    for name in names:
        hits = tl_line.find_rows(day, name)
        if len(hits) != 1:
            raise ActionError(i18n.t("server.timeline.err.one_row", name=repr(name), n=len(hits), rows=" | ".join(r.name for r in hits)))
        if hits[0].status != "todo":
            raise ActionError(i18n.t("server.timeline.err.only_todo", name=repr(hits[0].name), status=i18n.t("server.timeline.status." + hits[0].status)))
        day.rows.remove(hits[0])
        log(f"drop: {hits[0].name}")


def rezone(doc, day_header, src, dst, log=_quiet):
    """Rewrite one day's clock times (slots, original slots, segments, done-at) from zone SRC to zone DST, the same
 instants on the new wall clock: run when the user's local zone changes (./tenthlegionctl tz set). A time
 that would leave the day is clamped to 00:00 / 23:59 and reported."""
    day = find_day(doc, day_header)
    d = tl_line.day_date(day)
    a, b = tl_line.localtz.resolve(src), tl_line.localtz.resolve(dst)

    def conv(t):
        if not t:
            return t
        there = datetime(d.year, d.month, d.day, int(t[:2]), int(t[3:5]), tzinfo=a).astimezone(b)
        if there.date() != d:
            log(f"rezone: {t} leaves {d} ({there:%m-%d %H:%M}), clamped")
            return "00:00" if there.date() < d else "23:59"
        return there.strftime("%H:%M")

    def conv_slot(s):
        return f"{conv(s[:5])}-{conv(s[6:11])}" if s else s

    n = 0
    for r in day.rows:
        r.slot, r.plan, r.done_at = conv_slot(r.slot), conv_slot(r.plan), conv(r.done_at)
        r.segs = [(conv(x), conv(y)) for x, y in r.segs]
        n += 1
    tl_line.sort_rows(day)
    log(f"rezone: {day_header} {n} row(s) {getattr(a, 'key', a)} -> {getattr(b, 'key', b)}")


def move(doc, day_header, name, slot, log=_quiet):
    """Give a ○ row a new planned slot and re-sort it into place."""
    day = find_day(doc, day_header)
    hits = tl_line.find_rows(day, name, {"todo"})
    if len(hits) != 1:
        raise ActionError(i18n.t("server.timeline.err.one_todo", name=repr(name), n=len(hits), rows=" | ".join(r.name for r in hits)))
    if not tl_line.SLOT_RE.match(slot):
        raise ActionError(i18n.t("server.timeline.err.bad_slot", slot=repr(slot)))
    r = hits[0]
    tl_line.reslot(day, r, slot)
    day.rows.remove(r)
    tl_line.insert_row(day, r)
    log(f"move: {r.name} -> {slot}")


def reflow(doc, day_header, now=None, log=_quiet):
    """Re-slot displaced ○ rows; NOW is HH:MM, default the current time on today and 00:00 on other days."""
    day = find_day(doc, day_header)
    if now:
        minute = tl_line.hm(now)
    elif tl_line.is_today(day):
        n = tl_line.rec_now()
        minute = n.hour * 60 + n.minute
    else:
        minute = 0
    for line in tl_line.reflow(day, minute):
        log(line)


def add_todo(doc, day_header, name, slot=None, log=_quiet):
    """New ○ row (the planning entry the web page offers); the slot is optional, ✕ when absent."""
    day = find_day(doc, day_header)
    if slot and not tl_line.SLOT_RE.match(slot):
        raise ActionError(i18n.t("server.timeline.err.bad_slot", slot=repr(slot)))
    if any(r.status == "todo" and tl_line.norm(r.name) == tl_line.norm(name) for r in day.rows):
        raise ActionError(i18n.t("server.timeline.err.exists", name=repr(name), day=day_header))
    tl_line.insert_row(day, tl_line.Row("todo", slot, [], name))
    log(f"add: {name}" + (f" [{slot}]" if slot else ""))


def log_span(doc, day_header, name, begin, end, note=None, log=_quiet):
    """Record a finished stretch in one go ("X started 9:30 ended 10:15"): start at BEGIN, close as done at END."""
    if tl_line.hm(end) < tl_line.hm(begin):
        raise ActionError(i18n.t("server.timeline.err.end_before", end=end, start=begin))
    start(doc, day_header, name, begin, log=log)
    close(doc, day_header, end, "done", name, note, log=log)


# Words that say what was done to a thing, not which thing: sharing only these is no evidence of one matter.
GENERIC_TOKENS = frozenset(i18n.t("patterns.timeline.svc.generic").split())
TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9][A-Za-z0-9_.+-]*")


def name_tokens(text, raw=False):
    """CJK bigrams (a lone character stays itself) and lower-cased latin words of a row or matter name (RAW: free text
 such as a dispatch brief, taken as is instead of normalised like a row name)."""
    out = set()
    for run in TOKEN_RE.findall(text if raw else tl_line.norm(text)):
        if run.isascii():
            out.add(run.lower())
        else:
            out |= {run[i:i + 2] for i in range(len(run) - 1)} or {run}
    return out


def same_matter(name, title):
    """A hand row NAME is the matter TITLE when at least half its own words recur in TITLE and one of the shared
 words names the thing itself (e.g. two task names sharing a noun match; two sharing only a verb do not)."""
    mine, theirs = name_tokens(name), name_tokens(title)
    shared = mine & theirs
    return bool(mine) and bool(shared - GENERIC_TOKENS) and len(shared) * 2 >= len(mine)


def covering(day, word, begin, end, title="", near=None):
    """A row not written by the auto-record that already records the matter: it names WORD (e.g. "dispatch net-doctor") and
 was worked on between BEGIN and END (HH:MM), or it is the same matter as TITLE (same_matter) and was in progress
 or worked on between BEGIN and NEAR. Either way the matter is already in his Timeline, so no auto row is needed."""
    lo, hi, w = tl_line.hm(begin), tl_line.hm(end), word.lower()
    near = min(tl_line.hm(near), hi) if near else hi
    for r in day.rows:
        if tl_line.is_auto(r):
            continue
        spans = [(tl_line.hm(a), tl_line.hm(b) if b else hi) for a, b in r.segs]
        spans += [(tl_line.hm(r.done_at),) * 2] if r.done_at else []
        if w in r.name.lower() and any(a <= hi and lo <= b for a, b in spans):
            return r
        if title and same_matter(r.name, title) and any(a <= near and lo <= b for a, b in spans):
            return r
    return None


PLAN_LEAD = 30   # minutes before a ○ row's planned start that preparing it (opening its material) already starts it
# The user's request to put a row's material in front of them ("open the two PDFs side by side in Edge"); a question whether it opens is none.
OPEN_RE = re.compile(i18n.pattern("patterns.timeline.svc.open"), re.I)
CONTEXT_RE = re.compile(r"^\s*(" + i18n.pattern("patterns.timeline.svc.context_labels") + ")" + "[\uff1a:]")


def plan_name(name):
    """A plan row's name proper: every bracketed note dropped, nested ones too."""
    while True:
        cut = tl_line.PAREN_RE.sub("", name)
        if cut == name:
            return re.split('[\uff08(]', cut)[0]
        name = cut


CLAUSE_RE = re.compile('[\u3002\uff01\uff1f!?\n\uff1b;\uff0c,\uff1a:]')
META_RE = re.compile(r"[○◐●⊘]|" + i18n.pattern("patterns.timeline.svc.meta"))   # a brief about the Timeline itself (fixing its rows) starts none of them


def asks_open(name, text):
    """Whether a dispatch brief asks to open the plan row NAME's material for him: one clause of its request lines (not its
 background / limits / rules lines) both asks to open something and names the row (plan_score), and the brief is not about the
 Timeline itself."""
    lines = [l for l in (text or "").splitlines() if not CONTEXT_RE.match(l)]
    if any(META_RE.search(l) for l in lines):
        return False
    return any(OPEN_RE.search(c) and plan_score(name, c) for l in lines for c in CLAUSE_RE.split(l))


def plan_score(name, text):
    """How many words naming the thing itself the planned row NAME (plan_name) shares with a dispatch's TEXT (title + brief);
 0 unless at least two do and they make half its words or a whole word of its own (e.g. a row title with a dash and a tilde after it
 "open this afternoon's two curated problem-type PDFs side by side in Edge")."""
    mine = name_tokens(plan_name(name))
    shared = (mine & name_tokens(text, raw=True)) - GENERIC_TOKENS
    return len(shared) if len(shared) >= 2 and (len(shared) * 2 >= len(mine) or len(shared) >= 3) else 0


def planned_row(day, text, at):
    """The day's plan row a dispatch at AT (HH:MM) serves, by its words (plan_score): a planned row already running, or a ○
 row whose slot starts at most PLAN_LEAD later and has not ended yet (or has no slot) and only when the brief asks to open
 its material for him (asks_open); the best-scoring one, None when none or a tie (the user opening the PDFs
 for the day's course row was the start of that row; work an agent does on its own for a matter, such as
 preparing an entry or sending a message, is no start of his)."""
    t, hits = tl_line.hm(at), []
    for r in day.rows:
        if tl_line.is_auto(r) or r.status not in ("todo", "running") or (r.status == "running" and not r.slot):
            continue
        if r.status == "todo" and (not asks_open(r.name, text) or r.slot and not tl_line.hm(r.slot[:5]) - PLAN_LEAD <= t <= tl_line.hm(r.slot[6:])):
            continue
        score = plan_score(r.name, text)
        if score:
            hits.append((score, r))
    hits.sort(key=lambda h: -h[0])
    return hits[0][1] if hits and (len(hits) == 1 or hits[0][0] > hits[1][0]) else None


OUR_TAILS = tuple(i18n.t("server.timeline_auto." + k) for k in ("tail_running", "tail_waiting", "tail_stopped"))   # the status notes the auto-record writes
BREAK_MIN = 10   #: his messages this many minutes apart (or more) are separate stretches (segment end = last message + 1)
SOURCE_RE = tl_line.AnyRx("patterns.timeline.svc.source", every=True)
PAREN = i18n.t("server.timeline_auto.paren")
REFS_LEAD, REF_SEP, PART_SEP = (i18n.t("server.timeline_auto." + k) for k in ("refs_lead", "list_sep", "part_sep"))
SEQ_WORDS = {i18n.t("server.timeline_auto.seq_nums", code=c).replace("{nums}", "").strip() for c in i18n.LANGS}
DETAILS_OPEN, DETAILS_CLOSE = i18n.t("server.timeline.svc.details_open"), i18n.t("server.timeline.svc.details_close")


def row_stem(name):
    """A row's matter name: the text before its first full-width bracket (the web page shows the rest as its details)."""
    return tl_line.norm(name.partition(PAREN)[0])


def _source(name):
    m = tl_line.AUTO_RE.search(name)
    m = m and SOURCE_RE.search(m.group(0))
    return m.group(1) if m else ""


def busy_spans(day, me=None):
    """[(start, end)] minutes of the closed stretches of the day's other rows that are not auto rows (his own, plan and
 voice-recorded rows): time another row already holds."""
    return sorted((tl_line.hm(a), tl_line.hm(b)) for r in day.rows if r is not me and not tl_line.is_auto(r)
                  and r.status != "todo" for a, b in r.segs if b and tl_line.hm(b) > tl_line.hm(a))


def _hm_str(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def clip_busy(segs, busy):
    """SEGS minus BUSY (busy_spans), so an auto-recorded matter never claims minutes another row already holds (the user
 e.g. a fix row's segment lay over a practice segment on another row). When every minute
 falls inside them, SEGS stay as they are: a row with no time at all would not say when it happened."""
    out = []
    for a, b in segs:
        pieces = [(tl_line.hm(a), None if b is None else tl_line.hm(b))]
        for c, d in busy:
            cut = []
            for x, y in pieces:
                if (y is not None and y <= c) or d <= x:
                    cut.append((x, y))
                    continue
                if x < c:
                    cut.append((x, c))
                if y is None or y > d:
                    cut.append((d, y))
            pieces = cut
        out += [(_hm_str(x), None if y is None else _hm_str(y)) for x, y in pieces]
    return out if out else [tuple(s) for s in segs]


def recluster(segs, busy=()):
    """Segments sorted and merged where they overlap or the messages behind them are under BREAK_MIN apart, so a row never
 shows overlapping or near-touching stretches; an open segment absorbs everything after it.
 Two stretches with a BUSY span (busy_spans) between them are never bridged."""
    out = []
    for a, b in sorted({tuple(s) for s in segs}, key=lambda s: (tl_line.hm(s[0]), s[1] is None, s[1] or "")):
        between = out and out[-1][1] is not None and any(
            tl_line.hm(out[-1][1]) <= c and d <= tl_line.hm(a) for c, d in busy)
        if out and not between and (out[-1][1] is None or tl_line.hm(a) - tl_line.hm(out[-1][1]) + 1 < BREAK_MIN):
            if out[-1][1] is not None:
                out[-1] = (out[-1][0], None if b is None else max(out[-1][1], b, key=tl_line.hm))
        else:
            out.append((a, b))
    return out


def merge_refs(refs):
    """One "dispatched to a jobs 1/2, b job 3" out of several such lists: every agent once, panel numbers in order, ids after them."""
    per = {}
    for ref in refs:
        for chunk in ref[len(REFS_LEAD):].split(REF_SEP):
            proj, *toks = chunk.split()
            got = per.setdefault(proj, {"n": [], "id": []})
            for tok in toks:
                for x in tok.split("/"):
                    if x and x not in SEQ_WORDS:
                        bucket = got["n"] if x.isdigit() else got["id"]
                        bucket.append(x) if x not in bucket else None
    out = []
    for proj, got in per.items():
        nums = sorted(got["n"], key=int)
        out.append(" ".join([proj] + ([i18n.t("server.timeline_auto.seq_nums", nums="/".join(nums))] if nums else [])
                            + (["/".join(got["id"])] if got["id"] else [])))
    return REFS_LEAD + REF_SEP.join(out)


def add_details(name, items):
    """NAME with ITEMS appended to its "(details: ...)" bracket (a new one before a trailing status note when it has none).
 The dispatch numbers close the bracket and are one part: a new one replaces the old (the list
 grew by one agent and the whole list was appended a second time)."""
    i = name.find(DETAILS_OPEN)
    if i >= 0:
        j, k = name.find(DETAILS_CLOSE, i), name.find(PAREN, i + 1)
        if j > 0 and (k < 0 or k > j):
            parts = name[i + len(DETAILS_OPEN):j].split(PART_SEP)
            refs = [p for p in parts + list(items) if p.startswith(REFS_LEAD)]
            refs = [merge_refs(refs)] if refs else []
            keep = [p for p in parts if p and not p.startswith(REFS_LEAD)]
            body = keep + [p for p in items if not p.startswith(REFS_LEAD) and p not in keep] + refs
            return name[:i] + DETAILS_OPEN + PART_SEP.join(body) + name[j:]
    tail = next((t for t in OUR_TAILS if name.endswith(t)), "")
    return name[:len(name) - len(tail)] + DETAILS_OPEN + PART_SEP.join(items) + DETAILS_CLOSE + tail


def join_hand(day, r, want, status, tail, prev=None, details=(), log=_quiet, wrote=None):
    """Add the matter's stretches WANT into the hand row R of the same matter (e.g. one Tenth Legion merged by hand): union of his
 segments and ours, re-clustered (recluster); an open segment we wrote is closed where our stretch now ends; the status
 and our status note are set only while the row shows one of ours (or the status we last wrote, or we just closed it);
 DETAILS not yet in its name go into its details bracket. His own words are never rewritten. Our stretches yield to the
 other rows' time (clip_busy) and are never bridged across it; his own segments stay. A row he has open himself (◐ from
 before we joined, or reopened by him while we had nothing open; PREV[3] / WROTE["held"] keep its start) is his: its
 open segment is never closed and its status never set by us (a dispatch's end once closed the user's own row
 while it was still running); once such a row closes, a stretch of ours on it pauses it (⊘), never ●. A row he
 closed done by the user, or a row of theirs while another plan row of theirs is in progress (the day's plan split into numbered parts
 rows, a dispatch reopened the finished big row), gets details only: no segment, no status.
 Returns 'joined' / 'same'."""
    busy = busy_spans(day, r)
    want = clip_busy(want, busy)
    segs = list(r.segs)
    held = prev[3] if prev is not None and len(prev) > 3 else None
    open_at = segs[-1][0] if r.open else None
    if open_at and open_at != held and not (prev and prev[0] and prev[0][-1][1] is None):
        held = open_at
    if wrote is not None:
        wrote["held"] = held
    closed = False
    if (prev and prev[0] and prev[0][-1][1] is None and want and want[-1][1] is not None and segs and segs[-1][1] is None
            and open_at != held):
        a = segs[-1][0]
        # it ends where its own stretch ended, not at the end of a later stretch (that one is added as its own segment)
        ends = [b for x, b in sorted(want, key=lambda s: tl_line.hm(s[0])) if b and tl_line.hm(b) >= tl_line.hm(a)]
        segs[-1] = (a, ends[0] if ends else max(a, want[-1][1], key=tl_line.hm))
        closed = True
    frozen = not closed and (r.status == "done" and (held is not None or prev is None or prev[1] != "done")
                             or held is not None and not r.open and any(
                                 x is not r and not tl_line.is_auto(x) and x.status == "running" for x in day.rows))
    segs = segs if frozen else recluster(segs + list(want), busy)
    mine = r.name.endswith(OUR_TAILS)
    base = next((r.name[:-len(t)] for t in OUR_TAILS if r.name.endswith(t)), r.name)
    if frozen:
        new_status, new_name = r.status, r.name
    elif segs and segs[-1][1] is None:
        new_status, new_name = "running", base
    elif held is not None:
        new_status, new_name = ("paused", base) if closed else (r.status, r.name)
    elif mine or r.open or (prev is not None and r.status == prev[1]):
        new_status, new_name = status, base + (tail if status == "paused" else "")
    else:
        new_status, new_name = r.status, r.name
    items = [d for d in details or () if d and d not in new_name]
    if items:
        new_name = add_details(new_name, items)
    if (segs, new_status, new_name) == (r.segs, r.status, r.name):
        return "same"
    r.segs, r.status, r.name = segs, new_status, new_name
    day.rows.remove(r)
    tl_line.insert_row(day, r)
    log(f"track: joined the hand row → {new_status} {segs} {new_name}")
    return "joined"


def track(doc, day_header, name, segs, status, prev=None, cover=None, plan=None, details=(), log=_quiet, wrote=None):
    """Make the auto-recorded row NAME ("<matter> (<details>; auto marker)", tl_line.AUTO_RE) show SEGS and STATUS; no reflow, on-time = cross mark.
 Our row is found by its stem (row_stem: the matter name; its details grow as more of the matter's dispatches join).
 PREV is the (segs, status[, full name]) last written: a row that no longer shows it was edited by the user and is left alone.
 A hand row (no auto marker, not a ○ plan row) whose stem is the matter is joined instead (join_hand: stretches merged in,
 DETAILS appended to its details), before any cover or plan rule.
 COVER = (word, begin, end[, title, near]): when another row already records the matter (covering), no auto row is kept (ours is
 removed while still as written); PLAN = [(HH:MM of his message, brief)] per job of the matter (a bare text = one
 brief at the first segment's start): when a brief serves one of the day's plan rows (planned_row), that ○ row starts at
 the time of the first brief asking for it and no auto row is kept (a running one just covers it); STATUS None removes ours.
 SEGS yield to the time the day's other non-auto rows already hold (clip_busy); WROTE (a dict) receives the segments our
 row shows afterwards, which is what PREV must carry next time. Returns 'written' / 'same' / 'edited' / 'gone' (he
 deleted it; never recreated) / 'covered' / 'started' / 'removed' / 'joined'."""
    if not tl_line.AUTO_RE.search(name):
        raise ActionError(i18n.t("server.timeline.err.not_auto", name=repr(name)))
    day = find_day(doc, day_header)
    key = row_stem(name)
    hits = [r for r in day.rows if tl_line.is_auto(r) and row_stem(r.name) == key]
    want = [tuple(s) for s in segs]
    flag = tl_line.NO_SLOT if status in ("done", "paused") else ""   # no plan to be late against, shown like any unplanned row
    if not hits and prev is None:     # our own row from a round that died before saving its state (title may differ)
        src = _source(name)
        hits = [r for r in day.rows if tl_line.is_auto(r) and _source(r.name) == src
                and r.segs and want and r.segs[0][0] == want[0][0]]
    if len(hits) > 1:
        return "edited"
    r = hits[0] if hits else None
    was = [tuple(s) for s in prev[0]] if prev is not None else None
    if r is not None and prev is not None and ((r.segs not in (was, clip_busy(was, busy_spans(day, r))) or r.status != prev[1])
                                               or len(prev) > 2 and prev[2] and r.name != prev[2]):
        return "edited"
    hand = None if r is not None else next((h for h in day.rows if not tl_line.is_auto(h) and h.status != "todo"
                                            and h.name not in tl_line.PLACEHOLDERS and row_stem(h.name) == key), None)
    if hand is not None:
        if status is None:
            return "removed"
        tail = next((t for t in OUR_TAILS if name.endswith(t)), "")
        return join_hand(day, hand, want, status, tail, prev, details, log, wrote)
    if status is None:                # the matter vanished (e.g. a dispatch aborted at once): remove our row
        if r is not None:
            day.rows.remove(r)
            log(f"track: removed → {r.name}")
        return "removed"
    by = covering(day, *cover) if cover else None
    if by is not None:
        if r is not None:
            day.rows.remove(r)
        log(f"track: already recorded by → {by.name}")
        return "covered"
    if isinstance(plan, str):
        plan = [(want[0][0], plan)] if want else []
    by, at = next(((b, t) for t, text in plan or () if text for b in [planned_row(day, text, t)] if b is not None), (None, None))
    outcome = "covered" if by is not None and by.status == "running" else "started"
    if outcome == "started" and by is not None:
        try:
            start(doc, day_header, by.name, at, log=log)
        except ActionError as err:
            log(f"track: plan row not started ({err}), auto row kept")
            by = None
    if by is not None:
        if r is not None:
            day.rows.remove(r)
        log(f"track: serves the plan row → {by.name}")
        return outcome
    if r is None and prev is not None:
        return "gone"
    want = clip_busy(want, busy_spans(day, r))
    if wrote is not None:
        wrote["segs"] = want
    if r is None:
        tl_line.insert_row(day, tl_line.Row(status, None, want, name, flag=flag))
        log(f"track: new auto row → {name}")
        return "written"
    if (r.segs, r.status, r.name, r.flag) == (want, status, name, flag):
        return "same"
    r.segs, r.status, r.name, r.flag = want, status, name, flag
    day.rows.remove(r)
    tl_line.insert_row(day, r)
    log(f"track: {name} -> {status} {want}")
    return "written"


def merge(doc, days):
    for d in days or []:
        tl_line.merge_day(find_day(doc, d))


SUMMARY, REVIEW = i18n.t("server.timeline.summary_mark"), i18n.t("server.timeline.review_mark")
SUMMARY_MARKS, REVIEW_MARKS = tl_line.marks("server.timeline.summary_mark"), tl_line.marks("server.timeline.review_mark")


def _after_mark(text, marks):
    """TEXT after the first of MARKS it holds."""
    k = next(k for k in marks if k in text)
    return text.split(k, 1)[1]


def set_review(d, dictation=None) -> str:
    """Make the day's single review line = generated part (idle gaps vs original plan, overtime from flags) + dictation (old dictation kept when none given).
 Placed right after the summary line; removed when both parts are empty. Returns the line text or ''."""
    idx = next((i for i, x in enumerate(d.extras) if any(k in x for k in REVIEW_MARKS)), None)
    old = _after_mark(tl_line.strip_tags(d.extras.pop(idx)), REVIEW_MARKS) if idx is not None else ""
    said = dictation if dictation is not None else REVIEW_RE.sub("", old).strip()
    text = i18n.t("server.timeline.line.review_sep").join(p for p in (tl_line.review_text(d), said) if p)
    if not text:
        return ""
    at = next((i + 1 for i, x in enumerate(d.extras) if any(k in x for k in SUMMARY_MARKS)), len(d.extras))
    d.extras.insert(at, f"<div>{REVIEW}{tl_line.esc(text)}</div>")
    return REVIEW + text


def add_summary(doc, day_header, text) -> str:
    """Append the summary line as the day's last line and regenerate the review line; returns the review line or ''."""
    if not text.startswith(SUMMARY):
        raise ActionError(i18n.t("server.timeline.ops.summary_must"))
    d = tl_line.day_in(doc, day_header)
    if d is None:
        raise ActionError(i18n.t("server.timeline.err.no_day", day=repr(day_header)))
    if any(k in x for x in d.extras for k in SUMMARY_MARKS):
        raise ActionError(i18n.t("server.timeline.svc.summary_exists"))
    d.extras.append(f"<div>{text}</div>")   # last line of the day (after ○ rows, before the day separator)
    return set_review(d)


def rewrite_review(doc, day_header, dictation=None) -> str:
    d = tl_line.day_in(doc, day_header)
    if d is None:
        raise ActionError(i18n.t("server.timeline.err.no_day", day=repr(day_header)))
    if not any(k in x for x in d.extras for k in SUMMARY_MARKS):
        raise ActionError(i18n.t("server.timeline.svc.summary_first"))
    return set_review(d, dictation)


# ---------------------------------------------------------------- note access

def _run(script, *argv) -> str:
    r = notes_store.run_script(script, *argv)
    if r.returncode:
        raise ActionError(i18n.t("server.timeline.err.notes_app", why=r.stderr.strip()))
    return r.stdout


def _in(folder):
    """The store of FOLDER: the user's choice for the Timeline's own, Apple Notes for any other."""
    return notes_store.chosen(_run, ActionError) if folder == FOLDER else notes_store.AppleNotes(_run)


def _of(nid):
    return notes_store.pick(nid, _run, ActionError)


def folder_notes(folder) -> list:
    """[(name, id)] of every note in a folder."""
    return _in(folder).notes(folder)


def ensure_folder(folder) -> str:
    """Make FOLDER when it is not there; returns its notes' names, raises when its store cannot be read."""
    return _in(folder).ensure(folder)


def week_notes(folder) -> list:
    """Week notes of a folder (titles like '<term> - week 8 (YYYY-MM-DD ~ YYYY-MM-DD)'), oldest first."""
    notes = []
    for name, nid in folder_notes(folder):
        m = TITLE_RE.match(name)
        if m:
            notes.append({"prefix": m.group(1), "week": int(m.group(2)), "start": date.fromisoformat(m.group(3)),
                          "end": date.fromisoformat(m.group(4)), "id": nid, "name": name})
    return sorted(notes, key=lambda n: n["start"])


def list_notes() -> list:
    return week_notes(FOLDER)


def note_for(notes, d: date):
    return next((n for n in notes if n["start"] <= d <= n["end"]), None)


def header(d: date) -> str:
    return f"{i18n.t('server.timeline.week.weekdays').split(chr(10))[d.weekday()]} ({d.month}/{d.day})"


def _read_body(read, nid):
    """Retry one Notes handler failure on the same week. Never replay a write or use a stale snapshot."""
    try:
        return read(nid)
    except (ActionError, note_write.Refused) as error:
        if notes_store.is_local(nid) or "(-10000)" not in str(error):
            raise
    time.sleep(0.2)
    return read(nid)


def body_of(nid: str) -> str:
    return _read_body(_of(nid).body, nid)


def plaintext_of(nid: str) -> str:
    return _of(nid).plain(nid)


def stamp_of(nid: str) -> str:
    """Modification date of a note: the cheap change detector the web page polls."""
    return _of(nid).stamp(nid)


def day_of(nid: str, day: str):
    return tl_line.day_in(tl_line.parse_body(body_of(nid)), day)


def section_text(nid: str, day: str) -> str:
    """One text line per row (status glyph, actual segments, name) plus summary/review lines -- input for writing the summary."""
    d = day_of(nid, day)
    if d is None:
        return ""
    rows = []
    for r in d.rows:
        slot = (f"{r.plan}→" if r.plan else "") + (r.slot or tl_line.NO_SLOT)
        segs = ", ".join(f"{a}-{b or ''}" for a, b in r.segs) or (f"-{r.done_at}" if r.done_at else "-")
        rows.append(f"{tl_line.GLYPH[r.status]} [{slot}] {segs} {r.flag or '-'} — {r.name}")
    return "\n".join(rows + [tl_line.strip_tags(x) for x in d.extras])


def summary_state(nid: str, day: str) -> str:
    """'missing' when the day has started/done rows but no summary line; 'done' / 'empty' otherwise."""
    d = day_of(nid, day)
    if d is None:
        return "no-section"
    if any(k in x for x in d.extras for k in SUMMARY_MARKS):
        return "done"
    return "missing" if any(r.segs or r.done_at for r in d.rows) else "empty"


# ---------------------------------------------------------------- transactions

def transact(nid, fn):
    """Run FN(doc) inside the note lock on the live body and write the result back; returns FN's return value.
 Raises ActionError for refusals; note_write.Stale passes through so callers can re-read and retry."""
    try:
        with note_write.locked(nid):
            stamp, body = note_write.live(nid)
            doc = tl_line.parse_body(body)
            result = fn(doc)
            note_write.commit(nid, stamp, body, tl_line.render_body(doc))
            return result
    except note_write.Refused as err:
        raise ActionError(i18n.t("server.timeline.err.write", err=err))


def write_summary(nid, day, text):
    return transact(nid, lambda doc: add_summary(doc, day, text))


def write_review(nid, day, dictation=None):
    return transact(nid, lambda doc: rewrite_review(doc, day, dictation))


def duties(now=None) -> list:
    """Heartbeat housekeeping still pending (see tl_ops.py check); empty list = nothing to do."""
    now = now or tl_line.rec_now()
    today, notes, out = now.date(), list_notes(), []
    closing = timeline_conf.daily_summary()
    if closing and 4 <= now.hour < 10:
        y = today - timedelta(days=1)
        n = note_for(notes, y)
        if n and summary_state(n["id"], header(y)) == "missing":
            out.append(f"NEED summary {n['id']} {header(y)}")
    if today.weekday() == 6 and now.hour >= 23:
        n = note_for(notes, today)
        if closing and n and summary_state(n["id"], header(today)) == "missing":
            out.append(f"NEED summary {n['id']} {header(today)}")
        if note_for(notes, today + timedelta(days=1)) is None:
            out.append("NEED week-note next")
    if note_for(notes, today) is None:
        out.append("NEED week-note current")
    return out


def create_week(now=None, day=None) -> str:
    """Create the missing week note (the one holding DAY, else this week, or next week on Sunday night); returns 'NAME | ID'."""
    now = now or tl_line.rec_now()
    today, notes = now.date(), list_notes()
    if not notes and any(TITLE_RE.match(n.strip()) for n in ensure_folder(FOLDER).split(", ")):   # the read above failed: never guess a number
        raise ActionError(i18n.t("server.timeline.err.no_notes"))
    target = today + timedelta(days=1) if (today.weekday() == 6 and now.hour >= 23 and note_for(notes, today)) else today
    target = day or target
    if note_for(notes, target):
        raise ActionError(i18n.t("server.timeline.err.note_exists", day=target, name=note_for(notes, target)["name"]))
    monday = target - timedelta(days=target.weekday())
    latest = notes[-1] if notes else {"week": 0, "start": monday, "prefix": i18n.t("server.timeline.week.first_prefix")}
    prefix = timeline_conf.get("week_prefix") or latest["prefix"]
    week = latest["week"] + max(1, (monday - latest["start"]).days // 7)
    r = subprocess.run([sys.executable, str(HERE / "next_week.py"), "--week", str(week), "--start", monday.isoformat(),
                        "--prefix", prefix], capture_output=True, text=True)
    if r.returncode:
        raise ActionError(r.stderr)
    _in(FOLDER).create(FOLDER, r.stdout)
    made = note_for(list_notes(), monday)
    if not made:
        raise ActionError(i18n.t("server.timeline.err.not_created"))
    return f"{made['name']} | {made['id']}"


# ---------------------------------------------------------------- operations by date (web and other adapters)

ACTIONS = {
    "start": lambda doc, h, a, log: start(doc, h, a["name"], a["time"], a.get("slot"), log=log),
    "done": lambda doc, h, a, log: close(doc, h, a["time"], "done", a.get("name"), a.get("note"), log=log),
    "pause": lambda doc, h, a, log: close(doc, h, a["time"], "pause", a.get("name"), a.get("note"), log=log),
    "drop": lambda doc, h, a, log: drop(doc, h, [a["name"]], log=log),
    "move": lambda doc, h, a, log: move(doc, h, a["name"], a["slot"], log=log),
    "log": lambda doc, h, a, log: log_span(doc, h, a["name"], a["begin"], a["end"], a.get("note"), log=log),
    "add": lambda doc, h, a, log: add_todo(doc, h, a["name"], a.get("slot"), log=log),
    "reflow": lambda doc, h, a, log: reflow(doc, h, a.get("now"), log=log),
    "rezone": lambda doc, h, a, log: rezone(doc, h, a["from"], a["to"], log=log),
    "summary": lambda doc, h, a, log: log(add_summary(doc, h, a["text"]) or i18n.t("server.timeline.svc.no_review")),
    "review": lambda doc, h, a, log: log(rewrite_review(doc, h, a.get("text")) or i18n.t("server.timeline.svc.no_review")),
}


def open_week(day: date):
    """The week note holding DAY. A local log starts by itself, for this week and the next; in Apple Notes the heartbeat
 makes the week, after the user allowed it there."""
    n, today = note_for(list_notes(), day), tl_line.rec_now().date()
    if n or timeline_conf.store() != "local":
        return n
    this = today - timedelta(days=today.weekday())
    for monday in (this, this + timedelta(days=7)):
        if monday <= day and day < this + timedelta(days=14) and not note_for(list_notes(), monday):
            try:
                create_week(day=monday)
            except ActionError:
                if not note_for(list_notes(), monday):      # made by another writer in the same moment is fine
                    raise
    return note_for(list_notes(), day)


def perform(action: str, day: date, args: dict, retries: int = 1) -> list:
    """Apply one named action to the week note holding DAY; returns the report lines. A STALE write
 (someone else wrote in the same instant) is retried once on the fresh body, then reported."""
    if action not in ACTIONS:
        raise ActionError(i18n.t("server.timeline.err.action", action=repr(action)))
    n = open_week(day)
    if not n:
        raise NoWeek()
    for attempt in range(retries + 1):
        lines = []
        try:
            transact(n["id"], lambda doc: ACTIONS[action](doc, header(day), args, lines.append))
            return lines
        except note_write.Stale:
            if attempt == retries:
                raise ActionError(i18n.t("server.timeline.svc.stale"))
    return []


# ---------------------------------------------------------------- typed input ("X started 9:30, ended now")

NOW_WORDS = i18n.pattern("patterns.timeline.svc.now_words")
_T = r"(\d{1,2}:\d{2}|" + NOW_WORDS + ")"
_SAY_RULES = [("done", "say_done_bare"), ("pause", "say_pause_bare"), ("log", "say_log"), ("done", "say_done_at"),
              ("done", "say_done_name"), ("start", "say_start_at"), ("start", "say_start_lead"), ("start", "say_start_tail")]
_T1, _T2 = _T.replace("(", "(?P<t1>", 1), _T.replace("(", "(?P<t2>", 1)
_SAY = [   # first match wins, the interface language's forms; groups: name / t1 / t2 / note
    (action, re.compile(i18n.t("patterns.timeline.svc." + key, code=c).replace("{t1}", _T1).replace("{t2}", _T2)))
    for c in [i18n.lang()] for action, key in _SAY_RULES if i18n.t("patterns.timeline.svc." + key, code=c)]


# A negated verb, a question or a complaint is no command.
NOT_SAY_RE = re.compile(i18n.pattern("patterns.timeline.svc.not_say"))
HALF_HOUR, HOUR_MIN, HOUR = (tl_line.AnyRx("patterns.timeline.svc." + k) for k in ("half_hour", "hour_min", "hour"))


def _clock(t, now):
    if t is None or t in NOW_WORDS.split("|"):
        return now.strftime("%H:%M")
    h, m = t.split(":")
    return f"{int(h):02d}:{m}"


def parse_say(text: str, now: datetime):
    """Typed shorthand -> (action, args) for perform; None when it is not one of the plain forms
 (the caller then hands the sentence to Tenth Legion as `/timeline <text>`). Times are HH:MM or the word for "now"."""
    t = re.sub(r"\s+", " ", text.strip().replace('\uff1a', ":"))
    if NOT_SAY_RE.search(t):
        return None
    t = HALF_HOUR.sub(r"\1:30", t)
    t = HOUR_MIN.sub(lambda m: f"{m.group(1)}:{int(m.group(2)):02d}", t)
    t = HOUR.sub(r"\1:00", t)
    for action, rx in _SAY:
        m = rx.match(t)
        if not m:
            continue
        g = m.groupdict()
        name = (g.get("name") or "").strip(' \uff0c,\u3002')
        if action == "log":
            a, b = _clock(g["t1"], now), _clock(g["t2"], now)
            if a == b:
                continue
            return "log", {"name": name, "begin": a, "end": b}
        if action == "start":
            return "start", {"name": name, "time": _clock(g.get("t1"), now)}
        args = {"time": _clock(g.get("t2"), now)}
        if name:
            args["name"] = name
        if g.get("note"):
            args["note"] = g["note"].strip()
        return action, args
    return None


# ---------------------------------------------------------------- views

def _row_view(r, idx):
    slot = r.slot or None
    return {"idx": idx, "status": r.status, "glyph": tl_line.GLYPH[r.status], "name": r.name,
            "base": tl_line.PAREN_RE.sub("", r.name).strip(), "slot": slot, "plan": r.plan,
            "segs": [[a, b] for a, b in r.segs], "done_at": r.done_at, "flag": r.flag or None, "minutes": r.minutes()}


def _extras_view(d):
    out = {"summary": None, "review": None, "other": []}
    for x in d.extras:
        t = tl_line.strip_tags(x)
        lead = next((k for k in SUMMARY_MARKS + REVIEW_MARKS if t.startswith(k)), "")
        if lead in SUMMARY_MARKS:
            out["summary"] = t[len(lead):]
        elif lead:
            out["review"] = t[len(lead):]
        elif t:
            out["other"].append(t)
    return out


def day_view(d, day_date: date, now: datetime) -> dict:
    rows = [_row_view(r, i) for i, r in enumerate(d.rows) if r.name not in tl_line.PLACEHOLDERS]
    today = day_date == now.date()
    minute = now.hour * 60 + now.minute
    running = [r for r in rows if r["status"] == "running"]
    for r in running:
        r["elapsed"] = max(0, minute - tl_line.hm(r["segs"][-1][0])) if today else None
    todo = [r for r in rows if r["status"] == "todo"]
    upcoming = sorted((r for r in todo if r["slot"] and (not today or tl_line.hm(r["slot"][6:]) > minute)),
                      key=lambda r: r["slot"])
    return {
        "date": day_date.isoformat(), "header": header(day_date), "today": today, "rows": rows,
        "counts": {k: sum(r["status"] == k for r in rows) for k in ("todo", "running", "done", "paused")},
        "running": running, "next": upcoming[0] if upcoming else None, "remaining": len(todo) + len(running),
        "worked_minutes": sum(r["minutes"] for r in rows), **_extras_view(d),
    }


def settled_read(day: date):
    """(note, stamp, body) of the week note covering DAY, read under the writers' lock and following a replacement.
 a write to a note that drops tables left it gutted for a moment before commit moved the
 week into a fresh note; an unlocked read in that moment showed the day as empty."""
    for _ in range(3):
        n = note_for(list_notes(), day)
        if not n:
            raise NoWeek()
        try:
            with note_write.locked(n["id"]):
                if not note_write.moved_to(n["id"]):
                    stamp, body = _read_body(note_write.live, n["id"])
                    return n, stamp, body
        except note_write.Refused as err:
            raise ActionError(i18n.t("server.timeline.err.busy", err=err))
    raise ActionError(i18n.t("server.timeline.err.replaced", day=day))


def week_view(day: date, now=None) -> dict:
    """Parsed snapshot of the week note covering DAY: every day with rows, counts, summary/review and the
 note stamp (modification date) the page uses to detect outside edits."""
    now = now or tl_line.rec_now()
    n, stamp, body = settled_read(day)
    doc = tl_line.parse_body(body)
    days = []
    for i in range(7):
        dd = n["start"] + timedelta(days=i)
        d = tl_line.day_in(doc, header(dd))
        if d is not None:
            days.append(day_view(d, dd, now))
    return {"note": {"id": n["id"], "name": n["name"], "week": n["week"], "start": n["start"].isoformat(),
                     "end": n["end"].isoformat(), "stamp": stamp,
                     "by_tool": note_write.fingerprint(body) == note_write.last_written(n["id"])},
            "now": now.strftime("%Y-%m-%dT%H:%M"), "days": days,
            "tz": getattr(now.tzinfo, "key", None) or tl_line.localtz.name(), "tz_label": tl_line.localtz.abbr(now),
            "windows": [[tl_line.fmt(a), tl_line.fmt(b)] for a, b in tl_line.WINDOWS]}


ROWS = {}       # week note id -> (stamp, [row]): rows_between reads a week again only after it changed


def rows_between(first: date, last: date) -> list:
    """[{day, name, minutes, state}] of every row from FIRST to LAST, weeks without a note left out; weekday names may be in another language than now."""
    out = []
    for n in [n for n in list_notes() if n["end"] >= first and n["start"] <= last]:
        stamp = stamp_of(n["id"])
        if not stamp or ROWS.get(n["id"], ("",))[0] != stamp:
            _, stamp, body = settled_read(n["start"])
            days = {tl_line.day_part(header(n["start"] + timedelta(days=i))): (n["start"] + timedelta(days=i)).isoformat() for i in range(7)}
            ROWS[n["id"]] = (stamp, [{"day": days[tl_line.day_part(d.header)], "name": tl_line.PAREN_RE.sub("", r.name).strip(), "minutes": r.minutes(), "state": r.status}
                                     for d in tl_line.parse_body(body).days if tl_line.day_part(d.header) in days for r in d.rows if r.name not in tl_line.PLACEHOLDERS])
        out += ROWS[n["id"]][1]
    return [r for r in out if first.isoformat() <= r["day"] <= last.isoformat()]


def arrived(row, now) -> bool:
    """Whether ROW of today has come: ◐ begun, or ○ whose slot has started (no slot: once the work day has begun). A row
 planned for a later day or a later hour of today is his plan for then, not a start now (M0180,)."""
    if row.status == "running":
        return True
    at = now.hour * 60 + now.minute
    return row.status == "todo" and at >= (tl_line.hm(row.slot[:5]) if row.slot else tl_line.WINDOWS[0][0])


def arrived_rows(now=None) -> list:
    """Names of his own rows of today that have come (arrived): what wakes a matter that had not started."""
    now = now or tl_line.rec_now()
    n = note_for(list_notes(), now.date())
    if not n:
        return []
    _, _, body = settled_read(n["start"])
    want = tl_line.day_part(header(now.date()))
    return [r.name for d in tl_line.parse_body(body).days if tl_line.day_part(d.header) == want for r in d.rows
            if arrived(r, now) and not tl_line.is_auto(r) and r.name not in tl_line.PLACEHOLDERS]


def plan_hits(names, wants) -> dict:
    """{key: row} for every WANTS {key: [title, word...]} that a row of NAMES is: the same matter as the title
 (same_matter on its plan_name, or two words naming the thing in common), or a row holding one of the words (case ignored)."""
    out = {}
    for key, (title, *words) in wants.items():
        for name in names:
            low, mine = name.lower(), plan_name(name)
            if same_matter(mine, title) or len((name_tokens(mine) & name_tokens(title)) - GENERIC_TOKENS) >= 2 \
                    or any(w.strip() and w.strip().lower() in low for w in words):
                out[key] = name
                break
    return out


def row_details(view: dict) -> dict:
    """{"YYYY-MM-DD|row stem": details} for every row of a week_view; details = the row name from its first full-width bracket on."""
    out = {}
    for d in view["days"]:
        for r in d["rows"]:
            stem, sep, rest = r["name"].partition(PAREN)
            out[f"{d['date']}|{stem.strip()}"] = (sep + rest).strip()
    return out


def note_stamp(day: date) -> str:
    n = note_for(list_notes(), day)
    return stamp_of(n["id"]) if n else ""
