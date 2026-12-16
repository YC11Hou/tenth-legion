#!/usr/bin/env python3
"""Cycle application service: read Cycle notes, gather evidence, settle, open the next Cycle.

A Cycle is 3 days: Mon-Wed or Thu-Sat (Sunday never counts), 3 goals, settled on its last day. One week note per week in the Notes folder "Cycle", blocks separated by ---:

 <div><b>Cycle 4: 2030/01/03-01/05 (Thu-Sat)</b><br></div>
 <div>Goals:</div>
 <div>* <b>Finish the report</b><br></div>
 <div>* <b>Exercise</b> - at least 2 of 3 days</div>
 <div><br></div>
 <div>Settlement:</div>
 <div>* Finish the report - passed</div>
 <div>* This cycle's verdict: passed (all 3 goals done)</div>

CLI (the heartbeat step and the cycle skill use it; the web page imports the functions):
 cycle_service.py check exit 0 + NEED lines when a settle / next Cycle is due, exit 3 otherwise
 cycle_service.py status [--date YYYY-MM-DD] current Cycle, goals, per-goal progress, exemption (JSON)
 cycle_service.py evidence [--cycle N] day-by-day facts for settling (text, for the model)
 cycle_service.py settle --cycle N --goal "goal=pass|fail|note"... [--conclusion "..."] no conclusion = substitute -> exemption -> fail writes it
 cycle_service.py settle --cycle N --goal... --amend "correction reason" re-judge an already settled Cycle (reason required)
 cycle_service.py start --goal "NAME | what counts"... [--dry] the very first Cycle (makes the Notes folder and week note)
 cycle_service.py create-next [--dry] open the next Cycle with the previous goals minus paused_goals, or a temporary_goals period's goals (new week note on Saturday); --dry prints it, writes nothing
 cycle_service.py regoal --cycle N [--dry] set an open Cycle's goals to the temporary_goals period its first day falls in
 cycle_service.py retime --cycle N --end YYYY-MM-DD shorten a Cycle (week-long -> 3 days), thresholds rescaled
Writes go through notes-ops/note_write.py (lock, freshness check, readback, backup). Python 3.9 compatible.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "timeline"))
import tl_service  # noqa: E402 Timeline reads (evidence) and the shared ActionError
import note_write  # noqa: E402 on sys.path via tl_service
import tl_line     # noqa: E402
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, owner  # noqa: E402 on sys.path via tl_line; Cycle note words written in the interface language, read in every pack's

TZ = tl_line.localtz.zone()   # the user's zone at load (core/localtz.py); live reads use tl_line.sgt_now
RULES_FOLDER = tl_line.localtz.setting("notes.cycle", "Cycle")   # chosen in first-run setup
FOLDER = os.environ.get("CYCLE_FOLDER") or RULES_FOLDER   # tests point this at a throwaway folder
RULES_NOTE, GYM_FOLDER = i18n.t("server.cycle.rules_note"), tl_line.localtz.setting("notes.gym", "Gym")
TITLE_RE = tl_service.TITLE_RE
HEAD_RE = re.compile(r"Cycle (\d+): (\d{4})/(\d{1,2})/(\d{1,2})-(\d{1,2})/(\d{1,2}) \((\w{3})-(\w{3})\)")
GOAL_RE = re.compile(r"^•\s*<b>(.*?)</b>\s*(?:—\s*(.*?))?(?:<br>)?$")
SETTLE_RE = re.compile(r"^•\s*(.+?)\s*—\s*(✅|❌|⚠️)\s*(.*)$")
THRESH_RE = tl_line.AnyRx("patterns.cycle.thresh", every=True)
CLOCK_RE = re.compile(tl_line.every("patterns.cycle.clock"))
EXEMPT_RE = re.compile(r"(\d{4})/(\d{1,2}):\s*(🟢|🔴)")
DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
ActionError = tl_service.ActionError
SETTLE_MARKS, SKIP_MARKS, EXEMPT_WORDS = (tl_line.marks("server.cycle." + k) for k in ("settle_word", "skip_word", "exempt_word"))
GOAL_WORDS, CONT_MARKS, TIMED_OUT = tl_line.marks("server.cycle.goal_word"), tl_line.marks("server.cycle.cont_word"), tl_line.marks("server.liveness.timed_out")
CONCLUSION_COLON = {i18n.t("server.cycle.conclusion_label", code=c): i18n.t("server.cycle.colon", code=c)
                    for c in [i18n.lang()] + list(i18n.LANGS)}
GOAL_HEADS = tl_line.marks("server.cycle.goal_head") + tl_line.marks("server.cycle.goal_head_empty")
EXEMPT_UNUSED_RE = re.compile(tl_line.every("patterns.cycle.exempt_unused"))
ROUND_RE, BRIEF_RE = tl_line.AnyRx("patterns.cycle.round_today"), tl_line.AnyRx("patterns.cycle.brief_dispatch")
LEDGER_LEAD = i18n.t("server.cycle.ledger_lead")
REMINDERS = tl_line.localtz.setting("reminders_list", "Tenth Legion")


def osa(script, *argv):
    r = subprocess.run(["osascript", "-e", script, *argv], capture_output=True, text=True)
    if r.returncode:
        raise ActionError(f"osascript failed: {r.stderr.strip()[:300]}")
    return r.stdout


def text_of(line):
    return html.unescape(re.sub(r"<[^>]+>", "", line)).strip()


# Notes resolves `note id "…"` by searching every note (~2-3 s per read); folder-scoped bulk reads are one Apple event.
READ_SEP = "@@CYCLE-READ-SPLIT@@"
FOLDER_READ = '''on run argv
set sep to "''' + READ_SEP + '''"
set keys to rest of argv
set out to {}
tell application "Notes"
set f to folder (item 1 of argv)
set ns to name of every note of f
set ids to id of every note of f
if keys is {"*"} then set bs to body of every note of f
repeat with i from 1 to count of ns
set nm to item i of ns
set want to false
if keys is {"*"} then
set want to true
else
repeat with k in keys
if nm contains (k as text) then set want to true
end repeat
end if
if want then
if keys is {"*"} then
set b to item i of bs
else
set b to body of note i of f
end if
set end of out to sep & nm & linefeed & (item i of ids) & linefeed & b
else
set end of out to sep & nm & linefeed & (item i of ids)
end if
end repeat
end tell
set AppleScript's text item delimiters to ""
return out as text
end run'''


def folder_read(folder, keys=("*",)) -> list:
    """[{name, id, body}] of every note in FOLDER in one osascript; body is None for notes whose name holds none of KEYS
 (KEYS ("*",) reads every body). Two bulk property reads plus only the bodies asked for."""
    out = osa(FOLDER_READ, folder, *keys)
    notes = []
    for chunk in out.split(READ_SEP)[1:]:
        name, _, rest = chunk.partition("\n")
        nid, has, body = rest.partition("\n")
        notes.append({"name": name.strip(), "id": nid.strip(), "body": body.rstrip("\n") if has else None})
    return notes


# ---------------------------------------------------------------- model

def cycle_bounds(d: date):
    """The 3-day Cycle containing D: Mon-Wed or Thu-Sat; Sunday belongs to none (None)."""
    wd = d.weekday()
    if wd == 6:
        return None
    s = d - timedelta(days=wd if wd < 3 else wd - 3)
    return s, s + timedelta(days=2)


def next_bounds(end: date, today=None):
    """The Cycle after one ending on END: Thu-Sat after a Wednesday, Mon-Wed after a Saturday (skipping Sunday).
 With TODAY, Cycles that already ended unopened (heartbeat down for days) are skipped, never back-filled."""
    s = end + timedelta(days=1)
    while True:
        if s.weekday() == 6:
            s += timedelta(days=1)
        b = cycle_bounds(s)
        if today is None or b[1] >= today:
            return b
        s = b[1] + timedelta(days=1)


def list_notes(folder=FOLDER) -> list:
    return tl_service.week_notes(folder)


def parse(body: str, year: int) -> list:
    """Cycle blocks of one week note, in order, each with the line span it occupies (for in-place edits)."""
    lines = body.split("\n")
    heads = [(i, HEAD_RE.search(text_of(l))) for i, l in enumerate(lines)]
    heads = [(i, m) for i, m in heads if m]
    cycles = []
    for k, (i, m) in enumerate(heads):
        stop = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        while stop > i + 1 and text_of(lines[stop - 1]) in ("", "---"):
            stop -= 1
        y, mo, d, mo2, d2 = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6))
        start = date(y, mo, d)
        end = date(y + (mo2 < mo), mo2, d2)
        goals, settle, notes, conclusion, in_settle = [], [], [], None, False
        for line in lines[i + 1: stop]:
            t = text_of(line)
            if t.startswith(SETTLE_MARKS):
                in_settle = True
                continue
            g = GOAL_RE.match(re.sub(r"</?(?:font|span)[^>]*>", "", line[5:-6] if line.startswith("<div>") else line).strip())
            if not in_settle and g:
                goals.append({"name": text_of(g.group(1)), "detail": text_of(g.group(2) or "")})
            elif in_settle and t.startswith("•"):
                label = next((k for k in CONCLUSION_COLON if k in t), None)
                if label:
                    conclusion = t.split(CONCLUSION_COLON[label], 1)[-1].strip()
                else:
                    s = SETTLE_RE.match(t)
                    settle.append({"goal": s.group(1), "mark": s.group(2), "text": s.group(3)} if s else {"goal": t[1:].strip(), "mark": "", "text": ""})
            elif t and t not in GOAL_HEADS:
                notes.append(t)
        skipped = any(k in n for n in notes for k in SKIP_MARKS) or (not goals and not in_settle and any("⏭" in n for n in notes))
        cycles.append({"no": int(m.group(1)), "start": start, "end": end, "label": f"{m.group(7)}-{m.group(8)}",
                       "goals": goals, "settlement": settle, "conclusion": conclusion, "notes": notes,
                       "settled": in_settle or skipped, "span": [i, stop]})
    return cycles


def week_bodies(notes) -> list:
    """Week notes among folder_read NOTES ({name, id, body}), oldest first, shaped like tl_service.week_notes plus body."""
    out = []
    for n in notes:
        m = TITLE_RE.match(n["name"])
        if m:
            out.append({"prefix": m.group(1), "week": int(m.group(2)), "start": date.fromisoformat(m.group(3)),
                        "end": date.fromisoformat(m.group(4)), "id": n["id"], "name": n["name"], "body": n["body"]})
    return sorted(out, key=lambda n: n["start"])


def load_all(weeks=4, notes=None):
    """Cycles of the latest WEEKS week notes, oldest first, each tagged with its note (one bulk read of the folder)."""
    out = []
    for n in week_bodies(folder_read(FOLDER) if notes is None else notes)[-weeks:]:
        body = n["body"] if n["body"] is not None else note_write.live(n["id"])[1]
        for c in parse(body, n["start"].year):
            c["note"] = {"id": n["id"], "name": n["name"], "start": n["start"].isoformat()}
            out.append(c)
    return out


def exemptions(body=None) -> dict:
    """{'2026/9': 'used'|'available'} from the rules note (BODY when already read); months it does not list count as available."""
    if body is None:
        body = osa(f'tell application "Notes" to return body of note "{RULES_NOTE}" of folder "{RULES_FOLDER}"')
    return {f"{y}/{int(m)}": ("available" if mark == "🟢" else "used") for y, m, mark in EXEMPT_RE.findall(text_of(body.replace("</div>", "\n")))}


def uses_exemption(conclusion: str) -> bool:
    """True when a Cycle conclusion spends the month's exemption (mentions the exemption other than to say it was not used)."""
    return any(k in conclusion for k in EXEMPT_WORDS) and not EXEMPT_UNUSED_RE.search(conclusion)


