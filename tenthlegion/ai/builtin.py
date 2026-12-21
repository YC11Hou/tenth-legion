# SPDX-License-Identifier: MIT
"""Adapter: Tenth Legion's own tool loop over an OpenAI-compatible chat/completions address.

Four tools (Bash, Read, Write, Edit) under Claude Code's names, plus the task's connectors as mcp__<server>__<tool> (mcp.py),
each call through gate.Gate first. History is one
private file per session; past CONTEXT_CHARS it is summarized by the same model.
"""
from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import os
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import effort, faults, gate, mcp, responses, store
from .request import images_in, in_parts, structured

CONTEXT_CHARS = 360_000         # about 100k tokens
KEEP_MESSAGES = 8
OUTPUT_CHARS = 30_000
MAX_ROUNDS = 200
HTTP_S, HTTP_LOCAL_S = 120, 300         # silence allowed; a model on this Mac may take minutes to load
RETRY_S = (2, 8, 20)
LATE = (TimeoutError, socket.timeout)       # two classes before Python 3.10
LOCAL = {"127.0.0.1", "localhost", "::1"}
_S = lambda d: {"type": "string", "description": d}           # noqa: E731
_N = lambda d: {"type": "integer", "description": d}          # noqa: E731
TOOLS = {
    "Bash": ("Run a shell command on the user's Mac and get its output. Foreground only, default timeout 120 s.",
             {"command": _S("the command"), "timeout": _N("milliseconds, at most 600000")}, ["command"]),
    "Read": ("Read a text file (line-numbered) or look at an image file.",
             {"file_path": _S("absolute path"), "offset": _N("first line"), "limit": _N("number of lines")}, ["file_path"]),
    "Write": ("Create a file or replace all of it.", {"file_path": _S("absolute path"), "content": _S("full content")},
              ["file_path", "content"]),
    "Edit": ("Replace one exact, unique piece of text in a file.",
             {"file_path": _S("absolute path"), "old_string": _S("text to replace"), "new_string": _S("new text"),
              "replace_all": {"type": "boolean", "description": "replace every occurrence"}}, ["file_path", "old_string", "new_string"]),
}


class ApiError(RuntimeError):
    pass


def patience(route) -> float:
    return HTTP_LOCAL_S if urllib.request.urlparse(route.base_url).hostname in LOCAL else HTTP_S


def late(route) -> ApiError:
    return ApiError(f"API Error: no answer within {patience(route):g} s")


def opener(url: str):
    """Loopback addresses never go through a proxy."""
    host = urllib.request.urlparse(url).hostname
    return urllib.request.build_opener(urllib.request.ProxyHandler({})) if host in LOCAL else urllib.request.build_opener()


def call(route, body: dict, stream=True, session=""):
    """POST one model call; the open response. Dropped connections, 429 and 5xx are retried, then raised as ApiError; a used-up
 balance, a wrong address and a service that never answers are told at once."""
    own = responses.used(route)
    url = route.base_url + ("/responses" if own else "/chat/completions")
    head = {"Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json", "User-Agent": "tenthlegion"}
    if route.key:
        head["Authorization"] = f"Bearer {route.key}"
    head.update({k: v.format(session=session or "tenthlegion") for k, v in (store.catalog.PROVIDERS[route.provider].get("headers") or {}).items()})
    cmd = store.catalog.PROVIDERS[route.provider].get("key_cmd")
    if cmd and not route.key:           # a cloud sign-in gives a token for an hour, so it is asked for each time
        try:
            head["Authorization"] = "Bearer " + subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            raise ApiError(f"{cmd[0]} is not signed in on this Mac") from None
    chat = {**body, "stream": stream, **({"stream_options": {"include_usage": True}} if stream else {})}
    data = json.dumps(responses.body(body, stream) if own else chat).encode()
    for wait in (*RETRY_S[:int(os.environ.get("CLAUDE_CODE_MAX_RETRIES") or len(RETRY_S))], None):
        try:
            return opener(url).open(urllib.request.Request(url, data=data, headers=head), timeout=patience(route))
        except urllib.error.HTTPError as e:
            text = store.redact(e.read(2000).decode("utf-8", "replace"))
            if wait is None or e.code not in (408, 409, 429, 500, 502, 503, 504) or faults.kind(f"{e.code} {detail(text)}") in faults.FATAL:
                raise ApiError(f"API Error: {e.code} {detail(text)}")
        except (OSError, ValueError) as e:
            why = getattr(e, "reason", e)
            if isinstance(why, LATE):
                raise late(route) from None
            if isinstance(why, (ConnectionRefusedError, socket.gaierror)):
                raise ApiError(f"API Error: Connection refused ({store.redact(why)})") from None
            if wait is None:
                raise ApiError(f"API Error: Connection error ({store.redact(why)})")
        time.sleep(wait)


