#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""PreToolUse hook: no dispatched agent sits idle on one long foreground Bash call.

That evening several agents spent 7-12 minutes on a single foreground call (a whole test suite, an `until` poll with
a 600 s timeout) and did nothing else meanwhile, which looked slow and unprofessional. The harness moves a foreground
call to the background only after its timeout (120 s by default), so the long stalls are the calls that raise it.

Installed for every dispatched job (inbox.hook_settings, PreToolUse on Bash, subagents' calls too). A foreground
call is denied, with the way out in the reason (rerun with run_in_background: true, keep working, you are notified on
exit), when:
 1. its timeout is above LIMIT_MS (120 s),
 2. it is a wait loop: `until` / `while` around a `sleep` (unbounded by nature), a `for` loop whose sleeps add up
 to more than LIMIT_S, or a bare `sleep` longer than LIMIT_S,
 3. it runs this repo's whole benchmark suite (`tests/run.py all`): denied in the background too, since the
 changed code's benchmarks are chosen by tests/affected.py,
 4. it follows a file (`tail -f` / `-F`, also inside `sh -c "…"`): denied in the background too, since tail -f
 never exits and a wrapper's alarm / timeout kills only the wrapper (once 24 orphaned tails from
 `perl -e 'alarm 110' sh -c "tail -f X | grep -m1 RC="` polls, one every 2 min, while the user's Mac was swapping),
 5. it runs benchmarks one after another (`for n in 2 8 12; do tests/run.py $n`, `tests/run.py 3; tests/run.py 5`,
 `tests/run.py -j 1 3 5`): denied in the background too, since one `tests/run.py N M …` call runs them in
 parallel as far as this Mac's headroom allows.
 6. it starts simulator / xcodebuild / XCUITest work (xcodebuild, simctl boot / install / launch / io, the
 Simulator app, sim_shots.py, 33-native, iosapp/build.sh, a worktree's `tests/run.py … 33`) outside
 heavylock.py (`run --` or this job's `hold` lease): denied in the background too, so one agent at a time
 uses them on this Mac.
 7. it runs one benchmark's own entry directly (`python3 tests/4-ui/run.py`, also a worktree's): denied in the
 background too, since only tests/run.py takes the Mac's one test run lane (runlock.py; a
 worktree's 4-ui ran beside the lane's run); `python3 tests/run.py --skip-fresh 4` runs the same benchmark.
 8. it rewrites a file with `open(P, "w").write(… open(P).read …)`: the "w" open truncates P before it is read,
 so any failure leaves it empty.
 9. it opens, refreshes or waits on a login code only the user's live approval passes (a GovID / QR keeper script, a
 fetch of a qrlogin link, a longrun watcher for his scan; a browser navigation to such a page too) while he has not
 said he is at hand (selfdo.at_hand): denied in the background too (a keeper
 refreshed GovID codes while he slept). The job ends on his step, pending.py makes it one reminder.
 10. it is the third wait in a row (a sleep of WAIT_S or more, or another look at a background command's output file)
 with no work in between, in a job running in the terminal: one background command waits for the condition, the
 turn ends on it and the session goes on when it exits. Each look reads the whole conversation again
 (2026-12-15: 1,651 looks at ~311K tokens each, 13% of the day).
 11. it sleeps in the foreground to look at the merge queue, or runs `mergeq.py wait` there, in such a job: one background
 `mergeq.py wait ID` ends when the branch is live or came back (12/15-12/18: 700 looks at the queue for 258 hand-ins).
 12. it starts heavy compute (transcription, training / batch inference, rendering, video encoding) or a fan-out
 (`xargs -P N`, `parallel`, `make -jN`) the Mac cannot take now, by the governor's live measures (loadgate.py; a job's mlx-whisper ran at load 55.7, swap 6.84 / 8 GB): denied in the background
 too, the reason names the width that fits or heavylock.py's queue. A new subagent (Agent / Task) is denied the
 same way while the Mac is past its line.
 13. it searches file contents (or walks) through one of the big stores by the way: `.claude/worktrees` (copies of this repo),
 `tenthlegion/state`, `tests/private`, or reads more than SEARCH_MAX of records or transcripts at once (wide_search). The shell's
 own `grep` and `rg` leave the stores out by the repo's.gitignore files; what asks past those is denied with the same
 search narrowed. four such searches read 1.2 to 4.3 GB each and the Mac stuck over 10 s.
