#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Project dispatch: hand a task to the Claude Code agent of the project it belongs to, instead of AI Legion doing it.

AI Legion owns its own duties (Timeline, reminders, message digests, preferences). Anything that belongs to
a project (buying things -> an errands project, a course assignment -> a course project,...) is sent here. Each job runs

 claude -p PROMPT --dangerously-skip-permissions --model opus --effort medium [--session-id NEW | --resume SID]

with the project folder as its working directory, in a detached worker, so no terminal needs to be open and
nothing appears on screen. The session is saved in that project's history exactly like a terminal session:
`cd <project> && claude --resume <session>` (or `claude -c`) opens it in the normal UI.

 dispatch.py reopen NAME --purpose P --said "<his words>" an archived project, only on his own recent words (M0181)
 dispatch.py projects [--check] registry: name, folder, purpose, routes (--check: rule violations)
 dispatch.py sync register new project folders under scan_roots
 dispatch.py new NAME --purpose P [--route R]... [--alias A]...
 step 1 of brand-new work: create <projects root>/NAME (git init,
.gitignore, README) and register it; never dispatches. Step 2 is a
 separate `run NAME...` into it. A new project is never squeezed
 into a similar existing one.
 dispatch.py rename OLD NEW rename a project everywhere (registry.rename): folder, routing table (OLD
 stays an alias, so route / run by OLD still find it), MAP.md, other
 rows' purposes, path references in documents under doc_roots
 (listed, only those strings changed; bare mentions only listed). While a job, a background task
 or a process runs in the folder it is queued and carried out by the
 service once all of them have ended; never interrupts one.
 dispatch.py rename --list | --cancel OLD | --tick
 dispatch.py route "TEXT" which project(s) a request belongs to (keyword routes; also
 unregistered folders under scan_roots, flagged UNREGISTERED)
 dispatch.py run PROJECT "PROMPT" --background B --problem P --goal G [--new "WHY UNRELATED"]
 [--resume SESSION | --continue] [--origin CHANNEL:CHAT_ID] [--also "WHY DIFFERENT WORK"]
 the prompt goes out as brief: request + background / current limits or problems /
 goal (understood from the conversation) + the fixed RULES
 dispatch.py follow JOB "TEXT" --background B --problem P --goal G [--origin CHANNEL:CHAT_ID]
 a supplement / correction to JOB, handed to the agent already on it
 --also (run, follow): the matter's words were just handed to a job,
 and this is a different piece of work / says something new (twice.py)
 dispatch.py status [JOB] [--all] live jobs (or one job in full; --all adds finished history)
 dispatch.py tail JOB the job's latest assistant text so far
 dispatch.py abort JOB stop a job: its worker, claude and their children exit, status aborted
 dispatch.py restart JOB ["TEXT"] abort JOB, then continue its session as a new job with TEXT
 (default: continue everything from before): same context, fresh process

Registry: registry.py over dispatch/projects.local.json (personal paths, git-ignored; format in
projects.example.json) is the one routing table; routing, the chat prompt list and the web page all read it.
Jobs: tenthlegion/state/dispatch/<job>.json + <job>.log (raw stream-json). A job ends as done, failed or aborted, and its
processes are gone by then; a live record whose worker vanished (killed, service restart) is settled as aborted the
next time anyone reads the list. Each job carries `seq`, the lowest number not held by another live job of that
project ("daily-review · agent 1"): it only tells concurrent jobs apart and is reused once a job ends; history is
traced by job id. The AI Legion service reports finished jobs back to the chat they came from. There is no queue: every
job starts the moment it is dispatched, in parallel with everything else, and is told what its running siblings in
the same project are doing. Token cost is the trade-off (each live job is its own Opus session): the user dispatches
what he wants running now, so a job is never held back; once BUSY_WARN or more run at once, `run` prints a BUSY
line for AI Legion to relay instead. `queued` only lasts the instant between the record and its worker starting, or
while the governor holds the start (below).
Governor (governor.py, resource scheduling): how many agents actually run is set by this Mac's live headroom (memory, pressure,
swap, load per core), never a fixed cap. When it is tight one agent at a time is frozen (SIGSTOP, nothing cancelled)
and a job about to start waits before launching claude; once there is room they are resumed / released by
themselves. Frozen time does not count toward the run cap or the stall check. `governor [--dry]` shows it.
Front gate (frontgate.py): while the user works at the Mac (their own in-progress Timeline row, or they said not to take the foreground), a
call that takes the foreground (browser instance, WeChat UI send, keyboard / mouse) waits in a PreToolUse hook and its
job is frozen until he is free; `front status | quiet | open | allow JOB`, `pause JOB --front`.
New task or follow-up: a request that supplements or corrects a live job goes to that job's agent (`follow`, see
inbox.py: delivered in order between its tool calls, or as its next turn in the same session), not to a new agent.
`run` into a project that has live jobs therefore needs `--new` with the reason the request is unrelated; without it,
it refuses and lists the live jobs (`route` lists them too). The decision is stored on the job (`decision`).
Supervision (supervise.py): a job is not done because its agent stopped. Its request becomes an acceptance checklist
before it starts; each turn end waits for background work still running, then a verdict on the evidence sends the
agent back with what is missing (at most supervise.MAX_ROUNDS times) before the job is recorded done.
Liveness (liveness.py): a job that stops without ending its turn (API connection lost, silent stall, worker or claude
gone, timeout) is pushed on in the same session by its worker, or continued as a new job by the service's watcher
(recover_lost), within fixed limits; past them, or when it cannot be continued, the chat report says why in one line.
Patrol (patrol.py): every DISPATCH_PATROL_MIN minutes the service surveys all stuck work (unanswered permission
dialogs, jobs that ended unfinished or on a step for the user, held pending steps), pushes on what an agent can get past
and sends one digest of what only he can do; `patrol [--dry]` runs one round by hand.
Long-running tasks (longrun.py): what an agent leaves running past its turn (tmux, a GPU queue, a waiter daemon) is
registered with `longrun add`; the service's watcher pushes one chat line when it gets its resource, starts billing,
finishes, fails or loses it.
Standing (standing.py, standing dispatch): the lines of a registry row's `standing` are kept running all day: the service's
watcher starts a line's next round whenever it has no live job, and the web panel shows each line's state and
heartbeat; `standing status | on | off | pause [--hours N] | tick` (on / off = standing online / offline, persisted; pause
--hours = a timed hold of an on line; pause / resume without hours are aliases of off / on). A round takes only corrections to its own line; separate work
for the same project (e.g. opening the pages for his check of yesterday's applications) is a `run` of its own, which
the rounds do not block (topic_jobs); `status`, `route` and the SameTopic refusal mark rounds STANDING.
Outward gate: a `run` / `follow` whose task cancels or declines an interview, declines an offer,
withdraws, messages HR / a company or clicks a portal's reject button goes out only with the user's explicit words this
turn in --said; a leaning or no --said is refused before anything is
dispatched, telling AI Legion to ask him first; --no-outward "why" marks a task that sends nothing. Agents get the same
rule in SYSTEM_NOTE.
Skipping tests: every job is told whether it may; only --skip-tests with the user's own words grants it,
for that one matter. Words in --said that say it need a choice: --skip-tests or --tests-as-usual.
Credential-trial gate (credguard.py): a `run` / `follow` whose prompt or three points ask an agent to try, enumerate,
guess or construct credentials for an account login is refused before anything is dispatched (that wording trips the
model's cyber safeguard and once kept three sessions on the fallback model); logins go only through his own
channel (a face check, a code he types, a saved session).
Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import argparse
import atexit
import collections
import contextlib
import functools
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox  # noqa: E402 (follow-ups to running jobs)
import terminal  # noqa: E402 (the job runs in the real Claude Code terminal; its bytes are kept as is)
import jobfiles  # noqa: E402 (an ended job's.log /.tty gzipped into archive/YYYY-MM after 7 days, read transparently)
import checkpoint  # noqa: E402 (Checkpoint: visual work is looked at as a draft, before the render and when finished)
import supervise  # noqa: E402 (supervise: checklist at the start, verdict at every turn end, sent back until done)
import liveness  # noqa: E402 (liveness: a job that stopped without ending its turn is pushed on or resumed)
import longrun  # noqa: E402 (background long tasks: what an agent leaves running is registered, watched, reported in chat)
import handback  # noqa: E402 (takeover: a background task that failed goes back to the job that left it, and who has it is on record)
import drills  # noqa: E402 (drill: a tool rehearses the notice it sends AI Legion; kept as a receipt, nothing starts)
import pending  # noqa: E402 (held steps: steps a finished job left undone are kept, watched and brought back)
import patrol  # noqa: E402 
import approval  # noqa: E402 (permission approval: a permission dialog is shown on the web page and answered from there)
import toolset  # noqa: E402 (MCP scoping: a job starts only the MCP servers its task needs)
import waitguard  # noqa: E402 
import eta  # noqa: E402 (how long a project's jobs take: a short one of his is finished first)
import governor  # noqa: E402 (resource governor: agents are paused / held when this Mac is tight and resumed once it has room)
import frontgate  # noqa: E402 
import submodel  # noqa: E402 (no subagent on a small model: the hook, and the mod every claude loads, 12/22)
import jobname  # noqa: E402 (short title: every job's short name, shown by every form instead of its prompt)
import scheduled  # noqa: E402 (timed dispatch: run --at keeps the job on disk, the service starts it at that time)
from scheduled import localtz  # noqa: E402 
from core import home as jvhome  # noqa: E402 (the data root)
from core import veil  # noqa: E402 
from core import ctxbudget  # noqa: E402 (when an agent compacts, and what it must not lose then)
import ai  # noqa: E402 (which AI runs the agents and the small judgements: one setting, ai/README.md)
from core import i18n, owner  # noqa: E402 (interface language: the relay and the brief follow `language` in config)
from core import steady  # noqa: E402 (the record lock is taken all the time: opened without a write)
from core import privacy  # noqa: E402 (no agent opens System Settings: `open` shim and flag in its environment)
import blocked  # noqa: E402 
import selfdo  # noqa: E402 (self-do: logins, codes, lookups are the agent's; only face / payment / signing go to the user)
import deliver  # noqa: E402 
import told  # noqa: E402 (what he is told about a finished job: {result, ask}, written once as it ends, M0191)
import outward  # noqa: E402 
import mailmode  # noqa: E402 
import sendguard  # noqa: E402 (mail channel: outward mail only from Outlook via Graph; its MAIL_RULE goes into SYSTEM_NOTE)
import probability  # noqa: E402 
import proofshot  # noqa: E402 
import requirements  # noqa: E402 (requirements roll-up: this matter's and like matters' earlier requirements, in the prompt and checked)
import donecheck  # noqa: E402 (completion check: a done claim needs a verified proof; its RULE goes into SYSTEM_NOTE)
import credguard  # noqa: E402 (account login: no dispatch asks an agent to try credentials; cyber safeguard)
import accountswitch  # noqa: E402 (resume after account switch: an old account's session continues only across an explicitly mentioned switch)
import twice  # noqa: E402 (one matter, one job: a second lane's dispatch or supplement of the same words is refused)
import whichai  # noqa: E402 (a conversation switched to another AI gives its tasks to it, never one the default AI declined)
import wechatduty  # noqa: E402 (who sends the WeChat message: never the agent; this is stated when the work is handed out, and AI Legion sends it after the work)
import unkept  # noqa: E402 (an incognito chat's own tasks: nothing of them is recorded, README 4.3 item 16)
import testskip  # noqa: E402 
import standing  # noqa: E402 (standing dispatch: a project kept running all day as a dispatched agent, shown on the panel)
import registry  # noqa: E402 (the routing table)
from registry import (DispatchError, REGISTRY, _key, _mentions, project, projects, active_projects, route,  # noqa: E402,F401
                      scan_roots, sync, unregistered)

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
WORKSPACE = TENTHLEGION.parent
STATE = Path(os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch"))
TZ = localtz.STORE      # record clock (config record_timezone)
BUSY_WARN = int(os.environ.get("DISPATCH_BUSY_WARN") or 6)   # this many live jobs -> `run` warns (token cost), never queues
JOB_TIMEOUT_MIN = float(os.environ.get("DISPATCH_TIMEOUT_MIN") or 180)   # run cap of a job gone quiet; one at work goes on (liveness 5)
RESUME_HOURS = 24          # an unfinished job stays a follow target ("continue") this long after it stopped
STOP_GRACE_SEC = 10        # SIGTERM -> SIGKILL grace when stopping a job's processes
LIVE = ("queued", "running")
ENDED = ("done", "failed", "aborted")
MODEL = "opus"             # alias that always tracks the newest Opus release
EFFORT = "medium"          # thinking effort for every dispatched agent; pinned so no settings file decides it


def effort_for(prompt) -> str:
    """Medium floor; only a hard task's own words raise this one job."""
    from ai import effort
    return effort.choose("dispatch", prompt or "")
# Follow or split off: the one wording of the urgency rule, shown to both deciders (router classifier, chat session).
# A fix for a wrong answer in a document the user was working through was once followed into the project's
# job 1, which was still reformatting that document, so the fix waited behind it and the user's work stalled.
URGENT_RULE = (
    i18n.t("prompts.dispatch.urgent_rule")
)
FOLLOW_LINE = "DISPATCH_FOLLOW "  # `follow` prints this + JSON {id, project, seq, n}: the follow-up went into a live job
JOB_LINE = "DISPATCH_JOB "  # `run` also prints this + JSON {id, project, seq}: the web page links the Bash step to the job

# Every dispatch carries four points: the first three come from the conversation, RULES never changes.
BRIEF = (("background", i18n.t("prompts.dispatch.brief_background")), ("problem", i18n.t("prompts.dispatch.brief_problem")), ("goal", i18n.t("prompts.dispatch.brief_goal")))
RULES = i18n.t("prompts.dispatch.rules")

MEDIA_TOOL = Path(__file__).resolve().parents[2] / "skills" / "daily-check" / "media.py"
# an agent asked to analyse a picture gets the original, and AI Legion's reading is only a label.
IMAGES_NOTE = (i18n.t("prompts.dispatch.images_note"))

# the user net-fallback's test went in and out of the hotspot for 177 s and left this Mac
# offline about 100 s while the phone was out of range.
NETWORK_NOTE = (
    f"Network-switching tests: before any test that can cut this Mac off or slow its "
    "network (switching to a hotspot or another Wi-Fi, changing network settings, a proxy or the VPN), write down what "
    "you are testing, how you will get back (the exact command that restores the original network) and a time limit. "
    "When the network you switched to is poor or gone, switch back to the original network at once, judge whether "
    "that network itself is the problem, note what you saw, and do not try it again and again.")

# the user AI Legion's records hold codes for where he is in one region and its network.
VEIL_NOTE = (
    i18n.t("prompts.dispatch.veil_note"))

SYSTEM_NOTE = (
    i18n.t("prompts.dispatch.system_note", RULE=selfdo.RULE, RULES=RULES, RULE2=outward.RULE, RULE3=mailmode.RULE, MAIL_RULE=sendguard.MAIL_RULE, RULE4=probability.RULE, RULE5=proofshot.RULE, RULE6=donecheck.RULE, NETWORK_NOTE=NETWORK_NOTE, VEIL_NOTE=VEIL_NOTE, RULE7=waitguard.RULE))
SUBAGENT_MODEL = "opus"    # what an agent's Agent-tool subagents run on unless it picks another (CLAUDE_CODE_SUBAGENT_MODEL)
# the user a job that changed the service's code reported "takes effect after the service restarts, I did not restart it".
DEPLOY_NOTE = (
    i18n.t("prompts.dispatch.tenthlegion_note"))


# A point that says nothing: no dispatch goes out with one.
EMPTY_POINTS = tuple(i18n.pattern("patterns.dispatch.empty_points").split("|")) + ("n/a", "none", "todo", "tbd")


def deploy_note(job) -> str:
    """DEPLOY_NOTE for a job working on this repository (the service's own code), else nothing."""
    try:
        return DEPLOY_NOTE if Path(job.get("cwd") or "").resolve() == WORKSPACE.resolve() else ""
    except OSError:
        return ""


def brief_missing(background="", problem="", goal="") -> list:
    """Labels of the three points that are empty or a placeholder; dispatch refuses while any is."""
    out = []
    for (_, label), value in zip(BRIEF, (background, problem, goal)):
        v = " ".join((value or "").split()).strip("\u3002.\uff1a:\uff08\uff09() -\u2014")
        if not v or v.lower() in i18n.pattern("patterns.dispatch.empty_words").split("|") or any(w in v.lower() for w in EMPTY_POINTS):
            out.append(label)
    return out


def lang_word() -> str:
    """The reply language as prompts name it: "Chinese" for zh (the wording before i18n), else its English name."""
    return "Chinese" if i18n.is_zh() else i18n.NAMES.get(i18n.lang(), "English")


PARALLEL = re.compile(r"Parallel subagents:.*?(?=\n\n|\Z)", re.S)


def system_note(parallel=True) -> str:
    """SYSTEM_NOTE with the relay language following the interface language (core/i18n.py), plus its reply rule.
 PARALLEL false: the AI behind the job has no parallel helpers AI Legion lets through, so the fan-out paragraph becomes one
 telling it to work alone instead of trying again and again; "codex": Codex's own helpers (spawn_agent), not Agent."""
    note = SYSTEM_NOTE if i18n.is_zh() else SYSTEM_NOTE.replace("write it in Chinese,", f"write it in {lang_word()},")
    if parallel == "codex":
        from ai import gate as ai_gate
        note = PARALLEL.sub(lambda _: ai_gate.HELPERS_ON, note, count=1)
    note = note if parallel else PARALLEL.sub(lambda _: i18n.t("prompts.dispatch.no_parallel"), note, count=1)
    return "\n\n".join((note, i18n.t("prompts.dispatch.screen_note"), proofshot.MAIL_RULE, i18n.reply_rule()))


def brief(request, background="", problem="", goal="", follow=False, images=()) -> str:
    """REQUEST followed by background / current constraints or problems / goal / rules, one line each. All three points are required, for a
 follow-up too (the agent sees nothing else); a missing one raises instead of going out as a placeholder. A
 follow-up has no rules line: the job's system note carries RULES on every turn. IMAGES (original files) are handed
 over as files, with AI Legion's reading of them marked as an annotation only."""
    missing = brief_missing(background, problem, goal)
    if missing:
        raise DispatchError(f"not dispatched: {' / '.join(missing)} missing or empty. Understand the conversation and "
                            f"write them (in {lang_word()}, concrete), or ask {owner.ref()}; never dispatch without them")
    lines = [request.strip()]
    for (_, label), value in zip(BRIEF, (background, problem, goal)):
        lines.append(i18n.t("prompts.dispatch.brief_line", label=label, join=' '.join(value.split())))
    if images:
        lines.append(IMAGES_NOTE.format(n=len(images), paths="\n".join(f"- {Path(i).resolve()}" for i in images),
                                        crops=MEDIA_TOOL))
    return "\n".join(lines + ([] if follow else [i18n.t("prompts.dispatch.brief_rules", RULES=RULES)]))


def handed_brief(a, follow=False) -> str:
    """The one place `run` and `follow` turn their arguments into a prompt: images checked, the gate (an
 irreversible outward action needs the user's explicit words this turn in --said, else it is refused before anything
 is dispatched; credguard refuses credential-trial wording first; his yes to AI Legion's own outward question, read
 from the chat log, counts for that one question, outward rule 7), his words / the waiver handed on so the agent
 can check too, then brief."""
    check_images(a.image)
    task = a.text if follow else a.prompt
    why = credguard.refusal("\n".join(str(v or "") for v in (task, a.background, a.problem, a.goal)))
    if why:
        raise DispatchError(why)
    asked = outward.asked_before(a.said)
    why = outward.refusal(f"{a.text if follow else a.prompt}\n{a.goal}", a.said, a.no_outward, asked)
    if why:
        raise DispatchError(why)
    try:
        tests = testskip.handed(task, a.said, a.skip_tests, a.tests_as_usual, jobs=[a.job] if follow else ())
    except ValueError as e:
        raise DispatchError(str(e))
    request = "\n".join([(a.text if follow else a.prompt).strip()] + outward.lines(a.said, a.no_outward, asked) + tests)
    return brief(request, a.background, a.problem, a.goal, follow=follow, images=a.image)


def check_images(paths):
    missing = [p for p in paths if not Path(p).is_file()]
    if missing:
        raise DispatchError(f"--image file not found: {', '.join(missing)}")


class Aborted(Exception):
    pass


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- registry

registry_prompt = registry.prompt_rows   # the chat prompt's project list, generated from the one table


# ---------------------------------------------------------------- jobs

def job_path(job_id):
    return STATE / f"{job_id}.json"


_READ_CACHE: "OrderedDict" = None   # path -> ((ino, mtime_ns, size), marshal of the plain record), newest last
_READ_LOCK = threading.Lock()
READ_CACHE_N = 1024                 # records kept decoded; the overseer's round reads ~900 chain records several times


def read_job(job_id) -> dict:
    """The plain record, a fresh copy each call. An unchanged file comes from a stat-keyed
 cache: the overseer's rounds re-read and re-decoded the same records ~360 times a second."""
    global _READ_CACHE
    import marshal
    p = job_path(job_id)
    try:
        st = p.stat()
    except FileNotFoundError:
        raise DispatchError(f"no job {job_id}")
    key, sig = str(p), (st.st_ino, st.st_mtime_ns, st.st_size)
    with _READ_LOCK:
        if _READ_CACHE is None:
            from collections import OrderedDict
            _READ_CACHE = OrderedDict()
        hit = _READ_CACHE.get(key)
        if hit is not None and hit[0] == sig:
            _READ_CACHE.move_to_end(key)
            return marshal.loads(hit[1])
    job = _read_plain(p, job_id)
    data, seen = marshal.dumps(job), _JOBS_CACHE.get(key)
    if seen and seen[0] == sig[1:] and seen[1] == data:
        data = seen[1]          # an unsealed record is the same bytes in both caches: keep one copy
    with _READ_LOCK:
        _READ_CACHE[key] = (sig, data)   # sig taken before the read: a newer file is read again next time
        _READ_CACHE.move_to_end(key)
        while len(_READ_CACHE) > READ_CACHE_N:
            _READ_CACHE.popitem(last=False)
    return job


def _read_plain(p, job_id) -> dict:
    try:
        job = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DispatchError(f"no job {job_id}")
    if veil.sealed(job.get("_sealed")):
        try:
            return veil.unseal(job["_sealed"], f"job:{job_id}")
        except Exception:
            job.pop("_sealed", None)     # no key here: the coded record is still a working record
    return job


def write_job(job):
    """Written with plain phrases as codes; when anything was coded, the plain record rides along
 sealed in `_sealed`, so read_job hands every reader (and the agent's own prompt) the original."""
    STATE.mkdir(parents=True, exist_ok=True)
    job = {k: v for k, v in job.items() if k != "_sealed"}
    plain = json.dumps(job, ensure_ascii=False, indent=1)
    text = veil.text(plain, wait=True)
    if text != plain:
        try:
            job["_sealed"] = veil.seal(job, f"job:{job['id']}")
            text = veil.text(json.dumps(job, ensure_ascii=False, indent=1))
        except Exception:
            pass
    tmp = job_path(job["id"]).with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, job_path(job["id"]))


@contextlib.contextmanager
def locked():
    """The one lock every read-modify-write of a job record takes (flock: not re-entrant within a process). Held for
 milliseconds, so a wait past LOCK_STUCK_SEC means its holder is stopped (freed) or hung (LOCK_MAX_SEC: an error)."""
    STATE.mkdir(parents=True, exist_ok=True)
    with steady.lock(STATE / ".lock") as fh:
        t0 = checked = time.monotonic()
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                now = time.monotonic()
                if now - t0 > LOCK_MAX_SEC:
                    raise DispatchError(f"{STATE / '.lock'} held for {LOCK_MAX_SEC} s by {lock_users()}")
                if now - checked > LOCK_STUCK_SEC:
                    checked = now
                    free_stopped(lock_users())
                time.sleep(0.02)
        yield


LOCK_STUCK_SEC, LOCK_MAX_SEC = 2, 120


def lock_users() -> dict:
    """{pid: ps state} of the other processes that have the record lock's file open: its holder and whoever waits."""
    try:
        pids = subprocess.run(["lsof", "-nPw", "-t", str(STATE / ".lock")], capture_output=True, text=True, timeout=10).stdout.split()
        pids = [p for p in pids if int(p) != os.getpid()]
        out = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(pids)], capture_output=True, text=True, timeout=10).stdout if pids else ""
    except (OSError, subprocess.SubprocessError):
        return {}
    return {int(f[0]): f[1] for f in (line.split() for line in out.splitlines()) if len(f) == 2}


