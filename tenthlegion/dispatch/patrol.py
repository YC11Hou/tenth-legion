# SPDX-License-Identifier: MIT
"""Patrol: every few minutes Tenth Legion looks over all dispatched work by itself, finds where each piece is stuck
and pushes it on, without the user having to ask.

Once, while the user was resting, a private project's online applications stopped on a login check and on "the final
submit is the user's". Later the user had allowed the project to submit by itself and a login check could be solved, yet the
held steps stayed held: pending.py only re-checks when another job ends and only resumes steps an agent may do, and
nobody looked at the whole picture until the user asked why no one was checking all tasks and where they were stuck.
supervise / liveness / pending each watch one moment of one job; this module is the periodic sweep over all of them.

1. Survey (free): every live job waiting on a permission dialog; every job that ended in the last WINDOW_H hours
 without finishing (need_user, given up after the supervisor's rounds, failed, lost past the resume limit), was
 reported and not continued; every open or stuck pending step. Jobs Tenth Legion stopped on purpose are left alone.
2. Judge (one small model call, only for what is new, changed, older than RECHECK_H, or older than the newest ended
 job, since that job may have cleared it): for each item, with the jobs that ended recently and the live ones as
 context, decide push (an agent can get past it now), user, user_and_push (he must do one
 step, the agent can still advance the rest), wait (a live job or a time condition will settle it) or done.
3. Act: push = a pending step is cleared and goes back through pending.py; an ended job's session is continued with a
 message saying where it stopped and to do everything except the step only he can do. At most MAX_PUSH pushes per
 item and MAX_PUSH_ROUND per round; never into a project that has a live job (that job may be on it). What needs
 him is collected into one digest per chat; each thing is put to him once (the user: ask in the
 chat; kept as one reminder by pending.ask since): a digest goes out only with something new and lists only what he was not yet asked.
4. Only what an agent will take up again is held: a held step judged "user" is asked through pending.ask and
 leaves the hold; a job whose step for him was already asked is still patrolled (a tool may make it doable) but is
 not repeated in the digest. Its reminder is made there too (pending rule 7).
5. Backstop for questions to him: every round first runs pending.migrate (a held step that waits
 on the user is asked) and ends by folding every not-yet-asked question (pending.take_asks) into that chat's digest,
 so a step for him that the watcher missed is still asked, once, in the same message as the rest.
6. A standing round (standing.py) that ended unfinished or failed is not continued here: its line starts the next
 round by itself, so a continuation would be a second agent on the same line. A step for him is still asked.
7. Self-do: what is put to him is checked against selfdo.py. A "user" item whose
 todo is a login, a code, a lookup or a test he would run (selfdo.agent_can) is pushed instead; once its pushes are used up the digest
 says the agent could not get past it, never "Qing ni denglu" (please log in). A step that is his (a payment, a signature, a decision)
 goes through pending.ask, which puts it into "Zhongyao Shixiang" (Important Items) (pending rule 7).
8. A job whose liveness resumes ran out (liveness.exhausted) makes the watcher call kick: the round runs at the next
 tick instead of up to EVERY_MIN later, so such a job is judged and pushed on at once.
9. A channel only he can unblock: an item whose step for him is a login that needs his own
 phone or face (blocked.needs_him) goes to blocked.py (told once, a "Zhongyao Shixiang" (Important Items) reminder at once, deleted on
 recovery) instead of a push (rule 7 would loop the agent on it) or the digest.
10. Only his word starts a send or a paused line: a held step
 that is a real outward send or resumes a line he paused, or one waiting for his answer to a question on the same
 matter, is not surveyed (pending.hold_back keeps it until Tenth Legion has decided it, pending rule 24); an ended job whose
 push would make the agent send or resume such a line, without his explicit words in its request
 (outward.authorized), is still pushed but told that the outward part is not sent (Tenth Legion decides it by,
 a dead job's push had become "decide whether to let it actually send outward" in his reminders), never put to him; every push
 text carries the same rule.
11. A wait on someone outside is not patrolled: a held step waiting on a
 reply or an act from HR, a company, a landlord or support (pending.external_wait) is released by pending.migrate at
 the start of every round and never surveyed; an ended job that only waits on such a reply is judged "wait" (SYSTEM),
 never pushed or put to him: the project's own standing line / patrol follows it.
12. Read live before the digest (see blocked.py rule 12): the round's judgement can be 20 minutes
 old, so right before the digest goes out each stuck job's step is read again (live_rows -> livecheck.settled): one
 he or a later agent of its session has meanwhile said is done is dropped; new asks pass pending.take_asks's check.
13. No trip interview put to the user: a "user" item that asks the user to decide an
 interview / test inside a travel window (tripjob.asks) is pushed back to its agent with the rule instead (move it
 to after he is back, else let this session pass without replying, never a permanent give-up); never in the digest.
14. One owner per broken chain: at 10:44 both jobs whose resumes had run out were judged "push"
 and not pushed, because rule 3 leaves a project with a live job alone and tenthlegion-workspace always has one. An ended
 job of an open matter in his ledger is continued by the overseer (overseer/keeper.py), which knows whether anyone
 is on that very matter; the patrol takes it back when the overseer is not running or must not go on without his word.
15. A job left with only his own steps is never pushed (at 01:06 the
 round pushed a phone-bill project, whose bill was checked and whose payment is due 12/31, and it held an urgent place until
 09:13). his_alone keeps it out of the survey (its step is one reminder of pending.py), and "user_and_push" on a job
 that ended on his step only tells him.
State: state/dispatch/patrol/state.json. `dispatch.py patrol [--dry]` runs one round by hand.
Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import blocked
import livecheck
import outward
import selfdo
import tripjob
from blocked import localtz  # the user's local zone (core/localtz.py): what he is shown
from blocked import i18n  # interface language (core/i18n.py) of the chat lines

TZ = localtz.STORE
EVERY_MIN = float(os.environ.get("DISPATCH_PATROL_MIN") or 20)
RECHECK_H = 3          # an unchanged item is judged again this often (rules and tools change meanwhile)
WINDOW_H = 24          # ended jobs older than this are not patrolled
MAX_PUSH = int(os.environ.get("DISPATCH_PATROL_MAX_PUSH") or 2)
MAX_PUSH_ROUND = 4
MAX_JUDGE_DAY = 40     # judge calls per local day (about $0.03 each)
ASK_MIN = 3            # a permission dialog unanswered this long goes into the digest
SENT_KEEP = 300        # digest rows remembered per chat, so nothing is asked twice
ACTIONS = ("push", "user", "user_and_push", "wait", "done")

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "key": {"type": "string"}, "action": {"type": "string", "enum": list(ACTIONS)},
        "why": {"type": "string"}, "message": {"type": "string"}, "todo": {"type": "string"}},
        "required": ["key", "action", "why", "message", "todo"]}}},
    "required": ["items"],
}
SYSTEM = i18n.t("prompts.patrol.system")
SYSTEM += "\n\nThe rule every agent works under: " + selfdo.RULE


def now_ts() -> float:
    return time.time()


def _ts(iso) -> float:
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def enabled() -> bool:
    return os.environ.get("DISPATCH_PATROL", "1") not in ("", "0", "false", "no")


def home(state) -> Path:
    return Path(state) / "patrol"


def load(state) -> dict:
    try:
        st = json.loads((home(state) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("items", {})
    st.setdefault("digest", {})
    st.setdefault("judge", {})
    return st


def save(state, st):
    p = home(state) / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def kick(state):
    """Make the next watcher tick run a round now (a job whose resumes ran out must not wait EVERY_MIN)."""
    st = load(state)
    st["last_run"] = 0
    save(state, st)


def due(state, now=None) -> bool:
    return enabled() and (now or now_ts()) - load(state).get("last_run", 0) >= EVERY_MIN * 60


def _one(s, n=300) -> str:
    return " ".join(str(s or "").split())[:n]


def _deliberate(job) -> bool:
    """Stopped on purpose (abort / restart leave no liveness `lost` tag): not ours to push."""
    return job["status"] == "aborted" and not (job.get("liveness") or {}).get("lost")


def _line(d, job):
    """The standing line a job is a round of (its `standing` mark, standing.py), or None."""
    return (job or {}).get("standing")


def overseen(d, job) -> bool:
    """Rule 14; any trouble in the overseer leaves the job with the patrol."""
    try:
        from overseer import keeper
        return keeper.owns(d, job)
    except Exception:                                # noqa: BLE001
        return False


def survey(d, now=None) -> list:
    """Every stuck piece of dispatched work: [{key, kind, job, project, seq, origin, request, stopped, blocked, who, fp}]."""
    now = now or now_ts()
    out, held = [], set()
    jobs = d.all_jobs()
    for j in jobs:
        ask = j.get("ask") if j["status"] in d.LIVE else None
        if ask and now - float(ask.get("at") or now) >= ASK_MIN * 60:
            out.append({"key": f"ask:{j['id']}:{int(float(ask.get('at') or 0))}", "kind": "ask", "job": j["id"],
                        "project": j["project"], "seq": j.get("seq"), "origin": j.get("origin"),
                        "request": _one(j.get("prompt"), 200), "stopped": i18n.t("server.patrol.stopped_ask"),
                        "blocked": _one(f"{ask.get('tool') or ''} {ask.get('detail') or ''}", 200), "who": "user",
                        "fp": "ask"})
    for it in d.pending.items(d.STATE, None):        # a job whose leftovers pending.py took is followed through them
        if it.get("status") not in ("reminded", "asked"):
            held.update([it["job"]] + list(it.get("from_jobs") or []))
    for it in d.pending.items(d.STATE, ("open", "stuck")):
        if it.get("who") == "user" or d.pending.waits_on_him(it):    # never held: migrate asks him
            continue
        if d.pending.gated(it) or it.get("waits_answer"):            # rule 10: his word / his answer first
            continue
        if d.pending.external_wait(it):                              # rule 11: the project's own line follows it
            continue
        if d.pending.notyet_of(it["job"]):                           # pending rule 25: not started, his schedule starts it
            continue
        out.append({"key": "pending:" + it["id"], "kind": "pending", "item": it["id"], "job": it["job"],
                    "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin"),
                    "request": "", "stopped": it["step"], "blocked": it.get("blocked_on") or "", "who": it["who"],
                    "fp": f"{it['status']}|{it['who']}|{it.get('blocked_on') or ''}"})
    for j in jobs:
        if j["status"] not in d.ENDED or not j.get("notified") or j["id"] in held or _deliberate(j):
            continue
        if now - _ts(j.get("finished") or j["created"]) > WINDOW_H * 3600 or d.continued_to(j):
            continue
        lv, sup = j.get("liveness") or {}, j.get("supervise") or {}
        if lv.get("lost") == "quota" and d.quota_closed(j, now):
            continue
        if lv.get("resumed_as") or j.get("net_held") or lv.get("lost") == "account":     # net_held: the network backlog resumes it (core.backlog); account: account_tick
            continue
        if sup.get("verdict") == "need_user" and his_alone(d, j):      # rule 15
            continue
        rounds = sup.get("rounds") or []
        need = (rounds[-1].get("need") if rounds else "") or ""
        if sup.get("verdict") == "need_user":
            stopped, who = i18n.t("server.patrol.stopped_user"), "user"
        elif j["status"] == "done" and sup.get("verdict") in ("unfinished", "continue"):
            stopped, who = i18n.t("server.patrol.stopped_unfinished"), "agent"
            need = i18n.t("prompts.patrol.sep").join(rounds[-1].get("missing") or []) if rounds else ""
        elif j["status"] in ("failed", "aborted"):
            stopped, who = i18n.t("server.patrol.stopped_failed" if j["status"] == "failed" else "server.patrol.stopped_aborted"), "agent"
        else:
            continue
        if who == "agent" and (_line(d, j) or overseen(d, j)):     # a standing round: its line's next round goes on by
            continue                                               # itself (standing.py); rule 14: the overseer has it
        out.append({"key": "job:" + j["id"], "kind": "job", "job": j["id"], "project": j["project"],
                    "seq": j.get("seq"), "origin": j.get("origin"), "request": _one(j.get("prompt"), 600),
                    "stopped": stopped, "blocked": _one(need or (j.get("result") or "")[-300:], 300), "who": who,
                    "fp": f"{j['status']}|{sup.get('verdict')}", "prompt": j.get("prompt") or ""})
    return out


def his_alone(d, j) -> bool:
    """Rule 15: whether all that job J left is his to do; it is (or already was) put to him with its reminder."""
    left = [x for x in d.pending.leftovers(j) if x["who"] != "done"]
    if not left or any(x["who"] not in ("user", "block") or selfdo.CAPTCHA.search(x["step"]) for x in left):
        return False
    d.pending.capture(d.STATE, j)               # nothing when the watcher took it: every record is deduplicated
    return True


def stale(st, c, newest_end, now) -> bool:
    """Whether item C has to be judged (again)."""
    rec = st["items"].get(c["key"])
    if rec and rec.get("action") == "done" and rec.get("fp") == c["fp"]:
        return False
    return (not rec or rec.get("fp") != c["fp"] or now - rec.get("at", 0) >= RECHECK_H * 3600
            or newest_end > rec.get("at", 0))


def context(d, now, exclude=()) -> str:
    """Jobs that ended in the last 12 h and the live ones: what may have cleared a blocker or be on it already."""
    ended, live = [], []
    for j in d.all_jobs():
        if j["status"] in d.LIVE:
            live.append(i18n.t("prompts.patrol.live", project=j['project'], seq=j.get('seq') or '?', id=j['id'], _one=_one(j.get('prompt'), 200)))
        elif j["id"] not in exclude and now - _ts(j.get("finished") or j["created"]) <= 12 * 3600 and len(ended) < 15:
            ended.append(i18n.t("prompts.patrol.ended", project=j['project'], id=j['id'], status=j['status'], finished=(j.get('finished') or '')[11:16], _one=_one(j.get('prompt'), 250), _one2=_one((j.get('result') or '')[-500:], 500)))
    return (i18n.t("prompts.patrol.ended_head") + ("\n".join(ended) or i18n.t("prompts.patrol.none")) + i18n.t("prompts.patrol.live_head")
            + ("\n".join(live) or i18n.t("prompts.patrol.none")))


def request(d, cands, now) -> str:
    rows = "\n".join(i18n.t("prompts.patrol.row", v1=c['key'], kind=c['kind'], project=c['project'], job=c['job'], request=c['request'] or i18n.t("prompts.patrol.see_held"), stopped=c['stopped'], blocked=c['blocked'] or i18n.t("prompts.patrol.nothing"), v8=i18n.t("prompts.patrol.only_him") if c['who'] == 'user' else 'agent') for c in cands)
    when = datetime.fromtimestamp(now, TZ).strftime("%Y-%m-%d %H:%M")
    return i18n.t("prompts.patrol.request", when=when, rows=rows, context=context(d, now, {c['job'] for c in cands}))


def push_text(c, ans, n) -> str:
    skip = (i18n.t("prompts.patrol.skip", todo=ans['todo']) if ans.get("todo") else
            i18n.t("prompts.patrol.skip_default"))
    return (i18n.t("prompts.patrol.push", stopped=c['stopped'], blocked=c['blocked'] or i18n.t("prompts.patrol.nothing"), why=ans.get('why') or '', message=ans.get('message') or '', skip=skip, n=n, MAX_PUSH=MAX_PUSH))


def _label(c) -> str:
    return i18n.t("server.patrol.label", project=c['project'], seq=c.get('seq') or '?')


def tick(d, judge=None, force=False, dry=False, now=None) -> list:
    """One patrol round. Returns [(origin, chat line)]; DRY judges and prints nothing, acts on nothing, saves nothing."""
    now = now or now_ts()
    st = load(d.STATE)
    if not force and not due(d.STATE, now):
        return []
    st["last_run"] = now
    out = [] if dry else d.pending.migrate(d.STATE)
    cands = survey(d, now)
    keys = {c["key"] for c in cands}
    st["items"] = {k: v for k, v in st["items"].items() if k in keys}
    newest_end = max((_ts(j.get("finished")) for j in d.all_jobs() if j["status"] in d.ENDED), default=0)
    todo = [c for c in cands if c["kind"] != "ask" and stale(st, c, newest_end, now)]
    day = datetime.fromtimestamp(now, TZ).strftime("%Y-%m-%d")
    if st["judge"].get("day") != day:
        st["judge"] = {"day": day, "n": 0, "cost": 0.0}
    if todo and st["judge"]["n"] < MAX_JUDGE_DAY:
        try:
            ans = d.supervise._ask(judge or d.supervise.judge_bin(d.claude_bin()), SYSTEM, request(d, todo, now), SCHEMA)
            st["judge"]["n"] += 1
            st["judge"]["cost"] = round(st["judge"]["cost"] + float(ans.get("cost") or 0), 4)
            by = {a.get("key"): a for a in ans.get("items") or [] if a.get("action") in ACTIONS}
            for c in todo:
                a = by.get(c["key"])
                if a:
                    rec = st["items"].get(c["key"]) or {"pushes": 0}
                    rec.update(fp=c["fp"], at=now, action=a["action"], why=_one(a.get("why"), 200),
                               message=_one(a.get("message"), 400), todo=_one(a.get("todo"), 200))
                    st["items"][c["key"]] = rec
        except Exception as e:                       # noqa: BLE001 (judged again next round)
            st["error"] = f"{datetime.fromtimestamp(now, TZ):%H:%M} {e!r}"[:300]
    if dry:
        show = lambda r: i18n.t("server.patrol.show", action=r.get('action', '?'), why=r.get('why', '')) + (i18n.t("server.patrol.show_todo", todo=r['todo']) if r.get("todo") else "")
        return [(None, i18n.t("server.patrol.item", v1=c['key'], _label=_label(c), stopped=c['stopped'][:60])
                       + (i18n.t("server.patrol.ask") if c["kind"] == "ask" else show(st["items"].get(c["key"]) or {})))
                for c in cands]
    users, pushed = [], 0
    busy = {j["project"] for j in d.all_jobs() if j["status"] in d.LIVE and not _line(d, j)}   # rounds never block a push
    asked = {r["job"] for r in d.pending.ask_records(d.STATE)} | {r["job"] for r in d.pending.reminders(d.STATE)
                                                                  if r.get("status") in ("made", "failed")}
    for c in cands:
        rec = st["items"].get(c["key"]) or {}
        act = "user" if c["kind"] == "ask" else rec.get("action")
        if act in ("user", "user_and_push") and c["kind"] != "ask" \
                and blocked.needs_him(i18n.t("server.patrol.join_dot", todo=rec.get('todo') or '', blocked=c['blocked'] or c['stopped'])):   # rule 9
            blocked.report_step(d.STATE, {"id": c["job"], "project": c["project"], "origin": c.get("origin")},
                                {"step": rec.get("todo") or "", "blocked_on": c["blocked"] or c["stopped"]})
            if c["kind"] == "pending":
                it = d.pending.load(d.STATE, c["item"])
                it.update(status="dropped", closed=d.now_iso(), closed_by="blocked")
                d.pending.save(d.STATE, it)
            act = None
        if act == "user_and_push" and c["who"] == "user":            # rule 15: it ended on his step, nobody pushes it
            act = "user"
        if act in ("user", "user_and_push") and c["kind"] != "ask" and rec.get("todo") \
                and selfdo.agent_can({"step": rec["todo"]}):         # rule 7: a login / code / lookup is the agent's
            act = rec["action"] = "push"
            rec["message"] = _one(i18n.t("prompts.patrol.not_his", message=rec.get('message') or '', todo=rec['todo'], RULE=selfdo.RULE[:60]), 400)
            rec["selfdo"], rec["todo"] = rec["todo"], ""
        trip = tripjob.asks(f"{rec.get('todo') or ''}\n{c['blocked'] or c['stopped']}") \
            if act in ("user", "user_and_push") and c["kind"] != "ask" else []
        if trip:                                     # rule 13: a trip interview is not the user's decision
            act = rec["action"] = "push"
            rec["message"] = _one(i18n.t("prompts.patrol.trip", trip=trip[0], RULE=tripjob.RULE), 400)
            rec["todo"] = ""
        if act in ("push", "user_and_push") and c["kind"] == "job" and not outward.authorized(c.get("prompt")):
            what = i18n.t("server.patrol.join").join(outward.gated(i18n.t("server.patrol.join3", stopped=c['stopped'], blocked=c['blocked'], message=rec.get('message') or '')))
            hold = i18n.t("prompts.patrol.outward_hold", what=what) if what else ""
            if hold and hold not in (rec.get("message") or ""):     # rule 10: Tenth Legion decides, pushed without the send
                rec["outward_held"] = what
                rec["message"] = f"{_one(rec.get('message'), 400)} {hold}"
        if act in ("push", "user_and_push"):
            if rec.get("pushes", 0) >= MAX_PUSH:
                act, base = "user", rec.get("todo") or rec.get("selfdo") or i18n.t("server.patrol.decide",
                                                                                     step=c['blocked'] or c['stopped'])
                if i18n.t("server.patrol.pushed_marker") not in base:
                    base = (i18n.t("server.patrol.fyi_agent", step=base, n=MAX_PUSH)
                            if selfdo.agent_can({"step": base}) else i18n.t("server.patrol.still_stuck", step=base, n=MAX_PUSH))
                rec["todo"] = base
            elif c["project"] in busy or pushed >= MAX_PUSH_ROUND:
                act = "user" if act == "user_and_push" else None     # pushed in a later round
            else:
                line = act_push(d, c, rec)
                if line:
                    pushed += 1
                    out.append((c.get("origin"), line))
                act = "user" if act == "user_and_push" else None
        elif act == "done" and c["kind"] == "pending":
            it = d.pending.load(d.STATE, c["item"])
            it.update(status="done", closed=d.now_iso(), closed_by="patrol", closed_why=rec.get("why") or "")
            d.pending.save(d.STATE, it)
            out.append((c.get("origin"), i18n.t("server.patrol.done", label=_label(c), step=c['stopped'], why=rec.get('why'))))
        if act == "user" and c["kind"] == "pending":
            line = ask_held(d, c, rec)
            if line:
                out.append((c.get("origin"), line))
            act = None
        elif act == "user" and c["kind"] == "job" and c["job"] in asked:
            act = None                               # its step for him was already asked
        if act == "user":
            todo_text = rec.get("todo") or (i18n.t("server.patrol.answer_ask", what=c['blocked']) if c["kind"] == "ask"
                                            else c["blocked"] or c["stopped"])
            if c["kind"] == "job" and i18n.t("server.patrol.pushed_marker") not in todo_text:
                line = remind_job_step(d, c, todo_text)  # rule 7: one reminder of his, sent with take_asks below
                if line.startswith(d.pending.TRUST_MARK):
                    out.append((c.get("origin"), line))
                continue
            users.append((c, todo_text))
    if pushed and any(c["kind"] == "pending" for c in cands):
        out += d.pending_tick([], ask=False)         # cleared steps go back through pending.py right away
    out += digest(d.pending, st, live_rows(d, users), now, d.pending.take_asks(d.STATE))
    save(d.STATE, st)
    return out


def live_rows(d, users) -> list:
    """Rule 12: the digest rows still on him, read live right before the digest goes out (a stuck job's step he or a
 later agent of its session has meanwhile said is done is dropped; livecheck.settled)."""
    jobs = {j["id"]: j for j in d.all_jobs()} if users else {}
    keep = []
    for c, t in users:
        j = jobs.get(c["job"]) or {}
        since = _ts(j.get("finished") or j.get("created"))
        if c["kind"] == "job" and since and livecheck.settled(d.STATE, f"{t} {c.get('blocked') or ''}", since,
                                                              j.get("session") or "", chat=blocked.CHAT_FILE,
                                                              others=[o for x, o in users if x is not c]):
            continue
        keep.append((c, t))
    return keep


def remind_job_step(d, c, todo_text) -> str:
    """A step of his that an ended job stopped on: pending.ask makes it a reminder (pending rule 7)."""
    try:
        job = d.read_job(c["job"])
    except (OSError, ValueError, KeyError, d.DispatchError):
        job = {"id": c["job"], "project": c["project"], "seq": c.get("seq"), "origin": c.get("origin")}
    return d.pending.ask(d.STATE, job, {"step": todo_text, "blocked_on": c.get("blocked") or "", "question": "",
                                        "options": []})


def ask_held(d, c, rec) -> str:
    """A held step judged his alone: asked in the chat instead of held; the question goes out in this round's
 digest (pending.take_asks). One Tenth Legion takes over instead leaves the hold as Tenth Legion's: its line is returned."""
    it = d.pending.load(d.STATE, c["item"])
    try:
        job = d.read_job(c["job"])
    except (OSError, ValueError, KeyError):
        job = {"id": c["job"], "project": c["project"], "seq": c.get("seq"), "origin": c.get("origin")}
    line = d.pending.ask(d.STATE, job, {"step": it["step"], "blocked_on": rec.get("todo") or it.get("blocked_on") or "",
                                        "question": it.get("question") or "", "options": it.get("options") or []})
    if line.startswith(d.pending.TRUST_MARK):
        it.update(status="dropped", who="tenthlegion", closed=d.now_iso(), closed_by="", closed_why=line)
        d.pending.save(d.STATE, it)
        return line
    it.update(status="asked", who="user", closed=d.now_iso(), closed_by="patrol", closed_why=rec.get("why") or "")
    d.pending.save(d.STATE, it)
    return ""


