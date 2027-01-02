# SPDX-License-Identifier: MIT
"""stream-json events from `claude -p` -> channel-agnostic progress events, plus Claude-Code-style tool labels."""

import json
import re
from pathlib import Path

from .config import WORKSPACE
from .diffs import EDIT_TOOLS, diff


AGENT_TOOLS = ("Agent", "Task")
JOB_ID = r"J\d{8}-\d{6}-[0-9a-f]{4}"
PREVIEW_LINES, PREVIEW_COLS, TODO_KEEP = 3, 160, 20
TASK_KEEP = 400             # how much of the task given to a parallel helper its step shows


def without_pictures(line: bytes) -> bytes:
    """A stream line with the picture bytes in it left out: a screenshot is written twice into one line, about 1 MB, and
 no step shows it; parsing 200 MB of them held every other request up for a second (2026-12-17)."""
    for key in (b'"type": "base64", "data": "', b'"type": "image", "file": {"base64": "'):
        at = line.find(key)
        while at >= 0:
            at += len(key)
            end = line.find(b'"', at)
            if end - at > 4096:
                line = line[:at] + line[end:]
            at = line.find(key, at)
    return line


def dispatched_jobs(text):
    """Job ids that `dispatch.py run` / `follow` printed: a DISPATCH_JOB / DISPATCH_FOLLOW {json} line, else the
 "dispatched <id> →" line. Only a line that begins so: an agent reading a chat log meets those words inside a
 record and was linked to its own job."""
    found = []
    for line in str(text or "").splitlines():
        m = re.match(r"\s*DISPATCH_(?:JOB|FOLLOW) (\{.*\})\s*$", line)
        try:
            jid = json.loads(m.group(1)).get("id") if m else None
        except ValueError:
            jid = None
        m2 = None if jid else re.match(r"\s*dispatched (" + JOB_ID + r")\b", line)
        jid = jid or (m2 and m2.group(1))
        if jid and re.fullmatch(JOB_ID, str(jid)) and jid not in found:
            found.append(jid)
    return found


def is_dispatch(name, inp):
    return name == "Bash" and isinstance(inp, dict) and bool(re.search(r"dispatch\.py\b.*\b(run|follow)\b", str(inp.get("command") or "")))


def tool_label(name, inp, subagent_model="opus"):
    """The tool name exactly as Claude Code's transcript prints it before the parentheses: Bash, Read, Update, Search…"""
    inp = inp if isinstance(inp, dict) else {}
    if name in AGENT_TOOLS:
        kind = str(inp.get("subagent_type") or "Task")
        return "general-purpose" if kind == "codex" else kind       # Codex's one kind of helper says nothing about its work
    if name.startswith("mcp__"):
        parts = name.split("__")
        return f"{parts[1] if len(parts) > 1 else ''} - {parts[2] if len(parts) > 2 else ''} (MCP)"
    return {"Edit": "Update", "MultiEdit": "Update", "NotebookEdit": "Update", "Grep": "Search", "Glob": "Search",
            "WebFetch": "Fetch", "WebSearch": "Web Search", "TodoWrite": "Update Todos", "KillShell": "Kill Shell",
            "TaskOutput": "Task Output"}.get(name, name)


def short_path(p):
    """Workspace-relative, ~ for home: how Claude Code prints a path."""
    return str(p or "").replace(str(WORKSPACE) + "/", "").replace(str(Path.home()), "~")


