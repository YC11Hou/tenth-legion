#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The user's local time zone: the one setting every human-facing clock reads.

While the user travels, every time conversion must be right; the switch back is the user's word, not a
timer. Two clocks, never mixed:

1. local: his wall clock = `timezone` in tenthlegion/config.local.json (default: this Mac's zone). Read by the Timeline,
 reminders (add_reminder.swift), heartbeat quiet hours, session reset, the chat prompt's current time and
 message stamps, the web page, the dispatch system note. Changed only by `./tenthlegionctl tz set <Zone>`; takes effect on
 the next read (no restart): zone re-reads the file when it changed.
2. STORE: the record clock, config `record_timezone` (set once at first-run setup). Every naive timestamp already written in state files, job records,
 ledgers and logs is in it; reading them in local would shift them by the zone difference, so they stay in STORE.

Times from outside (a mail, an interview invite) are shown in their own zone and in the user's: both / `convert`.

 localtz.py show # zone, abbreviation, offset, now
 localtz.py name # the bare zone name (for TZ=$(...) date)
 localtz.py now [--fmt '%Y-%m-%d %H:%M'] # now on his wall clock
 localtz.py set Europe/London # only on the user's word
 localtz.py convert "YYYY-MM-DD HH:MM" --from Asia/Shanghai # source-zone time... = local-zone time...
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    from . import home as jvhome, i18n, owner
except ImportError:          # run as a script, or loaded as a top-level module
    import i18n, owner
    from core import home as jvhome      # i18n put tenthlegion/ on sys.path

CONFIG = jvhome.config()
WORKSPACE = Path(__file__).resolve().parents[2]


def _system_zone() -> str:
    """This Mac's own zone (the fallback before first-run setup has asked for one)."""
    try:
        link = os.readlink("/etc/localtime")
        n = link.split("zoneinfo/", 1)[1]
        ZoneInfo(n)
        return n
    except (OSError, IndexError, ZoneInfoNotFoundError, ValueError):
        return "UTC"


def setting(key: str, default=None):
    """One value of config.local.json (dotted key), or DEFAULT: for modules that need a setting without the config loader."""
    try:
        cur = json.loads(CONFIG.read_text(encoding="utf-8"))
        for part in key.split("."):
            cur = cur[part]
        return cur if cur not in (None, "") else default
    except (OSError, ValueError, KeyError, TypeError):
        return default


def _record_zone() -> str:
    """The record clock: `record_timezone` in the config, written once by first-run setup and never changed after."""
    try:
        n = os.environ.get("TENTHLEGION_RECORD_TZ") or json.loads(CONFIG.read_text(encoding="utf-8")).get("record_timezone")
        ZoneInfo(n)
        return n
    except (OSError, ValueError, TypeError, ZoneInfoNotFoundError):
        return "UTC"


DEFAULT = _system_zone()
STORE_NAME = _record_zone()
STORE = ZoneInfo(STORE_NAME)
ENV = "TENTHLEGION_LOCAL_TZ"          # tests (and a one-off run) override the config with this
ZONES = ("Asia/Singapore", "Asia/Shanghai", "Asia/Hong_Kong", "Asia/Taipei", "Pacific/Auckland", "America/New_York",
         "America/Los_Angeles", "Europe/London", "Asia/Tokyo", "Australia/Sydney")
CN = i18n.Words({**{z: "server.localtz.zone." + z for z in ZONES}, "UTC": "UTC"})   # zone -> its name in the interface language
ABBR = {"Asia/Singapore": "SGT", "Asia/Shanghai": "CST", "Asia/Hong_Kong": "HKT", "Asia/Taipei": "CST"}
STORE_ABBR = ABBR.get(STORE_NAME) or datetime.now(STORE).tzname() or STORE_NAME   # the record clock's label
# Labels seen in titles and mails -> zone.
LABEL_ZONE = {"SGT": "Asia/Singapore", "CST": "Asia/Shanghai", "UTC+8": "Asia/Shanghai", "JST": "Asia/Tokyo",
              "KST": "Asia/Seoul", "HKT": "Asia/Hong_Kong", "UTC": "UTC", "GMT": "UTC"}
for _code in i18n.LANGS:      # zone names of every language pack are understood, whatever the interface language
    LABEL_ZONE.update({i18n.t("server.localtz.zone." + _z, _code): _z for _z in ("Asia/Singapore", "Asia/Shanghai", "Europe/London")})
    LABEL_ZONE[i18n.t("server.localtz.utc8", _code)] = "Asia/Shanghai"
_cache = {"mtime": None, "name": None}


def weekday(d) -> str:
    """The day's short name in the interface language."""
    names = i18n.t("server.localtz.weekdays")
    return (names.split(",") if "," in names else names)[d.weekday()]


def _from_config() -> str:
    try:
        mtime = CONFIG.stat().st_mtime
    except OSError:
        return DEFAULT
    if _cache["mtime"] != mtime:
        try:
            _cache["name"] = json.loads(CONFIG.read_text(encoding="utf-8")).get("timezone") or DEFAULT
        except (OSError, ValueError):
            _cache["name"] = _cache["name"] or DEFAULT
        _cache["mtime"] = mtime
    return _cache["name"]


def name() -> str:
    """His local zone name: $TENTHLEGION_LOCAL_TZ, else config.local.json `timezone`, else this Mac's own zone."""
    n = os.environ.get(ENV) or _from_config()
    try:
        ZoneInfo(n)
        return n
    except (ZoneInfoNotFoundError, ValueError):
        return DEFAULT


def zone() -> ZoneInfo:
    return ZoneInfo(name())


def now() -> datetime:
    return datetime.now(zone())


def resolve(z) -> ZoneInfo:
    """A ZoneInfo from a zone, a zone name or a label."""
    if isinstance(z, ZoneInfo):
        return z
    s = str(z or "").strip()
    return ZoneInfo(LABEL_ZONE.get(s) or LABEL_ZONE.get(s.upper()) or s)


def abbr(dt: datetime | None = None, z=None) -> str:
    """Short label of a zone at DT: its abbreviation, else UTC+-H."""
    tz = resolve(z) if z is not None else zone()
    d = (dt or datetime.now(tz)).astimezone(tz)
    key = getattr(tz, "key", "")
    if key in ABBR:
        return ABBR[key]
    t = d.tzname() or ""
    return t if t.isalpha() else offset(d)


def offset(dt: datetime) -> str:
    m = int(dt.utcoffset().total_seconds() // 60)
    h, r = divmod(abs(m), 60)
    return f"UTC{'+' if m >= 0 else '-'}{h}" + (f":{r:02d}" if r else "")


def cn(z=None) -> str:
    tz = resolve(z) if z is not None else zone()
    return CN.get(getattr(tz, "key", ""), getattr(tz, "key", str(tz)))


def label() -> str:
    """The user's local zone name for prompts and notes."""
    d = now()
    return f"{name()} ({abbr(d)}, {offset(d)})"


def to_local(dt: datetime) -> datetime:
    """An aware datetime on his wall clock; a naive one is read as the record clock (STORE)."""
    return (dt if dt.tzinfo else dt.replace(tzinfo=STORE)).astimezone(zone())


def from_store(naive_iso: str) -> datetime:
    """A naive ISO stamp from a state file / job record (record clock) -> his wall clock."""
    return to_local(datetime.fromisoformat(naive_iso[:19]))


def local_to_store(naive: datetime) -> datetime:
    """A naive wall time he gave (his zone) -> naive record-clock time, for files that keep STORE stamps."""
    return naive.replace(tzinfo=zone()).astimezone(STORE).replace(tzinfo=None)


def parse(when, src=None) -> datetime:
    """'YYYY-MM-DD HH:MM' (or a datetime) in zone SRC (default: his) -> aware datetime."""
    if isinstance(when, datetime):
        d = when
    else:
        d = datetime.strptime(str(when).strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    return d if d.tzinfo else d.replace(tzinfo=resolve(src) if src is not None else zone())


def md(d: datetime) -> str:
    return f"{d.month}/{d.day}({weekday(d)}) {d:%H:%M}"


def both(when, src) -> str:
    """A time from outside, in its own zone and on his wall clock:
 '<source zone> M/D(weekday) 10:30 (<local zone> M/D(weekday) 15:30)'; one part only when the two clocks read the same."""
    d = parse(when, src)
    here = d.astimezone(zone())
    head = f"{cn(d.tzinfo)} {md(d)}"
    if here.utcoffset() == d.utcoffset():
        return head
    return i18n.t("server.localtz.both", head=head, cn=cn(), md=md(here))


def note() -> str:
    """The paragraph every dispatched agent and the chat prompt carry about his clock."""
    n, d = name(), now()
    away = n != STORE_NAME
    return (
        f"{owner.ref()}'s local time zone: {label()}, now {d:%Y-%m-%d %H:%M} there; the one "
        f"setting is `{WORKSPACE}/tenthlegionctl tz` (tenthlegion/core/localtz.py), changed only on his word. Every time you show "
        f"him, put in his Timeline / reminders / plans or take as his 'now' uses it: `TZ={n} date '+%Y-%m-%d %H:%M'`"
        + (f" (not TZ={STORE_NAME}: the {ABBR.get(STORE_NAME, STORE_NAME)} rule in the global CLAUDE.md is suspended while "
           "he is away), " if away else ", ")
        + "and you label it (e.g. 15:30 " + abbr(d) + i18n.t("prompts.localtz.note_outside", WORKSPACE=WORKSPACE, STORE_NAME=STORE_NAME))


def set_zone(new: str) -> str:
    """Write NEW as `timezone` in config.local.json, touching only that line."""
    ZoneInfo(new)
    text = CONFIG.read_text(encoding="utf-8")
    pat = re.compile(r'("timezone"\s*:\s*)"[^"]*"')
    if pat.search(text):
        text = pat.sub(lambda m: m.group(1) + json.dumps(new), text, count=1)
    else:
        data = json.loads(text)
        data["timezone"] = new
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    json.loads(text)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, CONFIG)
    _cache["mtime"] = None
    return name()


def show() -> str:
    d = now()
    return f"{name()} · {cn()} · {abbr(d)} {offset(d)} · now {d:%Y-%m-%d %H:%M} · record clock {STORE_NAME}"


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=f"{owner.ref()}'s local time zone (one setting).")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("show")
    sub.add_parser("name")
    pn = sub.add_parser("now")
    pn.add_argument("--fmt", default="%Y-%m-%d %H:%M")
    ps = sub.add_parser("set")
    ps.add_argument("zone")
    pc = sub.add_parser("convert")
    pc.add_argument("when", help='"YYYY-MM-DD HH:MM" in --from')
    pc.add_argument("--from", dest="src", default="Asia/Shanghai", help=i18n.t("server.localtz.from_help"))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "name":
            print(name())
        elif a.cmd == "now":
            d = now()
            print(f"{d.strftime(a.fmt)} {abbr(d)}")
        elif a.cmd == "set":
            print("set: " + set_zone(a.zone) + "\n" + show())
        elif a.cmd == "convert":
            print(both(a.when, a.src))
        else:
            print(show())
    except (ZoneInfoNotFoundError, ValueError) as e:
        print(f"localtz: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
