# SPDX-License-Identifier: MIT
"""What every matter looks like right now: the ledger's requirements read together with the live dispatch records.

status: one word per matter, computed, never stored. index: the one-line-per-matter list, written to index.json
for readers on the message path (they never touch dispatch records). note: what a chat session is handed, the whole
index when it starts or has not seen it for a while, else only the lines that changed; both are capped in size.
"""
from __future__ import annotations

import re
import time

from core import i18n, outlet

from . import ledger

FULL_MAX, DELTA_MAX = 2400, 800       # characters handed to a session
FULL_EVERY_S = 3 * 3600
WAIT_EXT = "ext"
BRIEF_MAX = 6
STEP_MAX, HIM_MAX = 30, 60       # characters of a side note in the brief; his own step is given more room
REPORT_MIN = 80                 # a job that failed: a shorter text is only the reason it ended
ORDER = ("him", "broken", "frozen", "idle", "verify", "check", "doing", "paused", "wait", "notyet", "done")
VERIFY_LATE_S = 2 * 3600        # a result AI Legion has not checked for this long is backlog, and the keeper takes it first
STUCK, OWED = ("broken", "frozen", "idle"), ("verify", "check")


def leaf(d, job_id, limit=30):
    """The newest record of the chain that started with JOB_ID (resumes and follow-ups get new ids), or None."""
    job = None
    for _ in range(limit):
        try:
            job = d.read_job(job_id)
        except Exception:                           # noqa: BLE001 (a record that is gone ends the chain)
            return job
        job_id = d.continued_to(job)
        if not job_id:
            return job
    return job


def roots(d, job, limit=30) -> set:
    """JOB and every earlier job its chain came from, so a matter holding any of them is found without walking all."""
    out = {job["id"]}
    for _ in range(limit):
        before = (job.get("decision") or {}).get("of") or (job.get("liveness") or {}).get("from")
        if not before or before in out:
            break
        out.add(before)
        try:
            job = d.read_job(before)
        except Exception:                           # noqa: BLE001
            break
    return out


def settled_parents(parents) -> bool:
    """A job shared by several matters is retired only when all of them are settled."""
    return bool(parents) and all(m.get("closed") or all(r["state"] in ledger.SETTLED for r in m["reqs"])
                                 for m in parents)


def chain_ids(d, job_id, limit=30) -> list:
    out = []
    while job_id and job_id not in out and len(out) < limit:
        out.append(job_id)
        try:
            job_id = d.continued_to(d.read_job(job_id))
        except Exception:                           # noqa: BLE001
            break
    return out


def job_state(d, job, table=None) -> str:
    """live | paused (the governor's, it resumes by itself) | ext (stopped from outside) | him | broken | stopped | done."""
    if job["status"] in d.LIVE:
        if job["status"] == "queued" or d.governor.paused(job):
            return "paused"
        return WAIT_EXT if table is not None and d.governor.stopped_ext(job, table) else "live"
    sup, lost = job.get("supervise") or {}, (job.get("liveness") or {}).get("lost")
    if job["status"] == "aborted" and not lost:
        return "stopped"                            # ended on purpose
    if job["status"] in ("failed", "aborted"):
        return "broken"
    if sup.get("verdict") == "need_user":
        return "him"
    return "broken" if sup.get("verdict") in ("unfinished", "continue") else "done"


def pausing(d, job, table=None) -> str:
    """Why nobody is at work on live JOB although no pause is on record: "start" (not begun yet), "gone" (its process is not there),
 "result" (its turn is over, it only waits for a background result); "" when its agent works, or the table tells nothing."""
    if not table:
        return ""
    if not job.get("claude_pid") and not d.governor.begun(job):
        return "start"
    if (job.get("claude_pid") or job.get("pid")) not in table:
        return "gone"
    return "result" if d.governor.only_waits(job, table) else ""


def held_up(d, jobs, table=None) -> str:
    """Why nobody works on the live JOBS of a matter that shows as queued or waiting, in words."""
    for j in (j for j in jobs if j["status"] in d.LIVE):
        why, p = pausing(d, j, table), j.get("paused") or {}
        key = "aside" if p and p.get("kind") != "start" else "start" if p or j["status"] == "queued" else why
        if key:
            return i18n.t(f"server.overseer.up_{key}", who=f"{j['project']} #{j.get('seq') or '?'}", why=ledger._clip(p.get("why") or "", 60) or "-")
    return ""


