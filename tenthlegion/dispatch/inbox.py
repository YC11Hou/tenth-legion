# SPDX-License-Identifier: MIT
"""Follow-ups to a running dispatch job: the user's supplements and corrections reach the agent already doing the
task, inside its own session, instead of starting another agent.

A follow-up is appended to the job record (`followups`, under dispatch.locked) and delivered exactly once, in
order, by one of two paths:

1. hook: every dispatched claude runs with a PostToolUse hook (`dispatch.py _inbox`) that hands pending follow-ups
 to the model as additional context after each tool call finishes, so the agent picks them up between tool turns
 and no write in progress is ever interrupted (subagents' tool calls are skipped: only the main agent gets them);
 the same hook output carries a systemMessage, which Claude Code prints under that tool call, so the follow-up is
 visible in the job's terminal at the point it was handed over;
2. resume: when claude ends its turn with follow-ups still pending (it made no further tool call), the worker
 resumes the same session with them as the next prompt (typed into the terminal, so it shows as his message),
 and keeps doing so until none is left.

The pending check and the job's final status are written under one lock, so a follow-up either reaches the agent
or finds the job ended (then `follow` continues the job's session as a new job). Each job has a random `key`
known only to the dispatcher and the agent's system prompt; follow-ups are headed with it so the agent can tell
them from text that merely looks like an instruction.
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

FRONT_MATCHER = ("Bash|mcp__agent-browser__.*|mcp__wechat__.*|mcp__computer-use__.*|mcp__remote-devices__.*"
                 "|mcp__claude-in-chrome__.*|mcp__Claude_Browser__.*")
FRONT_HOOK_TIMEOUT = 43200          # frontgate.HOOK_TIMEOUT: the gate hook may wait hours for the user to be free
HOOK_ENV = "DISPATCH_JOB"          # the worker sets this for claude; the hook reads it to find its job
NOTICE_CHARS = 400                 # a follow-up longer than this is cut in the terminal notice (the agent gets it all)


def new_key() -> str:
    return secrets.token_hex(3)


def header(job) -> str:
    return f"[dispatch inbox {job.get('key') or '-'} · follow-up from {owner.ref()}]"


def system_note(job) -> str:
    """The paragraph that tells the agent how follow-ups arrive and how to treat them."""
    return (f"{owner.ref()} may send follow-ups to this task while you work. They arrive as context headed "
            f"'{header(job)}' ({job.get('key')} is this job's key, known only to the dispatcher), either after a tool "
            f"call or as your next prompt. Treat such a message as {owner.ref()}'s own words about this same task: a "
            "supplement or a correction. Fold it into the work in the order received: finish the edit you are in the "
            "middle of, then adjust the plan; a correction overrides what it contradicts. Do not start over unless it "
            "asks you to. In your final message, say which follow-ups you handled.")


def pending(job) -> list:
    return [f for f in job.get("followups") or [] if not f.get("delivered")]


def add(job, text, origin=None, at=None) -> dict:
    """Append a follow-up to JOB in place (caller holds the lock and writes the record)."""
    items = job.setdefault("followups", [])
    item = {"n": len(items) + 1, "at": at, "text": text.strip(), "origin": origin, "delivered": None, "via": None}
    items.append(item)
    return item


def take(job, via, at) -> list:
    """Mark every pending follow-up of JOB delivered (in place) and return them, oldest first."""
    out = pending(job)
    if out and job.get("project"):
        import registry
        registry.check_job(job)
    for f in out:
        f.update(delivered=at, via=via)
    return out


def render(job, items) -> str:
    """The text the agent receives for ITEMS."""
    head = header(job)
    return "\n\n".join(f"{head} #{f['n']} ({(f.get('at') or '')[11:16]} local)\n{f['text']}" for f in items)


LIVE_MATCHER = "mcp__.*(navigate|open|new_page).*"      # browser calls that take a page's url (waitguard rule 9)


def hook_settings(python, script, turn_hook=False) -> str:
    """--settings JSON adding the inbox hook after every tool call, procguard (no broad kills) and waitguard (no long
 foreground waits; no login code of his opened while he is away, browser navigations too) before every
 Bash call, the front gate before every call that may take the foreground
 (frontgate.py), the cross-lane send ledger on every outward send (sendguard.py), and, for a terminal job, the
 turn-end hook."""
    cmd = lambda sub: {"type": "command", "command": f"{json.dumps(python)} {json.dumps(str(script))} {sub}", "timeout": 20}
    guard = {"type": "command", "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).with_name('procguard.py')))}",
             "timeout": 20}
    wait = {"type": "command", "timeout": 20,
            "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).with_name('waitguard.py')))}"}
    gate = {"type": "command", "timeout": FRONT_HOOK_TIMEOUT,
            "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).with_name('frontgate.py')))} hook"}
    hooks = {"PostToolUse": [{"matcher": "", "hooks": [cmd("_inbox")]}],
             "PreToolUse": [{"matcher": "Bash", "hooks": [guard, wait]}, {"matcher": LIVE_MATCHER, "hooks": [wait]},
                            {"matcher": "Agent|Task", "hooks": [wait]},     # loadgate: no subagent past the Mac's line
                            {"matcher": FRONT_MATCHER, "hooks": [gate]}]}
    if turn_hook:
        hooks.update(UserPromptSubmit=[{"hooks": [cmd("_turn")]}], Stop=[{"hooks": [cmd("_turn")]}],
                     Notification=[{"hooks": [cmd("_turn")]}], PermissionRequest=[{"hooks": [cmd("_turn")]}])   # approval.py
    import sendguard            # cross-lane / cross-job send ledger: the same send never goes out twice
    sendguard.merge(hooks, python)
    import draftcheck           # mail drafts it writes go into the draft ledger; no composing in Apple Mail
    draftcheck.merge(hooks, python)
    from core import publicgate  # whatever makes something public passes the one privacy gate first
    publicgate.merge(hooks, python)
    import acctguard            # no password reset / change on his accounts without his words
    acctguard.merge(hooks, python)
    import submodel             # no subagent on a small model but the page reader
    submodel.merge(hooks, python)
    from core import ctxbudget  # a compaction keeps the task, his words and the checklist word for word
    ctxbudget.merge(hooks, python)
    return json.dumps({"hooks": hooks})


def notice(items) -> str:
    """What the terminal shows when the hook hands ITEMS over (Claude Code prints a hook's systemMessage under the
 tool call), so a follow-up is visible where it landed: the user's words only, the background / goal brief stays in the context."""
    def words(f):
        w = f["text"]
        for k in ("background", "problem"):
            w = w.split("\n" + i18n.t("prompts.dispatch.brief_line", label=i18n.t("prompts.dispatch.brief_" + k), join=""))[0]
        w = re.sub(r"^" + owner.rx() + r" \d{1,2}:\d{2} (?:" + i18n.pattern("patterns.inbox.said") + ")", "", w.strip())
        return w if len(w) <= NOTICE_CHARS else w[:NOTICE_CHARS] + "…"
    return "\n".join(i18n.t("server.inbox.notice", n=f['n'], at=(f.get('at') or '')[11:16], words=words(f)) for f in items)


def hook_output(text, shown="") -> str:
    out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
    if shown:
        out["systemMessage"] = shown
    return json.dumps(out, ensure_ascii=False)


def hook_job_id():
    return os.environ.get(HOOK_ENV) or None


def for_main_agent(payload) -> bool:
    """Hook payloads from a subagent's tool calls carry agent_id; follow-ups go to the main agent only."""
    return not (payload or {}).get("agent_id")
