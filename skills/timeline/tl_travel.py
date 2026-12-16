#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Travel windows: while the user is away on a trip, timeline-plan plans no ○ rows and carries none forward.

the user away on a trip, saying many things cannot be done there and nothing should be planned in the timeline -
timeline-plan had planned a reading task into a travel day.

Config: `travel` in tenthlegion/config.local.json, a list of {"from": "YYYY-MM-DD", "back": "YYYY-MM-DD", "where": "..."}.
Days from `from` to the day before `back` are inside the window; `back` (the day he flies home) is planned as usual.
Inside a window only travel rows (flights, itinerary, hotel, tour: TRAVEL_RE on the row's stem) may be written.

 tl_travel.py show windows in force (and the config file read)
 tl_travel.py set FROM BACK [--where <place>] add a window, or replace the one with the same FROM
 tl_travel.py clear [FROM] drop one window (or all)
 tl_travel.py check "<day header>" [TEXT] exit 3 = the day is in a window and TEXT is not a travel row

Callers: timeline-plan's tl_plan.py (`add` / `move` refuse, `carry` skips, `stale` lists TRAVEL, `days` / `load` mark
the day) and tl_ledger.py `validate` (commit / push refuse). Config path: TL_TRAVEL_FROM (tests) else the file above;
unreadable -> no window (fail open). A day header "<weekday> (M/D)" has no year: it is read as the date nearest to
TL_TRAVEL_REF (tests, YYYY-MM-DD) else today on his clock (tenthlegion/core/localtz.py).
The same windows also gate job events outside the Timeline (reminders, questions to him): tenthlegion/dispatch/tripjob.py.
"""
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 travel words in every pack, the label in the interface language

WS = Path(os.environ.get("TENTHLEGION_WORKSPACE", Path(__file__).resolve().parents[2]))
CONFIG = jvhome.own_config() if jvhome.root() else WS / "tenthlegion" / "config.local.json"
TRAVEL_RE = re.compile(i18n.pattern("patterns.timeline.travel.rx"))


def _path():
    return Path(os.environ.get("TL_TRAVEL_FROM") or CONFIG)


def load():
    """[{from: date, back: date, where: str}] from the config; bad entries are skipped with a warning."""
    path = _path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get("travel") or []
    except (OSError, ValueError) as e:
        print(f"tl_travel: cannot read {path} ({e}); no travel window applied", file=sys.stderr)
        return []
    out = []
    for w in raw:
        try:
            a, b = date.fromisoformat(w["from"]), date.fromisoformat(w["back"])
        except (KeyError, TypeError, ValueError):
            print(f"tl_travel: skipping bad travel entry {w!r}", file=sys.stderr)
            continue
        if b > a:
            out.append({"from": a, "back": b, "where": str(w.get("where") or "")})
    return out


def _ref():
    env = os.environ.get("TL_TRAVEL_REF")
    if env:
        return date.fromisoformat(env)
    try:
        sys.path.insert(0, str(WS / "tenthlegion" / "core"))
        import localtz
        return localtz.now().date()
    except Exception:
        return date.today()


def day_date(header, ref=None):
    """'<weekday> (M/D)' -> the date with that month/day nearest to REF; None when the header carries no M/D."""
    m = re.search(r"\((\d{1,2})/(\d{1,2})\)", header or "")
    if not m:
        return None
    ref = ref or _ref()
    cands = []
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cands.append(date(y, int(m.group(1)), int(m.group(2))))
        except ValueError:
            pass
    return min(cands, key=lambda d: abs((d - ref).days)) if cands else None


def window(header, wins, ref=None):
    """The window the day HEADER falls in (from <= day < back), else None."""
    d = wins and day_date(header, ref)
    return next((w for w in wins if w["from"] <= d < w["back"]), None) if d else None


def stem(text):
    prev = None
    while prev != text:
        prev, text = text, re.sub('[\uff08(][^\uff08\uff09()]*[\uff09)]', "", text)
    return text.strip()


def is_travel(text):
    """A trip row that really happens (flight, itinerary, hotel, tour), judged on the stem, not bracket notes."""
    return bool(TRAVEL_RE.search(stem(text)))


def blocked(header, text, wins, ref=None):
    """The window that forbids planning ○ TEXT on day HEADER, else None."""
    w = window(header, wins, ref)
    return w if w and not is_travel(text) else None


def label(w):
    last = w["back"] - timedelta(days=1)
    where = i18n.t("server.timeline.travel.where", where=w['where']) if w["where"] else ""
    return (i18n.t("server.timeline.travel.label", month=w['from'].month, day=w['from'].day, month2=last.month, day2=last.day, where=where, month3=w['back'].month, day3=w['back'].day))


def _write(entries):
    path = _path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["travel"] = entries
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _raw():
    return json.loads(_path().read_text(encoding="utf-8")).get("travel") or []


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Travel windows for timeline-plan.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    p = sub.add_parser("set"); p.add_argument("start"); p.add_argument("back"); p.add_argument("--where", default="")
    p = sub.add_parser("clear"); p.add_argument("start", nargs="?")
    p = sub.add_parser("check"); p.add_argument("day"); p.add_argument("text", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        wins = load()
        print(f"config: {_path()}")
        for w in wins:
            print(f"{w['from']} -> {w['back']} (back) | {label(w)}")
        if not wins:
            print("no travel window")
        return 0
    if a.cmd == "set":
        if date.fromisoformat(a.back) <= date.fromisoformat(a.start):
            sys.exit("back must be after start")
        keep = [w for w in _raw() if w.get("from") != a.start]
        _write(keep + [{"from": a.start, "back": a.back, "where": a.where}])
        return main(["show"])
    if a.cmd == "clear":
        _write([w for w in _raw() if a.start and w.get("from") != a.start])
        return main(["show"])
    wins = load()
    w = window(a.day, wins)
    text = " ".join(a.text)
    if w and (not text or not is_travel(text)):
        print(f"TRAVEL {label(w)}")
        return 3
    print("in window, travel row allowed" if w else "not in a travel window")
    return 0


if __name__ == "__main__":
    sys.exit(main())
