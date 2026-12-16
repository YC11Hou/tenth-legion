#!/usr/bin/env python3
"""The one privacy gate of everything that becomes public: GitHub repositories, the personal site, releases, gists,
packages, store materials. Nothing goes out on a hit, and nothing goes out on a check that did not finish.

 publicgate.py repo SLUG|PATH [--show] check a whole repository: GitHub's copy, or a local one
 publicgate.py files PATH... [--slug S] check files or folders (release assets, store materials, a package)
 publicgate.py accept SLUG --note WHY what GitHub already shows stops blocking (never a credential, never new text)
 publicgate.py accept SLUG --gap ID --note W a part no reader can read, after a person looked at it
 publicgate.py status | install | uninstall what passed and was refused; the git hook every repository of this Mac runs
 publicgate.py pre-push REMOTE URL that hook (refs on stdin); hook = the agents' PreToolUse hook; gh = the shim

Checked: every blob of every commit a push would add, the files as they stand at its tips, authors, committers, messages,
tag notes and paths; text, pictures by OCR, PDF, video frames, archives and metadata through core/filetext.py. Rules: the
generic patterns of dev/tools/secrets-check.sh, the personal lists in git-ignored files (secrets-local.txt,
publicgate.local.json), credentials and private paths; the generated public mirror also keeps dev/public/export.py's own.
Public or not is asked from GitHub at the moment of the push; no answer counts as public.

Ways out and who stops them: git push -> the git hook (config hook.publicgate, beside each repository's own hooks);
autopush and dev/public/sync.py call check themselves; making a repository public, releases, gists, packages, API
writes and pushes that skip hooks -> the PreToolUse hook and tools/shims/gh, let through only once the gate passed the same
content; whatever still got out some other way -> watch, every autopush round. Refusals go to events.jsonl, and the
service tells them in chat. State: state/publicgate/. Python 3.9, stdlib only.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

MENTION = re.compile(r"\bgh\b|\bgit\b|github|\bnpm\b|\bpnpm\b|\byarn\b|\btwine\b|\bpoetry\b|\buv\b|\bcargo\b|\bwrangler\b|\bvercel\b|\bnetlify\b|\bsurge\b"
                     r"|\.(?:sh|zsh|bash|command)\b")
RAW = None                            # the hook's stdin, once read
if __name__ == "__main__" and sys.argv[1:2] == ["hook"]:      # most calls publish nothing: they cost no imports
    RAW = sys.stdin.read()
    if not MENTION.search(RAW):
        sys.exit(0)
if __package__ in (None, ""):                    # run as a script: the git hook, the agents' hook, the gh shim
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tenthlegion.core"
    import tenthlegion.core                           # noqa: F401
from . import autopush, filetext, i18n           # noqa: E402
from .config import STATE_DIR, WORKSPACE         # noqa: E402

HOME = Path(os.environ.get("TENTHLEGION_PUBLICGATE") or STATE_DIR / "publicgate")
LOCAL = Path(os.environ.get("TENTHLEGION_PUBLICGATE_RULES") or WORKSPACE / "dev/public/publicgate.local.json")
SHIMS = WORKSPACE / "tenthlegion" / "tools" / "shims"
HOOK_NAME = "publicgate"
WORKERS, CHUNK, HOOK_TIMEOUT = 3, 24, 30
RULES = "2"                          # raise it when rule code changes, so nothing stays marked clean under the older one
ZERO = re.compile(r"^0+$")
CREDENTIALS = tuple(autopush.CREDENTIALS) + (
    r"gh[osur]_[A-Za-z0-9]{20}", r"AIza[0-9A-Za-z_-]{35}", r"\bhf_[A-Za-z0-9]{30}", r"\bnpm_[A-Za-z0-9]{36}", r"\bglpat-[A-Za-z0-9_-]{20}",
    r"\bsk-(?:proj-)?[A-Za-z0-9_-]{40}", r"https?://[^\s/:@]{1,64}:[^\s/@]{4,}@")
LOOSE_PHONE = r"\+(?:65|86)[ -]?\d(?:[ -]?\d){7,10}(?!\d)"
SAMPLE_HOME = re.compile(r"/Users/(?:yourname|your-name|you|username|user|name|me|example|runner|Shared|X)(?![\w.-])")
HOST_MAIL = r"@[A-Za-z0-9.-]+\.(?:local|lan)\b"


def why(code) -> str:
    return i18n.t(f"server.publicgate.why.{code}")


def gh(*args, timeout=30):
    """(ok, parsed JSON or text) of the real gh, never the shim."""
    path = os.pathsep.join(p for p in [*os.environ.get("PATH", os.defpath).split(os.pathsep), *filetext.EXTRA_PATH] if p != str(SHIMS))
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout, env={**os.environ, "PATH": path})
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if p.returncode:
        return False, p.stdout + p.stderr
    try:
        return True, json.loads(p.stdout)
    except ValueError:
        return True, p.stdout


def public(slug, mirrors=None) -> bool:
    """Whether SLUG is (or must be treated as) public, asked now: only a clear "private" from GitHub is private."""
    if slug.lower() in {m.lower() for m in (mirrors if mirrors is not None else mirror_slugs())}:
        return True
    ok, d = gh("api", f"repos/{slug}")
    return not (ok and isinstance(d, dict) and d.get("private") is True)


def mirror_slugs() -> list:
    from .config import CONFIG_FILE
    try:
        return list((json.loads(Path(CONFIG_FILE).read_text()).get("autopush") or {}).get("public_mirrors") or [])
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------- state

@contextlib.contextmanager
def store(name, write=False):
    """A JSON object under HOME, read and written under one lock."""
    HOME.mkdir(parents=True, exist_ok=True)
    f = HOME / f"{name}.json"
    with open(HOME / f"{name}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        yield data
        if write:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(f)


def passed(slug, key) -> bool:
    with store("passes") as d:
        return key in d.get(slug.lower(), {})


def record(slug, keys):
    with store("passes", write=True) as d:
        mine = d.setdefault(slug.lower(), {})
        mine.update({k: round(time.time()) for k in keys})
        for k in sorted(mine, key=mine.get)[:-400]:
            del mine[k]


def event(slug, route, verdict):
    """One refusal, for the service to tell in chat (AutoPush.tick) and for `status`."""
    HOME.mkdir(parents=True, exist_ok=True)
    top = [{k: h[k] for k in ("at", "path", "why")} for h in (verdict["hits"] + verdict["gaps"])[:4]]
    row = {"at": time.time(), "slug": slug, "route": route, "hits": len(verdict["hits"]), "gaps": len(verdict["gaps"]), "top": top,
           "job": os.environ.get("DISPATCH_JOB", "")}
    with open(HOME / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def news(told, now=None) -> list:
    """Chat lines for refusals not told yet; TOLD ({key: time}, kept by the caller) is updated. One matter once in 6 h."""
    now, out = now or time.time(), []
    try:
        rows = [json.loads(l) for l in (HOME / "events.jsonl").read_text(encoding="utf-8").splitlines()[-200:]]
    except (OSError, ValueError):
        rows = []
    for r in rows:
        key = "gate|" + hashlib.sha1(json.dumps([r["slug"], r["route"], r["top"]]).encode()).hexdigest()[:12]
        if now - r["at"] > 86400 or r["at"] - told.get(key, 0) < 6 * 3600:
            continue
        told[key] = r["at"]
        top = i18n.t("server.autopush.sep").join(i18n.t("server.autopush.hit_item", v0=h["path"] or h["at"], why=h["why"]) for h in r["top"][:3])
        out.append(i18n.t("server.publicgate.refused", slug=r["slug"], route=i18n.t("server.publicgate.route." + r["route"]),
                          hits=r["hits"], gaps=r["gaps"], top=top))
    return out + sync_news(told, now)


def sync_news(told, now) -> list:
    """What the public mirror's sync did (dev/public/sync.py): what went out, or why it stopped, once each."""
    out = []
    try:
        rows = [json.loads(l) for l in (STATE_DIR / "publish" / "syncs.jsonl").read_text(encoding="utf-8").splitlines()[-20:]]
    except (OSError, ValueError):
        return out
    t = i18n.t
    for r in rows:
        kind, site = r.get("kind"), r.get("site") if isinstance(r.get("site"), dict) else {}
        key = f"pictures|{r['at']}" if kind else f"sync|{r.get('ref', '')[:9]}|{r['ok']}|{r.get('why', '')[:60]}"
        old = now - datetime.fromisoformat(r["at"]).timestamp() > 86400
        if r.get("dry") or old or key in told or not kind and r["ok"] and not r.get("files") and not site.get("pictures") and not site.get("trouble"):
            continue
        told[key] = now
        if kind:
            mins = r.get("late", 0) // 60
            out.append(t("server.publicgate.pictures_behind", what=t("server.publicgate.place." + r["what"]), mins=mins, why=r["why"][:300]) if kind == "behind" else
                       t("server.publicgate.pictures_caught_up", mins=mins, places=t("server.autopush.list_sep").join(
                           t("server.publicgate.place_count", place=t("server.publicgate.place." + p), n=len(r[p])) for p in ("public", "site") if r.get(p))))
            continue
        line = t("server.publicgate.sync_stopped", why=r["why"][:300]) if not r["ok"] else \
            t("server.publicgate.synced", files=r["files"], tip=r["tip"][:7], pictures=len(r["pictures"]), title=r["message"].splitlines()[0]) if r.get("files") else ""
        more = ""
        if site.get("pictures"):
            more = t("server.publicgate.site_done", n=len(site["pictures"]))
        elif site.get("trouble") or site.get("later"):
            more = t("server.publicgate.site_agent" if site.get("job") else "server.publicgate.site_waits", why=(site.get("trouble") or site["later"])[:200])
        out.append(" · ".join(x for x in (line, more) if x))
    return out


