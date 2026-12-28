#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Merge queue: finished branches go to main together, tested once, live with one restart.

Every agent used to queue for the Mac's one test lane with its own change: the same cases ran over and over, and one
failed or frozen agent held everybody. Now an agent hands its branch in and ends; a round takes all branches waiting.

 mergeq.py submit [--branch B] [--files F...] --title T [--job J] hand in a branch, or chosen files of a checkout
 mergeq.py round run one round now (the service does it by itself)
 mergeq.py wait ID [--minutes N] end once the branch is live or came back, and print which
 mergeq.py status | drop ID

1. submit: the branch must be committed, hold new commits, pass the secrets check, and carry its own cases: a feat / fix
 that changes code without touching tests/ is refused. Its directly affected cases run once here (SELF_SEC).
2. round: never beside the night run (it waits for the benchmarks going, the night run starts none meanwhile). main + every waiting branch, oldest first, merged into a candidate worktree; a branch that conflicts is sent
 back and the rest go on. The secrets check runs on the whole batch, every time.
3. The cases the batch touches run once (tests/gate.py: chosen per changed function, cached by the content each case
 read, GATE_SEC in all). What does not fit the time goes to the night pass and is named in the record, but nothing goes
 up untested (`untested`): a branch none of whose chosen cases finished, or with a directly affected one unfinished, stays
 queued with its reason and is tried again once the Mac has room (- 19 rounds went live
 without one case run). A branch that chose no case, as one of documents only, goes up as before.
4. A red case: run again alone (a flake is noted); red on main too -> listed as main's own failure, not blamed on the
 batch; else the branch that selects it, or, with several, each tried alone. Only that branch is sent back, with the
 failing lines, and the candidate is rebuilt; unchanged cases are taken from the cache.
5. publish: main moves only if nobody moved it meanwhile. The main checkout usually holds other sessions' uncommitted
 edits: each changed file is merged into what is there (three-way); one that cannot be is sent back, never overwritten.
6. One `tenthlegionctl redeploy`, then tools/smoke.py on the live service; red -> the batch is reverted and redeployed.
State: STATE/mergeq/{queue.json, rounds.jsonl, logs/}. Python 3.9, stdlib only.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main_root(start=HERE.parents[1]) -> Path:
    """The main checkout, also when this file runs from a linked worktree."""
    r = subprocess.run(["git", "-C", str(start), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    return Path(r.stdout.strip()).parent if r.returncode == 0 and r.stdout.strip() else Path(start)


sys.path.append(str(HERE.parent))
from core import home as jvhome  # noqa: E402 (the data root)
MAIN = Path(os.environ.get("TENTHLEGION_MERGEQ_REPO") or main_root())
APPLE_PYC = Path.home() / "Library/Caches/com.apple.python"      # where the system Python keeps bytecode, by source path
# A round's worktrees live outside every watched project tree: inside the repo each write of a checkout and its tests
# reached ten Claude sessions watching it, fseventsd went to 110% and the screen stuck.
WORK = Path(os.environ.get("TENTHLEGION_MERGEQ_WORK") or Path.home() / "Library/Caches/tenthlegion-mergeq"
            / hashlib.sha1(str(MAIN).encode()).hexdigest()[:10])
KEPT_TREES = ("batch", "probe")       # reused round after round: a checkout rewrites only the files that changed
# tests/gate.py's clones of ignored inputs (about 9,000 files of venvs and vendor code) stay in a kept worktree; it is
# built anew once a day, so they follow the main checkout's by then
KEPT_INPUTS = ("tenthlegion/vendor", "tenthlegion/bin", "tenthlegion/voicechat/.venv", "tenthlegion/voicechat/aec/build",
               "tenthlegion/voicechat/mouth/build", "skills/daily-check/.venv", "tests/private/swiftcache")
KEPT_DAYS = 1
PACE = (10, 100, 0.1)                 # files written, files removed before each pause of that many seconds: fseventsd pays about 2 ms and 0.1 ms for one
STATE = Path(os.environ.get("TENTHLEGION_MERGEQ_STATE") or (jvhome.own_state("mergeq") if jvhome.root() else MAIN / "tenthlegion/state/mergeq"))
QUEUE, ROUNDS, LOGS = STATE / "queue.json", STATE / "rounds.jsonl", STATE / "logs"
TRUNK = os.environ.get("TENTHLEGION_MERGEQ_TRUNK") or "main"
SELF_SEC, GATE_SEC = 60, 180          # one agent's own check, one batch's gate
LOCK_SEC = 1800                       # a round queues this long for the gate lock: after 300 s it used to run beside the other (load 15 -> 30)
GATHER_SEC = 60                       # a round waits this long after the newest hand-in, so branches go together
AGAIN_SEC = (120, 900)                # a branch held untested is tried again after this long, longer each time up to the second
ROOM_SEC = 900                        # and without room after this long: a round then runs its cases one at a time
STUCK_AT = 3                          # tried in vain this often it is told in chat, then at twice as many each time
LOST_SEC = 45 * 60                    # merged this long ago with no round on record: its round died, nobody waits on it
CODE = ("tenthlegion/", "skills/", "dev/")
SERVED = re.compile(r"^(tenthlegion|skills)/.*\.py$")


class Refused(RuntimeError):
    """A branch that cannot go on; the text is what its agent gets."""


def background():
    """In a child before exec: efficiency cores and throttled I/O (PRIO_DARWIN_BG) at nice 15, as the veil sweeps."""
    for which, prio in ((4, 0x1000), (os.PRIO_PROCESS, 15)):
        with contextlib.suppress(OSError):
            os.setpriority(which, 0, prio)


def git(*args, cwd=None, check=True, env=None, data=None, bg=False) -> str:
    r = subprocess.run(["git", "-C", str(cwd or MAIN), *args], capture_output=True, text=data is None or isinstance(data, str),
                       input=data, env={**os.environ, **env} if env else None, preexec_fn=background if bg else None)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)[:120]}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip() if isinstance(r.stdout, str) else r.stdout


