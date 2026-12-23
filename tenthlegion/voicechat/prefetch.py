# SPDX-License-Identifier: MIT
"""Prepare the current question's materials ahead of his asks, outside the brain (the user the brain
must not be stuffed with everything at high frequency; prefetch short-term, in parallel, around the current question).

focus.json (focus.py) holds the pointer: the question now and the next two. Whenever it moves, kick starts one
detached worker (a lock file keeps it single). The worker asks one small Claude call per question that lacks
materials (current first, at most PARALLEL at once, no MCP servers, read-only tools on the task's files) for all six
parts in one JSON (original, meaning, steps, answer, variants, where) and writes each into focus.json the moment it
lands; brain.Brain then reads them word for word with no wait. After a batch it re-reads the pointer and goes on if
it moved meanwhile, so a question he skips past costs at most the calls already running.

 python3 tenthlegion/voicechat/prefetch.py run # what kick starts
 python3 tenthlegion/voicechat/prefetch.py once Q # prepare one question now, print the JSON (manual check)
"""
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "dispatch")]
import ai  # noqa: E402
import submodel  # noqa: E402
from voicechat import focus, switch  # noqa: E402

PARALLEL = 3                # the current question and the next two at once (global cap: 3 concurrent model calls)
CALL_S = 240                # one question's call is given up after this long
CLAUDE = Path(__file__).resolve().parents[1] / "bin" / "claude"
LOCK = focus.PATH.with_name("prefetch.lock")
LOG = focus.PATH.with_name("prefetch.log")
_write = threading.Lock()

PROMPT = """You prepare one exam question so a voice assistant can read it out at once. Task: {task}.
Files (read them with Read / Grep; answer collections hold the worked answers, condition variants and lecture-note page refs):
{files}
Question: {question}
Find exactly this question. Reply with ONLY one JSON object, no prose, keys:
"original": the full original question in its original language with every option and given value, written to be read
aloud (each option said in turn, e.g. "Option A, 7 metres. Option B, 8 metres."; symbols as words: x over 2, zero point
five, greater than or equal to); nothing summarised or translated;
"meaning": what it asks, 1-3 sentences of spoken Chinese;
"steps": the solution as short spoken Chinese steps: for each step the formula used (named, with its lecture-note page),
why that formula, and the substitution;
"answer": the final answer line in English, units included;
"variants": the condition variants: what changes (e.g. reactance, matching network, another exponent) and which formula
then replaces which, in spoken Chinese;
"where": where in the lecture notes / printed handout it is (page number and slide label), spoken Chinese.
Write every value as plain text for speech: no markdown, no LaTeX, no tables. If the question is not in the files,
reply {{"found": false}}."""


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def files_of(d):
    return [f for f in (d.get("files") or []) if Path(f).expanduser().is_file()]


def missing(d, q):
    have = (d.get(focus.REFS) or {}).get(q) or {}
    return [p for p in focus.PARTS if not have.get(p)]


def targets(d):
    """Questions in the window that still lack a part, current first."""
    return [q for q in focus.window(d) if q and missing(d, q)]


def ask(d, q, run=subprocess.run):
    """One call for all parts of question Q; returns {part: text} (empty when not found or failed)."""
    files = files_of(d)
    dirs = sorted({str(Path(f).expanduser().resolve().parent) for f in files})
    prompt = PROMPT.format(task=d.get("task") or "exam revision", files="\n".join(files), question=q)
    cmd = [ai.bin("judge", str(CLAUDE) if CLAUDE.exists() else "claude"), "-p", prompt, "--effort", "medium", "--model", "opus", "--output-format", "json",
           "--allowedTools=Read,Grep,Glob", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--no-session-persistence", *submodel.flags(sys.executable), *[a for x in dirs for a in ("--add-dir", x)]]
    t0 = time.time()
    try:
        r = run(cmd, capture_output=True, text=True, timeout=CALL_S, cwd=dirs[0] if dirs else None, env={**os.environ, **submodel.env()})
        out = json.loads(r.stdout or "{}")
        text = out.get("result", "") if isinstance(out, dict) else ""
        body = json.loads(text[text.find("{"):text.rfind("}") + 1] or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        log(f"{q}: failed after {time.time() - t0:.0f}s: {e}")
        return {}
    if body.get("found") is False:
        log(f"{q}: not found in the files")
        return {}
    parts = {p: str(body[p]).strip() for p in focus.PARTS if body.get(p)}
    log(f"{q}: {len(parts)} parts in {time.time() - t0:.0f}s, cost {out.get('total_cost_usd')}")
    return parts


def store(q, parts):
    """Write the parts into focus.json, re-read under the lock so a pointer move meanwhile is kept."""
    with _write:
        d = focus.load()
        if q not in focus.window(d):
            return False                    # he moved past it while it was prepared
        mats = d.setdefault(focus.REFS, {}).setdefault(q, {})
        for p, t in parts.items():
            mats.setdefault(p, t)
        focus.save(d)
        return True


def run(ask_fn=ask, max_rounds=6):
    """Prepare the window, round after round, until nothing in it lacks materials (or the pointer stops moving)."""
    done = set()
    for _ in range(max_rounds):
        d = focus.load()
        if not files_of(d):
            log("no task files in focus.json: nothing to prepare")
            return
        todo = [q for q in targets(d) if q not in done]
        if not todo:
            return
        with ThreadPoolExecutor(PARALLEL) as pool:
            for q, parts in zip(todo, pool.map(lambda q: ask_fn(d, q), todo)):
                done.add(q)
                if parts:
                    store(q, parts)


def kick(spawn=subprocess.Popen):
    """Start the worker in the background unless one is running (it re-reads the pointer after each round)."""
    if os.environ.get("TENTHLEGION_NO_PREFETCH") or not switch.wanted() or not files_of(focus.load()):
        return False
    try:
        spawn([sys.executable, str(Path(__file__).resolve()), "run"], stdin=subprocess.DEVNULL,
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def main(argv=None):
    a = (argv if argv is not None else sys.argv[1:]) or ["run"]
    if a[0] == "once" and len(a) > 1:
        print(json.dumps(ask(focus.load(), " ".join(a[1:])), ensure_ascii=False, indent=1))
        return 0
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0                        # one is running; it picks up the new pointer after its round
        run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
