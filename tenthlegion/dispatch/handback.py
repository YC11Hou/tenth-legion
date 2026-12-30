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
 c. the same task with the same cause was given out before, also under a new registration: that job is named;
 d. a live job of its family is on it: named; a live one that does not know: told in its inbox;
 e. else the newest job of the family goes on with it, and when that cannot be, a new job in the project.
3. The family: the jobs that continued the one that registered the task, those that name the task, and those planned
 for the same matter of the ledger.
4. held.jsonl gets one line per outcome with the real job id, or that it was not handed over and why. A failed
 hand-over is tried again after WAITS and given up after them; MARK in the brief keeps a retry from doubling it.
5. The brief forbids paying, renting and sending again: such a task is only checked.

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
    return {"open": d.get("open") or [], "given": d.get("given") or []}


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
            d["open"].append(item)
            _save(state, d)
    log.info("handback: %s [%s] %s failed (%s), to be handed over", item["id"], item["project"], item["name"], item["cause"][:80])
    return True


def due(state, now=None) -> bool:
    now = time.time() if now is None else now
    return any(x["due"] <= now for x in load(state)["open"])


def run(d, keep, now=None) -> list:
    """Settle every item that is due; KEEP writes the held line. Returns [(item, held words, job id or None)]."""
    out = []
    with _locked(d.STATE, "handback.run.lock", wait=False) as mine:
        for item in [x for x in load(d.STATE)["open"] if x["due"] <= (time.time() if now is None else now)] if mine else []:
            at = time.time() if now is None else now
            try:
                why, to, how = settle(d, item, at)
            except Exception as e:                      # noqa: BLE001 one item never holds up the others
                log.exception("handback: %s could not be handed over", item["id"])
                why, to, how = str(e)[:200] or type(e).__name__, None, "retry"
            if how == "retry":
                item["tries"] += 1
                left = item["tries"] <= len(WAITS)
                why = i18n.t("server.handback.again", why=why, n=item["tries"], max=len(WAITS) + 1, mins=WAITS[item["tries"] - 1] // 60) \
                    if left else i18n.t("server.handback.gave_up", why=why, n=item["tries"])
                item["due"] = at + WAITS[item["tries"] - 1] if left else None
            _book(d.STATE, item, to if how == "given" else None, how == "retry" and item["due"] is not None)
            keep(item["text"], "longrun", "failure", f"server.longrun.{'give_up' if item['kind'] == 'unfinished' else 'line'}", why=why)
            out.append((item, why, to))
    return out


def _book(state, item, to, again):
    with _locked(state):
        d = load(state)
        rest = [x for x in d["open"] if not (x["id"] == item["id"] and x["cause"] == item["cause"])]
        d["open"] = rest + ([item] if again else [])
        if to:
            d["given"].append(dict({k: item.get(k) for k in ("id", "project", "name", "status", "cause")}, to=to, at=longrun.now_iso()))
        _save(state, d)


def settle(d, item, now) -> tuple:
    """(what the held line says, the job that has it, "given" | "known" | "none" | "retry") for one failure."""
    why = no_fault(d, item)
    if why:
        return why, None, "none"
    root, chain = chain_of(d, item)
    line = paused_line(d, item, chain)
    if line:
        return i18n.t("server.handback.paused", line=line), None, "none"
    if root and stopped_by_hand(root) and abs(item["at"] - _epoch(root.get("finished"))) < STOP_WINDOW:
        return i18n.t("server.handback.job_stopped", job=root["id"]), None, "none"
    old = next((g for g in reversed(load(d.STATE)["given"]) if g["cause"] == item["cause"] and same_task(g, item)), None)
    if old:
        return i18n.t("server.handback.same", job=_latest(d, old["to"]), at=old["at"][5:16].replace("T", " ")), old["to"], "known"
    fam = family(d, item, chain)
    done = next((j for j in fam if mark(item) in said_to(j)), None)
    if done:                                            # an earlier try went through before it could be written down
        return i18n.t("server.handback.given", job=done["id"]), done["id"], "given"
    live = [j for j in fam if j["status"] in d.LIVE]
    busy = next((j for j in live if fixing(j, item)), None)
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
            twin = next((x for x in family(d, item, []) if mark(item) in said_to(x)), None)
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
    return "HB" + item["id"][1:]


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
    return i18n.t("prompts.handback.brief", mark=mark(item), id=item["id"], project=item["project"], name=item["name"], line=item["text"],
                  state=item["state"] or i18n.t("server.longrun.none"), reason=reason, status=item["status"],
                  results=item.get("results") or i18n.t("server.longrun.none"), logs="\n".join(f"- {p}" for p in logs) or i18n.t("server.longrun.none"),
                  job=item.get("job") or i18n.t("server.longrun.none"), family=", ".join(j["id"] for j in fam[:6]) or i18n.t("server.longrun.none"),
                  duty=i18n.t("prompts.handback.check_only" if item.get("paid") or out else "prompts.handback.repair"))