def free_stopped(users):
    """Let the stopped ones among USERS go on, so a frozen holder gives the lock back; the governor stops them again."""
    for pid, stat in users.items():
        if stat.startswith("T"):
            print(f"dispatch: the record lock was held by stopped pid {pid}; continued it", file=sys.stderr, flush=True)
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGCONT)


def update_job(job_id, **fields) -> dict:
    with locked():
        job = read_job(job_id)
        job.update(fields)
        write_job(job)
        return job


_JOBS_CACHE: dict = {}      # path -> ((mtime_ns, size), marshal bytes); the panel once re-parsed ~2000 records every 2 s
JOBS_IDLE_S = 300.0         # a record nobody asked for in this long leaves _JOBS_CACHE: one reading of all ~3200 (the patrol's, every
                            # 20 min) kept 91 MB of the service's memory for good (M0007, 2026-12-29)
_ASKED = [set(), 0.0]       # [records asked for since, when idle ones were last let go]
_INDEX: dict = {}           # path -> ((mtime_ns, size), slim row), see job_index
_INDEX_LIST = [None, []]    # [signature of every file, rows newest first, (folder, its mtime), when scanned]
INDEX_RESCAN_S = 5.0        # an unchanged folder is trusted this long (an in-place patch, e.g. a veil sweep, shows after)
INDEX_KEYS = ("id", "project", "status", "created", "started", "finished", "seq", "pid", "claude_pid", "origin",
              "paused_secs", "session", "notified")
_ONCE = threading.local()   #.memo of the running one_read block: path -> (sig, decoded record)


_Seen = collections.namedtuple("_Seen", "st_mtime_ns st_size")     # what the index saw of a file, for _cached


def _let_go(now=None):
    """Drops the records nobody asked for since the last look, at most once in JOBS_IDLE_S."""
    now = time.monotonic() if now is None else now
    if now - _ASKED[1] < JOBS_IDLE_S:
        return
    asked, _ASKED[0], _ASKED[1] = _ASKED[0], set(), now
    for k in [k for k in list(_JOBS_CACHE) if k not in asked]:
        _JOBS_CACHE.pop(k, None)


def _cached(p, st=None, asked=True):
    """A fresh copy of record P (listing form: coded, no sealed blob) through the stat-keyed cache; None if unreadable.
 ASKED=False: read in passing by a look at all of them, which keeps none in the cache."""
    import marshal
    key = str(p)
    if asked:
        _ASKED[0].add(key)
    try:
        st = st or os.stat(p)
        sig = (st.st_mtime_ns, st.st_size)
        hit = _JOBS_CACHE.get(key)
        if hit is None or hit[0] != sig:
            rec = json.loads(Path(p).read_text(encoding="utf-8"))
            rec.pop("_sealed", None)     # listings show the coded record; read_job gives the plain one
            data, read = marshal.dumps(rec), (_READ_CACHE or {}).get(key)
            hit = (sig, read[1] if read and read[0][1:] == sig and read[1] == data else data)     # one copy for both caches
            _JOBS_CACHE[key] = hit
        return marshal.loads(hit[1])
    except (OSError, ValueError):
        return None


@contextlib.contextmanager
def one_read():
    """Within this block, on this thread, all_jobs decodes a record once and again only when its file changed; callers
 get shallow copies and never change a nested value in place. 2026-12-16: the watcher's round decoded all ~2000
 records three times, and twice more per held start each minute, 13-16 % of a core."""
    if getattr(_ONCE, "memo", None) is not None:
        yield
        return
    _ONCE.memo = {}
    try:
        yield
    finally:
        _ONCE.memo = None


def _all_once(memo) -> list:
    out = []
    for row in job_index():
        p = f"{STATE}/{row['id']}.json"
        sig, hit = (_INDEX.get(p) or (None,))[0], memo.get(p)
        if hit is None or sig is None or hit[0] != sig:
            hit = memo[p] = (sig, _cached(p, sig and _Seen(*sig), asked=False))      # the index has just looked at the file
        if hit[1] is not None:
            out.append(dict(hit[1]))
    return out


def recent_jobs(hours=48, also=()) -> list:
    """all_jobs without the history: live jobs, records written in the last HOURS, ALSO by id, and what those continue
 or make way for, newest first. The watcher's round every 15 s needs no more, and decoding all 2,909 records took
 195 MB each time, out of the compressor again on a full Mac."""
    _let_go()
    memo, cut = getattr(_ONCE, "memo", None), time.time() - hours * 3600
    rows = {r["id"]: r for r in job_index()}
    want = [i for i, r in rows.items() if r["status"] in LIVE or r["mtime"] >= cut] + [i for i in also if i in rows]
    out = {}
    while want:
        jid = want.pop()
        if jid in out or jid not in rows:
            continue
        p = f"{STATE}/{jid}.json"
        sig, hit = (_INDEX.get(p) or (None,))[0], memo.get(p) if memo is not None else None
        if hit is None or sig is None or hit[0] != sig:
            hit = (sig, _cached(p, sig and _Seen(*sig)))
            if memo is not None:
                memo[p] = hit
        if hit[1] is None:
            continue
        j = out[jid] = dict(hit[1])
        live = j.get("liveness") or {}
        want += [i for i in ((j.get("decision") or {}).get("of"), j.get("follows"), live.get("from"), (j.get("paused") or {}).get("for"),
                             j.get("resumed_as"), live.get("resumed_as"),
                             *(f["via"].split(":", 1)[1] for f in j.get("followups") or [] if (f.get("via") or "").startswith("continued:"))) if i]
    return sorted(out.values(), key=lambda j: j["created"], reverse=True)


def all_jobs() -> list:
    """Every job record, newest first; unchanged files come from a stat-keyed cache, each call gets fresh copies. Costs
 ~0.3-1 s of GIL time over ~2000 records (decoding them all): frequent callers use job_index + jobs_named, a round
 that asks several times runs inside one_read."""
    if not STATE.exists():
        return []
    if getattr(_ONCE, "memo", None) is not None:
        return _all_once(_ONCE.memo)
    out, seen = [], set()
    for p in STATE.glob("J*.json"):
        rec = _cached(p, asked=False)
        if rec is not None:
            out.append(rec)
            seen.add(str(p))
    for gone in [k for k in list(_JOBS_CACHE) if k not in seen]:
        _JOBS_CACHE.pop(gone, None)
    return sorted(out, key=lambda j: j["created"], reverse=True)


def job_index() -> list:
    """Slim rows (INDEX_KEYS + `mtime`) of every job, newest first; only changed files are parsed, and the same list is
 returned while no file changed. Shared and read-only: never mutate a row. the panel's two
 all_jobs per 2 s held the GIL ~1.3 s and starved the web event loop (/api/auth/state 8-15 s)."""
    try:
        dmt = STATE.stat().st_mtime_ns
    except OSError:
        return []
    if _INDEX_LIST[0] is not None and _INDEX_LIST[2:] and _INDEX_LIST[2] == (str(STATE), dmt) \
            and time.monotonic() - _INDEX_LIST[3] < INDEX_RESCAN_S:
        return _INDEX_LIST[1]           # records are replaced whole (write_job), which moves the folder's mtime
    rows, sigs, seen = [], [], set()
    with os.scandir(STATE) as it:
        ents = [e for e in it if e.name.startswith("J") and e.name.endswith(".json")]
    for e in ents:
        key = e.path
        try:
            st = e.stat()
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        hit = _INDEX.get(key)
        if hit is None or hit[0] != sig:
            try:
                with open(key, encoding="utf-8") as fh:
                    rec = json.load(fh)
            except (OSError, ValueError):
                continue
            row = {k: rec.get(k) for k in INDEX_KEYS}
            row["mtime"] = st.st_mtime
            hit = _INDEX[key] = (sig, row)
        rows.append(hit[1])
        sigs.append((key, sig))
        seen.add(key)
    for gone in [k for k in list(_INDEX) if k not in seen]:
        _INDEX.pop(gone, None)
    sigs.sort()
    if _INDEX_LIST[0] != sigs:
        _INDEX_LIST[:2] = [sigs, sorted(rows, key=lambda j: j.get("created") or "", reverse=True)]
    _INDEX_LIST[2:] = [(str(STATE), dmt), time.monotonic()]
    return _INDEX_LIST[1]


def jobs_named(ids) -> list:
    """Fresh full records (listing form, as all_jobs) of IDS, in that order; missing ones left out."""
    out = []
    for jid in ids:
        rec = _cached(job_path(jid))
        if rec is not None:
            out.append(rec)
    return out


def free_seq(project_name, keep=None) -> int:
    """KEEP (the number of the job being continued: one matter, one number) unless a live job of the project holds it,
 else the lowest number >= 1 none holds (ended jobs give theirs back). Hold locked."""
    taken = {j.get("seq") for j in job_index() if j["project"] == project_name and j["status"] in LIVE}
    if keep and keep not in taken:
        return keep
    n = 1
    while n in taken:
        n += 1
    return n


def job_seq(job) -> int:
    return job.get("seq") or 0


def _gone(job) -> bool:
    """A live record whose worker process no longer exists (pid None only happens for an instant inside submit)."""
    return job["status"] in LIVE and bool(job.get("pid")) and not pid_alive(job["pid"])


def _settle(job) -> dict:
    """Mark a vanished job aborted; the caller kills what it left behind once the lock is free. Hold locked."""
    last = (job.get("progress") or "").strip()
    job.update(status="aborted", finished=now_iso(), liveness=dict(job.get("liveness") or {}, lost="vanished"),
               result=i18n.t("server.dispatch.gone") + (i18n.t("server.dispatch.last_out", last=last[-400:]) if last else ""))
    write_job(job)
    return job


def note_liveness(job_id, **fields) -> dict:
    """Merge FIELDS into the job's `liveness` record (pushes, lost, resumes,...)."""
    with locked():
        job = read_job(job_id)
        job["liveness"] = dict(job.get("liveness") or {}, **fields)
        write_job(job)
        return job


def quota_elsewhere(job) -> bool:
    """JOB stopped on the usage limit of an AI that is no longer the one chosen for agents (after Claude was chosen again): it is continued, never put to the user for a decision."""
    sid = job.get("session") or job.get("resume") or ""
    if job.get("ai"):                       # his choice for this job: its limit is told, never taken over by the default AI
        return False
    owner = (ai.store.session(sid) if sid else {}) or {}
    try:
        now = ai.store.route("dispatch")
    except Exception:           # noqa: BLE001 no AI ready: nothing to continue on
        return False
    return (owner.get("provider") or "claude") != now.provider


def quota_closed(job, now) -> bool:
    """JOB waits for its own AI's plan to reset: no retry before then, unless another AI is chosen now."""
    return liveness.quota_wait(job, now) and not quota_elsewhere(job)


