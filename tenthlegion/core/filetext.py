# SPDX-License-Identifier: MIT
"""Everything a stranger could read in a file, as text: the reader behind the public gate (core/publicgate.py).

read(data, name) -> (texts, gaps): texts = [(part, text)], gaps = [(part, why)] for whatever could not be read. A file with
a gap has not been checked. Pictures go through on-device OCR (tools/ocr.swift), large ones also in overlapping tiles;
GIF and video by frames; PDF by its text and every page as a picture; archives member by member; picture metadata by
exiftool; pictures embedded as base64 in text are read like files; a compiled asset catalog by every rendition in it
(tools/carimages.m), a provisioning profile by its decoded text and certificates; other binaries by their printable strings.
No network, no model call. Python 3.9, stdlib plus the tools of NEEDS.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import json
import plistlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

VERSION = "2"                         # part of the cache key: raise it when the reader learns to see more
TENTHLEGION = Path(__file__).resolve().parents[1]
OCR_SRC, CAR_SRC = TENTHLEGION / "tools" / "ocr.swift", TENTHLEGION / "tools" / "carimages.m"
NEEDS = ("ffmpeg", "ffprobe", "exiftool", "magick", "pdftotext", "pdftoppm", "rsvg-convert")
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
DEPTH, UNPACKED, FRAMES = 4, 400 << 20, 600
TILE, OVERLAP = 2000, 240
EMBED = re.compile(r"data:([a-z]+/[a-z0-9.+-]+)?(?:;[a-z0-9=._-]+)*;base64,\s*([A-Za-z0-9+/=\s\\n]{64,})"
                   r"|\"((?:image|application|video)/[a-z0-9.+-]+)\":\s*\"([A-Za-z0-9+/=\\n]{64,})\"", re.I)
ASCII_RUN, WIDE_RUN = re.compile(rb"[\x20-\x7e]{6,}"), re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
META_SKIP = {"SourceFile", "File", "ExifTool", "Composite"}
FONTS = (b"wOFF", b"wOF2", b"OTTO", b"\x00\x01\x00\x00\x00", b"true", b"ttcf")
PLAIN_BINARY = FONTS + (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\x7fELF", b"\x00asm", b"bplist00")


SVG = re.compile(r"\s*(?:<\?xml[^>]*>\s*|<!--.*?-->\s*|<!DOCTYPE svg[^>]*>\s*)*<svg[\s>]", re.S)


_SEEN: dict = {}                      # embedded picture -> its texts, for one process


class Gap(Exception):
    """A part that could not be read; its text says why."""


def tool(name) -> str:
    found = shutil.which(name)
    for d in () if found else EXTRA_PATH:
        found = found or (str(Path(d) / name) if (Path(d) / name).exists() else None)
    if not found:
        raise Gap(f"{name} is not installed")
    return found


def run(*cmd, data=None, timeout=180) -> bytes:
    """A tool's output. One that ran out of time is started once more: this Mac pauses background work when it is busy."""
    for last in (False, True):
        try:
            p = subprocess.run([tool(cmd[0]), *map(str, cmd[1:])], input=data, stdin=None if data is not None else subprocess.DEVNULL,
                               capture_output=True, timeout=timeout)
            break
        except subprocess.TimeoutExpired:
            if last:
                raise Gap(f"{cmd[0]} timed out")
    if p.returncode:
        raise Gap(f"{cmd[0]} failed: {p.stderr.decode(errors='replace').strip()[-120:]}")
    return p.stdout


def ocr_bin() -> Path:
    """The compiled reader, shared by every checkout of this repository (a first compile takes about 25 s)."""
    return built("ocr", "swiftc", "-O", OCR_SRC)


