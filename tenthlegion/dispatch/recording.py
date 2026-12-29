#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""One recording is transcribed once on this Mac.

an agent transcribed the two tracks of an interview with a script of its own; at 16:51 the chat session started on the
mix of the same interview (skills/daily-check/media.py). Different files, different checksums: neither knew of the other, and the
agent's part was thrown away at 16:54.

1. Same recording: as long to within SAME_S, and wherever the new file is voiced the other one (or its tracks together) is voiced too, moves
 with it and lacks none of it (covers). A track of one side never stands in for the mix. Set on the tracks of three interviews of
 12/25 and 12/29: cover.88-1.0 / correlation.26-1.0 / lacking 0-.004 for the same content, correlation.04 at most between two
 interviews, lacking.066 at least when one side is missing.
2. media.py keeps the loudness curve of each long clip in its archive (note / kept): whoever comes later with another file of it goes on
 in that archive and gets that transcript.
3. A script that imports whisper (elsewhere) is found among the running processes, with the files its command or source names. The
 later one stops and is told where the work is: loadgate.py (an agent's Bash call), heavylock.py run (after its wait), media.py.
4. The same owner (one job, or the chat) may take the tracks of its recording one after another. RELISTEN=1 before a command lets
 a second hearing of doubtful passages through: proofreading is never cut. A job that is paused holds nothing.
Anything unreadable = not known to be the same: it goes on. Python 3.9 compatible.
"""
from __future__ import annotations

import array
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import batchguard  # noqa: E402

HERE = Path(__file__).resolve().parent
MIN_S = 300                          # shorter clips are voice messages: twice costs less than asking
SAME_S = 1.0
RATE, FRAME = 2000, 1000             # loudness of every half second, from 2 kHz
COVER, MOVES, LACKS, LACK_DB = 0.85, 0.2, 0.02, 9
KEEP_DAYS = 3
RELISTEN = re.compile(r"\bRELISTEN=1\b")
AUDIO = r"(?:wav|m4a|mp3|mp4|mov|aac|flac|ogg|opus|caf)"
NAMED = re.compile(r"""[^\s'"=,()\[\]]+\.""" + AUDIO + r"\b", re.I)
QUOTED = re.compile(r"""f?(['"])((?:(?!\1)[^\n])+?\.""" + AUDIO + r")\1", re.I)
SCRIPT = re.compile(r"""[^\s'"=;&|()]+\.py\b""")
_curves = {}


def owner_now() -> str:
    return os.environ.get("DISPATCH_JOB") or "chat"


def curve(path) -> list:
    """Loudness (dB) of every half second of PATH, [] when it cannot be read."""
    try:
        st = os.stat(path)
        key = (str(path), st.st_size, st.st_mtime)
        if key not in _curves:
            tool = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
            raw = subprocess.run([tool, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                                 capture_output=True, timeout=120).stdout
            pcm = array.array("h")
            pcm.frombytes(raw[:len(raw) // 2 * 2])
            _curves[key] = [round(20 * math.log10(sum(map(abs, pcm[i:i + FRAME])) / FRAME + 1), 1) for i in range(0, len(pcm), FRAME)]
        return _curves[key]
    except (OSError, subprocess.SubprocessError):
        return []


def _voiced(c) -> float:
    s = sorted(c)
    lo, hi = s[len(s) // 10], s[len(s) * 95 // 100]
    return max(lo + (hi - lo) * 0.45, hi - 20)


def covers(refs, new) -> bool:
    """The recordings with the curves REFS together hold everything said in the one with the curve NEW."""
    if not refs or not all(refs) or not new or any(abs(len(r) - len(new)) > SAME_S * RATE / FRAME for r in refs):
        return False
    ref = [max(x) for x in zip(*refs)]
    n = min(len(ref), len(new))
    line, ref_line = _voiced(new[:n]), _voiced(ref[:n])
    at = [i for i in range(n) if new[i] >= line]
    a, b = [ref[i] for i in at], [new[i] for i in at]
    if not at or sum(x >= ref_line for x in a) < COVER * len(at):
        return False
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    spread = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    if not spread or sum((x - ma) * (y - mb) for x, y in zip(a, b)) < MOVES * spread:
        return False
    apart = sorted(y - x for x, y in zip(a, b))
    usual = apart[len(apart) // 2]
    return sum(d - usual > LACK_DB for d in apart) <= LACKS * len(apart)


# ---------------------------------------------------------------- media.py's archive

def note(home, path, new, owner=None):
    """The archive HOME is about the file PATH with the curve NEW."""
    f = Path(home) / "recording.json"
    if new and not f.exists():
        f.write_text(json.dumps({"path": str(Path(path).resolve()), "owner": owner or owner_now(), "at": time.time(), "curve": new}))


def kept(archive, new, owner=None, but="") -> list:
    """The archives (notes with `home`) of somebody else's transcription of the same recording: one that covers NEW, else the tracks
 of one owner that do so together. An unfinished one counts while its file is there: it can be gone on with."""
    owner, notes = owner or owner_now(), []
    for f in Path(archive).glob("*/recording.json"):
        try:
            if f.parent.name == but or time.time() - f.stat().st_mtime > KEEP_DAYS * 86400:
                continue
            d = dict(json.loads(f.read_text()), home=str(f.parent))
        except (OSError, ValueError):
            continue
        if d.get("owner") != owner and ((f.parent / "final.txt").exists() or os.path.exists(d.get("path") or "")):
            notes.append(d)
    one = [d for d in notes if covers([d["curve"]], new)]
    if one:
        return [max(one, key=lambda d: ((Path(d["home"]) / "final.txt").exists(), d["at"]))]
    for who in {d["owner"] for d in notes}:
        tracks = [d for d in notes if d["owner"] == who and abs(len(d["curve"]) - len(new)) <= SAME_S * RATE / FRAME]
        if len(tracks) > 1 and covers([d["curve"] for d in tracks], new):
            return sorted(tracks, key=lambda d: d["path"])
    return []


# ---------------------------------------------------------------- other programs

def _files(words, cwd) -> list:
    out = []
    for w in words:
        p = os.path.join(cwd, os.path.expanduser(w))
        out += [p] if os.path.isfile(p) else sorted(glob.glob(re.sub(r"\{[^{}]*\}", "*", glob.escape(p))))[:8] if "{" in w else []
    return [os.path.realpath(p) for p in dict.fromkeys(out)]


def named(command, cwd) -> list:
    """The audio files a command that transcribes works on: those it names, or else those its python script names; [] when it does not."""
    files, speaks = _files(NAMED.findall(command), cwd), bool(batchguard.SPEECH.search(command))
    for s in SCRIPT.findall(command):
        try:
            src = Path(os.path.join(cwd, os.path.expanduser(s))).read_bytes()[:1 << 16]
        except OSError:
            continue
        if batchguard.SPEECH_SRC.search(src):
            speaks = True
            files = files or _files([m[1] for m in QUOTED.findall(src.decode("utf-8", "replace"))], cwd)
    return files if speaks else []


def _paused(job) -> bool:
    try:
        return bool(json.loads((batchguard.state_dir() / "dispatch" / f"{job}.json").read_text()).get("paused"))
    except (OSError, ValueError):
        return False


def elsewhere(new, owner=None, procs=None, cwd=batchguard.folder, paused=_paused) -> dict:
    """{pid, owner, files, where} of a running script of somebody else that transcribes the recording with the curve NEW, or {}."""
    owner, procs = owner or owner_now(), batchguard.table() if procs is None else procs
    jobs = getattr(procs, "jobs", {})
    for pid, (_, cmd) in procs.items():
        who = jobs.get(pid) or "chat"
        if who == owner or pid == os.getpid() or "media.py" in cmd or not re.match(batchguard.PY, cmd) and not batchguard.SPEECH.search(cmd[:600]):
            continue
        if "heavylock.py" in cmd:                # still waiting for its turn, or the parent of the one at work
            continue
        where = cwd(pid)
        files = named(cmd, where)
        if files and not (who != "chat" and paused(who)):
            curves = [c for c in map(curve, files) if c]
            if any(covers([c], new) for c in curves) or covers([c for c in curves if abs(len(c) - len(new)) <= 2], new):
                return {"pid": pid, "owner": who, "files": files, "where": where}
    return {}


def fresh(where, n=4) -> list:
    """The files written last in WHERE: what a script has so far."""
    try:
        fs = [p for p in Path(where).iterdir() if p.is_file() and not re.search(r"\." + AUDIO + "$", p.name, re.I) and p.suffix not in (".py", ".sh", ".png")]
        return [str(p) for p in sorted(fs, key=lambda p: -p.stat().st_mtime)[:n]]
    except OSError:
        return []


def at_work(e) -> str:
    return (f"the same recording is being transcribed already by {e['owner'] if e['owner'] != 'chat' else 'the chat session'} (pid {e['pid']}: "
            f"{', '.join(map(os.path.basename, e['files']))}); what it has so far: {', '.join(fresh(e['where'])) or e['where']}")


def again(command, cwd=None, owner=None, archive=None) -> str:
    """Why COMMAND must not start: somebody else has transcribed the same recording, or is at it. '' = start."""
    cwd = cwd or os.getcwd()
    if RELISTEN.search(command) or os.environ.get("RELISTEN") == "1" or "media.py" in command:      # media.py looks for itself
        return ""
    curves = [c for c in map(curve, named(command, cwd)) if len(c) * FRAME >= MIN_S * RATE]
    if not curves:
        return ""
    if archive is None:
        from core import home
        archive = home.skill("daily-check", "state", "audio")
    media = HERE.parents[1] / "skills" / "daily-check" / "media.py"
    tail = (" Do not transcribe it a second time: take that text (times: whisper.txt beside it), tell the speakers apart by the loudness of the tracks, and hear only doubtful "
            "passages again (RELISTEN=1 before that command).")
    found = [kept(archive, c, owner) for c in curves]
    if all(found):
        homes = {d["home"]: d for ds in found for d in ds}
        ready = all((Path(h) / "final.txt").exists() for h in homes)
        return ("the same recording " + ("was transcribed already" if ready else "is being transcribed already") + " with media.py: " + "; ".join(
            f"{h}/{'final.txt' if ready else 'work/chunk*.json (so far)'}" + ("" if ready else f", all of it: `python3 {media} audio '{d['path']}'`") for h, d in homes.items()) + "." + tail)
    procs = batchguard.table()
    busy = [elsewhere(c, owner, procs) for c in curves]
    return at_work(busy[0]) + "." + tail if all(busy) else ""
