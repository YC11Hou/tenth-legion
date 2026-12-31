#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exam time.

One answer to "is he in a written test / an interview now", for every process: active. While it is on
 1. nothing is pushed to his phone: link/notify.py, the Discord heartbeat channel and core/starve.py put what they would
 have pushed into one store on disk (hold), and link/notify.py sends it as ONE notification once it is over;
 2. no job of AI Legion's own starts (initiative.py, overseer/keeper.py engaged). His own messages are still answered.
 3. no dispatched job starts or goes on again but one he names meanwhile (governor.py 18), and no agent logs in to or
 switches to another macOS user (sessionguard.py): in his interview, both happened. They ask silence.
It starts
 1. on his words, at ChatWorker.put, so also in the middle of a running turn (patterns.exam.start);
 2. when AI Legion closes the front gate for a test (`dispatch.py front quiet --why`), or by `examtime.py start`;
 3. when a Timeline row of his that is a test / an interview, not the preparing of one, is running;
 4. by itself (examsigns.py, 2026-12-25), from 5 min before a planned one (a reminder, a planned Timeline row), or once a
 meeting app has held the microphone half a minute, or the screen recorder is writing. It ends 2 min after the call and
 the recording are gone (not within 20 min of a planned start), or with none ever seen at the planned end; one he ended by
 his words does not start again from the same call, recording or plan.
It ends on his words, on `front open`, when that row closes, or MAX_H after the start: words he forgets to say never keep
the phone silent. A row still open after the end does not start it again. Kept in state/exam.json, so a restart changes
nothing; read by active alone, written by note / start / end / watch, the service's own thread.

 python3 tenthlegion/core/examtime.py status | start [--why W] [--hours H] | end
 python3 tenthlegion/core/examtime.py keep TEXT for a script outside the repo that pushes to his phone by itself:
 exit 0 = on, TEXT waits for the merged one; exit 3 = off, send it yourself
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
for p in (TENTHLEGION, TENTHLEGION / "dispatch"):
    if str(p) not in sys.path:
        sys.path.append(str(p))
from core import home, i18n, localtz  # noqa: E402

MAX_H, HARD_H = 3.0, 6.0      # silent at most this long after a start; the most `start --hours` may ask for
MAX_CHARS = 120               # a longer message is talk or a pasted text, not a start or an end
WATCH_S = 15
EARLY_S, LATE_S, LEAST_S = 300, 1800, 1200      # a plan starts it from 5 min before to 30 min after its time, and holds it 20 min past that
GONE_S, HELD_S = 120, 28                        # a call or recording not seen this long is over; a call must last to count
TALK_S, TALK_GAP_S = 90, 25                     # a talk in WeChat or a browser: longer than any voice message (60 s), unbroken until it counts
AUTO = ("call", "talk", "recording", "plan")
_LOCK = threading.Lock()


def _file(name) -> Path:
    return home.state(name)


