# SPDX-License-Identifier: MIT
"""Running Claude Code: one-shot `claude -p` runs (heartbeat, compact) and the long-lived chat stream."""

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import ai
from ai import effort

from . import i18n, privacy, tokens
from .config import log
from .stream import StreamMapper

SILENT_TOKENS = ("HEARTBEAT_OK", "NO_REPLY")


CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
GUARD = Path(__file__).resolve().parent.parent / "dispatch" / "guard.py"


def transcript_path(cwd, session_id):
    """Where Claude Code keeps a session's transcript: ~/.claude/projects/<cwd, non-alphanumerics as '-'>/<id>.jsonl."""
    return CLAUDE_PROJECTS / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)) / f"{session_id}.jsonl"


def finished_turn_text(path, idle_s):
    """Final reply text when the transcript shows a finished turn (end_turn, no user entry after) idle for idle_s.

 Returns None while the turn is still running, or when the file is missing / unreadable.
 """
    try:
        if time.time() - path.stat().st_mtime < idle_s:
            return None
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except OSError:
        return None
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
            continue
        msg = d.get("message") or {}
        if d["type"] == "user" or msg.get("stop_reason") != "end_turn":
            return None
        text = "\n".join(c.get("text", "") for c in msg.get("content") or [] if c.get("type") == "text")
        if text.strip():
            return text
    return None
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")


