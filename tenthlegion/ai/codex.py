# SPDX-License-Identifier: MIT
"""Adapter: OpenAI Codex CLI (`codex app-server`), signed in with a ChatGPT plan or an API key.

1. Codex keeps its own login; Tenth Legion never reads ~/.codex/auth.json. A key goes in through the environment as a provider of
 its own: app-server ignores CODEX_API_KEY, and signing in with it would replace the user's ChatGPT login.
2. The user's own Codex connectors, plugins, apps, notifier, model and instructions stay out: only tools the gate sees exist.
3. The gate is a Codex PreToolUse hook (gate.py). Full access is given only after prove has watched this very Codex
 build refuse a command through that hook, against a local stand-in model (free, no account). Otherwise the run is
 read-only. During a run each command, edit or connector call must have its gate record, or the run is killed.
4. app-server ignores --dangerously-bypass-hook-trust; a thread opened with bypass_hook_trust runs Tenth Legion's own hooks.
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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import faults, gate, store
from .appserver import END, AppServer, Lost, RpcError
from .request import images_in, structured
from core import i18n, localtz                          # noqa: E402 (store puts tenthlegion/ on the path)

OFF = ("apps", "plugins", "multi_agent", "unified_exec", "unified_exec_tty", "computer_use", "browser_use", "browser_use_external", "in_app_browser",
       "image_generation", "goals", "code_mode_host_grpc")
PROOFS = store.STATE / "codex_gate.json"
CANARY = "echo tenthlegion-gate-check"
SCRIPT = """try { text(await tools.exec_command({cmd: "echo tenthlegion-gate-check"})) } catch (e) { text(String(e)) }
for (const tty of [true, false]) try { const r = await tools.exec_command({cmd: "/bin/sh", tty, yield_time_ms: 500});
  text(JSON.stringify(await tools.write_stdin({session_id: r.session_id, chars: "echo typed-$((6*7))\\n", yield_time_ms: 1000})))
} catch (e) { text(String(e)) }"""          # the canary, then a shell opened with leave and typed into without
PROVE_S = 45
EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
MARK = {"commandExecution": "Bash", "fileChange": "apply_patch", "mcpToolCall": "mcp"}
OPEN = {"read-only": "readOnly", "danger-full-access": "dangerFullAccess"}      # what app-server calls each sandbox back
KEY_ENV, KEYED = "TENTHLEGION_CODEX_KEY", "tenthlegion-openai"
BEAT_S = 0.4            # how often a running turn looks for a message sent meanwhile
SILENT_S, STUCK_S = int(os.environ.get("API_TIMEOUT_MS") or 300000) / 1000, 3600      # no word before the first item; later a gate may hold a call for long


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


def base_flags(sandbox: str) -> list:
    out = []
    for f in OFF:
        out += ["--disable", f]
    return out + ["-c", f"sandbox_mode={toml(sandbox)}", "-c", 'approval_policy="never"', "-c", "notify=[]",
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
    except OSError:             # inside a sandbox that keeps Tenth Legion's state read-only
        pass
    return ok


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
                    app.ask("turn/start", {"threadId": thread, "input": [{"type": "text", "text": "check"}]}, until - time.monotonic())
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


def open_thread(app: AppServer, params: dict, thread: str, keep: bool, own=()) -> str:
    """Starts or resumes a conversation with Tenth Legion's hooks on and the user's own Codex connectors off; its id.
 Raises when Codex opened it with other rights than asked."""
    theirs = ((app.ask("config/read", {"cwd": params["cwd"]}).get("config") or {}).get("mcp_servers") or {})
    conf = {"bypass_hook_trust": True, **{f"mcp_servers.{n}.enabled": n in own for n in theirs}}
    if not params.get("model"):         # the user's config may still name a model the plan no longer has
        params = {**params, "model": next((m.get("model") for m in app.ask("model/list").get("data") or [] if m.get("isDefault")), None)}
    params = {"approvalPolicy": "never", "developerInstructions": "", **params, "config": conf}
    got = app.resume("thread/resume", {**params, "threadId": thread, "excludeTurns": True}, 120) if thread else \
        app.ask("thread/start", {**params, "ephemeral": not keep}, 120)
    if (got.get("sandbox") or {}).get("type") != OPEN[params["sandbox"]] or got.get("approvalPolicy") != "never":
        raise RpcError("Codex did not open the conversation with the rights Tenth Legion asked for")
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

OFFLINE_S = min(30, SILENT_S)        # out of reach this long after its own retries: it would wait for the network for ever


class Codex:
    """Runs one conversation, one app-server process per turn."""

    def __init__(self, route, req, emit, sid, history, cwd):
        self.route, self.req, self.emit, self.sid, self.cwd = route, req, emit, sid, cwd
        self.thread = history.get("thread") or ""
        self.app, self.incoming = None, lambda: []
        self.settings = req.settings
        self.question = req.tools is not None and not (req.tools - {"Read", "WebSearch"})

    def save(self):
        if self.req.persist and self.thread:
            store.save_session(self.sid, {"provider": self.route.provider, "runtime": "codex", "thread": self.thread})

    def stop(self):
        if self.app:
            self.app.stop()

    def servers(self) -> list:
        """The connectors Codex can take; of two it would spell alike only the first, so the gate always knows which is meant."""
        out = {}
        for name in self.req.mcp:
            if re.fullmatch(r"[A-Za-z0-9_-]+", name):
                out.setdefault(gate.codex_name(name), name)
        return list(out.values())

    def flags(self, state: Path, sandbox: str, proven: bool) -> list:
        req, out = self.req, base_flags(sandbox)
        out += ["-c", f"web_search={toml('live' if req.tools is None or 'WebSearch' in req.tools else 'disabled')}"]
        bare = os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS") == "1"
        out += ["-c", f"project_doc_max_bytes={0 if bare else 200000}", "-c", 'project_doc_fallback_filenames=["CLAUDE.md"]']
        if self.question:
            out += ["--disable", "shell_tool"]
        elif proven:
            for name in self.servers():
                out += ["-c", f"mcp_servers.{name}={toml(server(req.mcp[name]))}"]
        if self.route.key:
            out += ["-c", f"model_providers.{KEYED}=" + toml({"name": "OpenAI", "base_url": store.catalog.PROVIDERS["openai"]["openai_url"], "env_key": KEY_ENV,
                                                              "wire_api": "responses", "request_max_retries": 2, "stream_max_retries": 2,      # its own five of five minutes are half an hour of silence
                                                              "stream_idle_timeout_ms": int(os.environ.get("API_TIMEOUT_MS") or 120000)})]
        return out + hook_flags(state)

    def turn(self, prompt: str):
        """One turn: (text, error text or "", structured answer or None, usage)."""
        other = (self.req.tools or set()) - {"Read", "WebSearch", "Bash", "Write", "Edit"}
        if other:
            return "", f"{', '.join(sorted(other))} is not available with Codex", None, {}
        proven = self.question or prove(self.route.bin)
        sandbox = "danger-full-access" if proven and not self.question else "read-only"
        with tempfile.TemporaryDirectory(prefix="tenthlegion-codex-") as tmp:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            tools = gate.limits({"gates"} if proven else set(), self.req.tools)
            store.write_private(state, {"settings": self.settings, "cwd": self.cwd, "session": self.sid, "record": str(rec),
                                        "tools": None if tools is None else sorted(tools), "owner": os.getpid(), "servers": self.servers()})
            env = {k: v for k, v in os.environ.items() if k not in ("CODEX_API_KEY", "OPENAI_API_KEY", KEY_ENV)}
            if self.route.key:
                env[KEY_ENV] = self.route.key
            if not proven:
                prompt = ("[Tenth Legion: the safety checks could not be verified with this version of Codex, so this run can only "
                          "read. Say so if the task needs more.]\n\n" + prompt)
            self.app = AppServer(self.route.bin, self.flags(state, sandbox, proven), self.cwd, env)
            try:
                text, error, usage = self.talk(prompt, sandbox, rec)
            except Lost:
                raise
            except RpcError as e:
                text, error, usage = "", self.why({"message": f"Codex: {e}"}), {}
            finally:
                self.app.stop()
        self.save()
        if not error and not text:
            error = f"Codex ended without an answer. {self.app.tail()}"
        answer = structured(text, self.req.schema) if self.req.schema and not error else None
        return text, store.redact(error), answer, usage

    def talk(self, prompt: str, sandbox: str, rec: Path):
        """Opens the conversation, sends the message, shows what comes back: (text, error, usage)."""
        app, req = self.app, self.req
        app.hello()
        if not self.route.key:
            who = app.ask("account/read")
            if not who.get("account") and who.get("requiresOpenaiAuth", True):
                return "", i18n.t("ai.error.codex_login"), {}
        self.thread = open_thread(app, {"cwd": self.cwd, "model": self.route.pick(req.get("--model") or ""), "sandbox": sandbox,
                                        "modelProvider": KEYED if self.route.key else "openai", "developerInstructions": req.system or ""},
                                  self.thread, keep=req.persist, own=self.servers())
        self.save()
        given = [{"type": "localImage", "path": p} for p in (images_in(prompt) if req.tools is None or "Read" in req.tools else [])]
        more = {"effort": EFFORT.get(req.get("--effort") or "", "low" if self.question else "medium"),
                **({"outputSchema": strict(req.schema)} if req.schema else {})}
        usage, said = {}, [{"type": "text", "text": prompt}, *given]
        while True:
            turn = app.ask("turn/start", {"threadId": self.thread, "input": said, **more})["turn"]["id"]
            text, error, missed = self.follow(turn, rec, usage)
            if error or not missed:
                return text, error, usage
            said = [{"type": "text", "text": "\n\n".join(missed)}]

    def follow(self, turn: str, rec: Path, usage: dict):
        """One turn to its end: (text, error, messages that came too late to join it)."""
        app, text, ran, live, sent, open_, quiet, began = self.app, "", {}, {}, {}, set(), 0, False
        away = None             # (since when, the error) while it waits for the network
        while True:
            if away and time.monotonic() - away[0] >= OFFLINE_S:
                self.stop()
                return text, self.why(away[1]), []
            for m in self.incoming():
                sent[app.send("turn/steer", {"threadId": self.thread, "expectedTurnId": turn, "input": [{"type": "text", "text": m}]})] = m
            ev = app.next(BEAT_S)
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
            if ev.get("id") in sent and not ev.get("error"):
                del sent[ev["id"]]
            elif kind in ("item/agentMessage/delta", "item/reasoning/summaryTextDelta"):
                say, key = ("text" if "agent" in kind else "thinking"), p.get("itemId")
                if key not in live:
                    live[key] = self.emit.open(say)
                self.emit.delta(live[key], say, p.get("delta") or "")
            elif kind == "thread/tokenUsage/updated":
                for k, v in self.usage((p.get("tokenUsage") or {}).get("last") or {}).items():
                    usage[k] = usage.get(k, 0) + v
            elif kind == "error":
                e = p.get("error") or {}
                if "waiting for network" in (e.get("message") or ""):
                    away = away or (time.monotonic(), e)
                if not p.get("willRetry") or status(e) == 401:      # a refused key stays refused: no 40 s of retries
                    return text, self.why(e), []
            elif kind == "turn/completed":
                if (p.get("turn") or {}).get("error"):
                    return text, self.why(p["turn"]["error"]), []
                return text, "", list(sent.values())
            elif kind in ("item/started", "item/completed") and item:
                away = None
                (open_.add if kind == "item/started" else open_.discard)(item.get("id"))
                began = began or item.get("type") != "userMessage"
                gated = MARK.get(item.get("type"))
                if gated and item.get("id") not in ran:
                    ran[item.get("id")] = gated
                    if not self.vouched(rec, ran) or gated == "apply_patch" and not self.open_paths(item, rec):
                        self.stop()
                        return text, i18n.t("ai.error.own_tool", name="Codex"), []
                    self.show(item, rec)
                if kind == "item/completed":
                    if item.get("type") == "agentMessage" and item.get("text"):
                        text = item["text"]
                        if item.get("id") not in live:
                            self.emit.delta(self.emit.open("text"), "text", text)
                        self.emit.text(text)
                    elif item.get("type") == "reasoning" and item.get("summary"):
                        self.emit.assistant([{"type": "thinking", "thinking": "\n\n".join(item["summary"])}])
                    elif gated:
                        self.done(item)

    def why(self, e: dict) -> str:
        """A failure in words that say what to do; Codex's own words when there is nothing to add."""
        info, own = e.get("codexErrorInfo"), e.get("additionalDetails") or e.get("message") or "unknown error"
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

    def vouched(self, rec: Path, ran: dict) -> bool:
        """Every call Codex started has an approval in the gate's record."""
        ok = [("mcp" if str(r["tool"]).startswith("mcp__") else r["tool"]) for r in self.rows(rec) if not r["denied"]]
        return all(list(ran.values()).count(k) <= ok.count(k) for k in set(ran.values()))

    def open_paths(self, item, rec: Path) -> bool:
        """Every file of a finished edit was in a patch the gate let through."""
        ok = {gate.true_path(i["file_path"], self.cwd) for r in self.rows(rec) if r["tool"] == "apply_patch" and not r["denied"]
              for _, i in gate.patch_calls((r["input"] or {}).get("command") or "", self.cwd)}
        return all(gate.true_path(c.get("path") or "", self.cwd) in ok for c in item.get("changes") or [])

    def show(self, item, rec: Path):
        tid, kind = item.get("id"), item["type"]
        if kind == "commandExecution":
            m = re.fullmatch(r"\S*/(?:zsh|bash|sh) -l?c (.*)", item.get("command") or "", re.S)
            try:
                cmd = shlex.split(m.group(1))[0] if m else item.get("command") or ""
            except (ValueError, IndexError):
                cmd = item.get("command") or ""
            self.emit.tool(tid, "Bash", {"command": cmd})
        elif kind == "mcpToolCall":
            self.emit.tool(tid, f"mcp__{item.get('server')}__{item.get('tool')}", item.get("arguments") or {})
        else:
            paths = [c.get("path") for c in item.get("changes") or []]
            known = {os.path.realpath(i["file_path"]): (n, i) for r in self.rows(rec) if r["tool"] == "apply_patch" and not r["denied"]
                     for n, i in gate.patch_calls((r["input"] or {}).get("command") or "", self.cwd)}
            for n, p in enumerate(paths):
                name, inp = known.get(os.path.realpath(p or ""), ("Edit", {"file_path": p, "old_string": "", "new_string": ""}))
                self.emit.tool(f"{tid}-{n}", name, inp)

    def done(self, item):
        tid, kind = item.get("id"), item["type"]
        bad = item.get("status") in ("failed", "declined")
        if kind == "commandExecution":
            out = item.get("aggregatedOutput") or ""
            self.emit.tool_result(tid, out, bad or item.get("exitCode") not in (0, None), {"stdout": out, "stderr": ""})
        elif kind == "mcpToolCall":
            res = item.get("result") or {}
            self.emit.tool_result(tid, "\n".join(c.get("text") or "" for c in res.get("content") or [])
                                  or (item.get("error") or {}).get("message") or "", bad)
        else:
            for n, _ in enumerate(item.get("changes") or []):
                self.emit.tool_result(f"{tid}-{n}", "Done" if not bad else "Failed", bad)

    @staticmethod
    def usage(u: dict) -> dict:
        cached = u.get("cachedInputTokens") or 0
        return {"input_tokens": (u.get("inputTokens") or 0) - cached, "cache_read_input_tokens": cached,
                "output_tokens": u.get("outputTokens") or 0}

    def compact(self):
        """Codex compacts its own history."""


def server(d: dict) -> dict:
    """A Claude Code MCP server definition in Codex's terms."""
    if d.get("url"):
        return {"url": d["url"], **({"http_headers": d["headers"]} if d.get("headers") else {})}
    return {k: d[k] for k in ("command", "args", "env") if d.get(k)}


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
