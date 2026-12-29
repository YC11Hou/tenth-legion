#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The one media parser for every message channel: an image becomes a summary + verbatim text, a voice clip a transcript.

Channel adapters find the file and own the cache (wechat_images.py: WeChat images, wechat_voice.py: WeChat voice,
mail_recent.py --body: mail attachments); this module only turns one local file into text, so no channel and no skill
ever grows its own OCR or speech-to-text code.

 media.py image FILE # describe one local image (one model call the first time, then cached by content md5);
 # images far above 1568px also send up to 6 native-resolution crops so small text stays legible
 media.py crops FILE [DIR] # no model call: write the whole view + native-resolution crops to DIR (default FILE's
 # folder/<name>-crops/) and print their paths, so an agent can look at a large original itself
 media.py ask FILE "Q" # deep look: answer a specific question from the original itself (same crops; never cached,
 # one model call per question; the cached first-pass reading is only a label)
 media.py audio FILE [--hint TEXT] [--budget S] # voice clip -> proofread transcript (local Whisper, then one model call that
 # writes misheard words straight into the text, an inaudible marker only where nothing is recoverable);
 # clips over CHUNK_MAX s are cut at their quietest points, Whisper hallucinations are re-run or
 # dropped; the raw Whisper output is kept in state/audio/<md5>/ (path on stderr); cached.
 # Returns within --budget (default CLI_BUDGET 540 s); exit 3 = not done yet, progress saved,
 # run the same command again to continue (a 10:54 clip fits in one call on a quiet Mac);
 # a long recording somebody else has transcribed, as the mix or as tracks, is not done again: their
 # text comes back; exit 4 = another program is at it, stderr says where its text is
 media.py serve # keep Whisper loaded: read {"path": CLIP} lines on stdin, answer {"text":...} lines, no cache
 # (tenthlegion/web/voice.py: words appear while someone talks; a clip may still be growing)

Voice pipeline (transcribe): to_wav -> split_points (quiet points, every chunk <= CHUNK_MAX s, so no single Whisper
run nears its timeout) -> whisper_chunks (one Whisper run per chunk, segments with their scores) -> hallucination
(known subtitle-credit phrases, a unit looping many times, Whisper's own compression / no-speech scores, a long
window with only a few words) -> fix_hallucinations (each flagged span re-run once without the prompt; else drop it,
collapse the loop, or [inaudible] if the span held speech) -> proofread (one model call per PROOF_BLOCK chars, with the
caller's hint; a passage it left out is put back, `restored`; a long one's figures are checked against each other in a call of their
own beside it, `conflicts`) -> archive (whisper.json / whisper.txt / result.json / final.txt). A failed proofread leaves the
cleaned Whisper text, never an error.

Local files (mail attachments, anything handed over by path) are cached in state/media_files.sqlite by content md5;
WeChat adapters keep their own caches keyed by WeChat's ids so they never even download a known item.

Voice needs: ffmpeg + mlx_whisper on PATH or in /opt/homebrew/bin, and.venv/ next to this file with `pilk` (silk codec):
 /usr/bin/python3 -m venv.venv &&.venv/bin/pip install pilk
"""
import array
import contextlib
import difflib
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 prompts and recognizers in the interface language

HERE = Path(__file__).resolve().parent
TENTHLEGION_CLAUDE = HERE.parents[1] / "tenthlegion" / "bin" / "claude"   # same binary (and macOS grants) as the AI Legion service
VENV_PY = HERE / ".venv" / "bin" / "python"
FILE_CACHE = jvhome.skill("daily-check", "state", "media_files.sqlite")
MODEL_EDGE = 1568        # the model's native long edge; anything larger only burns tokens
TILE_FROM = 2 * MODEL_EDGE   # above this long edge, small text would shrink 2x+, so add native-resolution crops
TILE_EDGE = 2048         # preferred crop edge in source pixels (shrinks only ~1.3x to MODEL_EDGE)
MAX_TILES = 6            # token cap: a tiled image costs at most 1 + MAX_TILES pictures in one call
TILE_OVERLAP = 0.08      # each crop reaches this share of its size into its neighbours, so no line is cut in half
WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
WHISPER_PROMPT = i18n.t("prompts.media.whisper_prompt")
AUDIO_ARCHIVE = jvhome.skill("daily-check", "state", "audio")   # <md5>/ raw Whisper output, flags, proofread changes, final text
CHUNK_S, CHUNK_MIN, CHUNK_MAX = 120, 80, 150   # long clips: cut near every CHUNK_S at the quietest point in [MIN, MAX]
FRAME_S = 0.05                                 # energy frame for picking cut points
CUT_FRAMES = 8                                 # quiet window (0.4 s) a cut lands in the middle of
HALLUCINATION = re.compile(i18n.pattern("patterns.media.hallucination"))
LOOP = re.compile(r"(.{1,12}?)\1{3,}")         # a unit said 4+ times in a row
PROOF_BLOCK = 4000                             # transcript chars per proofreading call
PROOF_MIN = 6                                  # shorter clips (a bare acknowledgement) are not worth a model call
UNCLEAR = i18n.t("prompts.media.unclear")
DOUBTFUL = i18n.t("prompts.media.doubtful")
LONG_S = 300                                   # from here on one recording is transcribed once, whatever file of it is given
HALT_S = 20                                    # longer than the guard rests a transcription he waits for
CLI_BUDGET = 540                               # `media.py audio` returns within this (agents' foreground cap is 600 s);
                                               # a longer clip exits 3 with its progress saved, the same command resumes

IMAGE_PROMPT = i18n.t("prompts.media.image_prompt")
TILED_NOTE = """
The first file is the whole image shrunk to fit; the other {n} are slightly overlapping native-resolution crops that together cover it (use the whole image to place each one). Read the crops for text too small to see in the whole image, merge everything into one answer, and list text seen in two overlapping crops once."""
IMAGE_SYSTEM = "You transcribe and summarize one image for a personal assistant. Output only the JSON object."
ASK_PROMPT = i18n.t("prompts.media.ask_prompt")
ASK_SYSTEM = "You examine one image closely for a personal assistant and answer a specific question about it."
PROOF_PROMPT = i18n.t("prompts.media.proof_prompt")
PROOF_BEFORE = "The corrected text just before this part (context only, do not repeat it):\n{tail}\n\n"
FIGURES_MIN = 1500                             # chars: a shorter transcript is one proofreading call, which sees them all
FIGURES_PROMPT = """A machine speech-to-text transcript, lines starting with [mm:ss]. Context from the caller: {hint}
List every place where a product model, version, quantity, unit, amount or date does not fit another one in the transcript or a well-known
fact (a model against the memory, price or speed given for it, parts against their total). First go through all models named and
all figures given for them, one by one. Leave out what fits, what is only vague or rounded, and mere spelling or wrong characters.
One product name is often sold in several versions (memory sizes, generations, regions): a figure that any version of it has is no conflict,
nor is one that only differs from the usual or best-known version; against a well-known fact list only what
certainly no version has (if you only half remember that such a version exists, take it that it does). Nothing is corrected here. Name each conflict once,
at the line where it shows best: not every line that says the same model again.
Answer with ONE JSON object and nothing else, the reason in {lang}, short:
{{"doubts": [{{"at": "<mm:ss of the line>", "word": "<the doubtful model or figure exactly as written in that line>", "why": "<what does not fit>"}}]}}

