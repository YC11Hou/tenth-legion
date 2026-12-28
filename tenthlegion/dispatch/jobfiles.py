#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""A job's big files (its stream log <job>.log and terminal recording <job>.tty), active or archived.

Why: state/dispatch held 12,163 files, 9.2 GB (recordings 5.0 GB, logs 3.6 GB); every full scan of
the folder and the overseer's reads went through all of them. A job ended more than DAYS days ago whose file nothing wrote for a
day and nothing still refers to (live job or its session, open held step, running background task, schedule, standing
line, blocked / patrol record) gets its.log /.tty gzipped into
archive/YYYY-MM/<name>.gz (YYYY-MM of the job id), with one manifest line (size, sha256, mtime). The.json record and the
small files stay where they are. Nothing is lost: the.gz is written, read back and checked against the original's sha256
before the original goes, exactly as gzip(1) replaces a file; `restore` puts the original back byte for byte.

Readers never look for the archive themselves: open / exists / size / mtime / read_text take the active path and fall
back to the archive. An archived file is read whole into memory (a small cache), so seeking from the end still works.

Run daily by the disk sweep (core/disk.py, its background-priority child). CLI:
 jobfiles.py due [--days N] what would be archived, with sizes (= sweep --dry)
 jobfiles.py sweep [--dry] [--days N] [--max-gb G]
 jobfiles.py restore JOB... put a job's archived files back (the.gz copy is kept)
 jobfiles.py status
"""
from __future__ import annotations

import argparse
import builtins
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

DAYS = 7
QUIET_DAYS = 1             # and nothing wrote the file for a day (a veil pass rewrites old files in place)
EXTS = ("log", "tty")
ENDED = ("done", "failed", "aborted")
MAX_BYTES = 4e9                 # originals archived in one run at most: the first run is spread over a few days
CACHE_BYTES = 128 << 20
CACHE_IDLE_S = 600.0         # an unpacked log nobody read again for this long is let go: the service kept the last 128 MB for good
JOB_RE = re.compile(r"J(\d{4})(\d{2})\d{2}-\d{6}-[0-9A-Za-z]{2,8}")
NAME_RE = re.compile(r"^(J\d{8}-\d{6}-[0-9A-Za-z]{2,8})\.(%s)$" % "|".join(EXTS))
REFS = ("pending", "longrun", "blocked", "patrol", "scheduled.json", "standing.json", "later.json")
_cache: "OrderedDict[str, tuple]" = OrderedDict()
_lock = threading.Lock()
_timer, _used = None, 0.0


def default_state() -> Path:
    if os.environ.get("DISPATCH_STATE"):
        return Path(os.environ["DISPATCH_STATE"])
    if str(Path(__file__).resolve().parents[1]) not in sys.path:
        sys.path.append(str(Path(__file__).resolve().parents[1]))
    from core import home as jvhome
    return Path(jvhome.state("dispatch"))


def where(path) -> Path | None:
    """The archive place of an active job file, None for a file that is no job's."""
    p = Path(path)
    m = JOB_RE.match(p.name)
    return p.parent / "archive" / f"{m.group(1)}-{m.group(2)}" / (p.name + ".gz") if m and NAME_RE.match(p.name) else None


# ---------------------------------------------------------------- reading

def _forget():
    """The one timer: empties the cache CACHE_IDLE_S after its last use, looks again later when it was used meanwhile."""
    global _timer
    with _lock:
        left = _used + CACHE_IDLE_S - time.monotonic()
        if left <= 0:
            _cache.clear()
        _timer = _arm(left) if left > 0 else None


def _arm(after):
    t = threading.Timer(after, _forget)
    t.daemon = True
    t.start()
    return t


def _later():
    global _timer, _used
    _used = time.monotonic()
    _timer = _timer or _arm(CACHE_IDLE_S)


