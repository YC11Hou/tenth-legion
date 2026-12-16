#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The single write path for note bodies (Apple Notes, or the Timeline's local week files: an id starting with "local:").
Every skill that changes a note goes through here; the two stores themselves are timeline/notes_store.py.

Why this exists: Notes only supports replacing a whole body, so every change is read -> modify -> write.
Two writers doing that independently means the later write silently erases the earlier one. This module
makes each write a short critical section: lock -> read live body -> check -> guarded write -> readback.

Target a note with --id ID, or --folder F --name N.

 note_write.py read TARGET print the live body (use this, not raw osascript)
 note_write.py edit TARGET [--sub OLD NEW]... [--append HTML]
 short edit on the LIVE body; each OLD must occur exactly once
 note_write.py apply TARGET -- CMD [ARGS]... run CMD with "{body}" replaced by a file holding the live
 body; CMD's stdout becomes the new body
 note_write.py replace TARGET --base FILE --new FILE for writers that think for minutes: write NEW only if the
 live body still equals BASE (the body the plan was built on)

A note that starts dropping tables on `set body` stays broken: when the readback and the
restore both lose content, commit writes the new body into a fresh note of the same name in the same folder and
renames the broken one with DEAD_PREFIX, so the caller's write still lands.

Exit codes: 0 written (or nothing to change), 1 refused / failed (nothing written, or previous body restored),
 3 STALE: someone else changed the note since BASE was read; nothing written; re-read and redo.
"""
import argparse
import fcntl
import hashlib
import html
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import i18n, localtz  # noqa: E402 the retired-note prefix in the interface language
if str(Path(__file__).resolve().parents[1] / "timeline") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1] / "timeline"))
import notes_store  # noqa: E402 the stores a note id can belong to

LOCK_DIR = Path.home() / "Library" / "Caches" / "notes-write-locks"
BACKUP_DIR = LOCK_DIR / "backups"
WRITTEN_DIR = LOCK_DIR / "last-written"   # what a tool last wrote per note, so watchers can tell tool edits from the user's
MOVED_DIR = LOCK_DIR / "moved"           # old id -> id of the fresh note that replaced it
DEAD_PREFIX = i18n.t("server.notes.dead_prefix")
LOCK_WAIT_S = 45
SPLIT = notes_store.SPLIT

RESOLVE, LIVE_READ, GUARDED_WRITE = notes_store.RESOLVE, notes_store.LIVE_READ, notes_store.GUARDED_WRITE


class Refused(Exception):
    pass


class Stale(Exception):
    pass
RECREATE = '''on run argv
set b to do shell script "/bin/cat " & quoted form of (item 2 of argv)
tell application "Notes"
set old to note id (item 1 of argv)
set nm to name of old
set f to container of old
set name of old to (item 3 of argv) & nm
try
set n to make new note at f with properties {body:b}
on error e
set name of old to nm
error e
end try
if name of n is not nm then set name of n to nm
return id of n
end tell
end run'''


def osa(script, *argv):
    r = subprocess.run(["osascript", "-e", script, *argv], capture_output=True, text=True)
    if r.returncode != 0:
        raise Refused("osascript failed: " + r.stderr.strip()[:300])
    return r.stdout


def resolve(note_id=None, folder=None, name=None):
    if note_id:
        return note_id
    if not (folder and name):
        raise Refused("give --id, or both --folder and --name")
    here = notes_store.chosen(osa, Refused) if folder == timeline_folder() else notes_store.AppleNotes(osa)
    return here.resolve(folder, name)


def timeline_folder():
    """The one folder whose store is the user's choice (tl_service.FOLDER); every other folder is in Apple Notes."""
    return os.environ.get("TL_FOLDER") or localtz.setting("notes.timeline", "Timeline")


def _store(note_id):
    return notes_store.pick(note_id, osa, Refused)


def _at(base, note_id):
    """BASE (one of the *_DIR above) for this note; a local week's are below its own data root."""
    return notes_store.tool_dir() / base.name if notes_store.is_local(note_id) else base


def live(note_id):
    return _store(note_id).live(note_id)


