#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Connecting an AI: find what this Mac has, sign in or take a key, prove it with a real message, then choose it.

First-run setup (its chat and its page), the settings page (/api/ai) and the terminal all call these functions; a
choice is written only after test got a real answer from that very setup. Keys go in and never come out.

 setup.py list what can be used here, and what each one lacks
 setup.py connect ID [--model M] [--small M] [--url U] [--runtime claude-code|builtin] (the key is read from stdin)
 setup.py test ID one real message, read back
 setup.py remove ID forget its key, address, models and test; refused while it is in use
 setup.py ask ID "PROMPT" --said "HIS WORDS" [--read] one answer from an AI he named for this, printed
 setup.py choose ID [--role chat|dispatch|judge...] all three roles when none is named
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai import ROLES, Call, acp, catalog, codex, faults, shim, store         # noqa: E402
from core import i18n                                     # noqa: E402

TESTED = store.STATE / "tested.json"
TEST_S = 150
PROBE_S = 1.5


def _fingerprint(provider: str) -> str:
    """Changes with anything that could make an earlier test untrue."""
    import hashlib
    r = store.resolve(provider)
    raw = "|".join((r.runtime, r.model, r.small_model, r.base_url, r.bin, r.key))
    return hashlib.sha256(raw.encode()).hexdigest()


