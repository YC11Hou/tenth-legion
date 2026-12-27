# SPDX-License-Identifier: MIT
"""Periodic GitHub push: since a patch
script truncated an uncommitted file to 0 bytes, every so often the service backs the code up to GitHub.

One round, for tenthlegion-workspace first, then every git repo under the projects root whose `origin` is a GitHub repo
owned by the logged-in `gh` account (a repo without a remote is only listed, never created):
1. branches: each local branch tracking an origin branch and strictly ahead of it (fast-forward only) is pushed as
 committed; nothing is ever committed for anyone, the repo's own pre-push hook (tests) runs as usual;
2. snapshot: in a PRIVATE repo, uncommitted work (tracked edits, deletions, untracked non-ignored files) is written
 with a temporary index (a copy of the real one) into a commit on top of HEAD and force-pushed to
 `wip-backup/<machine>/<date>` with --no-verify (half-done work, tests would only fail); the working tree, the real
 index and every local ref stay untouched; large or image files stay out of it;
3. privacy: everything a push would add to the remote (each commit's added lines in remote..local, file paths,
 commit author / committer emails) is scanned first; a hit means that ref is not pushed (a snapshot also waits
 for its branch, since it carries the branch's commits). Patterns: dev/tools/secrets-check.sh (generic) and the
 git-ignored dev/tools/secrets-local.txt (personal), plus private paths and credentials. A public repo passes the
 public gate instead (publicgate.py: whole files, pictures, people, every commit);
4. the owner's website (<project>/*.github.io, a repo of its own one level down) goes through dev/public/website.py publish: its
 checks count video frames, which only a launchd job of the interactive class passes; same rule, fast-forward only;
5. after the repos: publicgate.watch looks at what is online, then the public mirror is brought up to date when due
. Between rounds, every LOOK_MIN, its `check` compares the pictures online with the newest set.
The service thread (`AutoPush`) only decides when: every `every_min` (default 120) and only while the governor says
the Mac has room; the round itself is a detached, niced, utility-QoS process (`python3 -m tenthlegion.core.autopush round`),
so the event loop and the chat never wait on git or tests. Each round appends one record to
state/autopush/rounds.jsonl; a push failure or privacy hit is told in chat once per repo / ref / head.
"""
import argparse
import contextlib
import ctypes
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from . import batchguard, i18n
from .config import STATE_DIR, WORKSPACE, log, read_json, write_json

HOME = STATE_DIR / "autopush"
SITE_TOOL = WORKSPACE / "dev" / "public" / "website.py"
# Kept checkouts of the repos whose pre-push hook runs tests: outside every folder an editor or agent watches
WORK = Path(os.environ.get("TENTHLEGION_PUSH_WORK") or Path.home() / "Library/Caches/tenthlegion-push")
STATE_FILE = HOME / "state.json"
ROUNDS = HOME / "rounds.jsonl"
CHECK_SH = WORKSPACE / "dev" / "tools" / "secrets-check.sh"
LOCAL_PATTERNS = WORKSPACE / "dev" / "tools" / "secrets-local.txt"
DEFAULTS = {"enabled": True, "every_min": 120, "machine": "mac", "root": None, "exclude": [], "allow_personal": [],
            "push_timeout": 10800, "clean_skip": [".claude", "__pycache__", "tests/private/logs", "tests/private/design",
                                                   "tests/private/~tmp"], "gate_keep": ["tests/private/deps"], "public_mirrors": [], "public_sync": True,
            "snapshot_max_mb": 5, "retry_min": 20}
NICE = 15
LOOK_WAIT_S = 60                      # a look is light, its heavy steps ask for room themselves: longer than this only an episode holds it (12/23: 17 min)
LOOK_MIN, LOOK_MAX_H = 10, 6          # how often the pictures on show are compared with the newest set; a look older than this is a reused pid
# Paths that never leave this Mac, whatever the repo (local config, state, sessions, keys, private data).
PRIVATE_PATHS = ("*config.local.*", "*projects.local.*", ".env", "*/.env", "*.session", "*.session-journal",
                 "*cookies*.json", "*credentials*.json", "*token*.json", "*.pem", "*.p12", "*.p8", "*.key", "id_rsa*",
                 "tenthlegion/state/*", "*/state/*.json", "tests/private/*", "data/private/*", "*secrets-local.txt",
                 "context/PREFERENCES.md", "context/MAP.md", "context/LESSONS.md", "context/RECENT.md",
                 "context/MAINLINES.md")
# Names the list above takes for a secret, by exact path (2026-12-16: interface texts about token use held every push).
# Only the name is let through: their content is scanned line by line like any other file's.
NOT_PRIVATE = frozenset(f"tenthlegion/web/static/i18n/{c}/server.tokens.json" for c in ("en", "zh-CN"))
CREDENTIALS = (r"sk-ant-[A-Za-z0-9_-]{8}", r"ghp_[A-Za-z0-9]{20}", r"github_pat_[A-Za-z0-9_]{20}", r"xox[bp]-[0-9A-Za-z]",
               r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"[0-9]{8,10}:[A-Za-z0-9_-]{35}",
               r"[MN][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}")
IMAGES = ("*.png", "*.jpg", "*.jpeg", "*.heic", "*.gif", "*.webp", "*.pdf", "*.mov", "*.mp4", "*.m4a", "*.wav")
SCAN_SKIP = ("dev/tools/secrets-check.sh", "dev/tools/secrets-local.example.txt", "tenthlegion/core/autopush.py")


def private_path(path) -> bool:
    return path not in NOT_PRIVATE and any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(Path(path).name, g) for g in PRIVATE_PATHS)


# ---------------------------------------------------------------- git helpers

def git(repo, *args, env=None, timeout=300, check=False):
    """Run git in REPO; stdout (str). GIT_* variables of a calling hook never leak in; optional locks off, so a
 read never rewrites the real index."""
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", **(env or {}))
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=e, timeout=timeout,
                       errors="replace")
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])}: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout if not check else p.stdout


def git_rc(repo, *args, env=None, timeout=300):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", **(env or {}))
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=e, timeout=timeout,
                       errors="replace")
    return p.returncode, (p.stdout + p.stderr).strip()


def slug(url) -> str:
    """'owner/name' of a GitHub remote URL, '' for anything else."""
    m = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/(.+?)(?:\.git)?/?$", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def gh_json(*args, timeout=30):
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def account(state) -> str:
    """The gh login (cached a day)."""
    c = state.get("account") or {}
    if c.get("login") and time.time() - c.get("at", 0) < 86400:
        return c["login"]
    d = gh_json("api", "user")
    if d and d.get("login"):
        state["account"] = {"login": d["login"], "at": time.time()}
        return d["login"]
    return c.get("login", "")


