#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Account gate: no agent or chat lane resets, changes or recovers a password, or changes two-factor settings, on any
account unless the user's own words this hour allowed it for that site.

That morning a wallpapers agent ran out of anonymous Hugging Face quota, found no token, tried to register with his
Gmail, found the account existed, and went through "forgot password" itself: it sent the reset mail, read the link
out of the Mail store, set a random password and logged in. He got the "password changed" mail ("why did you change
my password yourself?", "don't reset my passwords"). Logging in yourself means only with credentials already on this Mac.

1. Bash (command, via procguard.py for agents and chat lanes): a reset / forgot / change-password page or link, a
 click on such a button, or reading reset mail out of the Mail store.
2. MCP (tool): a browser call opening such a page or pressing such a button, any press or typing on a page the
 session's browser stands on that is one of them, a mail lookup for reset mail.
3. allow SITE --said "<his words>": his quote must stand word for word in one of his own chat messages of the last
 ALLOW_S (or in this job's record, where AI Legion hands his words over), not as a ban, and SITE must be
 named in that message or in his messages of the same conversation within the window; it then opens SITE for
 ALLOW_S. Every allowance and denial goes to state/acctguard/.
Code that only reads or writes text (grep, a heredoc into a file, this repo's committed code) passes. An internal
error lets the call pass, as every hook here does. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]
from core import home as jvhome  # noqa: E402
from core import i18n  # noqa: E402

STATE = Path(os.environ.get("TENTHLEGION_ACCTGUARD_STATE") or jvhome.own_state("acctguard"))
ALLOW_S = 3600


def _both(key) -> str:
    """A page's or his words' language is not the interface language: every pack's fragment counts."""
    return "|".join(f"(?:{i18n.pattern(key, code)})" for code in i18n.LANGS)


# Pages and links that start or finish a reset, change a password or touch second factors.
FLOW_URL = re.compile(r"password[_-]?resets?\b|reset[_-]?password|forgot(?:ten)?[_-]?password|forgot[_-]?pass\b|password/(?:reset|forgot|new|"
                      r"change|recover|edit)|change[_-]?password|update[_-]?password|account[_-]?recovery|/(?:account|signin)/recover|"
                      r"/(?:two[_-]?factor|2fa|mfa|totp)/(?:disable|enable|setup|reset|remove|new)|recover[_-]?account|"
                      r"/(?:lostpassword|lost-password|passwordreset)|" + _both("patterns.acctguard.flow_url"), re.I)
# Settings pages where only pressing or typing is the change, opening them is fine.
SETTINGS_URL = re.compile(r"/settings/(?:password|security|authentication|two[_-]?factor|2fa|mfa)|/account/(?:security|password)|"
                          r"/security/(?:password|2fa|mfa)|myaccount\.google\.com/(?:security|signinoptions)", re.I)
# What such a page's buttons and links say.
FLOW_ACT = re.compile(r"(?:send|request|email)\s+(?:a\s+)?(?:password\s+)?reset|reset\s+(?:my\s+|your\s+)?password|forgot(?:ten)?\s+(?:your\s+)?password|"
                      r"(?:change|update|save|set|choose|create)\s+(?:a\s+)?(?:new\s+)?password|new[-_\s]?password|confirm[-_\s]?(?:new[-_\s]?)?password|password[_-]?confirmation|password\s+reset|"
                      r"(?:disable|turn\s+off|remove|reset|enable|set\s+up)\s+(?:two[-\s]?factor|2fa|mfa|two[-\s]?step|authenticator)|"
                      r"recover\s+(?:your\s+)?account|" + _both("patterns.acctguard.flow_act"), re.I)
# The one kind of link judged by its own words alone: a way to log in by SMS code. agent-browser lists a link as
# `link "own name" → href — text around it`, a long href cut at 100; any other shape or name is judged with the text around it.
SMS_LOGIN = re.compile(_both("patterns.acctguard.sms_login"), re.I)
LINK = re.compile(r'link ("(?:[^"\\]|\\.)*")(?: \u2192 (\S{1,99}))? \u2014 ')
MAIL_STORE = re.compile(r"Library/Mail\b|\.emlx\b|Envelope Index|Mail\.app|application \"Mail\"", re.I)
RESET_MAIL = re.compile(r"password[_\s-]?reset|reset[_\s-]?(?:your\s+)?password|password_reset/|forgot|recover|" + _both("patterns.acctguard.reset_mail"), re.I)
HOST = re.compile(r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?=[/:?#\"'\s]|$)", re.I)
BROWSER = re.compile(r"browser|chrome|playwright|apps|jev", re.I)
PRESSES = re.compile(r"click|press|key|submit|tap|type|fill|select|evaluate|eval|script|jev_task|act(?:ion)?$|computer|batch|run_code", re.I)
HARMLESS = ("screenshot", "scroll", "wait", "zoom", "scroll_to", "hover", "mouse_move")
MAIL_TOOL = re.compile(r"mail|gmail|outlook", re.I)
TEXT_ONLY = {"grep", "rg", "egrep", "fgrep", "git", "echo", "printf", "cat", "tee", "sed", "awk", "head", "tail", "less", "wc", "diff",
             "sort", "cut", "tr", "ls", "find", "mdfind", "cp", "mv", "mkdir", "touch", "jq", "gh", "test", "["}
OURS = re.compile(r"/tenthlegion-workspace/(?:\.claude/worktrees/[^/]+/)?(?:tests/(?!private/)|tenthlegion/(?!state/)|skills/|dev/)")
NEGATED = re.compile(_both("patterns.acctguard.negated"), re.I)


def denied(what, site="") -> str:
    return i18n.t("prompts.acctguard.denied", what=what, site=site or "SITE")


# ------------------------------------------------------------------ allowances

def _allow_file() -> Path:
    return STATE / "allow.json"


def _log(kind, **kw) -> None:
    kw = {} if os.environ.get("TENTHLEGION_UNKEPT") else kw        # an incognito chat: that something was stopped, not what
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / "log.jsonl").open("a") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "job": os.environ.get("DISPATCH_JOB", ""), **kw},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass


def site_of(text) -> str:
    """The registrable part of the first host in TEXT ("huggingface.co"), or ""."""
    m = HOST.search(text or "")
    if not m:
        return ""
    parts = m.group(1).lower().split(".")
    return ".".join(parts[-3:] if len(parts) > 2 and len(parts[-2]) <= 3 and len(parts[-1]) == 2 else parts[-2:])


def _names(site) -> list:
    """Ways his words may name SITE: huggingface.co → huggingface.co, huggingface, hugging face."""
    base = site.split(".")[0]
    out = {site.lower(), base}
    if len(base) > 6:
        out |= {base[:i] + " " + base[i:] for i in range(3, len(base) - 2)}
    return sorted(out)


def _names_it(text, site) -> bool:
    low = (text or "").lower()
    return any(n in low for n in _names(site))


def allowed(site) -> bool:
    """SITE is open: an allowance stands and its quote is still his, word for word (a hand-written file opens nothing)."""
    try:
        rows = json.loads(_allow_file().read_text())
    except (OSError, ValueError):
        return False
    now = time.time()
    return any(r.get("site") == site and r.get("until", 0) > now and not verify(site, r.get("said", ""), now, 2 * ALLOW_S) for r in rows)


def _chat_rows():
    """[(epoch, conversation, text)] of his own messages in the chat log's tail."""
    from core import home as h
    path = Path(os.environ.get("TENTHLEGION_CHAT_FILE") or h.own_state("web", "chat.jsonl"))
    out = []
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 2_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            m = json.loads(line)
            if m.get("role") != "user":
                continue
            at = time.mktime(time.strptime(str(m.get("ts", ""))[:19], "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, TypeError, OverflowError):
            continue
        out.append((at, m.get("conv") or "", str(m.get("text") or "")))
    return out


def _job_text() -> str:
    job = os.environ.get("DISPATCH_JOB", "")
    if not job:
        return ""
    try:
        import dispatch
        return json.dumps(dispatch.read_job(job), ensure_ascii=False)
    except Exception:                           # noqa: BLE001
        return ""


def verify(site, said, now, window=ALLOW_S) -> str:
    """"" when SAID is his own allowing quote naming SITE within WINDOW before NOW, else why not."""
    said = (said or "").strip()
    if len(said) < 4:
        return "the quote is too short"
    if NEGATED.search(said):
        return "the quote forbids it, it does not allow it"
    rows = [r for r in _chat_rows() if r[0] >= now - window]
    found = [r for r in rows if said in r[2]]
    named = any(_names_it(r[2], site) for r in found) or any(_names_it(r[2], site) for r in rows if r[1] in {f[1] for f in found})
    if not found:
        job = _job_text()
        if said in job and _names_it(job, site):
            found, named = [(now, "", said)], True
    if not found:
        return "no message of his in the last hour says this word for word"
    if not named:
        return f"his messages do not name {site}"
    return ""


def allow(site, said, now=None) -> str:
    """Open SITE for ALLOW_S on his quote SAID; "" when done, else why not."""
    now = time.time() if now is None else now
    site = site_of(site) or site.lower().strip()
    said = (said or "").strip()
    why = verify(site, said, now)
    if why:
        _log("refused", site=site, said=said[:300], why=why)
        return why
    try:
        rows = json.loads(_allow_file().read_text())
    except (OSError, ValueError):
        rows = []
    rows = [r for r in rows if r.get("until", 0) > now and r.get("site") != site]
    rows.append({"site": site, "said": said[:300], "until": now + ALLOW_S, "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))})
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = _allow_file().with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False))
    os.replace(tmp, _allow_file())
    _log("allow", site=site, said=said[:300])
    return ""


# ------------------------------------------------------------------ judging

def in_text(text) -> tuple:
    """(what, site) a program or request text does to an account, ("", "") for nothing."""
    if not text:
        return "", ""
    m = FLOW_URL.search(text)
    if m:
        return "it opens a password reset / change page", site_of(text[max(0, m.start() - 200):m.end()]) or site_of(text)
    if MAIL_STORE.search(text) and RESET_MAIL.search(text):
        return "it reads reset mail out of the Mail store", site_of(text)
    if FLOW_ACT.search(text) and re.search(r"click|submit|press|dispatchMouseEvent|querySelector|innerText|Runtime\.evaluate|\.eval\b|cdp", text, re.I):
        return "it presses a password reset / change button", site_of(text)
    return "", ""


def in_shell(text) -> tuple:
    from procguard import segments
    from settingsguard import HEREDOC, unwrapped
    bodies = []

    def heredoc(m):
        runs = unwrapped(re.split(r"[;|&(]\s*", m.group(1).strip())[-1].split() or [""])
        name = os.path.basename(runs[0]) if runs else ""
        if name not in TEXT_ONLY:
            bodies.append(m.group(5))
        return f"{m.group(1)} {m.group(4)}\n"

    if MAIL_STORE.search(text) and RESET_MAIL.search(text):
        return "it reads reset mail out of the Mail store", site_of(text)
    text = HEREDOC.sub(heredoc, text)
    for b in bodies:
        hit = in_text(b)
        if hit[0]:
            return hit
    try:
        parts = segments(text)
    except ValueError:
        return in_text(text)
    for part in parts:
        words = unwrapped(part)
        if not words:
            continue
        name = os.path.basename(words[0])
        if name in TEXT_ONLY and not any(MAIL_STORE.search(w) for w in words):
            continue
        if any(OURS.search(w) for w in words[:3]) and not any(HOST.search(w) for w in words[1:]):
            continue
        hit = in_text(" ".join(words))
        if hit[0]:
            return hit
    return "", ""


def command(text):
    """None to allow, or why the shell COMMAND is denied."""
    try:
        what, site = in_shell(text)
    except Exception as e:                      # noqa: BLE001
        print(f"tenthlegion acctguard error (allowing): {e!r}", file=sys.stderr)
        return None
    if not what or (site and allowed(site)):
        return None
    _log("deny", what=what, site=site, tool="Bash")
    return denied(what, site)


def own_words(label) -> str:
    """LABEL without the text around the link when the link itself is a plain SMS login, else LABEL whole."""
    m = LINK.match(label)
    try:
        name = json.loads(m.group(1)).strip() if m else ""
    except ValueError:
        return label
    own = f"{name} {m.group(2) or ''}" if m else ""
    return own if SMS_LOGIN.fullmatch(name) and not FLOW_URL.search(own) else label


def tool(name, args, session="") -> str:
    """Why an MCP call is denied, "" to allow."""
    server, _, act = name[len("mcp__"):].partition("__")
    given = json.dumps(args, ensure_ascii=False)
    if MAIL_TOOL.search(server) and re.search(r"find|search|get|list|read", act) and RESET_MAIL.search(given):
        return "it looks up reset mail"
    if not BROWSER.search(server):
        return ""
    url = str(args.get("url") or "")
    if url and FLOW_URL.search(url):
        return "it opens a password reset / change page"
    if not PRESSES.search(act) or act == "computer" and args.get("action") in HARMLESS:
        return ""
    if FLOW_ACT.search(given) or FLOW_URL.search(given):
        return "it presses a password reset / change button"
    page = {}.get(server) or {}
    label = page.get("names", {}).get(str(args.get("ref", "")), "")
    if FLOW_URL.search(page.get("url", "")) or SETTINGS_URL.search(page.get("url", "")) and (not label or FLOW_ACT.search(label)) \
            or label and FLOW_ACT.search(own_words(label) if act == "browser_click" else label):
        return "it acts on a password / security page"
    return ""


def _site_of_call(args, session, server) -> str:
    return site_of(str(args.get("url") or "")) or site_of(({}.get(server) or {}).get("url", "")) \
        or site_of(json.dumps(args, ensure_ascii=False))


def merge(hooks: dict, python: str, bash=False) -> dict:
    """Into a --settings JSON. BASH: for a session without procguard.py or guard.py, which call command themselves."""
    cmd = {"type": "command", "timeout": 20, "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).resolve()))} pre"}
    hooks.setdefault("PreToolUse", []).append({"matcher": "Bash|mcp__.*" if bash else "mcp__.*", "hooks": [cmd]})
    return hooks


def hook(event) -> str:
    name, args, session = str(event.get("tool_name") or ""), event.get("tool_input") or {}, str(event.get("session_id") or "")
    try:
        if name == "Bash":
            return command(str(args.get("command") or "")) or ""
        if name.startswith("mcp__"):
            what = tool(name, args, session)
            if not what:
                return ""
            site = _site_of_call(args, session, name[len("mcp__"):].partition("__")[0])
            if site and allowed(site):
                return ""
            _log("deny", what=what, site=site, tool=name)
            return denied(what, site)
    except Exception as e:                      # noqa: BLE001
        print(f"tenthlegion acctguard error: {e!r}", file=sys.stderr)
    return ""


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["pre"]:
        why = hook(json.load(sys.stdin))
        if why:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": why}}))
        return 0
    if argv[:1] == ["allow"] and len(argv) >= 4 and argv[2] == "--said":
        why = allow(argv[1], argv[3])
        print(why or f"allowed {site_of(argv[1]) or argv[1]} for {ALLOW_S // 60} min")
        return 1 if why else 0
    if argv[:1] == ["list"]:
        try:
            print(_allow_file().read_text())
        except OSError:
            print("[]")
        return 0
    print('usage: acctguard.py allow SITE --said "<his words>" | list | pre (hook)')
    return 2


if __name__ == "__main__":
    sys.exit(main())
