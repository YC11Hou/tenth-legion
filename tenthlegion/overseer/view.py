# SPDX-License-Identifier: MIT
"""What every matter looks like right now: the ledger's requirements read together with the live dispatch records.

status: one word per matter, computed, never stored. index: the one-line-per-matter list, written to index.json
for readers on the message path (they never touch dispatch records). note: what a chat session is handed, the whole
index when it starts or has not seen it for a while, else only the lines that changed; both are capped in size.
"""
from __future__ import annotations

import re
import time

from core import i18n

from . import ledger

FULL_MAX, DELTA_MAX = 2400, 800       # characters handed to a session
FULL_EVERY_S = 3 * 3600
WAIT_EXT = "ext"
BRIEF_MAX = 6
REPORT_MIN = 80                 # a job that failed: a shorter text is only the reason it ended
ORDER = ("him", "broken", "frozen", "idle", "verify", "check", "doing", "paused", "wait", "done")


def leaf(d, job_id, limit=30):
    """The newest record of the chain that started with JOB_ID (resumes and follow-ups get new ids), or None."""
    job = None
    for _ in range(limit):
        try:
            job = d.read_job(job_id)
        except Exception:                           # noqa: BLE001 (a record that is gone ends the chain)
            return job
        job_id = d.continued_to(job)
        if not job_id:
            return job
    return job


def roots(d, job, limit=30) -> set:
    """JOB and every earlier job its chain came from, so a matter holding any of them is found without walking all."""
    out = {job["id"]}
    for _ in range(limit):
        before = (job.get("decision") or {}).get("of") or (job.get("liveness") or {}).get("from")
        if not before or before in out:
            break
        out.add(before)
        try:
            job = d.read_job(before)
        except Exception:                           # noqa: BLE001
            break
    return out


def chain_ids(d, job_id, limit=30) -> list:
    out = []
    while job_id and job_id not in out and len(out) < limit:
        out.append(job_id)
        try:
            job_id = d.continued_to(d.read_job(job_id))
        except Exception:                           # noqa: BLE001
            break
    return out


def job_state(d, job, table=None) -> str:
    """live | paused (the governor's, it resumes by itself) | ext (stopped from outside) | him | broken | stopped | done."""
    if job["status"] in d.LIVE:
        if d.governor.paused(job):
            return "paused"
        return WAIT_EXT if table is not None and d.governor.stopped_ext(job, table) else "live"
    sup, lost = job.get("supervise") or {}, (job.get("liveness") or {}).get("lost")
    if job["status"] == "aborted" and not lost:
        return "stopped"                            # ended on purpose
    if job["status"] in ("failed", "aborted"):
        return "broken"
    if sup.get("verdict") == "need_user":
        return "him"
    return "broken" if sup.get("verdict") in ("unfinished", "continue") else "done"


def entrusted(d, job) -> dict:
    """The open matter of JOB in which he left the choices to Tenth Legion, {} when there is none. A job on several matters
 needs his word in each of them."""
    try:
        job = d.read_job(job["id"])
    except Exception:                               # noqa: BLE001 (a step of no job: the matter itself is named)
        pass
    ids = roots(d, job)
    on = [it for it in ledger.items() if not it.get("closed") and (it["id"] in ids or ids & set(it["jobs"]))]
    return on[0] if on and all(ledger.trusted(it) for it in on) else {}


def uncompared(d, job, a) -> bool:
    """JOB came back with something to read that was not compared with his words yet; A = the keeper's notes on the matter.
 A job that broke off counts as well: what it says may be done already (the push had gone through)."""
    if job["status"] in d.LIVE or not str(job.get("result") or "").strip():
        return False
    if job_state(d, job) in ("done", "him"):
        return job["id"] not in (a.get("judged") or [])
    return (job["status"] == "done" or len(job["result"]) >= REPORT_MIN) and job["id"] not in (a.get("compared") or [])


def held_ids(d) -> set:
    """Jobs with a step that dispatch/pending.py holds and brings back by itself."""
    return {i for p in d.pending.items(d.STATE, None) if p.get("status") in ("open", "resumed", "duty", "doing")
            and not (p["status"] == "resumed" and p.get("resumed_as") in (p.get("from_jobs") or [])) for i in [p["job"]] + list(p.get("from_jobs") or [])}


