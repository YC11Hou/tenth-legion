# SPDX-License-Identifier: MIT
"""Put every message of his and every job he caused into the matter it belongs to.

run looks at his chat messages and the dispatched chains newer than the marks in meta.json. Once he has been quiet
for QUIET_S and AI Legion has answered, one small model call sorts them all: a new matter (his words cut to the part on
it, his concrete requirements), a supplement to an open one, or nothing to keep. Without an answer from the model
(three failures or the day's allowance used) each new chain becomes its own matter from its acceptance checklist and
the messages are listed as `loose`, so nothing disappears silently.
"""
from __future__ import annotations

import re

from core import i18n

from . import ledger, promises, view

QUIET_S, MAX_WAIT_S = 180, 900
LOOSE_KEEP, BATCH = 400, 30
RETRY_S, TRIES = 1800, 4        # messages left unplaced are sorted again after this long, this many times in all
DOWN_S, RECALL_S = 600, 3 * 86400        # the model answers nothing: tried again after this, not counted; how far back a lost matter is looked for
BY_PLAN = re.compile(r"^overseer (M\d+)\b")     # planner.carry_out's reason on the job it started, read by dispatch/lineup.py too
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
    "void": {"type": "array", "items": INT}, "jobs": {"type": "array", "items": STR}, "due": STR, "inner": {"type": "boolean"},
    "ask": {"type": "boolean"}, "again": {"type": "array", "items": INT}},
    "required": ["item", "title", "said", "reqs", "jobs"]}},
    "ignored": {"type": "array", "items": STR}}, "required": ["matters", "ignored"]}

ANSWERS = {"type": "object", "properties": {"reqs": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "kind": {"type": "string", "enum": ["answer", "no_send", "work"]}, "answered": {"type": "boolean"},
    "asked": {"type": "string"}, "reply": {"type": "string"}, "shown": {"type": "string"}},
    "required": ["n", "kind", "answered", "asked", "reply", "shown"]}}}, "required": ["reqs"]}


def messages(since) -> list:
    """Chat rows (his and AI Legion's) later than SINCE, oldest first, from the mirror log; the conversation logs fill in
 when the mirror no longer reaches back that far."""
    web = ledger.state_dir() / "web"
    rows = ledger._lines(web / "chat.jsonl")
    if not rows or str(rows[0].get("ts") or "") > since:
        for f in (web / "conv").glob("*.jsonl"):
            rows += ledger._lines(f)
    out = {r["id"]: r for r in rows if r.get("id") and r.get("role") in ("user", "tenthlegion")
           and str(r.get("ts") or "") > since and ((r.get("text") or "").strip() or r.get("atts"))}
    for k, r in out.items():                        # a message of pictures only is a message too 
        if not (r.get("text") or "").strip():
            out[k] = dict(r, text=i18n.t("server.overseer.only_files", names=", ".join(str(a.get("url") or a.get("name") or "?") for a in r["atts"])))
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


def quoted(job, rows, later=False) -> bool:
    """JOB was handed these words of his: its prompt or a supplement given within LINK_S after he said them quotes them.
 LATER: only what came after its first task counts."""
    first = [] if later and (job.get("decision") or {}).get("kind") != "follow" else [(job["created"], job.get("prompt"))]
    given = first + [(f.get("at"), f.get("text")) for f in job.get("followups") or []]
    for s in rows:
        w = ledger.norm(s["words"])
        near = [ledger.norm(t) for at, t in given if 0 <= ledger.ts_of(at) - ledger.ts_of(s["at"]) <= LINK_S] if len(w) >= QUOTE else []
        if any(w[i:i + QUOTE] in t for t in near for i in range(len(w) - QUOTE + 1)):
            return True
    return False


def planned(job) -> str:
    """The matter the planner started JOB for, "" when somebody else did."""
    m = BY_PLAN.match(str((job.get("decision") or {}).get("why") or ""))
    return m.group(1) if m else ""


def foreign(d, it, job) -> bool:
    """JOB, or a job its chain came from, was taken off matter IT or was planned for another one: words of his that it
 quotes are an example or a hint there (M0004 and M0064,)."""
    ids = view.roots(d, job)
    if ids & ledger.barred(it):
        return True
    for i in ids:
        try:
            if planned(d.read_job(i)) not in ("", it["id"]):
                return True
        except d.DispatchError:
            continue
    return False


