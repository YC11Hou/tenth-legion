# SPDX-License-Identifier: MIT
"""Permission approval for terminal jobs: an agent's permission dialog reaches the user, who answers it from
the web page instead of the request sitting in a terminal nobody is watching.

Jobs run with --dangerously-skip-permissions, so a dialog only appears for what that mode does not skip: Claude Code's
built-in safety checks (a compound Bash command it cannot resolve: heredoc, `cd $VAR;...`, `sed -i`, `rm -rf`; writes
to protected paths). Tenth Legion answers those itself:

0. Auto (approve on behalf): policy sorts a request into routine (allowed at once) or risky (RISKY: destroys what other agents or
 the history hold, or touches the system / credentials). The PermissionRequest hook answers routine ones with an
 allow decision (decide), so the dialog never draws; a dialog that fired no hook is answered by the worker pressing
 Enter (outcome "auto"). Interactive tools (ASK_TOOLS) are never auto-answered, except the CLI's own model-fallback
 notice (SAFEGUARD: the Opus safeguards flagged the session, it continues on the older model), which the worker
 presses through (auto_key) so the job never stalls on it. Only risky requests reach the user, one tap away and
 announced at once (task panel row + job sheet, pushed within 2 s), as below.
 the user RISKY is only what destroys others' data or the
 machine (deleting home / repo-level paths, discarding others' git changes, rewriting history, erasing disks, turning
 system security off, deleting or dumping private keys); heredoc bodies are not matched (code text, not commands);
 broad kills are denied earlier by procguard.py and outward sends are gated by outward.py, never by a dialog.

1. Seen: two signals, whichever comes first. The Notification / PermissionRequest hooks (registered next to the turn
 hooks, inbox.hook_settings) append the request to <job>.turns with the tool and its input; the worker also spots the
 dialog's own words in the bytes the PTY just printed (screen), for dialogs that fire no hook.
2. Held: the worker writes it to the job record as `ask` ({at, tool, detail, question}); the web page shows it.
3. Answered: the page posts yes / no; web/jobs.py calls request which writes <job>.answer; the worker's loop reads it
 (take) and presses the key in the same terminal, as a person at the keyboard would (Enter = the highlighted
 "1. Yes", Esc = "No"). Every answer is kept in the record's `asks` log.
4. Over: transcript lines arriving after the request (the tool ran or was refused) clear `ask`.
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

KEYS = {"yes": b"\r", "no": b"\x1b"}
EVENTS = ("Notification", "PermissionRequest")
ANSI = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-B]")
DIALOG = re.compile(r"(Do you want to (?:proceed|make this edit|create|allow|run|overwrite)[^?\n]*\?)")
OPTION = re.compile(r"(?:❯\s*)?1\.\s*Yes")
LOG_KEEP = 20
ASK_TOOLS = {"AskUserQuestion", "ExitPlanMode"}     # a question to the person, not a permission: never auto-answered
PAIR_SEC = 10          # a Notification this close to an auto-allowed PermissionRequest is that same request
_HOME = re.escape(str(Path.home()))
_ROOTS = rf"(?:/|~|\$HOME|\$\{{HOME\}}|{_HOME}|/Users|/System|/Library|/etc|/usr|/private|\.\.?)/?\*?"
RISKY = [(re.compile(p), why) for p, why in (
    (rf"\brm\s+(?:-\w+\s+)*-\w*[rR]\w*\s+(?:-\w+\s+)*['\"]?{_ROOTS}['\"]?(?:\s|;|&|\||$)", i18n.t("server.approval.rm_root")),
    (r"\bsudo\s+rm\b", i18n.t("server.approval.sudo_rm")),
    (r"\bgit\s+push\b[^;&|]*(?:\s-f\b|--force|\s\+\S)", i18n.t("server.approval.force_push")),
    (r"\bgit\s+reset\s+[^;&|]*--hard", i18n.t("server.approval.reset_hard")),
    (r"\bgit\s+clean\s+[^;&|]*-\w*f", i18n.t("server.approval.clean")),
    (r"\bgit\s+checkout\s+(?:\S+\s+)?--\s", i18n.t("server.approval.checkout")),
    (r"\bgit\s+restore\b(?![^;&|]*--staged)", i18n.t("server.approval.restore")),
    (r"\bgit\s+stash\b(?!\s+list)", i18n.t("server.approval.stash")),
    (r"\bgit\s+branch\s+[^;&|]*-D\b", i18n.t("server.approval.branch_d")),
    (r"\bgit\s+(?:filter-repo|filter-branch)\b", i18n.t("server.approval.rewrite")),
    (r"\b(?:mkfs|newfs_\w+|fdisk)\b|\bdiskutil\s+(?:erase|zero|partition)|\bdd\b[^;&|]*\bof=/dev/", i18n.t("server.approval.format")),
    (r"\bcsrutil\s+(?:disable|enable|clear|authenticated-root)|\bnvram\s+(?:-c|-d|\S+=)|\bspctl\s+--master", i18n.t("server.approval.security")),
    (r"\b(?:rm|mv|shred|chmod|chown)\b[^;&|\n]*(?:~|\$HOME|" + _HOME + r")/\.(?:ssh|gnupg|aws)\b", i18n.t("server.approval.keys_write")),
    (r"\b(?:cat|cp|scp|base64|curl|less|head|tail)\b[^;&|\n]*/\.(?:ssh|gnupg|aws)/(?:id_[a-z0-9]+\b(?!\.pub)|credentials\b|\S*\.pem\b)",
     i18n.t("server.approval.keys_read")),
)]
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?(?:\n\s*\2\s*(?:\n|$)|$)", re.S)
SAFEGUARD = re.compile(r"safeguards (?:flagged|stopped)")


def _detail(tool, inp) -> str:
    inp = inp if isinstance(inp, dict) else {}
    for k in ("command", "file_path", "notebook_path", "url", "pattern", "path"):
        if inp.get(k):
            return " ".join(str(inp[k]).split())[:300]
    return " ".join(json.dumps(inp, ensure_ascii=False).split())[:300] if inp else ""


def policy(tool, inp) -> tuple:
    """(auto, why): whether Tenth Legion approves this request itself, and for a risky one the reason the user is asked."""
    tool = str(tool or "")
    if tool in ASK_TOOLS:
        return False, i18n.t("server.approval.asks")
    inp = inp if isinstance(inp, dict) else {}
    text = " ".join(str(inp.get(k) or "") for k in ("command", "file_path", "notebook_path", "path")) if inp else ""
    text = HEREDOC.sub("<<heredoc\n", text or json.dumps(inp, ensure_ascii=False))
    hit = next((why for rx, why in RISKY if rx.search(text)), None)
    return (False, hit) if hit else (True, "")


def safeguard(tool, inp) -> bool:
    """The CLI's own notice that the Opus safeguards flagged the session (shown as an AskUserQuestion dialog)."""
    return str(tool or "") in ASK_TOOLS and bool(SAFEGUARD.search(json.dumps(inp or {}, ensure_ascii=False)))


