# SPDX-License-Identifier: MIT
"""Terminal bridge for dispatch jobs: the agent runs in the real Claude Code terminal UI, and what that terminal
prints is kept byte for byte.

A job used to run `claude -p --output-format stream-json`, which has no terminal at all, so the web page could only
redraw an imitation of one from the JSON events. Now the worker starts the interactive `claude` inside a
pseudo-terminal (COLS x ROWS) and writes two things at once:

1. terminal: every byte the PTY prints goes to state/dispatch/<job>.tty unchanged (ANSI colours, cursor moves,
 spinners); the web page plays the file in a terminal emulator (xterm.js), so it shows exactly what a terminal
 window running that session shows. Nothing in between parses or rewrites it. The only bytes added are size marks
 (xterm's own "resize to rows x cols", CSI 8; rows; cols t) where the recording starts and at each resize, so a
 replay switches grid at the very byte the PTY did: bytes printed at one width are never parsed at another.
2. record: the session transcript Claude Code saves (~/.claude/projects/<cwd>/<session>.jsonl) is tailed and its
 main-agent user / assistant lines are written to stdout (= <job>.log) in the stream-json shape, with an init line
 first and a result line at the end, so the job record, progress, reports and saved traces keep their input.

Hooks (`dispatch.py _turn`) append a line to <job>.turns when the prompt is submitted (UserPromptSubmit, with the
transcript path Claude Code really uses) and each time the main agent ends a turn (Stop); that is how the worker
knows a turn is over (the TUI itself never exits). Follow-ups still pending then are typed into the same
terminal as the next message (bracketed paste + Enter), like the user typing them himself.
Python 3.9 compatible.
"""
from __future__ import annotations

import codecs
import contextlib
import fcntl
import functools
import json
import os
import pty
import re
import select
import struct
import sys
import termios
import time
import unicodedata
from pathlib import Path

sys.path[:0] = [p for p in (str(Path(__file__).resolve().parents[1]),) if p not in sys.path]
import ai  # noqa: E402
import approval  # noqa: E402
import jobfiles  # noqa: E402 (an ended job's recording may sit gzipped in the archive)

COLS, ROWS = 160, 48        # a new job's PTY until a computer's page has shown its box size (start_size)
LAST_SIZE = "winsize.last"  # in the dispatch state folder: the box a computer's page last asked for
MIN_COLS, MAX_COLS, MIN_ROWS, MAX_ROWS = 40, 320, 16, 120   # bounds of a size the web page may ask for
STARTUP_SEC = float(os.environ.get("DISPATCH_TTY_STARTUP") or 90)   # no transcript line by then (a dialog the TUI is waiting on, a crash) -> fall back to -p
READ_CHUNK = 65536
MARK_RE = re.compile(rb"\x1b\[8;(\d+);(\d+)t")   # a size mark in a recording: rows, cols
FRAME = b"\x1b[?25l"        # Claude Code hides the cursor at the start of every redraw
FRAME_END = b"\x1b[?25h"
FRAME_BYTES = 4096          # a redraw longer than this is never a status line
FRAME_MAX = 60              # printable cells above this are real output, never a status line redraw
TOKEN_RE = re.compile(rb"\x1b\[([0-9;?]*)([ -/]*[@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|[\x00-\x1f]")


def size_mark(cols, rows) -> bytes:
    """The size mark written into a recording when the PTY takes COLS x ROWS (the web page resizes its grid on it)."""
    return b"\x1b[8;%d;%dt" % (rows, cols)


SGR_RE = re.compile(rb"\x1b\[[0-9;]*m")


