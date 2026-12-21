# SPDX-License-Identifier: MIT
"""Standing dispatch: a project's work lines kept running all day as dispatched agents, shown on the panel.

Once the user asked for a private project to be running around the clock and visible. That project is an "open it and it
runs" tool (its CLAUDE.md routes every step), so the keeping-alive belongs to Tenth Legion, not inside the project: Tenth Legion
dispatches each line's agent, sees when it ends, starts the next round, and the Agent panel shows whether each line
runs and when its heartbeat last ticked. A project may have two parallel lines, so a project's
standing config is a list of lines, each kept alive on its own.

1. Config (the routing table, registry row `standing`): {"lines": [{"name", "request", "background", "problem",
 "goal", "hours"?}], "gap_min"?, "max_per_day"?, "origin"?, "off"?}. A line's round is dispatched with the brief
 "<name>: <request>" + the three points (dispatch.brief); hours = "HH:MM-HH:MM" local window (absent = all day);
 gap_min = base of the crash-loop backoff (GAP_MIN); max_per_day = rounds per line after which one warning is said
 (MAX_PER_DAY; the line keeps running); origin = chat a round's report goes to (default the web page); off = keep
 the config, stop keeping it alive.
2. Heartbeat (tick, every STANDING_EVERY_S = 5 s on the service's own standing-keeper thread, core/ops.py, under a
 file lock so a hand-run `standing tick` or hb_doctor's repair never doubles a round): stamps `beat`; a line is alive while
 a live job is its own: the job it started or adopted, a continuation of it (decision.of, e.g. liveness resume), or
 a live job whose prompt begins with "<name>:" (so a line Tenth Legion dispatched by hand is adopted, not doubled). A line
 with none gets a new round once its gap has passed. A frozen / held job (governor.py) is live, so the governor
 still decides when it may use the Mac.
3. Never left down in its hours: a round that ended (done, failed,
 timed out, lost) is followed by the next one RESTART_SEC later. While the watcher is still deciding about a round
 that just ended (not yet reported: its timeout may be resumed in the same session, liveness.resume_cap), the line
 waits up to SETTLE_SEC in state "restarting" instead of starting a second agent. Crash guard: a round that ends
 within QUICK_MIN backs off gap_min * 2^(n-1) minutes (cap MAX_GAP_MIN, state "waiting" with its time); max_per_day
 only says one chat line, it never stops the line. A failed submit is retried after RESTART_SEC, said once.
 wants(d, key) tells recover_lost whether a timed-out round should be resumed (line on, in hours, not held).
4. On / off, the stable interface: a configured line is either on (standing) or off. `dispatch.py standing on|off jobhunt[/<line>]`
 flips it; the choice is persisted per line in standing.json (`on`), so a service restart keeps it, and the line's
 registry definition stays, so one `standing on` puts it back. An off line is skipped by the tick entirely: no round,
 no heartbeat, wants is False (a timed-out round is not resumed); taking a line off never kills a running round, it
 finishes as an ordinary job. A line with no record is on. A short hold of an on line stays separate:
 `standing pause <project> [--hours N]` keeps the line standing and brings it back by
 itself at that time; `pause` without --hours is `off`, `resume` is `on` (both kept as aliases). Records from the
 old untimed pause (paused_until 9999-…) read as off.
5. Panel (panel_rows, web/jobs.py): one row per line (kind 'standing'): running (with its job), held, waiting (next
 start), restarting (an ended round being resumed or replaced), paused (a timed hold), off-hours, error, off
 (offline: listed last and muted, never stale); plus the heartbeat time, so a stopped service reads as a stale beat.
 The page shows each agent once: a line
 whose round is live is that round's row under Running, tagged "Standing · <line>" (Standing = the kind, Running = the state);
 only lines with no live round (waiting, restarting, paused, off-hours, error, stale beat) are listed under standing-by.
6. The lines are not shared queues: a round only takes corrections to how its own line
 works. Separate work for the same project (checking yesterday's applications and opening their pages for him, a
 one-off lookup) is a job of its own, so the lines go on untouched: every job a line owns is marked `standing`
 (started, adopted or continued; line_of reads that mark), dispatch.submit does not count such
 rounds as live jobs of the project (no --new needed beside them), the router and the chat prompt never follow a
 separate task into one, pending.capture does not hold a round's own leftovers (the line's next round takes them),
 and patrol.py neither continues an ended round (the line restarts it) nor lets a live round block a push.

State: STATE/standing.json {"<project>/<line>": {...}}. Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE
GAP_MIN = float(os.environ.get("STANDING_GAP_MIN") or 5)
RESTART_SEC = float(os.environ.get("STANDING_RESTART_SEC") or 10)   # an ended round is followed this soon
SETTLE_SEC = 60             # a just-ended round not yet reported (may be resumed) holds the line this long at most
QUICK_MIN = 5               # a round shorter than this counts as a quick end (crash-loop guard)
MAX_GAP_MIN = 30
MAX_PER_DAY = 24
STALE_SEC = 90              # a beat older than this means the service's watcher is not ticking
ORIGIN = {"channel": "web", "chat_id": "web"}


def now():
    return datetime.now(TZ).replace(tzinfo=None)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S") if t else None


def parse(s):
    try:
        return datetime.fromisoformat(s).replace(tzinfo=None) if s else None
    except (TypeError, ValueError):
        return None


def epoch(s):
    t = parse(s)
    return t.replace(tzinfo=TZ).timestamp() if t else None


def path_of(state) -> Path:
    return Path(state) / "standing.json"


def load(state) -> dict:
    try:
        data = json.loads(path_of(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for s in data.values():      # the old untimed pause (until 9999) is what off now means
        if isinstance(s, dict) and (s.get("paused_until") or "").startswith("9999"):
            s.update(on=False, paused_until=None, state="off")
    return data


def is_on(s) -> bool:
    """Whether a line's state record says it is on standing duty (no record = on)."""
    return (s or {}).get("on", True) is not False


