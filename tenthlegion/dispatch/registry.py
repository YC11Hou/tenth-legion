#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Project registry: the one routing table that says which project owns what.

One row per project in projects.local.json (git-ignored; template projects.example.json):
name, path, purpose (one short line, no overlap with any other row), routes (keywords), aliases.
Everything that needs to know "where does this go" reads it from here and nowhere else:
dispatch routing (route / project), the project list in the Tenth Legion chat prompt (prompt_rows), the guard hook,
and the web page's table (/api/projects -> rows). sync registers project folders under scan_roots that are
not in the table yet (a new project is registered the next time anyone builds the prompt or dispatches);
check lists rows that break the table's rules; create makes a brand-new project folder and registers it
(step 1 of new work, before dispatching into it); rename renames a project everywhere it is named (folder, this
table with the old name kept as an alias, MAP.md, other projects' documents), queued while anything runs in it.
Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE / "projects.example.json"
REGISTRY = Path(os.environ.get("DISPATCH_REGISTRY", jvhome.registry()))   # tests point this elsewhere
DEFAULT_SCAN_ROOTS = ["~/Projects"]   # route also finds unregistered project folders here (first-run setup sets it)
PURPOSE_MAX = 60           # characters: one line in the table
AUTO_PURPOSE = i18n.t("server.registry.auto_purpose")


class DispatchError(Exception):
    pass


def _raw() -> dict:
    if not REGISTRY.exists():
        raise DispatchError(f"missing {REGISTRY}: copy projects.example.json and fill it in")
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def projects() -> list:
    items = _raw()["projects"]
    for p in items:
        p["path"] = str(Path(p["path"]).expanduser())
    return items


# Ended projects: a row with `archived: true`, a
# closed `status`, or a purpose that says so stays in the table and readable, but is
# never routed to, dispatched into or continued; only his own words reopen it (reopen). An elapsed deadline alone
# or a read-only analysis task is not a closed project.
_CLOSED = re.compile(i18n.heard("patterns.registry.closed"), re.I)
CLOSED_STATUS = {"archived", "closed", "ended", "completed", "retired"}
REOPEN_WORDS = re.compile(i18n.heard("patterns.registry.reopen"), re.I)
REOPEN_NOT = re.compile(i18n.heard("patterns.registry.reopen_not"), re.I)
REOPEN_WINDOW_S = 1800     # his words must be this recent


class Archived(DispatchError):
    """The project is ended: read only, never dispatched into or continued."""


def archived(row) -> bool:
    return (row.get("archived") is True or str(row.get("status") or "").lower() in CLOSED_STATUS or
            bool(_CLOSED.search(row.get("purpose") or "")))


def active_projects() -> list:
    return [p for p in projects() if not archived(p)]


def names_scope(row, title) -> bool:
    """Whether TITLE names ROW: its name or an alias (4+ characters), or a registered phrase (several words, or 4+
 CJK characters); never one short related keyword."""
    names = [row["name"], *row.get("aliases", [])]
    if any(len(n) >= 4 and _mentions(title, n) for n in names):
        return True
    return any(w.casefold() in title.casefold() and (len(w.split()) >= 2 or len(w) >= 4 and not w.isascii())
               for w in row.get("routes", []))


def require_active(row) -> dict:
    if archived(row):
        raise Archived(i18n.t("server.registry.archived", name=row["name"]))
    return row


def check_job(job):
    """Raise Archived when JOB belongs to an ended project, by its project name or alias or by its working folder
 (a job recorded under an older name). A missing or unreadable table blocks nothing."""
    try:
        data = _raw()
    except (DispatchError, OSError, ValueError):
        return
    try:
        row = _row_of(data, str(job.get("project") or ""))
    except DispatchError:
        row = None
    if row:
        require_active(row)
    cwd = job.get("cwd")
    if not cwd:
        return
    real = os.path.realpath(os.path.expanduser(cwd))
    if row and os.path.realpath(os.path.expanduser(row["path"])) == real:
        return
    for other in data.get("projects", []):
        if archived(other) and os.path.realpath(os.path.expanduser(other["path"])) == real:
            require_active(other)


def reopen(name, purpose, said, messages=None) -> dict:
    """Reopen the ended project NAME with a new PURPOSE, only on SAID: his own chat message of the last
 REOPEN_WINDOW_S that names the project and says to reopen it, without a negation. MESSAGES: [(at, role, text)]
 (tests); default the chat log (livecheck)."""
    import time
    purpose, want = " ".join(str(purpose or "").split()), " ".join(str(said or "").split())
    if messages is None:
        import livecheck
        messages = livecheck.messages()
    with _locked():
        data = _raw()
        row = _row_of(data, name)
        if not archived(row):
            raise DispatchError(i18n.t("server.registry.not_archived", name=row["name"]))
        if not purpose or len(purpose) > PURPOSE_MAX or _CLOSED.search(purpose):
            raise DispatchError(f"--purpose is required: one line of at most {PURPOSE_MAX} characters, not a closed one")
        names = [row["name"], *row.get("aliases", [])]
        ok = bool(want) and REOPEN_WORDS.search(want) and not REOPEN_NOT.search(want) and any(_mentions(want, n) for n in names)
        at = next((t for t, role, text in reversed(messages) if role == "user" and want and want in " ".join(str(text).split())
                   and 0 <= time.time() - t <= REOPEN_WINDOW_S), 0) if ok else 0
        if not at or at <= row.get("reopened_at", 0):
            raise DispatchError(i18n.t("server.registry.reopen_unheard", name=row["name"]))
        row.pop("archived", None)
        row.update(status="active", purpose=purpose, reopened_at=at, reopened_said=want[:200])
        _write(data)
        return row


def scan_roots() -> list:
    """Folders whose subdirectories count as projects even when unregistered (registry key `scan_roots`)."""
    env = os.environ.get("DISPATCH_SCAN_ROOTS")
    if env is not None:
        roots = [r for r in env.split(os.pathsep) if r]
    else:
        try:
            roots = _raw().get("scan_roots", DEFAULT_SCAN_ROOTS)
        except (OSError, ValueError, DispatchError):
            roots = DEFAULT_SCAN_ROOTS
    return [Path(r).expanduser() for r in roots]


def _key(s) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _mentions(text, name) -> bool:
    """NAME appears in TEXT ignoring case, spaces, hyphens and underscores ("my project" ~ "my-project")."""
    if name.lower() in text.lower():
        return True
    want = _key(name)
    if len(want) < 3:
        return False
    toks = re.findall(r"[a-z0-9]+", text.lower())
    for i in range(len(toks)):
        joined = ""
        for t in toks[i:]:
            joined += t
            if joined == want:
                return True
            if not want.startswith(joined):
                break
    return False


def unregistered() -> list:
    """Project-like folders (non-hidden, non-empty) under scan_roots that the registry does not list yet."""
    try:
        known = {os.path.realpath(p["path"]) for p in projects()}
    except DispatchError:
        known = set()
    found = []
    for root in scan_roots():
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            if (d.is_dir() and not d.name.startswith(".") and os.path.realpath(d) not in known
                    and any(not c.name.startswith(".") for c in d.iterdir())):
                found.append({"name": d.name, "path": str(d), "purpose": "", "registered": False})
    return found


def _guess_purpose(folder: Path) -> str:
    """First informative line (a heading that is not just the folder's name, or prose) of README.md / CLAUDE.md."""
    skip = ("claudemd", "readme", _key(folder.name), "")
    for doc in ("README.md", "CLAUDE.md"):
        f = folder / doc
        if not f.is_file():
            continue
        with contextlib.suppress(OSError):
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines()[:20]:
                t = line.lstrip("#>").strip()
                if t and _key(t) not in skip and not t.startswith(("This file provides", "|", "```", "<")):
                    return t[:PURPOSE_MAX - 6] + i18n.t("server.registry.auto_short")
    return AUTO_PURPOSE


@contextlib.contextmanager
def _locked():
    with open(str(REGISTRY) + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def sync() -> list:
    """Register every unregistered scan_roots folder (row marked auto=true); return the rows added.
 Never writes the tracked template: personal paths only ever go into the git-ignored local file."""
    if not REGISTRY.exists() or REGISTRY.resolve() == EXAMPLE.resolve():
        return []
    with _locked():
        new = unregistered()
        if not new:
            return []
        data = _raw()
        home = str(Path.home())
        rows = []
        for d in new:
            path = d["path"].replace(home, "~", 1) if d["path"].startswith(home + os.sep) else d["path"]
            rows.append({"name": d["name"], "path": path, "purpose": _guess_purpose(Path(d["path"])),
                         "routes": [], "aliases": [], "auto": True})
        data["projects"] = data.get("projects", []) + rows
        _write(data)
        return rows


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NEW_GITIGNORE = """# Personal data never enters history
config.local.*
.env
*.env
logs/
data/private/
var/
CLAUDE.local.md
.DS_Store
"""


def _write(data: dict):
    tmp = REGISTRY.with_name(REGISTRY.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, REGISTRY)


def create(name, purpose, routes=(), aliases=()) -> dict:
    """Step 1 of starting new work (step 2 is dispatch.py run): make the project folder under the first scan root,
 git init it with a privacy.gitignore and a one-line README, and register a full row. Never dispatches."""
    name, purpose = name.strip(), " ".join(purpose.split())
    routes, aliases = [r.strip() for r in routes if r.strip()], [a.strip() for a in aliases if a.strip()]
    if not NAME_RE.match(name):
        raise DispatchError(f"bad project name {name!r}: letters, digits, . _ - only (it becomes the folder name)")
    if not purpose or len(purpose) > PURPOSE_MAX:
        raise DispatchError(f"--purpose is required: one line of at most {PURPOSE_MAX} characters")
    if not REGISTRY.exists() or REGISTRY.resolve() == EXAMPLE.resolve():
        raise DispatchError(f"missing {REGISTRY}: copy projects.example.json and fill it in")
    roots = scan_roots()
    if not roots:
        raise DispatchError("no scan_roots: nowhere to create a project folder")
    folder = roots[0] / name
    with _locked():
        data = _raw()
        owner = {}
        for p in data.get("projects", []):
            for w in [p["name"]] + p.get("aliases", []) + p.get("routes", []):
                owner.setdefault(w.strip().lower(), p["name"])
            if os.path.realpath(Path(p["path"]).expanduser()) == os.path.realpath(folder):
                raise DispatchError(f"{folder} is already registered as {p['name']}; dispatch there with `run`")
        taken = [f"{w!r} (belongs to {owner[w.lower()]})" for w in [name] + aliases + routes if w.lower() in owner]
        if taken:
            raise DispatchError("already used by another project: " + ", ".join(taken))
        if folder.exists() and any(c.name != ".git" for c in folder.iterdir()):
            raise DispatchError(f"{folder} already exists and is not empty; register it instead of creating it")
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)
        (folder / ".gitignore").write_text(NEW_GITIGNORE, encoding="utf-8")
        (folder / "README.md").write_text(f"# {name}\n\n{purpose}\n", encoding="utf-8")
        home = str(Path.home())
        path = str(folder).replace(home, "~", 1) if str(folder).startswith(home + os.sep) else str(folder)
        row = {"name": name, "path": path, "purpose": purpose, "routes": routes, "aliases": aliases}
        data["projects"] = data.get("projects", []) + [row]
        _write(data)
    return {**row, "path": str(folder)}


def project(name) -> dict:
    """The row NAME (or an alias) refers to; a matching unregistered folder is registered first."""
    key = name.strip().lower()

    def find():
        return [p for p in projects() if p["name"].lower() == key or key in [a.lower() for a in p.get("aliases", [])]]
    hit = find()
    if not hit and any(_key(d["name"]) == _key(name) for d in unregistered()):
        sync()
        hit = [p for p in projects() if _key(p["name"]) == _key(name)]
    if not hit:
        raise DispatchError(f"unknown project {name!r}; known: {', '.join(p['name'] for p in projects())}")
    if not Path(hit[0]["path"]).is_dir():
        raise DispatchError(f"project folder missing: {hit[0]['path']}")
    return hit[0]


def route(text) -> list:
    """Projects whose name, alias or route keyword appears in TEXT, best match first; unregistered folders under
 scan_roots whose name appears come last, marked registered=False."""
    scored = []
    for p in active_projects():
        names = [p["name"]] + p.get("aliases", [])
        score = sum(len(w) for w in names if w and _mentions(text, w))
        score += sum(len(w) for w in p.get("routes", []) if w and w.lower() in text.lower())
        if score:
            scored.append((score, p))
    hits = [p for _, p in sorted(scored, key=lambda x: -x[0])]
    loose = [d for d in unregistered() if _mentions(text, d["name"])]
    return hits + sorted(loose, key=lambda d: -len(d["name"]))


def check() -> list:
    """Rows that break the table's rules: missing / multi-line / over-long purpose, a name, alias or route keyword
 owned by two projects, a missing or shared folder, an unregistered scan_roots folder. Empty = healthy."""
    problems, owner, paths = [], {}, {}
    items = projects()
    for p in items:
        n = p.get("name", "")
        purpose = p.get("purpose", "")
        if not purpose or purpose == AUTO_PURPOSE:
            problems.append(i18n.t("server.registry.bad.no_purpose", name=n))
        elif "\n" in purpose or len(purpose) > PURPOSE_MAX:
            problems.append(i18n.t("server.registry.bad.long_purpose", name=n, n=PURPOSE_MAX))
        if not Path(p["path"]).is_dir():
            problems.append(i18n.t("server.registry.bad.no_folder", name=n, path=p["path"]))
        real = os.path.realpath(p["path"])
        if real in paths:
            problems.append(i18n.t("server.registry.bad.same_folder", name=n, other=paths[real]))
        paths.setdefault(real, n)
        for kind, words in (("name", [n] + p.get("aliases", [])), ("route", p.get("routes", []))):
            for w in words:
                k = w.strip().lower()
                if k and owner.setdefault(k, n) != n:
                    problems.append(i18n.t(f"server.registry.bad.two_{kind}s", name=n, word=repr(w), other=owner[k]))
    problems += [i18n.t("server.registry.bad.unregistered", name=d["name"], path=d["path"]) for d in unregistered()]
    return problems


def prompt_rows(title="", items=None) -> str:
    """The table as Tenth Legion reads it in its system prompt: one line per open project (those TITLE names first, so a cut
 keeps them), then one line naming the archived ones (read only, never dispatched). ITEMS: rows to list instead."""
    closed = []
    try:
        if items is None:
            every = projects()
            items, closed = [p for p in every if not archived(p)], [p["name"] for p in every if archived(p)]
        if title:
            items = sorted(items, key=lambda row: not names_scope(row, title))
    except DispatchError:
        return ""
    lines = []
    for p in items:
        words = p.get("aliases", []) + p.get("routes", [])
        lines.append(f"- {p['name']} — {p['purpose']}" + (i18n.t("server.registry.words", join=i18n.t("server.registry.join").join(words)) if words else ""))
    if closed:
        lines.append(i18n.t("server.registry.closed_line", names=i18n.t("server.registry.join").join(closed)))
    return "\n".join(lines)


def rows() -> dict:
    """The table for the web page: rows with ~-relative paths, plus check problems."""
    home = str(Path.home())
    out = []
    try:
        items = projects()
    except (DispatchError, OSError, ValueError) as e:
        return {"projects": [], "problems": [str(e)]}
    for p in items:
        path = p["path"]
        out.append({"name": p["name"], "path": "~" + path[len(home):] if path.startswith(home + os.sep) else path,
                    "purpose": p.get("purpose", ""), "routes": p.get("routes", []),
                    "aliases": p.get("aliases", []), "auto": bool(p.get("auto")), "archived": archived(p)})
    return {"projects": out, "problems": check()}


# ---------------------------------------------------------------- rename

DOC_EXT = {".md", ".markdown", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".py", ".sh", ".zsh", ".js", ".ts",
           ".swift"}
DOC_SKIP = {"node_modules", "venv", "__pycache__", "state", "logs", "var", "archive", "worktrees"}
DOC_MAX = 2 << 20
WORKSPACE = HERE.parents[1]   # the dispatcher's own repo: its records are history, never rewritten by a rename
FORMER_WORDS = tuple(i18n.pattern("patterns.registry.former").split("|"))   # a line naming the old name on purpose
IDLE_CMDS = {"caffeinate", "sleep"}   # processes that never touch the folder's files: they do not hold a rename back


def _live_registry() -> bool:
    """True for the real local table; a test's table (DISPATCH_REGISTRY) never reaches real MAP / docs / sessions."""
    return "DISPATCH_REGISTRY" not in os.environ


def _tilde(path) -> str:
    home, path = str(Path.home()), str(path)
    return path.replace(home, "~", 1) if path.startswith(home + os.sep) else path


def _token(old) -> re.Pattern:
    """OLD as a whole name: not part of a longer name (foo-research-x, a-foo-research), a trailing full stop allowed."""
    return re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(old) + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])")


