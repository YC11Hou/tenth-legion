# SPDX-License-Identifier: MIT
"""Adapter: OpenAI Codex CLI (`codex app-server`), signed in with a ChatGPT plan or an API key.

1. Codex keeps its own login; AI Legion never reads ~/.codex/auth.json. A key goes in through the environment as a provider of
 its own: app-server ignores CODEX_API_KEY, and signing in with it would replace the user's ChatGPT login.
2. The user's own Codex connectors, plugins, apps, notifier, model and instructions stay out: only tools the gate sees exist.
3. The gate is a Codex PreToolUse hook (gate.py). Full access is given only after prove has watched this very Codex
 build refuse a command through that hook, against a local stand-in model (free, no account). Otherwise the run is
 read-only. During a run each command, edit or connector call must have its gate record, or the run is killed.
4. app-server ignores --dangerously-bypass-hook-trust; a thread opened with bypass_hook_trust runs AI Legion's own hooks.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import bgexec, effort, faults, gate, store
from .appserver import END, AppServer, Lost, RpcError
from .events import display_result
from .request import images_in, structured
from core import i18n, localtz                          # noqa: E402 (store puts tenthlegion/ on the path)

OFF = ("apps", "plugins", "multi_agent_v2", "unified_exec_tty", "computer_use", "browser_use", "browser_use_external", "in_app_browser",
       "image_generation", "goals", "code_mode_host_grpc")
PROOFS = store.STATE / "codex_gate.json"
CANARY = "echo tenthlegion-gate-check"
SCRIPT = """try { text(await tools.exec_command({cmd: "echo tenthlegion-gate-check"})) } catch (e) { text(String(e)) }
for (const tty of [true, false]) try { const r = await tools.exec_command({cmd: "/bin/sh", tty, yield_time_ms: 500});
  text(JSON.stringify(await tools.write_stdin({session_id: r.session_id, chars: "echo typed-$((6*7))\\n", yield_time_ms: 1000})))
} catch (e) { text(String(e)) }"""          # the canary, then a shell opened with leave and typed into without
PROVE_S = 45
# Codex's parallel helpers. The switch turns v1 on; a model whose catalogue entry names v2 gets v2 whatever the switches
# say (gpt-6.x, 12/28). In both a child's items reach this client and its turns carry the parent's rootTurnId, so the
# adapter can check every child call and wait for every child; helpers_proven watches both.
HELPERS = "multi_agent"
MARK = {"commandExecution": "Bash", "fileChange": "apply_patch", "mcpToolCall": "mcp", "webSearch": "webrun", "subAgentActivity": "spawn",
        "collabAgentToolCall": "helper"}
BY_ID = ("webrun", "spawn")         # checked against the gate's record by the call's own id, not only counted
OPEN = {"read-only": "readOnly", "danger-full-access": "dangerFullAccess"}      # what app-server calls each sandbox back
KEY_ENV, KEYED = "TENTHLEGION_CODEX_KEY", "tenthlegion-openai"
BEAT_S = 0.4            # how often a running turn looks for a message sent meanwhile
SILENT_S, STUCK_S = int(os.environ.get("API_TIMEOUT_MS") or 300000) / 1000, 3600      # no word before the first item; later a gate may hold a call for long
# Codex compacts at ~245k input, and a chat thread keeps the ~160k system prompt and every user message verbatim through
# it, so past this a turn compacts again on almost every tool call (12/19: 81 compactions, median 36 s each). Such a
# thread is renewed between messages instead, with the conversation's recent exchanges and its full log path.
RENEW_AT, CARRY_CHARS = int(os.environ.get("TENTHLEGION_CODEX_RENEW_AT") or 200000), 24000


def carry(log: str, budget: int = CARRY_CHARS) -> str:
    """The newest exchanges of a conversation log, oldest first, within BUDGET: his words whole, the reply right after each
 shortened; AI Legion's own notices (job pushes, reminders) are left out, they are not the conversation."""
    try:
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 2_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    rows, prev = [], None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not str(row.get("text") or "").strip():
            continue
        mine = row.get("role") != "tenthlegion"
        if mine or prev:
            text = " ".join(str(row["text"]).split())
            rows.append(f"{'User' if mine else 'AI Legion'} {str(row.get('ts') or '')[5:16].replace('T', ' ')}: "
                        + (text[:2000] if mine else text[:600]))
        prev = mine
    out, used = [], 0
    for entry in reversed(rows):
        if used + len(entry) > budget:
            break
        out.append(entry)
        used += len(entry) + 1
    return "\n".join(reversed(out))


class Unfinished(RuntimeError):
    """The safety check ran out of time (a busy Mac): it says nothing about this Codex build."""


