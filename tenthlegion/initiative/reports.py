# SPDX-License-Identifier: MIT
"""The Initiative page's "Recent reports": the reports of the latest two days that have any.

A report is a dated.md /.pdf a run left in a topic folder (`<topic>/<YYYY-MM-DD>-<subject>.md`, home.py RULES 1.4),
an.md and a.pdf of the same name being one report. Its day is when the file first appeared, on his wall clock
(the date in a file name is the record clock and can be a day behind). Its one-line conclusion is read from the
report itself (or, for a nightly explore run, from the explore.json the run wrote beside it), never made up.
stage copies the shown files into the web page's media store, so the page opens them with the chat's own file
viewer (PDF in the system viewer, Markdown as text) and the iPhone app's signed links work unchanged.
"""
from __future__ import annotations

import hashlib
import json
import functools
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402 text in the interface language; recognizers take every pack


@functools.lru_cache(maxsize=None)
def _rx(key):
    """The compiled recognizer of KEY over every language pack (packs do not change while running)."""
    return re.compile(i18n.pattern(key))


DAYS = 2
EXT = (".md", ".pdf")
DATED = re.compile(r"\d{4}-\d{2}-\d{2}")
NOT_REPORTS = {"readme.md", "index.md", "fronts.md", "claude.md"}
SKIP_DIRS = {"prototype", "research", "node_modules", "venv", ".venv", "__pycache__", "assets", "data"}
RAW_DIR = re.compile(i18n.pattern("patterns.initiative.reports.raw_dir"), re.I)    # saved pages, screenshots, read-backs: sources, not reports
CONCLUSION_MAX = 180
_pdf_text, _staged = {}, {}


def _born(p: Path) -> float:
    st = p.stat()
    return getattr(st, "st_birthtime", None) or st.st_mtime


def _files(root: Path):
    """Every dated.md /.pdf under a topic folder, outside prototypes, research dumps, assets and hidden folders."""
    for topic in sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")) if root.is_dir() else []:
        stack = [topic]
        while stack:
            d = stack.pop()
            try:
                entries = list(d.iterdir())
            except OSError:
                continue
            for p in entries:
                if p.is_dir():
                    if not p.name.startswith(".") and p.name.lower() not in SKIP_DIRS and not RAW_DIR.search(p.name):
                        stack.append(p)
                elif (p.suffix.lower() in EXT and p.name.lower() not in NOT_REPORTS and DATED.search(p.stem)
                      and not p.name.startswith(".")):
                    yield topic, p