def exemption_for(d: date, table=None, cycles=()) -> str:
    """'used' when the rules note says so, or when a settled Cycle of the same month already used it
 (an exemption-status write can fail after the conclusion is written, or be edited by hand)."""
    table = exemptions() if table is None else table
    if table.get(f"{d.year}/{d.month}") == "used":
        return "used"
    for c in cycles:
        if c["end"].year == d.year and c["end"].month == d.month and uses_exemption(c.get("conclusion") or ""):
            return "used"
    return "available"


# ---------------------------------------------------------------- evidence

def gym_entries(days) -> dict:
    """{date: text} from the monthly Gym notes ('M/D - gym, chest'); empty text = no workout."""
    out, months = {}, sorted({(d.year, d.month) for d in days})
    try:
        found = {n["name"]: n["body"] for n in folder_read(GYM_FOLDER, [i18n.t("server.cycle.gym_note", y=y, m=m) for y, m in months]) if n["body"] is not None}
    except ActionError:
        found = {}
    for month in months:
        body = found.get(i18n.t("server.cycle.gym_note2", month=month[0], month2=month[1]))
        if body is None:
            for d in days:
                if (d.year, d.month) == month:
                    out[d] = None   # unreadable, shown as such instead of "no workout"
            continue
        for line in body.split("\n"):
            m = re.match(r"^(\d{1,2})/(\d{1,2})\s*-\s*(.*)$", text_of(line))
            if m and int(m.group(1)) == month[1]:
                out[date(month[0], month[1], int(m.group(2)))] = m.group(3).strip()
    return {d: out.get(d, "") for d in days}


def timeline_days(days) -> dict:
    """{date: tl_line.Day or None} for the given dates, one body read per week note."""
    keys = sorted({i18n.t("server.cycle.week_key", isoformat=(d - timedelta(days=d.weekday())).isoformat()) for d in days}) or ["*"]
    notes, out, cache = week_bodies(folder_read(tl_service.FOLDER, keys)), {}, {}
    for d in days:
        n = tl_service.note_for(notes, d)
        if not n:
            out[d] = None
            continue
        if n["id"] not in cache:
            body = n["body"] if n["body"] is not None else note_write.live(n["id"])[1]   # week not starting Monday
            cache[n["id"]] = tl_line.parse_body(body)
        out[d] = next((x for x in cache[n["id"]].days if x.header == tl_service.header(d)), None)
    return out


def cycle_days(cycle) -> list:
    days = [cycle["start"] + timedelta(days=i) for i in range((cycle["end"] - cycle["start"]).days + 1)]
    return [d for d in days if d.weekday() != 6]