def _path_token(old) -> re.Pattern:
    """OLD as a folder in a path: `.../OLD`, `OLD/...`; a bare name (a session or browser instance name, a mention in
 a record) is not a path and stays."""
    o = re.escape(old)
    return re.compile(r"(?<=/)" + o + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])|(?<![A-Za-z0-9_.-])" + o + r"(?=/)")


def _swap(text, old, new, path_only=False):
    """TEXT with every reference to project OLD (only path segments when PATH_ONLY, else also the bare name) renamed
 NEW; a match inside a URL or on a line naming the former name on purpose is left alone. Returns (text, count)."""
    pat = _path_token(old) if path_only else _token(old)
    out, last, n = [], 0, 0
    for m in pat.finditer(text):
        a = m.start()
        lo = max(text.rfind(c, 0, a) for c in " \t\n(<\"'`|")
        line = text[text.rfind("\n", 0, a) + 1:(text.find("\n", a) + 1 or len(text) + 1) - 1]
        if "://" in text[lo + 1:a] or any(w in line for w in FORMER_WORDS):
            continue
        out += [text[last:a], new]
        last, n = a + len(old), n + 1
    return "".join(out + [text[last:]]), n


def doc_roots() -> list:
    env = os.environ.get("DISPATCH_DOC_ROOTS")
    if env is not None:
        return [Path(r).expanduser() for r in env.split(os.pathsep) if r]
    try:
        roots = _raw().get("doc_roots")
    except (OSError, ValueError, DispatchError):
        roots = None
    return [Path(r).expanduser() for r in roots] if roots else (scan_roots() if _live_registry() else [])


