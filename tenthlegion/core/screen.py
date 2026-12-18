# SPDX-License-Identifier: MIT
"""No browser an agent or a test starts ever shows on the user's screen.

On eight test pages covered a film he was watching. Every one was launched headless: Playwright's WebKit
for macOS makes real windows even then, and they stood at the top left of his screen until the frozen test was killed.
So Playwright is pointed (PLAYWRIGHT_BROWSERS_PATH, set by privacy.guarded and the tests) at a folder of stand-ins:
 webkit-* the real build, started with tools/shims/cloak.m loaded: each window fully transparent
 chromium-*,... the real app when it is asked for headless
 without a headless flag either one refuses to start, whatever code asked for it
 the rest links to the real cache (the headless shell has no windows at all)
The folder is made from the real cache and made again when that changes. dispatch/browserguard.py reads the commands.
Standard library only, Python 3.9.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
CLOAK = TENTHLEGION / "tools" / "shims" / "cloak.m"
VAR = "PLAYWRIGHT_BROWSERS_PATH"
REAL = "TENTHLEGION_REAL_BROWSERS"           # where the real browsers are, once VAR names the stand-ins
MARK = ".stand-in.json"
WINDOWLESS = ("chromium_headless_shell", "ffmpeg", "winldd", "android", ".")
REFUSAL = ("tenthlegion: this browser was asked to open a window on the user's screen; agents and tests run browsers headless "
           "only (headless=True, no --headed)")


def folder() -> Path:
    # by path: tests/gate.py runs this file of one checkout inside a process that has another one's `core` loaded
    spec = importlib.util.spec_from_file_location("tenthlegion_home", TENTHLEGION / "core" / "home.py")
    home = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(home)
    return home.own_state("pw-browsers")


def real_cache(env) -> Path:
    given = env.get(REAL) or env.get(VAR)
    if given and Path(given) != folder() and given != "0":
        return Path(given)
    home = Path(env.get("HOME") or Path.home())
    return home / ("Library/Caches/ms-playwright" if sys.platform == "darwin" else ".cache/ms-playwright")


# inside the agent fence (dispatch/fence.py) a Chromium reaches the web only through the egress proxy it names
PROXIED = '${TENTHLEGION_EGRESS_PROXY:+--proxy-server=$TENTHLEGION_EGRESS_PROXY}'     # loopback stays direct (Chrome's default)


def _wrapper(path, real, before="", proxied=False):
    """PATH: a script that starts REAL when a headless flag is among its arguments, else refuses."""
    path.parent.mkdir(parents=True, exist_ok=True)
    more = f" {PROXIED}" if proxied else ""
    path.write_text('#!/bin/bash\nfor a in "$@"; do\n  case "$a" in --headless|--headless=*|-headless)\n'
                    f'    {before}exec {shlex.quote(str(real))} "$@"{more} ;;\n  esac\ndone\n'
                    f'echo {shlex.quote(REFUSAL)} >&2\nexit 1\n')
    path.chmod(0o755)


def _shell(src, dst):
    """The headless shell (no windows) as links, its program a script adding the fence's proxy flags."""
    progs = [p for p in src.glob("*/chrome-headless-shell") if p.is_file()]
    _links(src, dst, {p.parent.name for p in progs})
    for p in progs:
        _links(p.parent, dst / p.parent.name, {p.name})
        w = dst / p.parent.name / p.name
        w.write_text(f'#!/bin/bash\nexec {shlex.quote(str(p))} "$@" {PROXIED}\n')
        w.chmod(0o755)


def _links(src, dst, skip=()):
    dst.mkdir(parents=True, exist_ok=True)
    for p in src.iterdir():
        if p.name not in skip:
            (dst / p.name).symlink_to(p)


def _stand_in(src, dst, cloak):
    """A folder that looks like the browser SRC to Playwright."""
    if src.name.startswith("webkit"):
        _links(src, dst, ("pw_run.sh",))
        app = src / "Playwright.app/Contents/MacOS/Playwright"
        if not app.exists():
            return _wrapper(dst / "pw_run.sh", src / "pw_run.sh")
        lib = shlex.quote(str(src))
        return _wrapper(dst / "pw_run.sh", app, f"export DYLD_FRAMEWORK_PATH={lib} DYLD_LIBRARY_PATH={lib} "
                                                f"DYLD_INSERT_LIBRARIES={shlex.quote(str(cloak))}\n    ")
    programs = [p for p in src.glob("*/*.app/Contents/MacOS/*") if p.is_file()]
    _links(src, dst, {p.relative_to(src).parts[0] for p in programs})
    for p in programs:
        _wrapper(dst / p.relative_to(src), p, proxied=src.name.startswith("chromium"))


def _compile(out):
    """The cloak as a library; raises when it cannot be built, so WebKit never runs without it."""
    subprocess.run(["clang", "-dynamiclib", "-fobjc-arc", "-framework", "AppKit", "-o", str(out), str(CLOAK)],
                   check=True, capture_output=True, timeout=120)


def build(real, out) -> Path:
    """OUT as the stand-ins for the browsers in REAL, made anew only when either side changed."""
    for p in out.iterdir() if out.is_dir() else []:      # `playwright install` put a new browser here: it belongs to the cache
        if p.is_dir() and not p.is_symlink() and not (real / p.name).exists():
            shutil.move(str(p), str(real / p.name))
    names = sorted(p.name for p in real.iterdir())
    want = {"real": str(real), "names": names, "by": [CLOAK.read_text(), Path(__file__).read_text()]}
    try:
        if json.loads((out / MARK).read_text()) == want:
            return out
    except (OSError, ValueError):
        pass
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=out.name + ".", dir=out.parent))
    try:
        cloak = out / "cloak.dylib"
        mac = sys.platform == "darwin"
        if mac and any(n.startswith("webkit") for n in names):
            _compile(tmp / cloak.name)
        for n in names:
            if n.startswith("chromium_headless_shell") and (real / n).is_dir():
                _shell(real / n, tmp / n)
            elif n.startswith(WINDOWLESS) or not (real / n).is_dir() or n == "b":
                (tmp / n).symlink_to(real / n)
            else:
                _stand_in(real / n, tmp / n, cloak)
        (tmp / MARK).write_text(json.dumps(want))
        if out.exists():
            os.rename(out, tmp / ".old")
        try:
            os.rename(tmp, out)
        except OSError:                          # another process put its own there first: the same content
            shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(out / ".old", ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return out


def offscreen(env) -> dict:
    """What to add to ENV so that no Playwright browser started in it shows a window."""
    real = real_cache(env)
    if not real.is_dir():
        return {}
    try:
        return {VAR: str(build(real, folder())), REAL: str(real)}
    except (OSError, subprocess.SubprocessError) as e:
        print(f"tenthlegion screen: no stand-in browsers, WebKit stays unavailable: {e!r}", file=sys.stderr)
        return {VAR: str(folder()), REAL: str(real)}
