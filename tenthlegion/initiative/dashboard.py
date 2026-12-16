# SPDX-License-Identifier: MIT
"""The web page's Initiative view (GET /api/initiative): what it is doing now, why, the quota it may use, its
fronts and backlog, every task it ran, its recent decisions and the reports of its latest two days (reports.py).
Read-only: it never takes the tick lock or writes state.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import initiative  # first: it puts dispatch/ and its siblings on sys.path
from initiative import dispatch, home, planner
import reports
from core import i18n  # noqa: E402 labels in the interface language (tenthlegion/ is on sys.path via initiative)

TASKS_SHOWN = 60
DECISIONS_SHOWN = 40
SERIES_HOURS = 48
MODE = {"night": i18n.t("server.initiative.dashboard.mode_night"), "idle": i18n.t("server.initiative.dashboard.mode_idle"), "active": i18n.t("server.initiative.dashboard.mode_active")}
STATE_LABEL = {"pending": i18n.t("server.initiative.dashboard.pending"), "running": i18n.t("server.initiative.dashboard.running"), "done": i18n.t("server.initiative.dashboard.done"), "failed": i18n.t("server.initiative.dashboard.failed"), "aborted": i18n.t("server.initiative.dashboard.aborted"), "expired": i18n.t("server.initiative.dashboard.expired"),
               "covered": i18n.t("server.initiative.dashboard.covered")}


def _readings(now, hours):
    """Weekly-used readings of the last HOURS from quota.jsonl (tail only), as chart points."""
    path = initiative.STATE / "quota.jsonl"
    since, out = now - timedelta(hours=hours), []
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(f.tell() - 600_000, 0))
            lines = f.read().decode("utf-8", "ignore").splitlines()[1:]
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
            at = datetime.fromisoformat(r["at"])
        except (ValueError, KeyError):
            continue
        if r.get("ok") and r.get("seven_day") and at >= since:
            out.append({"at": r["at"][:16], "used": r["seven_day"]["used"], "ours": bool(r.get("ours"))})
    return out


def _job(t):
    """Live facts of a task's dispatch job: what it is doing now (progress), model, turns."""
    if not t.get("job"):
        return {}
    try:
        j = dispatch.read_job(t["job"])
    except (dispatch.DispatchError, OSError, ValueError):
        return {}
    return {"job_status": j.get("status"), "progress": (j.get("progress") or "")[-600:], "model": j.get("model"),
            "turns": j.get("turns"), "job_started": j.get("started"), "job_finished": j.get("finished")}


def _minutes(a, b):
    try:
        return round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60)
    except (TypeError, ValueError):
        return None


def _task(t, now, live=False):
    row = {k: t.get(k) for k in ("id", "title", "topic", "front", "kind", "status", "mode", "about", "planned", "started", "finished",
                                 "job", "attempts", "deadline", "need", "decision", "where", "covered_by", "handled")}
    row["label"] = STATE_LABEL.get(t["status"], t["status"])
    row["result"] = re.sub(r"\*\*|__|(^|\s)#{1,6}\s", " ", " ".join(str(t.get("result") or "").split())).strip()[:700]   # plain text on the page
    row["files"] = [str(f).rsplit("/", 1)[-1] for f in t.get("files") or []]
    row["minutes"] = _minutes(t.get("started"), t.get("finished") or (now.isoformat(timespec="seconds") if live else None))
    if live:
        row.update(_job(t))
    return row


