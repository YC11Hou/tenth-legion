# SPDX-License-Identifier: MIT
"""AI Legion invocation contract. Only the process boundary knows about provider CLIs."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

WIRE = "--tenthlegion-v1"


@dataclass
class Call:
    prompt: str = ""
    model: str = ""
    effort: str = ""
    system: str = ""
    session: str = ""
    resume: str = ""
    persist: bool = True
    streaming: bool = False
    lines: bool = False
    partial: bool = False
    tools: list | None = field(default_factory=list)
    settings: dict = field(default_factory=dict)
    schema: dict | None = None
    max_turns: int | None = None
    connectors: list | None = None
    mcp: dict = field(default_factory=dict, repr=False)
    switch: bool = False
    usage_source: str = ""
    ai: str = ""                # a `named` AI for this one run, instead of the role's

    @classmethod
    def legacy(cls, req):
        if isinstance(req, cls):
            return req
        return cls(req.prompt, req.get("--model", ""), req.get("--effort", ""), req.system,
                   req.get("--session-id", ""), req.get("--resume", ""), req.persist, req.streaming,
                   req.get("--output-format") == "stream-json", "--include-partial-messages" in req.opts,
                   None if req.tools is None else sorted(req.tools), req.settings, req.schema,
                   int(req.get("--max-turns")) if req.get("--max-turns") else None,
                   [] if "--strict-mcp-config" in req.opts or "--mcp-config" in req.opts else None, req.mcp)

    def command(self, program):
        if Path(program).resolve().parent == Path(__file__).resolve().parent / "entry":
            if self.mcp:
                raise ValueError("Pass connector names, never credentials")
            return [program, WIRE, json.dumps(asdict(self), ensure_ascii=False)]
        return [program, *self.claude()]

    def claude(self):
        args = ["-p"]
        if self.prompt:
            args.append(self.prompt)
        if self.tools is None:
            args += ["--permission-mode", "bypassPermissions"] if self.streaming else ["--dangerously-skip-permissions"]
        else:
            args += ["--tools", ",".join(self.tools)]
        for flag, value in (("--model", self.model), ("--effort", self.effort),
                            ("--append-system-prompt" if self.tools is None else "--system-prompt", self.system),
                            ("--resume", self.resume), ("--session-id", self.session), ("--max-turns", self.max_turns)):
            if value:
                args += [flag, str(value)]
        if self.switch:
            args += ["--allow-account-switch"]
        if self.streaming:
            args += ["--input-format", "stream-json", "--thinking-display", "summarized", "--forward-subagent-text"]
        if self.partial:
            args += ["--include-partial-messages"]
        args += ["--output-format", "stream-json" if self.lines else "json"]
        if self.lines:
            args += ["--verbose"]
        if not self.persist:
            args += ["--no-session-persistence"]
        if self.tools == []:
            args += ["--disable-slash-commands"]
        if self.settings or self.streaming:
            args += ["--settings", json.dumps(self.settings, ensure_ascii=False)]
        if self.schema is not None:
            args += ["--json-schema", json.dumps(self.schema)]
        if self.connectors is not None:
            args += ["--strict-mcp-config"]
            if self.mcp:
                args += ["--mcp-config", json.dumps({"mcpServers": self.mcp}, ensure_ascii=False)]
        return args


def scope(call, role, cwd, prompt, inherited=()):
    """Resolve names inside the worker. Never widen strict, judge or read-only requests."""
    if call.tools is not None or role == "judge":
        return {}
    if call.connectors == []:
        return call.mcp
    import sys
    directory = str(Path(__file__).resolve().parents[1] / "dispatch")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import toolset
    available = toolset.available(cwd)
    names = call.connectors
    if names is None:
        if role == "chat":
            names = toolset.servers(cwd, prompt, inherited=inherited)
        else:
            names = ()
    if "*" in names:
        names = available
    return {k: available[k] for k in names if k in available}