def tool_arg(name, inp):
    """What Claude Code prints inside the parentheses, e.g. Bash(ls /tmp), Search(pattern: "x", path: "tenthlegion")."""
    inp = inp if isinstance(inp, dict) else {}
    first = lambda v, n=160: (str(v or "").strip().splitlines() or [""])[0][:n]
    if name == "Bash":
        return " ".join(str(inp.get("command") or "").split())[:200]   # multi-line scripts read as one line
    if name in ("Read", "Edit", "MultiEdit", "Write"):
        return short_path(inp.get("file_path"))
    if name == "NotebookEdit":
        return short_path(inp.get("notebook_path"))
    if name in ("Grep", "Glob"):
        where = f', path: "{short_path(inp["path"])}"' if inp.get("path") else ""
        return f'pattern: "{first(inp.get("pattern"), 80)}"' + where
    if name == "WebFetch":
        return first(inp.get("url"))
    if name == "WebSearch":
        return f'"{first(inp.get("query"))}"' if inp.get("query") else ""
    if name in AGENT_TOOLS:
        return first(inp.get("description") or inp.get("prompt"), 120)
    if name == "SendMessage":
        return ": ".join(x for x in (first(inp.get("to"), 40), first(inp.get("summary") or inp.get("message"), 120)) if x)
    if name == "Skill":
        return first(inp.get("skill") or inp.get("name"))
    if name.startswith("mcp__") and inp:
        return ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in inp.items())[:160]
    return ""


def output_preview(name, result, content, is_error, n=PREVIEW_LINES):
    """The first lines of a command's output, or a web search's first results, shown under its ⎿ line."""
    if name == "WebSearch" and not is_error:
        return "\n".join(f"{t[:80]} · {u}"[:PREVIEW_COLS * 2] for t, u in web_rows(result)[:n])
    if name != "Bash" or is_error:
        return ""
    r = result if isinstance(result, dict) else {}
    lines = [x.rstrip()[:PREVIEW_COLS] for x in (r.get("stdout") or result_text(content) or "").strip("\n").splitlines()]
    return "\n".join(lines[:n])


def web_rows(result):
    """A web search's results as (title, address): every runtime hands them over in Claude Code's own result shape."""
    blocks = result.get("results") if isinstance(result, dict) else None
    return [(" ".join(str(r.get("title") or "").split()), str(r["url"])) for b in blocks or [] if isinstance(b, dict)
            for r in (b.get("content") if isinstance(b.get("content"), list) else []) if isinstance(r, dict) and r.get("url")]


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def edit_outcome(d, path=""):
    """Claude Code's "Updated x with 2 additions and 1 removal" / "Wrote 12 lines to x" for an edit with a diff."""
    if d.get("new"):
        return f"Wrote {plural(d['add'], 'line')}" + (f" to {path}" if path else "")
    parts = [plural(d["add"], "addition")] * bool(d["add"]) + [plural(d["del"], "removal")] * bool(d["del"])
    return f"Updated {path or 'file'}" + (" with " + " and ".join(parts) if parts else "")


def todo_list(inp):
    """TodoWrite's list as [[status, text]] (pending / in_progress / completed), drawn as Claude Code's checklist."""
    return [[str(t.get("status") or "pending"), str(t.get("content") or t.get("activeForm") or "")[:120]]
            for t in (inp.get("todos") or [])[:TODO_KEEP] if isinstance(t, dict)]


def result_text(content):
    return content if isinstance(content, str) else "\n".join(
        c.get("text", "") for c in (content or []) if isinstance(c, dict) and c.get("type") == "text")