def ok(*args, cwd=None) -> bool:
    return subprocess.run(["git", "-C", str(cwd or MAIN), *args], capture_output=True).returncode == 0


@contextlib.contextmanager
def locked(name, wait=True):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f"{name}.lock", "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def items() -> list:
    try:
        return json.loads(QUEUE.read_text())
    except (OSError, ValueError):
        return []


def save(rows):
    tmp = QUEUE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    tmp.replace(QUEUE)


def update(qid, **kw):
    with locked("queue"):
        rows = items()
        for r in rows:
            if r["id"] == qid:
                r.update(kw)
        save(rows)


def gate():
    """tests/gate.py of the main checkout: the one selector, runner and result cache."""
    sys.path.insert(0, str(MAIN / "tests"))
    import gate as g
    return g


# ---------------------------------------------------------------- hand in

def files_of(a, b, cwd=None) -> list:
    return [f for f in git("diff", "--name-only", "--no-renames", a, b, cwd=cwd).split("\n") if f]


def needs_cases(base, sha, cwd=None) -> str:
    """Why this range lacks cases of its own ('' = fine): a feat / fix commit changes code and nothing under tests/."""
    files = files_of(base, sha, cwd)
    code = [f for f in files if f.startswith(CODE) and not f.endswith((".md", ".json", ".txt"))]
    subjects = git("log", "--format=%s%n%b", f"{base}..{sha}", cwd=cwd)
    kind = re.search(r"^(feat|fix)(\(.*?\))?:", subjects, re.M)
    if code and kind and not any(f.startswith("tests/") for f in files):
        return f"{kind[1]}: changes {', '.join(code[:4])} but no case under tests/ covers it; add the normal, edge and error cases"
    return ""


def secrets(sha, base) -> str:
    """The secrets check on everything SHA adds over BASE ('' = clean)."""
    script = MAIN / "dev/tools/secrets-check.sh"
    if not script.exists():
        return ""
    with tempfile.TemporaryDirectory(prefix="jv-mq-") as d:
        wt = Path(d) / "wt"
        git("worktree", "add", "-q", "--detach", "--no-checkout", str(wt), base)
        try:
            git("read-tree", sha, cwd=wt)
            (wt / "dev/tools").mkdir(parents=True)
            for f in ("secrets-check.sh", "secrets-local.txt"):
                src = MAIN / "dev/tools" / f
                src.exists() and (wt / "dev/tools" / f).write_bytes(src.read_bytes())
            r = subprocess.run(["bash", "dev/tools/secrets-check.sh"], cwd=wt, capture_output=True, text=True)
        finally:
            git("worktree", "remove", "--force", str(wt), check=False)
    return "" if r.returncode == 0 else (r.stdout + r.stderr).strip()[-1500:]


def pack(files, title, cwd) -> str:
    """A commit on top of TRUNK holding FILES as they are in the checkout CWD; nothing there is touched."""
    with tempfile.TemporaryDirectory(prefix="jv-mq-") as d:
        env = {"GIT_INDEX_FILE": str(Path(d) / "index")}
        git("read-tree", TRUNK, cwd=cwd, env=env)
        git("add", "-A", "--", *files, cwd=cwd, env=env)
        tree = git("write-tree", cwd=cwd, env=env)
    return git("commit-tree", tree, "-p", TRUNK, "-m", title, cwd=cwd)


def submit(title, branch=None, files=None, job=None, cwd=None, selftest=True, say=print, keep=()) -> dict:
    cwd = Path(cwd or os.getcwd())
    job = job or os.environ.get("DISPATCH_JOB") or ""
    if files:
        sha, branch = pack(files, title, cwd), branch or f"mq/{job or uuid.uuid4().hex[:6]}"
    else:
        branch = branch or git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd)
        if branch in (TRUNK, "HEAD"):
            raise Refused(f"hand in a branch of its own (a worktree), or name your files: --files F ... ({branch} given)")
        sha = git("rev-parse", branch, cwd=cwd)
        if git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd, check=False) == branch \
                and git("status", "--porcelain", "--untracked-files=no", cwd=cwd):
            raise Refused(f"{branch} has uncommitted changes; commit them (or leave them out on purpose) first")
    base = git("merge-base", TRUNK, sha)
    if base == sha:
        raise Refused(f"{branch} has nothing that {TRUNK} lacks")
    why = needs_cases(base, sha)
    if why:
        raise Refused(why)
    qid = f"Q{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    why = secrets(sha, base)
    if why:
        raise Refused("secrets check: " + why)
    if selftest:
        with checkout(f"self-{qid}", sha) as root:
            g = gate()
            picked = [s["uid"] for s in g.select(root, base) if s.get("direct")]
            res = g.run(root, picked, SELF_SEC, say=say)
            red = {u: r for u, r in res.items() if r["ok"] is False}
            if red:
                raise Refused("own cases are red:\n" + failing(red))
    row = {"id": qid, "branch": branch, "sha": sha, "job": job, "title": title, "at": time.time(), "status": "queued",
           **({"keep": list(keep)} if keep else {})}
    with locked("queue"):
        rows = items()
        for r in rows:
            if r["status"] == "queued" and r["branch"] == branch:
                r.update(status="replaced", why=qid)
        git("update-ref", f"refs/mergeq/{qid}", sha)           # keeps the commit even if its worktree goes away
        save(rows + [row])
    return row