def visibility(state, repo_slug):
    """'private' / 'public' of a GitHub repo (cached a day), None when unknown (then treated as public: stricter)."""
    cache = state.setdefault("visibility", {})
    c = cache.get(repo_slug) or {}
    if c.get("v") and time.time() - c.get("at", 0) < 86400:
        return c["v"]
    try:
        p = subprocess.run(["gh", "api", f"repos/{repo_slug}"], capture_output=True, text=True, timeout=30)
        d = json.loads(p.stdout) if p.returncode == 0 else None
        if p.returncode and "Not Found" in (p.stdout + p.stderr):
            return "missing"
    except (OSError, subprocess.SubprocessError, ValueError):
        d = None
    if d and "private" in d:
        v = "private" if d["private"] else "public"
        cache[repo_slug] = {"v": v, "at": time.time()}
        return v
    return c.get("v")


# ---------------------------------------------------------------- which repos

def discover(conf, state):
    """(covered, uncovered): covered = [{name, path, slug}] with tenthlegion-workspace first, the website ("site": True) last;
 uncovered = [{name, why}]."""
    root = Path(conf.get("root") or WORKSPACE.parent)
    me = account(state)
    covered, uncovered = [], []
    dirs = [WORKSPACE] + sorted((p for p in root.iterdir() if p.is_dir() and p.resolve() != WORKSPACE.resolve()
                                 and not p.name.startswith(".")), key=lambda p: p.name.lower())
    site = next((p for p in sorted(root.glob("*/*.github.io")) if (p / ".git").exists()), None) if SITE_TOOL.is_file() else None
    dirs += [site] if site else []
    for d in dirs:
        if d.name in (conf.get("exclude") or []):
            uncovered.append({"name": d.name, "why": i18n.t("server.autopush.excluded")})
            continue
        if not (d / ".git").exists():
            continue
        url = git(d, "remote", "get-url", "origin").strip()
        s = slug(url)
        if not url:
            uncovered.append({"name": d.name, "why": i18n.t("server.autopush.no_remote")})
        elif not s:
            uncovered.append({"name": d.name, "why": i18n.t("server.autopush.not_github")})
        elif me and s.split("/")[0].lower() != me.lower():
            uncovered.append({"name": d.name, "why": i18n.t("server.autopush.foreign_owner", v1=s.split('/')[0])})
        elif visibility(state, s) == "missing":
            uncovered.append({"name": d.name, "why": i18n.t("server.autopush.remote_gone", s=s)})
        else:
            covered.append({"name": d.name, "path": str(d), "slug": s, **({"site": True} if d == site else {})})
    return covered, uncovered


# ---------------------------------------------------------------- privacy scan

def generic_patterns():
    """The generic patterns of dev/tools/secrets-check.sh (its PATTERNS array is the one source)."""
    try:
        text = CHECK_SH.read_text()
    except OSError:
        return []
    block = text.split("PATTERNS=(", 1)[1].split("\n)", 1)[0] if "PATTERNS=(" in text else ""
    return [m.group(1) for m in re.finditer(r"^\s*'(.*)'", block, re.M)]


def allowed():
    """Known false positives of dev/tools/secrets-check.sh (its ALLOW="path:substring..." line), as (path, substring)."""
    try:
        line = next((l for l in CHECK_SH.read_text().splitlines() if l.startswith("ALLOW=")), "")
    except OSError:
        return []
    return [tuple(a.split(":", 1)) for a in line.split("=", 1)[-1].split("#")[0].strip().strip('"').split() if ":" in a]


def personal_patterns():
    try:
        return [l.strip() for l in LOCAL_PATTERNS.read_text().splitlines() if l.strip() and not l.startswith("#")]
    except OSError:
        return []


class Scanner:
    """Judges what a push would add: private paths, credentials and personal identifiers on added lines block in every
 repo (the pre-commit rule); host-name author emails and images only in public repos (private history has them)."""

    def __init__(self, public, personal=True):
        self.public, self.check_personal = public, personal
        self.cred = [re.compile(p) for p in CREDENTIALS]
        self.personal = [re.compile(p) for p in generic_patterns() if not any(p == c for c in CREDENTIALS)]
        self.personal += [re.compile(p, re.I) for p in personal_patterns()]
        self.allow = allowed()

    def path_hit(self, path):
        if private_path(path):
            return i18n.t("server.autopush.private_path")
        if self.public and any(fnmatch.fnmatch(path.lower(), g) for g in IMAGES):
            return i18n.t("server.autopush.public_media")
        return ""

    def line_hit(self, line):
        for r in self.cred:
            if r.search(line):
                return i18n.t("server.autopush.credential_shape", v1=r.pattern[:40])
        for r in self.personal if self.check_personal else ():
            if r.search(line) if "@" not in r.pattern else self.near_at(r, line):
                return i18n.t("server.autopush.personal_id", v1=r.pattern[:40])
        return ""

    @staticmethod
    def near_at(r, line, span=256):
        """An e-mail pattern ([...]+@...) is quadratic on a long base64 run, so it is only tried around each '@'."""
        at = line.find("@")
        while at >= 0:
            if r.search(line, max(0, at - span), at + span):
                return True
            at = line.find("@", at + 1)
        return False

    def email_hit(self, email):
        if self.public and (email.endswith((".local", ".lan")) or any(r.search(email) for r in self.personal)):
            return i18n.t("server.autopush.author_email", v1=email.split('@')[-1][:30])
        return ""


def parse_patch(text, scanner, hits, where):
    """Scan unified-diff TEXT (paths and added lines) into HITS."""
    path = None
    for line in text.splitlines():
        if line.startswith("+++ "):
            raw = line[4:].rstrip("\t")
            if raw.startswith('"') and raw.endswith('"'):   # C-quoted path (tab, quote, backslash in the name)
                raw = raw[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape").encode(
                    "latin-1", "replace").decode("utf-8", "replace")
            path = raw[2:] if raw.startswith("b/") else None
            if path and path not in SCAN_SKIP:
                why = scanner.path_hit(path)
                if why:
                    hits.append({"at": where, "path": path, "why": why})
        elif line.startswith("Binary files ") and " and b/" in line:
            p = line.rsplit(" and b/", 1)[1].rsplit(" differ", 1)[0]
            why = scanner.path_hit(p)
            if why:
                hits.append({"at": where, "path": p, "why": why})
        elif path and path not in SCAN_SKIP and line.startswith("+") and not line.startswith("+++"):
            why = scanner.line_hit(line[1:])
            if why and any(path == f and sub in line for f, sub in scanner.allow):
                why = ""
            if why:
                hits.append({"at": where, "path": path, "why": why})


