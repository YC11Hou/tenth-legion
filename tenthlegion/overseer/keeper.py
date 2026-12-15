"""What Tenth Legion does about the ledger without being asked: verify, take up again, unfreeze, remind, report.

tick(d) is run by the service's overseer-keeper thread (core/ops.py) when poked (a message came in, a job ended) and
every few minutes as a backstop. Rules decide; a model is asked only to place new messages (intake.py) and to compare
the result of a finished job with his requirements (judge). For every open matter:

1. settle: a probe decides its requirement; a finished job's result is compared with each open requirement once. What
 the report proves to exist is only "produced, to be checked"; code then opens the cited file / commit / page and a
 second look compares it with how he asked for it (review), his words and the result both quoted and checked.
2. take up: a chain that broke off is continued (dispatch.follow) with his own words and what is missing. Whether
 other matters have agents in the same project does not matter: that rule of patrol.tick kept both jobs judged
 "push" at from being pushed.
 Everything else nobody is on, above all a dispatch just handed back with requirements unmet, is planned again
 (planner.py): the next step is decided, written into the matter and given to someone.
3. thaw: stopped from outside (SIGSTOP without a governor record) for EXT_S -> resumed once this Mac has room; stopped
 again after MAX_THAW times -> he is told, no tug of war.
4. nudge: a live agent that only waits for the test lane for WAIT_S is told once to go on with the rest meanwhile.
5. own step: the plan is Tenth Legion's own work (verify a claim, look something up): Tenth Legion itself is run on it in its
 workspace (dispatch.run_duty, the channel pending.py uses for its duties), never an agent overseeing for it.
6. tell him only when a matter is really finished, late, stuck beyond Tenth Legion, or his step never reached him; in
 SPEAK hours; each once.
Sends to the outside and paused lines are never started here: those stay with patrol.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from core import i18n, localtz

from . import intake, ledger, planner, probes, view

EVERY_S = float(os.environ.get("OVERSEER_EVERY_S") or 300)
PUSH_ROUND, PLAN_ROUND = 2, 2        # agents started, next steps decided per round
EXT_S, MAX_THAW = 600, 2
OWN_TIGHT_S, OWN_DAY = 1800, 24
WAIT_S = 40 * 60
PROBE_EVERY_S = 6 * 3600
LATE_H = 24
SPEAK = (8, 23)
WEB = {"channel": "web", "chat_id": "web"}      # a line with no chat of its own goes to the main conversation
BRIEF_AT = 8.5                  # his local clock
JUDGE_DAY, INTAKE_DAY = 96, 60   # model calls a day: comparing and planning; placing his words, never short of the others
DONE_DAY = 80                   # comparing a job that came back and the next step after it (two waited 33 min)
ALIVE_S = 30 * 60               # no tick for this long: patrol takes its jobs back (owns)
POKE = threading.Event()
_round = {"plans": 0}
_own = threading.Lock()         # one own step at a time
WAITING = re.compile(i18n.pattern("patterns.overseer.waiting"), re.I)
PATHS = re.compile(r"(?:~|/Users/[^/\s]+)/[^\s`'\"()<>\u3001\u3002\uff0c\uff1b\uff09]+")
OPEN_MAX = 12000                # characters of one opened result
REVIEW = {"type": "object", "properties": {"reqs": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "verdict": {"type": "string", "enum": ["fits", "differs", "unsure"]},
    "parts": {"type": "array", "items": {"type": "object", "properties": {"asked": {"type": "string"}, "shown": {"type": "string"}},
              "required": ["asked", "shown"]}},
    "why": {"type": "string"}}, "required": ["n", "verdict", "parts", "why"]}}}, "required": ["reqs"]}
SHOWN_MIN = 20                  # a quote shorter than this, or a heading, shows that something is named, not that it fits
LOOKS = re.compile(r"(?i)readme|\.(html?|css|svg|md)$|^url:")     # judged by how it looks: text alone never settles it
SCHEMA = {"type": "object", "properties": {"reqs": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "state": {"type": "string", "enum": ["met", "claimed", "open", "him", "void"]},
    "how": {"type": "string"}, "result": {"type": "string"}, "ref": {"type": "string"}},
    "required": ["n", "state", "how", "result", "ref"]}},
    "next_who": {"type": "string", "enum": ["tenthlegion", "agent", "him", "none"]}, "next": {"type": "string"}},
    "required": ["reqs", "next_who", "next"]}


def poke():
    POKE.set()


def enabled() -> bool:
    return os.environ.get("TENTHLEGION_OVERSEER", "1") not in ("", "0", "false", "no")


def share(cap, now) -> float:
    """How much of a day's CAP may be used by NOW: a quarter at midnight, all of it by the end of the day, so a night
 round never leaves the day with nothing (the calls were gone and his later words stayed unplaced)."""
    t = datetime.fromtimestamp(now, localtz.STORE)
    return cap * (0.25 + 0.75 * (t.hour * 60 + t.minute) / 1440)


def budget(now, kind="judge") -> bool:
    """Take one model call from today's allowance for KIND: "judge", "intake" or "done"."""
    day, cap = ledger.now_iso(now)[:10], share(JUDGE_DAY, now) if kind == "judge" else DONE_DAY if kind == "done" else INTAKE_DAY

    def go(m):
        j = m.get(kind) or {}
        if j.get("day") != day:
            j = {"day": day, "n": 0}
        ok = j["n"] < cap
        m[kind] = {"day": day, "n": j["n"] + ok}
        return ok
    return ledger.edit_meta(go)


