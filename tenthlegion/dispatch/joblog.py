#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""What a job's stream log (<job>.log) says it did, read once and then only as far as it grew.

Why (2026-12-23, M0195): the end of every turn read the whole log five to seven times (tool counts, files it wrote, its texts,
its mail calls), each time as one string and a list of its lines. On 4b0d's 69 MB log three turns took a worker from 25 to
1219, 2274 and 3327 MB, 2734 MB of it never given back; that night it stood at 663 MB beside others at about 50.
Lines are read one by one from where the last read ended; only what the readers ask for is kept. Python 3.9 compatible."""
from __future__ import annotations

import json
import threading
from collections import OrderedDict

import jobfiles

KEEP = 2                        # logs remembered at once: a worker has its own, the service passes over many
EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
WRITE_TOOLS = EDIT_TOOLS + ("apply_patch",)
_seen: "OrderedDict[str, dict]" = OrderedDict()
_lock = threading.Lock()


def _new() -> dict:
    return {"off": 0, "count": {}, "edited": {}, "cmds": [], "texts": [], "mail": [], "mail_named": False,
            "writes": [], "shells": [], "tool_seen": False}


def _fold(d, raw):
    """One line of the log into D."""
    if b"mcp__mail__" in raw:
        d["mail_named"] = True
    if b'"tool_use"' not in raw and b'"assistant"' not in raw:
        return                  # a tool's answer, up to 1 MB with a picture in it
    try:
        ev = json.loads(raw)
    except ValueError:
        return
    if not isinstance(ev, dict):
        return
    msg = ev.get("message")
    body = msg.get("content") if isinstance(msg, dict) else None
    main = ev.get("type") == "assistant" and not ev.get("parent_tool_use_id")
    for c in body if isinstance(body, list) else []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text" and main and not ev.get("isSidechain") and (c.get("text") or "").strip():
            d["texts"].append(c["text"])
        if c.get("type") != "tool_use":
            continue
        name, inp = str(c.get("name") or "?"), c.get("input") if isinstance(c.get("input"), dict) else {}
        d["tool_seen"] = True
        if name in WRITE_TOOLS:
            d["writes"].append(json.dumps(inp, ensure_ascii=False))
        elif isinstance(inp.get("command"), str):
            d["shells"].append(inp["command"])
        if not main:
            continue
        d["count"][name] = d["count"].get(name, 0) + 1
        if inp.get("file_path") and name in EDIT_TOOLS:
            d["edited"].setdefault(str(inp["file_path"]))
        if name == "Bash" and inp.get("command"):
            d["cmds"] = (d["cmds"] + [" ".join(str(inp["command"]).split())[:160]])[-15:]
        if name.startswith("mcp__mail__"):
            d["mail"].append((name, inp))


def read(path) -> dict:
    """The digest of the log at PATH, brought up to its end; OSError when there is none. The caller only reads it."""
    key = str(path)
    with _lock:
        size = jobfiles.size(path)
        d = _seen.get(key)
        if d is None or size < d["off"]:        # another file under the same name starts over
            d = _new()
        if size > d["off"]:
            with jobfiles.open(path) as f:
                f.seek(d["off"])
                for raw in f:
                    if not raw.endswith(b"\n"):          # still being written, unless it is whole already
                        try:
                            json.loads(raw)
                        except ValueError:
                            break
                    _fold(d, raw)
                    d["off"] += len(raw)
        _seen[key] = d
        _seen.move_to_end(key)
        while len(_seen) > KEEP:
            _seen.popitem(last=False)
        return dict(d, texts=list(d["texts"]), mail=list(d["mail"]), writes=list(d["writes"]), shells=list(d["shells"]),
                    count=dict(d["count"]), edited=list(d["edited"]))
