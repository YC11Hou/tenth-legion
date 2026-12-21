# SPDX-License-Identifier: MIT
"""Scheduled dispatch: `dispatch.py run... --at "YYYY-MM-DD HH:MM"` (the user's local
time, tenthlegion/core/localtz.py; stored on the record clock) keeps the whole job on disk and the Tenth Legion
service starts it at that time.

A session-only cron dies with the session. So the schedule lives in the service, not in any Claude session:

1. Register (`add`, called by `dispatch.py run --at`): every check `run` makes (brief outward gate, credguard,
 images, project exists) runs now, at registration, and the finished prompt plus every submit argument (resume /
 continue, origin, --new, --mcp, urgent) is written to STATE/scheduled.json. A time already past is refused.
2. Fire (`tick`, every STANDING_EVERY_S on the service's standing-keeper thread, core/ops.py): a pending entry whose
 time has come is claimed (status firing, saved), submitted, then recorded fired with its job id; the job carries
 `scheduled=<id>`. The service reads the file on start, so after a service or whole-machine restart an entry whose
 time passed while it was down is dispatched at the first tick, once, with a line saying how late.
3. Only once: the whole tick holds a file lock (a second service process, a hand-run tick or a `cancel` never
 races it). An entry left `firing` by a crash between claim and record is matched to the job it made (`scheduled`
 mark, or same prompt created after the claim) before it is ever submitted again.
4. A submit that raises is retried every RETRY_SEC up to TRIES times, then marked failed and said in chat.
5. `dispatch.py scheduled list [--all]` / `cancel ID` / `returned`; the web Agent panel lists pending ones (kind 'scheduled').
6. Wall clock (dispatches made while away, timed "after I return", were kept as
 and, once he was home and the zone switched back, sat at 5 a.m. the next day): an entry keeps the wall time it
 was given (`wall`, in zone `wall_tz`). When his zone changes, every pending entry is moved to the same wall time in the
 new zone at the next tick (`rebase`), so stays never 05:00. An `--at` with an explicit offset is
 an absolute moment (`fixed`) and never moved; an entry from before this rule adopts its current time on his clock.
7. Back from a trip: an entry about his return (`on_return`, set by later.py) registered while he was away (zone not
 HOME, or a travel window of skills/timeline/tl_travel.py over that day) fires at the first tick after he is back (zone
 switched home and no window over today; or `dispatch.py scheduled returned` when he says so and nothing changed).
8. Never a wait for an AI (and sat until Codex's 12/27 reset): `add`, the only writer of a new entry,
 refuses one whose reason is an AI backend's quota, rate limit or free slot (`backend_wait`; the "Background" line, a story of
 what happened, is not read). The caller gets the reason and does it now on the AI in use; pending.py rule 26 clears
 such a wait from a held step before it gets here. An outside event, a fixed date or the night window passes.

State: STATE/scheduled.json {"<id>": {...}}. Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.localtz
from core import localtz  # noqa: E402 the user's local zone: --at is read and shown in it; stored on TZ
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE
HOME = localtz.DEFAULT   # his home zone: back in it (with no travel window over today) = back from a trip
TRAVEL = Path(__file__).resolve().parents[2] / "skills" / "timeline"   # tl_travel.py: the travel windows
FILE = "scheduled.json"
RETRY_SEC = 60
TRIES = 3
LATE_SEC = 120          # fired this much after its time: the chat line says it was a catch-up
SHOWN = ("pending", "firing", "failed")


class BackendWait(ValueError):
    """Rule 8: the entry only waits for an AI backend; do it now instead."""


def _words(name) -> str:
    return i18n.heard("patterns.scheduled." + name)


def backend_wait(text) -> str:
    """Rule 8: the sentence of TEXT that waits for an AI backend's quota, rate limit or free slot, "" when none does."""
    ai, quota, back, wait, then, idle, have, only = (f"(?:{_words(k)})" for k in (
        "backend", "quota", "back", "wait", "then", "idle", "have", "only"))
    gap = r"[^\uff0c,]{0,30}?(?:[\uff0c,][\d\s:/~.A-Za-z\u7ea6\u5e74\u6708\u65e5\u53f7-]{0,25}?)?"      # past a comma only a date may follow
    shapes = [f"{wait}.{{0,40}}?{quota}{gap}{back}", f"{quota}{gap}{back}.{{0,6}}?{then}",
              f"{quota}{gap}{only}.{{0,3}}?{back}", f"{wait}.{{0,20}}?{have}.{{0,4}}?{quota}", f"{have}{quota}.{{0,3}}?{then}"]
    slots = [f"{wait}.{{0,12}}?{ai}.{{0,12}}?(?:{idle}|{back})", f"{ai}.{{0,12}}?{idle}.{{0,4}}?{then}",
             f"{ai}\\s*{back}.{{0,4}}?{then}"]
    for line in str(text or "").splitlines():
        if re.match(rf"\s*(?:{_words('story')})", line, re.I):
            continue
        for part in re.split(r"[\u3002\uff1b\uff01\uff1f;!?]", line):
            named = re.search(ai, part, re.I)
            if not named and (re.search(_words("foreign"), line, re.I) or not re.search(_words("bare"), part, re.I)):
                continue        # another platform's limit is an outside wait
            if any(re.search(s, part, re.I) for s in (shapes + slots if named else shapes)):
                return part.strip()[:120]
    return ""


