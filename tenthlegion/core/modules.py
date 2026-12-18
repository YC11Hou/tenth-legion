#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Modules: the user's own features, one folder each, read by every part of Tenth Legion from this one registry.

 <data root>/modules/<id>/module.json what it is called, where it sits, which parts it has, what it may do
 <data root>/state/modules/<id>/data.json its data, written only here, kept when it is turned off or replaced

Modules that ship with the program (tenthlegion/modules/<id>/, Goals) run from there, so an update reaches them; each is off
until the user turns it on, and one that already holds data stays on until turned off (a version of 2026-12-17 had Goals
on by itself). The user's own count only once turned on; that pins every file outside page/ (a changed manifest, manual or program asks again; page files run in a sandbox without network, cookies or
the rest of the app, so they may change freely).
Whatever is wrong with one module is a readable line on that module: nothing here raises into the service.
Readers: web/modules_api.py (sidebar, page, settings), core/heartbeat.py (timed steps), core/prompts.py (manuals).
Format and walk-through: docs/modules.md of the public repository (dev/public/overlay/docs/modules.md). Python 3.9.

 modules.py list
 modules.py new ID [NAME] a blank module to edit, from modules/blank
 modules.py check [ID] what is wrong, exit 1 when something is
 modules.py enable ID [--yes] shows what it may do, asks, turns it on
 modules.py disable ID its data stays
 modules.py data ID everything it keeps, as JSON
 modules.py data ID setup KEY=VALUE... answer its setup questions (all of them at once)
 modules.py data ID add LIST KEY=VALUE... | change LIST ITEM KEY=VALUE... | remove LIST ITEM
 modules.py data ID do ACTION KEY=VALUE... one action of the module's own program
 modules.py run ID STEP run one timed step now and print what it says
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402

log = logging.getLogger("tenthlegion.modules")
BUNDLED = TENTHLEGION / "modules"                # what ships with the program, and "blank": what `new` copies
STATIC = TENTHLEGION / "web" / "static"
ID = re.compile(r"[a-z][a-z0-9-]{0,30}[a-z0-9]")
KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
ENTRIES, ORDER = ("plan", "back"), 100
PERMISSIONS = ("data", "timeline", "manual", "run", "network")
TYPES = ("text", "long", "whole", "number", "date", "choice", "yesno")
MANIFEST_KEYS = {"name", "note", "version", "icon", "entry", "order", "page", "data", "setup", "setup_in_page", "timeline", "program", "manual", "steps", "permissions"}
FIELD_KEYS = {"key", "label", "hint", "type", "required", "min", "max", "above", "options", "when"}
STEP_KEYS = {"key", "run", "every_hours", "timeout_s"}
MAX_FILES, MAX_FOLDER, MAX_MANIFEST, MAX_PAGE = 300, 5 << 20, 64 << 10, 2 << 20
MAX_DATA, MAX_ITEM, MAX_ITEMS, MAX_OPS = 2 << 20, 16 << 10, 5000, 6000
MAX_OUTPUT, MAX_SAY, MAX_TIMEOUT = 64 << 10, 1500, 120
MAX_VIEW, VIEW_TIMEOUT, MAX_DAYS = 2 << 20, 20, 800            # what a program may print for its page; how far back Timeline rows go


class ModuleError(ValueError):
    """Said to the user as it is."""


def say(key, **kw):
    return i18n.t("server.modules." + key, **kw)


def folder(*parts) -> Path:
    """Where the user's modules are; TENTHLEGION_MODULES (tests) wins."""
    return Path(os.environ.get("TENTHLEGION_MODULES") or jvhome.user("modules")).joinpath(*parts)


def state(*parts) -> Path:
    return jvhome.state("modules", *parts)


def shipped(mid) -> bool:
    return mid != "blank" and (BUNDLED / mid / "module.json").is_file()


def place(mid) -> Path:
    """Where module MID runs from; an older copy of a shipped one in the user's folder is left alone and no longer read."""
    return BUNDLED / mid if shipped(mid) else folder(mid)


def bundled() -> list:
    return sorted(p.name for p in BUNDLED.iterdir() if shipped(p.name))


def in_use(mid, reg) -> bool:
    """Whether shipped module MID is on: turned on, or holding the user's data without having been turned off."""
    return mid in reg["on"] or (mid not in reg["off"] and state(mid, "data.json").is_file())


def some() -> bool:
    """Whether there is anything to look at: two stats on an install without modules."""
    return folder().is_dir() or state().is_dir()


# ---------------------------------------------------------------- files

def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


@contextmanager
def locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def registry() -> dict:
    """Which modules are on (id: pin), those turned off, their order, last problems and last step runs; an unreadable file turns all off."""
    empty = {"on": {}, "off": [], "order": [], "problems": {}, "ran": {}}
    try:
        got = json.loads(state("registry.json").read_text(encoding="utf-8"))
        if isinstance(got, dict) and all(isinstance(got.get(k, v), type(v)) for k, v in empty.items()):
            return {**empty, **got}
        raise ValueError("not a registry")
    except FileNotFoundError:
        return empty
    except (OSError, ValueError) as e:
        log.warning("modules: registry unreadable, every module is off: %s", e)
        return {**empty, "off": bundled()}


