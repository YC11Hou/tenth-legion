#!/usr/bin/env python3
"""The owner's own words: his name and how Tenth Legion addresses him, for every user-visible string (interface, passkey, sender label).

One place, `owner` in tenthlegion/config.local.json (dev/plan/2026-12-14-tenthlegion-app-store-design.md 3.5): the code carries no
personal value, so another user's Base shows his own name. An unset field falls back to neutral wording, never to
someone else's name. Re-read when the file changes (no restart).

 owner.py show # the values in use
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CONFIG = Path(os.environ.get("TENTHLEGION_CONFIG") or Path(__file__).resolve().parents[1] / "config.local.json")
_cache: dict = {"mtime": None, "value": {}}
# name: shown in the interface; address: how Tenth Legion addresses the user (e.g. "sir"); formal: the polite form a spoken
# holding line uses; profile: who he is in a few words (voice persona); context: his situation, for screening prompts.
FIELDS = {"name": 40, "address": 40, "formal": 40, "profile": 120, "context": 400}


def get() -> dict:
    """{"name", "address", "formal", "profile", "context"}: empty strings when not configured."""
    try:
        mtime = CONFIG.stat().st_mtime
    except OSError:
        return dict.fromkeys(FIELDS, "")
    if _cache["mtime"] != mtime:
        try:
            raw = json.loads(CONFIG.read_text(encoding="utf-8")).get("owner") or {}
        except (OSError, ValueError):
            raw = {}
        _cache.update(mtime=mtime, value={k: str(raw.get(k) or "").strip()[:n] for k, n in FIELDS.items()})
    return dict(_cache["value"])


def name(default: str = "") -> str:
    return get()["name"] or default


def address(default: str = "") -> str:
    return get()["address"] or default


def fill(text: str) -> str:
    """TEXT with <NAME> / <ADDRESS> / <FORMAL> / <PROFILE> / <CONTEXT> replaced by the configured values, neutral when
 unset, so prompts and spoken lines carry the owner's own words without code holding them."""
    o = get()
    neutral = {"name": "the user", "address": o["name"] or "", "formal": o["name"] or "", "profile": "", "context": ""}
    for k in FIELDS:
        text = text.replace(f"<{k.upper()}>", o[k] or neutral[k])
    return text


def sender(channel: str) -> str:
    """The sender label of a message he typed on a channel, e.g. "Ada (web)"."""
    return f"{name('Owner')} ({channel})"


if __name__ == "__main__":
    if sys.argv[1:2] == ["show"]:
        print(json.dumps(get(), ensure_ascii=False))
    else:
        print(__doc__)
