# SPDX-License-Identifier: MIT
"""Liveness of dispatch jobs: notice when a dispatched agent has silently stopped, and bring it back.

Once a job's API connection dropped mid-response. Claude Code ended the turn with a
synthetic "API Error: Connection lost mid-response" message but fired no Stop hook, so the worker kept waiting for a
turn end that never came: the record said `running` for 40 minutes, nobody was told, and the work sat still until Mr
the user noticed. supervise.py only acts when a turn ends; this module covers the ways a job can stop without one.

Two layers, each where it can see the failure:

1. In the worker (dispatch.work / work_terminal), which owns the claude process. Watch reads every transcript event
 and reports `api_error` (the last main-agent message is an API error and nothing followed for API_ERR_GRACE_SEC)
 or `stall` (no transcript event for STALL_SEC while no tool call, background task or supervisor verdict is
 outstanding). The worker then waits BACKOFF_SEC (the network may be coming back) and types reconnect_message into
 the same session: same context, nothing lost. After MAX_RETYPE pushes the job ends `failed` with gave_up_text.
2. Outside the worker (the Tenth Legion service's dispatch watcher, every 15 s). A job whose worker vanished (killed,
 crash, service restart) or whose claude exited without ending its turn is tagged `liveness.lost`; the watcher
 continues its session as a new job (dispatch.recover_lost -> follow) and posts notice_text to the chat, at most
 MAX_RESUME times along one chain. Past that, or when the in-worker pushes ran out, the normal report goes out
 with report_line saying what was tried. A job Tenth Legion stopped itself (abort / restart) is never resumed.
3. On every abnormal end (a voice job once hit the 3 h cap, was marked failed and nobody was told), end_reason
 reads why it ended: a timeout (`lost = timeout`, or the legacy result text) is resumable like a lost process and
 shares the chain's MAX_RESUME; quota, a Tenth Legion worker error, pushes already used up or the agent's own failed turn
 are not. Either way the chat gets one line at once: notice_text when it was resumed, end_line atop the report when not.
4. No timeout is ever a dead end (standing lines that timed out were resumed
 "attempt 1/2", with nothing to keep them going once 2/2 was used). resume_cap: a standing round's timeout is resumed
 with no cap while its line wants a round (in hours, not paused; dispatch.recover_lost asks standing.wants); any
 other kind on a round falls back to the line, which starts a fresh round within seconds (standing.py). An ordinary
 job whose resumes ran out (exhausted) is handed to Tenth Legion's patrol at once (patrol.kick from the watcher), which
 judges and pushes it on; the report says so instead of "waiting for your decision".
5. The run cap is there to end a hung or runaway job, not a working one. 2026-12-09..15: it ended 45 of 200 jobs, 44 of
 them with a sign of work in the last 30 min, each losing its background work and starting over in a new job. So at the
 cap a job that is at_work goes on in its own session; it ends once quiet, or when run_more is used up (the same total
 a chain of timeouts got), and then goes to the patrol like any exhausted chain.

6. A session that "belongs to another account" (he signed in to another one, 2026-12-16) is neither silent nor lost: the
 worker sees Claude Code's own line and goes on with the option for a switch he spoke of, else in a new session of the
 account signed in now (dispatch.rehome); `lost = account` is only on records from before 2026-12-21.

Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import contextlib
import os
import re
import time
import sys
from pathlib import Path
from datetime import datetime
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

API_ERR_GRACE_SEC = float(os.environ.get("DISPATCH_API_ERR_GRACE") or 20)   # a late Stop hook still wins in this window
STALL_SEC = float(os.environ.get("DISPATCH_STALL_SEC") or 20 * 60)
BACKOFF_SEC = tuple(float(x) for x in (os.environ.get("DISPATCH_BACKOFF") or "60,180,300").split(","))
MAX_RETYPE = int(os.environ.get("DISPATCH_MAX_RETYPE") or 3)      # in-session pushes per job
MAX_RESUME = int(os.environ.get("DISPATCH_MAX_RESUME") or 2)      # lost-process continuations per chain
ACTIVE_SEC = 40 * 60       # past the run cap, a sign of work this recent means the agent is working, not hung
RESUMABLE = ("vanished", "exited", "timeout")
KIND_ZH = i18n.Words({"api_error": "server.liveness.api_error", "stall": "server.liveness.stall", "vanished": "server.liveness.vanished", "exited": "server.liveness.exited",
           "timeout": "server.liveness.timeout", "quota": "server.liveness.quota", "worker": "server.liveness.worker", "turn": "server.liveness.turn",
           "account": "server.liveness.account"})
QUOTA = re.compile(r"usage limit|hit your (\w+ )?limit|limit reached|credit balance|out of (extra )?usage", re.I)


EXHAUSTED = re.compile(r"hit your (?:weekly |usage )?limit\b|(?:weekly|usage) limit (?:reached|exceeded)|out of (?:extra )?usage credits", re.I)
CODEX_RESET = re.compile(r"\b(\d\d)-(\d\d) (\d\d):(\d\d) ([A-Z]{2,6})\b")


def quota_hold(text, now=None):
    """Only provider errors enter here. An unknown reset still allows an explicit same-session follow."""
    from core import localtz
    import quota
    now = now or datetime.now(localtz.zone())
    hold = {"lost": "quota"}
    try:
        reset = quota.parse_reset(text, now)
        match = CODEX_RESET.search(text)
        if match:
            month, day, hour, minute = map(int, match.groups()[:4])
            reset = now.replace(year=now.year + (month < now.month), month=month, day=day,
                                hour=hour, minute=minute, second=0, microsecond=0)
            if localtz.abbr(reset, now.tzinfo) != match[5]:
                return hold
        if reset and 0 < (reset - now).total_seconds() <= 8 * 86400:
            hold["quota_until"] = reset.timestamp()
    except (ValueError, OverflowError):
        pass
    return hold


def quota_wait(job, now):
    """The overseer and patrol must not spend a retry while the provider is closed."""
    lv = job.get("liveness") or {}
    return job.get("status") == "failed" and lv.get("lost") == "quota" and now < lv.get("quota_until", float("inf"))


def at_work(last, cap_sec, transcript=None, now=None) -> bool:
    """Was there a sign of work lately: the session's LAST event, or a line one of its subagents wrote (their own files
 beside TRANSCRIPT; the main session is silent meanwhile)? The window never exceeds a quarter of the run cap."""
    for p in (Path(transcript).with_suffix("") / "subagents").glob("*.jsonl") if transcript else ():
        with contextlib.suppress(OSError):
            last = max(last, p.stat().st_mtime)
    return (time.time() if now is None else now) - last < min(ACTIVE_SEC, cap_sec / 4)


def run_more(job, cap_sec) -> float:
    """Seconds a working job may go on past its run cap: what its chain's continuations would have added up to."""
    return cap_sec * max(0, MAX_RESUME - ((job or {}).get("liveness") or {}).get("resumes", 0))


