# SPDX-License-Identifier: MIT
"""What AI Legion told him he would get and when: kept on record, handed over when it lands, its lateness said in time.

A chat session only moves when he writes. At he was told a film would come at 15:10; it landed at 15:21
and lay there until he asked at 15:47. Here the program holds the word, not the session:

1. listen: every new AI Legion line of the chat log (plus heard: channels without one) that names a time and a handing
 over goes to one small model call; code checks that the quote stands in the line and the clock in the quote. A line
 that moves the time of an open promise updates it. No answer from the model three times: by_rule.
2. The place: files the job was told to make, found in its task and supplements; none there, the job is told once to
 put the piece into the promise's own folder. The checkpoint `final` falls due at the promised time (one clock).
3. land: a file counts once it is new, whole (whole) and held open by nobody. It is sent to the conversation he was
 told in. Work under a checkpoint is registered for its look at that moment; the look may hold the piece back only
 while it is still early. One that is late already goes out at once, the look running beside it.
4. look_ahead: LEAD_S before the time the real state is read; what cannot make it is said then, with the new time and
 the reason. At the time itself something is always said: rule needs neither the model nor the network. Work left
 to a timed dispatch counts as work (timed): its start is the reason until it fires, then its job is bound.
 What is no such thing is no piece: a wallpaper is never kept by a PDF (kinds_of, suits, covered), and nothing
 a job leaves counts once its own report says it did not make the piece (unmade); that is said late instead.
5. One piece once: its SHA-1 is compared with every file the chat already shows, and unsent takes a piece sent from
 here out of a report that attaches it again.
 In his test or interview (M0032, the whole beat slept's 17:35 passed in silence and the new time
 came at 17:54) the beat goes on for this alone: hush writes the later time into the chat, its push waits with the
 others (link/notify.py), nothing is started; one planned is told minutes before it begins.
 A day or a part of it is a time too ("tonight", was heard and then dropped for want of a clock):
 code, not the model, says when it is over (day_time). A piece nobody makes becomes a matter of the ledger (owed).
6. verdict_of: before a word about R being late or moved, before its work is given out again and before it is settled,
 the newest chat and files say whether he has it: a file (handed), or words that it is in use, live or sent. Not clear is looked into first (owing), never called late.
7. An answer that only names a time settles nothing in the ledger: bind keeps the requirement open, paid meets it
 when the piece is in the chat.

tick is called on the standing keeper's beat (core/ops.promise_tick), never on the event loop; whatever takes longer
than a moment runs in SPAWN. State: <overseer>/promises.json under its own lock, changed only by edit. Python 3.9.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from core import i18n, localtz

from . import ledger, view

LEAD_S = 300                    # the real state is read this long before the promised time
STEADY_S, PLAIN_S = 4, 15       # unchanged this long; a kind whose end cannot be checked needs longer
BUSY_S = 40                     # a turn going on in the conversation may be sending the piece itself: waited for at most this
TRIES, RETRY_S = 3, 20
STEP_MIN = 10                   # a new time is at least this far away, more with every slip
SLIPS_MAX = 2                   # moved at most this often; the next miss is put to him as a question, never moved again
AHEAD_S, KEEP_S = 14 * 86400, 14 * 86400
TIMED_S = 6 * 3600              # a timed dispatch starting this long after the promised time is still the work behind it
TIMED_RUN_S = 15 * 60           # what a timed dispatch is given from its start to its report
NIGHT = (23, 8)                 # from the second slip on, nobody is told new times through the night
JOBS_MAX, FILES_MAX = 8, 14
BIG = 20 * 1024 * 1024          # core/rich.py and the channels take no larger file
OPEN = ("open", "landed", "sending")
LIVE_STATES = ("queued", "running")   # dispatch.LIVE: ready runs without the dispatch module at hand
MORE_S = 2 * 86400              # a kept promise's folder is watched this long for pieces that come later
FILM, EXTS = ("mp4", "mov", "m4v", "webm"), "mp4|mov|m4v|webm|pdf|png|jpe?g|webp|gif|mp3|m4a|wav|pptx|docx|xlsx|zip|md|txt|srt|vtt"
TEXT = (".md", ".txt", ".srt", ".vtt")      # a transcript, notes, subtitles: whole once steady, no end marker to read
FIT = 0.3                                   # share of the promise's words a job's task must have to be the work behind it
LISTS = ("index.md", "readme.md", "status.md", "claude.md")      # names every piece, is none of them
OFF_FIT = 0.6                               # the same share for a line of another conversation to be asked whether it calls it off
NEAR = 0.15                                 # the same share for what the report of a promise's own work attaches
RUN_S = 300                                 # at work this long in all since he was asked, freezes between: really going again
QUIET_S = 3 * 3600                          # put to him and nothing said for this long: how it stands is said, frozen or queued as it is
LONG_S = 27000                              # 7.5 h: at work this long without a stop, or nobody on it this long: how it stands is said too
SHARE = 0.25                                # at work for less than this share of the time: no time can be worked out from it
PICS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic")
PAPER = {".pdf", ".md", ".txt", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".html"}
SEEN_AS = {*PICS, ".svg", ".tif", ".tiff", ".avif", ".mp4", ".mov", ".m4v", ".webm", ".gif"}      # how a page or an app is shown to him
KINDS = {"picture": {*PICS, ".svg", ".tif", ".tiff", ".avif"}, "film": {".mp4", ".mov", ".m4v", ".webm", ".gif"}, "sound": {".mp3", ".m4a", ".wav", ".aac", ".flac"},
         "page": {".html", *SEEN_AS}, "app": {".ipa", ".apk", ".dmg", ".pkg", *SEEN_AS}, "subtitle": {".srt", ".vtt", ".ass", ".txt", ".md", *SEEN_AS}, "pdf": {".pdf"},
         "document": PAPER}                    # what a promise's words call it (patterns.promise.kind_*) -> the files that are one
SOON_S = 600                                # told this long before the silence of a planned test begins
AFTER_S = 900                               # what an agent stopped for his test is given to be under way again
CHECK_S = 1800                              # whether he has it already is looked into this long before it is called late after all
LINES_MAX = 6                               # lines of the chat put to the model as a possible handing over
NOBODY_S = 900                              # a piece still without anybody on it this long after the word is given out
SPANS = {"morning": (0, 11), "noon": (11, 14), "afternoon": (12, 18), "evening": (17, 23), "whole": (0, 22)}      # hours a part of the day runs, its end is when it is due
READ_MAX = 16000                            # characters of a file's own words compared with the promise
NAME = re.compile(r"[^\s`'\"()<>\[\]|\u3000-\u303f\uff0c\uff1b\uff1a\uff08\uff09\u300c\u300d]+?\.(?:" + EXTS + r")(?![A-Za-z0-9])", re.I)
_p = lambda name: re.compile(i18n.pattern("patterns.promise." + name), re.I)        # noqa: E731
HM = re.compile(r"(?<!\d)(\d{1,2})\s*[:\uff1a]\s*(\d{2})(?!\d)")
STR = {"type": "string"}
HEARD = {"type": "object", "properties": {
    "promises": {"type": "array", "items": {"type": "object", "properties": {
        "what": STR, "quote": STR, "at": STR, "same": STR, "job": STR, "kind": {"type": "string", "enum": ["file", "words"]},
        "files": {"type": "array", "items": STR}}, "required": ["what", "quote", "at", "same", "job", "kind", "files"]}},
    "delivered": {"type": "array", "items": STR}, "dropped": {"type": "array", "items": STR}}, "required": ["promises", "delivered", "dropped"]}
GIVEN = {"type": "object", "properties": {"answer": {"type": "string", "enum": ["given", "not", "unclear"]}, "msg": STR, "quote": STR}, "required": ["answer", "msg", "quote"]}
AHEAD = {"type": "object", "properties": {"on_time": {"type": "boolean"}, "ready_at": STR, "why": STR}, "required": ["on_time", "ready_at", "why"]}

_busy, _steady, _shas, _tail, _reads = set(), {}, {}, {"at": 0, "ino": 0}, {}
_spent = {}       # promise -> (job, state, end) its work's reports were last read at
_looked = {}      # promise -> (job, size of the chat log) of the last look for its piece in that job's report
_guard, _line = threading.Lock(), threading.Semaphore(2)


def _thread(fn):
    threading.Thread(target=fn, name="promise", daemon=True).start()


SPAWN = _thread


# ---------------------------------------------------------------- the record

def path() -> Path:
    return ledger.home() / "promises.json"


def load() -> dict:
    d = ledger.read_json(path()) or {}
    return {"n": d.get("n") or 0, "seen": d.get("seen") or "", "rows": d.get("rows") or [], "todo": d.get("todo") or [], "links": d.get("links") or []}


def edit(fn):
    """Read-modify-write under the one lock; returns what FN returns."""
    ledger.home().mkdir(parents=True, exist_ok=True)
    with open(ledger.home() / "promises.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        d = load()
        before = json.dumps(d, sort_keys=True)
        out = fn(d)
        if json.dumps(d, sort_keys=True) != before:
            ledger.write_json(path(), d, backup=True)
        return out


def put(pid, **kw):
    """Change promise PID; its row afterwards, None when it is gone."""
    def go(d):
        r = next((r for r in d["rows"] if r["id"] == pid), None)
        if r:
            r.update(kw)
        return dict(r) if r else None
    return edit(go)


def open_rows(d=None) -> list:
    return [r for r in (d or load())["rows"] if r["state"] in OPEN]


def once(key, fn):
    """Run FN beside the beat unless the same thing is running already; one that fails is taken up by a later beat."""
    with _guard:
        if key in _busy:
            return False
        _busy.add(key)

    def go():
        try:
            with _line:
                fn()
        except Exception as e:                      # noqa: BLE001
            print(f"promises: {key} {type(e).__name__}: {e}", file=sys.stderr)
        finally:
            with _guard:
                _busy.discard(key)
    SPAWN(go)
    return True


def clock(ts) -> str:
    at, now = datetime.fromtimestamp(ts, localtz.zone()), datetime.now(localtz.zone())
    return (f"{at:%H:%M}" if at.date() == now.date() else f"{at.month}/{at.day} {at:%H:%M}") + f" {localtz.abbr(at)}"


# ---------------------------------------------------------------- 1. hear it

def heard(channel, chat_id, text, now=None):
    """A reply on a channel that keeps no chat log of its own (Discord, Telegram); a file append, nothing more."""
    try:
        if channel not in ("web", "voice") and cue(text):
            at = ledger.now_iso(now)
            row = {"id": "x" + hashlib.sha1(f"{at}{text}".encode()).hexdigest()[:11], "role": "tenthlegion", "text": text, "ts": at, "chan": channel, "chat": str(chat_id)}
            edit(lambda d: d["todo"].append({"row": row, "n": 0, "next": 0}))
    except Exception as e:                          # noqa: BLE001 (never in the way of a reply)
        print(f"promises: heard {type(e).__name__}: {e}", file=sys.stderr)


def cue(text) -> bool:
    """Some sentence names a clock or a day and a handing over; only then is the model asked."""
    give, when, day = _p("give"), _p("clock"), _p("day")
    return any((when.search(s) or day.search(s)) and give.search(s) for s in re.split(r"[\u3002\uff01!\n]|\.\s", text or ""))


def mine(text) -> bool:
    return str(text or "").startswith(tuple(i18n.t("server.promise.mark").split()))


def intake_noise() -> tuple:
    from . import intake
    return intake.NOISE


def fresh_lines() -> list:
    """Rows added to the chat log since the last beat: only the new bytes, the whole file after a rewrite or a start."""
    f = ledger.state_dir() / "web" / "chat.jsonl"
    try:
        st = f.stat()
        if st.st_ino == _tail["ino"] and st.st_size == _tail["at"]:
            return []
        with open(f, "rb") as fh:
            fh.seek(_tail["at"] if st.st_ino == _tail["ino"] and st.st_size > _tail["at"] else 0)
            data = fh.read()
    except OSError:
        return []
    cut = data.rfind(b"\n") + 1
    _tail.update(ino=st.st_ino, at=(_tail["at"] if st.st_ino == _tail["ino"] and st.st_size > _tail["at"] else 0) + cut)
    out = []
    for line in data[:cut].splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return [r for r in out if isinstance(r, dict) and r.get("id")]


def names(row) -> list:
    return [str(m.get("name") or "") for m in row.get("rich") or [] if isinstance(m, dict)]


def listen(now, d_=None):
    """New lines of the chat: pieces that arrived another way are ticked off, lines that name a time are put on the list."""
    got = fresh_lines()
    if not got:
        return
    seen = load()["seen"]
    if not seen:                                    # first start: nothing said before this moment is dug up
        return edit(lambda d: d.update(seen=max([r["ts"] for r in got])))
    late = ledger.now_iso(ledger.ts_of(seen) - 2)   # two lines of one second: the second may come a beat later
    done = {t["row"]["id"] for t in load()["todo"]} | {r.get("msg") for r in load()["rows"]} | set(_tail.get("ids") or ())
    rows = [r for r in got if r["ts"] >= late and r["id"] not in done]
    if not rows:
        return
    _tail["ids"] = ([*(_tail.get("ids") or []), *[r["id"] for r in rows]])[-200:]
    waiting = open_rows()
    for r in rows:
        if r["role"] == "tenthlegion" and r.get("rich"):
            arrived(r, waiting, d_)

    def go(d):
        for r in rows:
            conv = [w for w in d["rows"] if w["state"] in OPEN and w["chat"] == (r.get("conv") or "home")]
            more = conv and (r.get("rich") or _p("off").search(r["text"]) or not r.get("job") and len(r["text"]) > 60 and any(w["kind"] == "words" for w in conv))
            # nopush: the screen recorder's own answer; it writes the file itself, no agent owes it
            more = more or any(w["state"] in OPEN and called_off(w, r["text"]) for w in d["rows"])
            if r["role"] != "tenthlegion" or r.get("nopush") or mine(r["text"]) or str(r["text"]).startswith(intake_noise()) or not (cue(r["text"]) or more):
                continue
            slim = {k: r[k] for k in ("id", "role", "text", "ts", "conv") if k in r}
            d["todo"].append({"row": dict(slim, rich=[m.get("caption") or m.get("name") for m in r.get("rich") or []], files=names(r), job=(r.get("job") or {}).get("id")), "n": 0, "next": 0})
        d["seen"] = max([d["seen"]] + [r["ts"] for r in rows])
    edit(go)


def called_off(r, text) -> bool:
    """One sentence of TEXT stops R by name, in whatever conversation (was called off in another one
 than it was promised in, and at 00:00 its next time was still announced)."""
    return any(_p("off").search(s) and like(subject(r["what"]), s) >= OFF_FIT for s in parts_of(text))


def arrived(line, rows, d=None):
    """LINE shows files: a promise whose piece is among them is kept, whoever sent it."""
    got, by = " ".join(names(line)), (line.get("job") or {}).get("id")
    for r in rows:
        if ledger.ts_of(line["ts"]) < r["said"]:    # what he had before the word is not the piece promised (as in land)
            continue
        hits = [p for p in places(r) if sha(p) and sha(p) in got and sha(p) != r.get("held") and (p.parent == folder(r) or not mine(line["text"]))]
        hit = hits[0] if hits and covered(r, hits) and not (by and d and unmade(r, record_of(d, by))) else None
        sent = next((x for x in r.get("shas") or [r.get("sha")] if x and x in got and x != r.get("held")), "")     # held: its look sent it back
        if hit or sent:
            close(r["id"], line["id"], sha(hit) if hit else sent, line["ts"])
    if mine(line["text"]):
        def go(d):
            for r in d["rows"]:
                if any(x in got for x in (r.get("sent") or {}).get("shas") or ()):
                    r["sent"]["msg"] = line["id"]
        edit(go)


def close(pid, msg="", sha_="", at=None, via="chat", **proof):
    now = ledger.now_iso()

    def go(d):
        r = next((r for r in d["rows"] if r["id"] == pid and r["state"] in OPEN), None)
        if r:
            r.update(state="sent", sent={"at": at or now, "msg": msg, "sha": sha_, "via": via, **proof})
    edit(go)


def words_of(d, row) -> dict:
    """What the model is given for ROW: his last words before it, what is still promised, the live jobs and their files."""
    data, conv = load(), row.get("conv") or row.get("chat") or "home"
    him = next((r["text"] for r in reversed(rows_before(row)) if r["role"] == "user" and (r.get("conv") or "home") == conv), "")
    jobs = sorted(d.live_jobs(), key=lambda j: ((j.get("origin") or {}).get("chat_id") != ("web" if conv == "home" else conv), j["created"]))[:JOBS_MAX]
    return {"him": him, "jobs": jobs, "open": [r for r in open_rows(data) if r["chat"] == conv or called_off(r, row["text"])] or open_rows(data)}


def rows_before(row) -> list:
    return [r for r in ledger._lines(ledger.state_dir() / "web" / "chat.jsonl") if r.get("role") == "user" and str(r.get("ts") or "") <= row["ts"]][-40:]


def job_line(job) -> str:
    last = " ".join(((job.get("followups") or [{}])[-1].get("text") or "").split())
    return (f"{job['id']} [{job['project']}] " + " ".join((job.get("prompt") or "").split())[:160] + (f" | last told: {last[:500]}" if last else "")
            + "".join(f"\n    file: {p}" for p in told_files(job)))


def understand(d, t, ask, now):
    """One line of AI Legion's: the promises in it, recorded or moved."""
    row = t["row"]
    ctx = words_of(d, row)
    try:
        ans = ask(i18n.t("prompts.promise.hear_system"), i18n.t(
            "prompts.promise.hear", now=f"{datetime.fromtimestamp(ledger.ts_of(row['ts']), localtz.zone()):%Y-%m-%d %H:%M}", zone=localtz.name(), him=ctx["him"][:600] or "-", text=row["text"][:3500],
            files=", ".join(map(str, row.get("rich") or [])) or "-", open="\n".join(f"{r['id']} {r['what']} | {stamp(r['at'])}" for r in ctx["open"]) or "-",
            jobs="\n".join(map(job_line, ctx["jobs"])) or "-"), HEARD)
        got = checked(ans, row, ctx, now)
    except Exception as e:                          # noqa: BLE001 (model or network away: again later, by rule in the end)
        if t["n"] + 1 < TRIES:
            return edit(lambda x: [y.update(n=y["n"] + 1, next=now + RETRY_S) for y in x["todo"] if y["row"]["id"] == row["id"]] and None)
        print(f"promises: by rule, {type(e).__name__}", file=sys.stderr)
        ans, got = {}, by_rule(row, ctx)
    for p in got:
        record(d, row, p, now)
    for pid in ans.get("delivered") or []:
        r = next((r for r in ctx["open"] if r["id"] == pid), None)
        if r and (r["kind"] == "words" and not row.get("rich") and waits(r, row["text"]) or not row.get("rich") and r["kind"] == "file" and verdict_of(d, r, leaf(d, r), now, ask)):
            continue
        if r and r["kind"] == "file" and ruled_out(d, r, row.get("job"), list(zip(map(str, row.get("rich") or []), row.get("files") or []))):
            continue
        if r and (row.get("rich") or r["kind"] == "words"):
            close(pid, row["id"], at=row["ts"])
    for pid in ans.get("dropped") or []:
        if any(r["id"] == pid for r in ctx["open"]):
            put(pid, state="void", why=f"msg:{row['id']}")
    edit(lambda x: x.update(todo=[y for y in x["todo"] if y["row"]["id"] != row["id"]]))


