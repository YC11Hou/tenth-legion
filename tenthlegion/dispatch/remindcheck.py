#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Reminder check: the important-items reminders Tenth Legion built follow the matter, and go once it no longer applies.

Two stale reminders were
still up: a deadline whose route the user had changed (scan -> follow-up mail), and a "you need to log in" item for
re-take screenshot", a step the user did (that one also a blocked.py bug, see blocked.py rule 11). Rule:
a reminder Tenth Legion built is deleted, never ticked, once the matter is done, rerouted, given up or settled, and the chat
is told in one line.

1. Ledger (only Tenth Legion's own): skills/reminders-date/add_reminder.swift, the one way Tenth Legion, its chat lanes and every
 dispatched agent create a reminder, records each one it wrote here by its EventKit id (`record`). Reminders built
 before the ledger are adopted only when their title carries Tenth Legion's own convention (the wall time with its zone
 label, a zone-labelled time the user never types on a phone) or Tenth Legion's own output (a tenthlegion line in chat.jsonl,
 a job result) names that exact title beside a creation word (`adopt`, run by every full sweep); an adopted one is
 judged only on what happens after its adoption. Nothing outside the ledger is ever touched:
 the user's own reminders and other lists stay as they are.
2. Kinds (kind_of): login (please log in / scan code / log in), deadline (deadline / due), step (a step of the user's own: fill / handle / sign /
 pay / top up / submit / face scan...), other (an appointment). Every kind gets the fixed checks; the evidence judge (5) only reads
 login / deadline / step reminders.
3. Fixed checks (fixed_reason), no model: a 🔒 entry in context/MEMORY.md ends the matter (skills/timeline/tl_locks.py),
 a private project records the company as given up (skills/daily-check/abandoned.py), or every task the reminder names in a
 matters.py checklist is verified done (matters.json). blocked.py owns its own "you need to log in" reminders while it
 keeps their record; they are left to it.
4. Triggers: the service's reminder keeper (core/ops.py reminder_keeper) runs `tick` every EVERY_S seconds and at once
 when poked: a dispatch job ended (ops.dispatch_watcher), a blocked record closed (blocked.tick), a matter item was
 verified (matters.tick); a change of MEMORY.md lock entries or of the abandon ledgers is seen by the fixed checks on
 the next beat. The hourly heartbeat runs `tick(full=True)` as the backstop (core/heartbeat.py), which also refreshes
 every reminder's state from Reminders and adopts.
5. Evidence judge: what happened after the reminder was made — the user's own chat / voice messages, ended dispatch
 jobs' results, running jobs' own progress lines (livecheck.py), and the notes of (4) — and shares at least two of its words (related) is read by one small no-tool
 model call (judge) per reminder: stale only when the evidence says the step was done, is no longer needed (route
 changed, given up, decided), and quotes the sentence that says so. The quote must stand in that evidence item, or
 the reminder stays. Each evidence item is judged once per reminder (seen_at); a failed call keeps it for the next
 tick; at most JUDGE_MAX calls a tick.
6. Delete (never complete): reminder_ids.swift deletes by id and reads back; ok only once the read-back says gone. A
 deletion iCloud undoes (the case: deleted, read back gone, back on the list by morning) is re-read every
 VERIFY_EVERY_MIN for VERIFY_H hours and deleted again. One chat line per deletion; a failed one is told once and
 retried.
7. A reminder he completed or deleted himself is marked so and left alone; one he moved to another list is his.
State: tenthlegion/state/reminders.json (TENTHLEGION_REMINDERS for tests: with it set, tick works only with injected readers).
CLI: `remindcheck.py record|list|tick [--full]|adopt [--dry]|note`. Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
for sub in ("skills/timeline", "skills/daily-check"):
    if str(ROOT / sub) not in sys.path:
        sys.path.append(str(ROOT / sub))
if str(ROOT / "tenthlegion") not in sys.path:
    sys.path.append(str(ROOT / "tenthlegion"))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, owner  # noqa: E402 (interface language of the chat lines)
from core import localtz  # noqa: E402 record clock (config record_timezone)

