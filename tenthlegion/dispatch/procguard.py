#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""PreToolUse hook: no agent kills processes it does not own by a broad match.

Once an agent ran `pkill -f "cat" -P $$` to stop one stuck `cat`. macOS (BSD) pkill stops reading options
at the first pattern, so `-P` and the pid became two more patterns, and "cat" matched every command line holding
"Applications" / "location" /...: the chat app, Chrome, VS Code, Outlook, the proxy app, Terminal, TenthLegion.app, the chat
session and two other agents all got SIGTERM at once.

Installed for every dispatched job (inbox.hook_settings) and, through guard.py, for the chat stream, heartbeat and
duty runs. For each Bash call that uses pkill / killall / kill / pgrep-into-kill it:
 1. denies an option placed after the first pkill pattern (the BSD trap above),
 2. denies user-wide kills (pkill -u / -U with no pattern, killall -u with no name, kill -1, kill 0),
 3. dry-runs the match with pgrep (same arguments) and denies when it would hit a process the agent does not own:
 a GUI app, any Claude Code process,
 AI Legion's service / workers / MCP hub, or more than MAX_FOREIGN processes outside the agent's own tree.
It also runs phoneguard.py: no launching / killing the AI Legion app on the user's iPhone, no install over it while he
is using it, and settingsguard.py: no agent opens System Settings. Killing by exact pid (`kill 12345`) stays allowed: that is the way out the denial names. Any internal error allows
the call (never wedge an agent). Every denial is appended to tenthlegion/state/procguard.log. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.append(str(HERE.parent))
from core import home as jvhome  # noqa: E402 (the data root)
LOG = jvhome.own_state("procguard.log")
KILLERS = re.compile(r"(?<![\w.-])(pkill|killall|kill)(?![\w.-])")
MAX_FOREIGN = 5
PKILL_VALUE_OPTS = {"-F", "-G", "-P", "-U", "-g", "-t", "-u", "-d"}
PKILL_SCOPE_OPTS = {"-G", "-U", "-g", "-t", "-u", "-P", "-F"}
KILLALL_VALUE_OPTS = {"-c", "-u", "-t"}
APP_MARKS = (".app/Contents/", "/Applications/")
SERVICE_MARKS = ("tenthlegion_bot.py", "dispatch/dispatch.py", "mcp-proxy", "TenthLegion.app")
# macOS runs every framework Python from inside Python.app, and Xcode keeps git and its Python inside Xcode.app, so a
# script an agent left behind read as one of the user's apps: most "protected" denials of 2026-12-09..15. Tools, not apps.
TOOL = re.compile(r"^\S*/Python[\w.]*\.framework/\S*/Python\.app/Contents/MacOS/Python(?=\s|$)"
                  r"|^/Applications/Xcode[\w.-]*\.app/Contents/Developer/(usr/|Library/Frameworks/)")


def segments(command):
    """Simple commands of a shell line as word lists, split at operators outside quotes (incl. $ and pipes)."""
    lex = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split = " \t\r", True
    out, cur = [], []
    for tok in lex:
        if tok in ("&&", "||", ";", "|", "&", "\n", "(", ")", ";;", "|&"):
            out, cur = out + [cur] * bool(cur), []
        elif not cur and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            continue
        else:
            cur.append(tok)
    return out + [cur] * bool(cur)


def is_signal(word):
    return bool(re.fullmatch(r"-(?:\d+|(?:SIG)?[A-Z][A-Z0-9]+)", word))


def parse_pkill(args):
    """(pgrep argv tail, patterns, problem): BSD option order, signal dropped, -I (pkill only) dropped."""
    opts, pats, i = [], [], 0
    while i < len(args):
        w = args[i]
        if pats:
            if w.startswith("-") and w != "-":
                return opts, pats, (f"`{w}` comes after the pattern `{pats[0]}`: macOS pkill stops reading options at "
                                    f"the first pattern, so `{w}` is matched as one more pattern, not applied")
            pats.append(w)
        elif w == "--":
            pats += args[i + 1:]
            break
        elif w in PKILL_VALUE_OPTS and i + 1 < len(args):
            opts += [w, args[i + 1]]
            i += 1
        elif is_signal(w) or w == "-I":
            pass
        elif w.startswith("-") and len(w) > 1:
            opts.append(w)
        else:
            pats.append(w)
        i += 1
    if not pats and not any(o in PKILL_SCOPE_OPTS for o in opts):
        return opts, pats, None
    if not pats and any(o in ("-u", "-U", "-G", "-g") for o in opts):
        return opts, pats, "a user-wide pkill (no pattern) signals every process of that user"
    return opts, pats, None