@contextmanager
def editing():
    path = state("registry.json")
    with locked(path):
        reg = registry()
        before = json.dumps(reg, sort_keys=True)
        yield reg
        if json.dumps(reg, sort_keys=True) != before:
            if path.exists():
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    os.replace(path, path.with_suffix(".broken"))
            write_json(path, reg)


def problem(mid, where, text):
    """Keep (or, with no TEXT, clear) the last thing that went wrong with MID outside its manifest."""
    old = registry()["problems"].get(mid)
    if (not text and (not old or old["where"] != where)) or (old and old["where"] == where and old["text"] == text):
        return
    with editing() as reg:
        if text:
            reg["problems"][mid] = {"where": where, "text": str(text)[:500], "at": localtz.now().strftime("%Y-%m-%d %H:%M")}
        else:
            reg["problems"].pop(mid, None)


# ---------------------------------------------------------------- manifest

def listing(d: Path):
    """Every file of a module folder, sorted; links are refused so nothing outside the folder is ever read or copied."""
    out, size = [], 0
    for base, dirs, names in os.walk(d):
        dirs[:] = sorted(x for x in dirs if x != "__pycache__")
        for n in sorted(names + [x for x in dirs if os.path.islink(os.path.join(base, x))]):
            p = Path(base, n)
            if p.is_symlink():
                raise ModuleError(say("link", file=p.relative_to(d)))
            if n == ".DS_Store":
                continue
            out.append(p)
            size += p.stat().st_size
            if len(out) > MAX_FILES or size > MAX_FOLDER:
                raise ModuleError(say("folder_big", files=MAX_FILES, mb=MAX_FOLDER >> 20))
    return out


def pin_of(d: Path) -> str:
    h = hashlib.sha256()
    for p in listing(d):
        rel = p.relative_to(d).as_posix()
        if not rel.startswith("page/"):
            h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:24]


def icons() -> set:
    try:
        return set(re.findall(r'<symbol id="i-([\w-]+)"', (STATIC / "index.html").read_text(encoding="utf-8")))
    except OSError:
        return set()


def inside(d: Path, rel, key) -> Path:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise ModuleError(say("bad_path", what=key))
    if not (d / rel).is_file():
        raise ModuleError(say("no_file", what=key, file=rel))
    return d / rel


def fields_ok(fields, where):
    """A field list of the manifest (setup, or one data list), checked and filled with its defaults."""
    if not isinstance(fields, list) or not fields or len(fields) > 40:
        raise ModuleError(say("fields_list", where=where))
    out, seen = [], set()
    for f in fields:
        if not isinstance(f, dict) or not KEY.fullmatch(str(f.get("key", ""))) or f["key"] in seen | {"id", "at"}:
            raise ModuleError(say("field_key", where=where))
        at = f"{where}.{f['key']}"
        if set(f) - FIELD_KEYS:
            raise ModuleError(say("unknown_key", where=at, keys=", ".join(sorted(set(f) - FIELD_KEYS))))
        if f.get("type") not in TYPES:
            raise ModuleError(say("field_type", where=at, types=", ".join(TYPES)))
        f = {"label": f["key"], **f}
        if f["type"] == "choice":
            opts = [o if isinstance(o, dict) else {"value": o, "label": o} for o in f.get("options") or []]
            if not opts or not all(isinstance(o.get("value"), str) and isinstance(o.get("label"), str) for o in opts):
                raise ModuleError(say("field_options", where=at))
            f["options"] = opts
        for k in ("min", "max", "above"):
            if k in f and (isinstance(f[k], bool) or not isinstance(f[k], (int, float))):
                raise ModuleError(say("field_bound", where=at, what=k))
        w = f.get("when")
        if w is not None and not (isinstance(w, dict) and set(w) == {"field", "is"} and w["field"] in seen and w["is"] != []):
            raise ModuleError(say("field_when", where=at))
        seen.add(f["key"])
        out.append(f)
    return out