def built(name, *compiler) -> Path:
    from . import home
    out = home.own_state("bin", name)
    if not out.is_file():
        p = subprocess.run(["git", "-C", str(TENTHLEGION), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True)
        if p.returncode == 0 and p.stdout.strip() and TENTHLEGION.parent in out.parents:     # a worktree: the main checkout's copy
            shared = Path(p.stdout.strip()).parent / out.relative_to(TENTHLEGION.parent)
            out = shared if shared.is_file() else out
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        run(*compiler, "-o", out, timeout=400)
    return out


def kind(data: bytes) -> str:
    """What DATA is by its own first bytes; a name proves nothing."""
    h = data[:16]
    if h.startswith(b"\x89PNG"):
        return "png"
    if h.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "webp"
    if h.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if h.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if h.startswith(b"BM") and len(data) > 54 and int.from_bytes(data[2:6], "little") == len(data):
        return "bmp"
    if h.startswith(b"icns"):
        return "icns"
    if h.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    if h[4:8] == b"ftyp":
        return "heic" if h[8:12] in (b"heic", b"heix", b"mif1", b"avif", b"msf1") else "video"
    if h.startswith(b"\x1aE\xdf\xa3") or h[:4] == b"RIFF" and h[8:12] == b"AVI ":
        return "video"
    if h.startswith((b"ID3", b"fLaC", b"OggS", b"\xff\xfb", b"\xff\xf3", b"caff")) or h[:4] == b"RIFF" and h[8:12] == b"WAVE":
        return "audio"
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if h.startswith(b"PK\x03\x04"):
        return "zip"
    if h.startswith(b"\x1f\x8b"):
        return "gzip"
    if h.startswith((b"BZh", b"\xfd7zXZ")):
        return "tar"
    if data[257:262] == b"ustar":
        return "tar"
    if h.startswith(b"BOMStore"):
        return "car"
    if h.startswith(b"0\x82") and b"<key>ApplicationIdentifierPrefix</key>" in data:
        return "profile"
    return "binary"


def decode(data: bytes):
    """DATA as text, or None when it is binary."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\x00" in data[:65536]:
        return None
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1") if sum(c < 9 for c in data[:4096]) == 0 else None


def metadata(path: Path, part, out):
    """What exiftool finds besides the file system's own facts; a position is reported as such."""
    rows = json.loads(run("exiftool", "-j", "-G", "-n", "-a", path) or b"[]")
    tags = {k: v for k, v in (rows[0] if rows else {}).items() if k.split(":")[0] not in META_SKIP}
    if any(re.search(r"GPS(Latitude|Longitude|Position|Coordinates)|LocationCoord", k) for k in tags):
        out.append((part, "\x00GPS position in the picture's metadata"))
    text = "\n".join(f"{k.split(':')[-1]}: {v}" for k, v in tags.items() if isinstance(v, (str, list)))
    if text:
        out.append((f"{part} metadata".strip(), text))


def picture(path: Path, part, out):
    """OCR of the whole picture, and of tiles at native size when it is large enough for small type to get lost."""
    size = run("magick", "identify", "-format", "%w %h\n", f"{path}[0]").split()
    w, h = int(size[0]), int(size[1])
    if min(w, h) < 12:
        return
    crops = [path]
    if max(w, h) > TILE * 1.4:
        step = TILE - OVERLAP
        for y in range(0, max(1, h - OVERLAP), step):
            for x in range(0, max(1, w - OVERLAP), step):
                crop = path.with_name(f"{path.stem}-{x}-{y}.png")
                run("magick", f"{path}[0]", "-crop", f"{TILE}x{TILE}+{x}+{y}", "+repage", crop)
                crops.append(crop)
    seen = []
    for c in crops:
        seen += [x["t"] for x in json.loads(run(str(ocr_bin()), c))["lines"] if x["t"] not in seen]
    out.append((f"{part} picture text".strip(), "\n".join(seen)))


def frames(path: Path, work: Path, part, out, fps):
    # unbounded it runs ~20 threads at once and took the load from 10 to 39
    run("ffmpeg", "-loglevel", "error", "-y", "-threads", "4", "-i", path, "-vf", f"fps={fps}", "-frames:v", str(FRAMES), "-threads", "2",
        work / "f-%04d.png", timeout=900)
    shots = sorted(work.glob("f-*.png"))
    if not shots:                                # shorter than one interval
        run("ffmpeg", "-loglevel", "error", "-y", "-threads", "4", "-i", path, "-frames:v", "1", work / "f-0001.png")
        shots = sorted(work.glob("f-*.png"))
    if len(shots) >= FRAMES:
        raise Gap("too long to read every frame")
    for f in shots:
        picture(f, f"{part} frame {int(f.stem.split('-')[1])}".strip(), out)


def catalog(data, part, texts, gaps, depth, work):
    """Every rendition of an Assets.car, read as the file it is; one that comes out as nothing is a gap."""
    src = work / "in.car"
    src.write_bytes(data)
    reader = built("carimages", "clang", "-fobjc-arc", "-O", "-framework", "Foundation", "-framework", "ImageIO", "-framework", "CoreGraphics", CAR_SRC)
    for n, line in enumerate(run(reader, src, work).splitlines(), 1):
        row = json.loads(line)
        name = f"{part}!{row['name']} {n}".lstrip("!")
        texts.append((f"{name} name", row["name"]))
        if row.get("file"):
            _read(Path(row["file"]).read_bytes(), name, texts, gaps, depth + 1)
        elif not row["kind"].endswith("ImageSetRendition"):         # a set only lists the pictures beside it
            gaps.append((name, f"rendition not read: {row['kind']}"))


def profile(data, part, texts, work):
    src = work / "in.mobileprovision"
    src.write_bytes(data)
    said = plistlib.loads(run("security", "cms", "-D", "-i", src))
    certs = said.pop("DeveloperCertificates", [])
    said.pop("DER-Encoded-Profile", None)                           # the same facts once more
    texts.append((f"{part} profile".strip(), plistlib.dumps(said, sort_keys=True).decode()))
    for n, c in enumerate(certs, 1):
        texts.append((f"{part} certificate {n}".strip(), run("openssl", "x509", "-inform", "DER", "-noout", "-subject", "-issuer", "-email", data=c).decode(errors="replace")))


def _binary(data, what, part, texts, gaps, depth, work):
    src = work / f"in.{what if what != 'video' else 'mp4'}"
    if what in ("png", "jpg", "webp", "tiff", "heic", "bmp", "gif", "ico", "icns", "video", "pdf", "audio"):
        src.write_bytes(data)
        metadata(src, part, texts)
    if what in ("png", "jpg", "webp", "tiff", "heic", "bmp"):
        png = work / "in-flat.png"
        try:
            run("magick", f"{src}[0]", "-auto-orient", png)
        except Gap:                              # Xcode writes PNGs only Apple's own reader opens
            if b"CgBI" not in data[:40]:
                raise
            run("sips", "-s", "format", "png", src, "--out", png)
        picture(png, part, texts)
    elif what == "gif":
        frames(src, work, part, texts, "2")
    elif what == "video":
        frames(src, work, part, texts, "1/2")
        if run("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", src).strip():
            gaps.append((part, "sound track: speech is not read"))
    elif what == "audio":
        gaps.append((part, "sound: speech is not read"))
    elif what in ("ico", "icns"):
        png = work / "in-flat.png"
        subprocess.run(["sips", "-s", "format", "png", str(src), "--out", str(png)], capture_output=True, timeout=180)
        if not png.is_file():
            raise Gap("icon could not be converted")
        picture(png, part, texts)
    elif what == "pdf":
        texts.append((f"{part} PDF text".strip(), run("pdftotext", "-layout", src, "-").decode(errors="replace")))
        run("pdftoppm", "-r", "110", "-png", src, work / "p", timeout=600)
        for f in sorted(work.glob("p-*.png")):
            picture(f, f"{part} page {int(f.stem.split('-')[-1])}".strip(), texts)
    elif what == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if sum(i.file_size for i in infos) > UNPACKED or any(i.flag_bits & 1 for i in infos):
                raise Gap("archive too large or encrypted")
            for i in infos:
                _read(z.read(i), f"{part}!{i.filename}".lstrip("!"), texts, gaps, depth + 1)
    elif what == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
            inner = g.read(UNPACKED + 1)
        if len(inner) > UNPACKED:
            raise Gap("archive too large")
        _read(inner, f"{part}!".lstrip("!"), texts, gaps, depth + 1)
    elif what == "tar":
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            members = [m for m in t.getmembers() if m.isfile()]
            if sum(m.size for m in members) > UNPACKED:
                raise Gap("archive too large")
            for m in t.getmembers():
                texts.append((f"{part}!{m.name} owner", f"{m.name}\n{m.uname}\n{m.gname}\n{m.linkname}"))
            for m in members:
                _read(t.extractfile(m).read(), f"{part}!{m.name}".lstrip("!"), texts, gaps, depth + 1)
    else:
        runs = [r.decode("ascii") for r in ASCII_RUN.findall(data)] + [r.decode("utf-16-le") for r in WIDE_RUN.findall(data)]
        texts.append((f"{part} strings".strip(), "\n".join(runs)))
        if what == "car":
            catalog(data, part, texts, gaps, depth, work)
        elif what == "profile":
            profile(data, part, texts, work)
        elif not data.startswith(PLAIN_BINARY):
            gaps.append((part, "unknown binary format: only its plain strings were read"))


def _read(data, part, texts, gaps, depth):
    if not data:
        return
    if depth > DEPTH:
        gaps.append((part, "nested too deep"))
        return
    what = kind(data)
    text = decode(data) if what == "binary" else None
    if text is None:
        with tempfile.TemporaryDirectory(prefix="gate-") as t:
            try:
                _binary(data, what, part, texts, gaps, depth, Path(t))
            except Gap as e:
                gaps.append((part, str(e)))
            except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile, tarfile.TarError, subprocess.SubprocessError, RuntimeError) as e:
                gaps.append((part, f"{what} not readable: {type(e).__name__}"))
        return
    if text.startswith("version https://git-lfs.github.com/"):
        gaps.append((part, "Git LFS pointer: the file itself is elsewhere"))
    embeds = []

    def lift(m):
        body = re.sub(r"\\n|\s", "", m.group(2) or m.group(4))
        with_pad = body + "=" * (-len(body) % 4)
        try:
            embeds.append(base64.b64decode(with_pad))
        except (binascii.Error, ValueError):
            return m.group(0)
        return "<embedded>"
    texts.append((part, EMBED.sub(lift, text)))
    for n, inner in enumerate(embeds, 1):
        name, sha = f"{part} embedded {n}".strip(), hashlib.sha1(inner).digest()
        if sha not in _SEEN:                     # a site's pages carry the same few pictures thousands of times
            got = ([], [])
            _read(inner, "", *got, depth + 1)
            if got[1]:                           # an unread part may be read next time
                texts += [(f"{name} {p}".strip(), t) for p, t in got[0]]
                gaps += [(f"{name} {p}".strip(), why) for p, why in got[1]]
                continue
            if len(_SEEN) > 5000:
                _SEEN.clear()
            _SEEN[sha] = got[0]
        texts += [(f"{name} {p}".strip(), t) for p, t in _SEEN[sha]]
    if SVG.match(text):
        with tempfile.TemporaryDirectory(prefix="gate-") as t:
            try:
                out = Path(t) / "svg.png"
                run("rsvg-convert", "--unlimited", "-w", "1600", "-o", out, data=data)
                picture(out, part, texts)
            except (Gap, OSError, ValueError, subprocess.SubprocessError) as e:
                gaps.append((part, f"drawing not rendered: {e}"))


def read(data: bytes, name: str = ""):
    """(texts, gaps) of one file. NAME only labels the parts of an archive."""
    texts, gaps = [], []
    _read(data, "", texts, gaps, 0)
    return texts, gaps


def is_plain(data: bytes) -> bool:
    """Text with nothing embedded: cheap enough to read again instead of caching it."""
    return kind(data) == "binary" and decode(data) is not None and not EMBED.search(decode(data)) and not SVG.match(decode(data))
