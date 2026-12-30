# SPDX-License-Identifier: MIT
"""Long-running background tasks a dispatched agent leaves behind: registered, watched, reported.

Once a job left an unattended GPU queue (a waiter daemon polling a cloud GPU rental for a card). It grabbed a
GPU overnight, finished and powered off by morning, and nobody told the user until he asked hours later: the
dispatch job had ended long before, and nothing watched what it left running. supervise.py and liveness.py only see
the agent's own session; this module covers what outlives it.

1. Register (the agent, before it ends its turn): `dispatch.py longrun add --name... --status <status file>` with
 optional --results (where the output lands), --pid (pid or pid file of the daemon), --on STATE=KIND (KIND one of
 KINDS, joined with '+'), --rate "<currency> <n>/h". The job id comes from the worker's env (inbox.HOOK_ENV), so
 the watch inherits the job's project and the chat it came from.
2. Watch (the AI Legion service's dispatch watcher, every 15 s, tick): read the status file (key=value lines with
 `state=`, JSON with "state", or its last line), map each new state to a kind (the task's own --on first, else
 DEFAULT_KINDS), and push one chat line at the moments that matter: resource (got the GPU / machine), billing
 (paid time starts), done, failed, lost (resource dropped, back to waiting). Each line names the project, the task,
 where the results are and what it cost so far. A daemon whose process vanished while its state is not final is
 reported failed. done / failed end the watch; so does MAX_DAYS without an end.

Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

TZ = localtz.STORE
KINDS = ("resource", "billing", "done", "failed", "lost")
FINAL = ("done", "failed")
MAX_DAYS = float(os.environ.get("LONGRUN_MAX_DAYS") or 14)
GONE_TICKS = 2              # a vanished daemon must be seen gone on two ticks (its last write may race the pid file)
DEFAULT_KINDS = (           # first match wins; the task's own --on mapping is consulted before these
    ("failed", i18n.pattern("patterns.longrun.failed")),
    ("done", i18n.pattern("patterns.longrun.done")),
    ("lost", i18n.pattern("patterns.longrun.lost")),
    ("billing", i18n.pattern("patterns.longrun.billing")),
    ("resource", i18n.pattern("patterns.longrun.resource")),
)
WORD = i18n.Words({"resource": "server.longrun.resource", "billing": "server.longrun.billing", "done": "server.longrun.done", "failed": "server.longrun.failed", "lost": "server.longrun.lost"})
ICON = {"done": "✅", "failed": "❌", "lost": "⚠️"}
COST_KEYS = ("cost", "cost_usd", "cost_cny", "spent", "billed")


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


def home(state) -> Path:
    return Path(state) / "longrun"


def path_of(state, wid) -> Path:
    return home(state) / f"{wid}.json"


def save(state, rec):
    p = path_of(state, rec["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def watches(state, active=True) -> list:
    out = []
    for p in sorted(home(state).glob("L*.json")) if home(state).exists() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not active or not rec.get("ended"):
            out.append(rec)
    return out


def parse_on(items) -> dict:
    """['booting=resource+billing',...] -> {'booting': ['resource', 'billing']}; unknown kinds are refused."""
    out = {}
    for it in items or ():
        st, _, kinds = it.partition("=")
        ks = [k.strip() for k in kinds.split("+") if k.strip()]
        if not st.strip() or not ks or any(k not in KINDS for k in ks):
            raise ValueError(f"--on {it!r}: want STATE=KIND[+KIND], KIND in {', '.join(KINDS)}")
        out[st.strip().lower()] = ks
    return out


def parse_rate(text):
    """'CNY 2.58/h' -> ('CNY', 2.58); None when not given."""
    if not text:
        return None
    m = re.fullmatch(r"\s*([A-Za-z$¥€]*)\s*([0-9.]+)\s*/\s*h\s*", text)
    if not m:
        raise ValueError(f"--rate {text!r}: want e.g. 'CNY 2.58/h'")
    return [m.group(1) or "", float(m.group(2))]


def add(state, name, status, job=None, project=None, origin=None, results="", pid="", on=(), rate="", cwd=None) -> dict:
    """Register one background task; JOB (a dispatch job record) supplies project and origin when given."""
    base = Path(cwd or os.getcwd())
    status_p = Path(status).expanduser()
    status_p = status_p if status_p.is_absolute() else base / status_p
    proj = project or (job or {}).get("project")
    if not proj:
        raise ValueError("no project: run it from a dispatched agent, or pass --project")
    if pid and not str(pid).isdigit():
        pp = Path(pid).expanduser()
        pid = str(pp if pp.is_absolute() else base / pp)
    res = results
    if res and not Path(res).expanduser().is_absolute():
        res = str(base / res)
    rec = {"id": "L" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4], "name": name,
           "project": proj, "job": (job or {}).get("id"), "origin": origin or (job or {}).get("origin"),
           "status": str(status_p), "results": res, "pid": str(pid or ""), "on": parse_on(on), "rate": parse_rate(rate),
           "created": now_iso(), "state": None, "events": [], "billing_since": None, "gone": 0, "ended": None}
    save(state, rec)
    return rec


def read_status(path) -> dict:
    """{'state':..., other keys} from a status file; {} while it does not exist yet."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return {}
    if not text:
        return {}
    if text.startswith("{"):
        try:
            d = json.loads(text)
            return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except ValueError:
            pass
    kv = dict(l.split("=", 1) for l in text.splitlines() if "=" in l and re.match(r"^\s*[\w.-]+\s*=", l))
    kv = {k.strip(): v.strip() for k, v in kv.items()}
    if "state" in kv:
        return kv
    return {"state": text.splitlines()[-1].strip()[:120]}


