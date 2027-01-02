# SPDX-License-Identifier: MIT
"""Supervision of dispatch jobs: AI Legion checks, on the user's behalf, that a dispatched agent really finished
what he asked, and keeps it working until it has.

A job used to be recorded done the moment its agent ended a turn, whatever that turn said. Once a project
agent ended with "I will be notified when the runs finish or the research agent reports back, waiting for now": the job was reported done, the worker closed
the terminal (which stopped the background runs it was waiting for), and the refactor he asked for had not started.
Now every job goes through three steps:

1. understand (begin): before the agent starts, one small model call turns the request (with the tasks it continues)
 into a short acceptance checklist in his terms. It is stored on the job (`supervise.criteria`) and put in the
 agent's system prompt, so the agent knows what it will be checked against.
2. wait: when the agent ends a turn while background work it started (run_in_background commands, async agents)
 has not reported back, the job is not over: in the terminal the worker keeps the session open and Claude Code
 starts the next turn when the notification lands (pending_background reads the session transcript). A -p run
 cannot wait (its process exits), so there it becomes a nudge to wait within the turn.
3. verify (check): otherwise one small model call compares the checklist, the request and the follow-ups with the
 evidence (the agent's final message, git commits / changes since the job started, the files it edited and the
 commands it ran) and answers done / continue / need_user. `continue` is typed back into the same session as a
 supervisor message naming what is missing; after MAX_ROUNDS such rounds the job ends and the report says it is
 unfinished. need_user ends the job with what the user has to do.
 Every verdict also lists the request's leftover steps; pending.py keeps those and brings them back once unblocked.
4. self-do: a turn whose final message, need or leftovers hand him work an agent can
 do (a login, a code, a lookup, a check, a test he would run: selfdo.py) is never done or need_user: check makes it continue, so it
 goes back into the same session naming the sentences; only face verification, payment and signing are his.
5. self-deploy: a job on this repository whose final message leaves the service restart
 for later and carries no redeploy readback is sent
 back to run `./tenthlegionctl redeploy` itself (self_deploy; the rule is dispatch.DEPLOY_NOTE).
6. report delivery: a job that wrote a report file (.pdf /.md, deliver.reports) is
 judged on what the chat will really get (deliver.substantive: the last substantive message when the final one is a
 timer / 'see above' note, plus the files as attachments); one whose relay carries no conclusion, or whose file is
 too big to attach, is sent back to the same session (self_report).
7. outward sends and paused lines: an mcps checklist read "resume the messaging line once the send switch is on,
 do one real send acceptance test", so the verdict held it as an agent leftover and pending.py brought it back into the job project, which
 resumed the paused line and sent. The checklist and the verdict prompts carry outward.GATE_RULE (such a step is his
 decision, asked, never an acceptance item), and gate_criteria replaces any checklist item that would still make
 the agent send or resume a paused line, unless the request carries his explicit words (outward.authorized).
8. no leftover for a reply from outside: jobhunt's "wait for the company's reply on rescheduling, no
 follow up after a reply" was listed as a leftover and held. VERDICT_SYSTEM now lists as leftovers only steps that wait on another
 agent / job (or on him, or a send it could not do); a wait on HR, a company, a landlord or support is the project's
 own standing line / patrol's (pending.external_wait backstops it in code).
9. what the user handed to AI Legion is AI Legion's: "once the three criteria are met AI Legion sends it via WeChat to
 a family member" was listed as an agent leftover and held. VERDICT_SYSTEM now marks a step the user's own words hand to AI Legion "tenthlegion";
 pending.authorized backstops it in code, and AI Legion does it at once.
10. probability / risk judgements: a report may rest on one table, or weight the
    cases of one question as separate dimensions. The checklist and verdict
 prompts carry probability.RULE; self_prob sends back a job whose request asks for such a judgement and whose
 relay states one while the report fails probability.lacking (dimension table, scores, overlap, duplicate cases or
 sources, cases not summing to 1).
11. key-step screenshots for errands: an errand done on the user's behalf (an application, a
 form, a submission, an account operation) shows every key step. The checklist and verdict prompts carry
 proofshot.RULE, proof_criteria adds the item when the model left it out, and self_proof sends back a job whose
 request is such an errand and whose relay says it went through while its screenshots lack the review page before
 submitting or the success page, or are missing, outside tenthlegion/state/evidence/ or not in its INDEX.md.
12. completion proofs (after a "background check all done" claim once rested on a half-loaded page that
 still listed an unfinished item): self_done runs donecheck.verify on every relay that says something is done: each
 screenshot offered as proof is read independently (OCR) and must show a finished page, a multi-item matter needs
 every claimed item verified, an errand needs a proof, not a sentence. Same function as blocked / pending / the reply.
13. no native app window as proof (the 22:59 send-back asked for a
 wincap.py shot of a sent mail's window, so the agent opened it over his film). A sent mail is proven by its Sent Items
 read-back (proofshot.MAIL_RULE / mail_proof); no_windows takes such a demand out of the verdict.
14. no code of his opened while he is away (the
 checklist of a phone-bill project demanded a live GovID page, the 23:57-01:22 verdicts sent the agent back for it, then
 for leaving the approval to him, and two ids of 11/29 copied into the transcript held the job until 09:13).
 no_live_codes keeps such an item out of the checklist, live_codes out of the verdict; with nothing else missing
 the job ends on his step (need_user), which pending.py turns into one reminder.
15. visual work (a film draft in the look he had called crude
 stood until he asked): the checklist call also says whether the job makes something judged by its looks (`visual`,
 read by checkpoint.begin), and self_look keeps such a job from being done before its last checkpoint passed.
16. still going is not "stopped" (2026-12-18, M0093: of 158 send-backs since 12/15 the checks took three things under way for
 unfinished work): an agent SendMessage set going again is background work (revived); a branch in the merge queue is awaited
 (in_queue); a verdict that comes out when the agent already went on is not typed at it (overtaken). The verdict itself is
 asked as ever; only when it sends the agent back and the records show what will wake it, a second small question decides
 whether that is all it lacks (still_going), else the agent is sent back. work_terminal wakes one waiting on the queue when its branch is live or came back.

The verdict is stored on the job (`supervise`) and shown in the chat report (report_line). Supervisor messages carry
the job's inbox key, so the agent knows they come from the dispatcher. Model calls run with no tools, no CLAUDE.md
and no memory (as the intent router does), a few cents per job.
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import deliver
import joblog
import donecheck
import mailmode
import outward
import checkpoint
import probability
import proofshot
import requirements
import selfdo
import testskip
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
import ai                                             # noqa: E402
from core import i18n, owner, rich, tokens  # noqa: E402 interface language (core/i18n.py), token use (core/tokens.py)
from core.home import desk  # noqa: E402

MAX_ROUNDS = int(os.environ.get("DISPATCH_SUPERVISE_MAX") or 3)    # "not done yet" nudges before the job is given up
JUDGE_MODEL = "sonnet"
JUDGE_TIMEOUT_S = 180
CRITERIA_TIMEOUT_S = 60      # the checklist call runs before the agent starts: never hold it up long
IDLE_WAIT_SEC = 30 * 60      # waiting on background work with no transcript activity this long -> ask the agent
FINAL_CHARS = 4000

CRITERIA_SCHEMA = {"type": "object", "properties": {"criteria": {"type": "array", "items": {"type": "string"}},
                                                    "visual": {"type": "boolean"}, "name": {"type": "string"}},
                   "required": ["criteria", "visual", "name"]}
VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["done", "continue", "need_user"]},
        "missing": {"type": "array", "items": {"type": "string"}},
        "need": {"type": "string"},
        "why": {"type": "string"},
        "leftover": {"type": "array", "items": {"type": "object", "properties": {
            "step": {"type": "string"}, "who": {"type": "string", "enum": ["agent", "user", "done", "tenthlegion"]},
            "blocked_on": {"type": "string"}, "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}}},
            "required": ["step", "who", "blocked_on", "question", "options"]}},
    },
    "required": ["verdict", "missing", "need", "why", "leftover"],
}

WAITING_SCHEMA = {"type": "object", "properties": {"waiting": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["waiting", "why"]}
WAITING_SYSTEM = i18n.t("prompts.supervise.waiting_system")

CRITERIA_SYSTEM = owner.fill("""You help AI Legion, <NAME>'s assistant, supervise a coding agent it dispatched into one of his
projects. Read his request (his own words, then the background / problem / goal AI Legion wrote, and possibly the earlier
tasks this one continues) and write the acceptance checklist AI Legion will check the agent's work against.