def failing(res) -> str:
    return "\n".join(f"{u}: " + " | ".join(r.get("fails") or ["no output"])[:600] + f" (log {r.get('log')})" for u, r in res.items())


# ---------------------------------------------------------------- one round

def workdir() -> Path:
    """WORK, made once, kept out of Spotlight."""
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / ".metadata_never_index").touch(exist_ok=True)
    return WORK


def slow_remove(top):
    """Remove the folder TOP a few files at a time: a tree gone in one go holds fseventsd over a core's half."""
    n = 0
    for d, dirs, files in os.walk(top, topdown=False):
        for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(d, f))
            n += 1
            if n % PACE[1] == 0:
                time.sleep(PACE[2])
        with contextlib.suppress(OSError):
            os.rmdir(d)
    shutil.rmtree(top, ignore_errors=True)          # what was written meanwhile


def drop_tree(wt):
    slow_remove(wt)
    slow_remove(APPLE_PYC / str(wt).lstrip("/"))    # its bytecode, kept there by Python
    git("worktree", "remove", "--force", str(wt), check=False, bg=True)
    git("worktree", "prune", check=False)


def grow_tree(wt, sha):
    """A new worktree WT at SHA, written a few files at a time (git's own 2 s of it put fseventsd at 179%)."""
    git("worktree", "add", "-q", "--detach", "--no-checkout", str(wt), sha)
    git("read-tree", "HEAD", cwd=wt)
    names = git("ls-files", "-z", cwd=wt).split("\0")
    p = subprocess.Popen(["git", "-C", str(wt), "checkout-index", "-q", "-f", "-u", "-z", "--stdin"], stdin=subprocess.PIPE, preexec_fn=background)
    with p.stdin:
        for i in range(0, len(names), PACE[0]):
            p.stdin.write("".join(n + "\0" for n in names[i:i + PACE[0]] if n).encode("utf-8", "surrogateescape"))
            p.stdin.flush()
            time.sleep(PACE[2])
    if p.wait():
        raise RuntimeError(f"git checkout-index in {wt} ended with {p.returncode}")


def reuse(wt, sha) -> bool:
    """Move the kept worktree WT to SHA in place: only changed files are written, nothing left from the last round."""
    stamp = wt / ".git"
    if not stamp.is_file() or time.time() - stamp.stat().st_mtime > KEPT_DAYS * 86400 or not ok("rev-parse", "--git-dir", cwd=wt):
        return False
    try:
        was = git("rev-parse", "HEAD", cwd=wt)
        git("checkout", "-q", "--detach", "--force", sha, cwd=wt, bg=True)
        git("clean", "-ffdxq", *(f"-e/{d}" for d in KEPT_INPUTS), cwd=wt, bg=True)
        forget_bytecode(wt, files_of(was, sha, wt))
        return git("rev-parse", "HEAD", cwd=wt) == git("rev-parse", sha)
    except RuntimeError:
        return False


@contextlib.contextmanager
def checkout(name, sha):
    """A worktree of our own at SHA (WORK/mergeq-NAME): the batch and probe ones are kept and moved, others removed."""
    legacy = MAIN / ".claude/worktrees" / f"mergeq-{name}"
    if legacy.exists():                                    # where rounds kept it before 12/21
        drop_tree(legacy)
    wt, keep = workdir() / f"mergeq-{name}", name in KEPT_TREES
    if not (keep and reuse(wt, sha)):
        drop_tree(wt)
        grow_tree(wt, sha)
    try:
        yield wt
    finally:
        if not keep:
            drop_tree(wt)


OVERLAP = "another session's uncommitted edits in the main checkout overlap yours in "
LANG = re.compile(r"static/i18n/[^/]+/[^/]+\.json$")


def merge_keys(old, ours, theirs):
    """Three-way merge of two versions of a flat language file by key (bytes), None when both changed one key
 differently. Every change adds keys in the same few places, so by line nearly any two branches collide."""
    try:
        o, a, b = (json.loads(x or b"{}") for x in (old, ours, theirs))
    except ValueError:
        return None
    out, last = dict(a), None
    for k in [*o, *(k for k in b if k not in o)]:
        if b.get(k) == o.get(k):
            continue
        if a.get(k) not in (o.get(k), b.get(k)):
            return None
        if k not in b:
            out.pop(k, None)
        elif k in out:
            out[k] = b[k]
    for k in b:                                                # new keys go in after the key they follow in THEIRS
        if k not in out and k not in o:
            rows = list(out.items())
            at = list(out).index(last) + 1 if last in out else len(rows)
            out = dict(rows[:at] + [(k, b[k])] + rows[at:])
        last = k
    return (json.dumps(out, ensure_ascii=False, indent=1) + "\n").encode()


def settle(root, names) -> bool:
    """Resolve what needs no judgement in a stopped merge: language files by key, Markdown by keeping both sides' lines."""
    for f in names:
        if not (LANG.search(f) or f.endswith(".md")):
            return False
        old, ours, theirs = (subprocess.run(["git", "-C", str(root), "show", f":{n}:{f}"], capture_output=True).stdout for n in (1, 2, 3))
        text = merge_keys(old, ours, theirs) if LANG.search(f) else union(ours, old, theirs)
        if text is None:
            return False
        (Path(root) / f).write_bytes(text)
        git("add", "--", f, cwd=root)
    return ok("commit", "--no-verify", "-q", "--no-edit", cwd=root)


