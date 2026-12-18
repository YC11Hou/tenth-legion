#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Preference store: the user's long-term inclinations as structured, versioned records.

The store (skills/preferences/state/preferences.json, git-ignored) is the single source of truth.
PREFERENCES.md is generated from it after every write, so every reader of the markdown keeps working.
Adapters: this CLI (chat absorption via the preferences skill, heartbeat context), the web Memory page.

Record:
 {"id": "", "category": "priority|gating|scope|habits", "rule": "...", "quote": "original words",
 "date": "YYYY-MM-DD", "source": "Discord reply", "scopes": ["timeline-plan",...], "impact": "free text",
 "status": "active|superseded|retired", "superseded_by": "", "supersedes": [""],
 "history": [{"at": iso, "what": "created|edited|retired|superseded", "before": {...}}]}
A newer rule that conflicts with an older one supersedes it: the old record stays (status superseded,
linked to the new one), so the history can be read back but only active rules reach decisions.

 pref_service.py add --category C --rule R [--quote Q] [--source S] [--scope X]... [--impact I] [--supersedes]...
 pref_service.py edit ID [--rule R] [--category C] [--scope X]... [--impact I]
 pref_service.py retire ID [--reason TEXT]
 pref_service.py list [--scope X] [--all] [--json]
 pref_service.py context --scope X [--scope Y]... # active rules for a decision, compact, with ids to cite
 pref_service.py render # rewrite PREFERENCES.md from the store
 pref_service.py import-md # one-time migration from the hand-written PREFERENCES.md
Python 3.9 compatible (the Tenth Legion service imports it).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 the preference file's words in the interface language

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
STORE = Path(os.environ.get("PREF_STORE", jvhome.skill("preferences", "state", "preferences.json")))
MD = Path(os.environ.get("PREF_MD", jvhome.context("PREFERENCES.md")))
TZ = localtz.STORE

CATEGORIES = i18n.Words({c: "prompts.prefs.cat." + c for c in ("priority", "gating", "scope", "habits")})
# Decision points that ask for their preferences; "all" rules reach every one of them.
SCOPES = ["timeline-plan", "timeline", "dispatch", "reminders", "daily-check", "chat", "all"]
SCOPE_HINTS = [(s, i18n.pattern("patterns.prefs.hint." + s))
               for s in ("timeline-plan", "timeline", "reminders", "daily-check", "dispatch", "chat")]
MD_HEAD = i18n.t("prompts.prefs.md_head")
CHAT = i18n.t("server.prefs.source_chat")


class PrefError(Exception):
    pass


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M")


@contextmanager
def locked():
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE.with_suffix(".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "next": 1, "items": []}


def save(db):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STORE.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STORE)
    render(db)


def find(db, pid):
    hit = next((x for x in db["items"] if x["id"] == pid), None)
    if not hit:
        raise PrefError(i18n.t("server.prefs.err.none", id=pid))
    return hit


def guess_scopes(text):
    found = [s for s, pat in SCOPE_HINTS if re.search(pat, text)]
    return found or ["all"]


def add(category, rule, quote="", source=CHAT, scopes=None, impact="", supersedes=(), date=None) -> dict:
    if category not in CATEGORIES:
        raise PrefError(i18n.t("server.prefs.err.category", names=", ".join(CATEGORIES)))
    if not rule.strip():
        raise PrefError(i18n.t("server.prefs.err.empty"))
    bad = [s for s in scopes or [] if s not in SCOPES]
    if bad:
        raise PrefError(i18n.t("server.prefs.err.scope", bad=", ".join(bad), names=", ".join(SCOPES)))
    with locked():
        db = load()
        same = next((x for x in db["items"] if x["status"] == "active" and x["rule"].strip() == rule.strip()), None)
        if same:
            return same
        item = {"id": f"P{db['next']}", "category": category, "rule": rule.strip(), "quote": quote.strip(),
                "date": date or datetime.now(TZ).strftime("%Y-%m-%d"), "source": source,
                "scopes": list(scopes) if scopes else guess_scopes(rule + " " + impact), "impact": impact.strip(),
                "status": "active", "superseded_by": None, "supersedes": [], "history": [{"at": now_iso(), "what": "created"}]}
        for old_id in supersedes:
            old = find(db, old_id)
            old["status"], old["superseded_by"] = "superseded", item["id"]
            old["history"].append({"at": now_iso(), "what": f"superseded by {item['id']}"})
            item["supersedes"].append(old_id)
        db["next"] += 1
        db["items"].append(item)
        save(db)
        return item


def edit(pid, **changes) -> dict:
    with locked():
        db = load()
        item = find(db, pid)
        before = {k: item[k] for k in changes if k in item}
        for k, v in changes.items():
            if v is None:
                continue
            if k == "category" and v not in CATEGORIES:
                raise PrefError(i18n.t("server.prefs.err.category", names=", ".join(CATEGORIES)))
            item[k] = v
        item["history"].append({"at": now_iso(), "what": "edited", "before": before})
        save(db)
        return item


def retire(pid, reason="") -> dict:
    with locked():
        db = load()
        item = find(db, pid)
        item["status"] = "retired"
        item["history"].append({"at": now_iso(), "what": "retired", "reason": reason})
        save(db)
        return item


def active(scopes=None) -> list:
    items = [x for x in load()["items"] if x["status"] == "active"]
    if scopes:
        items = [x for x in items if "all" in x["scopes"] or set(x["scopes"]) & set(scopes)]
    return items


def line(x) -> str:
    tail = i18n.t("prompts.prefs.source_tail") + x["source"] + (i18n.t("prompts.prefs.impact_tail", impact=x["impact"]) if x["impact"] else "")
    return f"- [{x['date']}] `{x['id']}` {x['rule']}{tail}"


