#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""MCP scoping for dispatched agents: each job loads only the MCP servers its task needs.

Without this every dispatched claude starts every MCP the user configured: the per-session stdio servers
(chat, mail, apps, messaging, browser, travel booking, ~50-65 MB each) plus the project's own ones (a project's
Playwright MCP ~125 MB, the mcps project's finance trio ~120 MB each), whether the task touches them or not.
Shared servers behind the mcp-proxy hub (http://127.0.0.1:18070/...) cost no process per job; they are
kept in the catalog all the same so a job only sees the tools it may use.

A job's set (`servers`) is the union of
 1. words in the task text matched against RULES,
 2. the project's own `mcp` list in the registry (projects.local.json; evidence from past jobs),
 3. names given with `dispatch.py run|follow --mcp NAME` (`all` = no scoping, the old behaviour),
 4. the set of the job it continues (a resumed session never loses a tool it had),
 5. project-scoped servers not in RULES (unknown to this table, so never dropped).
Follow-ups count as task text (dispatch.mcp_scope). A live session cannot gain a server, so a follow-up to it that
needs a missing one is given that server's own command line (CLI, follow_hint) instead.
One built-in tool is chosen the same way, under the name "artifact" (rules 1-4): Claude Code's Artifact publishes a page
to claude.ai, its description is the longest of all tools (13,798 tokens of every call, measured 2026-12-17), and no job
had ever called it. env leaves it out otherwise.
Skills nobody called (6,499 session files, 60 days, read 2026-12-29) stand in a job's opening by name alone unless its task speaks
of them (skill_overrides): 8,983 tokens of descriptions were in every call. The name can still be called and loads the whole skill.
The chosen set goes to claude as `--strict-mcp-config --mcp-config JSON` with each server's own definition
read from ~/.claude.json (user + project scope) and the project's.mcp.json; nothing is copied or rewritten.

 toolset.py pick PROJECT "TASK TEXT" which servers a task would get, and why
 toolset.py measure [--json] live dispatched jobs: processes and memory per job tree
Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, localtz, tokens  # noqa: E402 interface language (core/i18n.py)

CLAUDE_CONFIG = Path(os.environ.get("DISPATCH_CLAUDE_CONFIG") or Path.home() / ".claude.json")
OFF = os.environ.get("DISPATCH_MCP_SCOPE", "").lower() in ("off", "0", "false")   # kill switch: old behaviour

BROWSER = (i18n.pattern("patterns.toolset.browser"))
# server -> words in a task that mean it needs that server (case-insensitive).
RULES = {
    "wechat": i18n.pattern("patterns.toolset.wechat"),
    "whatsapp": r"whatsapp",
    "qq": i18n.pattern("patterns.toolset.qq"),
    "mail": i18n.pattern("patterns.toolset.mail"),
    "apps": i18n.pattern("patterns.toolset.apps"),
    "agent-browser": BROWSER,
    "playwright": BROWSER,
    "social": i18n.pattern("patterns.toolset.social"),
    "zhihu": i18n.pattern("patterns.toolset.zhihu"),
    "weibo": i18n.pattern("patterns.toolset.weibo"),
    "bilibili": i18n.pattern("patterns.toolset.bilibili"),
    "douyin": i18n.pattern("patterns.toolset.douyin"),
    "taobao": i18n.pattern("patterns.toolset.taobao"),
    "twitter": i18n.pattern("patterns.toolset.twitter"),
    "reddit": r"reddit",
    "hackernews": r"hacker ?news|\bhn\b",
    "linkedin": i18n.pattern("patterns.toolset.linkedin"),
    "jobspy": i18n.pattern("patterns.toolset.jobspy"),
    "github": r"github|pull request|\bpr ?#?\d|\bissues?\b",
    "12306": i18n.pattern("patterns.toolset.12306"),
    "china-stock": i18n.pattern("patterns.toolset.china_stock"),
    "sec-edgar": i18n.pattern("patterns.toolset.sec_edgar"),
    "yahoo-finance": i18n.pattern("patterns.toolset.yahoo"),
}

ARTIFACT = "artifact"
ARTIFACT_RX = r"(?<![a-z0-9_./-])artifacts?(?![a-z0-9_/])|claude\.ai/(?:code/)?artifact"     # not a folder such as.artifacts/
ARTIFACT_TOKENS = 13_800      # what one call carries less without it: the job compacts that much earlier, its room to work unchanged

# skill Claude Code or claude.ai brings along -> words in a task that bring its description back. One not named here, or used
# before (dataviz, claude-api, plugin-authoring, the user's own), always keeps its description. The user's own quiet ones:
# `quiet_skills` {name: words} in config.local.json.
SKILLS = {
    "anthropic-skills:android-widget-builder": "widget", "anthropic-skills:iphone-widget-builder": "widget",
    "anthropic-skills:built-in-browser": "own_browser", "anthropic-skills:chrome-browser": "own_browser",
    "anthropic-skills:computer-use": "computer_use", "anthropic-skills:deep-research": "research",
    "anthropic-skills:docs": "docs", "anthropic-skills:docx": "docx", "anthropic-skills:google-workspace": "google",
    "anthropic-skills:import-memory": "import_memory", "anthropic-skills:morning": "morning",
    "anthropic-skills:pptx": "pptx", "anthropic-skills:skill-creator": "skill", "anthropic-skills:xlsx": "xlsx",
    "code-review": "review", "simplify": "simplify", "security-review": "security", "ship-local": "pull_request", "ship": "pull_request",
    "steward": "pull_request", "claude-approvals": "approvals", "eval-builder": "evals", "update-config": "settings",
    "fewer-permission-prompts": "settings", "keybindings-help": "keys", "loop": "recurring", "schedule": "recurring",
    "workflow-authoring": "workflow", "run": "launch",
}

# server -> (its command line, relative to the server's script dir; usage). A live job that lacks the server is told
# to use it (follow_hint), since a session cannot gain an MCP server without a restart that drops its work in flight.
CLI = {
    "wechat": ("scripts/wechat-send",
               i18n.t("prompts.toolset.wechat_cli")),
}


def _load(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def available(cwd) -> dict:
    """Every server a normal session in CWD would start: user scope, then project scope, then CWD/.mcp.json."""
    cfg = _load(CLAUDE_CONFIG)
    proj = (cfg.get("projects") or {}).get(str(cwd)) or {}
    out = dict(cfg.get("mcpServers") or {})
    out.update(proj.get("mcpServers") or {})
    shared = (_load(Path(cwd) / ".mcp.json").get("mcpServers") or {})
    off = set(proj.get("disabledMcpjsonServers") or [])
    out.update({k: v for k, v in shared.items() if k not in off})
    return out


def own(cwd) -> set:
    """Servers registered for this project only (not user scope)."""
    proj = ((_load(CLAUDE_CONFIG).get("projects") or {}).get(str(cwd)) or {})
    return set(proj.get("mcpServers") or {}) | set(_load(Path(cwd) / ".mcp.json").get("mcpServers") or {})


def servers(cwd, text, project_row=None, extra=(), inherited=()) -> dict:
    """{server: reason} for a task; the special key "*" means no scoping (load everything)."""
    extra = [x.strip() for x in extra if x and x.strip()]
    if OFF or "all" in extra:
        return {"*": i18n.t("server.toolset.unscoped")}
    have, why = available(cwd), {}
    hay = (text or "").lower()     # the project's purpose / routes are not used: they name its whole domain
    for name, pattern in RULES.items():
        m = re.search(pattern, hay, re.I)
        if m and name in have:
            why[name] = i18n.t("server.toolset.task_has", group=m.group(0))
    for name in (project_row or {}).get("mcp", []):
        if name in have:
            why.setdefault(name, i18n.t("server.toolset.project_default"))
    for name in extra:
        if name in have:
            why[name] = i18n.t("server.toolset.dispatch_mcp")
    for name in inherited:
        if name in have:
            why.setdefault(name, i18n.t("server.toolset.session_had"))
    m = re.search(ARTIFACT_RX, hay)
    if m or ARTIFACT in {*(project_row or {}).get("mcp", []), *extra, *inherited}:
        why[ARTIFACT] = i18n.t("server.toolset.task_has", group=m.group(0)) if m else i18n.t("server.toolset.dispatch_mcp")
    for name in own(cwd):
        if name not in RULES and name in have:
            why.setdefault(name, i18n.t("server.toolset.project_own"))
    return why


LAZY = Path("scripts/lazy_mcp.py")      # in the folder a server lives under: starts the real one at its first tool call


def on_demand(d) -> dict:
    """Definition D of a node server behind its folder's lazy front (10 MB, the 55 MB server only once a tool is called; the
 Python ones there do this themselves). --idle 0: once started it stays, a browser server keeps its page between calls."""
    script = next((a for a in d.get("args") or [] if str(a).endswith((".mjs", ".js"))), "")
    front = next((p / LAZY for p in Path(script).parents if (p / LAZY).is_file()), None) if os.path.isabs(script) else None
    if d.get("url") or not d.get("command") or not front:
        return d
    return {**d, "command": sys.executable, "args": ["-I", "-S", str(front), "--idle", "0", "--", d["command"], *d["args"]]}


def flags(cwd, chosen) -> list:
    """claude argv for CHOSEN ({server: reason} from servers): strict config with only those definitions."""
    if not isinstance(chosen, dict) or "*" in chosen:
        return []
    have = available(cwd)
    conf = {"mcpServers": {k: on_demand(have[k]) for k in chosen if k in have}}
    return ["--strict-mcp-config", "--mcp-config", json.dumps(conf, ensure_ascii=False)]


def env(chosen) -> dict:
    """What a job of this set gets in its environment: the Artifact tool left out, {} when it was asked for or nothing is scoped."""
    if OFF or not isinstance(chosen, dict) or "*" in chosen or ARTIFACT in chosen or not tokens.on("tools"):
        return {}
    return {"CLAUDE_CODE_DISABLE_ARTIFACT": "1"}


def skill_overrides(text) -> dict:
    """Claude Code's `skillOverrides` for a job whose requests are TEXT: a skill never called and not spoken of is listed by
 name only, so it can still be called; {} when switched off. A rule that cannot be read leaves its skill as it was."""
    if OFF or not tokens.on("skills"):
        return {}
    own_rows = localtz.setting("quiet_skills", {})
    rows = {**{k: i18n.heard(f"patterns.toolset.skill_{v}") for k, v in SKILLS.items()}, **(own_rows if isinstance(own_rows, dict) else {})}
    out, hay = {}, text or ""
    for name, words in rows.items():
        if not isinstance(words, str):
            continue
        try:
            asked = re.search(rf"(?<![\w-]){re.escape(name.split(':')[-1])}(?![\w-])" + (f"|{words}" if words else ""), hay, re.I)
        except re.error:
            continue
        if not asked:
            out[name] = "name-only"
    return out


def system_note(chosen) -> str:
    if not isinstance(chosen, dict) or "*" in chosen:
        return ""
    names = i18n.t("prompts.toolset.join").join(chosen) or i18n.t("prompts.toolset.none")
    return (f"MCP servers loaded for this job (scoped to the task to save memory): {names}. Others are off"
            f"{', and so is the built-in Artifact tool (name: artifact)' if env(chosen) else ''}. If the "
            f"task truly needs one that is missing, say so in your final message with its exact name; AI Legion "
            f"continues the session with `--mcp NAME` added.")


def missing(cwd, chosen, text) -> list:
    """Servers TEXT (a follow-up to a live job) needs by RULES that the job's set CHOSEN lacks; none when unscoped."""
    if OFF or not isinstance(chosen, dict) or "*" in chosen:
        return []
    have, hay = available(cwd), (text or "").lower()
    return ([n for n, p in RULES.items() if n not in chosen and n in have and re.search(p, hay, re.I)]
            + ([ARTIFACT] if env(chosen) and re.search(ARTIFACT_RX, hay) else []))


def cli(cwd, name):
    """NAME's own command line if it ships one (CLI path beside the script its definition runs), else None."""
    d, rel = available(cwd).get(name) or {}, (CLI.get(name) or ("",))[0]
    script = next((a for a in d.get("args") or [] if str(a).endswith(".py")), None)
    path = Path(script).parent / rel if script and rel else None
    return str(path) if path and path.is_file() and os.access(path, os.X_OK) else None


def follow_hint(cwd, names) -> str:
    """Appended to a follow-up whose request needs servers NAMES the running session did not start."""
    if not names:
        return ""
    lines = []
    for n in names:
        path = cli(cwd, n)
        if path:
            lines.append(i18n.t("prompts.toolset.use_cli", n=n)
                         + CLI[n][1].format(cli=path))
            continue
        d = available(cwd).get(n) or {}
        run = " ".join([str(d.get("command") or "")] + [str(a) for a in d.get("args") or []]).strip()
        lines.append(i18n.t("prompts.toolset.no_cli", n=n) + (i18n.t("prompts.toolset.def", run=run) if run else "")
                     + i18n.t("prompts.toolset.missing", n=n))
    return i18n.t("prompts.toolset.note_open") + "\n".join(lines) + i18n.t("prompts.toolset.note_close")


def _mem_mb(s) -> float:
    m = re.match(r"([\d.]+)([BKMG])", s or "")
    if not m:
        return 0.0
    return float(m.group(1)) * {"B": 1 / 2 ** 20, "K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)]


def processes() -> dict:
    """{pid: (ppid, footprint MB, command)} for every process (top's MEM = physical footprint incl. compressed)."""
    try:
        top = subprocess.run(["top", "-l", "1", "-stats", "pid,mem"], capture_output=True, text=True).stdout
    except OSError:                                   # setuid top is refused inside the agent fence (M0007, 2026-12-21)
        top = ""
    mem = {int(f[0]): _mem_mb(f[1]) for f in (ln.split() for ln in top.splitlines()) if len(f) == 2 and f[0].isdigit()}
    ps = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
    out = {}
    for line in ps.splitlines():
        f = line.split(None, 2)
        if len(f) == 3:
            out[int(f[0])] = (int(f[1]), mem.get(int(f[0]), 0.0), f[2])
    if not mem:
        out = {p: (pp, footprint_mb(p), cmd) for p, (pp, _, cmd) in out.items()}
    return out


def footprint_mb(pid) -> float:
    """PID's physical footprint in MB (the figure top shows as MEM) from proc_pid_rusage; 0.0 when not ours to read."""
    import ctypes
    import struct
    global _LIBC
    _LIBC = _LIBC or ctypes.CDLL(None)
    buf = ctypes.create_string_buffer(256)            # rusage_info_v0; phys_footprint is the uint64 at offset 72
    return struct.unpack_from("Q", buf, 72)[0] / 2 ** 20 if _LIBC.proc_pid_rusage(int(pid), 0, buf) == 0 else 0.0


_LIBC = None


def tree(root, procs) -> list:
    kids, todo, seen = {}, [root], []
    for pid, (ppid, _, _) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    while todo:
        p = todo.pop()
        if p in procs and p not in seen:
            seen.append(p)
            todo += kids.get(p, [])
    return seen


def measure() -> list:
    """Per live dispatched job: process count and footprint of its whole tree (worker, claude, MCPs, browsers)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dispatch  # noqa: E402 (job records)
    procs, rows = processes(), []
    for j in dispatch.live_jobs():
        pids = tree(j.get("pid") or 0, procs)
        mcp = [p for p in pids if not re.match(r"\S*/claude\b|\S*python\S* \S*dispatch\.py _work", procs[p][2])
               and re.search(r"mcp", procs[p][2].split(" --")[0], re.I)]     # MCP servers only, not test browsers
        rows.append({"job": j["id"], "project": j["project"], "procs": len(pids), "mb": round(sum(procs[p][1] for p in pids)),
                     "mcp_procs": len(mcp), "mcp_mb": round(sum(procs[p][1] for p in mcp)),
                     "mcp": None if j.get("mcp") is None else sorted(j["mcp"])})
    return rows


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ["pick"] and len(a) >= 3:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import registry  # noqa: E402
        p = registry.project(a[1])
        print(json.dumps(servers(p["path"], " ".join(a[2:]), p), ensure_ascii=False, indent=1))
    elif a[:1] == ["measure"]:
        rows = measure()
        if "--json" in a:
            print(json.dumps(rows, ensure_ascii=False))
        for r in rows:
            print(i18n.t("server.toolset.measure", job=r['job'], project=r['project'], procs=r['procs'], mb=r['mb'], mcp_procs=r['mcp_procs'], mcp_mb=r['mcp_mb']) + (i18n.t("server.toolset.no_record") if r["mcp"] is None else ",".join(r["mcp"]) or i18n.t("prompts.toolset.none")))
        print(i18n.t("server.toolset.total", len=len(rows), sum=sum((r['procs'] for r in rows)), sum2=sum((r['mb'] for r in rows))))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