Rules:
1. 2 to 6 items, in Chinese, each one short sentence that can be checked from evidence (files changed, commits, test
   or run results, what the final report states).
2. Capture what he actually wants, including requirements he stated in passing (keep what used to work running,
   commit / push, how the result should be reported). Do not invent requirements he did not ask for.
3. When a continued task already had a checklist, keep its items that still apply and add what the new words change.
4. Only <NAME>'s own words authorise a real outward send or resuming a line he paused (see the rule below).
Answer with JSON only.""")

VERDICT_SYSTEM = i18n.t("prompts.supervise.verdict_system")
VERDICT_SYSTEM += "\n\nThe rule the agent was given: " + selfdo.RULE
CRITERIA_SYSTEM += "\n\nRule for outward sends and paused lines: " + outward.GATE_RULE
VERDICT_SYSTEM += "\n\nRule for outward sends and paused lines (a send he did not ask for in his own words is not " \
                  "\"already asked for\"): " + outward.GATE_RULE
CRITERIA_SYSTEM += "\n\nWhen the request asks for a probability / risk judgement, one checklist item is that the report " \
                   "follows this rule: " + probability.RULE
VERDICT_SYSTEM += "\n\nRule for probability / risk judgements (also judge overlap in meaning the code cannot see: two " \
                  "dimensions or two cases that are one question / one case reworded, one piece of evidence counted " \
                  "twice; any of these is \"continue\"): " + probability.RULE
CRITERIA_SYSTEM += f"\n\nWhen the request is an errand done on {owner.ref()}'s behalf (application, form, submission, " \
                   "account operation, outward send), one checklist item is the key-step screenshots of this rule: " \
                   + proofshot.RULE
VERDICT_SYSTEM += "\n\nRule for errands (a relay that says the errand went through but attaches no review page before " \
                  "submitting and no success page is \"continue\"): " + proofshot.RULE
VERDICT_SYSTEM += i18n.t("prompts.supervise.done_rule") + donecheck.RULE
CRITERIA_SYSTEM += "\n\nOver every screenshot rule: " + proofshot.MAIL_RULE
VERDICT_SYSTEM += "\n\nOver every screenshot rule above and in the requirements list: " + proofshot.MAIL_RULE
CRITERIA_SYSTEM += (i18n.t("prompts.supervise.criteria_reqs"))
CRITERIA_SYSTEM += checkpoint.ASK
CRITERIA_SYSTEM += i18n.t("prompts.supervise.name_rule")
VERDICT_SYSTEM += (i18n.t("prompts.supervise.verdict_reqs"))
PROOF_ITEM = i18n.t("prompts.supervise.proof_item", store=proofshot.shown())
HELD_ITEM = (i18n.t("prompts.supervise.held_item"))


def req_text(job, limit=5000) -> str:
    """The job's "complete requirements list for this item" (requirements.for_job, kept on the job record) as checklist / verdict input, and whether
 its tests may be skipped (testskip.py): the same line its agent reads."""
    rows = [f"[{i['id']}] {i['text']}" for i in (job.get("requirements") or {}).get("items") or []]
    text = (i18n.t("prompts.supervise.req_head") + "\n".join(rows))[:limit] if rows else ""
    return (text + "\n\n" if text else "") + testskip.system_note(job)


def self_reqs(job, out, log) -> dict:
    """Code backstop for the requirements list: a breach the evidence shows (requirements.violations) is "continue"."""
    try:
        miss = requirements.violations(job, log)
    except Exception:                           # noqa: BLE001
        miss = []
    if not miss or out.get("verdict") not in ("done", "need_user"):
        return out
    return {**out, "verdict": "continue", "missing": (out.get("missing") or []) + miss,
            "why": i18n.t("prompts.supervise.req_unmet") + miss[0][:80]}


def gate_criteria(crit, prompt) -> list:
    """Code backstop for GATE_RULE: checklist items that would make the agent send outward or resume
 a paused line are replaced by one item saying it must not, unless the request carries his explicit words."""
    if outward.authorized(prompt):
        return crit
    kept = [c for c in crit if not outward.gated(c)]
    return kept + [HELD_ITEM] if len(kept) < len(crit) else crit


def proof_criteria(crit, prompt) -> list:
    """Code backstop for rule 11: an errand's checklist always carries the key-step screenshot item."""
    if not proofshot.asks(prompt) or any(w in c for w in i18n.pattern("patterns.supervise.shot_word").split("|") for c in crit):
        return crit
    return crit[:5] + [PROOF_ITEM]


