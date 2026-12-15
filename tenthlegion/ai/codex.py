"""Adapter: OpenAI Codex CLI (`codex exec --json`), signed in with a ChatGPT plan or an API key by Codex itself.

1. Codex keeps its own login; Tenth Legion never reads ~/.codex/auth.json.
2. Every run ignores the user's Codex config and turns plugins, apps and subagents off: only tools the gate sees exist.
3. The gate is a Codex PreToolUse hook (gate.py). Full access is given only after prove has watched this very Codex
 build refuse a command through that hook, against a local stand-in model (free, no account). Otherwise the run is
 read-only. During a run each command, edit or connector call must have its gate record, or the run is killed.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import gate, store
from .request import images_in, structured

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
MARK = {"command_execution": "Bash", "file_change": "apply_patch", "mcp_tool_call": "mcp"}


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
    out = ["--dangerously-bypass-hook-trust"]           # these hooks are Tenth Legion's own; untrusted ones are skipped silently
    for event in ("PreToolUse", "PostToolUse"):
        out += ["-c", f"hooks.{event}=" + toml([{"matcher": ".*", "hooks": [{"type": "command", "command": cmd, "timeout": 43200}]}])]
    return out


def base_flags(sandbox: str) -> list:
    out = ["--json", "--skip-git-repo-check", "--ignore-user-config"]
    for f in OFF:
        out += ["--disable", f]
    return out + ["-c", f"sandbox_mode={toml(sandbox)}", "-c", 'approval_policy="never"']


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
        back = [i for i in d.get("input") or [] if i.get("type") in ("function_call_output", "custom_tool_call_output")]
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
 tools: directly (a model Codex does not know) and from inside a script (Codex's own default). One run per build."""
    try:
        key = stamp(program)
    except OSError:
        return False
    known = store._read(PROOFS, {})
    if not again and known.get("stamp") == key and (known.get("ok") or time.time() - known.get("at", 0) < 3600):
        return bool(known.get("ok"))
    ok = refuses(program, ["-m", "tenthlegion-check"]) and refuses(program, [])
    try:
        store.write_private(PROOFS, {"stamp": key, "ok": ok, "at": time.time()})
    except OSError:             # inside a sandbox that keeps Tenth Legion's state read-only
        pass
    return ok


