#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Token use per day, source, project and session, and the weekly pace (a day that burns
far more than usual is noticed before he has to ask).

 python3 tenthlegion/core/tokens.py [days N] one line per day: calls, tokens, average context of a call
 python3 tenthlegion/core/tokens.py day [YYYY-MM-DD] that day by source, by project, and its biggest sessions
 python3 tenthlegion/core/tokens.py pace this week's quota against the clock, and whether own work is held
 python3 tenthlegion/core/tokens.py switch [NAME on|off] the token-saving parts, each with its own switch
 python3 tenthlegion/core/tokens.py scan read what is new
 python3 tenthlegion/core/tokens.py tick scan + pace + watch; prints what he should be told, one line each (the
 service runs it every SCAN_S, niced, out of process: core/ops.py token_keeper)

1. Read only from this Mac's own records: Claude Code's transcripts (~/.claude/projects) and, for the judge calls that
 keep no transcript, what note wrote. No model call. Counted once per message id (a resumed or forked session
 copies its history). Tokens = input + cache read + cache write + output. Days run in the record clock.
2. Kept in STATE/tokens: days/<day>.json per session for KEEP_DAYS, daily.json (totals by source and project) for good.
3. Sources: chat (main session, spares, voice, conversations), job (a dispatch he asked for), follow (a job going on in
 its old session), overseer, initiative, standing, supervise, heartbeat, subagent, other (claude -p from anywhere else).
4. pace: the week's used % against the part of the week gone. More than AHEAD points ahead, from FLOOR % on, holds
 what Tenth Legion starts by itself on its own code (overseer/keeper.py); a matter that holds his words always runs.
5. A switch that is off puts the old behaviour back; watch turns a part off when jobs are sent back clearly more
 often than before it went live. Python 3.9, stdlib only.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home, i18n, localtz  # noqa: E402

KEEP_DAYS, ID_DAYS, SCAN_S = 30, 3, 900
FLOOR, AHEAD, BACK, FRESH_S = 20, 10, 5, 3600      # percent; a quota reading older than FRESH_S decides nothing
SOURCES = ("chat", "job", "follow", "overseer", "initiative", "standing", "supervise", "heartbeat", "subagent", "other")
PARTS = ("keep", "window", "wait", "prefs_once", "tools", "pace", "slim")     # ctxbudget's put-back and window, waitguard rule 10, worker_note, toolset.env, pace, chat put-back / heartbeat preferences without repeats
WATCHED = ("window", "wait", "prefs_once", "tools")           # the put-back itself only adds: it stays
WATCH_MIN, WORSE = 15, 1.25                        # jobs judged since a part went live; times the old rate
HEAD = 60             # characters of a task that tell it from every other
FIELDS = ("calls", "in", "read", "write", "out")


def state() -> Path:
    return home.state("tokens")


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- switches

def on(part) -> bool:
    """PART is live (the default); its file entry says since when, or why it was turned off."""
    return _load(state() / "switches.json", {}).get(part, {}).get("on", True)


def switch(part, value, why="by hand", now=None):
    if part not in PARTS:
        raise ValueError(f"no such part: {part} ({', '.join(PARTS)})")
    rows = _load(state() / "switches.json", {})
    rows[part] = {"on": bool(value), "at": now or time.time(), "why": why}
    _save(state() / "switches.json", rows)


# ---------------------------------------------------------------- reading

def note(source, usage, model=""):
    """A call that leaves no transcript (the supervisor's and the overseer's judge): its own usage, one line."""
    with contextlib.suppress(Exception):
        state().mkdir(parents=True, exist_ok=True)
        row = {"at": time.time(), "source": source, "model": model, **_count(usage or {})}
        with open(state() / "oneshot.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")


def _count(u) -> dict:
    return {"in": u.get("input_tokens") or 0, "read": u.get("cache_read_input_tokens") or 0,
            "write": u.get("cache_creation_input_tokens") or 0, "out": u.get("output_tokens") or 0}


def jobs_by_session(folder=None, since="") -> dict:
    """session id -> [(created epoch, source)], oldest first, from the dispatch records. A job that moved to a new session
 keeps only the newest id, so its task's opening words (HEAD) point to it as well."""
    out = defaultdict(list)
    for p in sorted(Path(folder or os.environ.get("DISPATCH_STATE") or home.state("dispatch")).glob("J*.json")):
        if p.name[1:9] < since:
            continue
        j = _load(p, None)
        if not isinstance(j, dict):
            continue
        d = j.get("decision") or {}
        src = ("initiative" if j.get("initiative") else "standing" if j.get("standing") else
               "overseer" if str(d.get("why") or "").startswith("overseer ") else "follow" if d.get("kind") == "follow" else "job")
        with contextlib.suppress(Exception):
            at = datetime.fromisoformat(j["created"])
            at = (at if at.tzinfo else at.replace(tzinfo=localtz.STORE)).timestamp()
            for s in {j.get("session"), j.get("resume"), _head(j.get("prompt"))} - {None, ""}:
                out[s].append((at, src))
    return out


