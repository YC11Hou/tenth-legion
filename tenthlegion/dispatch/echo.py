# SPDX-License-Identifier: MIT
"""Echo of a matter in hand: a message that answers work a project is doing goes back to that project.

Why: a vendor's support answered two open cases, but no message was handed back to the project that owned them, so nobody answered for days while a stale held step kept the matter looking "in hand".

1. Keys (keys): what in an incoming message can name a matter: a case / reference number (9-14 digits, or letters + a
 dash + digits), the sender's address, and the subject when it is a reply (Re: / its Chinese equivalent) or long enough to be specific.
2. Match (match): the dispatched jobs of the last WINDOW_DAYS whose request / result / follow-ups carry a key. Tenth Legion's
 own jobs (cwd = this workspace: code changes about a matter quote its numbers too) and confined Initiative jobs never
 count. A key that appears in more than one project's jobs says nothing and is dropped; exactly one project left ->
 that project's matter; none or several -> no match, and the message is handled exactly as before. A project with
 standing lines follow their own mail in their lines and are not handed anything here.
3. Hand over (hand_over): the message goes to the latest matched job by dispatch.follow (live: into its inbox; ended: its
 session continues as a new job), told where the original is, what it matched, the user's own words on the matter from
 those jobs, and the outward rule: a reply to the other side goes out only on an authorization already in this
 project's records (his words, the project's ledger), else the agent reports what it would send and to whom;
 no paused line is resumed. The chat gets one line naming the project, its number and the job.
4. Superseded held steps (pending.supersede, pending rule 22): open / stuck held steps of that project from the matched
 jobs, blocked on something and about the same matter (a key, or the sender's organisation, in the step), are dropped:
 the other side has answered, so the route they wait on is moot. Other held steps are untouched.
Python 3.9 compatible (imported by the Tenth Legion service through core/inboxwatch.py).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

import pending
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

WINDOW_DAYS = 45
CASE = re.compile(r"(?<![\w.+-])\d{9,14}(?![\w.])|(?<![\w-])[A-Z]{2,6}-\d{5,}(?![\w-])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NOREPLY = re.compile(r"no-?reply|do-?not-?reply|notification|mailer-daemon|postmaster", re.I)
REPLY = re.compile(i18n.pattern("patterns.echo.reply"), re.I)
FREEMAIL = {"gmail", "outlook", "hotmail", "live", "qq", "163", "126", "yahoo", "icloud", "me", "foxmail", "sina",
            "u", "edu", "com", "mail"}
SUBJECT_MIN, SUBJECT_REPLY_MIN = 24, 8
WORDS = 4                    # his quoted words handed on at most
LABEL = {"case": i18n.t("server.echo.case"), "address": i18n.t("server.echo.address"), "subject": i18n.t("server.echo.subject")}
_CACHE = {}                  # job file -> (mtime, record): the service re-reads only what changed


def keys(item) -> list:
    """(kind, value) of every key in ITEM that can name a matter: case numbers, sender address, a specific subject."""
    text = f"{item.get('subject') or ''}\n{item.get('text') or ''}"
    out = [("case", c) for c in dict.fromkeys(CASE.findall(text))]
    addr = (item.get("address") or "").strip().lower() or next(iter(EMAIL.findall(item.get("sender") or "")), "").lower()
    if addr and not NOREPLY.search(addr):
        out.append(("address", addr))
    subj = item.get("subject") or ""
    core = subj
    while REPLY.match(core):
        core = REPLY.sub("", core, count=1)
    core = " ".join(core.split())
    if len(core) >= (SUBJECT_REPLY_MIN if core != " ".join(subj.split()) else SUBJECT_MIN):
        out.append(("subject", core))
    return out


def org(item) -> str:
    """The sender's organisation word (example from support@example.com), '' for a personal mailbox."""
    addr = next(iter(EMAIL.findall(f"{item.get('address') or ''} {item.get('sender') or ''}")), "")
    parts = addr.lower().rsplit("@", 1)[-1].split(".") if addr else []
    word = parts[-2] if len(parts) >= 2 else ""
    return "" if word in FREEMAIL or len(word) < 3 else word


def job_text(job) -> str:
    return "\n".join([job.get("prompt") or "", job.get("result") or ""] +
                     [f.get("text") or "" for f in job.get("followups") or []])


def _created(job):
    try:
        return datetime.fromisoformat(str(job.get("created") or ""))
    except ValueError:
        return None


def _standing(name) -> bool:
    import registry
    try:
        return any(p["name"] == name and p.get("standing") for p in registry.projects())
    except Exception:
        return False


def recent_jobs(cut) -> list:
    """Job records created since CUT; the id carries the day (J20261208-...), so older files are never parsed."""
    import json
    import dispatch
    day, out = cut.strftime("%Y%m%d"), []
    for p in dispatch.STATE.glob("J*.json") if dispatch.STATE.exists() else []:
        if p.name[1:9] < day:
            continue
        try:
            mt = p.stat().st_mtime
            hit = _CACHE.get(str(p))
            if not hit or hit[0] != mt:
                hit = _CACHE[str(p)] = (mt, json.loads(p.read_text(encoding="utf-8")))
            out.append(hit[1])
        except (OSError, ValueError):
            continue
    return out


