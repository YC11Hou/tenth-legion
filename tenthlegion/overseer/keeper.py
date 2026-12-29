# SPDX-License-Identifier: MIT
"""What AI Legion does about the ledger without being asked: verify, take up again, unfreeze, remind, report.

tick(d) is run by the service's overseer-keeper thread (core/ops.py) when poked (a message came in, a job ended) and
every few minutes as a backstop. Rules decide; a model is asked only to place new messages (intake.py) and to compare
the result of a finished job with his requirements (judge). For every open matter:

1. settle: a probe decides its requirement; the result of a job that came back, also one that broke off, is compared
 with each open requirement once; a result that landed or changed without any job ending is read again (reread);
 what stands as waiting for him although his words decide it goes on, with his words as proof (decide). What the report proves to exist is only "produced, to be checked"; code then opens the cited file / commit / page and a
 second look compares it with how he asked for it (review), his words and the result both quoted and checked.
 A question answered in the chat before or after placement is crossed off from the answer itself (answered), and "send
 nothing" from the record of outward sends (nothing_sent): neither waits for an own step.
2. take up: a chain that broke off is continued (dispatch.follow) with his own words and what is missing. Whether
 other matters have agents in the same project does not matter: that rule of patrol.tick kept both jobs judged
 "push" at from being pushed.
 Everything else nobody is on, above all a dispatch just handed back with requirements unmet, is planned again
 (planner.py): the next step is decided, written into the matter and given to someone.
3. thaw: stopped from outside (SIGSTOP without a governor record) for EXT_S -> resumed once this Mac has room; stopped
 again after MAX_THAW times -> he is told, no tug of war.
4. nudge: a live agent that only waits for the test lane for WAIT_S is told once to go on with the rest meanwhile.
5. own step: the plan is AI Legion's own work (verify a claim, look something up): AI Legion itself is run on it in its
 workspace (dispatch.run_duty, the channel pending.py uses for its duties), never an agent overseeing for it.
 Checking what is produced has its own daily number, outside the hourly share, and no held step stops it (verify).
6. tell him only when a matter is really finished, late, stuck beyond AI Legion, or his step never reached him; in
 SPEAK hours; each once. The 8:30 brief is written after every unsettled matter was read back, within READBACK_S.
7. not started (ledger.notyet, `cli.py next ID notyet`): his own future plan, not stuck (M0180, the user): never continued, planned, reminded or counted late, its `next` never rewritten (ledger.update); it wakes
 (wake) on his new words on it, a row of his Timeline naming it once that row has come (today's ◐, a ○ whose slot or
 work day has begun), or its --until, and is then planned once.
 A report that comes back once everything is settled, the matter closed or not, is compared the same way
 (view.late_back, recheck): a gap it shows opens the matter again, else the matter stays as it was.
8. checks AI Legion owes (urge): a result waiting for AI Legion's check longer than view.VERIFY_LATE_S counts as backlog in
 every count and is taken first in the round, its own check step without the tight-Mac wait; noted once in the matter.
9. standing still (standstill.py): nobody on a matter, or its agent suspended for no reason that stands, for half an hour ->
 the main session is woken on it; one of AI Legion's own improvements that still stands afterwards goes to the back of the
 line (inner_turn). Once an hour what matters wait for is held against what came back elsewhere.
10. a next step the facts have overtaken (its commit is live, he said he did his part) is rewritten in the same round
 (outdated.py), and one improvement at a time goes on while memory is short (inner_wide, stand_aside).
Sends to the outside and paused lines are never started here: those stay with patrol.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from core import examtime, i18n, localtz, outlet, tokens

from . import arrivals, intake, ledger, outdated, planner, probes, promises, standstill, view

EVERY_S = float(os.environ.get("OVERSEER_EVERY_S") or 300)
PUSH_ROUND, PLAN_ROUND = 2, 2        # agents started, next steps decided per round
EXT_S, MAX_THAW = 600, 2
OWN_TIGHT_S, OWN_DAY = 1800, 60      # 24 a day let one more start every 80 min once behind: 14 checks waited 1 to 6 h (12/16)
CHECK_WIDE = 3                  # read-only checks at once while the Mac has room; one while tight (none)
INTERVIEW_S = 90 * 60           # quiet his words asked for an interview pauses checks this long at most
WAIT_S = 40 * 60
PROBE_EVERY_S = 6 * 3600
LATE_H = 24
SHORT, REQ_SAID = 3, 60         # a finished matter names its requirements itself only when they are this few and this short
SPEAK = (8, 23)
WEB = {"channel": "web", "chat_id": "web"}      # a line with no chat of its own goes to the main conversation
BRIEF_AT = 8.5                  # his local clock
JUDGE_DAY, INTAKE_DAY = 96, 60   # model calls a day: comparing and planning; placing his words, never short of the others
CHECK_DAY = 40                  # AI Legion's own steps that only check what is produced: outside OWN_DAY's hourly share
READ_DAY, READ_ROUND = 160, 6   # opening results and comparing them: calls a day (not by the hour) and per round
READ_BATCH, READ_CHARS = 6, 40000        # results opened in one call
REREAD_S = 900                  # a result that keeps changing is read again after this, then twice, four times... as long
READBACK_S, READBACK_CALLS, READBACK_LEAD_H = 480, 30, 0.14      # before the brief: every unsettled matter, at most this long
DONE_DAY = 80                   # comparing a job that came back and the next step after it (two waited 33 min)
ALIVE_S = 30 * 60               # no tick for this long: patrol takes its jobs back (owns)
POKE = threading.Event()
MISS_ROUND = 2                  # unanswered calls after which a round asks no more; one, while the model gave no answer last time
_round = {"plans": 0, "charged": "", "mid": "", "late": set()}
TL_EVERY_S, TL_TIMEOUT_S = 600, 30      # his plan rows: read at most this often, while some matter has not started
# its Notes reader and osascript under it run as batch work, below his foreground
BATCH_QOS = ["/usr/sbin/taskpolicy", "-c", "utility", "/usr/bin/nice", "-n", "10"] if os.path.exists("/usr/sbin/taskpolicy") else []
TIMELINE = ledger.ROOT / "skills" / "timeline"
_plan = {"at": 0.0, "want": "", "hits": {}}


class Slots:
    """AI Legion's own steps running now: a step that works one at a time, read-only checks beside it by the room."""

    def __init__(self):
        self._lock, self.n = threading.Lock(), {"own": 0, "check": 0}

    def locked(self) -> bool:
        return sum(self.n.values()) > 0

    def take(self, kind, width) -> bool:
        with self._lock:
            if self.n[kind] >= width:
                return False
            self.n[kind] += 1
            return True

    def give(self, kind):
        with self._lock:
            self.n[kind] = max(0, self.n[kind] - 1)


_own = Slots()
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
    "how": {"type": "string"}, "result": {"type": "string"}, "ref": {"type": "string"}, "quote": {"type": "string"},
    "report": {"type": "string"}}, "required": ["n", "state", "how", "result", "ref", "report"]}},
    "next_who": {"type": "string", "enum": ["tenthlegion", "agent", "him", "none"]}, "next": {"type": "string"}},
    "required": ["reqs", "next_who", "next"]}
DECIDE = {"type": "object", "properties": {"reqs": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "decided": {"type": "boolean"}, "state": {"type": "string", "enum": ["void", "open"]},
    "quote": {"type": "string"}, "what": {"type": "string"}}, "required": ["n", "decided", "state", "quote", "what"]}}}, "required": ["reqs"]}
QUOTE_MIN, WORDS_DAYS, WORDS_CHARS = 5, 3, 6000
ANSWERS = {"type": "object", "properties": {"reqs": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "kind": {"type": "string", "enum": ["answer", "no_send", "work"]}, "answered": {"type": "boolean"},
    "asked": {"type": "string"}, "reply": {"type": "string"}, "shown": {"type": "string"}},
    "required": ["n", "kind", "answered", "asked", "reply", "shown"]}}}, "required": ["reqs"]}
TURN_S = 24 * 3600              # in line this long: first come first served from then on; a place held this long is given up between two steps
WATCH_EVERY_S = 6 * 3600        # a watched requirement with a check of its own is read again
INNER_WIDE = 2                  # AI Legion's own improvements worked on at once; one while memory is short
WIDE_AFTER_S = 1800             # memory must not have been short for this long before a second one is taken up again
RESULT_S = 3600                 # an agent that only waits for a result keeps its improvement's place this long
ANSWER_ROUND = 12               # matters whose new replies are compared in one round
ANSWER_S, ANSWER_N, ANSWER_ROWS, ANSWER_CHARS, ANSWER_MIN = 7200, 8, 40, 2500, 4      # replies read after each message of his
TESTS = re.compile(r"(^|/)(tests?|fixtures|snapshots?)/|\.(lock|svg|png|jpe?g|pdf)$|(^|/)i18n/|\.md$")
DIFF_MIN = 1500


def poke():
    POKE.set()


def enabled() -> bool:
    return os.environ.get("TENTHLEGION_OVERSEER", "1") not in ("", "0", "false", "no")


def share(cap, now) -> float:
    """How much of a day's CAP may be used by NOW: a quarter at midnight, all of it by the end of the day, so a night
 round never leaves the day with nothing (the calls were gone and his later words stayed unplaced)."""
    t = datetime.fromtimestamp(now, localtz.STORE)
    return cap * (0.25 + 0.75 * (t.hour * 60 + t.minute) / 1440)


