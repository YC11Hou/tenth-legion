# SPDX-License-Identifier: MIT
"""File-change diffs for the execution trace, Claude-Code style: + lines (green) and - lines (red) with line numbers.

One place builds them: core.stream.StreamMapper calls diff when an Edit / MultiEdit / Write / NotebookEdit call
returns, so Tenth Legion's own turns and every dispatched agent's job trace (web/jobs.py maps job logs with the same mapper)
carry the same diff; web/exectrace.py stores it on the step, static/js/diff.js draws it collapsed, tap to expand.

Shape: {"add": n, "del": n, "new": bool, "cut": lines left out, "hunks": [{"o": old start, "n": new start,
"lines": [[tag, text]]}]}, tag one of "+", "-", " "; o / n are None when only the tool input was available.
Python 3.9 compatible.
"""
import difflib

EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")
MAX_LINES, MAX_COLS = 200, 300          # per diff, as sent live
STORE_LINES, STORE_BUDGET = 120, 1500   # per diff / per trace, as kept in chat.jsonl and job_traces (see shrink)


def _lines(text):
    return str(text or "").split("\n")


def _from_patch(patch):
    return [{"o": h.get("oldStart"), "n": h.get("newStart"),
             "lines": [[ln[:1] if ln[:1] in "+- " else " ", ln[1:]] for ln in h.get("lines") or [] if isinstance(ln, str)]}
            for h in patch if isinstance(h, dict)]


def _from_strings(old, new):
    """Hunks from two text fragments when the tool result has no patch (line numbers unknown)."""
    hunks = []
    for group in difflib.SequenceMatcher(None, _lines(old), _lines(new), autojunk=False).get_grouped_opcodes(3):
        lines = []
        for op, i1, i2, j1, j2 in group:
            if op == "equal":
                lines += [[" ", x] for x in _lines(old)[i1:i2]]
            else:
                lines += [["-", x] for x in _lines(old)[i1:i2]] + [["+", x] for x in _lines(new)[j1:j2]]
        hunks.append({"o": None, "n": None, "lines": lines})
    return hunks


def _added(text, start=1):
    lines = _lines(text)
    if lines and lines[-1] == "":
        lines.pop()                     # a trailing newline is not an extra line
    return [{"o": None if start is None else 0, "n": start, "lines": [["+", x] for x in lines]}] if lines else []


def diff(name, inp, result, max_lines=MAX_LINES):
    """The diff of one finished file-editing tool call, or None (other tools, errors, no change)."""
    if name not in EDIT_TOOLS:
        return None
    inp = inp if isinstance(inp, dict) else {}
    r = result if isinstance(result, dict) else {}
    new = False
    if r.get("type") == "create":
        hunks, new = _added(r.get("content", inp.get("content"))), True
    elif r.get("structuredPatch"):
        hunks = _from_patch(r["structuredPatch"])
    elif name == "Edit":
        hunks = _from_strings(inp.get("old_string"), inp.get("new_string"))
    elif name == "MultiEdit":
        hunks = [h for e in inp.get("edits") or [] if isinstance(e, dict)
                 for h in _from_strings(e.get("old_string"), e.get("new_string"))]
    elif name == "Write":
        hunks = _added(inp.get("content"), None)
    else:
        hunks = _added(inp.get("new_source"), None)
    tags = [t for h in hunks for t, _ in h["lines"]]
    if not hunks or not any(t != " " for t in tags):
        return None
    out = {"add": tags.count("+"), "del": tags.count("-"), "new": new, "cut": 0}
    return _cap(out, hunks, max_lines)


def _cap(out, hunks, room):
    """Keep at most ROOM lines (whole hunks first, then a cut one), each line at most MAX_COLS characters."""
    total, out["hunks"] = sum(len(h["lines"]) for h in hunks), []
    for h in hunks:
        if room <= 0:
            break
        out["hunks"].append(dict(h, lines=[[t, x[:MAX_COLS]] for t, x in h["lines"][:room]]))
        room -= len(h["lines"])
    out["cut"] = out.get("cut", 0) + total - sum(len(h["lines"]) for h in out["hunks"])
    return out


def shrink(steps):
    """Stored form of the diffs in a trace's steps: STORE_LINES per diff and STORE_BUDGET lines in all; counts stay."""
    budget = STORE_BUDGET
    for st in steps:
        d = st.get("diff")
        if not d:
            continue
        room = max(0, min(STORE_LINES, budget))
        st["diff"] = _cap({k: v for k, v in d.items() if k != "hunks"}, d.get("hunks") or [], room)
        budget -= sum(len(h["lines"]) for h in st["diff"]["hunks"])
    return steps