def scan_range(repo, base, head, scanner):
    """Hits in every commit of base..head (base: one sha, a list of shas already on the remote, or None = the whole
 history of head), de-duplicated by (path, why)."""
    bases = [b for b in ([base] if isinstance(base, str) else base or []) if b]
    rng = [head] + [f"^{b}" for b in bases]
    hits = []
    for line in git(repo, "log", "--format=%H %ae %ce", *rng, timeout=120).splitlines():
        sha, *mails = line.split()
        for m in set(mails):
            why = scanner.email_hit(m)
            if why:
                hits.append({"at": sha[:9], "path": "", "why": why})
    cur, buf = None, []
    out = git(repo, "-c", "core.quotepath=false", "log", "-p", "-U0", "--no-color", "--no-merges", "--no-ext-diff",
              "--format=@@COMMIT %H", *rng,
              timeout=300)
    for line in out.splitlines() + ["@@COMMIT end"]:
        if line.startswith("@@COMMIT "):
            if cur:
                parse_patch("\n".join(buf), scanner, hits, cur[:9])
            cur, buf = line.split()[1], []
        else:
            buf.append(line)
    seen, uniq = set(), []
    for h in hits:
        k = (h["path"], h["why"])
        if k not in seen:
            seen.add(k)
            uniq.append(h)
    return uniq


# ---------------------------------------------------------------- remote state

def remote_heads(repo):
    """{branch: sha} on origin (ls-remote: nothing local is changed)."""
    rc, out = git_rc(repo, "ls-remote", "--heads", "origin", timeout=60)
    if rc:
        raise RuntimeError(out[:300])
    return {l.split("\t")[1][len("refs/heads/"):]: l.split("\t")[0] for l in out.splitlines() if "\trefs/heads/" in l}


def has(repo, sha):
    return git_rc(repo, "cat-file", "-e", f"{sha}^{{commit}}")[0] == 0


def tracked_branches(repo):
    """[(local branch, remote branch, local sha)] of local branches whose upstream is on origin."""
    out = git(repo, "for-each-ref", "--format=%(refname:short)\t%(upstream)\t%(objectname)", "refs/heads")
    res = []
    for line in out.splitlines():
        b, up, sha = (line.split("\t") + ["", ""])[:3]
        if up.startswith("refs/remotes/origin/"):
            res.append((b, up[len("refs/remotes/origin/"):], sha))
    return res


# ---------------------------------------------------------------- snapshot

def snapshot(repo, max_mb=5, drop=()):
    """(commit sha | None, tree sha, kept paths, left-out paths): uncommitted work on top of HEAD, built in a COPY of
 the real index, so the working tree, the real index and every ref stay exactly as they were."""
    HOME.mkdir(parents=True, exist_ok=True)
    gitdir = Path(git(repo, "rev-parse", "--absolute-git-dir").strip())
    head = git(repo, "rev-parse", "HEAD").strip()
    with tempfile.TemporaryDirectory(dir=str(HOME)) as tmp:
        idx = Path(tmp) / "index"
        if (gitdir / "index").exists():
            idx.write_bytes((gitdir / "index").read_bytes())
        env = {"GIT_INDEX_FILE": str(idx)}
        if not (gitdir / "index").exists():
            git(repo, "read-tree", "HEAD", env=env, check=True)
        raw = git(repo, "ls-files", "-z", "-m", "-o", "-d", "--exclude-standard", env=env, timeout=300)
        cand = sorted({p for p in raw.split("\0") if p})
        keep, left = [], []
        for p in cand:
            f = Path(repo) / p
            if any(fnmatch.fnmatch(p.lower(), g) for g in IMAGES):
                left.append(i18n.t("server.autopush.file_media", p=p))
            elif f.is_file() and f.stat().st_size > max_mb * (1 << 20):
                left.append(i18n.t("server.autopush.file_too_big", p=p, max_mb=max_mb))
            elif any((Path(repo) / q).is_symlink() for q in Path(p).parents if str(q) != "."):
                left.append(i18n.t("server.autopush.file_symlink", p=p))
            elif f.is_symlink() or f.is_file() or not f.exists():
                keep.append(p)
        if keep:
            lst = Path(tmp) / "paths"
            lst.write_text("\0".join(keep))
            git(repo, "add", "-A", "--pathspec-from-file", str(lst), "--pathspec-file-nul", env=env, check=True)
        staged_extra = [p for p in git(repo, "diff", "--cached", "--name-only", "-z", "HEAD", env=env).split("\0")
                        if p and any(fnmatch.fnmatch(p.lower(), g) for g in IMAGES)]
        staged_extra += [p for p in drop if p not in staged_extra]
        if staged_extra:                         # staged by someone, but media stays out of the snapshot too
            git(repo, "reset", "-q", "HEAD", "--", *staged_extra, env=env)
            left += [i18n.t("server.autopush.file_hit_kept", p=p) if p in drop else i18n.t("server.autopush.file_media_staged", p=p)
                     for p in staged_extra]
        tree = git(repo, "write-tree", env=env, check=True).strip()
    if tree == git(repo, "rev-parse", "HEAD^{tree}").strip():
        return None, tree, [], left
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    msg = f"wip-backup: snapshot of uncommitted work {stamp}\n\nWorking tree on top of {head[:9]}; not a release.\n"
    p = subprocess.run(["git", "-C", str(repo), "commit-tree", tree, "-p", head], input=msg, capture_output=True,
                       text=True, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[:300])
    return p.stdout.strip(), tree, keep, left


# ---------------------------------------------------------------- one round

def pre_push_hook(repo):
    """Path of the repo's pre-push hook, or None (then a push runs no tests and needs no clean checkout)."""
    hooks = git(repo, "rev-parse", "--git-path", "hooks").strip()
    path = git(repo, "config", "core.hooksPath").strip() or hooks
    f = Path(path) if Path(path).is_absolute() else Path(repo) / path
    return f / "pre-push" if os.access(f / "pre-push", os.X_OK) else None


def carry(src, dst):
    """Copy files of SRC newer than DST's (or missing there), keeping their times."""
    for f in Path(src).rglob("*"):
        to = Path(dst) / f.relative_to(src)
        if f.is_file() and (not to.exists() or to.stat().st_mtime < f.stat().st_mtime):
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, to)


def gate_memory(name, wt, rels, save):
    """The benchmarks' green records (content fingerprints, tests/run.py --skip-fresh) die with the clean checkout, so
 one red benchmark made the next round run all of them again: kept per repo between rounds, SAVE after the gate,
 else laid in before it. A benchmark whose inputs changed no longer matches its fingerprint and runs."""
    for rel in rels:
        kept, live = HOME / "gate-keep" / name / rel, Path(wt) / rel
        src, dst = (live, kept) if save else (kept, live)
        if src.is_dir():
            with contextlib.suppress(OSError):
                carry(src, dst)


# a tempfile.mkdtemp leftover ("vcall-3mucysr7"): a digit or _ in the suffix, so "x-fixtures" is not one
SCRATCH = re.compile(r"[-_](?=[a-z_]*[0-9_])[a-z0-9_]{8}$")


def left_out(rel, skip) -> bool:
    return rel in skip or any(part in skip for part in Path(rel).parts) or \
        f"{Path(rel).parent}/~tmp" in skip and bool(SCRATCH.search(Path(rel).name))