def tool_outcome(name, result, content, is_error):
    """The text after Claude Code's ⎿ for a finished call."""
    text = result_text(content)
    first = (text.strip().splitlines() or [""])[0][:160]
    r = result if isinstance(result, dict) else {}
    if is_error:
        return first if first.lower().startswith("error") else "Error: " + first if first else "Error"
    if name == "Bash":
        if r.get("interrupted"):
            return "Interrupted by user"
        n = len((r.get("stdout") or text or "").strip().splitlines())
        return plural(n, "line") if n else "(No content)"
    if name == "Read" and isinstance(r.get("file"), dict):
        f = r["file"]
        return f"Read {plural(f['numLines'], 'line')}" if f.get("numLines") else "Read image" if r.get("type") == "image" else "Read file"
    if name in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        return "Done"       # map replaces it with the diff's counts when there is one
    if name in ("Glob", "Grep") and r.get("numFiles") is not None:
        n = r.get("numLines") if r.get("mode") == "content" and r.get("numLines") is not None else r["numFiles"]
        return f"Found {plural(n, 'line' if r.get('mode') == 'content' else 'file')}"
    if name == "WebSearch" and web_rows(r):
        return plural(len(web_rows(r)), "result")
    if name in AGENT_TOOLS and r.get("totalToolUseCount") is not None:
        secs = round((r.get("totalDurationMs") or 0) / 1000)
        took = f" · {secs // 60}m {secs % 60}s" if secs >= 60 else f" · {secs}s" if secs else ""
        return f"Done ({plural(r['totalToolUseCount'], 'tool use')}{took})"
    if name == "TodoWrite":
        return ""
    return first