def view(cfg, now, zone=None):
    """ZONE: his wall clock, the day a report counts for (default: NOW's zone)."""
    c = initiative.settings(cfg)
    b = initiative.Backlog().load()
    data, last = b.data, b.data.get("last") or {}
    q = last.get("quota") or {}
    running = [_task(t, now, live=True) for t in b.having("running")]
    ended = sorted((t for t in b.tasks if t["status"] in ("done", "failed", "aborted")), key=lambda t: t.get("started") or "", reverse=True)
    week_ago = (now - timedelta(days=7)).isoformat()
    today = now.date().isoformat()
    fronts = []
    for f in data.get("fronts") or []:
        mine = [t for t in b.tasks if t.get("front") == f.get("name")]
        fronts.append({**{k: f.get(k) for k in ("name", "status", "next", "deadline", "decision", "about", "closed")},
                       "gaps": [{"title": t["title"], "status": t["status"], "label": STATE_LABEL.get(t["status"], t["status"]),
                                 "where": t.get("where"), "covered_by": t.get("covered_by"), "id": t["id"]}
                                for t in mine if t["status"] in ("pending", "running", "covered", "done")][-6:]})
    week, cycle, day = data.get("week") or {}, data.get("cycle") or {}, data.get("day") or {}
    today_his = day.get("his", 0.0) if day.get("date") == today else 0.0
    pace = daytime = None
    if q.get("ok"):     # recomputed from the last reading, so the numbers show whatever the last decision stopped at
        pace = initiative.quota.pace(q, now, c, week.get("own", 0.0))
        daytime = initiative.quota.daytime(q, now, c, today_his, week.get("own", 0.0), data.get("samples") or [])
    cap = (pace or {}).get("cycle_cap_pct")
    tick = datetime.fromisoformat(last["at"]) + timedelta(minutes=c["tick_minutes"]) if last.get("at") else None
    return {
        "now": now.isoformat(timespec="seconds"),
        "enabled": bool(c["enabled"]),
        "home": str(home.root(c)),
        "rules": {"night": c["night_hours"], "day_enabled": bool(c.get("day_enabled", True)), "day_active": bool(c.get("day_active", True)),
                  "day_idle_minutes": c["day_idle_minutes"], "deep_idle_minutes": c["deep_idle_minutes"],
                  "min_week_remaining_pct": c["min_week_remaining_pct"], "stop_week_remaining_pct": c["stop_week_remaining_pct"],
                  "busy_burn_pct_per_hour": c["busy_burn_pct_per_hour"], "surge_pct_per_hour": c["surge_pct_per_hour"],
                  "surge_hours": c["surge_hours"], "day_pace_slack": c["day_pace_slack"], "max_own_share": c["max_own_share"],
                  "reserve_factor": c["reserve_factor"], "job_model": c["job_model"], "job_max_minutes": c["job_max_minutes"]},
        "now_state": {"at": last.get("at"), "mode": last.get("mode"), "mode_label": MODE.get(last.get("mode"), i18n.t("server.initiative.dashboard.waiting")),
                      "go": bool(last.get("go")), "allowed": bool(last.get("go") or last.get("allowed")), "reason": last.get("reason") or "", "next_check": tick and tick.isoformat(timespec="minutes"),
                      "tripped": cycle.get("tripped") or ""},
        "quota": {"ok": bool(q.get("ok")), "week": q.get("seven_day"), "five_hour": q.get("five_hour"), "read_at": q.get("at"),
                  "own_week": round(week.get("own", 0.0), 1), "cycle_spent": round(cycle.get("spent", 0.0), 1), "cycle_cap": cap,
                  "today_his": round(today_his, 1),
                  "today_own": round(day.get("own", 0.0), 1) if day.get("date") == today else 0.0,
                  "pace": pace, "day": daytime and {**daytime["facts"], "go": daytime["go"], "reason": daytime["reason"]},
                  "own_limit": round(initiative.quota.own_limit(week.get("used", 0), week.get("own", 0.0), c), 1) if week else None},
        "series": _readings(now, SERIES_HOURS),
        "running": running,
        "tasks": [_task(t, now) for t in ended[:TASKS_SHOWN]],
        "backlog": [_task(t, now) for t in sorted(b.having("pending"), key=lambda t: t.get("planned") or "")],
        "covered": [_task(t, now) for t in b.having("covered")],
        "fronts": fronts,
        "open_fronts": len(planner.open_fronts(data.get("fronts") or [])),
        "decisions": list(reversed((data.get("decisions") or [])[-DECISIONS_SHOWN:])),
        "trips": list(reversed((data.get("trips") or [])[-10:])),
        "reports": reports.recent(home.root(c), zone or now.tzinfo),
        "stats": {"today_done": sum(t["status"] == "done" and (t.get("finished") or "")[:10] == today for t in b.tasks),
                  "week_done": sum(t["status"] == "done" and (t.get("finished") or "") >= week_ago for t in b.tasks),
                  "pending": len(b.having("pending")), "running": len(running),
                  "plans": (data.get("plans") or {}).get("count", 0), "plan_cost_usd": data.get("plan_cost_usd", 0.0)},
    }
