# SPDX-License-Identifier: MIT
"""Writes the stream-json lines of `claude -p` for an adapter, so every reader in Tenth Legion stays the same."""
from __future__ import annotations

import json
import sys
import time
import uuid


class Emitter:
    def __init__(self, req, session: str, model: str, out=None):
        self.req, self.session, self.model, self.out = req, session, model, out or sys.stdout
        self.lines = req.get("--output-format") == "stream-json"
        self.partial = "--include-partial-messages" in req.opts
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

    def assistant(self, blocks: list, usage=None):
        self.n += 1
        self.line({"type": "assistant", "parent_tool_use_id": None,
                   "message": {"id": f"msg_{uuid.uuid4().hex[:16]}", "role": "assistant", "model": self.model,
                               "content": blocks, "usage": usage or {}}})

    def text(self, text: str, usage=None):
        self.assistant([{"type": "text", "text": text}], usage)

    def tool(self, tid: str, name: str, inp: dict):
        self.assistant([{"type": "tool_use", "id": tid, "name": name, "input": inp}])

    def tool_result(self, tid: str, text: str, error=False, detail=None):
        self.line({"type": "user", "parent_tool_use_id": None, "tool_use_result": detail,
                   "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                            "content": text, "is_error": bool(error)}]}})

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