def sunday_after(cycle):
    """The Sunday after a Cycle ending on Saturday: it belongs to no Cycle, but its workouts count toward this one."""
    return cycle["end"] + timedelta(days=1) if cycle["end"].weekday() == 5 else None


def settle_day(cycle) -> date:
    """The day a Cycle is settled (from 23:00): its last day, or the Sunday after a Thu-Sat Cycle, so a Sunday workout counts."""
    return sunday_after(cycle) or cycle["end"]


def health_rule():
    return next((r for r in rules()["rules"] if r["kind"] == "health"), {})


WORKSPACE = HERE.parent.parent
DISPATCH_STATE = Path(os.environ.get("DISPATCH_STATE")
                      or jvhome.state("dispatch"))


def project_dir(name):
    """The project folder from the dispatch registry (no personal path in this repo), or None."""
    try:
        sys.path.insert(0, str(WORKSPACE / "tenthlegion" / "dispatch"))
        import registry
        return Path(registry.project(name)["path"])
    except Exception:
        return None


def _ts(s):
    try:
        return datetime.fromisoformat(s).replace(tzinfo=None) if s else None
    except (TypeError, ValueError):
        return None


def standing_days(days, rule, state=None, root=None, now=None) -> dict:
    """{date: [source,...]} of the rule's standing lines being pushed on each day: dispatch rounds of a line
 that started that local day and ran >= min_minutes (job file + line + round), and the project's dated ledger files."""
    state = Path(state or DISPATCH_STATE)
    root = root if root is not None else project_dir(rule.get("project", ""))
    now = now or tl_line.rec_now().replace(tzinfo=None)
    keys = {f"{rule.get('project')}/{ln}": ln for ln in rule.get("lines", [])}
    least = rule.get("min_minutes", 0)
    out = {d: [] for d in days}
    for d in days:
        for p in sorted(state.glob(f"J{d:%Y%m%d}-*.json")) + sorted(state.glob(f"J{(d - timedelta(days=1)):%Y%m%d}-2*.json")):
            try:
                j = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            prompt = j.get("prompt") or ""
            line = keys.get(j.get("standing") or "")
            if not line and j.get("project") == rule.get("project"):
                line = next((ln for ln in keys.values() if prompt.startswith((ln + "\uff1a", ln + ": "))), None)
            start = _ts(j.get("started"))
            if not line or not start or start.date() != d:
                continue
            end = _ts(j.get("finished")) or (now if j.get("status") in ("queued", "running") else start)
            mins = int((end - start).total_seconds() // 60)
            if mins < least or (j.get("pace") or {}).get("calls", 1) == 0:
                continue
            rnd = ROUND_RE.search(prompt)
            kind = i18n.t("server.cycle.resumed") if any(k in prompt[:40] for k in CONT_MARKS) else (i18n.t("server.cycle.round_n", group=rnd.group(1)) if rnd else i18n.t("server.cycle.one_round"))
            how = i18n.t("server.cycle.capped") if (j.get("result") or "").startswith(TIMED_OUT) else j.get("status")
            out[d].append(i18n.t("server.cycle.ev_dispatch", name=state.name, name2=p.name, line=line, kind=kind, start=start, end=end, mins=mins, how=how))
        for pat in rule.get("day_files", []) if root else []:
            f = root / pat.format(date=d.isoformat())
            if f.is_file() and f.stat().st_size:
                text = f.read_text(encoding="utf-8", errors="replace")
                n = len(re.findall(r"(?m)^\|\s*\d{1,2}:\d{2}|^## \d+\.", text))
                out[d].append(i18n.t("server.cycle.ev_ledger", get=rule.get('project'), format=pat.format(date=d.isoformat())) + (i18n.t("server.cycle.ev_records", n=n) if n else ""))
    return out


def evidence(cycle, upto: date) -> list:
    """One record per day of the Cycle up to UPTO: ● rows (with minutes), first WORK start, gym entry, ● exercise rows.
 The Sunday after a Thu-Sat Cycle is appended with 'sunday': True once reached; it counts for workouts only."""
    sun = sunday_after(cycle)
    days = [d for d in cycle_days(cycle) if d <= upto] + ([sun] if sun and sun <= upto else [])
    with ThreadPoolExecutor(2) as pool:   # independent Notes reads; overlap their osascript start-up and waits
        tl, gym = pool.submit(timeline_days, days), pool.submit(gym_entries, days)
        tl, gym = tl.result(), gym.result()
    own = [d for d in days if d != sun]
    cfg = cycle_rules(cycle)
    used = [rule_for(cfg, g["name"]) for g in cycle.get("goals", [])]
    lines = {r["project"]: standing_days(own, r) for r in used if r["kind"] == "standing"}
    h = next((r for r in used if r["kind"] == "health"), None) or health_rule()
    not_work = re.compile(h.get("not_work") or "(?!)")
    day_from = tl_line.hm(h.get("day_from", "00:00"))
    sport = re.compile(h.get("exercise") or "(?!)")
    sport_from = date.fromisoformat(h.get("exercise_from") or "9999-12-31")
    out = []
    for d in days:
        day = tl[d]
        rows = day.rows if day else []
        starts = sorted(a for r in rows if not not_work.search(r.name) for a, _ in r.segs if tl_line.hm(a) >= day_from)
        done = [r for r in rows if r.status == "done"]
        out.append({"date": d.isoformat(), "header": tl_service.header(d), "done": [r.name for r in done],
                    "done_minutes": [r.minutes() for r in done],
                    "running": [r.name for r in rows if r.status == "running"],
                    "first_start": starts[0] if starts else None, "gym": gym.get(d, ""),
                    "exercise": [r.name for r in done if sport.search(r.name)] if d >= sport_from else None,
                    "standing": {k: v.get(d, []) for k, v in lines.items()},
                    "sunday": d == sun})
    return out


def cycle_part(ev) -> list:
    """EV without the borrowed Sunday: everything but the workout count is judged on the Cycle's own days."""
    return [e for e in ev if not e.get("sunday")]


def rules():
    return json.loads(owner.fill((HERE / "goal_rules.json").read_text(encoding="utf-8")))


def rule_for(cfg, name):
    return next((r for r in cfg["rules"] if re.search(r["match"], name)), cfg["default"])


def period_for(d: date, cfg=None):
    """The temporary_goals period whose from..to holds D (a Cycle's first day), or None."""
    cfg = cfg or rules()
    for p in cfg.get("temporary_goals", {}).get("periods", []):
        if date.fromisoformat(p["from"]) <= d <= date.fromisoformat(p["to"]):
            return p
    return None


def cycle_rules(cycle, cfg=None):
    """The rules a Cycle is judged by: its period's rules ahead of the regular ones while it starts in a period."""
    cfg = cfg or rules()
    p = period_for(cycle["start"], cfg)
    return {**cfg, "rules": p.get("rules", []) + cfg["rules"]} if p else cfg


def with_clock(text: str, hhmm: str) -> str:
    """Put HHMM ('09:30' -> '9:30') in place of the start time a health goal names."""
    return CLOCK_RE.sub(str(int(hhmm[:2])) + hhmm[2:], text, count=1)


def _day_brief(found) -> str:
    """One day's standing-line sources in a few words for the summary: '9 dispatch rounds (comms line 5, applications line 4) + 3 ledgers'."""
    per = {}
    for x in found:
        m = BRIEF_RE.match(x)
        if m:
            per[m.group(1)] = per.get(m.group(1), 0) + 1
    led = sum(x.startswith(LEDGER_LEAD) for x in found)
    tl = sum(x.startswith("Timeline ") for x in found)
    parts = ([i18n.t("server.cycle.brief_rounds", sum=sum(per.values())) + i18n.t("server.cycle.list_sep").join(f"{k} {v}" for k, v in per.items()) + i18n.t("server.cycle.close")] if per else []) \
        + ([i18n.t("server.cycle.brief_ledger", led=led)] if led else []) + ([i18n.t("server.cycle.brief_rows", tl=tl)] if tl else [])
    return " + ".join(parts)


def progress(cycle, ev) -> list:
    """Per-goal counts from the evidence (shown live on the page and handed to the model at settlement)."""
    cfg, total = cycle_rules(cycle), len(cycle_days(cycle))
    every, ev = ev, cycle_part(ev)
    out = []
    for g in cycle["goals"]:
        rule = rule_for(cfg, g["name"])
        th = THRESH_RE.search(g["detail"])
        need = int(th.group(2)) if th else None
        item = {"goal": g["name"], "detail": g["detail"], "label": rule["label"], "days": len(ev), "of": total}
        if rule["kind"] == "health":
            cut = rule.get("early_by")
            rest = re.compile(rule.get("rest_words") or "(?!)")
            gym = [e["date"] for e in every if (e["gym"] and not rest.search(e["gym"])) or e.get("exercise")]
            unread = sum(e["gym"] is None and e.get("exercise") is None for e in every)
            covered = sum(e["gym"] is None and e.get("exercise") is not None for e in every)
            sun = next((e["date"] for e in every if e.get("sunday") and e["date"] in gym), None)
            bar = need or total
            tail = ((i18n.t("server.cycle.incl_sunday", int=int(sun[5:7]), int2=int(sun[8:])) if sun else "") + i18n.t("server.cycle.close")
                    + (i18n.t("server.cycle.gym_missing", covered=covered) if covered else "")
                    + (i18n.t("server.cycle.gym_unread", unread=unread) if unread else ""))
            if not cut:   # exercise-only rule (a trip): no start time to judge
                item.update({"hit": len(gym), "gym": len(gym), "gym_need": bar, "met": len(gym) >= bar,
                             "summary": i18n.t("server.cycle.exercise_days", len=len(gym), len2=len(ev), bar=bar) + tail + i18n.t("server.cycle.no_start_time")})
                out.append(item)
                continue
            by = tl_line.hm(cut)
            early = [e["date"] for e in ev if e["first_start"] and tl_line.hm(e["first_start"]) <= by]
            item.update({"early_by": cut,
                         "early": len(early), "early_need": need, "gym": len(gym), "gym_need": bar,
                         "met": len(early) >= bar and len(gym) >= bar,
                         "summary": i18n.t("server.cycle.early_days", cut=cut, len=len(early), len2=len(ev), bar=bar, len3=len(gym)) + tail})
        elif rule["kind"] == "standing":
            pat = re.compile(rule["rows"]) if rule.get("rows") else None
            src = {}
            for e in ev:
                found = list((e.get("standing") or {}).get(rule["project"], []))
                found += [f"Timeline ● {n}" for n in e["done"] if pat and pat.search(n)]
                if found:
                    src[e["date"]] = found
            trace = i18n.t("server.cycle.part_sep").join(f"{int(d[5:7])}/{int(d[8:])} {_day_brief(v)}" for d, v in src.items())
            item.update({"hit": len(src), "sources": src,
                         "summary": i18n.t("server.cycle.label_days", label=rule['label'], len=len(src), len2=len(ev)) + (i18n.t("server.cycle.trace", trace=trace) if trace else "")})
            if rule.get("passive"):   # a day nobody wrote in is never a miss; only an unanswered message is
                item["summary"] += i18n.t("server.cycle.passive")
        else:
            pat = re.compile(rule["rows"]) if rule["rows"] else None
            excl = re.compile(rule["exclude"]) if rule.get("exclude") else None
            least = rule.get("min_minutes", 0)

            def counts(name, minutes):
                return (pat.search(name) if pat else True) and not (excl and excl.search(name)) and minutes >= least
            hit = [e["date"] for e in ev if any(counts(n, m) for n, m in zip(e["done"], e["done_minutes"]))]
            item.update({"hit": len(hit), "summary": i18n.t("server.cycle.label_days", label=rule['label'], len=len(hit), len2=len(ev))})
        out.append(item)
    return out


# ---------------------------------------------------------------- substitution (substitution verdict)

def events_on(days) -> list:
    """[{date, name, source}] from the monthly Events notes (table rows 'M/D (weekday)' | '<target mark> title...')."""
    out, want = [], set(days)
    for y, mo in sorted({(d.year, d.month) for d in days}):
        try:
            body = osa(f'tell application "Notes" to return body of note "{i18n.t("server.cycle.events_note", y=y, mo=mo)}" of folder "Events"')
        except ActionError:
            continue
        for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            m = re.match(r"\s*(\d{1,2})/(\d{1,2})", text_of(cells[0])) if len(cells) >= 2 else None
            if not m or int(m.group(1)) != mo or date(y, mo, int(m.group(2))) not in want:
                continue
            divs = [text_of(x) for x in re.findall(r"<div>(.*?)</div>", cells[1], re.S)]
            name = next((x for x in divs if x), "") or text_of(cells[1])
            out.append({"date": date(y, mo, int(m.group(2))).isoformat(), "name": name, "source": "Events"})
    return out


def reminders_on(days) -> list:
    """[{date, name, source}] of important-items reminders completed on DAYS (read-only EventKit helper); open ones did not happen yet."""
    if not days:
        return []
    r = subprocess.run(["swift", str(HERE / "reminders_between.swift"), min(days).isoformat(), max(days).isoformat()],
                       capture_output=True, text=True, timeout=60)
    want = {d.isoformat() for d in days}
    out = []
    for line in r.stdout.splitlines() if r.returncode == 0 else []:
        d, state, name = (line.split("\t", 2) + ["", ""])[:3]
        if d in want and state == "done":
            out.append({"date": d, "name": name, "source": REMINDERS})
    return out


def candidates(ev, extra=()) -> list:
    """Every item of the Cycle's days a substitute may come from: Timeline done/in-progress rows plus EXTRA (Events, important-items reminders)."""
    items = [{"date": e["date"], "name": n, "source": "Timeline", **({"running": True} if run else {})}
             for e in cycle_part(ev) for n, run in [(x, False) for x in e["done"]] + [(x, True) for x in e.get("running", [])]]
    return items + list(extra)


def title_of(name: str) -> str:
    """A row's own words: trailing parenthesised notes (meeting links, durations, check-mark results) dropped."""
    prev = None
    while prev != name:
        prev, name = name, re.sub('\\s*[\uff08(][^\uff08\uff09()]*[\uff09)]\\s*$', "", name)
    return name.strip()


def _category_hits(cat, items, goals, cfg) -> list:
    """ITEMS that make CAT a substitute: 'match' (on the row title when 'title_only'), plus 'also', minus 'exclude';
 'done_only' skips ◐ rows; rows counting toward a goal are skipped unless 'over_goal_rows';
 'min_items' asks for that many distinct done Timeline rows (e.g. several interviews in one Cycle)."""
    pat, also = re.compile(cat["match"], re.I), re.compile(cat.get("also") or "", re.I)
    excl = re.compile(cat["exclude"], re.I) if cat.get("exclude") else None
    hit = []
    for i in items:
        text = title_of(i["name"]) if cat.get("title_only") else i["name"]
        if not pat.search(text) or not also.search(i["name"]) or (excl and excl.search(text)):
            continue
        if (cat.get("done_only") and i.get("running")) or (not cat.get("over_goal_rows") and _counts_for_goal(i["name"], goals, cfg)):
            continue
        hit.append(i)
    least = cat.get("min_items", 1)
    if least > 1:
        rows = {title_of(i["name"]) for i in hit if i["source"] == "Timeline" and not i.get("running")}
        return hit if len(rows) >= least else []
    return hit


def _counts_for_goal(name, goals, cfg) -> bool:
    for g in goals:
        rule = rule_for(cfg, g["name"])
        if rule["kind"] in ("rows", "standing") and rule.get("rows") and re.search(rule["rows"], name) \
                and not (rule.get("exclude") and re.search(rule["exclude"], name)):
            return True
    return False


def substitutes(cycle, items) -> list:
    """Unplanned high-value work in ITEMS: one entry per matching category, items not counting toward any goal."""
    cfg = cycle_rules(cycle)
    cats = cfg.get("substitute", {}).get("categories", [])
    days = {d.isoformat() for d in cycle_days(cycle)}
    out = []
    for cat in cats:
        hit = _category_hits(cat, [i for i in items if i["date"] in days], cycle["goals"], cfg)
        if hit:
            out.append({"label": cat["label"], "items": hit})
    return out


def _short(item) -> str:
    d = date.fromisoformat(item["date"])
    name = re.sub(r"^\W+|\s*local.*$", "", item["name"])
    name = re.split('[\uff08(]', name, maxsplit=1)[0].strip()
    return f"{d.month}/{d.day} {name[:24]}"


def describe(sub) -> str:
    seen = list(dict.fromkeys(_short(i) for i in sub["items"]))
    return i18n.t("server.cycle.describe", label=sub["label"], items=i18n.t("server.cycle.list_sep").join(seen[:3]),
                  more=i18n.t("server.cycle.more") if len(seen) > 3 else "")


def conclude(cycle, verdicts, subs, exemption: str) -> str:
    """The Cycle conclusion line, fully automatic: enough substitutes -> pass; else the month's
 exemption if still available -> pass (exempt); else fail. VERDICTS: {goal: 'pass'|'fail'}."""
    names = [g["name"] for g in cycle["goals"]]
    failed = [n for n in names if verdicts.get(n) != "pass"]
    if not failed:
        return i18n.t("server.cycle.pass_all", len=len(names))
    miss = i18n.t("server.cycle.list_sep").join(failed)
    found = i18n.t("server.cycle.part_sep").join(describe(s) for s in subs)
    if len(subs) >= len(failed):
        return (i18n.t("server.cycle.pass_sub", miss=miss, found=found, len=len(subs), len2=len(failed)))
    have = i18n.t("server.cycle.sub_short", len=len(subs)) + (i18n.t("server.cycle.found_paren", found=found) if subs else "") + i18n.t("server.cycle.sub_short_tail", len=len(failed))
    if exemption != "used":
        return i18n.t("server.cycle.pass_exempt", miss=miss, have=have, year=cycle['end'].year, month=cycle['end'].month)
    return i18n.t("server.cycle.fail", miss=miss, have=have)


def final_conclusion(given, cycle, verdicts, subs, exemption: str) -> str:
    """The conclusion settle writes: the judged one when none is given, or when a given ❌ is overturned by substitutes."""
    auto = conclude(cycle, verdicts, subs, exemption)
    if not given or (given.strip().startswith("❌") and auto.startswith("✅")):
        return auto
    return given


# ---------------------------------------------------------------- queries

def current(cycles, today: date):
    """The Cycle covering TODAY, else the latest one that started before it."""
    hit = [c for c in cycles if c["start"] <= today <= c["end"]]
    if hit:
        return hit[-1]
    past = [c for c in cycles if c["start"] <= today]
    return past[-1] if past else None


def status(today=None) -> dict:
    today = today or tl_line.rec_now().date()
    notes = folder_read(FOLDER)   # week notes and the rules note share the Cycle folder: one read for both
    cycles = load_all(weeks=8, notes=notes)
    c = current(cycles, today)
    rules_body = next((n["body"] for n in notes if n["name"] == RULES_NOTE) if FOLDER == RULES_FOLDER else iter(()), None)
    table = exemptions(rules_body)
    view = {"today": today.isoformat(), "exemption": {"month": f"{today.year}/{today.month}", "state": exemption_for(today, table, cycles)},
            "current": None, "history": []}
    if c:
        ev = evidence(c, today)
        view["current"] = {**_pub(c), "evidence": ev, "progress": progress(c, ev),
                           "adjust_until": (c["start"] + timedelta(days=1)).isoformat() + " 24:00"}
    view["history"] = [_pub(x) for x in reversed(cycles) if x is not c][:12]
    return view


def by_no(cycles, no):
    """Cycle numbers restart each term, so NO means the latest Cycle with that number."""
    return next((x for x in reversed(cycles) if x["no"] == no), None)


def _pub(c):
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in c.items() if k != "span"}