Transcript:
{lines}"""
LOST = 20                                      # letters in a row the proofread text has nothing of: left out, not corrected
PROOF_SYSTEM = "You correct speech-recognition errors in a transcript for a personal assistant. Output only the JSON object."


def default_claude_bin():
    """Claude Code, or the program standing in for the AI chosen for small questions (tenthlegion/ai)."""
    own = str(TENTHLEGION_CLAUDE) if TENTHLEGION_CLAUDE.exists() else "claude"
    try:
        sys.path.append(str(HERE.parents[1] / "tenthlegion"))
        import ai
    except ImportError:
        return own
    finally:
        sys.path.pop()
    return ai.bin("judge", own)


def _tool(name):
    # launchd's PATH lacks Homebrew, so fall back to its fixed prefix.
    found = shutil.which(name) or next((p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}") if os.path.exists(p)), None)
    if not found:
        raise RuntimeError(f"{name} not found (install it with Homebrew)")
    return found


def is_image(head):
    return head.startswith(b"\xff\xd8") or head.startswith(b"\x89PNG") or head[:4] == b"GIF8" or head[8:12] == b"WEBP"


def image_size(path):
    """(width, height) of the stored pixels, before any EXIF rotation."""
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                         capture_output=True, text=True, check=True, timeout=60).stdout
    return int(re.search(r"pixelWidth: (\d+)", out).group(1)), int(re.search(r"pixelHeight: (\d+)", out).group(1))


def upright_filter(path):
    """ffmpeg filter turning raw pixels upright per the EXIF orientation sips reports ('' when none or unknown)."""
    out = subprocess.run(["sips", "-g", "orientation", str(path)], capture_output=True, text=True, timeout=60).stdout
    m = re.search(r"orientation: (\d)", out)
    return {"3": ",hflip,vflip", "6": ",transpose=1", "8": ",transpose=2"}.get(m.group(1) if m else "", "")


def tile_grid(w, h):
    """Overlapping native-resolution crops (x, y, cw, ch) for an image far above MODEL_EDGE; [] when one view suffices."""
    if max(w, h) <= TILE_FROM:
        return []
    edge = TILE_EDGE
    while math.ceil(w / edge) * math.ceil(h / edge) > MAX_TILES:
        edge = int(edge * 1.1) + 1
    cols, rows = math.ceil(w / edge), math.ceil(h / edge)
    tw, th = math.ceil(w / cols), math.ceil(h / rows)
    ox, oy = int(tw * TILE_OVERLAP), int(th * TILE_OVERLAP)
    tiles = []
    for r in range(rows):
        for c in range(cols):
            x0, y0 = max(0, c * tw - ox), max(0, r * th - oy)
            x1, y1 = min(w, (c + 1) * tw + ox), min(h, (r + 1) * th + oy)
            tiles.append((x0, y0, x1 - x0, y1 - y0))
    return tiles


def prepare_images(path, tmp):
    """The JPEGs the model reads: the whole image shrunk to MODEL_EDGE, then (large images only) its crops.
 Any crop failing falls back to the whole view alone, so a large image is never left undescribed."""
    tmp = Path(tmp)
    whole = tmp / "image.jpg"
    subprocess.run(["sips", "-s", "format", "jpeg", "-Z", str(MODEL_EDGE), str(path), "--out", str(whole)],
                   capture_output=True, check=True, timeout=60)
    w, h = image_size(path)
    tiles = tile_grid(w, h)
    turn = upright_filter(path) if tiles else ""
    crops = []
    try:
        for i, (x, y, cw, ch) in enumerate(tiles, 1):
            # ffmpeg, not sips: sips -c returns the whole image for some offsets (e.g. bottom-left) and a black one with -Z;
            # -noautorotate keeps ffmpeg on the stored pixel grid sips measured, then the crop is turned upright.
            crop = tmp / f"crop{i}.jpg"
            k = min(1.0, MODEL_EDGE / max(cw, ch))
            size = (max(2, round(cw * k)), max(2, round(ch * k)))
            subprocess.run([_tool("ffmpeg"), "-loglevel", "error", "-y", "-noautorotate", "-i", str(path), "-vf",
                            f"crop={cw}:{ch}:{x}:{y},scale={size[0]}:{size[1]}{turn}", "-q:v", "2", "-frames:v", "1",
                            str(crop)], capture_output=True, check=True, timeout=120)
            if sorted(image_size(crop)) != sorted(size):
                raise RuntimeError(f"crop {i} came out {image_size(crop)}, expected {size}")
            crops.append(crop)
    except (subprocess.SubprocessError, RuntimeError, OSError) as e:
        print(f"media.py: crops skipped, whole view only ({e})", file=sys.stderr)
        crops = []
    return [whole] + crops


def _ask_model(path, prompt, system, model, claude_bin):
    """One headless model call over PATH's whole view (+ crops when large); PROMPT has an {images} slot. Returns (text, cost)."""
    with tempfile.TemporaryDirectory(prefix="media-img-") as tmp:
        paths = prepare_images(path, tmp)
        images = "the image at " + str(paths[0]) if len(paths) == 1 else \
            f"these {len(paths)} image files: " + ", ".join(str(p) for p in paths)
        prompt = prompt.replace("{images}", images) + (TILED_NOTE.format(n=len(paths) - 1) if len(paths) > 1 else "")
        return _claude(prompt, system, model, claude_bin, tmp, 300 + 60 * (len(paths) - 1),
                       ["--tools", "Read", "--allowedTools", "Read", "--max-turns", str(2 + len(paths))])


def _claude(prompt, system, model, claude_bin, cwd, timeout, extra):
    """One headless claude -p call; returns (result text, cost). Raises RuntimeError on failure."""
    cmd = [claude_bin or default_claude_bin(), "-p", prompt, "--effort", "medium", "--model", model, "--system-prompt", system, *extra,
           "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"]
    # No CLAUDE.md: the user's global one is ~24k tokens per call and irrelevant to reading a picture or a transcript.
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    out = json.loads(r.stdout or "{}")
    if r.returncode or out.get("is_error"):
        raise RuntimeError(f"claude failed: {(out.get('result') or r.stderr)[:200]}")
    return out.get("result") or "", float(out.get("total_cost_usd") or 0)


