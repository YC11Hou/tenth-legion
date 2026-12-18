# SPDX-License-Identifier: MIT
"""Report delivery: a job that wrote a report hands the report itself back to chat, never a pointer to it.

a research job wrote its PDF and gave the real summary, then a wait timer it
had set fired one more turn whose whole text was "this notice is just the timer going off ... the report above is the final result". The relay
took only that last turn: the chat got the pointer, the PDF never arrived, and the user asked. Now:

1. reports: the report files this job produced in its project (a.pdf written since the job started, a.md created
 since then; project docs such as CLAUDE.md / README.md, hidden, test and state folders are not reports).
2. substantive: when the final message is only a timer / wrap-up note pointing above, the relay takes the job's last
 substantive message from its stream-json log instead.
3. attach: the report files become `![name](<path>)` lines that core/rich.py sends as real attachments.
4. lacking: what supervise.py sends back for (a report exists but the text to relay carries no conclusion, or the
 file is too big to attach).
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE
REPORT_EXT = {".pdf", ".md"}
DOC_NAMES = {"claude.md", "readme.md", "agents.md", "memory.md", "skill.md", "lessons.md", "changelog.md", "todo.md",
             # Tenth Legion context files regenerated while a job runs (PREFERENCES.md taken for a report)
             "preferences.md", "recent.md", "mainlines.md", "map.md", "user.md", "soul.md", "identity.md", "tools.md", "heartbeat.md"}
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages", "state", "var", "logs", "tests", "archive"}
MAX_FILES = 3
MAX_BYTES = 20 * 1024 * 1024        # core/rich.py's cap on one attachment
WALK_LIMIT = 20000                  # directory entries scanned per project, so a data-heavy project never stalls a verdict
SUBSTANCE = 200                     # a message shorter than this is narration, not a report
STUB_MAX = 600
# A turn that only says the report is above (e.g. a timer turn) or that nothing changed.
STUB_RE = re.compile(i18n.pattern("patterns.deliver.stub"), re.I)


def _since(job) -> float:
    """Epoch seconds the job started; 0 if none."""
    for key in ("started", "created"):
        try:
            return datetime.strptime(job[key][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=TZ).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
    return 0.0


def _older(path, t0) -> bool:
    """PATH was committed before T0: a merge only rewrote the file, so its fresh birth time says nothing (2026-12-16)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        r = subprocess.run(["git", "log", "--diff-filter=A", "--format=%ct", "--", f":(literal){path.name}"], cwd=path.parent, env=env,
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    added = [int(x) for x in r.stdout.split() if x.isdigit()]
    return bool(added) and min(added) < t0


def reports(job, since=None) -> list:
    """Report files JOB produced in its project folder, newest first: a.pdf written or a.md created at or after it
 started; a.md beside a same-named.pdf is left out (the PDF is the report)."""
    root = Path(job.get("cwd") or "")
    t0 = _since(job) if since is None else since
    if not t0 or not root.is_dir():
        return []
    found, seen = [], 0
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS]
        seen += len(dirs) + len(files)
        for name in files:
            p = Path(top) / name
            ext = p.suffix.lower()
            if ext not in REPORT_EXT or name.lower() in DOC_NAMES or name.startswith("."):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            born = getattr(st, "st_birthtime", st.st_mtime)
            if (st.st_mtime if ext == ".pdf" else born) >= t0 - 1:
                found.append((st.st_mtime, p))
        if seen > WALK_LIMIT:
            break
    pdfs = {p.with_suffix("") for _, p in found if p.suffix.lower() == ".pdf"}
    out = [p for _, p in sorted(found, reverse=True) if not (p.suffix.lower() == ".md" and p.with_suffix("") in pdfs)]
    kept = []
    for p in out:
        if len(kept) == MAX_FILES:
            break
        if p.suffix.lower() == ".pdf" or not _older(p, t0):
            kept.append(p)
    return kept


def is_stub(text) -> bool:
    """A final message that carries no report of its own: empty, or a short timer / 'see above' note."""
    t = (text or "").strip()
    return not t or (len(t) <= STUB_MAX and bool(STUB_RE.search(t)))


def texts(log) -> list:
    """The main agent's text blocks in order, from the job's stream-json log (subagents left out)."""
    out = []
    try:
        lines = Path(log).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return out
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "assistant" or ev.get("parent_tool_use_id") or ev.get("isSidechain"):
            continue
        for c in (ev.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text" and (c.get("text") or "").strip():
                out.append(c["text"])
    return out


def substantive(final_text, log) -> str:
    """The message to relay: FINAL_TEXT itself unless it is a stub, else the job's last substantive message."""
    if not is_stub(final_text):
        return final_text or ""
    for t in reversed(texts(log)):
        if not is_stub(t) and len(t.strip()) >= SUBSTANCE:
            return t
    return final_text or ""


def attach(text, files) -> str:
    """`![name](<path>)` lines (core/rich.py sends each as a file) for FILES the text does not already attach."""
    text = text or ""
    shown = [p for p in files if f"](<{p}>)" in text or (not re.search(r"\s", str(p)) and f"]({p})" in text)]
    lines = [f"![{p.name}](<{p}>)" for p in files if p not in shown]   # a bare path with spaces never renders
    return (i18n.t("server.deliver.attach") + "\n".join(lines)) if lines else ""


def lacking(body, files) -> list:
    """What a report job still owes before its relay can go out (Chinese, for the supervisor's `missing`)."""
    if not files:
        return []
    out = []
    if is_stub(body) or len((body or "").strip()) < SUBSTANCE:
        out.append(i18n.t("prompts.deliver.no_conclusion", name=files[0].name, files=files[0]))
    big = [p for p in files if _size(p) > MAX_BYTES]
    if big:
        out.append(i18n.t("prompts.deliver.too_big", name=big[0].name))
    return out


def _size(p) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0