def duties(now=None) -> list:
    """What the heartbeat must do: settle a finished-but-unsettled Cycle (from 23:00 on its settle_day),
 and open the next Cycle once the current one is settled or over."""
    now = now or tl_line.rec_now()
    today, cycles = now.date(), load_all()
    if not cycles:
        return []
    out = []
    for c in cycles[-4:]:
        day = settle_day(c)
        due = today > day or (today == day and now.hour >= 23)
        if due and not c["settled"] and c["goals"]:
            out.append(f"NEED settle Cycle {c['no']} {c['start']}~{c['end']} note={c['note']['id']}")
    last = cycles[-1]
    if last["settled"] or today > last["end"]:
        nb = next_bounds(last["end"], today)
        if nb and not any(c["start"] == nb[0] for c in cycles):
            out.append(f"NEED create-next Cycle {last['no'] + 1} {nb[0]}~{nb[1]}")
    return out


def evidence_text(no=None, today=None) -> str:
    today = today or tl_line.rec_now().date()
    cycles = load_all()
    c = by_no(cycles, no) if no is not None else current(cycles, today)
    if not c:
        raise ActionError(f"Cycle {no} not found")
    ev = evidence(c, today)
    lines = [f"Cycle {c['no']}: {c['start']} ~ {c['end']} ({c['label']}) · note {c['note']['name']}",
             i18n.t("server.cycle.ev_exempt", year=c['end'].year, month=c['end'].month, exemption_for=exemption_for(c['end'], None, cycles)), i18n.t("server.cycle.goal_head")]
    lines += [f"  • {g['name']}" + (f" — {g['detail']}" if g["detail"] else "") for g in c["goals"]]
    lines += [i18n.t("server.cycle.ev_note", n=n) for n in c["notes"]]
    lines.append(i18n.t("server.cycle.ev_days"))
    for e in ev:
        gym = i18n.t("server.cycle.gym_unreadable") if e["gym"] is None else (e["gym"] or "—")
        sport = i18n.t("server.cycle.list_sep").join(e.get("exercise") or []) or "—"
        if e.get("sunday"):
            lines.append(i18n.t("server.cycle.ev_sunday", header=e['header'], gym=gym, sport=sport))
            continue
        lines.append(i18n.t("server.cycle.ev_day", header=e['header'], v=e['first_start'] or '—', gym=gym, sport=sport))
        lines += [f"      ● {n}" for n in e["done"]] or [i18n.t("server.cycle.ev_no_done")]
        for proj, found in (e.get("standing") or {}).items():
            lines += [i18n.t("server.cycle.ev_standing", proj=proj, x=x) for x in found] or [i18n.t("server.cycle.ev_standing_none", proj=proj)]
    lines.append(i18n.t("server.cycle.ev_rules"))
    lines += [i18n.t("server.cycle.ev_goal", goal=p['goal'], summary=p['summary']) for p in progress(c, ev)]
    days = [d for d in cycle_days(c) if d <= today]
    subs = substitutes(c, candidates(ev, events_on(days) + reminders_on(days)))
    lines.append(i18n.t("server.cycle.ev_subs"))
    lines += [f"  • {describe(s)}" for s in subs] or [i18n.t("server.cycle.ev_none")]
    return "\n".join(lines)


