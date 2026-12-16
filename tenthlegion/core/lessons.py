# SPDX-License-Identifier: MIT
"""Corrections backstop: when the user corrects Tenth Legion, the lesson must land in context/LESSONS.md in the same turn.

The prompt (core/prompts.py) asks for it on every correction; this module is the runtime check behind that:
a message that reads like a correction gets a note before it reaches the session, and if the turn ends without
LESSONS.md having changed, the session is asked once more (it answers NO_REPLY when it was not a correction).

Code first, text last: a lesson that a module or flow can enforce is fixed there (a check,
a rule in the module that owns the behaviour, dispatched to tenthlegion-workspace or the owning project); the entry only
records where it is enforced. Text entries do not pile up: once more than MAX_ACTIVE single entries stand, the
heartbeat step `lessons-merge` (precheck `python3 tenthlegion/core/lessons.py check`) merges them by kind into numbered
groups and moves the originals, unchanged, to ARCHIVE_FILE, so every L number stays citable.
"""

import re
import sys
from pathlib import Path

try:
    from . import home as jvhome, i18n
except ImportError:     # imported standalone (prompts.py fallback, `lessons.py check`)
    import i18n
    from core import home as jvhome      # i18n put tenthlegion/ on sys.path

LESSONS_FILE = "context/LESSONS.md"
ARCHIVE_FILE = "context/LESSONS.archive.md"   # originals of merged entries (not loaded into prompts)
MAX_ACTIVE = 12                               # single "### L<n>" entries standing before a merge is due
ENTRY = re.compile(r"^### L(\d+)\b", re.M)

# Phrases the user uses when Tenth Legion got something wrong (
# skeptical or teasing remarks); a false hit only costs the session one NO_REPLY.
CORRECTION = re.compile(
    i18n.pattern("patterns.lessons.correction"))


def is_correction(text):
    return bool(text) and bool(CORRECTION.search(text))


def stamp(workspace):
    """(mtime, size) of LESSONS.md, None when absent: compared before and after a turn."""
    p = jvhome.user(LESSONS_FILE, workspace)
    try:
        st = p.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


CODE_FIRST = (i18n.t("prompts.lessons.code_first"))

# Requirements roll-up: a correction must come back by itself on the next matter of its kind.
LIBRARY = ("Make the rule retrievable for the next matter of its kind: when its wording names no kind the requirements "
           "library knows (mail, confirm, submit, proof, login, reminder, time, outward, report, probability, payment, "
           "code), add it with `python3 tenthlegion/dispatch/requirements.py add --rule \"…\" --kinds … --keywords … "
           "--source \"L<n> <time>\"`; dispatches and the supervisor then carry it without him repeating it.")

NOTE = (i18n.t("prompts.lessons.note_head") + CODE_FIRST + " " + LIBRARY + " If it is not a "
        "correction, ignore this note.]")

NUDGE = (i18n.t("prompts.lessons.nudge"))


def single_entries(workspace) -> list:
    """The L numbers of the single (not yet merged) entries standing in LESSONS.md."""
    try:
        return [int(n) for n in ENTRY.findall((jvhome.user(LESSONS_FILE, workspace)).read_text(encoding="utf-8"))]
    except OSError:
        return []


def merge_due(workspace) -> bool:
    return len(single_entries(workspace)) > MAX_ACTIVE


MERGE_PROMPT = (
    i18n.t("prompts.lessons.merge"))


if __name__ == "__main__":
    # `lessons.py check [WORKSPACE]`: the heartbeat precheck, exit 0 when a merge is due.
    ws = Path(sys.argv[2] if len(sys.argv) > 2 else Path(__file__).resolve().parents[2])
    if sys.argv[1:2] == ["check"]:
        n = len(single_entries(ws))
        print(f"NEED merge: {n} single entries > {MAX_ACTIVE}" if n > MAX_ACTIVE else f"SKIP {n} single entries")
        sys.exit(0 if n > MAX_ACTIVE else 1)
    if sys.argv[1:2] == ["prompt"]:
        print(MERGE_PROMPT)
        sys.exit(0)
    print("usage: lessons.py check|prompt [WORKSPACE]")
    sys.exit(2)
