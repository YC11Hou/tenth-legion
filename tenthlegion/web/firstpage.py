# SPDX-License-Identifier: MIT
"""The first page of a PDF as a small picture the phone keeps before the file itself is there (the user opening a PDF must be as quick as in WeChat). Drawn by tools/firstpage.swift (the system's own PDF and AVIF code), kept
beside the file in <day>/.first/.

Two of them: `?first=1` is sent along with the message, sharp on a phone's screen; `?first=2` is what a tap gets when that
one is not there yet: at 66 KB/s and a 0.9 s round trip it must be on the screen within 2 s, so it is less than half as big.
"""
import hashlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import filetext  # noqa: E402

SRC = TENTHLEGION / "tools" / "firstpage.swift"
MOST = {"1": 80_000, "2": 36_000}
TIMEOUT_S = 40
POOL = ThreadPoolExecutor(2, thread_name_prefix="firstpage")     # never on the threads chat messages are answered on
_going = {}


def _bin() -> Path:
    return filetext.built(f"firstpage-{hashlib.sha1(SRC.read_bytes()).hexdigest()[:10]}", "swiftc", "-O", SRC)


def _at(path: Path, which: str) -> Path:
    return path.parent / ".first" / f"{path.name}.{which}.avif"


def picture(path: Path, which: str = "1"):
    """The picture of PATH's first page, or None when there is none (not a PDF, locked, damaged, no compiler on this Mac)."""
    if path.suffix.lower() != ".pdf" or which not in MOST:
        return None
    out, none, made = _at(path, which), path.parent / ".first" / f"{path.name}.none", path.stat().st_mtime_ns
    if out.exists() and out.stat().st_mtime_ns >= made:
        return out
    if none.exists() and none.stat().st_mtime_ns >= made:
        return None
    out.parent.mkdir(exist_ok=True)
    tmp = {w: _at(path, w).with_suffix(".tmp") for w in MOST}
    try:
        tool = _bin()
        r = subprocess.run([str(tool), str(path), *(str(x) for w in MOST for x in (tmp[w], MOST[w]))], capture_output=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        none.touch()
        return None
    except (OSError, filetext.Gap):         # the tool is missing, not the page: asked again next time
        return None
    if r.returncode:
        none.touch()
        return None
    for w in MOST:
        tmp[w].replace(_at(path, w))
    return out


def job(path: Path, which: str = "1"):
    """A future of picture; whoever asks while it is being made waits for the same one."""
    if path.suffix.lower() != ".pdf":
        return None
    have = _going.get(path)
    if have and not have.done():
        return POOL.submit(lambda: have.result() and picture(path, which))
    _going[path] = made = POOL.submit(picture, path, which)
    if len(_going) > 200:
        for p in [p for p, f in list(_going.items()) if f.done()]:
            _going.pop(p, None)
    return made


def warm(path: Path):
    """Make it now: the message goes out without waiting, and the phone's request a moment later finds it."""
    if path.suffix.lower() == ".pdf" and shutil.which("swiftc"):
        job(path)