def acts(mid) -> dict:
    return (ledger.meta().get("acts") or {}).get(mid) or {}


def act(mid, **kw):
    """Merge KW into the keeper's own notes on matter MID (counters and what was told; never facts about the work)."""
    ledger.edit_meta(lambda m: m.setdefault("acts", {}).setdefault(mid, {}).update(kw))


def told(mid, key) -> bool:
    return key in (acts(mid).get("told") or {})


def tell(mid, key, now):
    act(mid, told=dict(acts(mid).get("told") or {}, **{key: ledger.now_iso(now)}))


def origin_of(it, jobs):
    return next((j["origin"] for j in jobs if j.get("origin")), None)


# ---------------------------------------------------------------- 1. settle

def facts(job) -> str:
    """What code can see of JOB's work: commits on the project's HEAD since it was created, files it names, the
 version the service runs."""
    cwd, out = job.get("cwd") or str(ledger.ROOT), []
    try:
        r = subprocess.run(["git", "-C", cwd, "log", "--since=" + datetime.fromtimestamp(
            ledger.ts_of(job["created"]), localtz.STORE).isoformat(), "-n", "40", "--format=%h %s"],
                           capture_output=True, text=True, timeout=30)
        out.append("Commits on HEAD since this job started:\n" + (r.stdout.strip() or "(none)"))
    except (OSError, subprocess.TimeoutExpired):
        pass
    seen = []
    for p in PATHS.findall(job.get("result") or ""):
        p = p.rstrip(".,:;")
        if p not in seen and len(seen) < 15:
            seen.append(p)
    if seen:
        out.append("Paths the report names:\n" + "\n".join(
            f"{'exists ' if Path(os.path.expanduser(p)).exists() else 'MISSING'} {p}" for p in seen))
    svc = ledger.read_json(ledger.state_dir() / "service.json") or {}
    if Path(cwd).resolve() == ledger.ROOT.resolve() and svc:
        out.append(f"Tenth Legion service: running version {svc.get('head')}, started {svc.get('started')}")
    return "\n\n".join(out)


def ask_default(d):
    """Placing and comparing go to the small judge model; deciding the next step to the strongest one."""
    return lambda system, request, schema: d.supervise._ask(d.supervise.judge_bin(d.claude_bin()), system, request, schema,
                                                            **({"model": "opus"} if schema is planner.PLAN else {}))