def _ai() -> str:
    """The name of the AI that runs dispatched agents now."""
    try:
        from ai import catalog, store
        return catalog.PROVIDERS[(store.settings().get("roles") or {}).get("dispatch", {}).get("provider") or "claude"]["name"]
    except Exception:       # noqa: BLE001 the name is only shown
        return "AI"


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def parse(s):
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _given(s: str) -> datetime:
    t = parse(str(s or "").strip().replace(" ", "T"))
    if not t:
        raise ValueError(f"--at {s!r}: write it as \"YYYY-MM-DD HH:MM\" ({localtz.name()})")
    return t


def parse_at(s: str) -> datetime:
    """'YYYY-MM-DD HH:MM' (or with seconds / a T) on the user's wall clock (or with an offset), naive TZ back."""
    t = _given(s)
    return t.astimezone(TZ).replace(tzinfo=None) if t.tzinfo else localtz.local_to_store(t)


def _windows() -> list:
    try:
        if str(TRAVEL) not in sys.path:
            sys.path.append(str(TRAVEL))
        import tl_travel
        return tl_travel.load()
    except Exception:
        return []


def away(today=None) -> bool:
    """the user is away on a trip: his zone is not HOME, or a travel window covers today on his clock."""
    if localtz.name() != HOME:
        return True
    today = today or localtz.now().date()
    return any(w["from"] <= today < w["back"] for w in _windows())


def shown(at_iso: str) -> str:
    """A stored (TZ) time on his wall clock: ''."""
    d = localtz.from_store(at_iso)
    return f"{d:%Y-%m-%d %H:%M} {localtz.abbr(d)}"


