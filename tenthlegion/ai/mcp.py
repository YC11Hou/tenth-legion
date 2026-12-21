# SPDX-License-Identifier: MIT
"""A small MCP client for Tenth Legion's own tool loop: stdio (JSON-RPC lines) and streamable HTTP (mcp-session-id, SSE data lines).

Hub.open(specs) starts the scoped connectors in parallel (START_S each), lists their tools, and keeps them until close.
A connector that does not start is left out and named in Hub.broken; every tool is offered as mcp__<server>__<tool>, the
name Claude Code gives it, so the same deny rules and hooks apply. Stdlib only.
"""
from __future__ import annotations

import atexit
import itertools
import json
import os
import re
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request

PROTOCOL = "2025-06-18"
START_S = 20
CALL_S = int(os.environ.get("MCP_TOOL_TIMEOUT") or 600_000) / 1000
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
LOCAL = {"127.0.0.1", "localhost", "::1"}


class McpError(RuntimeError):
    pass


def hello() -> dict:
    return {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "tenthlegion", "version": "1"}}


class Stdio:
    """One connector run as a child process in its own process group; its stdout lines are read by one thread."""

    def __init__(self, name: str, spec: dict, env_drop=(), cwd=None):
        env = {k: v for k, v in os.environ.items() if k not in env_drop}
        env.update({k: str(v) for k, v in (spec.get("env") or {}).items()})
        self.name, self.ids, self.lock = name, itertools.count(1), threading.Lock()
        self.waiting: dict = {}
        self.proc = subprocess.Popen([spec["command"], *(spec.get("args") or [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, cwd=spec.get("cwd") or cwd, text=True,
                                     encoding="utf-8", errors="replace", start_new_session=True)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.proc.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if "method" in d and "id" in d:         # the server asks something (ping, roots): answer so it never hangs
                self.write({"jsonrpc": "2.0", "id": d["id"], **({"result": {}} if d["method"] == "ping" else
                                                                 {"error": {"code": -32601, "message": "not supported"}})})
            elif d.get("id") in self.waiting:
                slot = self.waiting[d["id"]]
                slot.append(d)
                slot[0].set()
        for slot in list(self.waiting.values()):    # the server ended: nobody waits forever
            slot[0].set()

    def write(self, d: dict):
        with self.lock:
            self.proc.stdin.write(json.dumps(d, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def notify(self, method: str, params=None):
        self.write({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})})

    def ask(self, method: str, params: dict, wait: float) -> dict:
        n = next(self.ids)
        slot = self.waiting[n] = [threading.Event()]
        try:
            try:
                self.write({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
            except (OSError, ValueError):
                raise McpError(f"{self.name} has ended") from None
            if not slot[0].wait(wait):
                raise McpError(f"{self.name} gave no answer to {method} within {wait:g} s")
            if len(slot) < 2:
                raise McpError(f"{self.name} ended (exit {self.proc.poll()})")
            return slot[1]
        finally:
            self.waiting.pop(n, None)

    def close(self):
        p = self.proc
        if p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
                try:
                    os.killpg(p.pid, sig)
                except OSError:
                    break
                try:
                    p.wait(wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        try:                                        # what it left in its group (npx children) goes too
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass


class Http:
    """One connector over streamable HTTP. Loopback never goes through a proxy; anything else follows HTTPS_PROXY."""

    def __init__(self, name: str, spec: dict, env_drop=(), cwd=None):
        self.name, self.url, self.sid, self.ids = name, spec["url"], "", itertools.count(1)
        self.head = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
        host = urllib.request.urlparse(self.url).hostname
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if host in LOCAL else urllib.request.build_opener()

    def post(self, body: dict, wait: float):
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "tenthlegion", **self.head}
        if self.sid:
            head["mcp-session-id"] = self.sid
        try:
            with self.opener.open(urllib.request.Request(self.url, json.dumps(body).encode(), head), timeout=wait) as r:
                self.sid = r.headers.get("mcp-session-id") or self.sid
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise McpError(f"{self.name}: HTTP {e.code}") from None
        except (OSError, ValueError) as e:
            raise McpError(f"{self.name}: {type(getattr(e, 'reason', e)).__name__}") from None
        msgs = [x[5:].strip() for x in raw.splitlines() if x.startswith("data:")] or [raw]
        for m in msgs:
            try:
                d = json.loads(m) if m.strip() else {}
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("id") == body.get("id"):
                return d
        return {}

    def notify(self, method: str, params=None):
        self.post({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}, START_S)

    def ask(self, method: str, params: dict, wait: float) -> dict:
        got = self.post({"jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params}, wait)
        if not got:
            raise McpError(f"{self.name} gave no answer to {method}")
        return got

    def close(self):
        if self.sid:
            try:
                head = {"mcp-session-id": self.sid, **self.head}
                self.opener.open(urllib.request.Request(self.url, headers=head, method="DELETE"), timeout=3).close()
            except (OSError, ValueError):
                pass


def result(d: dict, what: str) -> dict:
    if d.get("error"):
        e = d["error"]
        raise McpError(f"{what}: {e.get('message') if isinstance(e, dict) else e}")
    return d.get("result") or {}


def connect(name: str, spec: dict, env_drop=(), cwd=None) -> tuple:
    """(connection, its tools) or McpError."""
    kind = spec.get("type") or ("http" if spec.get("url") else "stdio")
    if kind not in ("stdio", "http"):
        raise McpError(f"{name}: transport {kind} is not supported")
    try:
        conn = (Http if kind == "http" else Stdio)(name, spec, env_drop, cwd)
    except (OSError, KeyError, TypeError, ValueError) as e:
        raise McpError(f"{name} could not start ({type(e).__name__})") from None
    try:
        result(conn.ask("initialize", hello(), START_S), f"{name} initialize")
        conn.notify("notifications/initialized")
        tools, cursor = [], None
        for _ in range(20):
            got = result(conn.ask("tools/list", {"cursor": cursor} if cursor else {}, START_S), f"{name} tools/list")
            tools += [t for t in got.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = got.get("nextCursor")
            if not cursor:
                break
        return conn, tools
    except (McpError, OSError, ValueError) as e:
        conn.close()
        raise McpError(str(e)) from None


def schema(tool: dict) -> dict:
    s = tool.get("inputSchema")
    s = {k: v for k, v in s.items() if k != "$schema"} if isinstance(s, dict) else {}
    if s.get("type") != "object":
        s = {"type": "object", "properties": {}}
    s.setdefault("properties", {})
    return s


def text_of(got: dict) -> str:
    parts = []
    for c in got.get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            parts.append(str(c.get("text") or ""))
        elif c.get("type") == "resource":
            r = c.get("resource") or {}
            parts.append(str(r.get("text") or f"[resource {r.get('uri', '')}]"))
        else:
            parts.append(f"[{c.get('type')} content not shown]")
    if not parts and got.get("structuredContent") is not None:
        parts.append(json.dumps(got["structuredContent"], ensure_ascii=False))
    return "\n".join(parts)


class Hub:
    """The connectors of one conversation: opened on demand, kept until close."""

    def __init__(self, env_drop=(), cwd=None):
        self.env_drop, self.cwd = tuple(x for x in env_drop if x), cwd
        self.conns: dict = {}           # server -> connection
        self.tools: dict = {}           # mcp__server__tool -> (server, tool name, description, schema)
        self.broken: dict = {}          # server -> why it is not there
        self.ms: dict = {}              # server -> start in ms
        self.lock, self.closed = threading.Lock(), False
        atexit.register(self.close)

    def open(self, specs: dict) -> list:
        """Start the servers of SPECS not yet open, in parallel; the names that failed this time."""
        todo = {n: s for n, s in specs.items() if n not in self.conns and n not in self.broken}
        done: dict = {}

        def one(name, spec):
            t0 = time.monotonic()
            try:
                got = connect(name, spec, self.env_drop, self.cwd)
            except McpError as e:
                got = e
            with self.lock:         # one that came after its time was given up is closed, never left running
                if (name in self.broken or self.closed) and isinstance(got, tuple):
                    got[0].close()
                else:
                    done[name] = got
                    self.ms[name] = round((time.monotonic() - t0) * 1000)
        threads = [threading.Thread(target=one, args=x, daemon=True) for x in todo.items()]
        for t in threads:
            t.start()
        end = time.monotonic() + START_S + 2
        for t in threads:
            t.join(max(0.0, end - time.monotonic()))
        failed = []
        with self.lock:
            for name in todo:
                got = done.get(name)
                if isinstance(got, tuple) and self.closed:
                    got[0].close()
                elif isinstance(got, tuple):
                    self.conns[name] = got[0]
                    for t in got[1]:
                        full = f"mcp__{name}__{t['name']}"
                        if NAME.fullmatch(full):
                            self.tools[full] = (name, t["name"], str(t.get("description") or "")[:1024], schema(t))
                else:
                    self.broken[name] = str(got) if got else f"{name} did not start within {START_S} s"
                    failed.append(name)
        return failed

    def functions(self) -> list:
        return [{"type": "function", "function": {"name": full, "description": d, "parameters": s}}
                for full, (_, _, d, s) in self.tools.items()]

    def call(self, full: str, args: dict) -> tuple:
        """(text, is_error) of one tool call."""
        server, tool, _, _ = self.tools.get(full) or (full, "", "", {})
        conn = self.conns.get(server)
        if conn is None:
            return f"{full} is not connected", True
        try:
            got = result(conn.ask("tools/call", {"name": tool, "arguments": args}, CALL_S), full)
        except McpError as e:
            return str(e), True
        return text_of(got) or "(no output)", bool(got.get("isError"))

    def close(self):
        with self.lock:
            conns, self.conns, self.tools, self.closed = self.conns, {}, {}, True
        for c in conns.values():
            c.close()