def stamp(ts) -> str:
    return f"{datetime.fromtimestamp(ts, localtz.zone()):%Y-%m-%d %H:%M}"


def ts_at(text) -> float:
    return datetime.strptime(str(text).strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=localtz.zone()).timestamp()


def checked(ans, row, ctx, now) -> list:
    """The model proposes, code keeps what stands in the line: the quote, a clock in it and the same minutes, or a day."""
    text, out, said = ledger.norm(row["text"]), [], ledger.ts_of(row["ts"])
    for p in ans.get("promises") or []:
        q = str(p.get("quote") or "")
        if len(ledger.norm(q)) < 4 or ledger.norm(q) not in text:
            continue
        try:
            at = ts_at(p["at"])
        except ValueError:
            at = 0
        part = next((x for x in reversed(re.split(r"[\uff0c,;\uff1b]", q)) if _p("give").search(x)), q)      # "the test is at 18:00, you get it tonight"
        loose = not _p("clock").search(q) or not _p("clock").search(part) and bool(_p("day").search(part))
        if loose:
            at = day_time(part if _p("day").search(part) else q, said, at)
        if not at:
            continue
        hm = [] if loose else [(int(h) % 12, int(m)) for h, m in HM.findall(q)]
        t = datetime.fromtimestamp(at, localtz.zone())
        if hm and (t.hour % 12, t.minute) not in hm or not said - 60 <= at <= said + AHEAD_S:
            continue
        out.append({"what": ledger._clip(p.get("what") or q, 60), "quote": q, "at": at, "kind": p.get("kind") or "file", "files": [str(f) for f in p.get("files") or []][:6],
                    "same": p["same"] if any(r["id"] == p.get("same") for r in ctx["open"]) else "", "job": p["job"] if any(j["id"] == p.get("job") for j in ctx["jobs"]) else ""})
    return out


def by_rule(row, ctx) -> list:
    """The same without a model: each part of a sentence with a clock, in a sentence that promises a handing over."""
    out, when = [], _p("clock")
    for s in re.split(r"[\u3002\uff01!\n\uff1b;]", row["text"]):
        if not cue(s):
            continue
        parts, give, day = re.split(r"[\uff0c,]", s), _p("give"), _p("day")
        if any(give.search(x) and day.search(x) and not when.search(x) for x in parts):      # the clock beside it is another matter's
            parts = [x for x in parts if give.search(x)]
        for part in parts:
            m, said = when.search(part), ledger.ts_of(row["ts"])
            at = rule_time(m.group(0), said) if m else day_time(part, said) if give.search(part) else 0
            if not at:
                continue
            what = m and re.sub(r"[*\s]+", " ", part[:m.start()]).strip(" :\uff1a") or ledger._clip(s, 30)
            same = max(ctx["open"], key=lambda r: like(what, r["what"]), default=None)
            on = [j for j in ctx["jobs"] if told_files(j)]
            job = max(on, key=lambda j: max(like(what, Path(f).name) for f in told_files(j)), default=None)
            file = max(told_files(job), key=lambda f: like(what, Path(f).name)) if job else ""
            fits = bool(file) and like(what, Path(file).name) > 0
            out.append({"what": ledger._clip(what, 60), "quote": part, "at": at, "kind": "file", "files": [file] if fits else [],
                        "same": same["id"] if same and like(what, same["what"]) >= 0.5 else "", "job": job["id"] if fits else ""})
    return out


def like(a, b) -> float:
    """Share of A's letter pairs that B has."""
    a, b = ledger.norm(a), ledger.norm(b)
    pairs = {a[i:i + 2] for i in range(len(a) - 1)}
    return sum(x in b for x in pairs) / len(pairs) if pairs else 0.0


def rule_time(words, said) -> float:
    """The moment a clock or a span in WORDS means when said at SAID; 0 when only the model could tell."""
    m = HM.search(words)
    if m and int(m[1]) < 24 and int(m[2]) < 60:
        base = datetime.fromtimestamp(said, localtz.zone())
        at = base.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        for t in (at, at + timedelta(hours=12) if at.hour < 12 else at, at + timedelta(days=1)):
            if t.timestamp() > said - 600:
                return t.timestamp()
    n = re.search(r"\d+", words)
    if n and not m and _p("span").search(words):
        return said + int(n[0]) * (3600 if _p("hours").search(words) else 60)
    return 0


def day_time(words, said, near=0) -> float:
    """When the day or part of it that WORDS name is over, said at SAID: NEAR (the model's moment) when it lies inside, else
 its last hour; 0 when no day is named or it was over by then. "Later" without more is two hours."""
    m = _p("day").search(words)
    if not m:
        return 0
    base, text = datetime.fromtimestamp(said, localtz.zone()), m.group(0)
    if _p("later").search(text):
        return near if said < near <= said + 7200 else round_up(said + 7200)
    part = next((k for k in ("morning", "noon", "afternoon", "evening") if _p("day_" + k).search(text)), "whole")
    day, date = base.replace(hour=0, minute=0, second=0, microsecond=0), re.search(r"(\d{1,2})\s*[/\u6708]\s*(\d{1,2})", text)
    week = next((i for i in range(7) if _p(f"day_w{i}").search(text)), None)
    if date:
        try:
            day = day.replace(month=int(date[1]), day=int(date[2]))
            day = day.replace(year=day.year + 1) if day < base - timedelta(days=180) else day
        except ValueError:
            return 0
    elif week is not None:
        ahead = (week - day.weekday()) % 7
        day += timedelta(days=week - day.weekday() + 7 if _p("day_next").search(text) else ahead)
    else:
        day += timedelta(days=2 if _p("day_after").search(text) else 1 if _p("day_tomorrow").search(text) else 0)
    a, z = (day.replace(hour=h).timestamp() for h in SPANS[part])
    if said >= z and day.date() == base.date() and part in ("evening", "whole"):      # said late: what is left of that day
        return max(said + 600, day.replace(hour=23, minute=59).timestamp())
    return 0 if said >= z else near if max(a, said) < near <= z else z