def clone_input(src, dst, rel, skip):
    """APFS-clone one ignored path. A directory holding a SKIP path or mkdtemp leftovers of killed test runs is cloned
 child by child without them; "DIR/~tmp" in SKIP means the leftovers directly in DIR
 (12/15: 3500 leftovers and old logs, 147k files, kept one clone running for hours)."""
    def out(r):
        return left_out(r, skip)
    if out(rel):
        return
    if src.is_dir() and not src.is_symlink():
        kids = sorted(src.iterdir())
        if any(out(f"{rel}/{k.name}") for k in kids) or any(s.startswith(rel + "/") for s in skip):
            dst.mkdir(exist_ok=True)
            keep = [k for k in kids if not out(f"{rel}/{k.name}")]
            split = [k for k in keep if any(s.startswith(f"{rel}/{k.name}/") for s in skip)]
            for k in split:
                clone_input(k, dst / k.name, f"{rel}/{k.name}", skip)
            plain = [str(k) for k in keep if k not in split]
            for i in range(0, len(plain), 500):
                subprocess.run(["cp", "-cR", *plain[i:i + 500], str(dst) + "/"], capture_output=True)
            return
    subprocess.run(["cp", "-cR", str(src), str(dst)], capture_output=True)
    if not dst.exists() and not dst.is_symlink():
        dst.symlink_to(src)


def clone_file(src, dst):
    """One file or link as an APFS clone with its times kept (that is how follow knows it again); a plain copy where cloning fails."""
    if src.is_symlink():
        dst.symlink_to(os.readlink(src))
    elif CLONEFILE(os.fsencode(src), os.fsencode(dst), 0) != 0:
        shutil.copy2(src, dst)


def _libc_clonefile():
    try:
        return ctypes.CDLL(None, use_errno=True).clonefile
    except (OSError, AttributeError):                # not macOS: copy
        return lambda *a: -1


CLONEFILE = _libc_clonefile()
PACE_FILES, PACE_SEC = 10, 0.1            # a pause after this many files written one by one: each costs fseventsd about 2 ms
PACE_GONE = 100                           # and after this many removed ones: about 0.1 ms each


def remove(path):
    if path.is_dir() and not path.is_symlink():
        n = 0
        for d, dirs, files in os.walk(path, topdown=False):
            for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(d, f))
                n += 1
                if n % PACE_GONE == 0:
                    time.sleep(PACE_SEC)
            with contextlib.suppress(OSError):
                os.rmdir(d)
        shutil.rmtree(path, ignore_errors=True)      # what a write meanwhile left
    else:
        with contextlib.suppress(OSError):
            path.unlink()


def whole(src, rel, skip) -> bool:
    """Is everything under the folder SRC wanted (nothing SKIP leaves out, no socket or pipe)?"""
    for d, dirs, files in os.walk(src):
        at = rel if d == str(src) else f"{rel}/{os.path.relpath(d, src)}"
        for k in dirs + files:
            mode = os.lstat(os.path.join(d, k)).st_mode
            if left_out(f"{at}/{k}", skip) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
                return False
    return True


def follow(src, dst, rel, skip, done=None) -> list:
    """Bring DST (a git-ignored input in a kept checkout) to SRC writing only what differs in size, time or kind; what SRC
 no longer has goes. SKIP as in clone_input. DONE = [files written or removed], returned."""
    done = [0] if done is None else done

    def wrote():
        done[0] += 1
        if done[0] % PACE_FILES == 0:
            time.sleep(PACE_SEC)
    if left_out(rel, skip):
        return done
    try:
        a = src.lstat()
        if not (stat.S_ISREG(a.st_mode) or stat.S_ISDIR(a.st_mode) or stat.S_ISLNK(a.st_mode)):
            return done                              # a socket or pipe
        b = dst.lstat() if os.path.lexists(dst) else None
        if b and stat.S_IFMT(a.st_mode) != stat.S_IFMT(b.st_mode):
            remove(dst)
            b = None
        if stat.S_ISDIR(a.st_mode):
            # a new folder goes over in one call and one file event: 4,600 files one by one held fseventsd at 60 % (12/22)
            if not b and whole(src, rel, skip) and CLONEFILE(os.fsencode(src), os.fsencode(dst), 0) == 0:
                wrote()
                return done
            dst.mkdir(exist_ok=True)
            kids = {k.name for k in os.scandir(src)}
            for old in [k.name for k in os.scandir(dst) if k.name not in kids] if b else ():
                remove(dst / old)
                wrote()
            for k in sorted(kids):
                follow(src / k, dst / k, f"{rel}/{k}", skip, done)
        elif not b or (os.readlink(src) != os.readlink(dst) if stat.S_ISLNK(a.st_mode)
                       else (a.st_size, a.st_mtime_ns, a.st_mode) != (b.st_size, b.st_mtime_ns, b.st_mode)):
            if b:
                dst.unlink()
            clone_file(src, dst)
            wrote()
    except FileNotFoundError:                        # SRC changed under the walk: the next round has it
        pass
    return done


def ignored(tree) -> list:
    return [line[3:].strip().strip('"').rstrip("/") for line in
            git(tree, "status", "--porcelain", "--ignored", "--untracked-files=normal").splitlines() if line.startswith("!! ")]


def kept_tree(repo, wt, sha) -> bool:
    """WT, kept from an earlier round, moved to SHA in place: git rewrites only the files that differ. False when it cannot serve."""
    if not (wt / ".git").exists():
        return False
    # the lock of a git killed half way; the caller holds this tree's own lock, so no git is at work in it
    lock = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index.lock").strip() or wt / "no-lock")
    lock.unlink(missing_ok=True)
    return git_rc(wt, "checkout", "-q", "--detach", "--force", sha)[0] == 0 and git_rc(wt, "clean", "-qfd")[0] == 0 \
        and git(wt, "rev-parse", "HEAD").strip() == git(repo, "rev-parse", f"{sha}^{{commit}}").strip()


