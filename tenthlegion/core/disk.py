#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Free disk space: rebuildable leftovers are swept before the disk fills, and a low disk is told early.

Incident 0.6 GB of 926 GB left, a film job had already stopped on "No space left on device".
What had piled up had no owner to remove it: 12,000 state folders of page-test servers (24 GB in six hours, a speed
test copied 420 MB of job logs into each), browser caches of closed automation instances, agents' scratch folders, bytecode of removed worktrees, simulator logs and posters, test folders, superseded app updates.

1. Watch: the part of the starvation watchdog (core/starve.py) that looks at the disk. One statvfs every `disk_every_s`;
 no file is listed inside the service. A sweep runs as a child process at background priority, once a day, and at once
 (then every `disk_retry_s`) while less than the line is free, with the shorter ages (tight). The line is `disk_gb`, or
 SHARE of the disk, at least STEPS[0]: apps warn him by share.
2. Told: a low disk gives one chat line with what was swept and what grew; under STEPS[0] after the sweep, also an
 iMessage. Again only when a lower step of STEPS is passed, or after `disk_again_s`.
3. Rules: only the folders RULES names, each rebuilt by the program that made it. An entry goes when nothing has it open,
 no process names it and nothing in it changed for the rule's age. If open files cannot be listed, nothing goes.
 Records, evidence, media, projects' own files and products are in no rule.
4. Record: state/disk.json (last sweep, sizes of the watched folders per day), state/disk-sweep.jsonl (every deletion).
5. Archive: the same child also gzips ended jobs' logs and recordings older than a week into state/dispatch/archive
 (dispatch/jobfiles.py: moved and checked, never deleted; readers fall back to the archive; `jobfiles.py restore`).

CLI: disk.py status | sweep [--tight] [--dry]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import batchguard, i18n  # noqa: E402
from core.config import STATE_DIR, WORKSPACE  # noqa: E402

log = logging.getLogger("tenthlegion")
GB = 1e9
HOUR, DAY = 3600, 86400
STEPS = (20, 10, 5, 2)          # GB free: passing one tells him again
SHARE = 0.05                    # of the disk: under this much free it is low
KEEP_DAYS = 14                  # daily sizes kept
HOME = Path.home()


def free_gb(path=HOME) -> float:
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize / GB


def line_gb(path=HOME) -> float:
    s = os.statvfs(path)
    return max(STEPS[0], round(SHARE * s.f_blocks * s.f_frsize / GB))


def measure(path) -> tuple:
    """(bytes on disk, newest change) of PATH and everything in it; links are not followed."""
    total = newest = 0
    todo = [str(path)]
    while todo:
        p = todo.pop()
        try:
            s = os.lstat(p)
            total += s.st_blocks * 512
            newest = max(newest, s.st_mtime)
            if os.path.isdir(p) and not os.path.islink(p):
                todo += [e.path for e in os.scandir(p)]
        except OSError:
            continue
    return total, newest


def run(*cmd, cwd=None, timeout=120) -> str:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout).stdout


class Busy:
    """What the Mac has in use: open files of every process of this user, and all command lines."""

    def __init__(self, files=None, commands=None):
        files = files if files is not None else [x[1:] for x in run("/usr/sbin/lsof", "-n", "-P", "-w", "-F", "n").splitlines() if x[:2] == "n/"]
        self.files = {str(q) for f in set(files) for q in (f, *Path(f).parents)}         # with every folder above each
        self.commands = commands if commands is not None else run("/bin/ps", "-axww", "-o", "command=")
        if not self.files:
            raise RuntimeError("open files cannot be listed")

    def holds(self, path) -> bool:
        names = {str(path), os.path.realpath(path)}
        return bool(names & self.files) or any(
            n in self.commands and re.search(re.escape(n) + r"(?![\w.-])", self.commands) for n in names)

    def runs(self, *programs) -> bool:
        return any(re.search(r"(^|/|\s)" + re.escape(p) + r"(\s|$)", self.commands, re.M) for p in programs)