class Cache:
    """What was read out of a binary blob, and which blobs a rule set already found clean. Unread parts are never kept."""

    def __init__(self):
        HOME.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(HOME / "cache.db"), timeout=60, check_same_thread=False)
        self.db.execute("pragma journal_mode=wal")
        self.db.execute("create table if not exists texts (sha text primary key, body blob)")
        self.db.execute("create table if not exists clean (key text primary key)")

    def texts(self, sha):
        row = self.db.execute("select body from texts where sha=?", (f"{filetext.VERSION}:{sha}",)).fetchone()
        return [tuple(x) for x in json.loads(zlib.decompress(row[0]))] if row else None

    def keep(self, sha, texts):
        self.db.execute("insert or replace into texts values (?,?)", (f"{filetext.VERSION}:{sha}", zlib.compress(json.dumps(texts).encode())))

    def clean(self, key):
        return self.db.execute("select 1 from clean where key=?", (key,)).fetchone() is not None

    def mark(self, keys):
        self.db.executemany("insert or ignore into clean values (?)", [(k,) for k in keys])
        self.db.commit()


# ---------------------------------------------------------------- rules

class Rules:
    """What may not be public. `public_names` of the local file are no hits."""

    def __init__(self, slug="", strict=False):
        try:
            conf = json.loads(LOCAL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            conf = {}
        mine = (conf.get("repos") or {}).get(slug, {})
        self.slug, self.strict = slug, strict
        rx = lambda p, code, flags=0: (re.compile(p, flags), code, "@" in p and "://" not in p)
        self.deny = [rx(p, "credential") for p in CREDENTIALS]
        self.mirror = mirror_rules() if strict else None
        if not self.mirror:                      # the mirror applies these itself, with its own exceptions
            self.deny += [rx(p, "home" if p.startswith("/Users") else "phone" if "@" not in p and "0-9" in p else "personal")
                          for p in autopush.generic_patterns() if p not in CREDENTIALS]
            self.deny += [rx(p, "personal", re.I) for p in autopush.personal_patterns()]
        self.deny += [rx(p, "personal", re.I) for p in conf.get("deny") or []]
        self.deny += [rx(LOOSE_PHONE, "phone"), rx(HOST_MAIL, "host")]
        self.allow = [re.compile(p) for p in list(conf.get("public_names") or []) + list(mine.get("allow") or [])]
        stamp = [RULES, filetext.VERSION, slug, strict, [r.pattern for r, _, _ in self.deny], [r.pattern for r in self.allow],
                 self.mirror.stamp() if self.mirror else ""]
        self.key = hashlib.sha1(json.dumps(stamp).encode()).hexdigest()[:16]

    def path(self, path):
        if any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(Path(path).name, g) for g in autopush.PRIVATE_PATHS):
            yield "private_path", path, 0
        yield from self.text(path, "", path, plain=False)

    def text(self, text, part, path, plain=True):
        """(code, matched words, line number) of every hit in TEXT."""
        if text.startswith("\x00"):
            yield "gps", text[1:], 0
            return
        for rx in self.allow:
            text = rx.sub(" ", text)
        for rx, code, mail in self.deny:
            for m in (near_at(rx, text) if mail else rx.finditer(text)):
                if code == "phone" and (measured(text, m) or sample(m.group(0))) or code == "home" and SAMPLE_HOME.match(m.group(0) + text[m.end():m.end() + 20]):
                    continue
                yield code, m.group(0).strip()[:120], text.count("\n", 0, m.start()) + 1
        if self.mirror and plain:
            yield from self.mirror.judge(path, part, text)


