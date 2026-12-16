#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exit 0 if any given staged file differs from HEAD in more than comments/blank lines, else 1.

Used by dev/hooks/pre-commit so a benchmark runs only when code it measures changed (a comment-only edit must not
trigger a run). Python is compared token by token without comments and docstrings; Swift, JS and shell have
line comments stripped outside string literals, JS and CSS their /* */ blocks; any other file counts every change.
New or deleted files always count. Usage: dev/tools/code_changed.py FILE...
"""
import io
import re
import subprocess
import sys
import tokenize


def blob(rev, path):
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True)
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def py_code(src):
    try:
        toks = [t for t in tokenize.generate_tokens(io.StringIO(src).readline)
                if t.type not in (tokenize.COMMENT, tokenize.NL)]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return src
    skip = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    out = []
    for i, t in enumerate(toks):
        # a string that is a whole statement on its own is a docstring: documentation, not code
        if (t.type == tokenize.STRING and (i == 0 or toks[i - 1].type in skip)
                and (i + 1 == len(toks) or toks[i + 1].type in (tokenize.NEWLINE, tokenize.ENDMARKER))):
            continue
        if t.type not in skip:
            out.append((t.type, t.string))
    return out


def strip_line_comments(src, marker):
    out = []
    for line in src.splitlines():
        quote, i, cut = None, 0, len(line)
        while i < len(line):
            c = line[i]
            if quote:
                if c == "\\":
                    i += 1
                elif c == quote:
                    quote = None
            elif c in "\"'`" and not (marker == "#" and c == "'" and i and line[i - 1].isalnum()):
                quote = c
            elif line.startswith(marker, i) and (marker == "//" or i == 0 or line[i - 1] in " \t;"):
                cut = i
                break
            i += 1
        code = line[:cut].rstrip()
        if code.strip():
            out.append(code)
    return out


def normalize(path, src):
    if path.endswith(".py"):
        return py_code(src)
    if path.endswith((".swift", ".js")):
        return strip_line_comments(re.sub(r"/\*[\s\S]*?\*/", "", src) if path.endswith(".js") else src, "//")
    if path.endswith(".css"):
        return [l.rstrip() for l in re.sub(r"/\*[\s\S]*?\*/", "", src).splitlines() if l.strip()]
    if path.endswith(".sh") or path.startswith(("dev/hooks/", "tenthlegion/tenthlegionctl")):
        return strip_line_comments(src, "#")
    return src


def changed(path):
    old, new = blob("HEAD", path), blob("", path)    # "" = the index
    if old is None or new is None:
        return True
    return normalize(path, old) != normalize(path, new)


if __name__ == "__main__":
    hits = [p for p in sys.argv[1:] if changed(p)]
    for p in hits:
        print(f"code changed: {p}")
    sys.exit(0 if hits else 1)
