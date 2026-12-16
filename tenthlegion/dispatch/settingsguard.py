#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""No agent opens System Settings on the user's Mac.

Called by procguard.py on every Bash call, so every dispatched job has it, and the chat lanes and duty runs through
guard.py. Denied, typed directly or inside a script file the command runs:
 open x-apple.systempreferences:..., open -a / -b System Settings or System Preferences, a.prefPane;
 osascript that names one of those apps; AppKit's NSWorkspace or webbrowser aimed at them (Swift, Python, JavaScript,
 Ruby); the app's own binary; `tenthlegionctl fda` without --grant (it may offer to open the pane) and `privacy.py open`;
 lifting TENTHLEGION_NO_SETTINGS (unset, env -u, set to anything but 1).
Quoted text that is not run (a grep pattern, a commit message, a heredoc of notes) is left alone. What a program opens
out of sight of the command is stopped by the `open` in tools/shims (core/privacy.py guarded).
Any internal error allows the call (never wedge an agent). Python 3.9 compatible, stdlib only.

 settingsguard.py check '<command>'
"""
from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
URL = re.compile(r"x-apple\.systempreferences:", re.I)
APP = r"(?:System Settings|System Preferences|com\.apple\.(?:systempreferences|SystemSettings))"
TARGET = re.compile(rf"x-apple\.systempreferences:|\.prefPane/?$|^{APP}(?:\.app)?/?$|/System (?:Settings|Preferences)\.app", re.I)
SCRIPTED = re.compile(rf"\b(?:app(?:lication)?|process)[\s(]+(?:id\s+)?\\*[\"']{APP}|x-apple\.systempreferences:"
                      rf"|do shell script[^\n]*\bopen\s[^\n]*{APP}", re.I)
CALLS_OPEN = re.compile(r"[\"'](?:/usr/bin/)?open[\"']\s*,|[\"'](?:/usr/bin/)?open\s+[^\"'\n]|NSWorkspace|webbrowser")
CODE_APP = re.compile(rf"[\"'](?:/usr/bin/)?open[\"']\s*,[^\]\n]*[\"']{APP}|[\"'](?:/usr/bin/)?open\s[^\n]*{APP}", re.I)
WORKSPACE = re.compile(rf"NSWorkspace.*[\"']{APP}[\"']", re.I | re.S)
BY_API = {"openURL_", "launchApplication_", "openFile_", "openURL_configuration_completionHandler_",
          "openApplicationAtURL_configuration_completionHandler_"}
FLAG = "TENTHLEGION_NO_SETTINGS"
LIFTED = re.compile(rf"(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*{FLAG}=(?!1(?:\s|$))")      # segments drops a leading VAR=value
HEREDOC = re.compile(r"([^\n]*)<<-?\s*(['\"]?)(\w+)\2([^\n]*)\n(.*?)\n\s*\3\s*(?:\n|$)", re.S)
SHELLS = {"bash", "sh", "zsh", "dash", "source", ".", "eval"}
WRAPPERS = {"sudo", "nohup", "exec", "env", "command", "time", "nice", "caffeinate", "xargs", "timeout", "gtimeout", "then",
            "do", "else", "if", "!", "{", "while"}
RUNS = {"run", "call", "check_call", "check_output", "Popen", "system", "popen", "getoutput", "getstatusoutput", "create_subprocess_exec",
        "create_subprocess_shell"}
MAX_SCRIPT = 400_000
DEPTH = 3
ADVICE = ("Blocked by Tenth Legion settingsguard: {what} opens System Settings on the user's screen. Permissions here are granted "
          "from the command line only (with SIP off and `sudo -n`): `./tenthlegionctl fda --grant` for Full Disk "
          "Access of the service; for any other, back up TCC.db into the project's git-ignored state folder, then "
          "`sudo sqlite3 <TCC.db> \"insert or replace into access ...\"` or `tccutil reset <service> <client>`, "
          "`sudo killall tccd`, and read the row back with a select. A setup or install test uses a stand-in, never the real pane.")


def read(path, cwd=None) -> str:
    try:
        p = Path(os.path.expanduser(path))
        p = p if p.is_absolute() else Path(cwd or os.getcwd()) / p
        return p.read_text(encoding="utf-8") if p.is_file() and p.stat().st_size <= MAX_SCRIPT else ""
    except (OSError, ValueError):
        return ""


def unwrapped(words) -> list:
    """WORDS from the program that really runs: wrappers, their options and VAR=value left out."""
    i = 0
    while i < len(words):
        w = words[i]
        if os.path.basename(w) == "perl" and any("exec" in x and "ARGV" in x for x in words[i + 1:i + 3]):
            i = next(n for n in range(i + 1, i + 3) if "ARGV" in words[n]) + 1
        elif os.path.basename(w) in WRAPPERS or (i and (w.startswith("-") or re.fullmatch(r"[\d.]+[smh]?", w))) \
                or re.match(r"[A-Za-z_]\w*=", w):
            i += 1
        else:
            break
    return words[i:]


def in_code(text) -> bool:
    """Swift or JavaScript source that opens it, or drives it through osascript."""
    return bool(CODE_APP.search(text) or WORKSPACE.search(text) or URL.search(text) and CALLS_OPEN.search(text)
                or "osascript" in text and SCRIPTED.search(text))


def in_python(text) -> bool:
    """Python that really starts it: a command list or shell string in a call, not a mention inside some text."""
    try:
        nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError):
        return in_code(text)
    said = [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    aimed = any(URL.match(s.strip()) or re.match(rf"{APP}(?:\.app)?$", s.strip(), re.I) for s in said)
    scripted = any(SCRIPTED.search(s) for s in said)
    for n in nodes:
        first = None
        if isinstance(n, (ast.List, ast.Tuple)) and n.elts:
            first = n.elts[0]
        elif isinstance(n, ast.Call) and n.args:
            callee = getattr(n.func, "attr", getattr(n.func, "id", ""))
            if callee in RUNS:
                first = n.args[0]
                line = "".join(str(getattr(v, "value", "")) for v in first.values if isinstance(v, ast.Constant)) if isinstance(first, ast.JoinedStr) \
                    else getattr(first, "value", "")
                if isinstance(line, str) and in_shell(line, None, DEPTH):
                    return True
            elif callee in BY_API and aimed:
                return True
            elif callee == "open" and getattr(getattr(n.func, "value", None), "id", "") == "webbrowser" and aimed:
                return True
        name = os.path.basename(first.value) if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
        if name == "open" and aimed or name == "osascript" and scripted:
            return True
    return False


def in_file(path, cwd, depth) -> bool:
    text = read(path, cwd)
    if "TENTHLEGION_NO_SETTINGS" in text:            # core/privacy.py: it refuses by itself wherever this hook runs
        return False
    first = text.split("\n", 1)[0]
    if re.search(r"\.(?:ba|z)?sh$", path) or first.startswith("#!") and re.search(r"\b(?:ba|z|da)?sh\b", first):
        return bool(in_shell(text, cwd, depth + 1))
    if path.endswith((".applescript", ".scpt")) or first.startswith("#!") and "osascript" in first:
        return bool(SCRIPTED.search(text))
    return (in_python if path.endswith(".py") or "python" in first else in_code)(text)


def lifts(words) -> bool:
    """The flag that keeps the service's own opener shut is taken away for what runs next."""
    for i, w in enumerate(words):
        if w.startswith(FLAG + "=") and w != FLAG + "=1" or w in (f"-u{FLAG}", f"--unset={FLAG}"):
            return True
        if w == FLAG and (words[i - 1] in ("-u", "--unset") or os.path.basename(words[0]) == "unset"):
            return True
    return False