def record(d, row, p, now):
    """A new promise, or the new time of an open one: a promise moved is the same record."""
    conv = row.get("conv") or row.get("chat") or "home"
    chan = {"channel": row["chan"], "chat_id": row["chat"]} if row.get("chan") else {"channel": "web", "chat_id": "web" if conv == "home" else conv}
    me = {"id": p["same"], "what": p["what"], "said": ledger.ts_of(row["ts"]), "chat": conv}
    p = dict(p, files=[f for f in p["files"] if owns(me, f, leaf(d, p) if p["job"] else None, now=now)])

    def go(x):
        old = next((r for r in x["rows"] if r["state"] in OPEN and (r["id"] == p["same"] or r["msg"] == row["id"] and r["what"] == p["what"])), None)
        if old:
            if abs(old["at"] - p["at"]) >= 60:
                old["moves"] = old["moves"] + [{"from": old["at"], "to": p["at"], "why": "said", "msg": row["id"], "at": row["ts"]}]
                old.update(at=p["at"], looked=0, slips=0, stuck=None, again=None, idle=False, runs=0, ran=0, woke=0, retry=0, taken="", took=0)
            old.update(msg=row["id"], said=ledger.ts_of(row["ts"]), job=p["job"] or old["job"], files=p["files"] or old["files"])
            old["msgs"] = [*(old.get("msgs") or []), row["id"]][-20:]
            return dict(old)
        x["n"] += 1
        new = {"id": f"P{x['n']}", "what": p["what"], "quote": ledger._clip(p["quote"], 160), "at": p["at"], "first": p["at"], "said": ledger.ts_of(row["ts"]), "msg": row["id"], "msgs": [row["id"]],
               "chat": conv, "chan": chan, "job": p["job"], "kind": p["kind"], "files": p["files"], "state": "open", "moves": [], "slips": 0, "looked": 0, "asked": False, "sent": None}
        x["rows"] = [r for r in x["rows"] if r["state"] in OPEN or now - r["said"] < KEEP_S] + [new]
        return dict(new)
    r = edit(go)
    one_clock(d, r)


# ---------------------------------------------------------------- 2. where the piece will be, and one clock

def leaf(d, r):
    return view.leaf(d, r["job"]) if r.get("job") else None


def inputs(text) -> set:
    """Names TEXT only has its agent read or check against: in the sentence before each, the last verb reads."""
    read, put_, out, made = _p("read"), _p("put"), set(), set()
    for s in re.split(r"[\u3002\uff01\n]", text):
        for m in NAME.finditer(s):
            last = [max((x.end() for x in v.finditer(s[:m.start()])), default=-1) for v in (read, put_)]
            (out if last[0] > last[1] else made).add(m.group(0))
    return out - made


def told_files(job) -> list:
    """Files the job was told to make, newest words first; what it is told to read is none of them. A bare name is
 looked for in every folder those words name."""
    out = []
    for text in [f.get("text") or "" for f in reversed(job.get("followups") or [])] + [job.get("prompt") or ""]:
        only_read = inputs(text)
        found = [x for x in NAME.findall(text) if x not in only_read]
        full = [x for x in found if "/" in x]
        for x in full + [x for x in found if "/" not in x]:
            out += [str(p) for p in expand(x, job, full) if "/" in x or full or p.is_file()]     # a guessed place only once it exists
    return list(dict.fromkeys(out))[:FILES_MAX]


def expand(name, job, beside=()) -> list:
    """The places a file NAME may stand for."""
    p = Path(os.path.expanduser(name))
    if p.is_absolute():
        return [p]
    if len(p.parts) > 1:
        return [ledger.ROOT / p if p.parts[0] == "tenthlegion" else Path(job.get("cwd") or ".") / p]
    folders = [expand(b, job)[0].parent for b in beside] or [media()]
    return list(dict.fromkeys(f / p for f in folders))


def media() -> Path:
    return ledger.state_dir() / "media" / ledger.now_iso()[:10]


def folder(r) -> Path:
    return ledger.state_dir() / "media" / "promised" / r["id"]


def places(r, job=None) -> list:
    """Files that would be this piece, existing ones only: the ones agreed and what stands in the promise's folder."""
    out = []
    for f in r["files"]:
        out += [p for p in expand(f, job or {}, told_files(job) if job else ()) if p.is_file()]
    out = [p for p in dict.fromkeys(out + inbox(r)) if suits(r, p, job)]
    return out if covered(r, out) else []


def inbox(r) -> list:
    """What an agent put into the promise's own folder, finished names only."""
    if not folder(r).is_dir():
        return []
    return [p for p in sorted(folder(r).iterdir()) if p.is_file() and not p.name.startswith(".")]


def fresh(p, since) -> bool:
    st = p.stat()
    return max(st.st_mtime, st.st_ctime) >= since


def pieces(r, job) -> list:
    """The candidates, newest word first (sent the B-site film agreed long before, while the web page
 report and screenshots were being put into its folder): what is new in the folder wins over an agreed file."""
    new = [p for p in inbox(r) if fresh(p, r["said"]) and suits(r, p, job)]
    return new if new and covered(r, new) else places(r, job)


def agree(d, r, job, now=None):
    """No place known for a live job: files of its task that fit, else its newest finished piece, else it is told once."""
    if r["files"] or r["kind"] != "file" or not job:
        return r
    others = rivals(r, now)
    files = [f for f in told_files(job) if owns(r, f, job, others, now)]
    cp = d.checkpoint
    key = cp.key_of(job["id"])
    for c in reversed(cp.rows_of(key) if key else []):      # took C136's storyboard of the same job
        mine = [f for f in c["src"] if owns(r, f, job, others, now)] if c["stage"] == "final" and ledger.ts_of(c["at"]) >= r["said"] else []
        if mine:
            files = mine[:1]
            break
    if files:
        return put(r["id"], files=files[:1]) or r
    if not r["asked"] and job["status"] in d.LIVE:
        r = put(r["id"], asked=True) or r
        folder(r).mkdir(parents=True, exist_ok=True)
        d.follow(job["id"], i18n.t("prompts.promise.place", what=r["what"], at=clock(r["at"]), folder=folder(r)))
    return r


def fitting(d, r, until):
    """The job of R's conversation, made by UNTIL, whose task fits the promised thing best; None when none does."""
    chat = r["chan"].get("chat_id")
    cands = [j for j in d.all_jobs() if (j.get("origin") or {}).get("chat_id", chat) == chat and r["said"] - 2 * 86400 <= ledger.ts_of(j.get("created") or "") <= until
             and (j["status"] in d.LIVE or ledger.ts_of(j.get("finished") or "") >= r["said"] - 1800)]
    words = lambda j: " ".join([j.get("prompt") or ""] + [x.get("text") or "" for x in j.get("followups") or []])     # noqa: E731
    best = max(cands, key=lambda j: like(r["what"], words(j)), default=None)
    return best if best and like(r["what"], words(best)) >= FIT else None


def found(d, r, now):
    """Before a promise is said to be late for want of an agent (a transcript written at 21:42 was
 three times "no agent is doing it"): the work behind it may have ended with the piece in hand. An unbound promise
 takes the job of its conversation whose task fits best; a bound one without files takes what that job's report
 names. Read once per promised time."""
    if r["kind"] != "file" or r.get("sought") == r["at"]:
        return r
    r = put(r["id"], sought=r["at"]) or r
    job = leaf(d, r)
    if not job:
        best = fitting(d, r, r["said"] + 60)
        if not best:
            return r
        job = leaf(d, {"job": best["id"]}) or best
        r = put(r["id"], job=best["id"]) or r
    if r["files"] or job["status"] in d.LIVE:
        return r
    made = ledger.ts_of(job.get("created") or "")
    out = []
    for name in NAME.findall(job.get("result") or ""):
        out += [p for p in expand(name, job) if "/" in name and p.is_file() and p.stat().st_mtime >= made]
    others = rivals(r, now)
    out = [p for p in dict.fromkeys(out) if owns(r, p, job, others, now)]
    pick = [p for p in out if like(r["what"], p.stem) > 0] or [p for p in out if p.suffix.lower() in TEXT and _p("text").search(r["what"])]
    return put(r["id"], files=[str(pick[0])]) or r if pick else r


def given(job, p) -> bool:
    """JOB is told to read P and nowhere to make it: handed in, however often others write to it since."""
    return p.name in {Path(x).name for x in inputs(task(job))}


def stage_of(what) -> str:
    """The checkpoint stage WHAT names, the last one named; '' when none."""
    at = {s: max((m.end() for m in _p("stage_" + s).finditer(what)), default=0) for s in ("draft", "prerender", "final")}
    best = max(at, key=at.get)
    return best if at[best] else ""


def kinds_of(what) -> list:
    """The kinds of file WHAT promises, [] when its words name none: one set for every thing it joins with "and", all of
 them owed. The last kind named is the thing; a page or an app named
 before it widens it, brackets narrow it or give the other form."""
    what = base(what)
    ends = lambda s: {k: max((m.end() for m in _p("kind_" + k).finditer(s)), default=0) for k in KINDS}       # noqa: E731

    def one(s):
        out = set()
        for alt in _p("kind_or").split(s):
            at = ends(alt)
            k = max(at, key=at.get)
            if at[k]:
                out |= KINDS[k].union(*(KINDS[x] for x in ("page", "app") if at[x] and k in ("picture", "film", "sound")))
                out |= PAPER if k not in ("pdf", "document") and _p("kind_maybe").search(alt[at[k]:]) else set()
        return out
    extra = [one(_p("kind_with").split(x)[0]) for x in re.findall(r"[(\uff08]([^()\uff08\uff09]*)", what)]
    parts = _p("kind_and").split(re.sub(r"[(\uff08][^()\uff08\uff09]*[)\uff09]?", " ", what))
    out = [one(x) for x in parts]
    if len(parts) > 1 and out[-1] and _p("kind_of").search(parts[-1]) and out[-1] != out[-2]:       # "Report on wallpapers and icons": one report
        out = out[-1:]
    out = [x for x in out if x]
    for x in filter(None, extra):
        out = [(g & x) or (g | x) for g in out] or [x]
    if stage_of(what) == "draft":                    # a storyboard of a film or a page is pictures or a PDF
        out = [g | KINDS["picture"] | {".pdf"} if g & KINDS["film"] else g for g in out]
    return out


def holds(p) -> set:
    """The kinds of file P is: an archive is what lies in it."""
    p = Path(p)
    if p.suffix.lower() != ".zip":
        return {p.suffix.lower()}
    try:
        with zipfile.ZipFile(p) as z:
            return {Path(n).suffix.lower() for n in z.namelist()} - {""}
    except (OSError, zipfile.BadZipFile):
        return set()


def covered(r, files) -> bool:
    """FILES hold every kind of thing R names: a report beside the wallpaper may go along, never instead of it."""
    have = [holds(p) for p in files]
    return bool(have) and all(any(g & h for h in have) for g in kinds_of(r["what"]))


def suits(r, p, job=None) -> bool:
    """P is the kind of thing R promises (a wallpaper was "ready" as the PDF on where a picture comes
 from) and was not left by a round that says it made none (r["spent"]). In R's own folder a companion may lie beside
 the piece; a note on sources or a checking record is none anywhere, unless a document is what was promised."""
    p, what, kinds = Path(p), base(r["what"]), kinds_of(r["what"])
    if r.get("spent") and p.exists() and not fresh(p, r["spent"]):
        return False
    own, paper = bool(r.get("id")) and p.parent == folder(r), bool(holds(p) & PAPER)
    if kinds and not own and not any(g & holds(p) for g in kinds):
        return False
    if any(g & {".md", ".docx"} for g in kinds) or kinds and all(g <= {".pdf"} for g in kinds):
        return True
    if any(_p(k).search(p.stem) and not _p(k).search(what) for k in (("note", "inner") if paper else ("note",))):
        return False
    called = paper and _p("kind_document").search(p.stem)      # no kind named, but a stage: a made thing, not a report about it
    return own or not called or not (kinds or stage_of(what)) or bool(job) and str(p) in told_files(job)


def about(r, said) -> bool:
    """The words SAID speak of R's piece: of its kind or its subject, or of "the finished product" with no other thing named."""
    named = {k for k in KINDS if _p("kind_" + k).search(said)}
    return bool(named & {k for k in KINDS if _p("kind_" + k).search(base(r["what"]))}) or like(subject(r["what"]), said) >= FIT or not named and bool(_p("kind_any").search(said))


def unmade(r, job) -> bool:
    """JOB has ended and the opening of its own report, or the line made of it for him, says R's piece was not made
; not when the same words also say it was, or only more of it is missing."""
    if not job or job.get("status") != "done":
        return False
    lead = next((x for x in re.split(r"\n\s*\n", job.get("result") or "") if x.strip(" *#\n")), "")
    no = yes = False
    for text in (lead, (job.get("told") or {}).get("result") or ""):
        before = ""
        for s in re.split(r"[\u3002\uff01\uff1f\uff1b\uff0c!?;,\n]|\.\s", text.replace("*", "")):
            miss = _p("unmade").search(s)
            whole_ = before + s if miss and not _p("filler").sub("", s[:miss.start()]).strip() else s       # "New wallpaper, not made this time"
            if miss and not _p("part").search(s):
                no = no or about(r, whole_)
            elif not miss and _p("made").search(s):
                yes = yes or about(r, s)
            before = s
    return no and not yes


def record_of(d, job_id):
    try:
        return d.read_job(job_id)
    except Exception:                               # noqa: BLE001 (a record that is gone says nothing)
        return None