def act_push(d, c, rec) -> str:
    """Push item C on; returns the chat line, or '' when nothing could be pushed."""
    n = rec.get("pushes", 0) + 1
    if n > MAX_PUSH or (rec.get("action") != "user_and_push" and d.pending.still_blocked(rec.get("why"))):
        return ""
    if c["kind"] == "pending":
        it = d.pending.load(d.STATE, c["item"])
        if (it["status"] not in ("open", "stuck") or it.get("closed") or it.get("depends_on")
                or it.get("tries", 0) >= d.pending.MAX_TRIES
                or (it.get("blocked_on") and not d.pending.clearance(rec.get("why")))
                or d.pending.retired(it, d)):
            return ""
        it.update(status="open", who="agent", cleared_from=it.get("blocked_on") or c["stopped"], blocked_on="",
                  cleared_by=i18n.t("server.patrol.cleared_by"), cleared_why=i18n.t("prompts.patrol.sep").join(x for x in (rec.get("why"), rec.get("message")) if x))
        d.pending.save(d.STATE, it)
        rec["pushes"] = n
        return i18n.t("server.patrol.handed_back", label=_label(c), step=c['stopped'], why=rec.get('why'))
    try:
        job = d.read_job(c["job"])
        if (job["status"] not in d.ENDED or d.continued_to(job) or _deliberate(job)
                or d.pending.retired({"job": job["id"]}, d)):
            return ""
        r = d.follow(c["job"], push_text(c, rec, n))
    except d.DispatchError as e:
        rec["pushes"] = MAX_PUSH
        return i18n.t("server.patrol.no_session", label=_label(c), step=c['stopped'], error=e)
    nxt = r.get("continued") or r["job"]
    rec["pushes"] = n
    how = (i18n.t("server.patrol.how_user") if rec.get("action") == "user_and_push"
           else i18n.t("server.patrol.how_agent", why=rec.get('why')))
    return i18n.t("server.patrol.pushed", label=_label(c), step=c['stopped'], how=how, job=nxt['id'], n=n, max=MAX_PUSH)