def _read(name) -> dict:
    try:
        d = json.loads(_file(name).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextmanager
def _edit(name):
    f = _file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(f.with_suffix(".lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        d = _read(name)
        before = json.dumps(d, ensure_ascii=False)
        yield d
        text = json.dumps(d, ensure_ascii=False, indent=1)
        if json.dumps(d, ensure_ascii=False) != before:
            tmp = f.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, f)


# ---------------------------------------------------------------- 1. is it on

def _on(d, now) -> bool:
    return bool(d.get("start")) and not d.get("ended") and d["start"] - 60 <= now < d.get("until", 0)


def active(now=None) -> dict:
    """The running exam {start, until, why, by}, else {}. One small file read."""
    d = _read("exam.json")
    return d if _on(d, time.time() if now is None else now) else {}


def silence(now=None) -> dict:
    """active, or the front gate closed for a test / an interview that watch has not taken over yet (its next look, or no
 service running). What may touch his Mac asks this one: governor.py (no job starts), sessionguard.py (no other login)."""
    now, d = time.time() if now is None else now, _read("exam.json")
    if _on(d, now):
        return d
    import frontgate
    q = frontgate.read().get("quiet") or {}
    since = q.get("since_ts") or 0
    until = min(q.get("until_ts") or 0, since + 3600 * MAX_H)
    if since > (d.get("ended") or 0) and now < until and is_exam(q.get("why")):
        return {"start": since, "until": until, "why": str(q["why"])[:80], "by": "front quiet"}
    return {}


def _begin(d, now, why, by, hours=MAX_H, until=None):
    top = now + 3600 * min(max(hours, 0), HARD_H)
    d.update(start=now, until=min(top, until or top), why=str(why)[:80], by=by, ended=None, row=False)


def _stop(d, now, by):
    d.update(ended=now, ended_by=by, past=d.get("rows") or [])


def start(why="", by="AI Legion", hours=MAX_H, now=None):
    with _edit("exam.json") as d:
        _begin(d, time.time() if now is None else now, why, by, hours)


def end(by="AI Legion", now=None):
    now = time.time() if now is None else now
    with _edit("exam.json") as d:
        if _on(d, now):
            _stop(d, now, by)


# ---------------------------------------------------------------- 2. his words

def heard(text) -> str:
    """'start' / 'end' when TEXT says a test begins now / is over, else ''. No file is read."""
    text = str(text or "").strip()
    if not text or len(text) > MAX_CHARS:
        return ""
    got = ""
    for part in re.split(i18n.heard("patterns.exam.split"), text):
        both = f"{part.strip()}\n{re.sub(i18n.heard('patterns.exam.space'), '', part)}"      # as written, and without spaces
        for kind in ("end", "start"):
            if re.search(i18n.heard(f"patterns.exam.{kind}"), both, re.I | re.M) \
                    and not re.search(i18n.heard(f"patterns.exam.not_{kind}"), both, re.I | re.M):
                got = kind
                break
    return got


def stand_by(stop_after=None, sleep=time.sleep, each=None):
    """For a loop of the service that starts work by itself: comes back once no test or interview is on. Its next round takes
 up what waited. STOP_AFTER: the loop's own, a test's single round never waits. EACH(exam): the one thing that loop may
 not leave until the end (promises.py: a time he was told passes meanwhile); it starts no work."""
    while stop_after is None:
        exam = silence()
        if not exam:
            return
        if each:
            each(exam)
        sleep(WATCH_S)


def note(text, at=None) -> str:
    """Record what he said (heard); an end counts only while one is on."""
    kind, now = heard(text), time.time() if at is None else at
    if kind == "start":
        start(str(text).strip(), "words", now=now)
    elif kind == "end":
        end("words", now)
    return kind


def note_msg(msg):
    """ChatWorker.put: never waits on the disk (it may run on the web event loop); only words that count open a thread."""
    if msg.get("forced_duty") or not heard(msg.get("text")):
        return None
    t = threading.Thread(target=note, args=(msg["text"], msg.get("date")), name="exam-words", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- 3. the front gate and his Timeline rows

def is_exam(text) -> bool:
    import tripjob
    return tripjob.is_job(text) and not re.search(i18n.heard("patterns.exam.prep"), str(text), re.I)


def _unsaid(d, now, signs) -> tuple:
    """(live signs that count, the planned one now) from SIGNS (examsigns.look), with what was seen kept in D: SEEN {sign:
 [first, last]}, PLAN {key: last seen standing}, USED plans and SPENT signs, those of a silence that is over."""
    def counts(k):
        return k in seen and (k == "recording" or seen[k][1] - seen[k][0] >= (TALK_S if k == "talk" else HELD_S))
    seen = {k: v for k, v in (d.get("seen") or {}).items() if now - v[1] <= GONE_S}
    if "talk" in seen and not counts("talk") and now - seen["talk"][1] > TALK_GAP_S:
        del seen["talk"]
    for s in signs["live"]:
        if s == "heard":
            s = "call" if "call" in seen else "talk" if counts("talk") else s
        if s != "heard":
            seen[s] = [seen.get(s, [now])[0], now]
    if d.get("ended") and d.get("spent_at") != d["ended"]:
        d.update(spent=[] if d.get("ended_by") == "gone" else list(seen), spent_at=d["ended"])
    d["seen"], d["spent"] = seen, [s for s in d.get("spent") or [] if s in seen]
    plan = {k: t for k, t in (d.get("plan") or {}).items() if now - t < 86400}
    used, due = [t for t in d.get("used") or [] if now - t < 86400], None
    for s in signs["sessions"]:
        if s["at"] - 3600 <= now < s["at"] + LATE_S:
            if s["live"]:
                plan[s["key"]] = now
            # one he ticked off after its alarm rang is on; one gone before that was cancelled
            stands = s["live"] or plan.get(s["key"], 0) >= s["due"] - 60
            if stands and now >= s["at"] - EARLY_S and not any(abs(s["at"] - t) < 900 for t in used) and (not due or s["at"] < due["at"]):
                due = s
    d["plan"], d["used"] = plan, used
    return [s for s in ("recording", "call", "talk") if counts(s) and s not in d["spent"]], due


def _by_signs(d, now, live, due):
    if _on(d, now):
        if due and now >= due["at"]:
            d["used"].append(due["at"])                     # begun some other way: its end is not undone by the plan
        if d["by"] not in AUTO or d.get("row"):
            return
        if due:
            d.update(least=max(d.get("least") or 0, due["at"] + LEAST_S), until=max(d["until"], min(d["start"] + 3600 * MAX_H, _plan_end(due))))
        if live:
            d.update(met=True, until=max(d["until"], min(d["start"] + 3600 * MAX_H, now + 1800)))
        elif d.get("met") and now >= (d.get("least") or 0) and not set(d["seen"]) - set(d["spent"]):
            _stop(d, now, "gone")
    elif live or due:
        _begin(d, now, due["why"] if due else live[0], "plan" if due else live[0], until=_plan_end(due) if due and not live else None)
        d.update(met=bool(live), least=due["at"] + LEAST_S if due else 0)
        if due:
            d["used"].append(due["at"])


def _plan_end(s) -> float:
    return max(s["end"] + 1800 if s["end"] else 0, s["at"] + 5400)


def watch(gate=None, now=None, signs=None) -> dict:
    """One look at the front gate's file (GATE: its content), the running rows it caches and SIGNS (examsigns.look; none given: none)."""
    now = time.time() if now is None else now
    if gate is None:
        import frontgate
        frontgate.own_rows(now)         # read again at most once a minute, and only when a note was written
        gate = frontgate.read()
    tl, q, o = (gate.get(k) or {} for k in ("timeline", "quiet", "opened"))
    readable, rows = tl.get("mark") is not None, [r for r in tl.get("rows") or [] if is_exam(r)]
    opened = 0.0
    if o.get("at"):
        opened = datetime.fromisoformat(o["at"]).replace(tzinfo=localtz.STORE).timestamp()
    with _edit("exam.json") as d:
        if readable:
            d["rows"] = rows
        if d.get("start") and not d.get("ended") and now >= d.get("until", 0):
            _stop(d, d["until"], "limit")
        if _on(d, now):
            if opened > d["start"]:
                _stop(d, opened, "front open")
            elif rows:
                d["row"] = True
            elif d.get("row") and readable:
                _stop(d, now, "timeline")
        elif opened > (d.get("ended") or 0):
            _stop(d, opened, "front open")          # freed over a running row: that row does not count again
        if not _on(d, now):
            over = d.get("ended") or 0
            since = q.get("since_ts") or 0
            fresh = [r for r in rows if r not in (d.get("past") or [])]
            if readable:
                d["past"] = [r for r in d.get("past") or [] if r in rows]
            if since > over and q.get("until_ts", 0) > now and since + 3600 * MAX_H > now and is_exam(q.get("why")):
                _begin(d, since, q["why"], "front quiet", until=since + 3600 * MAX_H)
            elif fresh:
                _begin(d, now, fresh[0], "timeline")
                d["row"] = True
        if signs is not None:
            _by_signs(d, now, *_unsaid(d, now, signs))
        return dict(d)


def run_watch():
    from core import examsigns, examstill
    from core.config import log
    while True:
        try:
            watch(signs=examsigns.look())
            examstill.tick()
        except Exception:               # noqa: BLE001 (a bad read never ends the thread; the limit holds without it)
            log.exception("exam time: watch failed")
        time.sleep(WATCH_S)


# ---------------------------------------------------------------- 4. what waits for the end

def hold(items):
    """Keep notifications ({id, conv, text}) for the one message after the end; the same id is kept once. FULL: the text
 stands in no chat, so the merged one shows all of it."""
    with _edit("exam-held.json") as d:
        have = {i["id"] for i in d.setdefault("items", [])}
        for i in items:
            iid = str(i.get("id") or uuid.uuid4().hex[:12])
            if iid not in have:
                have.add(iid)
                d["items"].append({"id": iid, "conv": i.get("conv") or "home", "text": str(i.get("text") or ""),
                                   "at": i.get("at") or time.time(), **({"full": True} if i.get("full") else {})})


def held() -> list:
    return _read("exam-held.json").get("items") or []


def clear(ids):
    with _edit("exam-held.json") as d:
        d["items"] = [i for i in d.get("items") or [] if i["id"] not in set(ids)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Is he in a test or an interview: phone silent, nothing of AI Legion's own starts")
    ap.add_argument("cmd", nargs="?", default="status", choices=["status", "start", "end", "keep"])
    ap.add_argument("text", nargs="?", default="")
    ap.add_argument("--why", default="")
    ap.add_argument("--hours", type=float, default=MAX_H)
    a = ap.parse_args(argv)
    if a.cmd == "keep":
        if not active():
            return 3
        hold([{"text": a.text, "full": True}])
        print("kept for the end of the test / interview")
        return 0
    if a.cmd == "start":
        start(a.why, hours=a.hours)
    elif a.cmd == "end":
        end()
    clock = lambda t: datetime.fromtimestamp(t, localtz.zone()).strftime("%m-%d %H:%M")     # noqa: E731
    d, last = active(), _read("exam.json")
    print(f"on since {clock(d['start'])}, at most until {clock(d['until'])} ({d['by']}: {d['why']})" if d else
          "off" + (f", last ended {clock(last['ended'])} ({last.get('ended_by')})" if last.get("ended") else ""))
    print(f"waiting for the end: {len(held())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