def spent(d, r, job):
    """R with the end of the last round of its work that says it made none: nothing older than that is its piece."""
    key = (job["id"], job["status"], job.get("finished")) if job else None
    if not job or _spent.get(r["id"]) == key:
        return r
    at = max([ledger.ts_of(j.get("finished") or "") for j in chain_of(d, job) if unmade(r, j)] or [0])
    _spent[r["id"]] = key
    return (put(r["id"], spent=at) or r) if at != (r.get("spent") or 0) else r


def subject(what) -> str:
    """WHAT without its stage: two promises of one subject are versions of one piece."""
    what = base(what)
    for s in ("draft", "prerender", "final"):
        what = _p("stage_" + s).sub(" ", what)
    return what


def chain_of(d, job) -> list:
    """JOB and every job its session came from: the work a promise is bound to, whichever of them reports."""
    out = []
    for i in view.roots(d, job) if job else ():
        try:
            out.append(d.read_job(i))
        except Exception:                           # noqa: BLE001 (a record that is gone proves nothing)
            continue
    return out


def seen_by_look(d, chain) -> tuple:
    """({content: highest stage that passed, "" when none did or it was sent back last}, whether this work is looked at)."""
    cp, ids = d.checkpoint, {j["id"] for j in chain}
    x = cp.index()
    keys = {k for k, c in x["cards"].items() if ids & set(c["jobs"])}
    out = {}
    for c in x["rows"]:
        if c["card"] not in keys or c["state"] == cp.OLD:
            continue
        films = [p for p in c["src"] if os.path.exists(p) and os.stat(p).st_mtime <= ledger.ts_of(c["at"]) + 1]     # overwritten since: not what was seen
        for s in {sha(p) for p in [*c["images"], *films]} - {""}:
            if c["state"] == cp.PASS:
                out[s] = max(out.get(s) or c["stage"], c["stage"], key=cp.STAGES.index)
            elif c["state"] == cp.BACK or not out.get(s):
                out[s] = ""
    return out, any(not x["cards"][k].get("off") for k in keys)


def aside(what, words, name="") -> bool:
    """A step's screenshot, a checking record or an index: shows that work was done, is not the piece."""
    return Path(name).name.lower() in LISTS or any(Path(w).name.lower() in LISTS for w in words.split()) or any(
        _p(k).search(words) and not _p(k).search(what) for k in ("inner", "process"))


def ruled_out(d, r, job_id, files) -> bool:
    """None of FILES ([caption, stored name]) can be R's piece, whatever they are called: they are not the kind of thing
 promised, their job says it made none, or each was sent back or never passed in this work's looks, or stands aside."""
    if files and (not covered(r, [n for _, n in files]) or job_id and unmade(r, record_of(d, job_id))):
        return True
    try:
        seen = seen_by_look(d, chain_of(d, d.read_job(job_id)))[0] if job_id else {}
    except Exception:                               # noqa: BLE001
        seen = {}
    return bool(files) and all(not seen[k] if (k := stored(n)) in seen else aside(r["what"], c, n) for c, n in files)


def stored(name) -> str:
    """The content a chat file is stored under (core/rich.py): what sha gives for the same bytes."""
    return Path(str(name or "")).stem.replace("rich-", "")


def proven(d, r, line, by, chain, others, old) -> dict | None:
    """What of LINE, the report of BY, is R's piece, and why; None when nothing is. Proof is the content itself: it passed
 this work's look at R's stage or a later one, or it is what the work was told to make, or the only file of the kind
 promised. The name only decides between promises and speaks last. OLD holds what he had before the word."""
    order, what = d.checkpoint.STAGES.index, base(r["what"])
    rank = lambda x: order(stage_of(x["what"]) or "prerender")               # noqa: E731 (no stage named: more than a draft)
    same = lambda x: like(subject(what), subject(x["what"])) >= 0.8          # noqa: E731
    seen, looked_at = seen_by_look(d, chain)
    ids = {j["id"] for j in chain}
    beside = [x for x in others if x.get("job") and ids & {j["id"] for j in chain_of(d, leaf(d, x))}]
    paths = {}
    for p in re.findall(r"\]\(\s*<?(/[^)>\n]+?)>?\s*\)", by.get("result") or ""):
        paths.setdefault(sha(p), p)
    kinds = set(re.findall(EXTS, what.lower()))
    files, why, along = [], [], []       # ALONG: of the kind promised, but nothing says whose; a report named like R speaks for them
    for m in [m for m in line["rich"] if isinstance(m, dict) and stored(m.get("name")) not in old]:
        key, ext = stored(m.get("name")), Path(str(m.get("name") or "")).suffix.lower()
        p = Path(paths.get(key) or m["name"])
        said = f"{m.get('caption') or ''} {p.stem if key in paths else ''}"
        near = lambda x: like(base(x["what"]), said)                         # noqa: E731
        if kinds and ext.lstrip(".") not in kinds:
            continue
        fit = suits(dict(r, id=""), p.with_suffix(ext))
        if not fit and (ext not in PAPER or any(_p(k).search(said) for k in ("note", "inner"))):
            continue
        if key in seen:
            stage = seen[key]
            if not stage or order(stage) < rank(r) or any(rank(r) <= rank(x) <= order(stage) and not same(x) and near(x) >= near(r) for x in beside):
                continue
            why.append(f"look:{stage}")
        else:
            named = stage_of(said)
            if (looked_at and (ext in PICS or ext.lstrip(".") in FILM) or aside(what, f"{said} {p.name}") or (by.get("supervise") or {}).get("verdict") == "unfinished"
                    or named and order(named) < rank(r) or any(near(x) > max(near(r), FIT - 0.01) for x in others)):
                continue
            made = key in paths and (str(p) in r["files"] or any(str(p) in told_files(j) for j in chain)) and not given(by, p)
            alone = not [x for x in beside if not same(x)]
            only = bool(kinds) and sum(Path(str(x.get("name") or "")).suffix.lower() == ext for x in line["rich"] if isinstance(x, dict)) == 1
            if like(what, str(m.get("caption") or "")) >= NEAR:     # a file name repeats its matter's title whatever it holds
                why.append("name")
            elif alone and (made or only):
                why.append("path" if made else "kind")
            elif alone and key in paths and ext in (*TEXT, ".pdf") and like(what, reads(p) or "") >= FIT:
                why.append("content")
            else:
                along += [m["name"]] if fit else []
                continue
        files.append(m["name"])
    if files and not covered(r, files):
        files += along
    if not covered(r, files):
        return None
    return {"files": files, "proof": " ".join(dict.fromkeys(why)), "job": by["id"]} if files else None


def handed(d, r, job) -> bool:
    """The work R is bound to, any job of its chain, has ended and its report in R's conversation after the word carries
 the piece: kept by that line, its message and files on the record (four pictures that had passed as
 C349, none named like the promise, and the finished work was started again). An own piece still waiting to go out is
 sent by land as ever."""
    if r["kind"] != "file" or not job or any(fresh(p, r["said"]) for p in inbox(r) if suits(r, p, job)):
        return False
    log = ledger.state_dir() / "web" / "chat.jsonl"
    key = (job["id"], job["status"], log.stat().st_size if log.exists() else 0, d.checkpoint.mark())
    if _looked.get(r["id"]) == key:
        return False
    _looked[r["id"]] = key
    chain = chain_of(d, job)
    ended_ = {j["id"]: j for j in chain if j["status"] == "done" and ledger.ts_of(j.get("finished") or "") >= r["said"] and not unmade(r, j)}
    if not ended_ or not any(f"promised/{r['id']}/" in task(j) or like(base(r["what"]), task(j)) >= FIT for j in chain):
        return False
    lines, rest = ledger._lines(log), rivals(r)
    old = {stored(n) for x in lines if x.get("role") == "tenthlegion" and x.get("rich") and ledger.ts_of(x["ts"]) < r["said"] for n in names(x)}
    for line in lines:
        by = ended_.get((line.get("job") or {}).get("id"))
        if not by or (line.get("conv") or "home") != r["chat"] or not line.get("rich") or ledger.ts_of(line["ts"]) < r["said"]:
            continue
        shown_ = set(names(line))                   # one kept by these very files still claims them: the order of asking never decides
        others = [x for x in rest if x["state"] in OPEN or shown_ & set((x.get("sent") or {}).get("files") or ())]
        got = proven(d, r, line, by, chain, others, old)
        if got:
            close(r["id"], line["id"], stored(got["files"][0]), line["ts"], **got)
            return True
    return False


def settling(r, job, now) -> bool:
    """The work has ended and a piece of this promise is there, waiting out its steady time: one newer than the word, or,
 once ready takes it, one made before it (minutes ready 30 min before the word were said to be late)."""
    for p in places(r, job):
        st = p.stat()
        if (_steady.get(str(p)) or (None,))[0] != (st.st_size, st.st_mtime_ns):    # 12/21: a file ready never looks at
            _steady[str(p)] = ((st.st_size, st.st_mtime_ns), now)                  # was "settling" for ever, nothing said at 09:20
        if (fresh(p, r["said"]) or now >= r["at"] - LEAD_S) and now - _steady[str(p)][1] < PLAIN_S + 30:
            return True
    return False


def lineage(rows, r) -> set:
    """R and the promises that correct it or that it corrects: versions of one piece."""
    ids = {x for x in (r.get("id"), r.get("fixes")) if x}
    while True:
        more_ = {x["id"] for x in rows if x.get("fixes") in ids} | {x["fixes"] for x in rows if x["id"] in ids and x.get("fixes")}
        if more_ <= ids:
            return ids
        ids |= more_


def rivals(r, now=None) -> list:
    """The other pieces owed or just handed over in R's conversation: a file that fits one of them better is theirs."""
    rows, now = load()["rows"], now or time.time()
    kin = lineage(rows, r)
    return [x for x in rows if x["id"] not in kin and x.get("chat") == r.get("chat") and x.get("kind") == "file"
            and (x["state"] in OPEN or x["state"] == "sent" and now - ledger.ts_of((x.get("sent") or {}).get("at") or "") < MORE_S)]


def task(job) -> str:
    return " ".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])


def owns(r, f, job=None, others=None, now=None) -> bool:
    """File F is R's own piece (bound to the B-site page of another matter, 22:30 sent's
 storyboard inherited it): anything in R's own folder; elsewhere never an index, never what its work was given to
 read or a checking record, never one that kept another promise, never a file that plainly fits another
 piece of the conversation better. A file that can be read is judged by its content
 took the 'settings-about' readback because both names start with 'front-end'): its own words must carry the promise's words,
 whatever its name says, unless R's own work was told to make that very path. One that cannot be read (a film, not made yet): its
 name says it is R, or R's own work was told to make it or made it after the word. Before all that it must be the
 kind of thing promised (suits)."""
    p, what = Path(str(f)), base(r["what"])
    if not suits(r, p, job):
        return False
    if r.get("id") and p.parent == folder(r):
        return True
    if p.name.lower() in LISTS:
        return False
    if p.suffix.lower() in TEXT and _p("inner").search(p.stem) and not _p("inner").search(what) or job and given(job, p):
        return False
    mine, others = like(what, p.stem), rivals(r, now) if others is None else others
    if any(like(x["what"], p.stem) > max(mine, FIT - 0.01) for x in others):
        return False
    if any(sha(p) and sha(p) in [*((x.get("sent") or {}).get("shas") or []), (x.get("sent") or {}).get("sha"), x.get("sha")] for x in others if x["state"] != "open"):
        return False
    ours = bool(job) and like(what, task(job)) >= FIT
    if ours and str(p) in told_files(job):          # the place agreed with the work behind it
        return True
    said = p.suffix.lower() in TEXT and _p("text").search(what)     # a transcript's words are what was said, not R's
    body = None if said else reads(p)
    if body is not None and len(ledger.norm(body)) >= 12:          # a picture with a few words says nothing either way
        return like(what, body) >= FIT
    if mine >= FIT or said:
        return True
    return ours and (not p.exists() or fresh(p, r["said"]))       # a place agreed before it is made


def reads(p) -> str | None:
    """P's own words: a text file its text, a picture what on-device OCR reads, a PDF its text; None when nothing can be
 read (missing, a film, a sound, the reader away). Cached by size and time; runs beside the beat, never on the loop."""
    try:
        st = p.stat()
    except OSError:
        return None
    key = (str(p), st.st_size, st.st_mtime_ns)
    if key not in _reads:
        _reads[key] = read_now(p)
        if len(_reads) > 2000:
            _reads.pop(next(iter(_reads)))
    return _reads[key]


def read_now(p) -> str | None:
    ext = p.suffix.lower()
    try:
        if ext in TEXT:
            with open(p, encoding="utf-8", errors="ignore") as fh:
                return fh.read(READ_MAX)
        if ext in PICS:
            import donecheck
            return " ".join(str(x.get("t") or "") for x in donecheck.READ(str(p)).get("lines") or [])[:READ_MAX]
        if ext == ".pdf":
            tool = shutil.which("pdftotext") or "/opt/homebrew/bin/pdftotext"
            out = subprocess.run([tool, "-l", "6", "-q", str(p), "-"], capture_output=True, text=True, timeout=30)
            return out.stdout[:READ_MAX] if out.returncode == 0 else None
    except Exception as e:                          # noqa: BLE001 (unreadable: judged by its name as before)
        print(f"promises: cannot read {p.name}: {type(e).__name__}", file=sys.stderr)
    return None


