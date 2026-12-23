# SPDX-License-Identifier: MIT
"""After a failed night pass (core/nightly.py): which commit broke each benchmark, and one repair job per such commit.

A detached process started by nightly inside its night window, so a service restart does not end it. Per failed benchmark:
1. alone run it again by itself in the working tree: green now -> "flake", nobody is blamed;
2. clean run it in a throwaway checkout of the commit the night ran on (autopush.clean_checkout): green there ->
 "dirty", the failure comes from uncommitted edits, no commit is blamed;
3. bisect the first-parent commits since the benchmark's last green night, at most STEPS runs -> "culprit". A start
 that was never recorded green is itself tested first (a failure there -> "old"); steps used up -> "range".
 A run that gives no verdict (deferred, timed out) -> "unsure"; the window closes -> "window".
Then one dispatch.py run per culprit commit, however many benchmarks it broke, never twice for the same commit, and
tests/gate.py note_missed for what the daytime pick had left out of that commit.

nightly hands over a request file and folds the result file into state/nightly_tests.json (`fix` of the night pass):
 {"done", "found": [{benchmark, verdict, lines, commit, branch, job, subject, steps, repair, missed}]}
`green` {benchmark: commit of its last green night} and `repairs` {commit: job id} sit beside the passes.
 nightfix.py REQUEST.json
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import batchguard, i18n  # noqa: E402

# the shell's python3: a benchmark that names no interpreter is written for it, not for the service's 3.9 (22 was red every night)
PY = sys.executable if sys.version_info >= (3, 10) else shutil.which("python3", path="/opt/homebrew/bin:/usr/local/bin") or sys.executable
STEPS = 5
LINES = 8
RUN_MIN_S, RUN_MAX_S = 300, 5400
GATE_MIN_S, GATE_MAX_S = 60, 600
PROJECT = "tenthlegion-workspace"
JOB_LINE = "DISPATCH_JOB "
DONE_RE = re.compile(r"^-{8} (\S+): (PASS|FAIL)\b", re.M)
MERGE_RE = re.compile(r"^Merge (?:remote-tracking )?branch '([^']+)'")


def results(text) -> dict:
    """{benchmark: passed} of a tests/run.py log: its summary, else the per-benchmark end lines of a run cut short."""
    if "======== summary" in text:
        rows = re.findall(r"^(PASS|FAIL)\s+(\S+)", text.split("======== summary", 1)[1], re.M)
        return {name: word == "PASS" for word, name in rows}
    return {name: word == "PASS" for name, word in DONE_RE.findall(text)}


def git(ws, *args) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True, env=env, timeout=120)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def run_bench(root, name, timeout):
    """(True / False / None = no verdict, failing lines) of one benchmark run alone in checkout ROOT."""
    if not (Path(root) / "tests" / name / "run.py").exists():
        return True, []                                     # not there yet at this commit: it cannot have been broken
    p = subprocess.Popen([PY, "tests/run.py", name.split("-", 1)[0]], cwd=str(root), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    try:
        out = p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        p.terminate()                                       # run.py's own handler sweeps the benchmark it started
        try:
            p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
        return None, []
    ok = results(out).get(name) if "======== summary" in out else None
    return ok, [x[:200] for x in out.split("======== summary")[0].splitlines() if x.startswith(("FAIL ", "DIFF "))][:LINES]


def blame(ws, sha) -> dict:
    """Commit SHA as the report names it: short id, subject, branch, the dispatched job in its trailer (a merge: in what it merged)."""
    subject = git(ws, "log", "-1", "--format=%s", sha)
    trailer = "--format=%(trailers:key=Tenth Legion-Job,valueonly)"
    parents = git(ws, "log", "-1", "--format=%P", sha).split()
    jobs = git(ws, "log", "-1", trailer, sha).split() or (git(ws, "log", trailer, f"{sha}^1..{sha}").split() if len(parents) > 1 else [])
    m = MERGE_RE.match(subject)
    entry = git(ws, "log", "-1", "--format=%(trailers:key=Tenth Legion-Queue,valueonly)", sha).split()     # a merge queue commit
    return {"commit": sha, "subject": subject[:120], "branch": m[1] if m else entry[0] if entry else git(ws, "branch", "--show-current"),
            "job": jobs[0] if jobs else ""}


class Hunt:
    """One night's failed benchmarks. BENCH(root, name, timeout) and CHECKOUT(ws, sha) -> context manager are replaceable (tests)."""

    def __init__(self, ws, head, green, deadline, bench=run_bench, checkout=None, times=None):
        self.ws, self.head, self.green, self.deadline = Path(ws), head, green or {}, deadline
        self.bench, self.checkout, self.times = bench, checkout, times or {}

    def room(self, name) -> float:
        """Seconds a run of NAME may take, 0 when the window is too short for it."""
        left, est = self.deadline - time.time(), self.times.get(name) or 120.0
        return min(left, max(RUN_MIN_S, min(RUN_MAX_S, est * 3))) if left > est else 0

    def run(self, root, name):
        secs = self.room(name)
        if not secs:
            raise TimeoutError
        return self.bench(root, name, secs)

    def at(self, wt, sha, name):
        git(wt, "checkout", "-q", "-f", "--detach", sha)
        return self.run(wt, name)

    def one(self, name) -> dict:
        out = {"benchmark": name, "verdict": "unsure", "lines": [], "steps": 0}
        try:
            for _ in range(20):                  # room first: 10 min at most
                if batchguard.may_start("nightfix")[0]:
                    break
                time.sleep(30)
            ok, out["lines"] = self.run(self.ws, name)
            if ok is not False:
                return dict(out, verdict="flake" if ok else "unsure")
            with self.checkout(self.ws, self.head) as wt:
                ok, lines = self.run(wt, name)
                if ok is not False:
                    return dict(out, verdict="dirty" if ok else "unsure")
                out["lines"] = lines or out["lines"]
                return self.bisect(wt, name, out)
        except TimeoutError:
            return dict(out, verdict="window")

    def bisect(self, wt, name, out) -> dict:
        known = self.green.get(name)
        try:
            chain = git(self.ws, "rev-list", "--first-parent", "--reverse", f"{known}..{self.head}").split() if known else []
        except RuntimeError:                                # that commit is gone (history rewritten)
            known = None
        if not known:
            chain = git(self.ws, "rev-list", "--first-parent", "--reverse", f"--max-count={2 ** (STEPS - 1) + 1}", self.head).split()
            known, chain = chain[0], chain[1:]
            out["steps"] = 1
            ok = self.at(wt, known, name)[0]
            if ok is not True:
                return dict(out, verdict="old" if ok is False else "unsure")
        if not chain:
            return dict(out, verdict="unsure")              # green and red on the very same commit
        lo, hi = -1, len(chain) - 1                         # chain[lo] green, chain[hi] red
        while hi - lo > 1 and out["steps"] < STEPS:
            mid = (lo + hi) // 2
            out["steps"] += 1
            ok, lines = self.at(wt, chain[mid], name)
            if ok is None:
                return dict(out, verdict="unsure")
            if ok:
                lo = mid
            else:
                hi, out["lines"] = mid, lines or out["lines"]
        if hi - lo > 1:
            return dict(out, verdict="range", since=chain[lo] if lo >= 0 else known, commit=chain[hi])
        return dict(out, verdict="culprit", **blame(self.ws, chain[hi]))


