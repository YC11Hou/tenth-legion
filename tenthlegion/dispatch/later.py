#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Future actions that wait on the outside world ("do later"): never a held step, never lost.

Why: a step that waited on a document not yet issued sat held for two days. A held step only waits on another
agent / job delivering within the day; a step that waits on the outside world (an event, a date, the other
side's act, a document not issued yet) is routed here by pending.py (rule 18) instead:

1. Dated (`when`: the expected event's date, read from the step and its blocker; a range takes its end, a "before ..." /
 deadline / cancellation date is a bound): one persistent timed dispatch (scheduled.py, the same as `dispatch.py run --at`) into
 the step's own project at FIRE_HOUR on the user's clock on the day of the event (already past today: within minutes),
 or LEAD_DAYS before the bound when only a bound is known. Not the day after. A step about his return (RETURN) is marked
 `on_return`: scheduled.py fires it the moment he is back (zone switched home, travel window over, or he says so).
 The time is kept as his wall time, so it moves with his zone (scheduled.py rule 6). The prompt tells the agent to check first whether the event happened, then do the step, or
 register itself again at a new estimate; never a held step. A pending timed dispatch already on the same matter
 (same source item, or a shared run of SAME_RUN characters) is not made twice.
 A timer needs a ground (scheduled.py rule 8): the outside body named in the step or its blocker, whose date stands beside
 its name in the source job's own report, which must cite a link or a local file (`ground`). Without one the step is kept
 as in 2, with the reason in the chat line.
2. Undated, or without that ground: kept as a start condition (STATE/later.json, one row per step) that the Initiative planner reads in its
 survey every plan, so the step becomes a gap once the condition is met; `later.py list / done ID`.
3. Tenth Legion's own recheck, device acceptance or look after a night run is no outside wait: pending.py rule 26 sends it back at
 once to the job it checks; what that job still reports as not verified is kept as in 2, never timed.

Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent))   # tenthlegion/: core.localtz
import scheduled  # noqa: E402
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

FILE = "later.json"
FIRE_HOUR = 10          # local wall clock of a timed dispatch made from an estimated date
LEAD_DAYS = 7           # only a bound known: fire this many days before it
PAST_DAYS = 180         # a year-less date this recent in the past has passed; older ones mean next year
WORKSPACE = "tenthlegion-workspace"   # registry name of this repo: where Tenth Legion's own duties run
SAME_RUN = 10           # normalized characters shared with a pending timed dispatch = the same matter
SOON_MIN = 2            # the event is today and FIRE_HOUR has passed: fire this many minutes from now
RETURN = re.compile(i18n.pattern("patterns.later.return"))
FULL = re.compile(r"(?<!\d)(20\d{2})\s*[-/.\u5e74]\s*(\d{1,2})\s*[-/.\u6708]\s*(\d{1,2})\s*[\u65e5\u53f7]?")
MONTH = re.compile(r"(?<!\d)(20\d{2})\s*\u5e74\s*(\d{1,2})\s*\u6708(?!\s*\d)")
SHORT = re.compile(r"(?<![\d/-])(\d{2})-(\d{2})(?![\d/-])|(?<![\d/-])(\d{1,2})/(\d{1,2})(?![\d/-])|(?<!\d)(\d{1,2})\s*\u6708\s*(\d{1,2})\s*[\u65e5\u53f7]")
BOUND_AFTER = re.compile(i18n.pattern("patterns.later.bound_after"))   # deadline, appointment
BOUND_BEFORE = re.compile(i18n.pattern("patterns.later.bound_before"), re.I)


def _norm(text) -> str:
    return re.sub(r"[\s\uff0c\u3002\uff1b\uff1a\u3001,.;:\uff08\uff09()\u300c\u300d\"'`-]+", "", str(text or "")).lower()