def _unpacked(gz: Path) -> bytes:
    st = gz.stat()
    key, sig = str(gz), (st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig:
            _cache.move_to_end(key)
            _later()
            return hit[1]
    with gzip.open(gz, "rb") as f:
        data = f.read()
    with _lock:
        _cache[key] = (sig, data)
        while sum(len(v[1]) for v in _cache.values()) > CACHE_BYTES and len(_cache) > 1:
            _cache.popitem(last=False)
        _later()
    return data


def open(path):  # noqa: A001 - stands in for builtins.open(path, "rb")
    """The file at PATH opened for binary reading, or its archived copy (seekable, from memory); FileNotFoundError if neither."""
    try:
        return builtins.open(path, "rb")
    except FileNotFoundError:
        gz = where(path)
        if gz is None or not gz.exists():
            raise
        return io.BytesIO(_unpacked(gz))


def exists(path) -> bool:
    gz = where(path)
    return os.path.exists(path) or bool(gz and gz.exists())


def size(path) -> int:
    """Bytes of the file, the original size for an archived one (gzip's trailer); OSError if neither exists."""
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        gz = where(path)
        if gz is None:
            raise
        with builtins.open(gz, "rb") as f:
            f.seek(-4, 2)
            return int.from_bytes(f.read(4), "little")


def mtime(path) -> float:
    """Last change of the file; an archived one keeps its original's."""
    try:
        return os.stat(path).st_mtime
    except FileNotFoundError:
        gz = where(path)
        if gz is None:
            raise
        return gz.stat().st_mtime


def read_bytes(path) -> bytes:
    with open(path) as f:
        return f.read()


def read_text(path, encoding="utf-8", errors="replace") -> str:
    return read_bytes(path).decode(encoding, errors)


# ---------------------------------------------------------------- choosing

def _stamp(s) -> float | None:
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except (TypeError, ValueError):
        return None


def protected(state: Path, jobs: list) -> set:
    """Ids nothing may archive: live jobs, jobs sharing a live session, and every job id named by a held step, background
 task, blocked record, patrol state, schedule, standing line or a live job's record."""
    live = [j for j in jobs if j.get("status") not in ENDED]
    sessions = {j.get("session") for j in live} - {None, ""}
    out = {j.get("id") for j in jobs if j.get("status") not in ENDED or j.get("session") in sessions}
    texts = [json.dumps(j, ensure_ascii=False) for j in live]
    for name in REFS:
        p = state / name
        files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()] if p.is_dir() else []
        for f in files:
            try:
                text = builtins.open(f, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if name in ("pending", "longrun") and f.suffix == ".json" and _closed(text):
                continue
            texts.append(text)
    for t in texts:
        out |= {m.group(0) for m in JOB_RE.finditer(t)}
    return out - {None}


def _closed(text) -> bool:
    """A held step done or dropped, a background task that has ended: it no longer needs its job's files at hand."""
    try:
        d = json.loads(text)
    except ValueError:
        return False
    return isinstance(d, dict) and (d.get("status") in ("done", "dropped") or bool(d.get("ended")))


def due(state=None, now=None, days=DAYS, busy=None) -> list:
    """[(job id, path, bytes)] of the.log /.tty files to archive, oldest job first."""
    state, now = Path(state or default_state()), now or time.time()
    jobs = []
    for p in state.glob("J*.json"):
        try:
            jobs.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            jobs.append({"id": p.stem, "status": "?"})          # unreadable: treated as live, never archived
    keep, cut = protected(state, jobs), now - days * 86400
    out = []
    for j in sorted(jobs, key=lambda j: j.get("id") or ""):
        jid, end = j.get("id"), _stamp(j.get("finished"))
        if not jid or jid in keep or j.get("status") not in ENDED or end is None or end > cut:
            continue
        for ext in EXTS:
            p = state / f"{jid}.{ext}"
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime > now - QUIET_DAYS * 86400 or (busy is not None and busy.holds(p)):
                continue
            out.append((jid, p, st.st_size))
    return out


# ---------------------------------------------------------------- moving

def _sha(path) -> tuple:
    h, n = hashlib.sha256(), 0
    with builtins.open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def archive(path) -> dict:
    """Gzip PATH into its archive place, check the copy, then take the original away; the manifest row."""
    path, dest = Path(path), where(path)
    st = path.stat()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name("." + dest.name + ".part")
    h, n = hashlib.sha256(), 0
    with builtins.open(path, "rb") as src, builtins.open(tmp, "wb") as raw:
        with gzip.GzipFile(filename=path.name, mode="wb", fileobj=raw, compresslevel=6, mtime=int(st.st_mtime)) as z:
            for b in iter(lambda: src.read(1 << 20), b""):
                h.update(b)
                n += len(b)
                z.write(b)
        raw.flush()
        os.fsync(raw.fileno())
    check = hashlib.sha256()
    with gzip.open(tmp, "rb") as z:
        for b in iter(lambda: z.read(1 << 20), b""):
            check.update(b)
    now = path.stat()
    if check.hexdigest() != h.hexdigest() or (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns) or n != st.st_size:
        os.replace(tmp, dest.with_name("." + dest.name + ".unchecked"))     # kept aside, the original stays
        raise RuntimeError(f"{path.name}: copy does not match or the file changed meanwhile; left in place")
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, dest)
    row = {"at": time.time(), "name": path.name, "bytes": n, "gz": dest.stat().st_size, "sha256": h.hexdigest(),
           "mtime": st.st_mtime}
    with builtins.open(dest.parent / "manifest.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    os.unlink(path)                 # the checked.gz now holds every byte (what gzip(1) does)
    return row


def restore(path) -> bool:
    """Write the archived copy of PATH back in place (the.gz is kept); True when it is back and matches."""
    path, gz = Path(path), where(path)
    if path.exists() or gz is None or not gz.exists():
        return path.exists()
    tmp = path.with_name("." + path.name + ".restore")
    with gzip.open(gz, "rb") as z, builtins.open(tmp, "wb") as out:
        shutil.copyfileobj(z, out, 1 << 20)
    st = gz.stat()
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, path)
    return True