Quoted strings and heredoc bodies are ignored (a commit message saying "until" is not a loop). Calls already in the
background pass. Any internal error allows the call (never wedge an agent). Every denial is appended to
tenthlegion/state/waitguard.log. Python 3.9 compatible.
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
LOG = jvhome.own_state("waitguard.log")
LIMIT_S = 120
LIMIT_MS = LIMIT_S * 1000
WAIT_S, ROW, TAIL = 15, 2, 400_000      # rule 10: what counts as a wait, how many may stand in a row, transcript bytes read
DENSE_N, DENSE_MAX = 10, 3             # rule 10 too: at most this many waits among the last DENSE_N calls, work between or not
# The rule every dispatched agent gets in its system prompt (dispatch.SYSTEM_NOTE); the hook enforces it.
RULE = (
    "Long commands: never sit idle on one foreground command. Any command expected to take more than about "
    "2 minutes (a whole test suite, an `until` / `while` poll, a `sleep` loop, a long build, render or download) runs "
    "with run_in_background: true; keep working on the rest of the task meanwhile and read its output when the "
    "completion notice arrives (do not poll it). Never raise a foreground Bash timeout above 120000 ms. Tests: run "
    "only the tests your change touches, chosen by the project's own selector when it has one rather than by hand (in "
    "tenthlegion-workspace `python3 tests/gate.py`: the cases your change touches, 60 s at most, no queue), "
    "never the whole suite unless the selector names it. Pass all those numbers to ONE `tests/run.py` call: it runs "
    "them in parallel, as many at once as this Mac's live headroom allows; never one by one (a for loop over "
    "numbers, several run.py calls in a row) and never `-j 1`. A AI Legion hook denies calls that break this. "
    "Load: before starting heavy compute (transcription, rendering, training, batch inference, video encoding) "
    f"or parallel work (xargs -P, parallel, make -j, several subagents) inside the job, check this Mac's headroom with "
    f"`python3 {HERE / 'loadgate.py'} check -- CMD` and plan the parallelism under the width it gives; a AI Legion hook "
    "denies starts the Mac cannot take.")

SEP = r"(?:^|[;&|\n(`]|\$\(|\bdo\b|\bthen\b|\belse\b)\s*"
LOOP = re.compile(SEP + r"(?:until|while)\s.*?\bdo\b(.*?)\bdone\b", re.S)
FOR = re.compile(SEP + r"for\s+\w+\s+in\s+(.*?)\s*;?\s*do\b(.*?)\bdone\b", re.S)
SLEEP = re.compile(SEP + r"sleep\s+([0-9.]+)([smhd]?)\b")
FULL_SUITE = re.compile(r"tests/run\.py\s+(?:(?:-j\s+\d+|--skip-fresh)\s+)*(all|free)\b")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", re.S)
QUEUE_LOOK = re.compile(r"\bmergeq\.py\s+status\b|\bmergeq/(?:rounds\.jsonl|queue\.json)")
QUEUE_WAIT = re.compile(r"\bmergeq\.py\s+wait\b")
PEEK = re.compile(r"^\s*(?:cat|tail|head|wc|ls)\b[^;&|]*/tasks/\S+\.output\S*\s*(?:\|[^;&|]*)?$")
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
RUN_CALL = re.compile(r"tests/run\.py((?:\s+(?:-j\s+\d+|--skip-fresh))*)((?:\s+(?:\d+|\$\{?\w+\}?)(?=\s|$|[;|)&]))+)")
TAIL_FOLLOW = re.compile(SEP + r"tail\s+(?:[^;&|\n]*\s)?(?:-[a-zA-Z0-9]*[fF][a-zA-Z0-9]*|--follow\S*)(?:\s|$)")
SHELL_C = re.compile(r"\b(?:sh|bash|zsh)\s+-c\s+('[^']*'|\"(?:\\.|[^\"\\])*\")")
UNIT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def code(command) -> str:
    """COMMAND with heredoc bodies and quoted strings blanked, so only shell syntax is matched."""
    return QUOTED.sub("''", HEREDOC.sub("<<EOF", command))


