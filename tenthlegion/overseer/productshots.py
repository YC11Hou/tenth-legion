# SPDX-License-Identifier: MIT
"""What our own product really looks like, for a look at pictures that show it (looks.py).

Two looks had called a drawn imitation "like software in real use", with nothing real beside it. The pictures come from the one manifest of
interface pictures (dev/public/showcase.json), only ever from the newest set kept there; a page whose code changed and was
not shot again within showcase.LATE_H is out of date and left out. A copy without dev/public has none: current is [].
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGES = ("job", "chat", "tour")     # the agent's terminal, the chat with its panel, then every screen on one sheet
SLICES = 4                          # the tall sheet is read in this many pieces, else its screens are stamps
NAMES = ("Tenth Legion",)


def showcase():
    spec = importlib.util.spec_from_file_location("looks_showcase", ROOT / "dev/public/showcase.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def names() -> list:
    """What the product is called in a job's words."""
    try:
        p = json.loads((ROOT / "dev/public/product.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        p = {}
    return [*NAMES, *[p[k] for k in ("name", "type", "repo") if p.get(k)]]


def named(text) -> bool:
    return bool(re.search("|".join(map(re.escape, names())), text or "", re.I))


def current(now=None) -> list:
    """[{id, file, shows, at}] of PAGES that are up to date."""
    if not (ROOT / "dev/public/showcase.json").is_file():
        return []
    s, now, out = showcase(), now or time.time(), []
    state, old = s.load_state().get("entries", {}), set(s.stale())
    by = {e["id"]: e for e in s.entries()}
    for i in PAGES:
        at = state.get(i, {}).get("at") or 0
        f = s.kept(by[i]["outputs"][0]) if i in by else None
        if f and f.is_file() and at and not (i in old and now - at > s.LATE_H * 3600):
            out.append({"id": i, "file": f, "shows": by[i]["shows"], "at": at})
    return out


def pieces(shot, folder, ffmpeg, size) -> list:
    """SHOT as the pictures the model opens, the tall sheet in SLICES with a little overlap. Cut once, kept in FOLDER until
 a newer shot replaces it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    w, h = size(shot["file"])
    n = SLICES if h > 2 * w else 1
    made = [folder / f"{shot['id']}-{shot['file'].stat().st_mtime_ns}-{i + 1}.jpg" for i in range(n)]
    for i, dst in enumerate(made):
        if dst.is_file():
            continue
        ch, tmp = min(h, h // n + (80 if n > 1 else 0)), dst.with_suffix(".tmp.jpg")
        subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-i", str(shot["file"]), "-vf", f"crop={w}:{ch}:0:{min(h - ch, i * (h // n))},scale=1560:-2",
                        "-q:v", "3", "-frames:v", "1", str(tmp)], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=300)
        tmp.replace(dst)
    for old in folder.glob(f"{shot['id']}-*.jpg"):
        if old not in made:
            old.unlink()
    return [str(p) for p in made]
