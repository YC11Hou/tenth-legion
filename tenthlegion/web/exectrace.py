# SPDX-License-Identifier: MIT
"""Execution traces: progress events folded into a step list, every step attributed to its actor.

An actor is who took the step: "AI Legion" (the chat agent), "AI Legion > subtask 2 . opus" (an Agent-tool subagent,
numbered per trace in start order) or "daily-review · agent 7" (a dispatched project agent; its own subagents
read "daily-review · agent 7 > subtask 1 · opus"). Used for AI Legion's live turn (server.py) and for dispatched
jobs (jobs.py). A file-editing step also carries its diff (core/diffs.py), a command its first output lines (pre),
a TodoWrite call its checklist (todos). Python 3.9 compatible.
"""
import sys
import time
from pathlib import Path

_TENTHLEGION = Path(__file__).resolve().parent.parent
if str(_TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(_TENTHLEGION))
from core.diffs import shrink  # noqa: E402 (stored size of file-change diffs)
from core import i18n  # noqa: E402

TRACE_KEEP, LIVE_KEEP, TEXT_KEEP, TEXT_LIVE = 150, 400, 600, 4000
TENTHLEGION = "AI Legion"


def new(actor=TENTHLEGION, started=None) -> dict:
    return {"started": time.time() if started is None else started, "steps": [], "n": 0, "subs": 0, "actor": actor}


def job_actor(project, seq) -> str:
    return i18n.t("server.exectrace.job_actor", project=project, seq=seq) if seq else f"{project} · agent"


def _find(steps, sid):
    return next((x for x in reversed(steps) if x["id"] == sid), None) if sid else None


def _agent_meta(turn, st, ev):
    """Number a subagent when it starts and name the actor its own calls are attributed to."""
    if "sub" not in st:
        turn["subs"] = turn.get("subs", 0) + 1
        st["sub"] = turn["subs"]
    st["model"] = ev.get("model") or st.get("model") or "opus"
    if ev.get("desc"):
        st["desc"] = str(ev["desc"])[:120]
    if ev.get("task"):
        st["task"] = str(ev["task"])[:400]
    st["as"] = i18n.t("server.exectrace.sub_actor", v0=st.get('by') or turn.get('actor') or TENTHLEGION, sub=st['sub'], model=st['model'])


def fold(turn, ev, now=None):
    """Apply one Channel.progress event to the trace; returns the step it created or changed. `now` (seconds since
 turn start) defaults to the wall clock; replaying an old log passes 0 so no durations are invented."""
    steps, kind = turn["steps"], ev.get("type")
    now = round(time.time() - turn["started"], 1) if now is None else now
    st = _find(steps, ev.get("id"))
    if kind == "tool_done":
        if st:
            st.update(state="err" if ev.get("error") else "done", dur=round(max(0, now - st["t"]), 1), out=str(ev.get("out") or "")[:160])
            if ev.get("jobs"):
                st["jobs"] = list(ev["jobs"])[:5]
            if ev.get("diff"):
                st["diff"] = ev["diff"]
            if ev.get("pre"):
                st["pre"] = str(ev["pre"])[:900]
        return st
    if kind == "tool_bg":
        if st:
            st.update(bg=True, out="Running in background")
        return st
    if kind == "delta":
        if st and st["state"] == "run":
            st["text"] = (st.get("text", "") + ev["text"])[-TEXT_LIVE:]
            return st
        return None
    if kind == "step_close" and st:
        st.update(state="done", text=ev.get("text", "")[:TEXT_LIVE], dur=round(max(0, now - st["t"]), 1))
        return st
    if kind == "tool" and st:
        st.update(label=ev.get("label") or st["label"], arg=ev.get("arg") or st.get("arg", ""))
        if ev.get("todos"):
            st["todos"] = ev["todos"]
        if ev.get("dispatch"):
            st["dispatch"] = True
        if st["kind"] == "agent":
            _agent_meta(turn, st, ev)
        return st
    if kind not in ("tool", "step", "step_open", "step_close") or len(steps) >= LIVE_KEEP:
        return None
    parent = _find(steps, ev.get("parent"))
    st = {"id": ev.get("id") or f"s{len(steps)}", "parent": ev.get("parent"), "t": now,
          "by": (parent.get("as") or parent.get("by")) if parent else turn.get("actor") or TENTHLEGION}
    if kind == "tool":
        turn["n"] += 1
        st.update(kind="agent" if ev.get("agent") else "tool", state="run", label=ev.get("label") or ev.get("name") or i18n.t("server.exectrace.tool"),
                  arg=ev.get("arg") or "")
        if ev.get("todos"):
            st["todos"] = ev["todos"]
        if ev.get("dispatch"):
            st["dispatch"] = True
        if ev.get("agent"):
            _agent_meta(turn, st, ev)
    else:
        st.update(kind="think" if ev.get("kind") == "thinking" else "text", state="run" if kind == "step_open" else "done",
                  text=ev.get("text", "")[:TEXT_LIVE])
    steps.append(st)
    return st


def running_agents(turn) -> list:
    """Ids of background subagents still running when the turn ended: their steps keep arriving afterwards."""
    return [x["id"] for x in turn["steps"] if x.get("kind") == "agent" and x.get("bg") and x.get("state") == "run"]


def owned_by(turn, roots) -> set:
    """Ids of the given steps and every step nested under them (a subagent's calls, its own subagents)."""
    ids, grew = set(roots), True
    while grew:
        more = {x["id"] for x in turn["steps"] if x.get("parent") in ids} - ids
        ids |= more
        grew = bool(more)
    return ids


def mark_unthought(turn):
    """A turn whose model produced no thinking at top level says so in its first step, instead of showing no trace."""
    if any(x.get("kind") == "think" and not x.get("parent") for x in turn["steps"]):
        return
    turn["steps"].insert(0, {"id": "nothink", "kind": "think", "state": "done", "none": True, "parent": None,
                             "t": 0, "by": turn.get("actor") or TENTHLEGION, "text": ""})


def trim(turn, room=100):
    """Keep a long-running trace under LIVE_KEEP by dropping a block after its first 20 steps."""
    steps = turn["steps"]
    if len(steps) < LIVE_KEEP:
        return
    turn["omitted"] = turn.get("omitted", 0) + room
    turn["steps"] = steps[:20] + steps[20 + room:]


def compact(t, secs=None) -> dict:
    """The stored form: at most TRACE_KEEP steps (first 20 + the tail), TEXT_KEEP characters of text per step."""
    steps = [dict(x, text=x["text"][:TEXT_KEEP]) if "text" in x else dict(x) for x in t["steps"]]
    for x in steps:
        if x.get("arg"):
            x["arg"] = x["arg"][:140]
    cut = len(steps) - TRACE_KEEP + (1 if t.get("omitted") else 0)
    gone = max(0, cut) + t.get("omitted", 0)
    if gone:
        steps = steps[:20] + [{"id": "omitted", "kind": "text", "state": "done", "parent": None, "t": 0, "by": t.get("actor") or TENTHLEGION,
                               "text": i18n.t("server.exectrace.omitted", gone=gone)}] + steps[20 + max(0, cut):]
    return {"secs": round(time.time() - t["started"]) if secs is None else round(secs), "n": t["n"],
            "actor": t.get("actor") or TENTHLEGION, "steps": shrink(steps)}