def leaves(d, it) -> list:
    """Latest record of every chain of matter IT, each chain once."""
    out = {}
    for root in it["jobs"]:
        j = leaf(d, root)
        if j:
            out[j["id"]] = j
    return list(out.values())


def status(d, it, table=None, jobs=None) -> str:
    if it.get("closed"):
        return "done"
    jobs = leaves(d, it) if jobs is None else jobs
    states = {job_state(d, j, table) for j in jobs}
    reqs = {r["state"] for r in it["reqs"]}
    a = (ledger.meta().get("acts") or {}).get(it["id"]) or {}
    if WAIT_EXT in states:
        return "frozen"
    if "live" in states:
        return "doing"
    if "paused" in states:
        return "paused"
    if reqs <= set(ledger.SETTLED):
        return "done"
    plan = (it.get("plans") or [{}])[-1]
    if plan.get("action") == "told" and (it.get("next") or {}).get("who") == "him" and plan["words"] >= len(it["said"]):
        return "him"                                # every way was tried and he was told: his word is next, also after a job that broke off
    last = max(jobs, key=lambda j: j.get("finished") or j["created"]) if jobs else None      # what an older chain left undone, a later one may have done
    held = "open" in reqs and bool({j["id"] for j in jobs} & held_ids(d))
    if last and "open" in reqs and job_state(d, last, table) == "broken":
        return "check" if last.get("notified") and uncompared(d, last, a) else "wait" if held else "broken"
    if plan.get("action") == "own" and not plan.get("ran"):     # Tenth Legion itself is on it, or will be in its turn
        return "doing" if plan.get("began") else "paused" if "open" in reqs else "verify"
    who = (it.get("next") or {}).get("who")         # an agent that ended on him waits for him unless Tenth Legion took the step over
    if "him" in reqs or ("him" in states and "open" in reqs and who != "tenthlegion" and not ledger.trusted(it)) or (plan.get("action") in ("him", "told", "own") and who == "him"):
        return "him"
    if ((it.get("next") or {}).get("until") or "") > ledger.now_iso():
        return "wait"                               # planned: nothing can be done before that time
    if any(job_state(d, j, table) in (("done", "him") if ledger.trusted(it) else ("done",)) and j["id"] not in (a.get("judged") or []) for j in jobs):
        return "check"                              # just came back: the keeper compares it with his words next
    if held:
        return "wait"                               # a held step of its job comes back by itself (dispatch/pending.py)
    return "idle" if "open" in reqs else "verify" if "claimed" in reqs else "done"


def label(st) -> str:
    return i18n.t(f"server.overseer.st_{st}")


def row(d, it, table=None) -> dict:
    jobs = leaves(d, it)
    left = [r["text"] for r in it["reqs"] if r["state"] in ("open", "him")] \
        or [r["text"] for r in it["reqs"] if r["state"] == "claimed"]
    nxt = it.get("next") or {}
    return {"id": it["id"], "title": it["title"], "status": status(d, it, table, jobs),
            "met": sum(r["state"] in ledger.SETTLED for r in it["reqs"]), "total": len(it["reqs"]),
            **({} if it.get("closed") else {"open": sum(q["state"] == "open" for q in it["reqs"]),      # dispatch/lineup.py
                                            "made": sum(q["state"] in ("met", "claimed") for q in it["reqs"])}),
            "left": left[0] if left and not it.get("closed") else "", "more": max(0, len(left) - 1),
            "him": next((r["text"] for r in it["reqs"] if r["state"] == "him"), "") if not it.get("closed") else "",
            "next": nxt.get("what") or "", "who": nxt.get("who") or "", "due": it.get("due"), "asks": len(it["said"]),
            "created": it["created"], "updated": it["updated"], "closed": it.get("closed"),
            "jobs": [{"id": j["id"], "project": j["project"], "seq": j.get("seq")} for j in jobs
                     if j["status"] in d.LIVE]}


