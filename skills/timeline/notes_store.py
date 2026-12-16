# SPDX-License-Identifier: MIT
"""Where week notes are kept: one interface, two stores. Every other module knows only these methods and note ids.

 LocalFiles one HTML file per week below <data root>/state/timeline/<folder>/ (the default; no app, no permission)
 AppleNotes notes of one folder in the Notes app (config timeline.store = "notes")

 notes(folder) -> [(name, id)] ensure(folder) -> names create(folder, body)
 live(id) -> (stamp, body) put(id, stamp, path) -> "OK" / "STALE"
 body(id) plain(id) stamp(id) resolve(folder, name) -> id

Both keep the same body (the HTML lines tl_line.py parses). An id says which store it belongs to (pick), so a note is
never read from one store and written to the other. Lock, freshness check, backup, readback and the record of tool
writes are notes-ops/note_write.py's, the same code for both. A store that cannot be read raises the caller's own error.
"""
import contextlib
import fcntl
import hashlib
import html
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402
from core import timeline_conf  # noqa: E402 which store the user chose

STORE = Path.home() / "Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"
LOCAL = "local:"
KEEP_BACKUPS = 60
WEEK_RE = re.compile(r"(\d{4}-\d{2}-\d{2}) ~ \d{4}-\d{2}-\d{2}")
SPLIT = "@@NOTE-WRITE-SPLIT@@"

RESOLVE = '''on run argv
tell application "Notes" to return id of (note (item 2 of argv) of folder (item 1 of argv))
end run'''
LIVE_READ = '''on run argv
tell application "Notes"
set n to note id (item 1 of argv)
return ((modification date of n) as string) & linefeed & "''' + SPLIT + '''" & linefeed & (body of n)
end tell
end run'''
GUARDED_WRITE = '''on run argv
set b to do shell script "/bin/cat " & quoted form of (item 3 of argv)
tell application "Notes"
set n to note id (item 1 of argv)
if (item 2 of argv) is not "" and ((modification date of n) as string) is not (item 2 of argv) then return "STALE"
set body of n to b
return "OK"
end tell
end run'''
FOLDER_NOTES = """on run argv
tell application "Notes"
set ns to name of every note of folder (item 1 of argv)
set ids to id of every note of folder (item 1 of argv)
end tell
set out to ""
repeat with i from 1 to count of ns
set out to out & (item i of ns) & " | " & (item i of ids) & linefeed
end repeat
return out
end run"""
ENSURE_FOLDER = """on run argv
tell application "Notes"
if not (exists folder (item 1 of argv)) then make new folder with properties {name:item 1 of argv}
return name of every note of folder (item 1 of argv)
end tell
end run"""


def run_script(script, *argv):
    return subprocess.run(["osascript", "-e", script, *argv], capture_output=True, text=True)


class AppleNotes:
    """The Notes app through osascript. RUN(script, *argv) returns the output or raises the caller's own error."""
    kind = "notes"

    def __init__(self, run):
        self.run = run

    def notes(self, folder):
        """Two bulk property reads (~0.1 s), not one call per note; a failed read lists nothing, ensure tells why."""
        out = []
        for line in run_script(FOLDER_NOTES, folder).stdout.splitlines():
            name, _, nid = line.rpartition(" | ")
            out.append((name.strip(), nid.strip()))
        return out

    def ensure(self, folder):
        return self.run(ENSURE_FOLDER, folder).strip()

    def create(self, folder, body):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tmp:
            tmp.write(body)
        try:
            self.run(f'set b to do shell script "/bin/cat {tmp.name}"\n'
                     f'tell application "Notes" to make new note at folder "{folder}" with properties {{body:b}}')
        finally:
            os.unlink(tmp.name)

    def resolve(self, folder, name):
        return self.run(RESOLVE, folder, name).strip()

    def live(self, nid):
        stamp, _, body = self.run(LIVE_READ, nid).partition("\n" + SPLIT + "\n")
        return stamp.strip(), body.rstrip("\n")

    def put(self, nid, stamp, path):
        return self.run(GUARDED_WRITE, nid, stamp, path).strip()

    def body(self, nid):
        return self.run(f'tell application "Notes" to return body of note id "{nid}"')

    def plain(self, nid):
        return self.run(f'tell application "Notes" to return plaintext of note id "{nid}"')

    def stamp(self, nid):
        return self.run(f'tell application "Notes" to return (modification date of note id "{nid}") as string').strip()


def root() -> Path:
    return jvhome.state("timeline")


def tool_dir() -> Path:
    """Locks, backups and the last good copy of every local week, beside the folders with the weeks themselves."""
    return root() / ".tool"


def _text(line):
    return html.unescape(re.sub(r"<[^>]+>", "", line)).strip()