# ---------------------------------------------------------------- what follows from a culprit

def dispatch_repair(ws, rows) -> str:
    """Hand one culprit commit (every benchmark it broke, ROWS) to one agent; the job id, "" when it was not taken."""
    r0, names = rows[0], ", ".join(r["benchmark"] for r in rows)
    say = lambda key, **k: i18n.t("prompts.nightfix." + key, names=names, commit=r0["commit"][:10], subject=r0["subject"], **k)
    cmd = [sys.executable, str(Path(ws) / "tenthlegion/dispatch/dispatch.py"), "run", PROJECT, say("task", keys=" ".join(
        r["benchmark"].split("-", 1)[0] for r in rows)), "--new", say("new"), "--background", say("background", branch=r0["branch"], job=r0["job"] or "-"),
           "--problem", say("problem", lines="\n".join(x for r in rows for x in r["lines"]) or "-"), "--goal", say("goal"),
           "--no-outward", "edits code and runs tests in this repository only"]
    env = {k: v for k, v in os.environ.items() if k != "DISPATCH_JOB" and not k.startswith("GIT_")}
    r = subprocess.run(cmd, cwd=str(ws), env=env, capture_output=True, text=True, timeout=120)
    line = next((x for x in r.stdout.splitlines() if x.startswith(JOB_LINE)), "")
    if not line:
        print("repair not dispatched:", (r.stderr or r.stdout)[-400:], flush=True)
    return json.loads(line[len(JOB_LINE):])["id"] if line else ""


