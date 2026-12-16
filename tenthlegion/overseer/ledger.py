# SPDX-License-Identifier: MIT
"""The ledger's store: one JSON file per matter the user handed over, nothing that another module already records.

Design: dev/plan/2026-12-15-tenthlegion-overseer-design.md. Dispatch status, resume chains, freezes and held steps are never
copied here: view.py reads them live. Every write is a read-modify-write under one file lock, lands by an atomic
replace and keeps the previous version in bak/; an unreadable file is restored from there and kept in corrupt/.
A requirement is `met` only with a proof {at, how, result, ref} whose reference code can find. That something exists
(a file, a commit, a page) makes it `claimed`, "produced, to be checked": `met` also needs `asked`, his own words on it,
and `shown`, what the opened result shows, so a README or a setup made another way than he said is never reported as
done (11:23). Only a probe, a chat answer or a command's read-back stands without them. A matter
closes only when every requirement is met or void. Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock

ROOT = TENTHLEGION.parent
VERSION = 1
STATES = ("open", "claimed", "met", "him", "void")
SETTLED = ("met", "void")
REF = re.compile(r"^(commit|msg|job|file|url|cmd):\S")
WORDS_MAX, LOG_MAX, TITLE_MAX, REQ_MAX = 400, 40, 48, 160
ARCHIVE_DAYS = 3
MIGRATE = {}                    # {from_version: fn(item) -> item of the next version}
_mutex, _held = threading.RLock(), threading.local()


class LedgerError(ValueError):
    pass


def state_dir() -> Path:
    return jvhome.state()


def home() -> Path:
    return Path(os.environ.get("TENTHLEGION_OVERSEER_DIR") or state_dir() / "overseer")


def now_iso(ts=None) -> str:
    return datetime.fromtimestamp(ts or time.time(), localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def ts_of(iso) -> float:
    try:
        return datetime.fromisoformat(str(iso)[:19]).replace(tzinfo=localtz.STORE).timestamp()
    except ValueError:
        return 0.0


@contextmanager
def locked():
    """One lock for every writer in every process; re-entrant within a thread."""
    with _mutex:
        if getattr(_held, "n", 0):
            _held.n += 1
            try:
                yield
            finally:
                _held.n -= 1
            return
        home().mkdir(parents=True, exist_ok=True)
        with open(home() / "lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            _held.n = 1
            try:
                yield
            finally:
                _held.n = 0
                fcntl.flock(fh, fcntl.LOCK_UN)


def write_json(path: Path, data, backup=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        bak = home() / "bak" / path.name
        bak.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, str(bak) + ".tmp")
        os.replace(str(bak) + ".tmp", bak)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _shape(it) -> bool:
    return isinstance(it, dict) and bool(it.get("id")) and isinstance(it.get("v"), int) \
        and all(isinstance(it.get(k), list) for k in ("said", "reqs", "jobs"))


def _upgrade(it):
    while it["v"] < VERSION and it["v"] in MIGRATE:
        it = MIGRATE[it["v"]](it)
    return it


def _restore(path: Path):
    """PATH cannot be read: keep it in corrupt/, bring back its previous version, note it in meta for one chat line."""
    with locked():
        it = read_json(path)
        if _shape(it):                                  # another thread restored it meanwhile
            return _upgrade(it)
        keep = home() / "corrupt" / f"{path.stem}-{int(time.time())}.json"
        keep.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            os.replace(path, keep)
        old = read_json(home() / "bak" / path.name)
        ok = _shape(old)
        if ok:
            write_json(path, old)
        edit_meta(lambda m: m.setdefault("damaged", []).append({"id": path.stem, "at": now_iso(), "restored": ok}))
        return _upgrade(old) if ok else None


def _path(mid) -> Path:
    if not re.fullmatch(r"M\d{4,}", str(mid or "")):
        raise LedgerError(f"no such matter: {mid}")
    live = home() / "items" / f"{mid}.json"
    if live.exists():
        return live
    old = list((home() / "archive").glob(f"*/{mid}.json"))
    if old:
        return old[0]
    if (home() / "bak" / live.name).exists():
        return live                                     # the file vanished: load restores it
    raise LedgerError(f"no such matter: {mid}")


def load(mid) -> dict:
    p = _path(mid)
    it = read_json(p)
    it = _upgrade(it) if _shape(it) else _restore(p)
    if it is None:
        raise LedgerError(f"{mid} is damaged and has no earlier version (kept in {home() / 'corrupt'})")
    return it


def live_ids() -> list:
    d = home() / "items"
    return sorted((p.stem for p in d.glob("M*.json")), key=lambda s: int(s[1:])) if d.is_dir() else []


def items() -> list:
    """Every matter not archived yet, oldest first; a file beyond repair is skipped (it was reported)."""
    out = []
    for mid in live_ids():
        try:
            out.append(load(mid))
        except LedgerError:
            continue
    return out


def meta() -> dict:
    m = read_json(home() / "meta.json", {})
    return m if isinstance(m, dict) else {}


def edit_meta(fn):
    with locked():
        m = meta()
        out = fn(m)
        write_json(home() / "meta.json", m)
        return out


# ---------------------------------------------------------------- rules every write passes

def message(msg_id, files=None):
    """The chat row MSG_ID from the conversation logs, or None."""
    web = state_dir() / "web"
    needle = f'"{msg_id}"'
    for f in files or [web / "chat.jsonl"] + sorted((web / "conv").glob("*.jsonl")):
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    if needle in line[:200]:
                        row = json.loads(line)
                        if row.get("id") == msg_id:
                            return row
        except (OSError, ValueError):
            continue
    return None


def ref_ok(ref, cwd=None) -> bool:
    """Whether REF points at something that exists: a commit on the repository's HEAD, a message, a job, a file."""
    if not REF.match(ref or ""):
        return False
    kind, what = ref.split(":", 1)
    if kind == "commit":
        h, _, repo = what.partition("@")
        if not re.fullmatch(r"[0-9a-f]{7,40}", h):
            return False
        where = os.path.expanduser(repo) or str(cwd or ROOT)
        return os.path.isdir(where) and subprocess.run(
            ["git", "-C", where, "merge-base", "--is-ancestor", h, "HEAD"], capture_output=True, timeout=30).returncode == 0
    if kind == "msg":
        return message(what) is not None
    if kind == "job":
        return (state_dir() / "dispatch" / f"{what}.json").exists()
    if kind == "file":
        return Path(os.path.expanduser(what)).exists()
    return what.startswith("https://") if kind == "url" else True