def kinds_of(rec, state) -> list:
    st = (state or "").strip().lower()
    if st in rec.get("on") or {}:
        return list(rec["on"][st])
    for kind, pat in DEFAULT_KINDS:
        if re.search(pat, st):
            return [kind]
    return []


def pid_alive(rec):
    """True / False for a registered daemon, None when no pid was registered."""
    ref = rec.get("pid")
    if not ref:
        return None
    try:
        pid = int(ref) if ref.isdigit() else int(Path(ref).read_text().strip() or 0)
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cost_text(rec, st, now=None) -> str:
    for k in COST_KEYS:
        if st.get(k):
            return i18n.t("server.longrun.spent", st=st[k])
    span = ((now or time.time()) - rec["billing_since"]) if rec.get("billing_since") else 0
    if rec.get("rate") and (span or rec.get("billed_sec")):
        hours = (rec.get("billed_sec", 0) + span) / 3600
        cur, per = rec["rate"]
        return i18n.t("server.longrun.est", hours=hours, cur=cur, v3=hours * per).replace("  ", " ")
    return ""


def line(rec, kind, st, now=None) -> str:
    """One chat line: project, task, what happened (with the status note), where results are, cost."""
    note = st.get("note") or st.get("state") or ""
    parts = [i18n.t("server.longrun.line", get=ICON.get(kind, '🛰'), project=rec['project'], name=rec['name'], WORD=WORD[kind]) + (i18n.t("server.longrun.note", note=note[:160]) if note else "")]
    if kind in FINAL or kind == "lost":
        if rec.get("results"):
            parts.append(i18n.t("server.longrun.results", results=rec['results']))
        if kind != "done":
            parts.append(i18n.t("server.longrun.status", status=rec['status']))
    c = cost_text(rec, st, now)
    if c and kind != "billing":
        parts.append(c)
    elif kind in FINAL and not c:
        parts.append(i18n.t("server.longrun.no_cost"))
    return i18n.t("server.longrun.sep").join(parts)


def fault(kind, state, st) -> dict:
    """What went wrong, for handback.py: KIND failed | lost | gone (its daemon) | unfinished (watched MAX_DAYS)."""
    note = next((st[k] for k in ("note", "reason", "error", "detail", "message") if st.get(k)), "")
    return {"kind": kind, "state": str(state or "")[:300], "note": str(note)[:600], "at": now_iso()}


