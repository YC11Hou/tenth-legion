# SPDX-License-Identifier: MIT
"""Iron law 1, what: the algorithm that works out everything Tenth Legion could usefully do for the user right now.

 survey everything under way or coming up, from every source, not just the last conversation: dispatched jobs, the
 Timeline (done and planned), Reminders with dates, standing documents, mail and WeChat (sources.py: course
 groups, school and vendor mail), open questions of existing topics, and the gaps already filled or queued
 fronts one cheap no-tools model call turns that into the list of fronts (a trip, a course project, an interview,
 a job search...), each with the decision he must make or the deliverable he must hand in, and its date
 gaps the same call derives, front by front, what information or preparation is still missing before that
 decision can be made or that deliverable handed in (reputation and comparison of a pending choice,
 technical research for an assignment...), and where that information lives, so the agent goes straight
 there instead of searching widely. Too little known about a front is itself a gap, never a reason to skip
 it; work already under way elsewhere is marked covered and never redone
 admit rules drop what is out of bounds: repeats, covered work, unknown projects, passed deadlines, empty requests
 fallback an open front left without any gap gets a deterministic "find out what is missing" task, so a quiet
 backlog never means "nothing to do" while fronts are open
 rank score orders the backlog: worth, urgency by the gap's or its front's date, a front nobody worked on
 lately, continuing a topic, minus fatigue on an overworked topic

The backlog is replenished whenever it runs low (initiative.py should_plan), not once a cycle. The result is only a
backlog: quota.py decides if and when anything runs, home.py where.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n, localtz  # noqa: E402 prompts in the interface language; the Reminders list from config
from core.home import desk  # noqa: E402

ASK_TIMEOUT_S = 300
REQUEST_CHARS, RESULT_CHARS = 280, 500
MAX_JOBS = 60
FILE_CHARS = 2500
PER_FRONT = 3             # gaps admitted per front in one plan, so one big front cannot crowd out the rest
FILLED_DAYS = 7           # filled gaps shown to the planner, so it builds on them instead of asking again
KINDS = ("compare", "reputation", "verify", "research", "prepare", "status")

SYSTEM = i18n.t("prompts.initiative.planner.system")

_STR = {"type": "string"}
SCHEMA = {"type": "object", "required": ["fronts", "gaps"], "properties": {
    "fronts": {"type": "array", "items": {"type": "object", "required": ["name", "status", "next", "deadline", "decision", "about", "closed"],
                                          "properties": {k: _STR for k in ("name", "status", "next", "deadline", "decision", "about", "closed")}}},
    "gaps": {"type": "array", "items": {
        "type": "object",
        "required": ["front", "kind", "title", "need", "decision", "where", "about", "topic", "source", "request", "value",
                     "deadline", "covered_by"],
        "properties": {**{k: _STR for k in ("front", "title", "need", "decision", "where", "about", "topic", "source", "request",
                                            "deadline", "covered_by")},
                       "kind": {"type": "string", "enum": list(KINDS)}, "value": {"type": "integer"}}}}}}


def _squash(text, limit):
    text = " ".join(str(text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def job_lines(jobs, now, days, exclude):
    """Newest first: what was asked of each project and what came back. Initiative's own jobs are not evidence."""
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")
    keep = [j for j in jobs if (j.get("created") or "") >= since and j.get("project") not in exclude
            and not j.get("initiative")]
    keep.sort(key=lambda j: j.get("created") or "", reverse=True)
    return [i18n.t("prompts.initiative.planner.job_line", created=j['created'][:10], project=j['project'], get=j.get('status'), squash=_squash(j.get('prompt'), REQUEST_CHARS), v=_squash(j.get('result'), RESULT_CHARS) or i18n.t("prompts.initiative.planner.in_progress")) for j in keep[:MAX_JOBS]]


def timeline_lines(now, days, ahead=14):
    """What was done each day and what is planned ahead; best effort, one bad source must not stop the survey."""
    try:
        import tl_service
        since, until = (now - timedelta(days=days)).date(), (now + timedelta(days=ahead)).date()
        out, day = [], since
        while day <= until:
            try:
                for d in tl_service.week_view(day, now)["days"]:
                    want = ("done", "running", "paused") if d["date"] <= now.date().isoformat() else ("todo",)
                    names = [r["name"] for r in d["rows"] if r["status"] in want]
                    if names and since.isoformat() <= d["date"] <= until.isoformat():
                        out.append((d["date"], i18n.t("prompts.initiative.planner.list_sep").join(_squash(n, 40) for n in names)))
            except Exception:       # a week with no note yet
                pass
            day += timedelta(days=7 - day.weekday())
        return [i18n.t("prompts.initiative.planner.day_line", a=a, b=b) for a, b in sorted(set(out))]
    except Exception as e:
        return [i18n.t("prompts.initiative.planner.no_timeline", squash=_squash(e, 80))]