class Places:
    """Where the rules look; a test gives its own."""

    def __init__(self, home=HOME, root=None, scratch=None, state=None, temp=None):
        self.home, self.state = Path(home), Path(state or STATE_DIR)
        self.root = Path(root) if root else main_checkout(WORKSPACE)
        self.scratch = Path(scratch or f"/private/tmp/claude-{os.getuid()}/s")
        self.temp = Path(temp or os.confstr(65537) or tempfile.gettempdir())       # Darwin's per-user temp folder
        self.caches = self.home / "Library/Caches"
        self.developer = self.home / "Library/Developer"
        self.worktrees = self.root / ".claude/worktrees"

    def watched(self) -> list:
        """Folders whose size is kept per day, to name what grew."""
        return [self.scratch, self.temp, self.worktrees, self.root / "tests/private", self.caches, self.developer / "CoreSimulator/Devices",
                self.developer / "Xcode/DerivedData", *sorted(p for p in self.state.glob("*") if p.is_dir())]


def main_checkout(root: Path) -> Path:
    git = root / ".git"
    return Path(git.read_text().split("gitdir:", 1)[1].strip()).parents[2] if git.is_file() else root


def folders(root: Path, pattern="*") -> list:
    return sorted(p for p in root.glob(pattern) if p.is_dir() and not p.is_symlink()) if root.is_dir() else []


# ---------------------------------------------------------------- rules: what may go, each yields paths

def scratch_folders(pl, busy, tight):
    """Scratch folders of agent sessions; one an unfinished job has used is kept, however long it has been waiting, and one
 with work in a clone of an online repo that is nowhere else."""
    keep = unfinished_scratch(pl)
    return [p for p in folders(pl.scratch) if p.name not in keep and not unpushed(p)]


def unpushed(folder) -> bool:
    """A git repo in FOLDER with an online remote has edited files or commits no remote has. Local test repos do not count."""
    def git(d, *a):
        r = subprocess.run(["git", "--no-optional-locks", "-C", d, *a], capture_output=True, text=True, errors="replace", timeout=120)
        return r.stdout.strip() or (f"unreadable ({r.returncode})" if r.returncode else "")
    for d, ds, fs in os.walk(folder):
        if ".git" in ds + fs:
            urls = git(d, "config", "--get-regexp", r"^remote\..*\.url$").replace("file://", "")
            if ("://" in urls or "@" in urls) and (git(d, "status", "--porcelain", "--untracked-files=no")
                                                   or git(d, "log", "--branches", "HEAD", "--not", "--remotes", "-1", "--format=%h")):
                return True
        ds[:] = [x for x in ds if x not in (".git", "node_modules", ".venv", "site-packages")]
    return False


def unfinished_scratch(pl) -> set:
    jobs = []
    for f in (pl.state / "dispatch").glob("J*.json"):
        try:
            jobs.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    sessions = {j.get("session") for j in jobs if j.get("status") in ("queued", "running")} - {None, ""}
    found = set()
    for j in jobs:
        path = pl.state / "dispatch" / f"{j.get('id')}.log"
        if (j.get("status") in ("queued", "running") or j.get("session") in sessions) and path.exists():
            with open(path, "rb") as f:
                for line in f:
                    found |= {m.decode() for m in re.findall(rb"/s/(\d{6,})/", line)}
    return found


def test_folders(pl, busy, tight):
    """Throwaway folders of the benchmarks: the prefixes their own mkdtemp calls use, then mkdtemp's 8 characters. In the
 user's temp folder only our own jv / tl_ names count: a bare `tmp` or `install-` there may be any program's."""
    prefixes, tests = set(), pl.root / "tests"
    for f in [*tests.glob("*.py"), *tests.glob("*/*.py")]:
        if f.parent.name != "private":
            prefixes |= set(re.findall(r"""mkdtemp\(\s*prefix=["']([\w.-]+[-_])["']""", f.read_text(encoding="utf-8", errors="replace")))
    name = lambda some: re.compile("(?:" + "|".join(map(re.escape, sorted(some))) + r")[a-z0-9_]{8}")
    ours = {p for p in prefixes if p.startswith(("jv", "tl_"))}
    return [p for top, rx in ((pl.temp, name(ours or {"jv-"})), (tests / "private", name(prefixes | {"tmp"}))) for p in folders(top) if rx.fullmatch(p.name)]


def mail_copies(pl, busy, tight):
    """Copies of the Mail index the recruiting radar reads from and leaves (50 MB a run, 98 of them on 12-17)."""
    names = {"envidx.db" + x for x in ("", "-wal", "-shm")}
    return [p for p in folders(pl.temp, "tmp*") if "envidx.db" in (has := set(os.listdir(p))) and has <= names]


def browser_caches(pl, busy, tight):
    """HTTP caches of automation instances that are closed (logins live in Application Support, not here)."""
    profiles = pl.home / "Library/Application Support/Google"
    return [p for p in folders(pl.caches / "Google", "Chrome-Auto-*") if not busy.holds(profiles / p.name)]


