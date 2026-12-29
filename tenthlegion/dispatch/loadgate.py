#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Load gate: every job looks at the Mac before it starts heavy work inside itself.

this 10-core Mac reached load 55.7 with swap at 6.84 / 8 GB: one dispatched job
started an mlx-whisper transcription inside itself and nothing looked at the machine first. The governor decides how
many jobs run, not what a job starts, so each job looks for itself before a heavy run and plans its width within
what the Mac can take.

Called by waitguard (rule 12, PreToolUse on Bash, background calls too) and on the Agent / Task tool:
 1. Classify the command, ignoring quoted strings and heredoc bodies (a commit message saying whisper is not heavy):
 speech transcription (whisper programs, `python -m mlx_whisper`, a.py importing whisper, video-subtitle's
 `subtitle.py transcribe`), training / batch inference (train*.py, infer*.py, torchrun, accelerate launch,
 deepspeed, `python -m torch.distributed`), rendering (`blender -b`, render*.py /.sh), video encoding (ffmpeg
 with an encoder other than copy, or a filter), and fan-out with its width (`xargs -P N`, GNU `parallel`, `make
 -jN`, `ninja`). Nothing matched = no measuring at all (a snapshot costs about a second).
 2. Measure through the governor's own readings (snapshot, over, mem_tight, reserve, LOAD_OK / LOAD_HIGH).
 3. A heavy command starts only when the Mac is not over its batch line, mem_tight(need) is empty, available minus
 its need stays above the reserve and its cores fit under LOAD_HIGH x cores; else wait in heavylock.py's queue.
 4. Fan-out of width N starts only when N <= min(floor(ncpu x LOAD_OK - load1), floor((avail - reserve) / per
 process)), at least 1; else the reason names the width that fits (-P / -j) or batches of it.
 5. A new subagent waits while the Mac is over or mem_tight(600 MB).
 6. A transcription he waits for (heavylock.awaited, the guard's own judgement) is measured by what it really takes
 (heavylock.speech_busy), and told the queue where it goes first.
Commands that already run under heavylock.py pass (they queue for room). Any internal error allows (fail open).
TENTHLEGION_LOADGATE_SNAP = a JSON snapshot used instead of governor.snapshot (tests). Python 3.9 compatible.
CLI: `python3 loadgate.py check -- CMD...` prints the verdict; exit 0 allowed, 3 denied.
"""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GB, MB = 1 << 30, 1 << 20
NEED = {"transcription": (3 * GB, 4), "training": (4 * GB, 4), "inference": (4 * GB, 4), "render": (3 * GB, 4),
        "encode": (1 * GB, 4)}
FAN_PROC = MB * 512                  # one fan-out process of light work
AGENT_NEED = 600 * MB                # a subagent
PEEK_BYTES = 256 << 10
DENIED = 3

QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", re.S)
SHELL_C = re.compile(r"\b(?:sh|bash|zsh)\s+-c\s+('[^']*'|\"(?:\\.|[^\"\\])*\")")
SEGMENT = re.compile(r"[;&|\n(`]|\$\(|\b(?:do|then|else)\b")
PREFIX = re.compile(r"^(?:\w+=\S*\s+|(?:time|env|exec|sudo|nohup|caffeinate(?:\s+-\w+)*|nice(?:\s+-n)?\s+-?\d+"
                    r"|taskpolicy(?:\s+-\w+\s+\w+)*|g?timeout\s+\S+|uv\s+run|uvx|pipx\s+run)\s+|perl\s+-e\s+''\s+)*")
RUNNER = re.compile(r"^(?:\S*/)?(?:python3?(?:\.\d+)?|bash|sh|zsh)(?:\s+-[\w-]+)*\s+")
ASSIGN = re.compile(r"^(\w+)=(\S+)$")
HELP = re.compile(r"(?:^|\s)(?:-h|--help|--version|-version)(?:\s|$)")
WHISPER_SRC = re.compile(r"^\s*(?:import|from)\s+(?:mlx_whisper|faster_whisper|whisperx?|lightning_whisper_mlx)\b"
                         r"|mlx_whisper\.transcribe|whisper\.load_model|WhisperModel\(", re.M)
TRAIN = re.compile(r"^(?:torchrun|deepspeed|accelerate\s+launch|torch\.distributed\.(?:run|launch))\b|^train(?:_\w+)?\.py$")
INFER = re.compile(r"^infer(?:ence)?(?:_\w+)?\.py$")
RENDER = re.compile(r"^render\w*\.(?:py|sh)$")
ENCODER = re.compile(r"(?:^|\s)-(?:c:v|codec:v|vcodec|c|codec)\s+(\S+)")
FILTER = re.compile(r"(?:^|\s)-(?:filter_complex|lavfi|vf|filter:v)\b")


def code(command) -> str:
    """COMMAND with heredoc bodies and quoted strings blanked, so only shell syntax is matched (as waitguard.code)."""
    return QUOTED.sub("''", HEREDOC.sub("<<EOF", command))


def _vars(word, env) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m.group(1), os.environ.get(m.group(1), m.group(0))), word)


def _expand(word, env, cwd) -> str:
    path = os.path.expanduser(_vars(word, env))
    return path if os.path.isabs(path) else os.path.join(cwd, path)


def _imports_whisper(path) -> bool:
    try:
        with open(path, "rb") as f:
            return bool(WHISPER_SRC.search(f.read(PEEK_BYTES).decode("utf-8", "replace")))
    except OSError:
        return False


def heavy(seg, env, cwd):
    """(kind, label) when segment SEG (prefixes stripped) starts heavy compute, else None."""
    words = seg.split()
    if not words or HELP.search(seg):
        return None
    prog = _vars(words[0], env)
    base = prog.rsplit("/", 1)[-1]
    low = base.lower()
    if "whisper" in low:
        return "transcription", base
    if base == "subtitle.py" or "video-subtitle/" in prog:
        sub = words[1] if len(words) > 1 else ""
        return {"transcribe": ("transcription", f"{base} transcribe"), "embed": ("encode", f"{base} embed")}.get(sub)
    if TRAIN.match(base) or TRAIN.match(" ".join(words[:2])):
        return "training", base
    if INFER.match(base):
        return "inference", base
    if low == "blender" and re.search(r"(?:^|\s)(?:-b|--background)(?:\s|$)", seg):
        return "render", "blender -b"
    if RENDER.match(base):
        return "render", base
    if low == "ffmpeg":
        enc = [v for v in ENCODER.findall(seg) if v != "copy"]
        if enc or FILTER.search(seg):
            return "encode", "ffmpeg " + (f"-c:v {enc[0]}" if enc else "with a filter")
        return None
    if base.endswith(".py") and _imports_whisper(_expand(prog, env, cwd)):
        return "transcription", base
    return None


def fanout(seg):
    """(program, flag, width) when SEG fans out; width 0 = as many as there are cores, -p = p percent of them."""
    words = seg.split()
    prog = words[0].rsplit("/", 1)[-1] if words else ""
    if prog == "xargs":
        m = re.search(r"(?:^|\s)(?:-P\s*|--max-procs(?:=|\s+))(\d+)\b", seg)
        return ("xargs", "-P", int(m.group(1))) if m else None
    if prog == "parallel":
        m = re.search(r"(?:^|\s)(?:-j\s*|--jobs(?:=|\s+)|-P\s*)(\d+)(%?)", seg)
        if not m:
            return "parallel", "-j", 0                  # GNU parallel runs one job per core by default
        return "parallel", "-j", -int(m.group(1)) if m.group(2) else int(m.group(1))
    if prog in ("make", "gmake", "ninja"):
        m = re.search(r"(?:^|\s)(?:-j\s*|--jobs(?:=|\s+)?)(\d*)", seg)
        if not m:
            return ("ninja", "-j", 0) if prog == "ninja" else None
        return prog, "-j", int(m.group(1)) if m.group(1) else 0
    return None


def classify(command, cwd=None) -> list:
    """Every heavy start in COMMAND as dicts {kind, label, need, cores, width, flag, prog}; [] for ordinary commands."""
    if not command or "heavylock.py" in command:
        return []
    cwd = cwd or os.getcwd()
    texts = [code(command)] + [q[1:-1].replace('\\"', '"') for q in SHELL_C.findall(HEREDOC.sub("<<EOF", command))]
    env, hits = {}, []
    for seg in (x.strip() for t in texts for x in SEGMENT.split(t)):
        a = ASSIGN.match(seg)
        if a:
            env[a.group(1)] = a.group(2)
            continue
        seg = PREFIX.sub("", seg)
        if seg.startswith("cd "):
            target = seg[3:].strip().split()
            if target and target[0] not in ("''", "-"):
                cwd = _expand(target[0], env, cwd)
            continue
        seg = RUNNER.sub("", seg, count=1)
        fan = fanout(seg)
        if fan and fan[2] != 1:
            words = seg.split()
            inner = next((h for i in range(1, len(words)) if not words[i].startswith("-")
                          for h in [heavy(RUNNER.sub("", " ".join(words[i:]), count=1), env, cwd)] if h), None)
            per = NEED[inner[0]][0] if inner else FAN_PROC
            hits.append({"kind": "fanout", "label": f"{fan[0]} {fan[1]} {fan[2] if fan[2] > 0 else f'{-fan[2]}%' if fan[2] < 0 else 'all cores'}"
                         + (f" of {inner[1]}" if inner else ""), "need": per, "cores": 1, "width": fan[2],
                         "flag": fan[1], "prog": fan[0]})
            continue
        h = heavy(seg, env, cwd)
        if h:
            need, cores = NEED[h[0]]
            hits.append({"kind": h[0], "label": h[1], "need": need, "cores": cores, "width": 1, "flag": "", "prog": ""})
    return hits


def _governor():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import governor
    return governor


def measure() -> dict:
    """The Mac now: governor.snapshot, or the JSON file TENTHLEGION_LOADGATE_SNAP names (tests)."""
    fake = os.environ.get("TENTHLEGION_LOADGATE_SNAP")
    if fake:
        return json.loads(Path(fake).read_text())
    return _governor().snapshot()


def describe(snap) -> str:
    gov = _governor()
    level = {1: "normal", 2: "warn", 4: "critical"}.get(snap.get("level", 1), str(snap.get("level")))
    idle = snap.get("idle")
    return (f"load {snap['load1']:.1f} on {snap['ncpu']} cores, {snap['avail'] / GB:.1f} GB available (reserve "
            f"{gov.reserve(snap) / GB:.1f} GB), swap {snap.get('swap_used', 0) / GB:.2f}/{snap.get('swap_total', 0) / GB:.2f} GB, "
            f"memory pressure {level}" + (f", CPU {idle:.0f}% idle" if idle is not None else ""))


def width_room(snap, per) -> int:
    """How many processes of PER bytes the Mac takes beside what runs now (cores and memory), at least 0."""
    gov = _governor()
    cpu = math.floor(snap["ncpu"] * gov.LOAD_OK - snap["load1"])
    mem = math.floor((snap["avail"] - gov.reserve(snap)) / per) if per else cpu
    return max(0, min(cpu, mem))


def _awaited(command) -> bool:
    if not os.environ.get("DISPATCH_JOB"):       # this gate stands before agents only: without a job nobody is known to wait
        return False
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import heavylock
    return heavylock.awaited(["sh", "-c", command])


def judge(hits, snap, command="") -> str | None:
    """Denial reason for HITS on the Mac SNAP, or None when it can take them."""
    gov = _governor()
    head = "Blocked by AI Legion load gate: this Mac now has " + describe(snap) + ". "
    cmd = command.strip() if len(command.strip()) <= 200 else "CMD"
    lock = (f"wait until the Mac has room: run it via `python3 {HERE / 'heavylock.py'} run -- sh -c {shlex.quote(cmd)}` "
            "with run_in_background: true (it queues until the governor's measures leave room, up to 10 min, one heavy "
            "run at a time), and keep working on the rest meanwhile; or make it smaller (a smaller model, fewer threads).")
    busy = gov.over(snap)
    for h in hits:
        if h["kind"] != "fanout":
            continue
        n = h["width"] if h["width"] > 0 else max(1, round(snap["ncpu"] * (-h["width"] / 100.0 if h["width"] < 0 else 1)))
        allowed = 0 if busy else width_room(snap, h["need"])
        need = n * h["need"]
        tight = gov.mem_tight(snap, need)
        if n <= allowed and not tight and snap["avail"] - need >= gov.reserve(snap):
            continue
        what = f"`{h['label']}` starts {n} processes (~{need / GB:.1f} GB, {n} cores). "
        if allowed >= 1:
            flag = f"{h['flag']}{allowed}" if h["prog"] == "make" else f"{h['flag']} {allowed}"
            return head + what + (f"The Mac takes {allowed} at once now: use {flag} (or run it in batches of "
                                  f"{allowed}), and check again with `python3 {HERE / 'loadgate.py'} check -- CMD` before widening it.")
        return head + what + ("It cannot take this fan-out now (" + (busy or tight or "memory under the reserve")
                              + "): run it one at a time or " + lock)
    single = [h for h in hits if h["kind"] != "fanout"]
    if not single:
        return None
    need, cores = sum(h["need"] for h in single), sum(h["cores"] for h in single)
    why = ""
    if command and [h["kind"] for h in hits] == ["transcription"] and _awaited(command):      # rule 6
        import heavylock
        why = heavylock.speech_busy(snap)[0]
        if not why and snap["load1"] + cores <= gov.LOAD_HIGH * snap["ncpu"]:
            return None
        return head + (f"He waits for this transcription, it only lacks room for a moment ({why or 'the cores are busy'}): run it via "
                       f"`python3 {HERE / 'heavylock.py'} run -- sh -c {shlex.quote(cmd)}` with run_in_background: true. There it goes first, "
                       f"room is made for it, and after {heavylock.SPEECH_WAIT_SEC // 60} min only a real shortage holds it. Do not wait or make it smaller first.")
    if snap["avail"] - need < gov.reserve(snap):
        why = f"{snap['avail'] / GB:.1f} GB available minus {need / GB:.1f} GB leaves less than the reserve"
    why = why or busy or gov.mem_tight(snap, need)
    if not why and snap["load1"] + cores > gov.LOAD_HIGH * snap["ncpu"]:
        why = f"{cores} more busy cores would pass the line of {gov.LOAD_HIGH * snap['ncpu']:.0f}"
    if not why:
        return None
    labels = ", ".join(h["label"] for h in single)
    return head + f"`{labels}` ({' + '.join(h['kind'] for h in single)}) needs ~{need / GB:.1f} GB and ~{cores} cores, " \
        f"which it cannot take now ({why}). Do not start it like this: " + lock


def second(command) -> str:
    """The denial reason when COMMAND would transcribe a recording somebody else has or is at (recording.py), also under heavylock.py."""
    texts = [command] + [q[1:-1] for q in SHELL_C.findall(HEREDOC.sub("<<EOF", command))]
    if not any(re.search(r"whisper|\.py\b", t) for t in texts) or HELP.search(code(command)):
        return ""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import recording
    cwd = os.getcwd()
    for seg in SEGMENT.split(HEREDOC.sub("<<EOF", command)):
        if re.match(r"\s*cd\s+[^\s'\"]+\s*$", seg):
            cwd = _expand(seg.split()[1], {}, cwd)
    runs = PREFIX.sub("", code(command).split("heavylock.py run --")[-1].strip())
    if re.match(r"(?:\S*/)?(?:git|cat|grep|rg|sed|head|tail|ls|cp|mv|wc|diff)\s", runs):
        return ""
    why = recording.again(command, cwd)
    return f"Blocked by AI Legion (one recording is transcribed once): {why}" if why else ""


def verdict(tool_input) -> str | None:
    """The denial reason for this Bash call, or None. Measures only when the command starts heavy work; fails open."""
    try:
        command = str(tool_input.get("command") or "")
        twice = second(command)
        if twice:
            return twice
        hits = classify(command)
        if not hits:
            return None
        return judge(hits, measure(), command)
    except Exception as e:                       # noqa: BLE001 (fail open: never wedge an agent)
        print(f"tenthlegion loadgate error (allowing): {e!r}", file=sys.stderr)
        return None


def subagent_verdict(tool_input) -> str | None:
    """The denial reason for a new subagent (Agent / Task tool) while the Mac is past its line, or None."""
    try:
        gov, snap = _governor(), measure()
        why = gov.over(snap) or gov.mem_tight(snap, AGENT_NEED)
        if not why:
            return None
        return ("Blocked by AI Legion load gate: this Mac now has " + describe(snap) + f" ({why}), so it cannot take "
                "another subagent (~0.6 GB and its own tool calls). Do this part yourself now or launch it once the "
                f"load is down (`python3 {HERE / 'loadgate.py'} check` shows the Mac now).")
    except Exception as e:                       # noqa: BLE001
        print(f"tenthlegion loadgate error (allowing): {e!r}", file=sys.stderr)
        return None


def main(argv) -> int:
    if not argv or argv[0] != "check":
        print("usage: loadgate.py check [-- CMD...]", file=sys.stderr)
        return 2
    rest = argv[1:]
    command = " ".join(rest[1:] if rest[:1] == ["--"] else rest)
    hits = classify(command)
    snap = measure()
    if not hits:
        print("Not heavy compute or fan-out: allowed. Mac now: " + describe(snap) + ".")
        return 0
    reason = judge(hits, snap, command)
    if reason:
        print(reason)
        return DENIED
    widths = [f"{h['label']}: up to {h['flag']} {max(1, width_room(snap, h['need']))}" for h in hits if h["kind"] == "fanout"]
    print("Allowed: " + ", ".join(h["label"] for h in hits) + ". Mac now: " + describe(snap) + "."
          + (" Fan-out room: " + "; ".join(widths) + "." if widths else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