def open_result(ref, cwd) -> str:
    """The text of what REF points at (a file, a commit's change, a page); '' when there is nothing to read as text."""
    kind, _, what = (ref or "").partition(":")
    try:
        if kind == "file" and ledger.ref_ok(ref):
            p = Path(os.path.expanduser(what))
            raw = p.read_bytes()[:OPEN_MAX * 4] if p.is_file() else b""
            return "" if b"\0" in raw else raw.decode("utf-8", "replace")[:OPEN_MAX]
        if kind == "commit" and ledger.ref_ok(ref, cwd):
            h, _, repo = what.partition("@")
            r = subprocess.run(["git", "-C", os.path.expanduser(repo) or cwd or str(ledger.ROOT), "show", "--stat", "-p", "--format=%s%n%b", h],
                               capture_output=True, text=True, errors="replace", timeout=30)
            return r.stdout[:OPEN_MAX]
        if kind == "url":
            return probes.page_text(what)[:OPEN_MAX]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def review(it, rows, cwd, ask, now) -> dict:
    """{n: (state, his words, what is shown, why)} for the requirements a report claims met: the results are opened and
 compared with how he asked for them; both quotes must really stand there, else it stays "produced, to be checked"."""
    texts = {x["n"]: open_result(x.get("ref"), cwd) for x in rows}
    out = {x["n"]: ("claimed", "", "", "") for x in rows}
    todo = [x for x in rows if texts[x["n"]].strip()]
    if not todo or not budget(now):
        return out
    req, ref = {r["n"]: r["text"] for r in it["reqs"]}, {x["n"]: x.get("ref") or "" for x in rows}
    words = "\n".join(f"- {s['words']}" for s in it["said"])
    body, seen = [], {}
    for x in todo:
        same = seen.setdefault(x["ref"], x["n"])
        body.append(f"### {x['n']}. {req[x['n']]}\n{x['ref']}\n" + (texts[x["n"]] if same == x["n"] else f"(the same as under {same})"))
    try:
        ans = ask(i18n.t("prompts.overseer.review_system"),
                  i18n.t("prompts.overseer.review_request", title=it["title"], said=words, items="\n\n".join(body)), REVIEW)
    except Exception:                               # noqa: BLE001 (it stays "to be checked"; Tenth Legion's own step opens it)
        return out
    for a in ans.get("reqs") or []:
        n = a.get("n")
        if n not in texts or not texts[n]:
            continue
        parts = a.get("parts") or []
        asked, shown = (" / ".join(p.get(k) or "" for p in parts) for k in ("asked", "shown"))
        if a.get("verdict") == "differs":
            out[n] = ("open", asked, shown, a.get("why") or "")
        elif a.get("verdict") == "fits" and parts and not LOOKS.search(ref[n]) and all(quoted(p, words, texts[n]) for p in parts):
            out[n] = ("met", asked, shown, "")
        else:
            out[n] = ("claimed", "", "", a.get("why") or "")
    return out


def quoted(part, words, text) -> bool:
    """Both quotes of PART stand where they are said to, and what is shown is content, not a heading."""
    his, shown = ledger.norm(part.get("asked")), ledger.norm(part.get("shown"))
    return len(his) >= 2 and his in ledger.norm(words) and len(shown) >= SHOWN_MIN and shown in ledger.norm(text) \
        and not str(part.get("shown")).lstrip().startswith("#")


def probe_reqs(it, now, force=False) -> bool:
    """Run the probes of IT's requirements; True when any answer changed the record."""
    changed = False
    for r in it["reqs"]:
        if not r.get("probe") or r["state"] == "void" or (r["state"] == "met" and not force):
            continue
        ok, said, ref = probes.run(r["probe"])
        if ok is None:
            continue
        state = "met" if ok else "him" if r["state"] == "him" else "open"
        if state != r["state"] or said != (r.get("proof") or {}).get("result"):
            ledger.set_req(it["id"], r["n"], state, f"probe {r['probe']['kind']}", said, ref, by="probe") if ok else \
                _unmet(it["id"], r["n"], state, r["probe"]["kind"], said, ref)
            changed = True
    act(it["id"], probed=now)
    return changed