def link(d, it, jobs):
    """Put the running job that was already handed this matter's words on the matter (a supplement to
 a running job looked like nobody's work and was dispatched again). Returns that job, None when there is none. Words
 its own jobs were given are theirs: another job that quotes them has them as an example (M0004,).
 A job another matter holds was started for that one: only a supplement in words that one lacks puts it here too
 (M0085,). One not sorted yet is returned, so nothing is started twice, but place decides where it
 belongs (M0053,)."""
    have, own = {j["id"] for j in jobs}, list(jobs)
    for root in it["jobs"]:
        try:
            own.append(d.read_job(root))
        except d.DispatchError:
            continue
    left = [s for s in it["said"] if not any(quoted(j, [s]) for j in own)]
    if not left:
        return None
    for j in d.live_jobs():
        if j["id"] in have or j.get("standing") or j.get("confine") or not quoted(j, left) or foreign(d, it, j):
            continue
        ids = view.roots(d, j)
        hold = [x for x in ledger.items() if x["id"] != it["id"] and ids & set(x["jobs"])]
        theirs = {s["msg"] for x in hold for s in x["said"] if s["msg"]}
        if hold and not quoted(j, [s for s in left if s["msg"] not in theirs], later=True):
            continue
        if hold or j["created"] <= (ledger.meta().get("jobs_seen") or "") or (j.get("decision") or {}).get("kind") == "follow":
            ledger.add_job(it["id"], j["id"])
        return j
    return None


def adopt(d, since):
    """A job the planner started for a matter belongs to it, also when the service went down before that was written."""
    known = {j for it in ledger.items() for j in it["jobs"]}
    for j in chains(d, since, known):
        if not planned(j):
            continue
        try:
            it = ledger.add_job(planned(j), j["id"])
        except ledger.LedgerError:
            continue
        if it.get("plans") and it["plans"][-1]["action"] == "dispatch" and not it["plans"][-1].get("job"):
            ledger.update(it["id"], lambda x, j=j: x["plans"][-1].update(job=j["id"]))