def entrusted(d, job) -> dict:
    """The open matter of JOB in which he left the choices to AI Legion, {} when there is none. A job on several matters
 needs his word in each of them."""
    try:
        job = d.read_job(job["id"])
    except Exception:                               # noqa: BLE001 (a step of no job: the matter itself is named)
        pass
    ids = roots(d, job)
    on = [it for it in ledger.items() if not it.get("closed") and (it["id"] in ids or ids & set(it["jobs"]))]
    return on[0] if on and all(ledger.trusted(it) for it in on) else {}


def uncompared(d, job, a) -> bool:
    """JOB came back with something to read that was not compared with his words yet; A = the keeper's notes on the matter.
 A job that broke off counts as well: what it says may be done already (the push had gone through)."""
    if job["status"] in d.LIVE or not str(job.get("result") or "").strip():
        return False
    if job_state(d, job) in ("done", "him"):
        return job["id"] not in (a.get("judged") or [])
    return (job["status"] == "done" or len(job["result"]) >= REPORT_MIN) and job["id"] not in (a.get("compared") or [])


def after_met(r, j) -> bool:
    """Job J ended after requirement R was last seen met."""
    return r["state"] == "met" and ((r.get("proof") or {}).get("at") or "") < (j.get("finished") or "")


def late_back(d, it, jobs) -> list:
    """Jobs of IT that handed a report back after everything was settled, not compared yet: closed or not, that is a check
 AI Legion owes. One that broke off or says nothing is none, nor one looked at since."""
    if not it.get("closed") and not {r["state"] for r in it["reqs"]} <= set(ledger.SETTLED):
        return []
    since = (it.get("closed") or {}).get("at") or ""
    back = [j for j in jobs if j["status"] == "done" and j.get("notified") and (j.get("finished") or "") > since
            and str(j.get("result") or "").strip() and any(after_met(r, j) for r in it["reqs"])]
    a = (ledger.peek().get("acts") or {}).get(it["id"]) or {} if back else {}
    return [j for j in back if j["id"] not in (a.get("judged") or [])]


def line_on(d, job) -> bool:
    """JOB is a round of a standing line that is kept running: its next round comes by itself (dispatch/standing.py)."""
    key = job.get("standing")
    return bool(key) and any(k == key for k, *_ in d.standing.lines(d)) and d.standing.is_on(d.standing.load(d.STATE).get(key))


def waits_him(d, it, jobs, table=None) -> bool:
    """A job of IT ended on him and nobody took the step over. A next step of AI Legion's or an agent's is no wait for him
 whatever an old job ended on, unless the last job itself stopped at a
 payment, a face check or the like after an agent was named."""
    his, who = [j for j in jobs if job_state(d, j, table) == "him"], (it.get("next") or {}).get("who")
    if not his or who == "tenthlegion" or ledger.trusted(it):
        return False
    last = max(jobs, key=lambda j: j.get("finished") or j["created"])
    return who != "agent" or last in his and bool(d.selfdo.his_part({"step": d.waiting_on_him(last)}))


def held_ids(d) -> set:
    """Jobs with a step that dispatch/pending.py holds and brings back by itself."""
    return {i for p in d.pending.items(d.STATE, ("open", "resumed", "duty", "doing"))
            if not (p["status"] == "resumed" and p.get("resumed_as") in (p.get("from_jobs") or [])) for i in [p["job"]] + list(p.get("from_jobs") or [])}


def holds(d, jobs, now=None) -> str:
    """What the held steps of JOBS amount to (pending.py rule 29): "wait", "paused" (they come back by themselves) or ""."""
    ids = {j["id"] for j in jobs}
    got = {d.pending.real_wait(p, now) for p in d.pending.items(d.STATE, ("open", "resumed", "duty", "doing"))
           if ids & set([p["job"]] + list(p.get("from_jobs") or []))
           and not (p["status"] == "resumed" and p.get("resumed_as") in (p.get("from_jobs") or []))}
    return "wait" if "wait" in got else "paused" if "queued" in got else ""