def is_api_error(text) -> bool:
    return (text or "").lstrip().startswith("API Error")


class Watch:
    """Per-job liveness state inside the worker; feed it every drained event, ask due on every loop tick."""

    def __init__(self, now=None):
        self.last = time.time() if now is None else now
        self.error, self.open, self.pushes, self.kind, self.since = False, set(), 0, None, None

    def saw(self, ev, now=None):
        self.last = time.time() if now is None else now
        content = (ev.get("message") or {}).get("content")
        blocks = content if isinstance(content, list) else []
        if ev.get("type") == "assistant":
            self.error = bool(ev.get("is_error"))
        for b in blocks:            # tool calls still waiting for their result (parallel calls each count)
            if isinstance(b, dict) and b.get("type") == "tool_use":
                self.open.add(b.get("id"))
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                self.open.discard(b.get("tool_use_id"))
        if not self.error:
            self.kind = self.since = None

    def due(self, busy=False, now=None):
        """'api_error' / 'stall' once the session needs a push (BUSY: background work or a verdict is outstanding)."""
        now = time.time() if now is None else now
        if self.error and now - self.last >= API_ERR_GRACE_SEC:
            return "api_error"
        if not busy and not self.open and now - self.last >= STALL_SEC:
            return "stall"
        return None

    def push_at(self, kind, now=None):
        """When to type the next push for KIND (after the backoff), or None once MAX_RETYPE pushes are used."""
        now = time.time() if now is None else now
        if self.pushes >= MAX_RETYPE:
            return None
        if self.kind != kind or self.since is None:
            self.kind, self.since = kind, now
        return self.since + BACKOFF_SEC[min(self.pushes, len(BACKOFF_SEC) - 1)]

    def pushed(self, now=None):
        self.pushes += 1
        self.last, self.kind, self.since, self.error = time.time() if now is None else now, None, None, False

    def record(self) -> dict:
        return {"pushes": self.pushes}