def missed_units(gate, ws, sha, name, budget) -> list:
    """Units of benchmark NAME that fail now and that the daytime gate does not pick for commit SHA."""
    key, night = name.split("-", 1)[0], []
    chosen = {x["uid"] for x in gate.select(str(ws), git(ws, "rev-parse", f"{sha}^1"), sha, night=night)}
    rest = [u for u, x in gate.units(str(ws)).items() if x["key"] == key and x["kind"] != "night" and u not in chosen]
    if rest == [key]:                                       # the benchmark is one unit, already seen failing
        return rest
    res = gate.run(str(ws), rest, budget) if rest else {}
    return [u for u in rest if res[u]["ok"] is False]


def note_missed(ws, row, left, gate=None) -> list:
    """[units] tests/gate.py was told to pick from now on for the culprit's paths; [] without a gate or with no time left."""
    if left < GATE_MIN_S:
        return []
    try:
        if gate is None:
            if str(Path(ws) / "tests") not in sys.path:
                sys.path.insert(0, str(Path(ws) / "tests"))
            import gate
        uids = missed_units(gate, ws, row["commit"], row["benchmark"], min(left, GATE_MAX_S))
        paths = git(ws, "-c", "core.quotePath=false", "diff", "--name-only", f"{row['commit']}^1", row["commit"]).splitlines()
        for p in paths:
            for uid in uids:
                gate.note_missed(p, uid)
        return uids
    except Exception as e:                                  # no gate, or it refused: the night's result stands without it
        print(f"gate not told about {row['benchmark']}: {type(e).__name__}: {e}", flush=True)
        return []


def work(req, save, hunt=None, repair=dispatch_repair, missed=note_missed) -> dict:
    """Carry out request REQ; SAVE(result) after every benchmark, so a killed process leaves what it had found."""
    ws, repairs = Path(req["ws"]), dict(req.get("repairs") or {})
    times = req.get("times") or {}
    hunt = hunt or Hunt(ws, req["head"], req.get("green"), req["deadline"], checkout=_checkout, times=times)
    out = {"done": False, "found": []}
    for name in sorted(req["failed"], key=lambda n: times.get(n) or 120.0):      # short ones first: more get an answer
        try:
            row = hunt.one(name)
        except Exception as e:
            row = {"benchmark": name, "verdict": "unsure", "lines": [f"{type(e).__name__}: {e}"[:200]], "steps": 0}
        out["found"].append(row)
        save(out)
    by = {}
    for row in out["found"]:
        if row["verdict"] == "culprit":
            by.setdefault(row["commit"], []).append(row)
    for sha, rows in by.items():
        job = repairs.get(sha) or repair(ws, rows)
        if job:
            repairs[sha] = job
        for row in rows:
            row.update(repair=job, missed=[])
        save(out)
    for row in [r for rows in by.values() for r in rows]:  # last: the repairs are out before the gate takes its time
        row["missed"] = missed(ws, row, req["deadline"] - time.time())
        save(out)
    out["done"] = True
    save(out)
    return out


