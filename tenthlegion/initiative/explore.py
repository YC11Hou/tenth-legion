# SPDX-License-Identifier: MIT
"""The explore front: every night one early, high-value direction, researched and built into a small prototype.

The brief: find what is early now, explore it and build something, sending no message and spending no money. Light-asset only (a person with little money and
one computer can take part early, strong network effects / first-mover edge, a very high ceiling); heavy-asset
directions (hardware, robots, labs, big compute) are out.

 due once per budget cycle (noon to noon), only in the modes where he is away (night / idle by day)
 machine the governor's judge says this Mac has room, and it is on AC power or the battery is high enough
 pick one model call with web search names tonight's direction from current evidence; code rejects a repeat of
 any earlier direction and a heavy-asset one, then asks once more
 launch a confined agent (home.py sandbox + outguard.py hook: no send, no payment, no chain transaction, no
 sign-up, no heavy install) writes a one-page report and a runnable prototype with its real output
 accept done only when explore.json, the report and prototype/RUN_OUTPUT.txt are there; the morning heartbeat
 report shows direction, one-line conclusion and prototype path until he acks it
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402 notices and agent orders in the interface language
from core.home import desk  # noqa: E402

HERE = Path(__file__).resolve()
PREFIX = "explore-"
PICK_TIMEOUT_S = 420
HEAVY = re.compile(i18n.pattern("patterns.initiative.explore.heavy"), re.I)
SEEDS = list(i18n.t("prompts.initiative.explore.seeds").split("\n"))

PICK_SYSTEM = i18n.t("prompts.initiative.explore.pick_system")

PICK_SCHEMA = {"type": "object", "required": ["direction", "topic", "why_early", "signals", "entry", "prototype"],
               "properties": {"direction": {"type": "string"}, "topic": {"type": "string"},
                              "why_early": {"type": "string"}, "entry": {"type": "string"}, "prototype": {"type": "string"},
                              "signals": {"type": "array", "items": {"type": "object", "required": ["claim", "url"],
                                                                     "properties": {"claim": {"type": "string"},
                                                                                    "url": {"type": "string"}}}}}}

ORDERS = i18n.t("prompts.initiative.explore.orders")


def history(tasks) -> list:
    """Directions already explored: everything started, except a run that ended leaving nothing behind."""
    return [{"direction": t.get("title") or "", "topic": t.get("topic") or "", "date": (t.get("started") or "")[:10],
             "status": t.get("status")}
            for t in tasks if t.get("kind") == "explore" and t.get("title")
            and (t.get("status") in ("done", "running") or t.get("files"))]


def _norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def _grams(text) -> set:
    s = _norm(text)
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def repeat_of(choice, past) -> str:
    """The earlier direction CHOICE repeats ('' if none): same topic slug, one name inside the other, or bigram
 overlap of half or more."""
    name, slug = choice.get("direction") or "", topic_of(choice)
    for p in past:
        old = p.get("direction") or ""
        if slug and slug == p.get("topic"):
            return old
        a, b = _norm(name), _norm(old)
        if a and b and (a in b or b in a):
            return old
        g, h = _grams(name), _grams(old)
        if len(g & h) / max(1, len(g | h)) >= 0.5:
            return old
    return ""


def heavy(choice) -> str:
    m = HEAVY.search(f"{choice.get('direction', '')} {choice.get('topic', '')}")
    return m.group(0) if m else ""


def topic_of(choice) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(choice.get("topic") or "").lower()).strip("-")[:40].strip("-")
    return PREFIX + (s or "direction")


def power() -> tuple:
    """(on_ac, battery percent or None) from pmset; a desktop with no battery reads as on AC."""
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False, None
    m = re.search(r"(\d+)%", out)
    return ("AC Power" in out.splitlines()[0] if out else False) or not m, int(m.group(1)) if m else None


def machine(c, judge=None, batt=None) -> str:
    """'' when this Mac can carry the explore job, else why not: the governor's judge must say room (memory, pressure,
 swap, load per core), and it must be on AC or above explore_min_battery."""
    if judge is None:
        sys.path.insert(0, str(HERE.parents[1] / "dispatch"))
        import governor
        judge = governor.judge(governor.snapshot())
    verdict, why = judge
    if verdict != "room":
        return i18n.t("server.initiative.explore.no_room", why=why)
    on_ac, pct = batt if batt is not None else power()
    if not on_ac and (pct is None or pct < c["explore_min_battery"]):
        return i18n.t("server.initiative.explore.on_battery", pct=pct, explore_min_battery=c['explore_min_battery'])
    return ""


def due(tasks, cycle_key, key_of) -> str:
    """'' when tonight's exploration has not started yet, else why not."""
    mine = [t for t in tasks if t.get("kind") == "explore"]
    if any(t.get("status") == "running" for t in mine):
        return i18n.t("server.initiative.explore.running")
    if any(key_of(t.get("started") or t.get("planned") or "") == cycle_key for t in mine if t.get("status") != "pending"):
        return i18n.t("server.initiative.explore.done_cycle")
    return ""


def pick_request(past, seeds, refused="") -> str:
    done = "\n".join(i18n.t("prompts.initiative.explore.past_line", date=p['date'], direction=p['direction'], topic=p['topic']) for p in past) or i18n.t("prompts.initiative.explore.none_yet")
    pool = "\n".join(f"- {s}" for s in seeds)
    return (i18n.t("prompts.initiative.explore.pick_head", done=done, pool=pool)
            + (i18n.t("prompts.initiative.explore.refused", refused=refused) if refused else "")
            + i18n.t("prompts.initiative.explore.search_first"))


