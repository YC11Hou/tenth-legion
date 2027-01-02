#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Route AI Legion requests to native adapters, accepting older CLI clients at the boundary."""
from __future__ import annotations

import contextlib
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
import ai                                                  # noqa: E402
from ai import catalog, effort, request, store, runtime                     # noqa: E402
from ai.appserver import Lost                              # noqa: E402
from ai.events import Emitter                              # noqa: E402

INJECTED = ai.INJECTED              # names this module set for a Claude Code run: a nested run drops them first
END = object()


def helper_model(route, spec: dict) -> str:
    """The model subagents run on: the maker's strongest ("helper" where the task's own default is not it), never the small
 one; a strong model the user typed himself is kept."""
    small = route.model == spec.get("small_model") or (spec.get("helper") and any(w in route.model for w in ("haiku", "sonnet")))
    return spec.get("helper") or spec["model"] if small or route.model == spec["model"] else route.model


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
        top = helper_model(route, spec)
        add.update({"ANTHROPIC_MODEL": route.model, "CLAUDE_CODE_SUBAGENT_MODEL": top, "ANTHROPIC_DEFAULT_OPUS_MODEL": top,
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": route.model, "ANTHROPIC_DEFAULT_HAIKU_MODEL": route.small_model or route.model})
        # an address that serves Claude has a Fable of its own; its spare alias carries the helper model (dispatch/submodel.py alias)
        add["ANTHROPIC_DEFAULT_SONNET_MODEL" if "claude" in (spec.get("helper") or "") else "ANTHROPIC_DEFAULT_FABLE_MODEL"] = top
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
    ai.ready(route.provider)


def blind(route, args: list):
    """A picture question to an AI that cannot see fails here: it would otherwise make an answer up."""
    if "images" in route.caps or "--tools" not in args[:-1] or args[args.index("--tools") + 1] != "Read":
        return
    if request.images_in(request.parse(args).prompt):
        raise store.NotReady(f"{catalog.PROVIDERS[route.provider]['name']} cannot read pictures")



def unloaded(ai, req, role, cwd, route):
    """A runtime without MCP names the connectors it was asked for, to the model and in the job log, never drops them silently."""
    try:
        names = sorted(runtime.scope(req, role, cwd, req.prompt))
    except Exception:       # a broken toolset must not stop the turn
        names = []
    for each in (ai, getattr(ai, "box", None)):
        if each is not None and hasattr(each, "missing"):
            each.missing = names
    if names:
        print(f"Connectors not available with {catalog.PROVIDERS[route.provider]['name']}: {', '.join(names)}", file=sys.stderr)
    return names


def with_guards(req):
    """A run with tools but no settings of its own still gets the ledger that stops double and unasked sends."""
    if req.settings or (req.tools is not None and not set(req.tools) - {"Read"}):
        return
    sys.path.insert(0, str(HERE.parent / "dispatch"))
    import sendguard
    import wechatguard
    req.settings = {"hooks": wechatguard.merge(sendguard.merge({}, sys.executable), sys.executable)}


def adapter(route):
    if route.runtime == "codex":
        from ai.codex import Codex
        return Codex
    if route.runtime == "acp":
        from ai.acp import Acp
        return Acp
    if route.runtime != "builtin":
        raise store.NotReady("Unsupported runtime")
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
    return ("[AI Legion: this task was started on another AI, or its conversation is gone, and you have no memory of it. "
            + (f"Its full transcript (JSON lines) is {old}: read the end of it first." if old.exists() else
               "Its transcript is gone: check the state of the files before continuing.") + "]\n\n" + prompt)


def foreign(sid: str) -> dict:
    """The record of SID when an AI other than Claude Code started it ({} otherwise): Claude Code cannot resume it."""
    rec = store.session(sid) if sid else {}
    return rec if rec.get("runtime") not in (None, "", "claude-code") else {}


def handback(args: list, sid: str, rec: dict) -> list:
    """Claude Code ARGS continuing SID, which RECord's AI started: a new Claude session under the same id, the prompt
 told where the earlier work is written down (that AI's own transcript when it kept one)."""
    out = list(args)
    out[out.index("--resume"):out.index("--resume") + 2] = ["--session-id", sid]
    at = out.index("-p") + 1 if "-p" in out else 0
    if at < len(out) and not out[at].startswith("-"):
        hits = sorted((Path.home() / ".codex/sessions").glob(f"*/*/*/rollout-*-{rec['thread']}.jsonl")) if rec.get("thread") else []
        where = (f"Its transcript from {rec.get('provider')} is {hits[-1]}: read the end of it first." if hits else
                 "Its transcript is not readable here: check the state of the files before continuing.")
        out[at] = ("[AI Legion: this task was started on another AI and you have no memory of it. " + where + "]\n\n"
                   + out[at])
    return out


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
            try:
                text = box.get(timeout=60 if getattr(ai, "_warm", None) else None)
            except queue.Empty:
                ai.idle(lambda: not box.empty())
                continue
            if text is END:
                if getattr(ai, "_warm", None):
                    ai.stop()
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
            if ai.route.runtime == "codex" and "usage" in ai.route.caps:
                from datetime import datetime
                from ai import plan
                from core import i18n, localtz
                q = plan.read(ai.route, datetime.now(localtz.zone()))
                emit.result(plan.summary(q, i18n.t), error=not bool(q.get("seven_day")))
            else:
                emit.result("Plan usage cannot be read with this AI.")
        else:
            if ai.route.runtime in ("codex", "acp"):
                emit.message_start()            # tells a live reader that a turn began
            try:
                try:
                    # Re-evaluate each message, including resumes on a long-lived stream.
                    req.effort = effort.for_turn(role, text, bool(request.IMAGE.search(text)))
                    reply, error, answer, usage = ai.turn(text)
                    if role == "chat" and ai.route.runtime == "codex":
                        ai.recovery = None
                except Lost:                    # only its own program knew it: a task goes on from the transcript, a chat is opened again by AI Legion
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
        print(f"{catalog.PROVIDERS[r.provider]['name']} via {r.runtime}{' ' + r.model if r.model else ''} (AI Legion)")
        return 0
    resume = args[args.index("--resume") + 1] if "--resume" in args[:-1] else None
    emit = None
    try:
        req = None
        if args[:1] == [runtime.WIRE]:
            if len(args) < 2:
                raise request.Unsupported("Invalid AI Legion request")
            req, more = runtime.Call(**json.loads(args[1])), args[2:]       # MORE: options for Claude Code itself
            resume = req.resume
        opened = req.session if req else args[args.index("--session-id") + 1] if "--session-id" in args[:-1] else ""
        own = req.ai if req else ""
        if own and not catalog.PROVIDERS.get(own, {}).get("named"):
            raise store.NotReady(f"unknown AI for a single run: {own}")
        own = own or store.pinned(resume or opened)
        route = store.resolve(own) if own and role != "judge" else store.route(role, resume if role == "dispatch" else None)
        check(route)
        if req and more and route.runtime != "claude-code":
            raise request.Unsupported("Invalid AI Legion request")
        if req and route.runtime == "claude-code":
            if req.connectors is not None:
                req.mcp = runtime.scope(req, role, os.getcwd(), req.prompt)
            args = req.claude() + more
        if not req or route.runtime == "claude-code":
            blind(route, args)
        elif "images" not in route.caps and req.tools == ["Read"] and request.images_in(req.prompt):
            raise store.NotReady("This AI cannot read pictures")
        if route.runtime == "claude-code":
            if role == "dispatch" and resume and foreign(resume):
                args = handback(args, resume, foreign(resume))
                resume = None
            os.execve(route.bin, [route.bin, *claude_argv(route, args)], claude_env(route, dict(os.environ), resume or (args[args.index("--session-id") + 1] if "--session-id" in args[:-1] else "")))
        req = req or runtime.Call.legacy(request.parse(args))
        if route.runtime == "codex":
            # Judge usage is already accounted for by its callers.
            if role == "dispatch":
                req.usage_source = "follow" if resume else "job"
            elif role == "chat":
                req.usage_source = "chat" if req.streaming else "heartbeat"
        with_guards(req)
        sid, cwd = resume or req.session or str(uuid.uuid4()), os.getcwd()
        history = store.session(sid)
        if history.get("provider") != route.provider or history.get("runtime") != route.runtime:
            history = {}
        emit = Emitter(req, sid, route.pick(req.model) or route.provider)
        if resume and not history:
            if role != "dispatch":
                return unknown(sid)
            req.prompt = anew(cwd, sid, req.prompt)
        elif history and not resume and req.session:
            print(f"Error: Session ID {sid} is already in use.", file=sys.stderr)
            return 1
        ai = adapter(route)(route, req, emit, sid, history, cwd)
        ai.role = role
        if "mcp" not in route.caps or "gates" not in route.caps:      # connectors are only ever run behind the gate
            unloaded(ai, req, role, cwd, route)
    except (store.NotReady, request.Unsupported, OSError, ValueError, TypeError) as e:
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
                if text and role == "chat" and route.runtime == "codex":
                    with contextlib.suppress(ValueError, AttributeError):
                        log = json.loads(line).get("tenthlegion_log")         # this conversation's log, read only if the thread is renewed
                        if isinstance(log, str) and log:
                            ai.log = log
                if text and role == "chat" and route.runtime == "codex" and resume and not getattr(ai, "_read_first", False):
                    ai._read_first = True
                    past = json.loads(line).get("tenthlegion_recovery")
                    if isinstance(past, str):
                        ai.recovery = past
                if text:
                    box.put(text)
            box.put(END)
        threading.Thread(target=pump, daemon=True).start()
        return serve(ai, req, emit, req.prompt or None, box, role)
    return serve(ai, req, emit, req.prompt or sys.stdin.read(), box, role)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