def union(cur, old, new):
    with tempfile.TemporaryDirectory(prefix="jv-mq-") as d:
        paths = [Path(d) / n for n in ("cur", "old", "new")]
        for p, text in zip(paths, (cur, old, new)):
            p.write_bytes(text)
        return subprocess.run(["git", "merge-file", "-p", "-q", "--union", *map(str, paths)], capture_output=True).stdout


def undone(rows=None) -> list:
    """[{row, sha, revert}] of what a failed live check took back, oldest first; ROWS replaces the list."""
    p = STATE / "undone.json"
    if rows is not None:
        p.write_text(json.dumps(rows, indent=1))
    return json.loads(p.read_text()) if p.exists() else []


def restore(root, row) -> str:
    """Bring back what a rollback reverted of ROW's own commits: to git they are merged already, so merging alone
 would leave them out without a word. A branch that reverted the revert itself is left to its merge."""
    for e in reversed(undone()):
        if not (ok("merge-base", "--is-ancestor", e["sha"], row["sha"], cwd=root) and ok("merge-base", "--is-ancestor", e["revert"], "HEAD", cwd=root)):
            continue
        if git("log", "--format=%h", "-1", f"--grep=This reverts commit {e['revert']}", "HEAD", row["sha"], cwd=root):
            continue
        if not ok("revert", "--no-edit", e["revert"], cwd=root):
            git("revert", "--abort", cwd=root, check=False)
            return f"your earlier commits were taken back by {e['revert'][:9]} and no longer apply; merge {TRUNK}, git revert {e['revert'][:9]} on your branch, settle it and hand in again"
        git("commit", "--amend", "--no-verify", "-q", "-m", git("log", "-1", "--format=%B", cwd=root) + f"\n\nAI Legion-Queue: {row['id']}\nAI Legion-Job: {row['job'] or '-'}", cwd=root)
    return ""


def merge(root, row) -> str:
    """Merge ROW's commit into ROOT's HEAD; '' or why it cannot be."""
    why = restore(root, row)
    if why:
        return why
    if ok("merge-base", "--is-ancestor", row["sha"], "HEAD", cwd=root):
        return ""
    msg = f"merge: {row['title']}\n\nAI Legion-Queue: {row['id']}\nAI Legion-Job: {row['job'] or '-'}"
    r = subprocess.run(["git", "-C", str(root), "merge", "--no-ff", "--no-verify", "-q", "-m", msg, row["sha"]], capture_output=True, text=True)
    if r.returncode == 0:
        return ""
    names = git("diff", "--name-only", "--diff-filter=U", cwd=root, check=False)
    if names and settle(root, names.split("\n")):
        return ""
    git("merge", "--abort", cwd=root, check=False)
    return "merge conflict with what is already in " + TRUNK + " or handed in earlier: " + (names.replace("\n", ", ") or r.stderr.strip()[-300:])


def forget_bytecode(root, files):
    """Drop the compiled copies of FILES: Python trusts one whose source has the same size and second, so switching
 branches within a second would run the other branch's code."""
    for f in (Path(root) / f for f in files if f.endswith(".py")):
        for d in (f.parent / "__pycache__", APPLE_PYC / str(f.parent).lstrip("/")):
            for old in d.glob(f.stem + ".*.pyc"):
                old.unlink(missing_ok=True)


def build(root, base, rows) -> tuple:
    """(rows merged, {id: why}) with ROOT reset to BASE plus every row that merges."""
    was = git("rev-parse", "HEAD", cwd=root)
    good, bad = _build(root, base, rows)
    forget_bytecode(root, {*files_of(base, was, root), *files_of(base, "HEAD", root)})
    return good, bad


def _build(root, base, rows) -> tuple:
    git("reset", "-q", "--hard", base, cwd=root)
    good, bad = [], {}
    for row in rows:
        why = merge(root, row)
        if why:
            bad[row["id"]] = why
        else:
            good.append(row)
    return good, bad


def culprits(g, base, rows, uid, budget) -> tuple:
    """(ids of the rows that break UID, was it red on BASE already, flake): BASE first, then each row that could touch it."""
    with checkout("probe", base) as root:
        if g.run(root, [uid], budget)[uid]["ok"] is False:
            return [], True
        guilty = []
        for row in rows:
            build(root, base, [row])
            if uid in {s["uid"] for s in g.select(root, base)} and g.run(root, [uid], budget)[uid]["ok"] is False:
                guilty.append(row["id"])
        if guilty:
            return guilty, False
        for n, row in enumerate(rows, 1):                      # only red together: the first one that tips it over
            build(root, base, rows[:n])
            if g.run(root, [uid], budget)[uid]["ok"] is False:
                return [row["id"]], False
    return [], False


def untested(picked, res) -> tuple:
    """(cases PICKED (gate.select) that must still finish before the change may go up, how many of its cases did), by RES (gate.run).
 A verdict counts, from the cache too, a red one was dealt with before. Not asked for: the build check every change gets,
 and cases too long for the day."""
    need = [s for s in picked if not s.get("slow") and not (s.get("why") or "").startswith("always:")]
    late = [s for s in need if (res.get(s["uid"]) or {}).get("ok") is None]
    done = len(need) - len(late)
    return [s["uid"] for s in late if s.get("direct") or not done], done


