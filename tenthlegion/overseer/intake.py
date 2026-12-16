# SPDX-License-Identifier: MIT
"""Put every message of his and every job he caused into the matter it belongs to.

run looks at his chat messages and the dispatched chains newer than the marks in meta.json. Once he has been quiet
for QUIET_S and Tenth Legion has answered, one small model call sorts them all: a new matter (his words cut to the part on
it, his concrete requirements), a supplement to an open one, or nothing to keep. Without an answer from the model
(three failures or the day's allowance used) each new chain becomes its own matter from its acceptance checklist and
the messages are listed as `loose`, so nothing disappears silently.
"""
from __future__ import annotations

from core import i18n

from . import ledger

QUIET_S, MAX_WAIT_S = 180, 900
LOOSE_KEEP, BATCH = 60, 30
RETRY_S, TRIES = 1800, 4        # messages left unplaced are sorted again after this long, this many times in all
NOISE = ("\u23f8", "\u25b6", "\u23f9", "\U0001f422")      # status lines, left out of what a model reads
LINK_S, QUOTE = 7200, 16         # his words handed on within this time; letters in a row that make a quote
BY_RULE = "opened by rule"
STR, INT = {"type": "string"}, {"type": "integer"}
SCHEMA = {"type": "object", "properties": {"matters": {"type": "array", "items": {"type": "object", "properties": {
    "item": STR, "title": STR,
    "said": {"type": "array", "items": {"type": "object", "properties": {"msg": STR, "words": STR}, "required": ["msg", "words"]}},
    "reqs": {"type": "array", "items": {"type": "object", "properties": {
        "text": STR, "answered_by": STR,
        "probe": {"type": "object", "properties": {"kind": {"type": "string", "enum": ["visibility", "http", "file", "check"]},
                  "repo": STR, "want": STR, "url": STR, "contains": STR, "path": STR, "script": STR}, "required": ["kind"]}},
        "required": ["text"]}},
    "void": {"type": "array", "items": INT}, "jobs": {"type": "array", "items": STR}, "due": STR},
    "required": ["item", "title", "said", "reqs", "jobs"]}},
    "ignored": {"type": "array", "items": STR}}, "required": ["matters", "ignored"]}


def messages(since) -> list:
    """Chat rows (his and Tenth Legion's) later than SINCE, oldest first, from the mirror log; the conversation logs fill in
 when the mirror no longer reaches back that far."""
    web = ledger.state_dir() / "web"
    rows = ledger._lines(web / "chat.jsonl")
    if not rows or str(rows[0].get("ts") or "") > since:
        for f in (web / "conv").glob("*.jsonl"):
            rows += ledger._lines(f)
    out = {r["id"]: r for r in rows if r.get("id") and r.get("role") in ("user", "tenthlegion")
           and str(r.get("ts") or "") > since and (r.get("text") or "").strip()}
    return sorted(out.values(), key=lambda r: r["ts"])


def his(row) -> bool:
    return row["role"] == "user" and not row["text"].lstrip().startswith("/")


def chains(d, since, known) -> list:
    """First jobs of chains since SINCE that no matter holds yet (no standing round, no unasked work); one without a
 chat origin is a timed dispatch, placed only where it serves a matter. Job ids carry their creation time, so only
 the new records are read."""
    out, mark = [], "J" + since[:19].replace("-", "").replace("T", "-").replace(":", "")
    for p in d.STATE.glob("J*.json"):
        if p.stem < mark:
            continue
        try:
            j = d.read_job(p.stem)
        except d.DispatchError:
            continue
        if j["created"] <= since or j["id"] in known or j.get("standing") or j.get("confine") \
                or (j.get("decision") or {}).get("kind") == "follow" or j.get("resume"):
            continue
        out.append(j)
    return sorted(out, key=lambda j: j["created"])