def in_language(text: str) -> str:
    """TEXT with its "in Chinese" following the interface language (core/i18n.py via dispatch); unchanged for zh."""
    where = str(Path(__file__).resolve().parents[1] / "dispatch")
    if where not in sys.path:
        sys.path.insert(0, where)
    import dispatch
    return text if dispatch.i18n.is_zh() else text.replace("in Chinese", f"in {dispatch.lang_word()}")


def ask(claude, model, request) -> dict:
    """One call: web search allowed, nothing else; no CLAUDE.md, memory or MCP. Returns the structured choice."""
    env = {k: v for k, v in os.environ.items()
           if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")}
    env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    cmd = [claude, "-p", request, "--effort", "medium", "--model", model, "--tools", "WebSearch", "--allowedTools", "WebSearch",
           "--strict-mcp-config", "--system-prompt", in_language(PICK_SYSTEM), "--no-session-persistence", "--disable-slash-commands",
           "--output-format", "json", "--json-schema", json.dumps(PICK_SCHEMA)]
    r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=PICK_TIMEOUT_S)
    data = json.loads(r.stdout.strip().splitlines()[-1])
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    out["cost_usd"] = data.get("total_cost_usd")
    return out


def pick(claude, model, past, seeds, asker=None) -> tuple:
    """(choice, '') or (None, why): at most two calls; a repeat or a heavy-asset choice is refused in code."""
    asker = asker or ask
    refused = ""
    for _ in range(2):
        try:
            choice = asker(claude, model, pick_request(past, seeds, refused))
        except Exception as e:
            return None, i18n.t("server.initiative.explore.pick_failed", e=e)[:200]
        old, big = repeat_of(choice, past), heavy(choice)
        if not old and not big and str(choice.get("direction") or "").strip():
            return {**choice, "topic": topic_of(choice)}, ""
        refused = (i18n.t("prompts.initiative.explore.repeat", get=choice.get('direction'), old=old) if old else
                   i18n.t("prompts.initiative.explore.heavy_asset", get=choice.get('direction'), big=big) if big else i18n.t("prompts.initiative.explore.empty"))
    return None, i18n.t("server.initiative.explore.no_pick") + refused


def task_of(choice, now) -> dict:
    """The backlog row for tonight's run (initiative.Initiative.add fills id / status / stamps)."""
    signals = i18n.t("prompts.initiative.explore.sep").join(i18n.t("prompts.initiative.explore.signal", get=s.get('claim'), get2=s.get('url')) for s in choice.get("signals") or [])[:1500]
    name = " ".join(str(choice["direction"]).split())
    name = name if len(name) <= 60 else re.split('[\u3002\uff1b;\uff08(\uff0c,]', name)[0][:60]
    return {"front": i18n.t("server.initiative.explore.front"), "kind": "explore", "title": name, "topic": choice["topic"],
            "about": "", "need": i18n.t("server.initiative.explore.need"), "decision": i18n.t("server.initiative.explore.decision"),
            "source": signals, "where": i18n.t("server.initiative.explore.where"), "request": choice.get("prototype") or "",
            "why": choice.get("why_early") or "", "entry": choice.get("entry") or "", "value": 4, "deadline": "",
            "covered_by": ""}


def prompt_of(t, folder, day) -> str:
    return ORDERS.format(direction=t["title"], why=t.get("why") or "", signals=t.get("source") or i18n.t("prompts.initiative.explore.none"),
                         prototype=t.get("request") or "", folder=folder, day=day, topic=t["topic"][len(PREFIX):])


def hooks(python=sys.executable) -> dict:
    """The PreToolUse hook every explore job carries (dispatch.confined merges it into the agent's settings)."""
    return {"PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "timeout": 20,
                                                       "command": f"{json.dumps(python)} {json.dumps(str(HERE.with_name('outguard.py')))}"}]}]}


def accepted(folder) -> dict:
    """What the run left, read back; ok only with explore.json, its report and a non-empty prototype/RUN_OUTPUT.txt."""
    folder = Path(folder)
    try:
        meta = json.loads((folder / "explore.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "why": i18n.t("server.initiative.explore.no_json")}
    report = folder / str(meta.get("report") or "")
    run = folder / "prototype" / "RUN_OUTPUT.txt"
    why = (i18n.t("server.initiative.explore.no_report") if not meta.get("report") or not report.is_file() else
           i18n.t("server.initiative.explore.no_run") if not run.is_file() or run.stat().st_size < 20 else
           i18n.t("server.initiative.explore.no_conclusion") if not str(meta.get("conclusion") or "").strip() else "")
    return {"ok": not why, "why": why, "conclusion": " ".join(str(meta.get("conclusion") or "").split()),
            "report": str(report), "prototype": str(folder / "prototype"), "run_command": meta.get("run_command") or ""}


def report_lines(tasks) -> list:
    """The heartbeat's lines for explore runs not yet reported: direction, one-line conclusion, where the prototype is."""
    out = []
    for t in tasks:
        if t.get("kind") != "explore" or t.get("handled") or t.get("reported"):
            continue
        if t.get("status") == "done":
            out.append(i18n.t("server.initiative.explore.report_done", id=t['id'], title=t['title'], v=t.get('conclusion') or i18n.t("server.initiative.explore.see_report"), v2=t.get('report_path') or t['topic'], v3=t.get('prototype_path') or t['topic'] + '/prototype', v4=t.get('run_command') or i18n.t("server.initiative.explore.see_readme")))
        elif t.get("status") in ("failed", "aborted"):
            out.append(i18n.t("server.initiative.explore.report_failed", id=t['id'], title=t['title'], get=t.get('result', '')[:160]))
    return out