def save(state, data):
    p = path_of(state)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


@contextlib.contextmanager
def locked(state):
    """One tick / pause / resume at a time across threads and processes (service keeper, CLI, hb_doctor repair)."""
    p = Path(state) / "standing.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def lines(d) -> list:
    """(key "<project>/<line>", project row, project standing config, line config) for every line kept running."""
    try:
        rows = d.projects()
        closed = getattr(getattr(d, "registry", None), "archived", None)
        rows = [r for r in rows if not (closed and closed(r))]     # an ended project keeps no line (M0181)
    except Exception:            # no / broken registry (a fresh clone, the page tests): nothing is kept running
        return []
    out = []
    for r in rows:
        cfg = r.get("standing")
        if isinstance(cfg, dict) and not cfg.get("off"):
            out += [(f"{r['name']}/{ln['name']}", r, cfg, ln) for ln in cfg.get("lines") or [] if ln.get("name")]
    return out


def in_hours(span, t) -> bool:
    span = (span or "").strip()
    if not span:
        return True
    a, b = (datetime.strptime(x.strip(), "%H:%M").time() for x in span.split("-"))
    return a <= t.time() < b if a <= b else (t.time() >= a or t.time() < b)


def _own(live, s, name, taken):
    """The live job that is this line's, or None: its own job, a continuation of it, or one titled "<name>:"."""
    free = [j for j in live if j["id"] not in taken]
    for j in free:
        if j["id"] == s.get("job"):
            return j
    for j in free:
        if s.get("job") and (j.get("decision") or {}).get("of") == s["job"]:
            return j
    for j in free:
        if (j.get("prompt") or "").lstrip().startswith((name + "\uff1a", name + ":")):
            return j
    return None


def line_of(job):
    """The standing line ("<project>/<line>") a job is a round of, or None. Only the mark tick stamps on a job the line
 owns (started, adopted, or a continuation of its current round), so a "continue" on a round the line has moved past is
 a job of its own again."""
    return (job or {}).get("standing") or None


