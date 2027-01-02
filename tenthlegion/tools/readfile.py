#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Any document of this Mac as text, reading only: the one command for a file `cat` cannot show.

 python3 tenthlegion/tools/readfile.py FILE [--pages 3-7] [--max 120000]

PDF by pdftotext; Word, RTF, OpenDocument and web archives by textutil; Excel sheets and slides from their own XML; a zip by
its list; a picture or a recording through skills/daily-check/media.py; anything else as plain text. Writes no file. The
chat session and an incognito room may run it on a project's files too (dispatch/guard.py READERS). Python 3.9, stdlib.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import zipfile
from html import unescape
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
MEDIA = WORKSPACE / "skills" / "daily-check" / "media.py"
TEXTUTIL = {".docx", ".doc", ".rtf", ".rtfd", ".odt", ".html", ".htm", ".webarchive", ".wordml"}
IMAGE = {".png", ".jpg", ".jpeg", ".heic", ".webp", ".gif", ".tiff", ".bmp"}
AUDIO = {".m4a", ".mp3", ".wav", ".aac", ".caf", ".ogg", ".flac", ".silk", ".aiff"}


def run(*cmd) -> str:
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace")
    if p.returncode and not p.stdout:
        raise RuntimeError((p.stderr or f"{cmd[0]} ended with {p.returncode}").strip()[-400:])
    return p.stdout


def number(name) -> int:
    return int((re.findall(r"\d+", name) or ["0"])[-1])


def words(xml, tag) -> list:
    return [unescape(re.sub(r"<[^>]+>", "", m)) for m in re.findall(rf"<{tag}(?:\s[^>]*)?>(.*?)</{tag}>", xml, re.S)]


def slides(z) -> str:
    names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=number)
    page = lambda n: "\n".join("".join(words(p, "a:t")) for p in re.findall(r"<a:p>.*?</a:p>", z.read(n).decode("utf-8", "replace"), re.S))      # noqa: E731
    return "\n\n".join(f"--- slide {number(n)} ---\n{page(n)}" for n in names)


def sheets(z) -> str:
    """Every sheet, one row a line, cells by tab, shared strings filled in."""
    raw = lambda n: z.read(n).decode("utf-8", "replace") if n in z.namelist() else ""      # noqa: E731
    shared = ["".join(words(s, "t")) for s in re.findall(r"<si>.*?</si>", raw("xl/sharedStrings.xml"), re.S)]
    names = re.findall(r'<sheet [^>]*name="([^"]*)"', raw("xl/workbook.xml"))
    out = []
    for i, n in enumerate(sorted((n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=number)):
        rows = []
        for row in re.findall(r"<row[^>]*?>(.*?)</row>", raw(n), re.S):
            cells = []
            for attrs, body in re.findall(r"<c ([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                v = "".join(words(body, "v") or words(body, "t"))
                cells.append(shared[int(v)] if 't="s"' in attrs and v.isdigit() and int(v) < len(shared) else v)
            rows.append("\t".join(cells).rstrip())
        out.append(f"--- sheet {unescape(names[i]) if i < len(names) else i + 1} ---\n" + "\n".join(rows))
    return "\n\n".join(out)


def text_of(path: Path, pages="") -> str:
    ext = path.suffix.lower()
    if path.is_dir() and ext != ".rtfd":
        return "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir()))
    head = b"" if path.is_dir() else path.open("rb").read(8)
    if head.startswith(b"%PDF"):
        span = re.fullmatch(r"(\d+)(?:-(\d+))?", pages or "")
        text = run(shutil.which("pdftotext") or "/opt/homebrew/bin/pdftotext", "-layout", *(["-f", span[1], "-l", span[2] or span[1]] if span else []), path, "-")
        return text if text.strip() else "(no text in this PDF: its pages are pictures; look at them with the Read tool and its pages argument)"
    if ext in TEXTUTIL:
        return run("/usr/bin/textutil", "-convert", "txt", "-stdout", path)
    if ext in IMAGE or ext in AUDIO:
        return run(sys.executable, MEDIA, "image" if ext in IMAGE else "audio", path)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            if ext in (".pptx", ".ppsx"):
                return slides(z)
            if ext in (".xlsx", ".xlsm"):
                return sheets(z)
            return "\n".join(f"{i.file_size:>12} {i.filename}" for i in z.infolist())
    data = path.read_bytes()
    wide = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    if b"\0" in data[:4096] and not wide:
        return f"(not a document: {len(data)} bytes of {run('/usr/bin/file', '-b', path).strip()})"
    for code in ("utf-8", "utf-16" if wide else "gb18030"):
        try:
            return data.decode(code)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def main(argv) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file")
    p.add_argument("--pages", default="", help="pages of a PDF, 3 or 3-7")
    p.add_argument("--max", type=int, default=120_000, help="characters shown")
    a = p.parse_args(argv)
    path = Path(a.file).expanduser()
    if not path.exists():
        print(f"no such file: {path}", file=sys.stderr)
        return 1
    try:
        text = text_of(path, a.pages)
    except (RuntimeError, OSError, zipfile.BadZipFile) as e:
        print(f"could not be read: {e}", file=sys.stderr)
        return 1
    print(text[:a.max])
    if len(text) > a.max:
        print(f"\n(cut: {a.max} of {len(text)} characters shown; more with --max or --pages)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