def untraced(text) -> str:
    """TEXT without the sources that only name the channel a rule came in by, the same words on nearly every line; a
 source that says more (a time, a place) stays, and so do rule, date, id and impact."""
    tail, sep = i18n.t("prompts.prefs.source_tail"), i18n.t("prompts.prefs.impact_tail", impact="")
    named = re.compile(re.escape(tail) + "(?:" + i18n.pattern("patterns.prefs.channels") + ")(?:(" + re.escape(sep) + ")|$)", re.M)
    return named.sub(lambda m: sep.replace("\u00b7", "\u2014\u2014" if "\u2014\u2014" in tail else "\u2014") if m[1] else "", text)


def context(scopes, known="") -> str:
    """The block a decision step reads before acting: only active rules in its scopes, with ids to cite. A rule whose
 line already stands word for word in KNOWN (the step's own system prompt) is named by its id only."""
    items = active(scopes)
    if not items:
        return ""
    have = {x.strip() for x in known.splitlines()} if known else set()
    rows = [line(x) for x in sorted(items, key=lambda x: x["date"])]
    body = "\n".join(r for r in rows if r not in have)
    dup = [x["id"] for x in sorted(items, key=lambda x: x["date"]) if line(x) in have]
    if dup:
        body = (body + "\n" if body else "") + i18n.t("prompts.prefs.known", ids=", ".join(dup))
    return i18n.t("prompts.prefs.context", scopes=", ".join(scopes), body=body)


def render(db=None):
    db = db or load()
    out = [MD_HEAD]
    for cat, title in CATEGORIES.items():
        out.append(f"## {title}\n")
        items = sorted((x for x in db["items"] if x["status"] == "active" and x["category"] == cat), key=lambda x: x["date"])
        out.extend(line(x) for x in items)
        out.append("")
    fd, tmp = tempfile.mkstemp(dir=MD.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out).rstrip() + "\n")
    os.chmod(tmp, 0o444)   # read-only: a hand edit fails loudly instead of being silently overwritten by the next render
    os.replace(tmp, MD)


MD_LINE = re.compile(r"^- \[(\d{4}-\d{2}-\d{2})\]\s*(.*?)\s*\u2014\u2014\s*(?:" + i18n.pattern("patterns.prefs.source_label")
                     + r")(.*?)(?:\s*\u00b7\s*(?:" + i18n.pattern("patterns.prefs.impact_label") + r")(.*))?$")


def import_md() -> int:
    """Migrate the hand-written PREFERENCES.md (one '- [date] rule -- source: ... / effect: ...' line per rule)."""
    if load()["items"]:
        raise PrefError("store already has records; import-md is a one-time migration")
    titles = {re.split("[\uff08(]", v)[0].split(" ", 1)[1].strip(): k for k, v in CATEGORIES.items()}
    cat, n = None, 0
    for raw in MD.read_text(encoding="utf-8").splitlines():
        if raw.startswith("## "):
            cat = next((k for t, k in titles.items() if t in raw), None)
            continue
        m = MD_LINE.match(raw.strip())
        if m and cat:
            date, rule, source, impact = m.groups()
            add(cat, rule.strip(), source=source.strip(), impact=(impact or "").strip(), date=date,
                scopes=guess_scopes(rule + " " + (impact or "")))
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("add")
    q.add_argument("--category", required=True, choices=list(CATEGORIES)); q.add_argument("--rule", required=True)
    q.add_argument("--quote", default=""); q.add_argument("--source", default=CHAT)
    q.add_argument("--scope", action="append", default=[]); q.add_argument("--impact", default="")
    q.add_argument("--supersedes", action="append", default=[])
    q = sub.add_parser("edit"); q.add_argument("id"); q.add_argument("--rule"); q.add_argument("--category")
    q.add_argument("--scope", action="append"); q.add_argument("--impact")
    q = sub.add_parser("retire"); q.add_argument("id"); q.add_argument("--reason", default="")
    q = sub.add_parser("list"); q.add_argument("--scope", action="append"); q.add_argument("--all", action="store_true")
    q.add_argument("--json", action="store_true")
    q = sub.add_parser("context"); q.add_argument("--scope", action="append", required=True)
    sub.add_parser("render"); sub.add_parser("import-md")
    a = ap.parse_args()
    try:
        if a.cmd == "add":
            x = add(a.category, a.rule, a.quote, a.source, a.scope, a.impact, a.supersedes)
            print(f"recorded {x['id']}: {x['rule']}" + (f" (supersedes {', '.join(x['supersedes'])})" if x["supersedes"] else ""))
        elif a.cmd == "edit":
            x = edit(a.id, rule=a.rule, category=a.category, scopes=a.scope, impact=a.impact)
            print(f"edited {x['id']}: {x['rule']}")
        elif a.cmd == "retire":
            x = retire(a.id, a.reason)
            print(f"retired {x['id']}: {x['rule']}")
        elif a.cmd == "list":
            items = load()["items"] if a.all else active(a.scope)
            if a.scope and a.all:
                items = [x for x in items if "all" in x["scopes"] or set(x["scopes"]) & set(a.scope)]
            print(json.dumps(items, ensure_ascii=False, indent=1) if a.json else
                  "\n".join(f"{x['id']:5} {x['status']:10} [{','.join(x['scopes'])}] {x['rule']}" for x in items))
        elif a.cmd == "context":
            print(context(a.scope))
        elif a.cmd == "render":
            render(); print(f"rendered {MD}")
        elif a.cmd == "import-md":
            print(f"imported {import_md()} rules into {STORE}")
    except PrefError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
