#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Initiative: what AI Legion does unasked in its free time. This file is the orchestrator; three modules hold the laws.

 planner.py what: survey everything under way, derive each front's missing pieces (gaps), rank them
 home.py where: one dedicated folder, one subfolder per topic, enforced by the OS; nothing else is writable
 quota.py how much: thresholds, pace, own share and a burn breaker; the user stays the main user

Every tick, cheapest check first: settle finished jobs -> read quota while jobs run and stop them if the breaker says
so -> is the user away (night window, or by day an idle Mac and quiet chat; few live jobs) -> does the quota allow more for
that mode -> replenish the gaps if the backlog runs low -> take the best gap and hand it to a confined agent in the
home folder. The chat is never interrupted (a job is marked notified
at the start, so the dispatch watcher skips it): results reach him through the heartbeat, which runs `report` (new work
once in full, what he has not dealt with once a day in a line) and `ack` for what he has. Design: README.md here.

 initiative.py status [--json] fronts, backlog, tonight's budget, the last decision
 initiative.py quota read the 5-hour and weekly numbers now (free, no model call)
 initiative.py plan survey and derive gaps now, ignoring the replan limits (one cheap model call)
 initiative.py report [--peek] what the heartbeat tells him; --peek changes nothing (dry run)
 initiative.py ack KEY [--why W] he has dealt with it (task id, topic or part of the title): no more mentions
 initiative.py tick [--force] one tick here; --force skips the away checks, never the quota ones
 initiative.py explore --now start tonight's exploration now, skipping the away / machine / quota gates: only for a
 run the user asked for (the nightly one always passes every gate)
 initiative.py run-now ask the running service for a forced tick

State: tenthlegion/state/initiative/ (git-ignored). Settings: `initiative` in config.local.json over DEFAULTS.
Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import logging
import os
import functools
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
for _p in (HERE, TENTHLEGION / "dispatch", TENTHLEGION.parent / "skills" / "preferences", TENTHLEGION.parent / "skills" / "timeline"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import dispatch  # noqa: E402 (every task runs as a dispatched job, in the home folder, confined)
import daily
import explore  # noqa: E402 
import later  # noqa: E402 (start conditions: future actions waiting on the outside world, pending rule 18)
import home  # noqa: E402
import planner  # noqa: E402
import quota  # noqa: E402
import sources  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import examtime  # noqa: E402 nothing new starts while he is in a test or an interview
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 notices and agent orders in the interface language


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


log = logging.getLogger("tenthlegion")
STATE = jvhome.state("initiative")
TZ = localtz.STORE
POLL_S = 30               # how often the service thread looks for a run-now request
MAX_ATTEMPTS = 2
SAMPLES_KEPT = 48         # readings the burn breaker looks back over
NEAR_STOP_PCT = 3         # this close to the week's stop line a running job is watched every tick
DECISIONS_KEPT = 300      # changes of mind kept for the web page
ORIGIN = {"channel": "initiative", "chat_id": ""}
NEW_REASON = i18n.t("server.initiative.main.new_reason")

DEFAULTS = {
    "enabled": False,
    "tick_minutes": 5,
    "idle_quota_minutes": 15,   # with none of our jobs running a reading this recent is used again (0 = read every tick)
    "live_quota_minutes": 15,   # the same while one runs; near the stop lines every tick reads (recent_quota)
    # Where: the folder (a dispatch project of its own, so `home_project` is its registry row).
    "home": "~/AI Legion/Initiative",
    "home_project": "INITIATIVE",
    # When: a night window, or by day (day_enabled) an idle Mac and quiet chat; both need few other live jobs.
    "night_hours": [1, 7],
    "day_enabled": True,
    "night_idle_minutes": 15,
    "day_idle_minutes": 20,
    "deep_idle_minutes": 60,  # away this long by day: as many jobs at once as at night
    # While he is at the Mac by day ('active'): only when today's use leaves room (quota.daytime).
    "day_active": True,
    "day_end_hour": 24,       # the waking day runs wake_hour. this, for "his usual use by now"
    "day_pace_slack": 1.5,    # he may be this far ahead of his usual pace by now and still count as light
    "day_min_allow_pct": 1.0,  #... and at least this much (the reading is whole percents)
    "surge_pct_per_hour": 3.0,  # a heavy session's rate, reserved for the rest of today on top of his normal use
    "surge_hours": 6,         #... for at most this many hours
    "busy_jobs": 3,
    # How much: never start below these remaining percentages; running jobs stop below the stop_* ones.
    "min_5h_remaining_pct": 50,
    "min_week_remaining_pct": 30,
    "stop_5h_remaining_pct": 20,
    "stop_week_remaining_pct": 15,
    "reserve_factor": 1.3,    # normal use projected to the weekly reset, times this, stays untouched
    "busy_burn_pct_per_hour": 2.0,      # his own week burn above this: he is in a heavy session, nothing new starts
    "busy_burn_5h_pct_per_hour": 10.0,  # the same for the 5-hour window
    "min_elapsed_days": 1.0,
    "full_speed_pct": 3.0,    # with less budget than this left, one job at a time
    "max_own_share": 0.5,     # Initiative never exceeds this share of a week's use: he stays the main user
    "burn_long_minutes": 60,
    "burn_short_minutes": 15,
    "max_burn_pct_per_hour": 4,
    "overspend_factor": 1.5,  # running jobs stop past this multiple of the cycle's budget
    "max_burn_5h_pct_per_hour": 15,
    # How fast.
    "night_concurrency": 2,
    "idle_concurrency": 1,
    "active_concurrency": 1,
    "night_gap_minutes": 15,
    "idle_gap_minutes": 20,
    "active_gap_minutes": 20,
    "job_max_minutes": 60,
    "job_model": "sonnet",
    # What.
    "lookback_days": 7,
    "evidence_files": ["reference/OPPORTUNITIES.md"],   # standing documents, relative to the workspace or absolute
    "mail_hours": 168,        # mail subjects the survey reads (inbox + sent, Mail.app's local index)
    "mail_skip": r"no-?reply|alert|newsletter|notification|marketing|promo|digest|growthmail|jobstreet|glassdoor|linkedin"
                 r"|news[.@]|@news|hello@|creators@|info@",
    "wechat_chats": [],       # chats always read in the survey (id or name part); personal, so set in config.local.json
    "wechat_auto": r"[A-Z]{2,4}\d{4}",   # plus every group active this week whose name matches (course codes)
    "planner_model": "sonnet",
    "gaps_per_plan": 12,      # gaps one plan may add; at most planner.PER_FRONT a front
    "min_backlog": 2,         # replan when fewer gaps than this are waiting...
    "replan_minutes": 120,    #... and the last plan is at least this old
    "max_plans_per_cycle": 4,  # planner calls per budget cycle (measured: about $0.75 each, 70 s)
    "fallback_days": 3,       # an open front with no gap gets one "find out what is missing" task per this many days
    "task_ttl_days": 3,       # an untouched task goes stale; the next plan sees the newer week instead
    "exclude_projects": ["tenthlegion-workspace"],
    "wake_hour": 8,           # the burn breaker's projection must still leave the floor at this hour
    "projection_hours": 8,    #... looking no further ahead than this by day
    # The explore front: one early high-value direction a cycle, researched and built.
    "explore_enabled": False,
    "explore_modes": ["night", "idle"],   # only while he is away from the Mac
    "explore_min_battery": 60,  # on battery, never below this percent (on AC always fine)
    "explore_model": "sonnet",
    "explore_max_minutes": 90,
    "explore_seeds": [],      # direction pool for the picker; empty = explore.SEEDS
}

ORDERS = (i18n.t("prompts.initiative.main.orders"))
GOAL = i18n.t("prompts.initiative.main.goal")


def settings(cfg):
    return {**DEFAULTS, **(cfg.get("initiative") or {})}


def activity(chat_log=None, discord_seen=None):
    """Minutes since the user last touched this Mac or chatted (None = unknown), and the other live jobs."""
    root = STATE.parent
    chat_log, discord_seen = chat_log or root / "web" / "chat.jsonl", discord_seen or root / "discord_last_seen.json"
    hid = None
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r'"HIDIdleTime" = (\d+)', out)
        hid = int(m.group(1)) / 6e10 if m else None
    except (OSError, subprocess.SubprocessError):
        pass
    return {"hid_idle": hid, "chat_idle": _chat_idle(chat_log, discord_seen),
            "other_jobs": [j["project"] for j in dispatch.live_jobs() if not j.get("initiative")]}


