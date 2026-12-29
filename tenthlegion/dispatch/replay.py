# SPDX-License-Identifier: MIT
"""A job's run drawn as terminal output from its stream log, for a round that has no recording of its own.

Every job's sheet is one terminal. A
round that ran the `-p` way (the fallback when the terminal never came up, DISPATCH_TTY=0) wrote only <job>.log, so its
steps are printed here the way Claude Code prints them: ⏺ text, ⏺ Tool(argument), ⎿ outcome, a diff in its colours. The
page cannot tell the two apart: web/jobs.py serves these bytes where a recording would be.

screen(job id, log path) -> bytes. Drawn line by line from the log, so the bytes only ever grow and an offset into them
stays valid, also after a restart; what was drawn is kept in memory for the last KEEP jobs. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402
from core.stream import StreamMapper  # noqa: E402
import jobfiles  # noqa: E402 (an ended job's log may sit gzipped in the archive)

GRID = {"cols": 120, "rows": 36, "resizable": False, "marks": False, "replay": True}     # a record's `tty` for such a round
KEEP, READ = 6, 8 << 20
LINE_MAX = 600_000          # a longer log line is a picture or a file read whole: only said, never parsed
DIFF_LINES, TEXT_MAX, SUB = 24, 6000, "  "
DIM, OFF, BOLD, GREEN, RED, WHITE = "\x1b[38;5;246m", "\x1b[0m", "\x1b[1m", "\x1b[32m", "\x1b[31m", "\x1b[97m"
UNNAMED = ("codex", "general-purpose", "Task")     # kinds of helper that say nothing: Claude Code prints Agent(...)
BOX = ("\u2610", "\u2612")
_drawn, _lock = {}, threading.Lock()


class _Job:
    def __init__(self):
        self.off, self.out, self.mapper, self.sub = 0, bytearray(), StreamMapper(role="dispatch"), {}
        self.helpers, self.last = {}, None        # helper step -> its heading; the step drawn last
        self.say(DIM + i18n.t("server.replay.head") + OFF)

    def say(self, text):
        self.out += (text.replace("\r", "").replace("\n", "\r\n") + "\r\n").encode("utf-8", "replace")

    def draw(self, line):
        if len(line) > LINE_MAX:
            return self.say(f"  {DIM}\u23bf  " + i18n.t("server.replay.big", kb=len(line) // 1024) + OFF)
        try:
            data = json.loads(line)
        except ValueError:
            return
        if isinstance(data, dict):
            if data.get("type") == "terminal_output":
                for row in clean(data.get("text") or "").splitlines():
                    self.say("    " + row)
                return
            for ev in self.mapper.map(data):
                self.event(ev)

    def event(self, ev):
        kind, inner = ev["type"], ev.get("parent") or self.sub.get(ev.get("id"))
        pad = SUB * 2 if inner else ""
        if inner and kind == "tool":
            self.sub[ev["id"]] = inner
        if kind in ("step", "step_close") and ev.get("kind") == "text" and ev["text"]:
            text = clean(ev["text"])[:TEXT_MAX].replace("\n", "\n" + pad + "  ")
            self.say(f"\n{pad}{WHITE}\u23fa{OFF} {text}")
            self.last = None
        elif kind in ("step", "step_close") and ev.get("kind") == "thinking" and ev["text"]:
            text = clean(ev["text"])[:TEXT_MAX].replace("\n", "\n" + pad + "  ")
            self.say(f"\n{pad}{DIM}\u2234 {text}{OFF}")
            self.last = None
        elif kind == "tool":
            arg = f"({clean(ev['arg'])})" if ev.get("arg") else ""
            label = "Agent" if ev.get("agent") and ev["label"] in UNNAMED else clean(ev["label"])
            head, self.last = f"{BOLD}{label}{OFF}{arg}", ev.get("id")
            if ev.get("agent"):
                self.helpers[ev["id"]] = head
            self.say(f"\n{pad}{GREEN}\u23fa{OFF} {head}")
            if ev.get("task"):
                self.say(f"{pad}  {DIM}{clean(' '.join(ev['task'].split()))}{OFF}")
            for state, text in ev.get("todos") or []:
                self.say(f"{pad}  {DIM if state == 'completed' else ''}{BOX[state == 'completed']} {clean(text)}{OFF}")
        elif kind == "tool_done":
            shown = [clean(x) for x in (ev.get("pre") or ev.get("out") or "").splitlines()]
            colour = RED if ev.get("error") else DIM if ev.get("pre") else ""
            if shown and ev.get("id") in self.helpers and ev["id"] != self.last:
                # Helpers run beside other steps: their outcome names them, or it would read as the last step's.
                self.say(f"\n{pad}{RED if ev.get('error') else GREEN}\u23fa{OFF} {self.helpers[ev['id']]} {DIM}{i18n.t('server.replay.helper_done')}{OFF}")
                self.last = ev["id"]
            for i, x in enumerate(shown):
                self.say(f"{pad}  {DIM}{chr(0x23bf) if not i else ' '}{OFF}  {colour}{x}{OFF}")
            self.diff(ev.get("diff"), pad)

    def diff(self, d, pad):
        rows = [(tag, text) for h in (d or {}).get("hunks") or [] for tag, text in h["lines"]]
        for tag, text in rows[:DIFF_LINES]:
            self.say(f"{pad}     {GREEN if tag == '+' else RED if tag == '-' else DIM}{tag} {clean(text)}{OFF}")
        if len(rows) > DIFF_LINES:
            self.say(f"{pad}     {DIM}\u2026 +{len(rows) - DIFF_LINES}{OFF}")


def ending(result, drawn=b"") -> bytes:
    """A finished round's RESULT when what was DRAWN does not say it already (stopped, failed, nothing logged)."""
    text = clean(result or "").strip()
    if not text or "".join(text.split())[:60] in "".join(drawn[-40000:].decode("utf-8", "replace").split()):
        return b""
    return ("\r\n" + WHITE + "\u23fa" + OFF + " " + text[:TEXT_MAX].replace("\n", "\r\n  ") + "\r\n").encode("utf-8", "replace")


def clean(text) -> str:
    """TEXT without control characters: what an agent read or wrote never drives the page's terminal."""
    return "".join(c for c in str(text).replace("\t", "    ") if c == "\n" or c >= " " and not "\x7f" <= c <= "\x9f")


def screen(job_id, path):
    """Everything drawn of PATH so far, or None when there is no log."""
    with _lock:
        job = _drawn.pop(job_id, None) or _Job()
        try:
            with jobfiles.open(path) as fh:
                size = fh.seek(0, 2)
                if size < job.off:              # another log under this name: drawn again from its start
                    job = _Job()
                fh.seek(job.off)
                left = b""
                while True:
                    chunk = fh.read(READ)
                    if not chunk:
                        break
                    lines = (left + chunk).split(b"\n")
                    left = lines.pop()
                    for line in lines:
                        job.draw(line)
                job.off = fh.tell() - len(left)
        except OSError:
            return None
        _drawn[job_id] = job
        while len(_drawn) > KEEP:
            del _drawn[next(iter(_drawn))]
        return bytes(job.out)
