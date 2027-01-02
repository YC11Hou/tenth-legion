# SPDX-License-Identifier: MIT
"""One tool call may not hold a chat: each has a time limit, and a request not to stall ends it at once.

a browser tool's server died without closing its pipe, so its call never came back. The turn waited 11
minutes, could not be ended (the chat ran on a named AI), and nine messages of his stood in a queue behind it.

ClaudeStream.track keeps when each call began (`since`) and when its level of the turn was last heard (`heard`). late names a
call past its time: the worker looks every tick, on its own thread, and ends it with Claude Code's interrupt, so the same turn
goes on and answers him (chat.py check_hung). unstick tells from his words that he wants that now. A process that does not
obey, or an AI that takes no interrupt, is ended and its messages are replayed from the backlog.

Times are far above what the calls really took (6,955 calls of 14 days): a slow call is work, only a hung one is ended.
"""
import json
import re
import time

from . import i18n
from . import timelimit

DEFAULT_S = 180             # no other tool needed more than 132 s
GRACE_S = 60                # a command ends at its own timeout; hooks and a busy Mac come on top
BASH_S = 120                # Claude Code's own default timeout
OBEY_S = 20                 # an interrupted turn answers within a second or two; later than this the process goes
TEXT_MAX = 80               # a complaint about waiting is short, a longer message is about something else
LIMITS = tuple((re.compile(p), s) for p, s in (
    (r"^mcp__social__", 1800),                         # paced on purpose, 1,592 s seen
    (r"^mcp__agent-browser__(?:jev_task|browser_captcha|browser_sms_code)$", 600),
    (r"^WebSearch$", 900),                                  # 712 s seen
    (r"^(?:ToolSearch|WebFetch)$|^mcp__mail", 480),         # 370 s and 328 s seen
    (r"^(?:Agent|Task|Workflow|Skill)$", 600)))             # silence, not length: see late


def limit(name, inp) -> float:
    """Seconds this call may go without a sign of life."""
    if name in ("Bash", "TaskOutput"):
        own = (inp or {}).get("timeout")
        return (own / 1000 if isinstance(own, (int, float)) and own > 0 else BASH_S) + GRACE_S
    return next((s for p, s in LIMITS if p.search(name or "")), DEFAULT_S)


def running(s) -> list:
    """[(id, name, input, began, level)] of the calls the turn of stream S waits for; a background subagent's are none."""
    since, calls = dict(getattr(s, "since", None) or {}), dict(getattr(s, "open_calls", None) or {})
    return [(cid, *(calls.get(cid) or ("", {})), at, level) for cid, (at, level) in since.items() if not level or level in since]


def late(s, now=None):
    """(name, input, seconds since it began) of a call past its time, or None. Time starts again with every sign of life on the
 call's own level (calls given out together may run one after another); a subagent at work on a call is judged by that call."""
    now, heard = time.monotonic() if now is None else now, dict(getattr(s, "heard", None) or {})
    open_now = running(s)
    parents = {level for *_, level in open_now}
    for cid, name, inp, at, level in open_now:
        if cid not in parents and now - max(at, heard.get(level, 0), heard.get(cid, 0)) > limit(name, inp):
            return name, inp, now - at
    return None


def unstick(text) -> bool:
    """He says this chat hangs, not that something else does."""
    text = " ".join((text or "").split())
    if not text or len(text) > TEXT_MAX:
        return False
    rule = lambda code, key: re.compile(i18n.table(code).get("patterns.toolclock." + key) or "(?!)", re.I)
    return any(rule(code, "stuck").search(text) and not rule(code, "other").search(text) for code in i18n.LANGS)


def _named(name, inp):
    shown = json.dumps(inp, ensure_ascii=False) if inp else ""
    return f"{name} {shown[:200]}".strip()


def _acts(calls):
    return " " + i18n.t("prompts.toolclock.acts") if any(timelimit.acts(*c) for c in calls) else ""


def late_note(call):
    name, inp, secs = call
    return i18n.t("prompts.toolclock.late", what=_named(name, inp), secs=f"{secs:.0f}") + _acts([(name, inp)])


def asked_note(calls):
    """CALLS: [(name, input)] ended because he asked; his message follows."""
    return i18n.t("prompts.toolclock.asked", what="; ".join(_named(*c) for c in calls[:4])) + _acts(calls)


def heard_note(calls, said):
    """The same for a lane that does not answer him itself."""
    return asked_note(calls) + "\n" + i18n.t("prompts.toolclock.elsewhere", said=said[:200])
