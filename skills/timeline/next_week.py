#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generate next week's Timeline note skeleton.

One note per week, seven day sections, each seeded with a single placeholder
todo row so the user can type straight into any day. The placeholder is removed
automatically the first time Timeline writes a real entry into that day
(see prefill_match.py) — or he can just overwrite / delete it himself.

Usage
-----
 # body (what goes into `set body of theNote`)
 python3 next_week.py --week 13 --start 2026-08-24

 # just the note name
 python3 next_week.py --week 13 --start 2026-08-24 --print name

 # seed a day with real todo rows instead of the placeholder (repeatable)
 python3 next_week.py --week 13 --start 2026-08-24 \
 --todo "<weekday>:<task>" --todo "<weekday>:<another task>"

`--start` must be the Monday of the target week (record-zone calendar).
"""

import argparse
from collections import OrderedDict
from datetime import date, timedelta
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import i18n  # noqa: E402 the week note's words in the interface language

WEEKDAYS = list(i18n.t("server.timeline.week.weekdays").split("\n"))
PLACEHOLDER_TEXT = i18n.t("server.timeline.line.placeholder")
PLACEHOLDER = f"<div>○ {PLACEHOLDER_TEXT}</div>"


def build(prefix, week, start, todos):
    end = start + timedelta(days=6)
    title = i18n.t("server.timeline.week.title", prefix=prefix, week=week, isoformat=start.isoformat(), isoformat2=end.isoformat())

    lines = [f"<div><b>{title}</b></div>", "<div><br></div>"]  # one blank line after the title, same as the week note template
    for i, label in enumerate(WEEKDAYS):
        day = start + timedelta(days=i)
        if i:  # no blank line before Monday; from Tuesday on one separating blank line before each day header
            lines.append("<div><br></div>")
        lines.append(f"<div>{label} ({day.month}/{day.day})</div>")
        items = todos.get(label)
        if items:
            lines.extend(f"<div>○ {t}</div>" for t in items)
        else:
            lines.append(PLACEHOLDER)
    return title, "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--week", type=int, required=True, help="week number, e.g. 13")
    p.add_argument("--start", required=True, help="Monday of the target week, YYYY-MM-DD")
    p.add_argument("--prefix", default=i18n.t("server.timeline.week.default_prefix"), help="note name prefix")
    p.add_argument("--todo", action="append", default=[], metavar=i18n.t("server.timeline.week.todo_metavar"),
                   help=i18n.t("server.timeline.week.todo_help"))
    p.add_argument("--print", dest="what", choices=["body", "name"], default="body")
    args = p.parse_args()

    start = date.fromisoformat(args.start)
    if start.weekday() != 0:
        raise SystemExit(f"--start must be a Monday, got {start} ({WEEKDAYS[start.weekday()]})")

    todos = OrderedDict()
    for raw in args.todo:
        label, _, text = raw.partition(":")
        label, text = label.strip(), text.strip()
        if label not in WEEKDAYS or not text:
            raise SystemExit(i18n.t("server.timeline.week.bad_todo", raw=raw))
        todos.setdefault(label, []).append(text)

    title, body = build(args.prefix, args.week, start, todos)
    print(title if args.what == "name" else body)


if __name__ == "__main__":
    main()