# ---------------------------------------------------------------- writes

def _edit(note_id, fn):
    """Locked read -> FN(lines) -> write back; FN mutates the list of body lines."""
    try:
        with note_write.locked(note_id):
            stamp, body = note_write.live(note_id)
            lines = body.split("\n")
            result = fn(lines)
            note_write.commit(note_id, stamp, body, "\n".join(lines))
            return result
    except note_write.Refused as err:
        raise ActionError(f"WRITE FAILED, note unchanged: {err}")


def _find(lines, note_start: date, no: int):
    c = by_no(parse("\n".join(lines), note_start.year), no)
    if not c:
        raise ActionError(f"Cycle {no} not in this note")
    return c


def exemption_line(cycle, failed) -> str:
    """The rules note's exemption-status row for CYCLE, e.g. 'YYYY/MM: red mark, used (week N Cycle 9, health and routine not met)'."""
    week = re.split('[\uff08(]', cycle["note"]["name"], maxsplit=1)[0].replace(" - ", "").strip()
    return i18n.t("server.cycle.exempt_row", year=cycle['end'].year, month=cycle['end'].month, week=week, no=cycle['no'], join=i18n.t('server.cycle.list_sep').join(failed))


def record_exemption(cycle, failed) -> str:
    """Mark the month used in the rules note's exemption status: once per month (an existing red-marked row is left alone,
 a 🟢 row for the month is replaced, otherwise a row is added after the last one)."""
    month, row = f"{cycle['end'].year}/{cycle['end'].month}", f"<div>{html.escape(exemption_line(cycle, failed))}</div>"

    def apply(lines):
        rows = [(i, m) for i, l in enumerate(lines) for m in [EXEMPT_RE.search(text_of(l))] if m]
        if not rows:
            raise ActionError(i18n.t("server.cycle.no_exempt_rows", RULES_NOTE=RULES_NOTE))
        same = [(i, m) for i, m in rows if f"{m.group(1)}/{int(m.group(2))}" == month]
        if same and same[0][1].group(3) == "🔴":
            return i18n.t("server.cycle.exempt_already", month=month)
        if same:
            lines[same[0][0]] = row
        else:
            lines.insert(rows[-1][0] + 1, row)
        return i18n.t("server.cycle.exempt_written", text_of=text_of(row))
    try:
        note_id = note_write.resolve(folder=RULES_FOLDER, name=RULES_NOTE)
    except note_write.Refused as err:
        raise ActionError(f"rules note not found: {err}")
    return _edit(note_id, apply)