def claude_signed_in(program: str) -> tuple:
    try:
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        r = subprocess.run([program, "auth", "status"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL, env=env)
        d = json.loads(r.stdout[r.stdout.find("{"):] or "{}")
        return bool(d.get("loggedIn")), str(d.get("subscriptionType") or d.get("authMethod") or "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, ""


def local_models(url: str):
    """Model names a local server offers; None when nothing answers there."""
    try:
        from ai.builtin import opener
        with opener(url).open(urllib.request.Request(url + "/models"), timeout=PROBE_S) as r:
            return [str(m["id"]) for m in json.load(r).get("data") or [] if m.get("id")][:30]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def capability_view(route, lang=None, signed=None, tested=False):
    """Use the resolved execution route. Never infer an entitlement from a model name."""
    states = {name: "available" if name in route.caps else "unconnected" for name in catalog.CAPABILITIES}
    if route.runtime == "codex":
        states["command_output"] = "stream" if signed and tested else "unverified"
    notes = []
    for name in catalog.lost(route.caps):
        key = "ai.lose." + name
        if route.runtime == "codex" and name in ("terminal", "search"):
            key = "ai.codex." + name
            states[name] = "policy"         # AI Legion keeps both off for safety; Codex itself could
        elif name == "background" and "tools" in route.caps and route.runtime in ("builtin", "acp"):
            key = "ai.foreground"
        elif route.runtime == "codex" and name == "usage":
            key = "ai.plan.key" if route.key else "ai.plan.login"
            states[name] = "api_key" if route.key else "authorization"
        notes.append(i18n.t(key, lang))
    if route.runtime == "codex" and "subagents" in route.caps:
        notes.append(i18n.t("ai.codex.helper_task", lang))      # Codex's own limit: no plain text of it exists on this Mac
    if route.runtime == "codex" and "usage" in route.caps:
        logged_in = signed is True
        states["usage"] = "checked_on_read" if logged_in else "authorization" if signed is False else "unverified"
        notes.append(i18n.t("ai.plan.login" if signed is False else "ai.plan.check", lang))
    if signed is False or not tested:
        for name, state in states.items():
            if state == "available":
                states[name] = "authorization" if signed is False else "unverified"
    return {"capabilities": states, "lose": notes}


def _option(pid: str, lang) -> dict:
    spec, own = catalog.PROVIDERS[pid], (store.settings().get("providers") or {}).get(pid) or {}
    r = store.resolve(pid)
    signed, detail, models = bool(r.key), "", [m for m in (r.model, r.small_model) if m]
    installed = bool(r.bin) if spec["kind"] == "cli" else True
    if pid == "claude" and installed:
        signed, detail = claude_signed_in(r.bin)
    elif pid == "codex" and installed:
        signed, detail = codex.signed_in(r.bin)
        signed = signed or bool(r.key)
    elif spec["runtime"] == "acp" and installed:
        signed = acp.signed_in(spec["agent"], r.bin)
    elif spec.get("free_key"):
        signed = bool(r.base_url)
    elif spec.get("local") and pid != "custom":
        found = local_models(r.base_url)
        installed = signed = found is not None
        models = found or models
    elif pid == "custom":
        signed = bool(r.base_url and r.model)
    tested = store._read(TESTED, {}).get(pid) or {}
    name = _name(pid, lang)
    return {"id": pid, "name": name, "kind": spec["kind"], "group": spec["group"],
            "installed": installed, "signed_in": signed, "detail": detail,
            "runtime": r.runtime, "need": i18n.t(f"ai.need.{_need(pid, spec)}", lang, name=name, install=spec.get("install", "")),
            **capability_view(r, lang, signed, tested.get("print") == _fingerprint(pid)), "login": spec.get("login", ""), "install": spec.get("install", ""),
            "key_url": spec.get("key_url", ""), "accepts_key": spec["kind"] == "key" or bool(spec.get("accepts_key")),
            "free_key": bool(spec.get("local") or spec.get("free_key")), "needs_url": bool(spec.get("needs_url")), "url_hint": spec.get("url_hint", ""), "needs_model": bool(spec.get("needs_model")),
            "base_url": own.get("base_url") or spec.get("openai_url", ""), "model": r.model, "models": models,
            "has_key": bool(r.key), "saved": bool(own or store._read(store.KEYS, {}).get(pid)), "talk_only": bool(spec.get("talk_only")), "tested": tested.get("print") == _fingerprint(pid), "recommended": False}


def _name(pid: str, lang=None) -> str:
    return i18n.table(lang or i18n.lang()).get(f"ai.name.{pid}") or (catalog.CLOSED[pid][0] if pid in catalog.CLOSED else catalog.PROVIDERS[pid]["name"])


def _need(pid: str, spec: dict) -> str:
    if pid in ("claude", "codex", "custom"):
        return pid
    if spec["runtime"] == "acp":
        return "talk" if spec.get("talk_only") else "program"
    if spec.get("cloud"):
        return "cloud"
    return "plan" if spec["group"] == "plan" else "local" if spec.get("local") else "url_key" if spec.get("needs_url") else "key"


def state(lang=None) -> dict:
    """Everything a front end shows; read-only, no key in it."""
    with ThreadPoolExecutor(16) as pool:
        options = list(pool.map(lambda p: _option(p, lang), (p for p, s in catalog.PROVIDERS.items() if not s.get("named"))))
    best = next((o for o in options if o["installed"] and o["signed_in"]), options[0])      # catalog order: fullest first
    best["recommended"] = True
    roles = {r: {"provider": x.provider, "model": x.model} for r in ROLES for x in [store.route(r)]}
    return {"ready": ready(options), "current": roles, "options": options,
            "closed": [{"id": k, "name": _name(k, lang), "terms": url, "instead": alt,
                        "why": i18n.t("ai.closed", lang, name=_name(alt, lang))} for k, (_, url, alt) in catalog.CLOSED.items()],
            "groups": [{"id": g, "name": i18n.t(f"ai.group.{g}", lang)} for g in (*catalog.GROUPS, "closed")],
            "ui": {k[len("ai.ui."):]: v for k, v in i18n.table(lang or i18n.lang()).items() if k.startswith("ai.ui.")}}


def ready(options=None) -> bool:
    """Whether the chat role's AI looks usable now (installed, signed in or keyed); test is the real proof."""
    try:
        r = store.route("chat")
        shim.check(r)
    except store.NotReady:
        return False
    if options:
        return next(o["signed_in"] for o in options if o["id"] == r.provider)
    if r.provider == "claude":
        return claude_signed_in(r.bin)[0]
    if r.runtime == "acp":
        return acp.signed_in(catalog.PROVIDERS[r.provider]["agent"], r.bin)
    return r.provider != "codex" or bool(r.key) or codex.signed_in(r.bin)[0]


def _checked(provider, key=None, base_url=None, model=None, small_model=None, runtime=None):
    """(what is wrong with the fields, the provider's settings with them). An empty string clears a field."""
    spec = catalog.PROVIDERS.get(provider)
    if not spec or spec.get("named"):
        return i18n.t("ai.closed", name=_name(catalog.CLOSED[provider][2])) if provider in catalog.CLOSED else i18n.t("server.web.unknown_choice", value=provider), None
    if spec.get("settings") is not None and (runtime or base_url):
        return i18n.t("ai.error.plan_fixed"), None
    if base_url and spec.get("cloud"):
        if not re.fullmatch(r"[\w.-]+" + r"/[\w.:-]+" * (len(spec["cloud"]["places"]) - 1), base_url.strip()):
            return i18n.t("ai.error.place", hint=spec["url_hint"]), None
    elif base_url:
        u = urllib.request.urlparse(base_url.strip())
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if u.scheme != "https" and not (u.scheme == "http" and local) or not u.hostname or u.username:
            return i18n.t("ai.error.url"), None
    if key is not None and any(c.isspace() for c in key.strip()):
        return i18n.t("ai.error.key"), None
    if runtime and runtime not in ("claude-code", "builtin"):
        return "runtime: claude-code or builtin", None
    own = dict((store.settings().get("providers") or {}).get(provider) or {})
    if base_url and not spec.get("cloud"):          # the whole path copied from a manual: the module adds that part itself
        base_url = re.sub(r"/(chat/completions|responses|messages)/?$", "", base_url.strip())
    for k, v in {"base_url": base_url, "model": model, "small_model": small_model, "runtime": runtime}.items():
        if v is not None:
            own[k] = v.strip()
            if not own[k]:
                del own[k]
    return "", own


def connect(provider, key=None, **given) -> dict:
    """Save what a provider needs. Only the fields given change; an empty string clears one."""
    wrong, own = _checked(provider, key, **given)
    if wrong:
        return {"ok": False, "error": wrong}
    if any(v is not None for v in given.values()):
        ai = json.loads(json.dumps(store.settings()))
        ai.setdefault("providers", {})[provider] = own
        store.save_settings(ai)
    if key is not None:
        store.set_key(provider, key)
    return {"ok": True, "error": ""}


def remove(provider) -> dict:
    """Forget the key, address, models and test of PROVIDER. Refused while a role uses it: nothing may switch by itself."""
    if provider not in catalog.PROVIDERS:
        return {"ok": False, "error": i18n.t("server.web.unknown_choice", value=provider)}
    used = [r for r in ROLES if store.route(r).provider == provider]
    if used:
        return {"ok": False, "error": i18n.t("ai.error.in_use", name=_name(provider), roles=i18n.t("ai.ui.sep").join(i18n.t(f"ai.ui.role.{r}") for r in used))}
    ai = json.loads(json.dumps(store.settings()))
    if (ai.get("providers") or {}).pop(provider, None) is not None:
        store.save_settings(ai)
    store.set_key(provider, "")
    seen = store._read(TESTED, {})
    if seen.pop(provider, None):
        store.write_private(TESTED, seen)
    return {"ok": True, "error": ""}


def test(provider, key=None, **given) -> dict:
    """One real message through the same path every turn uses; passes only when the code word comes back.

 KEY / GIVEN: new settings, saved only once they answered, so a wrong key never replaces one in use. Another AI is asked
 with a tool on offer: some services answer plain questions and refuse every call with tools."""
    word, t0, key = uuid.uuid4().hex[:8], time.time(), key if key is None else key.strip()
    done = lambda ok, reply="", error="": {"ok": ok, "reply": reply, "error": store.redact(error.replace(key, "***") if key else error)[:900], "seconds": round(time.time() - t0, 1)}  # noqa: E731
    wrong, own = _checked(provider, key, **given)
    if wrong:
        return done(False, error=wrong)
    saved = (store.settings().get("providers") or {}).get(provider) or {}
    new = key is not None or own != saved
    had = new and (saved or store.key(provider))
    r = store.resolve(provider, own=own, secret=key)

    def failed(error):
        return done(False, error=error + (f"\n\n{i18n.t('ai.error.kept_old')}" if had else ""))
    try:
        shim.check(r)
    except store.NotReady as e:
        return failed(str(e))
    try:
        if r.runtime == "codex" and not codex.prove(r.bin, again=True):
            return failed(i18n.t("ai.error.gate"))
        if r.runtime == "acp" and not acp.prove(catalog.PROVIDERS[provider]["agent"], r.bin, again=True):
            return failed(i18n.t("ai.error.acp_gate", name=_name(provider)))
    except codex.Unfinished:
        return failed(i18n.t("ai.error.gate_slow"))
    cfg = json.loads(json.dumps(store.config()))
    ai = cfg.setdefault("ai", {})
    ai.setdefault("providers", {})[provider] = own
    ai["roles"] = {role: {"provider": provider} for role in ROLES}
    with tempfile.TemporaryDirectory(prefix="tenthlegion-ai-") as tmp:
        conf = Path(tmp) / "config.json"
        store.write_private(conf, cfg)
        env = {**os.environ, "TENTHLEGION_CONFIG": str(conf), "TENTHLEGION_STATE_DIR": str(store.STATE.parent)}
        if key is not None:
            env["TENTHLEGION_AI_KEYS"] = str(Path(tmp) / "keys.json")
            store.write_private(Path(env["TENTHLEGION_AI_KEYS"]), {provider: key})
        for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            env.pop(k, None)
        if provider != "claude":
            env["CLAUDE_CODE_MAX_RETRIES"] = "1"        # its usual ten tries make a wrong key wait for minutes
        cmd = [sys.executable, str(Path(shim.__file__)), "judge", "-p", f"Reply with exactly this word and nothing else: {word}",
               "--effort", "medium", "--model", "opus", "--tools", "" if provider == "claude" else "Read", "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"]
        if provider == "claude":
            cmd[cmd.index("--model") + 1] = r.model or store.config().get("model") or "opus"
        try:
            p = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=TEST_S, stdin=subprocess.DEVNULL)
            d = json.loads(p.stdout.strip().splitlines()[-1])
        except subprocess.TimeoutExpired:
            return failed(faults.explain(r, f"no answer within {TEST_S} s", here=True) if provider != "claude" else i18n.t("ai.error.timeout", s=TEST_S))
        except (ValueError, IndexError):
            return failed((p.stderr or p.stdout)[-300:])
    reply = str(d.get("result") or "").strip()
    if d.get("is_error") or word not in reply:
        logging.getLogger("tenthlegion").warning("test of %s failed: %s", provider, store.redact(reply)[:600])
        return failed((faults.explain(r, reply, here=True) if d.get("is_error") else reply) or "no answer")
    if new:
        connect(provider, key, **given)
    seen = store._read(TESTED, {})
    seen[provider] = {"print": _fingerprint(provider), "at": time.time()}
    store.write_private(TESTED, seen)
    return done(True, reply)


def choose(provider, roles=ROLES) -> dict:
    """Use PROVIDER for ROLES. Refused until test passed with the present key, address, model and program."""
    bad = [r for r in roles if r not in ROLES]
    if provider not in catalog.PROVIDERS or catalog.PROVIDERS[provider].get("named") or bad:
        return {"ok": False, "error": i18n.t("server.web.unknown_choice", value=bad[0] if bad else provider), "lose": []}
    if (store._read(TESTED, {}).get(provider) or {}).get("print") != _fingerprint(provider):
        return {"ok": False, "error": i18n.t("ai.error.untested"), "lose": []}
    if "tools" not in store.resolve(provider).caps:         # it can talk and judge; a project agent must be able to act
        roles = [r for r in roles if r != "dispatch"]
        if not roles:
            return {"ok": False, "error": i18n.t("ai.error.no_tools"), "lose": []}
    ai = json.loads(json.dumps(store.settings()))
    for r in roles:
        ai.setdefault("roles", {})[r] = {"provider": provider}
    store.save_settings(ai)
    return {"ok": True, "error": "", **capability_view(store.resolve(provider), signed=True, tested=True)}


def ask(provider, prompt, said="", read=False, model="") -> dict:
    """One answer from a `named` AI, on his own words only: nothing kept, no connectors, no commands; READ: it may read files here."""
    spec = catalog.PROVIDERS.get(provider) or {}
    if not spec.get("named"):
        return {"ok": False, "error": i18n.t("server.web.unknown_choice", value=provider)}
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dispatch"))
    import inbox
    brief = ""
    if inbox.hook_job_id():
        import dispatch
        with contextlib.suppress(dispatch.DispatchError):
            brief = dispatch.requests_of(dispatch.read_job(inbox.hook_job_id()))
    why = spec["refusal"](said, brief)
    if why:
        return {"ok": False, "error": why}
    call = Call(prompt=prompt, model=model or "opus", effort="medium", tools=["Read", "Glob", "Grep"] if read else [], connectors=[], persist=False, ai=provider)
    p = subprocess.run(call.command(str(Path(__file__).resolve().parent / "entry" / "dispatch")), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    rows = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    last = rows[-1] if rows else {"is_error": True, "result": (p.stderr or p.stdout)[-400:]}
    text = store.redact(last.get("result") or "")
    return {"ok": not last.get("is_error"), "error": "" if not last.get("is_error") else faults.explain(store.resolve(provider), text, role="dispatch"), "text": text}


def main(argv) -> int:
    import argparse
    import getpass
    p = argparse.ArgumentParser(prog="setup.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="do")
    sub.add_parser("list")
    c = sub.add_parser("connect")
    c.add_argument("id")
    for f in ("--model", "--small", "--url", "--runtime"):
        c.add_argument(f)
    c.add_argument("--no-key", action="store_true")
    sub.add_parser("test").add_argument("id")
    sub.add_parser("remove").add_argument("id")
    u = sub.add_parser("choose")
    u.add_argument("id")
    u.add_argument("--role", action="append", choices=ROLES)
    q = sub.add_parser("ask")
    for f in ("id", "prompt"):
        q.add_argument(f)
    q.add_argument("--said", default="", help="his own words that name this AI, verbatim")
    q.add_argument("--read", action="store_true", help="it may read files in this folder")
    a = p.parse_args(argv)
    if a.do == "ask":
        out = ask(a.id, sys.stdin.read() if a.prompt == "-" else a.prompt, a.said, a.read)
        print(out["text"] if out["ok"] else out["error"], file=sys.stdout if out["ok"] else sys.stderr)
        return 0 if out["ok"] else 1
    if a.do == "connect":
        spec, secret = catalog.PROVIDERS.get(a.id) or {}, None
        if not a.no_key and (spec.get("kind") == "key" or spec.get("accepts_key")):
            secret = (getpass.getpass("API key (hidden; empty keeps the saved one): ") if sys.stdin.isatty() else sys.stdin.read()).strip() or None
        out = connect(a.id, secret, base_url=a.url, model=a.model, small_model=a.small, runtime=a.runtime)
    elif a.do == "test":
        out = test(a.id)
    elif a.do == "remove":
        out = remove(a.id)
    elif a.do == "choose":
        out = choose(a.id, a.role or ROLES)
    elif a.do == "list":
        st, group = state(), ""
        for o in st["options"]:
            if o["group"] != group:
                group = o["group"]
                print(i18n.t(f"ai.group.{group}"))
            used = [r for r, x in st["current"].items() if x["provider"] == o["id"]]
            mark = "ready" if o["installed"] and o["signed_in"] else "not connected"
            print(f"{o['id']:15} {o['name']:38} {mark:14} {o['runtime']:12} {'<- ' + ', '.join(used) if used else ''}")
            if o["lose"]:
                print("            - " + "; ".join(o["lose"]))
        print(i18n.t("ai.group.closed"))
        for o in st["closed"]:
            print(f"{o['id']:15} {o['name']}  {o['terms']}  -> {o['instead']}")
        return 0
    else:
        p.print_help()
        return 2
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