def hold(rec, row, late, done, short):
    """ROW stays queued: LATE of its cases did not finish."""
    tries = (row.get("wait") or {}).get("tries", 0) + 1
    why = ((f"{len(late)} directly affected case(s) did not finish" if done else f"none of its {len(late)} chosen case(s) finished")
           + f": {', '.join(late[:8])}{' ...' if len(late) > 8 else ''}" + (f"; {short}" if short else ""))
    row["wait"] = {"tries": tries, "why": why[:600], "at": time.time(), "next": time.time() + min(AGAIN_SEC[0] * tries, AGAIN_SEC[1])}
    rec["untested"][row["id"]] = why[:600]
    rec["tries"][row["id"]] = tries
    update(row["id"], wait=row["wait"])


def holders(g, root, base, rows, picked, res) -> list:
    """[(row, its unfinished cases, how many finished)] of the branches among ROWS that may not go up yet; with several, each is judged by what it chooses alone."""
    late, done = untested(picked, res)
    if not late:
        return []
    if len(rows) == 1:
        return [(rows[0], late, done)]
    out = []
    for row in rows:
        build(root, base, [row])
        own, n = untested([s for s in g.select(root, base) if s["uid"] in res], res)
        if own:
            out.append((row, own, n))
    return out or [(row, late, done) for row in rows]          # chosen only for them together


