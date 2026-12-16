#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only window screenshot of one native app, also with the Mac's lid closed, without bringing it to the front.

 wincap.py <App> [--view NAME] [--find TEXT] [--ocr] [--quit | --keep] [--out PATH] [--json]

Captures the app's largest on-screen window through ScreenCaptureKit (single window, so it works while the app sits
behind others and while the lid is closed with the internal display kept awake), checks the frame is not blank, and
falls back to `screencapture -x -o -l <window id>`. The png lands in tenthlegion/state/media/<record date>/<app>-<HHMMSS>.png.
An app that is not running is launched with `open -g` (never activated) and quit again afterwards unless --keep.
 --view NAME choose a page through the app's View menu (AX menu press; e.g. Find My: People / Devices / Items),
 since pressing Find My's segmented control by AX moves its highlight but not the page
 --find TEXT select the list row starting with TEXT (e.g. "Left Bud") and print the app's text lines mentioning it
 (Find My then reads "Left Bud, Open Details, ..., <street>, <city>, 3 hours ago")
 --ocr also print the text read from the screenshot (on-device Vision, tenthlegion/tools/ocr.swift)
It never presses anything but a View-menu item and a list row (no Play Sound, no Remove), never touches his phone.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402 record clock (config record_timezone)

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "tenthlegion" / "tools" / "wincap.swift"
BIN = jvhome.own_state("bin", "wincap")
MEDIA = jvhome.own_state("media")
STORE = localtz.STORE      # record clock of tenthlegion/state (localtz.STORE)
ALIASES = {"findmy": "Find My", **{a: "Find My" for a in i18n.pattern("patterns.wincap.findmy").split("|")}}
BUNDLES = {"Find My": "com.apple.findmy"}     # display name differs from the bundle file name (FindMy.app)
BLANK = 0.02                            # brightness spread below this = black / single-colour frame


def helper() -> Path:
    if not (BIN.is_file() and BIN.stat().st_mtime >= SRC.stat().st_mtime):
        BIN.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", str(SRC), "-o", str(BIN)], check=True, capture_output=True, timeout=300)
    return BIN


def call(*args, timeout=60) -> dict:
    out = subprocess.run([str(helper()), *map(str, args)], capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (out.stderr or out.stdout or "no output").strip()[:200]}


def app_name(name: str) -> str:
    return ALIASES.get(name.replace(" ", "").lower(), name)


def ensure_running(app: str) -> bool:
    """True when this call launched it. `open -g` starts it without taking the front; wait for its first window."""
    if "error" not in call("list", app):
        return False
    how = ["-b", BUNDLES[app]] if app in BUNDLES else ["-a", app]
    subprocess.run(["open", "-g", *how], capture_output=True, timeout=30)
    for _ in range(30):
        info = call("list", app)
        if any(w.get("onscreen") for w in info.get("windows", [])):
            time.sleep(1.5)     # let the first page render
            return True
        time.sleep(0.5)
    raise SystemExit(f"wincap: {app} did not open a window")


def out_path(app: str, given: str | None) -> Path:
    if given:     # the chat guard lets this tool through on the promise that it writes only tenthlegion/state/
        path = Path(given).expanduser().resolve()
        if not path.is_relative_to(jvhome.own_state()):
            raise SystemExit(f"wincap: --out must lie under {jvhome.own_state()}")
        return path
    now = datetime.now(STORE)
    slug = re.sub(r"[^\w-]+", "", app.replace(" ", "")) or "app"
    return MEDIA / now.strftime("%Y-%m-%d") / f"{slug}-{now.strftime('%H%M%S')}.png"


def shoot(app: str, out: Path) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    res = call("shot", app, out)
    if "error" not in res and res.get("spread", 1) >= BLANK:
        return res
    first = res
    wins = [w for w in call("list", app).get("windows", []) if w.get("onscreen")]
    if wins:
        wid = max(wins, key=lambda w: w["w"] * w["h"])["id"]
        rc = subprocess.run(["screencapture", "-x", "-o", "-l", str(wid), str(out)], capture_output=True, text=True,
                            timeout=30)
        if rc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return {"path": str(out), "window": wid, "method": "screencapture -l", "first_try": first}
        first["fallback"] = (rc.stderr or "screencapture failed").strip()[:200]
    return first


def ocr_lines(path: str) -> list[str]:
    sys.path.insert(0, str(ROOT / "tenthlegion" / "dispatch"))
    import donecheck
    return [ln["t"] for ln in donecheck.ocr(path).get("lines", [])]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Screenshot one app window (lid closed too), never taking the front.")
    ap.add_argument("app")
    ap.add_argument("--view")
    ap.add_argument("--find")
    ap.add_argument("--ocr", action="store_true")
    ap.add_argument("--quit", action="store_true", help="quit the app afterwards even if it was already running")
    ap.add_argument("--keep", action="store_true", help="leave an app this call launched running")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    app = app_name(a.app)
    out = out_path(app, a.out)
    launched = ensure_running(app)
    report: dict = {"app": app, "launched": launched}
    try:
        if a.view:
            report["view"] = call("menu", app, "View", a.view)
            time.sleep(1.5)
        if a.find:
            report["select"] = call("select", app, a.find)
            time.sleep(1.5)
            items = call("text", app).get("items", [])
            report["found"] = [i["text"].replace("\xa0", " ") for i in items if a.find.lower() in i["text"].lower()]
        shot = shoot(app, out)
        report["shot"] = shot
        if a.ocr and shot.get("path"):
            report["ocr"] = ocr_lines(shot["path"])
    finally:
        if a.quit or (launched and not a.keep):
            report["quit"] = call("quit", app).get("quit")
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        s = report["shot"]
        print(f"screenshot: {s['path']} ({s.get('method')}, window {s.get('window')})" if s.get("path")
              else f"screenshot failed: {s.get('error')} {s.get('fallback', '')}".strip())
        for line in report.get("found", []):
            print(f"found: {line}")
        if a.find and not report.get("found"):
            print(f"found: nothing mentioning {a.find!r} ({report.get('select', {}).get('error', 'row not listed')})")
        for line in report.get("ocr", []):
            print(f"ocr: {line}")
        if "quit" in report:
            print(f"quit {app}: {report['quit']}")
    return 0 if report["shot"].get("path") else 1


if __name__ == "__main__":
    sys.exit(main())
