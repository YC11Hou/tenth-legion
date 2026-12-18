# SPDX-License-Identifier: MIT
"""One matter, one job: is this dispatch or supplement already in an agent's hands?

Two lanes or channels answer the same message of his seconds apart, each in its own wording (17 s;
47 s), so dispatch.submit and dispatch.follow ask here, under the record lock and from the job
records alone, before anything is written:

1. repeats(new, old): NEW says nothing OLD does not (the same text, or with words left out). A changed name or number, or
 an added word, is new content, so jobs made from one template never count.
2. same_words(new, old): both carry the same words of his (quoted, or a --said line) and, with those words taken out, ask
 for similar work. Sharing the words alone is not enough: one message often holds several tasks.
3. A supplement counts by his words only within RACE_SEC and when most of what it quotes was just handed in: a lane's later
 correction quotes them too. Two drafts are then never both delivered; the second caller decides.

Thresholds come from replaying every record of 2026-12-12 to 12-17. Text of our own prompt templates is never his words.
Python 3.9 compatible.
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from core import i18n

RECENT_SEC = 600            # a job or supplement handed in this recently is compared by his words
RACE_SEC = 45               # two channels answering one message: 4 to 24 s apart in the records
SAME_WORK = 0.14            # shared 3-grams of the rest of the text: duplicates 0.17 to 0.23, two tasks of one message up to 0.11
MOST = 0.5
WORDS = 8                   # weight of the shared words, about 8 Chinese characters or 20 Latin letters
MIN_TEXT = 12
QUOTE = re.compile("[\u300c\u201c]([^\u300c\u300d\u201c\u201d]{4,})[\u300d\u201d]")
_ours = [None, ""]          # [the language table it was built from, its prompt texts joined]


def norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def weight(words) -> float:
    return sum(sum(1 if ord(c) > 0x2e80 else 0.4 for c in w) for w in words)


def _said() -> str:
    return re.escape(i18n.t("prompts.outward.said_line", join="").strip()) + r"(.*)"


def ours() -> str:
    table = i18n.table(i18n.lang())
    if _ours[0] is not table:
        _ours[:] = [table, norm(" ".join(v for k, v in table.items() if k.startswith("prompts.") and isinstance(v, str)))]
    return _ours[1]


def words(text) -> set:
    """His words TEXT quotes, one entry per stretch (a quote with parts left out gives several)."""
    out = set()
    for q in QUOTE.findall(text or "") + re.findall(_said(), text or ""):
        out |= {norm(x) for x in re.split(r"…+|\.{3,}|\n", q)}
    return {w for w in out if weight([w]) >= WORDS}


def rest(text) -> str:
    rules = re.escape(i18n.t("prompts.dispatch.brief_rules", RULES="").strip()) + r".*"
    return re.sub("|".join((QUOTE.pattern, _said(), rules)), " ", text or "")


def alike(a, b, n=3) -> float:
    a, b = norm(a), norm(b)
    ga, gb = ({t[i:i + n] for i in range(len(t) - n + 1)} for t in (a, b))
    return len(ga & gb) / max(1, min(len(ga), len(gb)))


def repeats(new, old, digits=True) -> bool:
    """NEW holds nothing that OLD does not; DIGITS=False: apart from its numbers (\"attempt 2 of 2\")."""
    rules = i18n.t("prompts.dispatch.brief_rules", RULES=i18n.t("prompts.dispatch.rules"))      # every brief ends with it
    a, b = (t if digits else re.sub(r"\d", "", t) for t in (norm((x or "").replace(rules, "")) for x in (old, new)))
    if len(b) < MIN_TEXT:
        return False
    if b in a:
        return True
    left = iter(a)
    return alike(b, a, 6) >= 0.9 and all(c in left for c in b)


def same_words(new, old) -> bool:
    n_new, n_old = norm(new), norm(old)
    got = {w for w in words(new) if w in n_old} | {w for w in words(old) if w in n_new}
    got = {w for w in got if not any(w != v and w in v for v in got) and w not in ours()}
    return weight(got) >= WORDS and alike(rest(new), rest(old)) >= SAME_WORK


def echoes(new, old) -> bool:
    """A supplement NEW answers the words of his that OLD was handed in with."""
    mine, theirs = ({w for w in words(t) if w not in ours()} for t in (new, old))
    got = {w for w in mine if any(w in v or v in w for v in theirs)}
    return weight(got) >= max(WORDS, MOST * weight(mine)) and alike(rest(new), rest(old)) >= SAME_WORK


def ago(at, now) -> float:
    """Seconds from the record stamp AT to NOW; a missing or broken stamp is long ago."""
    try:
        tz = ZoneInfo("Asia/Singapore")
        return (datetime.fromisoformat(now).replace(tzinfo=tz) - datetime.fromisoformat(at).replace(tzinfo=tz)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def handed(job) -> list:
    """Everything JOB was handed, oldest first; its own prompt is item 0."""
    first = {"n": 0, "at": job.get("created"), "text": job.get("prompt") or "", "delivered": job.get("created"), "via": "prompt"}
    return [first] + list(job.get("followups") or [])


def job_for(text, jobs, now) -> tuple:
    """(the job of JOBS that already has the matter of TEXT, whether it is the same text), (None, False) when there is none."""
    jobs = sorted(jobs, key=lambda j: j["status"] == "done")          # one still at work is named before one just done
    jobs = [j for j in jobs if not (j.get("standing") or j.get("confine") or j["status"] in ("failed", "aborted"))]
    recent = [(j, f["text"]) for j in jobs for f in handed(j) if ago(f.get("at"), now) <= RECENT_SEC]
    for j, old in recent + [(j, j.get("prompt") or "") for j in jobs if j["status"] != "done"]:
        if repeats(text, old) and ((j, old) in recent or norm(text) == norm(old)):
            return j, True
    for j, old in recent:
        if same_words(text, old):
            return j, False
    return None, False


def item_for(text, job, now) -> tuple:
    """(what JOB was already handed that TEXT repeats, whether it is the same text), (None, False) when it is new."""
    for f in reversed(handed(job)):
        since = ago(f.get("at"), now)
        if since <= RECENT_SEC and repeats(text, f["text"]):
            return f, True
        if f["n"] and since <= RACE_SEC and echoes(text, f["text"]):
            return f, False
    return None, False


def stopped(text, job) -> bool:
    """TEXT only asks JOB again for the step it was on when it was stopped by hand (a held step
 came back 10 s after its job was stopped as done elsewhere). A lost, timed-out or restarted job is none of this."""
    return job["status"] == "aborted" and bool(job.get("abort_reason")) and not (job.get("liveness") or {}).get("lost") \
        and job["abort_reason"] != i18n.t("server.dispatch.restart_resume") and any(repeats(text, f["text"], digits=False) for f in handed(job))
