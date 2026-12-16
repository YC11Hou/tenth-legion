#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""No agent shows a browser window on the user's screen.

Called by procguard.py on every Bash call (dispatched agents) and through guard.py (chat lanes). Denied, typed directly or
inside a script the command runs:
 a browser started with a window: headless=False in Python, headless: false in JavaScript, --headed / --ui / codegen /
 open on Playwright's command line, a browser program run without a headless flag;
 `open` of a web address, an.html file or a browser app (`open -g` too: the window still comes up).
Passed: the launcher in mcps/browser (it keeps to its own desktop and has its own gate) and a job whose task is to open
something for him (frontgate OPEN_MARK, `front`, or his own ask since he closed the front gate). A chat lane may put a
local document (PDF, image, office file) into a browser app for him, as he asked on unless his words keep
the front closed; a page, an.html file or the bare browser stays denied there too.
What a program starts out of sight of the command is stopped by core/screen.py (Playwright) and tools/shims/open (`open`).
Any internal error allows the call. Python 3.9 compatible, stdlib only.

 browserguard.py check '<command>' print the verdict
 browserguard.py showing exit 0 when $DISPATCH_JOB may open something for him (asked by tools/shims/open)
"""
from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPS = (r"(?:Google Chrome(?: for Testing| Canary| Beta)?|Chrome Auto|Chromium|Safari(?: Technology Preview)?|Firefox|"
        r"Microsoft Edge|Brave Browser|Arc|Playwright)")
PROGRAM = re.compile(rf"/MacOS/{APPS}$|^(?:chromium|google-chrome|firefox)$", re.I)
PAGE = re.compile(rf"^https?:|^file:|\.html?(?:[?#].*)?$|(?:^|/){APPS}(?:\.app)?/?$|"
                  r"^(?:com\.google\.chrome|com\.apple\.safari|org\.mozilla\.firefox)", re.I)
HEADLESS = re.compile(r"^--?headless(?:=|$)")
JS_WINDOW = re.compile(r"\bheadless[\"']?\s*:\s*false\b")
PLAYWRIGHT_SHOWS = {"open", "codegen", "cr", "wk", "ff", "--headed", "--ui", "--debug"}
OWN = re.compile(r"/mcps/(?:browser|agent-browser-control)/")
DOC = re.compile(r"\.(?:pdf|png|jpe?g|gif|webp|heic|docx?|pptx?|xlsx?|csv|txt|md)$", re.I)
DEPTH = 3
ADVICE = ("Blocked by Tenth Legion browserguard: {what} shows a browser window on the user's screen. Agents and tests run browsers "
          "headless only: launch() with no headless argument (or headless=True), no --headed / --ui. To look at a page, take "
          "a headless screenshot and read the png. For a site that needs a real signed-in browser use the agent-browser tools "
          "or the launcher in mcps/browser. To show him a page or a file, name it in the final message.")


def in_python(text) -> bool:
    try:
        nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError):
        return bool(re.search(r"\bheadless\s*=\s*False\b", text))
    off = lambda v: isinstance(v, ast.Constant) and v.value is False
    said = lambda v: v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else ""
    for n in nodes:
        if isinstance(n, ast.Call):
            callee = getattr(n.func, "attr", getattr(n.func, "id", ""))
            owner = getattr(getattr(n.func, "value", None), "id", "")
            if any(k.arg == "headless" and off(k.value) for k in n.keywords) and callee != "set_defaults" \
                    or owner == "webbrowser" and callee.startswith("open"):
                return True
            if n.args and said(n.args[0]) and (callee in ("system", "popen", "getoutput") or any(k.arg == "shell" for k in n.keywords)) \
                    and in_shell(said(n.args[0]), None, DEPTH):
                return True
        elif isinstance(n, ast.Dict) and any(k is not None and said(k) == "headless" and off(v) for k, v in zip(n.keys, n.values)):
            return True
        elif isinstance(n, (ast.List, ast.Tuple)) and len(n.elts) > 1 and os.path.basename(said(n.elts[0])) == "open" \
                and shows(["open", *map(said, n.elts[1:])]):
            return True
    return False


def shows(words) -> bool:
    """The simple command WORDS puts up a browser window."""
    name, args = os.path.basename(words[0]), words[1:]
    if name in ("npx", "bunx", "pnpm", "yarn", "uvx") or name.startswith("python") and args[:1] == ["-m"]:
        rest = [a for a in args if a not in ("-m", "-y", "--yes", "exec", "dlx", "run")]
        return bool(rest) and os.path.basename(rest[0]) in ("playwright", "pytest") and shows(rest)
    if name == "playwright":
        return any(a in PLAYWRIGHT_SHOWS or a.startswith("--ui-") for a in args)
    if name in ("pytest", "py.test"):
        return "--headed" in args
    if name == "open":
        cut = args.index("--args") if "--args" in args else len(args)
        return any(PAGE.search(a) for a in args[:cut]) and not any(HEADLESS.match(a) for a in args[cut:]) \
            and not (cut == len(args) and for_him(args))
    return bool(PROGRAM.search(words[0])) and not any(HEADLESS.match(a) or a in ("--version", "--help") for a in args)


def for_him(args) -> bool:
    """`open -a BROWSER FILE...` of local documents only, from a chat lane whose front he has not closed."""
    files = [a for n, a in enumerate(args) if a != "-a" and (n == 0 or args[n - 1] != "-a")]
    if os.environ.get("DISPATCH_JOB") or not files or not all(DOC.search(f) and "://" not in f for f in files):
        return False
    try:
        import frontgate
        return not frontgate.by_words()
    except Exception:                           # noqa: BLE001 (his word cannot be read: as if the front were closed)
        return False


def in_file(path, cwd, depth) -> bool:
    from settingsguard import read
    if OWN.search(os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))):
        return False
    text = read(path, cwd)
    first = text.split("\n", 1)[0]
    if path.endswith(".py") or first.startswith("#!") and "python" in first:
        return in_python(text)
    if re.search(r"\.[cm]?[jt]s$", path) or first.startswith("#!") and "node" in first:
        return bool(JS_WINDOW.search(text))
    if re.search(r"\.(?:ba|z)?sh$", path) or first.startswith("#!") and re.search(r"\b(?:ba|z|da)?sh\b", first):
        return bool(in_shell(text, cwd, depth + 1))
    return False


def in_shell(command, cwd=None, depth=0) -> str:
    """The part of a shell text that shows a browser window, or ""."""
    if depth > DEPTH:
        return ""
    from procguard import segments
    from settingsguard import HEREDOC, SHELLS, unwrapped
    found = []

    def heredoc(m):
        runs = unwrapped(re.split(r"[;|&(]\s*", m.group(1).strip())[-1].split() or [""])
        name, body = os.path.basename(runs[0]) if runs else "", m.group(5)
        if name in SHELLS and in_shell(body, cwd, depth + 1) or name.startswith("python") and in_python(body) \
                or name == "node" and JS_WINDOW.search(body):
            found.append(f"the script given to {name}")
        return f"{m.group(1)} {m.group(4)}\n"

    command = HEREDOC.sub(heredoc, command)
    if found:
        return found[0]
    try:
        parts = segments(command)
    except ValueError:
        return ""
    for part in parts:
        words = unwrapped(part)
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        flat = next((n for n, a in enumerate(args) if a in ("-c", "-lc", "-ic", "-e")), None)
        inline = args[flat + 1] if flat is not None and flat + 1 < len(args) else ""
        script = "" if inline else next((a for a in args if not a.startswith("-")), "")
        if name == "cd" and args:
            cwd = os.path.join(cwd or os.getcwd(), os.path.expanduser(args[0]))
        elif shows(words):
            return f"`{name}`"
        elif name in SHELLS and "-n" not in args:
            if in_shell(" ".join(args) if name == "eval" else inline, cwd, depth + 1) \
                    or script and name != "eval" and in_file(script, cwd, depth):
                return f"`{name} {script or '-c'}`"
        elif name.startswith("python") and "-m" not in args or name == "node":
            if (JS_WINDOW.search if name == "node" else in_python)(inline) or script and in_file(script, cwd, depth):
                return f"`{name} {script or '-c'}`"
        elif "/" in words[0] and in_file(words[0], cwd, depth):
            return f"`{words[0]}`"
    return ""


def showing() -> bool:
    """The job this runs in was sent to open something for him."""
    jid = os.environ.get("DISPATCH_JOB")
    if not jid:
        return False
    import dispatch
    import frontgate
    job = dispatch.read_job(jid)
    if frontgate.by_words():
        return bool(frontgate.asked_since(job))
    return bool(job.get("front") or frontgate.OPEN_MARK in (job.get("prompt") or ""))


def verdict(command, cwd=None):
    """None to allow, or why COMMAND is denied."""
    try:
        what = in_shell(command, cwd)
    except Exception as e:                      # noqa: BLE001 (fail open)
        print(f"tenthlegion browserguard error (allowing): {e!r}", file=sys.stderr)
        return None
    try:
        return ADVICE.format(what=what) if what and not showing() else None
    except Exception:                           # noqa: BLE001 (an unreadable job was not sent to show anything)
        return ADVICE.format(what=what)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    if sys.argv[1:] == ["showing"]:
        try:
            sys.exit(0 if showing() else 1)
        except Exception:                       # noqa: BLE001 (same)
            sys.exit(1)
    if sys.argv[1:2] == ["check"] and len(sys.argv) > 2:
        print(verdict(sys.argv[2]) or "allow")
    else:
        sys.exit("usage: browserguard.py check '<command>' | showing")
