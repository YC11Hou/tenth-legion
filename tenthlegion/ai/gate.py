#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The safety gate in front of every tool call an adapter runs: the caller's own hooks and deny rules, fail closed.

Tenth Legion hands its guards to Claude Code as --settings (PreToolUse / PostToolUse / Stop hooks, permission deny rules).
Gate runs exactly those for the other runtimes, with Claude Code's tool names and hook input, so each guard is written
once. Claude Code lets a call through when a guard crashes; here a guard that fails, times out or cannot start denies.

 gate.py hook STATE_FILE Codex calls this for PreToolUse / PostToolUse (its hook input on stdin)

limits is the rule for a runtime without proven gates: it may only read. No commands, no edits, no connectors.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path

READ_ONLY = frozenset({"Read"})
CODEX_READ = frozenset({"view_image", "update_plan", "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource",
                        "tool_search"})
DEFAULT_TIMEOUT = 60
NO_GATE = "Tenth Legion's safety checks cannot run on this AI, so it may only read: {tool} was not run."
# Codex's own parallel helpers (multi-agent tools): refused, and the model is told plainly so it stops asking again
# (12/19-12/21: 1049 refused spawn_agent calls in 54 sessions, up to 202 in one).
HELPER = re.compile(r"spawn_agent|wait_agent|send_input|close_agent|interrupt_agent|followup_task|list_agents|collaboration", re.I)
# With helpers on (state "helpers", multi_agent v1 only): a new child is Claude Code's Agent call (deny rules, load gate),
# the rest only manage children whose every own call comes back through this gate.
SPAWN, MANAGE = "spawn_agent", ("wait_agent", "send_input", "close_agent", "resume_agent")
# What a dispatched or chat agent on Codex is told in place of Claude Code's Agent-tool paragraph.
HELPERS_ON = ("Parallel subagents: when the task holds independent pieces of work (several files, documents, form sections, "
              "searches, modules, checks), do not do them one after another. Load spawn_agent with tool_search if it is not "
              "listed, then start up to 3 helpers with spawn_agent, each with a self-contained message (goal, files, what to "
              "return); keep working on your own part, then call wait_agent on them and integrate and verify their results "
              "before your final answer, and close_agent the ones you no longer need. Their commands, edits and connector "
              "calls pass the same safety checks as yours; your turn ends only after all of them have finished. Do small or "
              "strictly sequential work yourself.")
HELPERS_OFF = (". Parallel helpers are not available in Tenth Legion on this AI; every such call is refused. Do not call it again: "
               "do the work yourself in this thread.")


def limits(caps, asked):
    """The tools a run may use: ASKED (None = all) when the runtime has gates, else only reading."""
    if "gates" in caps:
        return asked
    return READ_ONLY if asked is None else READ_ONLY & set(asked)


def words(command: str) -> list:
    """The words of a shell command without its punctuation, programs by base name."""
    return [w.rsplit("/", 1)[-1] for w in re.split(r"[\s;&|(){}<>`$\"'\\]+", command) if w]


def said(rule: list, command: list) -> bool:
    """RULE's words stand together anywhere in COMMAND: behind wrappers, assignments and subshells too. It refuses a few
 harmless mentions (echo git push) so that no spelling slips through."""
    return not rule or any(command[i:i + len(rule)] == rule for i in range(len(command)))


def true_path(path: str, cwd: str) -> str:
    """PATH absolute, links resolved, in the letter case the disk has (macOS opens /users/X as /Users/X)."""
    full = os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))
    have, rest = full, []
    while have != "/" and not os.path.exists(have):
        have, tail = os.path.split(have)
        rest.insert(0, tail)
    try:
        fd = os.open(have, os.O_RDONLY | os.O_NONBLOCK)
        try:
            have = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), b"\0" * 1024).rstrip(b"\0").decode() or have
        finally:
            os.close(fd)
    except OSError:
        pass
    return os.path.join(have, *rest)