def behind(it) -> bool:
    """IT is AI Legion's own improvement and not one of the one or two being worked on now (keeper.inner_turn)."""
    on = ledger.meta().get("inner_on") if it.get("inner") and not it.get("closed") else None
    return on is not None and it["id"] not in on and not ledger.fresh_words(it)


def leaves(d, it) -> list:
    """Latest record of every chain of matter IT, each chain once."""
    out = {}
    for root in it["jobs"]:
        j = leaf(d, root)
        if j:
            out[j["id"]] = j
    return list(out.values())


def status(d, it, table=None, jobs=None) -> str:
    st = _status(d, it, table, jobs)
    return "paused" if st in ("broken", "idle") and behind(it) else st      # in line behind the improvement in hand


def _status(d, it, table=None, jobs=None) -> str:
    jobs = leaves(d, it) if jobs is None else jobs
    if it.get("closed"):
        return "check" if late_back(d, it, jobs) else "done"
    states = {job_state(d, j, table) for j in jobs}
    reqs = {r["state"] for r in it["reqs"]}
    a = (ledger.meta().get("acts") or {}).get(it["id"]) or {}
    if "him" not in reqs and not reqs <= set(ledger.SETTLED) and ledger.notyet(it):
        return "notyet"                             # his own future plan, not begun: neither stuck nor held, also while a job on its tooling runs (M0180)
    if WAIT_EXT in states:
        return "frozen"
    idle = [pausing(d, j, table) for j in jobs if job_state(d, j, table) == "live"]
    if "" in idle:                                  # only an agent really at work is "doing" (M0007, M0093,)
        return "doing"
    if "paused" in states or idle and "result" not in idle:
        return "paused"
    if idle:
        return "wait"
    if reqs <= set(ledger.SETTLED):
        return "check" if late_back(d, it, jobs) else "done"
    plan = (it.get("plans") or [{}])[-1]
    if any(uncompared(d, j, a) and j.get("notified") for j in jobs):
        return "check"
    last = max(jobs, key=lambda j: j.get("finished") or j["created"]) if jobs else None      # what an older chain left undone, a later one may have done
    held = holds(d, jobs) if "open" in reqs else ""
    lined = "open" in reqs and any(line_on(d, j) for j in jobs)
    if last and "open" in reqs and job_state(d, last, table) == "broken" and not lined:
        return "check" if last.get("notified") and uncompared(d, last, a) else held or "broken"
    if plan.get("action") == "own" and not plan.get("ran"):     # AI Legion itself is on it, or will be in its turn
        from . import planner                       # planner reads this module
        return "doing" if plan.get("began") and not planner.lost(plan, time.time()) else "paused" if "open" in reqs else "verify"
    who = (it.get("next") or {}).get("who")
    if "him" in reqs or ("open" in reqs and waits_him(d, it, jobs, table)) or (plan.get("action") in ("him", "own") and who == "him"):
        return "him"
    if ((it.get("next") or {}).get("until") or "") > ledger.now_iso():
        return "wait"                               # planned: nothing can be done before that time
    if any(job_state(d, j, table) in (("done", "him") if ledger.trusted(it) else ("done",)) and j["id"] not in (a.get("judged") or []) for j in jobs):
        return "check"                              # just came back: the keeper compares it with his words next
    if held or lined:
        return held or "paused"                     # a held step (dispatch/pending.py) or its line's next round comes by itself
    return "idle" if "open" in reqs else "verify" if "claimed" in reqs else "done"


def label(st) -> str:
    return i18n.t(f"server.overseer.st_{st}")