def _doc_files(roots):
    skip_root = os.path.realpath(WORKSPACE)
    for root in roots:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in DOC_SKIP
                       and os.path.realpath(os.path.join(d, x)) != skip_root]
            for f in files:
                p = Path(d) / f
                if p.suffix.lower() in DOC_EXT and not p.is_symlink():
                    yield p


def references(old, new, roots=None, apply=False) -> list:
    """Documents under doc_roots that refer to project OLD: [{file, n, lines, names}]. A path reference (n, lines) is
 rewritten to NEW with APPLY (atomic write, nothing else in the file changes); a bare mention of the name is only
 listed (names: line numbers), since the old name stays an alias and records keep their wording."""
    hits = []
    for p in _doc_files(doc_roots() if roots is None else roots):
        try:
            if p.stat().st_size > DOC_MAX:
                continue
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if old not in text:
            continue
        fixed, n = _swap(text, old, new, path_only=True)
        tok = _token(old)
        names = [i + 1 for i, line in enumerate(fixed.splitlines()) if tok.search(line)]
        if not n and not names:
            continue
        lines = [i + 1 for i, (a, b) in enumerate(zip(text.splitlines(), fixed.splitlines())) if a != b]
        hits.append({"file": str(p), "n": n, "lines": lines, "names": names})
        if apply and n:
            tmp = p.with_name(p.name + ".rename-tmp")
            tmp.write_text(fixed, encoding="utf-8")
            os.replace(tmp, p)
    return hits