def sleeps(text) -> float:
    return sum(float(n) * UNIT[u] for n, u in SLEEP.findall(text))


def loop_items(words) -> int:
    """How many times a `for` list runs, or 0 when it cannot be told ($(seq …), globs, variables)."""
    m = re.fullmatch(r"\{(\d+)\.\.(\d+)\}", words.strip())
    if m:
        return abs(int(m.group(2)) - int(m.group(1))) + 1
    m = re.fullmatch(r"\$\(\s*seq\s+(?:(\d+)\s+)?(\d+)\s*\)", words.strip())
    if m:
        return int(m.group(2)) - int(m.group(1) or 1) + 1
    if re.search(r"[$*?`]", words):
        return 0
    return len(words.split())


def serial_tests(text) -> str | None:
    """Why TEXT runs benchmarks one after another, or None: a for loop feeding its variable to tests/run.py, two
 run.py calls not put in the background with `&`, or `-j 1` over several benchmarks."""
    for var_words, body in ((m.group(0), m.group(2)) for m in FOR.finditer(text)):
        var = re.match(r".*?for\s+(\w+)\s+in", var_words, re.S).group(1)
        if any(re.search(r"\$\{?" + var + r"\b", nums) for _, nums in RUN_CALL.findall(body)):
            return "its for loop runs the benchmarks one by one"
    calls = list(RUN_CALL.finditer(text))
    for a, b in zip(calls, calls[1:]):
        if a.group(2).split() != b.group(2).split() and not re.search(r"(?<![&>|])&(?![&>])", text[a.end():b.start()]):
            return "it runs tests/run.py several times in a row"
    for flags, nums in ((m.group(1), m.group(2)) for m in calls):
        if re.search(r"-j\s+1\b", flags) and len(nums.split()) > 1:
            return "`-j 1` runs its benchmarks one after another"
    return None


SEGMENT = re.compile(r"[;&|\n(`]|\$\(|\b(?:do|then|else)\b")
PREFIX = re.compile(r"^(?:\w+=\S*\s+|(?:time|env|exec|sudo|nohup|caffeinate(?:\s+-\w+)*|nice(?:\s+-n)?\s+-?\d+)\s+"
                    r"|perl\s+-e\s+''\s+)*")
RUNNER = re.compile(r"^(?:\S*/)?(?:python3?(?:\.\d+)?|bash|sh|zsh)(?:\s+-[\w-]+)*\s+")
HEAVY_RUN = re.compile(r"^(?:\S*/)?(?:xcodebuild\b(?!\s+-(?:version|showsdks|list|showBuildSettings|showdestinations|help)\b)"
                       r"|xcrun\s+simctl\s+(?:boot|install|launch|spawn|io|openurl|ui|push|privacy|addmedia)\b"
                       r"|open\s+(?:-\w+\s+)*-a\s+Simulator\b|\S*Simulator\.app/\S*"
                       r"|\S*sim_shots\.py\b|\S*33-native/run\.py\b|\S*iosapp/build\.sh\b)")
WORKTREE_33 = re.compile(r"^\S*tests/run\.py(?:\s+(?:-j\s+\d+|--skip-fresh|\d+))*\s+33\b")


TRUNC_READ = re.compile(r"""open\(\s*([\w.\[\]"']+)\s*,\s*["']w["'][^)]*\)\.write\([^\n]*?open\(\s*\1\s*[,)]""")
BENCH_ENTRY = re.compile(r"\bpython[\d.]*\s+(?:-\S+\s+)*\S*\btests/(\d+)-[\w.-]+/run\.py\b")