def index(d, table=None, write=True) -> dict:
    """The index of every matter not archived, generated here and nowhere else."""
    rows = []
    for it in ledger.items():
        try:
            rows.append(row(d, it, table))
        except Exception as e:                      # noqa: BLE001 (one odd record never hides the rest)
            rows.append({"id": it["id"], "title": it["title"], "status": "idle", "met": 0, "total": len(it["reqs"]), "him": "",
                         "left": f"{type(e).__name__}: {e}"[:80], "more": 0, "next": "", "who": "", "due": None, "asks": 0,
                         "created": it["created"], "updated": it["updated"], "closed": it.get("closed"), "jobs": []})
    rows.sort(key=lambda r: (ORDER.index(r["status"]), r["created"]))
    idx = {"v": ledger.VERSION, "at": ledger.now_iso(), "rows": rows, "loose": len(ledger.meta().get("loose") or [])}
    if write:
        old = ledger.read_json(ledger.home() / "index.json") or {}
        if {k: v for k, v in old.items() if k != "at"} != {k: v for k, v in idx.items() if k != "at"}:
            with ledger.locked():
                ledger.write_json(ledger.home() / "index.json", idx)
    return idx


def line(r) -> str:
    """One matter in one line: id, status, title, met/total, what is left, who is on it or what comes next."""
    s = f"{r['id']} [{label(r['status'])}] {r['title']} {r['met']}/{r['total']}"
    if r["status"] == "done":
        return s
    if r["left"] and r["left"] != r.get("him"):
        s += i18n.t("server.overseer.left", what=ledger._clip(r["left"], 44)) \
            + (i18n.t("server.overseer.more", n=r["more"]) if r["more"] else "")
    if r.get("him") and r["status"] != "him":
        s += i18n.t("server.overseer.needs_him", what=ledger._clip(r["him"], 30))
    if r["jobs"]:
        s += i18n.t("server.overseer.on_it", who=", ".join(f"{j['project']} #{j.get('seq') or '?'}" for j in r["jobs"]))
    elif r["next"]:
        s += i18n.t("server.overseer.next", who=i18n.t(f"server.overseer.who_{r['who'] or 'tenthlegion'}"),
                    what=ledger._clip(r["next"], 40))
    return s


def head(rows) -> str:
    n = lambda *st: sum(r["status"] in st for r in rows)            # noqa: E731
    return i18n.t("server.overseer.head", open=len(rows) - n("done"), doing=n("check", "doing", "paused", "wait"),
                  stuck=n("broken", "frozen", "idle"), verify=n("verify"), him=n("him"))


def capped(head_text, lines, limit) -> str:
    out, size = [head_text], len(head_text)
    for i, l in enumerate(lines):
        if size + len(l) + 1 > limit - 40:
            return "\n".join(out + [i18n.t("server.overseer.cut", n=len(lines) - i)])
        out.append(l)
        size += len(l) + 1
    return "\n".join(out)


def text(idx, limit=FULL_MAX, closed=False) -> str:
    rows = [r for r in idx.get("rows") or [] if closed or r["status"] != "done"]
    return capped(head(idx.get("rows") or []), [line(r) for r in rows], limit)


ASKS = re.compile(i18n.pattern("patterns.overseer.asks"), re.I)
_seen = {}          # owner -> {"at": when the whole index was last given, "lines": {id: line}}


def note(owner="", said="", now=None) -> str:
    """What session OWNER is told about the ledger with his message SAID; reads index.json only. The whole index when
 he asks how something stands, at first and every FULL_EVERY_S; else the head count and the lines that changed."""
    now = now or time.time()
    idx = ledger.read_json(ledger.home() / "index.json")
    if not idx:
        return ""
    lines = {r["id"]: line(r) for r in idx["rows"]}
    was = _seen.get(owner)
    if ASKS.search(said or "") or not was or now - was["at"] > FULL_EVERY_S:
        _seen[owner] = {"at": now, "lines": lines}
        return i18n.t("prompts.overseer.note_full", at=idx["at"][11:16]) + "\n" + text(idx)
    diff = [l for i, l in lines.items() if was["lines"].get(i) != l]
    was["lines"] = lines
    body = capped(head(idx["rows"]), diff, DELTA_MAX)
    return i18n.t("prompts.overseer.note_delta", at=idx["at"][11:16]) + "\n" + body


