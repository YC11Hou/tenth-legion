# SPDX-License-Identifier: MIT
"""Agent progress: what each dispatched agent is doing right now and how far it is, for the web page and voice.

Two layers, one source (the job's own stream-json log, state/dispatch/<job>.log):

1. chain (free, live): the agent's own words in order, i.e. every main-agent narration and non-empty thinking summary,
 each with the tool calls made since the previous one. Read incrementally from the log (offset kept in memory), so
 a page refetching every second costs one small read. Nothing is reworded: this is the agent's thinking as written.
2. brief (one small model call, cached): the chain compressed into Chinese for the user: now (now doing), done (done),
 next step, and when the job has a supervisor checklist (supervise.py criteria) each item's state, which is the
 progress bar. Stored in <job>.brief next to the job record (not *.json, which dispatch reads as job records).
 It is refreshed only for a running job, only when the agent said something new, at most every MIN_GAP seconds and
 CAP times per job, and only while somebody asks (the web task panel polls it while a page is open), so no page
 open means no calls.

Readers: web/jobs.py (panel rows, job sheet), and spoken is the one-sentence form a voice reply can use.
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import supervise                                  # noqa: E402 (the no-tools model call, the job's checklist)
import jobfiles                                   # noqa: E402 (an ended job's log may sit gzipped in the archive)
from core.stream import tool_arg, tool_label      # noqa: E402 (Claude Code's own tool names)
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

MODEL = os.environ.get("DISPATCH_PROGRESS_MODEL") or "haiku"
MIN_GAP = 60                 # seconds between two briefs of one job
CAP = 40                     # briefs per job at most
CHAIN_KEEP = 60              # chain items kept per job (the newest)
TEXT_MAX = 500               # characters kept per chain item
FEED = 14                    # newest chain items given to the model
TIMEOUT_S = 90
CACHE, LOCK, BUSY = {}, threading.Lock(), set()   # job -> incremental chain state; jobs whose brief is being made

SYSTEM = (
    i18n.t("prompts.progress.system"))
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["doing", "done", "next", "items"],
          "properties": {"doing": {"type": "string"}, "done": {"type": "array", "items": {"type": "string"}},
                         "next": {"type": "string"},
                         "items": {"type": "array", "items": {"type": "string", "enum": ["done", "doing", "todo"]}}}}


def state_dir() -> Path:
    import dispatch                                # late: dispatch imports a lot, and tests point it at a temp dir
    return dispatch.STATE


def _clip(s, n=TEXT_MAX):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def chain(jid) -> dict:
    """{"items": [{"k": "text"|"think", "text", "calls", "tools"}], "calls": total tool calls, "since": calls after the
 last item, "last": label of the newest call, "n": items ever seen, "active": epoch of the log's last write}."""
    path = state_dir() / f"{jid}.log"
    try:
        size, mtime = jobfiles.size(path), jobfiles.mtime(path)
    except OSError:
        return {"items": [], "calls": 0, "since": 0, "last": "", "n": 0, "active": None}
    with LOCK:
        c = CACHE.get(jid)
        if c is None or size < c["off"]:
            c = CACHE[jid] = {"off": 0, "items": [], "calls": 0, "since": 0, "tools": [], "last": "", "n": 0}
        if size > c["off"]:
            with jobfiles.open(path) as f:
                f.seek(c["off"])
                data = f.read(size - c["off"])
            end = data.rfind(b"\n") + 1
            c["off"] += end
            for line in data[:end].split(b"\n"):
                _fold(c, line)
            del c["items"][:-CHAIN_KEEP]
        return {"items": list(c["items"]), "calls": c["calls"], "since": c["since"], "last": c["last"], "n": c["n"],
                "active": mtime}


def _fold(c, line):
    if b'"assistant"' not in line:
        return                     # a tool's answer, up to 1 MB with a picture in it, is not parsed only to be dropped
    try:
        d = json.loads(line)
    except ValueError:
        return
    if not isinstance(d, dict) or d.get("type") != "assistant" or d.get("parent_tool_use_id"):
        return                                     # the main agent only: subagents' words belong to their own task
    for b in (d.get("message") or {}).get("content") or []:
        t = b.get("type") if isinstance(b, dict) else None
        if t in ("text", "thinking"):
            text = _clip(b.get("text") if t == "text" else b.get("thinking"))
            if text:
                c["items"].append({"k": "text" if t == "text" else "think", "text": text, "calls": c["since"],
                                   "tools": c["tools"][-4:]})
                c["n"] += 1
                c["since"], c["tools"] = 0, []
        elif t == "tool_use":
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            name = b.get("name") or ""
            label = tool_label(name, inp)
            arg = tool_arg(name, inp)
            c["calls"] += 1
            c["since"] += 1
            c["tools"].append(label)
            c["last"] = _clip(f"{label}({arg})" if arg else label, 120)


def read_brief(jid) -> dict:
    try:
        return json.loads((state_dir() / f"{jid}.brief").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_brief(jid, b):
    p = state_dir() / f"{jid}.brief"
    tmp = p.with_suffix(".brief.tmp")
    tmp.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def criteria(rec) -> list:
    return [str(x) for x in ((rec.get("supervise") or {}).get("criteria") or []) if str(x).strip()]


def due(rec, ch=None, b=None, now=None) -> bool:
    """Whether a running job's brief is stale: the agent said something new, the last brief is MIN_GAP old, CAP not hit."""
    if rec.get("status") not in ("queued", "running"):
        return False
    ch = ch or chain(rec["id"])
    b = read_brief(rec["id"]) if b is None else b
    if not ch["n"] or ch["n"] <= (b.get("seen") or 0) or (b.get("calls") or 0) >= CAP:
        return False
    return (now or time.time()) - (b.get("at") or 0) >= MIN_GAP


def request(rec, ch) -> str:
    task = (rec.get("prompt") or "").strip()
    parts = [i18n.t("prompts.progress.task", task=task[:900])]
    crit = criteria(rec)
    if crit:
        parts.append(i18n.t("prompts.progress.checklist") + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(crit)))
    fu = [f.get("text") or "" for f in rec.get("followups") or []][-2:]
    if fu:
        parts.append(i18n.t("prompts.progress.followups") + "\n".join(_clip(x, 300) for x in fu))
    lines = []
    for it in ch["items"][-FEED:]:
        calls = i18n.t("prompts.progress.calls", calls=it['calls'], join=i18n.t("prompts.progress.join").join(it['tools'])) if it["calls"] else ""
        lines.append(i18n.t("prompts.progress.line", v1=i18n.t("prompts.progress.said") if it['k'] == 'text' else i18n.t("prompts.progress.thought"), calls=calls, _clip=_clip(it['text'], 400)))
    parts.append(i18n.t("prompts.progress.activity") + "\n".join(lines))
    if ch["since"]:
        parts.append(i18n.t("prompts.progress.since", since=ch['since'], last=ch['last']))
    return "\n\n".join(parts)


def refresh(rec, ask=None) -> dict:
    """Make a new brief for REC now (blocking, one model call); returns it. ASK replaces supervise._ask in tests."""
    jid = rec["id"]
    ch = chain(jid)
    old = read_brief(jid)
    ask = ask or (lambda system, req, schema: supervise._ask(supervise.judge_bin(_claude()), system, req, schema,
                                                             timeout=TIMEOUT_S, model=MODEL))
    out = ask(SYSTEM, request(rec, ch), SCHEMA)
    crit = criteria(rec)
    items = [s if s in ("done", "doing", "todo") else "todo" for s in (out.get("items") or [])][:len(crit)]
    items += ["todo"] * (len(crit) - len(items))
    doing = str(out.get("doing") or "").strip()
    b = {"at": time.time(), "seen": ch["n"], "doing": _clip(doing if not doing or doing.startswith(i18n.t("server.progress.doing_prefix")) else i18n.t("server.progress.doing_prefix") + doing, 60),
         "done": [_clip(x, 40) for x in (out.get("done") or [])][-4:], "next": _clip(out.get("next"), 50),
         "items": [{"text": t, "state": s} for t, s in zip(crit, items)],
         "calls": (old.get("calls") or 0) + 1, "cost": round((old.get("cost") or 0) + (out.get("cost") or 0), 5)}
    _write_brief(jid, b)
    return b


def _claude() -> str:
    import dispatch
    return dispatch.claude_bin()


def kick(rec, on_done=None) -> bool:
    """Refresh REC's brief in a background thread when it is due; at most one in flight per job."""
    jid = rec["id"]
    if os.environ.get("DISPATCH_STATE") and not os.environ.get("DISPATCH_PROGRESS_LIVE"):
        return False                               # a throwaway state dir (benchmarks, demos) never spends model calls
    with LOCK:
        if jid in BUSY:
            return False
    if not due(rec):
        return False
    with LOCK:
        if jid in BUSY:
            return False
        BUSY.add(jid)

    def run():
        try:
            refresh(rec)
            if on_done:
                on_done(jid)
        except Exception as e:                     # a failed brief only leaves the old one; the chain still shows
            b = read_brief(jid)
            b.update(at=time.time(), error=_clip(repr(e), 160))
            try:
                _write_brief(jid, b)
            except OSError:
                pass
        finally:
            with LOCK:
                BUSY.discard(jid)

    threading.Thread(target=run, name=f"brief-{jid}", daemon=True).start()
    return True


def first_sentence(text, n=70) -> str:
    s = re.split(r"(?<=[\u3002\uff01\uff1f!?])|(?<=[.:;])\s|\n", text or "", maxsplit=1)[0]
    return _clip(s.rstrip(":\uff1a"), n)


def row(rec) -> dict:
    """What a task panel row shows: the brief's "now doing" (or, before the first brief, the agent's latest words), the
 checklist count, and a stamp that changes whenever any of it does."""
    ch, b = chain(rec["id"]), read_brief(rec["id"])
    items = b.get("items") or []
    fresh = (b.get("seen") or 0) >= ch["n"]
    latest = ch["items"][-1]["text"] if ch["items"] else ""
    p = rec.get("paused") or {}
    if p:                       # governor.py froze it (or holds its start): say so in place of the current-activity line
        what = {"start": i18n.t("server.progress.held_start"),
                "park": i18n.t("server.progress.held_park")}.get(p.get("kind"), i18n.t("server.progress.held_default"))
        return {"doing": i18n.t("server.progress.paused", why=p.get('why'), what=what), "said": "",
                "done": sum(1 for x in items if x["state"] == "done"), "of": len(items), "calls": ch["calls"],
                "active": False, "key": f"{ch['n']}/{b.get('at') or 0}/paused-{p.get('since')}"}
    return {"doing": b.get("doing") or "", "said": first_sentence(latest) if (not b.get("doing") or not fresh) else "",
            "done": sum(1 for x in items if x["state"] == "done"), "of": len(items), "calls": ch["calls"],
            "active": ch["active"], "key": f"{ch['n']}/{b.get('at') or 0}"}


def sheet(rec) -> dict:
    """Everything the job sheet's brief pane shows: the brief in full and the chain."""
    ch, b = chain(rec["id"]), read_brief(rec["id"])
    return dict(row(rec), brief={k: b.get(k) for k in ("at", "doing", "done", "next", "items", "seen", "calls", "cost", "error")},
                chain=ch["items"][-30:], more=max(0, ch["n"] - 30), since=ch["since"], last=ch["last"])


def spoken(rec) -> str:
    """One sentence to say aloud: '<project> job <n> is now ..., checklist 2/5, 12 minutes so far.' (voice replies, progress questions)."""
    r = row(rec)
    seq = rec.get("seq")
    who = (rec.get('project') or '') + (i18n.t("server.progress.seq", seq=seq) if seq else '')
    what = r["doing"] or i18n.t("server.progress.busy")
    part = i18n.t("server.progress.checklist", done=r['done'], of=r['of']) if r["of"] else ""
    import eta
    used = eta.used_secs(rec)
    if used:                                  # not started, or no valid start: say nothing of time
        part += i18n.t("server.progress.mins", mins=max(1, round(used / 60)))
    return i18n.t("server.progress.spoken", who=who, what=what, part=part)


def main(argv=None):
    """CLI: progress.py JOB [--refresh] prints the chain and brief (a dry look at what the page would show)."""
    import argparse
    import dispatch
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("job")
    ap.add_argument("--refresh", action="store_true", help="make a new brief now (one model call)")
    a = ap.parse_args(argv)
    rec = dispatch.read_job(a.job)
    rec["seq"] = dispatch.job_seq(rec)
    if a.refresh:
        refresh(rec)
    print(json.dumps(sheet(rec), ensure_ascii=False, indent=1))
    print(spoken(rec))


if __name__ == "__main__":
    main()