def row(d, it, table=None) -> dict:
    jobs = leaves(d, it)
    left = [r["text"] for r in it["reqs"] if r["state"] in ("open", "him")] \
        or [r["text"] for r in it["reqs"] if r["state"] == "claimed"]
    nxt = it.get("next") or {}
    st = status(d, it, table, jobs)
    if st == "check":
        nxt = {"who": "tenthlegion", "what": label(st)}
    elif nxt.get("who") == "him" and st != "him" and (it.get("plans") or [{}])[-1].get("action") == "told":
        nxt = dict(nxt, who="tenthlegion")
    live = [j for j in jobs if j["status"] in d.LIVE]
    if live and st in ("paused", "wait"):
        nxt = {"who": "agent", "what": held_up(d, live, table) or nxt.get("what") or ""}
    if st == "paused" and behind(it) and not live:
        one = ledger.meta().get("inner_wide") == 1
        since = float(((ledger.meta().get("acts") or {}).get(it["id"]) or {}).get("lined") or 0)
        nxt = {"who": "tenthlegion", "what": i18n.t("server.overseer.inner_line1" if one else "server.overseer.inner_line", ids=", ".join(ledger.meta().get("inner_on") or []) or "-")
               + (i18n.t("server.overseer.inner_since1" if one else "server.overseer.inner_since", at=ledger.now_iso(since)[5:16].replace("T", " ")) if since else "")}
    last = (it.get("plans") or [{}])[-1]
    if last.get("again") and not last.get("job") and st not in ("done", "doing"):        # not given out: why, and when it is tried again
        nxt = {"who": nxt.get("who") or "agent", "what": i18n.t("server.overseer.retry_line", at=last["again"][11:16], why=ledger._clip(last.get("failed") or "", 60))}
    elif st == "wait" and nxt.get("until") and not live:
        nxt = dict(nxt, what=i18n.t("server.overseer.wait_line", at=nxt["until"][5:16].replace("T", " "), on=nxt.get("on") or nxt.get("what") or "-"))
    return {"id": it["id"], "title": it["title"], "status": st, **({"inner": True} if it.get("inner") else {}),
            "met": sum(r["state"] in ledger.SETTLED for r in it["reqs"]), "total": len(it["reqs"]),
            **({} if it.get("closed") else {"open": sum(q["state"] == "open" for q in it["reqs"]),      # dispatch/lineup.py
                                            "made": sum(q["state"] in ("met", "claimed") for q in it["reqs"])}),
            "left": left[0] if left and not it.get("closed") else "", "more": max(0, len(left) - 1),
            "him": next((r["text"] for r in it["reqs"] if r["state"] == "him"), "") if not it.get("closed") else "",
            "next": nxt.get("what") or "", "who": nxt.get("who") or "", "due": it.get("due"), "asks": len(it["said"]),
            "created": it["created"], "updated": it["updated"], "closed": it.get("closed"),
            **({"watch": n} if (n := len(ledger.watched(it))) else {}),
            **({"since": owed_since(it, jobs, st)} if st in OWED else {}),
            **({"back": b} if (b := unread_since(d, it, jobs)) else {}),
            "jobs": [dict({"id": j["id"], "project": j["project"], "seq": j.get("seq")},
                          **({} if job_state(d, j, table) == "live" and not pausing(d, j, table) else {"off": True})) for j in live]}


def owed_since(it, jobs, st) -> str:
    """Since when a matter has waited for AI Legion's check: the newest job that came back, or the newest claim's proof time;
 never `updated`, which every note moves (urging it would reset its own clock)."""
    back = [j.get("finished") or "" for j in jobs if j.get("finished")]
    claims = [(r.get("proof") or {}).get("at") or "" for r in it["reqs"] if r["state"] == "claimed"]
    return max(back if st == "check" and back else claims or back or [""])     # '': index carries it over


def unread_since(d, it, jobs) -> str:
    """When the oldest job of IT came back that nobody really judged (not compared yet, or marked judged after the judge
 failed: `unjudged`), whatever the matter's status; '' when none. M0176 f7fd sat unread under 'idle'."""
    if it.get("closed") or {r["state"] for r in it["reqs"]} <= set(ledger.SETTLED):
        return ""
    a = (ledger.meta().get("acts") or {}).get(it["id"]) or {}
    blind = set(a.get("unjudged") or [])
    back = [j["finished"] for j in jobs if j["status"] not in d.LIVE and j.get("notified") and j.get("finished")
            and str(j.get("result") or "").strip() and (j["id"] in blind or uncompared(d, j, a))]
    return min(back) if back else ""


def late(r, now=None) -> bool:
    """R waits for AI Legion's check longer than VERIFY_LATE_S: the matter owes a check, or a job of it came back unread."""
    now = now or time.time()
    return (r["status"] in OWED and bool(r.get("since")) and now - ledger.ts_of(r["since"]) >= VERIFY_LATE_S) \
        or (r["status"] != "done" and bool(r.get("back")) and now - ledger.ts_of(r["back"]) >= VERIFY_LATE_S)


