# SPDX-License-Identifier: MIT
"""Public event sink. Only this compatibility writer knows the historical transcript layout."""
from __future__ import annotations

import json
import re
import sys
import time
import uuid


_CREDENTIAL = re.compile(
    r"""(?ix)(?:\b(?:password|secret|(?:access[_-]?|refresh[_-]?)?token|api[_-]?key|authorization|cookie)"""
    r"""["']?\s*[:=]\s*\S|\bbearer\s+\S)""")


_PRIVATE_BLOCKS = frozenset(("thinking", "redacted_thinking", "reasoning", "thinking_delta",
                             "reasoning_delta", "signature_delta"))


SUMMARY = "tenthlegion_summary"


def _private(block):
    """A thought is shown only when AI Legion's own adapter marked it as the summary the provider writes for the reader."""
    return isinstance(block, dict) and block.get("type") in _PRIVATE_BLOCKS and block.get(SUMMARY) is not True


def public_event(data):
    """Remove provider-private blocks from a public copy, never from the CLI's resume history."""
    if not isinstance(data, dict):
        return data
    event = data.get("event")
    if isinstance(event, dict):
        for key in ("content_block", "delta"):
            if _private(event.get(key)):
                return None
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        kept = [b for b in content if not _private(b)]
        if len(kept) != len(content):
            return {**data, "message": {**message, "content": kept}}
    return data


def display_result(text: str) -> str:
    """Filter only the transcript copy, without persisting tool output in the vault."""
    if not text:
        return text
    from core import vault
    from . import store
    return store.redact("\n".join("***" if _CREDENTIAL.search(line) or vault.find(line) else line
                                  for line in text.split("\n")))


class Emitter:
    def __init__(self, req, session: str, model: str, out=None):
        self.req, self.session, self.model, self.out = req, session, model, out or sys.stdout
        from .runtime import Call
        call = Call.legacy(req)
        self.lines, self.partial = call.lines, call.partial
        self.n, self.t0, self.index = 0, time.time(), 0

    def line(self, data: dict):
        if self.lines or data.get("type") == "result":
            self.out.write(json.dumps({**data, "session_id": self.session}, ensure_ascii=False) + "\n")
            self.out.flush()

    def init(self, tools=(), cwd=""):
        self.line({"type": "system", "subtype": "init", "model": self.model, "tools": list(tools), "cwd": cwd})

    def turn(self):
        self.t0, self.n = time.time(), 0

    def message_start(self):
        self.index = 0
        self._event({"type": "message_start"})

    def _event(self, ev):
        if self.partial:
            self.line({"type": "stream_event", "event": ev, "parent_tool_use_id": None})

    def open(self, kind: str) -> int:
        i, self.index = self.index, self.index + 1
        self._event({"type": "content_block_start", "index": i, "content_block": {"type": kind}})
        return i

    def delta(self, i: int, kind: str, text: str):
        self._event({"type": "content_block_delta", "index": i, "delta": {"type": f"{kind}_delta", kind: text}})

    def assistant(self, blocks: list, usage=None, parent=None):
        self.n += 1
        self.line({"type": "assistant", "parent_tool_use_id": parent,
                   "message": {"id": f"msg_{uuid.uuid4().hex[:16]}", "role": "assistant", "model": self.model,
                               "content": blocks, "usage": usage or {}}})

    def text(self, text: str, usage=None, parent=None):
        self.assistant([{"type": "text", "text": text}], usage, parent)

    def summary(self, text: str, parent=None):
        """The provider's own summary of its reasoning, written to be read; the reasoning itself never comes here."""
        self.assistant([{"type": "thinking", "thinking": display_result(text), SUMMARY: True}], parent=parent)

    def tool(self, tid: str, name: str, inp: dict, parent=None):
        """PARENT: the step of the parallel helper that made this call, None for the main agent."""
        self.assistant([{"type": "tool_use", "id": tid, "name": name, "input": inp}], parent=parent)

    def tool_result(self, tid: str, text: str, error=False, detail=None, parent=None):
        visible = display_result(text)
        if isinstance(detail, dict):
            detail = detail.copy()
            for key in ("stdout", "stderr", "content"):
                value = detail.get(key)
                if isinstance(value, str):
                    detail[key] = visible if value == text else display_result(value)
        self.line({"type": "user", "parent_tool_use_id": parent, "tool_use_result": detail,
                   "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                            "content": visible, "is_error": bool(error)}]}})

    def result(self, text: str, error=False, structured=None, usage=None, cost=None):
        data = {"type": "result", "subtype": "error_during_execution" if error else "success", "is_error": bool(error),
                "result": text, "num_turns": max(self.n, 1), "duration_ms": int((time.time() - self.t0) * 1000),
                "total_cost_usd": cost, "usage": usage or {}}
        if structured is not None:
            data["structured_output"] = structured
        self.line(data)

    def idle(self):
        """A control message (/compact) answered without a model turn."""
        self.line({"type": "result", "subtype": "success", "is_error": False, "result": "", "num_turns": 0,
                   "duration_ms": 0, "total_cost_usd": 0})