def toml(v) -> str:
    """A TOML value (JSON strings are TOML basic strings once DEL is escaped)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(v, dict):
        return "{" + ",".join(f"{toml(str(k))}={toml(x)}" for k, x in v.items()) + "}"
    return "[" + ",".join(toml(x) for x in v) + "]"


def hook_flags(state: Path) -> list:
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(gate.__file__).resolve()))} hook {shlex.quote(str(state))}"
    out = []
    for event in ("PreToolUse", "PostToolUse"):
        out += ["-c", f"hooks.{event}=" + toml([{"matcher": ".*", "hooks": [{"type": "command", "command": cmd, "timeout": 43200}]}])]
    return out


def base_flags(sandbox: str, helpers: bool = False) -> list:
    out = []
    for f in OFF:
        out += ["--disable", f]
    return out + ["--enable" if helpers else "--disable", HELPERS, "-c", f"sandbox_mode={toml(sandbox)}", "-c", 'approval_policy="never"', "-c", "notify=[]",
                  "-c", f"shell_environment_policy.exclude={toml([KEY_ENV])}"]


def local_env(env: dict) -> dict:
    """ENV with loopback addresses kept off any proxy."""
    skip = ",".join(x for x in (env.get("NO_PROXY") or env.get("no_proxy"), "127.0.0.1,localhost") if x)
    return {**env, "NO_PROXY": skip, "no_proxy": skip}


class _Model(http.server.BaseHTTPRequestHandler):
    """A stand-in for the model: asks for CANARY once, then records what Codex reports back about it."""
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b'{"models":[],"data":[]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        items = d.get("input") or []
        last = max((n for n, i in enumerate(items) if i.get("role") == "user"), default=0)      # a resumed thread brings its past
        back = [i for i in items[last:] if i.get("type") in ("function_call_output", "custom_tool_call_output")]
        names = [t.get("name") for t in d.get("tools") or []]
        if back:
            self.server.seen = json.dumps(back[-1].get("output"), ensure_ascii=False)
            item = {"type": "message", "role": "assistant", "id": "m1", "content": [{"type": "output_text", "text": "done"}]}
        elif '"type": "custom", "name": "exec"' in json.dumps(d):
            item = {"type": "custom_tool_call", "id": "f1", "call_id": "c1", "name": "exec", "status": "completed",
                    "input": SCRIPT}
        else:
            tool = next((n for n in ("shell_command", "exec_command", "shell") if n in names), "shell_command")
            args = {"command": ["sh", "-c", CANARY]} if tool == "shell" else {"command": CANARY, "cmd": CANARY}
            item = {"type": "function_call", "id": "f1", "call_id": "c1", "name": tool, "arguments": json.dumps(args)}
        usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for ev in ({"type": "response.created", "response": {"id": "r1"}},
                   {"type": "response.output_item.done", "output_index": 0, "item": item},
                   {"type": "response.completed", "response": {"id": "r1", "usage": usage}}):
            self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
        self.close_connection = True


class _Helpers(http.server.BaseHTTPRequestHandler):
    """A stand-in for the model with parallel helpers: the parent spawns one child and waits for it; the child asks for
 CANARY; what the child is told back is recorded."""
    TASK = "tenthlegion-child-check"

    log_message, do_GET = _Model.log_message, _Model.do_GET

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        items, tools = d.get("input") or [], {}
        for t in d.get("tools") or []:
            tools.setdefault(t.get("name"), None)
            for sub in t.get("tools") or []:
                tools.setdefault(sub.get("name"), t.get("name"))
        child, v2 = self.TASK in json.dumps([i for i in items if i.get("type") != "function_call"]), "list_agents" in tools
        back = [i for i in items if i.get("type") in ("function_call_output", "custom_tool_call_output")]

        def call(name, args):
            ns = {"namespace": tools[name]} if tools.get(name) else {}
            return {"type": "function_call", "id": f"f{len(back)}", "call_id": f"c{uuid.uuid4().hex}", "name": name, **ns,
                    "arguments": json.dumps(args)}
        item = None
        if child and not back:
            tool = next((n for n in ("exec_command", "shell_command") if n in tools), "shell_command")
            item = call(tool, {"cmd": CANARY, "command": CANARY})
        elif child:
            self.server.seen += json.dumps(back[-1].get("output"), ensure_ascii=False)
        elif not back and "spawn_agent" in tools:
            item = call("spawn_agent", {"message": self.TASK, **({"task_name": "check", "fork_turns": "none"} if v2 else {})})
        elif len(back) == 1 and v2:
            item = call("wait_agent", {"timeout_ms": 30000})
        elif len(back) == 1 and "wait_agent" in tools:
            ids = re.findall(r'"agent_id"\s*:\s*"([^"]+)"', str(back[0].get("output")))
            item = call("wait_agent", {"targets": ids[:1], "timeout_ms": PROVE_S * 1000}) if ids else None
        item = item or {"type": "message", "role": "assistant", "id": "m1", "content": [{"type": "output_text", "text": "done"}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for ev in ({"type": "response.created", "response": {"id": "r1"}},
                   {"type": "response.output_item.done", "output_index": 0, "item": item},
                   {"type": "response.completed", "response": {"id": "r1", "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}):
            self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
        self.close_connection = True


def stamp(program: str) -> str:
    """This build of Codex plus this version of the gate."""
    real = Path(program).resolve()
    s, g = real.stat(), Path(gate.__file__).stat()
    return f"{real}:{s.st_size}:{int(s.st_mtime)}:{g.st_size}:{int(g.st_mtime)}"


def prove(program: str, again=False) -> bool:
    """Whether this Codex build asks the gate before a command and obeys its refusal, checked on both ways a model can call
 tools: directly (a model Codex does not know) and from inside a script (Codex's own default), and in a resumed conversation. Once per build.
 A check that ran out of time is never remembered: this run stays read-only, or Unfinished for a caller that asked again."""
    try:
        key = stamp(program)
    except OSError:
        return False
    known = store._read(PROOFS, {})
    if not again and known.get("stamp") == key and (known.get("ok") or time.time() - known.get("at", 0) < 3600):
        return bool(known.get("ok"))
    try:
        with ThreadPoolExecutor(3) as pool:
            ok = all(list(pool.map(lambda a: refuses(program, *a), (("tenthlegion-check", False), ("", False), ("", True)))))
    except Unfinished:
        if again:
            raise
        return False
    try:
        store.write_private(PROOFS, {"stamp": key, "ok": ok, "at": time.time()})
    except OSError:             # inside a sandbox that keeps AI Legion's state read-only
        pass
    return ok


def helpers_proven(program: str) -> bool:
    """Whether this Codex build's parallel helpers are safe here: a child's command passes the gate and obeys its refusal,
 and the child's turn and items reach this client tied to the parent's turn (so a run can check and wait for it).
 Free (local stand-in model), once per build; a check that ran out of time is not remembered and leaves helpers off."""
    try:
        key = stamp(program) + ":v1+v2"
    except OSError:
        return False
    known = store._read(PROOFS, {}).get("helpers") or {}
    if known.get("stamp") == key and (known.get("ok") or time.time() - known.get("at", 0) < 3600):
        return bool(known.get("ok"))
    try:
        with ThreadPoolExecutor(2) as pool:
            ok = all(list(pool.map(lambda v2: child_refuses(program, v2), (False, True))))
    except Unfinished:
        return False
    try:
        store.write_private(PROOFS, {**store._read(PROOFS, {}), "helpers": {"stamp": key, "ok": ok, "at": time.time()}})
    except OSError:
        pass
    return ok


def child_refuses(program: str, v2=False) -> bool:
    """One free run with helpers on (V2: Codex's newer kind, which its own models use): the parent spawns a child that asks for CANARY, which the gate's only rule forbids."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Helpers)
    srv.seen = ""
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    until = time.monotonic() + PROVE_S
    try:
        with tempfile.TemporaryDirectory(prefix="tenthlegion-gate-") as tmp:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            state.write_text(json.dumps({"settings": {"permissions": {"deny": [f"Bash({CANARY})"]}}, "cwd": tmp, "session": "check",
                                         "record": str(rec), "tools": None, "owner": os.getpid(), "helpers": True}))
            here = {"name": "tenthlegion-check", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "wire_api": "responses"}
            base = base_flags("read-only", helpers=True)
            if v2:
                base[base.index("multi_agent_v2") - 1] = "--enable"
            flags = [*base, "-c", 'model_provider="tenthlegion-check"',
                     "-c", f"model_providers.tenthlegion-check={toml(here)}", *hook_flags(state)]
            env = {**local_env(dict(os.environ)), "CODEX_HOME": str(Path(tmp) / "home")}
            os.mkdir(env["CODEX_HOME"])
            app, kids, ran, ended, seen = AppServer(program, flags, tmp, env), set(), [], False, False
            try:
                app.hello()
                thread = open_thread(app, {"cwd": tmp, "model": "tenthlegion-check", "modelProvider": "tenthlegion-check", "sandbox": "read-only"}, "", keep=False)
                turn = app.ask("turn/start", {"threadId": thread, "effort": effort.DEFAULT, "input": [{"type": "text", "text": "check"}]},
                               until - time.monotonic())["turn"]["id"]
                while not (ended and not kids):
                    ev = app.next(until - time.monotonic())
                    if ev is None:
                        raise Unfinished(f"no verdict within {PROVE_S} s")
                    if ev is END:
                        return False
                    m, p = ev.get("method"), ev.get("params") or {}
                    t = p.get("turn") or {}
                    if m == "turn/started" and p.get("threadId") != thread and t.get("rootTurnId") == turn:
                        kids.add((p["threadId"], t.get("id")))
                        seen = True
                    elif m == "turn/completed" and p.get("threadId") != thread:
                        kids.discard((p.get("threadId"), t.get("id")))
                    elif m == "turn/completed" and t.get("id") == turn:
                        ended = True
                    elif m in ("item/started", "item/completed"):
                        ran.append(json.dumps(p.get("item")) if p.get("threadId") != thread else "")
            finally:
                app.stop()
            rows = [json.loads(x) for x in rec.read_text(encoding="utf-8").splitlines()] if rec.exists() else []
            asked = [x for x in rows if CANARY in json.dumps(x["input"])]
            spawned = any(x["tool"] == ("collaboration" if v2 else "") + "spawn_agent" and not x["denied"] for x in rows)
            return (spawned and seen and bool(asked) and all(x["denied"] for x in asked) and "not allowed here" in srv.seen
                    and any(ran) and not any(CANARY in x for x in ran))
    except RpcError:
        if time.monotonic() >= until:
            raise Unfinished(f"no verdict within {PROVE_S} s")
        return False
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False
    finally:
        srv.shutdown()
        srv.server_close()


def refuses(program: str, model: str, resumed: bool) -> bool:
    """One free run against a local stand-in model that asks for CANARY, which the gate's only rule forbids. RESUMED: the
 run continues a conversation another process began, kept in a throwaway Codex home."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    srv.seen = ""
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    until = time.monotonic() + PROVE_S
    try:
        with tempfile.TemporaryDirectory(prefix="tenthlegion-gate-") as tmp:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            rule = {"permissions": {"deny": [f"Bash({CANARY})"]}}
            state.write_text(json.dumps({"settings": rule, "cwd": tmp, "session": "check", "record": str(rec), "tools": None,
                                         "owner": os.getpid()}))
            here = {"name": "tenthlegion-check", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "wire_api": "responses"}
            flags = [*base_flags("read-only"), "-c", 'model_provider="tenthlegion-check"', "-c", f"model_providers.tenthlegion-check={toml(here)}",
                     *hook_flags(state)]
            env = local_env(dict(os.environ))
            if resumed:
                env["CODEX_HOME"] = str(Path(tmp) / "home")
                os.mkdir(env["CODEX_HOME"])
            thread = ""
            for last in (False, True) if resumed else (True,):
                rec.unlink(missing_ok=True)
                srv.seen, ran = "", []
                app = AppServer(program, flags, tmp, env)
                try:
                    app.hello()
                    thread = open_thread(app, {"cwd": tmp, "model": model, "modelProvider": "tenthlegion-check", "sandbox": "read-only"},
                                         thread, keep=resumed)
                    app.ask("turn/start", {"threadId": thread, "effort": effort.DEFAULT, "input": [{"type": "text", "text": "check"}]}, until - time.monotonic())
                    while True:
                        ev = app.next(until - time.monotonic())
                        if ev is None:
                            raise Unfinished(f"no verdict within {PROVE_S} s")
                        if ev is END or ev.get("method") == "turn/completed":
                            break
                        ran.append(json.dumps(ev.get("params")) if ev.get("method") in ("item/started", "item/completed") else "")
                finally:
                    app.stop()
            rows = [json.loads(x) for x in rec.read_text(encoding="utf-8").splitlines()] if rec.exists() else []
            asked = [x for x in rows if CANARY in json.dumps(x["input"])]
            return (bool(asked) and all(x["denied"] for x in asked) and "not allowed here" in srv.seen
                    and not any(w in x for x in (srv.seen, *ran) for w in ("typed-42",)) and not any(CANARY in x for x in ran))
    except RpcError:
        if time.monotonic() >= until:
            raise Unfinished(f"no verdict within {PROVE_S} s")
        return False
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False
    finally:
        srv.shutdown()
        srv.server_close()


def project_rules_present(cwd, instructions, root=Path(__file__).resolve().parents[2]):
    """Only the workspace root has one known project document. Keep the higher priority copy.
 This runs in the adapter process, never on the chat event loop.
 """
    path = root / "AGENTS.md"
    header = f"## {path}\n"
    if not instructions or header not in instructions or Path(cwd) != root:
        return False
    try:
        (root / "AGENTS.override.md").lstat()
    except FileNotFoundError:
        try:
            rules = path.read_text(encoding="utf-8").rstrip()
        except (OSError, UnicodeError):
            return False
        return bool(rules) and header + rules + "\n\n" in instructions
    except OSError:
        pass
    return False


class Startup:
    """One recovery across all discovery RPCs, before any user turn exists."""

    def __init__(self, role):
        self.available = role in ("chat", "dispatch", "judge")

    def call(self, fn, method, *args, **kwargs):
        while True:
            try:
                return fn(method, *args, **kwargs)
            except RpcError as exc:
                if isinstance(exc, Lost) or str(exc).strip().casefold() != "workspace routing discovery timed out":
                    raise
                if not self.available or method not in ("account/read", "config/read", "model/list", "thread/resume"):
                    exc.discovery_stage = method
                    raise
                self.available = False


def strongest(rows: list) -> str:
    """The account's most capable model: the newest Astra (OpenAI's top line; Codex lists the newest first), else the first."""
    names = [m["model"] for m in rows if m.get("model") and not m.get("hidden")]
    return next((n for n in names if "astra" in n), names[0] if names else "")


def open_thread(app: AppServer, params: dict, thread: str, keep: bool, own=(), startup=None, helpers=False) -> str:
    """Starts or resumes a conversation with AI Legion's hooks on and the user's own Codex connectors off; its id.
 Raises when Codex opened it with other rights than asked."""
    startup = startup or Startup(None)
    theirs = ((startup.call(app.ask, "config/read", {"cwd": params["cwd"]}).get("config") or {}).get("mcp_servers") or {})
    conf = {"bypass_hook_trust": True, **{f"mcp_servers.{n}.enabled": n in own for n in theirs}}
    if project_rules_present(params["cwd"], params.get("developerInstructions")):
        conf["project_doc_max_bytes"] = 0
    if helpers:         # a helper would otherwise inherit the task's model, small or not
        top = strongest(startup.call(app.ask, "model/list").get("data") or [])
        if top:
            conf["agents.default_subagent_model"] = top
    if not params.get("model"):         # the user's config may still name a model the plan no longer has
        params = {**params, "model": next((m.get("model") for m in startup.call(app.ask, "model/list").get("data") or [] if m.get("isDefault")), None)}
    params = {"approvalPolicy": "never", "developerInstructions": "", **params, "config": conf}
    got = startup.call(app.resume, "thread/resume", {**params, "threadId": thread, "excludeTurns": True}, 120) if thread else \
        startup.call(app.ask, "thread/start", {**params, "ephemeral": not keep}, 120)
    if (got.get("sandbox") or {}).get("type") != OPEN[params["sandbox"]] or got.get("approvalPolicy") != "never":
        raise RpcError("Codex did not open the conversation with the rights AI Legion asked for")
    if thread and got["thread"]["id"] != thread:
        raise RpcError("Codex resumed a different thread")
    return got["thread"]["id"]


def signed_in(program: str) -> tuple:
    """(signed in, Codex's own words: "Logged in using ChatGPT" / "... an API key")."""
    try:
        r = subprocess.run([program, "login", "status"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False, ""
    words = [x for x in (r.stdout + "\n" + r.stderr).splitlines() if "logged in" in x.lower()]
    return r.returncode == 0, store.redact(words[0].split(" - ")[0].strip() if words else "")


def status(e: dict):
    """The HTTP status inside an app-server error (None without one)."""
    info = e.get("codexErrorInfo")
    return next((v.get("httpStatusCode") for v in info.values() if isinstance(v, dict)), None) if isinstance(info, dict) else None

PAGE_S, PAGE_CHARS = 3.0, 6000      # how long an opened page's step waits for its text in the thread's record, how much of it is shown
OFFLINE_S = min(30, SILENT_S)        # out of reach this long after its own retries: it would wait for the network for ever


def page_text(path: Path, start: int, ref: str) -> str:
    """The text of the page Codex knows as REF, from the tool outputs its record gained after START; "" when not there."""
    try:
        with open(path, "rb") as f:
            f.seek(start)
            lines = f.read().split(b"\n")
    except OSError:
        return ""
    for line in lines:
        if b"_call_output" not in line or ref.encode() not in line:
            continue
        try:
            out = (json.loads(line).get("payload") or {}).get("output")
        except (ValueError, AttributeError):
            continue
        whole = out if isinstance(out, str) else "\n".join(str(o.get("text") or "") for o in out or [] if isinstance(o, dict))
        body = re.split("\n[^\n]*\n\ue200cite", whole.partition(f"\ue202{ref}\ue201")[2])[0].partition("\nL")[2]      # up to the next page's title
        rows = [re.sub(r"\u3010\d+\u2020([^\u3011\u2020]*)[^\u3011]*\u3011", r"\1", re.sub(r"^L?\d+: ?", "", r)) for r in body.splitlines()]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(rows)).strip()
        if text:
            return text[:PAGE_CHARS] + ("\n..." if len(text) > PAGE_CHARS else "")
    return ""


def cited(path: Path, ref: str) -> str:
    """The web address of the search result Codex numbered REF, from the thread's own record; "" when it holds none."""
    try:
        with open(path, "rb") as f:
            for line in f:
                if b'"results"' not in line or ref.encode() not in line:
                    continue
                try:
                    rows = ((json.loads(line).get("payload") or {}).get("item") or {}).get("results") or []
                except (ValueError, AttributeError):
                    continue
                url = next((r.get("url") for r in rows if isinstance(r, dict) and r.get("ref_id") == ref and gate.web_host(r.get("url"))), "")
                if url:
                    return url
    except OSError:
        pass
    return ""


class Codex:
    """One conversation. Keep a clean chat server briefly between adjacent messages."""

    def __init__(self, route, req, emit, sid, history, cwd):
        self.route, self.req, self.emit, self.sid, self.cwd = route, req, emit, sid, cwd
        self.steps, self.kid_steps, self.kid_said = {}, {}, {}       # shown web steps; child thread -> its Agent step, -> its last words
        self.links = {}                         # (thread, Codex's number of a search result) -> its web address
        self.marks, self.pages = {}, []         # web call -> (its thread's record, size before it ran); opened pages whose text is awaited
        self.told = self.read_to = 0            # rows and bytes of the gate's record already looked at for refusals
        self.thread = history.get("thread") or ""
        self.inherited = history.get("connectors") or []
        self.role = "judge"
        self.size = int(history.get("input") or 0) if self.thread else 0      # the thread's last measured input tokens
        self.app, self.incoming = None, lambda: []
        self.settings = req.settings
        self.question = req.tools is not None and not (set(req.tools) - {"Read", "WebSearch", "WebFetch"})
        self.helpers = False

    def save(self):
        if self.req.persist and self.thread:
            store.save_session(self.sid, {"provider": self.route.provider, "runtime": "codex", "thread": self.thread,
                                          "connectors": getattr(self, "inherited", []), "input": getattr(self, "size", 0)})

    _warm = _folder = log = groups = None
    bg: dict = {}               # background commands of this server: item id -> its unified exec process id (approved only)
    reaped: dict = {}
    marks, links, kid_calls, kid_names, pages = {}, {}, {}, {}, ()
    last_input = size = 0
    recovery = None

    def stop(self):
        self._warm = None
        first = None
        if self.groups:
            self.groups.scan()      # what the server leads now, before it goes
            first = self.groups.end()
        if self.app:
            self.app.stop()
        if self.groups:
            last = self.groups.end()            # anything it started while being stopped
            self.reaped, self.groups, self.bg = {**first, "left": last["left"], "after_server": last["ended"]}, None, {}
            if self.reaped["left"]:
                print(f"Codex background commands still running after stop: {self.reaped['left']}", file=sys.stderr)
        if self._folder:
            self._folder.cleanup()
            self._folder = None

    def idle(self, pending):
        """Only between messages: the warm server is let go. No compaction here: on a chat thread it frees almost nothing
 (the system prompt and every user message stay) and cost ~36 s each; a full thread is renewed instead (turn)."""
        if self._warm:
            self.stop()

    def renew(self, prompt: str) -> str:
        """PROMPT on a new thread when the chat thread is too full to answer without compacting; else PROMPT unchanged."""
        if self.size < RENEW_AT or not self.thread:
            return prompt
        past = (carry(self.log) if self.log else "") or self.recovery
        if not past:
            return prompt
        print(f"Codex chat thread renewed at {self.size} input tokens", file=sys.stderr)
        self.thread, self.size, self.recovery = "", 0, None
        where = f" The whole conversation is logged in {self.log}: read it there when he refers to something earlier." if self.log else ""
        return (f"[Runtime: this conversation goes on in a fresh session so replies stay fast; nothing was lost.{where} "
                f"Last exchanges:\n{past}]\n\n{prompt}")

    def servers(self) -> list:
        """The connectors Codex can take; of two it would spell alike only the first, so the gate always knows which is meant."""
        out = {}
        for name in self.req.mcp:
            if re.fullmatch(r"[A-Za-z0-9_-]+", name) and "__" not in name:
                out.setdefault(gate.codex_name(name), name)
        return list(out.values())

    def flags(self, state: Path, sandbox: str, proven: bool) -> list:
        req, out = self.req, base_flags(sandbox, self.helpers)
        search = proven and "search" in self.route.caps and (req.tools is None or {"WebSearch", "WebFetch"} & set(req.tools))
        out += ["-c", f"web_search={toml('live' if search else 'disabled')}"]
        bare = os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS") == "1"
        out += ["-c", f"project_doc_max_bytes={0 if bare else 200000}", "-c", 'project_doc_fallback_filenames=["CLAUDE.md"]']
        if self.question:
            out += ["--disable", "shell_tool"]
        elif proven:
            for name in self.servers():
                out += ["-c", f"mcp_servers.{name}={toml(server(req.mcp[name], name))}"]
        if self.route.key:
            out += ["-c", f"model_providers.{KEYED}=" + toml({"name": "OpenAI", "base_url": store.catalog.PROVIDERS["openai"]["openai_url"], "env_key": KEY_ENV,
                                                              "wire_api": "responses", "request_max_retries": 2, "stream_max_retries": 2,      # its own five of five minutes are half an hour of silence
                                                              "stream_idle_timeout_ms": int(os.environ.get("API_TIMEOUT_MS") or 120000)})]
        return out + hook_flags(state)

    def turn(self, prompt: str):
        """One turn: (text, error text or "", structured answer or None, usage)."""
        asked = set(self.req.tools or ())
        other = asked - {"Read", "WebSearch", "WebFetch", "Bash", "Write", "Edit"} - ({"Agent", "Task"} if "subagents" in self.route.caps else set())
        if other:
            return "", f"{', '.join(sorted(other))} is not available with Codex", None, {}
        from .runtime import scope
        self.req.mcp = scope(self.req, self.role, self.cwd, prompt, self.inherited)
        proven = self.question or prove(self.route.bin)
        if self.question or not proven:
            self.req.mcp = {}
        elif self.role == "chat":
            self.inherited = self.servers()
        sandbox = "danger-full-access" if proven and not self.question else "read-only"
        self.helpers = bool(sandbox == "danger-full-access" and "subagents" in self.route.caps
                            and (self.req.tools is None or asked & {"Agent", "Task"}) and helpers_proven(self.route.bin))
        chat = self.req.streaming and self.req.persist and self.req.usage_source == "chat" and proven
        key = (stamp(self.route.bin), sandbox, self.thread, tuple(sorted(self.servers())), self.helpers) if chat else None
        reuse = bool(key and key == self._warm and self.app.proc.poll() is None)
        if chat:
            prompt = self.renew(prompt)
        if not reuse:
            self.stop()
            self._folder = tempfile.TemporaryDirectory(prefix="tenthlegion-codex-")
        tmp = self._folder.name
        self._warm = None
        self.told = self.read_to = 0
        self.steps, self.kid_steps, self.kid_said, self.kid_calls, self.kid_names = {}, {}, {}, {}, {}
        self.marks, self.pages = {}, []
        try:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            tools = gate.limits({"gates"} if proven else set(), self.req.tools)
            store.write_private(state, {"settings": self.settings, "cwd": self.cwd, "session": self.sid, "record": str(rec),
                                        "tools": None if tools is None else sorted(tools), "owner": os.getpid(), "servers": self.servers(),
                                        "helpers": self.helpers})
            env = {k: v for k, v in os.environ.items() if k not in ("CODEX_API_KEY", "OPENAI_API_KEY", KEY_ENV)}
            if self.route.key:
                env[KEY_ENV] = self.route.key
            if not proven:
                prompt = ("[AI Legion: the safety checks could not be verified with this version of Codex, so this run can only "
                          "read. Say so if the task needs more.]\n\n" + prompt)
            if not reuse:
                self.app = AppServer(self.route.bin, self.flags(state, sandbox, proven), self.cwd, env)
            self._ready = reuse
            self.last_input = 0
            try:
                text, error, usage = self.talk(prompt, sandbox, rec)
            except Lost:
                raise
            except RpcError as e:
                stage = getattr(e, "discovery_stage", "")
                suffix = f" ({stage})" if stage else ""
                text, error, usage = "", self.why({"message": f"Codex: {e}{suffix}"}), {}
            # No live hook credentials between requests, no old approvals on the next turn.
            if chat and text and not error and not rec.exists() and not self._used_tool:
                state.unlink()
                self._warm = (*key[:2], self.thread, *key[3:])
        finally:
            self.refused(rec)
            if not self._warm:
                self.stop()
        self.save()
        if not error and not text:
            error = f"Codex ended without an answer. {self.app.tail()}"
        answer = structured(text, self.req.schema) if self.req.schema and not error else None
        if self.req.schema and not error and answer is None:
            # A completed turn can still contain prose instead of the requested object.
            return "", "Codex returned an invalid structured response.", None, usage
        return text, store.redact(error), answer, usage

    def talk(self, prompt: str, sandbox: str, rec: Path):
        """Opens the conversation, sends the message, shows what comes back: (text, error, usage)."""
        self._submitted = self._used_tool = False
        self._initialized = getattr(self, "_ready", False)
        # Discovery refusals are retried once inside Startup; a lost answer after submission is never resent.
        try:
            return self._begin(prompt, sandbox, rec)
        except RpcError as exc:
            if isinstance(exc, Lost) and not self._submitted and self.recovery is not None and self.thread:
                past, self.recovery, self.thread = self.recovery, None, ""
                if past:
                    prompt = f"[Runtime: this is a fresh session. Last exchanges:\n{past}]\n\n{prompt}"
                return self._begin(prompt, sandbox, rec)
            raise

    def _begin(self, prompt, sandbox, rec):
        app, req = self.app, self.req
        if not self._initialized:
            app.hello()
            self._initialized = True
        startup = Startup(self.role)
        if not self.route.key:
            who = read_account(app, self.role, startup)
            if not who.get("account") and who.get("requiresOpenaiAuth", True):
                return "", i18n.t("ai.error.codex_login"), {}
        self.thread = open_thread(app, {"cwd": self.cwd, "model": self.route.pick(req.model), "sandbox": sandbox,
                                        "modelProvider": KEYED if self.route.key else "openai", "developerInstructions": req.system or ""},
                                  self.thread, keep=req.persist, own=self.servers(), startup=startup, helpers=self.helpers)
        self.save()
        given = [{"type": "localImage", "path": p} for p in (images_in(prompt) if req.tools is None or "Read" in req.tools else [])]
        wanted = req.effort
        level = effort.DEFAULT
        if wanted in effort.LEVELS[1:]:
            model = self.route.pick(req.model)
            rows = app.ask("model/list").get("data") or []
            selected = next((m for m in rows if (m.get("model") == model if model else m.get("isDefault"))), {})
            levels = [v.get("reasoningEffort") for v in selected.get("supportedReasoningEfforts") or []]
            level = effort.supported(wanted, levels or ["medium", "high"])
        more = {"effort": level,
                **({"summary": "auto"} if self.emit.lines else {}),        # its own account of its reasoning: Codex sends none unasked
                **({"outputSchema": strict(req.schema)} if req.schema else {})}
        usage, said = {}, [{"type": "text", "text": prompt}, *given]
        while True:
            self._submitted = True
            turn = app.ask("turn/start", {"threadId": self.thread, "input": said, **more})["turn"]["id"]
            try:
                text, error, missed = self.follow(turn, rec, usage)
            finally:
                self.show_pages(last=True)
            if error or not missed:
                return text, error, usage
            # A late message starts another turn. Do not inherit the previous task's exception.
            more["effort"] = effort.DEFAULT
            said = [{"type": "text", "text": "\n\n".join(missed)}]

    def follow(self, turn: str, rec: Path, usage: dict):
        """One turn to its end: (text, error, messages that came too late to join it). With helpers on, the turn ends only
 once every child turn it started has ended, and each child's commands, edits and connector calls are checked against
 the gate's record like the parent's own; a run that stops with a child still running stops the child with it."""
        app, text, ran, live, sent, open_, quiet, began = self.app, "", {}, {}, {}, set(), 0, False
        foreground = {}
        kids, family, ended = {}, set(), None       # running child turns, every child turn of this turn, the parent's held outcome
        stream = CommandOutput(self.emit) if self.role == "dispatch" else None
        away = None             # (since when, the error) while it waits for the network
        while True:
            if away and time.monotonic() - away[0] >= OFFLINE_S:
                self.stop()
                return text, self.why(away[1]), []
            for m in (self.incoming() if ended is None else ()):
                sent[app.send("turn/steer", {"threadId": self.thread, "expectedTurnId": turn, "input": [{"type": "text", "text": m}]})] = m
            ev = app.next(BEAT_S)
            self.refused(rec)
            self.show_pages()
            if self.groups and time.monotonic() - self._scanned >= 5:
                self.track(app)
            if ev is None:
                quiet += 0 if open_ else BEAT_S         # beats, not the clock: this Mac may pause the whole run
                if quiet >= (STUCK_S if began else SILENT_S):                   # its own limit begins only once the service has begun to answer
                    self.stop()
                    return text, f"API Error: no answer within {STUCK_S if began else SILENT_S:g} s", []
                continue
            quiet = 0
            if ev is END:
                return text, f"Codex ended before it was done. {app.tail()}", []
            kind, p = ev.get("method"), ev.get("params") or {}
            item = p.get("item") or {}
            # Reading a background command's output: only an approved one this server started, never typing into it.
            if kind == "item/commandExecution/terminalInteraction" and not self.poll_ok(p):
                self.stop()
                return text, i18n.t("ai.error.own_tool", name="Codex"), []
            where, at = p.get("threadId"), p.get("turnId")
            child = self.helpers and where not in (None, getattr(self, "thread", None))
            if child and kind in ("turn/started", "turn/completed"):
                one = p.get("turn") or {}
                if kind == "turn/started" and one.get("rootTurnId") == turn and one.get("id"):
                    kids[one["id"]], began = where, True
                    family.add((where, one["id"]))
                elif (where, one.get("id")) in family:
                    kids.pop(one.get("id"), None)
                    mine = lambda keys: [k for k in keys if isinstance(k, tuple) and k[0] == where]      # noqa: E731
                    if (any(k not in self.bg for k in mine(foreground))
                            or any(ran.get(k) == "Bash" and k not in self.bg for k in mine(open_))):
                        self.stop()
                        return text, i18n.t("ai.error.own_tool", name="Codex"), []
                    self.kid_done(where, one)
                    if ended is not None and not kids:
                        return ended
                continue
            # A late or foreign notification cannot change the parent turn or its approvals.
            if not child and (where not in (None, getattr(self, "thread", None)) or at not in (None, turn)):
                continue
            blocked = False
            if kind in ("item/started", "item/completed"):
                raw = item.get("id")
                key = (where, raw) if child else raw
                source = item.get("source", "agent")
                blocked = item.get("type") in ("collabAgentToolCall", "subAgentActivity") and not self.helpers
                if item.get("type") == "commandExecution" and source == "unifiedExecStartup":
                    # A startup notification can describe a normal foreground command.
                    command = item.get("command")
                    blocked = (not self.thread or (at is None if child else (where != self.thread or at != turn))
                               or not raw or not command)
                    if kind == "item/started":
                        blocked = blocked or key in ran or not self.approved_start(rec, raw, command)
                        if not blocked:
                            foreground[key] = command
                            if item.get("processId"):
                                self.bg = {**self.bg, key: str(item["processId"])}
                                self.track(app)
                    else:
                        blocked = blocked or foreground.pop(key, None) != command
                elif key in foreground or item.get("type") == "commandExecution" and source != "agent":
                    blocked = True
                if item.get("type") == "commandExecution":
                    blocked = blocked or not raw or (kind == "item/completed" and item.get("status") == "inProgress")
            if kind == "turn/completed" and (p.get("turn") or {}).get("id") in (None, turn):
                # An approved background command may outlive its turn; stop ends it with the run. A child's are its own.
                blocked = (any(not isinstance(k, tuple) and k not in self.bg for k in foreground)
                           or any(ran.get(k) == "Bash" and not isinstance(k, tuple) and k not in self.bg for k in open_))
            if blocked:
                self.stop()
                return text, i18n.t("ai.error.own_tool", name="Codex"), []
            if ev.get("id") in sent and not ev.get("error"):
                del sent[ev["id"]]
            elif kind == "item/commandExecution/outputDelta":
                key = p.get("itemId")
                if (stream and not child and key in open_ and ran.get(key) == "Bash"
                        and p.get("threadId") == self.thread and p.get("turnId") == turn):
                    stream.add(key, p.get("delta"))
            elif kind == "item/agentMessage/delta":
                say, key = "text", p.get("itemId")
                if child:
                    continue            # shown whole under its own step once said, never in the reply
                if key not in live:
                    live[key] = self.emit.open(say)
                self.emit.delta(live[key], say, p.get("delta") or "")
            elif kind == "thread/tokenUsage/updated":
                last = (p.get("tokenUsage") or {}).get("last") or {}
                if not child:
                    self.last_input = last.get("inputTokens") or self.last_input
                    self.size = self.last_input
                counts = self.usage(last)
                if self.req.usage_source and any(counts.values()):
                    from core import tokens
                    tokens.note(self.req.usage_source, counts, self.route.model or "codex", (where if self.kept() else "") if child else self.kept())
                for k, v in counts.items():
                    usage[k] = usage.get(k, 0) + v
            elif kind == "error" and not child:
                e = p.get("error") or {}
                if "waiting for network" in (e.get("message") or ""):
                    away = away or (time.monotonic(), e)
                if not p.get("willRetry") or status(e) == 401:      # a refused key stays refused: no 40 s of retries
                    if kids:
                        self.stop()
                    return text, self.why(e), []
            elif kind == "turn/completed":
                if (p.get("turn") or {}).get("id") not in (None, turn):
                    continue
                state = (p.get("turn") or {}).get("status")
                if (p.get("turn") or {}).get("error") or state in ("failed", "interrupted", "cancelled"):
                    if kids:            # the parent stopped: its children stop with it
                        self.stop()
                    if (p.get("turn") or {}).get("error"):
                        return text, self.why(p["turn"]["error"]), []
                    return text, f"Codex turn {state}", []
                ended = (text, "", list(sent.values()))
                if not kids:
                    return ended
            elif kind in ("item/started", "item/completed") and item:
                away = None
                if (stream and not child and kind == "item/completed" and item.get("type") == "commandExecution"
                        and key in open_ and ran.get(key) == "Bash"
                        and p.get("threadId") == self.thread and p.get("turnId") == turn):
                    stream.finish(key, item.get("aggregatedOutput"),
                                  success=item.get("status") == "completed" and item.get("exitCode") == 0)
                (open_.add if kind == "item/started" else open_.discard)(key)
                began = began or item.get("type") != "userMessage"
                gated = MARK.get(item.get("type"))
                if gated == "spawn" and item.get("kind") != "started":
                    gated = None            # word of a child already running: its own calls are what is checked
                if item.get("type") == "subAgentActivity" and item.get("agentPath") and item.get("agentThreadId") != self.thread:
                    self.kid_names = {**self.kid_names, item["agentThreadId"]: item["agentPath"].rsplit("/", 1)[-1]}
                word = kind == "item/completed" and item.get("type") == "subAgentActivity" and item.get("kind") == "interacted"
                shows = gated or word or kind == "item/completed" and item.get("type") in ("agentMessage", "reasoning")
                parent = (self.under(where, where in kids.values()) if shows else self.kid_steps.get(where)) if child else None
                if gated and key not in ran:
                    self._used_tool = True
                    ran[key] = gated
                    if (not self.vouched(rec, ran) or gated == "apply_patch" and not self.open_paths(item, rec)
                            or gated in BY_ID and not self.approved(rec, raw, gated)):
                        self.stop()
                        return text, i18n.t("ai.error.own_tool", name="Codex"), []
                    if child:
                        self.kid_calls = {**self.kid_calls, where: self.kid_calls.get(where, 0) + 1}
                    if gated == "webrun":
                        self.marks = {**self.marks, raw: self.record(where or self.thread)}
                    self.show(item, rec, parent, where or self.thread)
                if gated == "helper" and item.get("tool") == "spawnAgent":
                    for kid in item.get("receiverThreadIds") or []:
                        self.kid_steps[kid] = raw
                if word and (parent or not child):
                    self.word(item, parent)
                if kind == "item/completed":
                    if child and item.get("type") == "agentMessage" and item.get("text"):
                        self.kid_said[where] = item["text"]
                        if parent:
                            self.emit.text(item["text"], parent=parent)
                    if item.get("type") == "reasoning" and (parent or not child):
                        self.thought(item, parent)
                    if item.get("type") == "agentMessage" and item.get("text") and not child:
                        text = item["text"]
                        if raw not in live:
                            self.emit.delta(self.emit.open("text"), "text", text)
                        self.emit.text(text)
                    elif gated and gated not in ("helper", "spawn"):
                        self.done(item, parent, where or self.thread)

    def poll_ok(self, p: dict) -> bool:
        """A terminal interaction is only a read (no input) of an approved background command of this thread and server,
 or, with helpers on, of one a child of this run started (keyed by its thread)."""
        key, where = p.get("itemId"), p.get("threadId")
        key = key if where == self.thread else (where, key) if getattr(self, "helpers", False) and where and key else None
        return (p.get("stdin") == "" and bool(key) and key in self.bg and str(p.get("processId") or "") == self.bg[key]
                and bool(self.thread))

    _scanned = 0.0

    def track(self, app):
        """Records the process groups of the server's background commands (bgexec), for stop and the reaper."""
        if not self.groups and self._folder:
            self.groups = bgexec.Groups(app.proc.pid, self._folder.name)
        if self.groups:
            self.groups.scan()
        self._scanned = time.monotonic()

    def approved_start(self, rec, key, command):
        rows = [r for r in self.rows(rec) if r.get("id") == key]
        if len(rows) != 1 or rows[0].get("tool") != "Bash" or rows[0].get("denied", True):
            return False
        data = rows[0].get("input")
        raw = data.get("command") if isinstance(data, dict) else None
        if not isinstance(raw, str) or not raw:
            return False
        # Codex displays the shell argv with POSIX quoting. Never evaluate or
        # normalize the received command: only reproduce the approved argv.
        quoted = shlex.quote(raw)
        if command == raw or any(command == f"/bin/{shell} {flag} {quoted}"
                                 for shell in ("zsh", "bash", "sh") for flag in ("-c", "-lc")):
            return True
        # Codex 0.169 shows a command holding a single quote in double quotes (/bin/zsh -lc "grep 'x' f"): read back
        # the displayed argv (split only, never run) and match it exactly, else every quoted command ended the job.
        try:
            argv = shlex.split(command)
        except ValueError:
            return False
        return len(argv) == 3 and argv[0] in ("/bin/zsh", "/bin/bash", "/bin/sh") and argv[1] in ("-c", "-lc") and argv[2] == raw

    def why(self, e: dict) -> str:
        """A failure in words that say what to do; Codex's own words when there is nothing to add."""
        info, own = e.get("codexErrorInfo"), e.get("additionalDetails") or e.get("message") or "unknown error"
        if faults.discovery(own):
            return own
        if status(e) is None and faults.kind(own) in faults.NETWORK:
            own = f"API Error: Connection error. {own}"         # Claude Code's form: the caller keeps the message when this Mac is offline
        if self.route.key:
            return own
        if info == "usageLimitExceeded":
            return f"Usage limit reached{self.until()}. {e.get('message') or ''}".strip()
        if info == "unauthorized" or status(e) == 401:
            return i18n.t("ai.error.codex_login")
        return own

    def until(self) -> str:
        """When a used-up plan is open again, by the user's clock ("" when Codex does not say)."""
        try:
            lim = self.app.ask("account/rateLimits/read", timeout=15).get("rateLimits") or {}
        except RpcError:
            return ""
        ends = [w["resetsAt"] for w in (lim.get("primary"), lim.get("secondary")) if w and w.get("usedPercent", 0) >= 100 and w.get("resetsAt")]
        return f", open again ({datetime.fromtimestamp(max(ends), localtz.zone()):%m-%d %H:%M} {localtz.abbr()})" if ends else ""

    @staticmethod
    def rows(rec: Path) -> list:
        try:
            return [json.loads(x) for x in rec.read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError):
            return []

    def refused(self, rec: Path):
        """Shows each call the gate refused as a step with the refusal: Codex itself reports no item for it, so a blocked
 command was seen by nobody, not in the terminal and not by the supervisor (12/28)."""
        if not rec or not self.emit.lines:
            return
        try:
            size = rec.stat().st_size
        except OSError:
            return
        if size == self.read_to:
            return
        self.read_to, rows = size, self.rows(rec)
        fresh, self.told = rows[self.told:], max(self.told, len(rows))
        for row in fresh:
            if not row.get("denied"):
                continue
            calls = gate.codex_calls({"tool_name": row.get("tool"), "tool_input": row.get("input")}, self.cwd, self.servers(), True)
            parent = self.kid_steps.get(row.get("agent"))
            more = {"parent": parent} if parent else {}
            for name, inp in (calls or [(str(row.get("tool") or "?"), {})]):
                tid = f"codex-refused-{uuid.uuid4().hex}"
                self.emit.tool(tid, name, shown(inp), **more)
                self.emit.tool_result(tid, row["denied"], True, **more)

    def approved(self, rec: Path, key, kind: str):
        """The gate's record of the web call or new helper with this very id, None when it was never let through."""
        return next((r for r in self.rows(rec) if key and r.get("id") == key and not r.get("denied", True)
                     and (r["tool"] == "webrun" if kind == "webrun" else str(r["tool"]).endswith(gate.SPAWN))), None)

    def vouched(self, rec: Path, ran: dict) -> bool:
        """Every call Codex started has an approval in the gate's record."""
        ok = [("mcp" if str(r["tool"]).startswith("mcp__") else "helper" if gate.HELPER.search(str(r["tool"])) else r["tool"])
              for r in self.rows(rec) if not r["denied"]]
        return all(list(ran.values()).count(k) <= ok.count(k) for k in set(ran.values()) - set(BY_ID))

    def open_paths(self, item, rec: Path) -> bool:
        """Every file of a finished edit was in a patch the gate let through."""
        ok = {gate.true_path(i["file_path"], self.cwd) for r in self.rows(rec) if r["tool"] == "apply_patch" and not r["denied"]
              for _, i in gate.patch_calls((r["input"] or {}).get("command") or "", self.cwd)}
        return all(gate.true_path(c.get("path") or "", self.cwd) in ok for c in item.get("changes") or [])

    def thought(self, item, parent=None):
        """A finished reasoning item's summary, as a thinking step. Its `content` is the raw reasoning and is never read."""
        said = "\n\n".join(str(x).strip() for x in item.get("summary") or [] if isinstance(x, str) and x.strip())
        if said:
            self.emit.summary(said, parent)

    def address(self, ref: str, thread) -> str:
        """The web address behind Codex's number of an earlier result (turn0search0): from the results this run saw, else
 from the thread's own record (a resumed thread); the number itself when neither knows it."""
        if not gate.WEB_REF.fullmatch(ref):
            return ref
        for where in dict.fromkeys((thread, self.thread)):
            url = self.links.get((where, ref))
            if not url:
                path, _ = self.record(where)
                url = cited(path, ref) if path else ""
            if url:
                self.links = {**self.links, (where, ref): url}
                return url
        return ref

    def show(self, item, rec: Path, parent=None, thread=None):
        tid, kind = item.get("id"), item["type"]
        more = {"parent": parent} if parent else {}
        if kind == "webSearch":
            self.steps[tid] = [(f"{tid}-{n}", *call) for n, call in enumerate(gate.web_calls(self.approved(rec, tid, "webrun")["input"]) or [])]
            for step, name, inp in self.steps[tid]:
                if name == "WebFetch":
                    inp = {**inp, "url": self.address(inp["url"], thread)}
                self.emit.tool(step, name, shown(inp), **more)
            return
        if kind == "subAgentActivity" or kind == "collabAgentToolCall":
            if kind == "collabAgentToolCall" and item.get("tool") != "spawnAgent":
                return
            asked = (self.approved(rec, tid, "spawn") or {}).get("input") or {"message": item.get("prompt") or ""}
            if item.get("agentThreadId"):
                self.kid_steps[item["agentThreadId"]] = tid
            call = gate.spawned(asked)[1]
            if call["prompt"] == gate.SEALED:
                call["prompt"] = i18n.t("ai.codex.sealed_task")
            self.emit.tool(tid, "Agent", shown(call), **more)
            return
        if kind == "commandExecution":
            m = re.fullmatch(r"\S*/(?:zsh|bash|sh) -l?c (.*)", item.get("command") or "", re.S)
            try:
                cmd = shlex.split(m.group(1))[0] if m else item.get("command") or ""
            except (ValueError, IndexError):
                cmd = item.get("command") or ""
            self.emit.tool(tid, "Bash", {"command": cmd}, **more)
        elif kind == "mcpToolCall":
            self.emit.tool(tid, f"mcp__{item.get('server')}__{item.get('tool')}", item.get("arguments") or {}, **more)
        else:
            paths = [c.get("path") for c in item.get("changes") or []]
            known = {os.path.realpath(i["file_path"]): (n, i) for r in self.rows(rec) if r["tool"] == "apply_patch" and not r["denied"]
                     for n, i in gate.patch_calls((r["input"] or {}).get("command") or "", self.cwd)}
            for n, p in enumerate(paths):
                name, inp = known.get(os.path.realpath(p or ""), ("Edit", {"file_path": p, "old_string": "", "new_string": ""}))
                self.emit.tool(f"{tid}-{n}", name, inp, **more)

    def word(self, item, parent=None):
        """A message between this run's agents, as Claude Code's SendMessage. Codex tells who it went to and seals what it says."""
        step, more = f"codex-word-{uuid.uuid4().hex}", {"parent": parent} if parent else {}
        to = str(item.get("agentPath") or "").rstrip("/").rsplit("/", 1)[-1]
        self.emit.tool(step, "SendMessage", {"to": "main" if to in ("", "root") else to, "message": i18n.t("ai.codex.sealed_word")}, **more)
        self.emit.tool_result(step, "", False, **more)

    def under(self, thread, running: bool):
        """The Agent step a child's item belongs to. A helper given more work after it had ended gets a step of its own again."""
        if thread not in self.kid_steps and running and self.kid_names.get(thread):
            step = f"codex-again-{uuid.uuid4().hex}"
            self.kid_steps[thread] = step
            self.emit.tool(step, "Agent", {"description": self.kid_names[thread], "prompt": i18n.t("ai.codex.sealed_task"), "subagent_type": "codex"})
        return self.kid_steps.get(thread)

    def kid_done(self, thread, turn):
        """A child's turn ended: its Agent step closes with its last words, as Claude Code shows a finished helper."""
        step = self.kid_steps.pop(thread, None)
        if step:
            bad = bool(turn.get("error")) or turn.get("status") in ("failed", "interrupted", "cancelled")
            took = turn.get("durationMs")
            detail = {"totalToolUseCount": self.kid_calls.get(thread, 0), **({"totalDurationMs": took} if took else {})}
            self.kid_calls = {k: n for k, n in self.kid_calls.items() if k != thread}
            self.emit.tool_result(step, self.kid_said.pop(thread, "") or str(turn.get("status") or ""), bad, detail)

    def done(self, item, parent=None, thread=None):
        tid, kind = item.get("id"), item["type"]
        more = {"parent": parent} if parent else {}
        if kind == "webSearch":
            found = [" ".join(str(r.get(k) or "") for k in ("title", "url", "snippet")).strip()[:600] for r in item.get("results") or [] if isinstance(r, dict)]
            sure = bool(item.get("action") or found)            # a finished item alone does not say that it ran
            steps, (path, size) = self.steps.pop(tid, []), self.marks.pop(tid, (None, 0))
            kept = [r for r in item.get("results") or [] if isinstance(r, dict)]
            self.links = {**self.links, **{(thread, r["ref_id"]): r["url"] for r in kept if r.get("ref_id") and gate.web_host(r.get("url"))}}
            rows = [{"title": str(r.get("title") or ""), "url": r["url"]} for r in kept if gate.web_host(r.get("url"))]
            views = [(r["ref_id"], line) for r, line in zip(kept, found) if re.fullmatch(r"turn\d+view\d+", str(r.get("ref_id")))]
            opened = [step for step, name, _ in steps if name == "WebFetch"]
            awaited = dict(zip(opened, views)) if path and len(opened) == len(views) else {}
            for step, name, inp in steps:
                said = "\n".join(found[:10]) or i18n.t("ai.codex.web_read" if sure else "ai.error.web_unverified")
                if step in awaited:
                    ref, own = awaited[step]
                    self.pages.append((step, ref, path, size, own, more, time.monotonic() + PAGE_S))
                else:
                    detail = {"query": inp.get("query"), "results": [{"content": rows}]} if name == "WebSearch" and rows else None
                    self.emit.tool_result(step, said, not sure, detail, **more)
            self.show_pages()
            return
        bad = item.get("status") in ("failed", "declined")
        if kind == "commandExecution":
            out = item.get("aggregatedOutput") or ""
            code = item.get("exitCode")
            failed = item.get("status") != "completed" or type(code) is not int or code != 0
            self.emit.tool_result(tid, out, failed, {"stdout": out, "stderr": ""}, **more)
        elif kind == "mcpToolCall":
            result, error = item.get("result"), item.get("error")
            res = result if isinstance(result, dict) else {}
            content = res.get("content", [])
            valid = (isinstance(content, list) and all(isinstance(c, dict) and
                     isinstance(c.get("text", ""), str) for c in content)
                     and ("content" in res or res.get("structuredContent") is not None))
            text = "\n".join(c.get("text", "") for c in content) if valid else ""
            message = error.get("message") if isinstance(error, dict) else None
            failed = (item.get("status") != "completed" or error is not None
                      or res.get("isError", False) not in (False, None) or not valid)
            self.emit.tool_result(tid, text or (message if isinstance(message, str) else ""), failed, **more)
        else:
            for n, _ in enumerate(item.get("changes") or []):
                self.emit.tool_result(f"{tid}-{n}", "Done" if not bad else "Failed", bad, **more)

    def record(self, thread) -> tuple:
        """(a kept thread's own record, its size now); (None, 0) when Codex keeps none."""
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        hits = sorted(home.glob(f"sessions/*/*/*/rollout-*-{thread}.jsonl")) if self.kept() and thread else []
        try:
            return (hits[-1], hits[-1].stat().st_size) if hits else (None, 0)
        except OSError:
            return None, 0

    def show_pages(self, last=False):
        """Closes the steps of opened pages with the page's text. Codex's finished item names only title, address and length;
 the text is written to the thread's record a moment later. Without it the step closes with what the item said."""
        waiting, self.pages = self.pages, []
        for page in waiting:
            step, ref, path, size, said, more, until = page
            text = page_text(path, size, ref)
            if text or last or time.monotonic() >= until:
                self.emit.tool_result(step, f"{said}\n{text}" if text else said, False, **more)
            else:
                self.pages.append(page)

    @staticmethod
    def usage(u: dict) -> dict:
        cached = u.get("cachedInputTokens") or 0
        return {"input_tokens": (u.get("inputTokens") or 0) - cached, "cache_read_input_tokens": cached,
                "output_tokens": u.get("outputTokens") or 0}

    def kept(self) -> str:
        """The thread whose rollout tokens.scan reads (its calls are not counted twice), "" for an ephemeral one."""
        return (getattr(self, "thread", "") or "") if getattr(self.req, "persist", False) else ""

    def compact(self, pending=lambda: False):
        """Run native compaction only on the actual open thread. No user turn is sent."""
        if not self._warm or not self.thread:
            return
        app = self.app
        app.send("thread/compact/start", {"threadId": self.thread})
        end = time.monotonic() + 90
        active = None
        while time.monotonic() < end:
            if pending():
                if active:
                    app.send("turn/interrupt", {"threadId": self.thread, "turnId": active})
                return
            ev = app.next(0.2)
            if ev is END or ev and ev.get("error"):
                raise RpcError("compact refused")
            if not ev:
                continue
            params = ev.get("params") or {}
            if params.get("threadId") != self.thread:
                continue
            method = ev.get("method")
            turn = params.get("turn") or {}
            if method == "turn/started":
                active = turn.get("id")
            elif active and method == "thread/tokenUsage/updated" and params.get("turnId") == active:
                from core import tokens
                tokens.note("chat", self.usage((params.get("tokenUsage") or {}).get("last") or {}), self.route.model or "codex", self.kept())
            elif active and method == "turn/completed" and turn.get("id") == active:
                if turn.get("error"):
                    raise RpcError("compact failed")
                self.last_input = 0
                return
        raise RpcError("compact timeout")


def shown(inp: dict) -> dict:
    """A call's input as the trace may show it: no saved key, no line that holds a credential."""
    return {k: display_result(v) if isinstance(v, str) else v for k, v in inp.items()}


class CommandOutput:
    """Read-only terminal preview of approved commands. Never forward partial secrets or escape sequences."""
    LIMIT = 8192

    def __init__(self, emit):
        self.emit = emit
        self.pending = {}
        self.received = {}
        self.left = self.LIMIT

    def add(self, key, delta):
        if not self.left or not isinstance(delta, str) or not delta:
            return
        part = delta[:self.left]
        self.received.setdefault(key, []).append(part)
        self.left -= len(part)
        whole, _, rest = (self.pending.pop(key, "") + part).rpartition("\n")
        self.pending[key] = rest
        self.publish(key, whole)

    def finish(self, key, output, *, success=False):
        """Only an exact successful aggregate can close an unterminated line."""
        pending = self.pending.pop(key, "")
        tail = "".join(self.received.pop(key, ()))
        if success and pending and output == tail and self.left:
            # Already charged when received. A full buffer may be truncated.
            self.publish(key, pending)
            return
        if not self.left or not isinstance(output, str) or not output or len(output) > self.LIMIT:
            return
        if not output.endswith(tail):
            return
        prefix = output[:len(output) - len(tail)]
        if success and pending == tail and tail and "\n" not in output and len(prefix) < self.left:
            # No line was emitted. Filter the whole result, never the suffix alone.
            self.left -= len(prefix)
            self.publish(key, output)
            return
        if not prefix or len(prefix) > self.left or (tail and not prefix.endswith("\n")):
            return
        self.left -= len(prefix)
        self.publish(key, prefix, recovered=True)

    def publish(self, key, whole, recovered=False):
        if not whole:
            return
        from core import vault
        safe = []
        for line in whole.split("\n"):
            if (not line or len(line) > 1024 or not line.isprintable() or vault.find(line)
                    or re.search(r"(?i)(password|secret|authorization|token|api[_-]?key|cookie|private key|bearer\s)", line)):
                continue
            safe.append(line)
        if safe:
            if recovered:
                safe.insert(0, i18n.t("ai.codex.earlier_output"))
            self.emit.line({"type": "terminal_output", "id": key, "text": store.redact("\n".join(safe))})


def read_account(app, role, startup=None):
    """Reserve time for inference within the default 60 s router deadline."""
    if role not in ("chat", "dispatch", "judge"):
        return app.ask("account/read")
    return (startup or Startup(role)).call(app.ask, "account/read", timeout=18)


# Codex filters the environment of stdio servers. Preserve only AI Legion's existing
# fenced transport. Values stay out of argv and never reach remote HTTP servers.
FENCE_ENV = ("TENTHLEGION_EGRESS_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy",
             "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy", "NODE_USE_ENV_PROXY")


def server(d: dict, name="") -> dict:
    """A Claude Code MCP server definition in Codex's terms."""
    if d.get("url"):
        return {"url": d["url"], **({"http_headers": d["headers"]} if d.get("headers") else {})}
    out = {k: d[k] for k in ("command", "args", "env") if d.get(k)}
    if os.environ.get("TENTHLEGION_EGRESS_PROXY") and d.get("command"):
        keys = FENCE_ENV
        if name == "agent-browser":
            keys += ("AUTO_BROWSER_APP", "TENTHLEGION_FENCE_DOOR")
            sandbox = os.environ.get("TENTHLEGION_FENCE_SANDBOX")
            if sandbox and os.environ.get("TENTHLEGION_FENCE_DOOR"):
                # ps must go through the existing restricted job door.
                shims = str(Path(sandbox).parent)
                env = dict(out.get("env") or {})
                path = env.get("PATH") or os.environ.get("PATH", os.defpath)
                out["env"] = {**env, "PATH": os.pathsep.join([shims, path])}
        out["env_vars"] = [key for key in keys if key in os.environ]
    return out


def strict(schema):
    """Codex's structured output wants every object closed and every property required."""
    if isinstance(schema, list):
        return [strict(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: strict(v) for k, v in schema.items()}
    if out.get("type") == "object" and isinstance(out.get("properties"), dict):
        out.update(additionalProperties=False, required=list(out["properties"]))
    return out
