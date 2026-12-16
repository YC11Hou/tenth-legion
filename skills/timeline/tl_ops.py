#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Timeline housekeeping duties driven by the Tenth Legion heartbeat.

 tl_ops.py check # exit 0 + duty list when something is pending, exit 3 when nothing
 tl_ops.py section NOTE_ID "<day header>" # plaintext of one day section (input for writing its summary)
 tl_ops.py write-summary NOTE_ID "<day header>" "<summary line> A, B, C (3)" # insert as the day's last line (+ auto review line), verify readback
 tl_ops.py write-review NOTE_ID "<day header>" ["dictation"] # rewrite the one review line: idle gaps + overrun parts + dictation
 tl_ops.py create-week # create the missing week note (this week, or next week on Sunday night)
 tl_ops.py do start name="Write the report" [time=09:30] [date=2026-12-16] # one action now: start done pause add move drop log...
 tl_ops.py day [2026-12-16] | week [2026-12-16] # the rows of a day or of its week
 tl_ops.py template # what the user wants recorded, categories, summary, working hours
 tl_ops.py rezone YYYY-MM-DD Asia/Tokyo Europe/London # one day's times onto a new zone (same instants; tz set does it)

Duties decided by `check`:
 * summary-yesterday 04:00-09:59 daily: yesterday has timed entries but no summary line.
 * sunday-close Sunday 23:xx (last heartbeat before 23:30): today's summary line missing, and/or next week's note missing.
 * week-note-missing any time from 04:00: no note covers today (Sunday close was missed) -> create it.
The summary text itself is written by the agent following the summary rules in SKILL.md; this script only decides, extracts and inserts.
The review line is generated in tl_service (tl_line.review_text: idle time against the original plan + on-time flags) plus optional dictation, never by the agent.
Duties, summary/review writes and week creation live in tl_service.py (shared with the web page); this file is the CLI.
"""
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tl_service  # noqa: E402 every action and view; this file only parses argv and prints
import note_write  # noqa: E402 on sys.path via tl_service
from core import i18n, timeline_conf  # noqa: E402 on sys.path via tl_service
from tl_service import ActionError, TZ  # noqa: E402,F401


def cmd_check():
    now = tl_service.tl_line.rec_now()
    if now.hour < 4:
        print(f"SKIP: before 04:00 {tl_service.tl_line.localtz.abbr(now)}"); sys.exit(3)
    duties = tl_service.duties(now)
    if not duties:
        print(f"SKIP: nothing pending at {now:%a %H:%M} {tl_service.tl_line.localtz.abbr(now)}"); sys.exit(3)
    print("\n".join(duties))
    if any(d.startswith("NEED summary") for d in duties) and timeline_conf.habits():
        print("\n".join("TEMPLATE " + line for line in timeline_conf.habits()))


def cmd_write_summary(nid: str, day: str, text: str):
    if not text.startswith(i18n.t("server.timeline.summary_mark")): sys.exit(i18n.t("server.timeline.ops.summary_must"))
    try:
        review = tl_service.write_summary(nid, day, text)
    except note_write.Stale as err:
        sys.exit(f"WRITE FAILED, note unchanged: {err}")
    print(f"written: {day} {text}" + (f"\nwritten: {day} {review}" if review else i18n.t("server.timeline.ops.no_review")))


def cmd_write_review(nid: str, day: str, dictation):
    try:
        review = tl_service.write_review(nid, day, dictation)
    except note_write.Stale as err:
        sys.exit(f"WRITE FAILED, note unchanged: {err}")
    print(f"written: {day} {review}" if review else i18n.t("server.timeline.ops.no_review_day", day=day))


def cmd_do(action, pairs):
    """One action on a day of the log; without a time, start / done / pause mean now."""
    args = dict(p.partition("=")[::2] for p in pairs)
    day = date.fromisoformat(args.pop("date", "") or tl_service.tl_line.rec_now().date().isoformat())
    if action in ("start", "done", "pause"):
        args.setdefault("time", tl_service.tl_line.rec_now().strftime("%H:%M"))
    try:
        lines = tl_service.perform(action, day, args)
    except KeyError as err:
        sys.exit(f"{action} needs {err.args[0]}=...")
    print("\n".join(lines) or "ok")


def cmd_view(days, week):
    now = tl_service.tl_line.rec_now()
    day = date.fromisoformat(days[0]) if days else now.date()
    view = tl_service.week_view(day, now)
    if week:
        print(view["note"]["name"])
    for d in view["days"]:
        if week or d["date"] == day.isoformat():
            print("\n".join([d["header"]] + [f"  {r['glyph']} [{r['slot'] or '-'}] "
                  + (", ".join(f"{x}-{y or ''}" for x, y in r["segs"]) or (f"-{r['done_at']}" if r["done_at"] else "-")) + f" {r['name']}"
                  for r in d["rows"]] + [f"  {mark}{d[k]}" for k, mark in (("summary", tl_service.SUMMARY), ("review", tl_service.REVIEW)) if d[k]]))


def main():
    a = sys.argv[1:]
    if not a: sys.exit(__doc__)
    try:
        if a[0] == "check": cmd_check()
        elif a[0] == "section" and len(a) == 3: print(tl_service.section_text(a[1], a[2]))
        elif a[0] == "write-summary" and len(a) == 4: cmd_write_summary(a[1], a[2], a[3])
        elif a[0] == "write-review" and len(a) in (3, 4): cmd_write_review(a[1], a[2], a[3] if len(a) == 4 else None)
        elif a[0] == "create-week": print("created: " + tl_service.create_week())
        elif a[0] == "rezone" and len(a) == 4:
            print("\n".join(tl_service.perform("rezone", date.fromisoformat(a[1]), {"from": a[2], "to": a[3]})))
        elif a[0] == "do" and len(a) >= 2: cmd_do(a[1], a[2:])
        elif a[0] in ("day", "week") and len(a) <= 2: cmd_view(a[1:], a[0] == "week")
        elif a == ["template"]: print(timeline_conf.template())
        else: sys.exit(__doc__)
    except ActionError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
