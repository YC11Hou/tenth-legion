# SPDX-License-Identifier: MIT
"""Settings, keys and session ownership of the AI module.

config.local.json "ai": {"roles": {"chat" | "dispatch" | "judge": {"provider", "model"?}},
 "providers": {<id>: {"base_url"?, "model"?, "small_model"?, "runtime"?, "bin"?}}}
state/ai/keys.json API keys, mode 0600, git-ignored, never printed (redact also masks them in error texts)
state/ai/sessions/ which AI a session started by a non-Claude adapter belongs to, and its history
An absent "ai" block means Claude Code for every role.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import catalog

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
CONFIG = jvhome.config()
STATE = jvhome.state("ai")
KEYS = Path(os.environ.get("TENTHLEGION_AI_KEYS") or STATE / "keys.json")       # a test of new settings brings its own file
SESSIONS = STATE / "sessions"
ROLES = ("chat", "dispatch", "judge")
_cache = {"stamp": None, "cfg": {}}
_hidden = {}            # the saved keys as hide last read them


class NotReady(RuntimeError):
    """The chosen AI cannot run yet (not installed, no key, no address)."""


@dataclass
class Route:
    provider: str
    runtime: str
    model: str = ""
    small_model: str = ""
    base_url: str = ""
    bin: str = ""
    key: str = field(default="", repr=False)
    caps: frozenset = frozenset()

    def pick(self, asked: str) -> str:
        """The model for a call that asked for ASKED: Claude's aliases mean "main" or "small" on another AI."""
        if self.provider == "claude" and not self.model:
            return asked
        if (asked or "").startswith(catalog.SMALL_ALIASES):
            return self.small_model or self.model
        return self.model


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_private(path: Path, data):
    """Atomic write readable by this user only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def config() -> dict:
    """The whole config file, re-read only when it changed."""
    try:
        st = CONFIG.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _cache["stamp"] != stamp:
        _cache.update(stamp=stamp, cfg=_read(CONFIG, {}))
    return _cache["cfg"]


def settings() -> dict:
    return config().get("ai") or {}


def save_settings(ai: dict):
    cfg = _read(CONFIG, None)
    if cfg is None:
        raise NotReady(f"{CONFIG.name} is missing or unreadable")
    cfg["ai"] = ai
    mode = CONFIG.stat().st_mode & 0o777
    tmp = CONFIG.with_name(f"{CONFIG.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, CONFIG)


def is_default() -> bool:
    """Claude Code with its own models for every role: callers then run `claude` directly."""
    return all((r or {}).get("provider", "claude") == "claude" and not (r or {}).get("model")
               for r in (settings().get("roles") or {}).values())


def key(provider: str) -> str:
    saved = _read(KEYS, {}).get(provider)
    if catalog.PROVIDERS.get(provider, {}).get("key_read"):
        return catalog.PROVIDERS[provider]["key_read"]()
    env = catalog.PROVIDERS.get(provider, {}).get("key_env")
    return saved or (os.environ.get(env, "") if env else "")


def set_key(provider: str, value: str):
    keys = _read(KEYS, {})
    if value:
        keys[provider] = value.strip()
    else:
        keys.pop(provider, None)
    write_private(KEYS, keys)


def _named_keys() -> list:
    return [k for k in (key(p) for p in catalog.named()) if len(k) > 7]


def redact(text: str) -> str:
    """TEXT without any saved key or key-shaped string."""
    text = str(text or "")
    env = [os.environ.get(p.get("key_env") or "", "") for p in catalog.PROVIDERS.values()]
    for k in [*_read(KEYS, {}).values(), *env, *_named_keys()]:
        if k and len(k) > 7:
            text = text.replace(k, "***")
    return re.sub(r"\b(?:(?:sk|xai|gsk|AIza|tp|nvapi|hf|csk|fw|cpk|nt_live|ghp|gho|github_pat|ABSK|rc|vck)[-_A-Za-z0-9]{16,}|[0-9a-f]{32}\.\w{8,})", "***", text)


def hide(raw):
    """RAW (str or bytes) as a program printed it, any saved key starred over, same length: what is shown and kept as it streams."""
    try:
        stamp = KEYS.stat().st_mtime_ns
    except OSError:
        stamp = 0
    if _hidden.get("stamp") != stamp:
        _hidden.update(stamp=stamp, keys=[k for k in _read(KEYS, {}).values() if len(k) > 7] + _named_keys())
    for k in _hidden["keys"]:
        raw = raw.replace(k.encode(), b"*" * len(k.encode())) if isinstance(raw, bytes) else raw.replace(k, "*" * len(k))
    return raw


def find_bin(name: str, configured: str = "") -> str:
    """The program NAME: the configured one, else on PATH or where installers put it ("" when absent)."""
    if configured:
        return configured if os.access(os.path.expanduser(configured), os.X_OK) else ""
    path = os.pathsep.join([str(Path.home() / ".local/bin"), os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"])
    return shutil.which(name, path=path) or ""


def claude_bin() -> str:
    own = config().get("claude_bin") or ""
    return own if own and os.access(own, os.X_OK) else find_bin("claude")


def resolve(provider: str, model: str = "", own=None, secret=None) -> Route:
    """How PROVIDER runs on this Mac: its runtime, address, models and capabilities; OWN / SECRET: not saved yet."""
    spec = catalog.PROVIDERS.get(provider)
    if not spec:
        raise NotReady(f"unknown AI provider: {provider}")
    own = ((settings().get("providers") or {}).get(provider) or {}) if own is None else own
    anthropic_url, openai_url = spec.get("anthropic_url", ""), own.get("base_url") or spec.get("openai_url", "")
    if spec["runtime"] == "compatible":
        runtime = own.get("runtime") or ("claude-code" if anthropic_url and not own.get("base_url") and claude_bin() else "builtin")
    else:
        runtime = spec["runtime"]
    program = {"claude-code": claude_bin, "codex": lambda: find_bin("codex", own.get("bin", "")),
               "acp": lambda: find_bin(spec["agent"], own.get("bin", ""))}.get(runtime, lambda: "")()
    url = anthropic_url if runtime == "claude-code" and provider != "claude" and not spec.get("cloud") else openai_url
    credential = key(provider) if secret is None else secret
    caps = catalog.capabilities(provider, runtime)
    if provider == "codex" and program and not credential:
        caps = caps | {"usage", "search"}      # with an API key the search may run outside the gate: never shown to pass it
    return Route(provider, runtime, model or own.get("model") or spec.get("model", ""),
                 own.get("small_model") or spec.get("small_model", ""), url.rstrip("/"), program, credential, caps)


def session(sid: str) -> dict:
    """The record of a session a non-Claude adapter started ({} when none)."""
    return _read(SESSIONS / f"{sid}.json", {}) if re.fullmatch(r"[A-Za-z0-9-]{8,64}", sid or "") else {}


def save_session(sid: str, data: dict):
    if re.fullmatch(r"[A-Za-z0-9-]{8,64}", sid or ""):
        write_private(SESSIONS / f"{sid}.json", data)


def pin(sid: str, provider: str):
    """Session SID runs on PROVIDER, a `named` row, whatever the roles say; "" gives it back to its role. Nothing else changes."""
    if provider and not (catalog.PROVIDERS.get(provider) or {}).get("named"):
        raise NotReady(f"{provider} is not an AI for single tasks")
    if provider:
        save_session(sid, {"provider": provider, "runtime": catalog.PROVIDERS[provider]["runtime"], "pinned": True})
    elif session(sid).get("pinned"):
        (SESSIONS / f"{sid}.json").unlink(missing_ok=True)


def pinned(sid: str | None) -> str:
    """The `named` AI session SID was given to, "" for every other session."""
    rec = session(sid) if sid else {}
    return rec["provider"] if rec.get("pinned") and (catalog.PROVIDERS.get(rec.get("provider")) or {}).get("named") else ""


def route(role: str, sid: str | None = None) -> Route:
    if role != "judge" and pinned(sid):
        return resolve(pinned(sid))
    chosen = (settings().get("roles") or {}).get(role) or {}
    if (catalog.PROVIDERS.get(chosen.get("provider")) or {}).get("named"):
        chosen = {}                     # never a role's AI, also when the file says so
    owner = session(sid) if sid else {}
    if owner.get("provider") in catalog.PROVIDERS and owner["provider"] == (chosen.get("provider") or "claude"):
        return resolve(owner["provider"], chosen.get("model", ""))
    # A session another AI started goes on with the one chosen now.
    return resolve(chosen.get("provider") or "claude", chosen.get("model") or "")
