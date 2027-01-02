#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Work an incognito chat hands to a project's agent: same agent, same fence, same gates, no record (README 4.3 item 16).

An ordinary dispatch keeps its request, log, recording, name, ledger row and worklog line. Here the request travels by pipe
from the room (web/incognito.py) to a worker process of its own, the agent runs with --no-session-persistence, and its
answer goes back by pipe to that room only. What stands on disk while it runs is STATE/N<id>.json, without a word of the
request: the gates look the job up by its id, and every list of jobs reads J*.json alone. It is deleted with the last
breath of the worker, also when the service restarted or the window is closed meanwhile; the files the agent made stay.

The gates find none of his words on record for such a job, so whatever needs them (a send, a password page, his own resume,
the front of his screen) is refused: fails closed. An agent of an incognito chat hands nothing on.

 _work the worker: one JSON request on stdin, JSON lines on stdout (said / end)
 request(argv) `dispatch.py run...` typed inside a room: sent to the service over the room's socket
 leaves(command) why a shell command would leave a trace of an incognito chat, "" when it would not
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (str(HERE), str(HERE.parent)):
    if p not in sys.path:
        sys.path.insert(0, p)

ENV = "TENTHLEGION_UNKEPT"              # set for the room's claude (its id) and for an agent it sent ("job")
SOCK = "TENTHLEGION_UNKEPT_SOCK"        # the room's way to the service; an agent it sent has none
DIR = "TENTHLEGION_UNKEPT_DIR"          # the room's own folder, deleted with it: the one place its shell may write
HIDDEN = "(incognito, not kept)"
WAIT_S = 1800                      # how long a start waits for room on the Mac
TRACES = re.compile(
    r"note_write\.py|tl_(?:ops|line|service|plan)\.py|timeline_\w+\.py|overseer/cli\.py|pref_service\.py|learn/cli\.py|"
    r"core/(?:mergeq|modules|examtime)\.py|endpoints\.py|ai/setup\.py\s+(?:choose|connect|remove|ask)|notify\.py|\bcrontab\b|\blaunchctl\b|"
    r"\.claude/(?:projects|CLAUDE\.md)|tenthlegion/state/|osascript[\s\S]*\b(?:make|set|delete|send|save)\b", re.I)
NOTE = (
    "## Incognito task\n"
    "This task comes from an incognito chat: the task itself is kept nowhere. Make the files it asks for and nothing else about it: no worklog, "
    "memory, CLAUDE.md, Timeline, reminder, ledger, preference or status note, no commit unless the task asks for one and then without quoting the "
    "request, no background task that outlives you, no hand-off to another agent. Nobody can send a follow-up. Every gate stands as in any "
    "task, and his words are on no record here, so a send, a password page or an edit of his resume is refused: say so and leave it to the normal "
    "chat. Your final message is shown in that chat alone: the result first, with the full path of every file you made or changed.")


class Refused(ValueError):
    pass


def on() -> bool:
    return bool(os.environ.get(ENV))


def leaves(command) -> str:
    """Words for the model when COMMAND would write one of AI Legion's records."""
    hit = TRACES.search(str(command or ""))
    return (f"Blocked: this is an incognito chat and `{hit.group(0)[:60]}` would keep a record of it. Tell him it cannot be kept here; he can ask "
            "in the normal chat.") if hit else ""


# ---------------------------------------------------------------- inside the room: dispatch.py run

def request(a, text, on_ai="") -> dict:
    """Hand TEXT (the finished brief) for project A.project to the service; the answer comes to the room by itself."""
    path = os.environ.get(SOCK)
    if not path:
        raise Refused("an agent of an incognito chat hands nothing on: do it yourself, or say in the result what is left")
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(30)
        s.connect(path)
        s.sendall(json.dumps({"room": os.environ[ENV], "do": a.cmd, "project": getattr(a, "project", ""), "text": text, "ai": on_ai or "",
                              "mcp": list(getattr(a, "mcp", None) or []), "job": getattr(a, "job", "")}, ensure_ascii=False).encode() + b"\n")
        got = json.loads(s.makefile(encoding="utf-8").readline() or "{}")
    if not got.get("ok"):
        raise Refused(got.get("error") or "the incognito chat did not take it")
    return got


