# SPDX-License-Identifier: MIT
"""Remaining-time estimate of a running dispatched job, for the web task panel and the job sheet.

No model calls; two signals, both already on disk:

1. History, conditioned on time already spent: of this project's finished jobs (status done, started -> finished,
 the same span the page's elapsed clock measures), keep those that ran longer than this job has so far and take the
 median of how much longer they ran; quartiles give the range. Durations are heavy-tailed (seconds to hours), so a
 plain project average would be wrong both early and late; conditioning makes a job that has already run long expect
 to run longer. Fewer than MIN_PROJECT samples -> every project's jobs are used instead.
2. Checklist progress (supervise criteria, judged in the progress brief): f = (done + doing / 2) / items, and the
 pace so far gives elapsed * (1 - f) / f. Blended with (1) in log space, weight f: the further along, the more the
 pace counts. Every item done -> wrapping up (the supervisor verdict comes next).

estimate -> {"state": "est" | "wrap" | "over" | "none" | "paused" | "queued", "end", "lo", "hi" (epochs), "n", "basis", "key"}.
"over": it has outlived nearly every comparable job and nothing else says how far it is; "none": fewer than MIN_LEFT
comparable jobs, or a result past MAX_SECS; "paused" / "queued": its clock is not running, so no hours are given
(2026-12-15: agents frozen since 11:09 read about 99 hours left at 20:15).
end / lo / hi are absolute, so the page counts down between refreshes; key changes only when the estimate moves by a
minute, so it can sit in the panel's change key without pushing every tick. Python 3.9 compatible.
"""
from __future__ import annotations

import math
import statistics
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE
TTL = 600                 # seconds the finished-job durations are cached
MIN_PROJECT = 5           # finished jobs a project needs before its own history is used
MIN_LEFT = 3              # comparable jobs that must have run longer than this one for history to speak
MAX_SECS = 12 * 3600      # longer records (a worker left hanging) are not durations
_CACHE = {"at": 0.0, "by": {}, "all": []}
_LOCK = threading.Lock()


def _epoch(iso):
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp() if iso else None
    except (TypeError, ValueError):
        return None


def durations(recs=None, now=None) -> dict:
    """{"by": {project: sorted seconds}, "all": sorted seconds} of finished jobs; cached TTL seconds unless RECS is given."""
    now = now or time.time()
    if recs is None:
        with _LOCK:
            if now - _CACHE["at"] < TTL:
                return _CACHE
        import dispatch                            # late: tests point dispatch.STATE at a temp dir
        recs = dispatch.job_index()               # slim rows carry status, project, started, finished, paused_secs
        cache = True
    else:
        cache = False
    by = {}
    for r in recs:
        if r.get("status") != "done":
            continue
        s, f = _epoch(r.get("started")), _epoch(r.get("finished"))
        if s and f and 0 < f - s - (r.get("paused_secs") or 0.0) <= MAX_SECS:
            by.setdefault(r.get("project") or "", []).append(f - s - (r.get("paused_secs") or 0.0))
    out = {"at": now, "by": {k: sorted(v) for k, v in by.items()}, "all": sorted(x for v in by.values() for x in v)}
    if cache:
        with _LOCK:
            _CACHE.update(out)
    return out


def _quantile(xs, q):
    if len(xs) == 1:
        return xs[0]
    i = q * (len(xs) - 1)
    lo = int(i)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (i - lo)


def typical(project, hist=None) -> float:
    """Half of PROJECT's finished jobs took no longer than this (every project's while it has too few); 0 with no history."""
    hist = hist or durations()
    own = hist["by"].get(project, [])
    pool = own if len(own) >= MIN_PROJECT else hist["all"]
    return statistics.median(pool) if pool else 0.0


def used_secs(rec, now=None) -> float:
    """Seconds REC's agent has really run: since its start (0 before it), minus every finished pause and the one now."""
    now = now or time.time()
    started = _epoch(rec.get("started")) or now
    since = (rec.get("paused") or {}).get("since_ts")
    return max(0.0, (min(now, max(since, started)) if since else now) - started - (rec.get("paused_secs") or 0.0))