def odd(what: str) -> ApiError:
    return ApiError(f"API Error: not a model service's answer ({' '.join(store.redact(what).split())[:120]})")


def whole(route, reply):
    """One unstreamed answer as a single chunk: some compatible services ignore "stream"."""
    raw = reply.read(5_000_000).decode("utf-8", "replace")
    try:
        got = json.loads(raw)
        if responses.used(route):
            yield from responses.chunks(iter([*({"type": "response.output_text.delta", "delta": t} for t in [responses.text(got)] if t),
                                              *({"type": "response.output_item.done", "item": i, "output_index": n} for n, i in enumerate(got["output"])),
                                              {"type": "response.completed", "response": got}]))
        elif got.get("error"):
            yield {"error": got["error"]}
        else:
            yield {"usage": got.get("usage"), "choices": [{"delta": got["choices"][0]["message"], "finish_reason": "stop"}]}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise odd(raw) from None


def chunks(route, lines):
    """The chat/completions chunks of one answer, streamed or not."""
    kind = str(lines.headers.get("Content-Type") or "") if hasattr(lines, "headers") else ""
    if "html" in kind:
        raise odd(kind)
    if "application/json" in kind:
        return whole(route, lines)

    def events():
        for raw in lines:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("data:"):
                if line[5:].strip() == "[DONE]":
                    yield {"choices": [{"finish_reason": "stop"}]}
                    return
                yield json.loads(line[5:])
    return responses.chunks(events()) if responses.used(route) else events()


def detail(text: str) -> str:
    """The service's own words for an error, whichever of the usual shapes they come in."""
    try:
        err = json.loads(text)
        err = err[0] if isinstance(err, list) else err
        err = err.get("error", err)
        said = err.get("message") or err.get("detail") or err.get("msg") if isinstance(err, dict) else err
        return str(said or " ".join(text.split()))[:500]
    except (ValueError, AttributeError, IndexError):
        return " ".join(text.split())[:300]


def public_history(messages):
    """Keep reasoning in the active tool exchange only, including on intermediate saves."""
    return [{k: v for k, v in m.items() if k not in ("reasoning_items", "reasoning_content")} for m in messages]


def add_usage(total, usage):
    for key in ("input_tokens", "output_tokens"):
        total[key] = total.get(key, 0) + (usage.get(key) or 0)