def project_roots(workspace):
    """Real paths of every project folder (registry + scan_roots), minus the workspace and its ancestors."""
    import dispatch
    ws = os.path.realpath(workspace)
    found = []
    try:
        found += [p["path"] for p in dispatch.projects()]
    except Exception:
        pass
    for root in dispatch.scan_roots():
        if root.is_dir():
            found += [str(d) for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
    out = []
    for p in found:
        real = os.path.realpath(p)
        if not (ws == real or ws.startswith(real + os.sep)) and real not in out:
            out.append(real)
    return out


def denied_paths(workspace):
    """Where the chat session's file tools may not write: every project folder, and this workspace except AI Legion's
 own data (guard.TENTHLEGION_DATA; its code is the tenthlegion-workspace agent's work)."""
    from guard import TENTHLEGION_DATA     # the only workspace paths the chat session's file tools write
    ws = Path(os.path.realpath(workspace))
    keep = {ws / d for d in TENTHLEGION_DATA}
    out = list(project_roots(workspace))
    todo = [ws]
    while todo:
        d = todo.pop()
        for c in sorted(d.iterdir()):
            if c in keep:
                continue
            if any(k.is_relative_to(c) for k in keep):
                todo.append(c)
            else:
                out.append(str(c))
    return out


def chat_settings(workspace):
    """--settings JSON for the chat stream: permission rules that deny its file tools everywhere except AI Legion's own
 data (structural: the tools simply fail there), plus the dispatch guard as a PreToolUse hook (the last check, which
 also covers Bash) and the cross-lane send ledger (dispatch/sendguard.py). Deny rules hold under bypassPermissions."""
    hook = {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(GUARD))}", "timeout": 20}
    try:
        deny = [f"{tool}(/{p}{'/**' if os.path.isdir(p) else ''})" for p in denied_paths(workspace) for tool in EDIT_TOOLS]
    except Exception as e:
        log.error("chat permission rules failed, guard hook only: %r", e)
        deny = []
    import sendguard            # one shared send ledger across lanes and jobs (double send)
    hooks = sendguard.merge({"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [hook]}]},
                            sys.executable)
    import wechatguard
    wechatguard.merge(hooks, sys.executable)
    import draftcheck           # drafts the chat writes are kept in the draft ledger (stale drafts piled up before)
    draftcheck.merge(hooks, sys.executable)
    from . import publicgate    # whatever makes something public passes the one privacy gate first
    publicgate.merge(hooks, sys.executable)
    import acctguard            # no password reset / change on his accounts without his words
    acctguard.merge(hooks, sys.executable)
    import submodel             # no subagent on a small model but the page reader
    submodel.merge(hooks, sys.executable)
    from . import ctxbudget     # what a compaction must keep
    ctxbudget.merge(hooks, sys.executable)
    return json.dumps({"permissions": {"deny": deny}, "hooks": hooks})


def claude_env():
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.pop("CLAUDE_CODE_ENTRYPOINT", None)
    return privacy.guarded(env)             # no chat lane or heartbeat ever opens System Settings


NICED = ["/usr/bin/nice", "-n", "10"]


class ClaudeRunner:
    def __init__(self, cfg):
        self.cfg = cfg

    def base_cmd(self, system_prompt=None, session_id=None, resume=False, strict_mcp=False, cwd=None):
        cmd = [ai.bin("chat", self.cfg["claude_bin"]), "-p", "--model", self.cfg["model"], "--permission-mode", "bypassPermissions"]
        if system_prompt:
            cmd += ["--append-system-prompt", system_prompt]
        if session_id:
            cmd += (["--resume", session_id] if resume else ["--session-id", session_id])
        if session_id and resume:       # a session of his earlier sign-in: only over a switch he spoke of
            import accountswitch
            cmd += accountswitch.flags(cwd or self.cfg["workspace"], session_id, "chat")
        if strict_mcp:
            cmd += ["--strict-mcp-config"]
        return cmd

    def whole(self, cwd, system_prompt, session_id) -> tuple:
        """(SYSTEM_PROMPT with the project's key-file table whole, the environment that tells its hook so): the chat and the
 heartbeat meet a subject in talk, not in a file. Another AI reads the table its own way (ai/request.py in_parts)."""
        try:
            from . import keyrows
        except ImportError:                                  # the public version has no such table
            return system_prompt, {}
        native = ai.bin("chat", self.cfg.get("claude_bin", "claude")) != str(ai.ENTRY / "chat")
        return keyrows.carry(cwd or self.cfg["workspace"], system_prompt, session_id) if native else (system_prompt, {})

    def run(self, prompt, cwd, system_prompt=None, session_id=None, resume=False,
            timeout_min=60, strict_mcp=False, on_tick=None, brief=False):
        import wechatguard
        import acctguard
        hooks = acctguard.merge(wechatguard.merge({}, sys.executable), sys.executable, bash=True)
        import sendguard        # no mail from a step nobody ordered, and none sent twice
        sendguard.merge(hooks, sys.executable)
        import submodel
        submodel.merge(hooks, sys.executable)
        system_prompt, carried = self.whole(cwd, system_prompt, session_id)
        # niced with all it starts, as agents are: a heartbeat step's WeChat scan took a whole core at normal priority (2026-12-16)
        cmd = [*NICED, *self.base_cmd(system_prompt, session_id, resume, strict_mcp, cwd), prompt, "--effort", "medium", "--output-format", "json",
               "--settings", json.dumps({"hooks": hooks})]
        log.info("claude start cwd=%s resume=%s session=%s prompt=%r", cwd, resume, session_id, prompt[:80])
        proc = subprocess.Popen(cmd, cwd=cwd, env={**claude_env(), **carried, **submodel.env(), **(tokens.brief_env() if brief else {})}, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + timeout_min * 60
        out_holder = {}

        def pump():
            out_holder["out"], out_holder["err"] = proc.communicate()

        t = threading.Thread(target=pump, daemon=True)
        t.start()
        while t.is_alive():
            t.join(4)
            if on_tick:
                on_tick()
            if time.time() > deadline and t.is_alive():
                proc.kill()
                t.join(10)
                log.error("claude timed out after %s min", timeout_min)
                return {"ok": False, "text": i18n.t("server.claude.timeout", timeout_min=timeout_min), "session_id": session_id}
        out, err = ai.store.hide(out_holder.get("out", "")), ai.store.hide(out_holder.get("err", ""))
        return self._parse(out, err, proc.returncode, session_id)

    @staticmethod
    def _parse(out, err, rc, session_id):
        data = None
        for line in reversed(out.strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    break
                except ValueError:
                    continue
        if data is None:
            log.error("claude rc=%s no json; stderr=%s stdout=%s", rc, err[-800:], out[-800:])
            return {"ok": False, "text": i18n.t("server.claude.no_result", rc=rc, v3=(err or out)[-500:]),
                    "session_id": session_id, "no_session": "No conversation found" in (err + out)}
        text = data.get("result") or ""
        is_err = bool(data.get("is_error")) and not text
        if is_err:
            text = i18n.t("server.claude.error_head") + "; ".join(data.get("errors") or [data.get("subtype", "unknown")])
        elif data.get("is_error"):
            text, said = ai.explain("chat", text), text
            if text != said:
                log.warning("another AI failed: %s", ai.store.redact(said)[:600])
        log.info("claude done rc=%s turns=%s cost=%s dur=%sms", rc, data.get("num_turns"),
                 data.get("total_cost_usd"), data.get("duration_ms"))
        return {"ok": not is_err, "text": text, "session_id": data.get("session_id") or session_id,
                "no_session": False}


class ClaudeStream:
    """One long-lived `claude -p --input-format stream-json` process for a chat.

 Messages are written to stdin the moment they arrive, so a message sent while a turn is
 running is read by the model at its next step, exactly like typing into the Claude Code CLI.
 Every intermediate event (thinking summary, text, tool call, tool result) goes to on_event.
 """
    context, compacting, queued = 0, False, False     # defaults; __init__ sets them per stream, see compact
    cut, cut_at = None, 0.0     # what the turn goes on with once its running step has been ended, see interrupt

    def __init__(self, runner, cwd, system_prompt, session_id, resume, on_result, on_event=None, persist=True,
                 settings=None, on="", extra=None):
        self.runner, self.cwd, self.sid, self.on_result = runner, cwd, session_id, on_result
        self.on_event = on_event
        self.resume = resume
        self.on = on                # a named AI the user switched this conversation to (core/chatai.py), "" = the default
        self.ai = ai.signature("chat", on)
        self.native_summaries = ai.native_summaries("chat", on=on)
        self.persist = persist      # False (web/incognito.py): no transcript on disk, no prompt text in the log
        self.subagent_model = runner.cfg.get("chat_subagent_model", "opus")
        self.mapper = StreamMapper(self.subagent_model, role="chat", on=on)
        self.effort = effort.DEFAULT
        program = str(ai.ENTRY / "chat") if on else ai.bin("chat", runner.cfg["claude_bin"])
        switch = False
        if session_id and resume:
            import accountswitch
            switch = bool(accountswitch.flags(cwd or runner.cfg["workspace"], session_id, "chat"))
        system_prompt, carried = runner.whole(cwd, system_prompt, session_id)
        cmd = ai.Call(model=runner.cfg["model"], system=system_prompt or "", tools=None,
                      session="" if resume else session_id, resume=session_id if resume else "", switch=switch,
                      streaming=True, lines=True, partial=True, persist=persist,
                      effort=effort.DEFAULT, ai=on,
                      settings=json.loads(settings or chat_settings(cwd))).command(program)
        self.native = program != str(ai.ENTRY / "chat")     # Claude Code itself; another AI raises a turn in ai/shim.py
        self.cuts = self.native or self.ai.split("|")[1:2] == ["claude-code"]     # a named AI run by Claude Code obeys too
        from . import ctxbudget
        import submodel
        env = {**claude_env(), **carried, **ctxbudget.env(chat=True), **submodel.mod_env(),
               "CLAUDE_CODE_SUBAGENT_MODEL": self.subagent_model,
               "DISPATCH_FROM_CHAT": "1",   # dispatch.py asked_now: what it dispatches here is the user's own
               **({"TENTHLEGION_CHAT_AI": on} if on else {}),      # dispatch/whichai.py: what this conversation gives out runs on it too
               **(extra or {})}             # an incognito room's own marks (dispatch/unkept.py)
        log.info("claude stream start cwd=%s resume=%s session=%s", cwd, resume, session_id)
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.lock = threading.Lock()
        self.turn_started = None
        self.got_result = False
        self.stopping = False
        self.stderr_tail = ""
        self.turn_texts = []    # top-level text blocks of the running turn; the result carries only the last one
        self.turn_tools = []    # every tool call of the running turn, subagents' too (core.sourcecheck reads them)
        self.model = None       # the model the session started on (init event; "opus" resolves to the latest Opus)
        self.fell_back = None   # the model the CLI switched to after the safeguards flagged the session, see fallback
        self.context = 0        # tokens the last top-level model call carried (prompt + cache), see compact
        self.compacting = False
        self.queued = False     # a message came in while compact ran: its turn starts right after
        self.last_out = time.time()     # last event that was progress (the CLI's api_retry notices are not)
        self.retry_at = 0.0             # last api_retry notice: the CLI is retrying the API, not running a tool
        self.open_tools = set()         # tool_use ids still waiting for their result (core.backlog stalled_turn)
        self.open_calls = {}            # the same calls: id -> (name, input), see core/timelimit.py acts
        self.since, self.heard = {}, {}     # id -> (began, level) and level -> last sign of life, see core/toolclock.py
        threading.Thread(target=self._read_stdout, name="claude-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="claude-err", daemon=True).start()

    def alive(self):
        return self.proc.poll() is None

    def busy(self):
        return self.alive() and self.turn_started is not None

    def current(self):
        """Still the AI chosen for the chat (ai/): after a switch an idle stream is replaced at the next message."""
        return getattr(self, "ai", None) in (None, ai.signature("chat", getattr(self, "on", "")))

    def _set_effort(self, level):
        """Caller holds the lock. Claude Code's own control request changes the effort of later API calls in this
 process; no restart, the session stays."""
        if not getattr(self, "native", False) or level == getattr(self, "effort", effort.DEFAULT):
            return
        self.effort = level
        self.proc.stdin.write(json.dumps({"type": "control_request", "request_id": f"effort-{time.time_ns()}",
                                          "request": {"subtype": "apply_flag_settings", "settings": {"effortLevel": level}}}) + "\n")
        log.info("claude stream effort=%s session=%s", level, self.sid)

    def settle_effort(self):
        """Back to the medium floor once the hard turn has its result."""
        if getattr(self, "effort", effort.DEFAULT) == effort.DEFAULT:
            return
        with self.lock:
            if self.alive():
                self._set_effort(effort.DEFAULT)
                self.proc.stdin.flush()

    def send(self, text):
        message = {"type": "user", "message": {"role": "user", "content": text}}
        if getattr(self, "recovery", None) is not None:
            message["tenthlegion_recovery"] = self.recovery
            self.recovery = None
        if getattr(self, "log", None):
            message["tenthlegion_log"] = self.log       # read by a Codex chat only when its thread is renewed (ai/codex.py renew)
        line = json.dumps(message, ensure_ascii=False)
        with self.lock:
            if self.turn_started is None:
                self.turn_started = time.time()
            self.last_out = time.time()
            self.queued = self.queued or self.compacting
            level = effort.for_turn("chat", text)     # only up here: a plain word steered into a hard turn keeps it hard
            if effort.LEVELS.index(level) > effort.LEVELS.index(getattr(self, "effort", effort.DEFAULT)):
                self._set_effort(level)
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
        log.info("claude stream send session=%s prompt=%r", self.sid, text[:80] if self.persist else "<incognito>")

    def interrupt(self, then):
        """End the running step (a tool that hangs reads no message) and go on with THEN in the same turn. Claude Code's own
 control request; False when there is nothing to end, or another program than Claude Code runs the chat."""
        with self.lock:
            if not getattr(self, "cuts", getattr(self, "native", False)) or self.turn_started is None or self.compacting or self.cut or not self.alive():
                return False
            self.cut, self.cut_at = then, time.monotonic()
            self.proc.stdin.write(json.dumps({"type": "control_request", "request_id": f"cut-{time.time_ns()}",
                                              "request": {"subtype": "interrupt"}}) + "\n")
            self.proc.stdin.flush()
        log.info("claude stream interrupt session=%s", self.sid)
        return True

    def compact(self):
        """Run /compact now, between turns (the CLI's own auto-compact at ~967k tokens fired inside a
 spoken turn and held the answer 100 s). Its zero-turn result is no reply; False when a turn is running."""
        line = json.dumps({"type": "user", "message": {"role": "user", "content": "/compact"}})
        with self.lock:
            if self.turn_started is not None or not self.alive():
                return False
            self.compacting, self.queued, self.turn_started = True, False, time.time()
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
        log.info("claude stream compact session=%s context=%s", self.sid, self.context)
        return True

    def stop(self):
        self.stopping = True
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.turn_started = None

    @staticmethod
    def _turn_begins(data):
        """The model starts answering at top level: a turn is running even when no send of ours opened it."""
        ev = data.get("event") or {}
        return data.get("type") == "stream_event" and not data.get("parent_tool_use_id") and ev.get("type") == "message_start"

    def _read_stderr(self):
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + ai.store.hide(line))[-2000:]

    def fallback(self, data):
        """the Opus safeguards flagged a chat session ([cyber]) and the CLI answered on claude-opus-4-8 for
 the rest of that session (scope "session"). Spot it, so the chat worker starts the next turn in a fresh session."""
        self.model, self.fell_back = getattr(self, "model", None), getattr(self, "fell_back", None)
        if data.get("type") == "system" and data.get("subtype") == "init":
            self.model = data.get("model") or self.model
        elif data.get("type") == "system" and data.get("subtype") == "model_refusal_fallback":
            self.fell_back = data.get("fallbackModel") or "fallback"
        elif data.get("type") == "assistant" and not data.get("parent_tool_use_id"):
            model = (data.get("message") or {}).get("model") or ""
            if self.model and model.startswith("claude-") and model != self.model and not self.fell_back:
                self.fell_back = model
        if self.fell_back and not getattr(self, "_fb_logged", False):
            self._fb_logged = True
            log.warning("claude stream: session %s fell back from %s to %s (safeguards)", self.sid, self.model, self.fell_back)

    def track(self, data):
        """Liveness of the running turn for the network cut (core.chat net_cut): when it last made progress, whether
 the CLI is only retrying the API, which tool calls are still open."""
        now, kind = time.time(), data.get("type")
        self.open_tools = getattr(self, "open_tools", set())     # a stream built without __init__ (tests)
        self.open_calls = getattr(self, "open_calls", {})
        if kind == "system" and data.get("subtype") == "api_retry":
            self.retry_at = now
            return
        self.last_out = now
        content = (data.get("message") or {}).get("content")
        self.clock(data, kind, content)
        if kind == "result":
            self.open_tools, self.open_calls = set(), {}
        elif isinstance(content, list) and kind in ("assistant", "user"):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    self.open_tools.add(b.get("id"))
                    self.open_calls[b.get("id")] = (b.get("name"), b.get("input") or {})
                elif isinstance(b, dict) and b.get("type") == "tool_result":
                    self.open_tools.discard(b.get("tool_use_id"))
                    self.open_calls.pop(b.get("tool_use_id"), None)

    def clock(self, data, kind, content):
        """When each open call began, and when its level of the turn (top, or one subagent) was last heard: core/toolclock.py."""
        now, level = time.monotonic(), data.get("parent_tool_use_id")
        since, heard = getattr(self, "since", {}), getattr(self, "heard", {})
        if kind == "result":
            since, heard = {}, {}
        elif kind in ("assistant", "user", "stream_event"):
            heard = {**heard, level: now}
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            over = {b.get("tool_use_id") for b in blocks if b.get("type") == "tool_result"}
            if (data.get("event") or {}).get("type") == "message_start":     # the model goes on: every call before it is over
                over |= {cid for cid, (_, at_level) in since.items() if at_level == level}
            since = {cid: v for cid, v in since.items() if cid not in over}
            since.update({b.get("id"): (now, level) for b in blocks if b.get("type") == "tool_use"})
        self.since, self.heard = since, heard       # replaced whole: another thread reads them

    def _read_stdout(self):
        for line in self.proc.stdout:
            try:
                data = json.loads(ai.store.hide(line))     # a service may repeat the key it refuses
            except ValueError:
                continue
            if not getattr(self, "native_summaries", False):
                data = ai.public_event(data)
                if data is None:
                    self.last_out = time.time()
                    continue
            if isinstance(data.get("message"), str):
                data = {**data, "message": None}     # a notice of the CLI, no turn's message; it ended this thread and the lane went deaf
            self.track(data)
            if data.get("type") != "result":
                self.fallback(data)
                if self.turn_started is None and self._turn_begins(data):
                    self.turn_started = time.time()     # a queued message or a task notification began a turn
                if data.get("type") == "assistant" and not data.get("parent_tool_use_id"):
                    use = (data.get("message") or {}).get("usage") or {}
                    self.context = sum(use.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                                 "cache_creation_input_tokens")) or self.context
                    self.turn_texts += [b.get("text") or "" for b in (data.get("message") or {}).get("content") or []
                                        if isinstance(b, dict) and b.get("type") == "text"]
                if data.get("type") == "assistant":
                    self.turn_tools = getattr(self, "turn_tools", []) + [
                        {"name": b.get("name"), "input": b.get("input") or {}}
                        for b in (data.get("message") or {}).get("content") or []
                        if isinstance(b, dict) and b.get("type") == "tool_use"]
                if self.on_event and not self.compacting:     # compaction is no turn: nothing to show
                    for ev in self.mapper.map(data):
                        try:
                            self.on_event(self, ev)
                        except Exception:
                            log.exception("progress event failed")
                continue
            text = data.get("result") or ""
            if self.compacting:
                with self.lock:
                    self.compacting, self.context = False, 0
                    self.turn_started = time.time() if self.queued else None
                log.info("claude stream compacted session=%s dur=%sms error=%s, a message waits: %s", self.sid,
                         data.get("duration_ms"), bool(data.get("is_error")), self.queued)
                continue
            if data.get("num_turns") == 0 and not data.get("is_error"):
                # On --resume the CLI may first close a leftover queued item (task notification) with a zero-turn
                # result; it answers no prompt of ours, so ending the turn here would cut the live trace in two.
                log.info("claude stream: zero-turn result ignored, turn keeps running (text=%r)", text[:80])
                continue
            then, self.cut = self.cut, None
            if then and data.get("is_error") and data.get("subtype") == "error_during_execution":
                self.turn_texts = []                    # the step was ended by interrupt: no answer, the turn goes on
                self.mapper.open.clear()
                self.mapper.unclosed.clear()
                self.send(then)
                continue
            lost = "; ".join(data.get("errors") or []) if data.get("is_error") and not data.get("num_turns") else ""
            if "No conversation found" in lost:
                self.stderr_tail = (self.stderr_tail + lost + "\n")[-2000:]     # no answer: the exit that follows starts a fresh session (2026-12-17: every message failed for good)
                continue
            is_err, fault = bool(data.get("is_error")) and not text, False
            if is_err:
                text = i18n.t("server.claude.error_head") + "; ".join(data.get("errors") or [data.get("subtype", "unknown")])
            elif data.get("is_error"):
                text, said = ai.explain("chat", text, on=getattr(self, "on", "")), text
                is_err = fault = text != said
                if fault:
                    log.warning("another AI failed: %s", ai.store.redact(said)[:600])
            log.info("claude stream result turns=%s cost=%s dur=%sms", data.get("num_turns"),
                     data.get("total_cost_usd"), data.get("duration_ms"))
            started, self.turn_started = self.turn_started, None
            self.settle_effort()
            self.mapper.open.clear()
            self.mapper.unclosed.clear()
            self.got_result = True
            texts, self.turn_texts = self.turn_texts, []
            tools, self.turn_tools = getattr(self, "turn_tools", []), []
            self.on_result(self, {"ok": not is_err, "fault": fault, "text": text, "texts": texts, "tools": tools, "started": started,
                                  "unsent": then,     # the turn ended by itself as interrupt came: these words reached nobody
                                  "fell_back": getattr(self, "fell_back", None)})
        rc = self.proc.wait()
        self.turn_started = None
        if not self.stopping and (rc != 0 or not self.got_result):
            log.error("claude stream exited rc=%s stderr=%s", rc, self.stderr_tail[-800:])
        self.on_result(self, None)


def clean_reply(text):
    text = re.sub(r"^\s*\[\[\s*reply_to[^\]]*\]\]\s*", "", text or "")
    stripped = text.strip()
    for tok in SILENT_TOKENS:
        if stripped == tok or stripped.startswith(tok + "\n") and len(stripped) < len(tok) + 3:
            return ""
        if stripped.endswith(tok) and len(stripped) == len(tok):
            return ""
    return stripped


def unsent_text(texts):
    """What a turn wrote at top level besides silent tokens: the answer a NO_REPLY ending would swallow."""
    return "\n\n".join(t for t in (clean_reply(x) for x in texts or []) if t)
