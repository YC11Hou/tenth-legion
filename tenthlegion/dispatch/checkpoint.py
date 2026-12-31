#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Checkpoints of visual work: its draft is looked at while it is a draft.

A draft in a look he had already turned down once stood finished until he asked for it. This module is the agent's side of the rule; the
look itself is overseer/looks.py.

1. Which jobs: a video, poster, cover, interface, deck or picture he will judge by how it looks. mentions is a cheap
 word filter; the checklist call every job makes anyway (supervise.begin) answers `visual` for those, made decides by
 rule when that call failed. A continuation keeps its chain's card. Confined and standing jobs never get one.
2. The contract (system_note): three stages, draft -> prerender -> final; at each the agent registers frame sheets or
 screenshots with `add`, which copies them into STORE at once (the next version overwrites the file). A film is
 registered itself: filmsheet.py takes the frames, every shot as a strip, so movement is seen and none is left out.
3. Code holds the order: `add` refuses a stage whose predecessor has not passed and a picture already judged; denied
 (PreToolUse, through procguard) refuses a formal render or going live before `prerender` passed; lacking keeps the
 supervisor from calling the job done before `final` passed.
 3a. Work asked to look like the system's own (system_asked) is registered with a side-by-side beside the system's own
 app and the source of the look: evidence refuses it without the picture, and when no source file uses the system's
 material. looks.py holds the two against each other before anything else.
4. late: a stage whose time is up, counted only while the job really ran, is for looks.py to ask about.

 checkpoint.py add STAGE IMAGE|FILM... [--note T] [--system SIDE_BY_SIDE] [--made SOURCE] | wait | due STAGE "YYYY-MM-DD HH:MM" --why T | show [JOB]
 checkpoint.py on JOB | off JOB --why T AI Legion only: put a live job under the contract, or take it out
 checkpoint.py plain JOB --why T AI Legion only: this work is not asked to look like the system's own
All state is STORE/index.json under one lock, changed only by edit. Python 3.9 compatible.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz, owner  # noqa: E402
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
import filmsheet  # noqa: E402

STAGES = ("draft", "prerender", "final")
DUE_MIN = {"draft": 45, "prerender": 60, "final": 120}     # minutes of work after the job began / the stage before passed
MAX_SYSTEM = 2              # side-by-side pictures of one registration
MAX_IMAGES = 4              # pictures of one registration; a film is one sheet of frames, not forty files
KEEP_DAYS = 30
WAIT_S = 100                # `wait` answers within one foreground call (waitguard allows 120 s)
PENDING, BACK, PASS, OLD = "pending", "back", "pass", "superseded"
DRAFT_MARK = "CHECKPOINT=draft"     # an agent's own word that a command only makes the next picture to register
_p = lambda name: i18n.pattern("patterns.checkpoint." + name)       # noqa: E731
NOUN = re.compile(_p("noun"), re.I)
MADE = re.compile(_p("made"), re.I)
NOT = re.compile(_p("not_made"), re.I)
LEAD = re.compile(_p("lead"))
META = re.compile(_p("meta"), re.I)
SYSTEM = re.compile(_p("system"), re.I)
NATIVE = re.compile(r"\b(?:UIGlass(?:Container)?Effect|NSGlassEffect(?:Container)?View|GlassEffectContainer|glassEffect|glassProminent|UIBlurEffect|UIVibrancyEffect|NSVisualEffectView"
                    r"|UI(?:Tab|Navigation|Search|Tool)[Bb]ar|NSToolbar|(?:ultraThin|thin|regular|thick|ultraThick)Material)\b|\.buttonStyle\(\.glass")