def heavy_unlocked(command) -> str | None:
    """Why COMMAND runs simulator / xcodebuild work (as a command, not a word in an argument) outside the Mac-wide
 heavy lock (heavylock.py), or None."""
    if "heavylock.py" in command:
        return None
    texts = [code(command)] + [q[1:-1].replace('\\"', '"') for q in SHELL_C.findall(HEREDOC.sub("<<EOF", command))]
    in_tree = "worktrees/" in command or "/.claude/worktrees/" in os.getcwd()
    hit = None
    for seg in (x.strip() for t in texts for x in SEGMENT.split(t)):
        seg = PREFIX.sub("", seg)
        seg = RUNNER.sub("", seg, count=1)
        m = HEAVY_RUN.match(seg) or (WORKTREE_33.match(seg) if in_tree else None) \
            or (re.match(r"^\S*build\.sh\b", seg) if "iosapp" in command else None)   # worktree run.py may predate the lock
        if m:
            hit = m.group(0)
            break
    if not hit:
        return None
    try:
        sys.path.insert(0, str(HERE))
        import heavylock
        if heavylock.mine():
            return None                      # this job holds a lease
    except Exception:                        # noqa: BLE001 (no lock module -> still ask for the wrapper)
        pass
    return f"`{hit.strip()}` starts simulator / xcodebuild work outside the Mac-wide heavy lock"


SEARCH_MAX = 512 << 20                # bytes one search may read in the stores: a day of one project's transcripts is under it
WALK_MAX = 60_000                     # files looked at to add that up
STORES = (".claude/worktrees", "tenthlegion/state", "tests/private")          # in the main checkout; git-ignored there
RECORDS = ("~/.claude/projects", "~/.codex/sessions")
GREPS = {"grep", "egrep", "fgrep", "ugrep", "rg", "ag"}
VALUED = re.compile(r"-[a-zA-Z]*[efmABCgtTjMdD]|--(?:regexp|file|max-count|after-context|before-context|context|glob|type|type-not|threads|max-depth|include|exclude|exclude-dir)")
DATED = {"-mtime", "-mmin", "-newer", "-newermt", "-mnewer"}


