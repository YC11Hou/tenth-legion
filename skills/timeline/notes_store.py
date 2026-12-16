"""Has anything in Apple Notes changed? One stat of its database instead of asking the Notes app."""
import os
from pathlib import Path

STORE = Path.home() / "Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"


def mark() -> str:
    """Changes on every write of any note (a create or set body moves it before osascript returns, iCloud's too; reads never
 do, measured 2026-12-16). '' when it cannot be read (no Full Disk Access): the caller asks Notes as before."""
    try:
        return "/".join(f"{s.st_mtime_ns}:{s.st_size}" for s in (os.stat(f"{STORE}-wal"), os.stat(STORE)))
    except OSError:
        return ""