class Builtin:
    def __init__(self, route, req, emit, sid, history, cwd):
        self.route, self.req, self.emit, self.sid, self.cwd = route, req, emit, sid, cwd
        self.model = route.pick(req.model)
        self.messages = public_history(history.get("messages") or [])
        self.gate = gate.Gate(req.settings, cwd, sid)
        self.allowed = gate.limits(route.caps, req.tools)
        self.tools = [n for n in TOOLS if self.allowed is None or n in self.allowed]
        self.proc, self.stopping, self.incoming = None, False, lambda: []
        self.images = "images" in route.caps
        self.missing: list = []             # connectors the task asked for that this AI cannot load (shim.py sets it)
        self.hub = None                     # the task's connectors, opened at the first turn that needs them

    # ---------------------------------------------------------------- conversation

    def system(self) -> str:
        parts = [self.req.system]
        if os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS") != "1" and self.tools:
            parts += [f"# {p.name} of this folder\n{p.read_text(encoding='utf-8', errors='replace')[:60000]}" for doc in self.rules() for p in in_parts(doc)]
        if self.tools:
            parts.append(f"Working folder: {self.cwd}. Use the tools to do the work yourself; a tool call that is denied was "
                         "stopped by the user's safety rules: do not try to get around it.")
        if self.missing:
            parts.append(f"The connectors this task would use ({', '.join(self.missing)}) are not available with this AI. Do not pretend to "
                         "use them; where a step needs one, say so in your answer and name the connector.")
        broken = getattr(self, "hub", None) and self.hub.broken
        if broken:
            parts.append(f"The connectors {', '.join(sorted(broken))} failed to start for this task. Do not pretend to use them; where a "
                         "step needs one, say so in your answer and name the connector.")
        return "\n\n".join(p for p in parts if p)

    def rules(self) -> list:
        """CLAUDE.md or AGENTS.md from the working folder up to its repository root."""
        out = []
        for d in (Path(self.cwd), *Path(self.cwd).parents):
            found = next((d / n for n in ("CLAUDE.md", "AGENTS.md") if (d / n).is_file()), None)
            if found:
                out.insert(0, found)
            if (d / ".git").exists() or d == Path.home():
                break
        return out

    def user(self, text: str) -> dict:
        pics = images_in(text) if self.images and "Read" in self.tools else []
        return {"role": "user", "content": [{"type": "text", "text": text}, *map(picture, pics)] if pics else text}

    def save(self, pending=()):
        if not self.req.persist:
            return
        messages = public_history(self.messages)
        # Only the recovery copy needs placeholders. Never replay calls after an interruption.
        messages.extend({"role": "tool", "tool_call_id": tc["id"],
                         "content": "Interrupted before results were saved. Outcome unknown. Verify before retrying."}
                        for tc in pending)
        store.save_session(self.sid, {"provider": self.route.provider, "runtime": "builtin", "messages": messages})

    def compact(self, usage=None):
        """Summarize every part in order. Commit only after every part has an answer."""
        cut = len(self.messages) - KEEP_MESSAGES
        while 0 < cut < len(self.messages) and self.messages[cut]["role"] == "tool":
            cut += 1
        if cut <= 0:
            return
        old = "\n".join(f"[{m['role']}] {plain(m)}" for m in self.messages[:cut])
        instruction = ("Summarize this conversation for its own continuation: decisions, facts, file paths, what is "
                       "done, what is open, what the user asked for in their words.\n\n")
        summaries = []
        # Balance the windows so a small overflow does not become a context-free fragment.
        count = (len(old) + CONTEXT_CHARS - 1) // CONTEXT_CHARS
        width = (len(old) + count - 1) // count
        for start in range(0, len(old), width):
            ask = [{"role": "user", "content": instruction + old[start:start + width]}]
            with call(self.route, {"model": self.model, "messages": ask}, stream=False, session=self.sid) as r:
                try:
                    got = json.load(r)
                    u = got.get("usage") or {}
                    if usage is not None:
                        add_usage(usage, {"input_tokens": u.get("prompt_tokens", u.get("input_tokens")),
                                          "output_tokens": u.get("completion_tokens", u.get("output_tokens"))})
                    if responses.used(self.route):
                        text = responses.text(got) if got.get("status", "completed") == "completed" else ""
                    else:
                        choice = got["choices"][0]
                        text = choice["message"].get("content") if choice.get("finish_reason") in (None, "stop") else ""
                    if got.get("error") or not isinstance(text, str) or not text.strip():
                        raise ApiError("Incomplete conversation summary")
                except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
                    raise ApiError("Invalid conversation summary") from e
            summaries.append(text)
        summary = "[Summary of the conversation so far]\n" + "\n\n".join(summaries)
        self.messages = [{"role": "user", "content": summary}] + self.messages[cut:]
        self.save()

    def turn(self, prompt: str):
        """One turn: (text, error text or "", structured answer or None, usage)."""
        schema = self.req.schema
        if schema:
            prompt += "\n\nReply with one JSON object only, no other text, matching this JSON schema:\n" + json.dumps(schema, ensure_ascii=False)
        wanted = set(self.req.tools or ()) - set(TOOLS)
        if wanted:
            return "", f"{', '.join(sorted(wanted))} is not available with {self.route.provider}", None, {}
        self.connect(prompt)
        mark, usage, text = len(self.messages), {}, ""
        try:
            if sum(len(plain(m)) for m in self.messages) > CONTEXT_CHARS:
                self.compact(usage)
                mark = len(self.messages)
            self.messages.append(self.user(prompt))
            for n in range(int(self.req.max_turns or MAX_ROUNDS)):
                msg, step = self.ask()
                add_usage(usage, step)
                self.messages.append(msg)
                text = msg.get("content") or ""
                if not msg.get("tool_calls"):
                    break
                calls = msg["tool_calls"]
                self.save(pending=calls)
                pics = []
                for tc in calls:
                    if self.stopping:
                        return "", "Interrupted during tool execution", None, usage
                    self.messages.append(self.run(tc, pics))
                if self.stopping:
                    return "", "Interrupted during tool execution", None, usage
                self.messages += pics           # only after every tool answer: the API wants those together
                self.save()
                for more in self.incoming():
                    self.messages.append(self.user(more))
            else:
                return text, "stopped: too many steps in one turn", None, usage
            answer = structured(text, schema) if schema else None
            if schema and answer is None:
                self.messages.append({"role": "user", "content": "That was not the JSON object asked for. Reply with that object only."})
                msg, step = self.ask()
                add_usage(usage, step)
                self.messages.append(msg)
                text = msg.get("content") or ""
                answer = structured(text, schema)
        except ApiError as e:
            del self.messages[mark:]
            return "", str(e), None, usage
        for m in self.messages:             # reasoning is only echoed back inside the turn that produced it
            m.pop("reasoning_content", None)
            m.pop("reasoning_items", None)
        self.save()
        return text, "" if text.strip() else f"{self.route.provider} gave an empty answer", answer, usage

    def ask(self):
        """One streamed model call: (assistant message, usage); only public text is streamed."""
        body = {"model": self.model, "messages": [{"role": "system", "content": self.system()}, *self.messages]}
        if self.tools:
            body["tools"] = [{"type": "function", "function": {"name": n, "description": TOOLS[n][0], "parameters": {
                "type": "object", "properties": TOOLS[n][1], "required": TOOLS[n][2]}}} for n in self.tools]
        if self.hub and self.hub.tools:
            body["tools"] = body.get("tools", []) + self.hub.functions()
        text, think, calls, usage, open_, ended, sealed, got = "", "", {}, {}, {}, False, [], False
        self.emit.message_start()

        if responses.used(self.route):
            body["reasoning"] = {"effort": effort.supported(self.req.effort, ("medium", "high"))}

        def show(kind, piece):
            if kind not in open_:
                open_[kind] = self.emit.open(kind)
            self.emit.delta(open_[kind], kind, piece)
        try:
            with call(self.route, body, session=self.sid) as r:
                for d in chunks(self.route, r):
                    if d.get("error"):
                        raise ApiError(f"API Error: {store.redact(detail(json.dumps(d)))}")
                    got, usage = got or bool(d.get("choices")), d.get("usage") or usage
                    for ch in d.get("choices") or []:
                        delta = ch.get("delta") or {}
                        ended = ended or bool(ch.get("finish_reason"))
                        sealed += delta.get("reasoning_items") or []
                        if delta.get("reasoning_content"):
                            think += delta["reasoning_content"]
                        if delta.get("content"):
                            text += delta["content"]
                            show("text", delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            c = calls.setdefault(tc.get("index", len(calls)), {"id": "", "name": "", "arguments": "", "extra": {}})
                            c["id"] = tc.get("id") or c["id"]
                            c["extra"].update({k: v for k, v in tc.items() if k not in ("index", "id", "type", "function")})
                            c["name"] += (tc.get("function") or {}).get("name") or ""
                            c["arguments"] += (tc.get("function") or {}).get("arguments") or ""
        except LATE:
            raise late(self.route) from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise ApiError(f"API Error: Connection lost mid-response ({type(e).__name__})")
        if not ended:
            raise ApiError("API Error: Connection lost mid-response") if got else odd("no answer in the stream")
        use = {"input_tokens": usage.get("prompt_tokens") or 0, "output_tokens": usage.get("completion_tokens") or 0}
        if text.strip():
            self.emit.text(text, use)
        msg = {"role": "assistant", "content": text or None}
        if think:
            msg["reasoning_content"] = think
        if sealed:
            msg["reasoning_items"] = sealed
        if calls:
            msg["tool_calls"] = [{**c["extra"], "id": c["id"] or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                                  "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for _, c in sorted(calls.items())]
        return msg, use

    # ---------------------------------------------------------------- tools

    def run(self, tc: dict, pics: list) -> dict:
        """One tool call: the gate, the tool, the hooks after it; always answers the model."""
        tid, name, extra, detail_ = tc["id"], tc["function"]["name"], "", None
        try:
            inp = json.loads(tc["function"]["arguments"])
            if not isinstance(inp, dict):
                raise ValueError
        except ValueError:
            inp, why = {}, "the arguments are not a JSON object"
        else:
            why = "" if name in self.tools or name in self.connected() else gate.NO_GATE.format(tool=name) if "gates" not in self.route.caps else f"no tool named {name}"
        self.emit.tool(tid, name, inp)
        if not why and name == "Bash":
            if not isinstance(inp.get("command"), str) or not inp["command"].strip():
                why = "A non-empty command is required."
            elif any(inp.get(k, False) is not False for k in ("run_in_background", "background", "tty")):
                why = "This shell supports foreground commands only. No command was started."
        why = why or self.gate.before(name, inp, tid)
        if why:
            out, bad = why, True
        else:
            try:
                out, bad, detail_ = self.do_mcp(name, inp) if name in self.connected() else getattr(self, "do_" + name.lower())(inp)
            except (OSError, KeyError, ValueError, TypeError) as e:
                out, bad = f"{type(e).__name__}: {e}", True
            extra = self.gate.after(name, inp, detail_ or out, tid)
        pic = None
        if isinstance(out, dict):
            out, pic = "image attached", out
        self.emit.tool_result(tid, out, bad, detail_)
        content = out + (f"\n\n{extra}" if extra else "")
        if pic:
            pics.append({"role": "user", "content": [{"type": "text", "text": f"The image from {inp.get('file_path')}:"}, pic]})
        return {"role": "tool", "tool_call_id": tid, "content": content or "(no output)"}

    def connected(self) -> dict:
        return self.hub.tools if self.hub else {}

    def connect(self, prompt: str):
        """Open the connectors this turn is scoped to (runtime.scope); one that fails is named to the model and the job log."""
        if "mcp" not in self.route.caps or "gates" not in self.route.caps or self.allowed is not None:
            return
        try:
            from .runtime import scope
            want = scope(self.req, getattr(self, "role", "dispatch"), self.cwd, prompt, tuple(self.hub.conns) if self.hub else ())
        except Exception:           # noqa: BLE001 (a broken toolset must not stop the turn)
            want = {}
        if not want:
            return
        if self.hub is None:
            self.hub = mcp.Hub({v.get("key_env") for v in store.catalog.PROVIDERS.values()}, self.cwd)
        failed = self.hub.open(want)
        if failed:
            import sys
            print(f"Connectors that failed to start: {', '.join(f'{n} ({self.hub.broken[n]})' for n in failed)}", file=sys.stderr)

    def do_mcp(self, name, inp):
        out, bad = self.hub.call(name, inp)
        if len(out) > OUTPUT_CHARS:
            out = out[:OUTPUT_CHARS] + f"\n[... {len(out) - OUTPUT_CHARS} characters left out ...]"
        return out, bad, None

    def path(self, inp) -> Path:
        return Path(self.cwd, os.path.expanduser(inp["file_path"]))

    def do_bash(self, inp):
        limit = min(int(inp.get("timeout") or 120_000), 600_000) / 1000
        hidden = {v.get("key_env") for v in store.catalog.PROVIDERS.values()}
        env = {k: v for k, v in os.environ.items() if k not in hidden}
        self.proc = subprocess.Popen(["/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/sh", "-c", inp["command"]], cwd=self.cwd, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     errors="replace", start_new_session=True)
        try:
            out, _ = self.proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            self.kill()
            out = (self.proc.communicate()[0] or "") + f"\n[stopped after {limit:.0f} s]"
        if len(out) > OUTPUT_CHARS:
            out = out[:OUTPUT_CHARS // 2] + f"\n[... {len(out) - OUTPUT_CHARS} characters left out ...]\n" + out[-OUTPUT_CHARS // 2:]
        code = self.proc.returncode
        return out + (f"\n[exit {code}]" if code else ""), bool(code), {"stdout": out, "stderr": "", "interrupted": code is not None and code < 0}

    def do_read(self, inp):
        p = self.path(inp)
        if (mimetypes.guess_type(p.name)[0] or "").startswith("image/"):
            return (picture(str(p)), False, {"type": "image"}) if self.images else ("this AI cannot see images", True, None)
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(int(inp.get("offset") or 1), 1)
        part = lines[start - 1:start - 1 + int(inp.get("limit") or 2000)]
        text = "\n".join(f"{n}\t{x[:2000]}" for n, x in enumerate(part, start))[:OUTPUT_CHARS * 3]
        return text or "(empty)", False, {"type": "text", "file": {"filePath": str(p), "numLines": len(part)}}

    def do_write(self, inp):
        p, body = self.path(inp), str(inp["content"])
        new = not p.exists()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        return f"wrote {p}", False, {"type": "create", "content": body} if new else None

    def do_edit(self, inp):
        p, old = self.path(inp), inp["old_string"]
        text = p.read_text(encoding="utf-8")
        n = text.count(old) if old else 0
        if not n or n > 1 and not inp.get("replace_all"):
            return f"old_string found {n} times; it must match exactly once", True, None
        p.write_text(text.replace(old, inp["new_string"]), encoding="utf-8")
        return f"edited {p}", False, None

    def kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass

    def stop(self):
        self.stopping = True
        self.kill()
        if self.hub:
            self.hub.close()


def picture(path: str) -> dict:
    kind = mimetypes.guess_type(path)[0] or "image/png"
    return {"type": "image_url", "image_url": {"url": f"data:{kind};base64," + base64.b64encode(Path(path).read_bytes()).decode()}}


def plain(m: dict) -> str:
    c = m.get("content")
    text = c if isinstance(c, str) else " ".join(x.get("text") or "[image]" for x in c or [])
    return text + "".join(f" [called {t['function']['name']} {t['function']['arguments'][:2000]}]" for t in m.get("tool_calls") or [])
