# SPDX-License-Identifier: MIT
"""Which AI runs each part of AI Legion: one setting, one interface, one adapter per runtime.

Call is the shared operation. bin selects either the default Claude executable or a role entry point.
The latter accepts AI Legion requests and older executable clients. See runtime.py for the boundary.

 role what runs on it
 chat the conversation, incognito rooms, heartbeat rounds, connection pings
 dispatch agents that work inside a project (and AI Legion's own duty steps)
 judge small questions: routing, titles, message screening, acceptance, progress briefs, voice quick answers

See README.md for the capability table and how to add a provider.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit

from . import faults, store
from .runtime import Call
from .events import public_event

ENTRY = Path(__file__).resolve().parent / "entry"
ROLES = store.ROLES
INJECTED = "TENTHLEGION_AI_ENV"          # names ai/shim.py set for a Claude Code run on another AI


def bin(role: str, default: str, session: str | None = None) -> str:      # noqa: A001
    """The program that runs ROLE. SESSION: a session being resumed stays with the AI that started it."""
    if store.is_default() and not (session and store.session(session)) and not os.environ.get(INJECTED):
        return default
    return str(ENTRY / role)            # also for what an agent on another AI starts: the entry takes that AI's address and key off


def disown(env=None):
    """ENV (this process's) without what an outer run on another AI put there: a job it hands on starts clean."""
    env = os.environ if env is None else env
    for k in (env.pop(INJECTED, "") or "").split(","):
        env.pop(k, None)
    return env


def ready(provider: str):
    """Whatever PROVIDER needs running on this Mac before its program starts (a `named` row's own proxy); raises NotReady."""
    up = (store.catalog.PROVIDERS.get(provider) or {}).get("ready")
    try:
        if up:
            up()
    except (RuntimeError, OSError) as e:
        raise store.NotReady(str(e))


def check(provider: str):
    """Raises NotReady with what PROVIDER is missing to run now, in words for the user."""
    from ai import shim
    shim.check(store.resolve(provider))


def route(role: str, session: str | None = None):
    return store.route(role, session)


def has(role: str, capability: str, session: str | None = None) -> bool:
    """Whether the AI chosen for ROLE has CAPABILITY (catalog.CAPABILITIES)."""
    try:
        return capability in store.route(role, session).caps
    except store.NotReady:
        return False


def runtime_of(role: str, session: str | None = None) -> str:
    """The runtime of the AI chosen for ROLE ("claude-code", "codex",...), "" when none is ready."""
    try:
        return store.route(role, session).runtime
    except store.NotReady:
        return ""


def native_summaries(role, session=None, on=""):
    """Whether its thoughts are shown as they come: first-party Claude, and a `named` row that says so (`thoughts`)."""
    try:
        provider = _route(role, session, on).provider
    except store.NotReady:
        return False
    row = store.catalog.PROVIDERS.get(provider) or {}
    return provider == "claude" or bool(row.get("named") and row.get("thoughts"))


def _route(role, session=None, on=""):
    """ON: the named AI one conversation was switched to; it answers for itself, whatever ROLE has."""
    return store.resolve(on) if on else store.route(role, session)


def signature(role: str, on: str = "") -> str:
    """Changes when the AI behind ROLE changes: a long-lived process started under another one is replaced."""
    try:
        r = _route(role, on=on)
    except store.NotReady as e:
        return str(e)
    return f"{r.provider}|{r.runtime}|{r.model}|{r.base_url}|{hashlib.sha256(r.key.encode()).hexdigest()[:8] if r.key else ''}"


def explain(role: str, text: str, final=False, session: str | None = None, on: str = "") -> str:
    """A failed run's TEXT as cause and next step when another AI gave it. A connection failure stays as it is, so the
 caller's own retry and backlog see it; FINAL: explained too, "" when this Mac is what is offline."""
    try:
        r = _route(role, session, on)
    except store.NotReady:
        return "" if final else text
    if r.provider == "claude":
        return "" if final else text
    if final:
        return faults.theirs(r, text, role)
    from core import backlog
    return text if backlog.net_down(text) and "404" not in text and "405" not in text else faults.explain(r, text, role=role)


def step(role: str, text: str, session: str | None = None, on: str = "") -> str:
    """A failure shown among the steps of a run, in the words its final answer will have; Claude's own stay as they are."""
    try:
        r = _route(role, session, on)
    except store.NotReady:
        return text
    return faults.explain(r, text, role=role)


def service() -> str:
    """Who processes his messages, for the consent screen and "About": every AI in use, in role order."""
    roles, names = store.settings().get("roles") or {}, []
    for role in ROLES:
        pid = (roles.get(role) or {}).get("provider") or "claude"
        spec = store.catalog.PROVIDERS.get(pid) or {}
        name = "Anthropic Claude" if pid in ("claude", "anthropic") else spec.get("name") or pid
        if pid == "custom":
            url = ((store.settings().get("providers") or {}).get(pid) or {}).get("base_url") or ""
            name = urlsplit(url).hostname or name
        if name not in names:
            names.append(name)
    return ", ".join(names)


def probe_url(default: str) -> str:
    """The host the chat role's AI answers on, for the reachability probe."""
    try:
        r = store.route("chat")
    except store.NotReady:
        return default
    if r.runtime == "codex":
        return "https://api.openai.com/v1/models"
    return default if r.provider == "claude" else (r.base_url or default)