def sample(words) -> bool:
    """A number nobody has: a fictional 555 one, six equal digits in a row, or counting up."""
    d = re.sub(r"\D", "", words)
    return bool(re.search(r"(\d)\1{5}|1234567", d) or re.match(r"1?\d{0,3}555[01]\d{6}$", d))


def measured(text, m) -> bool:
    """A digit run that is part of a decimal number or of a long hash is neither a phone number nor an account id."""
    run = re.search(r"\d{5,}", m.group(0))
    if not run:
        return False
    a, b = m.start() + run.start(), m.start() + run.end()
    while a > 0 and (text[a - 1].isalnum() or text[a - 1] == "." and text[max(0, a - 2):a - 1].isdigit()):
        a -= 1
    while b < len(text) and text[b].isalnum():
        b += 1
    token = text[a:b]
    return bool(re.fullmatch(r"\d*\.\d+(?:[eE]\d*)?", token)) or len(token) >= 24 and bool(re.fullmatch(r"(?=.*[a-fA-F])[0-9a-fA-F]+", token))


def near_at(rx, text, span=256):
    """An e-mail pattern is quadratic on a long base64 run, so it is tried only around each "@"."""
    at, end = text.find("@"), 0
    while at >= 0:
        m = rx.search(text, max(end, at - span), at + span)
        if m:
            yield m
            end = m.end()
        at = text.find("@", max(at + 1, end))


def mirror_rules():
    """dev/public/mirror.py (English only, no incident stamps, the product's old name, the private word list), where it exists."""
    d = str(WORKSPACE / "dev" / "public")
    if not Path(d, "mirror.py").is_file():
        return None
    if d not in sys.path:
        sys.path.insert(0, d)
    import mirror                                # noqa: E402
    return mirror


# ---------------------------------------------------------------- what a push adds

def blobs(repo, tips, have=()):
    """({blob: {path: commit}}, commits): every version of every file in TIPS' history that HAVE lacks, merges included, and
 the files as they stand at the tips."""
    new, notin = {}, ["--not", *have] if have else []
    raw = autopush.git(repo, "log", "--raw", "-m", "--root", "--no-abbrev", "--no-renames", "-z", "--format=%x01%H", *tips, *notin,
                       timeout=900, check=True)
    commit, meta, commits = "", None, []
    for tok in raw.split("\0"):
        tok = tok if meta else tok.lstrip("\n")
        if meta:
            mode, sha = meta
            if mode != "160000" and not ZERO.match(sha):
                new.setdefault(sha, {}).setdefault(tok, commit[:9])
            meta = None
        elif tok.startswith("\x01"):
            commit = tok[1:].strip()
            commits.append(commit)
        elif tok.startswith(":"):
            f = tok[1:].split()
            meta = (f[1], f[3])
    for tip in tips:
        for row in autopush.git(repo, "ls-tree", "-r", "-z", "--full-tree", tip, timeout=300, check=True).split("\0"):
            if row:
                (mode, _, sha), path = row.split("\t", 1)[0].split(), row.split("\t", 1)[1]
                if mode != "160000":
                    new.setdefault(sha, {}).setdefault(path, tip[:9])
    return new, sorted(set(commits))


class Objects:
    """Blob contents through one `git cat-file --batch`."""

    def __init__(self, repo):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.p = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)

    def __call__(self, sha):
        self.p.stdin.write(sha.encode() + b"\n")
        self.p.stdin.flush()
        head = self.p.stdout.readline().split()
        if len(head) < 3:
            raise RuntimeError(f"object {sha[:9]} missing")
        data = self.p.stdout.read(int(head[2]))
        self.p.stdout.read(1)
        return data

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=20)


def mask(text) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= 3 else t[:2] + "*" * min(8, len(t) - 3) + t[-1]


def print_of(code, words, path) -> str:
    """What accept remembers: these words in this file. The same words in another file are a new hit."""
    return hashlib.sha256(f"{code}|{path}|{' '.join(words.lower().split())}".encode()).hexdigest()[:20]


class Findings:
    def __init__(self):
        self.hits, self.gaps = {}, {}

    def hit(self, at, path, part, line, code, words):
        label = code if " " in code else why(code)
        self.hits.setdefault((path, part, code, words), {"at": at, "path": path, "part": part, "line": line, "code": code, "why": label,
                                                         "what": mask(words), "words": words, "id": print_of(code, words, path)})

    def gap(self, at, path, part, reason, ident):
        self.gaps.setdefault((ident, part), {"at": at, "path": path, "part": part, "why": i18n.t("server.publicgate.why.gap", reason=reason), "id": ident})

    def verdict(self, slug, **extra):
        with store("accepted") as d:
            known = d.get(slug.lower(), {})
        hits, gaps = list(self.hits.values()), list(self.gaps.values())
        open_hits = [h for h in hits if h["code"] == "credential" or h["id"] not in known]
        open_gaps = [g for g in gaps if g["id"][:20] not in known]
        return {"ok": not open_hits and not open_gaps, "hits": open_hits, "gaps": open_gaps,
                "accepted": len(hits) + len(gaps) - len(open_hits) - len(open_gaps), **extra}


def judge(rules, found, sha, texts, gaps, paths) -> bool:
    """Put every hit and gap of one file into FOUND; True when there was none."""
    clean = not gaps
    for path, at in paths.items():
        for part, text in texts:
            for code, words, line in rules.text(text, part, path):
                found.hit(at, path, part, line, code, words)
                clean = False
        for part, reason in gaps:
            found.gap(at, path, part, reason, sha[:20])
    return clean