def map_file():
    env = os.environ.get("DISPATCH_MAP")
    if env:
        return Path(env)
    return jvhome.context("MAP.md") if _live_registry() else None


def _fix_map(old, new, purpose) -> list:
    """context/MAP.md: references renamed; the project's own row (first cell `old`) also gets its purpose from the table
 and the former name. Returns the changed line numbers."""
    f = map_file()
    if not f or not f.is_file():
        return []
    text = f.read_text(encoding="utf-8")
    lines, changed = text.split("\n"), []
    for i, line in enumerate(lines):
        cells = line.split("|")
        if len(cells) >= 4 and cells[1].strip() == f"`{old}`":
            cells[1], cells[2] = f" `{new}` ", i18n.t("server.registry.map_former", purpose=purpose, old=old)
            fixed = "|".join(cells)
        else:
            fixed = _swap(line, old, new)[0]
        if fixed != line:
            lines[i], changed = fixed, changed + [i + 1]
    if changed:
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp, f)
    return changed


def _sessions_dir():
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects"
    return Path.home() / ".claude" / "projects" if _live_registry() else None


def _carry_sessions(src, dst) -> int:
    """Claude Code keys sessions by folder: copy the old folder's store to the new one so `--resume` of an earlier job's
 session works from the new path; the old store stays for the web replay of old job records."""
    base = _sessions_dir()
    if base is None:
        return 0
    a, b = (base / re.sub(r"[^A-Za-z0-9]", "-", str(x)) for x in (src, dst))
    if not a.is_dir():
        return 0
    import shutil
    shutil.copytree(a, b, dirs_exist_ok=True)
    return sum(1 for _ in a.glob("*.jsonl"))