def recover_lost(job):
    """Continue the session of a job whose worker or claude was lost or that timed out (not one AI Legion stopped) as a new
 job, at most liveness.resume_cap times along one chain (no cap for a standing round's timeout while its line wants
 a round). Returns the continuation record, or None (report it)."""
    lv, why = job.get("liveness") or {}, liveness.end_reason(job)
    if why == ("quota", False) and quota_elsewhere(job):
        why = ("quota", True)                           #: the AI chosen now takes it over (ai/shim.py handback)
    if not why or not why[1] or continued_to(job):
        return None
    cap = liveness.resume_cap(job, why[0])
    if cap is not None and lv.get("resumes", 0) >= cap:
        return None
    if job.get("standing") and not standing.wants(sys.modules[__name__], job["standing"]):
        return None                                     # off-hours / paused line: the round just ends
    if lv.get("lost") != why[0]:
        job = note_liveness(job["id"], lost=why[0])     # resume_text / notice_text name the reason from the tag
    n = lv.get("resumes", 0) + 1
    unsent = i18n.t("prompts.dispatch.lost_msgs", lost=job["unsent"]) if job.get("unsent") else ""
    nxt = follow(job["id"], liveness.resume_text(job, n) + unsent)["continued"]
    if not nxt:
        return None
    nxt = note_liveness(nxt["id"], resumes=n, **{"from": job["id"]})
    note_liveness(job["id"], resumed_as=nxt["id"])
    update_job(job["id"], notified=True)
    return nxt


def account_gate(job_id, job, stuck=False, prompt=None):
    """Before JOB goes on in a session of an earlier sign-in (accountswitch): "" when it is the same account, ACCOUNT when
 he spoke of this switch (work_terminal then answers its dialog, -p takes the option), else the job itself re-homed:
 a new session of the account signed in now, handed the original task, his words and the last round's result
."""
    registry.check_job(job)  # every launch, reconnects and account changes included
    now = accountswitch.state(job["cwd"], job.get("resume"), stuck=stuck)
    if now != "ask":
        return ACCOUNT if stuck or now == "allowed" else ""
    return rehome(job_id, job, prompt)


def rehome(job_id, job, prompt=None) -> dict:
    """JOB's session belongs to an account he left: a fresh session id, the chain's task and last result put before this
 round (once; a prompt already handed over keeps its text), written on the record. Returns the job to run."""
    old = job.get("resume") or job.get("session") or ""
    cur = read_job(job_id)
    this = cur.get("prompt") or job.get("prompt") or ""
    said = job.get("prompt") if prompt is None else prompt
    if said and said != this and said != i18n.t("prompts.account.resume") and said not in this:
        this += "\n\n[Then:]\n" + said           # a follow-up typed into the stopped session is not lost
    if not cur.get("handover"):
        parts = handover_parts(job_id, old, "[AI Legion: this task's session belongs to a Claude account the user has since left; it "
                               "goes on here in a new session of the account signed in now, without its memory. The original "
                               "task, his words in it, and what the last round reported follow; check the files before going on.]")
        this = "\n\n".join([*parts, "[This round:]\n" + this])
    sid = str(uuid.uuid4())
    moved = ((cur.get("rehomed") or []) + [{"at": now_iso(), "from": old}])[-10:]
    log_line = {"type": "system", "subtype": "account_rehome", "from": old, "session": sid}
    print(json.dumps(log_line), flush=True)
    return update_job(job_id, prompt=this, resume=None, session=sid, handover=cur.get("handover") or "account", rehomed=moved)


def account_tick() -> list:
    """Jobs stopped by an account switch go on in their own sessions once he spoke of it; until then he is asked once.
 Returns [(origin, chat line)]."""
    def may(jid):            # every one goes on now: a switch he did not speak of re-homes it (account_gate)
        try:
            job = read_job(jid)
        except DispatchError:
            return None
        return None if continued_to(job) or job["status"] in LIVE else "same"
    out = []
    for it in accountswitch.due(may):
        job = read_job(it["id"])
        try:
            nxt = follow(it["id"], i18n.t("prompts.account.resume") + "\n\n" + it["prompt"])["continued"]
            update_job(it["id"], notified=True)
            out.append((job.get("origin"), i18n.t("server.account.resumed", project=job["project"], seq=job.get("seq") or "?", id=nxt["id"])))
        except (DispatchError, TypeError) as e:
            out.append((job.get("origin"), i18n.t("server.account.resume_failed", project=job["project"], seq=job.get("seq") or "?", e=e)))
    return out          # no question to him any more (accountswitch.notices: only the chat lane's own record)


def pending_capture(job) -> list:
    """On a job's end (dispatch watcher): settle the pending item it worked on, keep its leftovers; chat lines."""
    return pending.capture(STATE, job, sys.modules[__name__])[1]


def pending_tick(ended, judge=None, ask=True) -> list:
    """After jobs ENDED: ask the judge which open items they unblocked or already did, then bring every ready item back
 into its own job's session. Steps only the user can do are asked in the chat, never held and never reminders
 (pending.migrate), all new ones in one message per chat, each once (pending.asks; ASK=False leaves them to the
 caller, the patrol's digest); a resumed step whose job ended without settling it is settled now (pending.sweep).
 Returns [(origin, chat line)]."""
    out, again = pending.duty_notices(STATE) + pending.migrate(STATE) + pending.sweep(STATE, read_job, continued_to, ENDED, sys.modules[__name__]), []
    for jid in pending.retry(STATE):
        with contextlib.suppress(OSError, ValueError, KeyError):
            again.append(read_job(jid))
    for job in again + list(ended):
        waiting = [it for it in pending.items(STATE) if it["status"] == "open" and it["job"] != job["id"]
                   and (it.get("blocked_on") or it["who"] == "user") and job["id"] not in (it.get("from_jobs") or [])]
        if not waiting or job.get("status") not in ("done", "failed"):
            continue
        try:
            ans = supervise._ask(judge or supervise.judge_bin(claude_bin()), pending.UNBLOCK_SYSTEM,
                                 pending.judge_request(waiting, job), pending.UNBLOCK_SCHEMA)
        except Exception:                            # noqa: BLE001 (checked again on the next tick)
            pending.retry(STATE, add=job["id"])
            continue
        for it, state, why in pending.apply_verdicts(STATE, waiting, job, ans):
            if state == "done":
                out.append((it.get("origin"), pending.notice_done_elsewhere(it, job, why)))
    out += pending.hold_back(STATE)                  # rule 14: only his word starts a send / a paused line
    for it in sorted(pending.items(STATE), key=pending.priority):
        if not pending.ready(it) or pending.retired(it, sys.modules[__name__]):
            continue
        it["tries"] = it.get("tries", 0) + 1
        try:
            r = follow(it["job"], pending.resume_text(it))
        except DispatchError as e:
            it["status"] = "stuck"
            pending.save(STATE, it)
            out.append((it.get("origin"), i18n.t("server.dispatch.pending_lost", project=it['project'], step=it['step'], e=e)))
            continue
        target = read_job((r["continued"] or r["job"])["id"])
        # Several steps may go back into one job in a tick (the later ones join it as follow-ups): it keeps them all.
        update_job(target["id"], pending_item=target.get("pending_item") or it["id"],
                   pending_items=sorted(set(target.get("pending_items") or []) | {it["id"]}))
        it.update(status="resumed", resumed_as=target["id"])
        pending.save(STATE, it)
        out.append((it.get("origin"), pending.notice_resumed(it, target["id"])))
    out += pending_duties()
    return out + (pending.asks(STATE) if ask else [])


DUTY_TIMEOUT_S = int(os.environ.get("DISPATCH_DUTY_TIMEOUT_S") or 600)