def reminder_lines(workspace):
    """Open items with dates in the important-items reminder list, the user's own list of what matters."""
    tool = Path(workspace) / "skills" / "reminders-date" / "list_reminders.swift"
    try:
        r = subprocess.run(["swift", str(tool), localtz.setting("reminders_list", "Tenth Legion"), "14"], capture_output=True, text=True, timeout=60)
        return r.stdout.strip().splitlines()[:80]
    except (OSError, subprocess.SubprocessError) as e:
        return [i18n.t("prompts.initiative.planner.no_reminders", squash=_squash(e, 80))]


def file_lines(paths, base):
    """Standing documents named in config: their head and tail, where plans and the latest entries live."""
    out = []
    for raw in paths:
        p = Path(raw).expanduser()
        p = p if p.is_absolute() else Path(base) / p
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        body = text if len(text) <= 2 * FILE_CHARS else text[:FILE_CHARS] + "\n…\n" + text[-FILE_CHARS:]
        out.append(f"### {p.name}\n{body}")
    return out


def preferences():
    try:
        import pref_service
        return pref_service.context(["dispatch", "timeline-plan"])   # the latter holds his "no prep needed for X" rules
    except Exception:
        return ""


def gap_lines(tasks, now, days=FILLED_DAYS):
    """What Initiative already found (filled, with the gist of the result) and what is queued, for the next plan."""
    since = (now - timedelta(days=days)).isoformat()
    filled = [i18n.t("prompts.initiative.planner.filled", v=t.get('front') or t.get('topic'), title=t['title'], squash=_squash(t.get('result'), 200))
              for t in tasks if t.get("status") == "done" and (t.get("finished") or "") >= since]
    queued = [i18n.t("prompts.initiative.planner.queued", v=t.get('front') or t.get('topic'), title=t['title'], v2=i18n.t("prompts.initiative.planner.doing") if t['status'] == 'running' else i18n.t("prompts.initiative.planner.queued_word"))
              for t in tasks if t.get("status") in ("pending", "running")]
    covered = [i18n.t("prompts.initiative.planner.covered", get=t.get('front'), title=t['title'], get2=t.get('covered_by')) for t in tasks if t.get("status") == "covered"
               and (t.get("planned") or "") >= since]
    return filled, queued + covered


def build_request(projects, ev, known, prefs, max_gaps, topics=(), filled=(), queued=()):
    """EV is the survey: {jobs, timeline, reminders, files, mail, wechat, later}, each a list of lines."""
    rows = "\n".join(i18n.t("prompts.initiative.planner.project_row", name=p['name'], get=p.get('purpose', '')) for p in projects)
    open_rows = "\n".join(i18n.t("prompts.initiative.planner.topic_row", topic=t['topic'], v=t['open'] or i18n.t("prompts.initiative.planner.no_open")) for t in topics)
    part = lambda title, lines: f"\n\n## {title}\n" + ("\n".join(lines) or i18n.t("prompts.initiative.planner.none"))
    return (i18n.t("prompts.initiative.planner.projects", prefs=prefs, rows=rows) + part(i18n.t("prompts.initiative.planner.sec_jobs"), ev["jobs"]) +
            part(i18n.t("prompts.initiative.planner.sec_timeline"), ev["timeline"]) + part(i18n.t("prompts.initiative.planner.sec_reminders"), ev["reminders"]) +
            part(i18n.t("prompts.initiative.planner.sec_files"), ev["files"]) + part(i18n.t("prompts.initiative.planner.sec_mail"), ev.get("mail") or []) +
            part(i18n.t("prompts.initiative.planner.sec_wechat"), ev.get("wechat") or []) +
            part(i18n.t("prompts.initiative.planner.sec_later"), ev.get("later") or []) + part(i18n.t("prompts.initiative.planner.sec_topics"), open_rows.splitlines()) +
            part(i18n.t("prompts.initiative.planner.sec_filled"), list(filled)) +
            part(i18n.t("prompts.initiative.planner.sec_queued"), list(queued)) +
            part(i18n.t("prompts.initiative.planner.sec_known"), [f"- {t}" for t in known]) +
            i18n.t("prompts.initiative.planner.closing", max_gaps=max_gaps, PER_FRONT=PER_FRONT))


def in_language(text: str) -> str:
    """TEXT with its "in Chinese" following the interface language (core/i18n.py via dispatch); unchanged for zh."""
    where = str(Path(__file__).resolve().parents[1] / "dispatch")
    if where not in sys.path:
        sys.path.insert(0, where)
    import dispatch
    return text if dispatch.i18n.is_zh() else text.replace("in Chinese", f"in {dispatch.lang_word()}")


