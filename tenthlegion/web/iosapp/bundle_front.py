#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Copies the page's own files into the iPhone app bundle (build.sh stage), so a public build never runs code fetched from a Mac.

 bundle_front.py STATIC OUT the legal pages only (every build: readable before pairing)
 bundle_front.py STATIC OUT --public the whole front end: both page templates, every /static/ file they reach, ui strings

Starts from the two pages and follows every /static/ path they and their files name, so a new script tag needs no list here.
Prompts, server strings and the service worker never go in. OWNER_CONFIG (a config.local.json): its owner name, which source
comments quote, is replaced by "the owner" in the copies.
"""
import html
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2]))
from core import home  # noqa: E402

PAGES = ["index.html", "onboard.html"]                  # served at / and /setup/all
LANGS = ["en", "zh-CN"]
TEXT = {".html", ".js", ".css", ".json", ".svg", ".webmanifest"}
REF = re.compile(r"/static/([\w./-]+\.\w+)")


def reach(static: Path) -> list:
    """Every file (relative to STATIC) the pages need."""
    todo = PAGES + [f"i18n/{code}/ui.json" for code in LANGS]
    todo += [str(f.relative_to(static)) for f in sorted((static / "legal").iterdir()) if f.is_file()]
    seen = []
    while todo:
        rel = todo.pop()
        f = static / rel
        if rel in seen or not f.is_file():
            continue
        seen.append(rel)
        if f.suffix in TEXT:
            todo += REF.findall(f.read_text(encoding="utf-8"))
    return sorted(seen)


def owner_name() -> str:
    try:
        return str((json.loads(Path(os.environ["OWNER_CONFIG"]).read_text(encoding="utf-8")).get("owner") or {}).get("name") or "").strip()
    except (KeyError, OSError, ValueError):
        return ""


def copy(static: Path, out: Path, public: bool) -> list:
    files = reach(static) if public else [f"legal/{f.name}" for f in sorted((static / "legal").iterdir()) if f.is_file()]
    name = owner_name()
    word = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)") if len(name) > 2 else None
    shutil.rmtree(out, ignore_errors=True)
    offline = out.parent / "offline.html"            # staged by build.sh in every build
    if public and word and offline.is_file():
        offline.write_text(word.sub("the owner", offline.read_text(encoding="utf-8")), encoding="utf-8")
    for rel in files:
        src, dst = static / rel, out / "static" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if word and src.suffix in TEXT:
            dst.write_text(word.sub("the owner", src.read_text(encoding="utf-8")), encoding="utf-8")
        else:
            shutil.copyfile(src, dst)
    page = out / "static/index.html"
    if page.is_file():                               # the app has no LICENSE to read from later
        page.write_text(page.read_text(encoding="utf-8").replace("{{copyright}}", html.escape(home.copyright_line())), encoding="utf-8")
    return files


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    done = copy(Path(sys.argv[1]), Path(sys.argv[2]), "--public" in sys.argv[3:])
    print(f"front: {len(done)} files", file=sys.stderr)