def segments(command) -> list:
    """COMMAND as [[words]], quotes resolved, one list per simple command; [] when the shell syntax cannot be read."""
    lex = shlex.shlex(HEREDOC.sub("<<EOF", command).replace("\\\n", " "), posix=True, punctuation_chars=";&|()\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out = [[]]
    try:
        for w in lex:
            if w and not w.strip(";&|()\n"):
                out.append([])
            else:
                out[-1].append(w)
    except ValueError:
        return []
    return [s for s in out if s]


def program(words) -> tuple:
    """(name, words after it, whether it is the shell's own: Claude Code's `grep` reads.gitignore files, the program does not)."""
    own, i = True, 0
    while i < len(words):
        w = words[i]
        if re.fullmatch(r"\w+=.*", w, re.S) or w in ("do", "then", "else", "{", "!", "time", "if", "while"):
            i += 1
        elif os.path.basename(w) in ("command", "env", "nohup", "nice", "xargs", "sudo", "caffeinate", "exec", "taskpolicy"):
            own, i = False, i + 1
            while i < len(words) and (words[i].startswith("-") or words[i].isdigit() or words[i] in ("{}", "utility", "background")):
                i += 1
        else:
            break
    if i >= len(words):
        return "", [], False
    return os.path.basename(words[i]).lstrip("\\"), words[i + 1:], own and "/" not in words[i] and not words[i].startswith("\\")


def braces(word) -> list:
    """`a/{b,c}` as the shell hands it on: [a/b, a/c]."""
    m = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    return [w for part in m[1].split(",") for w in braces(word[:m.start()] + part + word[m.end():])] if m else [word]


def bytes_under(root, names) -> int:
    """Bytes of the files under ROOT that fit NAMES, no further than SEARCH_MAX or WALK_MAX files."""
    if os.path.isfile(root):
        return os.path.getsize(root)
    size = seen = 0
    for d, _, files in os.walk(root):
        for f in files:
            seen += 1
            if not names or any(fnmatch.fnmatch(f, n) for n in names):
                try:
                    size += os.lstat(os.path.join(d, f)).st_size
                except OSError:
                    continue
        if size > SEARCH_MAX or seen > WALK_MAX:
            return max(size, SEARCH_MAX + 1)
    return size


def wide_search(command, cwd=None, main=None, home=None, inner=False) -> tuple | None:
    """Rule 13: (what COMMAND searches needlessly, the folders to leave out; none when it is the amount), or None."""
    if "heavylock.py" in command or not re.search(r"\b(?:[ef]?grep|ugrep|rg|ag|find)\b", command):
        return None
    if main is None:
        import heavylock
        main = heavylock.main_root()
    main, cwd, home = os.path.realpath(main), os.path.realpath(cwd or os.getcwd()), home or os.path.expanduser("~")
    stores = [os.path.join(main, s) for s in STORES]
    records = [os.path.realpath(r.replace("~", home, 1)) for r in RECORDS]
    listed = []                                     # what a find hands on to the grep after it: [(root, names)]
    for words in segments(command):
        name, args, own = program(words)
        own = own and not inner                     # a shell of its own knows no `grep` but the program
        if name == "cd" and args:
            cwd = os.path.realpath(os.path.join(cwd, args[0].replace("~", home, 1)))
            continue
        if name in ("sh", "bash", "zsh") and "-c" in args[:-1]:
            hit = wide_search(args[args.index("-c") + 1], cwd, main, home, True)
            if hit:
                return hit
            continue
        full = lambda w: os.path.realpath(os.path.join(cwd, re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=/|$)", home, w)))   # noqa: E731
        if name == "find":
            at = next((i for i, a in enumerate(args) if a.startswith(("-", "(", "!")) and a not in ("-H", "-L", "-P", "-E", "-x")), len(args))
            roots = [full(w) for a in args[:at] for w in braces(a) if not a.startswith("-")] or [cwd]
            tests = args[at:]
            pruned = "-prune" in tests and [a for a in tests if "worktrees" in a or a.rstrip("/*").endswith(".claude")]
            shallow = "-maxdepth" in tests and tests[tests.index("-maxdepth") + 1] in ("0", "1", "2")
            over = [r for r in roots if (stores[0] + "/").startswith(r.rstrip("/") + "/")]
            if over and not pruned and not shallow:
                return f"find {os.path.relpath(over[0], cwd)}", [STORES[0]]
            names = [tests[i + 1] for i, a in enumerate(tests[:-1]) if a in ("-name", "-iname")]
            below = [d for s, d in zip(STORES, stores) if any(d.startswith(r + "/") for r in roots) and not any(s.split("/")[-1] in a for a in tests)]
            listed = [] if DATED & set(tests) or shallow else [(r, names) for r in (*roots, *below)]
            if not {"-exec", "-execdir", "-ok"} & set(tests) or not GREPS & {os.path.basename(a) for a in tests}:
                continue
            roots, skip, names, own = [r for r, _ in listed], [], names, False
        elif name in GREPS:
            piped = "xargs" in [os.path.basename(w) for w in words[:words.index(next(w for w in words if os.path.basename(w).lstrip("\\") == name))]]
            plain, skip, names, deep, blind, given, i = [], [], [], name in ("rg", "ag"), name not in ("rg", "ag") and not own, False, 0
            while i < len(args):
                a, i = args[i], i + 1
                if a == "--":
                    plain += args[i:]
                    break
                if not a.startswith("-") or a == "-":
                    plain.append(a)
                    continue
                key, eq, val = a.partition("=")
                if not eq and VALUED.fullmatch(key) and i < len(args):
                    val, i = args[i], i + 1
                given |= bool(re.fullmatch(r"-[a-zA-Z]*[ef]|--regexp|--file", key)) or key == "--files"
                skip += [val.strip("!*/")] if key == "--exclude-dir" or key in ("-g", "--glob") and val.startswith("!") else []
                names += [val] if key == "--include" or key in ("-g", "--glob") and not val.startswith("!") else []
                deep |= bool(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*|--(?:dereference-)?recursive", key))
                blind |= key.startswith(("--no-ignore", "--unrestricted")) or name == "rg" and bool(re.fullmatch(r"-u+", key))
            files = plain if given else plain[1:]
            roots = [p for g in files for f in braces(g) for p in (sorted(glob.glob(full(f))) or [full(f)])]
            if piped:
                roots = [r for r, _ in listed]
                names, deep = [n for _, ns in listed for n in ns], True
            elif not roots and deep:
                roots = [cwd]
            over = [s for s, d in zip(STORES, stores) if deep and any((d + "/").startswith(r.rstrip("/") + "/") and r != d for r in roots)
                    and not any(part in skip for part in (*s.split("/"), s))
                    and (blind or not any(os.path.isfile(os.path.join(r, ".gitignore")) and (r == main or r == os.path.join(main, s.split("/")[0]) and "/" in s) or main.startswith(r + "/") for r in roots))]
            if over and not piped:
                return f"{name} {' '.join(files[:4]) or '.'}", over
            roots = roots if deep else [r for r in roots if os.path.isfile(r)]
        else:
            continue
        size = 0
        for r in dict.fromkeys(roots):
            if any(r == b or r.startswith(b + "/") for b in (*stores[1:], *records)) or r == stores[0]:
                size += bytes_under(r, names)
            if size > SEARCH_MAX:
                return f"{name} {os.path.relpath(r, cwd) if r.startswith(main) else r.replace(home, '~', 1)}", []
    return None


KEEPER = re.compile(r"^\S*(?:singpass|qr)\w*\.(?:py|sh|js|mjs)\b", re.I)
FETCH = re.compile(r"^(?:\S*/)?(?:curl|wget|open)\b")
LIVE_PAGE = re.compile(r"\bqrlogin\b|swk_qr_ref|\b(?:app|login|id|stg-id)\.singpass\.gov\.sg", re.I)
WATCH = re.compile(r"\blongrun\s+add\b")


def live_code(command="", url="") -> str | None:
    """Rule 9: what in COMMAND (or a browser navigation to URL) opens, refreshes or waits on a login code of his, or None;
 None as well once this job's own request or a follow-up says he is at hand."""
    hit = "this page" if LIVE_PAGE.search(url) else None
    for seg in (x.strip() for x in SEGMENT.split(code(command))):
        bare = PREFIX.sub("", seg)
        run = RUNNER.sub("", bare, count=1)
        if KEEPER.match(run) and (run != bare or bare.startswith(("./", "/"))):
            hit = f"`{run.split()[0]}`"
        elif FETCH.match(bare) and LIVE_PAGE.search(command) or WATCH.search(bare) and _live_login(command):
            hit = f"`{bare[:60]}`"
    return None if not hit or _at_hand() else hit


def _live_login(text) -> bool:
    sys.path.insert(0, str(HERE))
    import selfdo
    return selfdo.live_login(text)


def _at_hand() -> bool:
    jid = os.environ.get("DISPATCH_JOB") or ""
    if not jid:
        return False
    sys.path.insert(0, str(HERE))
    import blocked
    import selfdo
    try:
        return selfdo.at_hand(json.loads((blocked.default_state() / f"{jid}.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False


def waits(tool_input) -> bool:
    """This foreground Bash call only passes time: it sleeps WAIT_S or more, or looks at a background command's output."""
    if tool_input.get("run_in_background"):
        return False
    command = str(tool_input.get("command") or "")
    text = code(command)
    return PEEK.match(command) is not None or max(
        [sleeps(text)] + [loop_items(w) * sleeps(b) for w, b in FOR.findall(text)]) >= WAIT_S


def waited(transcript, dense=False) -> int:
    """Waits in a row at the end of the main conversation; anything else the agent did or was told ends the row.
 DENSE: waits among its last DENSE_N tool calls instead (a look between bits of work is a poll all the same:
 12/21, 820 of 990 idle looks stood alone between other calls); a message to the agent still ends the count."""
    with open(transcript, "rb") as fh:
        fh.seek(max(0, os.fstat(fh.fileno()).st_size - TAIL))
        lines = fh.read().decode("utf-8", "ignore").splitlines()
    n = seen = 0
    for line in reversed(lines):
        if '"tool_use"' not in line and '"user"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain") or d.get("type") not in ("assistant", "user"):
            continue
        content = (d.get("message") or {}).get("content")
        if d["type"] == "user":
            if isinstance(content, str) or any(b.get("type") == "text" for b in content or []):
                return n
            continue
        for b in content or []:
            if b.get("type") == "tool_use":
                seen += 1
                is_wait = b.get("name") == "Bash" and waits(b.get("input") or {}) and not (dense and (b.get("input") or {}).get("run_in_background"))
                if not dense and not is_wait:
                    return n
                n += is_wait
                if dense and seen >= DENSE_N:
                    return n
    return n


def idle_row(event) -> str | None:
    """Rules 10 and 11; only where ending the turn keeps the session open (a terminal job's main agent)."""
    job, command = os.environ.get("DISPATCH_JOB"), str(event["tool_input"].get("command") or "")
    queue = not event["tool_input"].get("run_in_background") and QUEUE_WAIT.search(code(command))
    if not job or event.get("agent_id") or not (queue or waits(event["tool_input"])):
        return None
    from core import tokens
    if not tokens.on("wait"):
        return None
    record = Path(os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch")) / f"{job}.json"
    if not json.loads(record.read_text(encoding="utf-8")).get("tty"):
        return None
    if queue or QUEUE_LOOK.search(command) and not PEEK.match(command):
        return i18n.t("prompts.waitguard.queue_look")
    n = waited(event["transcript_path"])            # this very call may already stand at the end of it
    if n >= ROW + 1:
        return i18n.t("prompts.waitguard.idle_row", n=n)
    n = waited(event["transcript_path"], dense=True)
    return i18n.t("prompts.waitguard.idle_dense", n=n, of=DENSE_N) if n >= DENSE_MAX else None


def follows(command) -> bool:
    """True when COMMAND runs `tail -f` / `-F`, at top level or inside a `sh -c "…"` script."""
    if TAIL_FOLLOW.search(code(command)):
        return True
    return any(follows(q[1:-1].replace('\\"', '"')) for q in SHELL_C.findall(HEREDOC.sub("<<EOF", command)))


def verdict(tool_input) -> str | None:
    """The denial reason for this Bash call, or None to let it run."""
    command = str(tool_input.get("command") or "")
    text = code(command)
    if follows(command):
        return ("Blocked by AI Legion waitguard: `tail -f` never exits, and an alarm / timeout around it kills only "
                "the wrapper, so the tail is left running as an orphan. To wait for "
                "a command, start it with run_in_background: true and read its output when the completion notice "
                "arrives; to look at a log, use `tail -n 50 FILE` (or grep it) and check again later.")
    if FULL_SUITE.search(text):
        return ("Blocked by AI Legion waitguard: do not run the whole benchmark suite. Run the cases your change "
                "touches with `python3 tests/gate.py` (60 s at most, run_in_background: true to keep working), commit, then hand the branch in with `python3 "
                "tenthlegion/core/mergeq.py submit --title ...` and end: the merge queue tests it together with the others. "
                "The full suite runs nightly in the service (tests/affected.py and tests/run.py are its tools).")
    serial = serial_tests(text)
    if serial:
        return (i18n.t("prompts.waitguard.serial", serial=serial))
    if TRUNC_READ.search(command):
        return ("Blocked by AI Legion waitguard: `open(P, 'w').write(... open(P).read() ...)` empties P before reading "
                "it, so any error leaves the file at 0 bytes. Read first into a "
                "variable, write to P + '.tmp', then os.replace(P + '.tmp', P).")
    entry = BENCH_ENTRY.search(text)
    if entry and not heavy_unlocked(command):        # a simulator benchmark gets the heavy-lock rule (6) below
        return (f"Blocked by AI Legion test lane: this runs benchmark {entry.group(1)}'s own entry outside tests/run.py, "
                "beside the Mac's one test run. "
                f"Run the cases your change touches with `python3 tests/gate.py` (60 s at most, no queue); the whole of "
                f"benchmark {entry.group(1)} runs at night (`tests/run.py --skip-fresh {entry.group(1)}`).")
    unlocked = heavy_unlocked(command)
    if unlocked:
        return (i18n.t("prompts.waitguard.heavy", unlocked=unlocked, v2=HERE / 'heavylock.py'))
    live = live_code(command)
    if live:
        return i18n.t("prompts.waitguard.live_code", what=live)
    try:
        import loadgate                          # rule 12: measures only when the command starts heavy work
        load = loadgate.verdict(tool_input)
    except Exception:                            # noqa: BLE001 (fail open)
        load = None
    if load:
        return load
    try:
        wide = wide_search(command)
    except Exception:                            # noqa: BLE001 (fail open)
        wide = None
    if wide:
        what, out = wide
        return i18n.t("prompts.waitguard.wide_search", what=what, stores=", ".join(out), skip=" ".join(
            f"--exclude-dir={s.split('/')[-1]}" for s in out)) if out else i18n.t(
                "prompts.waitguard.big_search", what=what, gb=f"{SEARCH_MAX / (1 << 30):.1f}", lock=HERE / "heavylock.py")
    if tool_input.get("run_in_background"):
        return None
    why = None
    try:
        timeout = float(tool_input.get("timeout") or 0)
    except (TypeError, ValueError):
        timeout = 0
    if timeout > LIMIT_MS:
        why = f"its timeout is {int(timeout / 1000)} s (over {LIMIT_S} s in the foreground)"
    elif any(SLEEP.search(body) for body in LOOP.findall(text)):
        why = "it is an until / while loop around sleep (a wait of unknown length)"
    else:
        for words, body in FOR.findall(text):
            total = loop_items(words) * sleeps(body)
            if total > LIMIT_S:
                why = f"its for loop sleeps about {int(total)} s in total"
                break
        if not why and sleeps(text) > LIMIT_S and not FOR.search(text):
            why = f"it sleeps {int(sleeps(text))} s"
    if not why:
        return None
    return (f"Blocked by AI Legion waitguard: this Bash call would hold the agent in the foreground — {why}. Rerun "
            f"the same command with run_in_background: true (timeout not needed), then keep working on the other parts "
            f"of the task; you are notified when it exits, so do not poll it. Foreground calls stay under {LIMIT_S} s "
            f"(e.g. a check of at most 2 rounds 10 s apart).")


def log_denial(command, reason):
    log = Path(os.environ.get("TENTHLEGION_WAITGUARD_LOG") or LOG)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "cwd": os.getcwd(), "job": os.environ.get(
                "DISPATCH_JOB", ""), "command": command[:500] if not os.environ.get("TENTHLEGION_UNKEPT") else "(incognito)", "reason": reason[:200]}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main():
    try:
        event = json.load(sys.stdin)
        tool_input, reason = event.get("tool_input") or {}, None
        if event.get("tool_name") == "Bash" and tool_input.get("command"):
            reason = verdict(tool_input) or idle_row(event)
        elif str(event.get("tool_name") or "").startswith("mcp__") and tool_input.get("url"):
            live = live_code(url=str(tool_input["url"]))
            reason = i18n.t("prompts.waitguard.live_code", what=live) if live else None
        elif event.get("tool_name") in ("Agent", "Task"):
            import loadgate
            reason = loadgate.subagent_verdict(tool_input)
            tool_input = {"command": "subagent: " + str(tool_input.get("description") or "")}
    except Exception as e:                      # noqa: BLE001 (fail open: never wedge an agent)
        print(f"tenthlegion waitguard error (allowing): {e!r}", file=sys.stderr)
        return 0
    if reason:
        log_denial(str(tool_input.get("command") or tool_input.get("url")), reason)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