def digest(pm, st, users, now, asks=()) -> list:
    """One message per chat with what only the user can do that he was not yet asked, plus every new question for him
 (records ASKS of the pending module PM); nothing is put to him twice, and a chat with nothing new gets nothing."""
    groups = {}
    for c, todo_text in users:
        o = c.get("origin") or {}
        groups.setdefault((o.get("channel"), o.get("chat_id")), ([], []))[0].append((c, todo_text))
    for gk, rs in pm.by_chat(list(asks)).items():
        groups.setdefault(gk, ([], []))[1].extend(rs)
    out, sent = [], st["digest"]
    for (ch, chat), (rows, recs) in groups.items():
        prev = sent.get(f"{ch}|{chat}") or {}
        seen = set(prev.get("keys") or []) | set(prev.get("texts") or [])
        rows = [(c, t) for c, t in rows if c["key"] not in seen and pm.norm(t) not in seen]
        if not rows and not recs:
            continue
        origin = {"channel": ch, "chat_id": chat} if ch else None
        if rows:
            when = datetime.fromtimestamp(now, localtz.zone()).strftime("%H:%M")
            lines = [i18n.t("server.patrol.digest_head", at=when, n=len(rows) + len(recs))]
            lines += [i18n.t("server.patrol.digest_row", i=i, label=_label(c), todo=t)
                      + (i18n.t("server.patrol.stuck_on", what=c['blocked']) if c["blocked"] and c["blocked"] not in t else "")
                      for i, (c, t) in enumerate(rows, 1)]
            lines += pm.numbered([pm.ask_lines(r) for r in recs], len(rows) + 1)
            out.append((origin, "\n".join(lines)))
        else:
            out.append((origin, pm.ask_text(recs)))
        sent[f"{ch}|{chat}"] = {"keys": ((prev.get("keys") or []) + [c["key"] for c, _ in rows])[-SENT_KEEP:],
                                "texts": ((prev.get("texts") or []) + [pm.norm(t) for _, t in rows])[-SENT_KEEP:], "at": now}
    return out

