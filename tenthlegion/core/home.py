#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The one data root: where everything that belongs to the user lives (state, context files, configuration, skill caches).

TENTHLEGION_HOME unset: the places inside this checkout, exactly as before. TENTHLEGION_HOME set (a packaged install, the demo
Base): everything below that one folder, so code and data never share a directory and deleting the folder deletes the data.

 <TENTHLEGION_HOME>/config.local.json projects.local.json AGENTS.md state/ context/ skills/<name>/
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

ENV = "TENTHLEGION_HOME"
TENTHLEGION = Path(__file__).resolve().parents[1]
WORKSPACE = TENTHLEGION.parent


def root() -> Optional[Path]:
    """The data root, or None when the data lives inside the checkout."""
    raw = (os.environ.get(ENV) or "").strip()
    return Path(os.path.abspath(os.path.expanduser(raw))) if raw else None


def own_state(*parts) -> Path:
    """Below the state folder, for files that never followed the tests' TENTHLEGION_STATE_DIR."""
    base = root()
    return (base / "state" if base else TENTHLEGION / "state").joinpath(*parts)


def state(*parts) -> Path:
    """Below the state folder; TENTHLEGION_STATE_DIR (tests) wins."""
    over = os.environ.get("TENTHLEGION_STATE_DIR")
    return Path(over).joinpath(*parts) if over else own_state(*parts)


def own_config() -> Path:
    """config.local.json, for readers that never followed the tests' TENTHLEGION_CONFIG."""
    return (root() or TENTHLEGION) / "config.local.json"


def config() -> Path:
    """config.local.json; TENTHLEGION_CONFIG (tests) wins."""
    over = os.environ.get("TENTHLEGION_CONFIG")
    return Path(over) if over else own_config()


def registry() -> Path:
    """The dispatch routing table."""
    base = root()
    return base / "projects.local.json" if base else TENTHLEGION / "dispatch" / "projects.local.json"


def context(*parts) -> Path:
    return (root() or WORKSPACE).joinpath("context", *parts)


def skill(name: str, *parts) -> Path:
    """A skill's own data (its state/, config.local.json), not its code."""
    return (root() or WORKSPACE).joinpath("skills", name, *parts)


def user(rel: str, workspace=None) -> Path:
    """A user file named relative to the workspace (AGENTS.md, context/X.md, skills/<name>/state/...)."""
    return (root() or Path(workspace or WORKSPACE)) / rel


def env() -> dict:
    """What a child process or launchd job needs to find the same data: {} when unset."""
    base = root()
    return {ENV: str(base)} if base else {}


if __name__ == "__main__":
    print({"root": root, "state": state, "config": config, "context": context}.get((sys.argv[1:] or ["root"])[0], root)() or "")