def replace_settlement(lines, span, block, note=None):
    """Swap the settlement block inside SPAN for BLOCK (an amend): the old pass/fail lines go, any free-text lines
 under them (earlier correction notes, hand remarks) stay after the new block, then NOTE is appended."""
    i, stop = span
    k = next((j for j in range(i, stop) if text_of(lines[j]).startswith(SETTLE_MARKS)), None)
    if k is None:
        raise ActionError(i18n.t("server.cycle.no_settle_block"))
    start = k - 1 if k > i and text_of(lines[k - 1]) == "" else k
    keep = [l for l in lines[k + 1:stop] if text_of(l) and not text_of(l).startswith("•")]
    lines[start:stop] = block + keep + ([f"<div>{html.escape(note)}</div>"] if note else [])


def release_exemption(cycle) -> str:
    """Turn the month's 🔴 row back to 🟢 when it was spent by CYCLE itself (an amend that no longer needs it)."""
    month = f"{cycle['end'].year}/{cycle['end'].month}"

    def apply(lines):
        for i, l in enumerate(lines):
            m = EXEMPT_RE.search(text_of(l))
            if m and f"{m.group(1)}/{int(m.group(2))}" == month and m.group(3) == "🔴" and i18n.t("server.cycle.cycle_ref", no=cycle['no']) in text_of(l):
                lines[i] = i18n.t("server.cycle.exempt_free", month=month)
                return i18n.t("server.cycle.exempt_released", month=month, no=cycle['no'])
        return i18n.t("server.cycle.exempt_not_ours", month=month, no=cycle['no'])
    try:
        note_id = note_write.resolve(folder=RULES_FOLDER, name=RULES_NOTE)
    except note_write.Refused as err:
        raise ActionError(f"rules note not found: {err}")
    return _edit(note_id, apply)