def _unmet(mid, n, state, kind, said, ref):
    def go(x):
        for r in x["reqs"]:
            if r["n"] == n:
                r.update(state=state, proof={"at": ledger.now_iso(), "how": f"probe {kind}", "result": said, "ref": ref})
        x["closed"] = None
    ledger.update(mid, go, f"req {n} read: {said}")


def settle(d, it, jobs, ask, now) -> dict:
    """Verify IT against real results; returns the record as it stands afterwards."""
    mid, a = it["id"], acts(it["id"])
    judged = a.get("judged") or []
    ended = [j for j in jobs if j["id"] not in judged and j["status"] not in d.LIVE and j.get("notified")]
    if any(r.get("probe") for r in it["reqs"]) and (ended or now - a.get("probed", 0) >= PROBE_EVERY_S):
        if probe_reqs(it, now):
            it = ledger.load(mid)
    for j in ended:
        todo = [r for r in it["reqs"] if r["state"] in ("open", "claimed", "him") and not r.get("probe")]
        if view.job_state(d, j) in ("done", "him") and todo:
            if not budget(now, "done"):
                break
            try:
                ans = ask(i18n.t("prompts.overseer.judge_system"), judge_request(it, j, todo), SCHEMA)
            except Exception as e:                  # noqa: BLE001 (asked again at the next ticks, then left to Tenth Legion)
                n = a.get("judge_fail", 0) + 1
                act(mid, judge_fail=n, error=f"{ledger.now_iso(now)} {type(e).__name__}"[:120])
                if n < 3:
                    break
                ans = None
                act(mid, unjudged=((a.get("unjudged") or []) + [j["id"]])[-20:])
            if ans:
                apply(it, j, todo, ans, ask, now)
                it = ledger.load(mid)
        judged = (judged + [j["id"]])[-20:]
        act(mid, judged=judged, judge_fail=0)
    return it


def judge_request(it, job, todo) -> str:
    said = "\n".join(f"- {s['at'][5:16]} {s['words']}" for s in it["said"])
    reqs = "\n".join(f"{r['n']}. ({r['state']}) {r['text']}" for r in todo)
    return i18n.t("prompts.overseer.judge_request", title=it["title"], said=said, reqs=reqs, job=job["id"],
                  result=(job.get("result") or "")[:4000], facts=facts(job))


def apply(it, job, todo, ans, ask, now):
    """Write the judge's answers, each only as far as the opened result backs it."""
    by = {r["n"] for r in todo}
    rows = [x for x in ans.get("reqs") or [] if x.get("n") in by and x.get("state") in ledger.STATES]
    looked = review(it, [x for x in rows if x["state"] == "met"], job.get("cwd"), ask, now)
    for x in rows:
        state, asked, shown, why = looked.get(x["n"], (x["state"], "", "", ""))
        ref = x.get("ref") or ""
        if state == "met" and ref.startswith("commit:") and "@" not in ref and job.get("cwd") \
                and Path(job["cwd"]).resolve() != ledger.ROOT.resolve():
            ref += "@" + job["cwd"]
        if state != "met" and not ledger.ref_ok(ref):
            ref = f"job:{job['id']}"
        ledger.set_req(it["id"], x["n"], state, x.get("how") or "", why or x.get("result") or "", ref, job.get("cwd"), asked if state == "met" else "", shown)
    nxt = {"who": ans.get("next_who") or "tenthlegion", "what": ledger._clip(ans.get("next"), 80)}
    ledger.update(it["id"], lambda r: r.update(next=None if nxt["who"] == "none" else nxt))