def run_duty(it) -> dict:
    """AI Legion itself on one duty step (pending rule 9, and rule 16's steps he handed to AI Legion): claude -p in this
 workspace (its CLAUDE.md, skills, Notes and reminder tools), behind the chat session's guard hook, no session kept;
 returns the DUTY_SCHEMA answer."""
    try:
        job = read_job(it["job"])
    except (DispatchError, OSError, ValueError, KeyError):
        job = {}
    hook = {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).with_name('guard.py')))}",
            "timeout": 20}
    settings = {"hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [hook]}]}}
    import wechatguard
    wechatguard.merge(settings["hooks"], sys.executable)
    import acctguard            # no password reset / change on his accounts without his words
    acctguard.merge(settings["hooks"], sys.executable)
    submodel.merge(settings["hooks"], sys.executable)
    env = privacy.guarded({k: v for k, v in os.environ.items() if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")})
    env.update(submodel.env())
    sendguard.merge(settings["hooks"], sys.executable)      # whatever its kind: no mail without his words
    if it.get("kind") == "authorized":
        env["TENTHLEGION_WECHAT_DUTY"] = it["id"]
    # A step he handed to AI Legion (pending rule 16, e.g. a WeChat send) gets the MCP servers it needs; others get none.
    mcp = toolset.flags(WORKSPACE, toolset.servers(WORKSPACE, it.get("tools_for") or it.get("step") or "")) if it.get("kind") == "authorized" else []
    cmd = [os.environ.get("DISPATCH_DUTY_BIN") or claude_bin("dispatch"), "-p", pending.duty_request(it, job) + i18n.t("prompts.told.duty"), "--effort", "medium", "--model", "opus",
           "--permission-mode", "bypassPermissions", "--settings", json.dumps(settings), "--no-session-persistence",
           "--output-format", "json", "--json-schema", json.dumps(pending.DUTY_SCHEMA)] + (mcp or ["--strict-mcp-config"])
    r = subprocess.run(cmd, cwd=str(WORKSPACE), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=DUTY_TIMEOUT_S)
    data = json.loads(r.stdout.strip().splitlines()[-1])
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    return out


def pending_duties(run=None, wait=False) -> list:
    """Hand every claimed duty step to AI Legion at once, each in its own thread (the watcher never blocks on it); its
 result line is posted by the next tick (pending.duty_notices). WAIT joins them (tests). Returns stuck lines."""
    todo, out = pending.claim_duties(STATE)

    def one(it):
        try:
            ans = (run or run_duty)(it)
        except Exception as e:                   # noqa: BLE001 (a failed run is reported, never lost)
            ans = {"outcome": "failed", "result": i18n.t("server.dispatch.no_result", __name__=type(e).__name__)}
        with contextlib.suppress(OSError, ValueError, KeyError):
            pending.finish_duty(STATE, it, ans)

    threads = [threading.Thread(target=one, args=(it,), daemon=True, name=f"duty-{it['id']}") for it in todo]
    for t in threads:
        t.start()
    for t in threads if wait else []:
        t.join(DUTY_TIMEOUT_S + 30)
    return out


def pending_cli(a) -> str:
    """`dispatch.py pending list|done|drop|reopen [ID]`: what is held, close one by hand, put a closed question back."""
    if a.action == "drop" and str(a.id or "").startswith("A"):
        if not a.why.strip():
            raise DispatchError("pending drop A... --why \"...\"")
        try:
            return f"{a.id} off him: {pending.withdraw(STATE, a.id, a.why.strip())['step']}"
        except ValueError as e:
            raise DispatchError(str(e)) from None
    if a.action == "reopen":
        if not a.id or not a.why.strip():
            return "\n".join(pending.closed_asks(STATE)[-20:]) + "\npending reopen ID --why \"...\""
        try:
            return f"{a.id} open: {pending.reopen(STATE, a.id, a.why.strip())['step']}"
        except ValueError as e:
            raise DispatchError(str(e)) from None
    if a.action == "list":
        return "\n".join(f"{it['id']} {'notyet' if it['who'] != 'user' and pending.notyet_of(it['job']) else it['status']:8} [{it['project']}] {it['step']}"
                         + (i18n.t("server.dispatch.stuck_on", blocked_on=it['blocked_on']) if it.get("blocked_on") else "")
                         for it in pending.items(STATE, pending.SHOWN)) or "no pending steps"
    if not a.id:
        raise DispatchError(f"pending {a.action} needs an id")
    it = pending.load(STATE, a.id)
    it.update(status="done" if a.action == "done" else "dropped", closed=now_iso(), closed_by="hand")
    pending.save(STATE, it)
    return f"{a.id} {it['status']}"


def reconcile(job=None):
    """Settle every live record whose worker vanished (or just JOB); returns the settled records."""
    cands = [job] if job is not None else [j for j in job_index() if j["status"] in LIVE]
    if not any(_gone(j) for j in cands):
        return []
    with locked():
        fresh = [read_job(j["id"]) for j in cands]
        settled = [_settle(j) for j in fresh if _gone(j)]
    for j in settled:       # outside the lock: a kill grace never holds up every other job's record
        kill_tree(j.get("claude_pid"))
    return settled


def live_jobs() -> list:
    reconcile()
    return jobs_named([j["id"] for j in job_index() if j["status"] in LIVE])


def last_session(project_name):
    """Session of the newest job in that project (for --continue)."""
    for j in job_index():
        if j["project"] == project_name and j.get("session"):
            return j["session"]
    return None


def continued_to(job):
    """Id of the job that took over JOB's session after it ended (follow on an ended job), or None."""
    later = [f["via"].split(":", 1)[1] for f in job.get("followups") or [] if (f.get("via") or "").startswith("continued:")]
    return later[-1] if later else None


def stopped_jobs(hours=RESUME_HOURS) -> list:
    """Jobs that ended without finishing (aborted / failed) in the last HOURS and were not continued yet: a message
 asking to go on with one of them follows it, so its session resumes with everything done so far."""
    cutoff = datetime.now(TZ).timestamp() - hours * 3600
    reconcile()
    out = []
    for j in all_jobs():
        if j["status"] not in ("aborted", "failed") or continued_to(j):
            continue
        try:
            if datetime.fromisoformat(j.get("finished") or j["created"]).replace(tzinfo=TZ).timestamp() >= cutoff:
                out.append(j)
        except ValueError:
            continue
    return out


def waiting_on_him(job) -> str:
    """What JOB ended its turn waiting for the user to do (its supervisor verdict need_user), or ""."""
    sup = job.get("supervise") or {}
    if job.get("status") != "done" or sup.get("verdict") != "need_user":
        return ""
    last = (sup.get("rounds") or [{}])[-1]
    return " ".join((last.get("need") or last.get("why") or i18n.t("server.dispatch.wait_him")).split())


def waiting_jobs(hours=RESUME_HOURS) -> list:
    """Jobs that ended on a step only the user can do (a phone setting, a face verification) in the last HOURS and were not continued
 yet: his reply on that topic follows one, so its session resumes instead of a new job redoing it (started a second phone-setup job beside the one waiting for exactly that)."""
    cutoff = datetime.now(TZ).timestamp() - hours * 3600
    out = []
    for j in all_jobs():
        if not waiting_on_him(j) or continued_to(j):
            continue
        try:
            if datetime.fromisoformat(j.get("finished") or j["created"]).replace(tzinfo=TZ).timestamp() >= cutoff:
                out.append(j)
        except ValueError:
            continue
    return out


def own_ai(job):
    """The session whose AI JOB's claude follows: the one it goes on in, and for a job he put on a named AI also the new
 one it opens, marked as that AI's (again at every launch: a session can change under a job). Every other job: as ever."""
    sid = job.get("resume")
    if job.get("ai"):
        sid = sid or job["session"]
        if ai.store.pinned(sid) != job["ai"]:
            ai.store.pin(sid, job["ai"])
    return sid


def keep_ready(job_id, job):
    """A named AI's own helper program (its proxy) is up before the agent starts and stays up while it works: started by
 the worker, which no limit of an agent holds. One that does not come up fails the job in words; another AI never steps in."""
    if not job.get("ai"):
        return
    ai.ready(job["ai"])

    def watch():
        while True:
            time.sleep(15)
            with contextlib.suppress(Exception):
                ai.ready(job["ai"])
    threading.Thread(target=watch, name="named-ai", daemon=True).start()


def picked_ai(a, job=None):
    """`--ai` of run / follow, allowed only on his own words (--ai-said): None when not given. An agent, the keeper, a
 timed round or a judgement has no words of his to show and so never gets anything but the default."""
    want, me = (getattr(a, "ai", None) or "").strip().lower(), inbox.hook_job_id()
    chat = "" if me or os.environ.get(CHAT_ENV) != "1" else os.environ.get(whichai.ENV, "")
    if want == "default" or not (want or chat):
        return want or None
    if chat and want in ("", chat) and not a.ai_said:       # the conversation runs on it, and so does what it gives out
        return whichai.pick(chat)
    row = ai.store.catalog.PROVIDERS.get(want) or {}
    if not row.get("named"):
        raise DispatchError(f"--ai takes {', '.join([*ai.store.catalog.named(), 'default'])}; another AI for everything is ./tenthlegionctl ai choose")
    if not me and os.environ.get(CHAT_ENV) != "1":
        raise DispatchError(f"--ai {want} is his own choice, made in the chat; nothing else picks it")
    why = row["refusal"](a.ai_said, requests_of(read_job(me)) if me else "")
    if why:
        raise DispatchError(why)
    return whichai.pick(want, True, (testskip.heard(a.ai_said) or {}).get("at", ""))


def settled_ai(on, text, before, origin) -> tuple:
    """whichai.settle over the records: (the AI for the new task, the job that declined it or "")."""
    if not isinstance(on, whichai.Pick):
        return on, ""
    t, jobs = now_iso(), []
    for row in job_index():
        if row["status"] in ("done", "failed") and twice.ago(row["finished"], t) <= whichai.DAY:
            with contextlib.suppress(DispatchError, ValueError):
                jobs.append(read_job(row["id"]))
    return whichai.settle(on, text, before, jobs, t, (origin or {}).get("chat_id") or "")


def claude_bin(role="judge", session=None) -> str:
    """The program that runs ROLE: Claude Code, or the stand-in for the AI chosen for it (ai/); SESSION stays with its AI."""
    if os.environ.get("DISPATCH_CLAUDE_BIN"):           # tests run a fake claude
        return ai.bin(role, os.environ["DISPATCH_CLAUDE_BIN"], session) if ai.store.pinned(session) else os.environ["DISPATCH_CLAUDE_BIN"]
    cfg = jvhome.own_config()
    if cfg.exists():
        b = json.loads(cfg.read_text(encoding="utf-8")).get("claude_bin")
        if b and Path(b).exists():
            return ai.bin(role, b, session)
    return ai.bin(role, shutil.which("claude") or str(Path.home() / ".local/bin/claude"), session)


class SameTopic(DispatchError):
    """`run` into a project that already has live jobs, without saying why the request is unrelated to them."""


RENAME_QUIET_S = int(os.environ.get("DISPATCH_RENAME_QUIET_S") or 120)   # a job ended this recently may be continued
RENAME_EVERY_S = 30          # a queued rename is re-checked this often by the service (live_jobs + lsof are not free)
_rename_seen = [0.0]


def project_busy(row) -> str:
    """Why project ROW's folder cannot move now: live jobs (by any name it went by, or working inside it), a job that
 ended within RENAME_QUIET_S (its supervisor / liveness may continue it), an active background task; "" = free."""
    names = {row["name"].lower()} | {a.lower() for a in row.get("aliases", [])}
    real = os.path.realpath(Path(row["path"]).expanduser())

    def ours(j):
        cwd = os.path.realpath(j.get("cwd") or "/")
        return (j.get("project") or "").lower() in names or cwd == real or cwd.startswith(real + os.sep)
    why = [i18n.t("server.dispatch.busy_job", id=j['id'], seq=j.get('seq') or '?', status=j['status']) for j in live_jobs() if ours(j)]
    cutoff = datetime.now(TZ).timestamp() - RENAME_QUIET_S
    for j in all_jobs():
        if j["status"] in ENDED and ours(j) and j.get("finished"):
            with contextlib.suppress(ValueError):
                if datetime.fromisoformat(j["finished"]).replace(tzinfo=TZ).timestamp() > cutoff:
                    why.append(i18n.t("server.dispatch.just_ended", id=j['id'], RENAME_QUIET_S=RENAME_QUIET_S))
    why += [i18n.t("server.dispatch.bg_task", id=r.get('id'), name=r.get('name') or '').strip() for r in longrun.watches(STATE)
            if (r.get("project") or "").lower() in names]
    return i18n.t("server.dispatch.sep").join(why)


def rename_text(r) -> str:
    """One report of a rename for chat / CLI: what moved, what was rewritten, the list of documents."""
    if r["state"] == "queued":
        return (i18n.t("server.dispatch.rename_queued", v1=r['from'], to=r['to'], path=r['path'], new_path=r['new_path'], why=r['why']))
    if r["state"] == "failed":
        return i18n.t("server.dispatch.rename_failed", v1=r['from'], to=r['to'], error=r['error'])
    when = localtz.from_store(r["at"]).strftime("%m/%d %H:%M") + " " + localtz.abbr() if r.get("at") else ""
    paths = [d for d in r.get("docs") or [] if d["n"]]
    names = [d for d in r.get("docs") or [] if d.get("names")]
    lines = [i18n.t("server.dispatch.rename_done", when=when, v2=r['from'], to=r['to']),
             i18n.t("server.dispatch.rename_folder", former_path=r['former_path'], path=r['path'], v3=r['from']),
             i18n.t("server.dispatch.rename_map", join=', '.join(map(str, r.get('map_lines') or [])) or '\u2014',
                    join2=i18n.t("server.dispatch.join").join(r.get('purposes') or []) or i18n.t("server.dispatch.none"),
                    sessions=r.get('sessions', 0)),
             i18n.t("server.dispatch.rename_docs", len=len(paths))]
    lines += [i18n.t("server.dispatch.rename_doc", file=d['file'], n=d['n'], join=', '.join(map(str, d['lines'][:12]))) for d in paths]
    if names:
        lines.append(i18n.t("server.dispatch.rename_names", len=len(names)))
        lines += [i18n.t("server.dispatch.rename_name", file=d['file'], join=', '.join(map(str, d['names'][:12]))) for d in names]
    if r.get("log"):
        lines.append(i18n.t("server.dispatch.rename_log", log=r['log']))
    return "\n".join(lines)


def renames_tick(force=False) -> list:
    """The service's beat: carry out queued renames whose project is free now. Returns report lines."""
    if not registry.queued_renames():
        return []
    if not force and time.time() - _rename_seen[0] < RENAME_EVERY_S:
        return []
    _rename_seen[0] = time.time()
    return [rename_text(r) for r in registry.rename_due(project_busy, STATE / "renames", now_iso())]


def live_in(project_name) -> list:
    return [j for j in live_jobs() if j["project"] == project_name]


def line_of(job):
    """The standing line ("jobhunt/applications line") JOB is a round of, or None (standing.line_of)."""
    return standing.line_of(job)


def topic_jobs(project_name) -> list:
    """Live jobs of a project that hold a topic: standing rounds do not, so separate work for
 that project starts its own agent beside them instead of being put into a line."""
    return [j for j in live_in(project_name) if not line_of(j)]


def job_line(j) -> str:
    line = line_of(j)
    tag = (f" [STANDING {line}: follow only to correct how this line works; separate work is a new `run`]"
           if line else "")
    return f"LIVE {j['id']} #{j.get('seq') or '?'} {j['status']}{tag}: {' '.join(j['prompt'].split())[:120]}"


class Duplicate(DispatchError):
    """The same matter is in JOB's hands already (twice.py); EXACT: handed the very same text."""

    def __init__(self, text, job, exact=False):
        super().__init__(text)
        self.job, self.exact = job, exact


def _twin(project_name, prompt) -> tuple:
    """twice.job_for over the project's live and just ended jobs. Hold locked."""
    t, jobs = now_iso(), []
    for row in job_index():
        if row["project"] == project_name and (twice.ago(row["finished"], t) <= twice.RECENT_SEC if row["status"] in ENDED else not _gone(row)):
            with contextlib.suppress(DispatchError, ValueError):
                jobs.append(read_job(row["id"]))
    return twice.job_for(prompt, jobs, t)


def submit(project_name, prompt, resume=None, cont=False, origin=None, new=None, follows=None, confine=None,
           mcp=(), urgent=False, hold=None, pins=None, also=None, asked=False, on_ai=None) -> dict:
    """Create a job and start its detached worker; returns the job record immediately. A project that already has
 live jobs takes a new one only with NEW (why it is unrelated to them); a supplement goes to follow instead.
 Standing rounds do not count: separate work beside them needs no NEW (topic_jobs).
 CONFINE (see confined) restricts what the agent's process may do; only Initiative uses it. MCP: server names to
 load on top of what the task needs (toolset.py; "all" = no scoping). ALSO: why it is different work although its
 words were just handed to another job, which is otherwise refused (Duplicate). ON_AI: the `named` AI he asked for for
 this job alone ("default" = none); left out, a continuation keeps the one of the job or session it goes on from."""
    p = registry.require_active(project(project_name))
    prompt += wechatduty.note(prompt, p["name"])            # no agent sends on WeChat: it is told who does
    if cont:
        resume = last_session(p["name"])
        if not resume:
            raise DispatchError(f"no earlier dispatched session in {p['name']} to continue")
    reconcile()
    busy = topic_jobs(p["name"]) if not resume and not (new or "").strip() else []
    if busy:
        rows = "\n".join(job_line(j) for j in busy)
        raise SameTopic(f"{p['name']} already has live jobs:\n{rows}\nA supplement or correction to one of them goes "
                        f"to that agent: dispatch.py follow JOB \"TEXT\". Only a request unrelated to all of them "
                        f"starts another agent: run again with --new \"why it is unrelated\".")
    decision = ({"kind": "new", "why": new.strip()} if (new or "").strip() else
                {"kind": "follow", "of": follows} if follows else None)
    if decision and (also or "").strip():
        decision["also"] = also.strip()
    origin = origin or parent_origin()
    est = eta.typical(p["name"], eta.durations(job_index()))
    with locked():              # looked up and created under one lock, or two lanes each see no job and both start one
        same = next((j["id"] for j in job_index() if resume and j["session"] == resume and j["project"] == p["name"]
                     and j["status"] in LIVE and not _gone(j)), None)
        twin, exact = (None, False) if resume or confine or (also or "").strip() else _twin(p["name"], prompt)
        if twin and follows:    # a task reopened from its beginning: only another lane reopening it just now counts
            same = twin["id"] if exact else None
        elif twin:
            raise Duplicate(i18n.t("server.dispatch.dup_same" if exact else "server.dispatch.dup_words", id=twin["id"],
                                   seq=twin.get("seq") or "?", at=twin["created"][11:16], status=twin["status"],
                                   head=" ".join(twin["prompt"].split())[:80]), twin["id"], exact)
        if not same:
            before = _cached(job_path(follows)) if follows else None
            seq = free_seq(p["name"], before.get("seq") if before and before.get("project") == p["name"] else None)
            job = {"id": "J" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4],
                   "project": p["name"], "seq": seq, "cwd": p["path"], "prompt": prompt, "resume": resume,
                   "session": resume or str(uuid.uuid4()), "origin": origin, "status": "queued", "created": now_iso(),
                   "started": None, "finished": None, "model": None, "result": None, "cost_usd": None, "turns": None,
                   "notified": False, "pid": None, "claude_pid": None, "key": inbox.new_key(), "followups": [],
                   "decision": decision, "confine": confine, "mcp_extra": [m for m in mcp if m] or None}
            keeps = (before or {}).get("ai") or ai.store.pinned(resume)
            on_ai, kept = settled_ai(on_ai, prompt, before or next((read_job(j["id"]) for j in job_index() if on_ai and resume and j["session"] == resume), None), origin)
            if kept:
                job["ai_kept"] = kept    # the job that declined this task: whichai.receipt says why it stayed
            picked = keeps if on_ai is None else "" if on_ai == "default" else on_ai
            if picked:
                job["ai"] = picked       # this job's own, never a setting (own_ai)
            if picked and resume and (ai.store.session(resume) or {}).get("runtime", "claude-code") != "claude-code":
                raise DispatchError(f"session {resume} was worked on by another program and cannot go on on {picked}: start a new one with run --ai {picked}")
            if picked or keeps:
                ai.store.pin(job["session"], picked)
            job.update(jobname.initial(prompt, before))
            if est:
                job["est"] = round(est)      # governor.quick: a short one of his is finished first
            if urgent:
                job["urgent"] = True         # governor: starts even when tight, never auto-paused
            if asked:
                job["asked"] = asked if isinstance(asked, str) else now_iso()     # he handed this over himself, a stamp:
                # when he did, carried by a continuation; governor.fresh starts it first
            if pins:
                job.update(pins, urgent=True)   # governor.pin: never held or frozen (urgent / the user waits at hand / relief)
            prio = p.get("priority") or ("low" if Path(p["path"]).resolve() == WORKSPACE.resolve() else "normal")
            if prio != "normal":
                job["priority"] = prio       # governor tier: AI Legion's own changes are the lowest
            if hold:
                job["paused"] = hold         # created making way: the worker waits (governor.wait_admitted) until it ends
            write_job(job)
    if same:                    # its session is already at work: one matter, one job
        return follow(same, prompt, origin, mcp, urgent, also, on_ai=on_ai)["job"]
    testskip.link(prompt, job["id"])
    log = open(STATE / f"{job['id']}.log", "ab")
    # agents run clamped to utility QoS (children inherit it): the service is Interactive (launchd ProcessType) and
    # always wins the CPU over agents and their tests (starvation)
    qos = ["/usr/sbin/taskpolicy", "-c", "utility"] if os.path.exists("/usr/sbin/taskpolicy") else []
    proc = subprocess.Popen(qos + [sys.executable, str(Path(__file__).resolve()), "_work", job["id"]], cwd=p["path"],
                            env={k: v for k, v in os.environ.items() if k != whichai.ENV},
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    return update_job(job["id"], pid=proc.pid)


AGENT_NICE = int(os.environ.get("DISPATCH_AGENT_NICE") or 10)


def lower_priority():
    """A worker and everything it starts (claude, tests) run niced, so the video / audio / app the user has in front
 always wins the CPU while agents still use all that is idle."""
    with contextlib.suppress(OSError):
        os.setpriority(os.PRIO_PROCESS, 0, max(AGENT_NICE, os.getpriority(os.PRIO_PROCESS, 0)))


def confined(job, cmd) -> list:
    """Apply a job's `confine` to its claude command: {wrap: argv prefix, deny: tool rules, model: override, hooks: more
 hooks merged in by event}."""
    c = job.get("confine") or {}
    if not c:
        return [*wrap, *cmd]
    cmd = list(cmd)
    if c.get("model"):
        cmd[cmd.index("--model") + 1] = c["model"]
    at = cmd.index("--settings") + 1
    settings = {**json.loads(cmd[at]), "permissions": {"deny": c.get("deny") or []}}
    for event, rows in (c.get("hooks") or {}).items():      # extra hooks (Initiative explore: outguard.py)
        settings.setdefault("hooks", {}).setdefault(event, []).extend(rows)
    cmd[at] = json.dumps(settings)
    return wrap + cmd


def mcp_scope(job) -> dict:
    """The MCP servers JOB's agent starts ({name: why}; {"*": why} = unscoped): from its task text (a continuation's
 own prompt is only "continue...", so the requests of the jobs it continues count too), its registry row's `mcp`, `--mcp`,
 and the set of the job it continues, so a resumed session keeps its tools (toolset.py)."""
    try:
        row = project(job["project"])
    except DispatchError:
        row = None
    of, inherited = (job.get("decision") or {}).get("of"), []
    if of:
        try:
            parent = read_job(of)
            inherited = list((parent.get("mcp") or {}).keys())
            log = STATE / f"{of}.log"     # a job from before scoping has no set: keep the MCP servers it really called
            if not parent.get("mcp") and jobfiles.exists(log):
                with jobfiles.open(log) as f:         # line by line: a log of 69 MB is never held whole (joblog.py)
                    inherited = sorted({m.decode() for raw in f for m in re.findall(rb'"name": ?"mcp__([A-Za-z0-9_-]+?)__', raw)})
        except (DispatchError, ValueError, OSError):
            pass
    extra = list(job.get("mcp_extra") or []) + (["all"] if "*" in inherited else [])
    return toolset.servers(job["cwd"], requests_of(job), row, extra, inherited)


def requests_of(job) -> str:
    """Every request of JOB and of the jobs it continues, follow-ups too: one handed in while it queued or ran counts."""
    jobs = chain(job, depth=5) + [job]
    return "\n".join([j["prompt"] for j in jobs] + [f["text"] for j in jobs for f in j.get("followups") or []])


def settings_of(job, turn_hook=False) -> dict:
    """--settings of JOB's claude: every guard, and which skills its opening describes in full (toolset.skill_overrides)."""
    made = json.loads(inbox.hook_settings(sys.executable, Path(__file__).resolve(), turn_hook=turn_hook))
    with contextlib.suppress(Exception):        # a broken rule never stops a job: every skill described, as before
        quiet = toolset.skill_overrides(requests_of(job))
        made.update({"skillOverrides": quiet} if quiet else {})
    return made


def parent_origin():
    """A job's agent that hands work on (e.g. misrouted to the wrong project) reports to the chat its own job came from."""
    try:
        return read_job(inbox.hook_job_id()).get("origin") if inbox.hook_job_id() else None
    except (DispatchError, ValueError, OSError):
        return None


def at_hand(job, text):
    """Is the user waiting at hand on JOB as he sends TEXT (his own words)? It answers the question JOB put to him
 (pending asks), or says the user is ready to do their part now ("ready / I'm here / clicking now"). Returns the `present` record the
 governor pins on (never held or frozen) or None."""
    try:
        asked = pending.answering(STATE, [job])
    except (OSError, ValueError):
        asked = []
    said = governor.present_words(text)
    if not asked and job["status"] in ENDED:      # it ended its turn on a step for him (need_user): this is his reply
        need = waiting_on_him(job)
        asked = [{"step": need}] if need else []
    if not asked and not said:
        return None
    why = (i18n.t("server.dispatch.answered", question=(asked[-1].get('question') or asked[-1].get('step') or '')[:40]) if asked else "") + \
        (i18n.t("server.dispatch.comma") if asked and said else "") + (i18n.t("server.dispatch.said", said=said) if said else "")
    return {"why": why, "at": now_iso()}


def follow(job_id, text, origin=None, mcp=(), urgent=False, also=None, his=None, own=False, on_ai=None) -> dict:
    """Hand a supplement or correction to the agent already on JOB. Live: into its inbox, delivered in order between
 its tool calls or as its next turn. Ended: its session continues as a new job. Returns {job, item | continued}.
 URGENT: the job is green-lit (governor.prioritize: urgent, a held or paused one
 runs now); never a standing line's round, which runs all day and must stay pausable. When those words answer the
 job's question or say he is ready at hand (at_hand), the job is also pinned, never held or frozen; a
 continuation inherits its job's pins (governor.carried_pin). The very same text within minutes is not handed in twice:
 the earlier item comes back with `duplicate`. Other text on the same words of his seconds after another lane's, or
 the step a job was on when it was stopped by hand, is refused (Duplicate) unless ALSO says why (twice.py).
 A continuation of what he handed over is still his: it keeps `asked` with the time he said it (322d and
 b9ca went on without it and stood 170 min in line). OWN: a new step AI Legion thought of itself, which does not inherit it."""
    if not text.strip():
        raise DispatchError("empty follow-up")
    job = read_job(job_id)
    registry.check_job(job)
    reconcile(job)
    if on_ai and getattr(on_ai, "own", True) and job["status"] in LIVE and on_ai != (job.get("ai") or "default"):
        raise DispatchError(f"{job_id} is at work on {job.get('ai') or 'the default AI'} and keeps it; abort it first, then follow with --ai {on_ai}, "
                            f"or start a new one with run --ai {on_ai}")
    urgent, also, words, had = bool(urgent) and not line_of(job), (also or "").strip(), text, None
    asked = urgent if his is None else urgent and his     # his own words now, before a continuation inherits the mark; HIS False: an agent's --urgent
    with contextlib.suppress(Exception):             # these words turn a running job into visual work
        text += checkpoint.joined(job, text, asked) if job["status"] in LIVE else ""
    text += wechatduty.note(text, job["project"]) if job["status"] in LIVE else ""      # an ended job's goes on in submit
    with locked():
        job = read_job(job_id)
        live = job["status"] in LIVE
        if live and origin and not also:      # without an origin it is the service's own timed message, which answers nobody's words
            had, exact = twice.item_for(words, job, now_iso())
            if had and not exact:
                raise Duplicate(i18n.t("server.dispatch.dup_follow", id=job_id, n=had["n"], at=had["at"][11:19],
                                       head=" ".join(had["text"].split())[:160]), job_id)
        if live and not had:      # a session cannot gain an MCP server mid-run: name the server's own command line instead
            hint = toolset.follow_hint(job["cwd"], toolset.missing(job["cwd"], job.get("mcp"), text))
            item = inbox.add(job, text.strip() + ("\n" + hint if hint else ""), origin, now_iso())
            write_job(job)
    if live:
        if urgent:
            if asked:      # his own words to it just now: governor.his; `named` = the last time (governor.named, his interview)
                update_job(job_id, named=now_iso(), **({} if job.get("asked") else {"asked": now_iso()}))
            job = governor.prioritize(sys.modules[__name__], job_id, present=at_hand(job, text))
        return {"job": job, "item": had or item, "continued": None, "duplicate": bool(had)}
    if continued_to(job):     # already continued: the latest continuation owns the session now
        return follow(continued_to(job), text, origin, mcp, urgent, also, his, own, on_ai)
    if not also and twice.stopped(words, job):
        raise Duplicate(i18n.t("server.dispatch.dup_stopped", id=job_id, reason=job["abort_reason"]), job_id)
    if job["status"] == "done":
        head = i18n.t("prompts.dispatch.follow_head", job_id=job_id)
    else:
        head = (i18n.t("prompts.dispatch.resume_head", job_id=job_id, result=(job.get('result') or job['status'])[:80]))
    # A job whose claude never started has no session to resume: start afresh with its original task.
    resume, body = (job["session"], head + text.strip()) if job.get("model") else \
        (None, job["prompt"].strip() + "\n\n" + head + text.strip())
    # A job AI Legion stopped is not relaunched over a higher-priority one by a later remark (039a -> 9c8a ->
    # jobs each restarted beside another project): the continuation takes the words and waits, paused, until that job ends.
    present = at_hand(job, text) if urgent else None
    urgent = urgent or bool(job.get("urgent"))
    carry = dict(governor.carried_pin(job), **({"present": present} if present else {}))
    top = governor.yield_to(sys.modules[__name__], job) if not urgent and not carry and job["status"] == "aborted" and \
        job.get("abort_reason") != i18n.t("server.dispatch.restart_resume") and not (job.get("liveness") or {}).get("lost") else None
    hold = governor.held_start(top["id"], i18n.t("server.dispatch.held_resume", project=top['project'], seq=top.get('seq') or '?')) \
        if top else None
    nxt = submit(job["project"], body, resume=resume, origin=origin or job.get("origin"), follows=job_id, also=also,
                 new=None if resume else i18n.t("server.dispatch.reopen", job_id=job_id), mcp=mcp, urgent=urgent,
                 hold=hold, pins=carry, on_ai=on_ai, asked=asked or (not own and governor.his(job) and job["asked"]))
    with locked():
        job = read_job(job_id)
        item = inbox.add(job, text, origin, now_iso())
        item.update(delivered=now_iso(), via="continued:" + nxt["id"])
        write_job(job)
    return {"job": job, "item": item, "continued": nxt}


def inbox_hook():
    """PostToolUse hook body: hand the running job's pending follow-ups to its main agent."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    jid = inbox.hook_job_id()
    if not jid or not inbox.for_main_agent(payload):
        return
    with locked():
        job = read_job(jid)
        items = inbox.take(job, "hook", now_iso()) if job["status"] in LIVE else []
        nudge = (supervise.pace(job, payload.get("tool_name"), time.time())          # the nudge names Opus subagents: Claude Code only
                 if job["status"] in LIVE and fans_out(job) and ai.runtime_of("dispatch", own_ai(job)) != "codex" else "")
        tidy = supervise.browser(job, time.time()) if job["status"] in LIVE else ""
        write_job(job)              # pace keeps its tool-call counters on the record
    if items or nudge or tidy:
        text = "\n\n".join(x for x in (inbox.render(job, items) if items else "", nudge, tidy) if x)
        print(inbox.hook_output(text, "\n".join(x for x in (inbox.notice(items) if items else "",
                                                             i18n.t("server.dispatch.pace_nudge") if nudge else "",
                                                             i18n.t("server.dispatch.browser_ask") if tidy else "") if x)))


def fans_out(job) -> bool:
    """Whether the AI running JOB has parallel helpers (catalog: Claude Code yes, Codex and the others no)."""
    return ai.has("dispatch", "subagents", own_ai(job))


def busy_note() -> str:
    """The BUSY line `run` prints once BUSY_WARN or more jobs are live: a cost warning, never a hold."""
    n = len(live_jobs())
    return f"BUSY {n} agents are running in parallel now, each its own Opus session (token cost)" if n >= BUSY_WARN else ""


def pid_alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _children(pid) -> list:
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


def kill_tree(pid, grace=STOP_GRACE_SEC):
    """SIGTERM PID and all its descendants, SIGKILL whatever is still there after GRACE seconds."""
    if not pid_alive(pid):
        return
    tree, todo = [], [pid]
    while todo:
        p = todo.pop()
        tree.append(p)
        todo += _children(p)
    for p in tree:
        with contextlib.suppress(OSError):
            os.kill(p, signal.SIGTERM)
            os.kill(p, signal.SIGCONT)       # a tree the governor froze only acts on SIGTERM once continued
    deadline = time.time() + grace
    while time.time() < deadline and any(pid_alive(p) for p in tree):
        for p in tree:                       # reap our own exited children so they stop looking alive
            with contextlib.suppress(OSError):
                os.waitpid(p, os.WNOHANG)
        time.sleep(0.2)
    for p in tree:
        with contextlib.suppress(OSError):
            os.kill(p, signal.SIGKILL)


def sibling_note(job) -> str:
    """System-prompt paragraph naming the other live jobs in the same project, so parallel agents do not collide."""
    others = [j for j in jobs_named([r["id"] for r in job_index() if r["project"] == job["project"] and r["id"] != job["id"]     # not all_jobs:
                                     and r["status"] in LIVE]) if j["status"] in LIVE and pid_alive(j.get("pid"))]     # 80 MB kept by each worker
    if not others:
        return ""
    rows = "\n".join(f"- {j['id']} ({j['status']}): {' '.join(j['prompt'].split())[:300]}" for j in others)
    return ("Other agents are working in this same project right now, in parallel with you:\n" + rows + "\n"
            "They may edit the same files. Re-read a file right before you edit it, keep edits small and targeted "
            "(Edit, not whole-file rewrites), never revert, reformat or overwrite changes you did not make, and do not "
            "run git commands that discard others' work (checkout --, reset --hard, stash, clean). If your task truly "
            "conflicts with theirs, do the part that does not conflict and say exactly what is left.")


def chain(job, depth=3) -> list:
    """The earlier jobs JOB continues (follow on an ended job), oldest first: their requests are part of his request."""
    out, cur = [], job
    while len(out) < depth and (cur.get("decision") or {}).get("kind") == "follow" and cur["decision"].get("of"):
        try:
            cur = read_job(cur["decision"]["of"])
        except DispatchError:
            break
        out.insert(0, cur)
    return out


def progress_text(ev, text, job) -> str:
    """What an agent last said, for its row; a failed call of another AI in the words of ai/faults.py."""
    return (ai.step("dispatch", text, job.get("session")) if accountswitch.synthetic(ev) else text)[-600:]


def quota_stop(job_id, session, said, **fields):
    """Keep the session and the reset from the original error before localization."""
    note_liveness(job_id, **liveness.quota_hold(said))
    update_job(job_id, status="failed", finished=now_iso(), session=session,
               result=ai.explain("dispatch", said, session=session) or said, **fields)
    return True


def hopeless(said, session) -> bool:
    """SAID is another AI's failure that asking again cannot change: its key, its balance, its model, its address."""
    return ai.faults.kind(said) in ai.faults.FATAL and ai.explain("dispatch", said, session=session) != said


def turn_end(job_id, ok, session, text, fields, can_wait=True, transcript=None, pump=None, since=None):
    """What follows a turn the main agent ended: the next message for it (follow-ups still pending, or the
 supervisor's "not done yet"), "" to keep the session open for background work still running (terminal only), or
 None once the job is recorded ended. Every final status is written in the same lock as the last pending check."""
    with locked():
        cur = read_job(job_id)
        cur["session"] = session
        more = inbox.take(cur, "resume", now_iso()) if ok and cur["status"] in LIVE else []
        write_job(cur)
    if more:
        return inbox.render(cur, more)
    v, told_ = None, {}
    if ok and cur["status"] in LIVE and cur.get("supervise"):
        box = {}

        def judge():
            v = supervise.check(cur, text, STATE / f"{job_id}.log", supervise.judge_bin(claude_bin()), can_wait, transcript, since)
            if supervise.ends(cur, v):          # the last round: what he is told about it, written before the job counts as ended
                said = deliver.substantive(text, STATE / f"{job_id}.log")
                box["told"] = told.write(dict(cur, reports=[str(p) for p in deliver.reports(cur, body=said)]), said, supervise.judge_bin(claude_bin()))
            box["v"] = v
        th = threading.Thread(target=judge, daemon=True)
        th.start()
        while th.is_alive():        # keep reading the terminal while the verdict is out, so it never blocks on output
            pump(0.5) if pump else th.join(0.5)
        v, told_ = box.get("v"), box.get("told") or {}
    with locked():
        cur = read_job(job_id)
        more = inbox.take(cur, "resume", now_iso()) if ok and cur["status"] in LIVE else []
        again = supervise.record(cur, v) if v else False
        if v and v["verdict"] == "wait" and not more:
            write_job(cur)
            return ""
        if not more and not again and cur["status"] in LIVE:
            cur.update(status="done" if ok else "failed", finished=now_iso(), result=text, **fields)
            if ok:      # the relay: the last substantive report (not a timer note) + the report files as attachments
                result = deliver.substantive(text, STATE / f"{job_id}.log")
                files = deliver.reports(cur, body=result)
                cur.update(result=result, reports=[str(p) for p in files], told=told_)
        write_job(cur)
    if more or again:
        return "\n\n".join(x for x in (inbox.render(cur, more) if more else "", supervise.nudge(cur) if again else "") if x)
    return None


def back_to_work(job_id):
    """The agent is in a turn again: what it waited for is over, and it counts among the open ones (governor.only_waits)."""
    with locked():
        cur = read_job(job_id)
        if (cur.get("supervise") or {}).pop("waiting", None):
            write_job(cur)


NOT_UP = "not_up"           # work_terminal's result when claude never got to its first event: started again at once
PARKED = "parked"           # work_terminal's result when the governor ended claude to free memory (governor.park)
ACCOUNT = "account"         # account_gate: over a switch he spoke of; work_terminal: the sign-in changed under it, start it again
PARK_RESUME = (i18n.t("prompts.dispatch.park_resume"))


def parked(job_id) -> bool:
    return ((read_job(job_id).get("paused") or {}).get("kind")) == "park"


def step_aside(job_id, at, **state):
    """While its job is held or parked a worker needs nothing but the record, yet kept 100-143 MB each (2026-12-16: 18 of
 them, the user a frozen agent must give its memory back). It becomes waiter.py in place, same pid, so
 abort, liveness and the panel see no difference; waiter.py turns it back into `_work`, which goes on from `wait`."""
    update_job(job_id, wait=dict(state, at=at))
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(sys.executable, [sys.executable, "-I", "-S", str(Path(__file__).resolve().with_name("waiter.py")), str(job_path(job_id)),
                                  str(governor._state_path(sys.modules[__name__])), str(governor.STALE_SEC),
                                  sys.executable, str(Path(__file__).resolve()), "_work", job_id])
    except OSError:
        update_job(job_id, wait=None)                # no memory to spare for the swap: wait as before


def start_clean(job_id, note, back):
    """The worker as it is once everything before claude is done, in place and same pid: judging the start, the requirements
 and the note read thousands of records and left 125-155 MB (peak 303) in each worker for the hours its claude ran; its
 own code takes 39 (2026-12-23). NOTE and what BACK carried go over on the record, taken off it by the new process."""
    if sys.argv[1:2] != ["_work"]:
        return                                       # called inside another process (a test): nothing to swap
    update_job(job_id, wait=dict(back, at="parked" if back.get("at") == "parked" else "ready", note=note))
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), "_work", job_id])
    except OSError:
        update_job(job_id, wait=None)                # no memory to spare for the swap: go on as it is