def enabled() -> bool:
    """On unless DISPATCH_SUPERVISE=0; tests that run a fake claude (DISPATCH_CLAUDE_BIN) only with DISPATCH_SUPERVISE."""
    v = os.environ.get("DISPATCH_SUPERVISE")
    if v is not None:
        return v not in ("", "0", "false", "no")
    return not os.environ.get("DISPATCH_CLAUDE_BIN")


def judge_bin(default) -> str:
    return os.environ.get("DISPATCH_JUDGE_BIN") or default


def _ask(claude, system, request, schema, timeout=JUDGE_TIMEOUT_S, model=JUDGE_MODEL, source="supervise", effort="medium", quick=False) -> dict:
    """One claude -p call with no tools, no CLAUDE.md, no memory; returns the structured answer and its cost. QUICK: someone waits
 for it, so no side requests and no user settings, whose hooks run on the structured answer too (17 s -> 8 s)."""
    env = {k: v for k, v in os.environ.items()
           if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")}
    env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", **tokens.brief_env())
    cmd = [claude, "-p", request, "--effort", effort, "--model", model, "--tools", "", "--strict-mcp-config", "--system-prompt",
           system, "--no-session-persistence", "--disable-slash-commands", "--output-format", "json",
           "--json-schema", json.dumps(schema)]
    if quick:
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        cmd += ["--setting-sources", ""]
    r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=timeout)
    data = json.loads(r.stdout.strip().splitlines()[-1])
    tokens.note(source, data.get("usage"), model)
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    return {**out, "cost": data.get("total_cost_usd")}


# ---------------------------------------------------------------- 1. understand