# ---------------------------------------------------------------- 2. take up

def held(d, job) -> bool:
    """A step of JOB that pending.py holds comes back by itself."""
    return any(job["id"] in [p["job"]] + list(p.get("from_jobs") or []) and p.get("status") in ("open", "resumed")
               for p in d.pending.items(d.STATE, None))


def stuck_job(d, it, jobs):
    """The job of IT that broke off with nobody going on and requirements open, else None."""
    if not any(r["state"] == "open" for r in it["reqs"]) \
            or any(view.job_state(d, j) in ("live", "paused", view.WAIT_EXT) for j in jobs):
        return None
    able = lambda j: j.get("notified") and not j.get("net_held") and not j.get("standing") and not held(d, j)   # noqa: E731
    rows = sorted(jobs, key=lambda j: j.get("finished") or j["created"], reverse=True)
    return next((j for j in rows if view.job_state(d, j) == "broken" and able(j)), None)


def gated(d, it, job) -> bool:
    """Going on would mean a send to the outside or a paused line he did not order in his own words."""
    if d.outward.authorized(job.get("prompt")):
        return False
    return bool(d.outward.gated("\n".join(r["text"] for r in it["reqs"] if r["state"] == "open")))


def push_text(it, job, why, n) -> str:
    said = "\n".join(f"- {s['at'][5:16].replace('T', ' ')} {s['words']}" for s in it["said"][:1] + it["said"][1:][-5:])
    left = "\n".join(f"{i}. {r['text']}" for i, r in enumerate((r for r in it["reqs"] if r["state"] == "open"), 1))
    return i18n.t("prompts.overseer.push", id=it["id"], title=it["title"], why=why, said=said, left=left, n=n,
                  max=planner.PLAIN_MAX, last=ledger._clip((job.get("progress") or "")[-300:], 300))


def take_up(d, it, jobs, now, room) -> bool:
    """A chain that broke off is continued as it was, by rule, PLAIN_MAX times without progress; then planner.py looks
 for another way. True when continued."""
    job, idle = stuck_job(d, it, jobs), planner.idle(it)
    if not job or not room or gated(d, it, job) or len(idle) >= planner.PLAIN_MAX or planner.waiting(it, now):
        return False
    why = d.liveness.KIND_ZH.get((d.liveness.end_reason(job) or ("turn",))[0], "")
    nxt = {"who": "agent", "what": next(r["text"] for r in it["reqs"] if r["state"] == "open")}
    it = planner.record(it, "resume", i18n.t("server.overseer.plain"), "", [r["n"] for r in it["reqs"] if r["state"] == "open"], why, nxt)
    try:                                            # written down first: a crash after follow can never loop
        r = d.follow(job["id"], push_text(it, job, why, len(idle) + 1))
    except d.DispatchError as e:
        ledger.update(it["id"], lambda x: ledger.note(x, f"could not continue {job['id']}: {e}"))
        return False
    planner.mark(it["id"], job=(r.get("continued") or r["job"])["id"])
    return True


def replan(d, it, jobs, ask, now, room) -> tuple:
    """(chat lines, True when an agent was started): the next step of a matter nobody is on (planner.py)."""
    a = acts(it["id"])
    if now < a.get("plan_after", 0) or _round["plans"] >= PLAN_ROUND or not planner.due(d, it, jobs, set(a.get("judged") or []), now):
        return [], False
    if any(held(d, j) for j in jobs) or any(gated(d, it, j) and view.job_state(d, j) in ("broken", "him") for j in jobs):
        return [], False                            # patrol / pending ask him about these
    if len(planner.idle(it)) >= planner.MAX_IDLE:
        return ([(origin_of(it, jobs), planner.give_up(it, now))] if speaking(now) else []), False
    if not room or not (budget(now) or budget(now, "done")):
        return [], False
    act(it["id"], plan_after=now + planner.GAP_S)
    _round["plans"] += 1
    p = planner.plan(d, it, jobs, ask, facts(max(jobs, key=planner.ended)) if jobs else "(none)", now)
    it = ledger.load(it["id"])
    return [], bool(p) and bool(planner.carry_out(d, it, p, jobs, origin_of(it, jobs) or WEB))


