#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""`claude`, spoken by any AI: entry/<role> runs this with Claude Code's own arguments.

A Claude Code runtime is exec'd with the provider's address and key in its environment (never in argv). The other
runtimes get one turn per message, from the prompt argument or stream-json lines on stdin, and answer in Claude Code's
stream-json. A session id unknown to the chosen AI fails as Claude Code does, so callers start a fresh session.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import sys
import threading
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
from ai import catalog, request, store                     # noqa: E402
from ai.appserver import Lost                              # noqa: E402
from ai.events import Emitter                              # noqa: E402

INJECTED = "TENTHLEGION_AI_ENV"          # names this module set for a Claude Code run: a nested run drops them first
END = object()


def claude_env(route, env: dict, session: str = "") -> dict:
    """ENV for Claude Code driving ROUTE; another provider's address or key inherited from an outer run is removed."""
    env = {k: v for k, v in env.items() if k not in (env.get(INJECTED) or "").split(",") and k != INJECTED}
    if route.provider == "claude":
        return env
    spec = catalog.PROVIDERS[route.provider]
    add = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    for k, v in (("CLAUDE_CODE_MAX_RETRIES", "1"), ("API_TIMEOUT_MS", "120000")):       # until the answer begins; its ten tries of ten minutes are an hour of silence
        if not env.get(k):
            add[k] = v
    if spec.get("cloud"):
        cloud = spec["cloud"]
        env = {k: v for k, v in env.items() if k not in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        add.update({cloud["switch"]: "1", **dict(zip(cloud["places"], route.base_url.split("/")))})
        if cloud["key"] and route.key:
            add[cloud["key"]] = route.key
        if route.model:
            add["ANTHROPIC_MODEL"] = route.model
        return {**env, **add, INJECTED: ",".join(add)}
    add["ANTHROPIC_BASE_URL"] = route.base_url
    add.update(spec.get("settings") or {})
    if spec.get("headers"):
        add["ANTHROPIC_CUSTOM_HEADERS"] = "\n".join(f"{k}: {v.format(session=session or uuid.uuid4())}" for k, v in spec["headers"].items())
    by_key = spec.get("auth") == "api_key"
    add.update({"ANTHROPIC_API_KEY": route.key if by_key else "", "ANTHROPIC_AUTH_TOKEN": "" if by_key else route.key or "local"})
    if route.model:
        add.update({"ANTHROPIC_MODEL": route.model, "CLAUDE_CODE_SUBAGENT_MODEL": route.model, "ANTHROPIC_DEFAULT_OPUS_MODEL": route.model,
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": route.model, "ANTHROPIC_DEFAULT_HAIKU_MODEL": route.small_model or route.model})
    return {**env, **add, INJECTED: ",".join(add)}


def claude_argv(route, argv: list) -> list:
    """ARGV with --model replaced when a model was chosen for this role."""
    out = list(argv)
    if "--model" in out and route.model:
        at = out.index("--model") + 1
        out[at] = route.pick(out[at])
    return out


def transcript(cwd: str, sid: str) -> Path:
    name = "".join(c if c.isascii() and c.isalnum() else "-" for c in os.path.realpath(cwd))
    return Path.home() / ".claude" / "projects" / name / f"{sid}.jsonl"


def check(route):
    """Raises NotReady with what is missing, in words for the user."""
    from core import i18n                                   # only a refusal needs words
    spec = catalog.PROVIDERS[route.provider]
    name = i18n.table(i18n.lang()).get(f"ai.name.{route.provider}") or spec["name"]
    if route.runtime != "builtin" and not route.bin:
        raise store.NotReady(i18n.t("ai.error.no_program", name=name))
    if spec["kind"] == "key" and not (route.base_url and (route.model or spec.get("cloud"))):
        raise store.NotReady(i18n.t("ai.error.no_fields", name=name))
    if spec["kind"] == "key" and not route.key and not spec.get("local") and not spec.get("free_key"):
        raise store.NotReady(i18n.t("ai.error.no_key", name=name))


def blind(route, args: list):
    """A picture question to an AI that cannot see fails here: it would otherwise make an answer up."""
    if "images" in route.caps or "--tools" not in args[:-1] or args[args.index("--tools") + 1] != "Read":
        return
    if request.images_in(request.parse(args).prompt):
        raise store.NotReady(f"{catalog.PROVIDERS[route.provider]['name']} cannot read pictures")


def with_guards(req):
    """A run with tools but no settings of its own still gets the ledger that stops double and unasked sends."""
    if req.get("--settings") or (req.tools is not None and not req.tools - {"Read"}):
        return
    sys.path.insert(0, str(HERE.parent / "dispatch"))
    import sendguard
    req.opts["--settings"] = json.dumps({"hooks": sendguard.merge({}, sys.executable)})


def adapter(route):
    if route.runtime == "codex":
        from ai.codex import Codex
        return Codex
    if route.runtime == "acp":
        from ai.acp import Acp
        return Acp
    from ai.builtin import Builtin
    return Builtin


def said(line: str):
    """The text of one stream-json user line."""
    try:
        d = json.loads(line)
    except ValueError:
        return None
    c = (d.get("message") or {}).get("content") if d.get("type") == "user" else None
    return c if isinstance(c, str) or c is None else "\n".join(b.get("text") or "" for b in c if isinstance(b, dict))


def anew(cwd: str, sid: str, prompt: str) -> str:
    """PROMPT of a task whose earlier conversation this AI does not have."""
    old = transcript(cwd, sid)
    return ("[Tenth Legion: this task was started on another AI, or its conversation is gone, and you have no memory of it. "
            + (f"Its full transcript (JSON lines) is {old}: read the end of it first." if old.exists() else
               "Its transcript is gone: check the state of the files before continuing.") + "]\n\n" + prompt)


def unknown(sid: str) -> int:
    print(f"No conversation found with session ID: {sid}", file=sys.stderr)
    return 1


def serve(ai, req, emit, first: str, box: queue.Queue, role: str) -> int:
    """Turns until the input ends; what arrives during a turn goes into it."""
    def waiting():
        out, keep = [], []
        while True:
            try:
                m = box.get_nowait()
            except queue.Empty:
                break
            (keep if m is END or m.strip().startswith("/") else out).append(m)
        for m in keep:
            box.put(m)
        return out
    if hasattr(ai, "incoming"):
        ai.incoming = waiting
    rc, text = 0, first
    while True:
        if text is None:
            text = box.get()
            if text is END:
                return rc
            if not text.strip().startswith("/"):
                text = "\n\n".join([text, *waiting()])
        cmd = text.strip()
        emit.turn()
        if cmd == "/compact":
            try:
                ai.compact()
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                print(f"compact failed: {type(e).__name__}", file=sys.stderr)
            emit.idle()
        elif cmd == "/usage":
            emit.result("Plan usage cannot be read with this AI.")
        else:
            if ai.route.runtime in ("codex", "acp"):
                emit.message_start()            # tells a live reader that a turn began
            try:
                try:
                    reply, error, answer, usage = ai.turn(text)
                except Lost:                    # only its own program knew it: a task goes on from the transcript, a chat is opened again by Tenth Legion
                    if role != "dispatch":
                        return unknown(ai.sid)
                    ai.thread = ai.told = ""
                    reply, error, answer, usage = ai.turn(anew(ai.cwd, ai.sid, text))
            except (OSError, ValueError, KeyError) as e:
                ai.stop()
                reply, error, answer, usage = "", f"the AI adapter failed: {type(e).__name__}: {e}", None, {}
            error = store.redact(error)
            rc = 1 if error else 0
            emit.result(error or reply, bool(error), answer, usage)
            if req.settings.get("hooks"):
                from ai.gate import Gate
                Gate(req.settings, ai.cwd, ai.sid).stop()
        if not req.streaming:
            return rc
        text = None


def main(argv: list) -> int:
    role, args = argv[0], argv[1:]
    if args[:1] in (["--version"], ["-v"]):
        r = store.route(role)
        print(f"{catalog.PROVIDERS[r.provider]['name']} via {r.runtime}{' ' + r.model if r.model else ''} (Tenth Legion)")
        return 0
    resume = args[args.index("--resume") + 1] if "--resume" in args[:-1] else None
    emit = None
    try:
        route = store.route(role, resume if role == "dispatch" else None)
        check(route)
        blind(route, args)
        if route.runtime == "claude-code":
            os.execve(route.bin, [route.bin, *claude_argv(route, args)], claude_env(route, dict(os.environ), resume or (args[args.index("--session-id") + 1] if "--session-id" in args[:-1] else "")))
        req = request.parse(args)
        with_guards(req)
        sid, cwd = resume or req.get("--session-id") or str(uuid.uuid4()), os.getcwd()
        history = store.session(sid)
        if history.get("provider") != route.provider or history.get("runtime") != route.runtime:
            history = {}
        emit = Emitter(req, sid, route.pick(req.get("--model") or "") or route.provider)
        if resume and not history:
            if role != "dispatch":
                return unknown(sid)
            req.prompt = anew(cwd, sid, req.prompt)
        elif history and not resume and req.get("--session-id"):
            print(f"Error: Session ID {sid} is already in use.", file=sys.stderr)
            return 1
        ai = adapter(route)(route, req, emit, sid, history, cwd)
    except (store.NotReady, request.Unsupported, OSError, ValueError) as e:
        why = store.redact(e)
        print(why, file=sys.stderr)
        (emit or Emitter(request.Request(), "", "")).result(why, True)
        return 1

    def quit_(*_):
        ai.stop()
        os._exit(143)
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
        signal.signal(s, quit_)
    emit.init(cwd=cwd)
    box: queue.Queue = queue.Queue()
    if req.streaming:
        def pump():
            for line in sys.stdin:
                text = said(line)
                if text:
                    box.put(text)
            box.put(END)
        threading.Thread(target=pump, daemon=True).start()
        return serve(ai, req, emit, req.prompt or None, box, role)
    return serve(ai, req, emit, req.prompt or sys.stdin.read(), box, role)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