def quoted(job, rows) -> bool:
    """JOB was handed these words of his: its prompt or a supplement given within LINK_S after he said them quotes them."""
    given = [(job["created"], job.get("prompt"))] + [(f.get("at"), f.get("text")) for f in job.get("followups") or []]
    for s in rows:
        w = ledger.norm(s["words"])
        near = [ledger.norm(t) for at, t in given if 0 <= ledger.ts_of(at) - ledger.ts_of(s["at"]) <= LINK_S] if len(w) >= QUOTE else []
        if any(w[i:i + QUOTE] in t for t in near for i in range(len(w) - QUOTE + 1)):
            return True
    return False


def link(d, it, jobs):
    """Put the running job that was already handed this matter's words on the matter (a supplement to
 a running job looked like nobody's work and was dispatched again). Returns that job, None when there is none."""
    have = {j["id"] for j in jobs}
    for j in d.live_jobs():
        if j["id"] not in have and not j.get("standing") and not j.get("confine") and quoted(j, it["said"]):
            ledger.add_job(it["id"], j["id"])
            return j
    return None


def run(d, ask, now, budget):
    m = ledger.meta()
    since = m.get("seen")
    if not since:                                   # first start: history is seeded on purpose (cli.py seed), not guessed
        ledger.edit_meta(lambda x: x.update(seen=ledger.now_iso(now), jobs_seen=ledger.now_iso(now)))
        return
    again = {x["msg"]: x for x in m.get("loose") or [] if x.get("n", 1) < TRIES and x.get("next", 0) <= now}
    rows = [r for r in messages(min([since] + [ledger.now_iso(ledger.ts_of(x["at"]) - 1) for x in again.values()]))
            if not r["text"].startswith(NOISE)]
    mine = [r for r in rows if his(r) and (r["ts"] > since or r["id"] in again)][:BATCH]
    rows = [r for r in rows if not mine or r["ts"] >= mine[0]["ts"]]
    known = {j for it in ledger.items() for j in it["jobs"]}
    new = chains(d, m.get("jobs_seen") or since, known)
    if not mine and not new:
        return
    last = max([ledger.ts_of(r["ts"]) for r in mine] + [ledger.ts_of(j["created"]) for j in new])
    first = min([ledger.ts_of(r["ts"]) for r in mine] + [ledger.ts_of(j["created"]) for j in new])
    answered = not mine or any(r["role"] == "tenthlegion" and r["ts"] > mine[-1]["ts"] for r in rows)
    if now - first < MAX_WAIT_S and (now - last < QUIET_S or not answered):
        return
    opened = [it for it in ledger.items() if not it.get("closed") or now - ledger.ts_of(it["closed"]["at"]) < 86400]
    if not budget(now, "intake"):                   # nothing is marked as seen: placed as soon as there is a call again
        return
    ans = None
    try:
        ans = ask(i18n.t("prompts.overseer.intake_system"), request(opened, rows, mine, new), SCHEMA)
    except Exception as e:                          # noqa: BLE001
        n = ledger.edit_meta(lambda x: x.update(intake_fail=x.get("intake_fail", 0) + 1, intake_error=type(e).__name__)
                             or x["intake_fail"])
        if n < 3:
            return
    placed = place(ans or {"matters": [], "ignored": []}, mine, rows, new, {it["id"] for it in opened})
    for j in new:
        if j["id"] not in placed and j.get("origin"):
            by_rule(j, mine)
    gone = set((ans or {}).get("ignored") or []) | placed
    tries = {r["id"]: (again.get(r["id"]) or {"n": 0}).get("n", 1) + 1 for r in mine}
    loose = [{"msg": r["id"], "at": r["ts"], "n": tries[r["id"]], "next": now + RETRY_S} for r in mine if r["id"] not in gone]

    def mark(x):
        x["seen"] = max([since] + [r["ts"] for r in mine])
        x["jobs_seen"] = new[-1]["created"] if new else x.get("jobs_seen") or since
        x["loose"] = ([o for o in x.get("loose") or [] if o["msg"] not in tries] + loose)[-LOOSE_KEEP:]
        x["intake_fail"] = 0
    ledger.edit_meta(mark)