def _head(text) -> str:
    text = str(text or "").strip()[:HEAD]
    return text if len(text) >= 20 else ""        # "Continue" opens many sessions


def _opening(path) -> str:
    """The first words of a session's first message."""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError), open(path, encoding="utf-8", errors="ignore") as fh:
        for _, line in zip(range(60), fh):
            if '"type":"user"' in line.replace('": "', '":"'):
                c = json.loads(line)["message"]["content"]
                c = c if isinstance(c, str) else next((x["text"] for x in c if x.get("type") == "text"), "")
                return _head(c)
    return ""


def _first_kind(path) -> str:
    """What a session no job owns is, from its first message."""
    with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="ignore") as fh:
        for _, line in zip(range(60), fh):
            if '"user"' not in line:
                continue
            head = line[:6000]
            if "[Runtime: you are Tenth Legion" in head or "Conversation info (untrusted metadata)" in head:
                return "chat"
            if "PREFERENCES" in head or "HEARTBEAT" in head or "<command-name>/job-radar" in head:
                return "heartbeat"
    return "other"


def _project(folder) -> str:
    """The folder a session ran in, as Claude Code spells it, shortened: worktrees and scratch folders count with their
 project or as 'scratch'."""
    name = re.sub(r"--claude-worktrees-.*$", "", folder)
    m = re.search(r"-Desktop-(?:Projects-)?(.+)$", name)
    return m.group(1) if m else "scratch"


