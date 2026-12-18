#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Timeline prefill helper.

the user sometimes writes tomorrow's (or the whole week's) tasks into the Timeline
note by hand, as plain checklist items ("empty circle"), e.g.

 <div>Sunday (M/D)</div>
 <ul>
 <li>pay the water bill<br></li>
 <li>solve three problems<br></li>
 </ul>

Those lines carry no start/end time. When such a task actually starts, the
prefilled line must be turned into a normal Timeline entry in place instead of
appending a brand new one:

 <div>* <b>15:08-</b> - solve three problems</div>

Since the v2 table format this is a thin wrapper over tl_line.py (the document model);
`normalize` re-renders any body (v1 lines, flattened checklists) into the canonical table form.
Semantic matching between what the user typed and the prefilled wording is done by Tenth Legion, not here.

Hard platform limit:
Notes flattens every checklist into plain bullets on any `set body`, and
`<li>…<br></li>` renders with a blank line between items. So the to-dos are
normalized once into `<div>○ task name</div>` — same empty-circle look, no blank
lines, stable across every later write. Wording and order are never changed.

Placement rule (v2; grammar in tl_line.py): rows are chronological by planned slot /
actual start, slot-less ○ rows at the bottom. The v1 picture below is kept for history —

 <div>Sunday (M/D)</div>
 <div>* <b>10:28-10:57</b> - pay the water bill</div> <- done, on top
 <div>* <b>15:08-</b> - solve three problems</div> <- the one just started
 <ul>
 <li>first draft of the poster<br></li> <- untouched, still below
 <li>solve two problems<br></li>
 </ul>

Never below a to-do, never with a blank line inserted, and the remaining
<li> lines are never rewritten.

Usage
-----
 # 1. list prefilled (untimed) items of one day
 python3 prefill_match.py list BODY_FILE "<day heading>"

 # 2. convert one prefilled item into a half-open timed entry
 python3 prefill_match.py convert BODY_FILE "<day heading>" "<task>" 15:08 \
 [--name "<task name>"] > new_body.html

 # 3. add a brand new entry (no prefill matched) at the same right place
 python3 prefill_match.py newentry BODY_FILE "<day heading>" "<ad-hoc task>" 15:08 > new_body.html

`convert` and `newentry` print the FULL new body to stdout. Never write back a
partial body. Exits non-zero (with a message on stderr) if the item is not found
or matches more than one line — in that case ask the user instead of guessing.
"""

import argparse
import html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tl_line  # noqa: E402 row grammar v2; convert/newentry delegate to tl_line.start
from core import i18n, owner  # noqa: E402 on sys.path via tl_line

DAY_RE = re.compile(r"^<div>(?:" + tl_line.every("patterns.timeline.line.weekday") + r")\s*\(\d{1,2}/\d{1,2}\)")
TIMED_RE = re.compile(r"<b>\d{2}:\d{2}-")
LI_RE = re.compile(r"^\s*<li>(.*?)</li>\s*$")
# timeless bullet form, as used by the next-day tasks note: "<div>• — task name</div>"
BULLET_RE = re.compile(r"^\s*<div>•\s*—\s*(.*?)</div>\s*$")
# normalized to-do form: "<div>○ task name</div>"
CIRCLE_RE = re.compile(r"^\s*<div>○\s*(.*?)</div>\s*$")
UL_BLOCK_RE = re.compile(r"[ \t]*<ul[^>]*>(.*?)</ul>[ \t]*", re.S)
LI_IN_BLOCK_RE = re.compile(r"<li>(.*?)</li>", re.S)

CIRCLE = "○"
# seeded by next_week.py; never matchable, and dropped on the day's first real write
PLACEHOLDERS = {i18n.t("server.timeline.line.placeholder", code=c) for c in i18n.LANGS}


def strip_tags(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def normalize(text):
    """Flatten hand-written checklist blocks into round-trip-safe todo lines.

 Apple Notes' AppleScript bridge can only `set body` wholesale, and it
 ALWAYS drops the checklist markup on the way in (verified 2026-08-23:
 class="checklist", class="Apple-checklist" and <input type="checkbox">
 all come back as plain bullets), while `<li>…<br></li>` renders with a
 blank line between every item. So a checklist cannot survive any write —
 that is a platform limit, not something this script chose.

 The closest stable form is `<div>o task name</div>`: same empty-circle look,
 no blank lines, and it is never rewritten again. Only untimed blocks are
 touched; a <ul> holding timed entries is left exactly as it is.
 """

    def repl(m):
        items = LI_IN_BLOCK_RE.findall(m.group(1))
        if not items or any(TIMED_RE.search(it) for it in items):
            return m.group(0)
        return "\n".join(f"<div>{CIRCLE} {strip_tags(it)}</div>" for it in items)

    return UL_BLOCK_RE.sub(repl, text)


def load(path, normalized=True):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    return (normalize(text) if normalized else text).split("\n")


def find_day(lines, day):
    """Return (start, end) line indices of the day's section, end exclusive."""
    key = day.strip()
    start = None
    for i, line in enumerate(lines):
        if DAY_RE.match(line) and strip_tags(line) == key:
            start = i
            break
    if start is None:
        sys.exit(f"day header not found: {key!r}")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if DAY_RE.match(lines[i]):
            end = i
            break
    return start, end