def _chat_idle(chat_log, discord_seen):
    now, last = time.time(), None
    try:
        with open(chat_log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(f.tell() - 200000, 0))
            rows = f.read().decode("utf-8", "ignore").splitlines()[1:]
        for line in reversed(rows):
            if '"role": "user"' in line:
                ts = json.loads(line)["ts"]
                last = datetime.fromisoformat(ts).replace(tzinfo=TZ).timestamp()
                break
    except (OSError, ValueError, KeyError):
        pass
    with contextlib.suppress(OSError):
        last = max(last or 0, os.path.getmtime(discord_seen))
    return None if last is None else (now - last) / 60


def window(now, act, c):
    """(mode, reason): 'night', 'idle' (by day, away), 'active' (by day, at the Mac or chatting: the quota's daytime
 test decides) or None. The Mac's own idle time and chat both count: a phone conversation leaves the Mac idle,
 and a long job can leave the chat quiet."""
    start, end = c["night_hours"]
    night = start <= now.hour < end if start <= end else (now.hour >= start or now.hour < end)
    need = c["night_idle_minutes"] if night else c["day_idle_minutes"]
    seen = [m for m in (act.get("hid_idle"), act.get("chat_idle")) if m is not None]
    idle = min(seen) if seen else 0
    if len(act.get("other_jobs") or []) >= c["busy_jobs"]:
        return None, i18n.t("server.initiative.main.busy_jobs", len=len(act['other_jobs']))
    if not night and not c.get("day_enabled", True):
        return None, i18n.t("server.initiative.main.day_off")
    if idle < need:
        if not night and c.get("day_active", True):
            return "active", ""
        return None, i18n.t("server.initiative.main.recent_activity", idle=idle, need=need)
    return ("night" if night else "idle"), ""


class Backlog:
    """The state file; one writer at a time (service thread or CLI) through a lock held for the whole tick."""

    def __init__(self):
        self.path = STATE / "state.json"
        self.data = {"tasks": [], "cycle": {}, "week": {}, "last": {}}

    def load(self):
        with contextlib.suppress(OSError, ValueError):
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
        return self

    def save(self):
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    @property
    def tasks(self):
        return self.data["tasks"]

    def having(self, *states):
        return [t for t in self.tasks if t["status"] in states]