def decide(payload):
    """PermissionRequest hook stdout: an allow decision for a routine request, None (the dialog stays) otherwise."""
    payload = payload or {}
    if payload.get("hook_event_name") != "PermissionRequest" or not payload.get("tool_name"):
        return None
    if not policy(payload.get("tool_name"), payload.get("tool_input"))[0]:
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})


def hook_line(payload) -> dict:
    """The extra fields record_hook keeps for a permission hook (tool, detail, message); {} for other events."""
    if (payload or {}).get("hook_event_name") not in EVENTS:
        return {}
    if payload.get("hook_event_name") == "Notification" and "permission" not in (
            str(payload.get("notification_type") or "") + str(payload.get("message") or "")).lower():
        return {}                                  # idle reminders etc. are not requests
    out = {"tool": str(payload.get("tool_name") or ""), "detail": _detail(payload.get("tool_name"), payload.get("tool_input")),
           "message": str(payload.get("message") or "")[:200]}
    if payload.get("hook_event_name") == "PermissionRequest" and out["tool"]:
        auto, why = policy(out["tool"], payload.get("tool_input"))
        if safeguard(out["tool"], payload.get("tool_input")):
            out.update(press=True)
        else:
            out.update(auto=True) if auto else out.update(risk=why)
    return out


def from_hooks(lines, since) -> dict | None:
    """The newest permission request among hook LINES (dicts from <job>.turns) recorded after SINCE (epoch) that waits
 on the user: requests the hook already allowed (auto) and their paired Notification are skipped."""
    autos = [x.get("at", 0) for x in lines if x.get("event") == "PermissionRequest" and (x.get("auto") or x.get("press"))]
    for x in reversed(lines):
        if x.get("at", 0) <= since:
            break
        if x.get("event") not in EVENTS or not (x.get("tool") or x.get("message")) or x.get("auto"):
            continue
        if x.get("event") == "Notification" and any(abs(x["at"] - a) < PAIR_SEC for a in autos):
            continue
        if x.get("press"):
            return {"at": x["at"], "tool": x.get("tool") or "", "detail": x.get("detail") or "",
                    "question": i18n.t("server.approval.fallback"), "via": "hook", "press": True}
        return {"at": x["at"], "tool": x.get("tool") or "", "detail": x.get("detail") or "",
                "question": x.get("message") or (i18n.t("server.approval.risky", risk=x['risk']) if x.get("risk") else ""),
                "via": "hook", **({"risk": x["risk"]} if x.get("risk") else {})}
    return None