# ---------------------------------------------------------------- the service's side: one worker per task


def full(n) -> ValueError:
    """Said to the model in the room, never shown on the page (so is unnamed)."""
    return ValueError(f"{n} agents of this chat are at work already")


def unnamed(pid) -> ValueError:
    return ValueError(f"--ai {pid} only when he names it in this chat; without it the default AI runs the task")


class Job:
    """A running worker; SAY(job, kind, text) is called from its reader thread: kind said | end | failed."""

    def __init__(self, project, text, ai="", mcp=(), say=None):
        self.id = "N" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        self.project, self.say, self.over, self.stopped = project, say or (lambda *x: None), False, False
        env = {k: v for k, v in os.environ.items() if k not in (SOCK, DIR, "DISPATCH_JOB", "DISPATCH_FROM_CHAT")}
        qos = ["/usr/sbin/taskpolicy", "-c", "utility"] if os.path.exists("/usr/sbin/taskpolicy") else []
        self.proc = subprocess.Popen([*qos, sys.executable, str(Path(__file__).resolve()), "_work"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, env=env, start_new_session=True)
        self.proc.stdin.write(json.dumps({"id": self.id, "project": project, "text": text, "ai": ai, "mcp": list(mcp)}, ensure_ascii=False))
        self.proc.stdin.close()
        threading.Thread(target=self._read, name="incognito-job", daemon=True).start()

    def _read(self):
        last = None
        for line in self.proc.stdout:
            with contextlib.suppress(ValueError):
                d = json.loads(line)
                if d.get("kind") in ("end", "failed"):
                    last = d
                else:
                    self.say(self, "said", d.get("text") or "")
        self.proc.wait()
        self.over = True
        self.say(self, *((last["kind"], last.get("text") or "") if last else ("failed", "")))

    def stop(self):
        self.stopped = True
        with contextlib.suppress(OSError):
            self.proc.terminate()


# ---------------------------------------------------------------- the worker

def put(kind, text=""):
    """One line to the room; a service that restarted or a closed room reads no more, and the work goes on."""
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.write(json.dumps({"kind": kind, "text": text}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def clean(jid, sid="", state=None, since=None):
    """Everything of one task but the files it made: its record, and what a compaction set down."""
    import dispatch
    state = Path(state or dispatch.STATE)
    for p in [*state.glob(f"{jid}*"), *((state.parent / "compact").glob(f"{sid}*") if sid else [])]:
        with contextlib.suppress(OSError):
            p.unlink()
    forget_pictures(since)


def forget_pictures(since):
    """A named AI's proxy keeps the words it made of a picture (catalogue row `forget`): those since SINCE go."""
    from ai import catalog
    for row in catalog.PROVIDERS.values():
        if since and row.get("forget"):
            row["forget"](since)


def sweep(state=None):
    """At the service's start: records of tasks whose worker is gone (the Mac went down under it)."""
    import dispatch
    for p in Path(state or dispatch.STATE).glob("N*.json"):
        with contextlib.suppress(OSError, ValueError):
            d = json.loads(p.read_text())
            if not dispatch.pid_alive(d.get("pid") or 0):
                clean(d["id"], d.get("session") or "", state)


def wait_for_room(d):
    """A start waits while the Mac is short, as every agent does; he is told once."""
    import governor
    from core import batchguard, i18n
    told, end = False, time.time() + WAIT_S
    while os.environ.get("DISPATCH_GOVERNOR") != "0" and time.time() < end:
        ok, why = batchguard.may_start("incognito")
        if ok:
            word, why = governor.judge(governor.snapshot())
            ok = word == "room"
        if ok:
            return
        if not told:
            put("said", i18n.t("server.incognito.job_waits"))
            told = True
        time.sleep(10)


def work(req):
    import dispatch as d
    import inbox, registry, toolset            # noqa: E401
    import ai
    from core import i18n, localtz, privacy
    began, sid, jid, proc = time.time(), str(uuid.uuid4()), req["id"], None

    def stopped(*_):
        raise d.Aborted("stopped")
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, stopped)
    try:
        row = registry.require_active(d.project(req["project"]))
        chosen = toolset.servers(row["path"], req["text"], row, req.get("mcp") or ())
        job = {"id": jid, "project": row["name"], "seq": 0, "cwd": row["path"], "prompt": "", "resume": None, "session": sid, "origin": None, "status": "running",
               "created": d.now_iso(), "started": d.now_iso(), "finished": None, "pid": os.getpid(), "claude_pid": None, "key": inbox.new_key(), "followups": [], "notified": True,
               "mcp": chosen, **({"ai": req["ai"]} if req.get("ai") else {})}
        d.STATE.mkdir(parents=True, exist_ok=True)
        d.job_path(jid).write_text(json.dumps(job))
        if req.get("ai"):
            ai.check(req["ai"])                     # its local proxy is started out here, never inside the sandbox
            ai.store.pin(sid, req["ai"])
        wait_for_room(d)
        d.lower_priority()
        ai.disown()
        env = privacy.guarded({k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")})
        env.update({inbox.HOOK_ENV: jid, ENV: "job"})
        env.update(d.agent_env(job))
        notes = [d.system_note(True), toolset.system_note(chosen), localtz.note(), NOTE]
        note = "\n\n".join(x for x in notes if x)
        program = d.claude_bin("dispatch", d.own_ai(job))
        call = ai.Call(prompt=req["text"], system=note, model=d.MODEL, effort=d.effort_for(req["text"]), tools=None, lines=True, settings=d.settings_of(job),
                       persist=False, connectors=list(chosen), ai=req.get("ai") or "")
        own = program != str(ai.ENTRY / "dispatch")
        if own:
            call.connectors = None
        cmd = call.command(program)
        cmd += toolset.flags(row["path"], chosen) if own else []
        proc = subprocess.Popen(cmd, cwd=row["path"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cap = threading.Timer(d.JOB_TIMEOUT_MIN * 60, lambda: d.kill_tree(proc.pid))
        cap.daemon = True
        cap.start()
        result, last = None, ""
        for line in proc.stdout:
            try:
                ev = json.loads(ai.store.hide(line))
            except ValueError:
                continue
            if not isinstance(ev, dict) or ev.get("parent_tool_use_id"):
                continue
            if ev.get("type") == "assistant":
                blocks = ev.get("message", {}).get("content", [])
                words = "\n".join(c.get("text", "") for c in blocks if c.get("type") == "text").strip()
                tool = next((c.get("name") for c in blocks if c.get("type") == "tool_use"), "")
                last = words or last
                if words or tool:
                    put("said", " ".join((words or tool).split())[:80])
            elif ev.get("type") == "result":
                result = ev
        cap.cancel()
        text = (result or {}).get("result") or last
        if result and not result.get("is_error"):
            put("end", text)
        else:
            put("failed", ai.explain("dispatch", text, session=sid) or text or i18n.t("server.dispatch.exit_no_result", rc=proc.poll()))
    except d.Aborted:
        put("failed", i18n.t("server.incognito.job_stopped"))
    except Exception as e:                # noqa: BLE001 (said in the room, never in a log)
        put("failed", str(e)[:400])
    finally:
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(s, signal.SIG_IGN)
        if proc:
            d.kill_tree(proc.pid)
        if req.get("ai"):
            ai.store.pin(sid, "")
        clean(jid, sid, since=began if req.get("ai") else None)


if __name__ == "__main__" and sys.argv[1:] == ["_work"]:
    work(json.load(sys.stdin))