def _git(cwd, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def baseline(cwd, transcript: Path) -> dict:
    """What the project looked like when the job started: git HEAD, files already dirty, transcript length."""
    try:
        off = transcript.stat().st_size
    except OSError:
        off = 0
    return {"head": _git(cwd, "rev-parse", "HEAD"), "dirty": _git(cwd, "status", "--short")[:2000],
            "transcript": str(transcript), "offset": off}


def begin(job, chain, claude) -> dict:
    """The job's `supervise` record: baseline is added by the caller; criteria come from the request and CHAIN (the
 earlier jobs this one continues, oldest first). A failed call leaves criteria empty: check then judges against
 the request itself."""
    inherited = next((c for j in reversed(chain) for c in [(j.get("supervise") or {}).get("criteria")] if c), [])
    parts = [i18n.t("prompts.supervise.earlier_task", id=j['id'], prompt=j['prompt'][:2500]) for j in chain[-3:]]
    if inherited:
        parts.append(i18n.t("prompts.supervise.inherited") + "\n".join(f"{i}. {c}" for i, c in enumerate(inherited, 1)))
    parts.append(i18n.t("prompts.supervise.this_task", project=job['project'], prompt=job['prompt'][:6000]))
    reqs = req_text(job)
    if reqs:
        parts.append(reqs)
    rec = {"criteria": inherited, "rounds": [], "verdict": None, "cost": 0.0}
    try:
        out = _ask(claude, CRITERIA_SYSTEM, "\n\n".join(parts), CRITERIA_SCHEMA, CRITERIA_TIMEOUT_S)
        rec["criteria"] = [" ".join(c.split()) for c in out.get("criteria") or [] if c.strip()][:6] or inherited
        rec["cost"] += out.get("cost") or 0
        rec["visual"] = out.get("visual")
        rec["name"] = " ".join(str(out.get("name") or "").split())
    except Exception as e:                       # noqa: BLE001 (supervision must never stop the job itself)
        rec["error"] = f"criteria: {e!r}"[:300]
    rec["criteria"] = no_live_codes(proof_criteria(gate_criteria(rec["criteria"], job.get("prompt")), job.get("prompt")), job)
    return rec


# Mid-run pace check: an agent that has worked alone for a long stretch
# without ever fanning out gets one reminder between tool calls (dispatch.inbox_hook); no model call.
PACE_CALLS = int(os.environ.get("DISPATCH_PACE_CALLS") or 30)
PACE_MIN = float(os.environ.get("DISPATCH_PACE_MIN") or 10)
FAN_OUT = ("Agent", "Task")


def pace(job, tool, now) -> str:
    """Count JOB's main-agent tool calls (in place, on job['pace']); the one-time reminder to fan out once it has made
 PACE_CALLS calls over PACE_MIN minutes without any subagent, else ""."""
    p = job.setdefault("pace", {"calls": 0, "agents": 0, "since": now, "nudged": None})
    p["calls"] += 1
    p["agents"] += tool in FAN_OUT
    if p["agents"] or p["nudged"] or p["calls"] < PACE_CALLS or now - p["since"] < PACE_MIN * 60:
        return ""
    p["nudged"] = now
    return (i18n.t("prompts.supervise.pace", v1=job.get('key') or '-', calls=p['calls'], int=int((now - p['since']) // 60)))


def browser(job, now) -> str:
    """The governor's request to JOB to tidy its own grown browser (governor.big_browsers), handed over once (in place), else ""."""
    ask = job.get("browser_ask") or {}
    if not ask or ask.get("told"):
        return ""
    ask["told"] = now
    return i18n.t("prompts.supervise.browser", v1=job.get("key") or "-", name=ask.get("name") or "-", gb=f"{ask.get('mb', 0) / 1024:.1f}")


def system_note(job) -> str:
    """The paragraph telling the agent it is supervised, and what it will be checked against."""
    crit = (job.get("supervise") or {}).get("criteria") or []
    rows = "\n".join(f"{i}. {c}" for i, c in enumerate(crit, 1))
    return (i18n.t("prompts.supervise.system_note", v1=job.get('key') or '-')
            + (f"\nAcceptance checklist AI Legion wrote from {owner.ref()}'s request:\n{rows}" if rows else ""))


# ---------------------------------------------------------------- 2. wait

# Anchored at the start of a tool result: the same words quoted inside printed output (another job's log) are
# not launches of this session.
LAUNCH = (re.compile(r"\s*Command running in background with ID: ([A-Za-z0-9_-]+)"),
          re.compile(r"\s*Command did not complete within [^\n]*?moved to the background \(ID: ([A-Za-z0-9_-]+)\)"))
AGENT_ID = re.compile(r"agentId: ([A-Za-z0-9_-]+)")
NOTIFIED = re.compile(r"<task-id>([A-Za-z0-9_-]+)</task-id>")
STOPPED = re.compile(r'"(?:shell_id|task_id|bash_id)":\s*"([A-Za-z0-9_-]+)"')


def launches(line) -> list:
    """Background ids this transcript line itself started: the harness's own launch text opening a tool result. The
 `api-request-blob` lines are copies of earlier messages: counted, they held 7b03 on tasks of 11/29 (2026-12-16)."""
    try:
        d = json.loads(line)
    except ValueError:
        return []
    if not isinstance(d, dict) or d.get("type") == "api-request-blob":
        return []
    out, tur = [], d.get("toolUseResult") or d.get("tool_use_result")
    if isinstance(tur, dict) and isinstance(tur.get("backgroundTaskId"), str):
        out.append(tur["backgroundTaskId"])
    content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
    for c in content if isinstance(content, list) else []:
        if not (isinstance(c, dict) and c.get("type") == "tool_result"):
            continue
        body = c.get("content")
        texts = [body] if isinstance(body, str) else [b.get("text", "") for b in body or [] if isinstance(b, dict)]
        for t in texts:
            out += [m.group(1) for rx in LAUNCH for m in [rx.match(t)] if m]
            if t.lstrip().startswith("Async agent launched"):
                out += AGENT_ID.findall(t)[:1]
    return out


def revived(line) -> str | None:
    """The id of the finished agent this line's SendMessage set going again."""
    if '"resumedAgentId"' not in line:
        return None
    try:
        d = json.loads(line)
    except ValueError:
        return None
    tur = d.get("toolUseResult") if isinstance(d, dict) and d.get("type") == "user" else None
    return tur.get("resumedAgentId") or None if isinstance(tur, dict) and tur.get("success") else None


def pending_background(transcript, offset=0) -> list:
    return background(transcript, offset)[0]


def background(transcript, offset=0) -> tuple:
    """Ids of background commands / async agents started in the main session after OFFSET that have not reported
 back (no task-notification) and were not stopped, and which of them are agents. Launches before OFFSET belong to an earlier process: gone.
 A stopped agent that SendMessage set going again is out again (three of them, sent back as idle)."""
    try:
        with open(transcript, "rb") as f:
            f.seek(offset)
            return _background(raw.decode("utf-8", "replace") for raw in f)    # line by line: 4b0d's was 105 MB
    except OSError:
        return [], []


def _background(lines) -> tuple:
    started, ended, agents = [], set(), set()
    for line in lines:
        if '"isSidechain":true' in line.replace(" ", ""):
            continue
        new = launches(line)
        started += new
        if "Async agent launched" in line:
            agents.update(new)
        back_at_work = revived(line)
        ended.update(NOTIFIED.findall(line))
        if back_at_work:
            started.append(back_at_work)
            agents.add(back_at_work)
            ended.discard(back_at_work)
        if '"name":"KillShell"' in line.replace(" ", "") or '"name":"TaskStop"' in line.replace(" ", ""):
            ended.update(STOPPED.findall(line))
    out = [i for i in dict.fromkeys(started) if i not in ended]
    return out, [i for i in out if i in agents]


def overtaken(transcript, since) -> bool:
    """The agent is already in its next turn: a notice of its own background work reached it after SINCE (the end of the turn being
 judged) and it has answered. 24 of 279 verdicts from 12/15 to 12/18 came out for a turn left behind like this."""
    told = False
    try:
        with open(transcript, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 2_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return False
    for line in lines:
        if not told and "<task-notification>" not in line:
            continue
        try:
            d = json.loads(line)
            at = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if d.get("isSidechain") or at < since:
            continue
        if told and d.get("type") == "assistant":
            return True
        told = told or d.get("type") in ("user", "attachment") and not d.get("toolUseResult")
    return False


def in_queue(job) -> list:
    """[(id, open, text)] of the branches JOB handed to the merge queue since it started, oldest first (mergeq.outcome)."""
    try:
        from core import mergeq
        rows = [r for r in mergeq.items() if r.get("job") == job.get("id")][-6:]
        return [(r["id"], o["open"], o["text"]) for r in rows for o in [mergeq.outcome(r)]]
    except Exception:                             # noqa: BLE001 (no queue to read: judged as before)
        return []


def queue_news(job, ids) -> str:
    """The message that wakes an agent waiting on hand-ins IDS once every one of them is settled, else ""."""
    rows = [x for x in in_queue(job) if x[0] in ids]
    if not rows or any(x[1] for x in rows):
        return ""
    return i18n.t("prompts.supervise.queue_news", v1=job.get("key") or "-", rows="\n".join(x[2] for x in rows))


def still_going(job, out, request, claude, transcript, since) -> dict | None:
    """The `wait` verdict for an agent sent back (OUT) while the records show something that will wake it, when a second small
 question says that result is all it lacks; on a no, or any failure, it is sent back as before. Asked apart, never in the
 verdict's own call: a field and a paragraph added there made that call pass more (2026-12-18 replay: 0f25/2, 3 of 3)."""
    if out.get("verdict") != "continue":
        return None
    queue = in_queue(job)
    ids = [q[0] for q in queue if q[1]]
    if not ids and not (since and overtaken(transcript, since)):
        return None
    rows = "\n".join(q[2] for q in queue) if ids else i18n.t("prompts.supervise.waiting_notice")
    try:
        got = _ask(claude, WAITING_SYSTEM, i18n.t("prompts.supervise.waiting_request", request=request, rows=rows,
                   missing="\n".join(f"- {m}" for m in out.get("missing") or []), why=out.get("why") or ""), WAITING_SCHEMA)
    except Exception:                             # noqa: BLE001
        return None
    cost = (out.get("cost") or 0) + (got.get("cost") or 0)
    if got.get("waiting") is not True:
        out["cost"] = cost
        return None
    return {"verdict": "wait", "pending": ids, "queue": ids, "why": got.get("why") or out.get("why") or "", "cost": cost, "at": time.time()}


def wait_nudge(job, ids, idle_min) -> str:
    return (i18n.t("prompts.supervise.wait_nudge", v1=job.get('key') or '-', join=', '.join(ids), idle_min=idle_min))


# ---------------------------------------------------------------- 3. verify

def _tools(log: Path, limit=40) -> str:
    """Files the main agent edited and commands it ran in this job (from <job>.log, stream-json)."""
    try:
        d = joblog.read(log)
    except OSError:
        d = {"edited": [], "cmds": [], "count": {}, "web": []}
    edited, cmds, count = d["edited"], d["cmds"], d["count"]
    out = [i18n.t("prompts.supervise.tool_counts") + (", ".join(f"{k}×{v}" for k, v in count.items()) or i18n.t("prompts.supervise.none"))]
    if edited:
        out.append(i18n.t("prompts.supervise.edited") + "\n".join(edited[-limit:]))
    if cmds:
        out.append(i18n.t("prompts.supervise.recent_cmds") + "\n".join(cmds[-15:]))
    if d["web"]:
        out.append(i18n.t("prompts.supervise.web_and_refused") + "\n".join(
            f"{name}({what}) -> {i18n.t('prompts.supervise.refused') if bad else ''}{text}" for name, what, bad, text in d["web"]))
    return "\n".join(out)


def evidence(job, final_text, log: Path, pending, files=()) -> str:
    base = (job.get("supervise") or {}).get("base") or {}
    cwd, out = job["cwd"], []
    head = _git(cwd, "rev-parse", "HEAD")
    if head:
        start = base.get("head") or ""
        out.append(i18n.t("prompts.supervise.git_new") + ((_git(cwd, "log", "--oneline", f"{start}..HEAD")
                                                    if start and start != head else "") or i18n.t("prompts.supervise.nothing")))
        out.append(i18n.t("prompts.supervise.git_dirty") + (_git(cwd, "status", "--short")[:2500] or i18n.t("prompts.supervise.nothing")))
        if start:
            out.append(i18n.t("prompts.supervise.git_stat") + (_git(cwd, "diff", "--stat", start)[-2500:] or i18n.t("prompts.supervise.nothing")))
        if base.get("dirty"):
            out.append(i18n.t("prompts.supervise.dirty_before") + base["dirty"][:1500])
        unpushed = _git(cwd, "log", "--oneline", "@{u}..HEAD")
        out.append(i18n.t("prompts.supervise.unpushed") + (unpushed or i18n.t("prompts.supervise.unpushed_none")))
    else:
        out.append(i18n.t("prompts.supervise.no_git"))
    out.append(_tools(log))
    if pending:
        out.append(i18n.t("prompts.supervise.pending_bg") + ", ".join(pending))
    out.append(i18n.t("prompts.supervise.final_msg") + ((final_text or "").strip()[-FINAL_CHARS:] or i18n.t("prompts.supervise.empty")))
    if files:
        body = deliver.substantive(final_text, log)
        out.append(i18n.t("prompts.supervise.report_files") + "\n".join(str(p) for p in files))
        if body != (final_text or ""):
            out.append(i18n.t("prompts.supervise.substantive")
                       + body.strip()[-FINAL_CHARS:])
    return "\n\n".join(out)


CLAUDE_FAN = re.compile(r"with Opus subagents\s+\(Agent tool, model opus, up to 3\)")


def verdict_system(job) -> str:
    """The judge's rules in the terms of the AI that runs JOB: Codex told to use Claude Code's Agent tool with Opus
 started `claude -p` by itself to obey."""
    if ai.runtime_of("dispatch", job.get("resume") or job.get("ai") and job.get("session")) != "codex":
        return VERDICT_SYSTEM
    return CLAUDE_FAN.sub("with its own parallel helpers (spawn_agent, up to 3)", VERDICT_SYSTEM) + i18n.t("prompts.supervise.codex_agent")


def check(job, final_text, log: Path, claude, can_wait=True, transcript=None, since=None) -> dict:
    """Verdict on the turn the main agent ended at SINCE: {verdict: wait | done | continue | need_user | unchecked,...}."""
    base = (job.get("supervise") or {}).get("base") or {}
    path = transcript or base.get("transcript")
    pending, agents = background(path, base.get("offset", 0) if str(path) == base.get("transcript") else 0) if path else ([], [])
    if pending and can_wait:
        return {"verdict": "wait", "pending": pending, "agents": agents, "at": time.time()}
    sup = job.get("supervise") or {}
    files = deliver.reports(job, body=final_text)
    crit = "\n".join(f"{i}. {c}" for i, c in enumerate(sup.get("criteria") or [], 1)) or i18n.t("prompts.supervise.no_criteria")
    fu = "\n".join(f"#{f['n']} {f['text'][:1500]}" for f in job.get("followups") or []) or i18n.t("prompts.supervise.nothing")
    rounds = "\n".join(i18n.t("prompts.supervise.round_line", i=i, join=i18n.t("prompts.supervise.sep").join(r.get('missing') or [])) for i, r in enumerate(
        [r for r in sup.get("rounds") or [] if r.get("verdict") == "continue"], 1)) or i18n.t("prompts.supervise.no_rounds")
    request = (i18n.t("prompts.supervise.request", crit=crit, project=job['project'], prompt=job['prompt'][:6000], fu=fu, rounds=rounds, req_text=req_text(job) or i18n.t("prompts.supervise.no_reqs"), evidence=evidence(job, final_text, log, pending, files)))
    try:
        out = _ask(claude, verdict_system(job), request, VERDICT_SCHEMA)
    except Exception as e:                       # noqa: BLE001
        return {"verdict": "unchecked", "why": i18n.t("prompts.supervise.check_err", e=e)[:300], "at": time.time()}
    held = still_going(job, out, request, claude, path, since) if can_wait else None
    if held:
        return held
    out = no_windows(out, final_text, log)       # the model's own items only, before the code checks add theirs
    out = live_codes(job, out)
    if pending and out.get("verdict") == "done":
        out.update(verdict="continue", missing=(out.get("missing") or []) + [i18n.t("prompts.supervise.bg_unreported", join=', '.join(pending))])
    body = deliver.substantive(final_text, log)
    out = self_prob(job, self_report(job, self_deploy(job, self_do(out, final_text, job), final_text), files, body), files, body)
    out = self_reqs(job, self_done(job, self_proof(job, out, final_text, body, log), final_text, body, log), log)
    out = self_look(job, out)
    return {**out, "at": time.time()}


# A report that leaves the service restart for later.
DEFER_RESTART = re.compile(i18n.pattern("patterns.supervise.defer_restart"), re.I)


HANDED_IN = re.compile(r"\bQ\d{8}-\d{6}-[0-9a-f]{4}\b")      # core/mergeq.py submit's receipt


def handed_in(job) -> bool:
    """JOB has a branch in the merge queue's records, whether or not its report names the receipt (2026-12-15: reports
 without the number were sent back to run a redeploy their own instructions forbid)."""
    try:
        from core import mergeq
        return any(r.get("job") == job.get("id") for r in mergeq.items())
    except Exception:                             # noqa: BLE001
        return False


def self_deploy(job, out, final_text) -> dict:
    """A job on the AI Legion service's own code whose report leaves going live for later is sent back to hand
 its branch to the merge queue itself; one handed in, or a report carrying a redeploy readback, passes."""
    text = final_text or ""
    if HANDED_IN.search(text) or handed_in(job):  # in the merge queue: it restarts the service once for the whole batch
        return out
    if any(w in text for w in i18n.pattern("patterns.supervise.restarted").split("|")) or not DEFER_RESTART.search(text):
        return out
    if Path(job.get("cwd") or "/").resolve() != Path(__file__).resolve().parents[2]:
        return out
    out = dict(out, missing=(out.get("missing") or []) + [
        i18n.t("prompts.supervise.deploy_missing")])
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=i18n.t("prompts.supervise.deploy_why"))
    return out


def _declared_plain(text):
    markers = {i18n.t("prompts.supervise.report_plain", code) for code in ("zh-CN", "en")}
    return any(line.strip().rstrip(".\u3002") in markers for line in text.splitlines())


def _inline_attachments(text, root):
    for match in rich.IMAGE_RE.finditer(text):
        src = (match[2] or match[3]).strip()
        if "://" in src and not src.startswith("file://"):
            continue
        try:
            path = rich._local(src, root)
            if path and path.stat().st_size:
                yield match[1].lower(), path
        except (OSError, ValueError, RuntimeError):
            continue


def _inline_image(text, root):
    return any(rich.kind_of(path) == "image" for _, path in _inline_attachments(text, root))


def _illustrated(path):
    """Inspect the delivered PDF itself, never a possibly newer Markdown source."""
    if path.suffix.lower() == ".md":
        text = probability.report_text(path)
        return _declared_plain(text) or _inline_image(text, path.parent)
    try:
        for tool, args in (("pdfimages", ["-list", str(path)]), ("pdftotext", [str(path), "-"])):
            result = subprocess.run([tool, *args], capture_output=True, text=True, errors="replace", timeout=5)
            if result.returncode:
                continue
            if tool == "pdfimages":
                if re.search(r"^\s*\d+\s+\d+\s+image\s", result.stdout, re.M):
                    return True
            elif _declared_plain(result.stdout):
                return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def self_report(job, out, files, body) -> dict:
    """Rule 6: keep the conclusion and attachment checks for every job, K-report-2 for reports."""
    miss = deliver.lacking(body, files)
    kinds = (job.get("requirements") or {}).get("kinds") or []
    why = i18n.t("prompts.supervise.report_why")
    # An explicitly attached report can live outside deliver.reports' scan (e.g. state/).
    root = Path(job.get("cwd") or ".")
    reports = list(files) if "report" in kinds else []
    if "![" in (body or ""):
        labels = [i18n.t("prompts.supervise.report_label", code) for code in ("zh-CN", "en")]
        for caption, path in _inline_attachments(body, root):
            if path.suffix.lower() in deliver.REPORT_EXT and path not in reports and (
                    "report" in kinds or any(label in caption for label in labels)):
                reports.append(path)
    if (reports and not _declared_plain(body or "") and not _inline_image(body or "", root)
            and not any(_illustrated(p) for p in reports)):
        why = i18n.t("prompts.supervise.report_image")
        miss.append(why)
    if not miss:
        return out
    out = dict(out, missing=(out.get("missing") or []) + miss)
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=why)
    return out


def self_prob(job, out, files, body) -> dict:
    """Rule 10: a probability / risk judgement whose report (FILES in full format, else the relayed BODY) fails the
 standard is sent back with what is wrong. The percentages of a decision-matrix report, and of the relay of
 one, are weights and quoted results, not a judgement."""
    asked = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    if not probability.asks(asked):
        return out
    judged = [f for f in files if probability.concludes(probability.report_text(f))]
    matrix = probability.has_matrix(body) or any(probability.has_matrix(probability.report_text(f)) for f in files)
    if not (judged or probability.concludes(body, matrix=matrix)):
        return out
    miss = probability.check_files(judged) if judged else probability.lacking(body)
    if not miss:
        return out
    out = dict(out, missing=(out.get("missing") or []) + [probability.missing_line(miss)], prob=miss[:8])
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=i18n.t("prompts.supervise.prob_why", miss=miss[0][:80]))
    return out


# A demand to open / shoot a native app's window.
APP_WINDOW = re.compile(i18n.pattern("patterns.supervise.app_window"), re.I)


def mail_called(log) -> bool:
    """The job's log shows a mail MCP call, so a read-back in its relay can be one; no log to read: not held against it."""
    try:
        return log is None or joblog.read(log)["mail_named"]
    except OSError:
        return True


def no_windows(out, final_text, log=None) -> dict:
    """Rule 13: no agent is sent back for a picture of a native app's window (proofshot.MAIL_RULE). Such an item is
 dropped when the mail's read-back is in the relay, else it becomes the demand for that read-back."""
    miss = out.get("missing") or []
    if not any(APP_WINDOW.search(m) for m in miss):
        return out
    shown = proofshot.mail_proof(final_text) and mail_called(log)
    kept = [m for m in miss if not APP_WINDOW.search(m)]
    out = dict(out, missing=kept if shown else kept + [i18n.t("prompts.supervise.read_back")])
    if not out["missing"] and out.get("verdict") == "continue":
        out.update(verdict="done", why=i18n.t("prompts.supervise.mail_shown"))
    return out


def live_codes(job, out) -> dict:
    """Rule 14: no agent is sent back to open, refresh or hand over a code only his live approval passes, nor for
 leaving that approval to him, unless he said he is at hand. With nothing else missing the job ends on his step."""
    miss = out.get("missing") or []
    if not any(selfdo.live_demand(m) for m in miss) or selfdo.at_hand(job):
        return out
    out = dict(out, missing=[m for m in miss if not selfdo.live_demand(m)])
    if not out["missing"] and out.get("verdict") == "continue":
        his = [x for x in out.get("leftover") or [] if x.get("who") == "user" or selfdo.live_login(f"{x.get('step')} {x.get('blocked_on')}")]
        out.update(verdict="need_user" if his else "done", why=i18n.t("prompts.supervise.live_his"),
                   need=out.get("need") or "\n".join(str(x.get("step") or "") for x in his))
    return out


def no_live_codes(crit, job) -> list:
    """Rule 14: the checklist without items that demand such a code while he is away; one line says what holds instead."""
    kept = [c for c in crit if not selfdo.live_demand(c)]
    return crit if len(kept) == len(crit) or selfdo.at_hand(job) else kept + [i18n.t("prompts.supervise.live_item")]


def self_proof(job, out, final_text, body, log=None) -> dict:
    """Rule 11: an errand whose relay (FINAL_TEXT + BODY) says it went through without full key-step screenshots is
 sent back with what is missing. Initiative jobs only research and write drafts, so they are never errands."""
    if job.get("initiative"):
        return out
    asked = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    text = "\n".join(dict.fromkeys(t for t in (final_text or "", body or "") if t))
    if not proofshot.asks(asked) or not proofshot.claims(text) or proofshot.mail_proof(text) and mail_called(log):
        return out
    miss = proofshot.lacking(text)
    if not miss:
        return out
    out = dict(out, missing=(out.get("missing") or []) + [proofshot.missing_line(miss)], proof=miss[:8])
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=i18n.t("prompts.supervise.proof_why", miss=miss[0][:80]))
    return out


def self_look(job, out) -> dict:
    """Rule 15: visual work is not done before its last checkpoint passed (checkpoint.py); pictures still being looked
 at are waited for, a few minutes at most. A job that stops for the user before any picture exists is left alone."""
    if out.get("verdict") not in ("done", "need_user") or not checkpoint.card(job["id"]):
        return out
    if out["verdict"] == "need_user" and not checkpoint.rows_of(checkpoint.key_of(job["id"])):
        return out
    checkpoint.settled(job["id"])
    owes = checkpoint.lacking(job["id"])
    return dict(out, verdict="continue", need="", why=owes[:120], missing=(out.get("missing") or []) + [owes]) if owes else out


def self_done(job, out, final_text, body, log=None) -> dict:
    """Rule 12: a relay that says something is done must pass donecheck.verify (the one completion gate); else
 continue with what failed. Code jobs pass by themselves: their claims name no matter, errand or screenshot."""
    if job.get("initiative"):
        return out
    asked = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    text = "\n".join(dict.fromkeys(t for t in (final_text or "", body or "") if t))
    try:
        res = donecheck.verify(text, asked, by=job.get("id") or "", mail=mail_called(log))
    except Exception as e:                       # noqa: BLE001 the check itself broke: never pass on a broken check
        res = {"ok": False, "problems": [i18n.t("prompts.supervise.done_err", e=e)[:120]]}
    if res["ok"]:
        return out
    out = dict(out, missing=(out.get("missing") or []) + [donecheck.missing_line(res)], done_check=res["problems"][:8])
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=i18n.t("prompts.supervise.done_why", problems=res['problems'][0][:80]))
    return out


