# SPDX-License-Identifier: MIT
"""What a slow link carries: small copies of chat images, files in pieces the page asks for one by one, and a task-panel
stream that sends only the rows that changed.

in four minutes the phone
was sent 20 MB of two screenshots, eight times each, and a 140 KB panel event every 2-3 s (3.2 MB a minute), so his
messages and their receipts waited behind them. Python 3.9, stdlib + macOS `sips`.
"""
import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import firstpage

SMALL_MAX = 150_000          # bytes of a small copy, at most
SMALL_STEPS = ((1800, 60), (1600, 50), (1300, 50), (1100, 45), (900, 45), (700, 40), (520, 35), (360, 30))    # longest side px, JPEG quality
TILE_MAX = 45_000            # the copy a row of pictures shows: ten of them were 1.2 MB and 97 s on his phone
TILE_STEPS = ((1280, 50), (1280, 35), (1000, 35), (800, 30), (600, 25))         # the same as AVIF, a quarter of the JPEG's bytes at the phone's own sharpness
SMALL_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".bmp", ".tif", ".tiff"}
VIDEO_TYPES = {".mp4", ".mov", ".webm", ".m4v"}
PIECE_MAX = 256 * 1024
TYPES = {".avif": "image/avif"}         # mimetypes of Python 3.9 does not know it
_lock = threading.Lock()
COVERS = ThreadPoolExecutor(1, thread_name_prefix="cover")      # one at a time, never on the threads messages are stored on


def small(path: Path) -> Path:
    """PATH's copy for the chat column (<day>/.small/<name>.jpg, made once, <= SMALL_MAX), a video's being its cover;
 PATH itself when it is small enough already, is no still image, or sips cannot read it."""
    if path.suffix.lower() in VIDEO_TYPES:
        return cover(path)
    if path.suffix.lower() not in SMALL_TYPES or path.stat().st_size <= SMALL_MAX:
        return path
    out = path.parent / ".small" / (path.name + ".jpg")
    with _lock:
        if _made(out, path):
            return out
        return out if _shrink(path, out) else path


def tile(path: Path) -> Path:
    """PATH's smallest copy, for a row of pictures and as the first thing seen of any (<= TILE_MAX); PATH itself when it is
 that small already; its small when this Mac writes no AVIF or PATH is a video."""
    if path.suffix.lower() not in SMALL_TYPES:
        return small(path)
    if path.stat().st_size <= TILE_MAX:
        return path
    out = path.parent / ".small" / (path.name + ".avif")
    return out if _made(out, path) or _shrink(path, out, TILE_STEPS, TILE_MAX, "avif") else small(path)


COPIES = {"p": small, "t": tile}        # ?s=


def _made(out, path):
    return out.exists() and out.stat().st_mtime_ns >= path.stat().st_mtime_ns


def _shrink(src, out, steps=SMALL_STEPS, most=SMALL_MAX, kind="jpeg") -> bool:
    """OUT:= the still image SRC as a KIND of at most MOST bytes."""
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(f".{threading.get_ident()}.tmp{out.suffix}")
    for side, quality in steps:
        r = subprocess.run(["/usr/bin/sips", "-s", "format", kind, "-s", "formatOptions", str(quality), "-Z", str(side),
                            str(src), "--out", str(tmp)], capture_output=True, timeout=30)
        if r.returncode or not tmp.exists():
            return False
        if tmp.stat().st_size <= most:
            break
    tmp.replace(out)
    return True


def cover(path: Path) -> Path:
    """The picture the video PATH shows until it is played (kept beside the small copies): its first frame, or when it
 fades in from black the first one within 5 s that is not. ValueError when nothing can read it. Runs on COVERS."""
    out = path.parent / ".small" / (path.name + ".jpg")
    if _made(out, path):
        return out
    ffmpeg, lit = shutil.which("ffmpeg"), "signalstats,metadata=select:key=lavfi.signalstats.YAVG:value=24:function=greater"
    with tempfile.TemporaryDirectory(prefix="cover-") as tmp:
        png = Path(tmp) / (path.name + ".png")
        cut = lambda *how: ["/usr/bin/nice", "-n", "15", ffmpeg, "-loglevel", "error", "-y", "-threads", "2", *how, "-frames:v", "1", str(png)]
        tries = [cut("-t", "5", "-i", str(path), "-vf", lit), cut("-i", str(path))] if ffmpeg else \
            [["/usr/bin/qlmanage", "-t", "-s", "1280", "-o", tmp, str(path)]]       # a Mac without ffmpeg: the system's thumbnail
        try:
            for cmd in tries:
                subprocess.run(cmd, capture_output=True, timeout=15)
                if png.exists() and _shrink(png, out):
                    return out
        except subprocess.TimeoutExpired:
            pass
    raise ValueError("no picture in this video")


def warm(path: Path):
    """Make the cover of a video, the tile of a picture, the first page of a PDF that is being posted before a page asks for it."""
    if path.suffix.lower() in VIDEO_TYPES:
        COVERS.submit(cover, path)
    elif path.suffix.lower() in SMALL_TYPES:
        COVERS.submit(tile, path)
    firstpage.warm(path)


STREAM_KEEP_S = 7 * 86400        # a streaming copy nobody watched for this long goes (it is as big as the video)