def round_once(say=print, deploy=True) -> dict | None:
    """Take every waiting branch to TRUNK, or send it back. Returns the record, None when there is nothing to do."""
    with locked("round", wait=False) as mine:
        rows = [r for r in items() if r["status"] == "queued"]
        if not mine or not rows:
            return None
        rec = {"id": f"R{time.strftime('%Y%m%d-%H%M%S')}", "at": time.time(), "in": [r["id"] for r in rows], "merged": [],
               "back": {}, "untested": {}, "tries": {}, "main_red": {}, "flakes": [], "night": {}, "cases": 0, "cached": 0}
        g, gate_lock = gate(), []
        free = lambda: [gate_lock.pop().close() for _ in gate_lock[:]]
        if hasattr(g, "take_gate"):                            # ours until the tests are over: waiting is not testing time
            gate_lock = [x for x in [g.take_gate(say, LOCK_SEC)] if x]
            if hasattr(g, "drain"):
                t_wait = time.time()
                rec["beside"] = g.drain(say)
                rec["queued_secs"] = round(time.time() - t_wait, 1)
                rows = [r for r in items() if r["status"] == "queued"]      # what came in meanwhile goes along
                rec["in"] = [r["id"] for r in rows]
            if not rows:                                       # all taken back while it waited
                free()
                return None
            os.environ[g.HELD] = "1"
        t0 = time.time()
        for _ in range(3):                                     # main moved under us: take it up from there
            try:
                if _round(rows, rec, say, deploy, free):
                    break
            except Exception as e:                             # noqa: BLE001 (the branches stay queued, the record says why)
                rec["error"] = f"{type(e).__name__}: {e}"[-800:]
                break
        free()
        rec["secs"] = round(time.time() - t0, 1)
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(ROUNDS, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        say(json.dumps(rec, ensure_ascii=False, indent=1))
        return rec


def back(rec, row, why):
    rec["back"][row["id"]] = why[:1500]
    update(row["id"], status="back", why=why[:3000], done=time.time())


def _round(rows, rec, say, deploy, free=lambda: None) -> bool:
    g, base = gate(), git("rev-parse", TRUNK)
    rows, heard = [r for r in rows if r["id"] not in rec["back"] and r["id"] not in rec["untested"]], []

    def listen(line):
        heard.extend(re.findall(r"unit\(s\) wait[^:]*: (.+)", str(line)))
        say(line)
    with checkout("batch", base) as root:
        good, bad = build(root, base, rows)
        for row in rows:
            if row["id"] in bad:
                back(rec, row, bad[row["id"]])
        for row in list(good):                                 # every batch, never an old result
            why = secrets_of(row)
            if why:
                back(rec, row, why if why.startswith("fence") else "secrets check: " + why)
                good.remove(row)
        hit = overlapping(base, good, overlay(base, git("rev-parse", "HEAD", cwd=root), kept(good))[1])      # told before any test runs, not after
        for row in [r for r in good if r["id"] in hit]:
            back(rec, row, OVERLAP + ", ".join(hit[row["id"]]))
            good.remove(row)
        t_gate, idle = time.time(), 0.0                        # idle: kept waiting by the load, not testing time
        while good:
            good, _ = build(root, base, good)
            left = []
            picked = g.select(root, base, night=left)
            res = g.run(root, [s["uid"] for s in picked], max(20, GATE_SEC - (time.time() - t_gate - idle)), say=listen)
            idle += getattr(g, "HELD_FOR", {}).get("secs", 0.0)
            rec["cases"], rec["cached"] = len(res), sum(bool(r.get("cached")) for r in res.values())
            rec["night"] = {u: r.get("deferred") or "no time left" for u, r in res.items() if r["ok"] is None}
            rec["night"].update((u, "runs at night only") for u in left)
            red = {u: r for u, r in res.items() if r["ok"] is False and u not in rec["main_red"]}
            rec["gate_secs"], rec["held_secs"] = round(time.time() - t_gate, 1), round(idle, 1)
            dropped = False
            for uid, r in red.items():
                if uid not in rec["flakes"] and g.run(root, [uid], SELF_SEC)[uid]["ok"]:
                    rec["flakes"].append(uid)
                    continue
                guilty, on_main = culprits(g, base, good, uid, SELF_SEC)
                if on_main:
                    rec["main_red"][uid] = failing({uid: r})[:800]
                if not guilty and not on_main:                 # red once, never again however it is put together
                    rec["flakes"].append(uid)
                for row in [x for x in good if x["id"] in guilty]:
                    back(rec, row, "these cases fail with your change:\n" + failing({uid: r}))
                    good.remove(row)
                    dropped = True
            if not dropped:
                held = holders(g, root, base, good, picked, res)
                for row, late, done in held:
                    hold(rec, row, late, done, heard[-1] if heard else "")
                    good.remove(row)
                if not held:
                    break
        if not good:
            rec["night"] = {}                                  # nothing went up that the night would have to make good
        if rec["night"] or rec["flakes"]:
            g.defer([*rec["night"], *rec["flakes"]], f"merge round {rec['id']}")
        if not good:
            return True
        new = git("rev-parse", "HEAD", cwd=root)
        clash = publish(base, new, kept(good))
        if clash is None:
            say(f"{TRUNK} moved during the round; starting over from it")
            return False
        if clash:
            hit = overlapping(base, good, clash)
            for row in [r for r in good if r["id"] in hit]:
                back(rec, row, OVERLAP + ", ".join(hit[row["id"]]))
            return not [r for r in good if r["id"] not in rec["back"]]
        rec["base"], rec["head"] = base, new
        for row in good:
            rec["merged"].append(row["id"])
            update(row["id"], status="merged", head=new, done=time.time(), wait=None)
        free()                                                 # a restart waits for the service to fall idle (10 min on)
        if deploy:
            go_live(base, new, rec, good, root, say)
    return True


def secrets_of(row) -> str:
    return secrets(row["sha"], git("merge-base", TRUNK, row["sha"]))


# ---------------------------------------------------------------- main checkout

def blob(sha, path):
    r = subprocess.run(["git", "-C", str(MAIN), "show", f"{sha}:{path}"], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def merged_text(cur, old, new, name=""):
    """CUR (the checkout's file, maybe edited by someone) with OLD -> NEW applied; None when both changed the same lines."""
    if cur == old or cur == new:
        return new
    if old is not None and new == old:
        return cur
    if cur is None or old is None or new is None or b"\0" in cur[:8000] + new[:8000]:
        return None
    with tempfile.TemporaryDirectory(prefix="jv-mq-") as d:
        paths = [Path(d) / n for n in ("cur", "old", "new")]
        for p, text in zip(paths, (cur, old, new)):
            p.write_bytes(text)
        r = subprocess.run(["git", "merge-file", "-p", "-q", *map(str, paths)], capture_output=True)
    return r.stdout if r.returncode == 0 else merge_keys(old, cur, new) if LANG.search(name) else None


def overlay(base, new, keep=()) -> tuple:
    """({path: (text there now, text to write)}, {path: True} that cannot be merged) for bringing BASE..NEW to the main
 checkout; the files in KEEP stay there as they are."""
    todo, clash = {}, {}
    for f in files_of(base, new):
        p = MAIN / f
        cur, old, want = p.read_bytes() if p.is_file() else None, blob(base, f), blob(new, f)
        if f in keep:
            todo[f] = (cur, cur)
            continue
        text = merged_text(cur, old, want, f)
        if text is None and not (want is None and cur in (old, None)):
            clash[f] = True
        todo[f] = (cur, text if want is not None or cur != old else None)
    return todo, clash


def kept(rows) -> set:
    return {f for r in rows for f in r.get("keep") or ()}


def overlapping(base, rows, clash) -> dict:
    """{row id: files} of the branches among ROWS that change the files in CLASH."""
    hits = {r["id"]: sorted(set(clash) & set(files_of(git("merge-base", base, r["sha"]), r["sha"]))) for r in rows}
    return {i: fs for i, fs in hits.items() if fs} or {r["id"]: sorted(clash) for r in rows if clash}


def publish(base, new, keep=()):
    """Move TRUNK from BASE to NEW and bring the main checkout along. {} = done, {path:..} = files that cannot be
 merged into uncommitted edits there (nothing was changed), None = TRUNK is no longer at BASE."""
    if git("rev-parse", "--abbrev-ref", "HEAD") != TRUNK:
        raise RuntimeError(f"the main checkout is not on {TRUNK}")
    todo, clash = overlay(base, new, keep)
    if clash:
        return clash
    if not ok("update-ref", f"refs/heads/{TRUNK}", new, base):
        return None
    for f, (cur, text) in todo.items():
        p = MAIN / f
        if text is None:
            p.unlink(missing_ok=True)
            with contextlib.suppress(OSError):      # as git does: no empty folder stays behind the last file of it
                os.removedirs(p.parent)
        elif text != cur:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + f".mq{os.getpid()}")
            tmp.write_bytes(text)
            mode = git("ls-tree", new, "--", f).split(" ", 1)[0]
            tmp.chmod(0o755 if mode == "100755" else 0o644)
            tmp.replace(p)
    git("reset", "-q", "HEAD", "--", *todo, check=False)
    return {}


# ---------------------------------------------------------------- going live

def redeploy(files) -> tuple:
    """(restarted fine, last line) of one `tenthlegionctl redeploy` for the service files among FILES ('' = none needed)."""
    own = [f for f in files if SERVED.match(f) and (MAIN / f).exists()]
    if not own:
        return True, ""
    dirty = set(git("diff", "--name-only", "HEAD", "--", *own).split("\n"))
    named = [f for f in own if f not in dirty] or ["tenthlegion/core/mergeq.py"]      # others' edits in a file: it loads all the same
    # an edited file is not named, so ask for the restart outright: judged by the named ones alone nothing had changed 
    r = subprocess.run([str(MAIN / "tenthlegionctl"), "redeploy", *(["--restart"] if dirty & set(own) else []), "--files", *named], cwd=MAIN, capture_output=True, text=True)
    return r.returncode == 0, ((r.stdout + r.stderr).strip().split("\n") or [""])[-1]


def smoke(head) -> tuple:
    script = MAIN / "tenthlegion/tools/smoke.py"
    if not script.exists():
        return True, "no smoke check"
    for _ in range(2):                                         # a service just up may still be connecting
        r = subprocess.run([sys.executable, str(script), "--no-message"], cwd=MAIN, capture_output=True, text=True, timeout=180)
        if r.returncode == 0:
            break
        time.sleep(15)
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-1500:]


