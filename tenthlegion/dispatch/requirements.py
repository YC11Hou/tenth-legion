#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Requirements roll-up: before any work starts, gather everything the user has ever required of this matter and of matters like it.

Why: an agent once re-issued a
code the user had already scanned, a reminder was built after the user said authorization succeeded, and the confirmation mail went out with no proof
screenshot, each one a rule he had given before on this or a like matter.

One retrieval, no model calls, used by four callers:
 1. dispatch.work: the job's "full requirements list for this matter" goes into the agent's system prompt (block), kept on the job record;
 2. supervise: the checklist and the verdict check every applicable item; code backstop for the proof-less confirmation
 mail (violations);
 3. core/chat.envelope: Tenth Legion's own reply / relay gets a short list for the matter in his message (chat_note);
 4. lessons: every correction lands in a retrievable place: LESSONS units are indexed by kind; one that no kind or
 keyword reaches is flagged (unindexed) and the session adds it here with `add --kinds --keywords`.

Sources, each item cited by its own id: kind rules (requirements.base.json, K-*), the library of rules added from
corrections (tenthlegion/state/requirements.json, R<n>), PREFERENCES (P<n>), LESSONS (G<k>.<n> / L<n>), and the user's own
quoted words in earlier dispatches on this matter (job id + time).

 python3 tenthlegion/dispatch/requirements.py show "<task text>" [--project P]
 python3 tenthlegion/dispatch/requirements.py add --rule "..." --kinds mail,confirm [--keywords kw1,kw2] --source " "
 python3 tenthlegion/dispatch/requirements.py list | unindexed