class Gate:
    def __init__(self, settings: dict, cwd: str, session: str = "", env=None):
        self.hooks = settings.get("hooks") or {}
        self.deny = (settings.get("permissions") or {}).get("deny") or []
        self.cwd, self.session, self.env = cwd, session, env

    def rule_denies(self, rule: str, name: str, inp: dict) -> bool:
        """One Claude Code deny rule: Tool, mcp__server, Tool(/path/**), Bash(prefix:*); an unread shape denies."""
        m = re.fullmatch(r"([^()]+)(?:\((.*)\))?", rule, re.S)
        if not m:
            return True
        tool, arg = m.group(1), m.group(2)
        if arg is None:
            return name == tool or name.startswith(tool + "__") or fnmatchcase(name, tool)
        if name != tool:
            return False
        if tool == "Bash":
            return said(words(arg[:-2] if arg.endswith(":*") else arg.rstrip("*")), words(inp.get("command") or ""))
        real = true_path(inp.get("file_path") or inp.get("notebook_path") or "", self.cwd).casefold()
        want = (arg[1:] if arg.startswith("//") else arg).casefold()
        base = want[:-3] if want.endswith("/**") else None
        return real == want or (real == base or real.startswith(base + "/") if base else fnmatchcase(real, want))

    def matching(self, event: str, name: str):
        for row in self.hooks.get(event) or []:
            pattern = row.get("matcher") or ""
            if pattern in ("", "*") or re.fullmatch(pattern, name):
                yield from row.get("hooks") or []

    def call(self, hook: dict, payload: dict):
        """(ok, parsed output, reason): ok False when the hook failed, timed out or refused with exit code 2."""
        try:
            r = subprocess.run(hook["command"], shell=True, input=json.dumps(payload, ensure_ascii=False), text=True,
                               capture_output=True, cwd=self.cwd, env=self.env, timeout=hook.get("timeout") or DEFAULT_TIMEOUT)
        except (OSError, KeyError, subprocess.SubprocessError) as e:
            return False, {}, f"a safety check could not run ({type(e).__name__})"
        if r.returncode:
            return False, {}, (r.stderr.strip() or f"a safety check failed (exit {r.returncode})")[:1500]
        text = r.stdout.strip()
        try:
            return True, (json.loads(text) if text.startswith("{") else {}), ""
        except ValueError:
            return False, {}, "a safety check gave an unreadable answer"

    def payload(self, event, name="", inp=None, **more) -> dict:
        return {"session_id": self.session, "cwd": self.cwd, "hook_event_name": event, "permission_mode": "bypassPermissions",
                "transcript_path": "", **({"tool_name": name, "tool_input": inp or {}} if name else {}), **more}

    def before(self, name: str, inp: dict, tid="") -> str:
        """Why this call must not run, "" when every check lets it through."""
        inp = {**inp, **{k: true_path(inp[k], self.cwd) for k in ("file_path", "notebook_path") if isinstance(inp.get(k), str)}}
        for rule in self.deny:
            if self.rule_denies(rule, name, inp):
                return f"{name} is not allowed here (rule {rule[:120]})"
        for hook in self.matching("PreToolUse", name):
            ok, out, why = self.call(hook, self.payload("PreToolUse", name, inp, tool_use_id=tid))
            spec = out.get("hookSpecificOutput") or {}
            if not ok:
                return why
            if spec.get("permissionDecision") in ("deny", "ask") or out.get("decision") == "block" or out.get("continue") is False:
                return spec.get("permissionDecisionReason") or out.get("reason") or out.get("stopReason") or "denied by a safety check"
        return ""

    def after(self, name: str, inp: dict, response, tid="") -> str:
        """Text the hooks add for the model after a call (a follow-up from the user, a notice)."""
        notes = []
        for hook in self.matching("PostToolUse", name):
            _, out, _ = self.call(hook, self.payload("PostToolUse", name, inp, tool_use_id=tid, tool_response=response))
            notes.append((out.get("hookSpecificOutput") or {}).get("additionalContext") or "")
        return "\n\n".join(n for n in notes if n)

    def stop(self):
        for hook in self.matching("Stop", ""):
            self.call(hook, self.payload("Stop", stop_hook_active=False))


def patch_calls(patch: str, cwd: str) -> list:
    """A Codex apply_patch as Claude Code edits: [(tool, input)], one per file touched, both ends of a move."""
    out, cur = [], None
    for line in (patch or "").splitlines():
        m = re.match(r"\s*\*\*\* (Add|Update|Delete) File: (.+)", line)
        mv = re.match(r"\s*\*\*\* Move to: (.+)", line)
        if m:
            path = os.path.join(cwd, m.group(2).strip())
            cur = {"kind": m.group(1), "path": path, "old": [], "new": []}
            out.append(cur)
        elif mv:
            out.append({"kind": "Add", "path": os.path.join(cwd, mv.group(1).strip()), "old": [], "new": []})
        elif cur and not line.startswith(("***", "@@")):
            if line[:1] in ("-", " "):
                cur["old"].append(line[1:])
            if line[:1] in ("+", " "):
                cur["new"].append(line[1:])
    return [("Write", {"file_path": f["path"], "content": "\n".join(f["new"])}) if f["kind"] == "Add" else
            ("Edit", {"file_path": f["path"], "old_string": "\n".join(f["old"]), "new_string": "\n".join(f["new"])}) for f in out]