@contextlib.contextmanager
def only_one():
    """Yields False when another tick holds the lock, so a slow planner call never doubles up."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


@contextlib.contextmanager
def only_one_waiting():
    """For the short report / ack commands: wait for a running tick instead of skipping."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def next_due(now, period):
    """The next tick, half a period off the clock: at:00,:05,... the timers of the system and of every app go off (batchguard.at_mark)."""
    return ((int(now) - period // 2) // period + 1) * period + period // 2


class Initiative(threading.Thread):
    def __init__(self, cfg, now=None, act=None, channels=None):
        self.daily = channels is not None
        self.web = next((ch for ch in channels or [] if ch.name == "web"), None)
        self.wake = threading.Event()
        super().__init__(name="initiative", daemon=True)
        self.cfg, self.c = cfg, settings(cfg)
        self.clock = now or (lambda: datetime.now(TZ))
        self.act = act or activity
        self.said = None

    def run(self):
        if not self.c["enabled"]:
            log.info("initiative disabled")
            return
        log.info("initiative on: tick every %s min", self.c["tick_minutes"])
        period = self.c["tick_minutes"] * 60
        due = 0
        while True:
            woken = self.wake.wait(min(POLL_S, max(0, due - time.time())))
            self.wake.clear()
            forced = (STATE / "run_now").exists()
            if forced or woken or time.time() >= due:
                due = next_due(time.time(), period)
                with contextlib.suppress(OSError):
                    (STATE / "run_now").unlink()
                try:
                    self.note(self.tick(force=forced))
                except Exception:
                    log.exception("initiative tick failed")

    def note(self, out):
        """One log line per change of mind, not one per tick."""
        said = out.get("reason") or ""
        if said != self.said:
            log.info("initiative: %s", said)
            self.said = said

    def tick(self, force=False):
        with only_one() as mine:
            if not mine:
                return {"reason": "another tick is running"}
            b = Backlog().load()
            try:
                return self._tick(b, force)
            finally:
                b.save()

    def _tick(self, b, force):
        now, c = self.clock(), self.c
        ran = self.spending(b)       # a job that ended since the last tick still spent this interval
        self.sync(b, now)
        live, burning = b.having("running"), self.spending(b)
        ours = b.data["ours"] = bool(ran or burning or b.data.get("ours"))      # kept until a reading is taken
        tripped = (b.data["cycle"].get("tripped") if b.data["cycle"].get("key") == self.cycle_key(now) else "")
        act = self.act()
        mode, why = ("night", "") if force else window(now, act, c)
        q = self.recent_quota(b, now, burning) or self.read_quota(b, now, ours)
        exam = {} if force else examtime.active()
        if self.daily and c["explore_enabled"] and not exam:
            daily.tick(self, b, now, q, mode, dispatch)
            live = b.having("running")
        stop = self.must_stop(b, q, now)
        if stop:
            for t in live:
                if t.get("mode") not in ("asked", "daily"):     # the daily minimum survives quota pressure
                    dispatch.abort(t["job"], i18n.t("server.initiative.main.give_way", stop=stop))
            self.sync(b, now)
            tripped = b.data["cycle"]["tripped"] = stop
            b.data.setdefault("trips", []).append({"at": now.isoformat(timespec="minutes"), "why": stop, "stopped": len(live)})
            return self.keep(b, now, {"go": False, "reason": i18n.t("server.initiative.main.tripped_now", len=len(live), stop=stop)}, q)
        if tripped:
            return self.keep(b, now, {"go": False, "reason": i18n.t("server.initiative.main.tripped", tripped=tripped)}, q)
        if exam:
            until = datetime.fromtimestamp(exam["until"], localtz.zone()).strftime("%H:%M")
            return self.keep(b, now, {"go": False, "reason": i18n.t("server.initiative.main.exam", until=until)}, q)
        if not mode:
            return self.keep(b, now, {"go": False, "reason": why}, q)
        seen = [m for m in (act.get("hid_idle"), act.get("chat_idle")) if m is not None]
        day = None
        if mode == "active":
            day = quota.daytime(q, now, c, (b.data.get("day") or {}).get("his", 0.0), b.data["week"].get("own", 0.0),
                                b.data.get("samples") or []) if q.get("ok") else None
            if not day or not day["go"]:
                why = day["reason"] if day else i18n.t("server.initiative.main.no_quota") + str(q.get("error"))[:120]
                return self.keep(b, now, {"mode": mode, "go": False, "reason": why, "day": day and day["facts"]}, q)
        weigh = lambda: quota.decide(q, mode, now, c, b.data["cycle"].get("spent", 0.0), b.data["week"].get("own", 0.0),     # noqa: E731
                                     min(seen) if seen else 0, b.data.get("samples") or [])
        d = weigh()

        def still():
            """Nothing starts on an old reading: take a new one right before a start and decide again."""
            nonlocal q, d
            if q.get("reused"):
                q = self.read_quota(b, now, ours)
                d = weigh()
            return d["go"] and len(live) < d["slots"] and (force or not examtime.active())
        held = lambda: self.keep(b, now, {**out, "go": False, "reason": d["reason"], "pace": d["pace"]}, q)     # noqa: E731
        out = {"mode": mode, "go": d["go"], "reason": d["reason"], "pace": d["pace"], **({"day": day["facts"]} if day else {})}
        if day and d["go"]:
            out["reason"] = i18n.t("server.initiative.main.two_reasons", reason=day['reason'], reason2=d['reason'])
        if not d["go"]:
            return self.keep(b, now, out, q)
        wait = None if force else self.too_soon(b, now, mode, d["left"])
        if wait:
            return self.keep(b, now, {**out, "go": False, "allowed": True,
                                      "reason": i18n.t("server.initiative.main.slow_down", left=d['left'], wait=wait)}, q)
        if len(live) >= d["slots"]:
            return self.keep(b, now, {**out, "go": False, "allowed": True,
                                      "reason": i18n.t("server.initiative.main.slots_full", len=len(live), slots=d['slots'])}, q)
        exploring = not (self.daily or b.data.get("daily"))
        if (exploring or self.should_plan(b, now)) and not still():
            return held()
        went = self.explore_turn(b, now, mode) if exploring else None
        if went:
            return self.keep(b, now, {**out, "started": went["job"], "task": went["title"],
                                      "reason": i18n.t("server.initiative.main.started_explore", title=went['title'])}, q)
        if self.should_plan(b, now):
            self.plan(b, now)
        t = self.next_task(b, act, now)
        if not t and self.refill(b, now):
            t = self.next_task(b, act, now)
        if not t:
            return self.keep(b, now, {**out, "go": False, "reason": self.idle_reason(b, act)}, q)
        err = home.preflight(c, dispatch.STATE)
        if err:
            log.error("initiative: %s", err)
            return self.keep(b, now, {**out, "go": False, "reason": err}, q)
        if not still():
            return held()
        self.launch(b, t, now, mode)
        return self.keep(b, now, {**out, "started": t["job"], "task": t["title"],
                                  "reason": i18n.t("server.initiative.main.started", topic=t['topic'], title=t['title'])}, q)

    def explore_turn(self, b, now, mode):
        """Tonight's exploration first, once a cycle, only while he is away and the Mac can carry it; returns the
 started task or None. Why it did not start is kept in state for status and the web page."""
        c = self.c
        if not c.get("explore_enabled") or mode not in c["explore_modes"]:
            return None
        key = self.cycle_key(now)
        why = explore.due(b.tasks, key, lambda at: self.cycle_key(datetime.fromisoformat(at)) if at else "")
        tries = b.data.get("explore_tries") or {}
        tries = tries if tries.get("key") == key else {"key": key, "count": 0}
        why = why or (i18n.t("server.initiative.main.explore_tried") if tries["count"] >= 2 else "") or explore.machine(c)
        if why:
            b.data["explore_last"] = {"at": now.isoformat(timespec="seconds"), "go": False, "why": why}
            return None
        b.data["explore_tries"] = {**tries, "count": tries["count"] + 1}
        choice, why = explore.pick(dispatch.claude_bin(), c["explore_model"], explore.history(b.tasks),
                                   c.get("explore_seeds") or explore.SEEDS)
        if not choice:
            b.data["explore_last"] = {"at": now.isoformat(timespec="seconds"), "go": False, "why": why}
            log.warning("initiative explore: %s", why)
            return None
        t = self.add(b, [explore.task_of(choice, now)], now)[0]
        t["topic"] = choice["topic"]           # explore- prefix kept as is (Initiative.add slugs the rest)
        t.update(why=choice.get("why_early") or "", entry=choice.get("entry") or "", kind="explore")
        err = home.preflight(c, dispatch.STATE)
        if err:
            t.update(status="failed", result=err)
            return None
        self.launch(b, t, now, mode)
        b.data["explore_last"] = {"at": now.isoformat(timespec="seconds"), "go": True, "why": t["title"]}
        return t

    def keep(self, b, now, out, q=None):
        b.data["last"] = {**out, "at": now.isoformat(timespec="seconds"), **({"quota": q} if q else {})}
        log_ = b.data.setdefault("decisions", [])
        if not log_ or log_[-1]["reason"] != out.get("reason") or out.get("started"):
            week = (q or {}).get("seven_day") or {}
            log_.append({"at": now.isoformat(timespec="minutes"), "mode": out.get("mode"), "go": bool(out.get("go")),
                         "reason": out.get("reason") or "", "used": week.get("used"), "started": out.get("started")})
            del log_[:-DECISIONS_KEPT]
        return out

    def must_stop(self, b, q, now):
        """The breaker: stop live jobs on hard floors, burn rate, a bad projection, or two blind readings in a row."""
        if q.get("stop_idle") and b.having("running"):
            return i18n.t("ai.plan.blocked")
        if not q.get("ok"):
            b.data["blind"] = b.data.get("blind", 0) + 1
            return i18n.t("server.initiative.main.blind") if b.data["blind"] >= 2 and b.having("running") else ""
        b.data["blind"] = 0
        if not b.having("running"):
            return ""
        cap = quota.pace(q, now, self.c, b.data["week"].get("own", 0.0))["cycle_cap_pct"]
        return quota.breaker(q, b.data.get("samples") or [], now, self.c, b.data["cycle"].get("spent", 0.0), cap)

    @staticmethod
    def cycle_key(now):
        return (now - timedelta(hours=12)).date().isoformat()

    @staticmethod
    def spending(b):
        """Whether a job of ours has started: one still waiting for its turn uses no quota (12/23: a queued one kept the
 five-minute readings going for hours). A record that cannot be read counts as started."""
        for t in b.having("running"):
            try:
                job = dispatch.read_job(t["job"])
            except (dispatch.DispatchError, OSError, ValueError):
                return True
            if job.get("started") or job["status"] != "queued":
                return True
        return False

    def recent_quota(self, b, now, live):
        """The last good reading while it still stands, None when a new one is due. A reading starts a whole claude (11 s of
 CPU, about 540 MB of pages touched): 42 % of the slow memory storms of 12/23 began on this tick's five minutes.
 LIVE (a job of ours has started) near a stop line reads every tick, so the hard floors stay as sharp as before."""
        import ai
        last = (b.data.get("samples") or [{}])[-1]
        five, week = last.get("five_hour") or {}, last.get("seven_day") or {}
        near = five.get("used", 0) >= 80 or live and week.get("remaining", 0) < self.c["stop_week_remaining_pct"] + NEAR_STOP_PCT
        if near or not last.get("ok") or not week.get("resets") or Path(dispatch.claude_bin("dispatch")).parent == ai.ENTRY:
            return None
        age = (now - datetime.fromisoformat(last["at"])).total_seconds()
        ends = [w["resets"] for w in (five, week) if w.get("resets")]
        if not 0 <= age < self.c["live_quota_minutes" if live else "idle_quota_minutes"] * 60 - 5 \
                or any(datetime.fromisoformat(e) <= now for e in ends) or last.get("account") != quota.accountswitch.current()[:8]:
            return None
        return dict(last, reused=True)

    def read_quota(self, b, now, live):
        """One free reading; what the week gained while our jobs ran is charged to Initiative, not to normal use, and
 the reading is marked `ours` so his own rate (quota.his_rate) leaves those spans out."""
        q = {**quota.read(dispatch.claude_bin("dispatch"), now), "ours": bool(live)}
        b.data.pop("ours", None)
        samples = b.data.get("samples") or []
        changed = bool(samples) and samples[-1].get("account") != q.get("account")
        if live and changed and q.get("ok"):
            q.update(ok=False, stop_idle=True, error="Account changed during idle work")
        STATE.mkdir(parents=True, exist_ok=True)
        with open(STATE / "quota.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(q, ensure_ascii=False) + "\n")
        if not q.get("ok"):
            return q
        if changed:
            # A previous account's spending cannot be subtracted from this one's burn.
            samples = []
            b.data["week"].clear()
        b.data["samples"] = samples[-SAMPLES_KEPT:] + [q]
        used, resets = q["seven_day"]["used"], (q["seven_day"]["resets"] or "")[:10]
        week, cycle, day = b.data["week"], b.data["cycle"], b.data.setdefault("day", {})
        if week.get("resets") != resets:
            week.clear()
            week.update(resets=resets, own=0.0)
        if cycle.get("key") != self.cycle_key(now):
            cycle.clear()
            cycle.update(key=self.cycle_key(now), spent=0.0, start_used=used)
        if day.get("date") != now.date().isoformat():
            day.clear()
            day.update(date=now.date().isoformat(), his=0.0, own=0.0, start_used=used)
        gained = max(used - week.get("used", used), 0)
        week["used"] = used
        if live:
            week["own"] = week.get("own", 0.0) + gained
            cycle["spent"] = cycle.get("spent", 0.0) + gained
            day["own"] = day.get("own", 0.0) + gained
        else:
            day["his"] = day.get("his", 0.0) + gained
        return q

    def too_soon(self, b, now, mode, left):
        """When the next start may come (None = now). Pacing follows the budget: with at least full_speed_pct of the
 cycle left, the next job starts as soon as a slot is free; below it, starts are spaced by the mode's gap."""
        last = b.data.get("last_start")
        if not last or left >= self.c["full_speed_pct"]:
            return None
        gap = self.c[{"night": "night_gap_minutes", "active": "active_gap_minutes"}.get(mode, "idle_gap_minutes")]
        at = datetime.fromisoformat(last) + timedelta(minutes=gap)
        return at if now < at else None

    def survey(self, now, c):
        """Everything under way, from every source; each source is optional, the jobs alone are enough to plan from."""
        workspace = self.cfg.get("workspace") or TENTHLEGION.parent
        return {"jobs": planner.job_lines(dispatch.all_jobs(), now, c["lookback_days"], self.skipped()),
                "timeline": planner.timeline_lines(now, c["lookback_days"]), "reminders": planner.reminder_lines(workspace),
                "files": planner.file_lines(c["evidence_files"], workspace),
                "mail": sources.mail_lines(c["mail_hours"], c["mail_skip"]),
                "wechat": sources.wechat_lines(c["wechat_chats"], c["wechat_auto"], now, c["lookback_days"]),
                "later": later.survey_lines(dispatch.STATE)}

    def skipped(self):
        return list(self.c["exclude_projects"]) + [self.c["home_project"]]

    def should_plan(self, b, now):
        """Replenish, not once a cycle: plan whenever fewer than min_backlog gaps wait, the last plan is old enough
 (finished work has had time to change what is missing) and this cycle still has planner calls left."""
        c, cyc = self.c, b.data.get("plans") or {}
        if len(b.having("pending")) >= c["min_backlog"]:
            return False
        if cyc.get("key") == self.cycle_key(now) and cyc.get("count", 0) >= c["max_plans_per_cycle"]:
            return False
        last = b.data.get("last_plan")
        return not last or now - datetime.fromisoformat(last) >= timedelta(minutes=c["replan_minutes"])

    def plan(self, b, now):
        """Survey, derive every open front's gaps, fill the backlog; a failed call waits for the next replan."""
        c = self.c
        cyc = b.data.get("plans") or {}
        cyc = cyc if cyc.get("key") == self.cycle_key(now) else {"key": self.cycle_key(now), "count": 0}
        b.data["plans"] = {**cyc, "count": cyc["count"] + 1}
        b.data["last_plan"] = now.isoformat(timespec="seconds")
        allowed = [p for p in getattr(dispatch, "active_projects", dispatch.projects)() if p["name"] not in self.skipped()]
        known = [t["title"] for t in b.tasks if t["status"] not in ("pending", "running", "covered") and t.get("kind") != "explore"]
        filled, queued = planner.gap_lines(b.tasks, now)
        request = planner.build_request(allowed, self.survey(now, c), known, planner.preferences(), c["gaps_per_plan"],
                                        [x for x in home.topics(c) if not x["topic"].startswith(explore.PREFIX)], filled, queued)
        try:
            fronts, raw, cost = planner.ask(dispatch.claude_bin(), c["planner_model"], request)
        except Exception as e:
            log.warning("initiative plan failed: %s", e)
            return []
        fresh, covered = planner.clean(raw, {p["name"] for p in allowed}, [t["title"] for t in b.tasks], c["gaps_per_plan"],
                                       now.date())
        b.data["fronts"] = fronts
        self.add(b, fresh, now)
        self.add(b, covered, now, status="covered")
        b.data["plan_cost_usd"] = round(b.data.get("plan_cost_usd", 0.0) + float(cost or 0), 4)
        self.refill(b, now)
        log.info("initiative planned: %d fronts, %d of %d gaps, %d covered elsewhere ($%s)", len(fronts), len(fresh), len(raw),
                 len(covered), cost)
        return fresh

    def refill(self, b, now):
        """The fallback: open fronts that got no gap get a "find out what is missing" one; FRONTS.md is rewritten."""
        allowed = {p["name"] for p in getattr(dispatch, "active_projects", dispatch.projects)() if p["name"] not in self.skipped()}
        added = self.add(b, planner.fallback(b.data.get("fronts") or [], b.tasks, now, allowed, self.c["fallback_days"]), now)
        if b.data.get("fronts"):
            home.write_fronts(self.c, b.data["fronts"], b.tasks, now.isoformat(timespec="seconds"))
        return added

    def add(self, b, gaps, now, status="pending"):
        stamp = now.isoformat(timespec="seconds")
        rows = [{**{k: t.get(k, "") for k in ("front", "kind", "title", "about", "source", "need", "decision", "where", "request",
                                                "value", "deadline", "covered_by")},
                 "gap": t.get("need") or t.get("gap", ""), "topic": home.slug(t.get("topic") or t.get("front") or t.get("about")),
                 "id": uuid.uuid4().hex[:8], "status": status, "planned": stamp, "attempts": 0, "job": None, "reported": False}
                for t in gaps]
        b.tasks.extend(rows)
        return rows

    def idle_reason(self, b, act):
        """Why nothing starts although the quota allows it: never a bare "nothing to do" while fronts are open."""
        pending = b.having("pending")
        if pending:
            busy = sorted({t["about"] for t in pending if t["about"] in set(act.get("other_jobs") or [])})
            return i18n.t("server.initiative.main.gaps_waiting", len=len(pending), v=i18n.t("server.initiative.main.list_sep").join(busy) or i18n.t("server.initiative.main.same_topic"))
        fronts = planner.open_fronts(b.data.get("fronts") or [])
        if not fronts:
            return i18n.t("server.initiative.main.no_fronts")
        return i18n.t("server.initiative.main.fronts_busy", len=len(fronts), replan_minutes=self.c['replan_minutes'])

    def next_task(self, b, act, now=None):
        """Best score first (planner.score), leaving alone any project someone is working in and any topic in progress."""
        now = now or self.clock()
        busy = set(act.get("other_jobs") or [])
        open_topics = {t["topic"] for t in b.having("running")}
        ready = [t for t in b.having("pending") if t["about"] not in busy and t["topic"] not in open_topics]
        week_ago, lately = (now - timedelta(days=7)).isoformat(), (now - timedelta(days=self.c["fallback_days"])).isoformat()
        recent, front_recent = {}, {}
        for t in b.tasks:
            if t["status"] in dispatch.ENDED and (t.get("finished") or "") >= week_ago:
                recent[t["topic"]] = recent.get(t["topic"], 0) + 1
            if t["status"] in ("running", *dispatch.ENDED) and (t.get("started") or "") >= lately and t.get("front"):
                front_recent[t["front"]] = front_recent.get(t["front"], 0) + 1
        existing = {x["topic"] for x in home.topics(self.c)}
        fronts = {f.get("name"): f.get("deadline") for f in b.data.get("fronts") or []}
        return max(ready, key=lambda t: (planner.score(t, now.date(), existing, recent, fronts, front_recent), t["planned"]),
                   default=None)

    def launch(self, b, t, now, mode="night"):
        c = self.c
        folder = home.ensure(c) / t["topic"]
        folder.mkdir(exist_ok=True)
        confine = home.confine(c, dispatch.STATE)
        if t.get("kind") == "explore":
            prompt = explore.prompt_of(t, folder, t.get("daily") or now.date().isoformat())
            if t.get("daily"):
                prompt += "\n" + daily.words("order", day=t["daily"])
            confine.update(model=c["explore_model"], hooks=explore.hooks())
        else:
            why = i18n.t("prompts.initiative.main.why_gap", gap=t['gap'], decision=t['decision']) if t.get("decision") else ""
            why += i18n.t("prompts.initiative.main.where", where=t['where']) if t.get("where") else ""
            prompt = dispatch.brief(i18n.t("prompts.initiative.main.task", format=ORDERS.format(folder=folder, sources=HERE / 'sources.py'), title=t['title'], v=t.get('front') or t['about'], why=why, request=t['request']),
                                    background=t["source"], problem=t["gap"], goal=GOAL.format(day=now.date().isoformat()))
        origin = {**ORIGIN, "daily": t["id"]} if t.get("daily") else ORIGIN
        job = dispatch.submit(c["home_project"], prompt, origin=origin, new=NEW_REASON, confine=confine)
        dispatch.update_job(job["id"], notified=True, initiative=t["id"])
        t.update(status="running", job=job["id"], started=now.isoformat(timespec="seconds"), attempts=t["attempts"] + 1, mode=mode)
        b.data["last_start"] = t["started"]

    def sync(self, b, now):
        """Settle tasks whose job ended, stop any job past its time limit, and let stale tasks go."""
        dispatch.reconcile()
        for t in b.having("pending", "covered"):
            if now - datetime.fromisoformat(t["planned"]) > timedelta(days=self.c["task_ttl_days"]):
                t["status"] = "expired"
        for t in b.having("running"):
            try:
                job = dispatch.read_job(t["job"])
            except (dispatch.DispatchError, OSError, ValueError):
                t.update(status="failed", result=i18n.t("server.initiative.main.record_gone"))
                continue
            if job["status"] in dispatch.LIVE:
                began = datetime.fromisoformat(t["started"])
                cap = self.c["explore_max_minutes"] if t.get("kind") == "explore" else self.c["job_max_minutes"]
                if now - began > timedelta(minutes=cap):
                    dispatch.abort(t["job"], i18n.t("server.initiative.main.over_time"))
                    job = dispatch.read_job(t["job"])
                if job["status"] in dispatch.LIVE:
                    continue
            files = home.produced(self.c, t["topic"], t["started"])
            ok = job["status"] == "done" and bool(files)
            if t.get("kind") == "explore":     # accepted only with report + prototype run output; never retried as a gap
                folder = home.root(self.c) / t["topic"]
                try:
                    got = explore.accepted(folder)
                except (AttributeError, TypeError):
                    got = {"ok": False, "why": daily.words("files")}
                ok = ok and got["ok"]
                t.update(conclusion=got.get("conclusion"), report_path=got.get("report"), prototype_path=got.get("prototype"),
                         run_command=got.get("run_command"), missing=got.get("why"))
                if t.get("daily") and ok:
                    try:
                        t.update(daily.validate(folder, explore.history(b.having("done"))))
                    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
                        ok = False
                        t["missing"] = str(exc)[:180]
            again = not ok and t["attempts"] < MAX_ATTEMPTS and t.get("kind") != "explore"
            end = "failed" if job["status"] == "done" else job["status"]
            t.update(status="done" if ok else "pending" if again else end, cost_usd=job.get("cost_usd"), files=files,
                     result=job.get("result") or job.get("abort_reason") or "",
                     finished=now.isoformat(timespec="seconds"), session=job.get("session"))
            home.write_index(self.c, b.tasks)


def report(b, now, where, peek=False):
    """The heartbeat's section: new results in full, each once; results he has not dealt with, one line, once a day.
 Dealt with means `ack`, or the deadline passed; '' when there is nothing to say."""
    today = now.date().isoformat()
    for t in b.having("done", "failed", "aborted"):
        if not t.get("handled") and str(t.get("deadline") or "9")[:10] < today:
            t["handled"] = i18n.t("server.initiative.main.expired", today=today)
    open_tasks = [t for t in b.having("done", "failed", "aborted") if not t.get("handled")]
    open_tasks = [t for t in open_tasks if not t.get("daily")]
    explored = explore.report_lines([t for t in b.tasks if not t.get("daily")])
    new = [t for t in open_tasks if not t.get("reported") and t.get("kind") != "explore"]
    waiting = [t for t in open_tasks if t.get("reported") and t.get("shown") != today]
    trips = [x for x in b.data.get("trips") or [] if not x.get("reported")]
    if not (new or waiting or trips or explored):
        return ""
    lines = explored + ([i18n.t("server.initiative.main.ack_hint")] if explored else [])
    if new or trips:
        lines.append(i18n.t("server.initiative.main.did_n", sum=sum(t['status'] == 'done' for t in new), where=where))
    for t in new:
        mark = {"done": "✅", "failed": "⚠️", "aborted": "⏹"}.get(t["status"], "•")
        text = " ".join(str(t.get("result") or "").split())
        lines.append(f"{mark} [{t['id']}] {t['topic']}/ · {t['title']}\n{text[:400]}{'…' if len(text) > 400 else ''}")
    lines += [i18n.t("server.initiative.main.trip_line", at=x['at'][5:16], stopped=x['stopped'], why=x['why']) for x in trips]
    if waiting:
        lines.append(i18n.t("server.initiative.main.unhandled") + i18n.t("server.initiative.main.sep").join(f"[{t['id']}] {t['title']}" for t in waiting))
    week = b.data.get("week") or {}
    lines.append(i18n.t("server.initiative.main.week_used", get=week.get('own', 0), get2=week.get('used', '?')))
    if not peek:
        for t in b.tasks:
            if not t.get("daily") and t.get("kind") == "explore" and t["status"] in ("done", "failed", "aborted") and not t.get("handled"):
                t.update(reported=True, shown=today)
        for t in new + waiting:
            t.update(reported=True, shown=today)
        for x in trips:
            x["reported"] = True
    return "\n\n".join(lines)


def ack(b, key, why, now):
    """Close every open result KEY names (id, topic or part of the title), so it is never mentioned again."""
    hits = [t for t in b.having("done", "failed", "aborted", "running", "pending") if not t.get("handled")
            and (key in (t["id"], t["topic"]) or key in t["title"] or (key in _words("patterns.initiative.main.explore_keys") and t.get("kind") == "explore"))]
    for t in hits:
        t["handled"] = f"{why} {now.date().isoformat()}"
        if t["status"] == "pending":
            t["status"] = "expired"
    return hits


def status_text(cfg):
    b, c = Backlog().load(), settings(cfg)
    last = b.data.get("last") or {}
    q = last.get("quota") or {}
    win = lambda w: i18n.t("server.initiative.main.win_left", remaining=w['remaining'], v=(w.get('resets') or '?')[5:16]) if w else i18n.t("server.initiative.main.win_none")
    day = (i18n.t("server.initiative.main.day_rule", day_idle_minutes=c['day_idle_minutes'], deep_idle_minutes=c['deep_idle_minutes'])
           + (i18n.t("server.initiative.main.day_active") if c.get("day_active", True) else "") + i18n.t("server.initiative.main.day_pause")
           if c.get("day_enabled", True) else i18n.t("server.initiative.main.day_off_short"))
    out = [i18n.t("server.initiative.main.status_head", v=i18n.t("server.initiative.main.on") if c['enabled'] else i18n.t("server.initiative.main.off"), night_hours=c['night_hours'][0], night_hours2=c['night_hours'][1], night_idle_minutes=c['night_idle_minutes'], day=day, root=home.root(c)),
           i18n.t("server.initiative.main.last_decision", str=str(last.get('at'))[5:16], v=last.get('reason') or i18n.t("server.initiative.main.none"))]
    if q.get("ok"):
        out.append(i18n.t("server.initiative.main.quota_line", win=win(q.get('five_hour')), win2=win(q.get('seven_day'))))
    if last.get("day"):
        d = last["day"]
        out.append(i18n.t("server.initiative.main.day_line", today_his=d['today_his'], allow=d['allow'], surge_hours=d['surge_hours'], surge_pct=d['surge_pct'], left_after_surge=d['left_after_surge']))
    if last.get("pace"):
        p = last["pace"]
        out.append(i18n.t("server.initiative.main.pace_line", normal_pct_per_day=p['normal_pct_per_day'], reserve_pct=p['reserve_pct'], spare_pct=p['spare_pct'], cycle_cap_pct=p['cycle_cap_pct']))
    for f in b.data.get("fronts") or []:
        mine = [t for t in b.tasks if t.get("front") == f.get("name") and t["status"] in ("pending", "running", "covered")]
        out.append(i18n.t("server.initiative.main.front_line", get=f.get('name'), get2=f.get('next')) +
                   (i18n.t("server.initiative.main.front_closed", closed=f['closed']) if f.get("closed") else i18n.t("server.initiative.main.front_decision", v=f.get('decision') or '?')))
        out += [f"    [{t['status']}] {t['title']}" + (f" · {t['covered_by']}" if t.get("covered_by") else "") for t in mine]
    for t in [x for x in b.tasks if x["status"] not in ("pending", "covered")][-8:]:
        out.append(f"[{t['status']}] {t['topic']}/ · {t['title']}" + (f" · {t['job']}" if t.get("job") else ""))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("status"); q.add_argument("--json", action="store_true")
    sub.add_parser("quota")
    sub.add_parser("plan")
    q = sub.add_parser("tick"); q.add_argument("--force", action="store_true")
    sub.add_parser("run-now")
    q = sub.add_parser("explore"); q.add_argument("--now", action="store_true", required=True)
    q = sub.add_parser("report"); q.add_argument("--peek", action="store_true")
    q = sub.add_parser("ack"); q.add_argument("key"); q.add_argument("--why", default=i18n.t("server.initiative.main.handled"))
    a = ap.parse_args()
    cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8"))
    now = datetime.now(TZ)
    if a.cmd == "status":
        print(json.dumps(Backlog().load().data, ensure_ascii=False, indent=1) if a.json else status_text(cfg))
    elif a.cmd == "quota":
        r = quota.read(dispatch.claude_bin("dispatch"), now)
        print(json.dumps({"quota": r, "must_stop": quota.must_stop(r, settings(cfg)),
                          "night": quota.decide(r, "night", now, settings(cfg))}, ensure_ascii=False, indent=1))
    elif a.cmd == "plan":
        with only_one() as mine:
            if not mine:
                sys.exit("another tick is running")
            b = Backlog().load()
            print(json.dumps(Initiative(cfg).plan(b, now), ensure_ascii=False, indent=1))
            b.save()
    elif a.cmd in ("report", "ack"):
        with only_one_waiting():
            b = Backlog().load()
            if a.cmd == "report":
                print(report(b, now, home.root(settings(cfg)), a.peek))
            else:
                print(json.dumps([t["title"] for t in ack(b, a.key, a.why, now)], ensure_ascii=False))
            if a.cmd == "ack" or not a.peek:
                b.save()
    elif a.cmd == "explore":
        with only_one() as mine:
            if not mine:
                sys.exit("another tick is running")
            b, it = Backlog().load(), Initiative(cfg)
            it.c = {**it.c, "explore_modes": ["asked"]}
            key = it.cycle_key(now)
            cut = [x for x in b.tasks if x.get("kind") == "explore" and x["status"] in ("aborted", "failed")
                   and not x.get("handled") and it.cycle_key(datetime.fromisoformat(x["started"])) == key]
            real = explore.machine
            explore.machine = lambda c: ""        # asked by him: the machine gate is his call, the content gates stay
            try:
                if cut:                           # this cycle's run was cut short: the same direction again, no new pick
                    t = cut[-1]
                    t.update(status="running", result="", reported=False)
                    it.launch(b, t, now, "asked")
                else:
                    t = it.explore_turn(b, now, "asked")
            finally:
                explore.machine = real
            b.save()
            print(json.dumps(t or b.data.get("explore_last"), ensure_ascii=False, indent=1))
    elif a.cmd == "tick":
        print(json.dumps(Initiative(cfg).tick(force=a.force), ensure_ascii=False, indent=1))
    else:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "run_now").touch()
        print("asked the service for a forced tick (within 30 s)")


if __name__ == "__main__":
    main()