def unpark(job_id, live, **state):
    """Wait until the governor lets a parked job go on, then the job to relaunch: same session, PARK_RESUME plus
 whatever was typed into its terminal after it was frozen (a follow-up or verdict that never reached claude).
 None when it ended meanwhile."""
    governor.wait_admitted(sys.modules[__name__], job_id,
                           aside=lambda: step_aside(job_id, "parked", typed=live.get("typed"), text=live.get("text"), **state))
    cur = read_job(job_id)
    if cur["status"] not in LIVE:
        return None
    registry.check_job(cur)
    if not cur.get("began") and not note_began(job_id) and not cur.get("model"):
        return cur           # ended before its session was up: nothing to go on in, its task has not been read by anyone yet
    since = ((cur.get("paused_log") or [{}])[-1].get("since") or "")
    at, text = live.get("typed") or (0, "")
    try:
        lost = text if at >= datetime.fromisoformat(since).replace(tzinfo=TZ).timestamp() else ""
    except ValueError:
        lost = ""
    prompt = PARK_RESUME + (i18n.t("prompts.dispatch.lost_msgs", lost=lost) if lost else "")
    return dict(cur, resume=cur["session"], prompt=prompt)


def _raise_aborted(signum, frame):
    raise Aborted(signal.Signals(signum).name)


def run_cap(job_id, deadline, fire, alive):
    """The job's run-cap timer: frozen time does not count, and a job still at work is not cut off (liveness 5)."""
    return governor.Deadline(lambda: read_job(job_id), deadline, fire, alive=alive,
                             more=liveness.run_more(read_job(job_id), JOB_TIMEOUT_MIN * 60))


def cut(watchdog) -> dict:
    """Liveness fields of a job its run cap ended; one that used up the whole budget is not resumed but handed on."""
    return dict({"lost": "timeout"}, **({"resumes": liveness.MAX_RESUME} if watchdog.spent else {}))


def prepare(job_id, back) -> dict:
    """Everything before the first launch: admission, the earlier requirements, the checklist, the MCP scope."""
    me, aside = sys.modules[__name__], lambda: step_aside(job_id, "start")
    if back or not governor.admit(me, job_id):       # this Mac is tight: start once the governor releases it
        governor.wait_admitted(me, job_id, aside=aside)
    # Running from the moment it is let go: the checklist below is a model call (after
    # `prio` the panel still said queued while it was being written).
    job = update_job(job_id, status="running", started=now_iso(), pid=os.getpid())
    try:     # Requirements roll-up: before the checklist, which is checked against it too
        req = requirements.for_job(job)
        job = update_job(job_id, requirements={k: req[k] for k in ("kinds", "earlier", "items")})
    except Exception:                # noqa: BLE001 (a broken source never stops a dispatch)
        pass
    if supervise.enabled():
        job = update_job(job_id, supervise=dict(supervise.begin(job, chain(job), supervise.judge_bin(claude_bin())),
                         base=supervise.baseline(job["cwd"], terminal.transcript_path(job["cwd"], job["session"]))))
        better = jobname.refine(job, job["supervise"].pop("name", ""))    # the checklist call also named the job (no extra call)
        job = update_job(job_id, supervise=job["supervise"], **better) if better else job
    try:     # visual work gets its three checkpoints; the checklist call above said whether it is
        checkpoint.begin(job, chain(job), (job.get("supervise") or {}).get("visual"))
    except Exception:                # noqa: BLE001 (a broken store never stops a dispatch)
        pass
    return update_job(job_id, mcp=mcp_scope(job))


def agent_env(job) -> dict:
    """What JOB's claude gets on top of the plain environment: its window, and the built-in tool no job uses left out."""
    off = toolset.env(job.get("mcp"))
    return {"CLAUDE_CODE_SUBAGENT_MODEL": SUBAGENT_MODEL, **submodel.mod_env(), **ctxbudget.env(spared=toolset.ARTIFACT_TOKENS if off else 0), **off}


def worker_note(job) -> str:
    """The system prompt of JOB's claude, from its record."""
    from_prefs = reqs = ""
    with contextlib.suppress(Exception):
        sys.path.insert(0, str(WORKSPACE / "skills" / "preferences"))
        import pref_service
        from_prefs = pref_service.context(["dispatch"])
        from_prefs = pref_service.untraced(from_prefs) if ctxbudget.tokens.on("prefs_once") else from_prefs
    with contextlib.suppress(Exception):
        reqs = requirements.for_job(job, full=from_prefs if ctxbudget.tokens.on("prefs_once") else "")["block"]
    helpers = fans_out(job) and ("codex" if ai.runtime_of("dispatch", own_ai(job)) == "codex" else True)
    return "\n\n".join(x for x in (system_note(helpers), testskip.system_note(job), deploy_note(job), inbox.system_note(job), supervise.system_note(job) if job.get("supervise")
                                   else "", checkpoint.system_note(job), longrun.system_note(Path(__file__).resolve()),
                                   blocked.system_note(Path(blocked.__file__).resolve()), sibling_note(job),
                                   toolset.system_note(job["mcp"]), localtz.note(), reqs, from_prefs) if x)


