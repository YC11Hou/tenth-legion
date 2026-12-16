#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Small helpers an Agent Client Protocol program starts by itself (acp.py); standard library only.

 bridge.py tools SOCKET an MCP server over stdio whose answers come from the Tenth Legion run behind SOCKET
 bridge.py only PREFIX a PreToolUse hook: allows the connector tools whose name starts with PREFIX, denies all else
"""
import json
import os
import socket
import sys
import threading


def tools(path: str):
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)

    def back():
        for line in s.makefile("rb"):
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        os._exit(0)         # the run ended: no tool may outlive it
    threading.Thread(target=back, daemon=True).start()
    for line in sys.stdin.buffer:
        s.sendall(line)


def only(prefix: str):
    try:
        name = str(json.load(sys.stdin).get("toolName") or "")
    except (ValueError, AttributeError):
        name = ""
    ok = name.startswith(prefix) or name == "search_tool"
    print(json.dumps({"decision": "allow" if ok else "deny", "reason": "only Tenth Legion's own tools may run here"}))


if __name__ == "__main__":
    {"tools": tools, "only": only}[sys.argv[1]](sys.argv[2])
