# SPDX-License-Identifier: MIT
"""Sheets of a film for a checkpoint: every shot as a strip of consecutive frames, then every shot once, larger.

A hand-picked still hides what moves wrong, so the film itself is registered and the frames are taken here, the same way every time.
 sheets(film, folder) -> [(picture, what is on it)] 6 s for a film of half a minute
 sound(film, folder) -> what is heard, as text: the look can read but not hear
"""
from __future__ import annotations

import array
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

SUFFIX = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
FPS = 12                        # frames looked through; a strip is picked from these
CUT = 0.3                       # ffmpeg's scene score from which a frame starts a new shot
SHORT_S, LONG_S = 0.4, 6.0      # a shorter shot joins the one before; a longer one gets a strip per LONG_S
EDGE = 1560                     # a sheet is never larger than what the model reads without shrinking
HIGH = 1300
STRIP, MAX_STRIPS, MAX_LARGE = 6, 6, 6      # frames of a strip; sheets of strips / of larger frames at most
GAP = 4
WHISPER = "mlx-community/whisper-large-v3-turbo"
QUIET = -50                     # dBFS of a second in which nothing is heard
SOUND_CHARS = 5000


def is_film(p) -> bool:
    return Path(p).suffix.lower() in SUFFIX


def tool(name) -> str:
    found = shutil.which(name) or next((p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}") if Path(p).exists()), None)
    if not found:
        raise RuntimeError(f"{name} not found")
    return found


def run(*cmd) -> str:
    p = subprocess.run([str(c) for c in cmd], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    if p.returncode:
        raise RuntimeError((p.stderr.strip().splitlines() or ["ffmpeg failed"])[-1][:200])
    return p.stdout + p.stderr


def shots_of(cuts, length) -> list:
    """[(start, end)] over LENGTH seconds from the times of its CUTS."""
    out = [0.0]
    for t in sorted(cuts):
        if t - out[-1] >= SHORT_S and length - t >= SHORT_S:
            out.append(t)
    ends = out[1:] + [length]
    pieces = []
    for a, b in zip(out, ends):
        n = max(1, int(-(-(b - a) // LONG_S)))
        pieces += [(a + (b - a) * i / n, a + (b - a) * (i + 1) / n) for i in range(n)]
    return pieces


def spread(a, b, n) -> list:
    """N times inside a shot, evenly, clear of both cuts."""
    pad = min(0.1, (b - a) / 10)
    return [a + pad + (b - a - 2 * pad) * (i / (n - 1) if n > 1 else 0.5) for i in range(n)]


def thin(rows, most) -> list:
    return rows if len(rows) <= most else [rows[i * len(rows) // most] for i in range(most)]


def sheets(film, folder) -> list:
    film, folder = Path(film), Path(folder)
    raw = folder / "frames"
    raw.mkdir(parents=True, exist_ok=True)
    log = run(tool("ffmpeg"), "-hide_banner", "-y", "-filter_complex_threads", "2", "-threads", "4", "-i", film, "-an", "-filter_complex",
              f"[0:v:0]fps={FPS},scale=520:-2,split[a][b];[b]select='eq(n,0)+gt(scene,{CUT})',showinfo[c]",
              "-map", "[a]", "-q:v", "3", raw / "%06d.jpg", "-map", "[c]", "-f", "null", "-")
    frames = sorted(raw.glob("*.jpg"))
    size = re.findall(r"Output #0.*?Video:.*?, (\d+)x(\d+)", log, re.S)
    if not frames or not size:
        raise RuntimeError("no picture in this film")
    w, h = map(int, size[0])
    shots = shots_of([float(t) for t in re.findall(r"pts_time:([\d.]+)", log)], len(frames) / FPS)
    at = lambda t: frames[min(len(frames) - 1, max(0, round(t * FPS)))]     # noqa: E731
    out = []

    def lay(kind, rows, cols, per, most):
        """ROWS [(caption, [times])], PER cells each, on sheets of COLS columns."""
        cw = (EDGE // cols - GAP) // 2 * 2
        ch = cw * h // w // 2 * 2
        lines = max(1, HIGH // (ch + GAP))
        on = max(1, lines * cols // per)
        rows = thin(rows, on * most)
        for n in range(0, len(rows), on):
            part, pick = rows[n:n + on], folder / f"pick-{kind}-{n}"
            pick.mkdir()
            for i, t in enumerate([t for _, ts in part for t in ts], 1):
                shutil.copyfile(at(t), pick / f"{i:04d}.jpg")
            dst = folder / f"{kind}-{n // on + 1}.jpg"
            used = -(-len(part) * per // cols)
            run(tool("ffmpeg"), "-hide_banner", "-y", "-framerate", "1", "-i", pick / "%04d.jpg", "-vf",
                f"scale={cw}:{ch},tile={cols}x{used}:padding={GAP}:color=gray", "-frames:v", "1", "-q:v", "3", dst)
            out.append((dst, "; ".join(c for c, _ in part)))

    wide = w >= h
    cols = STRIP if wide else STRIP * 2
    span = [(n, a, b) for n, (a, b) in enumerate(shots, 1)]
    per = STRIP if len(span) <= MAX_STRIPS * max(1, HIGH // ((EDGE // cols) * h // w + GAP)) * cols // STRIP else STRIP // 2
    lay("motion", [(f"shot {n} {a:.1f}-{b:.1f} s", spread(a, b, per)) for n, a, b in span], cols, per, MAX_STRIPS)
    lay("large", [(f"shot {n} at {(a + b) / 2:.1f} s", [(a + b) / 2]) for n, a, b in span], 3 if wide else 6, 1, MAX_LARGE)
    shutil.rmtree(raw)
    say = {"motion": f"{per} consecutive frames of each shot", "large": "one larger frame of each shot"}
    return [(p, f"{say[p.name.split('-')[0]]}, left to right, row by row: {c}") for p, c in out]


def levels(wav) -> list:
    """Loudness of every second of a 16 kHz mono s16 file, dBFS."""
    pcm = array.array("h")
    pcm.frombytes(Path(wav).read_bytes()[44:])
    secs = [pcm[i:i + 16000] for i in range(0, len(pcm), 16000)]
    return [round(20 * math.log10(max(1e-5, math.sqrt(sum(x * x for x in s) / len(s)) / 32768))) for s in secs if len(s) > 1600]


def words(wav, folder) -> list:
    """[(start, end, text)] of what is said."""
    run(tool("mlx_whisper"), wav, "--model", WHISPER, "--condition-on-previous-text", "False", "--verbose", "False", "-f", "json", "-o", folder)
    got = json.loads((Path(folder) / f"{Path(wav).stem}.json").read_text(encoding="utf-8")).get("segments") or []
    return [(s["start"], s["end"], s["text"].strip()) for s in got if s.get("no_speech_prob", 0) < 0.6 and s["text"].strip()]


def sound(film, folder, words=words) -> str:
    wav = Path(folder) / "sound.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    try:
        run(tool("ffmpeg"), "-hide_banner", "-y", "-i", film, "-map", "0:a:0", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", "-bitexact", wav)
    except RuntimeError:
        return "this film has no sound track at all"
    db = levels(wav)
    try:
        said = words(wav, folder)
        lines = "\n".join(f"{a:.1f}-{b:.1f} s: {t}" for a, b, t in said) or "(nobody speaks)"
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
        said, lines = [], f"(the words could not be written down: {str(e)[:120]})"
    gaps = [d for i, d in enumerate(db) if not any(a < i + 1 and b > i for a, b, _ in said)]
    rest = f"{sorted(gaps)[len(gaps) // 2]} dBFS in the middle of {len(gaps)} seconds without words" if gaps else "no second without words"
    silent = ", ".join(str(i) for i, d in enumerate(db) if d < QUIET) or "none"
    return f"loudness of every second in dBFS: {' '.join(map(str, db))}\nbetween the words (music or room): {rest}; silent seconds (below {QUIET}): {silent}\nwords heard, transcribed by machine:\n{lines}"[:SOUND_CHARS]