# ---------------------------------------------------------------- 3. thaw, 4. nudge

def thaw(d, it, jobs, table, now) -> list:
    """Agents of this matter stopped from outside: resumed when there is room, else told."""
    mid, out = it["id"], []
    a = acts(mid)
    since, done = dict(a.get("ext") or {}), dict(a.get("thaw") or {})
    ext = {j["id"]: j for j in jobs if view.job_state(d, j, table) == view.WAIT_EXT}
    since = {k: v for k, v in since.items() if k in ext}
    for jid, j in ext.items():
        since.setdefault(jid, now)
        if now - since[jid] < EXT_S:
            continue
        if done.get(jid, 0) >= MAX_THAW:
            if not told(mid, "ext:" + jid) and speaking(now):
                tell(mid, "ext:" + jid, now)
                out.append((origin_of(it, jobs), i18n.t("server.overseer.ext", title=it["title"], project=j["project"],
                                                        seq=j.get("seq") or "?", n=MAX_THAW)))
            continue
        if d.governor.severe_why(d.governor.snapshot()):
            continue
        d.governor.resume(d, j, "overseer", table)
        done[jid] = done.get(jid, 0) + 1
        since.pop(jid, None)
        ledger.update(mid, lambda x, jid=jid: ledger.note(x, f"{jid} was stopped from outside, resumed"))
    if (since, done) != (a.get("ext") or {}, a.get("thaw") or {}):
        act(mid, ext=since, thaw=done)
    return out