def go_live(base, new, rec, rows, root, say):
    files = files_of(base, new)
    fine, line = redeploy(files)
    rec["redeploy"] = line
    good, out = smoke(new) if fine and any(SERVED.match(f) or f.startswith("tenthlegion/web/static/") for f in files) else (fine, "")
    rec["smoke"] = "ok" if good else out
    if good:
        return
    say("live check failed, taking the batch back")
    git("reset", "-q", "--hard", new, cwd=root)
    merges, gone = git("rev-list", "--first-parent", f"{base}..{new}", cwd=root).split(), []
    for sha in merges:
        git("revert", "--no-edit", *(["-m", "1"] if len(git("rev-list", "--parents", "-n1", sha, cwd=root).split()) > 2 else []), sha, cwd=root)
        tag = re.search(r"^AI Legion-Queue: (\S+)", git("log", "-1", "--format=%B", sha, cwd=root), re.M)
        gone += [{"row": r["id"], "sha": r["sha"], "revert": git("rev-parse", "HEAD", cwd=root)} for r in rows if tag and r["id"] == tag[1]]
    rec["rolled_back"] = publish(new, git("rev-parse", "HEAD", cwd=root), kept(rows)) == {}
    rec["rolled_back"] and undone([*undone(), *gone][-100:])
    rec["redeploy_back"] = redeploy(files)[1]
    rec["merged"] = []
    for row in rows:
        back(rec, row, "the live check failed after this batch went up, so it was taken back:\n" + (out or line))


# ---------------------------------------------------------------- what became of a branch

def outcome(row, now=None, rounds=None) -> dict:
    """{open, text}: a branch is settled once it is live (its round over: restart and live check done), sent back, dropped or
 replaced. `merged` alone is not settled: the live check can still take it back."""
    now, st = now or time.time(), row["status"]
    head = f"{row['id']} ({row['branch']}): "
    if st == "queued":
        w = row.get("wait")
        return {"open": True, "text": head + (f"not tested yet, so not live; tried {w['tries']} time(s), tried again by itself: {w['why']}" if w
                                              else "waiting for its round or being tested")}
    if st != "merged":
        return {"open": False, "text": head + (f"came back, not live. {row.get('why') or ''}"[:1500] if st == "back" else st)}
    if rounds is None:
        rounds = ROUNDS.read_text().splitlines()[-200:] if ROUNDS.exists() else []
    rec = next((r for r in map(json.loads, reversed(rounds)) if row["id"] in r["merged"]), None)
    if rec:
        return {"open": False, "text": head + f"live on {TRUNK}, head {str(rec.get('head'))[:9]}, {rec.get('redeploy') or 'no restart needed'}; "
                                              f"live check: {rec.get('smoke') or 'not run'}"}
    if now - (row.get("done") or now) > LOST_SEC:
        return {"open": False, "text": head + f"merged as {str(row.get('head'))[:9]}, but its round left no record of the restart: check the live service"}
    return {"open": True, "text": head + f"merged as {str(row.get('head'))[:9]}, restart and live check not over yet"}


def wait(qid, minutes=60, every=10, say=print) -> int:
    """0 live, 1 came back / dropped, 2 no such id or still open after MINUTES. For a background command: its end wakes the agent."""
    end = time.time() + minutes * 60
    while True:
        row = next((r for r in items() if r["id"] == qid), None)
        got = outcome(row) if row else {"open": False, "text": f"no such hand-in: {qid}"}
        if not got["open"] or time.time() >= end:
            say(got["text"] + (f" (still open after {minutes:g} min)" if got["open"] else ""))
            return 2 if got["open"] or not row else 0 if row["status"] == "merged" else 1
        time.sleep(max(0.05, min(every, end - time.time())))


# ---------------------------------------------------------------- service side

def call_back(row):
    """Give a branch that came back to its agent, in its own session, with the failing text."""
    if not row.get("job"):
        return False
    r = subprocess.run([sys.executable, str(MAIN / "tenthlegion/dispatch/dispatch.py"), "follow", row["job"],
                        f"The merge queue sent your branch {row['branch']} back ({row['id']}, {row['title']}). Change only what broke, run its cases and hand it in again: "
                        f"python3 tenthlegion/core/mergeq.py submit. What it said:\n{row.get('why', '')[:2500]}",
                        "--background", "The other branches of the batch went live without you.", "--problem", "This branch did not pass the merge queue.",
                        "--goal", "Fix it and hand it in again.", "--no-outward", "code only, nothing is sent out"], cwd=MAIN, capture_output=True, text=True)
    return r.returncode == 0