def base(what) -> str:
    """WHAT without the corrected-version marks again put on it."""
    tail, what = i18n.t("server.promise.fixed", what="").strip(), str(what or "").rstrip()
    while tail and what.endswith(tail) and len(what) > len(tail):
        what = what[:-len(tail)].rstrip()
    return what


def one_clock(d, r):
    """The checkpoint's finished piece falls due when he was told it comes: the earliest open promise of that work."""
    job = leaf(d, r) if r else None
    if job and d.checkpoint.card(job["id"]):
        key = d.checkpoint.key_of(job["id"])
        ats = [x["at"] for x in open_rows() if x.get("job") and d.checkpoint.key_of((leaf(d, x) or {"id": ""})["id"]) == key]
        if ats:
            d.checkpoint.promised(key, min(ats))


def covers(d, job) -> bool:
    """He was given a time for what JOB makes: its lateness is said from here, not by the checkpoint too."""
    return any((leaf(d, r) or {}).get("id") == job["id"] for r in open_rows())


# ---------------------------------------------------------------- 3. it is there

def sha(p) -> str:
    """The name core/rich.py stores this content under; '' when unreadable."""
    try:
        st = os.stat(p)
        key = (str(p), st.st_size, st.st_mtime_ns)
        if key not in _shas:
            h = hashlib.sha1()
            with open(p, "rb") as fh:
                for part in iter(lambda: fh.read(1 << 20), b""):
                    h.update(part)
            _shas[key] = h.hexdigest()[:12]
        return _shas[key]
    except OSError:
        return ""


def ended(p) -> bool:
    """The file's own end is there: a copy or a render cut half way is not a piece."""
    ext, size = p.suffix.lower().lstrip("."), p.stat().st_size
    with open(p, "rb") as fh:
        if ext in ("mp4", "mov", "m4v"):
            at, seen = 0, set()
            while at + 8 <= size:
                fh.seek(at)
                head = fh.read(16)
                n = int.from_bytes(head[:4], "big")
                n = int.from_bytes(head[8:16], "big") if n == 1 else size - at if n == 0 else n
                if n < 8:
                    return False
                seen.add(head[4:8])
                at += n
            return at == size and {b"moov", b"mdat"} <= seen
        fh.seek(max(0, size - 2048))
        tail = fh.read()
    if ext in ("pptx", "docx", "xlsx", "zip"):
        return zipfile.is_zipfile(p)
    return {"pdf": b"%%EOF" in tail, "png": b"IEND" in tail, "jpg": b"\xff\xd9" in tail, "jpeg": b"\xff\xd9" in tail}.get(ext, True)


_written = {}     # path -> (size, mtime_ns) of a look that found no writer


def written(p) -> bool:
    """Some process holds the file open for writing. lsof walks every process (~1.6 s, 0.8 s CPU): a file unchanged
 since a look that found no writer is not asked again; one found open is asked every time (four
 finished pictures were asked every few seconds, the service's own load)."""
    st = p.stat()
    key, mark = str(p), (st.st_size, st.st_mtime_ns)
    if _written.get(key) == mark:
        return False
    try:
        r = subprocess.run(["/usr/sbin/lsof", "-w", "-Fa", "--", str(p)], capture_output=True, text=True, timeout=15)
        hit = any(x in ("aw", "au") for x in r.stdout.split())
    except (OSError, subprocess.SubprocessError):
        return False
    if hit:
        _written.pop(key, None)
    else:
        _written[key] = mark
    return hit


def whole(p, now) -> bool:
    st = p.stat()
    key, mark = str(p), (st.st_size, st.st_mtime_ns)
    if _steady.get(key, (None, 0))[0] != mark:
        _steady[key] = (mark, now)
        return False
    checkable = p.suffix.lower().lstrip(".") in ("mp4", "mov", "m4v", "pdf", "png", "jpg", "jpeg", "pptx", "docx", "xlsx", "zip")
    return st.st_size > 0 and now - _steady[key][1] >= (STEADY_S if checkable else PLAIN_S) and ended(p) and not written(p)


def shown() -> dict:
    """{file name in the chat: (message, time)} of everything AI Legion has sent."""
    return {n: (r["id"], r["ts"]) for r in ledger._lines(ledger.state_dir() / "web" / "chat.jsonl") if r.get("rich") and r.get("role") == "tenthlegion" for n in names(r)}


def ready(r, job, now) -> list:
    """The pieces that can go out: whole, and newer than the promise (an older one only once its time has come)."""
    out, working = {}, bool(job) and job["status"] in LIVE_STATES
    for p in pieces(r, job):
        st = p.stat()
        if not fresh(p, r["said"]) and (now < r["at"] - LEAD_S or working) or not whole(p, now):
            continue
        name = p.name if r["files"] else str(p)      # one agreed name found in two folders is one piece: the newest
        if name not in out or st.st_mtime > out[name].stat().st_mtime:
            out[name] = p
    return list(out.values())


def unsettled(r, job, files, now) -> bool:
    """Part of the batch is still settling: a text piece needs longer than a picture (55 went out with
 its two screenshots, the report.md written 8 s before was left behind)."""
    for p in pieces(r, job):
        seen = _steady.get(str(p))
        if p not in files and fresh(p, r["said"]) and (not seen or now - seen[1] < PLAIN_S + 30):
            return True
    return False


def more(d, r, tell, now):
    """Pieces put into the folder after the promise was kept (or put to him): sent once each, by the program, never
 left to an agent's report."""
    since = ledger.ts_of(r["sent"]["at"])
    had = set(r.get("shas") or ()) | set(r["sent"].get("shas") or ()) | set(r.get("more") or ())
    new = [p for p in inbox(r) if fresh(p, since) and sha(p) not in had and suits(r, p)]
    new = new if covered(r, new) else []
    new = [p for p in new if whole(p, now)]           # lsof only for what has not gone out yet
    if not new or unsettled(dict(r, said=since), None, new, now):
        return None
    old = " ".join(shown())
    send_ = [p for p in new if sha(p) not in old]
    if send_:
        tell(r["chan"], i18n.t("server.promise.more", what=r["what"]) + "".join(f"\n\n![{p.stem}](<{p}>)" for p in send_[:6]))
    put(r["id"], more=[*(r.get("more") or []), *[sha(p) for p in new]])


def land(d, r, job, files, tell, busy, now):
    """FILES of promise R are there: looked at, sent, or held for the look while it is early."""
    old = shown()
    for p in files:
        hit = next((v for n, v in old.items() if any(x and x in n for x in (sha(p), *(r.get("shas") or ())))), None)
        if hit and ledger.ts_of(hit[1]) >= r["said"]:
            return close(r["id"], hit[0], sha(p), hit[1])
        if hit:                                     # he has had this very file before the promise: not the new one
            files = [x for x in files if x != p]
    if not files:
        return None
    first = r["state"] == "open"
    look = r.get("look") if not first else register(d, job, files)
    hold = bool(job) and d.checkpoint.system_asked(d.checkpoint.key_of(job["id"]))
    if hold and not look and pictures(d, files):    # no comparison to look at: he never gets it, the agent hears what is missing
        if r.get("held") != sha(files[0]) and job["status"] in d.LIVE:
            d.follow(job["id"], i18n.t("prompts.checkpoint.system_missing", tool=d.checkpoint.tool()))
        return put(r["id"], state="open", held=sha(files[0]), look=None)
    if hold and not look and d.checkpoint.stage_now(d.checkpoint.key_of(job["id"])):     # a report about it waits for the pictures to pass
        return None
    if first:
        r = put(r["id"], state="landed", landed=now, look=look, sha=sha(files[0])) or r
    c = verdict(d, look)
    late = not hold and (r["slips"] > 0 or now >= r["at"] - LEAD_S)
    if hold and c and c["state"] == d.checkpoint.PENDING and now >= r["at"]:       # still looked at: he hears a new time instead
        return put(r["id"], state="open")
    if c and c["state"] == d.checkpoint.PENDING and not late:
        return None
    if c and c["state"] == d.checkpoint.BACK and not late:
        return put(r["id"], state="open", held=r["sha"], look=None)
    if busy(r["chan"]) and now - r["landed"] < BUSY_S:
        return None
    return send(d, r, files, c, tell, now)


def pictures(d, files) -> list:
    cp = d.checkpoint
    return [p for p in files if cp.filmsheet.is_film(p) or p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")][:cp.MAX_IMAGES]


def register(d, job, files):
    """Start the look at once, as the finished piece or, when an earlier stage never passed, as the first one still open;
 None when this work has no checkpoint. The row is marked: it is looked at like a finished piece (looks.piece)."""
    cp = d.checkpoint
    if not job or not cp.card(job["id"]):
        return None
    pics, key = pictures(d, files), cp.key_of(job["id"])
    like = next((x for x in reversed(cp.rows_of(key)) if x.get("system") and x.get("made")), None) if cp.system_asked(key) else None
    for stage in dict.fromkeys((cp.STAGES[-1], cp.stage_now(key))) if pics else ():
        try:
            row = cp.add(job["id"], stage, pics, i18n.t("prompts.promise.look_note"), like=like) if stage else None
        except (cp.Refused, OSError, ValueError) as e:
            print(f"promises: {job['id']} not registered as {stage}: {e}", file=sys.stderr)
            continue
        if row:
            cp.edit(lambda x: [r.update(promised=True) for r in x["rows"] if r["id"] == row["id"]] and None)
            return row["id"]
    return None


def verdict(d, look):
    return next((c for c in d.checkpoint.index()["rows"] if c["id"] == look), None) if look else None


def fit(p, tmp) -> Path:
    """P itself, or a film too large for the chat made smaller by the hardware encoder."""
    if p.stat().st_size <= BIG or p.suffix.lower().lstrip(".") not in FILM:
        return p
    tool = lambda n: shutil.which(n) or f"/opt/homebrew/bin/{n}"         # noqa: E731
    secs = float(subprocess.run([tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)], capture_output=True, text=True, timeout=30).stdout.strip() or 0)
    rate = int(BIG * 0.82 * 8 / max(secs, 1)) - 128000
    out = Path(tmp) / f"{p.stem}.mp4"
    subprocess.run([tool("ffmpeg"), "-loglevel", "error", "-y", "-i", str(p), "-vf", "scale='min(1280,iw)':-2", "-c:v", "h264_videotoolbox", "-b:v", str(max(rate, 200000)), "-c:a", "aac", "-b:a",
                    "128k", "-movflags", "+faststart", str(out)], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=900)
    return out if out.stat().st_size <= BIG else p


def send(d, r, files, c, tell, now):
    r = put(r["id"], state="sending", sha=sha(files[0])) or r
    note = ""
    if c and c["state"] == d.checkpoint.PENDING:
        note = i18n.t("server.promise.look_runs")
    elif c and c["state"] == d.checkpoint.BACK:
        note = i18n.t("server.promise.look_back", why=(c.get("verdict") or {}).get("summary") or "")
    late = (now if not r.get("given") else 0 if r["given"] == "?" else ledger.ts_of(r["given"])) - r["first"]
    when = i18n.t("server.promise.later", at=clock(r["first"]), min=round(late / 60)) if late >= 60 else ""
    with tempfile.TemporaryDirectory(prefix="tenthlegion-promise-") as tmp:
        show, left = [], []
        for p in files[:6]:
            try:
                q = fit(p, tmp)
            except (OSError, ValueError, subprocess.SubprocessError):
                q = p
            (show if q.stat().st_size <= BIG else left).append(q)
        text = i18n.t("server.promise.here", what=r["what"], when=when, note=note) + "".join(f"\n\n![{r['what']}](<{q}>)" for q in show) + "".join(
            "\n\n" + i18n.t("server.promise.too_big", path=q) for q in left)
        shas = [x for x in dict.fromkeys(map(sha, files + show)) if x]      # a film made smaller is another file to the chat
        put(r["id"], shas=shas)
        tell(r["chan"], text)
    put(r["id"], state="sent", sent={"at": ledger.now_iso(now), "msg": "", "sha": r["sha"], "shas": shas, "via": "promise"})
    if c and c["state"] == d.checkpoint.BACK:
        again(d, r, c, tell, now)