def _clean(s: str) -> str:
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\*\*|__|`|<[^>]+>", "", s)
    s = re.sub('^\\s*(?:[-*+]|\\d+[.\u3001)])\\s+', "", s)
    return " ".join(s.split()).strip()


def _sentence(s: str) -> str:
    """The first sentence of S, capped at CONCLUSION_MAX characters."""
    s = _rx("patterns.initiative.reports.conclusion_label").sub("", _clean(s))
    m = re.search('[\u3002\uff01\uff1f!?](?=\\s|[^\u300d\u201d\u300f\uff09)]|$)', s)
    if m and m.end() >= 8:
        s = s[:m.end()]
    return s if len(s) <= CONCLUSION_MAX else s[:CONCLUSION_MAX - 1].rstrip('\uff0c\u3001\uff1b\uff1a,;: ') + "…"


def _body(text: str) -> list:
    """Lines of a markdown report without a YAML front matter."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, min(len(lines), 40)) if lines[i].strip() == "---"), 0)
        lines = lines[end + 1:]
    return lines


def conclusion(text: str) -> str:
    """The report's own conclusion line: a "Conclusion:" line, else the first line under a Conclusion heading, else its first
 paragraph."""
    lines = [x.rstrip() for x in _body(text)]
    for x in lines[:80]:
        if _rx("patterns.initiative.reports.conclusion_line").match(x):
            return _sentence(x.lstrip("> "))
    for i, x in enumerate(lines[:120]):
        if _rx("patterns.initiative.reports.conclusion_heading").match(x):
            for y in lines[i + 1:i + 12]:
                if y.strip() and not y.lstrip().startswith(("#", "|", "---")):
                    return _sentence(y)
    for x in lines[:60]:
        t = x.strip()
        if t and not t.startswith(("#", "|", "---", "![", "<")) and len(_clean(t)) >= 8:
            return _sentence(t)
    return ""


def title_of(text: str, path: Path) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for x in lines[1:40]:
            m = re.match(r"^title:\s*[\"']?(.+?)[\"']?\s*$", x)
            if m:
                return m.group(1).strip()
            if x.strip() == "---":
                break
    for x in _body(text)[:20]:
        m = re.match(r"^#\s+(.+)$", x)
        if m:
            return _clean(m.group(1))
    return subject_of(path)


def subject_of(path: Path) -> str:
    s = re.sub(r"^\d{4}-\d{2}-\d{2}[-_ ]*", "", path.stem)
    s = re.sub(r"[-_ ]*\d{4}-\d{2}-\d{2}$", "", s)
    return s or path.stem


def _pdf(path: Path) -> str:
    """First two pages of a PDF as text (pdftotext), cached by size and mtime; '' when it cannot be read."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _pdf_text:
        tool = shutil.which("pdftotext") or next((t for t in ("/opt/homebrew/bin/pdftotext", "/usr/local/bin/pdftotext")
                                                  if Path(t).exists()), None)
        out = ""
        if tool:
            try:
                out = subprocess.run([tool, "-l", "2", "-enc", "UTF-8", str(path), "-"], capture_output=True,
                                     text=True, timeout=20).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
        _pdf_text[key] = out
    return _pdf_text[key]


def _topic_name(topic: Path) -> str:
    """The topic README's title, without a leading "<folder>:"."""
    try:
        first = next((x for x in (topic / "README.md").read_text(encoding="utf-8").splitlines() if x.startswith("# ")), "")
    except OSError:
        first = ""
    name = _clean(first[2:]) if first else ""
    if name.startswith(topic.name):
        rest = name[len(topic.name):].strip()
        name = (rest[1:] if rest[:1] in ':\uff1a' else rest[1:-1] if rest[:1] in '\uff08(' and rest[-1:] in '\uff09)' else rest).strip()
    return name or topic.name


def _explore(topic: Path) -> dict:
    try:
        meta = json.loads((topic / "explore.json").read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def scan(root: Path, zone) -> list:
    """Every report in ROOT, newest first: {day, at, topic, topic_name, kind, title, conclusion, files, prototype}."""
    groups = {}
    for topic, p in _files(Path(root)):
        groups.setdefault((topic, p.parent, p.stem), []).append(p)
    out = []
    for (topic, folder, stem), files in groups.items():
        files.sort(key=lambda f: EXT.index(f.suffix.lower()))
        try:
            at = datetime.fromtimestamp(min(_born(f) for f in files), zone)
        except OSError:
            continue
        out.append({"topic": topic, "folder": folder, "stem": stem, "files": files, "at": at})
    out.sort(key=lambda r: r["at"], reverse=True)
    return out


def describe(r, root: Path) -> dict:
    """A scanned report as the page shows it: names, kind, one-line conclusion and the files to open."""
    topic, files = r["topic"], r["files"]
    md = next((f for f in files if f.suffix.lower() == ".md"), None)
    try:
        text = md.read_text(encoding="utf-8", errors="replace") if md else _pdf(files[0])
    except OSError:
        text = ""
    meta = _explore(topic)
    explore = bool(meta) and Path(str(meta.get("report") or "")).stem == r["stem"] and r["folder"] == topic
    line = (_sentence(str(meta.get("conclusion") or "")) if explore else "") or conclusion(text)
    proto = topic / str(meta.get("prototype") or "prototype/") if explore else None
    rel = lambda p: str(p.relative_to(root))
    return {"day": r["at"].date().isoformat(), "at": r["at"].isoformat(timespec="minutes"),
            "kind": "explore" if explore else "research", "kind_label": i18n.t("server.initiative.reports.kind_explore") if explore else i18n.t("server.initiative.reports.kind_research"),
            "topic": topic.name, "topic_name": (str(meta.get("direction") or "").strip() if explore else "") or _topic_name(topic),
            "title": (_topic_name(topic) if explore and not re.search(r"(?m)^#\s", text) else
                      title_of(text, files[0]) if md else subject_of(files[0])), "conclusion": line,
            "files": [{"path": str(f), "rel": rel(f), "name": f.name, "ext": f.suffix.lower().lstrip("."), "size": f.stat().st_size}
                      for f in files],
            "prototype": proto and {"rel": rel(proto).rstrip("/") + "/", "exists": proto.is_dir(),
                                    "run": str(meta.get("run_command") or "")}}


def recent(root, zone, days=DAYS) -> dict:
    """The reports of the latest DAYS local days that have any, newest first, and those days."""
    root = Path(root).expanduser()
    found = scan(root, zone)
    keep = sorted({r["at"].date() for r in found}, reverse=True)[:days]
    shown = [describe(r, root) for r in found if r["at"].date() in keep]
    return {"days": [d.isoformat() for d in keep], "items": shown, "total": len(found),
            "zone": getattr(zone, "key", str(zone))}


def stage(view: dict, media: Path, store_zone) -> dict:
    """Give every shown file a /api/media URL: a content-addressed copy in MEDIA/<record date>/ (made once per file
 version), so the page opens it with the chat's file viewer. A file that cannot be copied keeps no URL."""
    for item in view.get("items") or []:
        for f in item["files"]:
            p = Path(f.pop("path"))
            try:
                st = p.stat()
            except OSError:
                continue
            key = (str(p), st.st_mtime_ns, st.st_size)
            ref = _staged.get(key)
            if not ref or not (media / ref).is_file():
                try:
                    data = p.read_bytes()
                except OSError:
                    continue
                day = datetime.fromtimestamp(st.st_mtime, store_zone).date().isoformat()
                dest = media / day / f"ini-{hashlib.sha1(data).hexdigest()[:12]}{p.suffix.lower()}"
                if not dest.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_suffix(dest.suffix + ".part")
                    tmp.write_bytes(data)
                    tmp.replace(dest)
                ref = f"{day}/{dest.name}"
                _staged[key] = ref
            f["url"] = f"/api/media/{ref}"
    return view