# Spinner redraws repeat but for their colours, so the colourless bytes are worked out once (3-5 times faster).
@functools.lru_cache(maxsize=8192)
def _frame_key(seg: bytes):
    """(cells a redraw touches, column it parks the cursor in) when SEG is a small redraw that leaves the cursor on its
 row, else None. Colours are left out: two redraws with one key overwrite exactly the same cells."""
    row, col, abs_col, cells, shape, at = 0, 0, False, 0, [], 0

    def text(raw):
        nonlocal col, cells
        for ch in raw.decode("utf-8", "replace"):
            w = 0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1
            col += w
            cells += w
            shape.append("w" if w == 2 else "n" if w else "c")

    for m in TOKEN_RE.finditer(seg):
        text(seg[at:m.start()])
        at, tok, final = m.end(), m.group(0), m.group(2)
        if tok == b"\r":
            col, abs_col = 0, True
        elif tok == b"\n":
            row += 1
        elif final is None or final == b"m" or tok == FRAME_END:   # a title, a bell, a colour, the cursor shown again
            continue
        else:
            n = int(m.group(1) or 1) if m.group(1).isdigit() else None
            if final in b"ABCD" and n is not None:
                row += {b"A": -n, b"B": n}.get(final, 0)
                col += {b"C": n, b"D": -n}.get(final, 0)
            elif final == b"G" and n is not None:
                col, abs_col = n - 1, True
            elif final != b"K":
                return None
        shape.append(tok.decode("latin-1") if final != b"m" else "")
    text(seg[at:])
    if row or cells > FRAME_MAX or FRAME_END not in seg or (not abs_col and col):
        return None
    return "".join(shape), col if abs_col else None


def compact(data: bytes):
    """(DATA without its spinner redraws, bytes of DATA consumed). Over 90% of a recording rewrites one status line in
 place: within a run of such redraws only the last one of each shape stays, so every cell ends with the value it
 has in DATA and the final screen is identical; only a redraw that overflowed the PTY (it scrolled garbled lines
 into the scrollback) can leave a difference there. The last redraw may be incomplete, so it is left to DATA."""
    parts = data.split(FRAME)
    if len(parts) < 3:
        return data[:0], 0
    last = len(data) - len(parts[-1]) - len(FRAME)
    out, run, park = [parts[0]], {}, None

    def flush():
        nonlocal run, park
        out.extend(FRAME + s for _, s in sorted(run.values(), key=lambda v: v[0]))
        run, park = {}, None

    for i, seg in enumerate(parts[1:-1]):
        key = _frame_key(SGR_RE.sub(b"", seg)) if len(seg) < FRAME_BYTES and FRAME_END in seg else None
        if key and key[1] is not None and park not in (None, key[1]):
            flush()
        if key is None:
            flush()
            out.append(FRAME + seg)
            continue
        park = key[1] if key[1] is not None else park
        run[key[0]] = (i, seg)
    flush()
    return b"".join(out), last


class Screen:
    """The rows a terminal program has drawn, cell by cell. Claude Code redraws only the cells that change, so a word on
 screen may never have been printed whole. HEIGHT: the
 window's rows. The cursor stops at its edges and a line feed on the last row scrolls; without it, what is redrawn
 below a long history lands on the wrong rows."""
    SEQ = re.compile(r"\x1b\[([0-9;?<>=]*)[ -/]*([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\\\)|\x1b[^\[\]]|([\r\n\b])|([^\x00-\x1f\x7f])")
    OPEN = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*|\][^\x07\x1b]*\x1b?)?$")

    def __init__(self, height=0):
        self.cells, self.r, self.c, self.left = {}, 0, 0, ""
        self.height, self.top = height or 1 << 30, 0        # TOP: the row now first in the window
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode

    def feed(self, chunk: bytes):
        text = self.left + self.decode(chunk)
        cut = self.OPEN.search(text)
        self.left = text[cut.start():] if cut else ""
        for m in self.SEQ.finditer(text[:cut.start()] if cut else text):
            arg, kind, ctl, ch = m.groups()
            if kind:
                n = [int(x) if x.isdigit() else 0 for x in arg.split(";")]
                self.move(kind, max(1, n[0]), n)
            elif ctl:
                self.top += ctl == "\n" and self.r == self.top + self.height - 1
                self.r, self.c = self.r + (ctl == "\n"), 0 if ctl == "\r" else max(0, self.c - (ctl == "\b"))
            elif ch:
                self.cells.setdefault(self.r, {})[self.c] = ch
                self.c += 2 if unicodedata.east_asian_width(ch) in "WF" else 1

    def move(self, kind, n, args):
        if kind in "AB":
            self.r = max(self.top, min(self.top + self.height - 1, self.r + (n if kind == "B" else -n)))
        elif kind in "CDG":
            self.c = n - 1 if kind == "G" else max(0, self.c + (n if kind == "C" else -n))
        elif kind in "Hf":
            self.r, self.c = self.top + n - 1, max(1, args[1]) - 1 if len(args) > 1 else 0
        elif kind == "t" and args[0] == 8 and len(args) > 1:    # size_mark
            self.resize(args[1])
        elif kind == "J" and args[0] >= 2:
            self.cells = {}
        elif kind in "JK":                 # 0 = from the cursor on, 1 = up to it, 2 = the whole row
            row = self.cells.get(self.r, {})
            self.cells[self.r] = {} if args[0] == 2 else {c: x for c, x in row.items() if (c < self.c) == (args[0] == 0)}
            if kind == "J" and args[0] == 0:
                self.cells = {r: x for r, x in self.cells.items() if r <= self.r}

    def resize(self, height):
        self.height = height
        self.top = max(self.top, self.r - height + 1)

    def rows(self, last=40) -> list:
        """The last rows drawn, top to bottom, without any space in them."""
        return ["".join(x for _, x in sorted(row.items())).replace(" ", "") for _, row in sorted(self.cells.items())][-last:]