def _ended(d, s, cfg, t):
    """The round this line was watching has ended: record how, and set when the next may start."""
    try:
        j = d.read_job(s["job"])
    except Exception:
        j = {}
    fin = parse(j.get("finished")) or t
    ran = (fin - (parse(j.get("started")) or parse(j.get("created")) or fin)).total_seconds() / 60
    s["quick"] = s.get("quick", 0) + 1 if ran < QUICK_MIN else 0
    gap = (timedelta(seconds=RESTART_SEC) if not s["quick"] else
           timedelta(minutes=min(float(cfg.get("gap_min") or GAP_MIN) * 2 ** (s["quick"] - 1), MAX_GAP_MIN)))
    s.update(alive=False, last_job=s["job"], last_status=j.get("status"), last_end=iso(fin), job=None,
             next_at=iso(max(fin + gap, t)))


def _settling(d, s, t) -> bool:
    """The line's round has ended but the watcher has not reported it yet: it may still be resumed in its session."""
    try:
        j = d.read_job(s["job"])
    except Exception:
        return False
    if j.get("status") in ("queued", "running") or j.get("notified"):
        return False
    fin = parse(j.get("finished")) or t
    return (t - fin).total_seconds() < SETTLE_SEC


def wants(d, key, t=None) -> bool:
    """Whether line KEY should have a round now: configured, on, in its hours and not held."""
    t = t or now()
    for k, row, cfg, ln in lines(d):
        if k == key:
            s = load(d.STATE).get(k, {})
            paused = (parse(s.get("paused_until")) or t) > t
            return is_on(s) and not paused and in_hours(ln.get("hours") or cfg.get("hours"), t)
    return False


def tick(d, t=None, dry=False) -> list:
    """One heartbeat over every standing line; starts the rounds that are due. Returns [(origin, text)] notices."""
    try:
        state = d.STATE
    except Exception:
        return []
    with locked(state):
        return _tick(d, t, dry)


def _tick(d, t=None, dry=False) -> list:
    t = t or now()
    data, out, live, taken = load(d.STATE), [], {}, set()
    for key, row, cfg, ln in lines(d):
        s = data.setdefault(key, {})
        if not is_on(s):         # Offline: no round, no heartbeat
            continue
        s["beat"] = iso(t)
        if s.get("day") != t.strftime("%Y-%m-%d"):
            s.update(day=t.strftime("%Y-%m-%d"), today=0, capped=False)
        if row["name"] not in live:
            live[row["name"]] = d.live_in(row["name"])
        j = _own(live[row["name"]], s, ln["name"], taken)
        if j:
            taken.add(j["id"])
            if j.get("standing") != key and not dry:
                try:                     # adopted / continued rounds carry their line too (line_of, pending, submit)
                    d.update_job(j["id"], standing=key)
                except Exception:
                    pass
            if not s.get("alive"):
                s["since"] = j.get("started") or iso(t)
            s.update(job=j["id"], alive=True, state="held" if j.get("paused") else "running", error=None)
            continue
        if s.get("job") and _settling(d, s, t):
            s.update(alive=False, state="restarting")
            continue
        if s.get("job"):
            _ended(d, s, cfg, t)
        s["alive"] = False
        origin = cfg.get("origin") or ORIGIN
        if (parse(s.get("paused_until")) or t) > t:
            s["state"] = "paused"
        elif not in_hours(ln.get("hours") or cfg.get("hours"), t):
            s["state"] = "off-hours"
        elif (parse(s.get("next_at")) or t) > t:
            s["state"] = "waiting"
        elif dry:
            out.append((None, f"[dry] would start {key} round {s.get('today', 0) + 1}"))
        else:
            if s.get("today", 0) >= int(cfg.get("max_per_day") or MAX_PER_DAY) and not s.get("capped"):
                s["capped"] = True
                out.append((origin, i18n.t("server.standing.many_rounds", v1=key, today=s['today'], max_per_day=cfg.get('max_per_day') or MAX_PER_DAY)))
            out += _start(d, key, row, cfg, ln, s, t)
            if s.get("job"):
                taken.add(s["job"])
    if not dry:
        save(d.STATE, data)
    return out