def codex_name(server: str) -> str:
    """How Codex spells a connector's name in its tool names."""
    return re.sub(r"[^A-Za-z0-9_]", "_", server)


def codex_calls(d: dict, cwd: str, servers=(), helpers=False) -> list:
    """The tool call in a Codex hook payload under Claude Code's names; None when it must not run at all."""
    name, inp = d.get("tool_name") or "", d.get("tool_input")
    inp = inp if isinstance(inp, dict) else {"input": inp}
    if helpers and re.fullmatch(r"(?:multi_agent_v1)?" + SPAWN, name):
        told = str(inp.get("message") or "") or "\n".join(str(i.get("text") or i.get("path") or "") for i in inp.get("items") or [] if isinstance(i, dict))
        return [("Agent", {"description": told[:80], "prompt": told,
                           "subagent_type": "codex", **({"model": inp["model"]} if inp.get("model") else {})})]
    if helpers and re.fullmatch(r"(?:multi_agent_v1)?(" + "|".join(MANAGE) + ")", name):
        return [(re.sub(r"^multi_agent_v1", "", name), inp)]
    if name == "apply_patch":
        return patch_calls(inp.get("command") or inp.get("input") or "", cwd) or None
    if name.startswith("mcp__"):
        # Normalization can introduce the separator inside a server name.
        # Never select a policy by mount order when two names match.
        matches = []
        for server in servers:
            head = f"mcp__{codex_name(server)}__"
            if name.startswith(head):
                tool = name[len(head):]
                if not tool.strip():
                    return None
                matches.append((f"mcp__{server}__{tool}", inp))
        return matches if len(matches) == 1 else None
    if name == "Bash":
        # This adapter has no owner for detached jobs or interactive input.
        if not isinstance(inp.get("command"), str) or not inp["command"].strip():
            return None
        if any(inp.get(k, False) is not False for k in ("run_in_background", "background", "tty")):
            return None
    if name == "Bash" or name in CODEX_READ:
        return [(name, inp)]
    return None         # a tool the guards do not know (typing into a running shell, a new Codex tool)


def record(path: Path, row: dict):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def codex_hook(state: Path) -> int:
    """Answers Codex's hook. Every decision goes to the run's record, which the adapter checks tool calls against."""
    reason, note, event = "the safety gate failed", "", "PreToolUse"
    try:
        d, conf = json.load(sys.stdin), json.loads(state.read_text(encoding="utf-8"))
        event, cwd = d.get("hook_event_name") or event, d.get("cwd") or conf["cwd"]
        gate = Gate(conf["settings"], cwd, conf["session"])
        calls = codex_calls(d, cwd, conf.get("servers") or (), conf.get("helpers") is True)
        if event == "PostToolUse":
            note = "\n\n".join(x for x in (gate.after(n, i, d.get("tool_response"), d.get("tool_use_id") or "") for n, i in calls or []) if x)
            reason = ""
        elif calls is None:
            reason = f"{d.get('tool_name')} is not a tool Tenth Legion's safety checks cover" + (HELPERS_OFF if HELPER.search(str(d.get("tool_name"))) else "")
        elif not alive(conf["owner"]):
            reason = "the Tenth Legion run this belongs to has ended"     # Codex left over after its adapter was killed
        else:
            allowed = conf.get("tools")
            off = [n for n, _ in calls if allowed is not None and n not in allowed and n not in MANAGE]
            reason = NO_GATE.format(tool=off[0]) if off else next(
                (w for w in (gate.before(n, i, d.get("tool_use_id") or "") for n, i in calls) if w), "")
        if event == "PreToolUse":
            record(Path(conf["record"]), {"at": time.time(), "tool": d.get("tool_name"), "input": d.get("tool_input"),
                                          "id": d.get("tool_use_id"), "denied": reason})
    except Exception as e:                      # noqa: BLE001 (fail closed)
        reason = f"the safety gate failed ({type(e).__name__})"
    if event == "PreToolUse" and reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}, ensure_ascii=False))
    elif note:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": note}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"] and len(sys.argv) == 3:
        sys.exit(codex_hook(Path(sys.argv[2])))
    print(__doc__)
    sys.exit(2)
