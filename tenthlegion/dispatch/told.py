# SPDX-License-Identifier: MIT
"""What the user is told about finished work, written once where it ends (M0191, 2026-12-22).

A job's report is written for whoever checks the work; what he needs of it is two things: what he now has, and a step
only he can do. The chat used to dig sentences out of the report, so receipts, checkpoints and module names came along,
and a report with nothing for him in it was still a push. One small tool-less call (supervise._ask) reads the report
when the job ends and fills {result, changed, ask}; the job keeps it as `told` and core/outlet.py says it. It is a call of its
own, never fields of the verdict: a longer verdict call passed work it had sent back before (supervise.still_going).

An answer is used only when it stands on the report: every number of two digits or more is in it, and nothing in it is
what outlet.faults refuses; one more try names what was wrong, then {}: the service tries again late, and
without a conclusion the report itself is never quoted (outlet.report).
"""
from __future__ import annotations

import re
import threading
import time

from core import i18n, outlet
from core.config import log

SCHEMA = {"type": "object", "properties": {"result": {"type": "string"}, "changed": {"type": "boolean"},
                                              "ask": {"type": "string"}}, "required": ["result", "changed", "ask"]}
PHRASES = {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "phrase": {"type": "string"}}, "required": ["id", "phrase"]}}}, "required": ["rows"]}
TIMEOUT_S = 60
RESULT_MAX, PHRASE_MAX = 260, 40


def wrong(out, source: str) -> str:
    """Why OUT cannot be said to him, or '': SOURCE is the text it was written from."""
    if not isinstance(out, dict) or not all(isinstance(out.get(k), str) for k in ("result", "ask")):
        return "no answer"
    said = f"{out['result']}\n{out['ask']}"
    if outlet.faults(said):
        return "it still holds: " + ", ".join(outlet.faults(said))
    if len(out["result"]) > RESULT_MAX or "\n" in out["result"].strip():
        return "result is longer than a few sentences"
    made_up = [n for n in re.findall(r"\d{2,}", said) if n not in source]
    return f"numbers that are not in the report: {', '.join(made_up)}" if made_up else ""


def conclude(ask, request: str) -> dict:
    """{result, ask} for REQUEST through ASK(system, request, schema), {} when two tries give nothing usable."""
    note, bad = "", ""
    for _ in range(2):
        try:
            out = ask(i18n.t("prompts.told.system"), request + note, SCHEMA)
        except Exception as e:              # noqa: BLE001 (the report itself still goes out)
            bad = type(e).__name__          # a connection that dropped is back a minute later more often than not
            continue
        bad = wrong(out, request)
        if not bad:
            return {"result": out["result"].strip(), "ask": out["ask"].strip(), "changed": bool(out.get("changed", True))}
        if bad == "no answer":
            return {}
        note = "\n\n" + i18n.t("prompts.told.again", why=bad)
    log.warning("told: no usable conclusion: %s", bad)
    return {}


def write(job: dict, text: str, claude: str) -> dict:
    """{result, ask} for JOB that ends with report TEXT; {} when it could not be written (outlet.report then says only his step and the files)."""
    import supervise
    files = ", ".join(str(p).rsplit("/", 1)[-1] for p in job.get("reports") or []) or "-"
    asked = "\n".join([(job.get("prompt") or "")[:2500]] + [str(f.get("text") or "")[:400] for f in (job.get("followups") or [])[-3:]])
    request = i18n.t("prompts.told.request", asked=asked, report=(text or "")[:7000], files=files,
                     who=i18n.t("prompts.told.who_own" if outlet.own_step(job) else "prompts.told.who_him"))
    return conclude(lambda s, r, schema: supervise._ask(claude, s, r, schema, timeout=TIMEOUT_S, source="told"), request)


_late = {}          # job id -> [the thread of its last try, how many tries, when the next one may start]
AGAIN_S = (120, 600)        # waits before the second and third try of a job that has nothing else to give him


def late(job: dict, keep, claude: str, now=time.monotonic) -> bool:
    """Is the report of finished JOB held for its conclusion? One that ended without any (its process is older than this
 code, or the call failed) is written here, each try on a thread of its own. KEEP(id, told=...). One try when his
 step or a file waits to go out, three when it would be kept off his chat without a conclusion."""
    text = (job.get("result") or "").strip()
    if job.get("status") != "done" or not text or not outlet.unwritten(job):
        return False
    row = _late.get(job["id"])
    if row and row[0].is_alive():
        return True
    tries = row[1] if row else 0
    if tries > (0 if outlet.carries(job, "\n" + text) else len(AGAIN_S)):
        return False
    if row and now() < row[2]:
        return True

    def run():
        try:
            out = write(job, text, claude)
            if out:
                keep(job["id"], told=out)
        except Exception:               # noqa: BLE001 (tried again, then said without a conclusion)
            log.exception("told: late conclusion of %s failed", job["id"])
    th = threading.Thread(target=run, name="told-late", daemon=True)
    _late[job["id"]] = [th, tries + 1, now() + (AGAIN_S[tries] if tries < len(AGAIN_S) else 0)]
    th.start()
    return True


def on_post(mark: str, at: float, jobs, read) -> str:
    """Who tells him of a change at AT to the post MARK (a link or its number): "live" a job on it still at work, "said" a
 report since then that told him, "" nobody (and 04:18: one change told by the gate and by the job)."""
    import dispatch
    seen = ""
    for row in jobs:
        if row["status"] not in dispatch.LIVE and row["mtime"] < at:
            continue
        try:
            job = read(row["id"])
        except Exception:                   # noqa: BLE001 (a record being written: the next round reads it)
            continue
        if mark in "\n".join([job.get("prompt") or ""] + [str(f.get("text") or "") for f in job.get("followups") or []]):
            if job["status"] in dispatch.LIVE or job["status"] == "done" and not job.get("notified"):
                return "live"
            if job["status"] == "done" and (job.get("told") or {}).get("result"):
                seen = "said"
    return seen


def matter(ask, it: dict, met: list) -> str:
    """One sentence for a matter that is finished, from his words and what was verified; '' when it could not be written."""
    said = "\n".join("- " + s["words"][:300] for s in it["said"][-6:])
    shown = "\n".join(f"- {r['text'][:120]} -> {str((r.get('proof') or {}).get('result') or '')[:160]}" for r in met[-40:])
    return conclude(ask, i18n.t("prompts.told.matter", title=it["title"], said=said, met=shown)).get("result", "") if ask else ""


def phrases(ask, rows: list) -> dict:
    """{id: a few plain words} for the morning ledger's ROWS [(id, title, where it stands)]; a row that failed is left out."""
    if not rows or not ask:
        return {}
    try:
        out = ask(i18n.t("prompts.told.phrases"), "\n".join(f"{i} | {t} | {w[:400]}" for i, t, w in rows), PHRASES)
        got = {str(x["id"]): str(x["phrase"]).strip(" \u3002.") for x in out["rows"]}
    except Exception as e:                  # noqa: BLE001 (the brief goes out without the side note)
        log.warning("told: no phrases (%s)", type(e).__name__)
        return {}
    return {i: got[i] for i, _, w in rows if got.get(i) and len(got[i]) <= PHRASE_MAX and not outlet.faults(got[i])}
