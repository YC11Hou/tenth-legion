"""The Timeline's settings (config `timeline`): where the log is kept and the user's own habits. Every part reads them here.

 timeline.store "local" (files in the data folder) or "notes" (Apple Notes, folder notes.timeline)
 timeline.windows the planned working day, ["09:00-12:00", "13:00-18:00"]; the last one ends the day
 timeline.daily_summary false = no closing summary line is asked for
 timeline.categories words the summary sorts the day by
 timeline.record what to record and what to leave out, in the user's words
 timeline.week_prefix the first part of a new week's title

An install from before `timeline.store` existed kept its log in Apple Notes and stays there (store); core/onboard.py
settle_timeline writes that decision into the config once. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re

from . import home as jvhome

STORES = ("local", "notes")
ENV = "TL_STORE"                 # tests and one-off runs override the config with this
NEUTRAL = ("09:00-12:00", "13:00-18:00")
IN_NOTES = ("09:30-12:00", "13:30-17:30")       # what every install used before the hours became a setting
WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


def load() -> dict:
    """The config, {} when there is none yet; one that cannot be read raises: it must never look like a fresh install."""
    path = jvhome.config()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} cannot be read, so where the Timeline is kept is unknown: {e}")


def get(key, default=None, cfg=None):
    block = (load() if cfg is None else cfg).get("timeline")
    value = block.get(key) if isinstance(block, dict) else None
    return default if value in (None, "", []) else value


def _used_notes() -> bool:
    """Whether this install's details watch (core/timeline_watch.py) has followed a week note in Apple Notes."""
    try:
        seen = json.loads(jvhome.state("timeline_details.json").read_text(encoding="utf-8"))
        return str(seen.get("note") or "").startswith("x-coredata:")
    except (OSError, ValueError, AttributeError):
        return False


def store(cfg=None) -> str:
    """Where the log is kept: the setting, else for an install without it: Notes, unless its first setup never got there."""
    over = os.environ.get(ENV)
    cfg = {} if over else load() if cfg is None else cfg
    said = over or get("store", cfg=cfg)
    if said:
        if said not in STORES:
            raise ValueError(f"timeline.store must be one of {', '.join(STORES)}, not {said!r}")
        return said
    if not cfg:
        return "local"
    answered = (cfg.get("notes") or {}).get("timeline")
    unfinished = (cfg.get("onboarding") or {}).get("done") is False
    return "notes" if answered or not unfinished or _used_notes() else "local"


def in_notes(cfg=None) -> bool:
    """For wording, permissions and the setup form, which must go on with a config that has a typing error in it."""
    try:
        return store(cfg) == "notes"
    except ValueError:
        return True


def parse_windows(raw) -> list:
    """["HH:MM-HH:MM",...] out of a list or a comma separated line; ValueError when one is malformed or they overlap."""
    items = [x.strip() for x in (raw.split(",") if isinstance(raw, str) else raw) if str(x).strip()]
    spans = sorted(items)
    good = items and all(WINDOW_RE.match(x) and x[:5] < x[6:] for x in spans)
    if not good or any(a[6:] > b[:5] for a, b in zip(spans, spans[1:])):
        raise ValueError(f"working hours are written as 09:00-12:00, 13:00-18:00, not {raw!r}")
    return spans


def window_list(cfg=None) -> list:
    cfg = load() if cfg is None else cfg
    return list(get("windows", cfg=cfg) or (IN_NOTES if store(cfg) == "notes" else NEUTRAL))


def windows() -> tuple:
    """((start, end),...) in minutes; a hand-typed value that cannot be read gives the default hours."""
    try:
        spans = parse_windows(window_list())
    except (ValueError, TypeError, AttributeError):
        spans = NEUTRAL
    return tuple(tuple(int(t[:2]) * 60 + int(t[3:]) for t in s.split("-")) for s in spans)


def daily_summary() -> bool:
    return get("daily_summary", True) is not False


def habits() -> list:
    """The lines a prompt adds for what the user chose to record; [] while nothing was set."""
    cfg, out = load(), []
    if get("record", cfg=cfg):
        out.append(f"record: {get('record', cfg=cfg)}")
    if get("categories", cfg=cfg):
        out.append("categories: " + ", ".join(get("categories", cfg=cfg)))
    return out


def template() -> str:
    """The whole template, defaults included, for the skill and for showing it to the user."""
    hours = window_list()
    lines = habits()
    if not any(x.startswith("record") for x in lines):
        lines.insert(0, "record: what the user says they start, finish, pause or plan")
    return "\n".join(lines + [f"daily_summary: {'yes' if daily_summary() else 'no'}",
                              f"working_hours: {', '.join(hours)} (the day ends at {hours[-1][6:]})", f"kept_in: {store()}"])