def self_do(out, final_text, job=None) -> dict:
    """Rule 4: a verdict whose evidence hands the user work an agent can do becomes continue (missing names it); such
 leftovers become the agent's."""
    left = out.get("leftover") or []
    mine = [x for x in left if isinstance(x, dict) and x.get("who") == "user" and selfdo.agent_can(x)]
    texts = [(job or {}).get("prompt") or ""] + [f.get("text") or "" for f in (job or {}).get("followups") or []]
    told = [t for t in texts if mailmode.MARK_SEND in t or mailmode.MARK_DRAFT in t]
    ordered = bool(told) and mailmode.MARK_DRAFT not in told[-1]                # he ordered the mail sent, his last word counts
    again = selfdo.resends(f"{final_text or ''}\n{out.get('need') or ''}") if ordered else []
    hits = selfdo.handoffs(final_text) + selfdo.handoffs(out.get("need")) + again + [x.get("step") or "" for x in mine]
    if not hits:
        return out
    for x in mine:
        x.update(who="agent", blocked_on="")
    out = dict(out, missing=(out.get("missing") or []) + [selfdo.missing_line(hits)], self_do=hits[:5])
    if out.get("verdict") in ("done", "need_user"):
        out.update(verdict="continue", need="", why=i18n.t("prompts.supervise.selfdo_why", hits=hits[0][:80]))
    return out