def estimate(rec, items=None, now=None, hist=None) -> dict:
    """Estimate for a live job record REC; ITEMS = its brief's checklist [{"state"}], HIST = durations (tests)."""
    now = now or time.time()
    if rec.get("status") == "queued" or not rec.get("started"):
        return _out("queued", now, None, None, None, 0, [])
    if rec.get("paused"):
        return _out("paused", now, None, None, None, 0, [])
    t = used_secs(rec, now)
    hist = hist or durations(now=now)
    own = hist["by"].get(rec.get("project") or "", [])
    pool, scope = (own, i18n.t("server.eta.scope_project")) if len(own) >= MIN_PROJECT else (hist["all"], i18n.t("server.eta.scope_all"))
    longer = [d - t for d in pool if d > t]
    basis = []
    rem = lo = hi = None
    if len(longer) >= MIN_LEFT:
        rem, lo, hi = statistics.median(longer), _quantile(longer, .25), _quantile(longer, .75)
        basis.append(i18n.t("server.eta.longer", scope=scope, len=len(pool), len2=len(longer)))
    items = [x for x in items or [] if isinstance(x, dict)]
    if items:
        f = sum(1 if x.get("state") == "done" else .5 if x.get("state") == "doing" else 0 for x in items) / len(items)
        done = sum(1 for x in items if x.get("state") == "done")
        basis.append(i18n.t("server.eta.checklist", done=done, len=len(items)))
        if done == len(items):
            return _out("wrap", now, None, None, None, len(pool), basis)
        if f > 0 and t >= 60:
            pace = t * (1 - f) / f
            if rem is None:
                rem, lo, hi = pace, pace * .6, pace * 1.6
            else:
                g = lambda a, b: math.exp(f * math.log(max(a, 1)) + (1 - f) * math.log(max(b, 1)))
                rem, lo, hi = g(pace, rem), g(pace * .6, lo), g(pace * 1.6, hi)
    if rem is None or rem > MAX_SECS:
        return _out("over" if rem is None and len(pool) >= MIN_LEFT else "none", now, None, None, None, len(pool), basis)
    return _out("est", now, rem, lo, hi, len(pool), basis)


def _out(state, now, rem, lo, hi, n, basis) -> dict:
    if state != "est":
        return {"state": state, "end": None, "lo": None, "hi": None, "n": n, "basis": i18n.t("server.eta.sep").join(basis), "key": state}
    end = now + rem
    return {"state": "est", "end": round(end), "lo": round(now + min(lo, rem)), "hi": round(now + min(max(hi, rem), MAX_SECS)), "n": n,
            "basis": i18n.t("server.eta.sep").join(basis), "key": f"est{round(end / 60)}"}


def backtest(recs, fractions=(.1, .25, .5, .75)) -> dict:
    """How the history signal would have done: each finished job, seen at FRACTIONS of its run, estimated from the jobs
 that finished before it started. Returns median |log error| (as a ratio) and how often the truth fell in [lo, hi]."""
    done = sorted((r for r in recs if r.get("status") == "done" and _epoch(r.get("started")) and _epoch(r.get("finished"))),
                  key=lambda r: r["started"])
    errs, hits, n = [], 0, 0
    for i, r in enumerate(done):
        s, f = _epoch(r["started"]), _epoch(r["finished"])
        if not 0 < f - s <= MAX_SECS:
            continue
        hist = durations([x for x in done[:i] if (_epoch(x.get("finished")) or 0) < s], now=s)
        for q in fractions:
            now = s + q * (f - s)
            e = estimate(r, now=now, hist=hist)
            if e["state"] != "est":
                continue
            truth, guess = f - now, e["end"] - now
            errs.append(abs(math.log(max(guess, 1) / max(truth, 1))))
            hits += e["lo"] - 1 <= f <= e["hi"] + 1
            n += 1
    return {"points": n, "median_ratio": round(math.exp(statistics.median(errs)), 2) if errs else None,
            "in_range": round(hits / n, 2) if n else None}


if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dispatch
    print(json.dumps(backtest(dispatch.all_jobs()), ensure_ascii=False))