def tier(r, now=None) -> str:
    """backlog (broken off, nobody on it, a check overdue) | doing | paused | wait | him | verify | notyet | done."""
    st = r["status"]
    if st in STUCK or late(r, now):
        return "backlog"
    return "verify" if st in OWED else st


def tally(rows, now=None) -> dict:
    """The one count of the ledger every reader shows (head, brief, page, MAINLINES): `open` is what really moves or is
 stuck; checks AI Legion owes and his own future plans are counted apart, never in it."""
    tiers = [tier(r, now) for r in rows]
    n = {k: tiers.count(k) for k in ("backlog", "doing", "paused", "wait", "him", "verify", "notyet")}
    n["late"] = sum(late(r, now) for r in rows)                 # an overdue check counts as one whatever the status
    n["stuck"] = n["backlog"] - n["late"]
    n["owed"] = n["verify"] + n["late"]
    n["open"] = n["backlog"] + n["doing"] + n["paused"] + n["wait"] + n["him"]
    n["inner"] = sum(bool(r.get("inner")) and t in ("backlog", "doing", "paused", "wait", "him") for r, t in zip(rows, tiers))
    n["his"] = n["open"] - n["inner"]
    n["watch"] = sum(bool(r.get("watch")) for r in rows)        # done, looked at in the background: never in `open`
    return n


def index(d, table=None, write=True) -> dict:
    """The index of every matter not archived, generated here and nowhere else."""
    rows = []
    if not table and any(j["status"] in d.LIVE for j in d.live_jobs()):
        table = d.governor.process_table(envs=False)
    for it in ledger.items():
        try:
            rows.append(row(d, it, table))
        except Exception as e:                      # noqa: BLE001 (one odd record never hides the rest)
            rows.append({"id": it["id"], "title": it["title"], "status": "idle", "met": 0, "total": len(it["reqs"]), "him": "",
                         "left": f"{type(e).__name__}: {e}"[:80], "more": 0, "next": "", "who": "", "due": None, "asks": 0,
                         "created": it["created"], "updated": it["updated"], "closed": it.get("closed"), "jobs": []})
    rows.sort(key=lambda r: (ORDER.index(r["status"]), r["created"]))
    now, prev = time.time(), ledger.read_json(ledger.home() / "index.json") or {}
    old = {r["id"]: r.get("since") for r in prev.get("rows") or [] if r.get("status") in OWED}
    for r in rows:
        if r["status"] in OWED and not r.get("since"):
            r["since"] = old.get(r["id"]) or ledger.now_iso(now)        # first seen owing now, kept from then on
        r["tier"] = tier(r, now)
    idx = {"v": ledger.VERSION, "at": ledger.now_iso(now), "rows": rows, "tally": tally(rows, now),
           "loose": len(ledger.meta().get("loose") or [])}
    if write:
        if {k: v for k, v in prev.items() if k != "at"} != {k: v for k, v in idx.items() if k != "at"}:
            with ledger.locked():
                ledger.write_json(ledger.home() / "index.json", idx)
    return idx


def line(r) -> str:
    """One matter in one line: id, status, title, met/total, what is left, who is on it or what comes next."""
    s = f"{r['id']} [{label(r['status'])}] {r['title']} {r['met']}/{r['total']}"
    if r["status"] == "done":
        return s
    if r["left"] and r["left"] != r.get("him"):
        s += i18n.t("server.overseer.left", what=ledger._clip(r["left"], 44)) \
            + (i18n.t("server.overseer.more", n=r["more"]) if r["more"] else "")
    if r.get("him") and r["status"] != "him":
        s += i18n.t("server.overseer.needs_him", what=ledger._clip(r["him"], 30))
    on = [j for j in r["jobs"] if not j.get("off")]     # an agent that is held, not started or only waiting is on nothing
    if on:
        s += i18n.t("server.overseer.on_it", who=", ".join(f"{j['project']} #{j.get('seq') or '?'}" for j in on))
    elif r["next"]:
        s += i18n.t("server.overseer.next", who=i18n.t(f"server.overseer.who_{r['who'] or 'tenthlegion'}"),
                    what=ledger._clip(r["next"], 64))
    return s


def split(n) -> dict:
    """Tally N with his matters and AI Legion's own improvements apart, also one written before they were."""
    return {"his": n["open"], "inner": 0, **n}