def used(job) -> int:
    """How many times the agent has been sent back to work."""
    return sum(1 for r in (job.get("supervise") or {}).get("rounds") or [] if r.get("sent"))


def ends(job, v) -> bool:
    """Does verdict V end JOB (record would neither wait nor send it back)?"""
    return bool(v) and v["verdict"] != "wait" and not (v["verdict"] == "continue" and used(job) < MAX_ROUNDS)


def record(job, v) -> bool:
    """Store verdict V on JOB in place (caller holds the lock); True when the agent should be sent back to work."""
    sup = job.setdefault("supervise", {"criteria": [], "rounds": [], "verdict": None, "cost": 0.0})
    sup["cost"] = (sup.get("cost") or 0) + (v.pop("cost", 0) or 0)
    if v["verdict"] == "wait":
        sup["waiting"] = v
        return False
    sup.pop("waiting", None)
    again = v["verdict"] == "continue" and used(job) < MAX_ROUNDS
    sup["rounds"].append(dict({k: v.get(k) for k in ("verdict", "missing", "need", "why", "leftover", "at")}, sent=again))
    sup["verdict"] = "continue" if again else ("unfinished" if v["verdict"] == "continue" else v["verdict"])
    return again


def nudge(job) -> str:
    """The supervisor message typed back to the agent after the last recorded `continue`."""
    r = (job.get("supervise") or {}).get("rounds", [{}])[-1]
    miss = "\n".join(f"{i}. {m}" for i, m in enumerate(r.get("missing") or [], 1)) or i18n.t("prompts.supervise.see_why")
    return (i18n.t("prompts.supervise.nudge", v1=job.get('key') or '-', used=used(job), MAX_ROUNDS=MAX_ROUNDS, why=r.get('why') or '', miss=miss))


def report_line(job) -> str:
    """One line for the chat report: what the supervisor concluded."""
    sup = job.get("supervise") or {}
    v, n = sup.get("verdict"), used(job)
    last = (sup.get("rounds") or [{}])[-1]
    more = i18n.t("server.supervise.after_n", n=n) if n else ""
    if v == "done":
        return i18n.t("server.supervise.passed", more=more)
    if v == "need_user":
        return i18n.t("server.supervise.needs_you", more=more, need=last.get('need') or last.get('why') or '')
    if v == "unfinished":
        return i18n.t("server.supervise.unfinished", n=n, join=i18n.t("server.supervise.sep").join(last.get('missing') or []) or last.get('why') or '')
    if v == "unchecked":
        return i18n.t("server.supervise.unchecked", why=last.get('why') or '')
    return ""
