# SPDX-License-Identifier: MIT
"""Job events on a trip: an interview / written test / assessment inside a travel window is not the user's to do.

Why: a reminder or a "your call" question about something the user cannot attend only disturbs the trip.

1. Rule: while the user is away (tenthlegion config `travel`, skills/timeline/tl_travel.py), an interview / written test /
 assessment whose date falls inside the window is never an important-matters reminder and never a "go or not / your call"
 question for him; one that can move to after he is back is moved, one that cannot is simply left to pass with no
 reply. Only this session: never a permanent give-up, never written to any abandon list; the same company's next
 session after the trip is reminded and pursued as usual.
 This module writes nothing; it only refuses and asks.
2. refuse(text, due, tz): the window that forbids a reminder for TEXT. The event day is the earliest date in the
 text from today on (dates after "originally" / "originally set" are the old slot and skipped), else DUE (in its zone), else today; a
 rescheduled interview after the trip passes, reminders that are not job events pass.
3. asks(text): the paragraphs of a report / reply that put such an event to him as a decision (quoted text and
 negated forms such as "not for you to decide" ignored), only while a window is in force.
4. Callers: selfdo.py `plan` (exit 4, the gate add_reminder.swift and a project's reminder_add.swift already call),
 heartbeat.py (NOTE in every step prompt, a report that asks is sent back once), chat.py hold_handoff (a reply that
 asks is held once), patrol.py (such a "user" item goes back to the agent), pending.py ask (never asked),
 core/inboxwatch.py (the judge gets NOTE; a mail / SMS about such an event is pushed as one conclusion line, never
 "for you to do" or a choice: the other side refusing to reschedule).
CLI: `tripjob.py check [--due "YYYY-MM-DD HH:MM"] [--tz ZONE] TEXT...` exit 5 = refused; `asks TEXT...` exit 5 =
asks; `note` prints the prompt note (empty outside a window). Python 3.9 compatible.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "tenthlegion", ROOT / "skills" / "timeline"):    # appended: never shadow the service's own modules
    if str(_p) not in sys.path:
        sys.path.append(str(_p))
import tl_travel  # noqa: E402
from core import localtz  # noqa: E402 the user's local zone (the one setting), as blocked.py imports it
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

JOB_RE = re.compile(i18n.pattern("patterns.tripjob.job"), re.I)
ASK_RE = re.compile(i18n.pattern("patterns.tripjob.ask"))
NEGATED = re.compile(i18n.pattern("patterns.tripjob.negated"))
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"|\u300e[^\u300f]*\u300f")
OLD_SLOT = re.compile(r"(?:" + i18n.pattern("patterns.tripjob.old") + r")\s*[:\uff1a]?\s*(?:" + i18n.pattern("patterns.tripjob.zone")
                      + r"|local|local)?\s*$")
MD = re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])|(\d{1,2})\s*(?:" + i18n.pattern("patterns.tripjob.month")
                + r")\s*(\d{1,2})\s*(?:" + i18n.pattern("patterns.tripjob.day") + r")?|(20\d\d)-(\d{2})-(\d{2})")

RULE = (i18n.t("prompts.tripjob.rule"))


def is_job(text) -> bool:
    return bool(JOB_RE.search(str(text or "")))


def today():
    env = os.environ.get("TL_TRAVEL_REF")
    return date.fromisoformat(env) if env else localtz.now().date()


def windows():
    return tl_travel.load() if localtz.setting("travel_pass_interviews", False) else []


def window_of(d, wins=None):
    wins = windows() if wins is None else wins
    return next((w for w in wins if w["from"] <= d < w["back"]), None) if d else None


def active(ref=None):
    """The travel window today (his clock) falls in, else None."""
    return window_of(ref or today())


def _nearest(m, d, ref):
    cands = []
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cands.append(date(y, m, d))
        except ValueError:
            pass
    return min(cands, key=lambda x: abs((x - ref).days)) if cands else None


def dates(text, ref=None):
    """Dates named in TEXT from REF (today) on, old slots ("originally M/D") left out."""
    ref, t, out = ref or today(), str(text or ""), []
    for m in MD.finditer(t):
        if OLD_SLOT.search(t[max(0, m.start() - 8):m.start()]):
            continue
        g = m.groups()
        try:
            d = (date(int(g[4]), int(g[5]), int(g[6])) if g[4] else
                 _nearest(int(g[0] or g[2]), int(g[1] or g[3]), ref))
        except ValueError:
            d = None
        if d and d >= ref:
            out.append(d)
    return out


def _due_day(due, tz):
    if not due:
        return None
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.strptime(due.strip(), "%Y-%m-%d %H:%M")
        if tz:
            dt = dt.replace(tzinfo=ZoneInfo(tz)).astimezone(ZoneInfo(localtz.name()))
        return dt.date()
    except Exception:       # noqa: BLE001 (bad due -> judged on the text / today)
        return None


def event_day(text, due=None, tz=None, ref=None):
    ds = dates(text, ref)
    return min(ds) if ds else (_due_day(due, tz) or ref or today())


def refuse(text, due=None, tz=None, ref=None):
    """The travel window that forbids a reminder for job event TEXT, else None."""
    if not is_job(text):
        return None
    return window_of(event_day(text, due, tz, ref))


def _plain(text):
    return NEGATED.sub("", QUOTED.sub("", str(text or "")))


def asks(text, ref=None) -> list:
    """Paragraphs of TEXT that put a job event inside a travel window to the user as a decision (only while away)."""
    ref = ref or today()
    if not active(ref):
        return []
    hits = []
    for block in re.split(r"\n\s*\n", str(text or "")):
        plain = _plain(block)
        if ASK_RE.search(plain) and is_job(plain) and window_of(event_day(plain, ref=ref)):
            line = next((ln for ln in plain.splitlines() if ASK_RE.search(ln)), plain)
            hits.append(re.sub(r"\s+", " ", line).strip()[:120])
    return hits


def label(w) -> str:
    last = w["back"].toordinal() - 1
    last = date.fromordinal(last)
    where = i18n.t("server.tripjob.where", where=w['where']) if w["where"] else ""
    return i18n.t("server.tripjob.label", month=w['from'].month, day=w['from'].day, month2=last.month, day2=last.day, where=where, month3=w['back'].month, day3=w['back'].day)


def note(ref=None) -> str:
    """The note every automatic prompt gets while a window is in force; '' otherwise."""
    w = active(ref)
    return f"[{label(w)}] {RULE}" if w else ""


def nudge(hits) -> str:
    return ("[Runtime trip check: your reply was NOT sent. It puts a job event inside the travel window to "
            f"{owner.ref()} as a decision: " + " / ".join(i18n.t("server.tripjob.quote", h=h[:80]) for h in hits[:3]) + ". " + RULE + " Write the reply "
            "again without that question: state what was done (moved to after the trip / this session let pass, no permanent give-up) in one line.]")


def main(argv) -> int:
    if not argv or argv[0] not in ("check", "asks", "note"):
        print("usage: tripjob.py check [--due 'YYYY-MM-DD HH:MM'] [--tz ZONE] TEXT... | asks TEXT... | note")
        return 2
    if argv[0] == "note":
        print(note())
        return 0
    due = tz = None
    rest = argv[1:]
    while len(rest) >= 2 and rest[0] in ("--due", "--tz"):
        due, tz = (rest[1], tz) if rest[0] == "--due" else (due, rest[1])
        rest = rest[2:]
    text = " ".join(rest)
    if argv[0] == "asks":
        hits = asks(text)
        for h in hits:
            print(f"ASKS {h}")
        return 5 if hits else 0
    w = refuse(text, due, tz)
    if w:
        print(i18n.t("server.tripjob.trip_cli", label=label(w), text=text[:80]))
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