def again(d, r, c, tell, now):
    """The look found faults in a piece he already has: the corrected one is promised too, and he is told when."""
    rows = d.checkpoint.rows_of(c["card"]) if c.get("card") else []
    if any(x["state"] == d.checkpoint.PASS and x["at"] > c["at"] for x in rows) or any(x.get("fixes") == r["id"] and x["state"] == "sent" for x in load()["rows"]):
        put(r["id"], look=None)                     # a later version has passed or gone out: nothing left to announce
        return
    at = round_up(now + 45 * 60)
    what = i18n.t("server.promise.fixed", what=base(r["what"]))     # replaced, never stacked
    me = dict(r, id="", fixes=r["id"], what=what, said=now)
    keep = [f for f in r["files"] if owns(me, f, leaf(d, r), now=now)]

    def go(x):
        for old in x["rows"]:
            if old["id"] == r["id"]:
                old["look"] = None
        if any(y["state"] in OPEN and y.get("fixes") == r["id"] for y in x["rows"]):
            return None
        x["n"] += 1
        new = dict(r, shas=[], id=f"P{x['n']}", what=what, files=keep, at=at, first=at, said=now, state="open", moves=[], slips=0, looked=0, sent=None, look=None, fixes=r["id"], sha="")
        x["rows"].append(new)
        return dict(new)
    if edit(go):
        tell(r["chan"], i18n.t("server.promise.fix_at", what=r["what"], why=(c.get("verdict") or {}).get("summary") or "", at=clock(at)))


def unsent(text, chat=None) -> str:
    """TEXT without the pieces that went out from here: a job's report (CHAT None) attaches them again, a reply in
 CHAT may too, but only those sent since his last message there, for he may well ask for one once more."""
    if "![" not in text or not path().exists():
        return text
    sent = [r for r in load()["rows"] if r["state"] == "sent" and r["sent"]["via"] == "promise" and r["sent"].get("sha")]
    if sent and chat is not None:
        conv = "home" if str(chat) == "web" else str(chat)
        him = max([r["ts"] for r in ledger._lines(ledger.state_dir() / "web" / "chat.jsonl") if r.get("role") == "user" and (r.get("conv") or "home") == conv] or [""])
        sent = [r for r in sent if r["chat"] == conv and r["sent"]["at"] >= him]
    gone = {x: r["sent"]["at"] for r in sent for x in r["sent"].get("shas") or [r["sent"]["sha"]]}

    def sub(m):
        f = Path((m.group(2) or m.group(3) or "").replace("file://", ""))
        at = gone.get(sha(f)) if gone and f.is_absolute() else None
        return i18n.t("server.promise.already", what=m.group(1), at=clock(ledger.ts_of(at))) if at else m.group(0)
    return re.sub(r"!\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|([^)\s]+))\s*\)", sub, text) if gone else text


# ---------------------------------------------------------------- 4. has he got it: the one verdict

def flat(r) -> bool:
    """R can be kept by words alone: an answer, or a thing put to use, live or sent to somebody else. A draft, and a file
 of a kind he was to see (a PDF, a picture), is there only once it is in the chat."""
    what = base(r["what"])
    return r["kind"] == "words" or not stage_of(what) and (not kinds_of(what) or any(_p(k).search(what) for k in ("kind_page", "kind_app", "elsewhere")))


def parts_of(text) -> list:
    return [s for s in re.split(r"[\u3002\uff01\uff1f\uff1b\uff0c!?;,\n]|\.\s", str(text or "").replace("*", "")) if s.strip()]


def soon(r, s) -> bool:
    """The clause S speaks of what is still to come, was not made, or of a part or an early version R does not name."""
    bit, first = _p("bit").search(s), _p("first")
    named = bit and (bit.group(0) in r["what"] or first.search(bit.group(0)) and first.search(r["what"]))
    return bool(_p("soon").search(s) or _p("unmade").search(s) or bit and not named)


def ready_words(r, s) -> bool:
    """The clause S says something is there: in use, live or sent; for an answer in words "done" is enough."""
    return bool(_p("live").search(s) or r["kind"] == "words" and _p("made").search(s)) and not soon(r, s)


def replies(d, r, job) -> list:
    """[(line, the ended job behind it or None)] of R's conversation since the word that may have handed it over in words:
 a report of R's own work, or a line of AI Legion's that says so of this piece. Never its own clock lines."""
    if not flat(r):
        return []
    chain = {j["id"]: j for j in chain_of(d, job)}
    out = []
    for x in ledger._lines(ledger.state_dir() / "web" / "chat.jsonl"):
        text = str(x.get("text") or "")
        if x.get("role") != "tenthlegion" or x.get("nopush") or ledger.ts_of(x["ts"]) <= r["said"] or x["id"] in (r.get("msgs") or [r["msg"]]):
            continue
        by = chain.get((x.get("job") or {}).get("id"))
        if (x.get("conv") or "home") != r["chat"] and not (by and r["kind"] == "words"):       # 12/28: its report came in another conversation
            continue
        if by:                                      # its mark is that of listen's own lines, which is why's was never read
            if by["status"] in d.LIVE or unmade(r, by):
                continue
            if r["kind"] == "words" and not waits(r, text) or any(ready_words(r, s) for s in parts_of(text)):
                out.append((x, by))
        elif not x.get("job") and (mine(text) or text.startswith(intake_noise())):
            continue
        elif any(ready_words(r, s) and (about(r, s) or like(s, r["what"]) >= NEAR) for s in parts_of(text)) or r["kind"] == "words" and like(subject(r["what"]), text) >= FIT and not waits(r, text):
            out.append((x, None))
    return out[-LINES_MAX:]


def waits(r, text) -> bool:
    """TEXT hands nothing over: all it says of being ready is still to come ("nearly done, five more minutes")."""
    told = [s for s in parts_of(text) if _p("soon").search(s) or _p("live").search(s) or _p("made").search(s) or _p("unmade").search(s)]
    return bool(told) and all(soon(r, s) for s in told)


def judged(d, r, job, now, ask=None) -> dict:
    """{answer: given / not / unclear, msg, quote, at, job}: whether words of the chat have handed R over. No line that
 could: "not", for free. Else one small model call for each new set of lines, its quote checked against the line;
 without ASK, or while no answer can be had, "unclear"."""
    lines = replies(d, r, job)
    if not lines:
        return {"answer": "not"}
    key = hashlib.sha1("|".join([r["what"], *[x["id"] for x, _ in lines]]).encode()).hexdigest()[:12]
    old = r.get("judged") or {}
    if old.get("key") == key and (old["answer"] != "unclear" or old.get("sure")):
        return old
    if not ask or old.get("key") == key and now < old.get("next", 0):
        return {"answer": "unclear", "at": lines[-1][0]["ts"]}
    got = {"key": key, "answer": "unclear", "next": now + 3 * RETRY_S, "at": lines[-1][0]["ts"]}
    try:
        words = "\n\n".join(f"[{x['id']}] {str(x['ts'])[5:16].replace('T', ' ')} {'AI Legion' if not by else 'report of the agent on it' + (' (its job as a whole was not finished)' if (by.get('supervise') or {}).get('verdict') == 'unfinished' else '')}: {str(x.get('text') or '')[:1500]}\nattached: "
                            + (", ".join(str(m.get("caption") or m.get("name")) for m in x.get("rich") or [] if isinstance(m, dict)) or "-") for x, by in lines)
        told = {x["id"]: x["text"] for x in ledger._lines(ledger.state_dir() / "web" / "chat.jsonl") if x.get("id") in (r.get("msgs") or [r["msg"]])}
        rest = [x["what"] for x in rivals(r, now) if x["state"] in OPEN]
        ans = ask(i18n.t("prompts.promise.given_system"), i18n.t("prompts.promise.given", what=r["what"], kind=r["kind"], quote=r["quote"], word="\n---\n".join(t[:900] for t in list(told.values())[-3:]) or "-",
                                                               others="\n".join(rest) or "-", lines=words), GIVEN)
        got.update(answer=ans["answer"], sure=True)
        if ans["answer"] == "given":
            hit = next(((x, by) for x, by in lines if x["id"] == ans["msg"]), None)
            q = str(ans.get("quote") or "")
            stands = hit and len(ledger.norm(q)) >= 4 and ledger.norm(q) in ledger.norm(hit[0]["text"])
            if stands and not waits(r, q) and (r["kind"] == "words" or any(ready_words(r, s) for s in parts_of(q))):
                got.update(msg=hit[0]["id"], quote=ledger._clip(q, 120), at=hit[0]["ts"], job=(hit[1] or {}).get("id") or "")
            else:                                   # it named words that do not say so: nothing to go by
                got["answer"] = "unclear"
    except Exception as e:                          # noqa: BLE001 (model or network away: looked into again)
        print(f"promises: {r['id']} not judged, {type(e).__name__}", file=sys.stderr)
    put(r["id"], judged=got)
    return got


def verdict_of(d, r, job, now, ask=None) -> str:
    """Has he got R, by the newest chat and files: "given" (settled here, with its message and proof), "unclear" or "not".
 Asked before a word is said about R being late or moved, before work on it is given out and before it is settled."""
    r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
    if r["state"] == "sent" or handed(d, r, job):
        return "given"
    got = judged(d, r, job, now, ask)
    if got["answer"] == "given":
        close(r["id"], got["msg"], at=got["at"], proof="words: " + got["quote"], job=got.get("job") or r["job"])
    return got["answer"]


def owing(d, r, job, tell, now, ask=None, exam=False) -> bool:
    """R is really still owed: only then may it be called late, moved, asked about or worked on again. While that is
 unclear the agent who reported is asked once, and past the time he hears that it is being checked, never "late"."""
    v = verdict_of(d, r, job, now, ask)
    if v != "unclear":
        if v == "not" and r.get("doubt"):
            put(r["id"], doubt=None)
        return v == "not"
    r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
    r = r if r.get("doubt") else put(r["id"], doubt=now) or r
    if now - r["doubt"] > CHECK_S:
        return True
    got = r.get("judged") or {}
    if (exam or now >= r["at"]) and r.get("checking") != r["at"]:
        put(r["id"], checking=r["at"])
        tell(r["chan"], i18n.t("server.promise.checking", what=r["what"], at=clock(ledger.ts_of(got.get("at") or replies(d, r, job)[-1][0]["ts"]))))
    if got.get("sure") and not exam and not r.get("probed") and job and job["status"] == "done":
        put(r["id"], probed=ledger.now_iso(now))
        try:
            folder(r).mkdir(parents=True, exist_ok=True)
            nxt = d.follow(job["id"], i18n.t("prompts.promise.check", what=r["what"], at=clock(r["first"]), folder=folder(r)))
            put(r["id"], job=(nxt.get("continued") or nxt.get("job") or job)["id"])
        except Exception as e:                      # noqa: BLE001 (refused: the time above runs out and it is said as it stands)
            print(f"promises: {r['id']} not checked: {e}", file=sys.stderr)
    return False


def has(d, job, stage) -> bool:
    """He has STAGE of JOB's visual work: a picture registered for it and not sent back is in the chat, or its promise is kept."""
    cp, old = d.checkpoint, " ".join(shown())
    key = cp.key_of(job["id"])
    if any(sha(p) and sha(p) in old for c in cp.rows_of(key) if c["stage"] == stage and c["state"] not in (cp.OLD, cp.BACK) for p in c["images"]):
        return True
    return any(stage_of(r["what"]) == stage and (leaf(d, r) or {}).get("id") == job["id"] and verdict_of(d, r, job, time.time()) == "given" for r in open_rows())


# ---------------------------------------------------------------- 5. it will not be there

