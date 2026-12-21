# SPDX-License-Identifier: MIT
"""Shared long-term memory across conversations: what changed in the memory files since a chat last heard.

Every Tenth Legion conversation (core/convs.py) loads the same memory files when its Claude session starts (prompts.build). A
session lives on for hours or days, so a preference, lesson or conclusion written meanwhile (by another conversation, a
dispatched agent, the heartbeat) never reached it. scan compares the tracked files with a shared snapshot and appends
the lines added / removed to one journal; note(owner) returns the journal entries after that conversation's mark and
moves the mark, as one block for its next message (core/chat.py ChatWorker.envelope). Incognito rooms never call it.
"""

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import home as jvhome
from . import i18n, localtz
from .config import STATE_DIR, log

TRACKED = ("context/PREFERENCES.md", "context/LESSONS.md", "context/MEMORY.md", "context/USER.md", "context/MAP.md",
           "skills/worklog/state/manual.jsonl")
LABEL = {"context/PREFERENCES.md": i18n.t("prompts.memsync.label_preferences"), "context/LESSONS.md": i18n.t("prompts.memsync.label_lessons"), "context/MEMORY.md": i18n.t("prompts.memsync.label_memory"),
         "context/USER.md": i18n.t("prompts.memsync.label_user"), "context/MAP.md": i18n.t("prompts.memsync.label_map"), "skills/worklog/state/manual.jsonl": i18n.t("prompts.memsync.label_conclusions"),
         "inbox": i18n.t("prompts.memsync.label_inbox")}
JOURNAL_KEEP = 400          # journal entries kept (oldest dropped)
NOTE_LINES = 24             # changed lines put in one note at most; the rest named by file
LINE_MAX = 300


def home():
    return Path(os.environ.get("TENTHLEGION_MEMSYNC_DIR") or STATE_DIR / "memsync")


def stamp():
    return datetime.now(localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S.%f")


@contextmanager
def _locked():
    d = home()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield d
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(p, data):
    fd, tmp = tempfile.mkstemp(dir=Path(p).parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def _lines(path):
    try:
        return [l.rstrip() for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        return None


def _shown(rel, line):
    if rel.endswith(".jsonl"):     # a worklog conclusion: its title and conclusion, not raw JSON
        try:
            r = json.loads(line)
            line = " · ".join(str(r.get(k)) for k in ("title", "conclusion", "path") if r.get(k)) or line
        except ValueError:
            pass
    return line if len(line) <= LINE_MAX else line[:LINE_MAX] + "…"


def _changes(added, removed):
    """Ignore only exact plain/code pairs. Never mask numbers or collapse distinct edits.
 The privacy sweep can rewrite the snapshot between scans. Compare only candidate
 changes, using the already loaded book, without waiting for key access.
 """
    if not added or not removed:
        return added, removed
    # An already swept journal can contain an identical line on both sides.
    a, r = set(added) - set(removed), set(removed) - set(added)
    if not a or not r:
        return [line for line in added if line in a], [line for line in removed if line in r]
    from . import veil
    book = veil.book()
    if book is None:
        return [line for line in added if line in a], [line for line in removed if line in r]
    for lines, other in ((a, r), (r, a)):
        for line in tuple(lines):
            code = book.coded(line)
            if code != line and code in other:
                lines.remove(line)
                other.remove(code)
    return [line for line in added if line in a], [line for line in removed if line in r]


def scan(workspace):
    """Journal what changed in the tracked files since the last scan (any conversation's). Returns new entries."""
    ws, new = Path(workspace), []
    with _locked() as d:
        snap = _read_json(d / "snapshot.json", {})
        first = not snap
        for rel in TRACKED:
            now = _lines(jvhome.user(rel, ws))
            if now is None:
                continue
            was = snap.get(rel)
            snap[rel] = now
            if was is None or first:
                continue    # first sight of a file: it is the baseline, nothing "changed"
            old, cur = set(was), set(now)
            added = [l for l in now if l not in old]
            removed = [l for l in was if l not in cur]
            added, removed = _changes(added, removed)
            if added or removed:
                new.append({"t": stamp(), "file": rel, "added": added, "removed": removed})
        if new or first:
            _write_json(d / "snapshot.json", snap)
        if new:
            journal = _read_json(d / "journal.json", [])
            _write_json(d / "journal.json", (journal + new)[-JOURNAL_KEEP:])
    return new


def add_note(text, kind="inbox"):
    """A runtime note the main conversation was given (core/main.py session_note: what the inbox watch pushed) goes
 into the journal too, so every other conversation hears it with its next message."""
    with _locked() as d:
        journal = _read_json(d / "journal.json", [])
        _write_json(d / "journal.json", (journal + [{"t": stamp(), "file": kind, "added": [text], "removed": []}])[-JOURNAL_KEEP:])


def note(owner, workspace, fresh=False, skip=()):
    """The block for conversation OWNER's next message: memory changes after its mark ('' when none); the mark moves on.
 FRESH: its session was just created (it loaded every file whole), so only the mark is set. SKIP: journal kinds it
 already got another way (the main conversation gets inbox notes directly)."""
    try:
        scan(workspace)
        with _locked() as d:
            seen = _read_json(d / "seen.json", {})
            journal = _read_json(d / "journal.json", [])
            mark = seen.get(owner)
            seen[owner] = journal[-1]["t"] if journal else stamp()
            _write_json(d / "seen.json", seen)
        if fresh or mark is None:
            return ""
        return render([e for e in journal if e["t"] > mark and e["file"] not in skip])
    except Exception:
        log.exception("memsync note failed")
        return ""


def forget(owner):
    """A purged conversation leaves no mark behind."""
    with _locked() as d:
        seen = _read_json(d / "seen.json", {})
        if seen.pop(owner, None) is not None:
            _write_json(d / "seen.json", seen)


def render(entries):
    if not entries:
        return ""
    rows, more = [], set()
    for e in entries:
        lab = LABEL.get(e["file"], e["file"])
        # Also handle old journal entries that a dormant conversation has not read.
        added, removed = _changes(e.get("added") or [], e.get("removed") or [])
        for sign, lines in (("+", added), ("−", removed)):
            for line in lines:
                if len(rows) < NOTE_LINES:
                    rows.append(f"{sign} [{lab}] {_shown(e['file'], line)}")
                else:
                    more.add(e["file"])
    if not rows:
        return ""
    tail = i18n.t("prompts.memsync.more", join=i18n.t('prompts.memsync.list_sep').join(sorted(more))) if more else ""
    return (i18n.t("prompts.memsync.note_head") + "\n".join(rows) + tail + "]")