def parse_killall(args):
    """(pgrep argv lists to dry-run, problem)."""
    names, regex, scope, i = [], False, False, 0
    while i < len(args):
        w = args[i]
        if w in KILLALL_VALUE_OPTS and i + 1 < len(args):
            scope = scope or w in ("-u", "-t")
            if w == "-c":
                names.append(args[i + 1])
            i += 1
        elif w == "-m":
            regex = True
        elif w.startswith("-") and len(w) > 1:
            pass
        else:
            names.append(w)
        i += 1
    if not names and scope:
        return [], "killall with -u / -t and no name signals every process of that user / terminal"
    return [([] if regex else ["-x"]) + [n] for n in names], None


def kill_problem(args):
    """kill -1 / kill 0 target everything the user owns / the caller's whole process group."""
    rest = args[1:] if args and (is_signal(args[0]) or args[0] in ("-s", "-n")) else args
    if args and args[0] in ("-s", "-n"):
        rest = args[2:]
    rest = [a for a in rest if a != "--"]
    bad = [a for a in rest if a in ("-1", "0")]
    return f"`kill {bad[0]}` signals every process of this user (or this whole process group)" if bad else None


def sent(cmd, args) -> str:
    """The signal name of a kill / pkill / killall call ("TERM" when none is given), without SIG."""
    for i, w in enumerate(args):
        if is_signal(w):
            return re.sub(r"^-(SIG)?", "", w)
        if w in ("-s", "-n") and cmd == "kill" and i + 1 < len(args):
            return re.sub(r"^SIG", "", args[i + 1])
    return "TERM"


def unresolved(words):
    return any("$" in w or "`" in w for w in words)


def ps_table():
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,uid=,command="], capture_output=True, text=True, timeout=10).stdout
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3 and parts[0].isdigit():
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), parts[3] if len(parts) > 3 else "")
    return table


def is_claude(cmd):
    argv0 = cmd.split(" ", 1)[0]
    return os.path.basename(argv0) == "claude" or "@anthropic-ai/claude-code" in cmd or "/claude-code/" in cmd or "/ai/shim.py " in cmd


def owner_tree(table):
    """(the agent's claude pid or None, pids of this hook and its shell that will be gone when the command runs)."""
    transient, pid = set(), os.getpid()
    while pid in table and pid > 1:
        if is_claude(table[pid][2]):
            return pid, transient
        transient.add(pid)
        pid = table[pid][0]
    return None, transient


def descendants(table, root):
    kids, out, todo = {}, set(), [root]
    for p, (pp, _, _) in table.items():
        kids.setdefault(pp, []).append(p)
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in out:
                out.add(k)
                todo.append(k)
    return out


def dry_run(pgrep_args, table):
    """Pids pgrep would match with these exact arguments (so BSD parsing quirks are reproduced, not guessed)."""
    r = subprocess.run(["pgrep"] + pgrep_args, capture_output=True, text=True, timeout=10)
    return [int(x) for x in r.stdout.split() if x.isdigit() and int(x) in table]


def launchd_pids() -> set:
    """Main processes of launchd jobs (the AI Legion services, his menu-bar tools): not an agent's, whatever runs them."""
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
    return {int(l.split()[0]) for l in out.splitlines() if l[:1].isdigit()}


def protected(pid, cmd, jobs) -> bool:
    marks = SERVICE_MARKS if TOOL.match(cmd) else APP_MARKS + SERVICE_MARKS
    return pid in jobs or any(m in cmd for m in marks) or is_claude(cmd)


def judge(pids, table, signals=("TERM",)):
    """None, or why sending SIGNALS to PIDS would hit what this agent does not own."""
    if set(signals) <= {"0"}:               # an existence check signals nobody
        return None
    me, transient = owner_tree(table)
    mine = descendants(table, me) if me else set()
    uid = os.getuid()
    foreign = [p for p in pids if p not in transient and p not in mine and table[p][1] == uid]
    jobs = launchd_pids() if foreign else set()
    hits = [(p, table[p][2]) for p in foreign if protected(p, table[p][2], jobs)]
    if set(signals) <= {"0", "USR1"}:       # TenthLegion.app answers USR1 with a picture of its page (README 4.2.9)
        hits = [h for h in hits if "TenthLegion.app/Contents/MacOS/" not in h[1]]
    if not hits and len(foreign) <= MAX_FOREIGN:
        return None
    shown = hits or [(p, table[p][2]) for p in foreign]
    sample = "; ".join(f"{p} {c[:70]}" for p, c in shown[:6])
    what = (f"{len(hits)} protected process(es) (apps / Claude Code sessions / AI Legion service)" if hits
            else f"{len(foreign)} processes outside your own process tree")
    return f"it would signal {what}, e.g. {sample}"