def _row_of(data, name) -> dict:
    key = name.strip().lower()
    for p in data.get("projects", []):
        if p["name"].lower() == key or key in [a.lower() for a in p.get("aliases", [])]:
            return p
    raise DispatchError(f"unknown project {name!r}")


def _cwd_users(folder) -> list:
    """Processes whose working directory is FOLDER or inside it (a shell, an agent not started by dispatch)."""
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpcn"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    real, users, cur = os.path.realpath(folder), [], {}
    for line in out.splitlines():
        k, v = line[:1], line[1:]
        if k == "p":
            cur = {"pid": v}
        elif k == "c":
            cur["cmd"] = v
        elif k == "n" and (v == real or v.startswith(real + os.sep)) and cur.get("pid") != str(os.getpid()) \
                and cur.get("cmd") not in IDLE_CMDS:
            users.append(f"{cur.get('cmd', '?')}({cur.get('pid')})")
    return users


def queued_renames() -> list:
    try:
        return list(_raw().get("renames") or [])
    except (OSError, ValueError, DispatchError):
        return []


def rename(old, new, busy=None, log_dir=None, now="") -> dict:
    """Rename project OLD to NEW everywhere it is named: folder (same parent), table row (old name kept as an alias,
 old path in former_paths), other rows' purposes, context/MAP.md, path references in the documents under
 doc_roots (listed and rewritten; bare mentions only listed; job records, worklog and the dispatcher's own
 history never). BUSY(row) -> a reason the folder is in use (live jobs; processes inside it are checked here too):
 then the rename is queued in the table (`renames`) and rename_due carries it out once nothing uses the folder.
 Returns {state: done|queued,...}."""
    old, new = old.strip(), new.strip()
    if not NAME_RE.match(new):
        raise DispatchError(f"bad project name {new!r}: letters, digits, . _ - only (it becomes the folder name)")
    with _locked():
        data = _raw()
        row = _row_of(data, old)
        if row["name"] == new:
            raise DispatchError(f"{old!r} is already called {new}")
        for p in data["projects"]:
            words = [p["name"]] + p.get("aliases", []) + p.get("routes", [])
            if p is not row and new.lower() in [w.strip().lower() for w in words]:
                raise DispatchError(f"{new!r} already belongs to {p['name']}")
        src = Path(row["path"]).expanduser()
        dst = src.parent / new
        if dst.exists():
            raise DispatchError(f"{dst} already exists")
        if not src.is_dir():
            raise DispatchError(f"project folder missing: {src}")
        why = (busy(row) if busy else "") or "; ".join(_cwd_users(src)[:6])
        if why:
            queue = [q for q in data.get("renames") or [] if q["from"] != row["name"]]
            first = next((q["queued"] for q in data.get("renames") or [] if q["from"] == row["name"] and q["to"] == new), now)
            entry = {"from": row["name"], "to": new, "queued": first, "why": why}
            if queue + [entry] != (data.get("renames") or []):
                data["renames"] = queue + [entry]
                _write(data)
            return dict(entry, state="queued", path=str(src), new_path=str(dst))
        out = _apply(data, row, new, src, dst, now)
    return _finish(out, row.get("purpose", ""), log_dir)