def head(rows, now=None, n=None) -> str:
    """The head line; N = the tally index.json already holds, so a message never counts again (and reads what MAINLINES reads)."""
    return i18n.t("server.overseer.head", **split(n or tally(rows, now)))


def capped(head_text, lines, limit) -> str:
    out, size = [head_text], len(head_text)
    for i, l in enumerate(lines):
        if size + len(l) + 1 > limit - 40:
            return "\n".join(out + [i18n.t("server.overseer.cut", n=len(lines) - i)])
        out.append(l)
        size += len(l) + 1
    return "\n".join(out)


def text(idx, limit=FULL_MAX, closed=False) -> str:
    rows = [r for r in idx.get("rows") or [] if closed or r["status"] != "done"]
    return capped(head(idx.get("rows") or [], n=idx.get("tally")), [line(r) for r in rows], limit)


ASKS = re.compile(i18n.pattern("patterns.overseer.asks"), re.I)
_seen = {}          # owner -> {"at": when the whole index was last given, "lines": {id: line}}


def note(owner="", said="", now=None) -> str:
    """What session OWNER is told about the ledger with his message SAID; reads index.json only. The whole index when
 he asks how something stands, at first and every FULL_EVERY_S; else the head count and the lines that changed."""
    now = now or time.time()
    idx = ledger.read_json(ledger.home() / "index.json")
    if not idx:
        return ""
    lines = {r["id"]: line(r) for r in idx["rows"]}
    was = _seen.get(owner)
    if ASKS.search(said or "") or not was or now - was["at"] > FULL_EVERY_S:
        _seen[owner] = {"at": now, "lines": lines}
        return i18n.t("prompts.overseer.note_full", at=idx["at"][11:16]) + "\n" + text(idx)
    diff = [l for i, l in lines.items() if was["lines"].get(i) != l]
    was["lines"] = lines
    body = capped(head(idx["rows"], n=idx.get("tally")), diff, DELTA_MAX)
    return i18n.t("prompts.overseer.note_delta", at=idx["at"][11:16]) + "\n" + body


def standing(idx) -> list:
    """[(id, title, where it stands)] of the brief's rows whose own words are no phrase for him: too long, or with ids."""
    rows = [(r["id"], r["title"], (r["next"] if r["status"] != "him" and r["who"] != "him" and not r.get("him") else r.get("him") or r["next"]) or r["left"] or "")
            for r in idx.get("rows") or [] if r["status"] in ("broken", "frozen", "idle", "him") or r.get("him")]
    return [x for x in rows if x[2] and (len(x[2]) > STEP_MAX or outlet.faults(x[2]))]


def phrase(text, n) -> str:
    """TEXT as a side note of at most N characters: without ids, up to its last whole clause; '' when none fits."""
    text = outlet.clean(" ".join(str(text or "").split()))
    if outlet.faults(text):
        return ""
    if len(text) > n:
        ends = [m.start() for m in re.finditer("[\uff0c\u3002\uff1b,;]", text[:n + 1])]
        text = text[:ends[-1]] if ends else ""
    return text.strip()