def budget(now, kind="judge", free=False) -> bool:
    """Take one model call from today's allowance for KIND: "judge", "intake", "done" or "read". FREE: only counted, never
 refused (comparing a job that came back with his words: 12/21 the day's calls were gone by and 13 results
 waited over 2 h to be checked)."""
    day, cap = ledger.now_iso(now)[:10], share(JUDGE_DAY, now) if kind == "judge" else {"done": DONE_DAY, "read": READ_DAY}.get(kind, INTAKE_DAY)

    def go(m):
        j = m.get(kind) or {}
        if j.get("day") != day:
            j = {"day": day, "n": 0}
        ok = free or j["n"] < cap
        m[kind] = {"day": day, "n": j["n"] + ok}
        _round["charged"] = kind if ok else ""
        return ok
    return ledger.edit_meta(go)


class Down(RuntimeError):
    """The model gave no answer earlier in this round; nothing was asked."""


def reached(ask, now):
    """ASK for one round. A model that answers nothing (the quota is used up, every call times out) costs a round at most
 MISS_ROUND calls, and no allowance; a matter whose call failed goes to the back of the next rounds, so one request that
 never gets an answer holds up nobody (12/17 drill: after three hours of silence six results were never compared)."""
    left = [1 if (ledger.meta().get("model") or {}).get("fails") else MISS_ROUND]

    def missed(real):
        kind = _round["charged"]

        def go(m):
            if kind and (m.get(kind) or {}).get("n"):
                m[kind]["n"] -= 1
            if real:
                m["model"] = dict(m.get("model") or {}, fails=(m.get("model") or {}).get("fails", 0) + 1, at=now)
                if _round["mid"]:
                    m.setdefault("acts", {}).setdefault(_round["mid"], {})["miss"] = now
        ledger.edit_meta(go)

    def go(*a):
        if left[0] <= 0:
            missed(False)
            raise Down("no answer from the model this round")
        try:
            ans = ask(*a)
        except Exception:
            left[0] -= 1
            missed(True)
            raise
        left[0] = MISS_ROUND
        ledger.edit_meta(lambda m: m.update(model={"fails": 0, "ok": now}))
        return ans
    go.spent = lambda: left[0] <= 0
    return go


def acts(mid) -> dict:
    return dict((ledger.peek().get("acts") or {}).get(mid) or {})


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
        out.append(f"AI Legion service: running version {svc.get('head')}, started {svc.get('started')}")
    return "\n\n".join(out)


def ask_default(d):
    """Placing and comparing go to the small judge model; deciding the next step to the strongest one."""
    return lambda system, request, schema: d.supervise._ask(d.supervise.judge_bin(d.claude_bin()), system, request, schema, source="overseer",
                                                            **({"model": "opus"} if schema is planner.PLAN else {}))


