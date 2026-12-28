# SPDX-License-Identifier: MIT
"""Independent audit of the network backlog: reads the raw records and takes into core.backlog what
the live paths failed to register (a registration that is never made, on a
new channel, a new error text or a process that died halfway, would otherwise be lost for good).

Readers, each over one raw record, each candidate keyed like the live path so nothing is taken twice:
1. intakes (core.backlog `inflight`): a message of his handed to a lane and still open after INFLIGHT_S with no lane
 busy: the lane never answered (exit, crash, restart) -> chat item.
2. chat log (state/web/chat.jsonl) over each outage window (backlog outages + tenthlegion.log): a message of his that got
 neither a reply nor a routing notice before the outage began, and was never kept or replayed -> chat item.
3. dispatch records: a job that ended failed on a network error and was never continued -> dispatch item.
4. heartbeat report: the newest round has a step whose reply is the CLI's network error -> one scheduled item.
5. tenthlegion.log channel send failures: counted and shown (`audit`), their text lives only in the store's send items.
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timedelta

from . import backlog
from . import i18n, owner, localtz
from .config import HEARTBEAT_FILE, HEARTBEAT_REPORT_FILE, LOG_DIR, STATE_DIR, read_json

CHAT_LOG = STATE_DIR / "web" / "chat.jsonl"
JOB_WINDOW_H = 48
SLACK_S = backlog.SLACK_S
OLD_S = 24 * 3600               # unanswered this long after it was sent, or after its outage ended: told, not replayed
NOTICE = ("⏸", *i18n.pattern("patterns.backlog_audit.net_back").split("|"), "▶️", "🔁", "⚠️", "➡️", "↪️", "API Error")
ROUTED = ("➡️", "↪️")
LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ ")
DOWN_RE = re.compile(r"chat: API unreachable|net backlog: network down|quiet step \S+ report:$")
UP_RE = re.compile(r"API reachability probe -> up|net backlog: network back|net backlog: probe -> up")
REPLAYED = re.compile(r"backlog: replaying a message kept at [\d.]+ \((.*)\)$")
SEND_FAIL = re.compile(r"ERROR \S+ (\S+ send failed|dispatch report for \S+ failed|.*notice (send )?failed)")


def _norm(t) -> str:
    return " ".join((t or "").split())


def _log_lines(hours=36):
    """(epoch, line) of tenthlegion.log and its first rotation over the last HOURS (system-clock stamps)."""
    cut = time.time() - hours * 3600
    for p in (LOG_DIR / "tenthlegion.log.1", LOG_DIR / "tenthlegion.log"):
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            prev = None
            for line in fh:
                m = LOG_TS.match(line)
                if m:
                    prev = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                if prev and prev >= cut:
                    yield prev, line.rstrip("\n")


def log_facts(hours=36) -> dict:
    """From tenthlegion.log: outage windows, messages the code replayed (said prefixes), channel send failures."""
    wins, replayed, fails, down, prev_quiet = [], set(), [], None, False
    for ts, line in _log_lines(hours):
        if prev_quiet and backlog.net_down(line):
            down = down or ts
        prev_quiet = bool(re.search(r"quiet step \S+ report:$", line))
        if DOWN_RE.search(line) and not prev_quiet:
            down = down or ts
        elif UP_RE.search(line) and down:
            wins.append((down, ts))
            down = None
        m = REPLAYED.search(line)
        if m:
            replayed.add(_norm(m.group(1))[:50])
        if SEND_FAIL.search(line):
            fails.append((ts, line[24:140]))
    if down:
        wins.append((down, None))
    return {"windows": wins, "replayed": replayed, "send_failures": fails}


def windows(facts) -> list:
    out = [(o["down"], o.get("up")) for o in backlog.load()["outages"]] + facts["windows"]
    return sorted(set(out), key=lambda w: w[0])


def _known(kind) -> set:
    d = backlog.load()
    past = backlog.settled_ids() if kind == "chat" else {x["key"] for x in d["done"] if x["kind"] == kind}
    return {i["key"] for i in d["items"] if i["kind"] == kind} | past


def _status(at, now) -> str:
    """How a message of AT found now is kept: waiting (replayed), or old. The length of the outage that held it never
 counts, only the time since the network came back."""
    held = backlog.outage_of({"at": at})
    return "old" if now - max(at, (held.get("up") or now) if held else 0) > OLD_S else "waiting"


def chat_intakes(busy=False, now=None) -> list:
    """Reader 1: intakes still open after INFLIGHT_S while no lane is mid-turn."""
    if busy:
        return []
    now, d, known, out = now or time.time(), backlog.load(), _known("chat"), []
    for mid, e in d["inflight"].items():
        if mid in known or now - e.get("opened", now) < backlog.INFLIGHT_S:
            continue
        e = {k: v for k, v in e.items() if k not in ("lane", "opened")}
        out.append(dict(kind="chat", key=mid, error=f"lane {d['inflight'][mid].get('lane')} never answered",
                        source="audit:intake", owner=e.pop("owner", None) or d.get("owner"), summary=e.get("said", ""),
                        status=_status(d["inflight"][mid].get("opened", now), now), **e))
    return out


def chat_log(facts, now=None) -> list:
    """Reader 2: messages of his inside an outage window with no reply or routing before it began, never kept."""
    try:
        rows = [json.loads(l) for l in open(CHAT_LOG, encoding="utf-8") if l.strip()]
    except OSError:
        return []
    for r in rows:
        try:
            r["_t"] = datetime.fromisoformat(r["ts"]).replace(tzinfo=localtz.STORE).timestamp() \
                if "+" not in r["ts"][10:] else datetime.fromisoformat(r["ts"]).timestamp()
        except (KeyError, ValueError, TypeError):
            r["_t"] = 0
    d, known = backlog.load(), _known("chat")
    owner = d.get("owner") or next((i.get("owner") for i in d["items"] if i.get("owner")), None)
    seen, out = set(), []
    for (down, up), conv in [(w, c) for w in windows(facts) for c in dict.fromkeys(r.get("conv") or "home" for r in rows)]:
        end, pending = up or now or time.time(), []
        for r in rows:          # a reply answers every message pending before it; a routing notice only the last one
            if not (down - SLACK_S <= r["_t"] <= end) or (r.get("conv") or "home") != conv:
                continue        # each conversation (core/convs.py) answers its own messages
            text = r.get("text") or ""
            if r.get("role") == "user":
                pending.append(r)
            elif r.get("role") == "tenthlegion" and not r.get("job"):
                if text.startswith(ROUTED):
                    pending = pending[:-1]
                elif not text.startswith(NOTICE):
                    pending = []
        for r in pending:
            mid, said = r.get("id"), _norm(r.get("text"))
            if not mid or mid in known or mid in seen or mid in d["inflight"] or said[:50] in facts["replayed"]:
                continue
            seen.add(mid)
            mine, chat = (owner, "web") if conv == "home" else (conv, conv)   # another conversation owns its backlog
            out.append(dict(kind="chat", key=mid, error="no reply in the outage window", source="audit:chat.jsonl",
                            owner=mine, at=r["_t"], status=_status(r["_t"], now or time.time()), summary=said,
                            said=r.get("text") or "", mid=mid,
                            channel="web", chat_id=chat, session_key=mine, prompt=_envelope(r, chat)))
    return out


def _envelope(r, chat="web") -> str:
    ts = datetime.fromtimestamp(r["_t"], localtz.zone())
    meta = {"message_id": r["id"], "sender_id": "web", "sender": owner.sender("web"), "channel": "web", "input": "typed",
            "reply_to": f"web:{chat}", "timestamp": ts.strftime("%a %Y-%m-%d %H:%M ") + f"{localtz.name()} ({localtz.abbr(ts)})"}
    atts = "".join(f"\n\n[{a.get('kind', 'File')} attached: {a.get('url')}]" for a in r.get("atts") or [])
    return ("Conversation info (untrusted metadata):\n```json\n" + json.dumps(meta, ensure_ascii=False, indent=2)
            + "\n```\n\n" + (r.get("text") or "") + atts)


def last_output(job) -> str:
    text = (job.get("result") or "").strip()
    hits = [(text.find(m), m) for m in i18n.pattern("patterns.backlog_audit.last_output").split("|") if m in text]
    return text.split(min(hits)[1], 1)[1].strip() if hits else text


def net_stopped(job) -> bool:
    """A dispatched job that ended failed because the API could not be reached (not quota, not its own error)."""
    return job.get("status") == "failed" and not job.get("standing") and backlog.net_down(last_output(job))


def job_item(job, source) -> dict:
    first = " ".join((job.get("prompt") or "").split())[:60]
    return dict(kind="dispatch", key=job["id"], error=last_output(job)[:200], source=source, job=job["id"],
                project=job.get("project"), seq=job.get("seq"), summary=i18n.t("server.backlog.job_summary", project=job.get('project'),
                                                         seq=job.get('seq') or '?', first=first))


def dispatch_stopped(now=None) -> list:
    """Reader 3: jobs that stopped on a network error in the last JOB_WINDOW_H and were never continued."""
    import dispatch
    cut = (datetime.now(localtz.STORE) - timedelta(hours=JOB_WINDOW_H)).strftime("%Y-%m-%dT%H:%M:%S")
    known, out = _known("dispatch"), []
    for j in dispatch.recent_jobs(JOB_WINDOW_H + 1):
        if (j.get("finished") or "") < cut or j["id"] in known or not net_stopped(j) or dispatch.continued_to(j):
            continue
        out.append(job_item(j, "audit:dispatch"))
    return out


def heartbeat_failed() -> list:
    """Reader 4: the newest heartbeat round had steps whose reply was the network error -> one catch-up run."""
    rep = read_json(HEARTBEAT_REPORT_FILE, {}) or {}
    bad = [s["name"] for s in rep.get("steps") or [] if backlog.net_down(s.get("text"))]
    if not bad or "heartbeat" in {i["key"] for i in backlog.items("scheduled")}:
        return []
    at = rep.get("finished") or read_json(HEARTBEAT_FILE, {}).get("finished")
    try:
        at = datetime.fromisoformat(at).timestamp()
    except (TypeError, ValueError):
        at = None
    return [dict(kind="scheduled", key="heartbeat", error="newest round ended on the network error",
                 source="audit:heartbeat_report", at=at, progress=[i18n.t("server.backlog.failed_steps", steps=i18n.t("server.backlog.list_sep").join(bad))],
                 summary=i18n.t("server.backlog.heartbeat_summary"))]


def audit(busy=False, dry=False, now=None) -> list:
    """Every reader; candidates the store lacks are added (found_by audit, logged as audit catch-up) unless DRY. Returns them."""
    if not dry:
        backlog.settle_history()
    facts = log_facts()
    cands = chat_intakes(busy, now) + chat_log(facts, now) + dispatch_stopped(now) + heartbeat_failed()
    if dry:
        return cands
    out = []
    for c in cands:
        it = backlog.add_item(found_by="audit", **c)
        if it:
            out.append(it)
    return out


def cli(argv) -> int:
    dry = "--dry" in argv
    found = audit(dry=dry)
    facts = log_facts()
    print(f"audit ({'dry, nothing written' if dry else 'written'}): {len(found)} item(s) the live paths missed")
    for c in found:
        print(f"  + {c['kind']:<9} {c['key']}  {(c.get('summary') or '')[:80]}")
    print(f"outage windows (36 h): " + "; ".join(f"{backlog._fmt(a)} -> {backlog._fmt(b) if b else 'now'}"
                                                 for a, b in windows(facts)))
    if facts["send_failures"]:
        print(f"channel send failures in tenthlegion.log (36 h): {len(facts['send_failures'])}; from now on each is a "
              f"`send` item (core.backlog guard_channels), earlier ones left no text to resend")
    return 0