def read_manifest(d: Path) -> dict:
    """The checked manifest of folder D, or a ModuleError that says what to change."""
    path = d / "module.json"
    if not path.is_file():
        raise ModuleError(say("no_manifest"))
    if path.stat().st_size > MAX_MANIFEST:
        raise ModuleError(say("manifest_big", kb=MAX_MANIFEST >> 10))
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as e:
        raise ModuleError(say("bad_json", why=e))
    if not isinstance(m, dict):
        raise ModuleError(say("bad_json", why="{ }"))
    if set(m) - MANIFEST_KEYS:
        raise ModuleError(say("unknown_key", where="module.json", keys=", ".join(sorted(set(m) - MANIFEST_KEYS))))
    if not isinstance(m.get("name"), str) or not 0 < len(m["name"].strip()) <= 30:
        raise ModuleError(say("name"))
    m = {"note": "", "version": "", "icon": "box", "entry": "plan", "order": ORDER, "steps": [], "data": {}, "permissions": [], **m}
    if not isinstance(m["note"], str) or len(m["note"]) > 200 or not isinstance(m["version"], str):
        raise ModuleError(say("note"))
    known = icons()
    if known and m["icon"] not in known:
        raise ModuleError(say("icon", icon=m["icon"], icons=", ".join(sorted(known))))
    if m["entry"] not in ENTRIES:
        raise ModuleError(say("entry", entries=", ".join(ENTRIES)))
    if isinstance(m["order"], bool) or not isinstance(m["order"], (int, float)):
        raise ModuleError(say("order"))
    if not isinstance(m["permissions"], list) or not set(map(str, m["permissions"])) <= set(PERMISSIONS):
        raise ModuleError(say("permissions", known=", ".join(PERMISSIONS)))
    if "page" in m:
        inside(d, m["page"], "page")
        if not m["page"].startswith("page/"):
            raise ModuleError(say("page_place"))
    if not isinstance(m["data"], dict) or not all(KEY.fullmatch(k) and isinstance(v, dict) and set(v) == {"fields"} for k, v in m["data"].items()):
        raise ModuleError(say("data"))
    m["data"] = {k: {"fields": fields_ok(v["fields"], f"data.{k}")} for k, v in m["data"].items()}
    if "setup" in m:
        m["setup"] = fields_ok(m["setup"], "setup")
    if not isinstance(m.setdefault("setup_in_page", False), bool) or m["setup_in_page"] and not ("setup" in m and "page" in m):
        raise ModuleError(say("setup_in_page"))
    if "program" in m and inside(d, m["program"], "program").suffix != ".py":
        raise ModuleError(say("program", file=m["program"]))
    if "timeline" in m:
        w = m["timeline"]
        days, since = (w.get("days"), w.get("since")) if isinstance(w, dict) and len(w) == 1 else (None, None)
        if not (type(days) is int and 1 <= days <= MAX_DAYS or since in [f["key"] for f in m.get("setup", []) if f["type"] == "date"]):
            raise ModuleError(say("timeline", most=MAX_DAYS))
    if "manual" in m:
        inside(d, m["manual"], "manual")
    if not isinstance(m["steps"], list) or len(m["steps"]) > 8:
        raise ModuleError(say("steps"))
    for s in m["steps"]:
        ok = isinstance(s, dict) and not set(s) - STEP_KEYS and KEY.fullmatch(str(s.get("key", "")))
        run = s.get("run") if ok else None
        if not ok or not isinstance(run, list) or not run or not all(isinstance(x, str) for x in run):
            raise ModuleError(say("steps"))
        if inside(d, run[0], "run").suffix not in (".py", ".sh"):
            raise ModuleError(say("step_kind", file=run[0]))
        hours, secs = s.setdefault("every_hours", 24), s.setdefault("timeout_s", 20)
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (hours, secs)) or hours < 1 or not 1 <= secs <= MAX_TIMEOUT:
            raise ModuleError(say("step_time", most=MAX_TIMEOUT))
    needs = [p for p, want in (("data", m["data"] or "setup" in m), ("timeline", "timeline" in m), ("manual", "manual" in m), ("run", m["steps"] or "program" in m)) if want]
    missing = [p for p in needs if p not in m["permissions"]]
    if missing:
        raise ModuleError(say("not_declared", keys=", ".join(missing)))
    return m


def texts(d: Path) -> dict:
    """texts/<language>.json of a module: its English strings and what they read in the interface language."""
    p = d / "texts" / f"{i18n.lang()}.json"
    try:
        got = json.loads(p.read_text(encoding="utf-8")) if p.is_file() and p.stat().st_size < MAX_MANIFEST else {}
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in got.items() if isinstance(v, str)} if isinstance(got, dict) else {}


def localized(fields, words):
    out = []
    for f in fields:
        f = {**f, "label": words.get(f["label"], f["label"])}
        if f.get("hint"):
            f["hint"] = words.get(f["hint"], f["hint"])
        if f.get("options"):
            f["options"] = [{**o, "label": words.get(o["label"], o["label"])} for o in f["options"]]
        out.append(f)
    return out


# ---------------------------------------------------------------- the registry every reader asks

def one(mid, d: Path, reg) -> dict:
    """A module as settings show it: phase off | on | changed | broken, with the reason in words."""
    row = {"id": mid, "name": mid, "note": "", "icon": "box", "entry": "plan", "order": ORDER, "page": False, "setup": False, "permissions": [],
           "pin": "", "shipped": d.parent == BUNDLED, "sample": False, "phase": "off", "why": "", "dir": d, "manifest": None}
    try:
        if not ID.fullmatch(mid):
            raise ModuleError(say("id", id=mid))
        m, words = read_manifest(d), texts(d)
        row.update(manifest=m, name=words.get(m["name"], m["name"]).strip(), note=words.get(m["note"], m["note"]), icon=m["icon"],
                   entry=m["entry"], order=m["order"], page="page" in m or "setup" in m, setup="setup" in m, pin=pin_of(d),
                   permissions=[{"key": p, "text": say("may_" + p, files=", ".join(dict.fromkeys([s["run"][0] for s in m["steps"]] + [m[k] for k in ("program",) if k in m])))}
                                for p in PERMISSIONS if p in m["permissions"]])
        if row["shipped"]:
            row["phase"] = "on" if in_use(mid, reg) else "off"
        elif mid in reg["on"]:
            row["phase"] = "on" if reg["on"][mid] == row["pin"] else "changed"
            row["why"] = say("changed") if row["phase"] == "changed" else ""
    except ModuleError as e:
        row.update(phase="broken", why=str(e))
    except Exception as e:
        log.exception("module %s not read", mid)
        row.update(phase="broken", why=say("unread", why=e))
    last = reg["problems"].get(mid)
    if row["phase"] == "on" and isinstance(last, dict):
        row["why"] = say("last_problem", where=last.get("where"), text=last.get("text"), at=last.get("at"))
    return row