def stream(path: Path) -> dict:
    """What a page needs to feed the video PATH to its player itself (js/clips.js): type with codecs, seconds, the copy's
 head (base64) and parts [start s, length s, offset, bytes], each beginning at a key frame. The copy beside the small ones is
 cut, not re-encoded (an 18 MB film: 0.1 s). {} when it cannot be cut: the page then fetches the file whole."""
    out = streamed(path)
    index = out.with_suffix(".json")
    if _made(index, path) and out.exists():
        os.utime(out)
        return json.loads(index.read_text())
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or path.suffix.lower() not in VIDEO_TYPES:
        return {}
    out.parent.mkdir(exist_ok=True)
    _drop_old_streams(path.parent.parent)
    with tempfile.TemporaryDirectory(prefix="stream-", dir=out.parent) as tmp:
        cut = ["/usr/bin/nice", "-n", "10", ffmpeg, "-loglevel", "error", "-y", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
               "-f", "hls", "-hls_time", "2", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4", "-hls_flags", "single_file",
               "-master_pl_name", "master.m3u8", "film.m3u8"]
        try:
            done = subprocess.run(cut, capture_output=True, timeout=60, cwd=tmp)
            info = {} if done.returncode else parts((Path(tmp) / "film.m3u8").read_text(), (Path(tmp) / "master.m3u8").read_text())
        except (subprocess.TimeoutExpired, OSError):
            return {}
        if info:
            (Path(tmp) / "film.m4s").replace(out)
            at, size = info["head"]
            info["head"] = base64.b64encode(out.read_bytes()[at:at + size]).decode()
            index.write_text(json.dumps(info))
    return info


def streamed(path: Path) -> Path:
    return path.parent / ".small" / (path.name + ".m4s")


def parts(playlist: str, master: str) -> dict:
    """The page's view of ffmpeg's single-file playlist; {} when a piece of it is missing (a codec it has no name for)."""
    codecs, head = re.search(r'CODECS="([^"]+)"', master), re.search(r'#EXT-X-MAP:.*BYTERANGE="(\d+)@(\d+)"', playlist)
    rows, at = [], 0.0
    for secs, size, off in re.findall(r"#EXTINF:([\d.]+),[^\n]*\n#EXT-X-BYTERANGE:(\d+)@(\d+)", playlist):
        rows.append([round(at, 3), float(secs), int(off), int(size)])
        at += float(secs)
    if not (codecs and head and rows):
        return {}
    return {"type": f'video/mp4; codecs="{codecs[1]}"', "secs": round(at, 3), "head": [int(head[2]), int(head[1])], "parts": rows}


def _drop_old_streams(media: Path):
    for f in media.glob("*/.small/*.m4s"):
        if time.time() - f.stat().st_mtime > STREAM_KEEP_S:
            f.unlink(missing_ok=True)
            f.with_suffix(".json").unlink(missing_ok=True)


def piece(path: Path, query) -> tuple:
    """(bytes, total size, content type, whether this is PATH itself) of the part ?at=N&n=BYTES of PATH, with ?s= of a copy."""
    src = COPIES.get(query.get("s"), lambda p: p)(path)
    at, n = max(0, int(query.get("at") or 0)), min(PIECE_MAX, max(1, int(query.get("n") or PIECE_MAX)))
    with open(src, "rb") as f:
        total = f.seek(0, 2)
        f.seek(min(at, total))
        return f.read(n), total, TYPES.get(src.suffix.lower()) or mimetypes.guess_type(src.name)[0] or "application/octet-stream", src == path


def slim(row: dict) -> dict:
    """A panel row as the list needs it: follow-ups keep number, times and the first words (the sheet reads their full
 texts from /api/jobs/<id>); they were 78% of a 150 KB event."""
    if row.get("followups"):
        row = dict(row, followups=[dict(f, text=(f.get("text") or "")[:40]) for f in row["followups"]])
    return row


LITE_WHOLE = 24_000         # bytes of steps the newest messages of a `lite` answer still carry


def lite(items: list) -> list:
    """ITEMS for a phone's list: the newest keep their steps, LITE_WHOLE bytes of them; an older trace keeps what its folded
 card shows and its links to jobs, the page asks for the rest when the card is read (/api/chat/trace). Steps were 86 %
 of the 400 KB that 120 missed messages cost his phone (2026-12-16), which gave up after 12 s and began again."""
    out, left = [], LITE_WHOLE
    for m in reversed(items):
        steps = (m.get("trace") or {}).get("steps") or []
        if steps and left > 0:
            left -= len(json.dumps(steps, ensure_ascii=False).encode())
        if steps and left <= 0:
            m = dict(m, trace=_folded(m["trace"], steps))
        out.append(m)
    return out[::-1]


def _folded(trace: dict, steps: list) -> dict:
    edits = [s for s in steps if s.get("diff")]
    return {**trace, "lite": len(steps), "steps": [{k: s[k] for k in ("id", "kind", "state", "jobs")  if k in s} for s in steps if s.get("jobs")],
            "think": any(s.get("kind") == "think" and not s.get("none") for s in steps), "none": bool(steps[0].get("none")),
            **({"edits": [len({s.get("arg") or s.get("id") for s in edits}), *(sum(s["diff"].get(k) or 0 for s in edits) for k in ("add", "del"))]} if edits else {})}


class PanelFeed:
    """One event stream's view of the task panel: the first event carries every row, later ones only the rows whose KEY
 (JobTraces.panel_key) changed plus the order of ids. A page that did not ask for changes (?d=1) gets all rows."""

    def __init__(self, changes: bool, key):
        self.changes, self.key, self.sent, self.order = changes, key, None, None

    def event(self, ev: dict) -> dict:
        rows = ev["items"]
        if not self.changes:
            return ev
        keys, order = {r["id"]: self.key([r]) for r in rows}, [r["id"] for r in rows]
        if self.sent is None or len(keys) != len(order):       # first, or ids that cannot name one row each
            self.sent = keys if len(keys) == len(order) else None
            return ev
        out = {"type": "jobs", "rows": [r for r in rows if self.sent.get(r["id"]) != keys[r["id"]]], "order": order}
        self.sent = keys
        return out
