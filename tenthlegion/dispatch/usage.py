#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Who holds this Mac's memory: every process's physical footprint (top's MEM, compressed pages included,
which RSS leaves out) grouped by owner, so the governor's verdict can be read against what is not an agent.

On the governor ran 1 agent and held 4 on a 16 GB Mac; the live agents' trees were ~1.5 GB of
the ~15 GB in use. The rest (CrossOver client, automation Chrome, Spotify, AI Legion's own chat lanes) is invisible to a
per-job view, and freezing agents cannot win it back. Groups, first match wins:
 agent the process tree of a live dispatched job (worker, claude, MCPs, tests, browsers it started)
 frozen the same for a job the governor froze (SIGSTOP keeps its memory)
 tenthlegion the service, its chat lanes / router / voice, everything under them (governor.guarded)
 automation automation browsers outside any job (Chrome Auto, Playwright, agent-browser) and stray MCP servers
 tests a run of the benchmarks at work (tests/run.py: the night run, a gate) with all it started
 orphan claude / dispatch / test processes outside every live tree (a job that ended and left them)
 wine CrossOver / Wine programs (Windows-only clients an errand needed)
 apps the user's own apps (/Applications, ~/Applications), grouped by app
 system macOS itself
 other the rest
`python3 usage.py [--json]` prints the table. Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import toolset  # noqa: E402 (processes: pid -> (ppid, footprint MB, command), one top + one ps call)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

LABEL = i18n.Words({"agent": "server.usage.agent", "frozen": "server.usage.frozen", "tenthlegion": "server.usage.tenthlegion",
         "automation": "server.usage.automation", "tests": "server.usage.tests", "orphan": "server.usage.orphan",
         "wine": "server.usage.wine", "apps": "server.usage.apps", "system": "server.usage.system", "other": "server.usage.other"})
ORDER = list(LABEL)
AUTOMATION_RE = re.compile(r"Chrome Auto\.app|/ms-playwright/|agent-browser|patchright|/mcps/|mcp-proxy", re.I)
ORPHAN_RE = re.compile(r"tenthlegion/bin/claude\b|dispatch/dispatch\.py|tests/run\.py|tests/\d+-[\w-]+/|pytest", re.I)
TESTS_RE = re.compile(r"\S*[Pp]ython\S* \S*tests/run\.py")
WINE_RE = re.compile(r"CrossOver|wineserver|winedevice|^[A-Z]:\\", re.I)
APP_RE = re.compile(r"(?:^|/)([^/]+)\.app/")
SYSTEM_RE = re.compile(r"^(/System/|/usr/|/sbin/|/bin/|/Library/Apple/|/Library/SystemExtensions/|kernel_task|"
                       r"/Library/Developer/CommandLineTools/usr/)")


def app_name(cmd) -> str:
    """The outermost.app bundle in CMD ('Spotify' for its renderer helper), '' if none."""
    m = APP_RE.search(cmd or "")
    return m.group(1) if m else ""


def _exe(cmd, exe=None) -> str:
    """Executable plus script (the first *.py / *.js in the first words), never the arguments."""
    words = (cmd or "").split()
    interp = bool(words) and bool(re.search(r"python|node", Path(exe or words[0]).name, re.I))
    script = next((w for w in words[1:5] if w.endswith((".py", ".js", ".mjs"))), "") if interp else ""
    return f"{exe or (words[0] if words else '')} {script}".strip()


def _name(cmd, exe=None) -> str:
    """Short holder name: the app bundle, else the script's folder (an MCP folder), else the program."""
    head = _exe(cmd, exe)
    if "mcp-proxy" in (cmd or "")[:200]:
        return i18n.t("server.usage.hub")
    if WINE_RE.search(head):
        return Path(head.split("\\")[-1].split()[0]).name
    script = head.split()[-1] if head.split() and head.split()[-1].endswith((".py", ".js", ".mjs")) else ""
    if app_name(head):
        return app_name(head)
    if script:
        parent = Path(script).parent
        return parent.parent.name if parent.name in ("build", "mcp", "src") else parent.name
    return Path(exe or head or "?").name


def _tree(root, kids) -> list:
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        if p not in out:
            out.append(p)
            todo += kids.get(p, [])
    return out


def executables() -> dict:
    """pid -> executable path (ps comm: spaces kept, no arguments, so a prompt on a claude command line never counts)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return {int(f[0]): f[1] for f in (ln.strip().split(None, 1) for ln in out.splitlines()) if len(f) == 2 and f[0].isdigit()}


def breakdown(procs=None, jobs=None, guard=None, exes=None) -> dict:
    """{group: {"mb", "n", "top": [(name, mb)]}}, plus "_total" MB. PROCS = toolset.processes; JOBS = live job
 records (pid = worker, claude_pid, paused); GUARD = governor.guarded pids; EXES = executables. All
 injectable for tests. A process is classified by its executable plus script (never its arguments)."""
    if procs is None:
        procs = toolset.processes()
    if exes is None:
        exes = executables() if procs else {}
    if jobs is None:
        import dispatch  # noqa: E402
        jobs = dispatch.live_jobs()
    if guard is None:
        import governor  # noqa: E402
        # from the same snapshot: a process started between two ps calls (a lane's claude) read as left over (M0007)
        guard = governor.guarded(rows=[(p, v[0], v[2]) for p, v in procs.items()])
    kids = {}
    for pid, (ppid, _, _) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    owner, names = {}, {}
    for j in jobs:
        grp = "frozen" if (j.get("paused") or {}).get("kind") == "run" else "agent"
        for root in (j.get("pid"), j.get("claude_pid")):
            for p in _tree(root, kids) if root in procs else []:
                owner.setdefault(p, grp)
                names.setdefault(p, i18n.t("server.usage.job", project=j.get('project'), seq=j.get('seq') or '?'))
    for p in guard:
        if p in procs and p not in owner:
            owner[p], names[p] = "tenthlegion", _name(procs[p][2], exes.get(p))
    for p in (0, 1):
        if p in procs:
            owner[p], names[p] = "system", "launchd" if p else "kernel_task"
    for root in [p for p in procs if p not in owner]:          # whole trees of what is left, by its root's command
        if procs[root][0] in procs and procs[root][0] not in owner:
            continue                                         # not a root: classified with its ancestor
        cmd = _exe(procs[root][2], exes.get(root))
        grp = ("wine" if WINE_RE.search(cmd) else "automation" if AUTOMATION_RE.search(cmd) else
               "tests" if TESTS_RE.match(cmd) else "orphan" if ORPHAN_RE.search(cmd) else "system" if SYSTEM_RE.search(cmd) and not app_name(cmd) else
               "apps" if app_name(cmd) else "other")
        name = _name(procs[root][2], exes.get(root))
        for p in _tree(root, kids):
            if p not in owner:
                owner[p], names[p] = grp, name
    out = {g: {"mb": 0.0, "n": 0, "by": {}} for g in ORDER}
    for p, grp in owner.items():
        mb = procs[p][1]
        out[grp]["mb"] += mb
        out[grp]["n"] += 1
        key = names.get(p) or "?"
        out[grp]["by"][key] = out[grp]["by"].get(key, 0.0) + mb
    res = {g: {"mb": round(v["mb"]), "n": v["n"],
               "top": [(k, round(m)) for k, m in sorted(v["by"].items(), key=lambda kv: -kv[1])[:4]]}
           for g, v in out.items()}
    res["_total"] = round(sum(v["mb"] for v in out.values()))
    return res


def lines(b) -> list:
    """Chinese rows for `dispatch.py governor`: each group's footprint and its biggest holders."""
    rows = [i18n.t("server.usage.head", v1=b['_total'] / 1024)]
    for g in ORDER:
        v = b.get(g) or {}
        if v.get("mb", 0) < 50:
            continue
        top = i18n.t("server.usage.sep").join(f"{k} {m} MB" for k, m in v["top"] if m >= 20)
        rows.append(i18n.t("server.usage.row", LABEL=LABEL[g], mb=v['mb'], n=v['n']) + (i18n.t("server.usage.top", top=top) if top else ""))
    return rows


if __name__ == "__main__":
    b = breakdown()
    print(json.dumps(b, ensure_ascii=False, indent=1) if "--json" in sys.argv else "\n".join(lines(b)))
