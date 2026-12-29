# SPDX-License-Identifier: MIT
"""What stands still is found by the round itself, never by his asking (the user; M0007 stood from M0195 from job 67e0 from each found only because he asked).

1. still: nobody is on a matter, or its agent is suspended for another reason than this Mac's room, and no wait that counts
 covers it (a held step counts only when its wait is on record: pending.backed). After STILL_S the main session is woken on it once (keeper.own_step runs the plan recorded by wake): go on,
 another way, let the next one go first, or close. The gap to the next wake grows (GAPS), so a lasting stop costs a few calls.
2. reached: once an hour, and only when a job came back since the last look, one small call asks whether a matter that
 waits, or an agent that is suspended, has got what it was for by another way. A hit wakes the main session, which reads the
 real state and closes it; nothing is settled here.
Waits that count: a time or an event outside (next.until, a plan that waits), him, his own later plan, the line of
improvements, the governor's queue for memory and CPU, a held step on its way back. Runs on the keeper's thread.
Python 3.9 compatible.
"""
from __future__ import annotations

from core import i18n

from . import ledger, planner, view

STILL_S = 25 * 60               # with a round every 5 min the main session is on it within 30
GAPS = (0, 2 * 3600, 8 * 3600, 24 * 3600)      # since the last wake of the same stop
LOOK_S, BACK_S = 3600, 24 * 3600
WAITS_MAX, NEWS_MAX = 40, 20
REACHED = {"type": "object", "properties": {"hits": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "by": {"type": "string"}, "why": {"type": "string"}}, "required": ["id", "by", "why"]}}}, "required": ["hits"]}


def suspended(job) -> dict:
    """The pause of JOB when something else than this Mac's room keeps it: held by hand, at the front gate, for another
 user's session. The governor's own pauses end by themselves as memory and CPU allow."""
    p = job.get("paused") or {}
    return p if any(p.get(k) for k in ("manual", "gate", "session", "hand")) else {}


def steps(d, jobs) -> list:
    """The held steps of JOBS nobody is on (dispatch/pending.py)."""
    ids = {j["id"] for j in jobs}
    return [p for p in d.pending.items(d.STATE, ("open",)) if ids & set([p["job"]] + list(p.get("from_jobs") or []))]


def loose(d, jobs, now) -> tuple:
    """(since, step): the newest held step of JOBS when none of those that wait has a wait on record, else (0, {})."""
    held = [p for p in steps(d, jobs) if d.pending.real_wait(p, now) == "wait"]
    if not held or any(d.pending.backed(p, now) for p in held):
        return 0, {}
    last = max(held, key=lambda p: p["created"])
    return ledger.ts_of(last["created"]), last


def still(d, it, jobs, st, a, now) -> tuple:
    """(since, why) of a standstill nothing excuses, (0, "") when IT moves or rightly waits. ST: view.status; A: the keeper's notes."""
    if it.get("closed") or not any(r["state"] == "open" for r in it["reqs"]) or ledger.notyet(it, now):
        return 0, ""
    if any(view.job_state(d, j) == "live" for j in jobs):
        return 0, ""
    if view.behind(it):                             # its agent makes way for the improvement in hand (keeper.stand_aside)
        return 0, ""
    ps = [p for j in jobs if j["status"] in d.LIVE for p in [suspended(j)] if p]
    if ps and st == "paused":
        since = max(ledger.ts_of(p["since"]) for p in ps)
        return since, i18n.t("server.overseer.still_held", why=ledger._clip(ps[0].get("why") or "", 80))
    nx = it.get("next") or {}
    if nx.get("main") and st == "wait":             # AI Legion waits for itself: a diff the main session was to read
        return ledger.ts_of(nx["until"]) - ledger.MAIN_WAIT_S, nx.get("what") or ""
    planned = planner.waiting(it, now, jobs) or (nx.get("until") or "") > ledger.now_iso(now)      # a broken job hides it from the status
    if st == "wait" and not planned:                # only a held step says so, and nobody need be on what it waits for
        since, step = loose(d, jobs, now)
        return since, i18n.t("server.overseer.still_step", why=ledger._clip(step.get("blocked_on") or "", 80)) if since else ""
    if st not in view.STUCK or planned or planner.resting(it, now):
        return 0, ""
    if st == "frozen":                              # stopped from outside: the keeper's thaw has noted since when
        return min((a.get("ext") or {}).values(), default=0), view.label(st)
    p = (it.get("plans") or [{}])[-1]
    marks = [p.get("ran") or p.get("at") or "", it["said"][-1]["at"] if it.get("said") else it["created"]] + [planner.ended(j) for j in jobs]
    return max([ledger.ts_of(x) for x in marks if x] + [float(a.get("entered") or 0)]), view.label(st)


