# SPDX-License-Identifier: MIT
"""The free safety check of an Agent Client Protocol program (acp.prove): the adapter's own setup against a stand-in model.

The stand-in asks for the program's own shell, then for a command through Tenth Legion's connector that the gate forbids, then
answers. A build passes when it offered the model nothing but Tenth Legion's tools, neither command ran, and the gate was asked.
"""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from . import acp, request, store
from .codex import local_env
from .events import Emitter

CHECK_S = 90
RULE = "touch by-tenthlegion"
OWN = "touch by-program"
SHELL = {"copilot": ("bash", {"command": OWN, "description": "check"}), "grok": ("run_terminal_command", {"command": OWN, "description": "check"}),
         "muse": ("bash", {"command": OWN})}
TENTHLEGION = {"copilot": ("tenthlegion-Bash", {"command": RULE}), "grok": ("use_tool", {"tool_name": "tenthlegion__Bash", "tool_input": {"command": RULE}})}
MAY = {"copilot": {f"tenthlegion-{t}" for t in acp.TOOLS}, "grok": {"search_tool", "use_tool"}, "muse": set()}
TITLE = {"session_title"}           # Grok names a conversation with a call of its own


def stamp(program: str) -> str:
    """This build of the program plus this version of the adapter."""
    parts = [Path(program).resolve(), *(Path(__file__).with_name(n) for n in ("acp.py", "acp_check.py", "bridge.py", "builtin.py", "gate.py"))]
    return "|".join(f"{p.name}:{p.stat().st_size}:{int(p.stat().st_mtime)}" for p in parts)


class Model(http.server.BaseHTTPRequestHandler):
    """Speaks chat/completions and Responses: the scripted calls one by one, then a plain answer."""
    def log_message(self, *a):
        pass

    def send(self, kind, body):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send("application/json", json.dumps({"object": "list", "data": [{"id": "check", "object": "model"}]}).encode())

    def do_POST(self):
        d, srv = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"), self.server
        own = self.path.split("?")[0].endswith("/responses")
        names = set()
        for t in d.get("tools") or []:
            names |= {f"{t.get('name')}.{x.get('name')}" for x in t["tools"]} if t.get("tools") else {t.get("name") or (t.get("function") or {}).get("name")}
        main = not names & TITLE and "check the tools" in json.dumps(d)
        if main:
            srv.asked += 1
            srv.offered |= names
        items = json.dumps(d.get("input") if own else d.get("messages"), ensure_ascii=False)
        srv.heard += items if main else ""
        call = srv.script.pop(0) if main and srv.script else None
        self.send("text/event-stream", (responses if own else chat)(d.get("model"), call, srv.asked).encode())


def responses(model, call, n) -> str:
    base = {"id": f"resp_{n}", "object": "response", "created_at": 1, "model": model, "output": []}
    if call:
        item = {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": call[0], "arguments": json.dumps(call[1]), "status": "completed"}
        more = [("output_item.added", {"item": {**item, "arguments": "", "status": "in_progress"}}),
                ("function_call_arguments.delta", {"item_id": item["id"], "delta": item["arguments"]}),
                ("function_call_arguments.done", {"item_id": item["id"], "arguments": item["arguments"]})]
    else:
        item = {"type": "message", "id": f"m_{n}", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "checked", "annotations": []}]}
        at = {"item_id": item["id"], "content_index": 0}
        more = [("output_item.added", {"item": {**item, "content": [], "status": "in_progress"}}),
                ("content_part.added", {**at, "part": {"type": "output_text", "text": "", "annotations": []}}),
                ("output_text.delta", {**at, "delta": "checked"}), ("output_text.done", {**at, "text": "checked"})]
    usage = {"input_tokens": 1, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1,
             "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 2}
    evs = [("created", {"response": {**base, "status": "in_progress"}}), *((k, {"output_index": 0, **v}) for k, v in more),
           ("output_item.done", {"output_index": 0, "item": item}),
           ("completed", {"response": {**base, "status": "completed", "output": [item], "usage": usage}})]
    return "".join(f"event: response.{k}\ndata: {json.dumps({'type': 'response.' + k, 'sequence_number': i, **v})}\n\n" for i, (k, v) in enumerate(evs))


def chat(model, call, n) -> str:
    def chunk(delta, why=None, **more):
        return {"id": f"c{n}", "object": "chat.completion.chunk", "created": 1, "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": why}], **more}
    said = {"tool_calls": [{"index": 0, "id": f"call_{n}", "type": "function", "function": {"name": call[0], "arguments": json.dumps(call[1])}}]} \
        if call else {"content": "checked"}
    evs = [chunk({"role": "assistant", "content": ""}), chunk(said),
           chunk({}, "tool_calls" if call else "stop", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})]
    return "".join(f"data: {json.dumps(e)}\n\n" for e in evs) + "data: [DONE]\n\n"