def round_up(ts) -> float:
    return -(-ts // 300) * 300


def timed(d, r) -> dict:
    """The timed dispatch (dispatch/scheduled.py) made in this conversation, or standing for the very minute promised, that
 does an unbound promise, {} when none ("nobody can be sent" while stood for
 11:18 with that very work;: the same, the 10:00 job had been set from another conversation)."""
    chat, best, score = r["chan"].get("chat_id"), {}, FIT
    for s in d.scheduled.items(d.STATE, ("pending", "firing", "fired")):
        at = ledger.ts_of(s.get("at") or "")
        if (s.get("origin") or {}).get("chat_id") != chat and abs(at - r["first"]) > 60 or not r["said"] - 60 <= at <= r["first"] + TIMED_S or s["status"] == "fired" and not s.get("job"):
            continue
        k = like(base(r["what"]), f"{s.get('title') or ''} {s.get('prompt') or ''}")
        if k >= score:
            best, score = s, k
    return best


def facts(d, r, job) -> dict:
    """{state, why, ends}: how the work really stands, from records alone."""
    from core import backlog
    if not backlog.is_up():
        return {"state": "net", "why": i18n.t("server.promise.why_net"), "ends": 0}
    s = timed(d, r) if not job else {}
    if s and s["status"] != "fired":
        return {"state": "timed", "why": i18n.t("server.promise.why_timed", at=clock(ledger.ts_of(s["at"]))), "ends": ledger.ts_of(s["at"]) + TIMED_RUN_S}
    if not job:
        return {"state": "nobody", "why": i18n.t("server.promise.why_nobody"), "ends": 0}
    if job["status"] not in d.LIVE:
        return {"state": "ended", "why": i18n.t("server.promise.why_ended", project=job["project"], at=(job.get("finished") or "")[11:16]), "ends": 0}
    if job.get("paused") or job["status"] == "queued":
        return {"state": "paused", "why": i18n.t("server.promise.why_paused", project=job["project"]), "ends": 0}
    import eta
    est = eta.estimate(job)
    why = i18n.t("server.promise.why_resumed" if r.get("taken") == job["id"] else "server.promise.why_live", project=job["project"], id=job["id"])
    return {"state": "live", "why": why, "ends": est.get("end") or 0}


def rule(r, f, now) -> tuple:
    """(new time, why) without a model: the estimate when it is near, else a step that grows with every slip."""
    n = r["slips"]
    step = max(STEP_MIN, 15 if not n else 30 * n) * 60
    at = f["ends"] if f["state"] == "timed" or now + STEP_MIN * 60 <= f["ends"] <= now + 3 * 3600 else max(now, r["at"]) + step
    return at, f["why"]


def look_ahead(d, r, job, ask, now):
    """Before the time: can it still be kept? The answer is kept on the row; said by late."""
    f = facts(d, r, job)
    at, why = rule(r, f, now)
    keeps, known = False, f["ends"] > now
    held = r.get("held") and i18n.t("server.promise.why_look")
    if f["state"] == "live":
        try:
            import progress
            line = progress.row(job)
            chain = [x["text"][:300] for x in progress.chain(job["id"])["items"][-8:]]
            ans = ask(i18n.t("prompts.promise.ahead_system"), i18n.t(
                "prompts.promise.ahead", now=stamp(now), at=stamp(r["at"]), what=r["what"], doing=job.get("progress") or line.get("doing") or line.get("said") or "-", chain="\n".join(chain) or "-",
                files="\n".join(f"{p} {p.stat().st_size} bytes" for p in places(r, job)) or "none yet", told=job_line(job)), AHEAD)
            t = ts_at(ans["ready_at"])
            keeps = t <= r["at"] + 60
            if now + 60 <= t <= now + 24 * 3600:
                at, known = max(t, now + STEP_MIN * 60 * (1 + r["slips"])), True
            why = ledger._clip(ans["why"], 80) or why
        except Exception as e:                      # noqa: BLE001 (by rule then: never silent)
            print(f"promises: {r['id']} read by rule, {type(e).__name__}", file=sys.stderr)
    put(r["id"], ahead={"for": r["at"], "keeps": keeps, "at": at, "why": held or why, "state": f["state"], "known": known})


def matter_of(r):
    """The ledger matter this promise is a piece of: its title opens the promise's words, or nearly all of it is there."""
    best, score = None, 0.0
    for it in ledger.items():
        if it.get("closed"):
            continue
        t = ledger.norm(it["title"])
        k = 1.0 if t and ledger.norm(r["what"]).startswith(t) else like(it["title"], r["what"])
        if k > score:
            best, score = it, k
    return best if score >= 0.8 else None


def resume(d, r, job) -> tuple:
    """(job, why not): nobody is on the piece. Its own session is taken up again, else the newest work of its matter
 (bound only, when that runs); the job id goes on the promise. Nothing to take up: (None, the reason)."""
    if not job:
        it = matter_of(r)
        job = leaf(d, {"job": it["jobs"][-1]}) if it and it.get("jobs") else None
        if not job:
            return None, i18n.t("server.promise.why_unplaced")
        if job["status"] in d.LIVE:
            put(r["id"], job=job["id"])
            return dict(job, bound=True), ""
    if job["status"] in d.LIVE:
        return dict(job, bound=True), ""
    other = sibling(d, job)
    if other:                                       # 459d re-took while M0003's 4d2d stood queued
        put(r["id"], job=other["id"])
        return dict(other, bound=True), ""
    try:
        folder(r).mkdir(parents=True, exist_ok=True)
        got = d.follow(job["id"], i18n.t("prompts.promise.resume", what=r["what"], at=clock(r["first"]), folder=folder(r)))
    except Exception as e:                          # noqa: BLE001 (refused or broken: said, never moved silently)
        return None, i18n.t("server.promise.why_refused", project=job["project"], why=ledger._clip(str(e), 100))
    nxt = got.get("continued") or got.get("job") or job
    put(r["id"], job=nxt["id"])
    return nxt, ""


def sibling(d, job):
    """A live job of the open ledger matter JOB's chain belongs to: the matter's work goes on there, never twice."""
    ids = view.roots(d, job)
    held = [set(it["jobs"]) for it in ledger.items() if not it.get("closed") and ids & set(it["jobs"])]
    if not held:
        return None
    return next((j for j in d.live_jobs() if not j.get("standing") and any(view.roots(d, j) & h for h in held)), None)


def stuck(d, r, job, why, tell, now):
    """Moved twice already, or nobody can be sent: one plain question to him, then only watched for the piece."""
    on = i18n.t("server.promise.stuck_on", id=job["id"], project=job["project"]) if job and job["id"] not in why else ""
    tell(r["chan"], i18n.t("server.promise.stuck" if r["slips"] else "server.promise.stuck_now", what=r["what"], was=clock(r["first"]), n=r["slips"], why=why, on=on))
    put(r["id"], stuck=ledger.now_iso(now), stuck_why=why, ran=0, woke=0, runs=0)


def take_up(d, r, job):
    """The work ended with nothing handed over and the time is not near: its session goes on, nothing is said yet."""
    nxt, why = resume(d, r, job)
    put(r["id"], taken=nxt["id"] if nxt and not nxt.get("bound") else "-", took=(r.get("took") or 0) + 1)
    if why:
        print(f"promises: {r['id']} not taken up: {why}", file=sys.stderr)


def worked(job, since, now) -> tuple:
    """(seconds, first start) JOB was at work after SINCE, by its own record of freezes; (0, 0) when it kept none."""
    t, ran, woke = max(since, ledger.ts_of(job.get("created") or "")), 0, 0
    log = [(ledger.ts_of(x["since"]), ledger.ts_of(x.get("until") or "") or now) for x in [*(job.get("paused_log") or []), job.get("paused") or {}] if x.get("since")]
    for a, z in sorted(log) + [(now, now)] if log else ():
        if a > t:
            ran, woke = ran + a - t, woke or t
        t = max(t, z)
    return ran, woke


def once_more(d, r, job, ask, tell, now, key, at=0, **kw):
    """The one line he still hears after the question; AT is the new time when one can be given. Not when he has it."""
    if not owing(d, r, job, tell, now, ask):
        return
    tell(r["chan"], i18n.t(key, what=r["what"], at=clock(at or now), **kw))
    put(r["id"], again=ledger.now_iso(now), **({"at": at, "moves": [*r["moves"], {"from": r["at"], "to": at, "why": "again", "msg": "", "at": ledger.now_iso(now)}][-30:]} if at else {}))


def onward(d, r, job, ask, tell, now):
    """Put to him already: work that ended is taken up again, SLIPS_MAX times at
 most. He hears once more, never twice, whatever becomes of the work: stopped and gone on, once it has worked RUN_S in
 all or QUIET_S after the question; never stopped, after LONG_S of work (12/22 worked 10:55-17:21); taken up in vain, when the last one ended; nobody on it, after LONG_S."""
    live = job and job["status"] in d.LIVE
    running = live and not job.get("paused") and job["status"] != "queued"
    asked, local = ledger.ts_of(r["stuck"]), datetime.fromtimestamp(now, localtz.zone())
    if live and "ran" not in r:                     # put to him before this was counted
        ran, woke = worked(job, asked, now)
        r = put(r["id"], ran=ran, woke=woke or r.get("runs") or (now if running else 0), runs=now if running else 0, idle=bool(r.get("idle") or ran or job.get("paused"))) or r
    if running and not r.get("runs"):
        r = put(r["id"], runs=now, woke=r.get("woke") or now) or r
    elif not running and (not r.get("idle") or r.get("runs")):
        r = put(r["id"], idle=True, runs=0, ran=(r.get("ran") or 0) + (now - r["runs"] if r.get("runs") else 0)) or r
    ran = (r.get("ran") or 0) + (now - r["runs"] if running else 0)
    quiet = r.get("again") or local.hour >= NIGHT[0] or local.hour < NIGHT[1]
    if not live:
        over = ledger.ts_of((job or {}).get("finished") or r["stuck"]) + 90
        if (job or {}).get("status") == "aborted":
            return
        if (r.get("took") or 0) < SLIPS_MAX:
            if now > max(over, r.get("retry") or 0):
                put(r["id"], retry=now + 1800)
                if owing(d, r, job, tell, now, ask):
                    take_up(d, r, job)
        elif not quiet and now > (over if job else asked + LONG_S) and not settling(r, job, now) and facts(d, r, job)["state"] != "net":
            why = i18n.t("server.promise.why_spent", project=job["project"], n=r["took"], since=clock(asked), min=math.ceil(ran / 60)) if job else i18n.t("server.promise.why_nobody")
            once_more(d, r, job, ask, tell, now, "server.promise.unsure", why=why)
            from . import keeper
            keeper.poke()
        return
    if quiet or (ran < RUN_S and now - asked < QUIET_S if r.get("idle") else ran < LONG_S):
        return
    f = facts(d, r, job)
    if f["state"] == "net":                         # nothing reaches him now: said once the network is back
        return
    share = ran / max(now - (r.get("woke") or r["runs"]), 1) if ran >= RUN_S else 0
    if share < SHARE:
        return once_more(d, r, job, ask, tell, now, "server.promise.no_time", project=job["project"], since=clock(asked), min=int(ran // 60))
    if not running:                                 # steady until just now: its time is given once it goes on
        return once_more(d, r, job, ask, tell, now, "server.promise.unsure", why=f["why"]) if now - asked >= LONG_S else None
    look_ahead(d, r, job, ask, now)
    r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
    a = r["ahead"]
    at = round_up(now + max((a["at"] - now) / share, STEP_MIN * 60))
    if r.get("idle"):
        return once_more(d, r, job, ask, tell, now, "server.promise.again", at)
    why = i18n.t("server.promise.why_steady", project=job["project"], since=clock(asked), why=a["why"])
    once_more(d, r, job, ask, tell, now, "server.promise.still" if a["known"] else "server.promise.unsure", at if a["known"] else 0, why=why)


def late(d, r, job, tell, now, ask=None):
    """Say the new time and the reason, once per time; the record moves with it. What he already has is not late."""
    if not owing(d, r, job, tell, now, ask):
        return None
    a = r.get("ahead") or {}
    if a.get("for") != r["at"] or a.get("keeps"):   # nothing read in time, or it was thought to be on time
        f = facts(d, r, job)
        at, why = rule(r, f, now)
        a = {"at": at, "why": why, "state": f["state"]}
    refused = ""
    if a["state"] in ("ended", "nobody"):          # "picking it up now" while nobody was sent
        job, refused = resume(d, r, job)
        if job:
            a = dict(a, state="resumed", why=i18n.t("server.promise.why_bound" if job.get("bound") else "server.promise.why_resumed", project=job["project"], id=job["id"]))
    none = r.get("spent") or 0
    if none > (r.get("none_said") or 0) and now - none < 86400:       # said once: it was tried and not made
        a = dict(a, why=i18n.t("server.promise.why_unmade", at=clock(none), why=a["why"]))
        refused = refused and a["why"]
        put(r["id"], none_said=none)
    if r.get("other"):
        a = dict(a, why=i18n.t("server.promise.why_other", files=i18n.t("server.promise.sep").join(r["other"]), why=a["why"]))
    if refused or r["slips"] >= SLIPS_MAX:
        return stuck(d, r, job, refused or a["why"], tell, now)
    at = round_up(max(a["at"], now + STEP_MIN * 60))
    local = datetime.fromtimestamp(at, localtz.zone())
    if r["slips"] and (local.hour >= NIGHT[0] or local.hour < NIGHT[1]):
        at = (local + timedelta(days=local.hour >= NIGHT[0])).replace(hour=NIGHT[1], minute=30).timestamp()
    tell(r["chan"], i18n.t("server.promise.late_nobody" if a["state"] in ("ended", "nobody") else "server.promise.late", what=r["what"], was=clock(r["at"]), at=clock(at), why=a["why"]))

    def go(x):
        y = next(y for y in x["rows"] if y["id"] == r["id"])
        y["moves"] = (y["moves"] + [{"from": y["at"], "to": at, "why": a["why"], "msg": "", "at": ledger.now_iso(now)}])[-30:]
        y.update(at=at, slips=y["slips"] + 1, looked=0)
        return dict(y)
    one_clock(d, edit(go))
    if a["state"] in ("ended", "nobody"):
        from . import keeper
        keeper.poke()


# ---------------------------------------------------------------- 6. the ledger

def only_time(msg, shown_) -> list:
    """The promises made in message MSG when SHOWN_, the part that is to settle a question, is such a time; else []."""
    ids = [r["id"] for r in load()["rows"] if msg in (r.get("msgs") or [r["msg"]])]
    return ids if ids and (_p("clock").search(shown_ or "") or _p("day").search(shown_ or "")) else []


def asks_when(text) -> bool:
    return bool(_p("when").search(text or ""))


def bind(mid, n, ids, asked, **kw):
    edit(lambda d: d.update(links=[x for x in d["links"] if (x["mid"], x["n"]) != (mid, n)] + [{"mid": mid, "n": n, "ids": ids, "asked": asked, **kw}]))


def paid():
    """Requirements that waited for a promised piece: met once every piece of that answer is in the chat."""
    d = load()
    rows = {r["id"]: r for r in d["rows"]}
    for x in d["links"]:
        got = [rows[i] for i in x["ids"] if i in rows]
        if any(r["state"] in OPEN or r["state"] == "sent" and not r["sent"]["msg"] and r["chan"]["channel"] == "web" for r in got):
            continue
        sent = [r for r in got if r["state"] == "sent"]
        try:
            if not sent and x.get("own") and got:      # called off: the matter opened for it alone goes too
                why = i18n.t("server.promise.off_matter")
                ledger.set_req(x["mid"], x["n"], "void", why)
                ledger.close(x["mid"], why)
            if sent:
                last = max(sent, key=lambda r: r["sent"]["at"])
                said = i18n.t("server.promise.proof", what=i18n.t("server.promise.sep").join(r["what"] for r in sent), at=last["sent"]["at"][11:16])
                ledger.set_req(x["mid"], x["n"], "met", i18n.t("server.promise.proof_how"), said, f"msg:{last['sent']['msg']}" if last["sent"]["msg"] else f"file:{path()}",
                               asked=x["asked"], shown=said, by="promise")
        except ledger.LedgerError as e:
            print(f"promises: {x['mid']} {e}", file=sys.stderr)
        edit(lambda y, x=x: y.update(links=[z for z in y["links"] if z != x]))


# ---------------------------------------------------------------- the beat

def ask_default(d):
    return lambda system, text, schema: d.supervise._ask(d.supervise.judge_bin(d.claude_bin()), system, text, schema, timeout=90, source="promises")


def owed(d, r, now, tell, ask=None):
    """A piece promised in chat that nobody makes: given to the ledger once, whose
 planner sends somebody; its work is then R's. A matter that has it already stays with its own planner."""
    if r.get("matter"):
        try:
            it = ledger.load(r["matter"])
        except ledger.LedgerError:
            return r
        return put(r["id"], job=it["jobs"][-1]) or r if it["jobs"] else r
    if r["kind"] != "file" or r.get("kept") or r.get("fixes") or r["files"] or now - r["said"] < NOBODY_S or now >= r["at"] - LEAD_S or timed(d, r) or inbox(r):
        return r
    job = fitting(d, r, now)
    if job:                                         # sent from the chat after the word
        return put(r["id"], job=job["id"]) or r
    it = matter_of(r)
    if it:
        return put(r["id"], kept=it["id"]) or r
    if not owing(d, r, None, tell, now, ask):       # he has it already: nobody is sent
        return next((x for x in load()["rows"] if x["id"] == r["id"]), r)
    want = ledger._clip(i18n.t("server.promise.owed", what=base(r["what"]), at=clock(r["at"])), ledger.REQ_MAX)
    it = ledger.new(base(r["what"]), [], [want], due=ledger.now_iso(r["at"]), why=i18n.t("server.promise.owed_why", msg=r["msg"]))
    bind(it["id"], it["reqs"][0]["n"], [r["id"]], r["quote"], own=True)
    from . import keeper
    keeper.poke()
    return put(r["id"], matter=it["id"]) or r


def hush(d, r, exam, tell, now, key="server.promise.hush"):
    """R's time passes in his test or interview EXAM, when nothing of AI Legion's works: the later one is written into the
 chat before it, by code alone. No slip of the work: it was stopped for him."""
    from core import examsigns
    if not owing(d, r, leaf(d, r), tell, now, exam=True):
        return None
    at = round_up(examsigns.ends(exam, now) + AFTER_S + min(max(0, r["at"] - exam["start"]), 7200))
    tell(r["chan"], i18n.t(key, what=r["what"], was=clock(r["at"]), at=clock(at)))

    def go(x):
        y = next(y for y in x["rows"] if y["id"] == r["id"])
        y["moves"] = (y["moves"] + [{"from": y["at"], "to": at, "why": "exam", "msg": "", "at": ledger.now_iso(now)}])[-30:]
        y.update(at=at, looked=0)
        return dict(y)
    one_clock(d, edit(go))


def coming(r, now) -> dict:
    """The planned test or interview whose silence begins within SOON_S and covers R's time, {} when none."""
    from core import examsigns, examtime
    for s in examsigns.known(now):
        start = s["at"] - examtime.EARLY_S
        if start - SOON_S <= now < start and start <= r["at"] <= (s["end"] or s["at"] + examsigns.LEN_S):
            return {"start": start, "until": s["end"] or s["at"] + examsigns.LEN_S}
    return {}


def lead_of(r) -> float:
    return min(LEAD_S, max(60, (r["at"] - r["said"]) / 2))


def step(d, r, tell, busy, ask, now, exam=None):
    """One promise on one beat; what could not go out is tried again after RETRY_S."""
    try:
        one_step(d, r, tell, busy, ask, now, exam)
    except Exception:
        put(r["id"], next=now + RETRY_S)
        raise


def one_step(d, r, tell, busy, ask, now, exam=None):
    r = owed(d, r, now, tell, ask) if not r.get("job") and r["state"] == "open" and not exam else r
    if r["state"] not in OPEN:
        return None
    job = leaf(d, r)
    if r["state"] == "sending":                     # the service went down in the middle: what the chat shows decides
        r = put(r["id"], state="landed", landed=r.get("landed") or now) or r
    r = spent(d, r, job)
    others = rivals(r, now)
    keep = [f for f in r["files"] if owns(r, f, job, others, now)]
    if keep != r["files"]:                          # bound to another piece's file: taken off, said in its late line
        r = put(r["id"], files=keep, other=[Path(f).name for f in r["files"] if f not in keep and suits(r, f, job)][:3]) or r
    r = agree(d, r, job, now) if not r["files"] and not exam else r
    lead = lead_of(r)
    if not job and (now >= r["at"] - lead or r["slips"]) and timed(d, r).get("job"):      # the clock started it: its job is the work
        r = put(r["id"], job=timed(d, r)["job"]) or r
        job = leaf(d, r)
    if handed(d, r, job):
        return None
    if now >= r["at"] - lead and (not job or job["status"] not in d.LIVE) and not r["files"]:
        if not job and found(d, r, now)["job"]:       # just bound: its report is read before a file is taken from it
            r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
            r = spent(d, r, leaf(d, r))
            r = put(r["id"], files=[f for f in r["files"] if owns(r, f, leaf(d, r), others, now)]) or r
        else:
            r = found(d, r, now)
        job = leaf(d, r)
    cands = [p for p in ready(r, job, now) if sha(p) != r.get("held")]
    files = [p for p in cands if owns(r, p, job, others, now)]
    if cands != files:
        r = put(r["id"], other=list(dict.fromkeys((r.get("other") or []) + [p.name for p in cands if p not in files]))[:3]) or r
    if files and (unsettled(r, job, files, now) or not covered(r, files)):
        files = []
    if exam and any(p.stat().st_size > BIG for p in files):       # would be encoded smaller: no work of the kind now
        files = []
    if files:
        if now - r["first"] >= 60 and not r.get("given"):         # late by the clock: said only when it was not in use before
            got = judged(d, r, job, now, None if exam else ask)
            r = put(r["id"], given={"given": got.get("at"), "unclear": "?"}.get(got["answer"])) or r
        land(d, r, job, files, tell, busy, now)
        r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
        if r["state"] not in ("open",):
            return
    done = job and job["status"] == "done" and job.get("notified")
    if r["kind"] == "words" and done and answered(d, r, job):
        return None
    if exam:
        return None if r.get("stuck") or settling(r, job, now) and now < r["at"] else hush(d, r, exam, tell, now)
    if not r.get("stuck") and now < r["at"] and not settling(r, job, now):
        soon = coming(r, now)
        if soon:
            return hush(d, r, soon, tell, now, "server.promise.hush_soon")
    if r.get("stuck"):
        return onward(d, r, job, ask, tell, now)
    gone = r.get("job") and not r["slips"] and (not job or job["status"] not in d.LIVE) and now - ledger.ts_of((job or {}).get("finished") or "") > 90 and not places(r, job)
    if (not job or job["status"] not in d.LIVE) and settling(r, job, now):
        return None
    if now >= r["at"]:
        return late(d, r, job, tell, now, ask)
    if gone and now < r["at"] - lead:               # 12/23: hours to go, an ended job is no reason to say it is late
        return None if r.get("taken") or job and job["status"] == "aborted" or not owing(d, r, job, tell, now, ask) else take_up(d, r, job)
    a = r.get("ahead") or {}
    if now >= r["at"] - lead and a.get("for") != r["at"]:
        look_ahead(d, r, job, ask, now)
        r = next((x for x in load()["rows"] if x["id"] == r["id"]), r)
        if not (r.get("ahead") or {}).get("keeps") and r["state"] == "open":
            late(d, r, job, tell, now, ask)
    elif now >= r["at"] - lead and r.get("doubt") and not a.get("keeps"):      # could not be told a moment ago: tried again before the time
        late(d, r, job, tell, now, ask)


def answered(d, r, job) -> bool:
    """R's own work has ended and its report, an answer in words, is in the chat: settled without a model when the task is
 R's and nothing in the report says it is still to come; else the verdict decides before anything is said."""
    if unmade(r, job) or waits(r, (job.get("told") or {}).get("result") or job.get("result")) or (job.get("supervise") or {}).get("verdict") == "unfinished":
        return False
    line = next((x for x in reversed(ledger._lines(ledger.state_dir() / "web" / "chat.jsonl")) if (x.get("job") or {}).get("id") == job["id"] and ledger.ts_of(x["ts"]) >= r["said"]), {})
    if line and like(base(r["what"]), task(job)) < FIT:       # bound to it, but the task is not plainly R's: read first
        return False
    close(r["id"], line.get("id") or "", at=line.get("ts"), via="report", job=job["id"])
    return True


def followup(d, r, tell, now):
    """A piece sent while its look was running: the verdict is read once it is there."""
    c = verdict(d, r["look"])
    if not c or c["state"] == d.checkpoint.PASS or c["state"] == d.checkpoint.OLD:
        put(r["id"], look=None)
    elif c["state"] == d.checkpoint.BACK:
        again(d, r, c, tell, now)


def urgent(r, now) -> bool:
    """Its time has come while the slow part of an earlier beat still runs: said from the beat itself."""
    return r["state"] == "open" and now >= r["at"]


def tick(d, tell, busy=lambda chan: False, ask=None, now=None, exam=None):
    """One beat. TELL(chan, text) sends a line, files in it as media, to the conversation it belongs to and raises when
 it could not; BUSY(chan) says a turn is going on there. EXAM: he is in a test or an interview (examtime.silence): only
 what falls due is looked at, a piece that is there goes out, a later time is said, nothing is started."""
    now, ask = now or time.time(), ask or ask_default(d)
    listen(now, d)
    data = load()
    for t in data["todo"]:
        if t["next"] <= now:
            once("hear", lambda t=t: understand(d, t, ask, now))
            break
    if exam:
        for r in [r for r in open_rows(data) if now >= max(r.get("next", 0), r["at"] - lead_of(r))]:
            once(r["id"], lambda r=r: step(d, r, tell, busy, ask, now, exam))
        return
    for r in [r for r in open_rows(data) if now >= r.get("next", 0)]:
        if not once(r["id"], lambda r=r: step(d, r, tell, busy, ask, now)) and urgent(r, now) and once(r["id"] + "!", lambda r=r: overtime(d, r, tell, now)):
            continue
    for r in [r for r in data["rows"] if r["state"] == "sent" and r.get("look")]:
        once(r["id"], lambda r=r: followup(d, r, tell, now))
    for r in [r for r in data["rows"] if r["state"] == "sent" and now - ledger.ts_of(r["sent"]["at"]) < MORE_S]:
        once(r["id"] + "+", lambda r=r: more(d, r, tell, now))
    if data["links"]:
        paid()


def overtime(d, r, tell, now):
    r = next((x for x in load()["rows"] if x["id"] == r["id"]), None)
    if r and urgent(r, now) and now - r["at"] >= 20 and not r.get("stuck"):
        late(d, r, leaf(d, r), tell, now)


def text(all_=False) -> str:
    """Every promise, newest last, for cli.py promises."""
    rows = [r for r in load()["rows"] if all_ or r["state"] in OPEN or time.time() - r["said"] < 86400]
    return "\n".join(f"{r['id']} {r['state']} {stamp(r['at'])} {r['what']} ({r['chat']}, {r.get('job') or '-'})" + (f" first {stamp(r['first'])}, moved {len(r['moves'])}x" if r["moves"] else "")
                     + "".join(f"\n    {f}" for f in r["files"]) + (f"\n    sent {r['sent']['at'][11:16]} via {r['sent']['via']} {r['sent']['msg']} {r['sent'].get('proof') or ''}".rstrip() if r.get("sent") else "") for r in rows) or "nothing promised"