def check(it):
    """Refuse a record that would make the ledger lie."""
    if not str(it.get("title") or "").strip():
        raise LedgerError("a matter needs a title")
    if not it["reqs"]:
        raise LedgerError("a matter needs at least one requirement")
    for r in it["reqs"]:
        if r.get("state") not in STATES or not str(r.get("text") or "").strip():
            raise LedgerError(f"requirement {r.get('n')}: bad state or empty text")
        p = r.get("proof") or {}
        if r["state"] == "met" and not (all(p.get(k) for k in ("at", "how", "result")) and REF.match(p.get("ref") or "")):
            raise LedgerError(f"requirement {r.get('n')}: met needs a proof with at, how, result and ref")
        if r["state"] == "met" and not opened(p):
            raise LedgerError(f"requirement {r.get('n')}: that it exists is only `claimed`; met needs his words (asked) and "
                              "what the opened result shows (shown)")
    if it.get("closed") and any(r["state"] not in SETTLED for r in it["reqs"]):
        raise LedgerError(f"{it['id']}: cannot close, requirements still open")


def opened(p) -> bool:
    """Whether proof P rests on the result itself, not on its existence."""
    return (p.get("ref") or "").split(":")[0] in ("msg", "cmd") or p.get("by") == "probe" or bool(p.get("asked") and p.get("shown"))


def norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def _clip(text, n) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def req(n, text, state="open", proof=None, probe=None) -> dict:
    return {"n": n, "text": _clip(text, REQ_MAX), "state": state, "proof": proof or None, "probe": probe or None}


def said_row(msg, at, words) -> dict:
    return {"msg": msg or "", "at": at or now_iso(), "words": _clip(words, WORDS_MAX)}