@contextlib.contextmanager
def locked(state):
    Path(state).mkdir(parents=True, exist_ok=True)
    with open(Path(state) / ".scheduled.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def load(state) -> dict:
    try:
        return json.loads((Path(state) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(state, data):
    p = Path(state) / FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def add(state, at, project, prompt, *, title="", resume=None, cont=False, origin=None, new=None, mcp=(),
        urgent=False, pressing=False, t=None, extra=None, on_return=False) -> dict:
    """AT: his wall time as a string (kept as `wall`, moved with his zone), one with an offset (a fixed moment), or a
 naive record-clock datetime (its wall time is read on his clock now)."""
    t = t or now()
    given = _given(at) if isinstance(at, str) else None
    at = parse_at(at) if isinstance(at, str) else at
    fixed = bool(given and given.tzinfo)
    wall = None if fixed else iso(given if given else localtz.from_store(iso(at)).replace(tzinfo=None))
    if at < t - timedelta(minutes=1):
        raise ValueError(f"--at {shown(iso(at))} is already past (now {shown(iso(t))})")
    why = backend_wait(f"{title}\n{prompt}")
    if why:
        raise BackendWait(i18n.t("server.scheduled.backend_wait", why=why, ai=_ai()))
    sid = "S" + t.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    rec = {"id": sid, "at": iso(at), "project": project, "prompt": prompt, "title": title or (prompt.strip().splitlines() or [""])[0][:80],
           "resume": resume, "cont": bool(cont), "origin": origin, "new": (new or "").strip() or i18n.t("server.scheduled.new", sid=sid),
           "mcp": [m for m in mcp if m], "urgent": bool(urgent), "pressing": bool(pressing), "status": "pending",
           "created": iso(t), "claimed": None, "fired": None, "job": None, "tries": 0, "error": None, "next_try": None,
           "wall": wall, "wall_tz": None if fixed else localtz.name(), "fixed": fixed,
           "on_return": bool(on_return), "away": bool(on_return) and away(), **(extra or {})}
    with locked(state):
        data = load(state)
        data[sid] = rec
        save(state, data)
    return rec


def items(state, statuses=SHOWN) -> list:
    return sorted((r for r in load(state).values() if not statuses or r.get("status") in statuses), key=lambda r: r["at"])


def cancel(state, sid, why="") -> dict:
    with locked(state):
        data = load(state)
        rec = data.get(sid)
        if not rec:
            raise KeyError(f"no scheduled dispatch {sid}")
        if rec["status"] not in ("pending", "failed"):
            raise ValueError(f"{sid} is {rec['status']}" + (f" (job {rec['job']})" if rec.get("job") else "") + "; nothing to cancel")
        rec.update(status="cancelled", cancelled=iso(now()), cancel_why=why or None)
        save(state, data)
        return rec


def _made(d, rec):
    """The job a claimed entry already made (crash between submit and record), or None."""
    claimed = rec.get("claimed") or ""
    for j in d.all_jobs():
        if j.get("scheduled") == rec["id"] or (j.get("prompt") == rec["prompt"] and j.get("project") == rec["project"]
                                               and (j.get("created") or "") >= claimed[:19]):
            return j
    return None


def _fire(d, rec, t, submit) -> str:
    call = lambda **k: submit(rec["project"], rec["prompt"], rec.get("resume"), rec.get("cont"), rec.get("origin"),      # noqa: E731
                              new=rec.get("new"), mcp=rec.get("mcp") or (), urgent=rec.get("urgent"), **k)
    try:
        j = call()
    except Exception as e:          # dispatch.Duplicate: the very same text runs already; other work stands as registered
        if not getattr(e, "job", None):
            raise
        if e.exact:
            return e.job
        j = call(also=rec["id"])
    try:
        d.update_job(j["id"], scheduled=rec["id"])
        if rec.get("pressing"):
            j = d.governor.prioritize(d, j["id"], pressing=True)
    except Exception:
        pass
    return j["id"]


def rebase(data, t, told=None) -> list:
    """Rule 6 and 7 on the pending entries of DATA (changed in place): keep each on its wall time in his current zone,
 bring forward the return entries once he is back. Returns [(origin, text)] chat lines."""
    zn, out, back = localtz.name(), [], None
    for rec in data.values():
        if rec.get("status") != "pending":
            continue
        moved = False
        if not rec.get("fixed") and not rec.get("wall"):
            rec.update(wall=iso(localtz.from_store(rec["at"]).replace(tzinfo=None)), wall_tz=zn)
        elif not rec.get("fixed") and rec.get("wall_tz") != zn:
            was, moved = rec["at"], True
            rec.update(at=iso(localtz.local_to_store(parse(rec["wall"]))), wall_tz=zn)
            rec.setdefault("rebased", []).append({"t": iso(t), "zone": zn, "was": was})
        if rec.get("on_return") and rec.get("away") and parse(rec["at"]) > t:
            back = (not away(localtz.from_store(iso(t)).date())) if back is None else back
            if back or told:
                rec.update(at=iso(t), wall=iso(localtz.from_store(iso(t)).replace(tzinfo=None)), wall_tz=zn,
                           away=False, returned=told or i18n.t("server.scheduled.back_home"))
                continue
        if moved:
            out.append((rec.get("origin"), i18n.t("server.scheduled.rebased", zn=zn, id=rec['id'], replace=rec['wall'][5:16].replace('T', ' '), shown=shown(rec['at']), title=rec['title'])))
    return out


def returned(state, why=i18n.t("server.scheduled.said_back")) -> list:
    """He says he is back while neither his zone nor a travel window changed: the return entries fire at the next tick."""
    with locked(state):
        data = load(state)
        rebase(data, now(), told=why)
        save(state, data)
    return [r for r in data.values() if r.get("returned") == why and r.get("status") == "pending"]


def tick(d, t=None, submit=None) -> list:
    """Dispatch every entry whose time has come, once. Returns [(origin, text)] chat lines."""
    t, out = t or now(), []
    submit = submit or d.submit
    with locked(d.STATE):
        data = load(d.STATE)
        before = json.dumps(data, sort_keys=True)
        out += rebase(data, t)
        if json.dumps(data, sort_keys=True) != before:
            save(d.STATE, data)
        for rec in sorted(data.values(), key=lambda r: r["at"]):
            if rec["status"] == "firing":
                j = _made(d, rec)
                if j:
                    rec.update(status="fired", job=j["id"], fired=rec.get("claimed"))
                    save(d.STATE, data)
                    continue
                rec["status"] = "pending"            # claimed but never submitted: fire it now
            if rec["status"] != "pending" or parse(rec["at"]) > t:
                continue
            if rec.get("next_try") and parse(rec["next_try"]) > t:
                continue
            rec.update(status="firing", claimed=iso(t))
            save(d.STATE, data)
            try:
                jid = _fire(d, rec, t, submit)
            except Exception as e:
                rec["tries"] = rec.get("tries", 0) + 1
                rec["error"] = str(e)[:400]
                if rec["tries"] >= TRIES:
                    rec["status"] = "failed"
                    out.append((rec.get("origin"), i18n.t("server.scheduled.failed", id=rec['id'], project=rec['project'], shown=shown(rec['at'])[5:], tries=rec['tries'], error=rec['error'])))
                else:
                    rec.update(status="pending", next_try=iso(t + timedelta(seconds=RETRY_SEC)))
                save(d.STATE, data)
                continue
            rec.update(status="fired", job=jid, fired=iso(t), error=None)
            save(d.STATE, data)
            late = (t - parse(rec["at"])).total_seconds()
            out.append((rec.get("origin"), i18n.t("server.scheduled.fired", id=rec['id'], project=rec['project'], jid=jid, title=rec['title'])
                                           + (i18n.t("server.scheduled.fired_back", returned=rec['returned']) if rec.get("returned") else
                                              i18n.t("server.scheduled.fired_late", shown=shown(rec['at'])[5:], int=int(late // 60))
                                              if late > LATE_SEC else "")))
    return out


def list_text(state, everything=False) -> str:
    rows = items(state, None if everything else ("pending", "firing", "failed"))
    if not rows:
        return i18n.t("server.scheduled.none") + ("" if everything else i18n.t("server.scheduled.none_hint"))
    return "\n".join(f"{r['id']}  {r['status']:9} {shown(r['at'])}  {r['project']}"
                     + (f"  → {r['job']}" if r.get("job") else "") + (f"  ({r['error']})" if r.get("error") else "")
                     + f"\n    {r['title']}" for r in rows)


def epoch(s):
    t = parse(s)
    return t.replace(tzinfo=TZ).timestamp() if t else None


def panel_rows(state) -> list:
    """Pending / failed entries for the web Agent panel (kind 'scheduled')."""
    n = now().replace(tzinfo=TZ).timestamp()
    return [{"kind": "scheduled", "id": r["id"], "project": r["project"], "seq": None, "task": r["title"],
             "status": "scheduled-" + r["status"], "at": epoch(r["at"]), "error": r.get("error") or "",
             "started": epoch(r["created"]) or 0, "ended": None, "cost": None, "followups": [], "brief": None,
             "ask": None, "now": n} for r in items(state)]