TZ = localtz.STORE     # record clock of chat.jsonl / job files
STORE = Path(os.environ.get("TENTHLEGION_REMINDERS") or jvhome.own_state("reminders.json"))
SWIFT = ROOT / "skills" / "reminders-date" / "reminder_ids.swift"
LIST = localtz.setting("reminders_list", "Tenth Legion")   # the Reminders list (config `reminders_list`)
EVERY_S = float(os.environ.get("REMINDCHECK_EVERY_S") or 60)
REFRESH_MIN = 30
VERIFY_H = 24
VERIFY_EVERY_MIN = 10
JUDGE_MAX = 4
EVIDENCE_DAYS = 3
EVENT_KEEP_DAYS = 7
CHECKED = ("login", "deadline", "step")
HIS = {"gone": "gone_by_him", "completed": "completed_by_him", "elsewhere": "moved"}   # his own act: never touched again
POKE = threading.Event()

KINDS = (
    ("login", re.compile(i18n.pattern("patterns.remindcheck.login"), re.I)),
    ("deadline", re.compile(i18n.pattern("patterns.remindcheck.deadline"), re.I)),
    ("step", re.compile(i18n.pattern("patterns.remindcheck.step"), re.I)),
)
STOP = set(i18n.pattern("patterns.remindcheck.stop").split("|"))
CJK2 = re.compile(r"(?=([\u4e00-\u9fff]{2}))")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
ASCII_STOP = {"SGT", "JST", "GMT", "AND", "THE", "FOR", "PDF", "ENTRY", "HTTPS", "HTTP", "WWW", "COM"}
# Tenth Legion's own title convention; the user
# does not type a zone label into his own phone reminders.
SIGNED = re.compile(r"(local|local|local|" + i18n.pattern("patterns.remindcheck.zone") + r")\s*\d{1,2}/\d{1,2}(\((?:"
                    + i18n.pattern("patterns.remindcheck.weekday") + r")\))?\s*\d{1,2}:\d{2}")
MADE = re.compile(i18n.pattern("patterns.remindcheck.made"))
BRACKET = re.compile(r"[\uff08(][^\uff08\uff09()]*[\uff09)]")


def now_ts() -> float:
    return time.time()


def fmt(ts) -> str:
    sys.path.insert(0, str(ROOT / "tenthlegion"))
    from core import localtz
    dt = datetime.fromtimestamp(ts, localtz.zone())
    return f"{dt:%m/%d %H:%M} {localtz.abbr(dt)}"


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
        st = json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("entries", {})
    st.setdefault("events", [])
    return st


def save(st):
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def kind_of(text) -> str:
    for k, p in KINDS:
        if p.search(text or ""):
            return k
    return "other"


def poke():
    POKE.set()


# ---------------------------------------------------------------- 1. ledger

def record(rid, title, notes="", due="", tz="", lst=LIST, by="", project="", now=None) -> dict:
    """One reminder add_reminder.swift just wrote (read back OK)."""
    now = now or now_ts()
    with locked():
        st = load()
        e = st["entries"].get(rid) or {"id": rid, "created_at": now}
        e.update(title=title, notes=notes or "", due=due, tz=tz, list=lst, by=by or e.get("by") or "",
                 project=project or e.get("project") or "", kind=kind_of(title), status="live", seen_at=now)
        st["entries"][rid] = e
        save(st)
        return dict(e)


def note(kind, text, source="", now=None):
    """Something that may end a reminder (blocked record closed, matter item verified): kept EVENT_KEEP_DAYS as
 evidence, and the keeper is woken."""
    now = now or now_ts()
    try:
        with locked():
            st = load()
            st["events"] = [e for e in st["events"] if now - e["at"] < EVENT_KEEP_DAYS * 86400][-300:]
            st["events"].append({"at": now, "kind": kind, "text": str(text)[:3000], "source": source})
            save(st)
    except OSError:
        return
    poke()


# ---------------------------------------------------------------- Reminders I/O (reminder_ids.swift)

