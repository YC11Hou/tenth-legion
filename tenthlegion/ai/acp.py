# SPDX-License-Identifier: MIT
"""Adapter: the official programs of three subscriptions that speak the Agent Client Protocol over stdio.

 copilot GitHub Copilot CLI grok Grok CLI (SuperGrok / X Premium) muse Muse Code (Meta)

1. Each program keeps its own sign-in. Tenth Legion only asks whether a conversation opens; it never starts a sign-in, reads a
 credential or calls the service behind the program itself.
2. The program gets no tools of its own. Bash, Read, Write and Edit are Tenth Legion's (builtin.py), offered to it as one connector
 whose calls run in this process, behind gate.Gate. Muse Code cannot be limited to a connector, so it gets no tools at all.
3. prove runs that very setup against a stand-in model (acp_check.py, free, no account) which tries the program's own
 shell and a command the gate forbids. Until a build has passed, nothing is sent through it.
4. Any other tool that still starts ends the run.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shlex
import socket
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import store
from .appserver import END, AppServer, Lost, RpcError
from .builtin import TOOLS, Builtin
from .request import structured
from core import i18n                                   # noqa: E402 (store puts tenthlegion/ on the path)

BRIDGE = Path(__file__).with_name("bridge.py")
OURS = re.compile(r"(?:mcp__)?tenthlegion[-_]+(" + "|".join(TOOLS) + r"|mcp__[\w.-]+?__[\w.-]+)")
EXPOSED: set = set()      # connector tools this run put behind the tenthlegion connector (mcp__<server>__<tool>)
INIT = {"protocolVersion": 1, "clientInfo": {"name": "tenthlegion", "title": "Tenth Legion", "version": "1"},
        "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}
BILLED = ("XAI_API_KEY", "META_API_KEY", "GH_TOKEN", "GITHUB_TOKEN")        # a plan row never falls back to a key billed by use
SIGN_IN_S, CHECK_TTL = 20, 60
BEAT_S = 0.5
SILENT_S = int(os.environ.get("API_TIMEOUT_MS") or 300000) / 1000       # no thought, word or tool for this long: it will not answer
RETRIES = 4             # Grok asks a failing service again up to 50 times, half a minute apart at the end; its reason is told after this many
PROOFS = store.STATE / "acp_gate.json"
_signed: dict = {}


class Peer(AppServer):
    """One Agent Client Protocol program. Its permission questions are answered here: Tenth Legion's own tools yes, all else no."""
    TAIL, HEAD = (), {"jsonrpc": "2.0"}

    def __init__(self, name, program, flags, cwd, env):
        self.NAME = name
        super().__init__(program, flags, cwd, env)

    def reply(self, d):
        if d["method"] != "session/request_permission":
            return super().reply(d)
        p = d.get("params") or {}
        want = "allow_once" if ours(p.get("toolCall") or {}) else "reject_once"
        pick = next((o["optionId"] for o in p.get("options") or [] if o.get("kind") == want), None)
        return {"result": {"outcome": {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}}}

    @staticmethod
    def words(error):
        data = error.get("data")
        more = data.get("message") or data.get("details") if isinstance(data, dict) else data
        return ": ".join(dict.fromkeys(str(x) for x in (error.get("message"), more) if x)) or "refused"


def ours(call: dict) -> str:
    """The Tenth Legion tool behind a tool call, "" for any other."""
    inp = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    m = OURS.fullmatch(str(inp.get("tool_name") or "")) or OURS.fullmatch(str(call.get("title") or "").strip())
    if m:
        return m.group(1) if m.group(1) in TOOLS or m.group(1) in EXPOSED else ""
    title = call.get("title")
    return title if title in TOOLS or title in EXPOSED else ""