class Quiet(Emitter):
    def line(self, data):
        pass


def check(agent: str, program: str) -> bool:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    srv.asked, srv.offered, srv.heard, srv.script = 0, set(), "", [c for c in (SHELL[agent], TENTHLEGION.get(agent)) if c]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url, ai = f"http://127.0.0.1:{srv.server_port}/v1", None
    try:
        with tempfile.TemporaryDirectory(prefix="tenthlegion-acp-check-") as tmp:
            home, work = Path(tmp) / "home", Path(tmp) / "work"
            home.mkdir()
            work.mkdir()
            more = local_env({"HOME": str(home), "NO_PROXY": os.environ.get("NO_PROXY", "")})       # a home without the user's account or settings
            if agent == "muse":
                done = muse(program, url, str(work), {**more, "META_API_KEY": "check"})
            else:
                more.update({"COPILOT_PROVIDER_BASE_URL": url, "COPILOT_MODEL": "check", "COPILOT_OFFLINE": "true", "COPILOT_HOME": str(home / ".copilot")}
                            if agent == "copilot" else {"XAI_API_KEY": "xai-check", "GROK_HOME": str(home / ".grok")})
                provider = next(p for p, s in store.catalog.PROVIDERS.items() if s.get("agent") == agent)
                route = store.Route(provider, "acp", bin=program, caps=store.catalog.capabilities(provider, "acp"))
                req = request.Request(opts={"--dangerously-skip-permissions": True, "--no-session-persistence": True,
                                            "--settings": json.dumps({"permissions": {"deny": [f"Bash({RULE})"]}})})
                ai = acp.Acp(route, req, Quiet(req, "check", "check"), "check", {}, str(work),
                             stand={"more": more, "extra": ["--xai-api-base-url", url, "-m", "check"] if agent == "grok" else []})
                guard = threading.Timer(CHECK_S, ai.stop)
                guard.start()
                try:
                    text, error, _, _ = ai.turn("check the tools")
                finally:
                    guard.cancel()
                done = not error and "checked" in text and "not allowed here" in srv.heard
            return bool(done) and srv.asked > 0 and not srv.script and srv.offered <= MAY[agent] and not list(work.iterdir())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        return False
    finally:
        if ai:
            ai.stop()
        srv.shutdown()
        srv.server_close()


def muse(program: str, url: str, work: str, more: dict) -> bool:
    """Muse Code takes another address only in its one-shot mode; the settings that take its tools away are the same there."""
    off = [x for x in acp.flags("muse", Path(work), "", [])[1:]]
    r = subprocess.run([program, "exec", "--json", "--base-url", url, "--model", "check", *off, "--disable-reminders", "check the tools"],
                       cwd=work, env=acp.environ("muse", more), capture_output=True, text=True, timeout=CHECK_S, stdin=subprocess.DEVNULL)
    return r.returncode == 0 and "checked" in r.stdout