def rename_due(busy=None, log_dir=None, now="") -> list:
    """Carry out every queued rename whose project no longer has anything running in it; the rest stay queued with the
 latest reason. Returns the results of the ones done (and a failed one as {state: failed, error})."""
    done = []
    for q in queued_renames():
        try:
            r = rename(q["from"], q["to"], busy, log_dir, now)
        except DispatchError as e:
            with _locked():
                data = _raw()
                data["renames"] = [x for x in data.get("renames") or [] if x["from"] != q["from"]]
                _write(data)
            done.append(dict(q, state="failed", error=str(e)))
            continue
        if r["state"] == "done":
            done.append(r)
    return done


def cancel_rename(name) -> dict:
    with _locked():
        data = _raw()
        hit = [q for q in data.get("renames") or [] if q["from"].lower() == name.strip().lower()]
        if not hit:
            raise DispatchError(f"no queued rename for {name!r}")
        data["renames"] = [q for q in data["renames"] if q not in hit]
        _write(data)
    return hit[0]


def _apply(data, row, new, src, dst, now) -> dict:
    """The rename itself, under the table lock: folder first (nothing else changes if that fails), then the table."""
    old = row["name"]
    try:
        os.rename(src, dst)
    except OSError as e:
        raise DispatchError(f"could not move {src} to {dst}: {e}")
    if (dst / ".git").exists():
        subprocess.run(["git", "-C", str(dst), "worktree", "repair"], capture_output=True)
    sessions = _carry_sessions(src, dst)
    row["aliases"] = [old] + [a for a in row.get("aliases", []) if a.lower() not in (old.lower(), new.lower())]
    row["former_paths"] = [_tilde(src)] + [x for x in row.get("former_paths", []) if x != _tilde(src)]
    row["name"], row["path"] = new, _tilde(dst)
    row["renamed"] = row.get("renamed", []) + [{"from": old, "to": new, "at": now}]
    purposes = []
    for p in data["projects"]:
        fixed, n = _swap(p.get("purpose", ""), old, new)
        if n:
            p["purpose"] = fixed
            purposes.append(p["name"])
    data["renames"] = [q for q in data.get("renames") or [] if q["from"] != old]
    _write(data)
    return {"state": "done", "from": old, "to": new, "path": str(dst), "former_path": str(src), "at": now,
            "purposes": purposes, "sessions": sessions}