class Keeper(threading.Thread):
    """Runs a round (its own process, outside every agent, so nobody's freeze stops it) once branches have gathered."""

    def __init__(self, notify, every=20):
        super().__init__(name="merge-queue", daemon=True)
        self.notify, self.every, self.proc = notify, every, None

    def due(self, now=None) -> bool:
        with locked("round", wait=False) as free:              # one left running by the service before a restart
            if not free:
                return False
        rows = [] if (STATE / "hold").exists() else [r for r in items() if r["status"] == "queued"]     # `touch hold`: pause it
        now, fresh = now or time.time(), [r for r in rows if not r.get("wait")]
        if fresh:                                              # those held untested go along
            return now - max(r["at"] for r in fresh) >= GATHER_SEC
        return any(now >= r["wait"]["next"] and (now >= r["wait"]["at"] + ROOM_SEC or self.room()) for r in rows) and not self.lane()

    def room(self) -> bool:
        from core import batchguard
        return batchguard.may_start("merge")[0]

    def lane(self) -> bool:
        """Is a whole test run going? A new branch may ask it to wait; one tried again does not, or the night run would never get through."""
        sys.path.append(str(MAIN / "tenthlegion" / "dispatch"))
        try:
            import heavylock
            import runlock
            return bool(heavylock.holder(runlock.LOCK))
        except Exception:                                      # noqa: BLE001 (no answer: the round itself waits for it)
            return False
        finally:
            sys.path.pop()

    def tick(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = None
        self.tell()
        if self.due():
            LOGS.mkdir(parents=True, exist_ok=True)
            with open(LOGS / f"round-{time.strftime('%Y%m%d-%H%M%S')}.log", "w") as out:
                self.proc = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), "round"], cwd=MAIN, stdout=out,
                                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)

    def tell(self):
        """Each finished round once: one chat line, and every branch sent back goes to its agent."""
        told = STATE / "told"
        seen = told.read_text().split() if told.exists() else []
        for line in ROUNDS.read_text().splitlines() if ROUNDS.exists() else []:
            rec = json.loads(line)
            if rec["id"] in seen:
                continue
            told.write_text("\n".join(seen := [*seen, rec["id"]]))      # never cut: an id dropped here is a round told again
            rows = {r["id"]: r for r in items()}
            for qid in rec["back"]:
                qid in rows and call_back(rows[qid])
            self.notify(summary(rec, rows))

    def run(self):
        while True:
            try:
                self.tick()
            except Exception:                                  # noqa: BLE001 (the queue must outlive one bad tick)
                import logging
                logging.getLogger("tenthlegion").exception("merge queue tick failed")
            time.sleep(self.every)


def summary(rec, rows) -> str:
    from core import i18n
    name = lambda q: (rows.get(q) or {}).get("title") or q
    sep = i18n.t("server.mergeq.sep")
    parts = [i18n.t("server.mergeq.up", n=len(rec["merged"]), list=sep.join(map(name, rec["merged"])), secs=round(rec["secs"]))] if rec["merged"] else []
    if rec["back"]:
        parts.append(i18n.t("server.mergeq.back", n=len(rec["back"]), list=sep.join(map(name, rec["back"]))))
    stuck = {q: n for q, n in (rec.get("tries") or {}).items() if n >= STUCK_AT and n % STUCK_AT == 0 and (n // STUCK_AT) & (n // STUCK_AT - 1) == 0}
    if stuck:
        parts.append(i18n.t("server.mergeq.stuck", n=len(stuck), tries=max(stuck.values()), list=sep.join(map(name, stuck))))
    for key, field in (("main_red", "main_red"), ("night", "night")):
        if rec.get(field):
            parts.append(i18n.t("server.mergeq." + key, list=sep.join(rec[field])))
    if rec.get("error"):
        parts.append(i18n.t("server.mergeq.error", error=rec["error"][:200]))
    return "\n".join(parts) or i18n.t("server.mergeq.none")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mergeq.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("--branch")
    s.add_argument("--files", nargs="+")
    s.add_argument("--title", required=True)
    s.add_argument("--job")
    s.add_argument("--no-selftest", action="store_true")
    s.add_argument("--keep", nargs="+", default=[], help="files whose version in the main checkout is this branch's plus later uncommitted work: left as they are")
    r = sub.add_parser("round")
    r.add_argument("--no-deploy", action="store_true")
    sub.add_parser("status")
    sub.add_parser("drop").add_argument("id")
    w = sub.add_parser("wait")
    w.add_argument("id")
    w.add_argument("--minutes", type=float, default=60)
    a = ap.parse_args(argv)
    if a.cmd == "submit":
        try:
            row = submit(a.title, a.branch, a.files, a.job, selftest=not a.no_selftest, keep=a.keep)
        except Refused as e:
            print(f"refused: {e}")
            return 1
        print(f"handed in: {row['id']} {row['branch']} {row['sha'][:9]}; the queue tests and ships it with the others, you can end. "
              f"Only if you need its live result: run `python3 tenthlegion/core/mergeq.py wait {row['id']}` once with run_in_background, it ends when the branch is live or came back")
    elif a.cmd == "round":
        rec = round_once(deploy=not a.no_deploy)
        return 1 if rec and (rec.get("error") or rec["back"]) else 0
    elif a.cmd == "wait":
        return wait(a.id, a.minutes)
    elif a.cmd == "drop":
        update(a.id, status="dropped", done=time.time())
    else:
        for row in items()[-30:]:
            print(f"{row['id']} {row['status']:<8} {row['branch']:<24} {row['title'][:60]}  {str(row.get('why') or (row.get('wait') or {}).get('why') or '')[:100]!r}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))
    sys.exit(main())