def scan(root=None, days=KEEP_DAYS, now=None) -> int:
    """Read every transcript from where the last scan stopped; returns the number of new calls."""
    now = now or time.time()
    st = state()
    st.mkdir(parents=True, exist_ok=True)
    with open(st / "scan.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        idx = _load(st / "index.json", {"files": {}, "ids": {}, "oneshot": 0})
        floor = now - days * 86400
        owners = jobs_by_session(since=time.strftime("%Y%m%d", time.localtime(floor)))
        seen = {i: d for i, d in idx["ids"].items()}
        new, count = defaultdict(lambda: defaultdict(Counter)), 0
        root = Path(root or Path.home() / ".claude" / "projects")
        for p in [*root.glob("*/*.jsonl"), *root.glob("*/*/subagents/*.jsonl")]:
            try:
                s = p.stat()
            except OSError:
                continue
            f = idx["files"].get(str(p)) or {"off": 0}
            if s.st_mtime < floor or s.st_size == f["off"]:
                continue
            off = f["off"] if s.st_size > f["off"] else 0
            sub = p.parent.name == "subagents"
            sid = p.parent.parent.name if sub else p.stem
            kind = f.get("kind") or ("subagent" if sub else next((w for _, w in owners.get(_opening(p), [])), None) or _first_kind(p))
            rows, off = _calls(p, off)
            for mid, r in rows.items():
                if r["at"] < floor or mid in seen:
                    continue
                day = datetime.fromtimestamp(r["at"], localtz.STORE).strftime("%Y-%m-%d")
                seen[mid] = day
                src = kind if sub else next((w for at, w in reversed(owners.get(sid, [])) if at <= r["at"] + 60), None) or kind
                c = new[day][f"{_project((p.parents[2] if sub else p.parent).name)}|{sid}|{src}"]
                for k in FIELDS:
                    c[k] += r.get(k, 1)
                c["peak"] = max(c["peak"], r["in"] + r["read"] + r["write"])
                count += 1
            idx["files"][str(p)] = {"off": off, "kind": kind}
        idx["oneshot"] = _oneshots(st / "oneshot.jsonl", idx.get("oneshot", 0), new)
        _merge(st, new, now)
        keep = (datetime.fromtimestamp(now, localtz.STORE) - timedelta(days=ID_DAYS)).strftime("%Y-%m-%d")
        idx["ids"] = {i: d for i, d in seen.items() if d >= keep}
        idx["files"] = {k: v for k, v in idx["files"].items() if os.path.exists(k)}
        idx["at"] = now
        _save(st / "index.json", idx)
        return count


def _calls(path, off) -> tuple:
    """({message id: usage}, new offset) of whole lines after OFF; a message's last line carries its final usage."""
    rows = {}
    with open(path, "rb") as fh:
        fh.seek(off)
        for raw in fh:
            if not raw.endswith(b"\n"):
                break
            off += len(raw)
            if b'"usage"' not in raw or b'"assistant"' not in raw:
                continue
            try:
                r = json.loads(raw)
                m = r["message"]
                if r.get("type") != "assistant" or not m.get("id") or not m.get("usage"):
                    continue
                c = _count(m["usage"])
                if c["in"] + c["read"] + c["write"]:
                    rows[m["id"]] = dict(c, at=datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp())
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return rows, off


def _oneshots(path, off, new) -> int:
    with contextlib.suppress(OSError), open(path, "rb") as fh:
        fh.seek(off)
        for raw in fh:
            if not raw.endswith(b"\n"):
                break
            off += len(raw)
            with contextlib.suppress(ValueError, KeyError):
                r = json.loads(raw)
                day = datetime.fromtimestamp(r["at"], localtz.STORE).strftime("%Y-%m-%d")
                c = new[day][f"tenthlegion-workspace|-|{r['source']}"]
                for k in FIELDS:
                    c[k] += r.get(k, 1)
                c["peak"] = max(c["peak"], r["in"] + r["read"] + r["write"])
    return off


def _merge(st, new, now):
    """NEW into the day files and daily.json; day files past KEEP_DAYS go, their totals stay."""
    daily = _load(st / "daily.json", {})
    for day, sess in new.items():
        rows = _load(st / "days" / f"{day}.json", {})
        for key, c in sess.items():
            r = rows.setdefault(key, {})
            for k, v in c.items():
                r[k] = max(r.get(k, 0), v) if k == "peak" else r.get(k, 0) + v
        _save(st / "days" / f"{day}.json", rows)
        tot = {"all": Counter(), "source": defaultdict(Counter), "project": defaultdict(Counter)}
        for key, r in rows.items():
            project, _, src = key.split("|")
            for c in (tot["all"], tot["source"][src], tot["project"][project]):
                c.update({k: r.get(k, 0) for k in FIELDS})
        daily[day] = tot
    if new:
        _save(st / "daily.json", daily)
    old = (datetime.fromtimestamp(now, localtz.STORE) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for p in (st / "days").glob("*.json"):
        if p.stem < old:
            p.unlink()


# ---------------------------------------------------------------- the weekly pace

def reading(now=None, path=None) -> dict:
    """The newest usable weekly quota reading (initiative/quota.py writes one every 5 minutes), {} when none is fresh."""
    now = now or time.time()
    try:
        with open(path or home.state("initiative", "quota.jsonl"), "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 8000))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        with contextlib.suppress(ValueError, KeyError, TypeError):
            r = json.loads(line)
            w = r["seven_day"]
            resets, at = (datetime.fromisoformat(x).timestamp() for x in (w["resets"], r["at"]))
            if r.get("ok") and now - at <= FRESH_S and resets > now:
                return {"used": w["used"], "resets": resets, "at": at}
    return {}


def ahead(q, now) -> float:
    """Percent points the week's use is ahead of the clock."""
    return q["used"] - 100 * (1 - (q["resets"] - now) / (7 * 86400))


def pace(now=None, path=None, write=False) -> dict:
    """{"hold": own work waits, "used", "ahead", "resets"}; held until use is back within BACK points, so it does not flap."""
    now = now or time.time()
    q = reading(now, path)
    if not q or not on("pace"):
        return {"hold": False}
    was = _load(state() / "pace.json", {})
    a = ahead(q, now)
    held = bool(was.get("hold")) and abs(was.get("resets", 0) - q["resets"]) < 3600
    out = {"hold": q["used"] >= FLOOR and a > (BACK if held else AHEAD), "used": q["used"], "ahead": round(a, 1), "resets": q["resets"]}
    if write:
        _save(state() / "pace.json", out)
    return out


def pace_lines(now=None, path=None) -> list:
    """What to tell him when own work starts or stops being held: each once."""
    was = _load(state() / "pace.json", {})
    p = pace(now, path, write=True)
    if bool(was.get("hold")) == p["hold"] or "used" not in p:
        return []
    when = datetime.fromtimestamp(p["resets"], localtz.zone()).strftime("%m-%d %H:%M ") + localtz.abbr(datetime.fromtimestamp(p["resets"], localtz.zone()))
    return [i18n.t("server.tokens.hold" if p["hold"] else "server.tokens.go", used=p["used"], ahead=round(p["ahead"]), when=when)]


# ---------------------------------------------------------------- watching quality

def sent_back(jobs) -> tuple:
    """(jobs judged, rounds sent back per job)."""
    rounds = [[r.get("verdict") for r in (j.get("supervise") or {}).get("rounds") or []] for j in jobs]
    rounds = [r for r in rounds if r]
    return len(rounds), (sum(r.count("continue") for r in rounds) / len(rounds) if rounds else 0.0)


def recent(days=10, now=None) -> list:
    """Ended dispatch records of the last DAYS with their start epoch in `_at`."""
    out, since = [], time.strftime("J%Y%m%d", time.localtime((now or time.time()) - days * 86400))
    for p in Path(os.environ.get("DISPATCH_STATE") or home.state("dispatch")).glob("J*.json"):
        j = _load(p, None) if p.name[:9] >= since else None
        if isinstance(j, dict) and j.get("status") in ("done", "failed", "aborted"):
            with contextlib.suppress(Exception):
                at = datetime.fromisoformat(j["created"])
                out.append(dict(j, _at=(at if at.tzinfo else at.replace(tzinfo=localtz.STORE)).timestamp()))
    return out


def watch(jobs, now=None) -> list:
    """Jobs started since the parts went live against the same number and more before: clearly more sent back -> every
 watched part goes off and he is told. JOBS: recent."""
    now = now or time.time()
    st = state() / "watch.json"
    w = _load(st, {})
    if not w.get("since"):
        _save(st, {"since": now})
        return []
    if w.get("off") or not any(on(p) for p in WATCHED):
        return []
    n, rate = sent_back([j for j in jobs if j["_at"] >= w["since"]])
    n0, rate0 = sent_back([j for j in jobs if w["since"] - 7 * 86400 <= j["_at"] < w["since"]])
    _save(st, dict(w, n=n, rate=round(rate, 2), n0=n0, rate0=round(rate0, 2), at=now))
    if n < WATCH_MIN or n0 < WATCH_MIN or rate <= rate0 * WORSE:
        return []
    for p in WATCHED:
        switch(p, False, f"sent back {rate:.2f} per job, {rate0:.2f} before", now)
    _save(st, dict(w, off=now, n=n, rate=round(rate, 2), n0=n0, rate0=round(rate0, 2)))
    return [i18n.t("server.tokens.worse", n=n, rate=f"{rate:.2f}", before=f"{rate0:.2f}")]


# ---------------------------------------------------------------- showing

def _total(c) -> int:
    return sum(c.get(k, 0) for k in ("in", "read", "write", "out"))


def _row(name, c, whole) -> str:
    n, t = c.get("calls", 0), _total(c)
    ctx = (t - c.get("out", 0)) / n if n else 0
    return i18n.t("server.tokens.row", name=name, total=f"{t / 1e6:.1f}", share=f"{100 * t / whole if whole else 0:.1f}", calls=n, ctx=f"{ctx / 1e3:.0f}")


def day_text(day, top=8) -> str:
    d = _load(state() / "daily.json", {}).get(day)
    if not d:
        return i18n.t("server.tokens.none", day=day)
    whole, by = _total(d["all"]), lambda t: sorted(t.items(), key=lambda kv: -_total(kv[1]))       # noqa: E731
    out = [_row(day, d["all"], whole), i18n.t("server.tokens.by_source")]
    out += ["  " + _row(i18n.t(f"server.tokens.source.{s}"), c, whole) for s, c in by(d["source"])]
    out += [i18n.t("server.tokens.by_project")] + ["  " + _row(p, c, whole) for p, c in by(d["project"])[:top]]
    rows = _load(state() / "days" / f"{day}.json", {})
    if rows:
        out += [i18n.t("server.tokens.by_session")]
        for k, c in by(rows)[:top]:
            project, sid, src = k.split("|")
            out.append("  " + _row(f"{sid[:8]} {project} {i18n.t('server.tokens.source.' + src)}", c, whole)
                       + i18n.t("server.tokens.peak", peak=f"{c.get('peak', 0) / 1e3:.0f}"))
    return "\n".join(out)


def days_text(n=14) -> str:
    daily = _load(state() / "daily.json", {})
    rows = [(d, daily[d]["all"]) for d in sorted(daily)[-n:]]
    whole = sum(_total(c) for _, c in rows)
    return "\n".join(_row(d, c, whole) for d, c in rows) or i18n.t("server.tokens.none", day="-")


def main(argv) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("days", [])
    if cmd in ("days", "day", "scan"):
        n = scan()
    if cmd == "scan":
        print(f"{n} new calls")
    elif cmd == "tick":
        with contextlib.suppress(Exception):
            scan()                                   # a broken transcript must not cost the pace
        print("\n".join(pace_lines() + watch(recent())))
    elif cmd == "days":
        print(days_text(int(rest[0]) if rest else 14))
    elif cmd == "day":
        print(day_text(rest[0] if rest else datetime.now(localtz.STORE).strftime("%Y-%m-%d")))
    elif cmd == "pace":
        print(json.dumps(pace(), ensure_ascii=False))
    elif cmd == "switch":
        if len(rest) == 2 and rest[1] in ("on", "off"):
            switch(rest[0], rest[1] == "on")
        print("\n".join(f"{p}: {'on' if on(p) else 'off'}" for p in PARTS))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