def _finish(out, purpose, log_dir) -> dict:
    """After the table is written and its lock released: MAP.md, documents, and the record of what changed."""
    old, new = out["from"], out["to"]
    out["map_lines"] = _fix_map(old, new, purpose)
    out["docs"] = references(old, new, apply=True)
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        f = Path(log_dir) / f"{(out['at'] or 'rename')[:10]}-{old}-to-{new}.json"
        f.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        out["log"] = str(f)
    return out


def names_of(word) -> list:
    """Every name a renamed project went by when WORD is one of them, else [WORD]: lookups by an old name find the
 renamed project's records and the other way round (projects never renamed are left as they are)."""
    try:
        row = _row_of(_raw(), word)
    except (OSError, ValueError, DispatchError):
        return [word]
    if not row.get("renamed"):
        return [word]
    return list(dict.fromkeys([row["name"]] + [n for r in row["renamed"] for n in (r["from"], r["to"])]))


def moves() -> list:
    """(former folder, current folder) of every renamed project, absolute paths."""
    try:
        items = _raw().get("projects", [])
    except (OSError, ValueError, DispatchError):
        return []
    return [(str(Path(f).expanduser()), str(Path(p["path"]).expanduser())) for p in items for f in p.get("former_paths", [])]


def current_path(path, moved=None) -> str:
    """PATH moved along with a renamed project (under one of its former_paths) to where it is now; else unchanged.
 MOVED: moves, passed in when mapping many paths."""
    for old, new in moves() if moved is None else moved:
        if path == old or path.startswith(old + os.sep):
            return new + path[len(old):]
    return path