def _day(y, m, d):
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def dates(text, today=None) -> list:
    """Every date in TEXT as (date, is_bound), in order; a bound is a deadline or an appointment (a weekday or
 a clock time right after it), which the action must come before. A short date takes the year of the full date before it, else
 its next occurrence (unless it passed within PAST_DAYS); a month alone is its last day."""
    today = today or localtz.now().date()
    found, spans = [], []
    for m in FULL.finditer(text):
        found.append((m.start(), m.end(), _day(*m.groups())))
    for m in MONTH.finditer(text):
        y, mo = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            nxt = date(y + mo // 12, mo % 12 + 1, 1)
            found.append((m.start(), m.end(), nxt - timedelta(days=1)))
    taken = [(a, b) for a, b, _ in found]
    for m in SHORT.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        mo, d = [g for g in m.groups() if g is not None]
        year = next((x.year for a, _, x in sorted(found, reverse=True) if x and a < m.start()), None)
        day = _day(year or today.year, mo, d)
        if day and year is None and day < today - timedelta(days=PAST_DAYS):
            day = _day(today.year + 1, mo, d)
        found.append((m.start(), m.end(), day))
    for a, b, day in sorted(found):
        if day:
            spans.append((day, bool(BOUND_AFTER.search(text[b:b + 8]) or BOUND_BEFORE.search(text[max(0, a - 8):a]))))
    return spans


def when(x, today=None):
    """The local day a timed dispatch for step X should fire, or None when its text names no usable future date."""
    today = today or localtz.now().date()
    found = dates(i18n.t("server.later.join_step", step=x.get('step') or '', blocked_on=x.get('blocked_on') or ''), today)
    events = [d for d, bound in found if not bound]
    bounds = [d for d, bound in found if bound]
    if events:
        fire = max(events)
        if bounds and fire >= min(bounds):
            fire = min(bounds) - timedelta(days=min(3, max(1, (min(bounds) - today).days // 2)))
    elif bounds:
        fire = min(bounds) - timedelta(days=LEAD_DAYS)
    else:
        return None
    return fire if fire >= today else None


def fire_at(day, now=None) -> datetime:
    """FIRE_HOUR on DAY on his wall clock; a time already past today becomes SOON_MIN minutes from now."""
    now = now or localtz.now().replace(tzinfo=None)
    at = datetime(day.year, day.month, day.day, FIRE_HOUR, 0)
    return at if at > now else now.replace(second=0, microsecond=0) + timedelta(minutes=SOON_MIN)


def same_matter(state, x, pid="") -> dict:
    """A pending timed dispatch already on step X (made from item PID, or sharing SAME_RUN characters), else {}."""
    step = _norm(x.get("step"))
    for rec in scheduled.items(state, ("pending", "firing")):
        if pid and rec.get("pending_from") == pid:
            return rec
        p = _norm(rec.get("prompt"))
        if step and p and SequenceMatcher(None, step, p, autojunk=False).find_longest_match(
                0, len(step), 0, len(p)).size >= SAME_RUN:
            return rec
    return {}


def prompt(x, job, day, proj="") -> str:
    src = job.get("id") or x.get("job") or ""
    disp = HERE / "dispatch.py"
    proj = proj or job.get("project") or x.get("project") or ""
    return (i18n.t("prompts.later.prompt", project=job.get('project') or x.get('project'), src=src, step=x['step'], blocked_on=x.get('blocked_on') or i18n.t("prompts.later.see_above"), day=day, disp=disp, proj=proj))


def _load(state) -> dict:
    try:
        return json.loads((Path(state) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state, data):
    p = Path(state) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def remember(state, x, job, pid="") -> dict:
    """Keep step X as a start condition (one row per normalized step); returns the row."""
    with scheduled.locked(state):
        data = _load(state)
        key = _norm(x.get("step"))
        row = next((r for r in data.values() if r.get("status") == "open" and _norm(r.get("step")) == key), None)
        if row is None:
            rid = "L" + localtz.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
            row = {"id": rid, "project": job.get("project") or x.get("project") or "", "step": x["step"],
                   "condition": x.get("blocked_on") or "", "from_job": job.get("id") or x.get("job") or "",
                   "from_item": pid, "created": scheduled.iso(scheduled.now()), "status": "open"}
            data[rid] = row
            _save(state, data)
    return row


def ground(state, x, job, today=None) -> dict:
    """What scheduled.add checks for step X: an outside body and a date of its text that the source job's report has together
 (else the first pair its text names, so the refusal can say what is missing); {} when it names none."""
    text = f"{x.get('step') or ''} {x.get('blocked_on') or ''}"
    today = today or localtz.now().date()
    report = job.get("result")
    if report is None and job.get("id"):
        try:
            report = json.loads((Path(state) / f"{job['id']}.json").read_text(encoding="utf-8")).get("result")
        except (OSError, ValueError, AttributeError):
            pass
    pairs = [{"who": who, "date": d.isoformat(), "report": str(report or "-"), "job": job.get("id") or x.get("job") or ""}
             for who in dict.fromkeys(m.group(0) for m in re.finditer(scheduled._words("org"), text, re.I)) for d, _ in dates(text, today)]
    return next((g for g in pairs if scheduled._beside(g["report"], g["who"], date.fromisoformat(g["date"]), scheduled.now())), pairs[0] if pairs else {})


def route(state, x, job, pid="", today=None) -> tuple:
    """Rule 18 of pending.py: step X waits on the outside world. ("scheduled" | "same" | "later" | "own", record, chat line);
 Tenth Legion's own recheck or background run is no outside world: nothing is scheduled ("own"), what is left of it is kept.
 Tenth Legion's own duty (a Timeline row, a reminder) is dispatched into the workspace, never into the source project."""
    proj = WORKSPACE if x.get("who") == "tenthlegion" else (job.get("project") or x.get("project") or "")
    if scheduled.self_check(f"{x.get('step') or ''} {x.get('blocked_on') or ''}"):     # 12/21 7df6: a nightly self-recheck made a timed job
        row = remember(state, x, job, pid)
        return "own", row, i18n.t("server.later.own", step=x['step'][:120], proj=proj, id=row["id"])
    day = when(x, today)
    if day:
        old = same_matter(state, x, pid)
        if old:
            return "same", old, (i18n.t("server.later.dup", step=x['step'][:120], blocked_on=x.get('blocked_on') or i18n.t("server.later.date"), id=old['id'], shown=scheduled.shown(old['at'])))
        try:
            rec = scheduled.add(state, f"{fire_at(day):%Y-%m-%d %H:%M}", proj, prompt(x, job, day, proj), ground=ground(state, x, job, today),
                                title=i18n.t("server.later.title", step=x['step'])[:80], origin=job.get("origin") or x.get("origin"),
                                extra={"pending_from": pid, "from_job": job.get("id") or x.get("job") or ""},
                                on_return=bool(RETURN.search(f"{x.get('step') or ''}{x.get('blocked_on') or ''}")))
        except scheduled.Ungrounded as e:
            row = remember(state, x, job, pid)
            return "later", row, i18n.t("server.later.ungrounded", step=x['step'][:120], proj=proj, id=row["id"], why=e.why,
                                        blocked_on=x.get('blocked_on') or i18n.t("server.later.outside"))
        return "scheduled", rec, (i18n.t("server.later.scheduled", step=x['step'][:120], blocked_on=x.get('blocked_on') or i18n.t("server.later.date"), id=rec['id'], shown=scheduled.shown(rec['at']), proj=proj)
                                  + (i18n.t("server.later.on_return") if rec.get("on_return") and rec.get("away") else ""))
    row = remember(state, x, job, pid)
    return "later", row, (i18n.t("server.later.later", step=x['step'][:120], blocked_on=x.get('blocked_on') or i18n.t("server.later.no_date"), proj=proj, id=row['id']))


def conditions(state, project=None) -> list:
    return [r for r in _load(state).values() if r.get("status") == "open" and (project is None or r["project"] == project)]


def survey_lines(state) -> list:
    """For the Initiative planner's survey: every open start condition, one line each."""
    return [i18n.t("server.later.survey", project=r['project'], condition=r['condition'] or i18n.t("server.later.outside"), step=r['step'], id=r['id'], from_job=r['from_job'])
            for r in conditions(state)]


def done(state, rid, why="") -> dict:
    with scheduled.locked(state):
        data = _load(state)
        row = data.get(rid)
        if not row:
            raise SystemExit(f"no start condition {rid}")
        row.update(status="done", closed=scheduled.iso(scheduled.now()), why=why)
        _save(state, data)
    return row


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default=str(jvhome.own_state("dispatch")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    q = sub.add_parser("done")
    q.add_argument("id")
    q.add_argument("--why", default="")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        print("\n".join(survey_lines(a.state)) or i18n.t("server.later.none"))
    else:
        print(json.dumps(done(a.state, a.id, a.why), ensure_ascii=False))


if __name__ == "__main__":
    main()