def lost_bytecode(pl, busy, tight):
    """Python's central bytecode cache, for folders that no longer exist."""
    base, out = pl.caches / "com.apple.python", []
    places = [pl.root.parent, pl.root.parent / ".jwa", pl.caches / "tenthlegion-push", pl.worktrees, pl.root / "tests/private", pl.scratch, pl.scratch.parent.parent]
    for top in [base / str(p).lstrip("/") for p in places] + folders(base, "private/var/folders/*/*/T"):
        out += [p for p in folders(top) if not os.path.lexists("/" + str(p.relative_to(base)))]
    return out


def simulator_leftovers(pl, busy, tight):
    """System log and lock-screen posters of simulators that are shut down while nobody has the simulator lock."""
    if simulators_taken():
        return []
    out = []
    for d in folders(pl.developer / "CoreSimulator/Devices"):
        try:
            off = plistlib.loads((d / "device.plist").read_bytes()).get("state") == 1
        except (OSError, ValueError, plistlib.InvalidFileException):
            off = False
        if off:
            out += [*(d / "data/var/db/diagnostics").glob("*"), *(d / "data/Library/Application Support/PRBPosterExtensionDataStore").glob("*")]
    return out


def simulators_taken() -> bool:
    dispatch = str(Path(__file__).resolve().parents[1] / "dispatch")
    if dispatch not in sys.path:
        sys.path.append(dispatch)
    import heavylock
    return heavylock.holder() is not None


def build_products(pl, busy, tight):
    return [] if busy.runs("xcodebuild", "swift-build", "Xcode") else folders(pl.developer / "Xcode/DerivedData")


def old_updates(pl, busy, tight):
    """App updates downloaded by Sparkle, all but the newest one of each app."""
    out = []
    for d in folders(pl.caches, "*/org.sparkle-project.Sparkle/Installation"):
        out += sorted(folders(d), key=lambda p: p.stat().st_mtime)[:-1]
    return out


def package_caches(pl, busy, tight):
    if not tight or busy.runs("pip", "pip3", "brew", "brew.rb", "go"):
        return []
    return [p for n in ("pip", "Homebrew", "go-build") for p in folders(pl.caches / n)]


def merged_worktrees(pl, busy, tight):
    """Worktrees of this repo with nothing uncommitted whose commit is in main (git itself refuses a dirty one again)."""
    out = []
    for p in folders(pl.worktrees):
        if (p / ".git").is_file() and not run("git", "status", "--porcelain", cwd=p).strip() and subprocess.run(
                ["git", "merge-base", "--is-ancestor", run("git", "rev-parse", "HEAD", cwd=p).strip() or "-", "main"],
                cwd=pl.root, capture_output=True).returncode == 0:
            out.append(p)
    return out


# name -> (finder, hours untouched on the daily sweep, hours untouched while the disk is low)
RULES = {
    "scratch": (scratch_folders, 72, 24),
    "tests": (test_folders, 24, 1),
    "mailcopies": (mail_copies, 1, 1),
    "browser": (browser_caches, 72, 6),
    "bytecode": (lost_bytecode, 1, 1),
    "simulator": (simulator_leftovers, 1, 1),
    "builds": (build_products, 72, 1),
    "updates": (old_updates, 24, 24),
    "packages": (package_caches, 0, 0),
    "worktrees": (merged_worktrees, 48, 24),
}


def remove(rule, path, pl) -> bool:
    if rule == "worktrees":
        run("git", "worktree", "remove", str(path), cwd=pl.root)
    elif path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink()
    return not os.path.lexists(path)


def sweep(tight=False, dry=False, places=None, busy=None, now=None, rules=None) -> dict:
    """Delete what RULES allow; {before, after (GB free), freed (bytes), rules: {name: [count, bytes]}, items, errors}."""
    pl, now = places or Places(), now or time.time()
    out = {"at": now, "tight": tight, "dry": dry, "before": free_gb(), "rules": {}, "items": [], "errors": []}
    busy = busy or Busy()
    for name, (find, hours, hours_tight) in (rules or RULES).items():
        try:
            found = find(pl, busy, tight)
        except Exception as e:
            out["errors"].append(f"{name}: {type(e).__name__}: {e}"[:200])
            continue
        for p in found:
            size, newest = measure(p)
            if now - newest < (hours_tight if tight else hours) * HOUR or busy.holds(p) or not (dry or remove(name, p, pl)):
                continue
            row = out["rules"].setdefault(name, [0, 0])
            row[0], row[1] = row[0] + 1, row[1] + size
            out["items"].append({"at": time.time(), "rule": name, "path": str(p), "bytes": size, "untouched_h": round((now - newest) / HOUR, 1)})
    if rules is None:
        try:
            out["archive"] = archive_jobs(pl, busy, dry, now)
        except Exception as e:
            out["errors"].append(f"archive: {type(e).__name__}: {e}"[:200])
    out["freed"], out["after"] = sum(r[1] for r in out["rules"].values()), free_gb()
    return out