def prefill_items(lines, start, end):
    """[(line_index, text)] for untimed, hand-written entries of the section."""
    out = []
    for i in range(start + 1, end):
        line = lines[i]
        if TIMED_RE.search(line):
            continue
        r = tl_line.parse(line)
        if r is not None:
            text = r.name if r.status == "todo" else ""
        else:
            m = LI_RE.match(line) or BULLET_RE.match(line)
            text = strip_tags(m.group(1)) if m else ""
        if text and text not in PLACEHOLDERS:
            out.append((i, text))
    return out


def drop_placeholder(lines, start, end):
    """Remove the seeded sample todo from a day. Returns the new section end.

 Called before every real write into a day: once anything real lands there,
 the placeholder has done its job. Days the user already filled in himself no
 longer carry it, so this is a no-op for them.
 """
    for i in range(end - 1, start, -1):
        r = tl_line.parse(lines[i])
        if r and r.name in PLACEHOLDERS:
            del lines[i]
            end -= 1
    return end


def is_ul_open(line):
    return re.match(r"^\s*<ul[^>]*>\s*$", line) is not None


def is_ul_close(line):
    return re.match(r"^\s*</ul>\s*$", line) is not None


def insert_pos(lines, start, end):
    """Where a new timed entry goes: last line of the timed block, +1.

 The timed block sits directly under the day header and above every
 remaining to-dos, so the insert point is whichever comes first:
 the first remaining todo line (or the <ul> that opens it), else just
 after the last timed entry, else right under the day header.
 """
    items = prefill_items(lines, start, end)
    if items:
        first = items[0][0]
        if first > start + 1 and is_ul_open(lines[first - 1]):
            first -= 1
        return first
    pos = start + 1
    for i in range(start + 1, end):
        if TIMED_RE.search(lines[i]):
            pos = i + 1
    return pos


def entry_html(start_time, name, slot=None):
    return tl_line.render(tl_line.Row("running", slot, [(start_time, None)], name))


def cmd_list(args):
    day = tl_line.find_day(tl_line.load(args.body), args.day)
    items = [r.name for r in day.rows if r.status == "todo" and r.name not in PLACEHOLDERS]
    if not items:
        print("(no prefilled items)")
    for idx, text in enumerate(items):
        print(f"{idx}\t{text}")


def cmd_convert(args):
    doc = tl_line.load(args.body); day = tl_line.find_day(doc, args.day)
    hits = tl_line.find_rows(day, args.text.strip(), {"todo"})
    if not hits:
        sys.exit(f"no prefilled item matching {args.text!r} in {args.day}")
    if len(hits) > 1:
        sys.exit(f"ambiguous: {args.text!r} matches {len(hits)} items — ask {owner.ref()}")
    r = hits[0]
    r.status, r.segs = "running", [(args.start, None)]
    if args.name:
        r.name = args.name
    day.rows.remove(r); tl_line.insert_row(day, r)
    sys.stdout.write(tl_line.render_body(doc))


def cmd_normalize(args):
    sys.stdout.write(tl_line.render_body(tl_line.load(args.body)))


def cmd_newentry(args):
    doc = tl_line.load(args.body); day = tl_line.find_day(doc, args.day)
    tl_line.insert_row(day, tl_line.Row("running", None, [(args.start, None)], args.name))
    sys.stdout.write(tl_line.render_body(doc))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("list", help="list prefilled items of a day")
    pl.add_argument("body")
    pl.add_argument("day")
    pl.set_defaults(func=cmd_list)

    pc = sub.add_parser("convert", help="turn a prefilled item into a running row")
    pc.add_argument("body")
    pc.add_argument("day")
    pc.add_argument("text")
    pc.add_argument("start", help="HH:MM on the record clock")
    pc.add_argument("--name", help="override the row text (defaults to the prefilled wording)")
    pc.set_defaults(func=cmd_convert)

    pn = sub.add_parser("newentry", help="insert a brand new running row at its chronological place")
    pn.add_argument("body")
    pn.add_argument("day")
    pn.add_argument("name")
    pn.add_argument("start", help="HH:MM on the record clock")
    pn.set_defaults(func=cmd_newentry)

    pz = sub.add_parser("normalize", help="re-render a note in the canonical table form (v1 lines, flattened checklists)")
    pz.add_argument("body")
    pz.set_defaults(func=cmd_normalize)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