def _start(d, key, row, cfg, ln, s, t) -> list:
    n, origin = s.get("today", 0) + 1, cfg.get("origin") or ORIGIN
    try:
        prompt = d.brief(i18n.t("prompts.standing.start", name=ln['name'], request=ln.get('request') or i18n.t("prompts.standing.default_request"), n=n),
                         ln.get("background", ""), ln.get("problem", ""), ln.get("goal", ""))
        job = d.submit(row["name"], prompt, origin=origin, new=i18n.t("server.standing.new", v1=key, n=n), also=key)
        d.update_job(job["id"], standing=key)
    except Exception as e:
        retry = t + timedelta(seconds=max(RESTART_SEC, 30))
        first = not s.get("error")
        s.update(state="error", error=str(e)[:300], next_at=iso(retry))
        return [(origin, i18n.t("server.standing.start_fail", v1=key, str=str(e)[:200], retry=retry))] if first else []
    s.update(job=job["id"], alive=True, state="running", since=iso(t), started=iso(t), today=n,
             rounds=s.get("rounds", 0) + 1, error=None)
    return []


def _keys(d, name) -> list:
    keys = [k for k, *_ in lines(d)]
    hit = [k for k in keys if k == name or k.split("/")[0] == name]
    if not hit:
        raise ValueError("name one of: " + ", ".join(keys + sorted({k.split("/")[0] for k in keys})))
    return hit


def set_on(d, name, on) -> list:
    """Put line(s) NAME on standing (on=True) or take them off (on=False); persisted, survives a restart."""
    keys = _keys(d, name)
    with locked(d.STATE):
        data = load(d.STATE)
        for k in keys:
            s = data.setdefault(k, {})
            s.update(on=bool(on), paused_until=None, next_at=None, quick=0, error=None)
            s.update(state="waiting") if on else s.update(state="off", alive=False)
        save(d.STATE, data)
    return keys


def pause(d, name, hours=None) -> list:
    """A timed hold of an on line (it comes back by itself); without hours it is off."""
    if not hours:
        return set_on(d, name, False)
    keys = _keys(d, name)
    with locked(d.STATE):
        data = load(d.STATE)
        for k in keys:
            data.setdefault(k, {})["paused_until"] = iso(now() + timedelta(hours=hours))
        save(d.STATE, data)
    return keys


def resume(d, name) -> list:
    return set_on(d, name, True)


def panel_rows(d) -> list:
    """One web panel row per standing line (kind 'standing'); opening it opens the round now running, if any."""
    data, out, t = load(d.STATE), [], now()
    for key, row, cfg, ln in lines(d):
        s = data.get(key) or {}
        beat = parse(s.get("beat"))
        stale = not beat or (t - beat).total_seconds() > STALE_SEC
        job = None
        if s.get("job"):
            try:
                job = d.read_job(s["job"])
            except Exception:
                job = None
        state = "off" if not is_on(s) else "stale" if stale else s.get("state") or "waiting"
        out.append({"kind": "standing", "id": "S-" + key, "project": row["name"], "line": ln["name"], "job": s.get("job"),
                    "seq": d.job_seq(job) if job else None, "status": "standing-" + state,
                    "beat": epoch(s.get("beat")), "since": epoch(s.get("since")) if s.get("alive") else None,
                    "next": epoch(s.get("next_at")), "paused_until": epoch(s.get("paused_until")),
                    "today": s.get("today", 0), "hours": ln.get("hours") or cfg.get("hours") or "",
                    "error": s.get("error") or "", "task": ln.get("request") or row.get("purpose") or "",
                    "started": epoch(s.get("since")) or 0, "ended": None, "cost": None, "followups": [], "brief": None,
                    "ask": None, "now": t.replace(tzinfo=TZ).timestamp()})
    return out


def status_text(d) -> str:
    rows = panel_rows(d)
    if not rows:
        return "no standing line (registry row `standing`)"
    fmt = lambda x: datetime.fromtimestamp(x, TZ).strftime("%m-%d %H:%M:%S") if x else "-"
    return "\n".join(i18n.t("server.standing.off", project=r['project'], line=r['line'])
                     if r["status"] == "standing-off" else
                     f"{r['project']}/{r['line']}: {r['status'][9:]} job={r['job'] or '-'} beat={fmt(r['beat'])} "
                     f"next={fmt(r['next'])} today={r['today']} hours={r['hours'] or 'all day'}"
                     + (f" error={r['error']}" if r["error"] else "") for r in rows)
