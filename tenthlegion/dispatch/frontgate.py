#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Front gate: while the user works at the Mac, no dispatched agent takes the foreground.

Why: the user was starting focused work at the Mac while agents opened Chrome
instances (a course project's own subagent) and drove the chat app's UI (mcps testing sends); every earlier
fix was AI Legion pausing jobs by hand after the fact.

1. When the gate is closed (status):
 1. the Timeline's running (◐) row today is one of his own tasks, not an auto-recorded agent matter
, read in a child process, cached TIMELINE_TTL seconds; or
 2. he said so in chat:
 closed for QUIET_HOURS or until he frees it.
 3. `dispatch.py front open [--hours H]` also opens it over his ◐ row for H hours (default OPEN_HOURS; `front open --hours 0.1` still answered closed / timeline), until then or until he closes it by words.
2. What counts as taking the foreground (grabs): opening / driving a browser instance (agent-browser, computer use,
 Claude in Chrome tools; `auto_browser.sh start|place|...`), WeChat UI sends (wechat_send_*, wechat-send,
 wechat.sh), keyboard / mouse simulation (osascript activate / keystroke / click, cliclick, pyautogui, CGEvent),
 and `open` of an app / file / URL (`open -g` stays in the background and passes). AppleScript / JXA is read for what
 it does (script_grabs: -e lines, heredoc, pipe, script file, `bash -c`, python): open, make new window, reopen, set
 frontmost / index / visible... are grabs, queries (get, count, properties) are not.
3. How a job makes way (hook): every dispatched claude runs this file as a PreToolUse hook (inbox.hook_settings;
 subagents' calls included). A grabbing call while the gate is closed is not denied: the hook records a gate pause
 on the job (governor `paused` with gate=True, kind run, manual: room / overdue never release it, frozen time does
 not count toward the run cap or stall clocks) and waits; the governor freezes the tree and tells the chat once.
 When the gate opens the governor resumes it (hold_over) and the call goes ahead as it was. `dispatch.py resume
 JOB` lets it through at once. Exempt: a show-me job split off for him, a job marked
 `front` (he asked for that foreground action himself), and a job serving what he is doing now (serves).
4. Serving him now (serves;:
 a job sent to open the material the user's in-progress row was about was frozen by this gate): a job whose task or
 background names his current own ◐ row (every distinctive word of the row in the job's text), or any job he
 handed over in chat by the user or that was marked urgent (chat / router / `prio` / `--urgent`, or the urgent word in its
 `--new` reason; an urgent job was still frozen when only open / hand-over words
 counted). Such a job passes the gate, is marked urgent (governor: never held or frozen for room), and a gate pause
 it already carries ends at once (hook, `prio`, `front allow`); every other job is still gated as before. Standing
 rounds never count (fixed briefs, pausable); a pause AI Legion set by hand (`pause --front`) is lifted only by
 `resume` / `front allow`.
5. AI Legion itself is never gated (he once asked by voice for two PDFs to be sent to him over the chat app and
 the chat session's own wechat_send_file was refused by this gate for his own ◐ row): a caller with no DISPATCH_JOB
 but CHAT_ENV (the chat / voice session's claude and its MCP servers, core/claude.py ClaudeStream) acts on his
 own turn, so `check` reads open for it. Only dispatched agents are held.
6. mcps's machine-wide foreground lock can ask the same gate before it takes the lock:
 `frontgate.py check` exits 0 when the gate is open and 1 (JSON reason on stdout) when closed (open for a dispatched
 job the hook exempts, DISPATCH_JOB); Python callers use `frontgate.status["closed"]`. The state file is STATE/frontgate.json.
7. Closed by his words there is no exemption (an urgent job opened
 a Mail window beside his full-screen film; nearly every job he hands over is urgent, so the gate held nobody). Urgent,
 serves, front and OPEN_MARK count only against his ◐ row. The call is denied at once with the ways that open no
 window (hook), the job neither waits nor is frozen, and `open -g` / wincap.py count as grabs too. The one job that
 passes is the one he asked to open something in after he closed the gate (asked_since: his own message in the chat
 log, carried by the job or given to `front allow JOB --said`).
Any internal error lets the call through (never wedge an agent). Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
TZ = localtz.STORE
TIMELINE = HERE.parents[1] / "skills" / "timeline"
if str(TIMELINE) not in sys.path:
    sys.path.append(str(TIMELINE))
import notes_store  # noqa: E402 has any note been written since the last read
STATE = Path(os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch"))
QUIET_HOURS = float(os.environ.get("FRONT_QUIET_HOURS") or 4)
OPEN_HOURS = 1.0              # `front open` without --hours: how long it overrides his ◐ row
CHAT_ENV = "DISPATCH_FROM_CHAT"   # set for the chat session's claude only (core/claude.py, dispatch.CHAT_ENV)
TIMELINE_TTL = 60
TIMELINE_MAX = 600            # an unchanged Notes database is believed this long
POLL = float(os.environ.get("FRONT_POLL") or 5.0)   # seconds between a gated hook's re-checks (tests shorten it)
HOOK_TIMEOUT = 43200          # seconds the PreToolUse hook may wait for the gate (inbox.hook_settings)
OPEN_MARK = i18n.t("server.frontgate.open_mark")   # router OPEN_NOTE: a show-me job he is waiting for
GATE_SINCE = "2026-11-26T16:45:00"    # jobs started before this run without the hook: the governor freezes them instead
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*[A-Za-z0-9]|[\u4e00-\u9fff]{2,}")
FRONT_MCP = ("agent-browser", "wechat", "computer-use", "claude-in-chrome", "playwright")

QUIET_RE = re.compile(i18n.pattern("patterns.frontgate.quiet"))
OPEN_RE = re.compile(i18n.pattern("patterns.frontgate.open"))
TOOL_GRABS = (("mcp__agent-browser__", i18n.t("server.frontgate.browser_instance")), ("mcp__wechat__wechat_send_", i18n.t("server.frontgate.wechat_send")),
              ("mcp__computer-use__", i18n.t("server.frontgate.computer_use")), ("mcp__remote-devices__computer", i18n.t("server.frontgate.computer_use")),
              ("mcp__claude-in-chrome__", i18n.t("server.frontgate.chrome")), ("mcp__Claude_Browser__", i18n.t("server.frontgate.browser")),
              ("mcp__remote-devices__Claude_Browser__", i18n.t("server.frontgate.browser")))
BASH_GRABS = ((re.compile(r"auto_browser\.sh\b[^\n;&|]*\b(start|ensure-window|wait-and-ensure|place|show|front)\b"), i18n.t("server.frontgate.open_browser")),
              (re.compile(r"\bwechat-send\b|\bwechat\.sh\b[^\n;&|]*\b(open|send|type|shot|scroll|clear)\b"
                          r"|\bsender\.send_(text|file)\b"), i18n.t("server.frontgate.wechat_send")),
              (re.compile(r"\b(cliclick|pyautogui|CGEventPost|CGEventCreateKeyboardEvent|chrome_keys\.py)\b"), i18n.t("server.frontgate.keys")),
              (re.compile(r"(?:^|[;&|(]\s*|\n\s*|\bthen\s+|\bdo\s+)open\s+(?!for\s+access\b)(?!(?:[^\n;&|]*\s)?-g\b)(?=[-\"'~/$\w])", re.M), i18n.t("server.frontgate.open_app")))

# Closed by his words, a window that opens behind his own counts too (wincap.py launches an app that is not running).
BEHIND = re.compile(r"(?:^|[;&|(\n]\s*|\bthen\s+|\bdo\s+)open\s+-|\bwincap\.py\b")
ASK_OPEN = re.compile(i18n.pattern("patterns.frontgate.ask_open"), re.I)
NOT_ASK = re.compile(i18n.pattern("patterns.frontgate.not_ask"), re.I)

# AppleScript statements that open a window or take the front, at the start of a statement (or after to / then / else).
AT = r"(?:^|\b(?:to|then|else)\s+)\s*"
WINDOWS = r"(?:windows?|documents?|messages?|message viewers?|viewers?|tabs?|presentations?|workbooks?|terminals?)"
SCRIPT_GRABS = re.compile(
    AT + r"(?:activate|reopen|launch|run\s*$|open(?!\()(?!\s+for\s+access)|reveal|show|select|click|keystroke|key\s+(?:code|down)"
    r"|perform\s+action|do\s+script|display\s+(?:dialog|alert)|choose\s+(?:file|folder|from|application|color|url))\b"
    r"|\b(?:make\s+(?:a\s+)?new|create)\s+(?:\w+\s+){0,2}?" + WINDOWS + r"\b"
    r"|\bset\s+(?:the\s+|its\s+|my\s+|\(\s*)*(?:frontmost|index|visible|zoomed|bounds|position|selection|current\s+tab|active\s+tab\s+index"
    r"|selected\s+tab)\b[^\n]*?\bto\s+(?!false\b)|\bset\s+(?:the\s+|its\s+|my\s+|\(\s*)*(?:miniaturized|collapsed)\b[^\n]*?\bto\s+false\b"
    r"|\bset\s+(?:the\s+|its\s+|my\s+|\(\s*)*value\s+of\s+attribute\b", re.I | re.M)
JXA_GRABS = re.compile(r"\.(?:activate|reopen|launch|open|openLocation|show|reveal|select|click|keystroke|keyCode|doScript|displayDialog)\(|"
                       r"\.(?:frontmost|visible)\s*=\s*true|\.index\s*=[^=]|\.(?:Window|Document|OutgoingMessage|Tab)\(", re.I)
HEREDOC = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_]\w*)\2")
SHELLS = ("bash", "sh", "zsh", "source", ".", "python3", "python")
SCRATCH = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")    # where agents keep throwaway scripts
TALK = {"git", "grep", "egrep", "rg", "sed", "awk", "ls", "cat", "head", "tail", "gh", "mdfind"}    # only name a script


def now_iso() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


def _path() -> Path:
    return STATE / "frontgate.json"


def read() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(st):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def quiet(why="", hours=None, by="AI Legion", now=None) -> dict:
    """Close the gate on his words for HOURS (default QUIET_HOURS)."""
    now = time.time() if now is None else now
    st = read()
    st["quiet"] = {"since": now_iso(), "since_ts": now, "until_ts": now + 3600 * (QUIET_HOURS if hours is None else hours),
                   "why": why or i18n.t("server.frontgate.quiet_default"), "by": by}
    st["opened"] = None                              # his words close it again over an earlier `front open`
    _write(st)
    return st["quiet"]


def release(why="", by="AI Legion", hours=None, now=None) -> dict:
    """Free the gate his words closed; with HOURS it is also open over his ◐ row until then (`front open`)."""
    st = read()
    st["quiet"], st["opened"] = None, {"at": now_iso(), "why": why or i18n.t("server.frontgate.open_default"), "by": by}
    if hours is not None:
        st["opened"]["until_ts"] = (time.time() if now is None else now) + 3600 * hours
    _write(st)
    return st["opened"]


def note_words(text, now=None):
    """Chat hook: his message closes or frees the gate. Returns 'quiet' / 'open' / None."""
    t = re.sub(r"\s+", "", text or "")
    if QUIET_RE.search(t):
        quiet(i18n.t("server.frontgate.said", strftime=datetime.now(TZ).strftime('%H:%M'), strip=(text or '').strip()[:60]), by="chat", now=now)
        return "quiet"
    if OPEN_RE.search(t) and (read().get("quiet") or {}):
        release(i18n.t("server.frontgate.said", strftime=datetime.now(TZ).strftime('%H:%M'), strip=(text or '').strip()[:60]), by="chat")
        return "open"
    return None


def _timeline_own():
    """Names of today's running (◐) rows that are his own tasks (auto-recorded agent matters left out); None if unreadable."""
    code = ("import tl_service as t, tl_line as l\nfrom datetime import datetime\nnow = datetime.now(t.TZ)\n"
            "v = t.week_view(now.date(), now)\n"
            "print('\\n'.join(r['base'] for d in v['days'] if d['today'] for r in d['running'] if not l.AUTO_RE.search(r['name'])))")
    try:
        out = subprocess.run([os.environ.get("DISPATCH_PY") or "python3", "-c", code], cwd=str(TIMELINE),
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return [x.strip() for x in out.stdout.splitlines() if x.strip()] if out.returncode == 0 else None


def own_rows(now=None) -> list:
    """Read again after TIMELINE_TTL, but only if a note was written since, the day turned or TIMELINE_MAX passed."""
    now = time.time() if now is None else now
    st = read()
    tl = st.get("timeline") or {}
    if now - tl.get("at", 0) < TIMELINE_TTL:
        return tl.get("rows") or []
    mark, day = notes_store.mark(), str(datetime.fromtimestamp(now, localtz.zone()).date())
    if mark and [mark, day] == tl.get("mark") and 0 <= now - tl.get("read", 0) < TIMELINE_MAX:
        rows, at, seen = tl.get("rows") or [], tl["read"], tl["mark"]
    else:
        rows, at = _timeline_own(), now
        seen, rows = None if rows is None else [mark, day], rows or []
    st = read()
    st["timeline"] = {"at": now, "rows": rows, "read": at, "mark": seen}
    _write(st)
    return rows


def cached_rows() -> list:
    """His own ◐ rows as last read (no Notes call), for callers that must not block on the Timeline."""
    return (read().get("timeline") or {}).get("rows") or []


def status(now=None, rows=None) -> dict:
    """{closed, why, source}: source 'words' (his chat words), 'timeline' (his own ◐ row), 'open' (`front open`
 window over his ◐ row) or None."""
    now = time.time() if now is None else now
    st = read()
    q, o = st.get("quiet") or {}, st.get("opened") or {}
    if q and q.get("until_ts", 0) > now:
        until = datetime.fromtimestamp(q["until_ts"], TZ).strftime("%H:%M")
        return {"closed": True, "source": "words", "why": i18n.t("server.frontgate.quiet_until", why=q.get('why'), until=until)}
    if o.get("until_ts", 0) > now:
        until = datetime.fromtimestamp(o["until_ts"], TZ).strftime("%H:%M")
        return {"closed": False, "source": "open", "why": i18n.t("server.frontgate.open_until", until=until, why=o.get('why'))}
    rows = own_rows(now) if rows is None else rows
    if rows:
        return {"closed": True, "source": "timeline", "why": i18n.t("server.frontgate.busy_row", rows=rows[0])}
    return {"closed": False, "source": None, "why": i18n.t("server.frontgate.not_busy")}


def by_words(now=None) -> dict:
    """status when his words keep the gate closed, else {}; never reads the Timeline."""
    st = status(now, rows=[])
    return st if st["source"] == "words" else {}


def exam_now() -> dict:
    """status while he is in a test or an interview that nobody closed the gate for (his words or his Timeline row alone)."""
    try:
        from core import examtime
        exam = examtime.silence()
    except Exception:                                # noqa: BLE001 (never wedge a caller)
        exam = {}
    return {"closed": True, "source": "exam", "why": i18n.t("server.gov.exam_hold", why=exam.get("why") or "")} if exam else {}


def _heredocs(cmd):
    """(CMD with each heredoc replaced by a word HEREDOC<n>, its bodies)."""
    out, bodies, lines, i = [], [], cmd.split("\n"), 0
    while i < len(lines):
        line, ends = lines[i], []
        i += 1
        for m in HEREDOC.finditer(line):
            ends.append((m.group(3), bool(m.group(1))))
        line = HEREDOC.sub(lambda m: f" HEREDOC{len(bodies) + [e[0] for e in ends].index(m.group(3))} ", line)
        for word, tabs in ends:
            body = []
            while i < len(lines) and (lines[i].lstrip("\t") if tabs else lines[i]) != word:
                body.append(lines[i])
                i += 1
            i += 1
            bodies.append("\n".join(body))
        out.append(line)
    return "\n".join(out), bodies


def _script_file(path, cwd):
    """The text of a script file an osascript call names; None when it is not there (yet) or cannot be read."""
    p = Path(os.path.expandvars(path)).expanduser()
    try:
        data = (p if p.is_absolute() else Path(cwd or ".") / p).read_bytes()[:400000]
    except OSError:
        return None
    if data[:4] != b"Fasd":
        return data.decode("utf-8", "replace")
    try:                                             # a compiled script: decompiled as text, never run
        return subprocess.run(["osadecompile", str(p)], capture_output=True, text=True, timeout=10).stdout or None
    except (OSError, subprocess.SubprocessError):
        return None


def script_sources(cmd, cwd="", depth=0) -> list:
    """[(text, exact)] of every AppleScript / JXA text the shell command CMD runs. EXACT is False for a whole command
 handed back because the script in it could not be told apart (a pipe, a variable, python)."""
    if "osascript" not in cmd and not any(s in cmd for s in SCRATCH):
        return []
    flat, bodies = _heredocs(cmd.replace("\\\n", " "))
    lex = shlex.shlex(flat, posix=True, punctuation_chars=";|&()<>\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        words = list(lex)
    except ValueError:                               # unbalanced quotes: not plain shell
        return [(cmd, False)] if "osascript" in cmd else []
    segs = [[]]
    for w in words:
        if re.fullmatch(r"[;|&()<>\n]+", w) and "<" not in w and ">" not in w:
            segs.append([])
        else:
            segs[-1].append(w)
    out, written = [], {}                            # scripts this command writes itself, by file name
    for seg in segs:
        body = next((bodies[int(w[7:])] for w in seg if re.fullmatch(r"HEREDOC\d+", w) and int(w[7:]) < len(bodies)), None)
        if body is not None and any(">" in w for w in seg[:-1]):
            written[os.path.basename(seg[next(i for i, w in enumerate(seg) if ">" in w) + 1])] = body
    for seg in segs:
        while seg and "osascript" not in seg[0] and re.fullmatch(r"\w+=.*|do|then|else|\{|!|time|nohup|exec", seg[0], re.S):
            seg = seg[1:]
        ran = next((w for w in seg[1:] if not w.startswith("-")), "") if seg and os.path.basename(seg[0]) in SHELLS else (seg or [""])[0]
        if ran and depth < 3 and "osascript" not in ran:
            full = ran if os.path.isabs(ran) else os.path.join(cwd or ".", ran)
            body = written.get(os.path.basename(ran)) or (_script_file(full, cwd) if full.startswith(SCRATCH) else None)
            if body and "osascript" in body:         # a throwaway script run by a shell or python
                inner = script_sources(body, os.path.dirname(full), depth + 1)
                out += inner if any(exact for _, exact in inner) else [(body, False)]
        here = [bodies[int(w[7:])] for w in seg if re.fullmatch(r"HEREDOC\d+", w) and int(w[7:]) < len(bodies)]
        at = next((i for i, w in enumerate(seg) if os.path.basename(w) == "osascript"), None)
        if not seg or os.path.basename(seg[0]) in TALK:
            continue
        if at is None:
            for w in seg + here:
                if "osascript" in w:
                    inner = script_sources(w, cwd, depth + 1) if depth < 3 and w != cmd else []
                    out += inner if any(exact for _, exact in inner) else [(w, False)]
            continue
        lines, args, rest, i = [], [], seg[at + 1:], 0
        while i < len(rest):
            w = rest[i]
            if w in ("-e", "-l", "-s"):
                lines += rest[i + 1:i + 2] if w == "-e" else []
                i += 2
            elif re.fullmatch(r"[<>&]+", w):
                args += rest[i + 1:i + 2] if w == "<" else []
                i += 2
            else:
                if not re.fullmatch(r"-\w*|HEREDOC\d+|\d", w):
                    args.append(w)
                i += 1
        text = "\n".join(lines) if lines else here[0] if here else _script_file(args[0], cwd) if args else None
        whole = text is None or re.fullmatch(r"\s*(\$\w+|\$\{\w+\}|\$\(.*\)|`.*`)\s*", text, re.S)
        out.append((cmd, False) if whole else (text, True))
    return out


def script_grabs(cmd, cwd="") -> bool:
    """An osascript run by CMD opens a window, brings one to the front or drives the keyboard / mouse."""
    for text, exact in script_sources(cmd, cwd):
        for inner in re.findall(r'do shell script\s+"((?:[^"\\]|\\.)*)"', text):
            if grabs("Bash", {"command": inner.replace('\\"', '"')}):
                return True
        if re.search(r"\bApplication\(|\bObjC\b", text) and JXA_GRABS.search(text):
            return True
        text = re.sub(r"\u00ac[ \t]*\n", " ", text)
        if exact:                                    # words inside its strings and comments do nothing
            text = re.sub(r'"(?:[^"\\]|\\.)*"', '""', text)
            text = re.sub(r"\(\*.*?\*\)|(?:--|#)[^\n]*", " ", text, flags=re.S)
        else:                                        # each quoted piece may start a statement
            text = re.sub(r"['\"]", "\n", re.sub(r"\btell\s+app(?:lication)?\s+\\?['\"][^'\"\n]*['\"]", "tell it", text))
        if SCRIPT_GRABS.search(text):
            return True
    return False


def grabs(tool, inp, strict=False) -> str:
    """What foreground action this tool call is ('' when it does not take the foreground). STRICT (closed by his
 words): a window opened behind counts too."""
    tool = tool or ""
    for prefix, what in TOOL_GRABS:
        if tool.startswith(prefix):
            return what
    if tool == "Bash":
        cmd = (inp or {}).get("command") or ""
        for rx, what in BASH_GRABS:
            if rx.search(cmd):
                return what
        if script_grabs(cmd, (inp or {}).get("cwd") or ""):
            return i18n.t("server.frontgate.osascript")
        if strict and BEHIND.search(cmd):
            return i18n.t("server.frontgate.open_app")
    return ""


def _norm(text) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def names_row(row, text) -> bool:
    """TEXT names the Timeline row ROW: the whole name, or every distinctive word of it (course code, CJK phrase)."""
    t, base = _norm(text), re.sub(r"[\uff08(].*?[\uff09)]", "", row or "")
    words = WORD_RE.findall(base)
    if not _norm(base) or len(_norm(base)) < 2:
        return False
    return _norm(base) in t or (bool(words) and all(_norm(w) in t for w in words))


def serves(job, rows=None) -> str:
    """Why JOB serves what the user is doing now ('' when it does not): his own ◐ row named in its task or background,
 or work the user handed over in chat / marked urgent. Standing rounds never count."""
    if job.get("standing"):
        return ""
    if job.get("urgent") or any(w in ((job.get("decision") or {}).get("why") or "") for w in i18n.pattern("patterns.frontgate.urgent").split("|")):
        return i18n.t("server.frontgate.serves_said")
    text = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    for row in own_rows() if rows is None else rows:
        if names_row(row, text):
            return i18n.t("server.frontgate.serves_row", row=row)
    return ""


def said_open(clause) -> bool:
    """A clause of his asks to open / show something (no complaint, question or negation about it)."""
    return bool(ASK_OPEN.search(clause)) and not NOT_ASK.search(clause)


def asked_since(job) -> str:
    """His own words, sent after he closed the gate, asking to open what JOB is for: a clause of a chat message of his
 that the job's task, follow-ups or `front allow --said` carries; "" when there is none. Read from the chat log, so
 an agent's or AI Legion's wording never stands in for it."""
    q = read().get("quiet") or {}
    try:
        since = q.get("since_ts") or datetime.strptime(q["since"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=TZ).timestamp()
        import livecheck
    except (KeyError, ValueError, ImportError):
        return ""
    text = _norm("\n".join([job.get("prompt") or "", job.get("front_said") or ""] + [f.get("text") or "" for f in job.get("followups") or []]))
    for at, role, words in livecheck.messages(os.environ.get("FRONT_CHAT_FILE") or livecheck.CHAT_FILE):
        if role != "user" or at <= since:
            continue
        for clause in re.split(r"[\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]", words):
            if said_open(clause) and len(_norm(clause)) >= 4 and _norm(clause) in text:
                return clause.strip()
    return ""


def exempt(job, rows=None) -> bool:
    """A show-me job he is waiting for, one marked front (he asked for that foreground action himself), or one
 serving what he is doing now (serves). Closed by his words: only a job he asked to open in since (asked_since)."""
    if by_words():
        return bool(asked_since(job))
    if job.get("front") or OPEN_MARK in (job.get("prompt") or ""):
        return True
    try:
        return bool(serves(job, rows))
    except Exception:                                # noqa: BLE001 (a Timeline read error: judged by the rest)
        return False


def legacy(job) -> bool:
    """A live job launched before the gate hook existed whose tools can take the foreground: frozen whole while the
 gate is closed (governor.tick), since its own calls never reach the hook."""
    return (job.get("started") or "9") < GATE_SINCE and bool(set(job.get("mcp") or ()) & set(FRONT_MCP)) and not exempt(job)


def gate_record(what, why) -> dict:
    return {"since": now_iso(), "since_ts": time.time(), "why": i18n.t("server.frontgate.gated", why=why, what=what),
            "kind": "run", "rss_mb": 0, "told": False, "manual": True, "for": None, "gate": True}


def lift(d, governor, job_id, why) -> dict:
    """End JOB's gate pause now if it is exempt (or WHY is an explicit allow); returns the job as it now stands."""
    job = d.read_job(job_id)
    p = job.get("paused") or {}
    if p.get("gate") and (why == "front allow" or not p.get("session") and not p.get("hand") and exempt(job)):
        job = governor.resume(d, job, i18n.t("server.frontgate.lifted", why=why))
    return job


def check(env) -> dict:
    """status for an outside caller (an outside foreground lock): AI Legion's own chat / voice session (CHAT_ENV, no DISPATCH_JOB)
 and a dispatched job the hook lets through (exempt) are not held here either; any error reads as open."""
    jid = env.get("DISPATCH_JOB")
    if not jid and env.get(CHAT_ENV) == "1":
        return {"closed": False, "source": None, "why": i18n.t("server.frontgate.tenthlegion_own")}
    try:
        sys.path.insert(0, str(HERE))
        import dispatch as d
        job = d.read_job(jid) if jid else {}
    except Exception:                                # noqa: BLE001 (unknown job: judged like any caller)
        job = {}
    exam = exam_now()
    if exam and not asked_since(job):
        return exam
    if job and exempt(job):
        return {"closed": False, "source": None, "why": i18n.t("server.frontgate.exempt", jid=jid)}
    try:
        return status()
    except Exception:                                # noqa: BLE001 (never wedge a caller)
        return {"closed": False, "source": None, "why": i18n.t("server.frontgate.unreadable")}


def _out(msg):
    print(json.dumps({"systemMessage": msg}, ensure_ascii=False))


def _refuse(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))


def _deny(what, why):
    _refuse(i18n.t("server.frontgate.denied", what=what, why=why))


def hook(raw, env=None, poll=POLL) -> int:
    """PreToolUse body: deny a call that takes the foreground while his words close the gate, wait while his ◐ row
 does; always exits 0."""
    env = os.environ if env is None else env
    jid = env.get("DISPATCH_JOB")
    payload = json.loads(raw or "{}")
    sys.path.insert(0, str(HERE))
    import wechatguard                               # WeChat UI: only a send he asked for, in every lane (M0174)
    try:
        kind = wechatguard.action(payload.get("tool_name") or "", payload.get("tool_input") or {},
                                  payload.get("cwd") or "", sys.modules[__name__])
        v = wechatguard.verdict(kind, payload, env, sys.modules[__name__]) if kind else {"ok": True}
        ok, why = v["ok"], "" if v["ok"] or kind not in wechatguard.SEND else wechatguard.explain(v)
    except Exception:                                # noqa: BLE001 (fails closed only for a call that names WeChat)
        ok, why = not wechatguard.WX.search(raw or ""), ""
    if not ok:
        _refuse(why) if why else _deny("WeChat", "WeChat UI requires his explicit instruction. Use the read-only chat-reader API.")
        try:
            import sendguard
            sendguard.withdraw(payload)
        except Exception as e:                       # noqa: BLE001 (the deny stands; a left row goes stale by itself)
            print(f"tenthlegion frontgate: ledger row not withdrawn: {e!r}", file=sys.stderr)
        return 0
    if not jid:
        return 0
    if payload.get("tool_name") == "Bash" and another_session(jid, (payload.get("tool_input") or {}).get("command") or "",
                                                              payload.get("cwd") or "", poll):
        return 0
    shut = by_words() or exam_now()
    what = grabs(payload.get("tool_name"), {"cwd": payload.get("cwd"), **(payload.get("tool_input") or {})}, strict=bool(shut))
    if not what:
        return 0
    if shut:                                         # no exemption but his own later ask; never waits, never freezes
        try:
            import dispatch as d
            job = d.read_job(jid)
        except Exception:                            # noqa: BLE001 (unknown job: no words of his, so denied)
            job = {}
        if not asked_since(job):
            _deny(what, shut["why"])
        return 0
    import dispatch as d
    import governor
    job = d.read_job(jid)
    if job["status"] not in d.LIVE or job.get("paused"):
        return 0
    rows = own_rows()
    why = serves(job, rows) if not (job.get("front") or OPEN_MARK in (job.get("prompt") or "")) else ""
    if why:
        if not job.get("urgent"):
            governor.prioritize(d, jid)              # serving him now: urgent, never frozen for room either
            governor.note_serves(d, jid, why)
        return 0
    if exempt(job, rows):
        return 0
    st = status(rows=rows)
    if not st["closed"]:
        return 0
    with d.locked():
        job = d.read_job(jid)
        if job.get("paused"):
            return 0
        mine = gate_record(what, st["why"])
        job["paused"] = mine
        d.write_job(job)
    while True:
        time.sleep(poll)
        job = d.read_job(jid)
        if job["status"] not in d.LIVE:
            return 0
        p = job.get("paused") or {}
        shut = by_words() or exam_now()
        if shut and not asked_since(job):            # his words came while this call waited at his ◐ row
            if p.get("since_ts") == mine["since_ts"]:
                governor.resume(d, job, i18n.t("server.frontgate.denied_resume"))
            _deny(what, shut["why"])
            return 0
        if p.get("since_ts") != mine["since_ts"]:
            _out(i18n.t("server.frontgate.hook_lifted", what=what))
            return 0                                 # resumed by the governor or by hand: go ahead
        if exempt(job):
            governor.resume(d, job, i18n.t("server.frontgate.exempt_resume"))
            _out(i18n.t("server.frontgate.hook_exempt", what=what))
            return 0
        if not status()["closed"]:
            governor.resume(d, job, i18n.t("server.frontgate.open_resume"))
            _out(i18n.t("server.frontgate.hook_open", what=what))
            return 0


def another_session(jid, cmd, cwd, poll=POLL) -> bool:
    """CMD touches another macOS user's session (sessionguard.py): denied in his test or interview, else it waits, the job
 paused, until he is not at the Mac, urgent jobs too. False = no such command: the usual rules decide."""
    import sessionguard
    from core import examtime
    hit = sessionguard.what(cmd, cwd)
    if not hit:
        return False
    import dispatch as d
    import governor
    mine, call = None, {"cmd": cmd, "cwd": cwd}
    while True:
        job, exam = d.read_job(jid), examtime.silence()
        if job["status"] not in d.LIVE:
            return True
        p = job.get("paused") or {}
        if exam:
            if mine and p.get("since_ts") == mine["since_ts"]:       # nothing left to wait for him with: afterwards by room
                governor._mark(d, jid, paused={**p, "manual": False, "gate": False, "session": False})
            _say_no(sessionguard.denial(hit, exam))
            return True
        why = "" if job.get("front") else sessionguard.busy()          # `front allow`: his words for this very job
        if not why or mine and p.get("since_ts") != mine["since_ts"]:
            if p.get("session"):
                governor.resume(d, job, i18n.t("server.frontgate.open_resume"))
            return True
        if not p:
            mine = dict(gate_record(i18n.t("server.frontgate.other_session"), why), session=True, rules=sessionguard.RULES, calls=[call])
            governor._mark(d, jid, paused=mine)
        elif p.get("session") and p.get("calls") and call not in p["calls"]:      # a second one beside it
            governor._mark(d, jid, paused=dict(p, calls=[*p["calls"], call]))
        time.sleep(poll)


def _say_no(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))


def main(argv) -> int:
    cmd = argv[0] if argv else "hook"
    if cmd == "hook":
        try:
            return hook(sys.stdin.read())
        except Exception:                            # noqa: BLE001 (never wedge an agent)
            return 0
    if cmd == "check":
        st = check(os.environ)
        print(json.dumps(st, ensure_ascii=False))
        return 1 if st["closed"] else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