def step(rec, now=None):
    """Advance one watch by its status file and daemon; returns (changed record, [chat lines])."""
    now = time.time() if now is None else now
    out = []
    st = read_status(rec["status"])
    state = st.get("state")
    if state and state != rec.get("state"):
        rec["state"] = state
        ks = kinds_of(rec, state)
        rec.pop("fault", None)
        bad = next((k for k in ("failed", "lost") if k in ks), None)
        if bad:
            rec["fault"] = fault(bad, state, st)
        if "billing" in ks and not rec.get("billing_since"):
            rec["billing_since"] = now
        for k in ks:
            if k == "billing" and len(ks) > 1:
                continue        # said together with the kind it came with
            text = line(rec, k, st, now)
            if k == "resource" and "billing" in ks:
                text = text.replace(WORD["resource"], WORD["resource"] + i18n.t("server.longrun.comma") + WORD["billing"], 1)
            out.append(text)
        if ks:
            rec["events"].append({"kinds": ks, "state": state, "at": now_iso()})
        if "lost" in ks and rec.get("billing_since"):     # the paid resource is gone; the next grab bills anew
            rec["billed_sec"] = rec.get("billed_sec", 0) + now - rec["billing_since"]
            rec["billing_since"] = None
        if any(k in FINAL for k in ks):
            rec["ended"] = now_iso()
            return rec, out
    if not rec.get("ended") and pid_alive(rec) is False:
        rec["gone"] = rec.get("gone", 0) + 1
        if rec["gone"] >= GONE_TICKS:
            st2 = dict(st, note=i18n.t("server.longrun.gone", state=rec.get('state') or i18n.t("server.longrun.none")))
            out.append(line(rec, "failed", st2, now))
            rec["events"].append({"kinds": ["failed"], "state": "daemon gone", "at": now_iso()})
            rec["fault"] = fault("gone", rec.get("state"), st2)
            rec["ended"] = now_iso()
    elif pid_alive(rec):
        rec["gone"] = 0
    if not rec.get("ended"):
        try:
            age = now - datetime.fromisoformat(rec["created"]).replace(tzinfo=TZ).timestamp()
        except ValueError:
            age = 0
        if age > MAX_DAYS * 86400:
            out.append(i18n.t("server.longrun.give_up", project=rec['project'], name=rec['name'], MAX_DAYS=MAX_DAYS, state=rec.get('state') or i18n.t("server.longrun.none"), status=rec['status']))
            rec["fault"] = fault("unfinished", rec.get("state"), st)
            rec["ended"] = now_iso()
    return rec, out


def tick(state, now=None) -> list:
    """Every active watch one step; returns [(record, line)] for the chat. Records are saved before returning."""
    sent = []
    for rec in watches(state):
        before = json.dumps(rec, sort_keys=True)
        rec, lines = step(rec, now)
        if json.dumps(rec, sort_keys=True) != before:
            save(state, rec)
        sent += [(rec, t) for t in lines]
    return sent


def system_note(dispatch_py) -> str:
    """What every dispatched agent is told about leaving something running."""
    return ("Background tasks that outlive your turn: if you leave anything running after you finish (tmux session, "
            "nohup / caffeinate job, GPU or queue waiter, remote training, a daemon waiting for a resource), register "
            f"it before your final message: `python3 {dispatch_py} longrun add --name \"<what it is>\" --status <its "
            "status file> [--results <where the output lands>] [--pid <pid or pid file>] [--on <state>=<kind>[+<kind>]] "
            "[--rate \"<currency> <n>/h\"]`. Kinds: resource (got the GPU / machine), billing (paid time starts), done, "
            "failed, lost (resource dropped). The status file must hold a `state=<word>` line (or JSON \"state\") that "
            f"the task rewrites at each milestone. AI Legion then tells {owner.ref()} in chat the moment it gets the resource, "
            "starts billing, finishes, fails or loses it. Say in your final message what you registered.")