def norm(body):
    return re.sub(r"<br></div>", "</div>", body).strip()


def text_lines(body):
    # Notes re-tags runs on readback (one <b> becomes several); compare what the user sees, not the markup.
    body = re.sub(r"</div>\s*<div", "</div>\n<div", body)
    return [t for t in (html.unescape(re.sub(r"<[^>]+>", "", l)).strip() for l in body.split("\n")) if t]


def fingerprint(body):
    return hashlib.sha1("\n".join(text_lines(body)).encode("utf-8")).hexdigest()


def last_written(note_id):
    """Fingerprint of the body a tool last wrote to this note through commit, or None."""
    try:
        return (_at(WRITTEN_DIR, note_id) / (_key(note_id) + ".sha")).read_text().strip()
    except OSError:
        return None


def line_diff(a, b):
    al, bl = norm(a).split("\n"), norm(b).split("\n")
    return ["- " + l for l in al if l not in bl] + ["+ " + l for l in bl if l not in al]


@contextmanager
def locked(note_id):
    # One lock per note, held only for the read -> write seconds; flock dies with the process, so no stale locks.
    folder = _at(LOCK_DIR, note_id)
    folder.mkdir(parents=True, exist_ok=True)
    fh = open(folder / (_key(note_id) + ".lock"), "w")
    deadline = time.time() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.time() > deadline:
                fh.close()
                raise Refused(f"another writer held the note lock for more than {LOCK_WAIT_S}s")
            time.sleep(0.3)
    try:
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _key(note_id):
    return hashlib.sha1(note_id.encode()).hexdigest()[:16]


def moved_to(note_id):
    """Id of the fresh note that replaced NOTE_ID after it broke, or None."""
    try:
        return (_at(MOVED_DIR, note_id) / (_key(note_id) + ".id")).read_text().strip() or None
    except OSError:
        return None


def recreate(note_id, path, new):
    # The note refuses tables even on restore; put NEW into a fresh note and retire the broken one under DEAD_PREFIX.
    if notes_store.is_local(note_id):
        raise Refused("a local week file is never replaced by a new one")
    stamp = time.strftime("%m-%d %H:%M")
    new_id = osa(RECREATE, note_id, path, DEAD_PREFIX[:-1] + " " + stamp + DEAD_PREFIX[-1]).strip()
    MOVED_DIR.mkdir(parents=True, exist_ok=True)
    (MOVED_DIR / (_key(note_id) + ".id")).write_text(new_id)
    _, readback = live(new_id)
    if text_lines(readback) != text_lines(new):
        raise Refused(f"recreated the note as {new_id} but its readback differs too")
    return new_id, readback


def commit(note_id, stamp, cur, new):
    # Caller holds the lock and has just read (stamp, cur). Writes NEW, verifies, restores CUR on any mismatch.
    if moved_to(note_id):
        raise Refused(f"this note broke and was replaced by {moved_to(note_id)}; re-resolve the note by name")
    if norm(new) == norm(cur):
        return "no change to write"
    # Compare visible text, not markup: Notes pads tables with long style attributes that a clean render omits.
    if sum(map(len, text_lines(new))) < 0.5 * sum(map(len, text_lines(cur))):
        raise Refused("new body is empty or less than half the current one; writing it would wipe the note")
    # Notes can silently drop tables on set body, so keep the pre-write body on disk first.
    _at(BACKUP_DIR, note_id).mkdir(parents=True, exist_ok=True)
    backup = _at(BACKUP_DIR, note_id) / (_key(note_id) + time.strftime("-%Y%m%d-%H%M%S.html"))
    backup.write_text(cur, encoding="utf-8")
    if notes_store.is_local(note_id):
        notes_store.prune(_key(note_id))
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tmp:
        tmp.write(new)
    try:
        if _store(note_id).put(note_id, stamp, tmp.name) != "OK":
            raise Stale("the note was modified in the instant before writing")
        _, readback = live(note_id)
        if text_lines(readback) != text_lines(new):
            Path(tmp.name).write_text(cur, encoding="utf-8")
            _store(note_id).put(note_id, "", tmp.name)
            if text_lines(live(note_id)[1]) == text_lines(cur):
                raise Refused("readback differs from what was written; previous body restored:\n  "
                              + "\n  ".join(line_diff(new, readback)[:20]))
            Path(tmp.name).write_text(new, encoding="utf-8")
            try:
                new_id, readback = recreate(note_id, tmp.name, new)
            except Refused as err:
                raise Refused(f"readback differs, restore failed and recreating failed ({err}); "
                              f"the note is damaged. Pre-write body saved at {backup}")
            WRITTEN_DIR.mkdir(parents=True, exist_ok=True)
            (WRITTEN_DIR / (_key(new_id) + ".sha")).write_text(fingerprint(readback))
            return f"written and verified in a fresh note {new_id} (the old one dropped tables; renamed {DEAD_PREFIX}…)"
    finally:
        os.unlink(tmp.name)
    _at(WRITTEN_DIR, note_id).mkdir(parents=True, exist_ok=True)
    (_at(WRITTEN_DIR, note_id) / (_key(note_id) + ".sha")).write_text(fingerprint(readback))
    return "written and verified"