@contextlib.contextmanager
def clean_checkout(repo, sha, skip=(), inputs=None, role="push"):
    """A detached worktree at SHA, so the pre-push tests see only what is committed and pushed, never another agent's
 uncommitted or untracked files (2026-12-14: tenthlegion-workspace main held back by an untracked half-done benchmark).
 It is kept between rounds, outside every project folder: a new one each round cloned about 250,000 ignored files
 beside ten Claude sessions watching that folder, fseventsd went to 178% and the Mac stuck.
 The repo's git-ignored local inputs (config.local, vendored libs, venvs, fixtures) follow the real ones as APFS clones,
 only what changed being written, so tests see them but cannot write into the real ones; INPUTS (globs) names the
 ones needed, None = all of them, SKIP (names or repo paths) and leftover temp directories left out. One user at a
 time per ROLE; a second one gets a throwaway. Working tree, index and refs of REPO are untouched."""
    repo = Path(repo).resolve()
    WORK.mkdir(parents=True, exist_ok=True)
    name = f"{repo.name[:12]}-{hashlib.sha1(str(repo).encode()).hexdigest()[:4]}-{role[:5]}"     # short: Unix sockets fit 104 bytes
    with open(WORK / f"{name}.lock", "w") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            wt, keep = WORK / name, True
        except BlockingIOError:
            wt, keep = WORK / f"{name}-{os.getpid()}", False
        try:
            if not (keep and kept_tree(repo, wt, sha)):
                remove(wt)                           # paced; git's own removal is not
                git_rc(repo, "worktree", "prune")
                rc, out = git_rc(repo, "worktree", "add", "--detach", str(wt), sha)
                if rc:
                    raise RuntimeError(f"clean checkout failed: {tail(out)}")
            rels = ignored(repo) if inputs is None else sorted({str(p.relative_to(repo)) for g in inputs for p in repo.glob(g)})
            for rel in ignored(wt):                      # what the last round's hook made, or the repo no longer has
                if not os.path.lexists(repo / rel):
                    remove(wt / rel)
            for rel in rels:
                if inputs is not None:
                    (wt / rel).parent.mkdir(parents=True, exist_ok=True)
                    if git(wt, "ls-files", "--", rel).strip():
                        continue                         # tracked: the commit's own version stands
                if (wt / rel).parent.is_dir():
                    follow(repo / rel, wt / rel, rel, skip)
            # The configured hooks path is used as is: never a `git -c` override, which git exports to the hook as
            # GIT_CONFIG_PARAMETERS and every git call in the tests would inherit (6-build / 9-router).
            yield wt
        finally:
            if not keep:
                # a slow removal must not raise: the push is done and its round still has to be written down 
                remove(wt)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    git_rc(repo, "worktree", "remove", "--force", str(wt))


def refs_only(hook) -> bool:
    """Does this pre-push hook read nothing but git objects (it says so: "autopush: refs-only")? Then it needs no checkout."""
    try:
        return "autopush: refs-only" in Path(hook).read_text(errors="replace")
    except OSError:
        return False


def push(repo, refspec, verify=True, timeout=10800):
    """(rc, output) of one git push in its own process group, so a timeout also ends its pre-push hook and the tests
 the hook started (a killed git alone left them queued in the test lane,)."""
    args = ["push", "--porcelain"] + ([] if verify else ["--no-verify"]) + ["origin", refspec]
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    p = subprocess.Popen(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", env=e, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, (out or "").strip()
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.communicate(timeout=10)
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL)
        return 124, i18n.t("server.autopush.push_timeout", timeout=timeout)


def tail(text, n=6):
    lines = [l for l in (text or "").splitlines() if l.strip()]
    return "\n".join(lines[-n:])[:800]


def keep_gate_log(name, sha, out, wt, keep=40):
    """Save one gated push's output plus the full test log its hook named ("(log: PATH)"), which dies with the clean
 checkout WT; returns the path. This is the round's proof of what its tests said, passed or not."""
    logs = HOME / "gate-logs"
    logs.mkdir(parents=True, exist_ok=True)
    text = out
    for rel in re.findall(r"\(log: ([^)\s]+)\)", out):
        f = (Path(wt) / rel).resolve()
        if Path(wt).resolve() in f.parents and f.is_file():
            text += f"\n\n======== {rel}\n" + f.read_text(errors="replace")
    dst = logs / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{name}-{sha[:9]}.log"
    dst.write_text(text)
    for old in sorted(logs.glob("*.log"))[:-keep]:
        old.unlink(missing_ok=True)
    return str(dst)


def queue_tests(repo, base, sha, ledger=None):
    """What the merge queue tested of BASE..SHA: its pre-push hook runs no tests any more, so a push
 names the rounds that let these commits in, what was red on main all along (RED) and what was left to the night."""
    ledger = Path(ledger or STATE_DIR / "mergeq" / "rounds.jsonl")
    try:
        rows = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        return None
    new = set(git(repo, "rev-list", f"{base}..{sha}" if base else sha).split())
    rows = [x for x in rows if x.get("merged") and x.get("head") in new]
    if not rows:
        return {"rounds": [], "commits_untested": len(new)}
    last = rows[-1]
    return {"rounds": [x["id"] for x in rows], "cases": sum(x.get("cases") or 0 for x in rows), "tested_to": last["head"][:9],
            "commits_untested": len(git(repo, "rev-list", f"{last['head']}..{sha}").split()),
            "red": sorted({k for x in rows for k in x.get("main_red") or {}}),
            "night": sorted({k for x in rows for k in x.get("night") or {}})}


def public_hits(repo, sha, have, slug, mirror):
    """What the public gate (publicgate.py) holds against pushing SHA; an unfinished check is a hit like any other."""
    from . import publicgate
    try:
        publicgate.free(slug)
        v = publicgate.check(repo, [sha], have, slug, strict=mirror)
    except Exception as e:                       # noqa: BLE001
        return [{"at": sha[:9], "path": "", "why": i18n.t("server.publicgate.why.gap", reason=f"{type(e).__name__}: {str(e)[:120]}")}]
    if v["ok"]:
        publicgate.record(slug, [sha])
    return [{"at": h["at"], "path": h["path"] or h["part"], "why": h["why"]} for h in v["hits"] + v["gaps"]]


