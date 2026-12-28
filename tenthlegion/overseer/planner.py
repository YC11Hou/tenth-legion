# SPDX-License-Identifier: MIT
"""Planning again: after a dispatch is handed back, or whenever nobody is on a matter that is not finished, AI Legion
decides the next step and gives it to someone.

1. due: requirements not met, nobody on the matter, the last plan carried out. One model call (the brain) reads his
 words, every requirement with its proof, the last report and all earlier plans with what they moved, and picks one:
 resume (send back to the same agent), dispatch (a new agent, another way), own (AI Legion itself), wait (until a time,
 at most a day), him (only he can decide or do it).
2. The plan is written into the matter (`plans`, newest last, KEEP at most; `next` = its one line) before it is carried
 out, so what comes back is planned from there: plan -> dispatch -> verify (keeper.settle) -> plan again.
3. No spinning, checked by code: a plan that moved no requirement counts as idle. PLAIN_MAX resumes as they were, then
 only a way of working not used yet is accepted; MAX_IDLE idle plans in a row -> what was tried is noted, AI Legion reviews
 the matter after COOL_S, and what the review wrote as next is given out in the same round (12/26: it waited 24 h, so
 M0007 and M0195 stood still). Nothing moved again -> the next review waits IDLE_GAP_S and the matter lets others go first.
4. A step that sends to the outside or resumes a paused line is never started and never put to him: it becomes AI Legion's own step, told that the outward part is not sent (it records
 why and hands on only the inside work); `him` stands only for
 his own part (selfdo.his_part: a payment, a face check, a signature, a login only he approves, a fact only he knows,
 his own avatar), any other `him` becomes `own`.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta

from core import i18n, localtz

from . import intake, ledger, view

KEEP, MAX_IDLE, PLAIN_MAX = 12, 4, 2
IDLE_BACKOFF, IDLE_GAP_S = 2, 4 * 3600   # after 2 idle agent steps the next waits 4 h (12/18: 13 of 24 moved nothing, 551M)
INFRA = ("quota", "api_error", "stall", "worker")    # a step that ended on these was never tried: it is not idle
GAP_S = 600
TALK_S, TALK_N = 6 * 3600, 14      # the chat read before planning
OWN_LOST_S = 3600               # an own step not back after this counts as ended
COOL_S = 1200                   # between noting a standstill and the first review of it
DATA_H = 72                     # the longest wait for data that only days can bring
RETRY_S = (600, 1800, 3600)     # a step that could not be given out is tried again as it was, this long after each time
STOPPED_S = 3600                # a job ended on purpose: whoever ended it gets this long to say what comes instead
RANK = {"open": 0, "him": 0, "claimed": 1, "met": 2, "void": 2, "watch": 2}
PLAN = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["resume", "dispatch", "own", "wait", "him", "answered"]}, "reqs": {"type": "array", "items": {"type": "integer"}},
    "method": {"type": "string"}, "why": {"type": "string"}, "next": {"type": "string"}, "text": {"type": "string"},
    "job": {"type": "string"}, "project": {"type": "string"}, "hours": {"type": "number"},
    "options": {"type": "array", "items": {"type": "string"}}, "waits_on": {"type": "string"},
    "observing": {"type": "boolean"}},
    "required": ["action", "reqs", "method", "why", "next", "text", "waits_on"]}


def ended(job) -> str:
    return job.get("finished") or job["created"]


def states(it) -> dict:
    return {str(r["n"]): r["state"] for r in it["reqs"]}


def moved(it, plan) -> bool:
    """Whether a requirement got further since PLAN was made."""
    return any(RANK[r["state"]] > RANK.get(plan["before"].get(str(r["n"])), 2) for r in it["reqs"])


def broke(d, job) -> bool:
    """JOB ended on the plan, the network or the machine, not on its work (quota, API, Codex routing)."""
    r = d.liveness.end_reason(job)
    return bool(r and r[0] in INFRA) or "routing discovery timed out" in (job.get("result") or "")


def idle(it, d=None, jobs=()) -> list:
    """The latest plans in a row that moved nothing since they were made, newest last; his new words start afresh.
 With D and JOBS, a step whose job broke off (broke) is not counted."""
    out, by = [], {j["id"]: j for j in jobs or ()}
    for p in reversed(it.get("plans") or []):
        if p["action"] == "him" or p["words"] < len(it["said"]) or moved(it, p):
            break
        unborn = p["action"] in ("resume", "dispatch") and not p.get("job") and (not p.get("failed") or bool(p.get("again")))      # never begun: the service went down first, or it is tried again
        if d and p.get("job") in by and broke(d, by[p["job"]]):
            continue
        if p["action"] not in ("wait", "told") and not p.get("wake") and not unborn:    # waiting neither helps nor hides a standstill
            out.insert(0, p)
    return out


def backoff(d, it, jobs, now) -> bool:
    """IDLE_BACKOFF agent steps in a row moved nothing: the next one waits IDLE_GAP_S after the last ended."""
    steps = [p for p in idle(it, d, jobs) if p["action"] in ("resume", "dispatch") and p.get("job")]
    if len(steps) < IDLE_BACKOFF:
        return False
    by = {j["id"]: j for j in jobs}
    last = max((ledger.ts_of(ended(by[p["job"]])) for p in steps if p["job"] in by), default=0)
    return bool(last) and now - last < IDLE_GAP_S


def review(p) -> bool:
    """P is a look of the main session at a standstill: after MAX_IDLE idle plans, or woken on it (standstill.py)."""
    return bool(p.get("reassessment") or p.get("wake"))


def resting(it, now) -> bool:
    """The standstill was just noted. The first review comes after COOL_S, one after a review that led nowhere IDLE_GAP_S."""
    p = (it.get("plans") or [{}])[-1]
    gap = IDLE_GAP_S if any(x.get("reassessment") for x in idle(it)) else COOL_S
    return p.get("action") == "told" and now < ledger.ts_of(p["at"]) + gap


def record(it, action, method, text, reqs, why="", nxt=None, **kw):
    """Write one plan into the matter; NXT is its line in the index."""
    row = {"at": ledger.now_iso(), "action": action, "method": ledger._clip(method, 40), "reqs": list(reqs),
           "why": ledger._clip(why, 120), "text": ledger._clip(text, 600), "before": states(it), "words": len(it["said"]), **kw}

    def go(x):
        x["plans"] = ((x.get("plans") or []) + [row])[-KEEP:]
        x["next"] = nxt
    return ledger.update(it["id"], go, f"plan: {action} · {row['method']}")


def lost(p, now, running=True) -> bool:
    """AI Legion's own step P was begun and will not come back: its process is gone (the service restarted under it), this
 process runs none (RUNNING), or it has taken OWN_LOST_S."""
    if not p.get("began") or p.get("ran"):
        return False
    if now - p["began"] >= OWN_LOST_S:
        return True
    if not p.get("pid") or p["pid"] == os.getpid():
        return bool(p.get("pid")) and not running
    try:
        os.kill(p["pid"], 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def mark(mid, **kw):
    ledger.update(mid, lambda x: x["plans"][-1].update(kw) if x.get("plans") else None)


def waiting(it, now, jobs=()) -> bool:
    """The last plan is still going on, or only his word / its time can start the next one. New words of his or a job
 somebody else put on the matter since then end the wait."""
    if ledger.notyet(it, now):                      # not started, his own future plan: only keeper.wake ends it
        return True
    p = (it.get("plans") or [None])[-1]
    if p and p.get("again") and not p.get("job") and p["words"] >= len(it["said"]):
        return ledger.now_iso(now) < p["again"]
    if p and p["action"] == "wait" and any(j.get("result") and (j.get("finished") or "") > p["at"] for j in jobs):
        return False
    if ((it.get("next") or {}).get("until") or "") > ledger.now_iso(now):
        return not p or p["words"] >= len(it["said"])
    if not p or p["words"] < len(it["said"]):
        return False
    if p["action"] == "told":
        # A verified advance or a new handoff supersedes the old cooldown.
        return (not moved(it, p) and not any(j["created"] > p["at"] for j in jobs)
                and resting(it, now))
    if p["action"] == "him" and (it.get("next") or {}).get("who") == "him":
        return not any(j["created"] > p["at"] for j in jobs)
    if p["action"] == "wait":
        return now < ledger.ts_of(p["until"])
    if p["action"] == "own" and not p.get("ran"):
        return not p.get("began") or now - p["began"] < OWN_LOST_S
    return now - ledger.ts_of(p["at"]) < GAP_S


def due(d, it, jobs, judged, now) -> bool:
    """Something is left, nobody is on it, every ended dispatch has been compared with his words, and nothing waits."""
    left = [r["state"] for r in it["reqs"] if r["state"] in ("open", "claimed")]
    if not left or it.get("closed") or waiting(it, now, jobs):
        return False
    for j in jobs:
        st = view.job_state(d, j)
        if st in ("live", "paused", view.WAIT_EXT) or j.get("net_held") or view.line_on(d, j):
            return False
        if st == "stopped" and now - ledger.ts_of(j.get("finished") or j["created"]) < STOPPED_S:
            return False
        if st == "him" and "open" not in left:
            return False
        if not j.get("notified") or (st in ("done", "him") and j["id"] not in judged):
            return False
    return True


def talk(now) -> str:
    """The end of the conversation, status lines left out: what AI Legion already told or asked him, and started."""
    rows = [r for r in intake.messages(ledger.now_iso(now - TALK_S)) if not r["text"].startswith(intake.NOISE)]
    return "\n".join(f"- {r['ts'][11:16]} {'he' if r['role'] == 'user' else 'AI Legion'}: {ledger._clip(r['text'], 700)}" for r in rows[-TALK_N:])


def request(d, it, jobs, facts, now=None) -> str:
    said = "\n".join(f"- {s['at'][5:16].replace('T', ' ')} {s['words']}" for s in it["said"][-12:])
    reqs = "\n".join(f"{r['n']}. ({r['state']}) {ledger.asks(r)}" + (f"\n   proof: {r['proof']['how']} -> {r['proof']['result']} [{r['proof']['ref']}]" if r.get("proof") else "")
                     for r in it["reqs"])
    rows = d.registry.active_projects()
    active = {p["name"] for p in rows}
    live = "\n".join(f"- {j['id']} ({j['project']}): {ledger._clip(j.get('prompt'), 300)}" + "".join(
        f" | supplement: {ledger._clip(f['text'], 300)}" for f in (j.get("followups") or [])[-4:])
        for j in d.live_jobs() if j["project"] in active and not j.get("confine") and j["id"] not in {x["id"] for x in jobs})[:9000] or "(none)"
    plans = "\n".join(f"- {p['at'][5:16].replace('T', ' ')} {p['action']} · method \"{p['method']}\" · for {p['reqs']} · "
                      + (f"never given out: {p['failed']}" if p.get("failed") and not p.get("job") else "moved something" if moved(it, p) else "moved NOTHING") + (f" · came back: {p['back']}" if p.get("back") else "")
                      for p in (it.get("plans") or [])) or "(none yet)"
    chain = "\n".join(f"- {j['id']} ({j['project']}, {view.job_state(d, j)}): {(j.get('result') or j.get('progress') or '')[-1800:]}" for j in sorted((j for j in jobs if j["project"] in active), key=ended)[-3:]) or "(none)"
    others = "\n".join(f"- {r['id']} {r['title']} ({r['status']})" for r in ((ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or [])
                       if r["id"] != it["id"] and not r.get("closed"))[:3000] or "(none)"
    return i18n.t("prompts.overseer.plan_request", others=others, title=it["title"], said=said, reqs=reqs, plans=plans, jobs=chain, facts=facts,
                  live=live, timed=d.scheduled.list_text(d.STATE) or "(none)", talk=talk(now or time.time()) or "(none)",
                  planned=(it.get("next") or {}).get("what") or "-", now=datetime.now(localtz.STORE).strftime("%Y-%m-%d %H:%M"), projects=d.registry_prompt(it["title"], rows)[:6000])


def outward(d, text) -> bool:
    """Whether TEXT sends or gives up something for good; a clause that forbids a thing, or words quoted
 from him, is no plan to do it, nor is trying out a chat of our own with nobody named at the other end."""
    parts = re.split(i18n.heard("patterns.overseer.clause"), d.outward.QUOTED.sub("", d.outward.ours(text)))
    mine = "|".join(i18n.heard(f"patterns.overseer.{k}") for k in ("forbids", "trial"))
    return bool(d.outward.gated("\n".join(c for c in parts if not re.match(mine, c.strip()))))


def task(it, p, n) -> str:
    """What the agent is handed: his words, what is missing, the planned step."""
    said = "\n".join(f"- {s['at'][5:16].replace('T', ' ')} {s['words']}" for s in it["said"][:1] + it["said"][1:][-5:])
    left = "\n".join(f"{r['n']}. {ledger.asks(r)}" + (f" ({r['proof']['result']})" if r.get("proof") and r["state"] == "open" else "")
                     for r in it["reqs"] if r["state"] in ("open", "claimed"))
    return i18n.t("prompts.overseer.plan_task", id=it["id"], title=it["title"], said=said, left=left, step=p["text"],
                  method=p["method"], n=n)


def give_up(it, now) -> str:
    """The one line he gets when MAX_IDLE plans in a row moved nothing."""
    attempts = idle(it)
    tried = list(dict.fromkeys(p["method"] for p in attempts))
    left = next(r["text"] for r in it["reqs"] if r["state"] in ("open", "claimed"))
    last = attempts[-1] if attempts else {}
    reason = ledger._clip(last.get("failed") or last.get("why") or "", 120)
    if reason:
        left = i18n.t("server.overseer.stall_detail", left=left, reason=reason)
    record(it, "told", "", "", [], why=reason, nxt={"who": "tenthlegion", "what": left}, at=ledger.now_iso(now))
    return i18n.t("server.overseer.stuck", title=it["title"], n=MAX_IDLE, left=left, tried=i18n.t("server.overseer.brief_join").join(tried),
                  again=i18n.t("server.overseer.stuck_again"))


def groundless(d, p) -> bool:
    """A wait that names nothing outside this house (an answer that leaves `waits_on` empty) and no running agent."""
    return p.get("action") == "wait" and "waits_on" in p and not str(p["waits_on"] or "").strip() \
        and not any(j["id"] == p.get("job") for j in d.live_jobs())


def plan(d, it, jobs, ask, facts, now) -> dict:
    """Ask for the next step and write it down; returns the plan, {} when no usable answer came. A method already used
 without moving anything is refused once by name, then the plan is dropped until the next round."""
    used = {ledger.norm(p["method"]) for p in idle(it) if p.get("job") or p["action"] not in ("resume", "dispatch")}      # one never given out was never tried
    body, p = request(d, it, jobs, facts, now), {}
    system = i18n.t("prompts.overseer.plan_system") + "\nOnly dispatch or resume within a listed project's purpose. If none fits, dispatch to NEW:<slug>."
    for again in ("", "refused"):
        p = ask(system, body + ((i18n.t("prompts.overseer.plan_nowait") if groundless(d, p) else i18n.t("prompts.overseer.plan_again", method=p["method"])) if again else ""), PLAN)
        if groundless(d, p):                        # nothing outside is waited for: a step to do, not a wait
            if again:
                p.update(action="own")
                break
            continue
        if p.get("action") in ("wait", "him", "own") or ledger.norm(p.get("method")) not in used:
            break
    else:
        record(it, "wait", p["method"], p.get("text") or "", p.get("reqs") or [], "only methods that moved nothing", it.get("next"),
               until=ledger.now_iso(now + 3600))
        return {}
    p["reqs"] = [n for n in p.get("reqs") or [] if str(n) in states(it)]
    if p["action"] == "answered":                   # code finds the reply itself; none that answers: AI Legion answers him
        if intake.settle_ask(it):
            return {}
        p["action"] = "own"
    if it.get("ask") and p["action"] in ("resume", "dispatch"):     # a question in passing is never an agent's work (M0301,)
        p["action"] = "own"
    if p["action"] in ("resume", "dispatch") and outward(d, p["text"]):      # rule 4: AI Legion decides, nothing goes out
        what = i18n.t("prompts.overseer.join").join(d.outward.gated(p["text"]))
        p.update(action="own", text=f"{p['text']}\n{i18n.t('prompts.overseer.outward_hold', what=what)}",
                 why=ledger._clip(f" · {p['why']}", 120))
    x = {"step": p["next"], "blocked_on": p["why"], "question": p["next"] if p.get("options") else "", "options": p.get("options") or []}
    was, own = p["action"], any(j["project"] in d.pending.OWN_PROJECTS for j in jobs) and d.selfdo.own_code(x)        # pending.py rule 27
    kept = own and (d.pending.asked_back(jobs[0]) or d.pending.reads_first(jobs[0]))        # he looks at this change himself
    if p["action"] == "him" and not kept and (d.selfdo.agent_can(x) or ledger.trusted(it) and d.pending.choice(dict(x, step=f"{p['next']} {p['text']}"))
                                 or not d.selfdo.his_part(x)):
        p["action"] = "own"
    main = {}
    if was == "him" and own and not kept:
        main = ledger.main_step(f"{p['next']} {p['text']}")
        p.update(action="wait", hours=ledger.MAIN_WAIT_S / 3600)
    if p["action"] == "resume" and not jobs:
        p["action"] = "dispatch"
    who = {"own": "tenthlegion", "wait": "tenthlegion", "him": "him"}.get(p["action"], "agent")
    days = p.get("observing") and all(r.get("measure") for r in it["reqs"] if r["state"] == "open")      # each has its finite standard
    extra = {"until": ledger.now_iso(now + 3600 * min(max(float(p.get("hours") or 6), 2), DATA_H if days else 24))} if p["action"] == "wait" else {}
    record(it, p["action"], p["method"], p["text"], p["reqs"], p["why"],
           main or dict({"who": who, "what": ledger._clip(p["next"], 80)}, **extra, **({"on": ledger._clip(p["waits_on"], 60)} if extra and p.get("waits_on") else {})), **extra)
    return p


def target(registry, it, p, jobs):
    """(project, job to follow or None) for step P of matter IT (M0181, 2026-12-20 robot-sim): never an archived project
 or a job of one; a project the title alone names wins over a stale choice; NEW:<slug> creates one."""
    rows = registry.projects()
    active = {r["name"]: r for r in rows if not registry.archived(r)}
    canon = {n.lower(): r["name"] for r in rows for n in [r["name"], *r.get("aliases", [])]}
    name = str(p.get("project") or "").strip()
    name = name if name.startswith("NEW:") else canon.get(name.lower(), name)     # an alias is its project
    job = None
    if p["action"] == "resume" and jobs:
        job = next((j for j in jobs if j["id"] == p.get("job")), None)
        if not p.get("job"):
            job = max(jobs, key=ended)
        if job:
            name = job["project"]
    # a project the matter's title alone names wins over a stale choice, even one still open
    title = it["title"]
    matches = [r["name"] for r in active.values() if registry.names_scope(r, title)]
    if len(matches) == 1 and matches[0] != name:
        return matches[0], None
    if name in active:
        return name, job
    if name.startswith("NEW:"):
        return registry.create(name[4:], title[:registry.PURPOSE_MAX])["name"], None

    owners = {j["project"] for j in jobs}
    if not matches and len(owners) == 1 and owners <= active.keys() and p["action"] == "dispatch" and not any(
            registry.archived(r) and name == r["name"] for r in rows):
        return owners.pop(), None
    if not matches and not name and not jobs and p["action"] == "dispatch" and "tenthlegion-workspace" in active:
        return "tenthlegion-workspace", None     # no project named and no chain: the overseer's own home, as before
    raise registry.DispatchError("No matching active project. Replan with dispatch.py new (NEW:<slug>).")


def undone(p):
    """The step of plan P that could not be given out and is due to be tried again as it was, else None."""
    return p["step"] if p and p.get("again") and p.get("step") and not p.get("job") else None


def not_out(it, p, e, final=False):
    """Step P was not given out: why goes into the matter, and when it is tried again. FINAL (no such project): planned
 anew instead, the same try cannot end differently."""
    n = int(p.get("tries") or 0)
    more = not final and n < len(RETRY_S)
    at = ledger.now_iso(time.time() + RETRY_S[n]) if more else ""
    step = {k: p.get(k) for k in ("action", "method", "text", "next", "why", "project", "job", "reqs")}

    def go(x):
        x["plans"][-1].update(failed=ledger._clip(e, 120), again=at, tries=n + 1, **({"step": step} if more else {}))
        if not more:
            x["plans"][-1].pop("step", None)
        ledger.note(x, f"next step not given out ({ledger._clip(e, 120)}): " + (f"tried again {at[5:16]}" if more else "planned anew"))
    if it.get("plans") or (ledger.load(it["id"]).get("plans")):
        ledger.update(it["id"], go)


def carry_out(d, it, p, jobs, origin) -> str:
    """Start what was planned; returns the id of the job on it now, '' when no agent is involved."""
    if p["action"] == "him":
        d.pending.ask(d.STATE, dict(jobs[0] if jobs else {"id": it["id"], "project": "tenthlegion-workspace"}, origin=origin),
                      {"step": f"{it['title']} ({p['method']})" if p.get("options") else p["next"], "blocked_on": p["why"] if p["why"] != "" else i18n.t("server.overseer.needs_word"),
                       "question": p["next"] if p.get("options") else "", "options": p.get("options") or []})
        return ""
    on = next((j for j in d.live_jobs() if j["id"] == p.get("job")), None) if p["action"] == "wait" else \
        intake.link(d, it, jobs) if p["action"] in ("resume", "dispatch") else None
    if on:                                          # somebody took it up meanwhile, or is on it under another name
        if p["action"] == "wait":
            ledger.add_job(it["id"], on["id"])
            ledger.update(it["id"], lambda x: x.update(next={"who": "agent", "what": ledger._clip(p["next"], 80)}))
        mark(it["id"], job=on["id"], until=ledger.now_iso())     # its end, not a clock, brings the matter back
        return ""
    if p["action"] not in ("resume", "dispatch"):
        return ""
    text = task(it, p, len(it.get("plans") or []) + 1)
    name = ""
    try:
        name, job = target(d.registry, it, p, jobs)
        if d.pending.archived(name):            # M0102's guard, kept as a backstop to target
            gone, name = name, ""
            raise d.DispatchError(f"Archived project: {gone}")
        if job:
            r = d.follow(job["id"], text, **({"own": True} if job.get("status") == "done" else {}))    # his round is over: this step is AI Legion's
            new = (r.get("continued") or r["job"])["id"]
        else:
            why = f"overseer {it['id']}: {p['method']}"
            try:
                new = d.submit(name, text, origin=origin, new=why)["id"]
            except d.Duplicate as e:        # the step before it, just ended, carries the same words; another lane's job on them keeps it out
                if d.read_job(e.job)["status"] in d.LIVE or e.job not in {x["id"] for j in jobs for x in d.chain(j, 30) + [j]}:
                    raise
                new = d.submit(name, text, origin=origin, new=why, also=f"next step of {it['id']}")["id"]
            ledger.add_job(it["id"], new)
    except d.DispatchError as e:
        not_out(it, p, e, final=not name)
        raise
    mark(it["id"], job=new, again="")
    return new