def reconnect_message(key, kind, n) -> str:
    what = (i18n.t("prompts.liveness.api_lost") if kind == "api_error" else
            i18n.t("prompts.liveness.silent", int=int(STALL_SEC // 60)))
    return (i18n.t("prompts.liveness.retype", v1=key or '-', what=what, n=n, MAX_RETYPE=MAX_RETYPE))


def gave_up_text(kind, pushes, last="") -> str:
    return (i18n.t("server.liveness.gave_up", get=KIND_ZH.get(kind, kind), pushes=pushes)
            + (i18n.t("server.liveness.last", last=last[-400:]) if last else ""))


def resume_cap(job, kind):
    """How many continuations a chain may get for KIND: None (no cap) for a standing round's timeout, else MAX_RESUME."""
    return None if kind == "timeout" and (job or {}).get("standing") else MAX_RESUME


def _nth(job, n, kind=None) -> str:
    cap = resume_cap(job, kind or (job.get("liveness") or {}).get("lost"))
    return i18n.t("server.liveness.nth_standing", n=n) if cap is None else i18n.t("server.liveness.nth", n=n, cap=cap)


def exhausted(job) -> bool:
    """An ordinary job that ended resumable but used up its continuations (or could not be continued)."""
    r = end_reason(job)
    lv = job.get("liveness") or {}
    return bool(r and r[1] and not lv.get("resumed_as") and not job.get("standing"))


def resume_text(job, n) -> str:
    lost = (job.get("liveness") or {}).get("lost")
    return (i18n.t("prompts.liveness.resume", get=KIND_ZH.get(lost, lost), _nth=_nth(job, n)))


def notice_text(job, nxt) -> str:
    lv = nxt.get("liveness") or {}
    return (i18n.t("server.liveness.resumed", project=job['project'], seq=job.get('seq') or '?', get=KIND_ZH.get((job.get('liveness') or {}).get('lost'), i18n.t("server.liveness.interrupted")), _nth=_nth(job, lv.get('resumes')), id=nxt['id']))


def end_reason(job):
    """(kind, resumable) for a job that ended without finishing, read from its liveness tag and result; None for a job
 that finished, or that Tenth Legion stopped itself."""
    lv, text = job.get("liveness") or {}, (job.get("result") or "").strip()
    if job.get("status") not in ("failed", "aborted"):
        return None
    if lv.get("lost") == "quota" or (job["status"] == "failed" and EXHAUSTED.search(text[:400])):
        return "quota", False
    if lv.get("lost") in RESUMABLE:
        return lv["lost"], True
    if lv.get("lost") == "account":             # goes on once he spoke of the switch (dispatch.account_tick)
        return "account", False
    if job["status"] == "failed" and i18n.t("server.liveness.timed_out") in text:     # records from before the worker tagged timeouts
        return "timeout", True
    if job["status"] == "aborted":
        return None
    if lv.get("last_kind") in ("api_error", "stall") and lv.get("pushes", 0) >= MAX_RETYPE \
            and text.startswith(KIND_ZH[lv["last_kind"]]):
        return lv["last_kind"], False
    if QUOTA.search(text[:400]) or used_up(text[:1500]):
        return "quota", False
    if text.startswith(i18n.t("server.liveness.worker_error")):
        return "worker", False
    return "turn", False


def used_up(text) -> bool:
    """Does TEXT carry Tenth Legion's own words for a plan or balance used up (ai/faults.py USED_UP, in any language pack)?"""
    for key in ("ai.fault.codex_plan", "ai.fault.plan", "ai.fault.balance"):
        for code in i18n.LANGS:
            frag = max(re.split(r"\{\w+\}", i18n.t(key, code)), key=len).strip()
            if len(frag) >= 8 and frag in text:
                return True
    return False


def end_line(job) -> str:
    """One sentence for the top of the chat report of an abnormal end: why it ended and what was done about it."""
    r = end_reason(job)
    if not r:
        return ""
    kind, resumable = r
    lv = job.get("liveness") or {}
    if resumable and job.get("standing"):
        did = i18n.t("server.liveness.standing_next", standing=job['standing'])
    elif resumable:
        did = (i18n.t("server.liveness.resume_cap", resumes=lv.get('resumes', 0), MAX_RESUME=MAX_RESUME)
               if lv.get("resumes", 0) >= MAX_RESUME else i18n.t("server.liveness.resume_failed"))
    elif kind in ("api_error", "stall"):
        did = i18n.t("server.liveness.push_cap", pushes=lv.get('pushes'))
    elif kind == "account":
        did = i18n.t("server.liveness.account_did")
    elif kind == "quota":
        did = i18n.t("server.liveness.quota_did")
    else:
        did = i18n.t("server.liveness.other_did")
    return i18n.t("server.liveness.ended", KIND_ZH=KIND_ZH[kind], did=did)


def report_line(job) -> str:
    """One line for the chat report when liveness monitoring acted on this job (or its chain)."""
    lv = job.get("liveness") or {}
    parts = []
    if lv.get("pushes") and (end_reason(job) or ("",))[0] not in ("api_error", "stall"):   # a give-up is in end_line
        parts.append(i18n.t("server.liveness.pushes", pushes=lv['pushes']))
    if lv.get("resumes") and not lv.get("resumed_as"):
        parts.append(i18n.t("server.liveness.resumes", resumes=lv['resumes'], v2=lv.get('from')))
    return (i18n.t("server.liveness.report_head") + i18n.t("server.liveness.sep").join(parts)) if parts else ""
