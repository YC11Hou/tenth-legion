# SPDX-License-Identifier: MIT
"""What a slow link carries: small copies of chat images, files in pieces the page asks for one by one, and a task-panel
stream that sends only the rows that changed.

in four minutes the phone
was sent 20 MB of two screenshots, eight times each, and a 140 KB panel event every 2-3 s (3.2 MB a minute), so his
messages and their receipts waited behind them. Python 3.9, stdlib + macOS `sips`.
"""
import mimetypes
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SMALL_MAX = 150_000          # bytes of a small copy, at most
SMALL_STEPS = ((1800, 60), (1600, 50), (1300, 50), (1100, 45), (900, 45), (700, 40), (520, 35), (360, 30))    # longest side px, JPEG quality
SMALL_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".bmp", ".tif", ".tiff"}
VIDEO_TYPES = {".mp4", ".mov", ".webm", ".m4v"}
PIECE_MAX = 256 * 1024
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


def _made(out, path):
    return out.exists() and out.stat().st_mtime_ns >= path.stat().st_mtime_ns


def _shrink(src, out) -> bool:
    """OUT:= the still image SRC as a JPEG of at most SMALL_MAX."""
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    for side, quality in SMALL_STEPS:
        r = subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", str(quality), "-Z", str(side),
                            str(src), "--out", str(tmp)], capture_output=True, timeout=30)
        if r.returncode or not tmp.exists():
            return False
        if tmp.stat().st_size <= SMALL_MAX:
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
    """Make the cover of a video that is being posted before a page asks for it."""
    if path.suffix.lower() in VIDEO_TYPES:
        COVERS.submit(cover, path)


def piece(path: Path, query) -> tuple:
    """(bytes, total size, content type) of the part ?at=N&n=BYTES of PATH, of its small copy with ?s=p."""
    src = small(path) if query.get("s") == "p" else path
    at, n = max(0, int(query.get("at") or 0)), min(PIECE_MAX, max(1, int(query.get("n") or PIECE_MAX)))
    with open(src, "rb") as f:
        total = f.seek(0, 2)
        f.seek(min(at, total))
        return f.read(n), total, mimetypes.guess_type(src.name)[0] or "application/octet-stream"


def slim(row: dict) -> dict:
    """A panel row as the list needs it: follow-ups keep number, times and the first words (the sheet reads their full
 texts from /api/jobs/<id>); they were 78% of a 150 KB event."""
    if row.get("followups"):
        row = dict(row, followups=[dict(f, text=(f.get("text") or "")[:40]) for f in row["followups"]])
    return row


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