def commit_text(h, cwd) -> str:
    """Commit H as its message and its changes, program files before tests and data, each file with its share of the
 room: the list of 300 files of one commit hid its code and four requirements stayed unchecked."""
    git = lambda *a: subprocess.run(["git", "-C", cwd, "show", "-m", "--first-parent", *a, h], capture_output=True, text=True,        # noqa: E731
                                    errors="replace", timeout=30).stdout
    text = git("-s", "--format=%s%n%b").strip()[:OPEN_MAX // 3]
    parts = [p for p in re.split(r"(?m)^(?=diff --git )", git("-p", "--format=")) if p.strip()]
    name = lambda p: p.split("\n", 1)[0].rpartition(" b/")[2]        # noqa: E731
    parts.sort(key=lambda p: bool(TESTS.search(name(p))))
    each = max(DIFF_MIN, (OPEN_MAX - len(text)) // max(1, len(parts)))
    for i, p in enumerate(parts):
        if len(text) + min(len(p), each) > OPEN_MAX - 200:
            return f"{text}\n\n({len(parts) - i} more files: {', '.join(name(x) for x in parts[i:])})"[:OPEN_MAX]
        text += "\n\n" + (p if len(p) <= each else p[:each - 8] + "\n(cut)")
    return text


def open_result(ref, cwd) -> str:
    """The text of what REF points at (a file, a log from its end, a commit's change, a page); '' when there is nothing
 to read as text."""
    kind, _, what = (ref or "").partition(":")
    try:
        if kind == "file" and ledger.ref_ok(ref):
            p = Path(os.path.expanduser(what))
            if p.suffix in (".jsonl", ".log") and p.is_file():
                return probes.tail(p, OPEN_MAX * 4)[-OPEN_MAX:]
            raw = p.read_bytes()[:OPEN_MAX * 4] if p.is_file() else b""
            return "" if b"\0" in raw else raw.decode("utf-8", "replace")[:OPEN_MAX]
        if kind == "commit" and ledger.ref_ok(ref, cwd):
            h, _, repo = what.partition("@")
            return commit_text(h, os.path.expanduser(repo) or cwd or str(ledger.ROOT))
        if kind == "url":
            return probes.page_text(what)[:OPEN_MAX]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def review(it, rows, cwd, ask, now, opened=None) -> dict:
    """{n: (state, his words, what is shown, why)} for the requirements a report claims met: the results are opened and
 compared with how he asked for them; both quotes must really stand there, else it stays "produced, to be checked".
 OPENED collects the requirements that really were looked at."""
    texts = {x["n"]: open_result(x.get("ref"), cwd) for x in rows}
    out = {x["n"]: ("claimed", "", "", "") for x in rows}
    todo = [x for x in rows if texts[x["n"]].strip()]
    if not todo or not budget(now, "read"):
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
    except Exception:                               # noqa: BLE001 (it stays "to be checked"; AI Legion's own step opens it)
        return out
    for a in ans.get("reqs") or []:
        n = a.get("n")
        if n not in texts or not texts[n]:
            continue
        if opened is not None:
            opened.add(n)
        parts = a.get("parts") or []
        asked, shown = (" / ".join(p.get(k) or "" for p in parts) for k in ("asked", "shown"))
        if a.get("verdict") == "differs":
            out[n] = ("open", asked, shown, a.get("why") or "")
        elif a.get("verdict") == "fits" and parts and all(quoted(p, words, texts[n]) for p in parts):
            out[n] = ("claimed" if LOOKS.search(ref[n]) else "met", asked, shown, "")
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
        if intake.chat_requirement(r) or not probes.usable(r.get("probe")) or r["state"] in ("void", "watch") or (r["state"] == "met" and not force):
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
    judged, over = a.get("judged") or [], {j["id"] for j in view.late_back(d, it, jobs)}
    ended = [j for j in sorted(jobs, key=planner.ended) if j["status"] not in d.LIVE and j.get("notified")
             and (j["id"] in over if it.get("closed") else j["id"] not in judged or view.uncompared(d, j, a))]
    if it.get("closed") and not ended:
        return it
    keep = max(20, len(jobs) + 5)                   # a shorter list forgets one of many chains each round and asks again (M0102, 12/23)
    if any(probes.usable(r.get("probe")) for r in it["reqs"]) and (ended or now - a.get("probed", 0) >= PROBE_EVERY_S):
        if probe_reqs(it, now, force=bool(over)):
            it = ledger.load(mid)
    for j in ended:
        met = [r for r in it["reqs"] if j["id"] in over and view.after_met(r, j) and not probes.usable(r.get("probe"))]
        todo = [r for r in it["reqs"] if r["state"] in ("open", "claimed", "him") and not probes.usable(r.get("probe"))] + met
        if todo and (view.job_state(d, j) in ("done", "him") or view.uncompared(d, j, a)):
            if getattr(ask, "spent", bool)():       # nobody answers this round: the facts are not read for nothing
                break
            if met and a.get("judge_fail", 0) >= 3 and now - (a.get("miss") or 0) < OWN_TIGHT_S:      # no own step takes it: asked again, but seldom
                break
            budget(now, "done", free=True)          # a result is compared whatever is left of the day: each job once
            try:
                ans = ask(i18n.t("prompts.overseer.judge_system"), judge_request(it, j, todo), SCHEMA)
            except Exception as e:                  # noqa: BLE001 (asked again at the next ticks; left to AI Legion only when others do get answers)
                n, since = a.get("judge_fail", 0) + (not isinstance(e, Down)), a.get("judge_since") or now
                act(mid, judge_fail=n, judge_since=since, error=f"{ledger.now_iso(now)} {type(e).__name__}"[:120])
                if met or n < 3 or (ledger.meta().get("model") or {}).get("ok", 0) <= since:
                    break
                ans = None
                act(mid, unjudged=((a.get("unjudged") or []) + [j["id"]])[-keep:])
            if ans:
                if j["id"] in (a.get("unjudged") or []):    # judged now: no longer counted as an unread return
                    a = dict(a, unjudged=[x for x in a["unjudged"] if x != j["id"]])
                    act(mid, unjudged=a["unjudged"])
                try:
                    if len(todo) > len(met):
                        apply(it, j, [r for r in todo if r not in met], ans, ask, now)
                    if met:
                        recheck(it, j, met, ans, ask, now)
                except Exception as e:              # noqa: BLE001 (an answer that cannot be written is asked once, never every round)
                    act(mid, error=f"{ledger.now_iso(now)} judge answer {type(e).__name__}"[:120])
                it = ledger.load(mid)
        judged = ([x for x in judged if x != j["id"]] + [j["id"]])[-keep:]
        a = dict(a, judged=judged, compared=([x for x in a.get("compared") or [] if x != j["id"]] + [j["id"]])[-keep:])
        act(mid, judged=judged, compared=a["compared"], judge_fail=0, judge_since=0)
    return it


def judge_request(it, job, todo) -> str:
    said = "\n".join(f"- {s['at'][5:16]} {s['words']}" for s in it["said"])
    reqs = "\n".join(f"{r['n']}. ({r['state']}) {ledger.asks(r)}" for r in todo)
    return i18n.t("prompts.overseer.judge_request", title=it["title"], said=said, reqs=reqs, job=job["id"],
                  result=(job.get("result") or "")[:4000], facts=facts(job)) \
        + (i18n.t("prompts.overseer.judge_settled") if any(r["state"] == "met" for r in todo) else "")


def apply(it, job, todo, ans, ask, now):
    """Write the judge's answers, each only as far as the opened result backs it. A requirement the report says nothing
 about keeps its state and proof (one job on another subject became the proof of 53)."""
    if job["id"] in ledger.barred(ledger.load(it["id"])):       # taken off while the model was reading
        return
    by, seen, words = {r["n"]: r for r in todo}, set(), his_words(it, now)
    rows = [x for x in ans.get("reqs") or [] if x.get("n") in by and x.get("state") in ledger.STATES]
    rows = [x for x in rows if (x["state"] != "void" or said_so(x.get("quote"), words)) and not older(by[x["n"]], job, x["state"])]
    looked = review(it, [x for x in rows if x["state"] == "met"], job.get("cwd"), ask, now, seen)
    wrote = False
    for x in rows:
        state, asked, shown, why = looked.get(x["n"], (x["state"], "", "", ""))
        ref = x.get("ref") or ""
        if ref.startswith("commit:") and "@" not in ref and job.get("cwd") \
                and Path(job["cwd"]).resolve() != ledger.ROOT.resolve():
            ref += "@" + job["cwd"]
        if state != "met" and not (ref.startswith(("commit:", "file:", "url:", "msg:")) and ledger.ref_ok(ref, job.get("cwd"))):
            ref = own_proof(it, job, by[x["n"]], state, x)
            if ref is None:
                continue
        wrote = True
        ledger.set_req(it["id"], x["n"], state, x.get("how") or "", why or x.get("result") or "", ref, job.get("cwd"), asked if state == "met" else "", shown)
        if x["n"] in seen:
            remember(it["id"], x["n"], evidence(ref, job.get("cwd")), now)
    if not wrote and not (ans.get("next_who") == "him" and (job.get("supervise") or {}).get("verdict") == "need_user"):
        return                                      # nothing new; a job that ended on his step still names it
    nxt = {"who": ans.get("next_who") or "tenthlegion", "what": ledger._clip(ans.get("next"), 80)}
    ledger.update(it["id"], lambda r: None if ledger.notyet(r) else r.update(next=None if nxt["who"] == "none" else nxt))


def recheck(it, job, met, ans, ask, now):
    """JOB came back after MET were settled. Only a gap that can be looked up opens the matter again: the report says so
 in words that stand in it, or the opened result differs from what he asked and shows it. Anything else is noted."""
    if job["id"] in ledger.barred(ledger.load(it["id"])):
        return
    by, cwd, gaps, loose = {r["n"]: r for r in met}, job.get("cwd"), {}, ""
    rows = [x for x in ans.get("reqs") or [] if x.get("n") in by and x.get("state") in ("met", "claimed", "open", "him")]
    looked = review(it, [x for x in rows if x["state"] in ("met", "claimed")], cwd, ask, now)
    for x in rows:
        ref, said = f"job:{job['id']}", ledger.norm(x.get("report"))
        if x["state"] in ("open", "him"):
            state, what = x["state"], x.get("result") or ""
            shown = len(said) >= ANSWER_MIN and said in ledger.norm(job.get("result"))
        else:
            state, _, seen, what = looked[x["n"]]
            if state != "open":
                continue
            ref, text, parts = x.get("ref") or ref, ledger.norm(open_result(x.get("ref"), cwd)), [ledger.norm(p) for p in seen.split(" / ")]
            shown = all(len(p) >= ANSWER_MIN and p in text for p in parts)
        if shown:
            gaps[x["n"]] = (state, {"at": ledger.now_iso(), "how": ledger._clip(x.get("how"), 120), "result": ledger._clip(what, 160), "ref": ref})
        else:
            loose = loose or what
    if not gaps:
        ledger.update(it["id"], lambda r: ledger.note(r, f"{job['id']} came back after it was settled, compared: still holds" + (f"; not shown in the report: {loose}" if loose else "")))
        return
    first = next(iter(gaps.values()))
    who = "him" if any(s == "him" for s, _ in gaps.values()) else ans.get("next_who")
    nxt = {"who": who if who in ("agent", "him") else "tenthlegion", "what": ledger._clip(ans.get("next") or first[1]["result"], 80)}

    def go(r):
        for q in r["reqs"]:
            if q["n"] in gaps:
                q.update(state=gaps[q["n"]][0], proof=gaps[q["n"]][1])
        r.update(closed=None, next=nxt)
    ledger.update(it["id"], go, f"reopened: {job['id']} came back after it was settled, req {', '.join(map(str, gaps))}: {first[1]['result']}")


def own_proof(it, job, req, state, x):
    """What REQ rests on when answer X names nothing that can be opened: JOB's report where it speaks of it (X's quote
 stands there), for a void one his words; None = nothing new, its proof stays."""
    if state == "void":
        return next((f"msg:{s['msg']}" for s in it["said"] if s["msg"] and said_so(x.get("quote"), s["words"])), "")
    if not (len(ledger.norm(x.get("report"))) >= ANSWER_MIN and ledger.norm(x["report"]) in ledger.norm(job.get("result"))):
        return None
    had = (req.get("proof") or {}).get("ref") or ""
    return None if state == req["state"] and had and not had.startswith("job:") else f"job:{job['id']}"


def older(req, job, state) -> bool:
    """JOB ended before REQ was last looked at: it may add something, never take back what was seen since."""
    at = (req.get("proof") or {}).get("at") or ""
    return state in ("open", "him") and req["state"] != "open" and at > planner.ended(job)


# ---------------------------------------------------------------- 1b. read again what changed

def evidence(ref, cwd, deep=False) -> str:
    """What REF looks like now, as a short mark that changes when it does; '' when there is nothing to read. A page is
 fetched only when DEEP."""
    kind, _, what = (ref or "").partition(":")
    try:
        if kind == "file" and what:
            s = Path(os.path.expanduser(what)).stat()
            return f"{s.st_mtime_ns}:{s.st_size}"
        if kind == "commit" and ledger.ref_ok(ref, cwd):
            return what
        if kind == "url" and deep:
            text = probes.page_text(what)
            return hashlib.sha1(text.encode()).hexdigest() if text else ""
    except OSError:
        pass
    return ""


def remember(mid, n, mark, now):
    """Note that requirement N was read when its evidence looked like MARK."""
    was = dict(acts(mid).get("read") or {})
    old = was.get(str(n)) or {}
    again = old.get("tries", 0) + 1 if old and now - old.get("at", 0) < PROBE_EVERY_S else 0
    act(mid, read=dict(was, **{str(n): {"sig": mark, "at": now, "tries": again}}))


def lane(now, full=False) -> dict:
    """How much of one round may go into reading results: FULL before the morning brief, when everything is read back."""
    return {"full": full, "calls": READBACK_CALLS if full else READ_ROUND, "end": time.monotonic() + READBACK_S, "unread": [], "answers": ANSWER_ROUND}


def stale(it, cwd, now, ln) -> list:
    """The unsettled requirements of IT whose evidence was never opened or changed since; no model, only local reads
 (a page at most every PROBE_EVERY_S, or before the brief)."""
    was, out, marks = acts(it["id"]).get("read") or {}, [], {}
    for r in it["reqs"]:
        if r["state"] in ledger.SETTLED or probes.usable(r.get("probe")) or not r.get("proof"):
            continue
        ref, old = r["proof"].get("ref") or "", was.get(str(r["n"])) or {}
        if ref not in marks:
            marks[ref] = evidence(ref, cwd, ref.startswith("url:") and (ln["full"] or now - old.get("at", 0) >= PROBE_EVERY_S))
        mark = marks[ref]
        if not mark or mark == old.get("sig"):
            continue
        if old and not ln["full"] and not probes.implied(r) and now - old["at"] < min(REREAD_S * 2 ** old.get("tries", 0), PROBE_EVERY_S):
            continue
        if not old and r["state"] != "claimed" and not (ref.startswith("file:") and int(mark.split(":")[0]) / 1e9 > ledger.ts_of(r["proof"]["at"]) + 1):
            remember(it["id"], r["n"], mark, 0)         # read when it was judged: the starting point, its first change is read at once
            continue
        out.append((r, ref, mark))
    return out


def reread(it, jobs, ask, now, ln) -> dict:
    """Results that landed or changed without a job ending are read again in the next round: a push record by code, the
 rest opened and compared with his words. Nothing changed costs no call. Returns the record as it stands afterwards."""
    mid, cwd, left = it["id"], jobs[0].get("cwd") if jobs else None, []
    for r, ref, mark in stale(it, cwd, now, ln):
        p = probes.implied(r)
        ok, said, at = probes.run(p) if p else (None, "", "")
        if ok:
            ledger.set_req(mid, r["n"], "met", f"probe {p['kind']}", said, at, by="probe")
        if ok is not None or (LOOKS.search(ref) and r["state"] == "claimed"):
            remember(mid, r["n"], mark, now)            # decided by code, or only eyes can settle it: AI Legion's own step
        else:
            left.append((r, ref, mark))
    while left:
        batch, left = left[:READ_BATCH], left[READ_BATCH:]
        while len(batch) > 1 and sum(len(open_result(x, cwd)) for x in {b[1] for b in batch}) > READ_CHARS:
            left.insert(0, batch.pop())
        if ln["calls"] <= 0 or time.monotonic() > ln["end"]:
            ln["unread"].append(mid)
            break
        ln["calls"] -= 1
        seen = set()
        got = review(it, [{"n": r["n"], "ref": ref} for r, ref, _ in batch], cwd, ask, now, seen)
        if not seen and any(open_result(ref, cwd).strip() for _, ref, _ in batch):
            ln["unread"].append(mid)                    # the model is down or the day's calls are gone: the rest waits too
            ln["calls"] = 0
            break
        for r, ref, mark in batch:
            state, asked, shown, why = got[r["n"]]
            if state == "met" or (r["state"] == "claimed" and state == "open") or (r["state"] == "open" and state == "claimed" and shown):
                ledger.set_req(mid, r["n"], state, i18n.t("server.overseer.reread"), why or shown, ref, cwd, asked if state == "met" else "", shown)
            remember(mid, r["n"], mark, now)
    return ledger.load(mid)


# ---------------------------------------------------------------- 1c. what his words decide already

def his_words(it, now) -> str:
    """His words on this matter, and what he said on any other in the last days: a rule given there holds here too."""
    since = ledger.now_iso(now - WORDS_DAYS * 86400)
    rows = sorted((s["at"], s["words"]) for x in ledger.items() if x["id"] != it["id"] for s in x["said"] if s["at"] >= since)
    return "\n".join([f"- {s['words']}" for s in it["said"]] + ["", "\n".join(f"- {w}" for _, w in rows)[-WORDS_CHARS:]]).strip()


def said_so(quote, words) -> bool:
    return len(ledger.norm(quote)) >= QUOTE_MIN and ledger.norm(quote) in ledger.norm(words)


def own_code(d, it) -> dict:
    """Whether a fix of our own code goes live never stands as waiting for him."""
    nxt = it.get("next") or {}
    jobs = view.leaves(d, it) if nxt.get("who") == "him" or any(r["state"] == "him" for r in it["reqs"]) else []
    job = next((j for j in jobs if j["project"] in d.pending.OWN_PROJECTS), None)
    if not job or d.pending.asked_back(job) or d.pending.reads_first(job):
        return it
    his = [(r, f"{r['text']}\n{(r.get('proof') or {}).get('result') or ''}") for r in it["reqs"] if r["state"] == "him"]
    for r, t in his:
        if d.pending.main_review(job, {"step": t}):
            p = r.get("proof") or {}
            ledger.set_req(it["id"], r["n"], "open", i18n.t("server.overseer.by_words"), p.get("result") or "", p.get("ref") or "")
    if nxt.get("who") == "him":
        d.pending.main_review(job, {"step": nxt.get("what") or ""})
    return ledger.load(it["id"])


def own_choice(d, it) -> dict:
    """He left this matter's choices to AI Legion (ledger.trusted): what stands as waiting for him to choose is AI Legion's, by
 rule and without a call. A payment, a face check, a signature or a fact only he knows stays his (M0004,)."""
    it = own_code(d, it)
    said = ledger.trusted(it)
    if not said:
        return it
    waits = lambda t: any(d.pending.WAITS_CHOICE.search(c) and d.pending.choice({"step": c}) for c in re.split(i18n.heard("patterns.overseer.clause"), t or ""))       # noqa: E731
    nxt, plan, hit = it.get("next") or {}, (it.get("plans") or [{}])[-1], False
    for r in it["reqs"]:
        if r["state"] == "him" and waits(f"{(r.get('proof') or {}).get('result') or ''}\n{r['text']}"):
            p, hit = r.get("proof") or {}, True
            ledger.set_req(it["id"], r["n"], "open", i18n.t("server.overseer.by_words"), p.get("result") or f"\u300c{said[:80]}\u300d", p.get("ref") or "")
    if nxt.get("who") == "him" and plan.get("action") != "told" and (hit or waits(nxt.get("what"))):
        ledger.update(it["id"], lambda x: x.update(next=dict(nxt, who="tenthlegion")), f"his to choose no more: {said}")
        hit = True
    return ledger.load(it["id"]) if hit else it


def decide(d, it, ask, now, ln) -> dict:
    """What stands as waiting for him although his words settle it goes on without him. Each answer must quote him, and
 code looks the quote up. A payment, a face check, a signature or a send to the outside is never put to the model; the
 same question is asked once for the same words."""
    it = own_choice(d, it)
    nxt, plan = it.get("next") or {}, (it.get("plans") or [{}])[-1]
    rows = [(r["n"], r["text"]) for r in it["reqs"] if r["state"] == "him"]
    if not rows and nxt.get("who") == "him" and plan.get("action") != "told":
        rows = [(0, nxt.get("what") or "")]
    rows = [(n, t) for n, t in rows if t and not d.selfdo.personal({"step": t}) and not planner.outward(d, t)]
    key = hashlib.sha1(repr((rows, len(it["said"]))).encode()).hexdigest()[:12]
    if not rows or acts(it["id"]).get("decided") == key or ln["calls"] <= 0 or not budget(now, "read"):
        return it
    words = his_words(it, now)
    ln["calls"] -= 1
    try:
        ans = ask(i18n.t("prompts.overseer.decide_system"), i18n.t("prompts.overseer.decide_request", title=it["title"], said=words,
                                                                   items="\n".join(f"{n}. {t}" for n, t in rows)), DECIDE)
    except Exception:                               # noqa: BLE001 (asked again next round)
        return it
    act(it["id"], decided=key)
    for a in ans.get("reqs") or []:
        if not a.get("decided") or a.get("n") not in [n for n, _ in rows] or not said_so(a.get("quote"), words):
            continue
        what = ledger._clip(a.get("what"), 80)
        if a["n"]:
            ledger.set_req(it["id"], a["n"], a["state"], i18n.t("server.overseer.by_words"), f"\u300c{ledger._clip(a['quote'], 80)}\u300d {what}")
        if nxt.get("who") == "him":
            ledger.update(it["id"], lambda x, what=what: x.update(next={"who": "tenthlegion", "what": what or nxt.get("what")}), "his words decide it")
    return ledger.load(it["id"])


# ---------------------------------------------------------------- 1d. what was answered in the chat

def replies(it, rows) -> list:
    """What followed his messages on IT in the same conversation: up to ANSWER_N replies after each, within ANSWER_S."""
    conv, out = {r["id"]: r.get("conv") for r in rows}, {}
    for s in [s for s in it["said"] if s["msg"] in conv]:
        at, n = ledger.ts_of(s["at"]), 0
        for r in rows:
            if not at < ledger.ts_of(r["ts"]) <= at + ANSWER_S or r.get("conv") != conv[s["msg"]]:
                continue
            n += r["role"] == "tenthlegion"
            if n > ANSWER_N:
                break
            out[r["id"]] = r
    return sorted(out.values(), key=lambda r: r["ts"])[-ANSWER_ROWS:]


def answered(d, it, jobs, ask, now, ln) -> dict:
    """Cross off what AI Legion has answered in the chat, in the round after the answer and without an own step: at four answered matters waited 45 min for one, the day's share of them being used up. The model only points at
 the reply; code checks that it came after his words and after the last look, and that both quotes stand there."""
    mid, left = it["id"], [r for r in it["reqs"] if r["state"] in ("open", "claimed") and intake.chat_requirement(r)]
    if not left:
        return it
    if "talk" not in ln:
        ln["talk"] = [r for r in intake.messages(ledger.now_iso(now - WORDS_DAYS * 86400)) if not r["text"].startswith(intake.NOISE)]
    rows = replies(it, ln["talk"])
    if "sources" not in ln:
        ln["sources"] = {r["id"]: r for r in ln["talk"] if intake.his(r)}
    back = {r["id"]: r for r in rows if r["role"] == "tenthlegion"}
    key = hashlib.sha1(repr((sorted(back), len(it["said"]), len(it["reqs"]))).encode()).hexdigest()[:12]
    if back and acts(mid).get("answers") != key and ln["answers"] > 0 and budget(now, "read"):
        ln["answers"] -= 1
        at = lambda t: t[5:19].replace("T", " ")        # noqa: E731
        talk = "\n\n".join(f"[{'reply ' + r['id'] if r['id'] in back else 'HIM'}] {at(r['ts'])}\n{r['text'][:ANSWER_CHARS]}" for r in rows)
        try:
            ans = ask(i18n.t("prompts.overseer.answers_system"), i18n.t(
                "prompts.overseer.answers_request", title=it["title"], said="\n".join(f"- {at(s['at'])} {s['words']}" for s in it["said"]),
                reqs="\n".join(f"{r['n']}. {r['text']}" for r in left), talk=talk), ANSWERS)
        except Exception:                           # noqa: BLE001 (asked again next round)
            return it
        by, bans = {r["n"]: r for r in left}, {}
        for a in ans.get("reqs") or []:
            r, row = by.get(a.get("n")), back.get(a.get("reply"))
            his, shown = ledger.norm(a.get("asked")), ledger.norm(a.get("shown"))
            source = next((s for s in reversed(it["said"]) if len(his) >= 2 and his in ledger.norm(s["words"])), None)
            asked = source and source["at"]
            if not r or not asked:
                continue
            if a.get("kind") == "no_send":
                bans[str(r["n"])] = a["asked"]
            elif a.get("kind") == "answer" and a.get("answered") and row and row["ts"] > max(asked, (r.get("proof") or {}).get("at") or "") \
                    and len(shown) >= ANSWER_MIN and shown in ledger.norm(row["text"]) \
                    and intake.supports_answer(ln["sources"].get(source["msg"]), row, source["words"], r["text"]):
                named = promises.only_time(row["id"], a["shown"])
                if named:                           # a time is not the thing: met when the piece is in the chat
                    promises.bind(mid, r["n"], named, a["asked"])
                    ledger.set_req(mid, r["n"], "open", i18n.t("server.promise.only_time"), a["shown"], f"msg:{row['id']}", asked=a["asked"], shown=a["shown"])
                    continue
                ledger.set_req(mid, r["n"], "met", i18n.t("server.overseer.answered"), a["shown"], f"msg:{row['id']}",
                               asked=a["asked"], shown=a["shown"], by="chat")
        act(mid, answers=key, bans=bans)
        it = ledger.load(mid)
    return nothing_sent(d, it, jobs, now)


def nothing_sent(d, it, jobs, now) -> dict:
    """"Send nothing" is met once everything else is settled, nobody works on the matter and the record of outward sends
 (dispatch/sendguard.py) shows none since his first words. That record keeps WINDOW_S, so it is read every round; a
 gap or any send leaves the requirement to AI Legion's own step."""
    import sendguard            # dispatch/, on sys.path once the service or the CLI runs
    a = acts(it["id"])
    bans = a.get("bans") or {}
    if not bans:
        return it
    start = min(ledger.ts_of(s["at"]) for s in it["said"])
    log, upto = ledger.read_json(sendguard.state_path()), a.get("unsent_to") or start
    if not isinstance(log, dict) or now - upto >= sendguard.WINDOW_S - EVERY_S or any(s["at"] >= upto for s in log.get("sends") or []):
        act(it["id"], bans={})
        return it
    act(it["id"], unsent_to=now)
    left = [r for r in it["reqs"] if r["state"] not in ledger.SETTLED]
    if any(str(r["n"]) not in bans for r in left) or any(view.job_state(d, j) in ("live", "paused", view.WAIT_EXT) for j in jobs):
        return it
    said = i18n.t("server.overseer.unsent", at=ledger.now_iso(start)[11:16], to=ledger.now_iso(now)[11:16])
    for r in left:
        ledger.set_req(it["id"], r["n"], "met", i18n.t("server.overseer.sendlog"), said, "cmd:python3 tenthlegion/dispatch/sendguard.py list",
                       asked=bans[str(r["n"])], shown=said, by="sendlog")
    return ledger.load(it["id"])


# ---------------------------------------------------------------- 2. take up

def held(d, job) -> bool:
    """A step of JOB that pending.py holds comes back by itself (rule 29 there: not one that nothing will clear)."""
    return bool(view.holds(d, [job]))


def stuck_job(d, it, jobs):
    """The job of IT that broke off with nobody going on and requirements open, else None."""
    if not any(r["state"] == "open" for r in it["reqs"]) \
            or any(view.job_state(d, j) in ("live", "paused", view.WAIT_EXT) for j in jobs):
        return None
    able = lambda j: j.get("notified") and not j.get("net_held") and not j.get("standing") and not held(d, j)   # noqa: E731
    rows = sorted(jobs, key=lambda j: j.get("finished") or j["created"], reverse=True)
    if not rows or view.job_state(d, rows[0]) != "broken" or not able(rows[0]):
        return None
    # The plain retry runs before the planner and can outlive the held step.
    if d.pending.archived(rows[0]["project"]):
        return None
    return rows[0]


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


def own_work(d, it, jobs) -> bool:
    """AI Legion started this matter by itself, on its own code. One that holds his words is his, whatever code it touches
 (12/17: 11 of the 16 open matters were his and on this code; a fast week would have held them all)."""
    return not it.get("said") and bool(jobs) and all(Path(j.get("cwd") or "/") == d.WORKSPACE for j in jobs)


def take_up(d, it, jobs, now, room) -> bool:
    """A chain that broke off is continued as it was, by rule, PLAIN_MAX times without progress; then planner.py looks
 for another way. True when continued."""
    job, idle = stuck_job(d, it, jobs), planner.idle(it)
    if job and any(view.uncompared(d, j, acts(it["id"])) for j in jobs):
        return False
    if job and (job.get("liveness") or {}).get("lost") == "account":    # dispatch.account_tick resumes it
        return False
    if not job or not room or gated(d, it, job) or len(idle) >= planner.PLAIN_MAX or planner.waiting(it, now, jobs):
        return False
    why = d.liveness.KIND_ZH.get((d.liveness.end_reason(job) or ("turn",))[0], "")
    nxt = {"who": "agent", "what": next(r["text"] for r in it["reqs"] if r["state"] == "open")}
    it = planner.record(it, "resume", i18n.t("server.overseer.plain"), "", [r["n"] for r in it["reqs"] if r["state"] == "open"], why, nxt)
    try:                                            # written down first: a crash after follow can never loop
        r = d.follow(job["id"], push_text(it, job, why, len(idle) + 1))
    except d.DispatchError as e:
        planner.mark(it["id"], failed=ledger._clip(e, 80))
        ledger.update(it["id"], lambda x: ledger.note(x, f"could not continue {job['id']}: {e}"))
        return False
    planner.mark(it["id"], job=(r.get("continued") or r["job"])["id"])
    return True


def refused_steps(d, jobs, now) -> str:
    """The steps of JOBS the agent fence refused, as a prohibition for the planner and for AI Legion's own run."""
    rows = [x for x in d.pending.lapsed(d.STATE, [j["id"] for j in jobs], now) if d.pending.fenced(x)]
    return "".join(i18n.t("prompts.overseer.fenced_step", step=x["step"], why=x.get("blocked_on")) for x in rows)


def replan(d, it, jobs, ask, now, room) -> tuple:
    """(chat lines, True when an agent was started): the next step of a matter nobody is on (planner.py)."""
    a = acts(it["id"])
    if any(view.uncompared(d, j, a) for j in jobs):
        return [], False
    if it.get("ask") and intake.settle_ask(it):     # a question in passing, answered meanwhile: over
        return [], False
    if verify(d, it, jobs, a, now):
        return [], False
    if now < a.get("plan_after", 0) or _round["plans"] >= PLAN_ROUND or not planner.due(d, it, jobs, set(a.get("judged") or []), now):
        return [], False
    if any(held(d, j) for j in jobs) or any(gated(d, it, j) and view.job_state(d, j) in ("broken", "him") for j in jobs):
        return [], False                            # patrol / pending ask him about these
    last = (it.get("plans") or [{}])[-1]
    step = planner.undone(last)
    if step and last["words"] >= len(it["said"]):   # not given out last time: the same step again, no new plan asked for
        if not room:
            return [], False
        _round["plans"] += 1
        return [], bool(planner.carry_out(d, it, dict(step, tries=last.get("tries")), jobs, origin_of(it, jobs) or WEB))
    looked = planner.review(last)
    if looked and (not last.get("ran") or (it.get("next") or {}).get("who") == "him"):
        return [], False                            # own_step runs the review; one that ended on his step is his
    if len(planner.idle(it)) >= planner.MAX_IDLE and not looked:
        if last["action"] == "told":
            left = [r for r in it["reqs"] if r["state"] in ("open", "claimed")]
            step = i18n.t("server.overseer.reassess", left=(it.get("next") or {}).get("what") or left[0]["text"])
            planner.record(it, "own", view.label("verify"), step, [r["n"] for r in left],
                           nxt={"who": "tenthlegion", "what": step}, reassessment=True, at=ledger.now_iso(now))
            return [], False
        again = any(p.get("reassessment") for p in planner.idle(it))      # the same standstill after its review: noted, said once
        line = (origin_of(it, jobs), planner.give_up(it, now))
        return ([line] if speaking(now) and not again else []), False
    if not looked and planner.backoff(d, it, jobs, now):            # two agents in a row moved nothing: the third waits, it is not dropped
        return [], False
    if not room or not (budget(now) or budget(now, "done")):
        return [], False
    act(it["id"], plan_after=now + planner.GAP_S)
    _round["plans"] += 1
    lapsed = d.pending.lapsed(d.STATE, [j["id"] for j in jobs], now)
    free = [x for x in lapsed if not d.pending.fenced(x)]
    left = "".join(f"\nStep left over, nobody took it up: {x['step']} (it said: {x.get('blocked_on')})" for x in free) + refused_steps(d, jobs, now)
    if looked:                                      # the review's own words, not the line cut to 80 characters
        left += i18n.t("prompts.overseer.reviewed", next=(it.get("next") or {}).get("what") or "-", back=last.get("back") or "-")
    p = planner.plan(d, it, jobs, ask, (facts(max(jobs, key=planner.ended)) if jobs else "(none)") + left, now)
    if p.get("action") in ("resume", "dispatch", "own"):
        d.pending.hand_on(d.STATE, free, f"overseer {it['id']}")
    it = ledger.load(it["id"])
    if it.get("closed"):
        return [], False
    return [], bool(p) and bool(planner.carry_out(d, it, p, jobs, origin_of(it, jobs) or WEB))


def verify(d, it, jobs, a, now) -> bool:
    """Only produced results are left: the next step is AI Legion opening them, written down by rule. A held step of a job or
 a question to him keeps nobody from looking. Once; a check that settled nothing is planned like everything else."""
    left = [r["n"] for r in it["reqs"] if r["state"] == "claimed"]
    asked = (it.get("plans") or [{}])[-1].get("action") == "him"
    if not left or any(r["state"] == "open" for r in it["reqs"]) or any(not planner.moved(it, p) for p in (it.get("plans") or [])[-3:] if p["action"] == "own") \
            or any(j["status"] in d.LIVE or not j.get("notified") or view.uncompared(d, j, a) for j in jobs) or (not asked and planner.waiting(it, now, jobs)):
        return False
    nxt = it.get("next") or {}
    planner.record(it, "own", i18n.t("server.overseer.check_method"), i18n.t("server.overseer.check_text", reqs=", ".join(map(str, left))), left,
                   nxt=nxt if nxt.get("who") == "him" else {"who": "tenthlegion", "what": i18n.t("server.overseer.check_method")})
    return True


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
        if d.pending.archived(j["project"]) or d.governor.severe_why(d.governor.snapshot()):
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
            if d.pending.archived(j["project"]):
                continue
            d.follow(j["id"], i18n.t("prompts.overseer.nudge", n=int((now - wait[j["id"]]) // 60)))
            ledger.update(mid, lambda x, j=j: ledger.note(x, f"{j['id']} only waiting for tests, told to go on with the rest"))
    if wait != was or sent != (a.get("nudged") or []):
        act(mid, wait=wait, nudged=sent)


# ---------------------------------------------------------------- 5. AI Legion's own step

def own_since(it) -> str:
    """When IT's own step that still has to start was planned: one runs at a time, so the one waiting longest goes first."""
    p = (it.get("plans") or [{}])[-1]
    return p["at"] if p.get("action") == "own" and not p.get("ran") and not it.get("closed") else "9"


def own_step(d, it, now, jobs, run=None, checks_only=False) -> bool:
    """The plan is AI Legion's own step: a step that works runs one at a time while this Mac has room and he is not engaged,
 OWN_DAY a day by the hour; checking what came back (read-only) runs up to CHECK_WIDE at once, one while tight, paused
 only by an interview going on, CHECK_DAY a day at any hour and past that cap once it waited OWN_TIGHT_S. The run writes what it
 found into the ledger itself (cli.py); True when started."""
    mid, p = it["id"], (it.get("plans") or [{}])[-1]
    if it.get("closed") or all(r["state"] in ledger.SETTLED for r in it["reqs"]) or p.get("action") != "own" or p.get("ran") or (p.get("began") and not planner.lost(p, now, _own.locked())):
        return False
    if p.get("reassessment"):
        # A project may have resumed while this review was queued for capacity.
        notes = acts(mid)
        if any(j["status"] in d.LIVE or not j.get("notified") or view.uncompared(d, j, notes) for j in jobs):
            return False
    kind, cap = ("own", share(OWN_DAY, now)) if any(r["state"] == "open" for r in it["reqs"]) else ("check", CHECK_DAY)
    if checks_only and kind == "own" and not p.get("wake"):
        return False
    day, m = ledger.now_iso(now)[:10], ledger.meta().get(kind) or {}
    n = m.get("n", 0) if m.get("day") == day else 0
    late = now - ledger.ts_of(p["at"]) >= OWN_TIGHT_S or mid in _round["late"] or bool(p.get("wake"))      # woken: it stood half an hour already
    if n >= cap and kind == "own" or (interviewing(now) if kind == "check" else engaged()):
        return False                                # a check only reads what came back: only an interview going on stops it
    snap = d.governor.snapshot()
    severe, tight = d.governor.severe_why(snap), d.governor.judge(snap)[0] == "tight"
    if kind == "own":
        width = 0 if severe or tight and not late else 1
    else:                                           # tight all afternoon, gate closed, not one checked
        width = (1 if late else 0) if severe else 1 if tight else CHECK_WIDE
    if not _own.take(kind, width):
        return False
    planner.mark(mid, began=now, pid=os.getpid())
    ledger.edit_meta(lambda x: x.update({kind: {"day": day, "n": n + 1}}))
    nxt = {"what": p["text"]}
    job = jobs[0] if jobs else {}
    step = i18n.t("prompts.overseer.own_step", id=mid, next=nxt.get("what") or "-", detail=view.detail(d, mid)[:5000])
    step += refused_steps(d, jobs, now)
    if ledger.trusted(it):
        step += i18n.t("prompts.overseer.own_trusted", said=ledger.trusted(it))

    def go():
        try:
            ans = (run or d.run_duty)({"job": job.get("id"), "project": job.get("project") or "tenthlegion-workspace", "step": step})
            ledger.update(mid, lambda x: ledger.note(x, f"AI Legion's own step: {ans.get('outcome')} {ans.get('result') or ''}"))
            planner.mark(mid, ran=ledger.now_iso(), back=ledger._clip(f"{ans.get('outcome')}: {ans.get('result') or ''}", 200))
            if ans.get("outcome") == "needs_him" and job:
                d.pending.ask(d.STATE, job, {"step": ans.get("question") or ans.get("result") or it["title"], "blocked_on": "",
                                             "question": ans.get("question") or "", "options": ans.get("options") or [], "decided": True})
        except Exception as e:                      # noqa: BLE001 (planned again)
            planner.mark(mid, ran=ledger.now_iso(), back=type(e).__name__)
            act(mid, error=f"{ledger.now_iso()} own step {type(e).__name__}"[:120])
        finally:
            _own.give(kind)
            poke()
    threading.Thread(target=go, name=f"overseer-{mid}", daemon=True).start()
    return True


# ---------------------------------------------------------------- 6. tell him

def engaged() -> bool:
    """He is in an interview / a test, or asked for quiet: nothing of AI Legion's own starts and no line is sent."""
    if examtime.active():
        return True
    import frontgate            # dispatch/, on sys.path once the service or the CLI runs
    import tripjob
    gate = frontgate.status()
    return bool(gate.get("closed") and (gate.get("source") == "words"
                                        or any(tripjob.JOB_RE.search(str(r)) for r in frontgate.cached_rows())))


def interviewing(now=None) -> bool:
    """An interview / a test is going on: its ◐ row, or quiet his words asked for one, for INTERVIEW_S after he asked
 (12/21 he closed the gate 16:25 to 20:24 for an interview over at 17:05). Read-only checks pause only for this."""
    import frontgate
    import tripjob
    now = time.time() if now is None else now
    if not frontgate.status(now, rows=frontgate.cached_rows()).get("closed"):      # never waits on the Timeline
        return False
    if any(tripjob.JOB_RE.search(str(r)) for r in frontgate.cached_rows()):
        return True
    q = frontgate.read().get("quiet") or {}
    return bool(tripjob.JOB_RE.search(str(q.get("why") or ""))) and now - (q.get("since_ts") or 0) < INTERVIEW_S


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


def finish(d, it, jobs, now, ask=None) -> list:
    """Every requirement met: the matter closes by itself, with one line when agents worked on it: up to SHORT plain
 requirements as they stand, else one sentence of what he now has (78 clipped requirements in one line)."""
    if not it.get("closed"):
        if any(r["state"] not in ledger.SETTLED for r in it["reqs"]) \
                or any(view.job_state(d, j) in ("live", "paused", view.WAIT_EXT) for j in jobs):
            return []
        if view.late_back(d, it, jobs):             # its last report is not compared yet
            return []
        it = ledger.close(it["id"], i18n.t("server.overseer.closed_by", n=len([r for r in it["reqs"] if r["state"] == "met"]))
                          + (i18n.t("server.overseer.closed_watch", n=len(ledger.watched(it, now))) if ledger.watched(it, now) else ""))
    key = "done@" + it["closed"]["at"][:16]         # reopened and closed again: said again
    if not it["jobs"] or told(it["id"], key) or not speaking(now):
        return []
    tell(it["id"], key, now)
    met = [r for r in it["reqs"] if r["state"] == "met"]         # one that was dropped was never checked (M0019, M0047,)
    bare = i18n.t("server.overseer.finished_bare", title=it["title"])
    if len(met) <= SHORT and not any(len(r["text"]) > REQ_SAID or outlet.faults(r["text"]) for r in met):
        line = i18n.t("server.overseer.finished", title=it["title"], n=len(met), what=i18n.t("server.overseer.brief_join").join(r["text"] for r in met)) \
            + (i18n.t("server.overseer.finished_void", n=gone) if (gone := sum(r["state"] == "void" and not r.get("into") for r in it["reqs"])) else "")
    else:
        import told as writer          # dispatch/, on sys.path once the service or the CLI runs
        said = writer.matter(ask, it, met)
        line = i18n.t("server.overseer.finished_as", title=it["title"], result=said) if said else bare
    return [(origin_of(it, jobs), outlet.result(line, bare))]


def late(it, jobs, now) -> list:
    due = ledger.ts_of(it["due"]) if it.get("due") else ledger.ts_of(it["created"]) + LATE_H * 3600
    if now < due or told(it["id"], "late") or not speaking(now) or not it["jobs"] \
            or not any(r["state"] == "open" for r in it["reqs"]):
        return []
    tell(it["id"], "late", now)
    left = [r["text"] for r in it["reqs"] if r["state"] == "open"]
    return [(origin_of(it, jobs), i18n.t("server.overseer.late", title=it["title"], met=len(it["reqs"]) - len(left),
                                         total=len(it["reqs"]), left=left[0], n=len(left)))]


def readback_due(now) -> bool:
    """The last round before his brief, or the one that sends it: every unsettled matter is read back first, once a day."""
    t, m = datetime.fromtimestamp(now, localtz.zone()), ledger.meta()
    day = t.strftime("%Y-%m-%d")
    return BRIEF_AT - READBACK_LEAD_H <= t.hour + t.minute / 60 < 12 and day not in ((m.get("brief") or {}).get("day"), (m.get("readback") or {}).get("day"))


def morning(idx, now, ask=None) -> list:
    """Once a day, in the morning: the whole ledger in a few lines, with the time it was read back."""
    t = datetime.fromtimestamp(now, localtz.zone())
    day, last = t.strftime("%Y-%m-%d"), ledger.meta().get("brief") or {}
    if last.get("day") == day or not BRIEF_AT <= t.hour + t.minute / 60 < 12:
        return []
    import told as writer              # dispatch/, on sys.path once the service or the CLI runs
    ledger.edit_meta(lambda m: m.update(brief={"day": day, "at": ledger.now_iso(now)}))
    read = ledger.meta().get("readback") or {}
    text = view.brief(idx, last.get("at") or ledger.now_iso(now - 86400), read if read.get("day") == day else None, writer.phrases(ask, view.standing(idx)))
    return [(WEB, text)] if text else []


# ---------------------------------------------------------------- not started yet

def planned(wants, now) -> dict:
    """{matter id: his Timeline row naming it} for WANTS {id: [title, key...]}, only rows that have come (today's ◐, or a
 ○ whose slot / work day has begun: tl_service.arrived), never one planned for a later day (M0180 woke at 23:07 on
 a ○ row of 12/21); read in a child process (Notes may hang) at most every TL_EVERY_S for the same wants; {} when unreadable."""
    want = json.dumps(wants, ensure_ascii=False, sort_keys=True)
    if want == _plan["want"] and now - _plan["at"] < TL_EVERY_S:
        return _plan["hits"]
    code = "import json, sys, tl_service as t\nprint(json.dumps(t.plan_hits(t.arrived_rows(), json.loads(sys.argv[1])), ensure_ascii=False))"
    try:
        r = subprocess.run([*BATCH_QOS, sys.executable, "-c", code, want], cwd=str(TIMELINE), capture_output=True, text=True, timeout=TL_TIMEOUT_S)
        hits = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        hits = {}
    _plan.update(at=now, want=want, hits=hits)
    return hits


def wake(it, now, rows=None) -> dict:
    """A matter that has not started (ledger.notyet) comes back once his new words are on it, a row of his Timeline names
 it (ROWS: planned), or its --until has come: `next` goes to AI Legion, so the keeper plans it once, from scratch."""
    nx = it.get("next") or {}
    if nx.get("who") != ledger.NOTYET or it.get("closed"):
        return it
    if ledger.spoke_since(it):
        why = i18n.t("server.overseer.woke_words")
    elif (rows or {}).get(it["id"]):
        why = i18n.t("server.overseer.woke_row", row=ledger._clip(rows[it["id"]], 30))
    elif nx.get("until") and str(nx["until"])[:19] <= ledger.now_iso(now):
        why = i18n.t("server.overseer.woke_until", at=str(nx["until"])[5:16].replace("T", " "))
    else:
        return it
    what = ledger._clip(i18n.t("server.overseer.woke", why=why, what=nx.get("what") or ""), 80)
    act(it["id"], plan_after=0)
    return ledger.update(it["id"], lambda x: x.update(next={"who": "tenthlegion", "what": what}), f"not started no more: {why}", wake=True)


def notyet_rows(items, now) -> dict:
    """planned for every matter that waits for his schedule; no read at all while there is none."""
    wants = {it["id"]: [it["title"]] + list((it.get("next") or {}).get("keys") or []) for it in items if ledger.notyet(it, now)}
    return planned(wants, now) if wants else {}


def relapse(it, now) -> dict:
    """Requirements watched in the background that name a check of their own: read every WATCH_EVERY_S, open again on the
 first that fails. Without one, his words on it do that (intake.place, `again`)."""
    for r in [r for r in ledger.watched(it, now) if r["watch"].get("script")]:
        key = f"watch{r['n']}"
        if now - float(acts(it["id"]).get(key) or 0) < WATCH_EVERY_S:
            continue
        act(it["id"], **{key: now})
        ok, said, ref = probes.run({"kind": "check", "script": r["watch"]["script"]})
        if ok is False:
            it = ledger.recur(it["id"], [r["n"]], said, ref)
    return it


def idle_since(d, it) -> float:
    """When the last job, plan or own step of IT ended, its creation when there was none."""
    p = (it.get("plans") or [{}])[-1]
    return max(ledger.ts_of(x) for x in [it["created"], p.get("ran") or p.get("at") or ""] + [planner.ended(j) for j in view.leaves(d, it)] if x)


def gives_way(d, it, st, now) -> bool:
    """IT holds a place and moves nothing: its next review is hours off, or it still stands after the main session was woken."""
    if st not in view.STUCK + ("paused",):
        return False
    a, jobs = acts(it["id"]), view.leaves(d, it)
    if st in view.STUCK and planner.resting(it, now) and any(p.get("reassessment") for p in planner.idle(it)):
        return True
    since, _ = standstill.still(d, it, jobs, st, a, now)
    return bool(since) and now - since >= standstill.STILL_S and bool((a.get("woke") or {}).get("n")) and not standstill.queued(it)


def inner_wide(d, now) -> int:
    """How many improvements go on at once: one while this Mac is short of memory by the governor's own lines (tight, or all of
 it together asks for more than fits, which froze two in turn all of 12/29), and WIDE_AFTER_S after it last was."""
    g = d.governor
    snap = g.snapshot()
    short = bool(snap) and (bool(g.mem_tight(snap)) or (snap.get("asked") or 0) > g.DEMAND_FULL * snap["total"])
    if short:
        ledger.edit_meta(lambda m: m.update(inner_tight=now))
    return 1 if short or 0 <= now - float(ledger.meta().get("inner_tight") or 0) < WIDE_AFTER_S else INNER_WIDE


def only_result(jobs, now) -> bool:
    """Every live job of JOBS has waited for a result longer than RESULT_S: nothing is being done on the matter."""
    at = [((j.get("supervise") or {}).get("waiting") or {}).get("at") for j in jobs]
    return bool(at) and all(x and now - x >= RESULT_S for x in at)


def stand_aside(d, on, able, wide, now):
    """While one improvement goes at a time, the agents of the others make way for the one in hand (governor.hold, session kept)
 and are handed back once their turn comes. The one in hand has no agent yet (his quiet lets none start,): one of
 the others goes on meanwhile, not all of them. Never one he handed over, a standing line's, or one that only waits for a result."""
    g, held = d.governor, dict(ledger.meta().get("inner_held") or {})
    was, table = dict(held), None
    mine = {i: [j for j in view.leaves(d, it) if j["status"] in d.LIVE] for i, it in able.items()}
    left = lambda i: (any(j["id"] in held for j in mine[i]), sum(r["state"] == "open" for r in able[i]["reqs"]), able[i]["created"])     # noqa: E731
    first = next((i for i in on if mine.get(i)), None) or min((i for i, jobs in mine.items() if jobs and not only_result(jobs, now)), key=left, default=None)
    for jid, i in list(held.items()):
        j = _job(d, jid)
        if not j or j["status"] not in d.LIVE or not g.manual(j):
            held.pop(jid)
        elif wide > 1 or i in on or i not in able or first in (None, i):
            g.to_auto(d, jid)
            held.pop(jid)
    first = first if wide == 1 else None
    for i, jobs in mine.items() if first else ():
        for j in jobs if i not in on and i != first and not ledger.fresh_words(able[i]) else ():
            if j["id"] in held or g.manual(j) or g.his(j) or g.urgent(j) or j.get("standing"):
                continue
            table = g.process_table(envs=False) if table is None else table
            if view.pausing(d, j, table) == "result":
                continue
            g.hold(d, j["id"], i18n.t("server.overseer.aside", id=first, title=able[first]["title"]), table=table)
            held[j["id"]] = i
            ledger.update(i, lambda x, j=j: ledger.note(x, f"{j['id']} makes way: memory is short, {first} is finished first"))
    if held != was:
        ledger.edit_meta(lambda m: m.update(inner_held=held))


def inner_turn(d, every, now) -> set:
    """The one or two of AI Legion's own improvements worked on now.
 One keeps its place until it is closed, can only wait, or stands still (gives_way, 12/26: two that stood kept eight
 waiting); it then goes behind those that never gave way. The next is the one with an agent on it, then the nearest done.
 Since when each stands in line is kept (`lined`) and noted; past TURN_S the one longest in line goes first, and a place
 held that long is given up between two steps (12/28: M0157 stood six days, always behind one with less left). What he
 says himself is no improvement to queue: his new words are taken up in this round, beside the two.
 While memory is short only one goes on (M0102, 136 jobs, none closing): the one with least left of all,
 until it is closed, only waits, stands still, or got nothing settled in TURN_S; age moves nobody ahead of it then."""
    rows = {r["id"]: r for r in (ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or []}
    able = {it["id"]: it for it in every if it.get("inner") and not it.get("closed") and not ledger.notyet(it, now)
            and ((rows.get(it["id"]) or {}).get("status") not in ("wait", "him")
                 or bool((rows.get(it["id"]) or {}).get("jobs")) and not only_result([j for j in view.leaves(d, it) if j["status"] in d.LIVE], now))}
    left_of = lambda i: sum(r["state"] == "open" for r in able[i]["reqs"])        # noqa: E731
    wide = inner_wide(d, now) if able else INNER_WIDE
    was = ledger.meta().get("inner_on")
    had = [i for i in was or [] if i in able][:INNER_WIDE]
    busy = lambda i: bool((rows.get(i) or {}).get("jobs"))          # noqa: E731
    first = lambda i: (now - float(acts(i).get("yielded") or 0) < TURN_S, left_of(i), not busy(i), able[i]["created"])     # noqa: E731
    if len(had) > wide:                             # short from now on: the nearest to closed of all, kept from then on
        had = [i for i in had if i == min(able, key=first)]
    for i in had if wide == 1 else ():
        if left_of(i) < int(acts(i).get("entered_left") or 0) or "entered_left" not in acts(i):      # something was settled: its day starts afresh
            act(i, entered=now, entered_left=left_of(i))
    lined = {i: float(acts(i).get("lined") or 0) or idle_since(d, able[i]) for i in able if i not in had and not busy(i)}
    aged = {i: t for i, t in lined.items() if now - t >= TURN_S}
    held = lambda i: now - float(acts(i).get("entered") or 0) >= TURN_S and (wide == 1 or not busy(i))      # noqa: E731
    left = [i for i in had if len(able) > len(had) and (aged and held(i) or gives_way(d, able[i], (rows.get(i) or {}).get("status"), now))]
    for i in left:
        act(i, yielded=now, lined=now)
        ledger.update(i, lambda x: ledger.note(x, "stands still: the next improvement goes first"))
    on = [i for i in had if i not in left]
    near = lambda i: (i not in aged, aged.get(i, 0), float(acts(i).get("yielded") or 0), not (rows.get(i) or {}).get("jobs"), left_of(i), able[i]["created"])     # noqa: E731
    if wide == 1:                                   # nearest to closed; what gave way within the day comes last
        near = first
    on += sorted((i for i in able if i not in on), key=near)[:max(0, wide - len(on))]
    for i in on:
        if i not in had:
            act(i, entered=now, entered_left=left_of(i), woke={}, lined=0)
    for i, t in lined.items():
        if i not in on and not acts(i).get("lined"):
            act(i, lined=t)
            ledger.update(i, lambda x, t=t: ledger.note(x, f"in line behind {', '.join(on)} since {ledger.now_iso(t)[5:16]}: "
                                                           "looked at again every round, " + ("the one with least left goes next" if wide == 1 else f"first in line after {TURN_S // 3600} h")))
    if on != was or ledger.meta().get("inner_wide", INNER_WIDE) != wide:
        ledger.edit_meta(lambda m: m.update(inner_on=on, inner_wide=wide))
    stand_aside(d, on, able, wide, now)
    return set(on) | {i for i, it in able.items() if ledger.fresh_words(it)}


# ---------------------------------------------------------------- the round

def owns(d, job) -> bool:
    """Keep settled work out of patrol even if the keeper is offline. Open work has a fallback."""
    roots = view.roots(d, job)
    parents = [it for it in ledger.items() if roots.intersection(it["jobs"])]
    if view.settled_parents(parents):
        return True
    if not enabled() or time.time() - float(ledger.meta().get("tick_at") or 0) > ALIVE_S:
        return False
    return any(not it.get("closed") and any(r["state"] == "open" for r in it["reqs"])
               and not gated(d, it, job) for it in parents)


def follow_lines(d, every):
    """The round a standing line runs now belongs to the matter an earlier round of that line is on, or that its task names
 (M0144, 12/23: the round of the day was on no matter). A line taken off a matter by hand stays off."""
    rounds = [j for j in d.live_jobs() if j.get("standing")]
    line = lambda i: next((x.get("standing") for x in [_job(d, i)] if x), None)        # noqa: E731
    for it in every if rounds else []:
        if it.get("closed"):
            continue
        off, on = {line(i) for i in ledger.barred(it)}, {line(i) for i in it["jobs"]}
        for j in rounds:
            named = re.search(rf"(?<![A-Za-z0-9]){it['id']}(?!\d)", j.get("prompt") or "")
            if j["standing"] not in off and (named or j["standing"] in on) and not view.roots(d, j) & set(it["jobs"]):
                ledger.add_job(it["id"], j["id"])


def _job(d, i):
    try:
        return d.read_job(i)
    except d.DispatchError:
        return None


def urge(now) -> set:
    """Matters whose check AI Legion has owed for over view.VERIFY_LATE_S (read from the last index): taken first this round,
 each noted once per result it waits on."""
    rows = (ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or []
    late = {r["id"]: r.get("since") or r["back"] for r in rows if view.late(r, now)}
    for mid, since in late.items():
        if acts(mid).get("urged") != since:
            act(mid, urged=since)
            ledger.update(mid, lambda x, since=since: ledger.note(x, f"check owed since {since[5:16]}: over 2 h, taken first"))
    return set(late)


def rouse(d, it, jobs, table, now, full=False):
    """What stood still past standstill.STILL_S goes to the main session in this very round, its finding into the ledger.
 FULL: this round had no place left for it, so what the keeper continues by itself comes next round, nobody is woken."""
    st = view.status(d, it, table, jobs)
    if full and st in view.STUCK:
        return
    notes = standstill.look(d, it, jobs, st, acts(it["id"]), now)
    if notes:
        act(it["id"], **notes)
        own_step(d, ledger.load(it["id"]), now, jobs)


def tick(d, ask=None, now=None) -> list:
    """One round over the ledger; returns [(origin, chat line)]."""
    if not enabled():
        return []
    now = now or time.time()
    ledger.tidy(now)
    ask = reached(ask or ask_default(d), now)
    out, over, room = [], [], 0 if engaged() else PUSH_ROUND      # an interview: no new agent on this Mac
    _round.update(plans=0, charged="", mid="")
    try:
        _round["late"] = urge(now)
    except Exception:                               # noqa: BLE001 (an unreadable index urges nothing)
        _round["late"] = set()
    fast = tokens.pace(now)["hold"]
    ln = lane(now, readback_due(now))
    try:
        intake.run(d, ask, now, budget)
    except Exception as e:                          # noqa: BLE001 (placing messages never stops the rest)
        ledger.edit_meta(lambda m: m.update(intake_error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200]))
    table = None
    missed = {k: v.get("miss", 0) for k, v in (ledger.meta().get("acts") or {}).items()}
    every, stay = ledger.items(), set()
    try:
        follow_lines(d, every)
        every = ledger.items()
    except Exception as e:                          # noqa: BLE001 (placing a round never stops the rest)
        ledger.edit_meta(lambda m: m.update(lines_error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200]))
    try:
        rows = notyet_rows(every, now)
    except Exception:                               # noqa: BLE001 (an unreadable Timeline wakes nothing)
        rows = {}
    try:
        for mid in arrivals.look(d, every, now):    # a mail that answers what a matter waits for: planned this very round
            act(mid, plan_after=0)
        every = ledger.items()
    except Exception as e:                          # noqa: BLE001 (an unreadable mailbox stops nothing)
        ledger.edit_meta(lambda m: m.update(mail_error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200]))
    try:                                            # what a matter waits for was reached another way: the main session looks
        for it, why in standstill.reached(d, every, ask, now):
            standstill.wake(it, i18n.t("prompts.overseer.wake_reached", why=why), why, now, "reached")
        every = ledger.items()
    except Exception as e:                          # noqa: BLE001 (asked again next round)
        ledger.edit_meta(lambda m: m.update(reached_error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200]))
    turn = inner_turn(d, every, now)
    for it in sorted(every, key=lambda x: (missed.get(x["id"], 0), x["id"] not in _round["late"], own_since(x))):
        _round["mid"] = it["id"]
        try:
            jobs = view.leaves(d, it)
            if ledger.watched(it, now):
                it = relapse(it, now)
            if it.get("closed"):
                it = settle(d, it, jobs, ask, now)
                if any(j["status"] in d.LIVE or j["status"] == "done" and not j.get("notified") for j in jobs) or view.late_back(d, it, jobs):
                    stay.add(it["id"])              # its job is still to come back: at hand until that was compared
                if not it.get("closed"):
                    continue                        # open again: taken up in the next round
            else:
                if table is None and any(j["status"] in d.LIVE for j in jobs):
                    table = d.governor.process_table(envs=False)
                if not any(j["status"] in d.LIVE for j in jobs) and intake.link(d, it, jobs):
                    it = ledger.load(it["id"])
                    jobs = view.leaves(d, it)
                if ln["full"] and time.monotonic() < ln["end"]:
                    act(it["id"], probed=0)
                was = (it.get("next") or {}).get("who")
                it = wake(it, now, rows)
                woke = was == ledger.NOTYET and (it.get("next") or {}).get("who") != ledger.NOTYET
                it = outdated.look(d, settle(d, it, jobs, ask, now), jobs)
                it = decide(d, reread(it, jobs, ask, now, ln), ask, now, ln)
                it = answered(d, it, jobs, ask, now, ln)
                out += thaw(d, it, jobs, table, now)
                nudge(d, it, jobs, now)
                lines, on = [], False
                if ledger.notyet(it, now):                  # his own future plan: nobody continues, plans or reminds it;
                    reach_him(d, it, jobs, now)             # a payment / face / signature of his still reaches him
                    out += finish(d, it, jobs, now, ask)
                    continue
                if not (fast and own_work(d, it, jobs)) and (not it.get("inner") or it["id"] in turn):     # the week's quota runs ahead of the clock (core/tokens.py)
                    ready = [j for j in jobs if not ((j.get("liveness") or {}).get("lost") == "quota" and d.quota_closed(j, now))]     # a closed plan: no retry spent before its reset
                    on = not woke and take_up(d, it, ready, now, room)       # woken: planned afresh, never continued blindly
                    if not on and len(ready) == len(jobs):
                        lines, on = replan(d, it, jobs, ask, now, room)
                        own_step(d, ledger.load(it["id"]), now, jobs)
                elif not any(view.uncompared(d, j, acts(it["id"])) for j in jobs):     # held: nothing new starts on its own
                    verify(d, it, jobs, acts(it["id"]), now)                             # code, what came back is still checked
                    own_step(d, ledger.load(it["id"]), now, jobs, checks_only=True)
                if not on and not (fast and own_work(d, it, jobs)):
                    rouse(d, ledger.load(it["id"]), jobs, table, now, not room or _round["plans"] >= PLAN_ROUND)
                room -= on
                reach_him(d, it, jobs, now)
                out += lines
                over += late(it, jobs, now)
            out += finish(d, it, jobs, now, ask)
        except Exception as e:                      # noqa: BLE001 (one matter never stops the others)
            act(it["id"], error=f"{ledger.now_iso(now)} {type(e).__name__}: {e}"[:200])
            ln["unread"].append(it["id"])
    if ln["full"]:
        local = datetime.fromtimestamp(now, localtz.zone())
        ledger.edit_meta(lambda m: m.update(readback={"day": local.strftime("%Y-%m-%d"), "at": local.strftime("%H:%M"), "unread": ln["unread"]}))
    for bad in ledger.edit_meta(lambda m: m.pop("damaged", [])) or []:
        if not bad["restored"]:
            intake.recall(bad["id"])
        out.append((None, i18n.t("server.overseer.restored" if bad["restored"] else "server.overseer.damaged", id=bad["id"])))
    gone = ledger.archive(now, keep=stay)
    ledger.edit_meta(lambda m: (m.update(tick_at=time.time()), [m.get("acts", {}).pop(i, None) for i in gone]) and None)
    if len(over) > 1:                               # several at once are one message
        over = [(over[0][0], "\n".join(t for _, t in over))]
    return [(o or WEB, t) for o, t in out + over + morning(view.index(d, table), now, ask)]
