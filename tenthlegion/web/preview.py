# SPDX-License-Identifier: MIT
"""File cards in the chat (static/js/rich.js): what a file is, and a signed link that opens it in the system viewer.

A PDF AI Legion sends is shown by the system's own PDF viewer (zoom, links, text selection), never by a viewer of ours.
On the computer that is the browser's / WKWebView's viewer inside the page; on the phone the page is a home-screen
web app, and a new window there is a separate Safari without the login cookie (401). So info carries a signed
link (sign / signed_ok): that one file opens without the cookie for LINK_TTL_S, nothing else does.

The phone reaches the Mac at ~20 KB/s (README 4.2.4) and the system viewer shows a blank, then a black page until the
whole PDF has arrived. So the link first opens loader_html in that window: it downloads the file
with a progress bar (gzip copy from packed when that is smaller), then hands those bytes (a blob URL) to the system
viewer, which draws them at once. Not the same URL from the HTTP cache: WebKit's PDF view fetches it again (tested).
The loader sends the signature as SIG_HEADER, not in the URL: every /info signs anew, and the URL is the browser's cache
key, so with it in there the same PDF came down whole after every page load (2026-12-30, tests/4-ui/reopen.py).
"""

import gzip
import hashlib
import html
import json
import os
import hmac
import mimetypes
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402

TIMEOUT_S = 60
LINK_TTL_S = 24 * 3600              # a card's signed link; the page asks /info again before it runs out
SIG_HEADER = "X-AI Legion-Sig"         # the loader's fetch carries the link's signature here (server.py gate)
_KEY = secrets.token_bytes(32)      # replaced by init: kept in the state folder, so a restart keeps cards' links valid
_info = {}
_pack_lock = threading.Lock()
PACK_GAIN = 0.9                     # keep a gzip copy only when it is at most this fraction of the file

LABELS = i18n.Words({".pdf": "PDF", ".doc": "Word", ".docx": "Word", ".xls": "Excel", ".xlsx": "Excel", ".csv": "CSV",
          ".ppt": "PowerPoint", ".pptx": "PowerPoint", ".key": "Keynote", ".pages": "Pages", ".numbers": "Numbers",
          ".zip": "ZIP", ".tar": "TAR", ".gz": "GZ", ".md": "Markdown", ".txt": "server.preview.label_text", ".json": "JSON",
          ".py": "Python", ".js": "JavaScript", ".log": "server.preview.label_log", ".tex": "LaTeX", ".ipynb": "Notebook"})
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".py", ".js", ".log", ".tex", ".yaml", ".yml", ".toml", ".sh", ".xml"}


def _tool(name):
    return shutil.which(name) or next((p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}")
                                       if Path(p).exists()), None)


def pages(path: Path):
    """Page count of a PDF (pdfinfo); None when it cannot be read."""
    tool = _tool("pdfinfo")
    if not tool:
        return None
    try:
        out = subprocess.run([tool, str(path)], capture_output=True, text=True, timeout=TIMEOUT_S).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def info(path: Path):
    """{name, ext, label, mime, size, pages, preview}: preview is "pdf" (system viewer), "text", "image" or ""."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _info:
        return _info[key]
    ext = path.suffix.lower()
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    n = pages(path) if ext == ".pdf" else None
    preview = ("pdf" if n else "text" if ext in TEXT_EXT else "image" if mime.startswith("image/") else "")
    out = {"name": path.name, "ext": ext.lstrip("."), "label": LABELS.get(ext, (ext.lstrip(".") or i18n.t("server.preview.label_file")).upper()),
           "mime": mime, "size": st.st_size, "pages": n, "preview": preview}
    _info[key] = out
    return out


def init(state_dir: Path):
    """Load the link key from STATE_DIR/media-link.key (made once, 0600): a page's cached card links outlive restarts."""
    global _KEY
    f = Path(state_dir) / "media-link.key"
    try:
        key = f.read_bytes()
    except OSError:
        key = b""
    if len(key) < 32:
        key = secrets.token_bytes(32)
        f.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(key)
    _KEY = key


def packed(path: Path):
    """A gzip copy of PATH in <day>/.packed/ (made once), or None when gzip saves too little to be worth it."""
    out = path.parent / ".packed" / (path.name + ".gz")
    skip = out.with_suffix(".none")
    st = path.stat()
    with _pack_lock:
        for f, hit in ((out, out), (skip, None)):
            if f.exists() and f.stat().st_mtime_ns >= st.st_mtime_ns:
                return hit
        out.parent.mkdir(exist_ok=True)
        data = gzip.compress(path.read_bytes(), 6)
        if len(data) > st.st_size * PACK_GAIN:
            skip.touch()
            return None
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(out)
        return out


def size_label(n: int) -> str:
    """Decimal size exactly as the card shows it (rich.js bytes): 980 KB, 8.8 MB."""
    if n < 1000:
        return f"{n} B"
    v, unit = n / 1000, "KB"
    for nxt in ("MB", "GB"):
        if v < 1000:
            break
        v, unit = v / 1000, nxt
    return f"{round(v) if v >= 100 else f'{v:.1f}'} {unit}"


def loader_html(title: str, inf: dict, file_url: str) -> str:
    """The page a signed PDF link opens first: download FILE_URL with progress, then show the bytes in the system viewer."""
    meta = " · ".join(x for x in ("PDF", i18n.t("server.preview.pages", pages=inf['pages']) if inf.get("pages") else "", size_label(inf["size"])) if x)
    data = json.dumps({"size": inf["size"], "file": file_url}).replace("<", "\\u003c")
    return i18n.t("server.preview.loader").replace("{title}", html.escape(title)).replace("{meta}", html.escape(meta)).replace("{data}", data)


def sign(ref: str, now=None) -> str:
    """Signature for media REF ("<day>/<file>"): "<expiry>.<mac>", valid for LINK_TTL_S."""
    exp = int(now if now is not None else time.time()) + LINK_TTL_S
    return f"{exp}.{hmac.new(_KEY, f'{ref}|{exp}'.encode(), hashlib.sha256).hexdigest()[:32]}"


def signed_ok(ref: str, sig, now=None) -> bool:
    """True if SIG was made by sign(REF) in this process and has not expired."""
    try:
        exp, mac = str(sig or "").split(".", 1)
        if int(exp) < (now if now is not None else time.time()):
            return False
    except ValueError:
        return False
    return hmac.compare_digest(mac, hmac.new(_KEY, f"{ref}|{exp}".encode(), hashlib.sha256).hexdigest()[:32])