class StreamMapper:
    """stream-json lines -> channel-agnostic progress events (see Channel.progress).

 With --include-partial-messages a thinking / text block opens as a step when it starts and streams as deltas;
 the complete assistant message then closes that step with its final text. Tool calls appear at block start and
 are completed (label, argument) by the full message; their results close them with a one-line outcome.
 """

    def __init__(self, subagent_model="opus", role=None, on=""):
        self.model, self.seq, self.role, self.on = subagent_model, 0, role, on
        self.open = {}          # (parent, block index) -> step id, for the message being streamed
        self.unclosed = []      # [(parent, kind, step id)] streamed blocks waiting for their complete message
        self.tools = {}         # tool_use id -> tool name, for summarizing results
        self.said = {}          # parallel helper's tool_use id -> the last words its own steps showed
        self.inputs = {}        # tool_use id -> input of a file-editing call, for its diff when the result lacks a patch

    def _id(self):
        self.seq += 1
        return f"b{self.seq}"

    def _report(self, tid, text):
        """What a finished helper handed back, as its own last words, unless its steps already showed them."""
        text, flat = text.strip(), lambda x: "".join(x.split())     # noqa: E731
        said = self.said.pop(tid, "")
        if not text or said and flat(said)[-600:] in flat(text):
            return []
        return [{"type": "step", "id": self._id(), "kind": "text", "parent": tid, "text": text}]

    def map(self, data):
        kind, parent = data.get("type"), data.get("parent_tool_use_id")
        if kind == "stream_event":
            return self._partial(data.get("event") or {}, parent)
        content = (data.get("message") or {}).get("content")
        out = []
        if kind == "assistant" and isinstance(content, list):
            own = str(data["message"].get("model") or "")
            if own and own != "<synthetic>" and "claude" not in own:    # another model's helpers run on it unless told otherwise
                self.model = own
            for b in content:
                t = b.get("type")
                if t in ("thinking", "text"):
                    full = (b.get("thinking") if t == "thinking" else b.get("text")) or ""
                    if t == "text" and not full.strip():
                        continue
                    if t == "text" and self.role and data["message"].get("model") == "<synthetic>":     # Claude Code's own line for a failed call
                        import ai                       # only a failure needs it
                        full = ai.step(self.role, full, data.get("session_id") or data.get("sessionId"), on=self.on)
                    if t == "text" and parent:
                        self.said[parent] = full
                    sid = next((x for x in self.unclosed if x[0] == parent and x[1] == t), None)
                    if sid:
                        self.unclosed.remove(sid)
                    out.append({"type": "step_close" if sid else "step", "id": sid[2] if sid else self._id(),
                                "kind": t, "parent": parent, "text": full.strip()})
                elif t == "tool_use":
                    out.append(self._tool(b, parent))
        elif kind == "user" and isinstance(content, list):
            for b in content:
                if b.get("type") == "tool_result":
                    name = self.tools.get(b.get("tool_use_id"), "")
                    r = data.get("tool_use_result")
                    if name in AGENT_TOOLS and isinstance(r, dict) and r.get("isAsync") and not b.get("is_error"):
                        # background subagent: its steps and task_notification come later (often after the result)
                        out.append({"type": "tool_bg", "id": b.get("tool_use_id")})
                        continue
                    if name in AGENT_TOOLS and isinstance(r, dict) and r.get("totalToolUseCount") is not None and not b.get("is_error"):
                        out += self._report(b.get("tool_use_id"), result_text(r.get("content") or b.get("content")))
                    ev = {"type": "tool_done", "id": b.get("tool_use_id"), "error": bool(b.get("is_error")),
                          "out": tool_outcome(name, data.get("tool_use_result"), b.get("content"), b.get("is_error"))}
                    jobs = dispatched_jobs(result_text(b.get("content"))) if name == "Bash" else []
                    inp = self.inputs.pop(b.get("tool_use_id"), None)
                    d = None if b.get("is_error") else diff(name, inp, data.get("tool_use_result"))
                    if d:
                        ev["out"] = edit_outcome(d, short_path((inp or {}).get("file_path") or (inp or {}).get("notebook_path")))
                    pre = output_preview(name, data.get("tool_use_result"), b.get("content"), b.get("is_error"))
                    out.append(dict(ev, **({"jobs": jobs} if jobs else {}), **({"diff": d} if d else {}), **({"pre": pre} if pre else {})))
        elif kind == "system" and data.get("subtype") == "task_notification" and data.get("tool_use_id"):
            bad, r = data.get("status") not in (None, "completed"), data.get("result")
            helper = self.tools.get(data["tool_use_id"]) in AGENT_TOOLS and isinstance(r, dict) and r.get("totalToolUseCount") is not None
            if helper:
                out += self._report(data["tool_use_id"], result_text(r.get("content")))
            out.append({"type": "tool_done", "id": data["tool_use_id"], "error": bad,
                        "out": tool_outcome("Agent", r, "", False) if helper and not bad else str(data.get("summary") or "")[:160]})
        return out

    def _tool(self, b, parent):
        name, inp = b.get("name") or "", b.get("input") if isinstance(b.get("input"), dict) else {}
        self.tools[b.get("id")] = name
        if name in EDIT_TOOLS and inp:
            self.inputs[b.get("id")] = inp
        ev = {"type": "tool", "id": b.get("id"), "parent": parent, "name": name, "agent": name in AGENT_TOOLS,
              "label": tool_label(name, inp, self.model), "arg": tool_arg(name, inp)}
        if name in AGENT_TOOLS:
            ev.update(model=str(inp.get("model") or self.model), desc=str(inp.get("description") or "")[:120])
            if inp.get("prompt"):
                ev["task"] = str(inp["prompt"]).strip()[:TASK_KEEP]
        if is_dispatch(name, inp):
            ev["dispatch"] = True
        if name == "TodoWrite" and inp.get("todos"):
            ev["todos"] = todo_list(inp)
        return ev

    def _partial(self, ev, parent):
        t = ev.get("type")
        if t == "message_start":
            self.open = {k: v for k, v in self.open.items() if k[0] != parent}
        elif t == "content_block_start":
            cb = ev.get("content_block") or {}
            if cb.get("type") == "tool_use":
                return [self._tool(cb, parent)]
            if cb.get("type") in ("thinking", "text"):
                sid = self._id()
                self.open[(parent, ev.get("index"))] = sid
                self.unclosed.append((parent, cb["type"], sid))
                return [{"type": "step_open", "id": sid, "kind": cb["type"], "parent": parent}]
        elif t == "content_block_delta":
            d = ev.get("delta") or {}
            chunk = d.get("thinking") if d.get("type") == "thinking_delta" else d.get("text") if d.get("type") == "text_delta" else None
            sid = self.open.get((parent, ev.get("index")))
            if chunk and sid:
                return [{"type": "delta", "id": sid, "text": chunk}]
        return []
