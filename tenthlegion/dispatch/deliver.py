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
from core import home as jvhome, localtz  # noqa: E402 the data root; record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)
import jobfiles  # noqa: E402 (an ended job's log may sit gzipped in the archive)

TZ = localtz.STORE
REPORT_EXT = {".pdf", ".md"}
DOC_NAMES = {"claude.md", "readme.md", "agents.md", "memory.md", "skill.md", "lessons.md", "changelog.md", "todo.md",
             # Tenth Legion context files regenerated while a job runs (PREFERENCES.md taken for a report)
             "preferences.md", "recent.md", "mainlines.md", "map.md", "user.md", "soul.md", "identity.md", "tools.md", "heartbeat.md",
             "tech.md"}     # context/TECH.md (techview index) attached to an M0155 verification
JOBS = jvhome.own_state("dispatch")
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}
# Commands and script lines that only look at a file; a name the job meets only in these is someone else's report.
READ_VERBS = {"ls", "cat", "grep", "rg", "find", "head", "tail", "sed", "stat", "wc", "file", "git", "du", "mdls", "shasum",
              "md5", "pdftotext", "pdfinfo", "test", "[", "readlink", "realpath", "mdfind", "awk", "sort", "uniq", "cut", "xxd"}
LOOK_RE = re.compile(r"\bprint\(|\.split\(|\.find\(|\bin str\(|\.count\(|\bgrep\b|\brg\b")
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


def _authored(job):
    """Names of the files JOB itself wrote, from its own tool calls (its stream-json log); None when the log holds no tool
 call to judge by. another job's PDF made during this one, only listed by it, was attached as its report."""
    log = job.get("log") or (JOBS / f"{job['id']}.log" if job.get("id") else None)
    try:
        lines = jobfiles.read_text(log).splitlines() if log else []
    except OSError:
        return None
    writes, shells, seen = [], [], False
    for line in lines:
        if '"tool_use"' not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        for c in (ev.get("message") or {}).get("content") or [] if isinstance(ev, dict) else []:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            seen, inp = True, c.get("input") or {}
            if c.get("name") in WRITE_TOOLS:
                writes.append(json.dumps(inp, ensure_ascii=False))     # the path and any script it writes
            elif isinstance(inp.get("command"), str):
                shells.append(inp["command"])
    if not seen:
        return None
    return writes, shells


def _wrote(path, authored) -> bool:
    """PATH is this job's own: named by a write tool, or met in a shell line that is not only a look (ls / grep / a print)."""
    writes, shells = authored
    stem = Path(path).stem
    if any(stem in w for w in writes):
        return True
    for sh in shells:
        for seg in re.split(r"[;&|\n]+", sh):
            if stem in seg:
                head = (seg.split() or [""])[0].rsplit("/", 1)[-1]
                if head not in READ_VERBS and not LOOK_RE.search(seg):
                    return True
    return False


def _attached(text, path):
    return f"](<{path}>)" in text or (not re.search(r"\s", str(path)) and f"]({path})" in text)


def reports(job, since=None, *, body="") -> list:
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
    authored = _authored(job) if found else None
    if authored is not None:
        out = [p for p in out if _wrote(p, authored)]
    # Concurrent jobs share a project. A timestamp alone cannot identify the owning matter.
    def matter(path):
        parts = path.relative_to(root).parts
        if len(parts) >= 3 and parts[0] == "reports" and re.fullmatch(r"M[0-9]{4,}", parts[1]):
            return parts[1]
        if len(parts) == 2 and parts[0] == "reference":
            match = re.match(r"^(M[0-9]{4,})(?=[-_.])", parts[1])
            return match.group(1) if match else None
        return None

    explicit = {p for p in out if _attached(body or "", p)}
    selected = {matter(p) for p in explicit if matter(p)}
    if selected:
        # Another job may use a session directory instead of a matter ID.
        # Scope before MAX_FILES so its newer files cannot displace the named report.
        out = [p for p in out if p in explicit or matter(p) in selected]
    else:
        mentioned = set(re.findall(r"(?<![A-Za-z0-9])M[0-9]{4,}(?![A-Za-z0-9])", job.get("prompt") or ""))
        if mentioned:
            out = [p for p in out if matter(p) is None or matter(p) in mentioned]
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
    shown = [p for p in files if _attached(text, p)]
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