def settle(no: int, goals: list, conclusion=None, today=None, amend=None) -> str:
    """Append the settlement block under Cycle NO. GOALS: [(name, 'pass'|'fail', note)]; refuses a settled Cycle
 unless AMEND gives the reason for correcting it (the old block is replaced and the reason kept under it).
 Failed goals go substitution -> exemption -> failed; CONCLUSION is used only when it does not contradict that judgment.
 A conclusion that spends the exemption is recorded in the rules note's exemption status by this function."""
    cycles = load_all()
    c = by_no(cycles, no)
    if not c:
        raise ActionError(f"Cycle {no} not found")
    if amend is not None and not amend.strip():
        raise ActionError("refuse: --amend needs the reason for the correction")
    if c["settled"] and amend is None:
        raise ActionError(i18n.t("server.cycle.already_settled", no=no))
    if amend is not None and not c["settled"]:
        raise ActionError(f"refuse: Cycle {no} is not settled yet; settle it without --amend")
    old = c.get("conclusion") or ""
    names = [g["name"] for g in c["goals"]]
    if sorted(n for n, _, _ in goals) != sorted(names):
        raise ActionError(f"settle every goal exactly once: {names}")
    verdicts = {n: v for n, v, _ in goals}
    subs = []
    if any(v != "pass" for v in verdicts.values()):
        today = today or tl_line.rec_now().date()
        ev = evidence(c, today)
        days = [d for d in cycle_days(c) if d <= today]
        subs = substitutes(c, candidates(ev, events_on(days) + reminders_on(days)))
    others = [x for x in cycles if x is not c]
    spent_here = amend is not None and uses_exemption(old)
    exemption = exemption_for(c["end"], {}, others) if spent_here else exemption_for(c["end"], None, others)
    conclusion = final_conclusion(conclusion, c, verdicts, subs, exemption)
    block = list(i18n.t("server.cycle.settle_block").split("\n"))
    for name, verdict, why in sorted(goals, key=lambda g: names.index(g[0])):
        mark = i18n.t("server.cycle.goal_pass") if verdict == "pass" else i18n.t("server.cycle.goal_fail")
        block.append(f"<div>• {html.escape(name)} — {mark}" + (i18n.t("server.cycle.why_paren", escape=html.escape(why)) if why else "") + "</div>")
    block.append(i18n.t("server.cycle.conclusion_div", escape=html.escape(conclusion)))

    def apply(lines):
        cur = _find(lines, date.fromisoformat(c["note"]["start"]), no)
        if amend is not None:
            stamp = tl_line.rec_now().strftime("%Y-%m-%d %H:%M")
            replace_settlement(lines, cur["span"], block, i18n.t("server.cycle.amend_note", stamp=stamp, strip=amend.strip(), v=old or i18n.t("server.cycle.none")))
            return i18n.t("server.cycle.amended", no=no, conclusion=conclusion, v=old or i18n.t("server.cycle.none"))
        if cur["settled"]:
            raise ActionError(f"refuse: Cycle {no} is already settled")
        lines[cur["span"][1]:cur["span"][1]] = block
        return f"settled Cycle {no}: {conclusion}"
    out = _edit(c["note"]["id"], apply)
    failed = [n for n in names if verdicts[n] != "pass"]
    if spent_here and not uses_exemption(conclusion):
        try:
            out += "\n" + release_exemption(c)
        except ActionError as err:
            out += i18n.t("server.cycle.release_failed", err=err)
    elif failed and uses_exemption(conclusion):
        try:
            out += "\n" + record_exemption(c, failed)
        except ActionError as err:
            out += i18n.t("server.cycle.record_failed", RULES_NOTE=RULES_NOTE, err=err)
    if conclusion.startswith("❌"):
        out = i18n.t("server.cycle.serious", no=no) + out
    return out