def do_repo(r, conf, state, dry=False):
    """Everything for one repo: its record {name, slug, visibility, pushed: [...], skipped: [...], hits: [...]}."""
    repo = Path(r["path"])
    vis = visibility(state, r["slug"])
    rec = {"name": r["name"], "slug": r["slug"], "visibility": vis or "unknown", "pushed": [], "skipped": [],
           "failed": [], "hits": []}
    # a public mirror stays public while GitHub still says private (before its review): no snapshot, strict scan
    mirror = (repo / ".public-mirror").exists() or r["slug"].lower() in {s.lower() for s in conf.get("public_mirrors") or []}
    if mirror:
        rec["visibility"] = i18n.t("server.autopush.public_mirror", v0=vis or 'unknown')
    public = mirror or vis != "private"
    scanner = Scanner(public, personal=public or r["name"] not in (conf.get("allow_personal") or []))
    try:
        heads = remote_heads(repo)
    except Exception as e:                       # noqa: BLE001 network / auth: the whole repo waits
        rec["failed"].append({"ref": "*", "why": i18n.t("server.autopush.remote_unreadable", v1=str(e)[:200])})
        return rec
    blocked = set()                              # branches held back by a privacy hit: their snapshot waits too
    have = [s for s in set(heads.values()) if has(repo, s)]     # everything the remote already holds
    for local, remote, sha in tracked_branches(repo):
        rsha = heads.get(remote)
        if rsha == sha:
            continue
        if rsha and not has(repo, rsha):
            rec["skipped"].append({"ref": local, "why": i18n.t("server.autopush.remote_ahead")})
            continue
        if rsha and git_rc(repo, "merge-base", "--is-ancestor", rsha, sha)[0] != 0:
            rec["skipped"].append({"ref": local, "why": i18n.t("server.autopush.diverged")})
            continue
        n = git(repo, "rev-list", "--count", f"{rsha}..{sha}" if rsha else sha).strip()
        hits = public_hits(repo, sha, have, r["slug"], mirror) if public else scan_range(repo, have, sha, scanner)
        if hits:
            rec["hits"] += [{**h, "ref": local} for h in hits]
            rec["skipped"].append({"ref": local, "why": i18n.t("server.autopush.hit_count", len=len(hits)), "head": sha[:9]})
            blocked.add(local)
            continue
        if dry:
            rec["pushed"].append({"ref": local, "commits": int(n or 0), "head": sha[:9], "dry": True})
            continue
        gate = {}
        hook = pre_push_hook(repo)
        if hook and refs_only(hook):
            rc, out = push(repo, f"{sha}:refs/heads/{remote}", timeout=conf["push_timeout"])
            with contextlib.suppress(OSError):
                gate["log"] = keep_gate_log(r["name"], sha, out, repo)
        elif hook:
            try:
                with clean_checkout(repo, sha, set(conf.get("clean_skip") or ())) as wt:
                    keep = conf.get("gate_keep") or []
                    gate_memory(r["name"], wt, keep, save=False)
                    rc, out = push(wt, f"{sha}:refs/heads/{remote}", timeout=conf["push_timeout"])
                    gate_memory(r["name"], wt, keep, save=True)
                    with contextlib.suppress(OSError):
                        gate["log"] = keep_gate_log(r["name"], sha, out, wt)
            except (RuntimeError, subprocess.TimeoutExpired) as e:     # a starved Mac: this repo waits, the round goes on
                rc, out = 1, str(e)
        else:
            rc, out = push(repo, f"refs/heads/{local}:refs/heads/{remote}", timeout=conf["push_timeout"])
        if rc == 0:
            rec["pushed"].append({"ref": local, "remote": remote, "commits": int(n or 0), "from": (rsha or "")[:9],
                                  "head": sha[:9], **gate})
            if repo.resolve() == WORKSPACE.resolve():
                rec["pushed"][-1]["tests"] = queue_tests(repo, rsha, sha)
        else:
            rec["failed"].append({"ref": local, "head": sha[:9], "why": tail(out), **gate})
    if public:
        rec["skipped"].append({"ref": "wip", "why": i18n.t("server.autopush.public_no_snapshot")})
        return rec
    branch = git(repo, "symbolic-ref", "-q", "--short", "HEAD").strip()
    if not branch:
        rec["skipped"].append({"ref": "wip", "why": i18n.t("server.autopush.detached")})
        return rec
    if branch in blocked:
        rec["skipped"].append({"ref": "wip", "why": i18n.t("server.autopush.branch_hit_wait", branch=branch)})
        return rec
    base = have
    drop, hits = [], []
    for _ in range(3):                           # files whose uncommitted lines hit stay at their HEAD version
        try:
            commit, tree, keep, left = snapshot(repo, conf["snapshot_max_mb"], drop)
        except Exception as e:                   # noqa: BLE001
            rec["failed"].append({"ref": "wip", "why": i18n.t("server.autopush.snapshot_failed", v1=str(e)[:200])})
            return rec
        if not commit:
            break
        hits = scan_range(repo, base, commit, scanner)
        own = sorted({h["path"] for h in hits if h["path"] and h["at"] == commit[:9]} - set(drop))
        if not own:
            break
        rec["hits"] += [{**h, "ref": "wip", "dropped": True} for h in hits if h["path"] in own]
        drop += own
    if drop:
        rec["snapshot_dropped"] = drop
    if left:
        rec["snapshot_left_out"] = left[:30]
    if not commit:
        rec["skipped"].append({"ref": "wip", "why": i18n.t("server.autopush.no_changes")})
        return rec
    ref = f"wip-backup/{conf['machine']}/{datetime.now().strftime('%Y-%m-%d')}"
    last = (state.get("wip") or {}).get(r["name"]) or {}
    if last.get("tree") == tree and last.get("ref") == ref and heads.get(ref):
        rec["skipped"].append({"ref": ref, "why": i18n.t("server.autopush.same_snapshot")})
        return rec
    if hits:
        rec["hits"] += [{**h, "ref": ref} for h in hits]
        rec["skipped"].append({"ref": ref, "why": i18n.t("server.autopush.snapshot_hit", len=len(hits)), "head": commit[:9]})
        return rec
    if dry:
        rec["pushed"].append({"ref": ref, "files": len(keep), "head": commit[:9], "dry": True})
        return rec
    rc, out = push(repo, f"+{commit}:refs/heads/{ref}", verify=False, timeout=600)
    git_rc(repo, "update-ref", "-d", f"refs/remotes/origin/{ref}")   # git push left a tracking ref: local refs stay as they were
    if rc == 0:
        rec["pushed"].append({"ref": ref, "files": len(keep), "head": commit[:9], "on": git(repo, "rev-parse", "--short=9", "HEAD").strip()})
        state.setdefault("wip", {})[r["name"]] = {"tree": tree, "ref": ref, "commit": commit}
    else:
        rec["failed"].append({"ref": ref, "head": commit[:9], "why": tail(out)})
    return rec


def do_site(r, conf, dry=False):
    """The website's row of a round, made by its own tool in a process of its own."""
    p = subprocess.run([sys.executable, str(SITE_TOOL), "publish", *(["--dry"] if dry else [])], capture_output=True, text=True, timeout=conf["push_timeout"])
    try:
        return json.loads(p.stdout.splitlines()[-1]) or {"name": r["name"], "slug": r["slug"], "pushed": [], "skipped": [], "failed": [], "hits": []}
    except (IndexError, ValueError):
        raise RuntimeError(tail(p.stderr or p.stdout) or f"website.py publish: exit {p.returncode}")


TICK_KEYS = ("running", "last_start", "last_end", "last_hold", "told", "look")   # owned by the service thread (AutoPush.tick)


def save_round_state(state):
    """Merge what a round learned (visibility, account, snapshot trees) into the state file, never its stale copy of
 the thread's keys: writing those back cleared `running` and a second round started beside the first."""
    cur = read_json(STATE_FILE, {})
    cur.update({k: v for k, v in state.items() if k not in TICK_KEYS})
    write_json(STATE_FILE, cur)