def installed() -> list:
    """Every module folder of the user and every shipped one in use, in the order the sidebar shows them."""
    if not some():
        return []
    reg = registry()
    try:
        found = [p for p in folder().iterdir() if p.is_dir() and not p.name.startswith(".") and not shipped(p.name)]
    except OSError:
        found = []
    found += [BUNDLED / mid for mid in bundled() if in_use(mid, reg)]
    rank = {mid: i for i, mid in enumerate(reg["order"])}
    return sorted((one(p.name, p, reg) for p in found), key=lambda r: (rank.get(r["id"], len(rank)), not r["shipped"], r["order"], r["name"].lower(), r["id"]))


def samples(have=()) -> list:
    """Shipped modules that are not in use yet."""
    reg = {"on": {}, "off": bundled(), "problems": {}}
    return [{**one(p.name, p, reg), "sample": True} for p in map(BUNDLED.joinpath, bundled()) if p.name not in have]


def live() -> list:
    """The modules that are on and whole: what the sidebar, the hourly check and the assistant get."""
    return [r for r in installed() if r["phase"] == "on"]


def find(mid, on=False) -> dict:
    if not ID.fullmatch(str(mid)) or not place(mid).is_dir():
        raise ModuleError(say("none", id=mid))
    d = place(mid)
    row = one(mid, d, registry())
    if row["phase"] == "broken":
        raise ModuleError(row["why"])
    if on and row["phase"] != "on":
        raise ModuleError(row["why"] or say("is_off", name=row["name"]))
    return row


def public(row) -> dict:
    return {k: v for k, v in row.items() if k not in ("dir", "manifest")}


def stamp(rows=None) -> str:
    """Changes whenever what the sidebar shows may have changed; '' while no module is installed (costs one readdir). ROWS: installed already read."""
    rows = installed() if rows is None else rows
    return hashlib.sha256(json.dumps([public(r) for r in rows]).encode()).hexdigest()[:12] if rows else ""


def enable(mid, pin=None) -> dict:
    """Turn MID on as it stands now; PIN is what the user was shown, anything else is shown again first."""
    row = find(mid)
    if pin is not None and pin != row["pin"]:
        raise ModuleError(say("changed"))
    with editing() as reg:
        reg["on"][mid] = row["pin"]
        reg["off"] = [x for x in reg["off"] if x != mid]
        reg["problems"].pop(mid, None)
        if mid not in reg["order"] and reg["order"]:
            reg["order"].append(mid)
    return find(mid)


def disable(mid):
    with editing() as reg:
        if mid not in reg["on"] and not (ID.fullmatch(str(mid)) and place(mid).is_dir()):
            raise ModuleError(say("none", id=mid))
        reg["on"].pop(mid, None)
        if shipped(mid) and mid not in reg["off"]:
            reg["off"].append(mid)
        reg["problems"].pop(mid, None)


def arrange(ids):
    have = [r["id"] for r in installed()]
    if not isinstance(ids, list) or sorted(map(str, ids)) != sorted(have):
        raise ModuleError(say("arrange"))
    with editing() as reg:
        reg["order"] = list(ids)


