# SPDX-License-Identifier: MIT
"""One `claude` command line, parsed: what a caller wants, independent of which AI answers it."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

VALUE = {"--model", "--effort", "--permission-mode", "--append-system-prompt", "--system-prompt", "--session-id", "--resume",
         "--input-format", "--output-format", "--thinking-display", "--settings", "--max-turns", "--json-schema",
         "--tools", "--allowedTools", "--mcp-config", "--add-dir", "--setting-sources"}
SWITCH = {"-p", "--print", "--dangerously-skip-permissions", "--verbose", "--include-partial-messages",
          "--forward-subagent-text", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"}
IMAGE = re.compile(r"(/[^\s,;\"']+\.(?:png|jpe?g|gif|webp))", re.I)


class Unsupported(ValueError):
    pass


@dataclass
class Request:
    prompt: str = ""
    opts: dict = field(default_factory=dict)
    raw: list = field(default_factory=list)
    usage_source: str = ""

    @property
    def model(self):
        return self.get("--model", "")

    @property
    def max_turns(self):
        return self.get("--max-turns")

    def get(self, flag, default=None):
        return self.opts.get(flag, default)

    @property
    def streaming(self) -> bool:
        return self.get("--input-format") == "stream-json"

    @property
    def persist(self) -> bool:
        return "--no-session-persistence" not in self.opts

    @property
    def settings(self) -> dict:
        return _json(self.get("--settings")) or {}

    @property
    def schema(self):
        return _json(self.get("--json-schema"))

    @property
    def mcp(self) -> dict:
        return (_json(self.get("--mcp-config")) or {}).get("mcpServers") or {}

    @property
    def tools(self):
        """None = every tool; else the exact set the caller allowed (empty for a plain question)."""
        v = self.get("--tools")
        asked = None if v is None else _names(v)
        if "--dangerously-skip-permissions" in self.opts or self.get("--permission-mode") == "bypassPermissions":
            return asked
        granted = _names(self.get("--allowedTools") or "") | {"Read"}       # nobody is there to approve anything else
        return granted if asked is None else asked & granted

    @property
    def system(self) -> str:
        return self.get("--system-prompt") or self.get("--append-system-prompt") or ""


def _names(value: str) -> set:
    return {x.strip() for x in value.split(",") if x.strip()}


def _json(value):
    if not value:
        return None
    if not value.lstrip().startswith("{"):
        value = Path(value).read_text(encoding="utf-8")
    return json.loads(value)


def parse(argv: list) -> Request:
    """An option this module does not know is an error: ignoring one could drop a safety setting."""
    req, i = Request(raw=list(argv)), 0
    while i < len(argv):
        a = argv[i]
        name, eq, inline = a.partition("=")
        if a in SWITCH:
            req.opts[a] = True
        elif name in VALUE and eq:
            req.opts[name] = inline
        elif a in VALUE:
            i += 1
            if i >= len(argv):
                raise Unsupported(f"{a} needs a value")
            req.opts[a] = argv[i]
        elif a.startswith("-") and len(a) > 1 and not req_text(a):
            raise Unsupported(f"option not supported by this AI adapter: {a}")
        else:
            req.prompt = a if not req.prompt else req.prompt + "\n" + a
        i += 1
    return req


def req_text(a: str) -> bool:
    """A prompt may itself start with a dash ("- item"); an option is one dashed word."""
    return bool(re.search(r"\s", a))


def in_parts(doc: Path, depth=5) -> list:
    """DOC and the files it takes in by a line `@path` of its own, as Claude Code reads them: each once, missing ones left out.
 A `<!-- part path -->` line names what Claude Code gets by hook, row by row (core/keyrows.py): without that hook, whole."""
    out, left = [], [(Path(doc), depth)]
    while left:
        p, n = left.pop(0)
        if p.is_file() and p.resolve() not in [x.resolve() for x in out]:
            out.append(p)
            found = re.findall(r"^(?:@|<!-- part )(\S+?)(?: -->)?[ \t]*$", p.read_text(encoding="utf-8", errors="replace"), re.M) if n else []
            left = [(p.parent / Path(x).expanduser(), n - 1) for x in found] + left
    return out


def images_in(text: str) -> list:
    """Image files named in a prompt that exist on this Mac."""
    out = []
    for p in IMAGE.findall(text or ""):
        if p not in out and Path(p).is_file():
            out.append(p)
    return out


def structured(text: str, schema: dict):
    """The JSON object in TEXT when it has every key SCHEMA requires, else None."""
    a, b = (text or "").find("{"), (text or "").rfind("}")
    try:
        out = json.loads(text[a:b + 1])
    except ValueError:
        return None
    return out if isinstance(out, dict) and all(k in out for k in schema.get("required") or []) else None