def run_swift(*args) -> dict:
    """{id: (state, title, notes)}; raises OSError when the script failed."""
    try:
        r = subprocess.run(["swift", str(SWIFT), *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError(str(e)[:200])
    if r.returncode != 0 or r.stdout.startswith("ERROR"):
        raise OSError((r.stdout + r.stderr).strip()[-200:])
    out = {}
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            out[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "", parts[3] if len(parts) > 3 else "")
    return out


def read_states(ids, lst=LIST) -> dict:
    return run_swift("state", lst, *ids) if ids else {}


def delete_ids(ids, lst=LIST) -> dict:
    return run_swift("delete", lst, *ids) if ids else {}


def live_list(lst=LIST) -> dict:
    return run_swift("live", lst)


# ---------------------------------------------------------------- 3. fixed checks

def _locks():
    try:
        import tl_locks
        return tl_locks, tl_locks.load()
    except Exception:
        return None, []


def _abandoned():
    try:
        import abandoned
        return abandoned, abandoned.load()
    except Exception:
        return None, []


def _matters():
    try:
        import matters
        return matters, matters.load()
    except Exception:
        return None, {"matters": {}}


def _asks() -> dict:
    """Reminders of his own steps (pending.py rule 7) he did or answered since: {id: why}."""
    try:
        import blocked
        import pending
        return pending.closed_reminders(blocked.default_state())
    except Exception:
        return {}


def context() -> dict:
    tl, locks = _locks()
    ab, gone = _abandoned()
    mt, mst = _matters()
    return {"tl": tl, "locks": locks, "ab": ab, "gone": gone, "mt": mt, "matters": mst, "asks": _asks()}


def blocked_owned(title) -> bool:
    """A "please log in here" reminder blocked.py still keeps a record of (it deletes and re-checks those itself)."""
    try:
        import blocked
        return any((r.get("reminder") or {}).get("title") == title for r in blocked.load(blocked.default_state())["records"])
    except Exception:
        return False


def fixed_reason(e, ctx) -> str:
    title, text = e["title"], f"{e['title']} {e.get('notes') or ''}"
    if (ctx.get("asks") or {}).get(e.get("id")):
        return ctx["asks"][e["id"]]
    if ctx.get("tl") and ctx["locks"]:
        hit = ctx["tl"].hits(title, ctx["locks"])
        if hit:
            return i18n.t("server.remind.lock", what=ctx['tl'].short(hit[0]))
    if ctx.get("ab") and ctx["gone"]:
        hit = ctx["ab"].hits(text, ctx["gone"])
        if hit:
            return i18n.t("server.remind.abandoned", name=hit[0]['name'], why=hit[0]['why'][:40])
    mt = ctx.get("mt")
    if mt:
        keys = mt.item_keys(title)
        for m in (ctx["matters"].get("matters") or {}).values():
            items = m.get("items") or {}
            if keys and mt.names(m, text) and all(items.get(k, {}).get("status") == "verified" for k in keys):
                return i18n.t("server.remind.matter_done", name=m['name'], keys=i18n.t("server.backlog.list_sep").join(keys))
    return ""


# ---------------------------------------------------------------- 5. evidence and judge

def bigrams(text) -> set:
    stem = BRACKET.sub(" ", text or "")
    return {b for b in CJK2.findall(stem) if b not in STOP}


def related(e, text) -> bool:
    """TEXT names this reminder's matter: two of its title's words (CJK pairs), or one of its ASCII names."""
    text = text or ""
    words = {w for w in WORD.findall(BRACKET.sub(" ", e["title"])) if w.upper() not in ASCII_STOP}
    if any(re.search(rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])", text, re.I) for w in words):
        return True
    return len({b for b in bigrams(e["title"]) if b in text}) >= 2


def _job_ts(j) -> float:
    try:
        return datetime.fromisoformat(j.get("finished") or j.get("created")).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def his_words(since, chat=None) -> list:
    """His own chat / voice messages after SINCE, each with the Tenth Legion lines just before and after it as context: a
 short "if not, forget it ... just send a follow-up mail" names its matter only through the conversation around it."""
    import blocked
    import livecheck
    return livecheck.his_words(since, chat or blocked.CHAT_FILE)


_SLIM: dict = {}    # job file -> ((mtime_ns, size), the fields evidence reads); each tick re-parsed ~300 records


def _job_slim(p, st):
    """Record P's id / project / status / time stamps / result tail, parsed again only when the file changed."""
    sig, hit = (st.st_mtime_ns, st.st_size), _SLIM.get(str(p))
    if hit is None or hit[0] != sig:
        j = json.loads(p.read_text(encoding="utf-8"))
        keep = {k: j.get(k) for k in ("id", "project", "status", "created", "started", "finished")}
        keep["result"] = str(j["result"])[-3000:] if j.get("result") else j.get("result")
        hit = _SLIM[str(p)] = (sig, keep)
    return hit[1]


def evidence(since, st, chat=None, jobs_dir=None) -> list:
    """[{id, at, src, text}] after SINCE: his own messages, ended jobs' results, noted events; oldest first."""
    import blocked
    out = his_words(since, chat)
    d = Path(jobs_dir or blocked.default_state())
    for p in d.glob("J*.json"):
        try:
            fs = p.stat()
            if fs.st_mtime < since:
                continue
            j = _job_slim(p, fs)
        except (OSError, ValueError):
            continue
        at = _job_ts(j)
        if j.get("status") not in ("queued", "running") and j.get("result") and at >= since:
            out.append({"at": at, "src": i18n.t("server.remindcheck.src_result", project=j.get('project'), id=j.get('id')), "text": str(j["result"])[-3000:]})
        elif j.get("status") == "running":      # a running agent's own progress lines (livecheck; blocked rule 12)
            import livecheck
            lines = livecheck.agent_lines(d, j.get("id") or "")
            try:
                at = (d / f"{j.get('id')}.log").stat().st_mtime
            except OSError:
                continue
            if lines and at >= since:
                out.append({"at": at, "src": i18n.t("server.remindcheck.src_progress", project=j.get('project'), id=j.get('id')),
                            "text": "\n".join(lines[-20:])[-3000:]})
    out += [{"at": ev["at"], "src": ev.get("source") or ev["kind"], "text": ev["text"]} for ev in st.get("events") or []
            if ev["at"] >= since]
    out.sort(key=lambda x: x["at"])
    for i, x in enumerate(out):
        x["id"] = i + 1
    return out


SYSTEM = (f"You check whether one reminder in {owner.ref()}'s Apple Reminders list is still needed. You get the reminder (title, "
          "notes, when it was made) and numbered evidence written AFTER it was made: his own chat messages (with the "
          "assistant's lines around them as context only), results of "
          "agents that worked on his matters, and status notes. Answer stale=true ONLY when an evidence item says plainly "
          "that the step this reminder asks of him is already done, or no longer needed: he changed the route (the "
          "reminder's deadline or action no longer applies), gave it up, or decided it. Progress, a plan, a partial "
          "step, an agent's own work, a still-open item, a repeat of the reminder or a guess is NOT enough: then "
          "stale=false. When unsure, stale=false. If stale, copy into quote the exact sentence (verbatim, <=120 chars) "
          "from that one evidence item that shows it (for a chat item: from his own words, not the context), give its "
          "number as evidence_id, and say why in one short Chinese sentence (what happened, when).")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["stale", "why", "quote", "evidence_id"],
          "properties": {"stale": {"type": "boolean"}, "why": {"type": "string"}, "quote": {"type": "string"},
                         "evidence_id": {"type": "integer"}}}


def judge_request(e, items) -> str:
    rows = "\n\n".join(f"[{x['id']}] {fmt(x['at'])} · {x['src']}:\n{x['text'][-2000:]}" for x in items)
    return (f"Reminder (made {fmt(e['created_at'])}):\nTitle: {e['title']}\nNotes: {(e.get('notes') or '')[:800]}\n\n"
            f"Evidence after it was made:\n{rows}")


def default_judge(e, items) -> dict:
    import dispatch
    import supervise
    return supervise._ask(supervise.judge_bin(dispatch.claude_bin()), SYSTEM, judge_request(e, items), SCHEMA,
                          model="sonnet")


def squash(s) -> str:
    return re.sub(r"\s+", "", s or "")


def verdict(e, items, judge) -> str:
    """Why the reminder no longer applies ("" = keep): the judge said stale AND its quote stands in that item."""
    ans = judge(e, items) or {}
    if not ans.get("stale"):
        return ""
    x = next((i for i in items if i["id"] == ans.get("evidence_id")), None)
    q = squash(ans.get("quote"))
    if not x or len(q) < 4 or q not in squash(x.get("own") or x["text"]) or x["at"] <= e["created_at"]:
        return ""
    return i18n.t("server.remindcheck.verdict", strip=(ans.get('why') or '').strip(), src=x['src'], fmt=fmt(x['at']), strip2=(ans.get('quote') or '').strip()[:80])


# ---------------------------------------------------------------- 1b. adopt

def adopt(dry=False, live=None, chat=None, jobs_dir=None, now=None) -> list:
    """Live reminders built before the ledger: adopted when Tenth Legion's own output names the exact title as made."""
    import blocked
    now = now or now_ts()
    live = live if live is not None else live_list()
    st = load()
    cand = {rid: v for rid, v in live.items() if rid not in st["entries"] and v[0] == "live" and len(v[1]) >= 8}
    if not cand:
        return []
    texts = []
    try:
        with open(chat or blocked.CHAT_FILE, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("role") == "tenthlegion" and m.get("text"):
                    texts.append(m["text"])
    except OSError:
        pass
    for p in Path(jobs_dir or blocked.default_state()).glob("J*.json"):
        try:
            if p.stat().st_mtime < now - 60 * 86400:
                continue
            j = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        texts.append(str(j.get("result") or ""))
    out = []
    for rid, (_, title, notes) in cand.items():
        core = re.split(r"[\uff08(]", title)[0].strip()[:40]
        core = core if len(core) >= 8 else title[:40]
        if SIGNED.search(title) or any(core in t and any(MADE.search(s) for s in re.split(r"[\u3002\n]", t) if core in s)
                                       for t in texts):
            out.append((rid, title))
            if not dry:
                record(rid, title, notes, by="adopted", now=now)
                with locked():
                    st2 = load()
                    st2["entries"][rid]["created_at"] = now
                    save(st2)
    return out


# ---------------------------------------------------------------- 4. tick

def tick(full=False, now=None, reader=None, remover=None, judge=None, ctx=None, chat=None, jobs_dir=None,
         live=None) -> list:
    """Check every live ledger reminder; delete the ones that no longer apply. Returns chat lines."""
    now = now or now_ts()
    if os.environ.get("TENTHLEGION_REMINDERS") and reader is None:
        return []       # a test ledger (tests/run.py) never reads or deletes his real reminders nor calls a model
    reader, remover, judge = reader or read_states, remover or delete_ids, judge or default_judge
    lines = []
    if full:
        try:
            adopt(live=live, chat=chat, jobs_dir=jobs_dir, now=now)
        except OSError:
            pass
    st = load()
    ents = st["entries"]
    live_e = [e for e in ents.values() if e["status"] == "live" and e.get("list", LIST) == LIST]
    verify = [e for e in ents.values() if e["status"] == "deleted" and now - e.get("deleted_at", 0) < VERIFY_H * 3600
              and now - e.get("verified_at", 0) >= VERIFY_EVERY_MIN * 60]
    if not live_e and not verify:
        return lines
    refresh = full or now - st.get("refreshed_at", 0) >= REFRESH_MIN * 60
    states = {}
    if live_e and refresh or verify:
        try:
            states = reader([e["id"] for e in (live_e if refresh else []) + verify])
        except OSError:
            states = {}
    changed = {}
    for e in live_e:
        s = states.get(e["id"])
        if s and s[0] in HIS:
            changed[e["id"]] = {"status": HIS[s[0]]}
        elif s and s[0] == "live" and s[1] and s[1] != e["title"]:
            changed[e["id"]] = {"title": s[1], "notes": s[2]}
    ctx = ctx if ctx is not None else context()
    drop = {}
    for e in live_e:
        if e["id"] in changed and "status" in changed[e["id"]] or blocked_owned(e["title"]):
            continue
        e = {**e, **changed.get(e["id"], {})}
        why = fixed_reason(e, ctx)
        if why:
            drop[e["id"]] = why
    calls, seen = 0, {}
    todo = [e for e in live_e if e["id"] not in drop and e["kind"] in CHECKED and e["id"] not in changed
            and not blocked_owned(e["title"])]
    if todo:
        since = max(min(e.get("seen_at") or e["created_at"] for e in todo), now - EVIDENCE_DAYS * 86400)
        pool = evidence(since, st, chat, jobs_dir)
        for e in todo:
            items = [x for x in pool if x["at"] > max(e.get("seen_at") or 0, e["created_at"]) and related(e, x["text"])]
            if not items:
                continue
            if calls >= JUDGE_MAX:
                break
            calls += 1
            items = items[-6:]
            try:
                why = verdict(e, items, judge)
            except Exception:
                continue        # network / output trouble: the same evidence is judged on a later tick
            seen[e["id"]] = max(x["at"] for x in items)
            if why:
                drop[e["id"]] = why
    gone = {}
    again = [e for e in verify if (states.get(e["id"]) or ("",))[0] == "live"]
    if drop or again:
        try:
            gone = remover(list(drop) + [e["id"] for e in again])
        except OSError as err:
            gone = {i: ("error", str(err)) for i in list(drop) + [e["id"] for e in again]}
    with locked():
        st = load()
        ents = st["entries"]
        for rid, ch in changed.items():
            if rid in ents:
                ents[rid].update(ch)
        for rid, at in seen.items():
            if rid in ents:
                ents[rid]["seen_at"] = at
        for e in verify:
            if e["id"] in ents and e["id"] in states:
                ents[e["id"]]["verified_at"] = now
        for rid, why in drop.items():
            e = ents.get(rid)
            if not e:
                continue
            res = (gone.get(rid) or ("unknown",))[0]
            if res == "deleted":
                e.update(status="deleted", deleted_at=now, reason=why, verified_at=now)
                e.pop("delete_error", None)
                lines.append(i18n.t("server.remind.deleted", list=LIST, title=e['title'], why=why))
            elif res in HIS:
                e["status"] = HIS[res]
            elif not e.get("delete_error"):
                e["delete_error"] = res
                lines.append(i18n.t("server.remind.not_deleted", list=LIST, title=e['title'], why=why, res=res))
        for e in again:
            x = ents.get(e["id"])
            if not x:
                continue
            if (gone.get(e["id"]) or ("",))[0] == "deleted":
                x.update(deleted_at=now, verified_at=now, resurrected=x.get("resurrected", 0) + 1)
                lines.append(i18n.t("server.remind.resurrected", list=LIST, title=x['title'], why=x.get('reason') or ''))
        if refresh and states:
            st["refreshed_at"] = now
        st["checked_at"] = now
        save(st)
    return lines


def main(argv) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Reminder check (tenthlegion/dispatch/remindcheck.py).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="add_reminder.swift: one reminder it wrote")
    for k in ("id", "title"):
        r.add_argument("--" + k, required=True)
    for k in ("notes", "due", "tz", "list", "by", "project"):
        r.add_argument("--" + k, default="")
    t = sub.add_parser("tick")
    t.add_argument("--full", action="store_true")
    a = sub.add_parser("adopt")
    a.add_argument("--dry", action="store_true")
    n = sub.add_parser("note")
    n.add_argument("kind")
    n.add_argument("text")
    sub.add_parser("list")
    x = ap.parse_args(argv)
    if x.cmd == "record":
        e = record(x.id, x.title, x.notes, x.due, x.tz, x.list or LIST, x.by or os.environ.get("DISPATCH_JOB") or "",
                   x.project)
        print(f"recorded {e['id']} ({e['kind']})")
    elif x.cmd == "tick":
        for line in tick(full=x.full):
            print(line)
    elif x.cmd == "adopt":
        for rid, title in adopt(dry=x.dry):
            print(f"{'would adopt' if x.dry else 'adopted'} {rid} {title}")
    elif x.cmd == "note":
        note(x.kind, x.text, "cli")
    else:
        for e in sorted(load()["entries"].values(), key=lambda e: e["created_at"]):
            print(f"{e['status']:16} {e['kind']:8} {fmt(e['created_at'])}  {e['title'][:70]}  {e.get('reason', '')[:50]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