def after_round(conf) -> dict:
    """The public side of a round: what is online without having passed the gate, then the public mirror's own sync."""
    from . import publicgate
    out = {}
    try:
        out["watched"] = publicgate.watch()
    except Exception as e:                       # noqa: BLE001
        out["watch_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    script = WORKSPACE / "dev" / "public" / "sync.py"
    if script.is_file() and conf.get("public_mirrors") and conf.get("public_sync", True):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            p = subprocess.run([sys.executable, str(script), "run", "--if-due"], capture_output=True, text=True, timeout=conf["push_timeout"])
            out["sync"] = tail(p.stdout + p.stderr, 12)
    return out


def run_round(conf, only=None, dry=False):
    """One round over every covered repo; the record is appended to ROUNDS (also on --dry, marked)."""
    HOME.mkdir(parents=True, exist_ok=True)
    state = read_json(STATE_FILE, {})
    started = datetime.now().isoformat(timespec="seconds")
    covered, uncovered = discover(conf, state)
    repos = []
    for r in covered:
        if only and r["name"] not in only:
            continue
        t0 = time.time()
        print(f"autopush: {r['name']} ...", file=sys.stderr, flush=True)
        try:
            rec = do_site(r, conf, dry) if r.get("site") else do_repo(r, conf, state, dry=dry)
        except Exception as e:                   # noqa: BLE001 one repo never stops the round
            rec = {"name": r["name"], "slug": r["slug"], "pushed": [], "skipped": [], "hits": [],
                   "failed": [{"ref": "*", "why": f"{type(e).__name__}: {str(e)[:200]}"}]}
        rec["secs"] = round(time.time() - t0, 1)
        repos.append(rec)
        save_round_state(state)
    more = {} if dry or only else after_round(conf)
    out = {"started": started, "ended": datetime.now().isoformat(timespec="seconds"), "dry": dry,
           "pid": os.getpid(), "repos": repos, "uncovered": uncovered, **more}
    with open(ROUNDS, "a", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    return out


def rounds(n=1):
    try:
        lines = ROUNDS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    res = []
    for l in lines[-n:]:
        try:
            res.append(json.loads(l))
        except ValueError:
            continue
    return res


def summary(rec) -> str:
    """Readable lines of one round."""
    lines = [i18n.t("server.autopush.round_line", started=rec['started'], ended=rec['ended'], v4=i18n.t("server.autopush.dry") if rec.get('dry') else '')]
    for r in rec["repos"]:
        bits = [i18n.t("server.autopush.pushed", ref=p['ref'], head=p['head']) + (i18n.t("server.autopush.commits", commits=p['commits']) if "commits" in p else i18n.t("server.autopush.files", files=p.get('files', 0)))
                + (i18n.t("server.autopush.site_live", n=len(p["live"]["read"])) if p.get("live") else "")
                for p in r["pushed"]]
        bits += [i18n.t("server.autopush.skipped", ref=s['ref'], why=s['why']) for s in r["skipped"] if s["why"] != i18n.t("server.autopush.no_changes")]
        bits += [i18n.t("server.autopush.failed", ref=s['ref'], v3=s['why'].splitlines()[-1] if s['why'] else '') for s in r["failed"]]
        lines.append(i18n.t("server.autopush.repo_line", name=r['name'], visibility=r.get('visibility', '?')) + (i18n.t("server.autopush.sep").join(bits) or i18n.t("server.autopush.up_to_date")))
    if rec.get("uncovered"):
        lines.append(i18n.t("server.autopush.uncovered") + i18n.t("server.autopush.list_sep").join(i18n.t("server.autopush.uncovered_item", name=u['name'], why=u['why']) for u in rec["uncovered"]))
    return "\n".join(lines)


def problems(rec):
    """[(key, line)] worth one chat line: privacy hits and failed pushes."""
    res = []
    for r in rec["repos"]:
        for s in r["skipped"]:
            if s["why"].startswith(i18n.t("server.autopush.hit_prefix")) or i18n.t("server.autopush.snapshot_unpushed") in s["why"]:
                hs = [h for h in r["hits"] if h.get("ref") == s["ref"]][:3]
                detail = i18n.t("server.autopush.sep").join(i18n.t("server.autopush.hit_item", v0=h['path'] or h['at'], why=h['why']) for h in hs)
                res.append((f"{r['name']}|{s['ref']}|{s.get('head')}|hit",
                            i18n.t("server.autopush.problem_hit", name=r['name'], ref=s['ref'], detail=detail)))
        if r.get("snapshot_dropped"):
            files = r["snapshot_dropped"]
            res.append((f"{r['name']}|wip|{'|'.join(files)}|drop",
                        i18n.t("server.autopush.problem_dropped", name=r['name'], len=len(files), join=i18n.t("server.autopush.list_sep").join(files[:4]))))
        for f in r["failed"]:
            res.append((f"{r['name']}|{f['ref']}|{f.get('head')}|fail",
                        i18n.t("server.autopush.problem_failed", name=r['name'], ref=f['ref'], v4=(f['why'] or '').splitlines()[-1][:160] if f['why'] else '')))
    return res


# ---------------------------------------------------------------- service thread

def conf_of(cfg):
    return {**DEFAULTS, **((cfg or {}).get("autopush") or {})}


def alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def swapped_out(sec=10):
    """Pages swapped out during SEC seconds: what thrashing is, unlike how full the (growing) swap file is."""
    def count():
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10).stdout
        return int(re.search(r"Swapouts:\s+(\d+)", out).group(1))
    a = count()
    time.sleep(sec)
    return count() - a


def swap_only(judge, snap, measure=swapped_out):
    """True if SNAP is refused for its swap file's fill alone and nothing is being swapped out: every other measure
 of the governor says room. macOS grows the file with its use, so the fill sits near 90% for hours
 (2026-12-15: no round from 12:00 to 19:50 for that alone)."""
    return judge(dict(snap, swap_used=0))[0] == "room" and measure() < 256


def has_room(overdue=False):
    """(ok, why): the governor's own judge says this Mac has room and the service is not starving. A round OVERDUE by
 a whole interval is not held by the swap file's fill alone (swap_only)."""
    try:
        d = str(WORKSPACE / "tenthlegion" / "dispatch")
        if d not in sys.path:
            sys.path.insert(0, d)
        import governor                          # noqa: E402 (dispatch package is a script dir)
        snap = governor.snapshot()
        if snap.get("starve"):
            return False, i18n.t("server.autopush.starving", starve=snap['starve'])
        ok, why = batchguard.may_start("autopush")
        if not ok:
            return False, why
        verdict, why = governor.judge(snap)
        if verdict != "room" and overdue and swap_only(governor.judge, snap):
            return True, why
        return verdict == "room", why
    except Exception as e:                       # noqa: BLE001
        return False, i18n.t("server.autopush.headroom_unreadable", e=e)


class AutoPush(threading.Thread):
    """Decides when a round starts and relays what went wrong; never runs git itself (the round is its own process)."""

    def __init__(self, cfg, channels, every=60, room=has_room, spawn=None, notify=None, look=None):
        super().__init__(name="autopush", daemon=True)
        self.cfg, self.channels, self.every = cfg, channels, every
        self.room, self.spawn = room, spawn or self.start_round
        self.notify = notify or self.tell
        self.look = look or (lambda: self.start_round([sys.executable, str(WORKSPACE / "dev" / "public" / "sync.py"), "check"]))

    def run(self):
        time.sleep(90)                           # let the service settle after a (re)start first
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("autopush tick failed")
            time.sleep(self.every)

    def tell(self, text):
        from .heartbeat import broadcast
        from . import outlet
        text = outlet.gate(text, "autopush")    #: a gate refusal stays off the chat, a push failure once per cause
        if text:
            broadcast(self.channels, text)          # every channel, the web / App chat included: he reads it there

    def tell_gate(self, st, now):
        """Relay what the public gate refused, wherever on this Mac it did."""
        from . import publicgate
        lines = publicgate.news(st.setdefault("told", {}), now)
        if lines:
            write_json(STATE_FILE, st)
            self.notify(i18n.t("server.publicgate.notice_head") + "\n".join(f"{i}. {line}" for i, line in enumerate(lines[:8], 1)))

    def pictures(self, conf, st, now) -> bool:
        """Every LOOK_MIN, in a process of its own: are the pictures online the newest ones (dev/public/sync.py check). True while
 one runs; it may push and sync by itself, so no round starts beside it."""
        last = st.get("look") or {}
        if last.get("pid") and now - last.get("at", 0) < LOOK_MAX_H * 3600 and alive(last["pid"]):
            return True
        if not (conf.get("public_mirrors") and conf.get("public_sync", True)) or now - last.get("at", 0) < LOOK_MIN * 60 \
                or not (WORKSPACE / "dev" / "public" / "sync.py").is_file() or not batchguard.may_start("public-sync", LOOK_WAIT_S)[0]:
            return False
        st = read_json(STATE_FILE, {})
        st["look"] = {"pid": self.look(), "at": now}
        write_json(STATE_FILE, st)
        return True

    def tick(self, now=None):
        conf = conf_of(self.cfg)
        now = now or time.time()
        st = read_json(STATE_FILE, {})
        run = st.get("running") or {}
        if run.get("pid") and alive(run["pid"]):
            return "running"
        if run:                                   # a round ended: relay its problems once
            st.pop("running", None)
            st["last_end"] = now
            last = rounds(1)
            if last and last[0].get("pid") == run.get("pid"):
                told = st.setdefault("told", {})
                fresh = [(k, line) for k, line in problems(last[0]) if k not in told]
                for k, _ in fresh:
                    told[k] = now
                if fresh:
                    self.notify(i18n.t("server.autopush.notice_head") + "\n".join(f"{i}. {line}" for i, (_, line) in
                                                                   enumerate(fresh[:8], 1))
                                + i18n.t("server.autopush.notice_tail"))
                st["told"] = {k: v for k, v in told.items() if now - v < 14 * 86400}
            write_json(STATE_FILE, st)
        self.tell_gate(st, now)
        if self.pictures(conf, st, now):          # what is public is checked whether or not the backup rounds run
            return "pictures"
        if not conf.get("enabled"):
            return "off"
        due = st.get("last_start", 0) + conf["every_min"] * 60
        if now < due:
            return "wait"
        ok, why = self.room(now >= due + conf["every_min"] * 60)
        if not ok:
            st["last_hold"] = {"at": now, "why": why}
            write_json(STATE_FILE, st)
            return "hold"
        pid = self.spawn()
        st = read_json(STATE_FILE, {})
        st.update(running={"pid": pid, "at": now}, last_start=now)
        write_json(STATE_FILE, st)
        log.info("autopush round started: pid %s", pid)
        return "started"

    @staticmethod
    def start_round(cmd=None):
        HOME.mkdir(parents=True, exist_ok=True)
        qos = ["/usr/sbin/taskpolicy", "-c", "utility"] if os.path.exists("/usr/sbin/taskpolicy") else []
        cmd = cmd or [sys.executable, "-m", "tenthlegion.core.autopush", "round"]
        with open(HOME / "round.log", "ab") as out:
            p = subprocess.Popen(qos + cmd, cwd=str(WORKSPACE),
                                 stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True, preexec_fn=lambda: os.setpriority(os.PRIO_PROCESS, 0, NICE))
        return p.pid


# ---------------------------------------------------------------- CLI

def scan_push(repo, refs, public=False, ledger=None):
    """The privacy scan for one `git push` of this repo (dev/hooks/pre-push), so a push made outside a round is judged
 the same (00:57: two direct ones had no scan and no record). REFS = the hook's stdin lines.
 Returns the hits; every call leaves a line in state/autopush/pushes.jsonl."""
    scanner, hits, moved = Scanner(public), [], []
    for ref in refs:
        parts = ref.split()
        if len(parts) != 4 or not parts[1].strip("0"):          # a deletion sends nothing
            continue
        _, sha, remote, old = parts
        have = [old] if old.strip("0") and has(repo, old) else \
            [x for x in git(repo, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin").split() if x]
        hits += [{**h, "ref": remote} for h in scan_range(repo, have, sha, scanner)]
        moved.append({"ref": remote, "from": old[:9], "head": sha[:9]})
    if moved:
        ledger = Path(ledger or HOME / "pushes.jsonl")
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with open(ledger, "a") as f:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "by": os.environ.get("DISPATCH_JOB", ""),
                                "refs": moved, "hits": hits}, ensure_ascii=False) + "\n")
    return hits