SIZES: dict = {}            # recording -> (byte looked through up to, where its last mark there ends, the grid): opening it again reads only what was added


def size_at(path: Path, off: int):
    """(cols, rows) of the last size mark before byte OFF of a recording, or None (a recording made before marks)."""
    done, end, grid = SIZES.get(str(path), (0, 0, None))
    if end <= off <= done:
        return grid                 # no mark between the remembered one and DONE: an earlier place has the same answer
    known = off > done
    try:
        with jobfiles.open(path) as f:
            hit = last_mark(f, max(0, done - 16) if known else 0, off)
    except OSError:
        return None
    if not known:
        return hit and hit[1]
    end, grid = hit or (end, grid)
    SIZES.pop(str(path), None)
    SIZES[str(path)] = (off, end, grid)
    for old in list(SIZES)[:-64]:
        SIZES.pop(old, None)
    return grid


def last_mark(f, start: int, end: int):
    """(where it ends, its grid) of the last size mark between two bytes of an open recording, from its end back, or None."""
    tail = b""
    while end > start:
        at = max(start, end - (1 << 20))
        f.seek(at)
        buf = f.read(end - at) + tail[:16]
        hit = buf.rfind(b"\x1b[8;")      # far faster than the pattern over 50 MB without a mark
        while hit >= 0:
            if m := MARK_RE.match(buf, hit):
                return at + m.end(), (int(m.group(2)), int(m.group(1)))
            hit = buf.rfind(b"\x1b[8;", 0, hit)
        end, tail = at, buf
    return None


def enabled() -> bool:
    """On unless DISPATCH_TTY=0; tests that run a fake stream-json claude (DISPATCH_CLAUDE_BIN) get the -p path."""
    v = os.environ.get("DISPATCH_TTY")
    if v is not None:
        return v not in ("", "0", "false", "no")
    return not os.environ.get("DISPATCH_CLAUDE_BIN")