def new(mid, name="") -> Path:
    if not ID.fullmatch(str(mid)) or mid == "blank":
        raise ModuleError(say("id", id=mid))
    to = folder(mid)
    if to.exists() or shipped(mid):
        raise ModuleError(say("taken", id=mid))
    name = (name or mid.replace("-", " ").capitalize()).strip()[:30]
    folder().mkdir(parents=True, exist_ok=True)
    shutil.copytree(BUNDLED / "blank", to, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    for p in listing(to):
        text = p.read_text(encoding="utf-8")
        put = json.dumps(name, ensure_ascii=False)[1:-1] if p.suffix == ".json" else name
        p.write_text(text.replace("__NAME__", put).replace("__ID__", mid), encoding="utf-8")
    return to


# ---------------------------------------------------------------- data

def number(v, whole):
    if isinstance(v, bool):
        raise ValueError
    if isinstance(v, str):
        v = v.strip()
        v = int(v) if re.fullmatch(r"[+-]?\d{1,15}", v) else float(v)
    if not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e15 or (whole and v != int(v)):
        raise ValueError
    return int(v) if whole or v == int(v) else v


def value(f, v):
    """V as field F keeps it; ValueError when it is not one."""
    t = f["type"]
    if t in ("whole", "number"):
        v = number(v, t == "whole")
        if v < f.get("min", v) or v > f.get("max", v) or ("above" in f and v <= f["above"]):
            raise ValueError
        return v
    if t == "yesno":
        if v in ("true", "false"):
            return v == "true"
        if not isinstance(v, bool):
            raise ValueError
        return v
    if not isinstance(v, str):
        raise ValueError
    v = v.strip()
    if t == "date":
        return date.fromisoformat(v).isoformat()
    if t == "choice" and v not in [o["value"] for o in f["options"]] or len(v) > f.get("max", 8000 if t == "long" else 500):
        raise ValueError
    return v


def blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def wants(f):
    lo, hi, above = f.get("min"), f.get("max"), f.get("above")
    if f["type"] == "choice":
        return say("is_choice", options=", ".join(o["value"] for o in f["options"]))
    parts = [say("is_" + f["type"])] + ([say("from", n=lo)] if lo is not None else []) + ([say("over", n=above)] if above is not None else [])
    return " ".join(parts + ([say("up_to", n=hi)] if hi is not None else [])) if f["type"] in ("whole", "number") else parts[0]


def checked(fields, got, words) -> dict:
    """GOT checked against FIELDS: what is missing and what is wrong are named together, nothing is ever filled in."""
    if not isinstance(got, dict):
        raise ModuleError(say("not_object"))
    odd = set(got) - {f["key"] for f in fields}
    if odd:
        raise ModuleError(say("odd_field", keys=", ".join(sorted(map(str, odd)))))
    out, missing, wrong = {}, [], []
    for f in localized(fields, words):
        called = f["label"].rstrip("?\uff1f")
        want = (f.get("when") or {}).get("is")
        if f.get("when") and out.get(f["when"]["field"]) not in (want if isinstance(want, list) else [want]):
            continue
        v = got.get(f["key"])
        if blank(v):
            if f.get("required"):
                missing.append(called)
            continue
        try:
            out[f["key"]] = value(f, v)
        except (ValueError, OverflowError):
            wrong.append(say("wrong", label=called, wants=wants(f)))
    if missing or wrong:
        raise ModuleError(" ".join(([say("missing", labels=", ".join(missing))] if missing else []) + wrong))
    return out


def load(mid) -> dict:
    """The data file; an unreadable one is an error and stays as it is, never replaced by an empty one."""
    path = state(mid, "data.json")
    try:
        db = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(db, dict) and isinstance(db.get("lists"), dict) and isinstance(db.get("next"), int)
                and all(isinstance(v, list) and all(isinstance(x, dict) and "id" in x for x in v) for v in db["lists"].values())
                and isinstance(db.get("setup"), (dict, type(None)))):
            raise ValueError("shape")
        return db
    except FileNotFoundError:
        return {"version": 1, "next": 1, "setup": None, "lists": {}}
    except (OSError, ValueError):
        raise ModuleError(say("data_broken", file=path))