def replace_if_unchanged(note_id, base, new):
    with locked(note_id):
        stamp, cur = live(note_id)
        if norm(cur) != norm(base):
            raise Stale("the note changed after BASE was read. Changes made by someone else:\n  "
                        + "\n  ".join(line_diff(base, cur)[:20]))
        return commit(note_id, stamp, cur, new)


def edit(note_id, subs, append):
    with locked(note_id):
        stamp, cur = live(note_id)
        new = cur
        for old_s, new_s in subs:
            if new.count(old_s) != 1:
                raise Refused(f"--sub target must occur exactly once, found {new.count(old_s)}x: {old_s[:80]}")
            new = new.replace(old_s, new_s)
        if append:
            new = new.rstrip("\n") + "\n" + append
        return commit(note_id, stamp, cur, new)


def apply(note_id, cmd):
    with locked(note_id):
        stamp, cur = live(note_id)
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tmp:
            tmp.write(cur + "\n")
        try:
            r = subprocess.run([tmp.name if c == "{body}" else c for c in cmd], capture_output=True, text=True)
        finally:
            os.unlink(tmp.name)
        if r.returncode != 0:
            raise Refused(f"transform exited {r.returncode}, nothing written: {(r.stderr or r.stdout).strip()[:300]}")
        sys.stderr.write(r.stderr)   # transform reports (reflow moves, stale rows) must reach the caller
        return commit(note_id, stamp, cur, r.stdout.rstrip("\n"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["read", "edit", "apply", "replace"])
    ap.add_argument("--id")
    ap.add_argument("--folder")
    ap.add_argument("--name")
    ap.add_argument("--sub", nargs=2, action="append", default=[], metavar=("OLD", "NEW"))
    ap.add_argument("--append")
    ap.add_argument("--base")
    ap.add_argument("--new")
    # Everything after a bare "--" is the transform command for `apply`; argparse never sees it.
    argv = sys.argv[1:]
    cut = argv.index("--") if "--" in argv else len(argv)
    a, transform = ap.parse_args(argv[:cut]), argv[cut + 1:]
    try:
        note_id = resolve(a.id, a.folder, a.name)
        if a.mode == "read":
            print(live(note_id)[1])
            return 0
        if a.mode == "edit":
            if not a.sub and not a.append:
                raise Refused("edit needs --sub and/or --append")
            msg = edit(note_id, a.sub, a.append)
        elif a.mode == "apply":
            if not transform:
                raise Refused("apply needs a command after --")
            msg = apply(note_id, transform)
        else:
            if not (a.base and a.new):
                raise Refused("replace needs --base and --new")
            msg = replace_if_unchanged(note_id, Path(a.base).read_text(encoding="utf-8"), Path(a.new).read_text(encoding="utf-8"))
        print(msg)
        return 0
    except Stale as e:
        print(f"STALE: {e}\nNothing was written. Re-read the note and redo your change on the fresh body.", file=sys.stderr)
        return 3
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