def describe_image(path, model="opus", claude_bin=None):
    """First-pass reading of one image (cached by callers); returns ({kind, summary, text}, cost_usd). Raises on any failure."""
    result, cost = _ask_model(path, IMAGE_PROMPT, IMAGE_SYSTEM, model, claude_bin)
    m = re.search(r"\{.*\}", result, re.S)
    if not m:
        raise RuntimeError("model returned no JSON")
    fields = json.loads(m.group(0))
    return {k: str(fields.get(k) or "") for k in ("kind", "summary", "text")}, cost


def ask_image(path, question, model="opus", claude_bin=None):
    """Answer QUESTION from the original image itself (never from a cached reading, never cached); returns (answer, cost)."""
    return _ask_model(path, ASK_PROMPT.replace("{question}", question), ASK_SYSTEM, model, claude_bin)


def to_wav(path, wav):
    """Any voice clip -> 16 kHz mono wav. WeChat silk (optionally behind a 0x02 byte) goes through pilk first."""
    raw = Path(path).read_bytes()
    src = path
    if raw[:10] == b"\x02#!SILK_V3" or raw[:9] == b"#!SILK_V3":
        if not VENV_PY.exists():
            raise RuntimeError(f"silk codec missing: create {VENV_PY.parent.parent} with pilk (see media.py docstring)")
        silk, pcm = Path(wav).with_suffix(".silk"), Path(wav).with_suffix(".pcm")
        silk.write_bytes(raw[1:] if raw[0] == 2 else raw)
        subprocess.run([str(VENV_PY), "-c", "import pilk,sys; pilk.decode(sys.argv[1], sys.argv[2], pcm_rate=24000)",
                        str(silk), str(pcm)], capture_output=True, check=True, timeout=120)
        subprocess.run([_tool("ffmpeg"), "-loglevel", "error", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1",
                        "-i", str(pcm), "-ar", "16000", str(wav)], capture_output=True, check=True, timeout=120)
        return
    subprocess.run([_tool("ffmpeg"), "-loglevel", "error", "-y", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)],
                   capture_output=True, check=True, timeout=120)


def read_wav(wav):
    """16 kHz mono s16 wav -> (samples array, rate)."""
    with wave.open(str(wav)) as w:
        rate, raw = w.getframerate(), w.readframes(w.getnframes())
    pcm = array.array("h")
    pcm.frombytes(raw)
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm, rate