def note(it, what):
    it["log"] = ((it.get("log") or []) + [{"at": now_iso(), "what": _clip(what, 160)}])[-LOG_MAX:]


def _next_id() -> str:
    """Never reuse a number, also when meta.json was lost: the highest one seen anywhere, plus one."""
    nums = [int(meta().get("last") or 0)]
    for d in ("items", "bak", "corrupt"):
        nums += [int(m.group(1)) for p in (home() / d).glob("M*.json") for m in [re.match(r"M(\d+)", p.stem)] if m]
    nums += [int(m.group(1)) for p in (home() / "archive").glob("*/M*.json") for m in [re.match(r"M(\d+)", p.stem)] if m]
    n = max(nums) + 1
    edit_meta(lambda m: m.update(last=n))
    return f"M{n:04d}"


def new(title, said, reqs, jobs=(), created=None, nxt=None, due=None, closed=None, why="") -> dict:
    """Open a matter. REQS: texts or {text, state, proof, probe}; SAID: said_rows; JOBS: first job id of each chain."""
    with locked():
        rows = [r if isinstance(r, dict) else {"text": r} for r in reqs]
        it = {"v": VERSION, "id": "M0000", "title": _clip(title, TITLE_MAX),
              "created": created or (said[0]["at"] if said else now_iso()), "updated": now_iso(), "said": list(said),
              "reqs": [req(i, r.get("text"), r.get("state") or "open", r.get("proof"), r.get("probe"))
                       for i, r in enumerate(rows, 1)],
              "jobs": list(dict.fromkeys(jobs)), "due": due, "next": nxt or None, "closed": closed, "log": []}
        check(it)
        it["id"] = _next_id()
        note(it, why or "opened")
        write_json(home() / "items" / f"{it['id']}.json", it)
        return it


def update(mid, fn, what="") -> dict:
    """Read-modify-write one matter under the lock; FN edits it in place. A record written by newer code is refused."""
    with locked():
        it = load(mid)
        if it["v"] > VERSION:
            raise LedgerError(f"{mid} was written by a newer version ({it['v']}); read only here")
        before = json.dumps(it, sort_keys=True)
        fn(it)
        if json.dumps(it, sort_keys=True) == before:
            return it
        if what:
            note(it, what)
        it["updated"] = now_iso()
        check(it)
        write_json(_path(mid), it, backup=True)
        return it


def set_req(mid, n, state, how="", result="", ref="", cwd=None, asked="", shown="", by="") -> dict:
    """Set requirement N. `met` with a reference that does not exist, or with ASKED not in his words, is refused."""
    if state == "met" and not ref_ok(ref, cwd):
        raise LedgerError(f"proof not found: {ref or '(none)'}")

    def go(it):
        r = next((r for r in it["reqs"] if r["n"] == int(n)), None)
        if r is None:
            raise LedgerError(f"{mid} has no requirement {n}")
        if state == "met" and asked and norm(asked) not in norm(" ".join(s["words"] for s in it["said"])):
            raise LedgerError(f"not his words: {asked}")
        r["state"] = state
        if how or result or ref:
            r["proof"] = {"at": now_iso(), "how": _clip(how, 120), "result": _clip(result, 160), "ref": ref}
            r["proof"].update({k: _clip(v, 160) for k, v in (("asked", asked), ("shown", shown), ("by", by)) if v})
        elif state == "open":
            r["proof"] = None
    return update(mid, go, f"req {n} -> {state}" + (f": {result}" if result else ""))


def add_said(mid, rows, reqs=(), void=()) -> dict:
    """Put a later supplement or correction into the matter it belongs to."""
    def go(it):
        have = {s["msg"] for s in it["said"] if s["msg"]}
        it["said"] += [s for s in rows if not s["msg"] or s["msg"] not in have]
        for r in it["reqs"]:
            if r["n"] in void:
                r["state"] = "void"
        texts = {r["text"] for r in it["reqs"]}
        for x in reqs:
            x = x if isinstance(x, dict) else {"text": x}
            if _clip(x.get("text"), REQ_MAX) not in texts:
                it["reqs"].append(req(max([r["n"] for r in it["reqs"]] or [0]) + 1, x.get("text"),
                                      probe=x.get("probe")))
        if any(r["state"] not in SETTLED for r in it["reqs"]):
            it["closed"] = None
    return update(_revive(mid), go, f"he added {len(rows)} message(s), {len(reqs)} requirement(s)")