def in_shell(command, cwd=None, depth=0) -> str:
    """The part of a shell text that opens System Settings, or ""."""
    if depth > DEPTH:
        return ""
    from procguard import segments

    def heredoc(m):
        runs = unwrapped(re.split(r"[;|&(]\s*", m.group(1).strip())[-1].split() or [""])
        name = os.path.basename(runs[0]) if runs else ""
        body = m.group(5)
        bad = SCRIPTED.search(body) if name == "osascript" else in_shell(body, cwd, depth + 1) if name in SHELLS else \
            in_python(body) if name.startswith("python") else in_code(body) if name.startswith(("node", "swift")) else None
        found.extend([name] if bad else [])
        return f"{m.group(1)} {m.group(4)}\n"

    found = []
    command = HEREDOC.sub(heredoc, command)
    if found:
        return f"the script given to {found[0]}"
    if LIFTED.search(command):
        return f"lifting {FLAG}"
    try:
        parts = segments(command)
    except ValueError:
        return ""
    for part in parts:
        if lifts(part):
            return f"lifting {FLAG}"
        words = unwrapped(part)
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        flat = next((n for n, a in enumerate(args) if a in ("-c", "-lc", "-ic", "-e")), None)
        inline = args[flat + 1] if flat is not None and flat + 1 < len(args) else None
        script = next((a for a in args if not a.startswith("-")), "") if inline is None else ""
        if name == "cd" and args:
            cwd = os.path.join(cwd or os.getcwd(), os.path.expanduser(args[0]))
        elif TARGET.search(words[0]):
            return "its own program"
        elif "privacy.py" in (name, os.path.basename(script)) and "open" in args:
            return "`privacy.py open`"
        elif name == "open":
            given = args[:args.index("--args")] if "--args" in args else args
            hidden = (not given or any("$" in a or "`" in a for a in given) or "xargs" in part) and (
                URL.search(command) or re.search(APP, command))      # the address comes in by a variable or a pipe
            if any(TARGET.search(a) for a in given) or hidden:
                return "`open`"
        elif name == "osascript":
            if SCRIPTED.search(" ".join(args)) or script and SCRIPTED.search(read(script, cwd)):
                return "`osascript`"
        elif name == "tenthlegionctl":
            if args[:1] == ["fda"] and "--grant" not in args:
                return "`tenthlegionctl fda`"
        elif name in SHELLS:
            if os.path.basename(script) == "tenthlegionctl":         # judged by its subcommand, not by what the file could do
                if "fda" in args and "--grant" not in args:
                    return "`tenthlegionctl fda`"
            elif "-n" not in args and (in_shell(" ".join(args) if name == "eval" else inline or "", cwd, depth + 1)
                                       or script and name != "eval" and in_file(script, cwd, depth)):
                return f"`{name} {script or '-c'}`"
        elif name.startswith(("python", "node", "swift", "ruby", "perl")):
            if (in_python if name.startswith("python") else in_code)(inline or "") or script and in_file(script, cwd, depth):
                return f"`{name} {script or '-c'}`"
        elif "/" in words[0] and in_file(words[0], cwd, depth):
            return f"`{words[0]}`"
    return ""


def verdict(command, cwd=None):
    """None to allow, or why COMMAND is denied."""
    try:
        what = in_shell(command, cwd)
        return ADVICE.format(what=what) if what else None
    except Exception as e:                      # noqa: BLE001 (fail open)
        print(f"tenthlegion settingsguard error (allowing): {e!r}", file=sys.stderr)
        return None


if __name__ == "__main__":
    if sys.argv[1:2] == ["check"] and len(sys.argv) > 2:
        sys.path.insert(0, str(HERE))
        print(verdict(sys.argv[2]) or "allow")
    else:
        sys.exit("usage: settingsguard.py check '<command>'")