def match(item, jobs=None, now=None, workspace=None, standing=_standing) -> dict:
    """The one project whose recent dispatched work ITEM answers: {project, jobs (latest first), keys}, or None."""
    import dispatch
    ks = keys(item)
    if not ks:
        return None
    ws = Path(workspace or dispatch.WORKSPACE).resolve()
    cut = (now or datetime.now()) - timedelta(days=WINDOW_DAYS)
    hits = {}                    # key -> {project: [job,...]}
    for j in recent_jobs(cut) if jobs is None else jobs:
        at = _created(j)
        if at is None or at.replace(tzinfo=None) < cut or j.get("confine"):
            continue
        try:
            if Path(j.get("cwd") or "").resolve() == ws:
                continue
        except OSError:
            continue
        text = job_text(j)
        low = text.lower() if any(k != "case" for k, _ in ks) else text
        for kind, val in ks:
            if (val in text) if kind == "case" else (val.lower() in low):
                hits.setdefault((kind, val), {}).setdefault(j["project"], []).append(j)
    own = {k: next(iter(v.items())) for k, v in hits.items() if len(v) == 1}
    projects = {p for p, _ in own.values()}
    if len(projects) != 1:
        return None
    project = projects.pop()
    if standing(project):
        return None
    found = {j["id"]: j for _, js in own.values() for j in js}
    return {"project": project, "keys": sorted(own), "jobs": sorted(found.values(), key=lambda j: j["created"],
                                                                     reverse=True)}


def his_words(jobs) -> list:
    """the user's quoted words and authorization notes in the matched jobs' requests and follow-ups (newest first)."""
    out = []
    for j in jobs:
        for text in [j.get("prompt")] + [f.get("text") for f in j.get("followups") or []]:
            text = str(text or "")
            out += [" ".join(w.split()) for w in pending.QUOTE.findall(text)]
            out += [" ".join(s.split()) for s in re.findall(r"[^\u3002\uff1b;\n]*(?:" + i18n.pattern("patterns.echo.authorized") + r")[^\u3002\uff1b;\n]*", text)]
    return [w[:160] for w in dict.fromkeys(w for w in out if w)][:WORDS]


def where(item) -> str:
    if item.get("source") == "mail":
        return (i18n.t("prompts.echo.where_mail", rowid=item.get('rowid'), account=item.get('account') or ''))
    return i18n.t("prompts.echo.where_sms", v1=i18n.t("prompts.echo.sms") if item.get('source') == 'sms' else 'iMessage', sender=item.get('sender'))


def brief(item, m, dropped, at_text) -> str:
    keys_text = i18n.t("prompts.echo.join").join(f"{LABEL[k]} {v}" for k, v in m["keys"])
    words = his_words(m["jobs"])
    said = (i18n.t("prompts.echo.said_head") + i18n.t("prompts.echo.sep").join(i18n.t("prompts.echo.quote", w=w) for w in words)) if words else ""
    gone = (i18n.t("prompts.echo.gone_head") +
            i18n.t("prompts.echo.sep").join(i18n.t("prompts.echo.item", id=it['id'], step=it['step'][:60]) for it in dropped)) if dropped else ""
    return (i18n.t("prompts.echo.brief", sender=item.get('sender'), subject=item.get('subject') or '', at_text=at_text, where=where(item), keys_text=keys_text, join=', '.join((j['id'] for j in m['jobs'][:3])), join2=' '.join((item.get('text') or '').split())[:1200], said=said, gone=gone))


def hand_over(item, m=None, follow=None, state=None, at_text="") -> dict:
    """Hand ITEM to the project whose matter it answers (rule 3) and drop the held steps it supersedes (rule 4).
 Returns {project, job, seq, dropped, line} or None when it answers no single project's matter."""
    import dispatch
    m = m or match(item)
    if not m:
        return None
    words = [v for _, v in m["keys"]] + [w for w in [org(item)] if w]
    dropped = pending.supersede(state or dispatch.STATE, m["project"], [j["id"] for j in m["jobs"]], words,
                                by=item.get("key") or "", why=i18n.t("server.echo.replied", sender=item.get('sender'), subject=item.get('subject') or ''))
    r = (follow or dispatch.follow)(m["jobs"][0]["id"], brief(item, m, dropped, at_text))
    job = r.get("continued") or r.get("job") or {}
    keys_text = i18n.t("prompts.echo.join").join(f"{LABEL[k]} {v}" for k, v in m["keys"] if k != "subject") or i18n.t("server.echo.subject")
    line = (i18n.t("server.echo.handed", project=m['project'], keys_text=keys_text, seq=job.get('seq') or '?', id=job.get('id') or m['jobs'][0]['id']))
    if dropped:
        line += i18n.t("server.echo.voided") + i18n.t("prompts.echo.join").join(i18n.t("server.echo.item", id=it['id'], step=it['step'][:30]) for it in dropped) + i18n.t("server.echo.voided_tail")
    return {"project": m["project"], "job": job.get("id"), "seq": job.get("seq"), "dropped": [it["id"] for it in dropped],
            "line": line}