def phone_verdict(command):
    """The app on the user's iPhone is his too: no agent kills or replaces it under his hands (phoneguard.py)."""
    if "devicectl" not in command and "build.sh" not in command and "tenthlegionctl" not in command and "autoupdate" not in command:
        return None
    try:
        sys.path.insert(0, str(HERE))
        import phoneguard
        return phoneguard.verdict(command)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def settings_verdict(command):
    """System Settings never comes up on his screen from an agent."""
    try:
        sys.path.insert(0, str(HERE))
        import settingsguard
        return settingsguard.verdict(command)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def browser_verdict(command):
    """No browser window on his screen from an agent."""
    try:
        sys.path.insert(0, str(HERE))
        import browserguard
        return browserguard.verdict(command)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def xhs_verdict(command, cwd=None):
    """No command takes the social app to a browser."""
    try:
        sys.path.insert(0, str(HERE))
        import xhsguard
        return xhsguard.verdict(command, cwd)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def look_verdict(command):
    """A visual job renders and goes live only after its pictures were looked at."""
    if not re.search(r"push|deploy|submit|render|\.(?:mp4|mov|webm|gif|pptx|pdf)\b", command, re.I):
        return None                             # nothing it could refuse: spare every other call the import
    try:
        sys.path.insert(0, str(HERE))
        import checkpoint
        return checkpoint.denied(command, os.environ.get("DISPATCH_JOB"))
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def acct_verdict(command):
    """No password reset / change on any of his accounts without his words."""
    try:
        sys.path.insert(0, str(HERE))
        import acctguard
        return acctguard.command(command)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def session_verdict(command, cwd=None):
    """No other macOS user is logged in or switched to while he is in a test or an interview."""
    try:
        sys.path.insert(0, str(HERE))
        import sessionguard
        return sessionguard.verdict(command, cwd)
    except Exception:                           # noqa: BLE001 (fail open)
        return None


def verdict(command, cwd=None):
    """None to allow, or the reason a Bash command is denied."""
    import unkept
    if unkept.on() and unkept.leaves(command):
        return unkept.leaves(command)
    other = phone_verdict(command) or settings_verdict(command) or browser_verdict(command) or look_verdict(command) or acct_verdict(command) or session_verdict(command, cwd)
    if other:
        return other
    site = xhs_verdict(command, cwd)
    if site:
        return site
    if not KILLERS.search(command):
        return None
    try:
        parts = segments(command)
    except ValueError:
        return None
    if not any(w and os.path.basename(w[0]) in ("pkill", "killall", "kill") or (w and w[0] == "xargs" and "kill" in w)
               for w in parts):
        return None
    table, problem, checks, feeds, fed, signals = None, None, [], [], False, set()
    for words in parts:
        cmd, args = os.path.basename(words[0]), words[1:]
        if cmd in ("pkill", "killall", "kill"):
            signals.add(sent(cmd, args))
        if cmd == "pkill":
            opts, pats, problem = parse_pkill(args)
            if not problem and not unresolved(args):
                checks.append(opts + pats)
        elif cmd == "killall":
            lists, problem = parse_killall(args)
            checks += [] if unresolved(args) else lists
        elif cmd == "kill":
            problem = kill_problem(args)
            fed = fed or unresolved(args) or len(args) == 0
        elif cmd == "xargs" and "kill" in words:
            signals.add(sent("kill", words[words.index("kill") + 1:]))
            fed = True
        elif cmd == "pgrep" and not unresolved(args):
            feeds.append([a for a in args if a not in ("-l", "-L", "-a", "-q")])
        if problem:
            break
    checks += feeds if fed else []      # pgrep output piped / substituted into kill: same breadth as pkill
    if not problem and checks:
        table = ps_table()
        for c in checks:
            problem = judge(dry_run(c, table), table, signals)
            if problem:
                break
    if not problem:
        return None
    return (f"Blocked by AI Legion procguard: {problem}. Once a broad `pkill -f` from one agent closed all of "
            f"the user's apps and three other Claude sessions. Kill only what you started: by exact pid (`kill <pid>`, "
            f"from your own `$!` or a pid file), or with a pkill -f pattern unique to your process (full script path "
            f"plus arguments), options before the pattern. Check first with `pgrep -lf '<pattern>'`.")


def log_denial(command, reason):
    log = Path(os.environ.get("TENTHLEGION_PROCGUARD_LOG") or LOG)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "cwd": os.getcwd(), "job": os.environ.get(
                "DISPATCH_JOB", ""), "command": command[:500] if not os.environ.get("TENTHLEGION_UNKEPT") else "(incognito)", "reason": reason[:400] if not os.environ.get("TENTHLEGION_UNKEPT") else ""}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main():
    try:
        event = json.load(sys.stdin)
        command = str((event.get("tool_input") or {}).get("command") or "") if event.get("tool_name") == "Bash" else ""
        reason = verdict(command, event.get("cwd")) if command else None
    except Exception as e:                      # noqa: BLE001 (fail open: never wedge an agent)
        print(f"tenthlegion procguard error (allowing): {e!r}", file=sys.stderr)
        return 0
    if reason:
        log_denial(command, reason)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