def request(opened, rows, mine, new) -> str:
    items = "\n".join(f"{it['id']} {it['title']}" + (" (closed)" if it.get("closed") else "") + "\n" + "\n".join(
        f"   {r['n']}. {r['text']}" for r in it["reqs"]) for it in opened) or "(none)"
    keep = {r["id"] for r in mine}
    at = [i for i, r in enumerate(rows) if r["id"] in keep]
    near = {i + k for i in at for k in range(6)}        # each message with what was said right after it
    talk = "\n".join(f"[{r['id'] if r['id'] in keep else 'reply ' + r['id']}] {r['ts'][5:16]} "
                     + (("HIM: " + r["text"][:1500]) if r["role"] == "user" else "Tenth Legion: " + r["text"][:500]) for i, r in enumerate(rows) if i in near or len(rows) <= 80)
    jobs = "\n".join(f"{j['id']} [{j['project']}] {j['created'][5:16]}{'' if j.get('origin') else ' (timed)'} {' '.join((j.get('prompt') or '').split())[:400]}"
                     for j in new) or "(none)"
    return i18n.t("prompts.overseer.intake_request", items=items, talk=talk, jobs=jobs)


def place(ans, mine, rows, new, opened) -> set:
    """Carry out the model's sorting as far as it is sound; returns the ids of messages and jobs placed."""
    text = {r["id"]: r for r in mine}
    replies = {r["id"]: r for r in rows if r["role"] == "tenthlegion"}
    fresh, done = {j["id"] for j in new}, set()
    for x in ans.get("matters") or []:
        said = []
        for s in x.get("said") or []:
            r = text.get(s.get("msg"))
            if r:
                words = s.get("words") or ""
                said.append(ledger.said_row(r["id"], r["ts"], words if words and words in r["text"] else r["text"]))
        jobs = [j for j in x.get("jobs") or [] if j in fresh]
        if not said and not jobs:
            continue
        reqs = []
        for q in x.get("reqs") or []:
            one = {"text": q.get("text"), "probe": q.get("probe")}
            a = replies.get(q.get("answered_by"))
            if a and not q.get("probe"):
                one.update(state="met", proof={"at": a["ts"], "how": "answered in chat",
                                               "result": ledger._clip(a["text"], 120), "ref": f"msg:{a['id']}"})
            if str(one["text"] or "").strip():
                reqs.append(one)
        try:
            if x.get("item") in opened:
                it = ledger.load(x["item"])
                if x.get("title") and it["log"][0]["what"] == BY_RULE:      # its name was only the dispatch's first line
                    ledger.update(it["id"], lambda r: r.update(title=ledger._clip(x["title"], 40)))
                ledger.add_said(x["item"], said, reqs, x.get("void") or ())
                for j in jobs:
                    ledger.add_job(x["item"], j)
            else:
                ledger.new(x.get("title") or said[0]["words"], said, reqs or [said[0]["words"]], jobs,
                           due=x.get("due") if ledger.ts_of(x.get("due")) else None)
        except (ledger.LedgerError, IndexError):
            continue
        done |= {s["msg"] for s in said} | set(jobs)
    return done


def by_rule(job, mine):
    """A chain nobody sorted: its own matter, requirements from the supervisor's checklist (or its first line)."""
    crit = [c for c in (job.get("supervise") or {}).get("criteria") or [] if c][:7]
    head = next((l.strip() for l in (job.get("prompt") or "").splitlines() if l.strip()), job["id"])
    near = [r for r in mine if quoted(job, [{"at": r["ts"], "words": r["text"]}])]      # only words this job was given
    ledger.new(head, [ledger.said_row(r["id"], r["ts"], r["text"]) for r in near], crit or [head], [job["id"]],
               created=job["created"], why=BY_RULE)

