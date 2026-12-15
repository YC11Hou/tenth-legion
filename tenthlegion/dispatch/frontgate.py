#!/usr/bin/env python3
"""Front gate: while the user works at the Mac, no dispatched agent takes the foreground.

Why: the user was starting focused work at the Mac while agents opened Chrome
instances (a course project's own subagent) and drove the chat app's UI (mcps testing sends); every earlier
fix was Tenth Legion pausing jobs by hand after the fact.

1. When the gate is closed (status):
 1. the Timeline's running (◐) row today is one of his own tasks, not an auto-recorded agent matter
, read in a child process, cached TIMELINE_TTL seconds; or
 2. he said so in chat:
 closed for QUIET_HOURS or until he frees it.
 3. `dispatch.py front open [--hours H]` also opens it over his ◐ row for H hours (default OPEN_HOURS; `front open --hours 0.1` still answered closed / timeline), until then or until he closes it by words.
2. What counts as taking the foreground (grabs): opening / driving a browser instance (agent-browser, computer use,
 Claude in Chrome tools; `auto_browser.sh start|place|...`), WeChat UI sends (wechat_send_*, wechat-send,
 wechat.sh), keyboard / mouse simulation (osascript activate / keystroke / click, cliclick, pyautogui, CGEvent),
 and `open` of an app / file / URL (`open -g` stays in the background and passes).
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
 rounds never count (fixed briefs, pausable); a pause Tenth Legion set by hand (`pause --front`) is lifted only by
 `resume` / `front allow`.
5. Tenth Legion itself is never gated (he once asked by voice for two PDFs to be sent to him over the chat app and
 the chat session's own wechat_send_file was refused by this gate for his own ◐ row): a caller with no DISPATCH_JOB
 but CHAT_ENV (the chat / voice session's claude and its MCP servers, core/claude.py ClaudeStream) acts on his
 own turn, so `check` reads open for it. Only dispatched agents are held.
6. mcps's machine-wide foreground lock can ask the same gate before it takes the lock:
 `frontgate.py check` exits 0 when the gate is open and 1 (JSON reason on stdout) when closed (open for a dispatched
 job the hook exempts, DISPATCH_JOB); Python callers use `frontgate.status["closed"]`. The state file is STATE/frontgate.json.
Any internal error lets the call through (never wedge an agent). Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
TZ = localtz.STORE
TIMELINE = HERE.parents[1] / "skills" / "timeline"
STATE = Path(os.environ.get("DISPATCH_STATE") or Path(os.environ.get("TENTHLEGION_STATE_DIR") or HERE.parent / "state") / "dispatch")
QUIET_HOURS = float(os.environ.get("FRONT_QUIET_HOURS") or 4)
OPEN_HOURS = 1.0              # `front open` without --hours: how long it overrides his ◐ row
CHAT_ENV = "DISPATCH_FROM_CHAT"   # set for the chat session's claude only (core/claude.py, dispatch.CHAT_ENV)
TIMELINE_TTL = 60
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
              (re.compile(r"osascript\b[^\n]*\b(activate|keystroke|key code|click|frontmost|reopen)\b"), i18n.t("server.frontgate.osascript")),
              (re.compile(r"\b(cliclick|pyautogui|CGEventPost|CGEventCreateKeyboardEvent|chrome_keys\.py)\b"), i18n.t("server.frontgate.keys")),
              (re.compile(r"(?:^|[;&|(]\s*|\n\s*|\bthen\s+|\bdo\s+)open\s+(?!(?:[^\n;&|]*\s)?-g\b)(?=[-\"'~/$\w])", re.M), i18n.t("server.frontgate.open_app")))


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


def quiet(why="", hours=None, by="Tenth Legion", now=None) -> dict:
    """Close the gate on his words for HOURS (default QUIET_HOURS)."""
    now = time.time() if now is None else now
    st = read()
    st["quiet"] = {"since": now_iso(), "until_ts": now + 3600 * (QUIET_HOURS if hours is None else hours),
                   "why": why or i18n.t("server.frontgate.quiet_default"), "by": by}
    st["opened"] = None                              # his words close it again over an earlier `front open`
    _write(st)
    return st["quiet"]


def release(why="", by="Tenth Legion", hours=None, now=None) -> dict:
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


def _timeline_own() -> list:
    """Names of today's running (◐) rows that are his own tasks (auto-recorded agent matters left out)."""
    code = ("import tl_service as t, tl_line as l\nfrom datetime import datetime\nnow = datetime.now(t.TZ)\n"
            "v = t.week_view(now.date(), now)\n"
            "print('\\n'.join(r['base'] for d in v['days'] if d['today'] for r in d['running'] if not l.AUTO_RE.search(r['name'])))")
    try:
        out = subprocess.run([os.environ.get("DISPATCH_PY") or "python3", "-c", code], cwd=str(TIMELINE),
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    return [x.strip() for x in out.stdout.splitlines() if x.strip()] if out.returncode == 0 else []


def own_rows(now=None) -> list:
    now = time.time() if now is None else now
    st = read()
    tl = st.get("timeline") or {}
    if now - tl.get("at", 0) < TIMELINE_TTL:
        return tl.get("rows") or []
    rows = _timeline_own()
    st = read()
    st["timeline"] = {"at": now, "rows": rows}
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


def grabs(tool, inp) -> str:
    """What foreground action this tool call is ('' when it does not take the foreground)."""
    tool = tool or ""
    for prefix, what in TOOL_GRABS:
        if tool.startswith(prefix):
            return what
    if tool == "Bash":
        cmd = (inp or {}).get("command") or ""
        for rx, what in BASH_GRABS:
            if rx.search(cmd):
                return what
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


def exempt(job, rows=None) -> bool:
    """A show-me job he is waiting for, one marked front (he asked for that foreground action himself), or one
 serving what he is doing now (serves)."""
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
    if p.get("gate") and (why == "front allow" or (not p.get("hand") and exempt(job))):
        job = governor.resume(d, job, i18n.t("server.frontgate.lifted", why=why))
    return job


def check(env) -> dict:
    """status for an outside caller (an outside foreground lock): Tenth Legion's own chat / voice session (CHAT_ENV, no DISPATCH_JOB)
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
    if job and exempt(job):
        return {"closed": False, "source": None, "why": i18n.t("server.frontgate.exempt", jid=jid)}
    try:
        return status()
    except Exception:                                # noqa: BLE001 (never wedge a caller)
        return {"closed": False, "source": None, "why": i18n.t("server.frontgate.unreadable")}


def _out(msg):
    print(json.dumps({"systemMessage": msg}, ensure_ascii=False))


def hook(raw, env=None, poll=POLL) -> int:
    """PreToolUse body: wait while the gate is closed and this call takes the foreground; always exits 0."""
    env = os.environ if env is None else env
    jid = env.get("DISPATCH_JOB")
    payload = json.loads(raw or "{}")
    what = grabs(payload.get("tool_name"), payload.get("tool_input"))
    if not jid or not what:
        return 0
    sys.path.insert(0, str(HERE))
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