def work(job_id):
    """Worker body (own session, detached): run claude in the project, record the outcome. Whatever
 happens (finish, error, timeout, SIGTERM from `abort`), claude and its children are gone before the record ends."""
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, _raise_aborted)
    back = read_job(job_id).get("wait") or {}        # this worker was waiter.py until now (step_aside)
    proc, last_text, live = None, "", {k: back[k] for k in ("typed", "text") if back.get(k)}
    try:
        registry.check_job(read_job(job_id))
        if back:
            update_job(job_id, wait=None)
        job = read_job(job_id) if back.get("at") in ("ready", "parked") else prepare(job_id, back)
        note = back.get("note")
        if note is None:
            job = handed_over(job_id, job)
            note = worker_note(job)
            start_clean(job_id, note, back)
        ai.disown()                      # started by an agent on another AI: nothing of that AI goes on into this job
        keep_ready(job_id, job)
        env = privacy.guarded({k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")})
        env[inbox.HOOK_ENV] = job_id
        env.update(agent_env(job))
        was = back if back.get("at") == "parked" else {}
        if not was:                                  # told to make way while the checklist was written
            governor.hold_still(sys.modules[__name__], job_id)          # or his interview began meanwhile
            governor.wait_admitted(sys.modules[__name__], job_id, aside=lambda: step_aside(job_id, "ready"))
        if read_job(job_id)["status"] not in LIVE:
            return
        registry.check_job(job)
        timed_out, deadline = threading.Event(), was.get("deadline") or time.time() + JOB_TIMEOUT_MIN * 60
        if was.get("tty") or (not was and terminal.enabled() and ai.has("dispatch", "terminal", own_ai(job))):
            job = in_terminal(job_id, job, note, env, deadline, timed_out, live, parked_=bool(was))
            if job is None:
                return
        cost, turns, pushes = was.get("cost") or 0.0, was.get("turns") or 0, 0
        if was and not was.get("tty"):
            job = unpark(job_id, live, deadline=deadline, cost=cost, turns=turns)
            if job is None:
                return
            live["fell"] = terminal.enabled() and ai.has("dispatch", "terminal", own_ai(job))
        prompt, resume, switch = job["prompt"], job["resume"], False
        while True:     # one round per claude turn; follow-ups left pending at its end resume the same session
            gate = account_gate(job_id, dict(job, resume=resume, prompt=prompt), stuck=switch)
            if gate is True:
                return
            if isinstance(gate, dict):              # re-homed: a new session of the account signed in now
                job, prompt, resume, switch, gate = gate, gate["prompt"], None, False, ""
            whose = own_ai(dict(job, resume=resume))
            program = claude_bin("dispatch", whose)
            summaries = ai.native_summaries("dispatch", whose)
            policy = job.get("confine") or {}
            settings = settings_of(job)
            env.update(agent_env(job))          # its window follows what the settings left out of the opening
            if policy:
                settings.setdefault("permissions", {})["deny"] = policy.get("deny") or []
                for event, rows in (policy.get("hooks") or {}).items():
                    settings.setdefault("hooks", {}).setdefault(event, []).extend(rows)
            selected = job.get("mcp")
            call = ai.Call(prompt=prompt, system=note, model=policy.get("model") or MODEL, effort=effort_for(prompt),
                           tools=None, lines=True, settings=settings, switch=gate == ACCOUNT,
                           session="" if resume else job["session"], resume=resume or "",
                           connectors=list(selected) if isinstance(selected, dict) else ["*"])
            if program != str(ai.ENTRY / "dispatch"):
                call.connectors = None
            cmd = [*(policy.get("wrap") or []), *call.command(program)]
            if call.connectors is None:
                cmd += toolset.flags(job["cwd"], selected)
            proc = subprocess.Popen(cmd, cwd=job["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            update_job(job_id, claude_pid=proc.pid)
            seen = [time.time()]
            watchdog = run_cap(job_id, deadline, lambda p=proc: (timed_out.set(), kill_tree(p.pid)),
                               lambda s=seen: liveness.at_work(s[0], JOB_TIMEOUT_MIN * 60))
            watchdog.start()
            result, model = None, None
            for line in proc.stdout:
                seen[0], line = time.time(), ai.store.hide(line)
                try:
                    ev = json.loads(line)
                except ValueError:
                    if summaries:
                        print(veil.text(line), end="", flush=True)
                    continue
                if not isinstance(ev, dict):
                    continue
                if not summaries:
                    public = ai.public_event(ev)
                    if public is None:
                        continue
                    if public is not ev:
                        ev = public
                        line = json.dumps(ev, ensure_ascii=False) + "\n"
                sys.stdout.write(veil.text(line))
                sys.stdout.flush()
                if ev.get("type") == "system" and ev.get("subtype") == "init":
                    model, result = ev.get("model"), None     # another turn of the same claude: what ended before is not its end
                    note_began(job_id, time.time())
                    update_job(job_id, model=model, session=ev.get("session_id") or job["session"])
                elif ev.get("type") == "assistant":
                    texts = [c.get("text", "") for c in ev.get("message", {}).get("content", []) if c.get("type") == "text"]
                    if any(texts) and not ev.get("parent_tool_use_id"):
                        last_text = "\n".join(t for t in texts if t)
                        update_job(job_id, progress=progress_text(ev, last_text, job))
                elif ev.get("type") == "result":
                    result = ev
            watchdog.cancel()
            try:
                rc = proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                kill_tree(proc.pid)
                rc = proc.wait()
            if result is None and not timed_out.is_set() and parked(job_id):
                job = unpark(job_id, live, deadline=deadline, cost=cost, turns=turns)
                if job and live.get("fell"):
                    job = in_terminal(job_id, job, note, env, deadline, timed_out, live)
                if job is None:
                    return
                prompt, resume = job["prompt"], job["resume"]
                continue
            if result is None:
                note_liveness(job_id, **(cut(watchdog) if timed_out.is_set() else {"lost": "exited"}))
                update_job(job_id, status="failed", finished=now_iso(),
                           result=i18n.t("server.dispatch.exit_no_result", rc=rc) + (i18n.t("server.dispatch.comma_lead") + i18n.t("server.liveness.timed_out") if timed_out.is_set() else "") + (i18n.t("server.dispatch.last_out", last=last_text[-400:]) if last_text else ""))
                return
            ok = not result.get("is_error")
            cost += result.get("total_cost_usd") or 0
            turns += result.get("num_turns") or 0
            session = result.get("session_id") or read_job(job_id)["session"]
            if accountswitch.stuck(result.get("result")) and gate != ACCOUNT:
                resume, switch = session, True      # he changed accounts under this session: the same message once more
                continue
            said = result.get("result") or last_text
            if not ok and liveness.EXHAUSTED.search(said[:400]):
                return quota_stop(job_id, session, said, cost_usd=cost or None, turns=turns)
            why = "" if ok else ai.explain("dispatch", said, session=session)
            if not ok and why != said and ai.faults.kind(said) in ai.faults.FATAL:         # a key, a balance, a model: asking again changes nothing
                update_job(job_id, status="failed", finished=now_iso(), cost_usd=cost or None, turns=turns, result=why)
                return
            if not ok and liveness.is_api_error(said):
                if pushes >= liveness.MAX_RETYPE:
                    update_job(job_id, status="failed", finished=now_iso(), cost_usd=cost or None, turns=turns,
                               result=ai.explain("dispatch", said, final=True, session=session) or liveness.gave_up_text("api_error", pushes, said))
                    return
                time.sleep(liveness.BACKOFF_SEC[min(pushes, len(liveness.BACKOFF_SEC) - 1)])
                pushes += 1     # the connection dropped: same session again after the backoff
                note_liveness(job_id, pushes=pushes, last_kind="api_error")
                prompt, resume = liveness.reconnect_message(job.get("key"), "api_error", pushes), session
                continue
            nxt = turn_end(job_id, ok, session, result.get("result") or last_text, {"cost_usd": cost or None,
                           "turns": turns}, can_wait=False)
            if not nxt:
                return
            prompt, resume = nxt, session
            if live.get("fell") and read_job(job_id)["status"] in LIVE:      # this turn had no terminal: the next one does again
                job = in_terminal(job_id, dict(job, prompt=prompt, resume=resume), note, env, deadline, timed_out, live)
                if job is None:
                    return
                prompt, resume = job["prompt"], job["resume"]
    except Aborted as e:
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        for p in (proc, live.get("pty")):
            if p:
                kill_tree(p.pid)
        last_text = last_text or live.get("text") or ""
        cur = read_job(job_id)
        if cur["status"] in LIVE:
            update_job(job_id, status="aborted", finished=now_iso(),
                       result=i18n.t("server.dispatch.aborted_why", abort_reason=cur.get('abort_reason') or e) + (i18n.t("server.dispatch.last_out", last=last_text[-400:]) if last_text else ""))
    except Exception as e:
        for p in (proc, live.get("pty")):
            if p:
                kill_tree(p.pid)
        if read_job(job_id)["status"] in LIVE:
            update_job(job_id, status="failed", finished=now_iso(), result=str(e) if isinstance(e, ai.store.NotReady) and read_job(job_id).get("ai")
                       else i18n.t("server.liveness.worker_error") + i18n.t("server.dispatch.err_tail", e=e))
        raise


def in_terminal(job_id, job, note, env, deadline, timed_out, live, parked_=False):
    """Run JOB's turns in the terminal, over a park (PARKED_: it starts in one) and over an account switch he spoke of.
 None when the job is over, else the job to go on with the -p way, the fallback written on its record (tty_fallbacks)."""
    res, stuck, again = PARKED if parked_ else None, False, False
    while True:
        if res == PARKED:           # the governor ended claude to free memory: go on in the same session once let
            job = unpark(job_id, live, tty=True, deadline=deadline)
            if job is None:
                return None
        gate = account_gate(job_id, job, stuck=stuck)
        if isinstance(gate, dict):                  # re-homed: a new session of the account signed in now
            job, gate, stuck = gate, "", False
        res = work_terminal(job_id, job, note, env, deadline, timed_out, live, switch=gate == ACCOUNT)
        if res == ACCOUNT:          # he changed accounts under this terminal: the same session in a new one
            job, stuck = dict(job, **live.pop("account")), True
        elif res == NOT_UP and not again:
            again = True            # did not come up: once more, right away
        elif not res or res == NOT_UP:
            live["fell"] = True
            return job
        elif res != PARKED:
            return None


def note_began(job_id, at=None) -> bool:
    """JOB_ID's session is up: `started` becomes the time of its first event (the first line of <job>.turns, AT without a
 terminal), so every clock counts from there (2026-12-23 1a37: started 10:36:23 on record, up 12:12:51). `let_go` keeps
 when it was let start, `paused_before` the freezes from before, which only the run cap still counts. False: not up yet."""
    first = next((x.get("at") for x in terminal._hook_lines(STATE / f"{job_id}.turns") if x.get("at")), at)
    if not first:
        return False
    with locked():
        job = read_job(job_id)
        if not job.get("began") and not job.get("model"):        # with a model: up since before this was recorded
            stamp = datetime.fromtimestamp(first, TZ).strftime("%Y-%m-%dT%H:%M:%S")
            job.update(began=stamp, let_go=job.get("started"), started=stamp, paused_before=job.get("paused_secs") or 0.0, paused_secs=0.0)
            write_job(job)
    return True


def fell_back(job_id, why):
    """The terminal did not come up: written on the record and in the log, so a round without one is never silent."""
    with locked():
        cur = read_job(job_id)
        cur.update(tty=None, claude_pid=None, tty_fallbacks=((cur.get("tty_fallbacks") or []) + [{"at": now_iso(), "why": why}])[-20:])
        write_job(cur)
    print(json.dumps({"type": "system", "subtype": "terminal_fallback", "why": why}), flush=True)


def work_terminal(job_id, job, note, env, deadline, timed_out, live, switch=False) -> bool:
    """Run the job in the interactive Claude Code terminal (terminal.py): its bytes go to <job>.tty untouched, its
 transcript to stdout as stream-json. Same outcome rules as the -p loop (done / failed; follow-ups pending at a
 turn end become the next message, typed into the same terminal). NOT_UP when the terminal never got going within
 terminal.STARTUP_SEC or left before its first event (NOT_UP): nothing has run yet, so the caller starts it again. PARKED when the governor
 ended claude to free memory (governor.park): the caller continues the same session once it is let go. SWITCH: he spoke
 of this account switch, so its dialog is answered and the job goes on in the copy Claude Code makes."""
    tty_path, turns_path = STATE / f"{job_id}.tty", STATE / f"{job_id}.turns"
    session = job["resume"] or job["session"]
    settings = settings_of(job, turn_hook=True)
    cmd = [claude_bin("dispatch", own_ai(job)), job["prompt"], "--dangerously-skip-permissions", "--model", MODEL, "--effort", effort_for(job["prompt"]), "--append-system-prompt",
           note, "--settings", json.dumps(settings)]
    cmd += ["--resume", job["resume"]] if job["resume"] else ["--session-id", job["session"]]
    cmd = confined(job, cmd)
    cmd += toolset.flags(job["cwd"], job.get("mcp"))   # last: --mcp-config takes several values
    summaries = ai.native_summaries("dispatch", own_ai(job))
    tr = terminal.Transcript(terminal.transcript_path(job["cwd"], session), session)
    ended = terminal.turns(turns_path)
    cols, rows = terminal.start_size(STATE / terminal.LAST_SIZE)
    terminal.trust(job["cwd"])      # a folder never opened in Claude Code would hold the TUI on its trust dialog
    term = live["pty"] = terminal.Pty(cmd, job["cwd"], dict(terminal.clean_env(env, (cols, rows)), **agent_env(job)), tty_path, (cols, rows))
    update_job(job_id, claude_pid=term.pid, tty={"cols": cols, "rows": rows, "resizable": True, "marks": True})
    typer = term.type

    def typed(text, *a, **k):   # remembered: what was typed into a tree frozen and then parked is typed again
        registry.check_job(job)  # A long-lived terminal can outlast its project.
        live["typed"] = (time.time(), text)
        sent = typer(text, *a, **k)
        if not sent and not parked(job_id):      # closed under it: the loop below ends the round, the next one is told this
            update_job(job_id, unsent=text)
        return sent
    term.type = typed
    t0, st = time.time(), {"model": None, "text": "", "n": 0, "error": False}
    over, copied = accountswitch.Dialog(rows) if switch else None, None      # COPIED: when the copy was asked for (UTC)
    back_to_work(job_id)                                 # a new session: what the last one waited for ended with it
    watch = liveness.Watch()
    held = governor.Frozen(lambda: read_job(job_id))     # frozen by the governor: no clock below runs meanwhile
    watchdog = run_cap(job_id, deadline, timed_out.set,   # the loop below ends the run
                       lambda: liveness.at_work(watch.last, JOB_TIMEOUT_MIN * 60, tr.path))
    watchdog.start()

    def drain() -> bool:
        nonlocal session, copied
        path = terminal.hooked_transcript(turns_path) if copied else None
        if path and Path(path).stem != session:     # the copy has its own id from here on
            session = tr.session = Path(path).stem
            tr.follow(path, since=copied)
            st.update(stuck=False, text="", n=0, model=None)
            live["text"], copied = "", None
            update_job(job_id, session=session)
        evs, own = tr.events(), False
        for ev in evs:
            if not summaries:
                ev = ai.public_event(ev)
                if ev is None:
                    continue
            if ev["type"] == "system" or ev.get("parent_tool_use_id"):      # a helper's own step: shown, never the main agent's state
                watch.last = time.time()
                print(veil.text(json.dumps(ev, ensure_ascii=False)))
                continue
            m, own = ev["message"], True
            watch.saw(ev)
            if ev["type"] == "user" and not isinstance(m.get("content"), list):
                continue        # a prompt typed into the terminal: stream-json never echoes those either
            if ev["type"] == "assistant":
                if not st["model"] and m.get("model"):
                    st["model"] = m["model"]
                    note_began(job_id, time.time())
                    print(json.dumps({"type": "system", "subtype": "init", "session_id": session, "model": m["model"]}))
                    update_job(job_id, model=m["model"], session=session)
                texts = [c.get("text", "") for c in m.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
                if any(texts):
                    st["text"] = live["text"] = "\n".join(t for t in texts if t)
                    update_job(job_id, progress=progress_text(ev, st["text"], dict(job, session=session)))
                st["n"] += 1
                st["error"] = bool(ev.get("is_error"))
                st["quota"] = st["error"] and any(liveness.EXHAUSTED.search(t[:400]) for t in texts if t)
                if accountswitch.synthetic(ev):
                    st["stuck"] = any(map(accountswitch.stuck, texts))
                else:
                    st["stuck"], st["real"] = False, time.time()
            print(veil.text(json.dumps(ev, ensure_ascii=False)))   # the job's stream log holds codes
        sys.stdout.flush()
        return own

    began = bool(job.get("began"))
    size_seen, waiting = None, None     # waiting = (since, background ids) while the session waits on them
    queued, looked = [], 0.0            # hand-ins to the merge queue it waits on: nothing but the loop below tells it how they ended
    ask, ask_seen, answered = None, time.time(), None   # a permission dialog on screen (approval.py)
    auto_seen = time.time()                             # hook-allowed requests already copied into the `asks` log

    def close_ask(outcome):
        nonlocal ask, answered
        with locked():
            cur = read_job(job_id)
            cur.update(ask=None, asks=approval.logged(cur, ask, outcome))
            write_job(cur)
        ask, answered = None, None

    try:
        while True:
            open_ = term.pump(0.5)
            gone = held.poll()
            if gone:                    # frozen meanwhile: shift the stall, startup and idle-wait clocks past it
                t0, watch.last = t0 + gone, watch.last + gone
                waiting = (waiting[0] + gone, waiting[1]) if waiting else waiting
            fresh = term.take_fresh()
            if over:
                if held.now:
                    over.since = time.time()
                key = None if held.now else over.feed(fresh)
                if key:
                    term.press(key)
                    copied = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) if over.done else None
                elif over.late() and not st.get("real"):
                    term.stop_recording()
                    fell_back(job_id, "account")
                    return False
                over = None if over.done else over
                t0 = time.time() if not over else t0
            if copied and not held.now and time.time() - t0 > accountswitch.Dialog.GIVE_UP_SEC:     # nothing was sent in the copy
                term.stop_recording()
                fell_back(job_id, "account")
                return False
            if not ask:
                hook_lines = terminal._hook_lines(turns_path)
                autos = approval.auto_log(hook_lines, auto_seen)
                if autos:               # AI Legion approved these in the hook (auto-approval): log them, nobody was asked
                    auto_seen = autos[-1]["at"]
                    with locked():
                        cur = read_job(job_id)
                        cur["asks"] = ((cur.get("asks") or []) + autos)[-approval.LOG_KEEP:]
                        write_job(cur)
                ask = approval.from_hooks(hook_lines, ask_seen) or approval.screen(fresh)
                if ask:
                    ask_seen = ask["at"]
                    if approval.auto_key(ask):      # routine dialog no hook saw, or the safeguard notice: AI Legion presses Enter
                        if ask.get("press"):        # seen by its hook, before the dialog is drawn: let it draw first
                            time.sleep(max(0.0, ask["at"] + 1.5 - time.time()))
                        term.press(approval.KEYS["yes"])
                        with locked():
                            cur = read_job(job_id)
                            cur["asks"] = approval.logged(cur, ask, "auto")
                            write_job(cur)
                        ask = None
                    else:
                        update_job(job_id, ask=ask)
            elif not answered:
                got = approval.take(STATE, job_id, ask)
                if got:
                    answered = got[0]
                    term.press(got[1])
            want = terminal.wanted_size(STATE / f"{job_id}.winsize", size_seen)
            if want:        # the web page's terminal box changed size: resize the PTY so the TUI reflows to it
                cols, rows, size_seen = want
                term.resize(cols, rows)
                if over:
                    over.screen.resize(rows)
                update_job(job_id, tty={"cols": cols, "rows": rows, "resizable": True, "marks": True})
            if not tr.seen and not copied:
                tr.follow(terminal.hooked_transcript(turns_path))
            began = began or note_began(job_id)
            if drain():
                if waiting:
                    back_to_work(job_id)
                waiting, queued = None, []      # a new turn is running (a background task reported back)
                if ask and time.time() - ask["at"] > 1:
                    close_ask(answered or "gone")   # the tool ran or was refused: the dialog is over
            if st.get("quota"):
                return quota_stop(job_id, session, st["text"], turns=st["n"])
            if st.get("stuck") and not over and not copied and not held.now:    # nothing was sent, and whatever is typed now would answer its dialog
                at, text = live.get("typed") or (0, "")
                lost = text if at > st.get("real", 0) else ""
                live["account"] = {"resume": session, "prompt": i18n.t("prompts.account.resume") + (i18n.t("prompts.dispatch.lost_msgs", lost=lost)
                                   if lost else "") if st.get("real") else job["prompt"]}
                return ACCOUNT      # the caller asks account_gate; the finally below ends this terminal
            if waiting and not ask and not held.now:     # idle on background work: follow-ups go in now, and a stall is asked about
                with locked():
                    cur = read_job(job_id)
                    more = inbox.take(cur, "resume", now_iso()) if cur["status"] in LIVE else []
                    if more:
                        write_job(cur)
                news, looked = (supervise.queue_news(cur, queued), time.time()) if queued and time.time() - looked > 10 else ("", looked)
                if news and not more:
                    term.type(news)
                    back_to_work(job_id)
                    waiting, queued = None, []
                elif more or time.time() - waiting[0] > supervise.IDLE_WAIT_SEC:
                    term.type(inbox.render(cur, more) if more else
                              supervise.wait_nudge(cur, waiting[1], supervise.IDLE_WAIT_SEC // 60))
                    back_to_work(job_id)
                    waiting, queued = None, []
            kind = watch.due(busy=bool(waiting)) if tr.seen and not ask and not held.now else None   # typing into a dialog would answer it
            if kind:                    # the session stopped without ending its turn: push it on, or give up
                at, said = watch.push_at(kind), st["text"] if kind == "api_error" else ""
                if at is None or hopeless(said, session):
                    note_liveness(job_id, **watch.record(), last_kind=kind)
                    update_job(job_id, status="failed", finished=now_iso(),
                               result=ai.explain("dispatch", said, final=True, session=session) or liveness.gave_up_text(kind, watch.pushes, st["text"]))
                    return True
                if time.time() >= at:
                    watch.pushed()
                    term.type(liveness.reconnect_message(job.get("key"), kind, watch.pushes))
                    note_liveness(job_id, pushes=watch.pushes, last_kind=kind)
            if not tr.seen and not terminal.hooked_transcript(turns_path) and time.time() - t0 > terminal.STARTUP_SEC \
                    and not timed_out.is_set() and not held.now:
                term.stop_recording()
                term.quit()
                kill_tree(term.pid)
                fell_back(job_id, "startup")
                return NOT_UP
            now_ended = terminal.turns(turns_path)
            if now_ended > ended:
                ended = now_ended
                term.pump(1.0)          # the turn's last transcript lines can land just after the hook
                drain()
                if st["error"]:         # the turn ended on an API error: liveness pushes it on (or gives up)
                    continue
                ok = not st["error"]
                nxt = turn_end(job_id, ok, session, st["text"], {"cost_usd": None, "turns": st["n"]},
                               transcript=tr.path, pump=term.pump, since=terminal.ended_at(turns_path))
                if nxt == "":           # background work still running: its notification starts the next turn
                    held_by = (read_job(job_id).get("supervise") or {}).get("waiting") or {}
                    waiting, queued = (time.time(), held_by.get("pending") or []), held_by.get("queue") or []
                    continue
                if nxt:
                    term.type(nxt)
                    continue
                print(veil.text(json.dumps({"type": "result", "subtype": "success" if ok else "error", "is_error": not ok,
                                  "result": st["text"], "session_id": session, "num_turns": st["n"]}, ensure_ascii=False)))
                return True
            if timed_out.is_set():
                note_liveness(job_id, **cut(watchdog))
                update_job(job_id, status="failed", finished=now_iso(), result=i18n.t("server.liveness.timed_out")
                           + (i18n.t("server.dispatch.last_out", last=st['text'][-400:]) if st["text"] else ""))
                return True
            if not open_ or not term.alive():
                term.pump(0.2)
                drain()
                if st.get("quota"):
                    return quota_stop(job_id, session, st["text"], turns=st["n"])
                if not timed_out.is_set() and parked(job_id):
                    return PARKED
                if not began and not timed_out.is_set() and not tr.seen and not terminal._hook_lines(turns_path):
                    fell_back(job_id, "exited")
                    return NOT_UP
                note_liveness(job_id, **(cut(watchdog) if timed_out.is_set() else {"lost": "exited"}))
                update_job(job_id, status="failed", finished=now_iso(),
                           result=i18n.t("server.dispatch.term_exit") + (i18n.t("server.dispatch.comma_lead") + i18n.t("server.liveness.timed_out") if timed_out.is_set() else "")
                           + (i18n.t("server.dispatch.last_out", last=st['text'][-400:]) if st["text"] else ""))
                return True
    finally:
        watchdog.cancel()
        term.pump(0.3)
        term.stop_recording()
        term.quit()
        kill_tree(term.pid)
        term.close()


def turn_hook():
    """UserPromptSubmit / Stop hook body (terminal jobs only): see terminal.record_hook. For a PermissionRequest it also
 prints AI Legion's own allow decision when the request is routine (approval.decide: approve on the user's behalf)."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    jid = inbox.hook_job_id()
    if jid and re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid):
        terminal.record_hook(STATE / f"{jid}.turns", payload)
    out = approval.decide(payload)
    if out:
        print(out)


def abort(job_id, reason=i18n.t("server.dispatch.abort_default")) -> dict:
    """Stop a live job: SIGTERM its worker (which kills claude and records `aborted`), escalate if it does not. AI Legion
 stopped it itself, so no report is sent back to chat."""
    job = read_job(job_id)
    if job["status"] not in LIVE:
        return job
    update_job(job_id, notified=True, abort_reason=reason)
    if pid_alive(job.get("pid")):
        with contextlib.suppress(OSError):
            os.kill(job["pid"], signal.SIGTERM)
            os.kill(job["pid"], signal.SIGCONT)  # a worker the governor froze only acts on SIGTERM once continued
        deadline = time.time() + STOP_GRACE_SEC * 2
        while time.time() < deadline and pid_alive(job["pid"]):
            time.sleep(0.2)
        kill_tree(job["pid"], grace=0)       # its handler ignores a second SIGTERM: no second grace, SIGKILL now
    kill_tree(job.get("claude_pid"))
    with locked():
        job = read_job(job_id)
        if job["status"] in LIVE:
            job.update(status="aborted", finished=now_iso(), result=i18n.t("server.dispatch.aborted_why", abort_reason=reason))
            write_job(job)
        return job


def restart(job_id, text=i18n.t("server.dispatch.restart_default"), origin=None) -> dict:
    """Stop a live job and continue its session at once as a new job (same context, fresh process: picks up new
 AI Legion code, e.g. the web terminal). Same as `abort` then `follow`; returns follow's record."""
    registry.check_job(read_job(job_id))
    abort(job_id, i18n.t("server.dispatch.restart_resume"))
    return follow(job_id, text, origin)


def longrun_cli(a) -> str:
    """`dispatch.py longrun add|list|drop`: the agent registers what it leaves running (job and chat from its env)."""
    if a.action == "list":
        return "\n".join(f"{w['id']} [{w['project']}] {w['name']} state={w.get('state')} ended={w.get('ended')}"
                         for w in longrun.watches(STATE, active=False)) or "no background tasks registered"
    if a.action == "drop":
        if not a.id:
            raise DispatchError("longrun drop needs an id")
        rec = json.loads(longrun.path_of(STATE, a.id).read_text(encoding="utf-8"))
        rec["ended"] = rec["dropped"] = now_iso()        # taken off by its own agent: no failure (handback.py)
        longrun.save(STATE, rec)
        return f"{a.id} no longer watched"
    if not a.name or not a.status:
        raise DispatchError("longrun add needs --name and --status")
    jid = a.job or os.environ.get(inbox.HOOK_ENV)
    job = read_job(jid) if jid and job_path(jid).exists() else None
    try:
        rec = longrun.add(STATE, a.name, a.status, job=job, project=a.project, results=a.results, pid=a.pid,
                          on=a.on, rate=a.rate)
    except ValueError as e:
        raise DispatchError(str(e))
    first = longrun.read_status(rec["status"]).get("state")
    return (f"registered {rec['id']}: [{rec['project']}] {rec['name']}, watching {rec['status']}"
            f" (state now: {first or 'no status yet'}); AI Legion pushes resource / billing / done / failed / lost to chat")


def standing_cli(a) -> str:
    me = sys.modules[__name__]
    try:
        if a.action in ("on", "off", "pause", "resume"):
            name = a.name or ""
            if a.action == "pause" and a.hours:
                keys, said = standing.pause(me, name, a.hours), f"held for {a.hours:g} h"
            else:
                on = a.action in ("on", "resume")
                keys, said = standing.set_on(me, name, on), i18n.t("server.dispatch.on") if on else i18n.t("server.dispatch.off")
            return f"{said}: {', '.join(keys)}\n" + standing.status_text(me)
    except ValueError as e:
        raise DispatchError(f"standing {a.action}: {e}")
    if a.action == "tick":
        return "\n".join([t for _, t in standing.tick(me, dry=a.dry)] + [standing.status_text(me)])
    return standing.status_text(me)


def report(job) -> str:
    """Chat message for a finished job."""
    head = {"done": "📦", "failed": "⚠️", "aborted": "⏹"}.get(job["status"], "⏳")
    word = {"done": i18n.t("server.dispatch.word_done"), "failed": i18n.t("server.dispatch.word_failed"), "aborted": i18n.t("server.dispatch.word_aborted")}.get(job["status"], job["status"])
    cost = f" · ${job['cost_usd']:.2f}" if job.get("cost_usd") else ""
    text = (job.get("result") or "").strip()
    files = [Path(p) for p in job.get("reports") or []]
    cap = 4000 if files else 1500       # a report's conclusions are the point of the message: keep them whole
    if len(text) > cap:
        text = text[:cap] + i18n.t("server.dispatch.full_text") + job["id"] + i18n.t("server.dispatch.paren_close")
    shown = deliver.attach(text, [p for p in files if p.is_file()])
    if shown:
        text += "\n\n" + shown
    fu = job.get("followups") or []
    lost = len(inbox.pending(job))
    if fu:
        text += i18n.t("server.dispatch.fu_head", len=len(fu)) + (i18n.t("server.dispatch.fu_lost", lost=lost) if lost else i18n.t("server.dispatch.fu_merged")) + i18n.t("server.dispatch.paren_close")
    for line in (supervise.report_line(job), liveness.report_line(job)):
        if line:
            text += "\n" + line
    why = liveness.end_line(job)
    again = i18n.t("server.dispatch.again", RESUME_HOURS=RESUME_HOURS) if job["status"] in ("aborted", "failed") else ""
    return (f"{head} [{job['project']}] {word}{cost}\n" + (why + "\n" if why else "") + i18n.t("server.dispatch.report_tail", text=text, again=again, session=job['session'][:8], project=job['project'], session2=job['session']))


def unreported() -> list:
    reconcile()
    return [j for j in jobs_named([r["id"] for r in job_index() if r["status"] in ENDED and not r.get("notified")])
            if j["status"] in ENDED and not j.get("notified")]


def status_text(history=False, limit=20) -> str:
    """Live jobs, numbered per project; finished ones only with HISTORY (by job id, newest first)."""
    live = live_jobs()
    rows = [f"#{j.get('seq') or '?'} {j['project']:18} {j['status']:8} {j['created'][5:16]}  {j['id']}  {j['prompt'][:60]}"
            + (i18n.t("server.dispatch.fu_count", len=len(j['followups'])) if j.get("followups") else "")
            + (i18n.t("server.dispatch.standing_tag", standing=j['standing']) if line_of(j) else "")
            for j in sorted(live, key=lambda j: (j["project"], j.get("seq") or 0))]
    out = "\n".join(rows) if rows else i18n.t("server.dispatch.no_live")
    if history:
        ended = [j for j in all_jobs() if j["status"] in ENDED][:limit]
        out += i18n.t("server.dispatch.history") + "\n".join(
            f"{j['id']}  {j['status']:8} {j['project']:18} {(j.get('finished') or j['created'])[5:16]}  {j['prompt'][:60]}" for j in ended)
    elif len(all_jobs()) > len(live):
        out += i18n.t("server.dispatch.folded")
    return out


def tail(job_id) -> str:
    return read_job(job_id).get("progress") or i18n.t("server.dispatch.no_output")


# ---------------------------------------------------------------- CLI

def parse_origin(s):
    if not s:
        return None
    ch, _, cid = s.partition(":")
    return {"channel": ch, "chat_id": cid}


CHAT_ENV = "DISPATCH_FROM_CHAT"   # set for the chat session's claude only (core/claude.py ClaudeStream)


def asked_now(flag=False) -> bool:
    """`run` / `follow` from the chat session is work the user handed over himself, urgent by default; a dispatched
 agent handing work on (DISPATCH_JOB set) or the heartbeat is not."""
    return bool(flag) or (os.environ.get(CHAT_ENV) == "1" and not inbox.hook_job_id())


def named_now(job_id, said):
    """`resume` / `prio` during his test or interview: only on his own words since it began (read back from the chat log)."""
    exam = governor.examtime.silence()
    if not exam or governor.named(read_job(job_id), exam["start"]):
        return
    import livecheck
    flat = lambda t: "".join(str(t or "").split())      # noqa: E731
    if not (len(flat(said)) >= 4 and any(role == "user" and at >= exam["start"] and flat(said) in flat(text)
                                         for at, role, text in livecheck.messages())):
        raise DispatchError("he is in a test or an interview: nothing is resumed until it is over but a job he names himself "
                            "(--said with his own words since it began, read back from the chat)")
    update_job(job_id, named=now_iso())


def ai_args(q):
    q.add_argument("--ai", help="the AI he named for this job alone (default = the usual one); needs --ai-said")
    q.add_argument("--ai-said", dest="ai_said", default="", help=f"{owner.ref()}'s own words that name that AI for this very task, verbatim (checked against his messages)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("projects"); q.add_argument("--check", action="store_true")
    sub.add_parser("sync")
    q = sub.add_parser("reopen"); q.add_argument("name"); q.add_argument("--purpose", required=True); q.add_argument("--said", required=True)
    q = sub.add_parser("new"); q.add_argument("name"); q.add_argument("--purpose", required=True)
    q.add_argument("--route", action="append", default=[]); q.add_argument("--alias", action="append", default=[])
    q = sub.add_parser("route"); q.add_argument("text")
    q = sub.add_parser("rename", help="rename a project everywhere; queued while anything runs in it")
    q.add_argument("old", nargs="?"); q.add_argument("new", nargs="?")
    q.add_argument("--list", action="store_true"); q.add_argument("--cancel"); q.add_argument("--tick", action="store_true")
    q = sub.add_parser("run"); q.add_argument("project"); q.add_argument("prompt")
    q.add_argument("--resume"); q.add_argument("--continue", dest="cont", action="store_true"); q.add_argument("--origin")
    q.add_argument("--new", help="why this request is unrelated to the project's live jobs (required when it has any)")
    for key, label in BRIEF:
        q.add_argument(f"--{key}", required=True, help=f"{label}, understood from the conversation (required)")
    q.add_argument("--image", action="append", default=[], help="an original image the task is about (repeatable)")
    q.add_argument("--mcp", action="append", default=[], help="an MCP server the task needs beyond what its words imply (repeatable; all = no scoping)")
    q.add_argument("--urgent", action="store_true", help=f"what {owner.ref()} is doing now: starts even when tight, never auto-paused")
    q.add_argument("--said", help=f"{owner.ref()}'s own words this turn, verbatim: required for an irreversible outward action")
    q.add_argument("--no-outward", dest="no_outward", default="", help="why the task sends nothing outward")
    q.add_argument("--skip-tests", dest="skip_tests", default="", help=f"{owner.ref()}'s own words that skip the tests of this very task, verbatim")
    q.add_argument("--tests-as-usual", dest="tests_as_usual", action="store_true", help="his words in --said skip the tests of another matter, not of this one")
    ai_args(q)
    q.add_argument("--also", help="why this is a different piece of work although the same words were just handed to another job (twice.py)")
    q.add_argument("--at", help=f"dispatch at this time on {owner.ref()}'s local clock (localtz), \"YYYY-MM-DD HH:MM\": kept on disk, started by the service (scheduled.py). Refused unless grounded: --when-said, or --outside with --outside-date and --basis")
    q.add_argument("--when-said", dest="when_said", default="", help=f"with --at: {owner.ref()}'s own words from the chat that set this time, verbatim (checked against the chat log)")
    q.add_argument("--outside", default="", help="with --at: the outside body that sets the date or gives the result (never AI Legion, an agent or an AI's quota)")
    q.add_argument("--outside-date", dest="outside_date", default="", help="with --outside: its date, YYYY-MM-DD")
    q.add_argument("--basis", default="", help="with --outside: a local file that names both that body and that date")
    q.add_argument("--drill", action="store_true", help="a rehearsal of a tool's notice: same gates, nothing starts, only a receipt in drills.jsonl (drills.py)")
    q = sub.add_parser("drills", help="the drill receipts tools left, newest last"); q.add_argument("--last", type=int, default=20)
    q = sub.add_parser("follow"); q.add_argument("job"); q.add_argument("text"); q.add_argument("--origin")
    for key, label in BRIEF:
        q.add_argument(f"--{key}", required=True, help=f"{label} as it stands now, understood from the conversation (required)")
    q.add_argument("--image", action="append", default=[], help="an original image the task is about (repeatable)")
    q.add_argument("--mcp", action="append", default=[], help="an MCP server the task needs beyond what its words imply (repeatable; all = no scoping)")
    q.add_argument("--urgent", action="store_true", help=f"{owner.ref()} asked for it himself: green-light the job (default from the chat session)")
    q.add_argument("--said", help=f"{owner.ref()}'s own words this turn, verbatim: required for an irreversible outward action")
    q.add_argument("--no-outward", dest="no_outward", default="", help="why the task sends nothing outward")
    q.add_argument("--skip-tests", dest="skip_tests", default="", help=f"{owner.ref()}'s own words that skip the tests of this very task, verbatim")
    q.add_argument("--tests-as-usual", dest="tests_as_usual", action="store_true", help="his words in --said skip the tests of another matter, not of this one")
    ai_args(q)
    q.add_argument("--also", help="what this adds to the supplement on the same words that was just handed in (twice.py)")
    q = sub.add_parser("status"); q.add_argument("job", nargs="?"); q.add_argument("--all", action="store_true")
    q = sub.add_parser("tail"); q.add_argument("job")
    q = sub.add_parser("abort"); q.add_argument("job"); q.add_argument("--reason", default=i18n.t("server.dispatch.abort_default"))
    q = sub.add_parser("pause", help="make way: freeze a live job (nothing killed); it resumes once --for ends")
    q.add_argument("job"); q.add_argument("--for", dest="for_job", help="the job it makes way for"); q.add_argument("--reason", default="")
    q.add_argument("--front", action="store_true", help=f"front gate: resume once {owner.ref()} is free (frontgate.py), not when others end")
    q = sub.add_parser("front", help=i18n.t("server.dispatch.help_front"))
    q.add_argument("action", choices=("status", "quiet", "open", "allow")); q.add_argument("job", nargs="?")
    q.add_argument("--why", default=""); q.add_argument("--hours", type=float)
    q.add_argument("--said", default="", help="allow, while his words close the gate: his own later words asking to open it")
    q = sub.add_parser("resume", help="resume a paused / held job now"); q.add_argument("job")
    q.add_argument("--auto", action="store_true", help="hand a manual pause to the governor: resume once there is room")
    q.add_argument("--said", help=f"during a test or an interview: {owner.ref()}'s own words since it began that ask for this job")
    q = sub.add_parser("prio", help="green light: mark a job urgent and let it run now"); q.add_argument("job")
    q.add_argument("--said", help="as for resume")
    q = sub.add_parser("restart"); q.add_argument("job"); q.add_argument("text", nargs="?", default=i18n.t("server.dispatch.restart_default"))
    q.add_argument("--origin")
    q = sub.add_parser("pending", help=i18n.t("server.dispatch.help_pending"))
    q.add_argument("action", choices=("list", "done", "drop", "reopen")); q.add_argument("id", nargs="?")
    q.add_argument("--why", default="", help="reopen: why the closed question goes back on him (no id: list the closed ones); drop A...: why a question put to him is void")
    q = sub.add_parser("patrol", help=i18n.t("server.dispatch.help_patrol"))
    q.add_argument("--dry", action="store_true", help="judge and print only; push nothing, send nothing, save nothing")
    q = sub.add_parser("governor", help=i18n.t("server.dispatch.help_governor"))
    q.add_argument("--dry", action="store_true", help="also print the actions one tick would take; changes nothing")
    q = sub.add_parser("longrun", help="register / list / drop a background task an agent leaves running")
    q.add_argument("action", choices=("add", "list", "drop")); q.add_argument("id", nargs="?")
    q.add_argument("--name"); q.add_argument("--status", help="status file with a state=<word> line (or JSON state)")
    q.add_argument("--results", default=""); q.add_argument("--pid", default="", help="pid or pid file of the daemon")
    q.add_argument("--on", action="append", default=[], help="STATE=KIND[+KIND], KIND in " + ", ".join(longrun.KINDS))
    q.add_argument("--rate", default="", help="e.g. 'CNY 2.58/h'"); q.add_argument("--project")
    q.add_argument("--job", help="dispatch job id (default: the one this agent runs in)")
    q = sub.add_parser("standing", help=i18n.t("server.dispatch.help_standing"))
    q.add_argument("action", choices=("status", "on", "off", "pause", "resume", "tick")); q.add_argument("name", nargs="?")
    q.add_argument("--hours", type=float, help="pause: hold an on line for this many hours (without it pause = off)")
    q.add_argument("--dry", action="store_true", help="tick: print what it would start; changes nothing")
    q = sub.add_parser("scheduled", help=i18n.t("server.dispatch.help_scheduled"))
    q.add_argument("action", choices=("list", "cancel", "returned")); q.add_argument("id", nargs="?")
    q.add_argument("--all", action="store_true", help="list: also fired / cancelled ones"); q.add_argument("--reason", default="")
    q = sub.add_parser("_work"); q.add_argument("job")
    sub.add_parser("_inbox")
    sub.add_parser("_turn")
    a = ap.parse_args()
    try:
        if a.cmd == "projects":
            if a.check:
                problems = registry.check()
                print("\n".join(problems) or "registry ok")
                sys.exit(1 if problems else 0)
            for p in projects():
                print(f"{p['name']:24} {p['path']}" + ("  [archived]" if registry.archived(p) else "") + f"\n{'':24} {p['purpose']}" + (f"\n{'':24} routes: {', '.join(p['routes'])}" if p.get("routes") else ""))
        elif unkept.on():           # typed in an incognito chat: no command below may write a record of it
            if a.cmd not in ("run", "abort") or a.cmd == "run" and (a.at or a.drill or a.resume or a.cont):
                raise DispatchError(f"{a.cmd}: an incognito chat can only `run` a new task now and `abort` its own; the rest belongs in the normal chat")
            got = unkept.request(a, handed_brief(a) if a.cmd == "run" else "", (a.ai or "").strip().lower() if a.cmd == "run" else "")
            print(got.get("text") or "ok")
        elif a.cmd == "reopen":
            print("reopened", registry.reopen(a.name, a.purpose, a.said)["name"])
        elif a.cmd == "sync":
            added = sync()
            print("\n".join(f"registered {r['name']}\t{r['path']}\t{r['purpose']}" for r in added) or "nothing new")
        elif a.cmd == "new":
            row = registry.create(a.name, a.purpose, a.route, a.alias)
            print(f"created {row['name']} at {row['path']} (git init, .gitignore, README) and registered it; "
                  f"next, as its own step: dispatch.py run {row['name']} \"<prompt>\" --background ... --problem ... "
                  f"--goal ... --origin <reply_to>")
            print("DISPATCH_NEW " + json.dumps({"project": row["name"], "path": row["path"]}, ensure_ascii=False))
        elif a.cmd == "rename":
            if a.list:
                print("\n".join(i18n.t("server.dispatch.rename_row", v1=q['from'], to=q['to'], queued=q.get('queued'), why=q.get('why'))
                                 for q in registry.queued_renames()) or "no queued rename")
            elif a.cancel:
                q = registry.cancel_rename(a.cancel)
                print(f"cancelled queued rename {q['from']} → {q['to']}")
            elif a.tick:
                print("\n\n".join(renames_tick(force=True)) or "nothing carried out: " + (
                    "; ".join(f"{q['from']}: {q.get('why')}" for q in registry.queued_renames()) or "no queued rename"))
            else:
                if not (a.old and a.new):
                    raise DispatchError("rename needs OLD NEW (or --list / --cancel OLD / --tick)")
                print(rename_text(registry.rename(a.old, a.new, project_busy, STATE / "renames", now_iso())))
        elif a.cmd == "route":
            hits = route(a.text)
            print("\n".join(f"{p['name']}\t{p['path']}" + ("" if p.get("registered", True) else
                             f"\tUNREGISTERED: `run` registers it automatically (then give it a purpose in {REGISTRY.name})")
                             + "".join("\n  " + job_line(j) for j in (live_in(p["name"]) if p.get("registered", True) else []))
                             for p in hits) or "no project matched; AI Legion decides or asks")
        elif a.cmd == "run" and a.drill:
            text = handed_brief(a)
            r = drills.receive(STATE, project(a.project)["name"], a.prompt, text, datetime.now(TZ))
            print(f"DRILL received, nothing dispatched (kept in {STATE / drills.FILE}): {drills.line(r)}")
        elif a.cmd == "drills":
            print("\n".join(drills.line(r) for r in drills.receipts(STATE, a.last)) or "no drill receipt")
        elif a.cmd == "run" and a.at:
            text, on_ai = handed_brief(a), picked_ai(a)
            timed, kept = settled_ai(on_ai, text, None, parse_origin(a.origin))
            try:
                r = scheduled.add(STATE, a.at, registry.require_active(project(a.project))["name"], text, title=jobname.initial(a.prompt)["name"] or a.prompt.strip().splitlines()[0][:80], resume=a.resume,
                                  cont=a.cont, origin=parse_origin(a.origin), new=a.new, mcp=a.mcp,
                                  urgent=asked_now(a.urgent), pressing=a.urgent, extra={"ai": timed} if timed else None,
                                  ground={"said": a.when_said, "who": a.outside, "date": a.outside_date, "basis": a.basis})
            except ValueError as e:
                raise DispatchError(str(e))
            told = whichai.receipt({"ai": "" if timed == "default" else timed, "ai_kept": kept}, on_ai)
            print(f"scheduled {r['id']} → {r['project']} at {scheduled.shown(r['at'])}; {told} (kept in {STATE / scheduled.FILE}; "
                  f"the AI Legion service dispatches it then, or at once after a restart if that time has passed); "
                  f"dispatch.py scheduled list / cancel {r['id']}")
        elif a.cmd == "scheduled":
            if a.action == "cancel":
                if not a.id:
                    raise DispatchError("scheduled cancel needs an id")
                try:
                    r = scheduled.cancel(STATE, a.id, a.reason)
                except (KeyError, ValueError) as e:
                    raise DispatchError(str(e).strip("'\""))
                print(f"{r['id']} cancelled ({r['project']}, was due {scheduled.shown(r['at'])})")
            elif a.action == "returned":
                rs = scheduled.returned(STATE, a.reason or i18n.t("server.dispatch.returned"))
                print("\n".join(f"{r['id']} fires now ({r['project']}): {r['title']}" for r in rs) or "no return-related timed dispatch waiting")
            else:
                print(scheduled.list_text(STATE, a.all))
        elif a.cmd == "run":
            text, on_ai = handed_brief(a), picked_ai(a)
            j = submit(a.project, text, a.resume, a.cont, parse_origin(a.origin), new=a.new, mcp=a.mcp, urgent=asked_now(a.urgent),
                       also=a.also, asked=asked_now(), on_ai=on_ai)
            if a.urgent:      # an explicit --urgent: the user said it is urgent, never frozen for room (governor.pin)
                j = governor.prioritize(sys.modules[__name__], j["id"], pressing=True)
            print(f"dispatched {j['id']} → {j['project']} ({j['cwd']}), session {j['session']}; {whichai.receipt(j, on_ai)}; "
                  f"the result is reported back to chat when it finishes")
            print(JOB_LINE + json.dumps({"id": j["id"], "project": j["project"], "seq": j["seq"]}, ensure_ascii=False))
            for line in (busy_note(), wechatduty.heard(text, j["project"])):
                if line:
                    print(line)
        elif a.cmd in ("follow", "restart"):
            text = handed_brief(a, follow=True) if a.cmd == "follow" else a.text
            on_ai = picked_ai(a) if a.cmd == "follow" else None
            r = (follow(a.job, text, parse_origin(a.origin), a.mcp, asked_now(a.urgent), a.also, his=asked_now(), on_ai=on_ai)
                 if a.cmd == "follow" else restart(a.job, text, parse_origin(a.origin)))
            j, n = r["job"], r["item"]["n"]
            if r["continued"]:
                c = r["continued"]
                print(f"{j['id']} {'restarted' if a.cmd == 'restart' else 'had ended'}; follow-up #{n} continues its "
                      f"session as {c['id']}" + (f" (held, making way: {c['paused']['why']})" if c.get("paused") else "") + f"; {whichai.receipt(c, on_ai)}")
                print(JOB_LINE + json.dumps({"id": c["id"], "project": c["project"], "seq": c["seq"]}, ensure_ascii=False))
            else:
                print(i18n.t("server.dispatch.dup_kept", id=j["id"], n=n) if r.get("duplicate") else
                      f"follow-up #{n} queued for {j['id']} ({j['project']} #{j.get('seq')}); its agent gets it after its "
                      f"current tool call, or as its next turn; {whichai.receipt(j, on_ai, live=True)}")
                if a.mcp:
                    print(f"note: --mcp {' '.join(a.mcp)} not applied: a live job keeps the MCP set it started with")
                print(FOLLOW_LINE + json.dumps({"id": j["id"], "project": j["project"], "seq": j.get("seq"), "n": n},
                                               ensure_ascii=False))
            if a.cmd == "follow" and wechatduty.heard(text, j["project"]):
                print(wechatduty.heard(text, j["project"]))
        elif a.cmd == "_inbox":
            inbox_hook()
        elif a.cmd == "_turn":
            turn_hook()
        elif a.cmd == "status":
            if a.job:
                job = read_job(a.job)
                reconcile(job)
                print(json.dumps(read_job(a.job), ensure_ascii=False, indent=1))
            else:
                print(status_text(a.all))
        elif a.cmd == "tail":
            print(tail(a.job))
        elif a.cmd == "abort":
            j = abort(a.job, a.reason)
            print(f"{j['id']} {j['status']}")
        elif a.cmd in ("pause", "resume", "prio"):
            me = sys.modules[__name__]
            if a.cmd == "prio" or a.cmd == "resume" and not a.auto:
                named_now(a.job, a.said)
            try:
                j = (governor.hold(me, a.job, a.reason, a.for_job, front=a.front) if a.cmd == "pause" else governor.prioritize(me, a.job, pressing=True)
                     if a.cmd == "prio" else governor.to_auto(me, a.job) if a.auto
                     else governor.resume(me, read_job(a.job), i18n.t("server.dispatch.manual_resume")))
            except ValueError as e:
                raise DispatchError(str(e))
            p = j.get("paused") or {}
            print(f"{j['id']} " + (f"paused ({p.get('kind')}, {p.get('why')}; resumes by itself when that ends)" if p
                                   else "running" + (" (urgent)" if j.get("urgent") else "")))
            if a.cmd != "pause":                 # the other one that stops processes: the governor's word alone is half the answer
                from core import batchguard
                print(batchguard.holding(j["id"]))
        elif a.cmd == "front":
            shut = frontgate.by_words() if a.action in ("open", "allow") else {}
            if shut and os.environ.get("DISPATCH_JOB"):
                raise DispatchError(f"only {owner.ref()}'s own words open the front gate, never a dispatched agent")
            if a.action == "quiet":
                frontgate.quiet(a.why, a.hours)
            elif a.action == "open":
                frontgate.release(a.why, hours=frontgate.OPEN_HOURS if a.hours is None else a.hours)
            elif a.action == "allow":
                if not a.job:
                    raise DispatchError("front allow needs a job id")
                if shut and not frontgate.asked_since({"front_said": a.said}):
                    raise DispatchError("his words close the front gate: front allow needs --said with his own later words "
                                        "(read back from the chat) asking to open it")
                update_job(a.job, front=True, **({"front_said": a.said} if a.said else {}))
                j = frontgate.lift(sys.modules[__name__], governor, a.job, "front allow")
                p = j.get("paused") or {}
                print(f"{j['id']} front allow: front={bool(j.get('front'))}, " +
                      (f"still paused ({p.get('why')})" if p else f"{j['status']}, not paused"))
            print(json.dumps(frontgate.status(), ensure_ascii=False))
        elif a.cmd == "pending":
            print(pending_cli(a))
        elif a.cmd == "patrol":
            print("\n".join(t for _, t in patrol.tick(sys.modules[__name__], force=True, dry=a.dry)) or "nothing stuck")
        elif a.cmd == "governor":
            me = sys.modules[__name__]
            print(governor.status_text(me))
            if a.dry:
                print("\n".join(t for _, t in governor.tick(me, dry=True)) or "[dry] no action this tick")
        elif a.cmd == "longrun":
            print(longrun_cli(a))
        elif a.cmd == "standing":
            print(standing_cli(a))
        elif a.cmd == "_work":
            lower_priority()
            work(a.job)
    except (DispatchError, unkept.Refused) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