def add_job(mid, job_id) -> dict:
    return update(_revive(mid), lambda it: job_id in it["jobs"] or it["jobs"].append(job_id), f"job {job_id}")


def close(mid, why) -> dict:
    def go(it):
        it["closed"], it["next"] = {"at": now_iso(), "why": _clip(why, 200)}, None
    return update(mid, go, f"closed: {why}")


def reopen(mid, why) -> dict:
    return update(_revive(mid), lambda it: it.update(closed=None), f"reopened: {why}")


def merge(mid, into) -> dict:
    """Two records of one matter become one: MID's words, requirements and jobs go to INTO, MID is closed as void."""
    with locked():
        src = load(mid)
        add_said(into, src["said"], src["reqs"])
        for j in src["jobs"]:
            add_job(into, j)

        def go(it):
            it["jobs"] = []
            for r in it["reqs"]:
                r["state"] = "void"
            it["closed"] = {"at": now_iso(), "why": f"merged into {into}"}
        update(mid, go, f"merged into {into}")
        return load(into)


# ---------------------------------------------------------------- archive and lookup

def _revive(mid) -> str:
    """An archived matter he comes back to returns to items/ (its archive line stays; the id now resolves to items)."""
    with locked():
        p = _path(mid)
        if p.parent.name != "items":
            (home() / "items").mkdir(parents=True, exist_ok=True)
            os.replace(p, home() / "items" / p.name)
    return mid


def archive(now=None, days=ARCHIVE_DAYS) -> list:
    """Move matters closed for DAYS into archive/<month>/, one summary line each in archive/index.jsonl."""
    out, now = [], now or time.time()
    with locked():
        for it in items():
            if not it.get("closed") or now - ts_of(it["closed"]["at"]) < days * 86400:
                continue
            dst = home() / "archive" / it["closed"]["at"][:7] / f"{it['id']}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            line = {"id": it["id"], "title": it["title"], "created": it["created"], "closed": it["closed"],
                    "reqs": len(it["reqs"]), "jobs": it["jobs"]}
            with open(home() / "archive" / "index.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            os.replace(home() / "items" / f"{it['id']}.json", dst)
            (home() / "bak" / f"{it['id']}.json").unlink(missing_ok=True)
            out.append(it["id"])
    return out


def find(words, limit=10) -> list:
    """Matters whose title, words or requirements hold every one of WORDS, newest first: live ones in full text,
 archived ones by their index line, then (only when that found nothing) inside the archived details."""
    ws = [w.lower() for w in words if w.strip()]
    hit = lambda text: all(w in text.lower() for w in ws)           # noqa: E731
    out = [{"id": it["id"], "title": it["title"], "created": it["created"], "closed": it.get("closed"), "where": "live"}
           for it in items() if hit(json.dumps([it["id"], it["title"], it["said"], it["reqs"], it["jobs"]], ensure_ascii=False))]
    arch = {}
    for line in _lines(home() / "archive" / "index.jsonl"):
        arch[line.get("id")] = line
    live = set(live_ids())
    old = [dict(r, where="archive") for i, r in arch.items() if i not in live
           and hit(json.dumps([i, r.get("title"), r.get("jobs")], ensure_ascii=False))]
    if not out and not old:
        for p in sorted((home() / "archive").glob("*/M*.json"), reverse=True):
            it = read_json(p)
            if _shape(it) and hit(json.dumps([it["said"], it["reqs"]], ensure_ascii=False)):
                old.append({"id": it["id"], "title": it["title"], "created": it["created"], "closed": it.get("closed"),
                            "where": "archive"})
            if len(old) >= limit:
                break
    return sorted(out + old, key=lambda r: str(r.get("created")), reverse=True)[:limit]


def _lines(path) -> list:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out