def sweep(state=None, dry=False, days=DAYS, busy=None, now=None, max_bytes=MAX_BYTES) -> dict:
    """Archive what is due (up to MAX_BYTES of originals); {files, bytes, gz, kept, errors, items} (DRY: gz estimated)."""
    state = Path(state or default_state())
    out = {"dry": dry, "files": 0, "bytes": 0, "gz": 0, "errors": [], "items": [], "left": 0}
    rows = due(state, now, days, busy)
    ratio = _ratio(rows) if dry else None
    for jid, p, n in rows:
        if out["bytes"] + n > max_bytes and out["files"]:
            out["left"] += 1
            continue
        try:
            gz = int(n * ratio) if dry else archive(p)["gz"]
        except (OSError, RuntimeError, EOFError) as e:
            out["errors"].append(f"{p.name}: {type(e).__name__}: {e}"[:200])
            continue
        out["files"], out["bytes"], out["gz"] = out["files"] + 1, out["bytes"] + n, out["gz"] + gz
        out["items"].append({"job": jid, "name": p.name, "bytes": n, "gz": gz})
    return out


def _ratio(rows, sample=24) -> float:
    """gz / original over up to SAMPLE of the files (the first MB of each), for a dry run's estimate."""
    raw = packed = 0
    for _, p, _ in rows[:: max(1, len(rows) // sample)][:sample]:
        try:
            with builtins.open(p, "rb") as f:
                b = f.read(1 << 20)
        except OSError:
            continue
        raw, packed = raw + len(b), packed + len(gzip.compress(b, 6))
    return packed / raw if raw else 0.2


def status(state=None) -> dict:
    state = Path(state or default_state())
    rows = [json.loads(x) for m in sorted((state / "archive").glob("*/manifest.jsonl"))
            for x in m.read_text(encoding="utf-8").splitlines() if x.strip()]
    active = [e for e in os.scandir(state) if e.is_file(follow_symlinks=False)]
    return {"archived": len(rows), "archived_bytes": sum(r["bytes"] for r in rows), "archived_gz": sum(r["gz"] for r in rows),
            "active_files": len(active), "active_bytes": sum(e.stat(follow_symlinks=False).st_size for e in active)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Archive ended jobs' logs and recordings (gzip, restorable)")
    ap.add_argument("cmd", choices=["due", "sweep", "restore", "status"])
    ap.add_argument("jobs", nargs="*")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--days", type=float, default=DAYS)
    ap.add_argument("--max-gb", type=float, default=MAX_BYTES / 1e9)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    state = default_state()
    if a.cmd == "status":
        print(json.dumps(status(state), indent=1))
        return 0
    if a.cmd == "restore":
        ok = all(restore(state / f"{j}.{x}") for j in a.jobs for x in EXTS if exists(state / f"{j}.{x}"))
        print("restored" if ok else "not all restored")
        return 0 if ok else 1
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core import disk
    res = sweep(state, dry=a.dry or a.cmd == "due", days=a.days, busy=disk.Busy(), max_bytes=a.max_gb * 1e9)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return 0
    for i in res["items"]:
        print(f"{i['bytes'] / 1e6:9.1f} MB -> {i['gz'] / 1e6:8.1f} MB  {i['name']}")
    print(f"{'would archive' if res['dry'] else 'archived'} {res['files']} files, {res['bytes'] / 1e9:.2f} GB -> "
          f"{res['gz'] / 1e9:.2f} GB{' (estimated)' if res['dry'] else ''}; {res['left']} left for the next run; "
          f"{len(res['errors'])} errors")
    for e in res["errors"]:
        print("ERROR " + e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