def ask(claude, model, request):
    """One no-tools model call with no CLAUDE.md, no memory and no MCP; returns (fronts, gaps, cost)."""
    env = {k: v for k, v in os.environ.items()
           if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")}
    env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    cmd = [claude, "-p", request, "--effort", "medium", "--model", model, "--tools", "", "--strict-mcp-config", "--system-prompt", in_language(SYSTEM),
           "--no-session-persistence", "--disable-slash-commands", "--output-format", "json",
           "--json-schema", json.dumps(SCHEMA)]
    r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=ASK_TIMEOUT_S)
    data = json.loads(r.stdout.strip().splitlines()[-1])
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    return out.get("fronts") or [], out.get("gaps") or out.get("tasks") or [], data.get("total_cost_usd")


def _key(title):
    return re.sub(r"[\W_]+", "", str(title or "")).lower()


def _deadline(text):
    try:
        return date.fromisoformat(str(text or "").strip()[:10])
    except ValueError:
        return None


def covered(gap, projects):
    """Covered means another listed project is on it: `covered_by` must name one, else the gap is queued after all
 (the planner tends to mark "partly done, remainder open" as covered)."""
    text = str(gap.get("covered_by") or "").lower()
    return bool(text.strip()) and any(p.lower() in text for p in projects if p)


def clean(gaps, allowed, known_titles, max_gaps, today=None):
    """Admit: keep what the rules allow (a known project or none, not a repeat, a real request, not already too late),
 at most PER_FRONT a front. Returns (admitted, covered): covered gaps are work under way elsewhere, kept only as record."""
    seen = {_key(t) for t in known_titles}
    out, held, per = [], [], {}
    for t in sorted(gaps, key=lambda x: -int(x.get("value") or 0)):
        k, due = _key(t.get("title")), _deadline(t.get("deadline"))
        late = bool(today and due and due < today)
        if (t.get("about") or "") not in allowed and t.get("about"):
            continue
        if not k or k in seen or not str(t.get("request") or "").strip() or late:
            continue
        seen.add(k)
        if covered(t, allowed):
            held.append(t)
            continue
        front = t.get("front") or ""
        if per.get(front, 0) >= PER_FRONT:
            continue
        per[front] = per.get(front, 0) + 1
        out.append(t)
    return out[:max_gaps], held


def open_fronts(fronts):
    return [f for f in fronts if f.get("name") and not str(f.get("closed") or "").strip()]


def fallback(fronts, tasks, now, allowed, every_days=3):
    """Every open front with nothing queued, running or recently filled gets one "find out what is missing" gap, so
 the backlog is never empty while a front is open. One per front per EVERY_DAYS, so a front that research cannot
 move does not eat the budget."""
    since = (now - timedelta(days=every_days)).isoformat()
    out = []
    for f in open_fronts(fronts):
        mine = [t for t in tasks if t.get("front") == f["name"]]
        if any(t["status"] in ("pending", "running", "covered") for t in mine):
            continue
        if any((t.get("finished") or t.get("planned") or "") >= since for t in mine):
            continue
        about = f.get("about") if f.get("about") in allowed else ""
        title = i18n.t("prompts.initiative.planner.fallback_title", name=f['name'])
        out.append({"front": f["name"], "kind": "status", "title": title, "about": about, "topic": f.get("name"),
                    "need": i18n.t("prompts.initiative.planner.fallback_need", v=f.get('decision') or f.get('next') or i18n.t("prompts.initiative.planner.push_on")), "decision": f.get("decision") or "",
                    "source": i18n.t("prompts.initiative.planner.fallback_source", get=f.get('status'), get2=f.get('next')),
                    "request": (i18n.t("prompts.initiative.planner.fallback_request", name=f['name'], get=f.get('status'), get2=f.get('next'), v=f.get('decision') or i18n.t("prompts.initiative.planner.unstated"))),
                    "value": 3, "deadline": f.get("deadline") or "", "covered_by": ""})
    return out


def urgency(task, today, front_due=None) -> float:
    """0 without a deadline; rises to 1 as the date when the answer stops mattering comes close. The gap's own date
 first, else its front's."""
    due = _deadline(task.get("deadline")) or front_due
    if not due:
        return 0.0
    days = (due - today).days
    return 1.0 if days <= 3 else 0.7 if days <= 7 else 0.4 if days <= 14 else 0.1


def score(task, today, topics, recent, fronts=None, front_recent=None) -> float:
    """Rank: value decides most, a close deadline can overtake it, a front nobody worked on for days earns a turn,
 picking a topic back up earns a little, and each run the same topic had this week costs a little, so one subject
 cannot eat every night. FRONTS maps front name -> deadline; FRONT_RECENT counts recent runs per front."""
    front = task.get("front")
    front_due = _deadline((fronts or {}).get(front))
    neglected = 1.5 if front and fronts is not None and not (front_recent or {}).get(front) else 0.0
    return (2.0 * int(task.get("value") or 0) + 3.0 * urgency(task, today, front_due) + neglected
            + (1.0 if task.get("topic") in topics else 0.0) - 1.5 * recent.get(task.get("topic"), 0))