def brief(idx, since, read=None, said=None) -> str:
    """The short morning message: finished since the last one, in progress, stuck, waiting for him; '' when empty.
 READ {at, unread}: when every unsettled matter was read back, and which could not be. SAID {id: phrase}: where a
 row stands, written for him (dispatch/told.py); without one the row's own words, whole or not at all."""
    def part(key, rows, tail=lambda r: ""):
        names = [r["title"] + tail(r) for r in rows[:BRIEF_MAX]]
        more = i18n.t("server.overseer.brief_more", n=len(rows) - BRIEF_MAX) if len(rows) > BRIEF_MAX else ""
        return i18n.t(f"server.overseer.brief_{key}", n=len(rows), names=i18n.t("server.overseer.brief_join").join(names) + more) if rows else ""
    rows = idx["rows"]

    def step(r, n=STEP_MAX):
        what = (said or {}).get(r["id"]) or phrase(r["next"] or r["left"], n)
        return i18n.t("server.overseer.brief_step", what=what) if what else ""
    of = lambda *st: [r for r in rows if r["status"] in st]          # noqa: E731

    def far(r):
        left = phrase(r["left"], 24)
        return i18n.t("server.overseer.brief_far" if left else "server.overseer.brief_far_bare", met=r["met"], total=r["total"], left=left) if r["left"] else ""
    doing = sorted(of("doing"), key=lambda r: -r.get("asks", 0))      # what he speaks of most comes first
    body = [part("done", [r for r in of("done") if r["closed"] and r["closed"]["at"] >= since]), part("doing", doing, far),
            part("stuck", of("broken", "frozen", "idle"), step), part("paused", of("paused")), part("wait", of("wait")), part("verify", of("verify", "check")), part("him", of("him") + [r for r in rows if r.get("him") and r["status"] != "him"],
                                            lambda r: step(r, HIM_MAX) if r["who"] == "him" else step(dict(r, next=r.get("him")), HIM_MAX))]
    body = [b for b in body if b]
    if not body:
        return ""
    left = [r["title"] for r in rows if r["id"] in ((read or {}).get("unread") or []) and r["status"] != "done"]
    if left:
        body.append(i18n.t("server.overseer.brief_unread", n=len(left), names=i18n.t("server.overseer.brief_join").join(left[:BRIEF_MAX])))
    when = i18n.t("server.overseer.brief_read", at=read["at"]) if read else ""
    return "\n".join([i18n.t("server.overseer.brief_head", head=head(rows, n=idx.get("tally"))) + when] + body)


def block() -> str:
    """The standing part of a chat session's system prompt: the duty and the index as it stands when it starts."""
    idx = ledger.read_json(ledger.home() / "index.json")
    return i18n.t("prompts.overseer.block") + (text(idx) + "\n\n" if idx else "")


def detail(d, mid) -> str:
    """One matter in full for a reader: his words, each requirement with its proof, the dispatch chain, key changes."""
    it = ledger.load(mid)
    r = row(d, it, d.governor.process_table(envs=False) if it["jobs"] else None)
    out = [line(r) if not it.get("closed") else f"{line(r)} · {it['closed']['at'][5:16]} {it['closed']['why']}", ""]
    out.append(i18n.t("server.overseer.d_said"))
    out += ["- " + s["at"][5:16].replace("T", " ") + ' "' + s["words"] + '"' + (f" (msg:{s['msg']})" if s["msg"] else "") for s in it["said"]]
    out += ["", i18n.t("server.overseer.d_reqs")]
    for q in it["reqs"]:
        out.append(f"{q['n']}. [{i18n.t('server.overseer.req_' + q['state'])}] {q['text']}")
        if q.get("measure"):
            out.append("   " + i18n.t("server.overseer.d_measure", text=q["measure"]))
        for s in q.get("same") or []:
            out.append("   " + i18n.t("server.overseer.d_same", n=s["n"], text=s["text"]))
        w = q.get("watch")
        if w:
            out.append("   " + i18n.t("server.overseer.d_watch", fix=w["fix"][:8], until=w["until"][5:16].replace("T", " "), sign=w["sign"]))
        p = q.get("proof")
        if p:
            out.append(f"   {p['at'][5:16].replace('T', ' ')} {p['how']} → {p['result']} ({p['ref']})")
            if p.get("asked"):
                out.append(i18n.t("server.overseer.d_seen", asked=p["asked"], shown=p.get("shown") or ""))
    out += ["", i18n.t("server.overseer.d_jobs")]
    for root in it["jobs"]:
        ids = chain_ids(d, root)
        j = leaf(d, root)
        out.append("- " + " → ".join(ids) + (f" [{i18n.t('server.overseer.job_' + job_state(d, j))}]" if j else ""))
    if it.get("plans"):
        from . import planner                       # planner reads this module
        out += ["", i18n.t("server.overseer.d_plans")]
        out += [f"- {p['at'][5:16].replace('T', ' ')} {p['action']} · {p['method']} {p['reqs']}"
                + (f" → {p['job']}" if p.get("job") else "") + (f" → {p['back']}" if p.get("back") else "")
                + ("" if planner.moved(it, p) or p is it["plans"][-1] else i18n.t("server.overseer.no_move")) for p in it["plans"]]
    out += ["", i18n.t("server.overseer.d_log")]
    out += [f"- {x['at'][5:16].replace('T', ' ')} {x['what']}" for x in it.get("log") or []]
    return "\n".join(out)