def auto_screen(ask) -> bool:
    """Worker side: a dialog seen only on screen (no hook fired) that Tenth Legion presses Enter on itself."""
    return bool(ask) and ask.get("via") == "screen" and policy("", {"command": ask.get("detail") or ""})[0]


def auto_key(ask) -> bool:
    """Worker side: a held dialog Tenth Legion presses Enter on itself (routine screen-only dialog, or the safeguard notice)."""
    return bool(ask) and (bool(ask.get("press")) or auto_screen(ask))


def auto_log(lines, since) -> list:
    """Requests the hook allowed after SINCE, as `asks` log entries (outcome "auto"), so the record shows them."""
    return [{"at": x["at"], "tool": x.get("tool") or "", "detail": x.get("detail") or "", "via": "hook",
             "outcome": "auto", "closed": x["at"]}
            for x in lines if x.get("at", 0) > since and x.get("event") == "PermissionRequest" and x.get("auto")]


def screen(chunk: bytes) -> dict | None:
    """A permission dialog drawn in CHUNK (bytes the PTY just printed), as {"question", "detail"}, else None."""
    if b"Do you want to" not in chunk:
        return None
    text = ANSI.sub(b" ", chunk).decode("utf-8", "replace")
    m = DIALOG.search(text)
    if not m or not OPTION.search(text, m.end()):
        return None
    before = [ln.strip(" │╭╮╰╯─") for ln in text[:m.start()].splitlines() if ln.strip(" │╭╮╰╯─")]
    return {"at": time.time(), "tool": "", "detail": " ".join(" ".join(before[-3:]).split())[:300],
            "question": m.group(1), "via": "screen"}


def request(state: Path, rec, choice) -> bool:
    """Web side: queue CHOICE (yes / no) for the request REC shows now. False when there is none to answer."""
    ask = rec.get("ask")
    if choice not in KEYS or not ask or rec.get("status") not in ("queued", "running") or not rec.get("tty"):
        return False
    (state / f"{rec['id']}.answer").write_text(json.dumps({"choice": choice, "for": ask.get("at"), "at": time.time()}))
    return True


def take(state: Path, job_id, ask):
    """Worker side: the queued answer for ASK, removed once read, as (choice, key bytes); None when there is none or
 it was meant for an earlier request."""
    p = state / f"{job_id}.answer"
    try:
        d = json.loads(p.read_text())
        p.unlink()
    except (OSError, ValueError):
        return None
    if not ask or d.get("choice") not in KEYS or d.get("for") != ask.get("at"):
        return None
    return d["choice"], KEYS[d["choice"]]


def logged(rec, ask, outcome) -> list:
    """The record's `asks` log with ASK appended and how it ended (yes / no / gone)."""
    return ((rec.get("asks") or []) + [dict(ask, outcome=outcome, closed=time.time())])[-LOG_KEEP:]
