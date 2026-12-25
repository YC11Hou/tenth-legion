# SPDX-License-Identifier: MIT
"""Iron law 3, how much: the user is the main user; Initiative only spends what he provably will not need, and stops itself.

Six layers: thresholds (never start below a remaining percentage), pace (budget from what stays spare after his own
weekly rate is projected to the reset, the same budget by day and by night, unused budget rolling forward), his live
rate (while he burns fast himself nothing new starts: that headroom is his), own share (Initiative may never become the
main user of a week), a daytime test for working while he is at the Mac (daytime: today's use behind his usual
pace, room left for a heavy rest of the day) and a burn breaker (multi-window burn rate, as in SRE error-budget alerting: both a long and a short window too fast, or a
projection that would reach the floor before he wakes, stops the running jobs and ends the cycle).

`claude -p /usage` is a local command: no model call, cost 0, and it needs no credential handling here. It prints
`Current session: N% used · resets...` for the 5-hour window (omitted while the account reports no such window) and
`Current week (all models): N% used · resets...`. An unreadable week means no-go: spare capacity must be proven.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
import core  # noqa: E402,F401 puts tenthlegion/dispatch on sys.path
import accountswitch  # noqa: E402
from core import i18n  # noqa: E402 text in the interface language; recognizers take every pack
from core.home import desk  # noqa: E402

ROW = re.compile(r"^Current (session|week \(([^)]+)\)): (\d+)% used(?: \S (.+))?$")
RESET = re.compile(r"resets\s+(?:(\w{3})\s+(\d{1,2})\s+at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)(?:\s*\(([^)]+)\))?", re.I)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
USAGE_TIMEOUT_S = 60


def unscanned(cmd):
    """CMD, unable to read Claude's own session records. Below the percentages /usage prints what used them, and for that reads every record
 of the last 7 days: 7.2 GB each quarter hour, which pushed everybody else's memory out."""
    records = os.path.realpath(Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects")
    box = shutil.which("sandbox-exec")
    return [box, "-p", f"(version 1)(allow default)(deny file-read* (subpath {json.dumps(records, ensure_ascii=False)}))", *cmd] if box else cmd


def parse_reset(text, now):
    """`resets Nov 12 at 5am (<Zone>)` or `resets 3:30am (...)` -> aware datetime, always in the future."""
    m = RESET.search(text or "")
    if not m:
        return None
    mon, day, hour, minute, ampm, zone = m.groups()
    hour = int(hour) % 12 + (12 if ampm.lower() == "pm" else 0)
    try:
        tz = ZoneInfo(zone) if zone else now.tzinfo
    except Exception:
        tz = now.tzinfo
    base = now.astimezone(tz)
    if mon:
        if mon.title() not in MONTHS:
            return None
        at = base.replace(month=MONTHS.index(mon.title()) + 1, day=int(day), hour=hour, minute=int(minute or 0),
                          second=0, microsecond=0)
        return at if at > base else at.replace(year=at.year + 1)
    at = base.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
    return at if at > base else at + timedelta(days=1)


def parse_usage(text, now):
    """The /usage report -> {five_hour, seven_day, other}; each window {used, remaining, resets} or None."""
    out = {"five_hour": None, "seven_day": None, "other": {}}
    for line in (text or "").splitlines():
        m = ROW.match(line.strip())
        if not m:
            continue
        used = int(m.group(3))
        at = parse_reset(m.group(4) or "", now)
        win = {"used": used, "remaining": 100 - used, "resets": at.isoformat() if at else None}
        if m.group(1) == "session":
            out["five_hour"] = win
        elif m.group(2) == "all models":
            out["seven_day"] = win
        else:
            out["other"][m.group(2)] = win
    return out


def read(claude, now):
    """One free /usage call. ok=False (with `error`) whenever the weekly number could not be read."""
    import ai
    if Path(claude).parent == ai.ENTRY:
        try:
            route = ai.route("dispatch")
        except ai.store.NotReady:
            return {"ok": False, "at": now.isoformat(), "error": "No dispatch route"}
        if "usage" not in route.caps:
            return {"ok": False, "at": now.isoformat(), "error": "No subscription telemetry"}
        if route.runtime == "codex":
            from ai import plan
            return plan.read(route, now)
        if route.provider != "claude" or not route.bin:
            return {"ok": False, "at": now.isoformat(), "error": "Unknown subscription"}
        claude = route.bin
    env = {k: v for k, v in os.environ.items()
           if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")}
    cmd = [claude, "-p", "/usage", "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"]
    try:
        r = subprocess.run(unscanned(cmd), cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=USAGE_TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as e:
        return {"ok": False, "error": f"/usage failed: {e}", "at": now.isoformat()}
    parsed = parse_usage(data.get("result") or "", now)
    q = {**parsed, "ok": bool(parsed["seven_day"]), "at": now.isoformat(), "cost_usd": data.get("total_cost_usd"),
         "account": accountswitch.current()[:8]}         # a reading speaks only for the account it was taken on
    if not q["ok"]:
        q["error"] = "no weekly row in /usage: " + str(data.get("result") or "")[:160]
    return q


def rate(samples, now, minutes, key="seven_day"):
    """Percent per hour over the last MINUTES, from timed readings; None until the window is half covered."""
    since = now - timedelta(minutes=minutes)
    rows = [(datetime.fromisoformat(s["at"]), s[key]["used"]) for s in samples if s.get("ok") and s.get(key)]
    inside = [r for r in rows if r[0] >= since]
    if len(inside) == 1:        # readings 15 min apart: the one just before the window closes a short one
        inside = [r for r in rows if since - timedelta(minutes=minutes) <= r[0] < since][-1:] + inside
    if len(inside) < 2 or (inside[-1][0] - inside[0][0]).total_seconds() < minutes * 30:
        return None
    # A window reset drops the number; only a rise counts as burn.
    return max(inside[-1][1] - inside[0][1], 0) / ((inside[-1][0] - inside[0][0]).total_seconds() / 3600)


def his_rate(samples, now, minutes, key="seven_day"):
    """the user's own burn in percent per hour over the last MINUTES: only spans between readings with no Initiative job
 running (`ours` false at both ends) count; None until such spans cover half the window."""
    since = now - timedelta(minutes=minutes)
    rows = [(datetime.fromisoformat(s["at"]), s[key]["used"], bool(s.get("ours"))) for s in samples
            if s.get("ok") and s.get(key) and datetime.fromisoformat(s["at"]) >= since]
    rise = span = 0.0
    for (t0, u0, o0), (t1, u1, o1) in zip(rows, rows[1:]):
        if not (o0 or o1):
            rise += max(u1 - u0, 0)
            span += (t1 - t0).total_seconds()
    return None if span < minutes * 30 else rise / (span / 3600)


def breaker(q, samples, now, c, cycle_spent=0.0, cycle_cap=None):
    """Why running jobs must stop now, or ''. Hard floors first, then overspending, burn rate, the projection to wake-up."""
    floor = must_stop(q, c)
    if floor or not q.get("ok"):
        return floor
    if cycle_cap is not None and cycle_spent > cycle_cap * c["overspend_factor"]:
        return i18n.t("server.initiative.quota.overspent", cycle_spent=cycle_spent, cycle_cap=cycle_cap)
    fast = [m for m in (rate(samples, now, c["burn_long_minutes"]), rate(samples, now, c["burn_short_minutes"]))]
    if all(r is not None and r > c["max_burn_pct_per_hour"] for r in fast):
        return i18n.t("server.initiative.quota.week_burn", fast=fast[0], max_burn_pct_per_hour=c['max_burn_pct_per_hour'])
    five = [rate(samples, now, c["burn_long_minutes"], "five_hour"), rate(samples, now, c["burn_short_minutes"], "five_hour")]
    if all(r is not None and r > c["max_burn_5h_pct_per_hour"] for r in five):
        return i18n.t("server.initiative.quota.five_burn", five=five[0], max_burn_5h_pct_per_hour=c['max_burn_5h_pct_per_hour'])
    # The sleep is what must be protected: project to his wake-up, but by day no further than a night's length ahead.
    wake = now.replace(hour=c["wake_hour"], minute=0, second=0, microsecond=0)
    wake = wake if wake > now else wake + timedelta(days=1)
    hours = min((wake - now).total_seconds() / 3600, c["projection_hours"])
    left = q["seven_day"]["remaining"] - (fast[0] or 0) * hours
    if left < c["min_week_remaining_pct"]:
        when = i18n.t("server.initiative.quota.at_wake", wake_hour=c['wake_hour']) if hours < c["projection_hours"] else i18n.t("server.initiative.quota.in_hours", hours=hours)
        return i18n.t("server.initiative.quota.projection", when=when, left=left)
    return ""


def pace(q, now, c, own_used=0.0):
    """How much of the week can be spent in this budget cycle (noon to noon) without eating into normal use:
 this week's own rate of use, excluding Initiative, is projected to the reset with a safety factor; what stays
 above the floor is spread evenly over the days left."""
    w = q["seven_day"]
    resets = datetime.fromisoformat(w["resets"]) if w.get("resets") else now + timedelta(days=7)
    days_left = max((resets - now).total_seconds() / 86400, 0.0)
    elapsed = max(7 - days_left, c["min_elapsed_days"])
    normal_rate = max(w["used"] - own_used, 0) / elapsed
    reserve = normal_rate * days_left * c["reserve_factor"]
    spare = w["remaining"] - c["min_week_remaining_pct"] - reserve
    return {"days_left": round(days_left, 2), "normal_pct_per_day": round(normal_rate, 2), "reserve_pct": round(reserve, 1),
            "spare_pct": round(spare, 1), "cycle_cap_pct": round(max(spare, 0) / max(days_left, 1), 1)}


def decide(q, mode, now, c, cycle_spent=0.0, own_used=0.0, idle_min=None, samples=()):
    """Go / no-go for MODE ('night', 'idle' or 'active'; 'active' must also pass daytime). Returns {go, slots, reason, pace}; every no-go names its reason.
 Usage-adaptive: day and night share one budget (no daytime set aside); while he burns fast himself (SAMPLES) nothing
 starts; the longer he has been away (IDLE_MIN), the more jobs run at once."""
    if not q.get("ok"):
        return {"go": False, "slots": 0, "reason": i18n.t("server.initiative.quota.no_quota") + str(q.get("error"))[:120], "pace": None}
    five, week = q.get("five_hour"), q["seven_day"]
    p = pace(q, now, c, own_used)
    if five and five["remaining"] < c["min_5h_remaining_pct"]:
        return {"go": False, "slots": 0, "pace": p,
                "reason": i18n.t("server.initiative.quota.five_low", remaining=five['remaining'], min_5h_remaining_pct=c['min_5h_remaining_pct'])}
    if week["remaining"] < c["min_week_remaining_pct"]:
        return {"go": False, "slots": 0, "pace": p,
                "reason": i18n.t("server.initiative.quota.week_low", remaining=week['remaining'], min_week_remaining_pct=c['min_week_remaining_pct'])}
    if p["spare_pct"] <= 0:
        return {"go": False, "slots": 0, "pace": p, "reason": i18n.t("server.initiative.quota.no_spare", reserve_pct=p['reserve_pct'])}
    limit = own_limit(week["used"], own_used, c)
    if own_used >= limit:
        return {"go": False, "slots": 0, "pace": p, "reason": i18n.t("server.initiative.quota.own_cap", own_used=own_used, limit=limit)}
    his = [his_rate(samples, now, c["burn_long_minutes"]), his_rate(samples, now, c["burn_long_minutes"], "five_hour")]
    if his[0] is not None and his[0] > c["busy_burn_pct_per_hour"]:
        return {"go": False, "slots": 0, "pace": p, "reason": i18n.t("server.initiative.quota.busy_week", his=his[0])}
    if his[1] is not None and his[1] > c["busy_burn_5h_pct_per_hour"]:
        return {"go": False, "slots": 0, "pace": p, "reason": i18n.t("server.initiative.quota.busy_five", his=his[1])}
    cap = min(p["cycle_cap_pct"], cycle_spent + limit - own_used)
    if cycle_spent >= cap:
        return {"go": False, "slots": 0, "pace": p, "reason": i18n.t("server.initiative.quota.cycle_used", cap=cap, cycle_spent=cycle_spent)}
    deep = mode == "night" or (mode == "idle" and (idle_min or 0) >= c["deep_idle_minutes"])
    top = c["night_concurrency"] if deep else c["active_concurrency"] if mode == "active" else c["idle_concurrency"]
    slots = top if cap - cycle_spent >= c["full_speed_pct"] else 1
    return {"go": True, "slots": slots, "pace": p, "left": cap - cycle_spent,
            "reason": i18n.t("server.initiative.quota.go", mode=mode, cap=cap, cycle_spent=cycle_spent, slots=slots)}


def daytime(q, now, c, today_his=0.0, own_used=0.0, samples=()):
    """Go / no-go for working while the user is at the Mac by day ('active' mode). Three tests, all needed: today he is
 not ahead of his usual pace (his own use since midnight vs his daily average times the share of the waking day
 gone, with slack), a heavy session for the rest of today still fits in what is spare beyond his reserve (surge),
 and he is not burning fast right now. Returns {go, reason, facts}; the facts are what the web page shows."""
    p = pace(q, now, c, own_used)
    start, end = c["wake_hour"], c["day_end_hour"]
    hour = now.hour + now.minute / 60
    gone = min(max((hour - start) / (end - start), 0.0), 1.0)
    expected = p["normal_pct_per_day"] * gone
    allow = max(expected * c["day_pace_slack"], c["day_min_allow_pct"])
    surge_h = min(max(end - hour, 0.0), c["surge_hours"])
    surge = c["surge_pct_per_hour"] * surge_h
    live = his_rate(samples, now, c["burn_long_minutes"])
    live = rate(samples, now, c["burn_long_minutes"]) if live is None else live   # unknown: count ours as his, to be safe
    facts = {"today_his": round(today_his, 1), "expected": round(expected, 1), "allow": round(allow, 1), "day_gone": round(gone, 2),
             "surge_hours": round(surge_h, 1), "surge_pct": round(surge, 1), "spare_pct": p["spare_pct"],
             "left_after_surge": round(p["spare_pct"] - surge, 1), "live_rate": None if live is None else round(live, 2)}
    if today_his > allow:
        why = i18n.t("server.initiative.quota.day_over", today_his=today_his, allow=allow, normal_pct_per_day=p['normal_pct_per_day'], gone=gone, day_pace_slack=c['day_pace_slack'])
        return {"go": False, "reason": why, "facts": facts}
    if p["spare_pct"] - surge <= 0:
        why = i18n.t("server.initiative.quota.day_no_spare", surge_h=surge_h, surge=surge, spare_pct=p['spare_pct'])
        return {"go": False, "reason": why, "facts": facts}
    if live is not None and live > c["busy_burn_pct_per_hour"]:
        return {"go": False, "reason": i18n.t("server.initiative.quota.day_busy", live=live), "facts": facts}
    why = (i18n.t("server.initiative.quota.day_go", today_his=today_his, allow=allow, surge_h=surge_h, surge=surge, v=p['spare_pct'] - surge))
    return {"go": True, "reason": why, "facts": facts}


def own_limit(used, own_used, c):
    """Initiative's largest allowed spend this week: a fixed share of the total, measured against his own use."""
    return c["max_own_share"] / (1 - c["max_own_share"]) * max(used - own_used, 0)


def must_stop(q, c):
    """The hard floor: running Initiative jobs are stopped, because real work now needs what is left."""
    if not q.get("ok"):
        return ""
    five, week = q.get("five_hour"), q["seven_day"]
    if five and five["remaining"] < c["stop_5h_remaining_pct"]:
        return i18n.t("server.initiative.quota.five_left", remaining=five['remaining'])
    if week["remaining"] < c["stop_week_remaining_pct"]:
        return i18n.t("server.initiative.quota.week_left", remaining=week['remaining'])
    return ""
