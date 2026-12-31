# SPDX-License-Identifier: MIT
"""A background task that failed goes back to the job that left it, and the record says who really has it.

a daily task broke, the line was kept off the chat as "taken up by AI Legion" and nobody was given
it (M0191). ops.longrun_tick now puts every failure here and never on the chat.

1. take: on the watcher's thread, one small file write. Only what longrun.tick reports from now on comes in, so
 nothing of the past is ever given out again.
2. run: on a thread of its own (ops.handback_tick), since a dispatch takes seconds. For each open item:
 a. no failure: held on purpose, stopped or taken off by its agent, replaced by a newer registration, a drill, its
 daemon alive and waiting again, only no longer watched, ended together with a job stopped by hand;
 b. a line he paused stays paused;
 c. the same task with the same cause is with a job that is still alive, also under a new registration: that job is
 named; once that job has ended, the same failure counts as a new one;
 d. a live job of its family is on it: named; a live one that does not know: told in its inbox;
 e. else the newest job of the family goes on with it, and when that cannot be, a new job in the project.
3. The family: the jobs that continued the one that registered the task, those that name the task, and those planned
 for the same matter of the ledger.
4. held.jsonl gets one line per outcome with the real job id, or that it was not handed over and why. A failed
 hand-over is tried again after WAITS and given up after them; MARK in the brief keeps a retry from doubling it.
5. The brief forbids paying, renting and sending again: such a task is only checked.
6. A hand-over is watched to its end (2026-12-31: had two failures, ran into its time limit, and
 nobody went on). look_back follows the job through its continuations: ended without the repair -> the same failure
 goes out again with what the last job came to, ROUNDS in all; a failure back within CARRY of that job's end counts on.
 Past ROUNDS, or when a job was stopped by hand, it goes to the overseer's ledger (escalate) and no job is started.
 The watch lives in the `given` row (`watch`), so a restart goes on with it; rows without one, all from before this
 went live, are never looked at again.

Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
import longrun  # noqa: E402
from core import i18n, localtz, steady  # noqa: E402

log = logging.getLogger("tenthlegion")
WAITS = (60, 300, 900, 1800)     # seconds before each further try; the last failure after them is final
GONE_GRACE = 90                  # an agent ending its own daemon takes it off the list within seconds (39)
STOP_WINDOW = 600                # a task that broke within this of its job being stopped by hand ended with it
RECENT = 80                      # jobs of the project read for the family
MATTER_MAX = 12                  # a matter holding more jobs than this says nothing about who knows the task
GIVEN_MAX = 2000
GIVEN_KEYS = ("id", "project", "name", "status", "cause")
_looked = {}                     # {state folder: when its watched jobs were last read}
ROUNDS = 3                       # hand-overs of one failure before the overseer has it
LOOK_S = 60                      # the jobs that have a failure are looked at this often
SETTLE_S = 300                   # an ended job is left alone this long: liveness or the overseer may continue it
CARRY = 86400                    # back within a day of the last job's end: the count goes on
UP_WAIT = 1800                   # a ledger that could not be written is tried again after this
NEAR = 80                        # a word of failure this close to the task's name is about it
ID = re.compile(r"\b[LJ]\d{8}-\d{6}(?:-[0-9a-z]{2,8})?\b|\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b", re.I)
CODE = re.compile(r"\b(rc|exit|code|errno|status)(\W{0,3})(\d{1,3})\b", re.I)
SIDE = re.compile(r"[\uff08(\[][^\uff08\uff09()\[\]]*[\uff09)\]]")


def path_of(state) -> Path:
    return Path(state) / "handback.json"


@contextlib.contextmanager
def _locked(state, name="handback.lock", wait=True):
    """Yields True with the lock held, False when another thread or process has it and WAIT is off."""
    p = Path(state) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    with steady.lock(p) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load(state) -> dict:
    try:
        d = json.loads(path_of(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"open": d.get("open") or [], "given": d.get("given") or [], "up": d.get("up") or []}


def _save(state, d):
    d["given"] = d["given"][-GIVEN_MAX:]
    steady.put(path_of(state), json.dumps(d, ensure_ascii=False, indent=1))


def cause_of(fault) -> str:
    """The cause without what changes from one time to the next: dates, counts and ids go, an exit code stays."""
    text = ID.sub(" ", f"{fault.get('state', '')} {fault.get('note', '')}".lower())
    text = CODE.sub(lambda m: m.group(1) + m.group(3).translate(str.maketrans("0123456789", "abcdefghij")), text)
    return re.sub(r"[\W\d_]+", "", text)[:200] or fault.get("kind", "")


def core_name(name, project="") -> str:
    bare = SIDE.sub("", name or "").replace(project or "\0", "").strip()
    return bare if len(re.sub(r"[\W\d_]+", "", bare)) >= 2 else (name or "").strip()


def same_task(a, b) -> bool:
    """Two registrations of one task: same project, and the same status file or the same name but for its details."""
    key = lambda r: re.sub(r"[\W\d_]+", "", core_name(r["name"], r["project"]).lower())
    return a["project"] == b["project"] and (a["status"] == b["status"] or (bool(key(a)) and key(a) == key(b)))


def take(state, rec, text, now=None) -> bool:
    """Is TEXT the failure of REC? Then it is on the list of what must be handed over, and stays off the chat."""
    fault = rec.get("fault")
    if not fault:
        return False
    now = time.time() if now is None else now
    item = {k: rec.get(k) for k in ("id", "project", "name", "job", "origin", "status", "results", "created")}
    item.update(kind=fault["kind"], state=fault["state"], note=fault["note"], at=now, cause=cause_of(fault), text=text, tries=0,
                paid=bool(rec.get("rate") or rec.get("billing_since") or rec.get("billed_sec")
                          or any("billing" in (e.get("kinds") or ()) for e in rec.get("events") or ())),
                due=now + (GONE_GRACE if fault["kind"] == "gone" else 0))
    with _locked(state):
        d = load(state)
        if not any(x["id"] == item["id"] and x["cause"] == item["cause"] for x in d["open"]):
            item["seq"] = 1 + sum(g["id"] == item["id"] for g in d["given"])
            d["open"].append(item)
            _save(state, d)
    log.info("handback: %s [%s] %s failed (%s), to be handed over", item["id"], item["project"], item["name"], item["cause"][:80])
    return True


def due(state, now=None) -> bool:
    now, d = time.time() if now is None else now, load(state)
    return any(x["due"] <= now for x in d["open"]) or (_looked.get(str(state), 0) + LOOK_S <= now and any(g.get("watch") for g in d["given"]))


def run(d, keep, now=None) -> list:
    """Look back at what was given out, then settle every item that is due; KEEP writes the held line.
 Returns [(item, held words, job id or None)]."""
    out, clock = [], lambda: time.time() if now is None else now
    with _locked(d.STATE, "handback.run.lock", wait=False) as mine:
        if mine:
            look_back(d, clock())
        for item in [x for x in load(d.STATE)["open"] if x["due"] <= clock()] if mine else []:
            at, said = clock(), item.get("up")
            try:
                why, to, how = (said, None, "up") if said else settle(d, item, at)
            except Exception as e:                      # noqa: BLE001 one item never holds up the others
                log.exception("handback: %s could not be handed over", item["id"])
                why, to, how = str(e)[:200] or type(e).__name__, None, "retry"
            if how == "retry":
                item["tries"] += 1
                if item["tries"] <= len(WAITS):
                    item["due"] = at + WAITS[item["tries"] - 1]
                    why = i18n.t("server.handback.again", why=why, n=item["tries"], max=len(WAITS) + 1, mins=WAITS[item["tries"] - 1] // 60)
                else:
                    how, why = "up", i18n.t("server.handback.gave_up", why=why, n=item["tries"])
            if how == "up":
                why, how = raise_up(d, item, why, at)
            _book(d.STATE, item, to if how == "given" else None, how in ("retry", "later"), over=how in ("given", "none") and (bool(to) or bool(item.get("before"))))
            if not said or how != "later":
                keep(item["text"], "longrun", "failure", f"server.longrun.{'give_up' if item['kind'] == 'unfinished' else 'line'}", why=why)
                out.append((item, why, to))
    return out


def _book(state, item, to, again, over=False):
    with _locked(state):
        d = load(state)
        rest = [x for x in d["open"] if not (x["id"] == item["id"] and x["cause"] == item["cause"])]
        d["open"] = rest + ([item] if again else [])
        for g in d["given"] if over else []:            # one watch for one failure: this item carries it on
            if g.get("watch") and g["cause"] == item["cause"] and same_task(g, item):
                g.pop("watch")
                g["end"] = "again"
        if to:
            keep = {k: v for k, v in item.items() if k not in ("tries", "due", "before", "up", *GIVEN_KEYS)}
            d["given"].append(dict({k: item.get(k) for k in GIVEN_KEYS}, to=to, at=longrun.now_iso(), n=item.get("n") or 1, watch=keep))
        _save(state, d)


def _ended(job) -> float:
    return _epoch(job.get("finished") or job.get("created"))


def outcome(d, jid, now) -> tuple:
    """(on | fixed | his | stopped | broken, the newest job that has JID's work, why it is broken)."""
    jid = _latest(d, jid)
    job = _read(d, jid)
    if not job:
        return "broken", jid, i18n.t("server.handback.end_gone")
    if job["status"] in d.LIVE:
        return "on", jid, ""
    if stopped_by_hand(job):
        return "stopped", jid, str(job["abort_reason"])[:200]
    sup = job.get("supervise") or {}
    if job["status"] == "done" and sup.get("verdict") in ("done", None):
        return "fixed", jid, ""
    if job["status"] == "done" and sup.get("verdict") == "need_user":
        return "his", jid, ""
    if job["status"] == "done":
        last = (sup.get("rounds") or [{}])[-1]
        left = i18n.t("server.longrun.sep").join(map(str, last.get("missing") or [])) or last.get("why") or i18n.t("server.handback.unproven")
        why = i18n.t("server.handback.end_unfinished", left=str(left)[:300])
    else:
        kind = (d.liveness.end_reason(job) or ("",))[0]
        why = d.liveness.KIND_ZH.get(kind) or str(job.get("result") or job.get("abort_reason") or job["status"])[:200]
    age = now - _ended(job)
    back = d.quota_closed(job, now) or job.get("net_held") or (job.get("liveness") or {}).get("lost") == "account"
    # an ended job may still be continued by what watches jobs for this
    return "on" if age < SETTLE_S or (back and age < CARRY) else "broken", jid, why


def progress_of(d, jid) -> str:
    """The last JID said about its work, and where its record lies."""
    job = _read(d, jid) or {}
    said = (job.get("told") or {}).get("result") or (job.get("progress") or "").strip()[-600:] or (job.get("result") or "").strip()[:600]
    return i18n.t("server.handback.progress", said=said or i18n.t("server.longrun.none"), log=str(Path(d.STATE) / f"{jid}.log"))


def look_back(d, now):
    """Every watched hand-over: over, still going on, or put back on the list with what the last job came to."""
    _looked[str(d.STATE)] = now
    seen = {}
    for g in [g for g in load(d.STATE)["given"] if g.get("watch")]:
        try:
            end, jid, why = outcome(d, g["to"], now)
            if end != "on":
                seen[(g["id"], g["cause"], g["at"], g["to"])] = (end, {"job": jid, "end": end, "why": why, "did": progress_of(d, jid)})
        except Exception:                               # noqa: BLE001 read again next time
            log.exception("handback: the end of %s could not be read", g["to"])
    if not seen:
        return
    with _locked(d.STATE):
        s = load(d.STATE)
        for g in s["given"]:
            end, before = seen.get((g["id"], g["cause"], g["at"], g["to"])) or (None, None)
            if not end or not g.get("watch"):
                continue
            w = g.pop("watch")
            g["end"] = end
            if end in ("broken", "stopped") and not any(x["cause"] == g["cause"] and same_task(x, g) for x in s["open"]):
                s["open"].append(dict(w, **{k: g[k] for k in GIVEN_KEYS}, tries=0, due=now, before=before, n=g["n"] + 1,
                                      seq=1 + sum(x["id"] == g["id"] for x in s["given"])))
            log.info("handback: %s ended with %s (%s)", g["id"], before["job"], end)
        _save(d.STATE, s)


def raise_up(d, item, why, now) -> tuple:
    """(held words, "none" | "later"): the overseer's ledger has it now, or is written later; it never just stops."""
    try:
        return i18n.t("server.handback.up", why=why, matter=escalate(d, item, why)), "none"
    except Exception as e:                              # noqa: BLE001 a ledger locked or unreadable
        log.exception("handback: %s could not be given to the overseer", item["id"])
        item.update(up=why, due=now + UP_WAIT)
        return i18n.t("server.handback.up_later", why=why, e=str(e)[:120] or type(e).__name__, mins=UP_WAIT // 60), "later"


def escalate(d, item, why) -> str:
    """One matter per task in the overseer's ledger, without the ended jobs, so none of them is blindly continued."""
    from overseer import ledger
    name, last = core_name(item["name"], item["project"]), (item.get("before") or {}).get("job") or item.get("job") or "-"
    step = i18n.t("server.handback.up_next", project=item["project"], name=name, id=item["id"], job=last)
    nxt = {"who": "tenthlegion", "what": step}
    row = next((x for x in load(d.STATE)["up"] if same_task(x, item)), None)
    mid = None
    if row:
        try:
            mid = ledger.recur(row["matter"], [1], why)["id"]
            ledger.update(mid, lambda it: it.update(next=nxt), why)
        except (OSError, ValueError):                   # gone from the ledger: a new one
            mid = None
    if not mid:
        mid = ledger.new(i18n.t("server.handback.up_title", name=name), [], [i18n.t("server.handback.up_req", project=item["project"], name=name)],
                         nxt=nxt, why=why, inner=item["project"] == d.WORKSPACE.name)["id"]
        with _locked(d.STATE):
            s = load(d.STATE)
            s["up"] = [x for x in s["up"] if x["matter"] != (row or {}).get("matter")] + [dict({k: item[k] for k in ("project", "name", "status")}, matter=mid)]
            _save(d.STATE, s)
    return mid


def settle(d, item, now) -> tuple:
    """(what the held line says, the job that has it, "given" | "known" | "none" | "retry" | "up") for one failure."""
    why = no_fault(d, item)
    if why:
        return why, None, "none"
    root, chain = chain_of(d, item)
    line = paused_line(d, item, chain)
    if line:
        return i18n.t("server.handback.paused", line=line), None, "none"
    if root and stopped_by_hand(root) and abs(item["at"] - _epoch(root.get("finished"))) < STOP_WINDOW:
        return i18n.t("server.handback.job_stopped", job=root["id"]), None, "none"
    old = None if item.get("before") else next((g for g in reversed(load(d.STATE)["given"]) if g["cause"] == item["cause"] and same_task(g, item)), None)
    if old:
        end, jid, broke = outcome(d, old["to"], now)
        last = _read(d, jid) or {}
        if end == "on":
            return i18n.t("server.handback.same" if last.get("status") in d.LIVE else "server.handback.same_wait", job=jid, at=old["at"][5:16].replace("T", " ")), jid, "known" if old.get("watch") else "given"
        if now - _ended(last) < CARRY:
            item["n"] = (old.get("n") or 1) + 1
            item["before"] = {"job": jid, "end": end, "why": broke or i18n.t("server.handback.end_back"), "did": progress_of(d, jid)}
    was = item.get("before") or {}
    if was.get("end") == "stopped":
        return i18n.t("server.handback.stopped", job=was["job"], why=was["why"]), None, "up"
    if (item.get("n") or 1) > ROUNDS:
        return i18n.t("server.handback.used_up", n=ROUNDS, job=was.get("job") or "-", why=was.get("why") or "-"), None, "up"
    fam = family(d, item, chain)
    done = next((j for j in fam if marked(item, j)), None)
    if done:                                            # an earlier try went through before it could be written down
        return i18n.t("server.handback.given", job=done["id"]), done["id"], "given"
    live = [j for j in fam if j["status"] in d.LIVE]
    busy = next((j for j in live if fixing(j, item) and (not was or item["note"] in said_to(j))), None)
    if busy:
        return i18n.t("server.handback.fixing", job=busy["id"]), busy["id"], "given"
    return hand(d, item, fam, live)


def hand(d, item, fam, live) -> tuple:
    """Into the live job's inbox, else the newest job of the family that can go on, else a new job in the project."""
    note, body = "", brief(d, item, fam)
    also = f"background task {item['id']} failed"
    free = [] if live else [j for j in fam if not stopped_by_hand(_read(d, _latest(d, j["id"])) or j)]
    if not live and not free:
        note = i18n.t("server.handback.no_job" if not fam else "server.handback.all_stopped")
    for j in (live or free)[:1]:
        try:
            if j.get("confine") and not live:           # follow would drop what holds an unasked job in
                raise ValueError(i18n.t("server.handback.confined"))
            r = d.follow(j["id"], body, also=also, own=j["status"] == "done")
            to = (r.get("continued") or r["job"])["id"]
            return i18n.t("server.handback.told" if not r.get("continued") else "server.handback.continued", job=to, of=j["id"]), to, "given"
        except Exception as e:                          # noqa: BLE001 a record gone, a session closed, a refusal
            note = str(e)[:160] or type(e).__name__
            log.warning("handback: %s cannot go back to %s: %s", item["id"], j["id"], note)
            if live:
                return note, None, "retry"
            twin = next((x for x in family(d, item, []) if marked(item, x)), None)
            if twin:
                return i18n.t("server.handback.given", job=twin["id"]), twin["id"], "given"
    tied = next((j["confine"] for j in fam if j.get("confine")), None)
    try:
        new = d.submit(item["project"], body, origin=item.get("origin"), new=also, also=also, **({"confine": tied} if tied else {}))
    except Exception as e:                              # noqa: BLE001
        return i18n.t("server.handback.neither", old=note, new=str(e)[:160] or type(e).__name__), None, "retry"
    return i18n.t("server.handback.new_job", job=new["id"], why=note), new["id"], "given"


def no_fault(d, item) -> str:
    """Why this is no failure at all, or ""."""
    rows = longrun.watches(d.STATE, active=False)
    rec = next((r for r in rows if r["id"] == item["id"]), {})
    word = re.split(r"[\s:=,;|{]", item["state"].strip().lower(), maxsplit=1)[0]
    if item["kind"] == "unfinished":
        return i18n.t("server.handback.unwatched")
    if re.search(i18n.heard("patterns.handback.drill"), item["name"], re.I):
        return i18n.t("server.handback.drill")
    if item["kind"] != "gone" and re.fullmatch(i18n.heard("patterns.handback.hold"), word, re.I):
        return i18n.t("server.handback.hold", state=item["state"][:60])
    if rec.get("dropped") or (item["kind"] != "gone" and re.fullmatch(i18n.heard("patterns.handback.ended_state"), word, re.I)) \
            or re.search(i18n.heard("patterns.handback.ended_note"), item["note"], re.I):
        return i18n.t("server.handback.by_agent")
    newer = next((r for r in rows if r["id"] != item["id"] and (r["created"], r["id"]) > (item["created"], item["id"]) and same_task(r, item)
                  and not r.get("dropped") and not (r.get("fault") and r.get("ended"))), None)
    if newer:
        return i18n.t("server.handback.replaced", id=newer["id"])
    if item["kind"] == "lost" and longrun.pid_alive(rec):
        return i18n.t("server.handback.waiting_again")
    return ""


def _epoch(iso) -> float:
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=localtz.STORE).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _read(d, jid):
    try:
        return d.read_job(jid) if jid else None
    except Exception:                                   # noqa: BLE001 a record that is gone
        return None


def _latest(d, jid) -> str:
    """The job that has JID's work now: it, or the last one that continued it."""
    seen, job = {jid}, _read(d, jid)
    while job and d.continued_to(job) and d.continued_to(job) not in seen:
        jid = d.continued_to(job)
        seen.add(jid)
        job = _read(d, jid)
    return jid


def chain_of(d, item) -> tuple:
    """(the job that registered the task or None, it and every job that continued it, oldest first)."""
    out, job = [], _read(d, item.get("job"))
    while job and job["id"] not in {j["id"] for j in out}:
        out.append(job)
        job = _read(d, d.continued_to(job))
    return (out[0] if out else None), out


def said_to(job) -> str:
    return "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])


def matters(d, ids) -> set:
    """Ledger matters holding one of IDS, but for the wide ones."""
    home, out = Path(os.environ.get("TENTHLEGION_OVERSEER_DIR") or Path(d.STATE).parent / "overseer") / "items", set()
    for p in sorted(home.glob("M*.json")) if ids and home.is_dir() else []:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            jobs = json.loads(text).get("jobs") or [] if any(i in text for i in ids) else []
        except (OSError, ValueError, AttributeError):
            continue
        if ids & set(jobs) and len(jobs) <= MATTER_MAX:
            out.add(p.stem)
    return out


def family(d, item, chain) -> list:
    """The jobs that know this task, newest first (module notes 3)."""
    ids = {j["id"] for j in chain}
    named = [x for x in (item["id"], item["status"], core_name(item["name"], item["project"])) if len(x or "") >= 4]
    since = min([j["created"] for j in chain] + [item.get("created") or ""]) if chain else ""
    held = re.compile("|".join(rf"\b{m}\b" for m in matters(d, ids)) or r"(?!)")
    out = {j["id"]: j for j in chain if j["project"] == item["project"]}
    rows = [r for r in d.job_index() if r["project"] == item["project"] and r["created"] >= since]
    for r in sorted(rows, key=lambda r: r["created"], reverse=True)[:RECENT]:
        job = _read(d, r["id"]) if r["id"] not in out else None
        if not job:
            continue
        head = f"{(job.get('decision') or {}).get('why') or ''} {(job.get('prompt') or '')[:300]}"
        if any(n in f"{said_to(job)}\n{job.get('result') or ''}" for n in named) or held.search(head):
            out[job["id"]] = job
    return sorted(out.values(), key=lambda j: (j["created"], j["id"]), reverse=True)


def stopped_by_hand(job) -> bool:
    """Someone ended this job on purpose; a restart, a lost worker or a time limit is none of this."""
    return job["status"] == "aborted" and bool(job.get("abort_reason")) and not (job.get("liveness") or {}).get("lost") \
        and job["abort_reason"] != i18n.t("server.dispatch.restart_resume")


def fixing(job, item) -> bool:
    """Has live JOB been told of this very failure already, by anybody?"""
    named = [x for x in (item["status"], core_name(item["name"], item["project"])) if len(x or "") >= 4]
    text, broke = said_to(job), re.compile(i18n.heard("patterns.handback.broke"), re.I)
    near = (text[max(0, m.start() - NEAR):m.end() + NEAR] for n in named for m in re.finditer(re.escape(n), text))
    return any(broke.search(x) for x in near)


def paused_line(d, item, chain) -> str:
    """The standing line this task belongs to when it is switched off, on a timed hold or no longer configured."""
    rows = {k: ln["name"] for k, row, _, ln in d.standing.lines(d) if row["name"] == item["project"]}
    keys = {d.standing.line_of(j) for j in chain} - {None}
    keys |= {k for k, name in rows.items() if name in item["name"]}
    states = d.standing.load(d.STATE)
    for k in sorted(keys):
        s = states.get(k) or {}
        until = d.standing.parse(s.get("paused_until"))
        if k not in rows or not d.standing.is_on(s) or (until and until > d.standing.now()):
            return k
    return ""


def mark(item) -> str:
    """In the brief of one hand-over; the next one of the same registration has its own."""
    return "HB" + item["id"][1:] + (f"-{item['seq']}" if item.get("seq", 1) > 1 else "")


def marked(item, job) -> bool:
    return bool(re.search(re.escape(mark(item)) + r"(?![-\w])", said_to(job)))


def logs_of(d, item, chain) -> list:
    """The newest logs beside the task's status file and results, then the log of the job that started it."""
    out, dirs = [], {Path(item["status"]).parent}
    if item.get("results"):
        res = Path(item["results"]).expanduser()
        dirs.add(res if res.is_dir() else res.parent)
    for p in dirs:
        with contextlib.suppress(OSError):
            with os.scandir(p) as it:
                out += [(e.stat().st_mtime, e.path) for _, e in zip(range(2000), it) if e.name.endswith((".log", ".err", ".out"))]
    own = [str(Path(d.STATE) / f"{j['id']}.log") for j in chain[:1]]
    return [p for _, p in sorted(out, reverse=True)[:3]] + own


def brief(d, item, fam) -> str:
    """What the job is told: what broke and why, where everything lies, what it must never do again by itself."""
    from outward import gated
    out = bool(gated(f"{item['name']} {item['note']}") or re.search(i18n.heard("patterns.handback.outside"), item["name"], re.I))
    logs = logs_of(d, item, [{"id": item["job"]}] if item.get("job") else [])
    reason = item["note"] or i18n.t("server.handback.no_note")
    was = item.get("before")
    again = i18n.t("prompts.handback.before", n=item.get("n") or 1, max=ROUNDS, job=was["job"], why=was["why"], did=was["did"]) + "\n\n" if was else ""
    return i18n.t("prompts.handback.brief", mark=mark(item), id=item["id"], project=item["project"], name=item["name"], line=item["text"],
                  state=item["state"] or i18n.t("server.longrun.none"), reason=reason, status=item["status"],
                  results=item.get("results") or i18n.t("server.longrun.none"), logs="\n".join(f"- {p}" for p in logs) or i18n.t("server.longrun.none"),
                  job=item.get("job") or i18n.t("server.longrun.none"), family=", ".join(j["id"] for j in fam[:6]) or i18n.t("server.longrun.none"),
                  duty=again + i18n.t("prompts.handback.check_only" if item.get("paid") or out else "prompts.handback.repair"))