def nudge(d, it, jobs, now):
    """A live agent whose last word has been "waiting for the tests" for WAIT_S gets one message."""
    mid = it["id"]
    a = acts(mid)
    was, sent = a.get("wait") or {}, a.get("nudged") or []
    wait = {}
    for j in jobs:
        if j["status"] != "running" or d.governor.paused(j) or not WAITING.search((j.get("progress") or "")[-300:]):
            continue
        wait[j["id"]] = was.get(j["id"], now)
        if now - wait[j["id"]] >= WAIT_S and j["id"] not in sent:
            sent = (sent + [j["id"]])[-20:]
            d.follow(j["id"], i18n.t("prompts.overseer.nudge", n=int((now - wait[j["id"]]) // 60)))
            ledger.update(mid, lambda x, j=j: ledger.note(x, f"{j['id']} only waiting for tests, told to go on with the rest"))
    if wait != was or sent != (a.get("nudged") or []):
        act(mid, wait=wait, nudged=sent)


# ---------------------------------------------------------------- 5. Tenth Legion's own step

def own_step(d, it, now, jobs, run=None) -> bool:
    """The plan is Tenth Legion's own step: run Tenth Legion on it, one at a time, OWN_DAY a day, only while this Mac has room and
 he is not engaged. The run writes what it found into the ledger itself (cli.py); True when started."""
    mid, p = it["id"], (it.get("plans") or [{}])[-1]
    if it.get("closed") or p.get("action") != "own" or p.get("ran") or now - p.get("began", 0) < planner.OWN_LOST_S:
        return False
    day, m = ledger.now_iso(now)[:10], ledger.meta().get("own") or {}
    n = m.get("n", 0) if m.get("day") == day else 0
    if n >= share(OWN_DAY, now) or engaged():
        return False
    snap = d.governor.snapshot()
    if d.governor.severe_why(snap) or (d.governor.judge(snap)[0] == "tight" and now - ledger.ts_of(p["at"]) < OWN_TIGHT_S) \
            or not _own.acquire(blocking=False):
        return False
    planner.mark(mid, began=now)
    ledger.edit_meta(lambda x: x.update(own={"day": day, "n": n + 1}))
    nxt = {"what": p["text"]}
    job = jobs[0] if jobs else {}
    step = i18n.t("prompts.overseer.own_step", id=mid, next=nxt.get("what") or "-", detail=view.detail(d, mid)[:5000])

    def go():
        try:
            ans = (run or d.run_duty)({"job": job.get("id"), "project": job.get("project") or "tenthlegion-workspace", "step": step})
            ledger.update(mid, lambda x: ledger.note(x, f"Tenth Legion's own step: {ans.get('outcome')} {ans.get('result') or ''}"))
            planner.mark(mid, ran=ledger.now_iso(), back=ledger._clip(f"{ans.get('outcome')}: {ans.get('result') or ''}", 200))
            if ans.get("outcome") == "needs_him" and job:
                d.pending.ask(d.STATE, job, {"step": ans.get("question") or ans.get("result") or it["title"], "blocked_on": "",
                                             "question": ans.get("question") or "", "options": ans.get("options") or []})
        except Exception as e:                      # noqa: BLE001 (planned again)
            planner.mark(mid, ran=ledger.now_iso(), back=type(e).__name__)
            act(mid, error=f"{ledger.now_iso()} own step {type(e).__name__}"[:120])
        finally:
            _own.release()
            poke()
    threading.Thread(target=go, name=f"overseer-{mid}", daemon=True).start()
    return True


# ---------------------------------------------------------------- 6. tell him

def engaged() -> bool:
    """He is in an interview / a test, or asked for quiet: nothing of Tenth Legion's own starts and no line is sent."""
    import frontgate            # dispatch/, on sys.path once the service or the CLI runs
    import tripjob
    gate = frontgate.status()
    return bool(gate.get("closed") and (gate.get("source") == "words"
                                        or any(tripjob.JOB_RE.search(str(r)) for r in frontgate.cached_rows())))


def speaking(now) -> bool:
    """His waking hours, and not while he is engaged: the line waits for a later round."""
    return SPEAK[0] <= datetime.fromtimestamp(now, localtz.zone()).hour < SPEAK[1] and not engaged()


def reach_him(d, it, jobs, now):
    """A chain that ended on his step while its report never reached a chat: asked once (pending.ask records it, and
 its asks puts the question in the chat)."""
    for j in jobs:
        if view.job_state(d, j) != "him" or (j.get("notified") and j.get("origin")) \
                or now - ledger.ts_of(j.get("finished") or j["created"]) < EXT_S or told(it["id"], "him:" + j["id"]):
            continue
        if not speaking(now):
            return
        tell(it["id"], "him:" + j["id"], now)
        d.pending.ask(d.STATE, dict(j, origin=origin_of(it, jobs) or WEB),
                      {"step": d.waiting_on_him(j), "blocked_on": "", "question": "", "options": []})


def finish(d, it, jobs, now) -> list:
    """Every requirement met: the matter closes by itself, with one line when agents worked on it."""
    if not it.get("closed"):
        if any(r["state"] not in ledger.SETTLED for r in it["reqs"]) \
                or any(view.job_state(d, j) in ("live", "paused", view.WAIT_EXT) for j in jobs):
            return []
        it = ledger.close(it["id"], i18n.t("server.overseer.closed_by", n=len([r for r in it["reqs"] if r["state"] == "met"])))
    key = "done@" + it["closed"]["at"][:16]         # reopened and closed again: said again
    if not it["jobs"] or told(it["id"], key) or not speaking(now):
        return []
    tell(it["id"], key, now)
    return [(origin_of(it, jobs), i18n.t("server.overseer.finished", title=it["title"], n=len(it["reqs"]),
                                         what=i18n.t("server.overseer.brief_join").join(ledger._clip(r["text"], 40) for r in it["reqs"])))]


def late(it, jobs, now) -> list:
    due = ledger.ts_of(it["due"]) if it.get("due") else ledger.ts_of(it["created"]) + LATE_H * 3600
    if now < due or told(it["id"], "late") or not speaking(now) or not it["jobs"] \
            or not any(r["state"] == "open" for r in it["reqs"]):
        return []
    tell(it["id"], "late", now)
    left = [r["text"] for r in it["reqs"] if r["state"] == "open"]
    return [(origin_of(it, jobs), i18n.t("server.overseer.late", title=it["title"], met=len(it["reqs"]) - len(left),
                                         total=len(it["reqs"]), left=left[0], n=len(left)))]


def morning(idx, now) -> list:
    """Once a day, in the morning: the whole ledger in a few lines."""
    t = datetime.fromtimestamp(now, localtz.zone())
    day, last = t.strftime("%Y-%m-%d"), ledger.meta().get("brief") or {}
    if last.get("day") == day or not BRIEF_AT <= t.hour + t.minute / 60 < 12:
        return []
    ledger.edit_meta(lambda m: m.update(brief={"day": day, "at": ledger.now_iso(now)}))
    text = view.brief(idx, last.get("at") or ledger.now_iso(now - 86400))
    return [(WEB, text)] if text else []


# ---------------------------------------------------------------- the round

def owns(d, job) -> bool:
    """Whether the keeper takes JOB up again itself, so patrol.survey leaves it alone; False when the keeper is not
 running, the job belongs to no open matter, or going on needs his word (patrol asks him)."""
    if not enabled() or time.time() - float(ledger.meta().get("tick_at") or 0) > ALIVE_S:
        return False
    roots = view.roots(d, job)
    for it in ledger.items():
        if not it.get("closed") and roots & set(it["jobs"]):
            return any(r["state"] == "open" for r in it["reqs"]) and not gated(d, it, job)
    return False


def tick(d, ask=None, now=None) -> list:
    """One round over the ledger; returns [(origin, chat line)]."""
    if not enabled():
        return []
    now = now or time.time()
    ask = ask or ask_default(d)
    out, over, room = [], [], 0 if engaged() else PUSH_ROUND      # an interview: no new agent on this Mac
    _round["plans"] = 0
    try:
        intake.run(d, ask, now, budget)
    except Exception as e:                          # noqa: BLE001 (placing messages never stops the rest)
        ledger.edit_meta(lambda m: m.update(intake_error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200]))
    table = None
    for it in ledger.items():
        try:
            jobs = view.leaves(d, it)
            if not it.get("closed"):
                if table is None and any(j["status"] in d.LIVE for j in jobs):
                    table = d.governor.process_table(envs=False)
                if not any(j["status"] in d.LIVE for j in jobs) and intake.link(d, it, jobs):
                    it = ledger.load(it["id"])
                    jobs = view.leaves(d, it)
                it = settle(d, it, jobs, ask, now)
                out += thaw(d, it, jobs, table, now)
                nudge(d, it, jobs, now)
                lines, on = [], take_up(d, it, jobs, now, room)
                if not on:
                    lines, on = replan(d, it, jobs, ask, now, room)
                    own_step(d, ledger.load(it["id"]), now, jobs)
                room -= on
                reach_him(d, it, jobs, now)
                out += lines
                over += late(it, jobs, now)
            out += finish(d, it, jobs, now)
        except Exception as e:                      # noqa: BLE001 (one matter never stops the others)
            act(it["id"], error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200])
    for bad in ledger.edit_meta(lambda m: m.pop("damaged", [])) or []:
        out.append((None, i18n.t("server.overseer.restored" if bad["restored"] else "server.overseer.damaged", id=bad["id"])))
    gone = ledger.archive(now)
    ledger.edit_meta(lambda m: (m.update(tick_at=time.time()), [m.get("acts", {}).pop(i, None) for i in gone]) and None)
    if len(over) > 1:                               # several at once are one message
        over = [(over[0][0], "\n".join(t for _, t in over))]
    return [(o or WEB, t) for o, t in out + over + morning(view.index(d, table), now)]