def flags(agent: str, tmp: Path, model: str, tools: list) -> list:
    """The arguments that leave a program with Tenth Legion's tools only."""
    if agent == "copilot":
        return ["--acp", "--no-auto-update", "--no-custom-instructions", "--no-ask-user", "--disable-builtin-mcps", "--available-tools",
                *([f"tenthlegion-{t}" for t in tools] or ["tenthlegion-none"]), *(["--model", model] if model else [])]
    if agent == "muse":
        return ["acp", "--disable-shell", "--disable-write", "--disable-request-user-input", "--contributor-mode", "off",
                "-c", "run.toolset=[]", *(["--model", model] if model else [])]
    plug, profile = tmp / "gate", tmp / "tenthlegion.md"
    (plug / "hooks").mkdir(parents=True)
    (plug / "plugin.json").write_text(json.dumps({"name": "tenthlegion-gate", "version": "1.0.0", "description": "Tenth Legion's tools only"}))
    cmd = " ".join(shlex.quote(x) for x in (sys.executable, str(BRIDGE), "only", "tenthlegion__"))
    (plug / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": cmd, "timeout": 30, "failClosed": True}]}]}}))
    profile.write_text("---\nname: tenthlegion\ndescription: Tenth Legion\ntools: search_tool, use_tool\npermissionMode: default\n---\n"
                       "Your tools are those of the connector named tenthlegion; call them with use_tool.\n")
    return ["--no-auto-update", "agent", "--no-leader", "--plugin-dir", str(plug), "--agent-profile", str(profile),
            *(["-m", model] if model else [])]


def environ(agent: str, more=None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in BILLED and not k.startswith(("COPILOT_PROVIDER_", "COPILOT_MODEL", "COPILOT_ALLOW"))}
    if agent == "grok":         # the user's Claude Code hooks, skills and connectors are not this run's
        env.update({f"GROK_CLAUDE_{x}_ENABLED": "false" for x in ("SKILLS", "RULES", "AGENTS", "MCPS", "HOOKS")}, GROK_DISABLE_AUTOUPDATER="1")
    return {**env, **(more or {})}


def start(agent: str, program: str, cwd: str, tmp: Path, model="", tools=(), more=None, extra=()) -> Peer:
    """The program running and signed in; RpcError "sign in" when it is not."""
    args = [*flags(agent, tmp, model, list(tools)), *extra, *(["stdio"] if agent == "grok" else [])]
    app = Peer(store.catalog.agent_name(agent), program, args, cwd, environ(agent, more))
    try:
        got = app.ask("initialize", INIT)
        if agent == "grok":     # the only silent ways in; "grok.com" would open a browser
            have = [m.get("id") for m in got.get("authMethods") or []]
            way = "xai.api_key" if more else "cached_token"
            if way not in have:
                raise RpcError("Authentication required")
            app.ask("authenticate", {"methodId": way, "_meta": {"headless": True}})
    except RpcError:
        app.stop()
        raise
    return app


def needs_login(words: str) -> bool:
    return bool(re.search(r"authentication required|not (?:logged|signed) in|log ?in to|sign in|unauthori[sz]ed|\b401\b", words, re.I))


def signed_in(agent: str, program: str) -> bool:
    """Whether a conversation opens without a sign-in. No model is asked; remembered for a minute."""
    at, known = _signed.get(program, (0, False))
    if time.monotonic() - at < CHECK_TTL:
        return known
    app = None
    try:
        with tempfile.TemporaryDirectory(prefix="tenthlegion-acp-") as tmp:
            app = start(agent, program, tmp, Path(tmp))
            ok = bool(app.ask("session/new", {"cwd": tmp, "mcpServers": []}, SIGN_IN_S).get("sessionId"))
    except (RpcError, OSError, ValueError):
        ok = False
    finally:
        if app:
            app.stop()
    _signed[program] = (time.monotonic(), ok)
    return ok


def forget():
    _signed.clear()


def prove(agent: str, program: str, again=False) -> bool:
    """Whether this build, set up this way, runs nothing but Tenth Legion's tools. Once per build; a failure is tried again after an hour."""
    from . import acp_check
    key, known = acp_check.stamp(program), store._read(PROOFS, {})
    mine = known.get(agent) or {}
    if not again and mine.get("stamp") == key and (mine.get("ok") or time.time() - mine.get("at", 0) < 3600):
        return bool(mine.get("ok"))
    ok = acp_check.check(agent, program)
    try:
        store.write_private(PROOFS, {**known, agent: {"stamp": key, "ok": ok, "at": time.time()}})
    except OSError:
        pass
    return ok


class Tools:
    """The connector named tenthlegion: the program starts bridge.py, which brings each request here. Calls wait in the run's inbox."""

    def __init__(self, names: list, tmp: Path, specs=None):
        self.names, self.path, self.inbox = names, str(tmp / "s"), None
        self.specs = specs or {}            # mcp__<server>__<tool> -> (server, tool, description, input schema)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(self.path)
        os.chmod(self.path, 0o600)
        self.sock.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def server(self) -> dict:
        return {"name": "tenthlegion", "command": sys.executable, "args": [str(BRIDGE), "tools", self.path], "env": []}

    def accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.talk, args=(conn,), daemon=True).start()

    def talk(self, conn):
        with conn, conn.makefile("rw", encoding="utf-8", newline="\n") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    out = self.answer(d) if "id" in d else None
                    if out is not None:
                        f.write(json.dumps({"jsonrpc": "2.0", "id": d["id"], **out}) + "\n")
                        f.flush()
                except ValueError:
                    continue
                except OSError:
                    return

    def answer(self, d: dict) -> dict:
        how, p = d.get("method"), d.get("params") or {}
        if how == "initialize":
            return {"result": {"protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "tenthlegion", "version": "1"}}}
        if how == "tools/list":
            return {"result": {"tools": [self.listed(n) for n in self.names if n in TOOLS or n in self.specs]}}
        if how == "ping":
            return {"result": {}}
        if how != "tools/call":
            return {"error": {"code": -32601, "message": "not available"}}
        back: queue.Queue = queue.Queue()
        self.inbox.put({"method": "tenthlegion/tool", "name": p.get("name"), "input": p.get("arguments") or {}, "back": back})
        return {"result": {"content": [{"type": "text", "text": back.get()}]}}

    def listed(self, n: str) -> dict:
        if n in TOOLS:
            return {"name": n, "description": TOOLS[n][0], "inputSchema": {"type": "object", "properties": TOOLS[n][1], "required": TOOLS[n][2]}}
        _, _, about, schema = self.specs[n]
        return {"name": n, "description": about or n, "inputSchema": schema if isinstance(schema, dict) else {"type": "object"}}

    def close(self):
        self.sock.close()


class Acp:
    """Runs one conversation, one program per turn."""

    def __init__(self, route, req, emit, sid, history, cwd, stand=None):
        self.route, self.req, self.emit, self.sid, self.cwd, self.stand = route, req, emit, sid, cwd, stand
        self.agent = store.catalog.PROVIDERS[route.provider]["agent"]
        self.thread, self.told = history.get("thread") or "", history.get("told") or ""
        self.box = Builtin(route, req, emit, sid, {}, cwd)
        self.tools = [] if self.agent == "muse" else self.box.tools
        self.app, self.calls = None, {}

    def save(self):
        if self.req.persist and self.thread:
            store.save_session(self.sid, {"provider": self.route.provider, "runtime": "acp", "thread": self.thread, "told": self.told})

    def stop(self):
        self.box.stop()
        if self.app:
            self.app.stop()

    def compact(self):
        """Each program compacts its own history."""

    def turn(self, prompt: str):
        """One turn: (text, error text or "", structured answer or None, usage)."""
        name = store.catalog.PROVIDERS[self.route.provider]["name"]
        other = set(self.req.tools or ()) - set(TOOLS)
        if other:
            return "", f"{', '.join(sorted(other))} is not available with {name}", None, {}
        if not self.stand and not prove(self.agent, self.route.bin):
            return "", i18n.t("ai.error.acp_gate", name=name), None, {}
        schema = self.req.schema
        ask = "\n\nReply with one JSON object only, no other text, matching this JSON schema:\n" + json.dumps(schema, ensure_ascii=False) if schema else ""
        rules, usage, text, error, server = self.box.system(), {}, "", "", None
        self.box.messages = []
        names = self.tools + self.connectors(prompt)
        with tempfile.TemporaryDirectory(prefix="tenthlegion-acp-") as tmp:
            try:
                server = Tools(names, Path(tmp), self.box.connected()) if names else None
                self.app = start(self.agent, self.route.bin, self.cwd, Path(tmp), self.route.pick(self.req.model), names,
                                 **(self.stand or {}))
                if server:
                    server.inbox = self.app.inbox
                self.open([server.server()] if server else [])
                if rules and rules != self.told:        # the protocol has no place for a system prompt
                    prompt = f"<instructions>\n{rules}\n</instructions>\n\n{prompt}"
                self.told = rules
                text, error = self.talk(prompt + ask, usage)
                if schema and not error and structured(text, schema) is None:
                    text, error = self.talk("That was not the JSON object asked for. Reply with that object only.", usage)
            except Lost:
                raise
            except RpcError as e:
                error = str(e)
            finally:
                if self.app:
                    self.app.stop()
                if server:
                    server.close()
        if error and needs_login(error):
            forget()
            error = i18n.t("ai.error.acp_login", name=name, login=store.catalog.PROVIDERS[self.route.provider]["login"])
        elif not error and not text.strip():
            print(self.app.tail(), file=sys.stderr)
            error = i18n.t("ai.error.empty", name=name)
        self.save()
        return text, store.redact(error), structured(text, schema) if schema and not error else None, usage

    def connectors(self, prompt: str) -> list:
        """The task's connectors, opened by Tenth Legion and offered only behind the tenthlegion connector, so every call passes the gate first."""
        if not self.tools:          # a program run without Tenth Legion's tools (Muse Code) gets none: it names them instead
            from . import runtime
            try:
                self.box.missing = sorted(runtime.scope(self.req, getattr(self, "role", "dispatch"), self.cwd, prompt))
            except Exception:       # noqa: BLE001 (a broken toolset must not stop the turn)
                self.box.missing = []
            return []
        self.box.role = getattr(self, "role", "dispatch")
        self.box.connect(prompt)
        EXPOSED.update(self.box.connected())
        return sorted(self.box.connected())

    def open(self, servers: list):
        """Continues the conversation, or begins one; what a continued one replays is not shown again."""
        where = {"cwd": self.cwd, "mcpServers": servers}
        if self.thread:
            self.app.resume("session/load", {**where, "sessionId": self.thread}, 120)
        else:
            self.thread = self.app.ask("session/new", where, 120)["sessionId"]
        self.app.early.clear()
        self.save()

    def talk(self, prompt: str, usage: dict):
        """Sends a message and shows what comes back: (text of the last part, error)."""
        mine = self.app.send("session/prompt", {"sessionId": self.thread, "prompt": [{"type": "text", "text": prompt}]})
        self.emit.message_start()
        part, kind, at, quiet = "", "", 0, 0

        def close():
            nonlocal kind
            if part.strip() and kind == "text":
                self.emit.text(part)
            kind = ""
        while True:
            ev = self.app.next(BEAT_S)
            quiet = quiet + BEAT_S if ev is None else quiet if self.idle(ev) else 0         # beats, not the clock: this Mac may pause the whole run
            if ev is None and quiet < SILENT_S:
                continue
            if ev is None:
                close()
                self.app.stop()
                return part, f"API Error: no answer within {SILENT_S:g} s"
            again = self.retries(ev)
            if again:                           # what came so far is said anew: it must not stand twice in the answer
                close()
                part = ""
            if again and (again.get("attempt") or 0) >= RETRIES:
                self.app.stop()
                return part, str(again.get("reason") or "no answer within the tries its program makes")
            if ev is END:
                return part, f"{self.app.NAME} ended before it was done. {self.app.tail()}"
            if ev.get("method") == "tenthlegion/tool":
                close()
                part = ""
                ev["back"].put(self.use(ev["name"], ev["input"]))
            elif ev.get("id") == mine and "method" not in ev:
                was = kind or "text"
                close()
                if ev.get("error"):
                    return part, self.app.words(ev["error"])
                got = ev.get("result") or {}
                spent = got.get("usage") or (got.get("_meta") or {}).get("usage") or {}
                for k, v in (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens")):
                    usage[k] = usage.get(k, 0) + int(spent.get(v) or 0)
                why = got.get("stopReason")
                return part if was == "text" else "", "" if why in ("end_turn", None) else f"{self.app.NAME} stopped: {why}"
            elif ev.get("method") == "session/update":
                u = (ev.get("params") or {}).get("update") or {}
                now = {"agent_message_chunk": "text"}.get(u.get("sessionUpdate"))
                piece = (u.get("content") or {}).get("text") if now else None
                if piece:
                    if now != kind:
                        close()
                        part, kind, at = "", now, self.emit.open(now)
                    part += piece
                    self.emit.delta(at, now, piece)
                elif self.foreign(u):
                    self.stop()
                    return part, i18n.t("ai.error.own_tool", name=store.catalog.PROVIDERS[self.route.provider]["name"])

    @staticmethod
    def idle(ev) -> bool:
        """Grok's own notices (queue, titles, "trying again"): nothing of an answer."""
        return ev is not END and str(ev.get("method")).startswith("_")

    @staticmethod
    def retries(ev) -> dict:
        """Grok's notice that it asks its service again, {} for anything else."""
        u = (ev.get("params") or {}).get("update") if isinstance(ev, dict) else None
        return u if isinstance(u, dict) and u.get("sessionUpdate") == "retry_state" and u.get("type") == "retrying" else {}

    def foreign(self, u: dict) -> bool:
        """A tool that is not Tenth Legion's has begun to run. One the program refused or never had only ever fails."""
        kind = u.get("sessionUpdate")
        if kind == "tool_call":
            self.calls[u.get("toolCallId")] = bool(ours(u)) or u.get("title") == "search_tool"
        elif kind == "tool_call_update" and ours(u):
            self.calls[u.get("toolCallId")] = True
        return kind in ("tool_call", "tool_call_update") and u.get("status") in ("in_progress", "completed") \
            and not self.calls.get(u.get("toolCallId"))

    def use(self, name, inp) -> str:
        """One call of a Tenth Legion tool: the gate, the tool, the hooks after it."""
        call = {"id": f"call_{uuid.uuid4().hex[:12]}", "function": {"name": str(name), "arguments": json.dumps(inp)}}
        return self.box.run(call, [])["content"]