def recall(mid):
    """Both copies of matter MID are gone: the messages of its time that no matter holds are sorted again, so it is
 built anew from what he said."""
    row = next((r for r in (ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or [] if r["id"] == mid), {})
    start = row.get("created") or ledger.now_iso(ledger.ts_of(ledger.now_iso()) - RECALL_S)
    have = {s["msg"] for it in ledger.items() for s in it["said"]}
    rows = [r for r in messages(ledger.now_iso(ledger.ts_of(start) - 1)) if his(r) and r["id"] not in have
            and r["ts"] <= max(row.get("updated") or "9", start)]
    ledger.edit_meta(lambda m: m.update(loose=([x for x in m.get("loose") or [] if x["msg"] not in {r["id"] for r in rows}]
                                               + [{"msg": r["id"], "at": r["ts"], "n": 1, "next": 0} for r in rows])[-LOOSE_KEEP:]))


def run(d, ask, now, budget):
    m = ledger.meta()
    since = m.get("seen")
    if not since:                                   # first start: history is seeded on purpose (cli.py seed), not guessed
        ledger.edit_meta(lambda x: x.update(seen=ledger.now_iso(now), jobs_seen=ledger.now_iso(now)))
        return
    adopt(d, ledger.now_iso(ledger.ts_of(m.get("jobs_seen") or since) - 3600))
    again = {x["msg"]: x for x in m.get("loose") or [] if x.get("n", 1) < TRIES and x.get("next", 0) <= now}
    rows = [r for r in messages(min([since] + [ledger.now_iso(ledger.ts_of(x["at"]) - 1) for x in again.values()]))
            if not r["text"].startswith(NOISE)]
    mine = [r for r in rows if his(r) and (r["ts"] > since or r["id"] in again)][:BATCH]
    rows = [r for r in rows if not mine or r["ts"] >= mine[0]["ts"]]
    matters = ledger.items()
    known = {j for it in matters for j in it["jobs"]}
    new = chains(d, m.get("jobs_seen") or since, known)
    if not mine and not new:
        return
    last = max([ledger.ts_of(r["ts"]) for r in mine] + [ledger.ts_of(j["created"]) for j in new])
    first = min([ledger.ts_of(r["ts"]) for r in mine] + [ledger.ts_of(j["created"]) for j in new])
    answered = not mine or any(r["role"] == "tenthlegion" and r["ts"] > mine[-1]["ts"] for r in rows)
    if now - first < MAX_WAIT_S and (now - last < QUIET_S or not answered):
        return
    opened = [it for it in matters if not it.get("closed") or ledger.watched(it, now) or now - ledger.ts_of(it["closed"]["at"]) < 86400]
    if not budget(now, "intake"):                   # nothing is marked as seen: placed as soon as there is a call again
        return
    ans = None
    try:
        ans = ask(i18n.t("prompts.overseer.intake_system"), request(opened, rows, mine, new), SCHEMA)
    except Exception as e:                          # noqa: BLE001
        n = ledger.edit_meta(lambda x: x.update(intake_fail=x.get("intake_fail", 0) + 1, intake_error=type(e).__name__,
                                                intake_since=x.get("intake_since") or now) or x["intake_fail"])
        if n < 3:
            return
    m = ledger.meta()                               # nobody else got an answer either: the message is not to blame
    down = ans is None and (m.get("model") or {}).get("ok", 0) <= (m.get("intake_since") or now)
    # A cursor replay may be sorted as "new". Only suppress exact, fully covered source rows.
    covered = {(s["msg"], ledger.norm(s["words"])) for it in matters if it.get("closed") for s in it["said"]}
    replay = {r["id"] for r in mine if (r["id"], ledger.norm(r["text"])) in covered}
    placed = replay | place(ans or {"matters": [], "ignored": []}, [r for r in mine if r["id"] not in replay],
                            rows, new, {it["id"] for it in opened}, lambda x, said: fill(x, said, rows, ask, lambda kind: budget(now, kind)))
    for j in new:
        if j["id"] not in placed and j.get("origin"):
            by_rule(j, mine)
    gone = set((ans or {}).get("ignored") or []) | placed
    tries = {r["id"]: (again.get(r["id"]) or {"n": 0}).get("n", 1) + (not down) for r in mine}
    loose = [{"msg": r["id"], "at": r["ts"], "n": max(1, tries[r["id"]]), "next": now + (DOWN_S if down else RETRY_S)} for r in mine if r["id"] not in gone]

    def mark(x):
        x["seen"] = max([since] + [r["ts"] for r in mine])
        x["jobs_seen"] = new[-1]["created"] if new else x.get("jobs_seen") or since
        x["loose"] = ([o for o in x.get("loose") or [] if o["msg"] not in tries] + loose)[-LOOSE_KEEP:]
        x["intake_fail"] = x["intake_since"] = 0
    ledger.edit_meta(mark)


def request(opened, rows, mine, new) -> str:
    items = "\n".join(f"{it['id']} {it['title']}" + (" (closed)" if it.get("closed") else "") + "\n" + "\n".join(
        f"   {r['n']}. {r['text']}" + (f" ({r['state']})" if r["state"] in ("met", "watch") else "") for r in it["reqs"] if not r.get("into")) for it in opened) or "(none)"
    keep = {r["id"] for r in mine}
    at = [i for i, r in enumerate(rows) if r["id"] in keep]
    near = {i + k for i in at for k in range(6)}        # each message with what was said right after it
    talk = "\n".join(f"[{r['id'] if r['id'] in keep else 'reply ' + r['id']}] {r['ts'][5:16]} "
                     + (("HIM: " + r["text"][:1500]) if r["role"] == "user" else "AI Legion: " + r["text"][:500]) for i, r in enumerate(rows) if i in near or len(rows) <= 80)
    jobs = "\n".join(f"{j['id']} [{j['project']}] {j['created'][5:16]}{'' if j.get('origin') else ' (timed)'}{reason(j)} {' '.join((j.get('prompt') or '').split())[:400]}"
                     for j in new) or "(none)"
    return i18n.t("prompts.overseer.intake_request", items=items, talk=talk, jobs=jobs)


def reason(job) -> str:
    """Why JOB was started apart from the running ones, as whoever dispatched it put it."""
    why = " ".join(str((job.get("decision") or {}).get("why") or "").split())
    return f" (started apart because: {why[:120]})" if why else ""


def fits(job, it, said, on) -> bool:
    """Whether code lets the model's sorting put JOB on matter IT (None = a new one) with the rows SAID: not when it was
 taken off there or planned for another matter, and not on a second one by words of a message the first has as well."""
    if it and job["id"] in ledger.barred(it) or planned(job) not in ("", it["id"] if it else ""):
        return False
    rows = (it["said"] if it else []) + said
    return not on or quoted(job, [s for s in rows if s["msg"] not in on]) or not quoted(job, rows)


DATE_QUESTION = re.compile(i18n.heard("patterns.overseer.date_question"), re.I)
DATE_RESULT = re.compile(i18n.heard("patterns.overseer.date_result"), re.I)
ACK_ONLY = re.compile(i18n.heard("patterns.overseer.ack_only"), re.I)
ARTIFACT = re.compile(i18n.heard("patterns.overseer.artifact"), re.I)
QUESTION = re.compile(i18n.heard("patterns.overseer.question"), re.I)
TELL = re.compile(i18n.heard("patterns.overseer.tell"), re.I)
ORDER = re.compile(i18n.heard("patterns.overseer.order"), re.I)
TALK_ROWS = 40                  # as many lines of the talk as keeper.py reads for the same judgement
SHORT = 80                      # a reply no longer than this that names a time is the promise of an answer


def empty_check(probe):
    """A structured response can fill every optional field with an empty string."""
    return isinstance(probe, dict) and probe.get("kind") == "check" and not any(
        str(v or "").strip() for k, v in probe.items() if k != "kind")


def chat_requirement(req):
    probe = req.get("probe")
    return not probe or (empty_check(probe) and bool(QUESTION.search(req.get("text") or "")))


def supports_answer(source, reply, words, requirement):
    """Validate the judge's proposed pair against the actual chat, never the ledger opening time."""
    if not source or not reply or not his(source) or reply["role"] != "tenthlegion":
        return False
    if source.get("conv") != reply.get("conv") or source["ts"] >= reply["ts"]:
        return False
    if not ledger.norm(words) or ledger.norm(words) not in ledger.norm(source["text"]):
        return False
    if ARTIFACT.search(requirement or "") or ARTIFACT.search(words):
        return False  # actual files are verified by the delivery path
    answer = reply["text"].strip()
    if len(ledger.norm(answer)) < 4 or ACK_ONLY.fullmatch(answer):
        return False
    if DATE_QUESTION.search(requirement or "") and not DATE_RESULT.search(answer.split("](", 1)[0]):
        return False
    titles = re.findall(r"\u300a([^\u300b]+)\u300b", requirement or "")
    return not titles or all(ledger.norm(t) in ledger.norm(answer) for t in titles)


def chat_reply(said, rows):
    """The reply of AI Legion that answered the question SAID in the same conversation, an honest "cannot be told" included;
 None while the last thing said is his, or only "I will look" or a time was said."""
    ids = {s["msg"] for s in said if s.get("msg")}
    asked = [r for r in rows if r["id"] in ids and his(r)]
    if not asked or len(asked) < len(ids):
        return None
    last = max(asked, key=lambda r: r["ts"])
    for r in rows:
        if r["role"] == "tenthlegion" and r["ts"] > last["ts"] and r.get("conv") == last.get("conv") and not r.get("job") \
                and not r["text"].startswith(NOISE) and len(ledger.norm(r["text"])) >= 4 and not ACK_ONLY.fullmatch(r["text"].strip()) \
                and not promises.only_time(r["id"], r["text"]):
            return r
    return None


def last_reply(s, rows):
    """The last reply before his next message: what comes first may still be about the message before (12-29 21:25)."""
    said = next((r for r in rows if r["id"] == s.get("msg")), None)
    if not said:
        return None
    end = min((r["ts"] for r in rows if his(r) and r["ts"] > said["ts"] and r.get("conv") == said.get("conv")), default="9")
    got = [r for r in rows if said["ts"] < r["ts"] < end and chat_reply([s], [said, r])]
    return got[-1] if got else None


def only_asks(x, said) -> list:
    """The requirements of new matter X when each of them is a question or something to be told, else none."""
    reqs = [q for q in x.get("reqs") or [] if str(q.get("text") or "").strip()]
    if not said or not QUESTION.search("\n".join(s["words"] for s in said)) or any(ARTIFACT.search(s["words"]) or ORDER.search(s["words"]) for s in said) \
            or any(q.get("probe") or not (QUESTION.search(q["text"]) or TELL.search(q["text"])) for q in reqs):
        return []
    return reqs


def fill(x, said, rows, ask, budget) -> bool:
    """The sorter names the reply for most questions and forgets one (M0314, three of four): the judge that
 would cross it off a minute after the matter was opened is asked before. Code checks both quotes; True when one was found."""
    left = [q for q in only_asks(x, said) if not q.get("answered_by")]
    if not left or not chat_reply(said, rows) or not budget("read"):
        return False
    first = next(r for r in rows if r["id"] == said[0]["msg"])
    talk = [r for r in rows if r.get("conv") == first.get("conv") and r["ts"] >= first["ts"]][:TALK_ROWS]
    back = {r["id"]: r for r in talk if r["role"] == "tenthlegion"}
    at = lambda t: t[5:19].replace("T", " ")            # noqa: E731
    try:
        ans = ask(i18n.t("prompts.overseer.answers_system"), i18n.t(
            "prompts.overseer.answers_request", title=x.get("title") or "", said="\n".join(f"- {at(s['at'])} {s['words']}" for s in said),
            reqs="\n".join(f"{n}. {q['text']}" for n, q in enumerate(left, 1)),
            talk="\n\n".join(f"[{'reply ' + r['id'] if r['id'] in back else 'HIM'}] {at(r['ts'])}\n{r['text'][:2500]}" for r in talk)), ANSWERS)
    except Exception:                                   # noqa: BLE001 (nobody answers: the matter is opened, as before)
        return False
    for a in (ans or {}).get("reqs") or []:
        n, row, shown, asked = a.get("n"), back.get(a.get("reply")), ledger.norm(a.get("shown")), ledger.norm(a.get("asked"))
        if isinstance(n, int) and 0 < n <= len(left) and a.get("kind") == "answer" and a.get("answered") and row and len(shown) >= 4 and shown in ledger.norm(row["text"]) \
                and len(asked) >= 2 and any(asked in ledger.norm(s["words"]) and s["at"] < row["ts"] for s in said):
            left[n - 1]["answered_by"] = row["id"]
    return any(q.get("answered_by") for q in left)


def all_answered(x, said, text, replies) -> bool:
    """New matter X is only questions, and the sorter named for each the reply that answered it: over before it began. Not
 left to its "in passing" mark, which "look into why..." does not get (M0324,). A fault he names with a "why is
 it still there" asks for a repair, not for words (M0319): the requirement itself has to be a question, or something to be told."""
    last = {}
    for q in only_asks(x, said):
        a = replies.get(q.get("answered_by"))
        if not a or a.get("job") or promises.only_time(a["id"], a["text"]) \
                or len(a["text"]) < SHORT and promises.cue(a["text"]):       # "I look into it, you get it at 21:50"
            return False
        near = [s for s in said if supports_answer(text.get(s["msg"]), a, s["words"], q["text"])]
        if not near:
            return False
        last[a["id"]] = a["ts"]
    return bool(last) and max(last.values()) > max(s["at"] for s in said)      # nothing of his stands after the last answer


def settle_ask(it) -> bool:
    """Close question IT when the chat answered it: nothing is looked up, planned or given out after that (M0301)."""
    said = it.get("said") or []
    if it.get("closed") or not said or any(ARTIFACT.search(s["words"]) for s in said):
        return False
    rows = messages(ledger.now_iso(ledger.ts_of(min(s["at"] for s in said)) - 1))
    a = chat_reply(said, rows)
    if not a:
        return False

    def proof(want):
        """The reply to the words WANT comes from, not simply the last one (M0324: a price for "how do they run 400")."""
        s = max(reversed(said), key=lambda s: promises.like(want, s["words"]))
        b = last_reply(s, rows) or chat_reply([s], rows) or a
        return {"at": b["ts"], "how": "answered in chat", "result": ledger._clip(b["text"], 120), "ref": f"msg:{b['id']}",
                "asked": s["words"], "shown": ledger._clip(b["text"], 120), "by": "chat"}

    def go(x):
        for r in x["reqs"]:
            if r["state"] not in ledger.SETTLED:
                r.update(state="met", proof=proof(r["text"]))
    ledger.update(it["id"], go)
    ledger.close(it["id"], i18n.t("server.overseer.ask_over", msg=a["id"]))
    return True


def place(ans, mine, rows, new, opened, look=None) -> set:
    """Carry out the model's sorting as far as it is sound; returns the ids of messages and jobs placed. LOOK(x, said): fill."""
    text = {r["id"]: r for r in mine}
    replies = {r["id"]: r for r in rows if r["role"] == "tenthlegion"}
    fresh, done, on = {j["id"]: j for j in new}, set(), {}      # on: the messages of the matter a job was placed on already
    for x in ans.get("matters") or []:
        said = []
        for s in x.get("said") or []:
            r = text.get(s.get("msg"))
            if r:
                words = s.get("words") or ""
                said.append(ledger.said_row(r["id"], r["ts"], words if words and words in r["text"] else r["text"]))
        try:
            old = ledger.load(x["item"]) if x.get("item") in opened else None
        except ledger.LedgerError:
            continue
        jobs = [j for j in dict.fromkeys(x.get("jobs") or []) if j in fresh and fits(fresh[j], old, said, on.get(j))]
        if not said and not jobs:
            continue
        ask = bool(x.get("ask")) and not old and not jobs and not any(ARTIFACT.search(s["words"]) for s in said)
        # asked and answered in the chat: no matter, nothing to go on with
        if ask and chat_reply(said, rows) or not old and not jobs and (
                all_answered(x, said, text, replies) or look and look(x, said) and all_answered(x, said, text, replies)):
            done |= {s["msg"] for s in said}
            continue
        reqs, waits = [], []
        for q in x.get("reqs") or []:
            one = {"text": q.get("text"), "probe": q.get("probe")}
            if empty_check(one["probe"]) and chat_requirement(one):
                one["probe"] = None  # the independent answer check still has to verify the proposed reply
            a = replies.get(q.get("answered_by"))
            source = said[0] if len(said) == 1 else None
            if not source or not supports_answer(text.get(source["msg"]), a, source["words"], one["text"]):
                a = None
            named = promises.only_time(a["id"], a["text"]) if a and promises.asks_when(one["text"]) else []
            if named:                               # told when, not given it yet: open until the piece is in the chat
                waits.append((ledger._clip(one["text"], ledger.REQ_MAX), named, said[0]["words"] if said else ""))
            elif a and not q.get("probe") and not a.get("job"):
                one.update(state="met", proof={"at": a["ts"], "how": "answered in chat",
                                               "result": ledger._clip(a["text"], 120), "ref": f"msg:{a['id']}",
                                               "asked": source["words"], "shown": ledger._clip(a["text"], 120), "by": "chat"})
            if str(one["text"] or "").strip():
                reqs.append(one)
        try:
            if old:
                if x.get("title") and old["log"][0]["what"] == BY_RULE:     # its name was only the dispatch's first line
                    ledger.update(old["id"], lambda r: r.update(title=ledger._clip(x["title"], 40)))
                ledger.add_said(x["item"], said, reqs, x.get("void") or (), x.get("again") or ())
                for j in jobs:
                    ledger.add_job(x["item"], j)
                it = ledger.load(x["item"])
            else:
                it = ledger.new(x.get("title") or said[0]["words"], said, reqs or [said[0]["words"]], jobs,
                           due=x.get("due") if ledger.ts_of(x.get("due")) else None, inner=bool(x.get("inner")), ask=ask)
        except (ledger.LedgerError, IndexError):
            continue
        for want, ids, asked in waits:
            n = next((r["n"] for r in it["reqs"] if r["text"] == want), None)
            if n:
                promises.bind(it["id"], n, ids, asked)
        done |= {s["msg"] for s in said} | set(jobs)
        for j in jobs:
            on.setdefault(j, set()).update(s["msg"] for s in (old["said"] if old else []) + said)
    return done


def by_rule(job, mine):
    """A chain nobody sorted: its own matter, requirements from the supervisor's checklist (or its first line)."""
    crit = [c for c in (job.get("supervise") or {}).get("criteria") or [] if c][:7]
    head = next((l.strip() for l in (job.get("prompt") or "").splitlines() if l.strip()), job["id"])
    near = [r for r in mine if quoted(job, [{"at": r["ts"], "words": r["text"]}])]      # only words this job was given
    ledger.new(head, [ledger.said_row(r["id"], r["ts"], r["text"]) for r in near], crit or [head], [job["id"]],
               created=job["created"], why=BY_RULE)