def write_wav(path, pcm, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def frame_energy(pcm, rate):
    n = max(1, int(rate * FRAME_S))
    return [sum(map(abs, pcm[i:i + n])) / n for i in range(0, len(pcm), n)]


def split_points(energy, total_s):
    """Cut times (s) so every chunk is at most CHUNK_MAX s, each in the middle of the quietest CUT_FRAMES window
 CHUNK_MIN..CHUNK_MAX s after the previous cut: a cut never lands in a word, so nothing is lost or said twice."""
    cuts, pos = [], 0.0
    while total_s - pos > CHUNK_MAX:
        lo, hi = int((pos + CHUNK_MIN) / FRAME_S), min(int((pos + CHUNK_MAX) / FRAME_S), len(energy)) - CUT_FRAMES
        best = min(range(lo, max(lo + 1, hi)), key=lambda i: sum(energy[i:i + CUT_FRAMES]))
        pos = round((best + CUT_FRAMES / 2) * FRAME_S, 2)
        cuts.append(pos)
    return cuts


def whisper_run(wav, out, prompt=True, timeout=600):
    """One mlx_whisper run over one WAV; returns its segments. Raises on failure. One file per run: the CLI names
 every later file's output after the first one (mlx_whisper cli.py output_name), so a batch loses all but one."""
    cmd = [_tool("mlx_whisper"), str(wav), "--model", WHISPER_MODEL, "--language", "zh",
           "--condition-on-previous-text", "False", "--verbose", "False", "-f", "json", "-o", str(out)]
    r = subprocess.run(cmd + (["--initial-prompt", WHISPER_PROMPT] if prompt else []),
                       capture_output=True, text=True, timeout=timeout)
    got = Path(out) / f"{Path(wav).stem}.json"
    if r.returncode or not got.exists():
        raise RuntimeError(f"whisper failed: {(r.stderr or r.stdout)[-200:]}")
    return json.loads(got.read_text()).get("segments") or []


def _seg(s, offset):
    return {"start": round(s["start"] + offset, 2), "end": round(s["end"] + offset, 2), "text": s["text"].strip(),
            "compression_ratio": round(s.get("compression_ratio") or 0, 2),
            "no_speech_prob": round(s.get("no_speech_prob") or 0, 2), "avg_logprob": round(s.get("avg_logprob") or 0, 2),
            **({"voice": s["voice"]} if "voice" in s else {})}


class Unfinished(RuntimeError):
    """The time budget ran out; every chunk / re-run / proofread block finished so far is saved, the next call resumes."""


def _left(deadline):
    return None if deadline is None else deadline - time.time()


def _load_segments(path):
    try:
        return json.loads(Path(path).read_text()).get("segments") or []
    except (OSError, ValueError):
        Path(path).unlink(missing_ok=True)      # a run killed mid-write: do that job again
        return None


VOICED, VOICE_FRAMES, VOICE_PAD, VOICE_GAP = 0.55, 8, 1.0, 4.0


def voice_spans(wav):
    """[[start, end]] of WAV where somebody speaks, None when that cannot be told: a stretch of 4 s and more without a voice is left out.
 Whisper given silence writes credits or loops, other ones each time, and words beside it in the same 30 s are lost with them
 (2026-12-29: the greeting of an interview in one run of two). Told by pitch, not loudness: a room's noise, levelled up, was as loud as
 the talk. A second counts with 8 of its 50 frames voiced; on 41 min that left out six silences and no word."""
    try:
        import numpy as np
        pcm, rate = read_wav(wav)
    except (ImportError, OSError, ValueError, RuntimeError, wave.Error):
        return None
    x, size, hop = np.asarray(pcm, dtype=np.float32) / 32768, rate // 25, rate // 50
    if len(x) <= size:
        return None
    x -= np.convolve(x, np.ones(rate // 200, np.float32) * 200 / rate, "same")          # what is under a voice: hum, rumble
    at, peaks = np.arange(0, len(x) - size + 1, hop), []
    for i in range(0, len(at), 4096):
        f = np.fft.rfft(x[at[i:i + 4096, None] + np.arange(size)] * np.hanning(size), 2 * size)
        auto = np.fft.irfft(np.abs(f) ** 2)
        peaks.append(auto[:, rate // 400:rate // 80].max(1) / (auto[:, 0] + 1e-9))
    near = np.convolve(np.concatenate(peaks) > VOICED, np.ones(50, int), "same")
    out, end = [], len(x) / rate
    for t in np.flatnonzero(near >= VOICE_FRAMES) / 50:
        a, b = max(0.0, float(t) - VOICE_PAD), min(end, float(t) + VOICE_PAD)
        if out and a - out[-1][1] < VOICE_GAP:
            out[-1][1] = max(b, out[-1][1])
        else:
            out.append([a if a >= VOICE_GAP else 0.0, b])
    if out and end - out[-1][1] < VOICE_GAP:
        out[-1][1] = end
    return [[round(a, 2), round(b, 2)] for a, b in out] or None


def in_voice(segs, spans):
    """SEGS of a run over SPANS: each inside the clip, with the seconds of voice it stands on."""
    out = []
    for s in segs:
        a, b = s["start"], min(s["end"], spans[-1][1])
        if b > a:
            out.append(dict(s, end=b, voice=round(sum(max(0.0, min(b, y) - max(a, x)) for x, y in spans), 2)))
    return out


def whisper_worker():
    """`media.py _whisper` under mlx_whisper's own interpreter: [[wav, prompt?, out_json],...] on stdin, one model
 load for all of them, each result written (atomically) the moment it is done. Exit 9 = mlx_whisper not importable."""
    try:
        import mlx_whisper
    except ImportError:
        return 9
    for wav, prompt, out in json.load(sys.stdin):
        try:
            spans = voice_spans(wav)
            r = mlx_whisper.transcribe(wav, path_or_hf_repo=WHISPER_MODEL, language="zh", verbose=None,
                                       initial_prompt=WHISPER_PROMPT if prompt else None, condition_on_previous_text=False,
                                       **({"clip_timestamps": [t for s in spans for t in s]} if spans else {}))
            if spans:
                r["segments"] = in_voice(r.get("segments") or [], spans)
        except Exception:
            continue
        part = Path(out).with_suffix(".part")
        part.write_text(json.dumps({"segments": r.get("segments") or []}, ensure_ascii=False, default=float))
        os.replace(part, out)
    return 0


TURN_LIMIT = 300                      # jobs whose limits add up to less are a voice message: they never wait
TURN_WAIT = 1200


@contextlib.contextmanager
def whisper_turn(limit, deadline=None):
    """One long transcription at a time on this Mac, started once there is room (dispatch/heavylock.py, a slot of its own): two
 recordings transcribed side by side stuck it for up to 143 s. It goes on without the slot after TURN_WAIT
 or a third of the time left: later, never not at all."""
    slot = None
    if limit > TURN_LIMIT:
        try:
            sys.path.append(str(HERE.parents[1] / "tenthlegion" / "dispatch"))
            import heavylock
            left = _left(deadline)
            inside = {"gate": lambda *a: True} if os.environ.get(heavylock.HELD_ENV) else {"first": heavylock.awaited}
            slot = heavylock.acquire("transcription", owner="whisper", wait=TURN_WAIT if left is None else max(0, min(TURN_WAIT, left / 3)),
                                     lock=heavylock.DIR / "slot-whisper-0.lock", queue=heavylock.DIR / "whisper-queue", clear=lambda say: None, **inside)
        except Exception as e:                  # noqa: BLE001 (no queue here: as before)
            print(f"media: transcription starts without the queue ({e!r})", file=sys.stderr)
    try:
        yield bool(slot)
    finally:
        if slot:
            slot.truncate(0)
            slot.close()


def whisper_batch(jobs, deadline=None):
    todo = [j for j in jobs if not Path(j[2]).exists()]
    with whisper_turn(sum(j[3] for j in todo), deadline):
        return whisper_all(jobs, deadline)


def whisper_all(jobs, deadline=None):
    """jobs: [(wav, prompt?, out_json, limit_s)] -> {out_json: segments} for every job that landed. Results already on
 disk are reused; the rest go to one worker (model loaded once, ~10-20 s saved per chunk), and whatever it leaves
 undone to the CLI one file at a time with one retry. Stops early (jobs missing) when the deadline is near."""
    got = {j[2]: _load_segments(j[2]) for j in jobs if Path(j[2]).exists()}
    got = {k: v for k, v in got.items() if v is not None}
    todo = [j for j in jobs if j[2] not in got]
    if todo:
        cmd = Path(_tool("mlx_whisper")).read_text(errors="replace").splitlines()[0].lstrip("#!").split()
        limit = 60 + sum(j[3] for j in todo)
        left = _left(deadline)
        with subprocess.Popen(cmd + [str(Path(__file__).resolve()), "_whisper"], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True) as w:
            w.stdin.write(json.dumps([[str(j[0]), j[1], str(j[2])] for j in todo]))
            w.stdin.close()
            try:
                w.wait(timeout=max(1.0, limit if left is None else min(limit, left)))
            except subprocess.TimeoutExpired:
                w.kill()
        for j in todo:
            segs = _load_segments(j[2]) if Path(j[2]).exists() else None
            if segs is not None:
                got[j[2]] = segs
    for wav, prompt, out, limit in [j for j in jobs if j[2] not in got]:
        for _ in (1, 2):
            left = _left(deadline)
            if left is not None and left < 15:
                return got
            try:
                segs = whisper_run(wav, Path(out).parent, prompt, timeout=limit if left is None else min(limit, left))
            except (RuntimeError, subprocess.TimeoutExpired):
                continue
            got[out] = segs
            break
    return got


def whisper_chunks(pcm, rate, cuts, tmp, work, deadline=None):
    """Whisper every chunk (results kept in WORK, so a later call resumes); returns (segments, chunk spans).
 Raises Unfinished when the deadline stops it, RuntimeError when a one-chunk clip cannot be transcribed."""
    bounds = [0.0, *cuts, len(pcm) / rate]
    spans = [{"start": a, "end": round(b, 2)} for a, b in zip(bounds, bounds[1:])]
    jobs = []
    for i, sp in enumerate(spans):
        wav = Path(tmp) / f"chunk{i:03d}-{int(sp['start'] * 100)}-{int(sp['end'] * 100)}.wav"
        write_wav(wav, pcm[int(sp["start"] * rate):int(sp["end"] * rate)], rate)
        jobs.append((wav, True, work / f"{wav.stem}.json", 120 + 3 * (sp["end"] - sp["start"])))
    got = whisper_batch(jobs, deadline)
    missing = [j for j in jobs if j[2] not in got]
    if missing and _left(deadline) is not None and _left(deadline) < 15:
        raise Unfinished(f"unfinished: {len(jobs) - len(missing)}/{len(jobs)} chunks transcribed in the time budget, "
                         f"progress saved in {work}; run the same command again to continue")
    if missing and len(jobs) == 1:
        raise RuntimeError("whisper failed on the whole clip")
    segs = []
    for sp, job in zip(spans, jobs):
        if job[2] in got:
            segs += [_seg(s, sp["start"]) for s in got[job[2]]]
        else:
            segs.append(dict(_seg({"start": 0, "end": sp["end"] - sp["start"], "text": UNCLEAR}, sp["start"]),
                             failed="whisper failed twice on this chunk"))
    return segs, spans


def hallucination(seg, prev=None):
    """Why a Whisper segment is not real speech (None if it looks real)."""
    text = seg["text"]
    if not text:
        return None
    if HALLUCINATION.search(text):
        return "phrase"
    m = LOOP.search(text)
    if m and (len(m.group(0)) >= 16 or len(m.group(0)) // len(m.group(1)) >= 8):
        return "loop"
    if seg.get("compression_ratio", 0) > 2.4:
        return "loop"
    if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0 or seg.get("avg_logprob", 0) < -3.0:
        return "silence"      # words of real speech, however unsure, stay above -2; no_speech_prob is always 0 with the turbo model
    if prev and prev.get("text") == text and len(text) >= 4:
        return "repeat"
    span = seg.get("end", 0) - seg.get("start", 0)
    if span >= 10 and len(text) < 0.8 * span and seg.get("no_speech_prob", 0) < 0.6:
        return "sparse"       # a whole window with a few words: Whisper skipped speech it could not place
    return None


def collapse(text):
    """Keep one copy of a looping unit (a repeated particle "xxxxxx" -> "x")."""
    return LOOP.sub(r"\1", text)


def scrub(text):
    """Text-only cleanup for callers without segments (live voice): drop credit phrases, collapse loops."""
    clean = collapse(HALLUCINATION.sub("", text))
    return text if clean == text else clean.strip(' \uff0c,\u3002')


def speechy(energy, seg, level):
    """Did SEG's span hold speech: a voice was heard there, or where nobody listened for one, about as loud as the clip's typical frame."""
    if "voice" in seg:
        return seg["voice"] >= 1.0
    frames = energy[int(seg["start"] / FRAME_S):int(seg["end"] / FRAME_S) + 1]
    return bool(frames) and sorted(frames)[len(frames) // 2] >= 0.5 * level and seg.get("no_speech_prob", 0) < 0.6


def fix_hallucinations(segs, pcm, rate, energy, tmp, work, deadline=None):
    """Flag hallucinated segments, re-run each flagged span once without the prompt, keep a clean re-run, else drop it,
 collapse its loop, or put UNCLEAR if the span held speech. Each segment keeps its raw text and what was done."""
    level = sorted(energy)[len(energy) // 2] if energy else 0
    flagged = []
    for i, s in enumerate(segs):
        why = None if s.get("failed") else hallucination(s, segs[i - 1] if i else None)
        if why:
            s["flag"] = why
            flagged.append(s)
    retry = [s for s in flagged if s["flag"] != "repeat" and s["end"] - s["start"] >= 0.5]
    jobs = []
    for k, s in enumerate(retry):
        wav = Path(tmp) / f"retry{k:03d}-{int(s['start'] * 100)}-{int(s['end'] * 100)}.wav"
        write_wav(wav, pcm[int(max(0, s["start"] - 0.3) * rate):int((s["end"] + 0.3) * rate)], rate)
        jobs.append((wav, False, work / f"{wav.stem}.json", 120 + 3 * (s["end"] - s["start"])))
    done = whisper_batch(jobs, deadline) if jobs else {}
    if len(done) < len(jobs) and _left(deadline) is not None and _left(deadline) < 15:
        raise Unfinished(f"unfinished: hallucination re-runs {len(done)}/{len(jobs)} in the time budget, progress saved "
                         f"in {work}; run the same command again to continue")
    for s, job in zip(retry, jobs):
        got = done.get(job[2], [])
        again = [_seg(g, 0) for g in got]
        again = [g for i, g in enumerate(again) if hallucination(g, again[i - 1] if i else None) != "repeat"]
        text = collapse("".join(g["text"] for g in again))
        s["retry"] = text
        if text and not any(hallucination(g) not in (None, "sparse") for g in again) \
                and (s["flag"] != "sparse" or len(text) > len(s["text"])):
            s["action"], s["final"] = "retried", text
    for s in segs:
        if "flag" not in s or "action" in s:
            continue
        if s["flag"] == "sparse":
            s["action"], s["final"] = "kept", s["text"]
        elif s["flag"] == "loop" and not HALLUCINATION.search(s["text"]):
            s["action"], s["final"] = "collapsed", collapse(s["text"])
        elif s["flag"] != "repeat" and s["end"] - s["start"] >= 2 and speechy(energy, s, level):
            s["action"], s["final"] = "unclear", UNCLEAR
        else:
            s["action"], s["final"] = "dropped", ""
    return segs


def stamp(t):
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


def kept_lines(segs):
    out = []
    for s in segs:
        text = s.get("final", s["text"])
        if text and not (text == UNCLEAR and out and out[-1].endswith(UNCLEAR)):
            out.append(f"[{stamp(s['start'])}] {text}")
    return out


def proofread(lines, hint="", model="opus", claude_bin=None, work=None, deadline=None):
    """Correct misheard words in place, block by block (each block kept in WORK); returns (text, changes, cost).
 Raises on a failed call, Unfinished when too little of the time budget is left for the next block."""
    blocks, cur = [], []
    for ln in lines:
        if cur and sum(map(len, cur)) + len(ln) > PROOF_BLOCK:
            blocks.append(cur)
            cur = []
        cur.append(ln)
    blocks += [cur] if cur else []
    parts, changes, cost = [], [], 0.0

    def ask(lines, tail):
        prompt = PROOF_PROMPT.format(hint=hint or "none given", before=PROOF_BEFORE.format(tail=tail) if tail else "", lines="\n".join(lines))
        limit, left = 120 + len(prompt) // 20, _left(deadline)
        result, c = _claude(prompt, PROOF_SYSTEM, model, claude_bin, tmp, limit if left is None else max(1, min(limit, left)), ["--tools", "", "--max-turns", "1"])
        m = re.search(r"\{.*\}", result, re.S)
        return json.loads(m.group(0)) if m else {}, c

    with tempfile.TemporaryDirectory(prefix="media-proof-") as tmp:
        for block in blocks:
            before = PROOF_BEFORE.format(tail=parts[-1][-300:]) if parts else ""
            prompt = PROOF_PROMPT.format(hint=hint or "none given", before=before, lines="\n".join(block))
            done = work / f"proof-{hashlib.md5(prompt.encode()).hexdigest()}.json" if work else None
            if done and done.exists():
                fields = json.loads(done.read_text())
                parts.append(fields["text"])
                changes += fields["changes"]
                continue
            left = _left(deadline)
            if left is not None and left < 45:
                raise Unfinished(f"unfinished: proofreading block {len(parts) + 1}/{len(blocks)} did not fit in the time "
                                 f"budget, progress saved in {work}; run the same command again to continue")
            fields, c = ask(block, parts[-1][-300:] if parts else "")
            cost += c
            text = str(fields.get("text") or "").strip()
            raw = len(re.sub(r"\[\d+:\d+\] ", "", "".join(block)))
            if not text or not 0.5 * raw <= len(text) <= 1.6 * raw + 20:
                raise RuntimeError(f"proofread returned {len(text)} chars for {raw}")
            got = [c for c in fields.get("changes") or [] if isinstance(c, list) and len(c) == 2]
            text, more, c = restored(block, text, ask)
            got, cost = got + more, cost + c
            text = marked(text, got)
            parts.append(text)
            changes += got
            if done:
                done.write_text(json.dumps({"text": text, "changes": got}, ensure_ascii=False))
    return "\n\n".join(parts), changes, cost


def letters(text):
    """TEXT without punctuation, spaces and marks, in small letters, and where each of them stands in TEXT."""
    skip = {i for mark in (DOUBTFUL, UNCLEAR) for m in re.finditer(re.escape(mark), text) for i in range(*m.span())}
    at = [i for i, ch in enumerate(text) if ch.isalnum() and i not in skip]
    return "".join(text[i].lower()[0] for i in at), at


def pairs(raw, text):
    """[(from, to, length)] of what the letters RAW and TEXT have in common, in order; single hits are chance."""
    return [m for m in difflib.SequenceMatcher(None, raw, text, autojunk=False).get_matching_blocks() if m[2] >= 2]


def restored(block, text, ask):
    """TEXT with what the proofreader left out of BLOCK in its place again, proofread by itself or else as heard: (text, changes, cost).
 2026-12-29: a whole sentence of 110 characters was gone from an interview, no change listed. Gibberish given up for UNCLEAR stays out."""
    lines = [re.sub(r"^\[\d+:\d+\] ?", "", ln) for ln in block]
    owner = [i for i, ln in enumerate(lines) for _ in letters(ln)[0]]
    raw, (new, at) = "".join(letters(ln)[0] for ln in lines), letters(text)
    hit, same = bytearray(len(raw)), pairs(raw, new)
    for a, _, n in same:
        hit[a:a + n] = b"\1" * n
    gone, i = [], 0
    while i <= len(raw) - LOST:
        if sum(hit[i:i + LOST]) > LOST // 4:
            i += 1
            continue
        j = i + LOST
        while j < len(raw) and sum(hit[j - 10:j]) <= 4:
            j += 1
        gone.append((i, j))
        i = j
    changes, cost = [], 0.0
    for i, j in reversed(gone):                 # from the end, so that places before it stay true
        whole = [k for k in range(owner[i], owner[j - 1] + 1) if sum(hit[q] for q in range(len(raw)) if owner[q] == k) <= owner.count(k) // 2]
        before = [m for m in same if m[0] + m[2] <= i + 5]
        after = [m for m in same if m[0] >= j - 10 and (not before or m[1] > before[-1][1])]
        start, end = at[before[-1][1] + before[-1][2] - 1] + 1 if before else 0, at[after[0][1]] if after else len(text)
        if not whole or UNCLEAR in text[start:end]:
            continue
        piece = " ".join(lines[k] for k in whole)
        try:
            fields, c = ask([block[k] for k in whole], text[:start][-300:])
            cost += c
            again = str(fields.get("text") or "").strip()
            if 0.5 * len(piece) <= len(again) <= 1.6 * len(piece) + 20:
                piece = marked(again, [x for x in fields.get("changes") or [] if isinstance(x, list) and len(x) == 2])
        except Exception as e:                  # noqa: BLE001 (as heard is better than not at all)
            print(f"media: a passage put back as heard ({e!r})", file=sys.stderr)
        stop = re.match(r"(?:" + re.escape(DOUBTFUL) + r")?[^\w\s\[]*", text[start:]).end() + start
        text = text[:stop].rstrip() + "\n\n" + piece + "\n\n" + text[stop:].lstrip()
        text = text.strip()
        changes.append(["", f"left out by the proofreader, put back: {piece[:80]}"])
    return text, changes, cost


def conflicts(lines, hint, model, claude_bin, deadline):
    """[{at, word, why}]: figures of a long transcript that do not fit each other, asked on their own: as one rule of five in the
 proofreading the same conflict was marked in five runs and passed over in the sixth (2026-12-29). ([], 0.0) when it fails."""
    prompt, left = FIGURES_PROMPT.format(hint=hint or "none given", lang=i18n.NAMES[i18n.lang()], lines="\n".join(lines)), _left(deadline)
    try:
        with tempfile.TemporaryDirectory(prefix="media-figures-") as tmp:
            result, cost = _claude(prompt, PROOF_SYSTEM, model, claude_bin, tmp, 240 if left is None else max(1, min(240, left)), ["--tools", "", "--max-turns", "1"])
        got = json.loads(re.search(r"\{.*\}", result, re.S).group(0))["doubts"]
        return [d for d in got if isinstance(d, dict) and d.get("word") and d.get("at")], cost
    except Exception as e:                      # noqa: BLE001 (the proofreader's own marks remain)
        print(f"media: figures not checked ({e!r})", file=sys.stderr)
        return [], 0.0


def flagged(lines, text, doubts):
    """TEXT with each of DOUBTS marked at its word nearest to where its line went: (text, changes). A word that is no longer there is
 only listed."""
    raw, start = "", {}
    for ln in lines:
        m = re.match(r"\[(\d+:\d+)\] ?(.*)", ln, re.S)
        start.setdefault(m[1], len(raw))
        raw += letters(m[2])[0]
    changes, (new, at) = [], letters(text)
    same, put = pairs(raw, new), []
    for d in doubts:
        word, i = str(d["word"]).strip(), start.get(str(d["at"]).strip("[] "))
        want = letters(word)[0]
        if i is None or not want:
            continue
        near = min(same, key=lambda m: abs(m[0] - i), default=(0, 0, 0))
        here = near[1] + i - near[0]
        spots = [m.start() for m in re.finditer(re.escape(want), new) if not (want[0].isdigit() and new[m.start() - 1:m.start()].isdigit()) and -60 <= m.start() - here <= 200]
        changes.append([word, f"{DOUBTFUL} {d.get('why', '')}"])
        if spots:
            put.append((at[min(spots, key=lambda q: (q < here - 5, abs(q - here))) + len(want) - 1] + 1))
    for end in sorted(set(put), reverse=True):
        if DOUBTFUL not in text[max(0, end - 40):end + 40]:
            text = text[:end] + DOUBTFUL + text[end:]
    return text, changes


def corrected(lines, hint, model, claude_bin, work, deadline):
    """The proofread text of LINES with the figures of a long one checked meanwhile: (text, changes, cost); raises as proofread does."""
    with ThreadPoolExecutor(1) as side:
        asked = side.submit(conflicts, lines, hint, model, claude_bin, deadline) if sum(map(len, lines)) >= FIGURES_MIN else None
        text, changes, cost = proofread(lines, hint, model, claude_bin, work, deadline)
        doubts, c = asked.result() if asked else ([], 0.0)
    text, more = flagged(lines, text, doubts)
    return text, changes + more, cost + c


def marked(text, changes):
    """TEXT with DOUBTFUL behind every word CHANGES calls doubtful: one named there only would be read as certain."""
    for words, why in changes:
        words = str(words).replace(DOUBTFUL, "").strip()
        if words and str(why).startswith(DOUBTFUL) and words in text and not re.search(re.escape(words) + r"[^\n]{0,12}?" + re.escape(DOUBTFUL), text):
            text = text.replace(words, words + DOUBTFUL, 1)
    return text


class Elsewhere(RuntimeError):
    """Another program transcribes the same recording now; the message says where its text is."""


def same_recording(path, wav, home, deadline):
    """The archives of somebody else's transcription of the recording PATH is one file of (dispatch/recording.py), [] when it is the
 first; it then stands on record itself. Raises Elsewhere when a script outside this module is at it."""
    try:
        sys.path.append(str(HERE.parents[1] / "tenthlegion" / "dispatch"))
        import recording
        new = recording.curve(wav)
        if (home / "recording.json").exists() or os.environ.get("RELISTEN") == "1":
            return []
        theirs = recording.kept(AUDIO_ARCHIVE, new, but=home.name)
        if any(not (Path(d["home"]) / "final.txt").exists() and hashlib.md5(Path(d["path"]).read_bytes()).hexdigest() != Path(d["home"]).name for d in theirs):
            theirs = []                         # that file is another one by now: nothing to go on with
        busy = {} if theirs else recording.elsewhere(new)
        if not theirs and not busy:
            recording.note(home, path, new)
    except Exception as e:                      # noqa: BLE001 (not known to be the same: as before)
        print(f"media: same recording not checked ({e!r})", file=sys.stderr)
        return []
    if busy:
        raise Elsewhere(recording.at_work(busy))
    return theirs


def borrowed(theirs, hint, model, claude_bin, deadline):
    """The transcript of the same recording from the archives THEIRS, gone on with where it is unfinished; several tracks one after the other."""
    got = []
    for d in theirs:
        left = _left(deadline)
        print(f"media: the same recording is transcribed in {d['home']} ({d['owner']}); going on there, not a second time", file=sys.stderr)
        done = Path(d["home"])
        got.append(dict(json.loads((done / "result.json").read_text()), text=(done / "final.txt").read_text(), cached=True) if (done / "final.txt").exists()
                   else transcribe(d["path"], hint, model, claude_bin, left if left is None else max(1.0, left)))
    if len(got) == 1:
        return got[0]
    print("media: the times of every line are in whisper.txt of each of them", file=sys.stderr)
    return dict(got[0], text="\n\n".join(f"{g['name']}:\n{g['text']}" for g in got), name=" + ".join(g["name"] for g in got),
                flags=[f for g in got for f in g["flags"]], changes=[c for g in got for c in g["changes"]], cost_usd=0.0, cached=True)


@contextlib.contextmanager
def one_at_a_time(home, deadline):
    """One process works in the archive HOME; the next one waits and finds it done, or goes on with what is left. One that has stood
 still for HALT_S (its job was paused) is not waited for."""
    halted = 0
    with open(home / "work" / "held", "a+") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                f.truncate(0)
                f.write(str(os.getpid()))
                f.flush()
                break
            except BlockingIOError:
                if _left(deadline) is not None and _left(deadline) < 5:
                    raise Unfinished(f"unfinished: another run is at this recording, progress in {home / 'work'}; run the same command again to continue") from None
                halted = halted + 1 if standing_still(home / "work" / "held") else 0
                if halted > HALT_S:
                    break
                time.sleep(1)
        yield


def standing_still(held) -> bool:
    try:
        from core import batchguard
        return bool((batchguard.brief(int(held.read_text())) or (0, False))[1])
    except (ImportError, OSError, ValueError):
        return False


def transcribe(path, hint="", model="opus", claude_bin=None, budget=None):
    """Voice clip -> {text, raw, archive, flags, changes, proof, cost}; the archive (state/audio/<md5>/) is reused.
 BUDGET (s): return by then; if the clip needs longer, raise Unfinished with every finished chunk / re-run /
 proofread block kept in <archive>/work/, so the next call carries on from there instead of starting over."""
    deadline = None if budget is None else time.time() + budget
    key = hashlib.md5(Path(path).read_bytes()).hexdigest()
    home = AUDIO_ARCHIVE / key
    if (home / "final.txt").exists() and (home / "result.json").exists():
        return dict(json.loads((home / "result.json").read_text()), text=(home / "final.txt").read_text(), cached=True)
    work = home / "work"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="media-voice-") as tmp, contextlib.ExitStack() as turn:
        wav = Path(tmp) / "clip.wav"
        to_wav(path, wav)
        pcm, rate = read_wav(wav)
        if len(pcm) / rate >= LONG_S:
            theirs = same_recording(path, wav, home, deadline)
            if theirs:
                return borrowed(theirs, hint, model, claude_bin, deadline)
            turn.enter_context(one_at_a_time(home, deadline))
            if (home / "final.txt").exists() and (home / "result.json").exists():      # done while this one waited
                return dict(json.loads((home / "result.json").read_text()), text=(home / "final.txt").read_text(), cached=True)
        energy = frame_energy(pcm, rate)
        cuts = split_points(energy, len(pcm) / rate)
        segs, spans = whisper_chunks(pcm, rate, cuts, tmp, work, deadline)
        segs = fix_hallucinations(segs, pcm, rate, energy, tmp, work, deadline)
    raw = "\n".join(f"[{stamp(s['start'])}] {s['text']}" for s in segs if s["text"])
    lines = kept_lines(segs)
    plain = " ".join(re.sub(r"^\[\d+:\d+\] ", "", ln) for ln in lines)
    text, changes, cost, proof = plain, [], 0.0, "skipped"
    if len(plain) >= PROOF_MIN:
        try:
            text, changes, cost = corrected(lines, hint, model, claude_bin, work, deadline)
            proof = "ok"
        except Unfinished:
            raise
        except Exception as e:
            proof = f"failed: {str(e)[:200]}"
    flags = [{k: s.get(k) for k in ("start", "end", "text", "flag", "action", "retry", "final")} for s in segs if s.get("flag")]
    result = {"md5": key, "name": Path(path).name, "seconds": round(len(pcm) / rate, 1), "chunks": spans, "hint": hint,
              "proof": proof, "model": model, "changes": changes, "flags": flags, "cost_usd": round(cost, 4),
              "unclear": text.count(UNCLEAR), "archive": str(home), "made": time.time()}
    home.mkdir(parents=True, exist_ok=True)
    (home / "whisper.json").write_text(json.dumps({"chunks": spans, "segments": segs}, ensure_ascii=False, indent=1))
    (home / "whisper.txt").write_text(raw + "\n")
    (home / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    if not proof.startswith("failed"):
        (home / "final.txt").write_text(text)
    return dict(result, text=text, cached=False)


def transcribe_audio(path, language="zh", hint=""):
    """Proofread transcript of one voice clip (empty for silence); see transcribe. Raises only if Whisper fails."""
    return transcribe(path, hint)["text"]


def live_options(req):
    """A clip short enough for the commands gets them in its prompt and one steady pass: Whisper's random retries of an
 unsure second of speech took 6.5 s and wrote gibberish, where the steady pass wrote "Louis off screen"."""
    words = str(req.get("words") or "")
    return {"initial_prompt": WHISPER_PROMPT + words, **({"temperature": 0.0} if words else {})}


def serve():
    """Whisper in memory for live voice. It runs under mlx_whisper's own interpreter, since only that one can import it."""
    tool = Path(_tool("mlx_whisper"))
    python = tool.read_text(errors="replace").splitlines()[0].lstrip("#!").strip()
    if os.environ.get("MEDIA_SERVING") != "1":
        os.environ["MEDIA_SERVING"] = "1"
        os.execv(python, [python, str(Path(__file__).resolve()), "serve"])
    import mlx_whisper
    for line in sys.stdin:
        text = ""
        with tempfile.TemporaryDirectory(prefix="media-voice-") as tmp:
            wav = Path(tmp) / "clip.wav"
            try:
                req = json.loads(line)
                to_wav(req["path"], wav)
                text = mlx_whisper.transcribe(str(wav), path_or_hf_repo=WHISPER_MODEL, language="zh",
                                              condition_on_previous_text=False, verbose=None, **live_options(req))["text"].strip()
            except (subprocess.CalledProcessError, ValueError, RuntimeError):
                pass      # a clip cut mid-frame or still empty: the next pass has more
        text = scrub(text)
        print(json.dumps({"text": "" if text in WHISPER_PROMPT else text}, ensure_ascii=False), flush=True)


def parse_file(path, kind, model="opus", hint="", budget=None):
    """Cached describe_image / transcribe for a local file; returns ({kind, summary, text}, cost_usd, cached)."""
    key = hashlib.md5(Path(path).read_bytes()).hexdigest()
    media = "voice2" if kind == "audio" else kind     # voice2: proofread transcripts (rows before 12/3 were raw Whisper)
    FILE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(FILE_CACHE, timeout=30, isolation_level=None)
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS files (md5 TEXT, media TEXT, kind TEXT, summary TEXT, text TEXT,
                       cost_usd REAL, name TEXT, updated REAL, PRIMARY KEY (md5, media))""")
        hit = con.execute("SELECT kind, summary, text FROM files WHERE md5=? AND media=?", (key, media)).fetchone()
        if hit:
            return dict(zip(("kind", "summary", "text"), hit)), 0.0, True
        if kind == "image":
            fields, cost = describe_image(path, model)
        else:
            got = transcribe(path, hint, model, budget=budget)
            fields, cost = {"kind": "voice", "summary": got["text"], "text": got["text"]}, got["cost_usd"]
            if got["proof"].startswith("failed"):
                return fields, cost, False      # not cached: the next call proofreads again
        con.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, media, fields["kind"], fields["summary"], fields["text"], cost, Path(path).name, time.time()))
        return fields, cost, False
    finally:
        con.close()


def main():
    if sys.argv[1:] == ["serve"]:
        return serve()
    if sys.argv[1:2] == ["crops"] and len(sys.argv) in (3, 4):
        src = Path(sys.argv[2])
        out = Path(sys.argv[3]) if len(sys.argv) == 4 else src.parent / f"{src.stem}-crops"
        out.mkdir(parents=True, exist_ok=True)
        paths = prepare_images(src, out)
        w, h = image_size(src)
        print(f"# {src.name} {w}x{h}: whole view, then {len(paths) - 1} overlapping native-resolution crop(s)")
        print("\n".join(str(p.resolve()) for p in paths))
        return 0
    if sys.argv[1:2] == ["ask"] and len(sys.argv) == 4:
        answer, cost = ask_image(sys.argv[2], sys.argv[3])
        print(f"{answer.strip()}\n== ask: one model call, ${cost:.3f} (not cached)")
        return 0
    if sys.argv[1:] == ["_whisper"]:
        return whisper_worker()
    opts = dict(zip(sys.argv[3::2], sys.argv[4::2]))
    if sys.argv[1:2] == ["audio"] and len(sys.argv) % 2 == 1 and set(opts) <= {"--hint", "--budget"}:
        try:
            got = transcribe(sys.argv[2], opts.get("--hint", ""), budget=float(opts.get("--budget", CLI_BUDGET)))
        except Unfinished as e:
            print(f"== {e}", file=sys.stderr)
            return 3
        except Elsewhere as e:
            print(f"== not started: {e}. Read that instead of running this again.", file=sys.stderr)
            return 4
        print(got["text"])
        acts = [f["action"] for f in got["flags"]]
        print(f"== {got['seconds']:.0f}s, {len(got['chunks'])} chunk(s); proofread {got['proof']}, {len(got['changes'])} "
              f"change(s), {got['unclear']} {UNCLEAR}; hallucinations: {len(acts)} "
              f"({', '.join(f'{a} {acts.count(a)}' for a in sorted(set(acts))) or 'none'}); ${got['cost_usd']:.3f}"
              f"{' (cached)' if got.get('cached') else ''}; raw Whisper: {got['archive']}/whisper.txt", file=sys.stderr)
        return 0
    if len(sys.argv) != 3 or sys.argv[1] != "image":
        print(__doc__, file=sys.stderr)
        return 1
    fields, cost, cached = parse_file(sys.argv[2], sys.argv[1])
    print(json.dumps(dict(fields, cost_usd=round(cost, 4), cached=cached), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