def due(since, a, now) -> bool:
    """The stop that began at SINCE is old enough, and the main session was not on it lately."""
    w = a.get("woke") or {}
    return bool(since) and now - since >= STILL_S and now - float(w.get("at") or 0) >= GAPS[min(int(w.get("n") or 0), len(GAPS) - 1)]


def queued(it) -> bool:
    """A step of AI Legion's own on IT is waiting for its turn or going on."""
    p = (it.get("plans") or [{}])[-1]
    return p.get("action") == "own" and not p.get("ran")


def wake(it, step, why, now, kind="still"):
    """Give IT to the main session: a plan of AI Legion's own whose `next` line stays as it was."""
    reqs = [r["n"] for r in it["reqs"] if r["state"] == "open"]
    return planner.record(it, "own", i18n.t("server.overseer.wake_method"), step, reqs, why, it.get("next"), wake=kind, at=ledger.now_iso(now))


def look(d, it, jobs, st, a, now) -> dict:
    """Rule 1 for one matter; returns the keeper's notes to keep ({} = unchanged)."""
    since, why = still(d, it, jobs, st, a, now)
    if not since:
        moving = st == "doing" and not queued(it)
        return {"woke": {}} if a.get("woke") and moving else {}
    if queued(it) or not due(since, a, now):
        return {}
    mins = int((now - since) // 60)
    text = i18n.t("prompts.overseer.wake_still", mins=mins, why=why, next=(it.get("next") or {}).get("what") or "-",
                  jobs=", ".join(j["id"] for j in jobs if j["status"] in d.LIVE) or "-")
    wake(it, text, f"{why} {mins} min", now)
    return {"woke": {"n": int((a.get("woke") or {}).get("n") or 0) + 1, "at": now}}


def news(d, after) -> list:
    """Jobs that came back with something to read since AFTER, newest first."""
    rows = [j for j in d.all_jobs() if j["status"] not in d.LIVE and (j.get("finished") or "") > after and str(j.get("result") or "").strip()]
    return sorted(rows, key=lambda j: j["finished"], reverse=True)[:NEWS_MAX]


def reached(d, every, ask, now) -> list:
    """Rule 2: [(matter, why)] whose goal a job of another chain seems to have reached. The mark moves only after an answer."""
    m = ledger.peek().get("reached") or {}
    if now - float(m.get("at") or 0) < LOOK_S:
        return []
    upto = ledger.now_iso(now)
    after = m.get("upto") or ledger.now_iso(now - BACK_S)
    keep = lambda: ledger.edit_meta(lambda x: x.update(reached={"at": now, "upto": upto}))      # noqa: E731
    rows = {r["id"]: r for r in (ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or []}
    waits = [it for it in every if not it.get("closed") and not ledger.notyet(it, now) and not queued(it)
             and (rows.get(it["id"]) or {}).get("status") in ("wait", "paused", "him")][:WAITS_MAX]
    fresh = news(d, after) if waits else []
    if not fresh:
        keep()
        return []
    own, lines = {}, []
    for it in waits:
        jobs = view.leaves(d, it)
        own[it["id"]] = {i for r in it["jobs"] for i in view.chain_ids(d, r)}
        held = "; ".join(f"{j['id']}: {ledger._clip(j.get('progress') or '', 160)} ({ledger._clip((j.get('paused') or {}).get('why') or '', 80)})"
                         for j in jobs if j["status"] in d.LIVE)
        left = " / ".join(ledger._clip(r["text"], 60) for r in it["reqs"] if r["state"] in ("open", "him"))
        parked = "; ".join(ledger._clip(f"{p['step']} ({p.get('blocked_on') or '-'})", 200) for p in steps(d, jobs)[:3])
        lines.append(f"{it['id']} {it['title']} | left: {left[:400]} | next: {(it.get('next') or {}).get('what') or '-'} | agent held: {held or '-'} | steps held: {parked or '-'}")
    said = "\n".join(f"{j['id']} ({j['project']}, {j['finished'][5:16]}): {ledger._clip(j['result'], 400)}" for j in fresh)
    ans = ask(i18n.t("prompts.overseer.reached_system"), i18n.t("prompts.overseer.reached_request", waits="\n".join(lines), news=said), REACHED)
    keep()
    ids, by = {it["id"]: it for it in waits}, {j["id"] for j in fresh}
    out = {}
    for h in ans.get("hits") or []:
        if h.get("id") in ids and h.get("by") in by - own[h["id"]]:
            out.setdefault(h["id"], (ids[h["id"]], f"{h['by']}: {ledger._clip(h.get('why') or '', 160)}"))
    return list(out.values())