def clean_env(env: dict, size=(COLS, ROWS)) -> dict:
    """Drop the markers a parent Claude Code session leaves for its children: with them the TUI does not save the
 transcript ("inherited CLAUDE_CODE_CHILD_SESSION marker") and would talk to the parent's sockets."""
    out = {k: v for k, v in env.items() if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_"))}
    out.update(TERM="xterm-256color", COLORTERM="truecolor", COLUMNS=str(size[0]), LINES=str(size[1]),
               CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN="1")   # inline renderer: output scrolls, so the web page can scroll back
    return out


def wanted_size(path: Path, seen):
    """(cols, rows, mtime) the web page asked for in <job>.winsize, if it changed since SEEN (an mtime), else None."""
    try:
        mt = path.stat().st_mtime
        if mt == seen:
            return None
        d = json.loads(path.read_text())
        cols, rows = int(d["cols"]), int(d["rows"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return clamp(cols, rows) + (mt,)


def clamp(cols, rows):
    return max(MIN_COLS, min(MAX_COLS, cols)), max(MIN_ROWS, min(MAX_ROWS, rows))


def start_size(path: Path):
    """(cols, rows) a new job's PTY starts at: the box in PATH (LAST_SIZE), else COLS x ROWS. Claude Code never
 re-wraps what it already printed, so whatever runs before the page first opens the job keeps this width."""
    try:
        d = json.loads(path.read_text())
        return clamp(int(d["cols"]), int(d["rows"]))
    except (OSError, ValueError, KeyError, TypeError):
        return COLS, ROWS


def transcript_path(cwd, session) -> Path:
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return base / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd)) / f"{session}.jsonl"


def config_path() -> Path:
    """Claude Code's global config (folder trust lives there): $CLAUDE_CONFIG_DIR/.claude.json, else ~/.claude.json."""
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(d) / ".claude.json" if d else Path.home() / ".claude.json"


def trust(cwd) -> bool:
    """Mark CWD as trusted the way accepting Claude Code's "Do you trust this folder?" dialog does, before the TUI
 starts there. -p never asks, but the interactive TUI waits on that dialog in a folder never opened before, so the
 job sat on it until STARTUP_SEC and fell back to -p: no terminal on the web page. Only the project's own entry is
 added, read and written back in one atomic replace (a no-op once trusted). True once trusted."""
    path, key = config_path(), str(Path(cwd).resolve())
    try:
        d = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return False            # unreadable config: leave it to Claude Code (the -p fallback still runs the job)
    if not isinstance(d, dict) or ((d.get("projects") or {}).get(key) or {}).get("hasTrustDialogAccepted"):
        return isinstance(d, dict)
    d.setdefault("projects", {}).setdefault(key, {})["hasTrustDialogAccepted"] = True
    tmp = path.with_name(f"{path.name}.tenthlegion-{os.getpid()}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return False
    return True


class Pty:
    """One interactive claude in a pseudo-terminal; every byte it prints is appended to OUT as is."""

    def __init__(self, argv, cwd, env, out: Path, size=(COLS, ROWS)):
        self.out = open(out, "ab")
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd, self.closed, self.recording = pid, fd, False, True
        self.fresh = bytearray()            # printed since the last take_fresh, for approval.screen
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        self.out.write(size_mark(*size))    # a resumed job appends here: its first bytes follow their own grid
        self.out.flush()

    def pump(self, timeout=0.5) -> bool:
        """Copy whatever the terminal printed within TIMEOUT; False once it has closed."""
        if self.closed:
            return False
        end = time.time() + timeout
        while True:
            r, _, _ = select.select([self.fd], [], [], max(0.0, end - time.time()))
            if not r:
                return True
            try:
                b = os.read(self.fd, READ_CHUNK)
            except OSError:
                b = b""
            if not b:
                self.closed = True
                self.out.flush()
                return False
            if self.recording:
                self.out.write(ai.store.hide(b))
                self.out.flush()
            self.fresh += b
            del self.fresh[:-65536]
            if time.time() >= end:
                return True

    def resize(self, cols, rows):
        """Give the terminal a new size; the kernel sends SIGWINCH and Claude Code redraws at that width. What it
 printed at the old width is copied first, then the size mark, so the recording splits where the PTY did."""
        for _ in range(64):
            if self.closed or not select.select([self.fd], [], [], 0)[0] or not self.pump(0):
                break
        if self.recording:
            self.out.write(size_mark(cols, rows))
            self.out.flush()
        with contextlib.suppress(OSError):            # closed since: the loop sees it at its next pump
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def stop_recording(self):
        """End the recording at the job's end, before the TUI is stopped: its exit leaves the alternate screen and
 would blank the last frame, which is what a terminal showed when the job finished."""
        self.recording = False
        self.out.flush()

    def take_fresh(self) -> bytes:
        out, self.fresh = bytes(self.fresh), bytearray()
        return out

    def send(self, data: bytes) -> bool:
        """Write DATA piece by piece, reading what the terminal prints meanwhile; False once it has closed, never an
 exception (5e67: OSError 5 on a session the governor had just ended took the worker down)."""
        while data:
            if self.closed or not self.alive():
                return False
            try:
                if select.select([], [self.fd], [], 0.5)[1]:
                    os.set_blocking(self.fd, False)      # a frozen reader takes only part of a long message
                    try:
                        data = data[os.write(self.fd, data[:512]):]
                    finally:
                        os.set_blocking(self.fd, True)
            except BlockingIOError:
                time.sleep(0.05)
            except OSError:
                self.pump(0)                             # its last words are still there to be read
                self.closed = True
                return False
            if select.select([self.fd], [], [], 0)[0]:
                self.pump(0)
        return True

    def press(self, keys: bytes) -> bool:
        """Send raw KEYS (an answer to a dialog: Enter, Esc), as a person pressing them; False on a closed terminal."""
        return self.send(keys)

    def type(self, text) -> bool:
        """Send TEXT as one pasted message and submit it, as when someone pastes into the prompt and presses Enter.
 False when the terminal closed before all of it was in."""
        if not self.send(b"\x1b[200~" + text.encode("utf-8") + b"\x1b[201~"):
            return False
        time.sleep(0.5)
        return self.send(b"\r")

    def quit(self, wait=8.0) -> bool:
        """Leave Claude Code the way a person does (Ctrl-C twice; a third if the first only interrupted a turn), so it
 exits cleanly. A killed TUI is counted as a failed fullscreen start, and two of those turn fullscreen off for
 every terminal on this machine (~/.claude.json fullscreenAutoDisabled). True once it has exited."""
        end = time.time() + wait
        for _ in range(3):
            if not self.alive():
                return True
            try:
                os.write(self.fd, b"\x03")
            except OSError:
                break
            self.pump(0.4)
        while time.time() < end:
            if not self.alive():
                return True
            self.pump(0.2)
        return not self.alive()

    def alive(self) -> bool:
        try:
            return os.waitpid(self.pid, os.WNOHANG) == (0, 0)
        except ChildProcessError:
            return False

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.out.close()


NOTICE = re.compile(r"\s*<task-notification>.*?<tool-use-id>([\w-]+)</tool-use-id>.*?<status>(\w+)</status>", re.S)


def notification(text, helpers):
    """Claude Code's word that a background helper stopped, as the event its -p stream uses; None for anything else."""
    m = NOTICE.match(text) if isinstance(text, str) else None
    if not m or m.group(1) not in helpers:
        return None
    part = lambda tag: (re.search(rf"<{tag}>(.*)</{tag}>", text, re.S) or [None, ""])[1].strip()     # noqa: E731
    count, took = (re.fullmatch(r"\d+", part(tag)) for tag in ("tool_uses", "duration_ms"))
    result = {"content": [{"type": "text", "text": part("result")}], "totalToolUseCount": int(count[0]) if count else 0,
              **({"totalDurationMs": int(took[0])} if took else {})}
    return {"type": "system", "subtype": "task_notification", "tool_use_id": m.group(1), "status": m.group(2),
            "summary": part("summary"), "result": result}


class Transcript:
    """Tails the session transcript from OFFSET; yields its user / assistant lines as stream-json events, and those of the
 parallel helpers it started, which Claude Code writes to files of their own (<session>/subagents/agent-*.jsonl, the
 Agent call named in agent-*.meta.json): those carry that call's id as their parent."""

    def __init__(self, path: Path, session):
        self.path, self.session = Path(path), session
        self.off = self.path.stat().st_size if self.path.exists() else 0    # a resumed session: only what is new
        self.seen, self.since = False, ""
        self.agents, self.helpers = set(), {}       # Agent calls seen; helper file -> [the call it answers, bytes read]

    def follow(self, path, since=""):
        """Claude Code named another file than the guessed one: read that from its start instead. SINCE (UTC, as the
 transcript writes it): a copy of another session, of which only what is newer counts."""
        if path and Path(path) != self.path:
            self.path, self.off, self.since = Path(path), 0, since

    @staticmethod
    def _grown(path, off, want=None) -> tuple:
        """The whole JSON lines PATH gained after OFF (only those holding WANT are parsed), and where they end."""
        try:
            with open(path, "rb") as f:
                f.seek(off)
                chunk = f.read()
        except OSError:
            return [], off
        end, out = chunk.rfind(b"\n") + 1, []
        for line in chunk[:end].splitlines():
            try:
                d = json.loads(ai.store.hide(line)) if want is None or want in line else None
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append(d)
        return out, off + end

    def _event(self, d, parent=None) -> dict:
        body = (d.get("message") or {}).get("content")
        if d["type"] == "assistant" and isinstance(body, list):
            self.agents.update(b.get("id") for b in body if isinstance(b, dict) and b.get("type") == "tool_use"
                               and b.get("name") in ("Agent", "Task"))
        return {"type": d["type"], "message": d.get("message") or {}, "session_id": self.session,
                "parent_tool_use_id": parent, "tool_use_result": d.get("toolUseResult"), "uuid": d.get("uuid"),
                **({"is_error": True} if d.get("isApiErrorMessage") else {})}

    def _helped(self) -> list:
        """What the helpers of this run's own Agent calls did since the last look, as (time, event)."""
        out = []
        try:
            files = sorted((self.path.parent / self.path.stem / "subagents").glob("agent-*.meta.json")) if self.agents else []
        except OSError:
            files = []
        for meta in files:
            if meta not in self.helpers:
                try:
                    self.helpers[meta] = [json.loads(meta.read_text(encoding="utf-8")).get("toolUseId"), 0]
                except (OSError, ValueError, AttributeError):
                    continue            # still being written: read at the next look
            own = self.helpers[meta]
            if own[0] not in self.agents:
                continue
            rows, own[1] = self._grown(meta.with_name(meta.name[:-len(".meta.json")] + ".jsonl"), own[1], b'"isSidechain":true')
            out += [(str(d.get("timestamp") or ""), self._event(d, own[0])) for d in rows
                    if d.get("type") in ("user", "assistant") and isinstance((d.get("message") or {}).get("content"), list)]
        return out

    def events(self) -> list:
        rows, self.off = self._grown(self.path, self.off)
        out, at = [], ""
        for d in rows:
            if d.get("isSidechain") or (self.since and str(d.get("timestamp") or "") < self.since):
                continue
            at = str(d.get("timestamp") or "") or at
            if d.get("type") in ("user", "assistant"):
                self.seen = True
                out.append((at, self._event(d)))
            elif d.get("type") == "queue-operation" and d.get("operation") == "enqueue":
                told = notification(d.get("content"), self.agents)
                if told:
                    out.append((at, {**told, "session_id": self.session, "parent_tool_use_id": None}))
        helped = self._helped()
        return [ev for _, ev in (sorted(out + helped, key=lambda x: x[0]) if helped else out)]


def _hook_lines(path: Path) -> list:
    try:
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def turns(path: Path) -> int:
    """How many turns the main agent has ended (Stop hook lines)."""
    return sum(1 for x in _hook_lines(path) if x.get("event") == "Stop")


def ended_at(path: Path):
    """When the main agent last ended a turn (epoch seconds), or None."""
    return next((x.get("at") for x in reversed(_hook_lines(path)) if x.get("event") == "Stop"), None)


def hooked_transcript(path: Path):
    """The transcript path Claude Code itself reported to the last hook, if any (it overrides our guess)."""
    return next((x["transcript"] for x in reversed(_hook_lines(path)) if x.get("transcript")), None)


def record_hook(path: Path, payload):
    """Hook body for UserPromptSubmit (the prompt reached the agent), Stop (main agent ended a turn; subagents
 fire SubagentStop, which is not registered) and Notification / PermissionRequest (a permission dialog, approval.py)."""
    payload = payload or {}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.time(), "event": payload.get("hook_event_name"),
                            "transcript": payload.get("transcript_path"), **approval.hook_line(payload)}, ensure_ascii=False) + "\n")