def archive_jobs(pl, busy, dry, now) -> dict:
    """Ended jobs' logs and recordings older than a week gzipped into state/dispatch/archive (moved, nothing deleted:
 dispatch/jobfiles.py, readers fall back to it), the same busy check as the rules."""
    if str(Path(__file__).resolve().parents[1] / "dispatch") not in sys.path:
        sys.path.append(str(Path(__file__).resolve().parents[1] / "dispatch"))
    import jobfiles
    return jobfiles.sweep(pl.state / "dispatch", dry=dry, busy=busy, now=now)


# ---------------------------------------------------------------- the record

def read(state) -> dict:
    try:
        return json.loads((Path(state) / "disk.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sizes(places) -> dict:
    out = {}
    for p in places.watched():
        n = (run("/usr/bin/du", "-xsk", str(p), timeout=600).split() or ["0"])[0]
        out[str(p)] = int(n) * 1024 if n.isdigit() else 0
    return out


def grown(days, now_sizes, now) -> list:
    """[(path, bytes)] of what grew most since the newest reading at least 20 hours old (else the oldest), biggest first."""
    old = [d for d in days if now - d["at"] >= 20 * HOUR] or days[:1]
    base = old[-1]["sizes"] if old else {}
    rows = [(p, n - base.get(p, 0)) for p, n in now_sizes.items()] if base else []
    return sorted([r for r in rows if r[1] > 0.5 * GB], key=lambda r: -r[1])[:3]


def keep(res, places) -> dict:
    """Write a finished sweep into the record; adds what grew to RES."""
    old = read(places.state)
    days, now_sizes = old.get("days") or [], sizes(places)
    res["grown"] = grown(days, now_sizes, res["at"])
    with open(places.state / "disk-sweep.jsonl", "a", encoding="utf-8") as f:
        f.writelines(json.dumps(i, ensure_ascii=False) + "\n" for i in res["items"])
    if not days or res["at"] - days[-1]["at"] >= 20 * HOUR:
        days = [d for d in days if res["at"] - d["at"] < KEEP_DAYS * DAY] + [{"at": res["at"], "sizes": now_sizes}]
    last = {k: v for k, v in res.items() if k != "items"}
    if res.get("archive"):
        last["archive"] = {k: v for k, v in res["archive"].items() if k != "items"}
    tmp = places.state / f"disk.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"last": last, "days": days}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, places.state / "disk.json")
    return last


def child(tight) -> dict:
    """A sweep in its own background-priority process; its result, or {"error"}."""
    try:
        p = subprocess.run(["/usr/sbin/taskpolicy", "-b", "/usr/bin/nice", "-n", "15", sys.executable, __file__, "sweep", "--json",
                            *(["--tight"] if tight else [])], capture_output=True, text=True, timeout=1800)
        return json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else {"error": p.stderr.strip()[-300:]}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}


# ---------------------------------------------------------------- the watch, ticked by core/starve.py

class Watch:
    def __init__(self, conf, say, state=None, free=free_gb, sweeper=child, wall=time.time, room=lambda: batchguard.may_start("disk", 6 * HOUR)[0]):
        self.c, self.say, self.state = conf, say, Path(state or STATE_DIR)
        self.line = conf["disk_gb"] or line_gb()
        self.free, self.sweeper, self.wall, self.room = free, sweeper, wall, room
        self.next = self.next_sweep = 0.0
        self.value = None
        self.told = None                            # (step passed, when) of the last alert
        self.thread = None
        self.swept = (read(self.state).get("last") or {}).get("at", 0.0)

    def step(self, gb):
        """The lowest step GB is under, None with room."""
        return min([s for s in (self.line, *STEPS) if gb < s and s <= self.line], default=None)

    def tick(self, now, test=None):
        """One look when due. TEST = an injected reading (state/starve.inject `disk=12`): the real sweep, a marked line."""
        if now < self.next:
            return
        self.next = now + self.c["disk_every_s"]
        self.value = self.free() if test is None else test
        low = self.step(self.value) is not None
        if self.value >= self.line * 1.25:
            self.told = None
        if self.thread and self.thread.is_alive():
            return
        if now >= self.next_sweep if low else self.wall() - self.swept >= self.c["disk_daily_s"] and self.room():
            self.next_sweep, self.swept = now + self.c["disk_retry_s"] if low else self.next_sweep, self.wall()
            self.thread = threading.Thread(target=self.clean, args=(low, test), name="disk-sweep", daemon=True)
            self.thread.start()

    def clean(self, low, test=None):
        try:
            before = self.value
            res = self.sweeper(low)
            after = self.free() if test is None else test
            arc = res.get("archive") or {}
            log.info("disk: %.1f GB free, swept %.1f GB (%s)%s, archived %d job files %.1f -> %.1f GB, now %.1f GB", before,
                     res.get("freed", 0) / GB, "tight" if low else "daily", f", failed: {res['error']}" if res.get("error") else "",
                     arc.get("files", 0), arc.get("bytes", 0) / GB, arc.get("gz", 0) / GB, after)
            if low:
                self.tell(before, after, res, test is not None)
        except Exception:
            log.exception("disk: sweep failed")

    def tell(self, before, after, res, test):
        now, step = self.wall(), self.step(after)
        mark = step if step is not None else self.line
        if self.told and mark >= self.told[0] and now - self.told[1] < self.c["disk_again_s"]:
            return
        self.told = (mark, now)
        sep = i18n.t("server.backlog.list_sep")
        rules = sorted((res.get("rules") or {}).items(), key=lambda r: -r[1][1])[:4]
        swept = i18n.t("server.disk.swept", gb=f"{res.get('freed', 0) / GB:.1f}", list=sep.join(
            f"{i18n.t('server.disk.rule.' + n)} {b / GB:.1f} GB" for n, (_, b) in rules)) if rules else i18n.t(
            "server.disk.failed" if res.get("error") else "server.disk.nothing")
        grew = i18n.t("server.disk.grew", list=sep.join(f"{short(p)} +{b / GB:.1f} GB" for p, b in res["grown"])) if res.get("grown") else ""
        self.say(i18n.t("server.disk.ok" if step is None else "server.disk.low", tag=i18n.t("server.starve.test_tag") if test else "",
                        before=f"{before:.1f}", after=f"{after:.1f}", limit=f"{self.line:g}", swept=swept, grew=grew), step is not None and after < STEPS[0])


def short(path) -> str:
    return str(path).replace(str(HOME), "~", 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Free disk space: status and sweep")
    ap.add_argument("cmd", nargs="?", default="status", choices=["status", "sweep"])
    ap.add_argument("--tight", action="store_true", help="the shorter ages used while the disk is low")
    ap.add_argument("--dry", action="store_true", help="list, delete nothing")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        last = read(STATE_DIR).get("last") or {}
        print(f"free {free_gb():.1f} GB; last sweep " + (time.strftime("%m-%d %H:%M", time.localtime(last["at"])) + f", freed "
              f"{last['freed'] / GB:.1f} GB {last['rules']}" if last else "none"))
        return 0
    pl = Places()
    res = sweep(a.tight, a.dry, pl)
    if a.json and not a.dry:
        print(json.dumps(keep(res, pl), ensure_ascii=False))
        return 0
    for i in res["items"]:
        print(f"{i['bytes'] / 1e6:9.1f} MB  {i['rule']:10} untouched {i['untouched_h']:7.1f} h  {short(i['path'])}")
    print(f"{'would free' if a.dry else 'freed'} {res['freed'] / GB:.2f} GB {res['rules']}; free {res['before']:.1f} -> {res['after']:.1f} GB")
    arc = res.get("archive")
    if arc:
        for i in arc["items"]:
            print(f"{i['bytes'] / 1e6:9.1f} MB  archive    -> {i['gz'] / 1e6:8.1f} MB  {i['name']}")
        print(f"{'would archive' if a.dry else 'archived'} {arc['files']} job files {arc['bytes'] / GB:.2f} GB -> {arc['gz'] / GB:.2f} GB"
              f"{' (estimated)' if a.dry else ''}, {arc['left']} left for the next run")
    for e in res["errors"]:
        print("ERROR " + e)
    if not a.dry:
        keep(res, pl)
    return 0


if __name__ == "__main__":
    sys.exit(main())
