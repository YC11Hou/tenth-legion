#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""PreToolUse hook for AI Legion's own chat session: project work goes to that project's agent, never to AI Legion.

Claude Code runs this before every Edit / Write / MultiEdit / NotebookEdit / Bash call of the chat stream (installed
by core.claude.ClaudeStream through --settings; dispatched jobs and heartbeat steps do not get it). It is the last
of three layers: the intent router (core/router.py) dispatches project work before the chat session sees it, and the
chat session's permission rules (core.claude.chat_settings) already deny its file tools outside AI Legion's own data.
It denies:
 file edits whose target lies inside a registered project folder (dispatch/projects.local.json), or inside this
 workspace outside AI Legion's own data (TENTHLEGION_DATA): AI Legion's own code is the tenthlegion-workspace agent's work, and
 Bash commands that touch a project folder unless every part of the command is read-only (cat, ls, grep, git log…)
 or a viewer `open`, or the command is a dispatch.py
 invocation, and Bash commands that write this workspace's code (redirects, sed -i,
 cp / mv / rm …, python writing a file, git commits). AI Legion's own Notes tools, dispatch.py and the window screenshot
 tool wincap.py (TENTHLEGION_TOOLS) pass:
 their words (a dispatch prompt included) are arguments, not writes. So do the few fixed calls of FIXED_CALLS (fixed_call),
 AI Legion's own duties: the one-day wake-up alarm (a dispatch to stop a ringing one took 3 min,) and the
 Mac server of his phone remote, which no fenced agent can start (down from for over a day).
It also denies broad kills (procguard.py: pkill / killall / kill that would hit processes the session does not own).
The denial reason tells the model to dispatch instead. Any internal error allows the call (never wedge the chat).
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
READ_ONLY = {"cat", "head", "tail", "less", "ls", "grep", "egrep", "rg", "find", "wc", "stat", "file", "mdfind", "mdls",
             "du", "tree", "realpath", "readlink", "basename", "dirname", "pwd", "cd", "echo", "printf", "sort", "uniq",
             "cut", "nl", "diff", "cmp", "jq", "awk", "sed", "date", "true", "test", "[",
             "tr", "column", "strings", "shasum", "md5", "pdfinfo", "zipinfo"}
READERS = ("tenthlegion/tools/readfile.py", "skills/daily-check/media.py")       # a document, picture or recording as text: read only
GIT_READ = {"log", "status", "diff", "show", "rev-parse", "ls-files", "blame", "shortlog", "describe"}
SAFE_REDIRECT = re.compile(r"\d?>&\d|\d?>>?\s*/dev/null")
TENTHLEGION_DATA = ("context", "reference", "modules", "tenthlegion/state", "tenthlegion/dispatch/projects.local.json")   # all AI Legion writes
FILE_OPS = {"cp", "mv", "rm", "trash", "touch", "ln", "install", "rsync", "tee", "truncate", "mkdir", "rmdir", "unlink",
            "chmod", "patch"}
OUTPUT_FLAG_FREE = {"grep", "egrep", "fgrep", "rg", "ag", "jq"}     # -o / -P are match options, not output files
TENTHLEGION_TOOLS = ("skills/notes-ops/note_write.py", "skills/timeline/tl_line.py", "skills/timeline/tl_ops.py",
                "tenthlegion/dispatch/dispatch.py", "tenthlegion/tools/transcript_find.py",
                "tenthlegion/core/modules.py",       # the user's own modules: writes only modules/ and state/modules/
                "tenthlegion/overseer/cli.py",       # the ledger of what he handed over: writes only state/overseer/
                "tenthlegion/voicechat/focus.py",    # writes only state/voicechat/focus.json; --files names course files it reads
                "tenthlegion/core/batchguard.py",    # why the Mac is stuck and what was done: reads only
                "tenthlegion/tools/wincap.py")       # read-only app-window screenshot, writes only under tenthlegion/state/
# `open` only shows a file in a viewer; these flags take a value, the rest are switches.
OPEN_VALUE_FLAGS = {"-a", "-b"}
OPEN_SWITCHES = {"-g", "-F", "-n", "-R", "-e", "-t", "-j", "-h", "--fresh", "--hide", "--background", "--new", "--reveal"}
OPEN_RUNNABLE = re.compile(r"\.(?:command|tool|sh|zsh|bash|terminal|app|workflow|scpt|applescript|pkg|mpkg|dmg|"
                           r"webloc|inetloc|fileloc|py|rb|pl)/?$", re.I)