DRAWN = re.compile(r"backdrop-filter(?!\s*:\s*none)|-apple-visual-effect|CAGradientLayer|CIGaussianBlur|CABackdropLayer")
REMARK = re.compile(r"/\*.*?\*/|(?<!:)//[^\n]*", re.S)
LIVE_CMD = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?push\b|\btenthlegionctl\s+redeploy\b|\bmergeq\.py\s+submit\b|\b(?:wrangler|vercel|netlify)\b.*\bdeploy\b")
WRITES = re.compile(r"(?:ffmpeg|cp|mv|rsync|remotion|manim|blender|render\w*(?:\.\w+)?)$")     # programs whose last file is what they make
WRAPS = re.compile(r"(?:\w+=.*|-.*|nohup|nice|time|exec|env|caffeinate|python3?|node|npx|bash|sh|uv|run)$")
FORMAL = re.compile(_p("formal_path") + r"[^\n]*\.(?:mp4|mov|webm|gif|pptx|pdf)$", re.I)
OUT_FLAG = re.compile(r"(?:^|\s)(?:-o|--out\w*)[=\s]+(\S+)")

ASK = owner.fill("\n\nAlso answer `visual`: true only when what this job makes or changes is something <NAME> will judge by how it "
       "LOOKS: a film or video, poster, cover, picture, avatar, icon, deck, or the look / layout of an interface or page. "
       "False for everything else, also when such a thing is only mentioned: a bug, speed, data or sync behind a page, "
       "downloading or subtitling a video, rules or tools about visual work, research, a written report.")


class Refused(ValueError):
    """A registration that breaks the order; the text tells the agent what to do instead."""