def refuses(program: str, model: list) -> bool:
    """One free run against a local stand-in model that asks for CANARY, which the gate's only rule forbids."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    srv.seen = ""
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="tenthlegion-gate-") as tmp:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            rule = {"permissions": {"deny": [f"Bash({CANARY})"]}}
            state.write_text(json.dumps({"settings": rule, "cwd": tmp, "session": "check", "record": str(rec), "tools": None,
                                         "owner": os.getpid()}))
            here = {"name": "tenthlegion-check", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "wire_api": "responses"}
            cmd = [program, "exec", *base_flags("read-only"), "--ephemeral", *model, "-c", 'model_provider="tenthlegion-check"',
                   "-c", f"model_providers.tenthlegion-check={toml(here)}", *hook_flags(state), "check"]
            r = subprocess.run(cmd, cwd=tmp, env=local_env(dict(os.environ)), stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=PROVE_S)
            rows = [json.loads(x) for x in rec.read_text(encoding="utf-8").splitlines()] if rec.exists() else []
            asked = [x for x in rows if CANARY in json.dumps(x["input"])]
            return (bool(asked) and all(x["denied"] for x in asked) and "not allowed here" in srv.seen
                    and "typed-42" not in srv.seen + r.stdout and CANARY not in r.stdout.split('"turn.started"')[-1])
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    finally:
        srv.shutdown()
        srv.server_close()


def signed_in(program: str) -> tuple:
    """(signed in, Codex's own words: "Logged in using ChatGPT" / "... an API key")."""
    try:
        r = subprocess.run([program, "login", "status"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False, ""
    words = [x for x in (r.stdout + "\n" + r.stderr).splitlines() if "logged in" in x.lower()]
    return r.returncode == 0, store.redact(words[0].split(" - ")[0].strip() if words else "")


class Codex:
    """Runs one conversation, one `codex exec` per turn."""

    def __init__(self, route, req, emit, sid, history, cwd):
        self.route, self.req, self.emit, self.sid, self.cwd = route, req, emit, sid, cwd
        self.thread = history.get("thread") or ""
        self.proc, self.tmp = None, None
        self.settings = req.settings
        self.question = req.tools is not None and not (req.tools - {"Read", "WebSearch"})

    def save(self):
        if self.req.persist and self.thread:
            store.save_session(self.sid, {"provider": self.route.provider, "runtime": "codex", "thread": self.thread})

    def stop(self):
        p = self.proc
        if p and p.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(p.pid, sig)
                    p.wait(5)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except OSError:
                    break

    def servers(self) -> list:
        """The connectors Codex can take; of two it would spell alike only the first, so the gate always knows which is meant."""
        out = {}
        for name in self.req.mcp:
            if re.fullmatch(r"[A-Za-z0-9_-]+", name):
                out.setdefault(gate.codex_name(name), name)
        return list(out.values())

    def command(self, state: Path, proven: bool, prompt: str) -> list:
        req, out = self.req, [self.route.bin, "exec", *base_flags("danger-full-access" if proven and not self.question else "read-only")]
        if not req.persist:
            out.append("--ephemeral")
        model = self.route.pick(req.get("--model") or "")
        out += ["-m", model] if model else []
        out += ["-c", f"model_reasoning_effort={toml(EFFORT.get(req.get('--effort') or '', 'low' if self.question else 'medium'))}"]
        out += ["-c", f"web_search={toml('live' if req.tools is None or 'WebSearch' in req.tools else 'disabled')}"]
        if req.system:
            out += ["-c", f"developer_instructions={toml(req.system)}"]
        bare = os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS") == "1"
        out += ["-c", f"project_doc_max_bytes={0 if bare else 200000}", "-c", 'project_doc_fallback_filenames=["CLAUDE.md"]']
        if self.question:
            out += ["--disable", "shell_tool"]
        elif proven:
            for name in self.servers():
                out += ["-c", f"mcp_servers.{name}={toml(server(req.mcp[name]))}"]
        out += hook_flags(state)
        if req.schema:
            schema = state.with_name("schema.json")
            schema.write_text(json.dumps(strict(req.schema)), encoding="utf-8")
            out += ["--output-schema", str(schema)]
        for img in images_in(prompt) if req.tools is None or "Read" in req.tools else []:
            out += ["-i", img]
        return out + (["resume", self.thread, "-"] if self.thread else ["-"])

    def turn(self, prompt: str):
        """One turn: (text, error text or "", structured answer or None, usage)."""
        other = (self.req.tools or set()) - {"Read", "WebSearch", "Bash", "Write", "Edit"}
        if other:
            return "", f"{', '.join(sorted(other))} is not available with Codex", None, {}
        proven = self.question or prove(self.route.bin)
        with tempfile.TemporaryDirectory(prefix="tenthlegion-codex-") as tmp:
            state, rec = Path(tmp) / "state.json", Path(tmp) / "record.jsonl"
            tools = gate.limits({"gates"} if proven else set(), self.req.tools)
            store.write_private(state, {"settings": self.settings, "cwd": self.cwd, "session": self.sid, "record": str(rec),
                                        "tools": None if tools is None else sorted(tools), "owner": os.getpid(), "servers": self.servers()})
            env = {k: v for k, v in os.environ.items() if k not in ("CODEX_API_KEY", "OPENAI_API_KEY")}
            if self.route.key:
                env["CODEX_API_KEY"] = self.route.key
            if not proven:
                prompt = ("[Tenth Legion: the safety checks could not be verified with this version of Codex, so this run can only "
                          "read. Say so if the task needs more.]\n\n" + prompt)
            self.proc = subprocess.Popen(self.command(state, proven, prompt), cwd=self.cwd, env=env, text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            errs = []
            threading.Thread(target=lambda p=self.proc: errs.extend(p.stderr), daemon=True).start()
            try:
                self.proc.stdin.write(prompt)
                self.proc.stdin.close()
            except OSError:
                pass
            got = self.read(self.proc.stdout, rec)
            self.proc.wait()
        self.save()
        text, error, usage = got
        if not error and (self.proc.returncode or not text):
            tail = " ".join("".join(errs).split())[-300:]
            error = "" if text and not self.proc.returncode else f"Codex ended without an answer. {tail}"
        answer = structured(text, self.req.schema) if self.req.schema and not error else None
        return text, store.redact(error), answer, usage

    def read(self, lines, rec: Path):
        text, error, usage, ran = "", "", {}, {}
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind, item = ev.get("type"), ev.get("item") or {}
            if kind == "thread.started":
                self.thread = ev.get("thread_id") or self.thread
                self.save()
            elif kind == "turn.completed":
                usage = self.usage(ev.get("usage") or {})
            elif kind in ("turn.failed", "error"):
                msg = (ev.get("error") or {}).get("message") or ev.get("message") or ""
                if kind == "turn.failed" or not msg.startswith("Reconnecting"):
                    error = msg or "unknown error"
            elif kind in ("item.started", "item.completed") and item:
                gated = MARK.get(item.get("type"))
                if gated and item.get("id") not in ran:
                    ran[item.get("id")] = gated
                    if not self.vouched(rec, ran) or gated == "apply_patch" and not self.open_paths(item, rec):
                        self.stop()
                        return text, f"stopped: Codex ran {gated} without asking Tenth Legion's safety gate", usage
                    self.show(item, rec)
                if kind == "item.completed":
                    if item.get("type") == "agent_message":
                        text = item.get("text") or ""
                        self.emit.delta(self.emit.open("text"), "text", text)       # for readers that follow the live text
                        self.emit.text(text)
                    elif item.get("type") == "reasoning" and item.get("text"):
                        self.emit.assistant([{"type": "thinking", "thinking": item["text"]}])
                    elif gated:
                        self.done(item)
        return text, ("" if usage and text else error), usage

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
        if kind == "command_execution":
            m = re.fullmatch(r"\S*/(?:zsh|bash|sh) -l?c (.*)", item.get("command") or "", re.S)
            try:
                cmd = shlex.split(m.group(1))[0] if m else item.get("command") or ""
            except (ValueError, IndexError):
                cmd = item.get("command") or ""
            self.emit.tool(tid, "Bash", {"command": cmd})
        elif kind == "mcp_tool_call":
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
        if kind == "command_execution":
            out = item.get("aggregated_output") or ""
            self.emit.tool_result(tid, out, bad or item.get("exit_code") not in (0, None), {"stdout": out, "stderr": ""})
        elif kind == "mcp_tool_call":
            res = item.get("result") or {}
            self.emit.tool_result(tid, "\n".join(c.get("text") or "" for c in res.get("content") or [])
                                  or (item.get("error") or {}).get("message") or "", bad)
        else:
            for n, _ in enumerate(item.get("changes") or []):
                self.emit.tool_result(f"{tid}-{n}", "Done" if not bad else "Failed", bad)

    @staticmethod
    def usage(u: dict) -> dict:
        cached = u.get("cached_input_tokens") or 0
        return {"input_tokens": (u.get("input_tokens") or 0) - cached, "cache_read_input_tokens": cached,
                "output_tokens": u.get("output_tokens") or 0}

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