# {project: the only calls of its program the chat session makes itself}, each the whole line after the project's full path
FIXED_CALLS = {"my-project": r"bin/morningwaker once (?:status|off|[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2})",
               "butler": r"bin/butler remote(?: on| off)?"}      # bare `remote` only reads how it stands
CODE_REF = re.compile(r"(?<![\w.-])(?:\./)?((?:tenthlegion|skills|tests|dev)/[\w./-]*|AGENTS\.md|CLAUDE\.md|README\.md)")


def project_dirs():
    """(name, real path, registered path) of every registered project except this workspace and its ancestors."""
    sys.path.insert(0, str(HERE))
    import registry     # the routing table alone: importing dispatch pulls in every module (~0.5 s CPU per hook call)
    ws = os.path.realpath(WORKSPACE)
    out = []
    for p in registry.projects():
        real = os.path.realpath(p["path"])
        if not (ws == real or ws.startswith(real + os.sep)):
            out.append((p["name"], real, os.path.normpath(p["path"])))
    return out


def self_name():
    """This workspace's name in the registry (tenthlegion-workspace), the project its own code belongs to."""
    ws = os.path.realpath(WORKSPACE)
    try:
        import registry
        return next((p["name"] for p in registry.projects() if os.path.realpath(p["path"]) == ws), WORKSPACE.name)
    except Exception:
        return WORKSPACE.name


def own_code(path, cwd=None):
    """PATH lies in this workspace but outside AI Legion's own data (context/, reference/, tenthlegion/state/)."""
    real = os.path.realpath(os.path.join(cwd or str(WORKSPACE), os.path.expanduser(path)))
    ws = os.path.realpath(WORKSPACE)
    if not (real == ws or real.startswith(ws + os.sep)):
        return False
    rel = os.path.relpath(real, ws)
    return not any(rel == d or rel.startswith(d + os.sep) for d in TENTHLEGION_DATA)


def owner(path, dirs):
    real = os.path.realpath(os.path.expanduser(path))
    hit = next((name for name, d, _ in dirs if real == d or real.startswith(d + os.sep)), None)
    return hit or (self_name() if own_code(real) else None)


def segments(command):
    """Simple commands of a shell line as word lists, split only at operators outside quotes; redirects stay as words."""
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


def tenthlegion_tool(words):
    """A python call of AI Legion's own tools (Notes writers, dispatch.py): every script it runs is on TENTHLEGION_TOOLS."""
    scripts = [words[i + 1] for i, w in enumerate(words[:-1]) if re.fullmatch(r"(?:.*/)?python3?(?:\.\d+)?", w)]
    return bool(scripts) and all(os.path.normpath(s) in TENTHLEGION_TOOLS or any(os.path.normpath(s).endswith(os.sep + t)
                                                                         for t in TENTHLEGION_TOOLS) for s in scripts)