def _replace(path, text):
    """Atomic: a reader sees the old file or the new one, also when the power goes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".", suffix=".part", delete=False, encoding="utf-8") as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


class LocalFiles:
    """Week files on this Mac. FAIL is the caller's error class."""
    kind = "local"

    def __init__(self, fail):
        self.fail = fail

    def _folder(self, folder):
        if not folder or folder.startswith(".") or "/" in folder:
            raise self.fail(f"not a folder name: {folder!r}")
        return root() / folder

    def _path(self, nid):
        folder, _, stem = nid[len(LOCAL):].rpartition("/")
        if not stem or stem.startswith("."):
            raise self.fail(f"not a local note id: {nid!r}")
        return self._folder(folder) / f"{stem}.html"

    def _good(self, path):
        """(file stat, body) of a whole week file, None when it is empty, cut short or not text."""
        try:
            st, body = os.stat(path), path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise self.fail(f"no such note: {path}")
        except UnicodeDecodeError:
            return None
        except OSError as e:
            raise self.fail(f"cannot read {path}: {e.strerror or e}")
        whole = _text(body.split("\n", 1)[0]) and body.rstrip().endswith("</div>") and body.count("<table") == body.count("</table>")
        return (st, body) if whole else None

    def _copy(self, path):
        return tool_dir() / "last-good" / path.parent.name / path.name

    def _read(self, path):
        """(stamp, body); a damaged file is set aside and the last good copy put back, never read as an empty week."""
        got = self._good(path)
        if got is None:
            with self._mending():
                got = self._good(path)
                if got is None:
                    copy = self._copy(path)
                    kept = self._good(copy) if copy.exists() else None
                    if kept is None:
                        raise self.fail(f"the week file {path} is damaged and has no copy; older bodies are in {tool_dir() / 'backups'}")
                    os.replace(path, path.with_name(f"{path.stem}.damaged-{time.strftime('%Y%m%d-%H%M%S')}"))
                    _replace(path, kept[1])
                    got = self._good(path)
        st, body = got
        return f"{st.st_mtime_ns}-{st.st_size}", body.rstrip("\n")

    @contextlib.contextmanager
    def _mending(self):
        tool_dir().mkdir(parents=True, exist_ok=True)
        with open(tool_dir() / "mend.lock", "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            yield

    def notes(self, folder):
        files = sorted(self._folder(folder).glob("[!.]*.html"))
        return [(_text(self._read(p)[1].split("\n", 1)[0]), f"{LOCAL}{folder}/{p.stem}") for p in files]

    def ensure(self, folder):
        self._folder(folder).mkdir(parents=True, exist_ok=True)
        return ", ".join(name for name, _ in self.notes(folder))

    def create(self, folder, body):
        """A new file named after the week's Monday; one that exists is never replaced."""
        title = _text(body.split("\n", 1)[0])
        week = WEEK_RE.search(title)
        path = self._folder(folder) / f"{week.group(1) if week else hashlib.sha1(title.encode()).hexdigest()[:12]}.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f".{path.stem}-{os.getpid()}-{time.monotonic_ns()}.part")
        try:
            _replace(part, body.rstrip("\n") + "\n")
            os.link(part, path)
            _replace(self._copy(path), body.rstrip("\n") + "\n")
        except FileExistsError:
            raise self.fail(f"note already exists: {path}")
        except OSError as e:
            raise self.fail(f"cannot write {path}: {e.strerror or e}")
        finally:
            part.unlink(missing_ok=True)

    def resolve(self, folder, name):
        hits = [nid for title, nid in self.notes(folder) if title == name]
        if len(hits) != 1:
            raise self.fail(f"{len(hits)} notes named {name!r} in {folder}")
        return hits[0]

    def live(self, nid):
        return self._read(self._path(nid))

    def put(self, nid, stamp, path):
        """Write the file at PATH into the note unless it changed since STAMP ("" = whatever it holds now)."""
        mine, body = self._path(nid), Path(path).read_text(encoding="utf-8").rstrip("\n") + "\n"
        if stamp and self._read(mine)[0] != stamp:
            return "STALE"
        try:
            _replace(mine, body)
            _replace(self._copy(mine), body)
        except OSError as e:
            raise self.fail(f"cannot write {mine}: {e.strerror or e}")
        return "OK"

    def body(self, nid):
        return self.live(nid)[1]

    def plain(self, nid):
        return "\n".join(_text(x) for x in re.sub(r"</div>\s*<div", "</div>\n<div", self.body(nid)).split("\n"))

    def stamp(self, nid):
        return self.live(nid)[0]


def is_local(nid) -> bool:
    return str(nid).startswith(LOCAL)


def pick(nid, run, fail):
    """The store a note id belongs to."""
    return LocalFiles(fail) if is_local(nid) else AppleNotes(run)


def chosen(run, fail):
    """The store the user chose for the Timeline. An unreadable choice is an error, never a silent other store."""
    try:
        return LocalFiles(fail) if timeline_conf.store() == "local" else AppleNotes(run)
    except ValueError as e:
        raise fail(str(e))


def prune(nid_key):
    """Keep the newest KEEP_BACKUPS bodies of one local week: the log is written many times a day."""
    for old in sorted((tool_dir() / "backups").glob(f"{nid_key}-*.html"))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)


def mark() -> str:
    """Changes on every write of any week, without asking the Notes app: one stat of its database (a create or set body
 moves it before osascript returns, iCloud's too; reads never do, measured 2026-12-16), or of each local week file.
 '' when it cannot be read (no Full Disk Access): the caller asks the store as before."""
    try:
        if timeline_conf.store() == "local":
            seen = [p.stat() for p in sorted(root().glob("*/*.html"))]
            return f"local:{len(seen)}:{max((s.st_mtime_ns for s in seen), default=0)}:{sum(s.st_size for s in seen)}"
        return "/".join(f"{s.st_mtime_ns}:{s.st_size}" for s in (os.stat(f"{STORE}-wal"), os.stat(STORE)))
    except (OSError, ValueError):
        return ""
