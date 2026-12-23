#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""PreToolUse hook on the Agent / Task and Workflow tools: a subagent that analyses, judges or writes code never runs on a small model.

the user weak models get subagent work wrong; the built-in page reader (web-fetch) may stay on its own.
CLAUDE_CODE_SUBAGENT_MODEL is only a default (a model named in the call or in the agent's definition wins over it), and
CLAUDE_CODE_SUBAGENT_MODEL_FORCE would move web-fetch as well, so the call itself is rewritten: any model but a strong one
becomes "opus", also where a workflow script (inline, a file, a saved one) or its args name it. With another AI behind Claude Code that alias is its strongest model (ai/shim.py). Codex's hook can only
refuse, so a helper that names a model is sent back: without one it runs on the account's strongest (ai/codex.py strongest).

What no text shows, a name a workflow script puts together or one inside a built-in workflow, is settled where the agent starts:
mod_env loads submodel-mod/, whose agent.spawn hook sees every subagent with its type and model before it runs.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

MATCHER = "Agent|Task|Workflow"
MOD = Path(__file__).resolve().with_name("submodel-mod")
KEPT = ("web-fetch", "fork")        # the page reader keeps its small model; a fork always runs on its parent's
CODEX = "Blocked by Tenth Legion: do not name a model for a helper. Call spawn_agent again without `model`: it then runs on the strongest model of this account."


QUOTED = r"""(?P<q>['"`])(?P<model>%s)(?P=q)"""
NAMED = re.compile(r"""(?P<key>(?<![\w.])(?:model|"model"|'model')\s*:\s*)""" + QUOTED % r"[\w./:@\[\]-]+")       # model: "..."
SMALL = re.compile("(?P<key>)" + QUOTED % r"(?:haiku|sonnet|(?:[\w.-]+/)?claude-[\w.-]*(?:haiku|sonnet)[\w.-]*)(?:\[1m\])?")     # kept in a constant


def merge(hooks: dict, python: str) -> dict:
    cmd = {"type": "command", "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__).resolve()))}", "timeout": 20}
    hooks.setdefault("PreToolUse", []).append({"matcher": MATCHER, "hooks": [cmd]})
    return hooks


def mod_env(env=None) -> dict:
    """What a claude gets in its environment to load the mod, beside any plugin folders already named there. Not watched:
 a terminal session that reloads a mod on change also writes its type files into the folder, here the live checkout."""
    there = (os.environ if env is None else env).get("CLAUDE_CODE_PLUGIN_DIRS") or ""
    return {"CLAUDE_CODE_PLUGIN_DIRS": os.pathsep.join(dict.fromkeys([*filter(None, there.split(os.pathsep)), str(MOD)])), "CLAUDE_CODE_PLUGIN_DIR_WATCH": "0"}


def env(base=None) -> dict:
    """Both variables of a session that may start subagents. Every such session in Tenth Legion gets these and merge or flags."""
    return {"CLAUDE_CODE_SUBAGENT_MODEL": "opus", **mod_env(base)}


def flags(python: str) -> list:
    """The hook as arguments, for a call that passes no settings of its own."""
    return ["--settings", json.dumps({"hooks": merge({}, python)})]


def alias() -> str:
    """The alias that reaches the strongest model here. Claude Code runs "opus" on the task's own version when the task is on
 an Opus, so at an address where that one is older than the helper model, shim.py puts the latter behind "sonnet"."""
    top = os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL") or ""
    older = "opus" in (os.environ.get("ANTHROPIC_MODEL") or "") and top != os.environ["ANTHROPIC_MODEL"]
    return "sonnet" if older and top and top == os.environ.get("ANTHROPIC_DEFAULT_SONNET_MODEL") else "opus"


def answer(tool_input: dict) -> dict | None:
    """What the hook says about this call, None to leave it as it is."""
    kind, model = tool_input.get("subagent_type") or "", str(tool_input.get("model") or "")
    if kind == "codex":
        return {"permissionDecision": "deny", "permissionDecisionReason": CODEX} if model else None
    best = alias()
    if kind in KEPT or model in (best, "fable"):
        return None
    return {"updatedInput": {**tool_input, "model": best}}


def strong(model: str) -> bool:
    return model in (alias(), "inherit") or "fable" in model


def reads_pages(script: str, at: int) -> bool:
    """Whether the options object around AT is a web-fetch agent's: that one keeps the model it names."""
    start, end = script.rfind("{", 0, at), script.find("}", at)
    return start >= 0 and end >= 0 and "web-fetch" in script[start:end]


def rewrite(script: str) -> str:
    """SCRIPT with every small model it names as a literal turned into the strongest."""
    def fix(m):
        if strong(m["model"]) or reads_pages(m.string, m.start()):
            return m[0]
        return f"{m['key']}{m['q']}{alias()}{m['q']}"
    return SMALL.sub(fix, NAMED.sub(fix, script))


def fix_args(value, key=""):
    if isinstance(value, dict):
        return {k: fix_args(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [fix_args(v, key) for v in value]
    return alias() if isinstance(value, str) and SMALL.fullmatch(f'"{value}"') and "model" in key.lower() else value


def workflow(tool_input: dict, cwd: str = "") -> dict | None:
    """A workflow's agents never pass the Agent tool, so its script is corrected before it runs; a file is handed in as text."""
    out, script = dict(tool_input), tool_input.get("script") or ""
    path, name = tool_input.get("scriptPath"), tool_input.get("name")
    if path or name:
        files = [Path(cwd, path).expanduser()] if path else [
            d / ".claude/workflows" / (name + ext) for d in (Path(cwd or "."), Path.home()) for ext in (".js", ".mjs")]
        script = next((f.read_text(encoding="utf-8") for f in files if f.is_file()), "")
    fixed = rewrite(script)
    if fixed != script:
        out = {**{k: v for k, v in out.items() if k not in ("scriptPath", "name")}, "script": fixed}
    if "args" in out:
        out["args"] = fix_args(out["args"])
    return {"updatedInput": out} if out != tool_input else None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        tool, inp = event.get("tool_name"), event.get("tool_input") or {}
        out = workflow(inp, event.get("cwd") or "") if tool == "Workflow" else answer(inp) if tool in MATCHER.split("|") else None
    except Exception as e:                      # noqa: BLE001 (fail open: never wedge an agent)
        print(f"tenthlegion submodel error (allowing): {e!r}", file=sys.stderr)
        return 0
    if out:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **out}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