FIXTURE = re.compile(r"""tests/private/([\w.-]+)|["']private["']\s*/\s*["']([\w.-]+)""")
OUTPUTS = {"logs", "shots", "design", "gate", "deps"}       # what tests write under tests/private, never read as input


def inputs(ws) -> list:
    """The git-ignored files a benchmark can need: the gate's own list plus every tests/private entry a tracked test names.
 All 250,000 ignored files used to be cloned for one failed night."""
    if str(Path(ws) / "tests") not in sys.path:
        sys.path.insert(0, str(Path(ws) / "tests"))
    import gate
    names = set()
    for rel in git(ws, "ls-files", "--", "tests").splitlines():
        if rel.endswith((".py", ".sh", ".json")):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                names |= {a or b for a, b in FIXTURE.findall((Path(ws) / rel).read_text(encoding="utf-8"))}
    return [*gate.CLONE, *(f"tests/private/{n}" for n in sorted(names - OUTPUTS))]


def _checkout(ws, sha):
    from core import autopush
    return autopush.clean_checkout(ws, sha, {"__pycache__"}, inputs=inputs(ws), role="night")


# ---------------------------------------------------------------- nightly's side

def closed(state, st, text, ws, deadline, launch=None) -> None:
    """A pass ended (ST, log TEXT): remember its greens, and for a failed night start the search while the window is open."""
    if not st.get("head"):
        return
    res = results(text)
    state.setdefault("green", {}).update({n: st["head"] for n, ok in res.items() if ok})
    failed = [n for n, ok in res.items() if not ok]
    if st.get("pass") != "night" or not failed or time.time() >= deadline:
        return
    log = Path(ws) / st["log"]
    try:
        times = json.loads((Path(ws) / "tests/private/bench-times.json").read_text())
    except (OSError, ValueError):
        times = {}
    req, out = log.with_suffix(".fix-request.json"), log.with_suffix(".fix.json")
    req.write_text(json.dumps({"ws": str(ws), "head": st["head"], "failed": failed, "green": state["green"], "times": times,
                               "repairs": state.get("repairs") or {}, "deadline": deadline, "out": str(out)}, indent=1))
    st["fix"] = {"pid": (launch or _launch)(req), "file": str(out.relative_to(ws)), "found": []}


def _launch(req) -> int:
    with open(Path(req).with_suffix(".log"), "w") as out:
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(req)], stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True).pid


def collect(state, st, ws, alive) -> bool:
    """Fold the search's result into ST; True while it is still searching (the report waits for it)."""
    fix = st.get("fix")
    if not fix or fix.get("done"):
        return False
    running = alive(fix["pid"])                             # asked before reading: what it wrote last is not missed
    try:
        fix["found"] = json.loads((Path(ws) / fix["file"]).read_text(encoding="utf-8"))["found"]
    except (OSError, ValueError, KeyError):
        pass
    if running:
        return True
    fix["done"] = True
    state.setdefault("repairs", {}).update({r["commit"]: r["repair"] for r in fix["found"] if r.get("repair")})
    return False


def report(st) -> str:
    """The lines the morning report adds: per benchmark what was found and who repairs it."""
    out = []
    for r in (st.get("fix") or {}).get("found") or []:
        key = r["verdict"] if r["verdict"] != "culprit" or r.get("repair") else "culprit_only"
        out.append("  " + i18n.t("server.nightfix." + key, name=r["benchmark"], commit=(r.get("commit") or "")[:7], subject=r.get("subject", ""),
                                 since=(r.get("since") or "")[:7], branch=r.get("branch") or "-", job=r.get("job") or "-", repair=r.get("repair", "")))
    return "\n".join(out) + "\n" if out else ""


def main(path) -> int:
    os.setpriority(os.PRIO_PROCESS, 0, max(15, os.getpriority(os.PRIO_PROCESS, 0)))
    req = json.loads(Path(path).read_text(encoding="utf-8"))

    def save(result):
        tmp = Path(req["out"] + ".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, req["out"])
    work(req, save)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