def check(repo, tips, have=(), slug="", strict=False, progress=False) -> dict:
    """The verdict on pushing TIPS of REPO to a remote that already holds HAVE: {ok, hits, gaps, accepted, commits, files}.
 Raises when git itself fails, which every caller treats as a refusal."""
    rules, found, cache = Rules(slug, strict), Findings(), Cache()
    new, commits = blobs(repo, tips, have)
    for path, at in {p: at for paths in new.values() for p, at in paths.items()}.items():
        for code, words, _ in rules.path(path):
            found.hit(at, path, "", 0, code, words)
    people(repo, tips, have, rules, found)
    todo = [(sha, paths) for sha, paths in new.items() if not all(cache.clean(f"{rules.key}:{sha}:{p}") for p in paths)]
    read, done = Objects(repo), 0
    try:
        with ThreadPoolExecutor(WORKERS) as pool:
            for i in range(0, len(todo), CHUNK):
                jobs = []
                for sha, paths in todo[i:i + CHUNK]:
                    kept = cache.texts(sha)
                    data = None if kept is not None else read(sha)
                    plain = data is not None and filetext.is_plain(data)
                    jobs.append((sha, paths, plain, kept, None if kept is not None else pool.submit(filetext.read, data)))
                for sha, paths, plain, kept, job in jobs:
                    texts, gaps = (kept, []) if job is None else job.result()
                    if job is not None and not plain and not gaps:
                        cache.keep(sha, texts)
                    if judge(rules, found, sha, texts, gaps, paths):
                        cache.mark([f"{rules.key}:{sha}:{p}" for p in paths])
                done += len(jobs)
                if progress and (i // CHUNK) % 5 == 0:
                    print(f"  {done}/{len(todo)} files, {len(found.hits)} hit(s), {len(found.gaps)} unread", file=sys.stderr, flush=True)
    finally:
        read.close()
        cache.db.commit()
        cache.db.close()
    return found.verdict(slug, commits=len(commits), files=len(new))


def people(repo, tips, have, rules, found):
    """Authors, committers, messages and tag notes; the mirror also has one signature and one clock (UTC)."""
    notin = ["--not", *have] if have else []
    log_ = autopush.git(repo, "log", "--format=%x01%H%x00%an <%ae>%x00%cn <%ce>%x00%ad|%cd%x00%B", "--date=format:%z", *tips, *notin,
                        timeout=300, check=True)
    for row in log_.split("\x01")[1:]:
        sha, author, committer, zones, body = row.split("\0", 4)
        for part, text in (("author", author), ("committer", committer), ("commit message", body)):
            for code, words, line in rules.text(text, part, "", plain=part == "commit message"):
                found.hit(sha[:9], "", part, line, code, words)
        if rules.mirror:
            for code, words in rules.mirror.signature(author, committer, zones):
                found.hit(sha[:9], "", "author", 0, code, words)
    for tip in tips:
        if autopush.git(repo, "cat-file", "-t", tip).strip() == "tag":
            for code, words, line in rules.text(autopush.git(repo, "cat-file", "tag", tip), "tag", "", plain=False):
                found.hit(tip[:9], "", "tag", line, code, words)


# ---------------------------------------------------------------- files that are no repository

def listed(paths):
    for p in map(Path, paths):
        if p.is_dir():
            yield from ((f, f.relative_to(p).as_posix()) for f in sorted(p.rglob("*"))
                        if f.is_file() and not {".git", "node_modules", "__pycache__"} & set(f.relative_to(p).parts))
        else:
            yield p, p.name


def digest(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_files(paths, slug="", text="") -> dict:
    """The verdict on PATHS (and the words TEXT that go with them); files that pass are remembered by content."""
    rules, found, n, keys = Rules(slug), Findings(), 0, []
    for code, words, line in rules.text(text, "", "", plain=False):
        found.hit("text", "", "", line, code, words)
    for f, rel in listed(paths):
        n += 1
        sha = digest(f)
        keys.append("sha256:" + sha)
        for code, words, _ in rules.path(rel):
            found.hit("file", rel, "", 0, code, words)
        texts, gaps = filetext.read(f.read_bytes())
        judge(rules, found, sha, texts, gaps, {rel: "file"})
    missing = [str(p) for p in paths if not Path(p).exists()]
    for p in missing:
        found.gap("file", p, "", "missing", p[:20])
    v = found.verdict(slug, commits=0, files=n)
    if v["ok"] and keys:
        record("files", keys)
    return v


def files_passed(paths) -> bool:
    rows = list(listed(paths))
    return bool(rows) and all(Path(p).exists() for p in paths) and all(passed("files", "sha256:" + digest(f)) for f, _ in rows)


# ---------------------------------------------------------------- GitHub's own copy

def local_clone(slug):
    for g in [WORKSPACE, *sorted(WORKSPACE.parent.glob("*")), *sorted(WORKSPACE.parent.glob("*/*"))]:
        if (g / ".git").is_dir() and autopush.slug(autopush.git(g, "remote", "get-url", "origin").strip()).lower() == slug.lower():
            return g
    return None


def fetch(slug) -> Path:
    """A bare copy of everything GitHub serves for SLUG (pull-request heads too), borrowing a local clone's objects."""
    bare = HOME / "repos" / (slug.replace("/", "--") + ".git")
    if not bare.exists():
        bare.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        near = local_clone(slug)
        if near:
            common = autopush.git(near, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
            (bare / "objects/info/alternates").write_text(common + "/objects\n")
    rc, out = autopush.git_rc(bare, "fetch", "-q", "--prune", f"https://github.com/{slug}.git", "+refs/*:refs/*", timeout=3600)
    if rc:
        raise RuntimeError(f"fetch {slug}: {out[-200:]}")
    return bare


def refs(repo) -> list:
    return sorted(set(autopush.git(repo, "for-each-ref", "--format=%(objectname)").split()))


def strict_for(slug, repo=None) -> bool:
    return slug.lower() in {m.lower() for m in mirror_slugs()} or bool(repo and (Path(repo) / ".public-mirror").exists())


class Busy(Exception):
    """Another process is checking this repository right now."""


def check_remote(slug, progress=False, wait=True) -> dict:
    """The verdict on all GitHub shows of SLUG: every ref's whole history, description, releases with their files. One
 process per repository: a first look at a large one takes hours, and what it read is remembered."""
    HOME.mkdir(parents=True, exist_ok=True)
    with open(HOME / f"check-{slug.replace('/', '--')}.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Busy(slug)
        return _check_remote(slug, progress)


def free(slug):
    """Raise Busy while SLUG is being checked as a whole: a push in the meantime would read the same hours of it again."""
    f = HOME / f"check-{slug.replace('/', '--')}.lock"
    if f.exists():
        with open(f, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy(i18n.t("prompts.publicgate.busy", slug=slug))


def _check_remote(slug, progress) -> dict:
    bare = fetch(slug)
    tips = refs(bare)
    v = check(bare, tips, slug=slug, strict=strict_for(slug), progress=progress) if tips else Findings().verdict(slug, commits=0, files=0)
    ok, d = gh("api", f"repos/{slug}")
    ok2, rel = gh("api", f"repos/{slug}/releases?per_page=100")
    if not ok or not ok2:
        v["gaps"].append({"at": "", "path": slug, "part": "releases", "why": i18n.t("server.publicgate.why.gap", reason="GitHub did not answer"), "id": "api"})
    else:
        words = "\n".join(str(d.get(k) or "") for k in ("description", "homepage")) + "\n" + "\n".join(f"{r.get('name')}\n{r.get('body')}" for r in rel)
        with tempfile.TemporaryDirectory(prefix="gate-rel-") as t:
            for r in rel:
                if r.get("assets"):
                    subprocess.run(["gh", "release", "download", r["tag_name"], "-R", slug, "-D", str(Path(t) / str(r["id"]))], capture_output=True, timeout=900)
            got = check_files([t], slug, words)
        have = sum(1 for _ in listed([t])) if Path(t).exists() else got["files"]
        if have < sum(len(r.get("assets") or []) for r in rel):
            got["gaps"].append({"at": "", "path": slug, "part": "releases", "why": i18n.t("server.publicgate.why.gap", reason="an asset could not be downloaded"), "id": "asset"})
        v["hits"] += got["hits"]
        v["gaps"] += got["gaps"]
    v["ok"], v["tips"] = not v["hits"] and not v["gaps"], tips
    if v["ok"]:
        record(slug, tips)
    return v


def accept(slug, note, gap="") -> int:
    """Stop blocking on what GitHub already shows of SLUG (a credential always blocks), or on one unreadable part by its id."""
    if gap:
        rows = {gap[:20]: note}
    else:
        v = check_remote(slug)
        rows = {x["id"][:20]: f"{x['path'] or x['at']} {x['part']}: {x['why']}" for x in v["hits"] + v["gaps"] if x.get("code") != "credential"}
        left = [h for h in v["hits"] if h["code"] == "credential"]
        if not left:
            record(slug, v["tips"])
    with store("accepted", write=True) as d:
        mine = d.setdefault(slug.lower(), {})
        for k, what in rows.items():
            mine.setdefault(k, {"what": what, "note": note, "at": datetime.now().isoformat(timespec="seconds")})
    return len(rows)


def watch(slugs=None) -> list:
    """The backstop of every autopush round: a repository that became public, a public tip or release the gate never passed.
 Returns the slugs checked; a refusal is an event like any other."""
    if slugs is None:
        ok, rows = gh("repo", "list", "--visibility", "public", "--limit", "300", "--json", "nameWithOwner,isArchived")
        if not ok:
            return []
        slugs = [r["nameWithOwner"] for r in rows]
    with store("watch") as d:
        seen = dict(d)
    looked = []
    for slug in slugs:
        rc, out = autopush.git_rc(WORKSPACE, "ls-remote", f"https://github.com/{slug}.git", timeout=60)
        ok, rel = gh("api", f"repos/{slug}/releases?per_page=100")
        if rc or not ok:
            continue
        now = sorted({l.split("\t")[0] for l in out.splitlines() if "\t" in l and not l.endswith("^{}") and not l.endswith("\tHEAD")})
        mark = hashlib.sha1(json.dumps([now, [[r["id"], r.get("body"), [a["id"] for a in r.get("assets") or []]] for r in rel]]).encode()).hexdigest()
        if seen.get(slug) == mark:
            continue
        if slug in seen and not rel and all(passed(slug, s) for s in now):
            seen[slug] = mark
            continue
        looked.append(slug)
        try:
            v = check_remote(slug, wait=False)
        except Busy:
            continue
        except Exception as e:                   # noqa: BLE001 an unfinished check is told, and tried again next round
            v = {"hits": [], "gaps": [{"at": "", "path": slug, "why": str(e)[:160]}]}
        if v["hits"] or v["gaps"]:
            event(slug, "online" if slug in seen else "new_public", v)
        if "tips" in v:
            seen[slug] = mark
    with store("watch", write=True) as d:
        d.clear()
        d.update(seen)
    return looked


# ---------------------------------------------------------------- git push

def gate_push(repo, url, updates) -> dict:
    """The verdict on one push: UPDATES = [(local ref, local sha, remote ref, remote sha)]; {"ok": True, "private": True} at once
 for a private repository. A pass is recorded for the tips."""
    slug = autopush.slug(url)
    tips = sorted({u[1] for u in updates if not ZERO.match(u[1])})
    if not slug or not tips:
        return {"ok": True, "hits": [], "gaps": [], "slug": slug}
    strict = strict_for(slug, repo)
    if not strict and not public(slug):
        return {"ok": True, "private": True, "hits": [], "gaps": [], "slug": slug}
    if all(passed(slug, t) for t in tips):
        return {"ok": True, "hits": [], "gaps": [], "slug": slug}
    free(slug)
    rc, out = autopush.git_rc(repo, "ls-remote", url, timeout=60)
    there = {l.split("\t")[0] for l in out.splitlines() if "\t" in l and not l.endswith("^{}")} if rc == 0 else set()
    have = sorted(s for s in there | {u[3] for u in updates if not ZERO.match(u[3])} if autopush.has(repo, s))
    v = {**check(repo, tips, have, slug, strict), "slug": slug}
    refnames = Findings()
    for u in updates:
        for code, words, _ in Rules(slug).text(u[2], "ref", "", plain=False):
            refnames.hit(u[1][:9], u[2], "ref", 0, code, words)
    v["hits"] += refnames.verdict(slug)["hits"]
    v["ok"] = not v["hits"] and not v["gaps"]
    if v["ok"]:
        record(slug, tips)
    else:
        event(slug, "push", v)
    return v


def lines(v, show=False, limit=40) -> list:
    """One line per file and reason, with how often; credentials first."""
    by = {}
    for h in sorted(v["hits"], key=lambda h: h["code"] != "credential") + v["gaps"]:
        by.setdefault((h["path"], h["part"], h["why"]), []).append(h)
    out = []
    for (path, part, reason), hs in by.items():
        words = sorted({h["words" if show else "what"] for h in hs if h.get("what")})
        out.append(f"{hs[0]['at']} {path or '-'}{':' + str(hs[0]['line']) if hs[0].get('line') else ''}{f' [{part}]' if part else ''} {reason}"
                   + (f" x{len(hs)}" if len(hs) > 1 else "") + (": " + ", ".join(words[:6]) if words else f" (id {hs[0]['id']})"))
    return out[:limit] + ([f"... {len(out) - limit} more"] if len(out) > limit else [])


def pre_push(url) -> int:
    updates = [tuple(l.split()) for l in sys.stdin.read().splitlines() if len(l.split()) == 4]
    try:
        v = gate_push(Path.cwd(), url, updates)
    except Busy as e:                            # nothing is wrong yet, so nobody is told
        print(e, file=sys.stderr)
        return 1
    except Exception as e:                       # noqa: BLE001 no verdict, no push
        v = {"ok": False, "slug": autopush.slug(url), "hits": [], "gaps": [{"at": "", "path": "", "part": "", "why": f"{type(e).__name__}: {str(e)[:200]}", "id": ""}]}
        event(v["slug"], "push", v)
    if v["ok"]:
        return 0
    print(i18n.t("prompts.publicgate.push", slug=v["slug"], hits=len(v["hits"]), gaps=len(v["gaps"])), *lines(v), sep="\n  ", file=sys.stderr)
    return 1


def install(remove=False):
    """The git hook of every repository of this Mac, as configuration (git 2.54+): it runs beside a repository's own hooks,
 whatever its core.hooksPath. `git config --global --remove-section hook.publicgate` undoes it."""
    git = lambda *a: subprocess.run(["git", "config", "--global", *a], capture_output=True, text=True)
    git("--remove-section", f"hook.{HOOK_NAME}")
    if not remove:
        cmd = f"/usr/bin/env -u PYTHONPATH {sys.executable} '{Path(__file__).resolve()}' pre-push"
        git(f"hook.{HOOK_NAME}.event", "pre-push")
        git(f"hook.{HOOK_NAME}.command", cmd)
    return git("--get-regexp", r"^hook\.publicgate").stdout.strip()


# ---------------------------------------------------------------- what agents run: PreToolUse hook and gh shim

API_WRITES = re.compile(r"/(releases|contents|git/(?:refs|blobs|trees|commits|tags)|pages|issues|pulls|comments)\b|\bgists\b|\buser/repos\b|/repos$|/generate$")
GOING_PUBLIC = re.compile(r"[\"']?private[\"']?\s*[=:]\s*[\"']?false|[\"']?visibility[\"']?\s*[=:]\s*[\"']?public", re.I)
MCP = re.compile(r"^mcp__github__(create_or_update_file|push_files|create_repository|issue_write|add_issue_comment|create_pull_request|update_pull_request"
                 r"|add_comment_to_pending_review|add_reply_to_pull_request_comment|pull_request_review_write|fork_repository|delete_file)$")
VALUED = {"-R", "--repo", "-t", "--title", "-n", "--notes", "-F", "--notes-file", "--target", "--notes-start-tag", "--discussion-category", "-b", "--body",
          "--body-file", "-d", "--desc", "-f", "--filename", "--visibility", "--description", "--homepage", "-H", "--head", "-B", "--base", "-l", "--label",
          "-a", "--assignee", "-m", "--milestone", "--tag", "-X", "--method", "--field", "--raw-field", "--input", "--header", "-q", "--jq", "--template"}


def opts(words):
    """({option: [values]}, positional words) of a gh command line."""
    got, rest, i = {}, [], 0
    valued = VALUED - ({"-d"} if words and words[0] in ("release", "pr") else set())      # there -d means draft
    while i < len(words):
        w = words[i]
        if w.startswith("-") and w != "-":
            name, eq, val = w.partition("=") if w.startswith("--") else (w[:2], w[2:], w[2:].lstrip("="))
            if not eq and name in valued and i + 1 < len(words):
                i += 1
                val = words[i]
            got.setdefault(name, []).append(val)
        else:
            rest.append(w)
        i += 1
    return got, rest


def slug_of(word, cwd):
    if word and "/" in word:
        return autopush.slug(word) or "/".join(word.split("/")[-2:])
    s = autopush.slug(autopush.git(cwd, "remote", "get-url", "origin").strip())
    return f"{s.split('/')[0]}/{word}" if word and s else s


def deny(key, **kw):
    return i18n.t(f"prompts.publicgate.{key}", me=f"{sys.executable} {Path(__file__).resolve()}", **kw)


def words_ok(text, slug):
    """None, or the refusal for words about to be posted."""
    v = check_files([], slug, text)
    return None if v["ok"] else deny("words", slug=slug, list="\n".join(lines(v)))


def repo_ready(slug, run):
    """None once everything GitHub holds of SLUG passed the gate; RUN checks it right here (the shim), else it is refused
 with the command to run first (a hook that takes long is dropped, and a dropped hook lets the call through)."""
    rc, out = autopush.git_rc(WORKSPACE, "ls-remote", f"https://github.com/{slug}.git", timeout=15)
    now = {l.split("\t")[0] for l in out.splitlines() if "\t" in l and not l.endswith("^{}")}
    if rc == 0 and now and all(passed(slug, s) for s in now):
        return None
    if run:
        v = check_remote(slug, progress=True)
        if v["ok"]:
            return None
        event(slug, "visibility", v)
        return deny("repo_hits", slug=slug, list="\n".join(lines(v)))
    return deny("repo_first", slug=slug)


def files_ready(paths, slug, run, text=""):
    got = words_ok(text, slug) if text else None
    if got or not paths or files_passed(paths):
        return got
    if run:
        v = check_files(paths, slug)
        if v["ok"]:
            return None
        event(slug, "release", v)
        return deny("file_hits", slug=slug, list="\n".join(lines(v)))
    return deny("files_first", files=" ".join(json.dumps(str(p)) for p in paths))


def gh_call(words, cwd, run=False):
    """None, or why `gh WORDS` may not go out."""
    o, pos = opts(words)
    if len(pos) < 1:
        return None
    noun, verb, rest = pos[0], pos[1] if len(pos) > 1 else "", pos[2:]
    at = lambda p: Path(cwd, os.path.expanduser(p))
    told = lambda *names: "\n".join(v for n in names for v in o.get(n, []))
    read = lambda *names: "".join(at(v).read_text(errors="replace") for n in names for v in o.get(n, []) if v != "-" and at(v).is_file())
    repo = slug_of((o.get("-R") or o.get("--repo") or [""])[0], cwd)
    if noun == "repo" and verb == "edit" and "public" in [v.lower() for v in o.get("--visibility", [])]:
        return repo_ready(slug_of(rest[0] if rest else "", cwd), run)
    if noun == "repo" and verb == "edit" and public(slug_of(rest[0] if rest else "", cwd)):
        return words_ok(told("--description", "-d", "--homepage", "-h"), slug_of(rest[0] if rest else "", cwd))
    if noun == "repo" and verb == "create" and "--public" in o:
        return deny("create_private")
    if noun == "release" and verb in ("create", "upload", "edit"):
        if not public(repo):
            return None
        files = [at(p.split("#")[0]) for p in (rest[1:] if verb != "edit" else [])]
        return files_ready(files, repo, run, told("--title", "-t", "--notes", "-n") + read("--notes-file", "-F")) or \
            (repo_ready(repo, run) if verb == "create" else None)
    if noun == "gist" and verb in ("create", "edit"):
        files = rest if verb == "create" else rest[1:] + o.get("-a", []) + o.get("--add", [])
        return files_ready([at(p) for p in files], "gist", run, told("-d", "--desc")) if files and "-" not in files else deny("gist_files")
    if noun in ("issue", "pr") and verb in ("create", "comment", "edit", "review", "close", "merge"):
        text = told("--title", "-t", "--body", "-b", "--subject") + read("--body-file", "-F")
        return words_ok(text, repo) if text and public(repo) else None
    if noun == "api":
        return api_call(verb, o, " ".join(words))
    return None


def api_call(url, o, whole):
    method = (o.get("-X") or o.get("--method") or ["POST" if any(k in o for k in ("-f", "-F", "--field", "--raw-field", "--input")) else "GET"])[-1].upper()
    if method in ("GET", "HEAD", "DELETE"):
        return None
    return api_write(url, whole, unseen="--input" in o)


def api_write(url, whole, unseen=False):
    """A write to GitHub's API: going public and publishing content have gated ways of their own; a private repository is free."""
    slug = (re.search(r"repos/([^/\s\"']+/[^/\s\"'?]+)", url) or [None, ""])[1]
    if GOING_PUBLIC.search(whole) or not slug and API_WRITES.search(url) or unseen and re.fullmatch(r"/?repos/[^/]+/[^/]+/?", url):
        return deny("api")
    return deny("api") if slug and API_WRITES.search(url) and public(slug) else None


def git_push(words, cwd, env=""):
    """None, or why this `git push` may not skip the hook. Plain pushes are the git hook's own matter."""
    flat = " ".join(words)
    off = re.search(r"hook\.publicgate|GIT_CONFIG_(?:COUNT|GLOBAL|NOSYSTEM|PARAMETERS)", f"{env} {flat}")
    if "config" in words[:4] and re.search(r"hook\.publicgate", flat) and not re.search(r"--get|--list|-l\b", flat):
        return deny("hook_off")
    if "push" not in words:
        return None
    args = words[words.index("push") + 1:]
    if not off and not any(a == "--no-verify" for a in args):
        return None
    for i, w in enumerate(words[:words.index("push")]):
        cwd = Path(cwd, os.path.expanduser(words[i + 1])) if w == "-C" else cwd
    pos = [a for a in args if not a.startswith("-")]
    url = pos[0] if pos and re.search(r"[:/]", pos[0]) else autopush.git(cwd, "remote", "get-url", pos[0] if pos else "origin").strip()
    slug = autopush.slug(url)
    if not slug or not public(slug):
        return None
    srcs = [p.lstrip("+").split(":")[0] for p in pos[1:]] or ["HEAD"]
    tips = [autopush.git(cwd, "rev-parse", "--verify", "-q", s).strip() for s in srcs if s]
    return None if tips and all(t and passed(slug, t) for t in tips) else deny("no_verify", slug=slug)


def package(words, cwd):
    """The folder or files a package / site command would publish, else None."""
    name, rest = os.path.basename(words[0]), words[1:]
    if name in ("npx", "bunx") and rest:
        name, rest = rest[0].split("@")[0], rest[1:]
    verb = " ".join(rest[:2])
    if name in ("npm", "pnpm", "yarn", "cargo", "poetry", "uv") and rest[:1] == ["publish"] and "--dry-run" not in rest:
        return [Path(cwd)]
    if name == "twine" and rest[:1] == ["upload"]:
        return [q for p in rest[1:] if not p.startswith("-") for q in (sorted(Path(cwd).glob(p)) or [Path(cwd, p)])]
    if verb == "pages deploy" and name == "wrangler" or name in ("vercel", "netlify", "surge", "gh-pages") and not {"--version", "login", "whoami", "ls"} & set(rest):
        dirs = [Path(cwd, p) for p in rest if not p.startswith("-") and Path(cwd, p).is_dir()]
        return dirs or [Path(cwd)]
    return None


def shell(command, cwd, depth=0):
    """None, or why a shell command may not run. Words inside quotes and heredocs are data, not commands."""
    if not MENTION.search(command) or depth > 3:
        return None
    sys.path.append(str(WORKSPACE / "tenthlegion" / "dispatch"))
    from procguard import segments
    from settingsguard import HEREDOC, SHELLS, unwrapped
    bodies = [(m.group(1), m.group(5)) for m in HEREDOC.finditer(command)]
    for head, body in bodies:
        runs = unwrapped((re.split(r"[;|&(]\s*", head.strip())[-1].split() or [""]))
        if runs and os.path.basename(runs[0]) in SHELLS:
            got = shell(body, cwd, depth + 1)
            if got:
                return got
    flat = HEREDOC.sub(lambda m: f"{m.group(1)} {m.group(4)}\n", command)
    try:
        parts = segments(flat)
    except ValueError:
        return deny("unreadable") if re.search(r"\bgh\s+(repo\s+(edit|create)|release|gist)|--no-verify", flat) else None
    for part in parts:
        words = unwrapped(part)
        if not words:
            continue
        name = os.path.basename(words[0])
        got = None
        if name == "cd" and len(words) > 1:
            cwd = Path(cwd, os.path.expanduser(words[1]))
        elif name in SHELLS and "-c" in words and words.index("-c") + 1 < len(words):
            got = shell(words[words.index("-c") + 1], cwd, depth + 1)
        elif name in SHELLS and len(words) > 1 and Path(cwd, words[1]).is_file() and Path(cwd, words[1]).stat().st_size < 1 << 20:
            got = shell(Path(cwd, words[1]).read_text(errors="replace"), cwd, depth + 1)
        elif name == "gh":
            got = gh_call(words[1:], cwd)
        elif name == "git":
            got = git_push(words, cwd, flat)
        elif name in ("curl", "wget", "http", "https", "xh") and re.search(r"(?:api|uploads)\.github\.com", " ".join(words)):
            whole = " ".join(words)
            if re.search(r"-X\s*(?:POST|PUT|PATCH)|--request[ =](?:POST|PUT|PATCH)|\s(?:-d|--data\S*|--json|-F|-T|--form|--upload-file|--post-\w+)\b|\b(?:POST|PUT|PATCH)\b", whole):
                got = api_write(next((w for w in words if "github.com" in w), ""), whole, unseen=bool(re.search(r"(?:-d|--data\S*)\s*@", whole)))
        else:
            out = package(words, cwd)
            got = files_ready(out, "package", False) if out else None
        if got:
            return got
    return None


def mcp(tool, inp):
    """The GitHub MCP's writes: their words and files are in the call itself."""
    what = tool.rsplit("__", 1)[1]
    if what == "create_repository":
        return None if inp.get("private") is True else deny("create_private")
    slug = f"{inp.get('owner', '')}/{inp.get('repo', '')}"
    if what in ("fork_repository", "delete_file") and not inp.get("message") or not public(slug):
        return None
    files = inp.get("files") or ([{"path": inp.get("path", ""), "content": inp["content"]}] if inp.get("content") else [])
    rest = {k: v for k, v in inp.items() if k not in ("files", "content", "owner", "repo")}
    text = "\n".join([*(f"{f.get('path')}\n{f.get('content')}" for f in files), *(str(v) for v in rest.values() if isinstance(v, str))])
    with tempfile.TemporaryDirectory(prefix="gate-mcp-") as t:
        for n, f in enumerate(files):
            (Path(t) / f"{n}").write_text(str(f.get("content") or ""), encoding="utf-8")
        v = check_files([t] if files else [], slug, text)
    if any(p for f in files for p in Rules(slug).path(str(f.get("path") or ""))):
        return deny("words", slug=slug, list=why("private_path"))
    return None if v["ok"] else deny("words", slug=slug, list="\n".join(lines(v)))


def hook() -> int:
    """PreToolUse: deny with the reason, or say nothing. A failure while judging a publishing call denies it."""
    raw = sys.stdin.read() if RAW is None else RAW
    try:
        p = json.loads(raw)
    except ValueError:
        return 0
    tool, inp, cwd = p.get("tool_name") or "", p.get("tool_input") or {}, p.get("cwd") or os.getcwd()
    try:
        reason = shell(str(inp.get("command") or ""), cwd) if tool == "Bash" else mcp(tool, inp) if MCP.match(tool) else None
    except Exception as e:                       # noqa: BLE001
        text = str(inp.get("command") or "")
        risky = tool != "Bash" or re.search(r"visibility|\brelease\b|\bgist\b|--public|--no-verify|api\.github|publish", text)
        reason = deny("failed", error=f"{type(e).__name__}: {str(e)[:160]}") if risky else None
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}},
                         ensure_ascii=False))
    return 0


def merge(hooks: dict, python: str) -> dict:
    """Add the hook to a --settings hooks object (dispatch/inbox.py, core/claude.py)."""
    row = {"type": "command", "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).resolve()))} hook", "timeout": HOOK_TIMEOUT}
    hooks.setdefault("PreToolUse", []).append({"matcher": "Bash|mcp__github__.*", "hooks": [row]})
    return hooks


def shim(words) -> int:
    """tools/shims/gh asks here before the real gh runs, so a script an agent starts meets the same gate."""
    try:
        reason = gh_call(words, Path.cwd(), run=True)
    except Exception as e:                       # noqa: BLE001
        reason = deny("failed", error=f"{type(e).__name__}: {str(e)[:160]}")
    if reason:
        print(reason, file=sys.stderr)
    return 1 if reason else 0


# ---------------------------------------------------------------- CLI

def status():
    with store("passes") as d:
        for slug, rows in sorted(d.items()):
            last = max(rows.values(), default=0)
            print(f"passed   {slug:34} {len(rows)} tip(s), last {datetime.fromtimestamp(last):%m-%d %H:%M}")
    with store("accepted") as d:
        for slug, rows in sorted(d.items()):
            print(f"accepted {slug:34} {len(rows)} already public")
    with contextlib.suppress(OSError):
        for l in (HOME / "events.jsonl").read_text().splitlines()[-8:]:
            r = json.loads(l)
            print(f"refused  {r['slug']:34} {datetime.fromtimestamp(r['at']):%m-%d %H:%M} {r['route']}: {r['hits']} hit(s), {r['gaps']} unread")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["hook"]:
        return hook()
    if argv[:1] == ["gh"]:
        return shim(argv[1:])
    if argv[:1] == ["pre-push"]:
        return pre_push(argv[2] if len(argv) > 2 else argv[-1])
    ap = argparse.ArgumentParser(prog="publicgate", description="the one privacy gate of everything public")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("repo")
    r.add_argument("what")
    r.add_argument("--show", action="store_true", help="the words themselves, not masked (this terminal only)")
    r.add_argument("--json")
    f = sub.add_parser("files")
    f.add_argument("paths", nargs="+")
    f.add_argument("--slug", default="")
    f.add_argument("--show", action="store_true")
    a = sub.add_parser("accept")
    a.add_argument("slug")
    a.add_argument("--note", required=True)
    a.add_argument("--gap", default="")
    for name in ("status", "watch", "install", "uninstall"):
        sub.add_parser(name)
    a = ap.parse_args(argv)
    if a.cmd == "status":
        status()
    elif a.cmd == "watch":
        print("\n".join(watch()) or "nothing new")
    elif a.cmd in ("install", "uninstall"):
        print(install(remove=a.cmd == "uninstall"))
    elif a.cmd == "accept":
        print(f"{accept(a.slug, a.note, a.gap)} accepted for {a.slug}")
    else:
        try:
            if a.cmd == "files":
                v = check_files(a.paths, a.slug)
            elif Path(a.what).is_dir():
                s = autopush.slug(autopush.git(a.what, "remote", "get-url", "origin").strip())
                v = check(a.what, [t for t in [autopush.git(a.what, "rev-parse", "HEAD").strip()] if t], slug=s, strict=strict_for(s, a.what), progress=True)
            else:
                v = check_remote(a.what, progress=True)
        except Exception as e:                   # noqa: BLE001
            print(f"not checked: {type(e).__name__}: {e}")
            return 2
        if getattr(a, "json", None):
            Path(a.json).write_text(json.dumps(v, ensure_ascii=False, indent=1))
        print(f"{'PASS' if v['ok'] else 'REFUSED'}: {v['files']} file version(s), {v['commits']} commit(s), {len(v['hits'])} hit(s), "
              f"{len(v['gaps'])} unread, {v['accepted']} accepted before", *lines(v, a.show), sep="\n  ")
        return 0 if v["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