def rows_for(m, setup) -> list:
    """The user's Timeline as far back as the manifest asks: [{day, name, minutes, state}], whichever store it is kept in."""
    today, w = localtz.now().date(), m["timeline"]
    if "since" in w and not (setup or {}).get(w["since"]):
        return []
    first = date.fromisoformat(setup[w["since"]]) if "since" in w else today - timedelta(days=w["days"] - 1)
    for p in (TENTHLEGION.parent / "skills" / "timeline", TENTHLEGION.parent / "skills" / "notes-ops"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    import tl_service
    return tl_service.rows_between(max(first, today - timedelta(days=MAX_DAYS)), today)


def given(row) -> dict:
    """What a module's program reads on standard input: its setup, lists, today and, with the permission, the Timeline's rows."""
    m, db = row["manifest"], load(row["id"])
    now = localtz.now()
    out = {"setup": db["setup"], "ready": not m.get("setup") or db["setup"] is not None, "today": now.date().isoformat(),
           "now": now.strftime("%Y-%m-%d %H:%M"), "lists": {k: db["lists"].get(k, []) for k in m["data"]}}
    if "timeline" in m:
        out["timeline"] = rows_for(m, db["setup"])
    return out


VIEWS, VIEWING = {}, threading.Lock()


def worked_out(row, got) -> dict:
    """{"view": what the module's program prints for GOT} or {"view": None, "trouble": why}; run again only when something changed."""
    key = hashlib.sha256(json.dumps([row["pin"], i18n.lang(), {k: v for k, v in got.items() if k != "now"}], sort_keys=True).encode()).hexdigest()
    with VIEWING:
        if VIEWS.get(row["id"], ("",))[0] != key:
            try:
                out = json.loads(run(row, [row["manifest"]["program"]], got, VIEW_TIMEOUT, MAX_VIEW))
                if not isinstance(out, dict):
                    raise ValueError("{ }")
                VIEWS[row["id"]] = (key, {"view": out})
            except ModuleError as e:
                return {"view": None, "trouble": str(e)}
            except ValueError as e:
                return {"view": None, "trouble": say("program_json", why=e)}
        return VIEWS[row["id"]][1]


def view(row) -> dict:
    """What the module's page and its data command get: given, with what its program works out in place of the raw Timeline."""
    try:
        got = given(row)
    except ModuleError:
        raise
    except Exception as e:                     # the Timeline could not be read: the module's own data still opens
        log.warning("module %s: no Timeline: %s", row["id"], e)
        return {**given({**row, "manifest": {k: v for k, v in row["manifest"].items() if k != "timeline"}}), "view": None, "trouble": say("no_timeline", why=e)}
    if "program" not in row["manifest"]:
        return got
    return {**{k: v for k, v in got.items() if k != "timeline"}, **worked_out(row, got)}


def act(mid, name, args) -> dict:
    """One action of the module's own program: it answers {"ops": [...]}, or {"error": text}; both page and assistant come here."""
    row = find(mid, on=True)
    if "program" not in row["manifest"] or not KEY.fullmatch(str(name)) or not isinstance(args, dict):
        raise ModuleError(say("no_action", name=name))
    for _ in range(3):
        seen = digest(mid)
        try:
            out = json.loads(run(row, [row["manifest"]["program"]], {**given(row), "action": name, "args": args}, VIEW_TIMEOUT, MAX_VIEW))
        except ValueError as e:
            raise e if isinstance(e, ModuleError) else ModuleError(say("program_json", why=e))
        if not isinstance(out, dict) or out.get("error") or not out.get("ops"):
            raise ModuleError(str(isinstance(out, dict) and out.get("error") or say("no_action", name=name))[:500])
        got = apply(mid, out["ops"], seen)
        if got is not None:
            return got
    raise ModuleError(say("moved"))


def digest(mid) -> str:
    try:
        return hashlib.sha256(state(mid, "data.json").read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def apply(mid, ops, seen=None):
    """Run OPS on MID's data, all or none: {op: add|change|remove|setup, list, id, item}. Returns view; None, with nothing
 written, when the data is no longer the one SEEN (its digest)."""
    row = find(mid, on=True)
    m, words = row["manifest"], texts(row["dir"])
    if "data" not in m["permissions"]:
        raise ModuleError(say("not_declared", keys="data"))
    if not isinstance(ops, list) or not 0 < len(ops) <= MAX_OPS or not all(isinstance(o, dict) for o in ops):
        raise ModuleError(say("ops"))
    with locked(state(mid, "data.json")):
        if seen is not None and digest(mid) != seen:
            return None
        db = load(mid)
        for o in ops:
            if o.get("op") == "setup":
                if not m.get("setup"):
                    raise ModuleError(say("no_setup"))
                db["setup"] = checked(m["setup"], o.get("item"), words)
                continue
            name = o.get("list")
            if not isinstance(name, str) or name not in m["data"]:
                raise ModuleError(say("no_list", name=name, names=", ".join(m["data"]) or "-"))
            fields, items = m["data"][name]["fields"], db["lists"].setdefault(name, [])
            if o.get("op") == "add":
                if len(items) >= MAX_ITEMS:
                    raise ModuleError(say("list_full", name=name, most=MAX_ITEMS))
                item = {"id": str(db["next"]), "at": localtz.now().strftime("%Y-%m-%d %H:%M"), **checked(fields, o.get("item"), words)}
                db["next"] += 1
                items.append(item)
            elif o.get("op") in ("change", "remove"):
                at = next((i for i, x in enumerate(items) if x["id"] == str(o.get("id"))), None)
                if at is None:
                    raise ModuleError(say("no_item", id=o.get("id"), name=name))
                if o["op"] == "remove":
                    del items[at]
                    continue
                if not isinstance(o.get("item"), dict):
                    raise ModuleError(say("not_object"))
                known = {f["key"] for f in fields}
                kept = {k: v for k, v in items[at].items() if k in known}
                item = items[at] = {"id": items[at]["id"], "at": items[at].get("at"), **checked(fields, {**kept, **o["item"]}, words)}
            else:
                raise ModuleError(say("ops"))
            if len(json.dumps(item, ensure_ascii=False).encode()) > MAX_ITEM:
                raise ModuleError(say("item_big", kb=MAX_ITEM >> 10))
        if len(json.dumps(db, ensure_ascii=False).encode()) > MAX_DATA:
            raise ModuleError(say("data_full", mb=MAX_DATA >> 20))
        write_json(state(mid, "data.json"), db)
    return view(row)


# ---------------------------------------------------------------- page

CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
       "connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'")


def document(row) -> str:
    """The page as one self-contained document for a sandboxed frame: its own css and js inlined, no way to the network."""
    d, m = row["dir"], row["manifest"]
    if "page" not in m:
        return ""
    page = inside(d, m["page"], "page")
    base = page.parent

    def local(m_, kind):
        rel = m_.group(1)
        if re.match(r"(?:[a-z]+:)?//", rel, re.I):
            raise ModuleError(say("page_remote", url=rel[:80]))
        f = inside(d, (base.relative_to(d) / rel).as_posix(), kind)
        text = f.read_text(encoding="utf-8")
        return f"<style>{text}</style>" if kind == "css" else "<script>" + text.replace("</script", "<\\/script") + "</script>"
    try:
        html = page.read_text(encoding="utf-8")
        html = re.sub(r"(?i)<!doctype[^>]*>|</?(?:html|head|body)\b[^>]*>", "", html)
        html = re.sub(r'(?i)<link\b[^>]*\bhref="([^"]+\.css)"[^>]*>', lambda x: local(x, "css"), html)
        html = re.sub(r'(?i)<script\b[^>]*\bsrc="([^"]+)"[^>]*>\s*</script>', lambda x: local(x, "js"), html)
        kit = [(STATIC / p).read_text(encoding="utf-8") for p in ("css/tokens.css", "css/modulekit.css", "js/modulekit.js")]
    except UnicodeDecodeError:
        raise ModuleError(say("page_text"))
    if len(html) > MAX_PAGE:
        raise ModuleError(say("page_big", mb=MAX_PAGE >> 20))
    return (f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{CSP}">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<style>{kit[0]}{kit[1]}</style><script>{kit[2]}</script></head><body>{html}</body></html>")


def page(mid) -> dict:
    """Everything the app needs to show MID: the document, its setup questions, its data and its translated strings."""
    row = find(mid, on=True)
    words = texts(row["dir"])
    m = row["manifest"]
    return {"module": public(row), "html": document(row), "texts": words, "setup": localized(m.get("setup") or [], words), "own_start": m["setup_in_page"],
            "fields": {k: localized(v["fields"], words) for k, v in m["data"].items()},
            "data": view(row) if {"data", "timeline"} & set(m["permissions"]) else {"setup": None, "ready": True, "lists": {}, "today": localtz.now().date().isoformat()}}


# ---------------------------------------------------------------- manuals and timed steps

def manuals() -> list:
    """SKILL.md of every module that is on, for the assistant's skill index (core/prompts.py)."""
    return [r["dir"] / r["manifest"]["manual"] for r in live() if "manual" in r["manifest"]]


def confined(d: Path, tmp: str, network: bool) -> str:
    """Seatbelt policy of a module's program: writes only to its temp folder, reads nothing of the user's but its own folder."""
    q = lambda p: '"' + os.path.realpath(str(p)).replace("\\", "\\\\").replace('"', '\\"') + '"'
    return (f"(version 1)(allow default)(deny appleevent-send)(deny file-write*)(deny file-read* (subpath {q(Path.home())}) (subpath {q(folder())}) (subpath {q(jvhome.state())}))"
            f"(allow file-read-metadata)(allow file-read* (subpath {q(d)}) (subpath {q(tmp)}))"
            f'(allow file-write* (subpath {q(tmp)}) (literal "/dev/null"))' + ("" if network else "(deny network*)"))


def run(row, argv, stdin, secs, most) -> str:
    """Run ARGV (a file of the module, then words) as a confined process of its own with STDIN as JSON; what it printed."""
    d, net = row["dir"], "network" in row["manifest"]["permissions"]
    first = d / argv[0]
    with tempfile.TemporaryDirectory(prefix="jv-module-") as tmp:
        cmd = [sys.executable if first.suffix == ".py" else "/bin/sh", str(first), *argv[1:]]
        env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "HOME": tmp, "TMPDIR": tmp, "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONIOENCODING": "utf-8", "MODULE_ID": row["id"], "MODULE_LANG": i18n.lang()}
        told = tempfile.TemporaryFile(dir=tmp)
        told.write(json.dumps(stdin, ensure_ascii=False).encode())
        told.seek(0)
        p = subprocess.Popen([os.environ.get("TENTHLEGION_FENCE_SANDBOX") or "/usr/bin/sandbox-exec", "-p", confined(d, tmp, net), *cmd], cwd=tmp, env=env, stdin=told,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        late = threading.Event()

        def stop():
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        timer = threading.Timer(secs, lambda: (late.set(), stop()))
        timer.start()
        try:
            out = p.stdout.read(most + 1)
            if len(out) <= most:
                p.wait()
        finally:
            timer.cancel()
            stop()
            p.wait()
            p.stdout.close()
            told.close()
    text = out.decode("utf-8", "replace").strip()
    if late.is_set():
        raise ModuleError(say("step_slow", secs=secs))
    if len(out) > most:
        raise ModuleError(say("step_loud", kb=most >> 10))
    if p.returncode:
        raise ModuleError(say("step_failed", exit=p.returncode, text=(text.splitlines() or [""])[-1][:300]))
    return text


def run_step(row, step) -> str:
    """Run one timed step; returns what it says ('' = nothing), raises ModuleError when it fails.
 stdin: given as JSON. stdout: plain text, or on its last line {"say": text, "ops": [data operations]}."""
    text = run(row, step["run"], given(row) if "data" in row["manifest"]["permissions"] else {}, step["timeout_s"], MAX_OUTPUT)
    try:
        told = json.loads((text.splitlines() or [""])[-1])
    except ValueError:
        told = None
    if isinstance(told, dict):
        if told.get("ops"):
            apply(row["id"], told["ops"])
        text = str(told.get("say") or "")
    return text if len(text) <= MAX_SAY else text[:MAX_SAY].rstrip() + "…"


def tick(now=None) -> list:
    """The hourly check: every step that is due runs once; [(name, text)] of those with something to say. Never raises."""
    out, now = [], now or time.time()
    try:
        rows = [r for r in live() if r["manifest"]["steps"]]
        ran = registry()["ran"] if rows else {}
    except Exception:
        log.exception("modules: steps not read")
        return out
    for r in rows:
        for s in r["manifest"]["steps"]:
            key = f"{r['id']}.{s['key']}"
            if now - ran.get(key, 0) < s["every_hours"] * 3600 - 300:      # the round itself drifts by minutes
                continue
            try:
                with editing() as reg:
                    reg["ran"][key] = int(now)
                text = run_step(r, s)
                problem(r["id"], s["key"], "")
                if text:
                    out.append((r["name"], text))
            except Exception as e:
                log.warning("module step %s failed: %s", key, e)
                try:
                    problem(r["id"], s["key"], str(e))
                except Exception:
                    log.exception("module problem not kept")
    return out


# ---------------------------------------------------------------- command line

def pairs(words):
    out = {}
    for w in words:
        k, eq, v = w.partition("=")
        if not eq:
            raise ModuleError(say("pair", text=w))
        out[k] = v
    return out


def data_command(mid, words):
    verb, rest = (words[0], words[1:]) if words else ("", [])
    if not verb:
        return view(find(mid))
    if verb == "setup":
        return apply(mid, [{"op": "setup", "item": pairs(rest)}])
    if verb == "do" and rest:
        return act(mid, rest[0], pairs(rest[1:]))
    if verb == "add" and rest:
        return apply(mid, [{"op": "add", "list": rest[0], "item": pairs(rest[1:])}])
    if verb == "change" and len(rest) > 1:
        return apply(mid, [{"op": "change", "list": rest[0], "id": rest[1], "item": pairs(rest[2:])}])
    if verb == "remove" and len(rest) == 2:
        return apply(mid, [{"op": "remove", "list": rest[0], "id": rest[1]}])
    raise ModuleError(say("ops"))


def describe(r):
    print(f"{r['name']} ({r['id']})" + (f": {r['note']}" if r["note"] else ""))
    print(say("may") if r["permissions"] else say("may_nothing"))
    for i, p in enumerate(r["permissions"], 1):
        print(f"  {i}. {p['text']}")


def main(argv):
    ap = argparse.ArgumentParser(prog="tenthlegionctl module", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    q = sub.add_parser("new"); q.add_argument("id"); q.add_argument("name", nargs="?", default="")
    q = sub.add_parser("check"); q.add_argument("id", nargs="?")
    q = sub.add_parser("enable"); q.add_argument("id"); q.add_argument("--yes", action="store_true")
    q = sub.add_parser("disable"); q.add_argument("id")
    q = sub.add_parser("data"); q.add_argument("id"); q.add_argument("words", nargs="*")
    q = sub.add_parser("run"); q.add_argument("id"); q.add_argument("step")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        rows = installed()
        for r in rows + samples([r["id"] for r in rows]):
            print(f"{r['id']:<20} {say('phase_sample') if r['sample'] else say('phase_' + r['phase']):<14} {r['name']}" + (f"  {r['why']}" if r["why"] else ""))
        print(say("folder", folder=folder()))
    elif a.cmd == "new":
        print(say("made", folder=new(a.id, a.name), id=a.id))
    elif a.cmd == "check":
        rows = [find(a.id)] if a.id else installed()
        bad = 0
        for r in rows:
            why = r["why"] if r["phase"] == "broken" else ""
            try:
                why or document(r)
            except ModuleError as e:
                why = str(e)
            bad += bool(why)
            print(f"{r['id']}: {why or 'OK'}")
        return 1 if bad else 0
    elif a.cmd == "enable":
        r = next((x for x in installed() + samples([x["id"] for x in installed()]) if x["id"] == a.id), None)
        if not r or r["phase"] == "broken":
            raise ModuleError(r["why"] if r else say("none", id=a.id))
        describe(r)
        if not a.yes and not (sys.stdin.isatty() and input(say("ask")).strip().lower() in ("y", "yes")):
            print(say("not_enabled"))
            return 1
        enable(a.id, r["pin"])
        print(say("enabled", name=r["name"]))
    elif a.cmd == "disable":
        disable(a.id)
        print(say("disabled", id=a.id))
    elif a.cmd == "data":
        print(json.dumps(data_command(a.id, a.words), ensure_ascii=False, indent=1))
    elif a.cmd == "run":
        r = find(a.id, on=True)
        s = next((s for s in r["manifest"]["steps"] if s["key"] == a.step), None)
        if not s:
            raise ModuleError(say("no_step", id=a.step))
        print(run_step(r, s))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except ModuleError as err:
        sys.exit(str(err))