def write_targets(command):
    """Paths a shell command writes, as far as its words show: redirects, -o / --output (curl, yt-dlp), sed -i, file
 commands, python writing a file, git commits. AI Legion's own tools (TENTHLEGION_TOOLS) write only Notes / job state."""
    try:
        parts = segments(command)
    except ValueError:
        parts = [p.split() for p in re.split(r"&&|\|\||;|\||\n", command) if p.split()]
    out, loose_python = [], False
    for words in parts:
        out += [words[i + 1] for i, w in enumerate(words[:-1])
                if w in (">", ">>", ">|", "&>", "&>>") and words[i + 1] != "/dev/null"]
        words = [w for i, w in enumerate(words) if w not in (">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<")
                 and (i == 0 or words[i - 1] not in (">", ">>", ">|", "&>", "&>>", ">&"))]
        if not words:
            continue
        cmd, args = os.path.basename(words[0]), [w for w in words[1:] if not w.startswith("-")]
        if re.fullmatch(r"python3?(?:\.\d+)?", cmd):
            if tenthlegion_tool(words):
                continue
            loose_python = True
        if cmd not in OUTPUT_FLAG_FREE:
            out += [words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-o", "--output", "-P", "--paths")]
            out += [w.split("=", 1)[1] for w in words if w.startswith("--output=")]
        if cmd in ("cp", "rsync", "install", "ln") and args:
            out.append(args[-1])
        elif cmd in FILE_OPS:
            out += args
        elif cmd == "sed" and any(a.startswith("-i") or a == "--in-place" for a in words[1:]):
            out += args[1:]
        elif cmd == "git" and not read_only(shlex.join(words)):
            out.append(".")
    if loose_python and re.search(r"\.write\(|write_(?:text|bytes)\(|open\([^)]*['\"][wax]", command):
        out += [m.group(1) for m in CODE_REF.finditer(command)]
    return out


def own_tools(command):
    """Every part of the line is one of AI Legion's own tools (TENTHLEGION_TOOLS): a project path in it is an argument they
 read (`focus.py set --files <course.md>` was denied), they write only AI Legion's state / Notes."""
    try:
        parts = segments(command)
    except ValueError:
        return False
    return bool(parts) and all(tenthlegion_tool(w) and not any(t in (">", ">>", "&>", ">|") for t in w) for w in parts)


def fixed_call(command, dirs):
    """The whole line is one call of FIXED_CALLS, its path written out in full, nothing before, after or added."""
    return any(name in FIXED_CALLS and re.fullmatch(re.escape(given + os.sep) + FIXED_CALLS[name], command.strip())
               for name, _, given in dirs)


def writes_own_code(command):
    return any(own_code(t) for t in write_targets(command))


def mentioned(command, dirs):
    """The project a shell command refers to, whichever way the path is written (quoted, escaped, ~, $HOME,../)."""
    home = str(Path.home())
    text = command.replace("\\ ", " ").replace("\\&", "&").replace("$HOME", home).replace("${HOME}", home)
    text = re.sub(r"(^|[\s'\"=])~(?=/)", lambda m: m.group(1) + home, text)
    for name, real, given in dirs:
        if any(form in text for form in {real, given, os.path.relpath(real, WORKSPACE)}):
            return name
    return None


def viewer_open(args):
    """An `open` call that only shows files / URLs in an app: known flags, no --args / stdin, nothing runnable."""
    targets, i = [], 0
    while i < len(args):
        a = args[i]
        if a in OPEN_VALUE_FLAGS:
            if i + 1 >= len(args) or OPEN_RUNNABLE.search(args[i + 1]) and not args[i + 1].endswith(".app"):
                return False
            i += 2
            continue
        if a.startswith("-") and a not in OPEN_SWITCHES:
            return False
        if not a.startswith("-"):
            targets.append(a)
        i += 1
    return bool(targets) and not any(OPEN_RUNNABLE.search(t) for t in targets)


def prints_only(cmd, args):
    """A document program in the one form that shows the text and writes nothing (2027-01-02: a PDF, Word file, sheet or
 zip inside a project folder could not be read at all, in the chat or in an incognito room)."""
    plain, flags = [a for a in args if not a.startswith("-") or a == "-"], [a for a in args if a.startswith("-") and a != "-"]
    if cmd == "pdftotext":
        return len(plain) >= 2 and args[-1] == "-"
    if cmd == "textutil":
        return "-stdout" in flags and not {"-output", "-outputdir"} & set(flags)
    if cmd == "unzip":
        return bool(args) and re.fullmatch(r"-(?:p|l|v|Z1?)", args[0]) is not None and "-d" not in args
    if cmd == "sips":
        return bool(flags) and set(flags) <= {"-g", "--getProperty"}
    return False


def reader(words):
    """A python call of this workspace's own document readers, by the real file."""
    if len(words) < 2 or not re.fullmatch(r"(?:.*/)?python3?(?:\.\d+)?", words[0]):
        return False
    return os.path.realpath(os.path.join(WORKSPACE, os.path.expanduser(words[1]))) in {os.path.realpath(WORKSPACE / r) for r in READERS}


def tenthlegion_dispatch(command):
    """The line is dispatch.py calls alone: the words of a task may show a redirect or a path without writing it."""
    return own_tools(command) and "dispatch/dispatch.py" in command


def read_only(command):
    try:   # quote-aware: a grep pattern like "a\|b" or "</span> Q1.2" is one word, not commands or a redirect
        parts = segments(SAFE_REDIRECT.sub("", command))
    except ValueError:
        return False
    for words in parts:
        if any(">" in w and not w.strip("<>&|") for w in words):    # an unquoted redirect operator writes
            return False
        inner = [m.group(1) or m.group(2) or "" for w in words for m in re.finditer(r"\$\((?!\()(.*)\)|`([^`]*)`", w)]
        if not all(read_only(c) for c in inner):    # a quoted "$(…)" still runs: it must be read-only too
            return False
        words = [w for w in words if w not in ("<", "<<", "<<<")]
        if not words:
            continue
        cmd, args = os.path.basename(words[0]), words[1:]
        if cmd == "git":
            rest = [a for i, a in enumerate(args) if a not in ("-C", "-c") and (i == 0 or args[i - 1] not in ("-C", "-c"))]
            sub = next((a for a in rest if not a.startswith("-")), "")
            listing = sub == "branch" and all(a.startswith("-") for a in rest[rest.index(sub) + 1:])
            if sub not in GIT_READ and not listing:
                return False
        elif cmd == "open":
            if not viewer_open(args):
                return False
        elif prints_only(cmd, args) or reader(words) and not any(w[:1] == ["cd"] for w in parts):
            continue
        elif cmd not in READ_ONLY:
            return False
        elif cmd == "sed" and any(a.startswith("-i") or a == "--in-place" for a in args):
            return False
        elif cmd == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok", "-fprint") for a in args):
            return False
        elif cmd == "awk" and any("system(" in a or "print >" in a for a in args):
            return False
    return True


def verdict(event, dirs):
    """None to allow, or the reason a call is denied."""
    tool, inp = event.get("tool_name", ""), event.get("tool_input") or {}
    if tool in EDIT_TOOLS:
        target = str(inp.get(EDIT_TOOLS[tool]) or "")
        name = owner(target, dirs) if target else None
    elif tool == "Bash":
        command = str(inp.get("command") or "")
        sys.path.insert(0, str(HERE))
        import procguard
        broad = procguard.verdict(command, event.get("cwd"))
        if broad:
            procguard.log_denial(command, broad)
            return broad
        import unkept
        if unkept.on():             # an incognito room's shell: it reads, and writes only beside the files he attached
            own = os.path.realpath(os.environ.get(unkept.DIR) or "/nowhere")
            out = [t for t in write_targets(command) if not (os.path.realpath(os.path.join(event.get("cwd") or ".", os.path.expanduser(t))) + os.sep).startswith(own + os.sep)]
            if out and not tenthlegion_dispatch(command):
                return ("Blocked: an incognito chat writes no file itself. When he asked for this file or change, hand it to the project's agent: python3 "
                        "tenthlegion/dispatch/dispatch.py run <project> \"<the request in full>\" --background \"…\" --problem \"…\" --goal \"…\"; no record of it is kept.")
        name = mentioned(command, dirs)
        if name and ("dispatch/dispatch.py" in command or read_only(command) or own_tools(command)
                     or fixed_call(command, dirs)):
            name = None
        if not name and writes_own_code(command):
            name = self_name()
        target = "that folder"
    else:
        return None
    if not name:
        return None
    return (f"Blocked: {target} belongs to the project {name}. AI Legion never does project work itself, not even when "
            f"that project's agent is busy. Dispatch it now: python3 tenthlegion/dispatch/dispatch.py run {name} "
            f"\"<the request in full>\" --background \"…\" --problem \"…\" --goal \"…\" --origin <reply_to>. A job already running in {name} is no reason to wait: "
            f"jobs in one project run in parallel and each is told what the others are doing. Reading project files "
            f"(cat, ls, grep, git log/status/diff; a PDF, Word file, sheet, slides, zip or picture with "
            f"python3 tenthlegion/tools/readfile.py <file>) and showing one to him (open -a <app> <file>) stay allowed.")


def main():
    try:
        event = json.load(sys.stdin)
        try:
            dirs = project_dirs()
        except Exception as e:      # an unreadable project list takes away the project rules only, not kills and posts
            print(f"tenthlegion guard error (project rules off): {e!r}", file=sys.stderr)
            dirs = []
        reason = verdict(event, dirs)
    except Exception as e:
        print(f"tenthlegion guard error (allowing): {e!r}", file=sys.stderr)
        return 0
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