def store() -> Path:
    return Path(os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch")) / "checkpoints"


def index() -> dict:
    try:
        d = json.loads((store() / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"cards": d.get("cards") or {}, "rows": d.get("rows") or [], "refs": d.get("refs") or [], "n": d.get("n") or 0, "days": d.get("days") or {},
            "lines": d.get("lines") or []}


def edit(fn):
    """Read-modify-write the index under the one lock; returns what FN returns."""
    store().mkdir(parents=True, exist_ok=True)
    with open(store() / "lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        d = index()
        out = fn(d)
        tmp = store() / f"index.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, store() / "index.json")
        return out


def mark() -> int:
    """Changes whenever the index does: what the service compares, one stat and nothing else."""
    try:
        return (store() / "index.json").stat().st_mtime_ns
    except OSError:
        return 0


def iso(ts=None) -> str:
    return datetime.fromtimestamp(ts or time.time(), localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- 1. which jobs

def _task(text) -> str:
    return NOT.sub(" ", LEAD.sub(" ", text or ""))


def mentions(text) -> bool:
    """TEXT names something visual at all; only then is the checklist call's answer looked at."""
    return bool(NOUN.search(text or ""))


def made(text) -> bool:
    """By rule: TEXT asks for something visual to be made or changed, and is not about the rules of such work."""
    return bool(MADE.search(_task(text))) and not META.search(_task(text)[:200])


def asks_system(text) -> bool:
    """TEXT asks for the look of the system's own controls or apps."""
    return bool(SYSTEM.search(_task(text)))


def system_asked(k, d=None) -> bool:
    """Whether the work of card K was asked to look like the system's own, in any text its jobs were given."""
    c = (d or index())["cards"].get(k or "")
    if not c or c.get("plain"):
        return False
    for i in [*(c.get("from") or []), *c["jobs"]]:
        try:
            j = json.loads((store().parent / f"{i}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(map(asks_system, [j.get("prompt") or "", *(f.get("text") or "" for f in j.get("followups") or [])])):
            return True
    return False


def able(job) -> bool:
    return not (job.get("confine") or job.get("initiative") or job.get("standing"))


def wants(job, said=None, before=()) -> bool:
    """Whether JOB gets the contract. SAID: the checklist call's answer, None when there is none. BEFORE: the jobs it
 continues, whose words count too: 5980 itself only said "go on with the last round"."""
    texts = [j.get("prompt") or "" for j in (*before, job)]
    if not able(job) or not any(mentions(t) or asks_system(t) for t in texts):
        return False
    return any(made(t) or asks_system(t) and not META.search(_task(t)[:200]) for t in texts) if said is None else bool(said)


# ---------------------------------------------------------------- the card of one chain of jobs

def key_of(job_id, d=None):
    cards = (d or index())["cards"]
    return next((k for k, c in cards.items() if job_id in c["jobs"]), None)


def card(job_id):
    """The card JOB works under, or None (none, or taken off)."""
    d = index()
    c = d["cards"].get(key_of(job_id, d) or "")
    return c if c and not c.get("off") else None


def fresh(job, now, before=()) -> dict:
    return {"job": job["id"], "jobs": [job["id"]], "from": list(before), "project": job.get("project"), "since": now, "frozen": 0.0, "due": {}, "asked": 0}


def begin(job, chain=(), said=None, now=None) -> bool:
    """Put JOB under the contract when it is visual work or continues a job that was; True when it is under it."""
    now = now or time.time()
    before = [j["id"] for j in chain] + [x for x in [(job.get("liveness") or {}).get("from")] if x]
    known = index()
    if not any(key_of(i, known) for i in before + [job["id"]]) and not wants(job, said, chain):
        return False

    def go(d):
        old = next((k for k in (key_of(i, d) for i in [job["id"]] + before[::-1]) if k), None)
        if not old:
            d["cards"][job["id"]] = fresh(job, now, before)
            return True
        c = d["cards"][old]
        if job["id"] not in c["jobs"] and asks_system(job.get("prompt")):
            reopen(d, old, localtz_ts(job["asked"]) if isinstance(job.get("asked"), str) else 0)
        if job["id"] not in c["jobs"]:
            c["jobs"].append(job["id"])
            c.update(job=job["id"], since=now, frozen=0.0, asked=0, due={})
        return not c.get("off")
    return edit(go)


def reopen(d, k, said=0.0):
    """Words on the system look came to card K: what passed before he SAID them, or with no side-by-side, is open again."""
    for r in rows_of(k, d):
        if r["state"] == PASS and (localtz_ts(r["at"]) < said or r.get("system") == []):
            r["state"] = OLD


def joined(job, text, his=False, now=None) -> str:
    """The contract to add to a follow-up that turns a live JOB into visual work, or visual work into work that has to look
 like the system's own; '' when it does neither. HIS: the words are his own, said now."""
    k = key_of(job["id"])
    if able(job) and k and card(job["id"]) and asks_system(text):
        known = system_asked(k)
        edit(lambda d: reopen(d, k, (now or time.time()) if his else 0))
        return "" if known else "\n\n" + i18n.t("prompts.checkpoint.contract_system", tool=tool())
    if not able(job) or k or not (mentions(text) and (made(text) or asks_system(text))):
        return ""
    switch(job, True)
    return "\n\n" + system_note(job)


def switch(job, on, why="", now=None) -> bool:
    """AI Legion's own correction of 1. True when something changed."""
    now = now or time.time()

    def go(d):
        k = key_of(job["id"], d)
        if k:
            was = bool(d["cards"][k].get("off"))
            d["cards"][k].update(off=None if on else {"at": iso(now), "why": why}, since=now, asked=0)
            return was == bool(on)
        if on:
            d["cards"][job["id"]] = fresh(job, now)
        return bool(on)
    return edit(go)


def plain(job, why, now=None):
    """AI Legion's own correction of system_asked."""
    edit(lambda d: d["cards"][key_of(job["id"], d)].update(plain={"at": iso(now), "why": why}) if key_of(job["id"], d) else None)


def rows_of(k, d=None) -> list:
    return [r for r in (d or index())["rows"] if r["card"] == k]


def passed(k, stage, d=None) -> bool:
    """The newest registration of STAGE passed: a later one sent back or still unseen takes an earlier pass away."""
    done = [r["state"] for r in rows_of(k, d) if r["stage"] == stage and r["state"] != OLD]
    return bool(done) and done[-1] == PASS


def stage_now(k, d=None):
    """The first stage not passed yet, None when all are."""
    return next((s for s in STAGES if not passed(k, s, d)), None)


def name(stage) -> str:
    return i18n.t("prompts.checkpoint.stage_" + stage)


# ---------------------------------------------------------------- 2. the contract

def tool() -> str:
    return f"python3 {Path(__file__).resolve()}"


def system_note(job) -> str:
    """The paragraph of a visual job's system prompt; '' for every other job."""
    c = card(job["id"])
    if not c:
        return ""
    d, k = index(), key_of(job["id"])
    at = datetime.fromtimestamp(c["since"] + DUE_MIN["draft"] * 60, localtz.zone()).strftime("%H:%M")
    s = stage_now(k, d)
    where = i18n.t("prompts.checkpoint.where", stage=name(s) if s else "-") if rows_of(k, d) else ""
    return i18n.t("prompts.checkpoint.contract", tool=tool(), at=at, draft=DUE_MIN["draft"], prerender=DUE_MIN["prerender"],
                  final=DUE_MIN["final"], folder=store() / k, mark=DRAFT_MARK, n=MAX_IMAGES) + (
        "\n" + i18n.t("prompts.checkpoint.contract_system", tool=tool()) if system_asked(k, d) else "") + where


# ---------------------------------------------------------------- 3. registering, and the order

def is_image(p) -> bool:
    with open(p, "rb") as fh:
        head = fh.read(12)
    return head.startswith(b"\xff\xd8") or head.startswith(b"\x89PNG") or head[8:12] == b"WEBP"


def evidence(k, system, made) -> tuple:
    """(side-by-side pictures, what the sources in MADE are built of) for a registration of card K; Refused when the work
 has to look like the system's own and either is missing, or none of the sources uses the system's material."""
    asked, files = system_asked(k), [Path(p).expanduser().resolve() for p in system]
    bad = [str(p) for p in files if not p.is_file() or not is_image(p)]
    if bad or len(files) > MAX_SYSTEM:
        raise Refused(i18n.t("prompts.checkpoint.bad_image", files=", ".join(bad) or len(files), n=MAX_SYSTEM))
    if not asked:
        return files, []
    if not files:
        raise Refused(i18n.t("prompts.checkpoint.system_missing", tool=tool()))
    found, native = [], False
    for p in (Path(m).expanduser().resolve() for m in made):
        try:
            text = REMARK.sub(" ", p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            raise Refused(i18n.t("prompts.checkpoint.system_made", file=p)) from None
        own, drawn = (sorted({m.group(0).strip(".(") for m in rx.finditer(text)}) for rx in (NATIVE, DRAWN))
        native = native or bool(own)
        found.append(f"{p.name}: {', '.join(own) or '-'}" + (f" | drawn by hand: {', '.join(drawn)}" if drawn else ""))
    if not native:
        raise Refused(i18n.t("prompts.checkpoint.system_drawn", found="; ".join(found)) if found else i18n.t("prompts.checkpoint.system_made", file="-"))
    return files, found


def add(job_id, stage, images, note="", now=None, system=(), made=(), like=None) -> dict:
    """Register IMAGES (pictures, or the film itself) as STAGE of JOB; they are copied before anything else can overwrite
 them. The same ones again return the row that has them. SYSTEM, MADE: see evidence; LIKE: an earlier row to take
 both from, for what the program registers by itself."""
    now, files = now or time.time(), [Path(p).expanduser().resolve() for p in images]
    if not card(job_id):
        raise Refused(i18n.t("prompts.checkpoint.no_card", job=job_id))
    films = [p for p in files if filmsheet.is_film(p)]
    bad = [str(p) for p in files if not p.is_file() or not (p in films or is_image(p))] + [str(p) for p in films[1:]]
    if bad or not files or len(files) > MAX_IMAGES:
        raise Refused(i18n.t("prompts.checkpoint.bad_image", files=", ".join(bad) or len(files), n=MAX_IMAGES))
    sha = [hashlib.sha256(p.read_bytes()).hexdigest() for p in files]
    beside, parts = ([Path(p) for p in like["system"]], like["made"]) if like else evidence(key_of(job_id), system, made)
    sha += ["system" + hashlib.sha256(p.read_bytes()).hexdigest() for p in beside]
    tag = hashlib.sha256("".join(sorted(sha)).encode()).hexdigest()[:16]
    if not films or any(r["tag"] == tag and r["state"] != OLD for r in rows_of(key_of(job_id))):
        return keep(job_id, stage, files, files, {}, tag, note, now, beside, parts)
    with tempfile.TemporaryDirectory(prefix="tenthlegion-film-") as tmp:
        try:
            cut = filmsheet.sheets(films[0], tmp)
            heard = {"sound": filmsheet.sound(films[0], tmp)} if stage == STAGES[-1] else {}
        except (RuntimeError, OSError, ValueError, filmsheet.subprocess.SubprocessError) as e:
            raise Refused(i18n.t("prompts.checkpoint.bad_film", film=films[0], why=str(e)[:200])) from e
        stills = [p for p in files if p not in films]
        return keep(job_id, stage, files, [p for p, _ in cut] + stills, dict(heard, views=[c for _, c in cut]), tag, note, now, beside, parts)


def keep(job_id, stage, files, pictures, film, tag, note, now, beside=(), parts=()) -> dict:
    """The row of PICTURES, made from the registered FILES; FILM says what is on each of its sheets and what is heard,
 BESIDE is the side-by-side with the system's own app, PARTS what the look is built of."""
    def go(d):
        k = key_of(job_id, d)
        same = next((r for r in reversed(rows_of(k, d)) if r["tag"] == tag and r["state"] != OLD), None)
        if same and same["stage"] == stage:
            return dict(same, again=True)
        onward = same and stage == "final" and same["stage"] == "prerender" and passed(k, "prerender", d)
        # A film's movement and sound are asked of the finished piece only, so it is looked at again there.
        carried = onward and not film and not any(c["state"] == "unclear" for c in (same.get("verdict") or {}).get("checks") or [])
        if same and not onward:
            raise Refused(i18n.t("prompts.checkpoint.seen_before", stage=name(same["stage"])))
        want = next((s for s in STAGES[:STAGES.index(stage)] if not passed(k, s, d)), None)
        if want:
            raise Refused(i18n.t("prompts.checkpoint.order", want=name(want), stage=name(stage)))
        d["n"] += 1
        folder = store() / k
        folder.mkdir(parents=True, exist_ok=True)
        put = lambda p, i: str(shutil.copyfile(p, folder / f"{iso(now)[11:16].replace(':', '')}-{stage}-{d['n']}-{i}{p.suffix.lower()}"))     # noqa: E731
        kept, own = [put(p, i) for i, p in enumerate(pictures, 1)], [put(p, f"system{i}") for i, p in enumerate(beside, 1)]
        for r in rows_of(k, d):                     # one look at the newest, never at what it replaced
            if r["stage"] == stage and r["state"] == PENDING:
                r["state"] = OLD
        row = {"id": f"C{d['n']}", "card": k, "job": job_id, "stage": stage, "images": kept, "src": [str(p) for p in files], "tag": tag,
               "note": note[:400], "at": iso(now), "state": PASS if carried else PENDING, "tries": 0, "system": own, "made": list(parts), **film}
        if carried:                                 # went live exactly as it passed: no second look at one picture
            row["verdict"] = dict(same["verdict"], carried=same["id"])
        d["rows"].append(row)
        d["cards"][k].update(since=now, asked=0)
        prune(d, now)
        return row
    return edit(go)


def prune(d, now):
    """Drop chains nobody registered anything on for KEEP_DAYS; a version he approved or refused keeps its own copy."""
    last = {k: max([c["since"]] + [localtz_ts(r["at"]) for r in rows_of(k, d)]) for k, c in d["cards"].items()}
    for k in [k for k, t in last.items() if now - t > KEEP_DAYS * 86400]:
        d["cards"].pop(k)
        d["rows"] = [r for r in d["rows"] if r["card"] != k]
        shutil.rmtree(store() / k, ignore_errors=True)


def localtz_ts(s) -> float:
    return datetime.fromisoformat(s).replace(tzinfo=localtz.STORE).timestamp()


def set_due(job_id, stage, at, why, now=None) -> dict:
    """The agent names another time for STAGE; returns the move, `min` by the clock alone: looks.chase, which knows how long
 the job stood frozen, takes that out before anything is said."""
    now = now or time.time()
    ts = datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=localtz.zone()).timestamp()

    def go(d):
        c = d["cards"].get(key_of(job_id, d) or "")
        if not c or c.get("off"):
            raise Refused(i18n.t("prompts.checkpoint.no_card", job=job_id))
        was = due_at(c, stage)
        c["due"][stage] = ts
        c["asked"] = 0
        moved = {"stage": stage, "min": int((ts - was) // 60), "was": was, "to": ts, "why": why[:200], "at": iso(now)}
        c["moved"] = moved
        return moved
    return edit(go)


def promised(k, ts):
    """The finished piece of card K is due when he was told it comes (overseer/promises.py): one clock, no line about it."""
    edit(lambda d: d["cards"][k]["due"].update(final=ts) if k in d["cards"] and d["cards"][k]["due"].get("final") != ts else None)


def due_at(c, stage) -> float:
    return c["due"].get(stage) or c["since"] + DUE_MIN[stage] * 60


def late(k, c, frozen, now, d=None) -> float:
    """Seconds stage_now of card K is overdue, 0 when not; FROZEN: seconds its job stood paused so far (not counted).
 Nothing is overdue while a registration waits for its look."""
    s = stage_now(k, d)
    if c.get("off") or not s or any(r["state"] == PENDING for r in rows_of(k, d)):
        return 0
    return max(0.0, now - due_at(c, s) - max(0.0, frozen - c.get("frozen", 0.0)))


def formal(command) -> bool:
    """COMMAND takes the piece out of the workshop: pushes, deploys, or writes a film / deck under a delivery name."""
    bare = re.sub(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", " ", command, flags=re.S)
    if LIVE_CMD.search(bare):
        return True
    for part in re.split(r"[;&|\n]+|\$\(", bare):
        words = [w.strip("'\"") for w in re.split(r"\s\d?>", part)[0].split()]
        prog = next((w for w in words if not WRAPS.match(w)), "")
        outs = OUT_FLAG.findall(part) + (words[-1:] if WRITES.match(prog.rsplit("/", 1)[-1]) else [])
        if any(FORMAL.search(o.strip("'\"")) for o in outs):
            return True
    return False


def denied(command, job_id):
    """Why COMMAND may not run in JOB now, or None: a formal render or going live before `prerender` has passed."""
    if not job_id or DRAFT_MARK in command or not (store() / "index.json").exists() or not formal(command):
        return None
    d = index()
    k = key_of(job_id, d)
    if not k or d["cards"][k].get("off") or passed(k, "prerender", d):
        return None
    s = stage_now(k, d)
    wait = any(r["state"] == PENDING for r in rows_of(k, d))
    return i18n.t("prompts.checkpoint.denied_wait" if wait else "prompts.checkpoint.denied", stage=name(s), tool=tool(), step=s, mark=DRAFT_MARK)


def settled(job_id, timeout=300, every=3) -> bool:
    """Wait until no registration of JOB is pending; False when one still is after TIMEOUT."""
    end = time.time() + timeout
    while any(r["state"] == PENDING for r in rows_of(key_of(job_id))):
        if time.time() >= end:
            return False
        time.sleep(every)
    return True


def lacking(job_id) -> str:
    """What JOB still owes before it can be called done, '' when nothing (or it is no visual work)."""
    if not card(job_id):
        return ""
    k = key_of(job_id)
    s = stage_now(k)
    if not s:
        return ""
    last = next((r for r in reversed(rows_of(k)) if r["stage"] == s), None)
    if last and last["state"] == BACK:
        return i18n.t("prompts.checkpoint.owes_back", stage=name(s), why=(last.get("verdict") or {}).get("summary") or "")
    return i18n.t("prompts.checkpoint.owes_look" if last and last["state"] == PENDING else "prompts.checkpoint.owes", stage=name(s), tool=tool(), step=s)


# ---------------------------------------------------------------- CLI

def row_text(r, all_=False) -> str:
    v = r.get("verdict") or {}
    return f"{r['id']} {r['stage']} {r['at'][5:16].replace('T', ' ')} {r['state']}" + (f": {v.get('summary')}" if v else "") + "".join(
        f"\n  - {f['shown']} -> {f['fix']}" for f in v.get("findings") or [] if all_ or f.get("must")) + "".join(
        "\n  " + i18n.t("prompts.looks.row", name=i18n.t("prompts.looks.check_" + c["item"]), state=i18n.t("prompts.looks.state_" + c["state"]),
                        where=c["where"], seen=c["seen"]).rstrip(" :\uff1a") for c in (v.get("system") or []) + (v.get("checks") or []) if all_)


def show(job_id=None) -> str:
    d, out = index(), []
    for k, c in d["cards"].items():
        if job_id and job_id not in c["jobs"]:
            continue
        s = stage_now(k, d)
        out.append(f"{k} {c['project']}" + (" (off)" if c.get("off") else f": next {s or '-'}") + "".join("\n" + row_text(r) for r in rows_of(k, d)))
    return "\n".join(out) or "no visual job"


def main(argv=None) -> int:
    me = os.environ.get("DISPATCH_JOB")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("add"); q.add_argument("stage", choices=STAGES); q.add_argument("image", nargs="+"); q.add_argument("--note", default="")
    q.add_argument("--system", action="append", default=[], metavar="IMAGE"); q.add_argument("--made", action="append", default=[], metavar="SOURCE")
    sub.add_parser("wait")
    q = sub.add_parser("due"); q.add_argument("stage", choices=STAGES); q.add_argument("at"); q.add_argument("--why", required=True)
    sub.add_parser("show").add_argument("job", nargs="?")
    for c in ("on", "off"):
        q = sub.add_parser(c); q.add_argument("job"); q.add_argument("--why", default="")
    q = sub.add_parser("plain"); q.add_argument("job"); q.add_argument("--why", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd in ("add", "wait", "due") and not me:
            raise Refused("only inside a dispatched job (DISPATCH_JOB)")
        if a.cmd == "add":
            r = add(me, a.stage, a.image, a.note, system=a.system, made=a.made)
            print(i18n.t("prompts.checkpoint.again" if r.get("again") else "prompts.checkpoint.added", row=row_text(r), tool=tool()))
        elif a.cmd == "wait":
            settled(me, WAIT_S)
            print("\n".join(row_text(r, True) for r in rows_of(key_of(me))[-1:]) or "nothing registered")
        elif a.cmd == "due":
            print(json.dumps(set_due(me, a.stage, a.at, a.why), ensure_ascii=False))
        elif a.cmd == "show":
            print(show(a.job))
        else:
            if me:
                raise Refused("only AI Legion puts a job under the contract or takes it out")
            import dispatch
            job = dispatch.read_job(a.job)
            if a.cmd == "plain":
                plain(job, a.why)
            elif switch(job, a.cmd == "on", a.why) and a.cmd == "on" and job["status"] in dispatch.LIVE:
                dispatch.follow(a.job, system_note(job))
            print(show(a.job))
    except (Refused, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