def rescale(detail: str, days: int) -> str:
    """'at least 4 of 6 days' -> 'at least 2 of 3 days': keep the ratio, round the needed days up."""
    def sub(m):
        total, need = int(m.group(1)), int(m.group(2))
        return i18n.t("server.cycle.thresh_text", days=days, v=-(-need * days // total))
    return THRESH_RE.sub(sub, detail)


def goal_lines(goals):
    return [f"<div>• <b>{html.escape(g['name'])}</b>" + (f" — {html.escape(rescale(g['detail'], 3))}</div>" if g["detail"] else "<br></div>")
            for g in goals]


def header_line(no, s: date, e: date):
    return f"<div><b>Cycle {no}: {s.year}/{s.month}/{s.day}-{e.month}/{e.day} ({DOW[s.weekday()]}-{DOW[e.weekday()]})</b><br></div>"


def paused(cfg, name) -> bool:
    return any(re.search(p, name) for p in cfg.get("paused_goals", {}).get("match", []))


def next_goals(goals, cfg=None) -> list:
    """Goals carried into the next Cycle: paused goals dropped, each health goal's start time set to the current cut-off."""
    cfg = cfg or rules()
    out = []
    for g in goals:
        if paused(cfg, g["name"]):
            continue
        rule = rule_for(cfg, g["name"])
        out.append({**g, "detail": with_clock(g["detail"], rule["early_by"])} if rule["kind"] == "health" and rule.get("early_by") else g)
    return out


def planned_goals(cycles, start: date, cfg):
    """(goals, origin, note, remark lines) for a Cycle starting on START: a temporary_goals period's goals while
 START is in one, else the latest Cycle outside every period carried on (minus paused_goals), so a trip ends by itself."""
    p = period_for(start, cfg)
    if p:
        remark = [f"<div>{html.escape(p['note'])}</div>"] if p.get("note") else []
        return [dict(g) for g in p["goals"]], f"temporary period {p['from']}~{p['to']}", f"; {p.get('reason', '')}", remark
    regular = [c for c in cycles if c["goals"] and not period_for(c["start"], cfg)]
    src = regular[-1] if regular else next((c for c in reversed(cycles) if c["goals"]), cycles[-1])
    skipped = [g["name"] for g in src["goals"] if paused(cfg, g["name"])]
    note = f"; paused, not carried: {', '.join(skipped)}" if skipped else ""
    return next_goals(src["goals"], cfg), f"Cycle {src['no']}", note, []


def regoal(no: int, dry=False) -> str:
    """Set open Cycle NO's goals to the temporary_goals period its first day falls in: only its goal lines change
 (plus the period's remark line under them); refuses a settled Cycle or one outside every period."""
    cycles = load_all()
    c = by_no(cycles, no)
    if not c:
        raise ActionError(f"Cycle {no} not found")
    if c["settled"]:
        raise ActionError(f"refuse: Cycle {no} is already settled")
    p = period_for(c["start"])
    if not p:
        raise ActionError(f"refuse: Cycle {no} ({c['start']}) is in no temporary_goals period")
    new = goal_lines(p["goals"]) + ([f"<div>{html.escape(p['note'])}</div>"] if p.get("note") else [])
    if dry:
        return "\n".join([f"DRY regoal Cycle {no}: {c['start']} ~ {c['end']}; period {p['from']}~{p['to']}",
                          *(f"  • {g['name']}" + (f" — {g['detail']}" if g["detail"] else "") for g in p["goals"])])

    def apply(lines):
        cur = _find(lines, date.fromisoformat(c["note"]["start"]), no)
        i, stop = cur["span"]
        k = next((j for j in range(i, stop) if text_of(lines[j]).startswith(GOAL_WORDS)), None)
        if k is None:
            raise ActionError(i18n.t("server.cycle.no_goal_line", no=no))
        end = k + 1
        while end < stop and (GOAL_RE.match(re.sub(r"</?(?:font|span)[^>]*>", "", lines[end][5:-6] if lines[end].startswith("<div>") else lines[end]).strip())
                              or (p.get("note") and text_of(lines[end]) == p["note"])):
            end += 1
        old = [text_of(x) for x in lines[k + 1:end]]
        lines[k + 1:end] = new
        return i18n.t("server.cycle.regoaled", no=no, join=' / '.join(g['name'] for g in p['goals']), v=' / '.join(old) or i18n.t('server.cycle.none'))
    return _edit(c["note"]["id"], apply)


def create_next(now=None, dry=False) -> str:
    """Open the Cycle after the latest one with the same goals: same week note after a Wednesday,
 a new week note (named like the Timeline weeks) after a Saturday. Refuses when it already exists."""
    now = now or tl_line.rec_now()
    cycles = load_all()
    if not cycles:
        raise ActionError("no Cycle to continue from")
    last = cycles[-1]
    if not last["settled"] and now.date() <= last["end"]:
        raise ActionError(f"refuse: Cycle {last['no']} is still open (ends {last['end']}); settle it first")
    nb = next_bounds(last["end"], now.date())
    if any(c["start"] == nb[0] for c in cycles):
        raise ActionError(f"Cycle starting {nb[0]} already exists")
    cfg = rules()
    goals, origin, note, remark = planned_goals(cycles, nb[0], cfg)
    block = [header_line(last["no"] + 1, *nb), i18n.t("server.cycle.goal_head_div"), *goal_lines(goals), *remark, "<div><br></div>"]
    if dry:
        return "\n".join([f"DRY Cycle {last['no'] + 1}: {nb[0]} ~ {nb[1]}; goals from {origin}{note}",
                          *(f"  • {g['name']}" + (f" — {rescale(g['detail'], 3)}" if g["detail"] else "") for g in goals)])
    notes = list_notes()
    host = next((n for n in notes if n["start"] <= nb[0] <= n["end"]), None)
    if host:
        def apply(lines):
            while lines and text_of(lines[-1]) == "":
                lines.pop()
            lines.extend(["<div><br></div>", "<div>---</div>", "<div><br></div>", *block])
        _edit(host["id"], apply)
        where = host["name"]
    else:
        latest = notes[-1]
        monday = nb[0] - timedelta(days=nb[0].weekday())
        week = latest["week"] + max(1, (monday - latest["start"]).days // 7)
        title = i18n.t("server.cycle.week_title", prefix=latest['prefix'], week=week, isoformat=monday.isoformat(), isoformat2=(monday + timedelta(days=6)).isoformat())
        body = "\n".join([f"<div>{title}</div>", i18n.t("server.cycle.rules_ref"), "<div>---</div>", "<div><br></div>", *block])
        osa('on run argv\ntell application "Notes" to make new note at folder (item 2 of argv) with properties {body:item 1 of argv}\nend run', body, FOLDER)
        if not any(n["name"] == title for n in list_notes()):
            raise ActionError("VERIFY FAILED: new Cycle week note not found after creation")
        where = title
    return f"created Cycle {last['no'] + 1}: {nb[0]} ~ {nb[1]} in {where}; goals from {origin}{note}"


def start_first(goals, now=None, dry=False) -> str:
    """Cycle 1 with the user's own GOALS ("NAME" or "NAME | what counts as done"): the Notes folder and week note are made here."""
    now = now or tl_line.rec_now()
    parts = [g.partition("|") for g in goals]
    rows = [{"name": n.strip(), "detail": d.strip()} for n, _, d in parts if n.strip()]
    if not 1 <= len(rows) <= 3:
        raise ActionError("one to three goals")
    d = now.date()
    s, e = cycle_bounds(d) or cycle_bounds(d + timedelta(days=1))
    if dry:
        return f"DRY Cycle 1: {s} ~ {e}; goals: {', '.join(g['name'] for g in rows)}"
    tl_service.ensure_folder(FOLDER)
    if load_all():
        raise ActionError("a Cycle already exists: use create-next")
    monday = s - timedelta(days=s.weekday())
    title = i18n.t("server.cycle.week_title", prefix=i18n.t("server.timeline.week.first_prefix"), week=1, isoformat=monday.isoformat(),
                   isoformat2=(monday + timedelta(days=6)).isoformat())
    body = "\n".join([f"<div>{title}</div>", "<div>---</div>", "<div><br></div>", header_line(1, s, e), i18n.t("server.cycle.goal_head_div"),
                      *goal_lines(rows), "<div><br></div>"])
    osa('on run argv\ntell application "Notes" to make new note at folder (item 2 of argv) with properties {body:item 1 of argv}\nend run', body, FOLDER)
    if not any(c["start"] == s for c in load_all()):
        raise ActionError("VERIFY FAILED: the first Cycle was not found after creation")
    return f"created Cycle 1: {s} ~ {e} in {title}"


def retime(no: int, end: date) -> str:
    """Shorten Cycle NO to end on END (e.g. a Mon-Sat Cycle back to Mon-Wed) and rescale N-day thresholds."""
    c = by_no(load_all(), no)
    if not c:
        raise ActionError(f"Cycle {no} not found")
    if c["settled"]:
        raise ActionError(f"refuse: Cycle {no} is already settled")
    days = (end - c["start"]).days + 1

    def apply(lines):
        cur = _find(lines, date.fromisoformat(c["note"]["start"]), no)
        i, stop = cur["span"]
        lines[i] = header_line(no, c["start"], end)
        for k in range(i + 1, stop):
            lines[k] = THRESH_RE.sub(lambda m: rescale(m.group(0), days), lines[k])
        return i18n.t("server.cycle.retimed", no=no, start=c['start'], end=end, days=days)
    return _edit(c["note"]["id"], apply)


# ---------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    q = sub.add_parser("status"); q.add_argument("--date")
    q = sub.add_parser("evidence"); q.add_argument("--cycle", type=int)
    q = sub.add_parser("settle"); q.add_argument("--cycle", type=int, required=True)
    q.add_argument("--goal", action="append", required=True, metavar="NAME=pass|fail|WHY")
    q.add_argument("--conclusion", help=i18n.t("server.cycle.conclusion_help"))
    q.add_argument("--amend", metavar="REASON", help="correct an already settled Cycle; the reason is required and kept in the note")
    q = sub.add_parser("start"); q.add_argument("--goal", action="append", required=True, metavar="NAME|DETAIL"); q.add_argument("--dry", action="store_true")
    q = sub.add_parser("create-next"); q.add_argument("--dry", action="store_true", help="print the next Cycle and its goals, write nothing")
    q = sub.add_parser("retime"); q.add_argument("--cycle", type=int, required=True); q.add_argument("--end", required=True)
    q = sub.add_parser("regoal"); q.add_argument("--cycle", type=int, required=True); q.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    try:
        if a.cmd == "check":
            need = duties()
            if not need:
                print(f"SKIP: nothing pending at {tl_line.sgt_now():%a %H:%M} {tl_line.localtz.abbr()}"); sys.exit(3)
            print("\n".join(need))
        elif a.cmd == "status":
            print(json.dumps(status(date.fromisoformat(a.date) if a.date else None), ensure_ascii=False, indent=1))
        elif a.cmd == "evidence":
            print(evidence_text(a.cycle))
        elif a.cmd == "settle":
            goals = []
            for g in a.goal:
                name, _, rest = g.partition("=")
                verdict, _, why = rest.partition("|")
                if verdict not in ("pass", "fail"):
                    sys.exit(f"bad --goal {g!r}: expected NAME=pass|WHY or NAME=fail|WHY")
                goals.append((name.strip(), verdict, why.strip()))
            print(settle(a.cycle, goals, a.conclusion, amend=a.amend))
        elif a.cmd == "start":
            print(start_first(a.goal, dry=a.dry))
        elif a.cmd == "create-next":
            print(create_next(dry=a.dry))
        elif a.cmd == "retime":
            print(retime(a.cycle, date.fromisoformat(a.end)))
        elif a.cmd == "regoal":
            print(regoal(a.cycle, a.dry))
    except ActionError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