def main(argv=None):
    ap = argparse.ArgumentParser(prog="autopush", description="periodic GitHub push")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("round", help="run one round now")
    r.add_argument("--dry", action="store_true", help="scan and decide, push nothing")
    r.add_argument("--repo", action="append", help="only these repos (directory names)")
    sub.add_parser("repos", help="covered and uncovered repos")
    sub.add_parser("scan-push", help="privacy scan of what a git push sends (pre-push hook, refs on stdin); exit 1 on a hit")
    s = sub.add_parser("status", help="the last rounds")
    s.add_argument("-n", type=int, default=1)
    a = ap.parse_args(argv)
    if a.cmd == "scan-push":
        hits = scan_push(os.getcwd(), sys.stdin.read().splitlines())
        for h in hits[:10]:
            print(f"pre-push: {h['at']} {h['path']}: {h['why']}", file=sys.stderr)
        return 1 if hits else 0
    try:
        from .config import CONFIG_FILE
        cfg = json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        cfg = {}
    conf = conf_of(cfg)
    if a.cmd == "round":
        os.setpriority(os.PRIO_PROCESS, 0, max(NICE, os.getpriority(os.PRIO_PROCESS, 0)))
        print(summary(run_round(conf, only=a.repo, dry=a.dry)))
    elif a.cmd == "repos":
        state = read_json(STATE_FILE, {})
        cov, unc = discover(conf, state)
        write_json(STATE_FILE, state)
        for c in cov:
            print(f"covered   {c['name']:28} {c['slug']} ({visibility(state, c['slug']) or '?'})")
        for u in unc:
            print(f"uncovered {u['name']:28} {u['why']}")
        write_json(STATE_FILE, state)
    else:
        for rec in rounds(a.n):
            print(summary(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