def brief(idx, since, read=None) -> str:
    """The short morning message: finished since the last one, in progress, stuck, waiting for him; '' when empty.
 READ {at, unread}: when every unsettled matter was read back, and which could not be."""
    def part(key, rows, tail=lambda r: ""):
        names = [r["title"] + tail(r) for r in rows[:BRIEF_MAX]]
        more = i18n.t("server.overseer.brief_more", n=len(rows) - BRIEF_MAX) if len(rows) > BRIEF_MAX else ""
        return i18n.t(f"server.overseer.brief_{key}", n=len(rows), names=i18n.t("server.overseer.brief_join").join(names) + more) if rows else ""
    rows = idx["rows"]
    step = lambda r: i18n.t("server.overseer.brief_step", what=ledger._clip(r["next"] or r["left"], 30)) if r["next"] or r["left"] else ""   # noqa: E731
    of = lambda *st: [r for r in rows if r["status"] in st]          # noqa: E731
    far = lambda r: i18n.t("server.overseer.brief_far", met=r["met"], total=r["total"], left=ledger._clip(r["left"], 24)) if r["left"] else ""   # noqa: E731
    doing = sorted(of("check", "doing", "paused", "wait"), key=lambda r: -r.get("asks", 0))      # what he speaks of most comes first
    body = [part("done", [r for r in of("done") if r["closed"] and r["closed"]["at"] >= since]), part("doing", doing, far),
            part("stuck", of("broken", "frozen", "idle"), step), part("verify", of("verify")), part("him", of("him") + [r for r in rows if r.get("him") and r["status"] != "him"],
                                            lambda r: step(r) if r["who"] == "him" else step(dict(r, next=r.get("him"))))]
    body = [b for b in body if b]
    if not body:
        return ""
    left = [r["title"] for r in rows if r["id"] in ((read or {}).get("unread") or []) and r["status"] != "done"]
    if left:
        body.append(i18n.t("server.overseer.brief_unread", n=len(left), names=i18n.t("server.overseer.brief_join").join(left[:BRIEF_MAX])))
    when = i18n.t("server.overseer.brief_read", at=read["at"]) if read else ""
    return "\n".join([i18n.t("server.overseer.brief_head", open=len(rows) - len(of("done"))) + when] + body)


def block() -> str:
    """The standing part of a chat session's system prompt: the duty and the index as it stands when it starts."""
    idx = ledger.read_json(ledger.home() / "index.json")
    return i18n.t("prompts.overseer.block") + (text(idx) + "\n\n" if idx else "")


def detail(d, mid) -> str:
    """One matter in full for a reader: his words, each requirement with its proof, the dispatch chain, key changes."""
    it = ledger.load(mid)
    r = row(d, it)
    out = [line(r) if not it.get("closed") else f"{line(r)} · {it['closed']['at'][5:16]} {it['closed']['why']}", ""]
    out.append(i18n.t("server.overseer.d_said"))
    out += ["- " + s["at"][5:16].replace("T", " ") + ' "' + s["words"] + '"' + (f" (msg:{s['msg']})" if s["msg"] else "") for s in it["said"]]
    out += ["", i18n.t("server.overseer.d_reqs")]
    for q in it["reqs"]:
        out.append(f"{q['n']}. [{i18n.t('server.overseer.req_' + q['state'])}] {q['text']}")
        p = q.get("proof")
        if p:
            out.append(f"   {p['at'][5:16].replace('T', ' ')} {p['how']} → {p['result']} ({p['ref']})")
            if p.get("asked"):
                out.append(i18n.t("server.overseer.d_seen", asked=p["asked"], shown=p.get("shown") or ""))
    out += ["", i18n.t("server.overseer.d_jobs")]
    for root in it["jobs"]:
        ids = chain_ids(d, root)
        j = leaf(d, root)
        out.append("- " + " → ".join(ids) + (f" [{i18n.t('server.overseer.job_' + job_state(d, j))}]" if j else ""))
    if it.get("plans"):
        from . import planner                       # planner reads this module
        out += ["", i18n.t("server.overseer.d_plans")]
        out += [f"- {p['at'][5:16].replace('T', ' ')} {p['action']} · {p['method']} {p['reqs']}"
                + (f" → {p['job']}" if p.get("job") else "") + (f" → {p['back']}" if p.get("back") else "")
                + ("" if planner.moved(it, p) or p is it["plans"][-1] else i18n.t("server.overseer.no_move")) for p in it["plans"]]
    out += ["", i18n.t("server.overseer.d_log")]
    out += [f"- {x['at'][5:16].replace('T', ' ')} {x['what']}" for x in it.get("log") or []]
    return "\n".join(out)