"""
from __future__ import annotations

import argparse
import fcntl
import functools
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
WORKSPACE = TENTHLEGION.parent
STATE = jvhome.state()
BASE = HERE / "requirements.base.json"
STORE = Path(os.environ.get("TENTHLEGION_REQUIREMENTS") or STATE / "requirements.json")
LESSONS = jvhome.context("LESSONS.md")
JOBS = Path(os.environ.get("DISPATCH_STATE") or STATE / "dispatch")
PREFS_DIR = WORKSPACE / "skills" / "preferences"

JOB_DAYS = 21          # earlier dispatches looked at for his words
MAX = {"prefs": 10, "lessons": 6, "said": 8}
CHAT_MAX = 6

# Matter kinds: one regex each, run over the task and over every candidate rule.
KINDS = {
    "mail": (i18n.t("prompts.requirements.kind_mail"), i18n.pattern("patterns.requirements.kind_mail")),
    "confirm": (i18n.t("prompts.requirements.kind_confirm"), i18n.pattern("patterns.requirements.kind_confirm")),
    "submit": (i18n.t("prompts.requirements.kind_submit"), i18n.pattern("patterns.requirements.kind_submit")),
    "proof": (i18n.t("prompts.requirements.kind_proof"), i18n.pattern("patterns.requirements.kind_proof")),
    "login": (i18n.t("prompts.requirements.kind_login"), i18n.pattern("patterns.requirements.kind_login")),
    "reminder": (i18n.t("prompts.requirements.kind_reminder"), i18n.pattern("patterns.requirements.kind_reminder")),
    "time": (i18n.t("prompts.requirements.kind_time"), i18n.pattern("patterns.requirements.kind_time")),
    "outward": (i18n.t("prompts.requirements.kind_outward"), i18n.pattern("patterns.requirements.kind_outward")),
    "report": (i18n.t("prompts.requirements.kind_report"), i18n.pattern("patterns.requirements.kind_report")),
    "probability": (i18n.t("prompts.requirements.kind_probability"), i18n.pattern("patterns.requirements.kind_probability")),
    "payment": (i18n.t("prompts.requirements.kind_payment"), i18n.pattern("patterns.requirements.kind_payment")),
    "code": (i18n.t("prompts.requirements.kind_code"), i18n.pattern("patterns.requirements.kind_code")),
}
INHERIT = {"mail", "confirm", "submit", "proof", "login", "reminder", "time", "outward"}   # steps of one matter
KIND_RX = {k: re.compile(rx, re.I) for k, (_, rx) in KINDS.items()}
STOP = set(i18n.pattern("patterns.requirements.stop"))
LATIN_STOP = {"with", "that", "this", "from", "have", "tenthlegion", "the", "and", "for", "python3", "true", "false"}
SAID_RX = (re.compile(r"(?:" + i18n.pattern("patterns.requirements.said_word") + r")[^\u300c\n]{0,24}\u300c([^\u300c\u300d]{4,240})\u300d"),
           re.compile(owner.rx() + r" (?:" + i18n.pattern("patterns.outward.said_label") + r")[:\uff1a]\s*([^\n]{4,240})"))


# ---------------------------------------------------------------- text features

@functools.lru_cache(maxsize=4096)
def kinds(text) -> list:
    return [k for k, rx in KIND_RX.items() if rx.search(text or "")]


@functools.lru_cache(maxsize=4096)
def terms(text) -> frozenset:
    """Chinese bigrams without function characters, plus Latin words: what two texts share about the matter."""
    out = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text or ""):
        out.update(b for b in (run[i:i + 2] for i in range(len(run) - 1)) if not set(b) & STOP)
    out.update(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", text or "") if w.lower() not in LATIN_STOP)
    return frozenset(out)


def _short(text, n=220) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


# ---------------------------------------------------------------- sources

def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def rules() -> list:
    """Kind rules (base) and library rules (added from corrections): {id, kinds, keywords, rule, source}."""
    out = []
    for r in (_read_json(BASE, {}).get("rules") or []) + (_read_json(STORE, {}).get("rules") or []):
        if r.get("status", "active") == "active" and r.get("rule"):
            out.append({"id": r["id"], "kinds": list(r.get("kinds") or []), "keywords": list(r.get("keywords") or []),
                        "rule": r["rule"], "source": owner.fill(r.get("source", ""))})
    return out


def prefs() -> list:
    try:
        sys.path.insert(0, str(PREFS_DIR))
        import pref_service  # noqa: E402
        return [{"id": x["id"], "text": x["rule"]} for x in pref_service.active()]
    except Exception:                    # noqa: BLE001 (a broken store never stops a dispatch)
        return []


def lesson_units(path=None) -> list:
    """LESSONS.md section 3 as citable units: numbered items inside a G group and single
 L entries."""
    try:
        text = Path(path or LESSONS).read_text(encoding="utf-8")
    except OSError:
        return []
    units, group, cur = [], None, None
    for line in text.splitlines():
        m = re.match(r"^### (G\d+|L\d+)\b", line)
        if m:
            group, cur = m.group(1), None
            if group.startswith("L"):
                cur = {"id": group, "text": line[4:]}
                units.append(cur)
            continue
        if line.startswith("## "):
            group, cur = None, None
            continue
        if not group:
            continue
        m = re.match(r"^(\d+)\. (.*)", line)
        if m and group.startswith("G"):
            cur = {"id": f"{group}.{m.group(1)}", "text": m.group(2)}
            units.append(cur)
        elif cur is not None and line.strip():
            cur["text"] += "\n" + line.strip()
    return units


def _job_files(days=JOB_DAYS, now=None):
    since = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y%m%d")
    try:
        names = os.listdir(JOBS)
    except OSError:
        return []
    return [JOBS / n for n in sorted(names) if n.startswith("J") and n.endswith(".json") and n[1:9] >= since]


_JOBS = {}     # path -> (mtime, record, text, terms): a long-lived service reads each job file once per change


def _job(p):
    try:
        mt = p.stat().st_mtime_ns
    except OSError:
        return {}, "", set()
    hit = _JOBS.get(p)
    if hit and hit[0] == mt:
        return hit[1:]
    j = _read_json(p, {})
    body = "\n".join([j.get("prompt") or ""] + [f.get("text") or "" for f in j.get("followups") or []])
    quotes = [" ".join(m.group(1).split()) for rx in SAID_RX for m in rx.finditer(body)]
    _JOBS[p] = (mt, {"project": j.get("project"), "quotes": quotes, "kinds": set(kinds(body))}, body, terms(body))
    return _JOBS[p][1:]


def _matter_jobs(text, project=None, exclude=(), now=None, overlap=12):
    """Earlier dispatches on this matter: same project, or sharing at least OVERLAP of its terms; (job id, record)."""
    want = terms(text)
    for p in _job_files(now=now):
        if p.stem in exclude:
            continue
        j, body, have = _job(p)
        if body and ((project and j.get("project") == project and len(want & have) >= 8)
                     or len(want & have) >= overlap):
            yield p.stem, j, body


def earlier_kinds(text, project=None, exclude=(), now=None, days=3) -> set:
    """Kinds of the same matter's earlier steps in the last DAYS (e.g. the QR login before a confirmation mail):
 their rules still bind the step at hand."""
    out = set()
    for jid, j, body in _matter_jobs(text, project, exclude, now, overlap=30):
        if project and j.get("project") != project:
            continue
        try:
            age = ((now or datetime.now()) - datetime.strptime(jid[1:9], "%Y%m%d")).days
        except ValueError:
            continue
        if age <= days:
            out.update(j["kinds"])
    return out & INHERIT


def said_before(text, project=None, exclude=(), now=None) -> list:
    """the user's quoted words in earlier dispatches on this matter (same project or sharing the matter's terms),
 best match first: {id: job id, at, text}."""
    want, out, seen = terms(text), [], set()
    for jid, j, body in _matter_jobs(text, project, exclude, now):
        same = bool(project) and j.get("project") == project
        for s in j["quotes"]:
            key = re.sub(r"\W", "", s)[:60]
            if key in seen:
                continue
            seen.add(key)
            score = len(want & terms(s)) + (3 if same else 0)
            out.append({"id": jid, "at": f"{jid[5:7]}/{jid[7:9]}", "text": s, "score": score})
    out.sort(key=lambda x: (x["score"], x["id"]), reverse=True)
    return [x for x in out if x["score"] >= 4]


# ---------------------------------------------------------------- gather

@functools.lru_cache(maxsize=8)
def _idf_of(docs):
    return _idf(docs)


def _idf(docs):
    df = {}
    for d in docs:
        for t in d:
            df[t] = df.get(t, 0) + 1
    n = max(len(docs), 1)
    return {t: math.log((n + 1) / (c + 0.5)) for t, c in df.items()}


def _rank(items, key, want, want_kinds, idf, top, floor):
    """Items sharing a kind with the matter and enough of its rarer words (idf-weighted), best first."""
    scored = []
    for it in items:
        txt = it[key]
        shared = set(kinds(txt)) & want_kinds
        words = sum(idf.get(t, 0) for t in terms(txt) & want)
        score = words + 2.5 * len(shared)
        if shared and words >= floor * 0.6 and score >= floor:
            scored.append((score, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [it for _, it in scored[:top]]


def _best_part(text, want, n=260) -> str:
    """The paragraph of a long lesson that is about this matter (its first one if none is)."""
    parts = [p for p in text.split("\n") if p.strip()]
    best = max(parts, key=lambda p: len(terms(p) & want)) if parts else text
    return _short(best if len(terms(best) & want) >= 3 else parts[0], n)


def gather(text, project=None, exclude=(), now=None, jobs=True) -> dict:
    """Everything required of this matter: {kinds, rules, prefs, lessons, said}. JOBS=False skips the earlier
 dispatches (Tenth Legion's reply path: no file scan in front of every message)."""
    want_kinds = set(kinds(text))
    want = terms(text)
    low = (text or "").lower()
    earlier = (earlier_kinds(text, project, exclude, now) - want_kinds) if jobs else set()
    picked = [dict(r, earlier=not set(r["kinds"]) & want_kinds) for r in rules()
              if set(r["kinds"]) & (want_kinds | earlier) or any(k and k.lower() in low for k in r["keywords"])]
    picked.sort(key=lambda r: r["earlier"])
    ps, ls = prefs(), lesson_units()
    idf = _idf_of(tuple(terms(p["text"]) for p in ps) + tuple(terms(u["text"]) for u in ls))
    cited = set(re.findall(r"\bP\d+\b", " ".join(r["source"] + " " + r["rule"] for r in picked if not r["earlier"])))
    linked = [p for p in ps if p["id"] in cited]
    found = [p for p in _rank(ps, "text", want, want_kinds, idf, MAX["prefs"], 15.0) if p["id"] not in cited]
    return {"kinds": [k for k in KINDS if k in want_kinds], "earlier": [k for k in KINDS if k in earlier], "rules": picked,
            "prefs": (found + linked)[:MAX["prefs"]],
            "lessons": _rank(ls, "text", want, want_kinds, idf, MAX["lessons"], 14.0),
            "said": said_before(text, project, exclude, now)[:MAX["said"]] if jobs else []}


def items(g) -> list:
    """The flat checklist kept on the job record and checked by the supervisor: {id, text, src}."""
    out = [{"id": r["id"], "text": r["rule"], "src": "rule"} for r in g["rules"]]
    out += [{"id": p["id"], "text": _short(p["text"], 200), "src": "pref"} for p in g["prefs"]]
    out += [{"id": u["id"], "text": _short(u["text"].split("\n")[0], 200), "src": "lesson"} for u in g["lessons"]]
    out += [{"id": f"{s['id']}", "text": i18n.t("prompts.requirements.said_item", at=s['at'], _short=_short(s['text'], 180)), "src": "said"} for s in g["said"]]
    return out


HEAD = i18n.t("prompts.requirements.head")
INFER = (i18n.t("prompts.requirements.infer"))


def block(g, text="", full="") -> str:
    """The section put into the agent's system prompt. A preference FULL (the preferences block below it) spells out is
 only named here: the cut copy said less than the one it repeated."""
    if not (g["rules"] or g["prefs"] or g["lessons"] or g["said"]):
        return ""
    want = terms(text)
    labels = i18n.t("prompts.requirements.join").join(KINDS[k][0] for k in g["kinds"]) or i18n.t("prompts.requirements.no_kind")
    more = i18n.t("prompts.requirements.join").join(KINDS[k][0] for k in g.get("earlier") or [])
    out = [HEAD, i18n.t("prompts.requirements.kinds", labels=labels) + (i18n.t("prompts.requirements.earlier", more=more) if more else ""), INFER]
    if g["rules"]:
        out.append(i18n.t("prompts.requirements.h1"))
        out += [i18n.t("prompts.requirements.rule", i=i, id=r['id'], rule=r['rule'], source=r['source'], v5=i18n.t("prompts.requirements.earlier_src") if r.get('earlier') else '')
                for i, r in enumerate(g["rules"], 1)]
    if g["prefs"]:
        out.append(i18n.t("prompts.requirements.h2"))
        out += [f"{i}. [{p['id']}] {i18n.t('prompts.requirements.below') if p['text'] in full else _short(p['text'], 260)}" for i, p in enumerate(g["prefs"], 1)]
    if g["lessons"]:
        out.append(i18n.t("prompts.requirements.h3"))
        out += [f"{i}. [{u['id']}] {_best_part(u['text'], want)}" for i, u in enumerate(g["lessons"], 1)]
    if g["said"]:
        out.append(i18n.t("prompts.requirements.h4"))
        out += [i18n.t("prompts.requirements.said_row", i=i, at=s['at'], _short=_short(s['text'], 200), id=s['id']) for i, s in enumerate(g["said"], 1)]
    return "\n".join(out)


def for_job(job, full="") -> dict:
    """The job's requirement record: what block and the supervisor use."""
    text = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    g = gather(text, job.get("project"), exclude={job.get("id")})
    return {"kinds": g["kinds"], "earlier": g["earlier"], "items": items(g), "block": block(g, text, full)}


def warm():
    """Fill the per-text caches off the reply path (the first lookup costs ~0.5 s cold)."""
    try:
        gather(i18n.t("prompts.requirements.warm"), jobs=False)
    except Exception:                    # noqa: BLE001
        pass


def chat_note(text) -> str:
    """Short list for Tenth Legion's own reply / relay on this matter; "" when nothing specific applies."""
    g = gather(text, jobs=False)
    if not g["kinds"] and not g["rules"]:
        return ""
    rows = [f"[{r['id']}] {_short(r['rule'], 120)}" for r in g["rules"]][:CHAT_MAX]
    ids = [p["id"] for p in g["prefs"]] + [u["id"] for u in g["lessons"]]
    if not rows and not ids:
        return ""
    return (i18n.t("prompts.requirements.chat_head")
            + "\n".join(f"- {r}" for r in rows) + (i18n.t("prompts.requirements.chat_ids", join=i18n.t("prompts.requirements.join").join(ids)) if ids else "") + i18n.t("prompts.requirements.chat_tail"))


# ---------------------------------------------------------------- supervisor backstop

MAIL_WRITE = ("mcp__mail__mail_create_reply_draft", "mcp__mail__mail_create_draft", "mcp__mail__mail_update_draft")


def mail_calls(log) -> list:
    """(tool name, input) of every mail MCP write the main agent made in this job (stream-json log)."""
    out = []
    try:
        lines = Path(log).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") != "assistant" or ev.get("parent_tool_use_id"):
            continue
        for c in (ev.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use" and str(c.get("name", "")).startswith("mcp__mail__"):
                out.append((c["name"], c.get("input") or {}))
    return out


def violations(job, log) -> list:
    """Requirement items this job's evidence shows broken, checked in code: a confirmation mail (K-confirm-1) whose
 mail writes carry no embedded / attached proof image."""
    rec = job.get("requirements") or {}
    if "confirm" not in (rec.get("kinds") or []):
        return []
    calls = mail_calls(log)
    writes = [inp for name, inp in calls if name in MAIL_WRITE]
    if not writes:
        return []
    proof = any(inp.get("inline_images") or inp.get("attachments") for inp in writes)
    if proof:
        return []
    sent = any(name == "mcp__mail__mail_send_draft" for name, _ in calls)
    return [i18n.t("prompts.requirements.k_confirm")
            + (i18n.t("prompts.requirements.k_confirm_sent") if sent
               else i18n.t("prompts.requirements.k_confirm_draft"))]


# ---------------------------------------------------------------- lessons loop

def _digest(text) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def lesson_digests(path=None) -> dict:
    return {u["id"]: _digest(u["text"]) for u in lesson_units(path)}


def unindexed(before=None, path=None) -> list:
    """Lesson units (new or changed since BEFORE, all when None) that no kind regex reaches and no library rule cites:
 a later matter of the same kind would never bring them up."""
    cited = " ".join(r["source"] + " " + r["id"] for r in rules())
    out = []
    for u in lesson_units(path):
        if before is not None and before.get(u["id"]) == _digest(u["text"]):
            continue
        if kinds(u["text"]) or re.search(rf"\b{re.escape(u['id'])}\b", cited):
            continue
        out.append(u["id"])
    return out


INDEX_NUDGE = ("[Runtime requirements backstop: the lesson(s) {ids} you just recorded match no matter kind, so a later "
               "matter like this one would not bring them up. Add each to the requirements library now: `python3 "
               "tenthlegion/dispatch/requirements.py add --rule \"<the rule>\" --kinds <" + ",".join(KINDS) + "> "
               "--keywords <matter words> --source \"<L / G id> <his words' time>\"`, then reply NO_REPLY.]")


# ---------------------------------------------------------------- library store

def _locked():
    STORE.parent.mkdir(parents=True, exist_ok=True)
    f = open(STORE.with_suffix(".lock"), "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def add(rule, kinds_=(), keywords=(), source="") -> dict:
    bad = [k for k in kinds_ if k not in KINDS]
    if bad:
        raise ValueError(f"unknown kinds {bad}; one of {list(KINDS)}")
    if not kinds_ and not keywords:
        raise ValueError("give --kinds or --keywords, else no later matter can find this rule")
    with _locked():
        db = _read_json(STORE, {"rules": []})
        for r in db["rules"]:
            if r.get("status", "active") == "active" and " ".join(r["rule"].split()) == " ".join(rule.split()):
                return r
        n = 1 + max((int(r["id"][1:]) for r in db["rules"] if re.fullmatch(r"R\d+", r["id"])), default=0)
        item = {"id": f"R{n}", "kinds": list(kinds_), "keywords": list(keywords), "rule": rule.strip(),
                "source": source, "added": datetime.now().strftime("%Y-%m-%d %H:%M"), "status": "active"}
        db["rules"].append(item)
        fd, tmp = tempfile.mkstemp(dir=STORE.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STORE)
        return item


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("text")
    s.add_argument("--project")
    a_ = sub.add_parser("add")
    a_.add_argument("--rule", required=True)
    a_.add_argument("--kinds", default="")
    a_.add_argument("--keywords", default="")
    a_.add_argument("--source", default="")
    sub.add_parser("list")
    sub.add_parser("unindexed")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        t0 = time.time()
        g = gather(a.text, a.project)
        print(block(g, a.text) or i18n.t("server.requirements.none"))
        print(f"\n({time.time() - t0:.2f}s)", file=sys.stderr)
    elif a.cmd == "add":
        split = lambda s: [x.strip() for x in re.split(r"[,\uff0c\u3001]", s) if x.strip()]    # noqa: E731
        print(json.dumps(add(a.rule, split(a.kinds), split(a.keywords), a.source), ensure_ascii=False))
    elif a.cmd == "list":
        for r in rules():
            print(f"[{r['id']}] ({','.join(r['kinds'])}{' | ' + ','.join(r['keywords']) if r['keywords'] else ''}) "
                  f"{r['rule']}")
    else:
        print("\n".join(unindexed()) or i18n.t("server.requirements.all_indexed"))


if __name__ == "__main__":
    main()
