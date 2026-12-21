# SPDX-License-Identifier: MIT
"""Iron law 2, where: Initiative works in one folder of its own, one subfolder per topic, and can write nowhere else.

The boundary is enforced by the OS, not by asking nicely: an Initiative job runs under macOS Seatbelt, which refuses every
write to the protected trees (Desktop, Documents, Claude's own rules) except the home folder and every Apple Event
(Notes, Reminders, Messages, Mail). Claude Code deny rules, which hold under bypassPermissions, remove the tools that
send or publish. If the probe in preflight cannot prove the boundary holds, nothing runs.
"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 text in the interface language; recognizers take every pack

RULES = i18n.t("prompts.initiative.home.rules")

# Claude Code tool names no Initiative job may call: everything that sends, posts, buys or edits outside this folder.
DENY_TOOLS = ["mcp__mail", "mcp__wechat", "mcp__whatsapp", "mcp__linkedin", "mcp__github", "mcp__taobao", "mcp__apps",
              "mcp__agent-browser", "mcp__twitter", "mcp__social__publish_content", "mcp__social__publish_with_video",
              "mcp__social__post_comment_to_feed", "mcp__social__reply_comment_in_feed",
              "mcp__social__like_feed", "mcp__social__favorite_feed", "mcp__social__delete_cookies",
              "mcp__bilibili__bili_reply", "mcp__bilibili__bili_send_dynamic", "mcp__bilibili__bili_send_message",
              "mcp__bilibili__bili_send_opus", "mcp__bilibili__bili_upload_video", "mcp__bilibili__bili_upload_video_multi",
              "mcp__reddit__create_post", "mcp__reddit__delete_comment", "mcp__reddit__delete_post",
              "mcp__reddit__edit_comment", "mcp__reddit__edit_post", "mcp__reddit__reply_to_post",
              "Bash(git push:*)", "Bash(gh:*)"]
PROTECTED = ["~/Desktop", "~/Documents", "~/Downloads", "~/.claude/CLAUDE.md", "~/.claude/settings.json", "~/.claude/skills",
             "~/.claude/commands"]


def root(c) -> Path:
    return Path(c["home"]).expanduser()


def slug(name) -> str:
    """A safe, readable folder name: letters, digits and CJK, joined by single dashes."""
    s = re.sub('[^\\w\u4e00-\u9fff]+', "-", str(name or "").strip().lower()).strip("-_")
    return s[:48].rstrip("-_") or "misc"


def ensure(c):
    r = root(c)
    r.mkdir(parents=True, exist_ok=True)
    rules = r / "CLAUDE.md"
    if not rules.exists() or rules.read_text(encoding="utf-8") != RULES:
        rules.write_text(RULES, encoding="utf-8")
    return r


def topics(c) -> list:
    """Existing topics with their open questions, so a plan can return to one instead of opening a new one."""
    out = []
    r = root(c)
    for d in sorted(p for p in r.iterdir() if p.is_dir() and not p.name.startswith(".")) if r.is_dir() else []:
        text = ""
        try:
            text = (d / "README.md").read_text(encoding="utf-8")
        except OSError:
            pass
        m = re.search(r"#+\s*\S*\s*(?:" + i18n.pattern("patterns.initiative.home.open_q") + r")\s*\n(.*?)(?=\n#|\Z)", text, re.S)
        out.append({"topic": d.name, "open": " ".join((m.group(1) if m else "").split())[:300]})
    return out


def produced(c, topic, since) -> list:
    """Files the run left in its topic folder: a job that wrote nothing did not do its work."""
    d, stamp = root(c) / topic, datetime.fromisoformat(since).timestamp()
    return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and p.stat().st_mtime >= stamp) if d.is_dir() else []


def write_index(c, tasks):
    """INDEX.md: one line a task, newest first, the same list Tenth Legion answers from in chat."""
    lines = ["# Initiative index", "", "Rebuilt by tenthlegion/initiative after each job. Rules: CLAUDE.md.", ""]
    for name in sorted({t.get("topic") for t in tasks if t.get("topic") and t["status"] in ("done", "failed", "aborted")}):
        lines.append(f"## {name}")
        for t in sorted((x for x in tasks if x.get("topic") == name and x["status"] in ("done", "failed", "aborted")),
                        key=lambda x: x.get("finished") or "", reverse=True):
            lines.append(f"{(t.get('finished') or '')[:10]} [{t['status']}] {t['title']}: " +
                         " ".join(str(t.get("result") or "").split())[:200])
        lines.append("")
    (ensure(c) / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_fronts(c, fronts, tasks, at):
    """FRONTS.md: every front with the decision or deliverable it needs and its gaps (what is still missing, where to
 look, and whether it is queued, running, filled or covered elsewhere): the answer to "what are you doing for me"."""
    mark = {"pending": i18n.t("server.initiative.home.pending"), "running": i18n.t("server.initiative.home.running"), "done": i18n.t("server.initiative.home.done"), "covered": i18n.t("server.initiative.home.covered"), "failed": i18n.t("server.initiative.home.failed"), "aborted": i18n.t("server.initiative.home.aborted"),
            "expired": i18n.t("server.initiative.home.expired")}
    lines = ["# Fronts", "", f"Rebuilt by tenthlegion/initiative at {at}.", ""]
    for f in fronts:
        lines += [f"## {f.get('name')}", f"Status: {f.get('status')}", f"Next: {f.get('next')}"]
        lines += [f"Closed: {f['closed']}"] if f.get("closed") else [f"Decision / deliverable: {f.get('decision') or '?'}"]
        mine = [t for t in tasks if t.get("front") == f.get("name") and t.get("status") != "expired"]
        for i, t in enumerate(mine, 1):
            extra = f" ({t['covered_by']})" if t.get("covered_by") else ""
            lines.append(f"{i}. [{mark.get(t['status'], t['status'])}] {t['title']}{extra}" +
                         (f" — where: {t['where']}" if t.get("where") else ""))
        lines.append("")
    (ensure(c) / "FRONTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sb(path) -> str:
    return '"' + os.path.realpath(os.path.expanduser(str(path))).replace("\\", "\\\\").replace('"', '\\"') + '"'


AI_SESSIONS = jvhome.own_state("ai", "sessions")        # a non-Claude agent keeps its history here


def profile(c, job_state) -> str:
    """Seatbelt policy (last match wins): the whole machine stays readable and runnable; only these writes are refused.
 Outside the protected trees Claude Code keeps what it needs (~/.claude sessions, caches, temp)."""
    deny = " ".join(f"(subpath {_sb(p)})" for p in PROTECTED)
    return (f"(version 1)(allow default)(deny appleevent-send)(deny file-write* {deny})"
            f"(allow file-write* (subpath {_sb(root(c))}) (subpath {_sb(job_state)}) (subpath {_sb(AI_SESSIONS)}))")


def sandbox():
    """Use the same fenced launcher for the probe and the job. macOS rejects a nested sandbox."""
    return os.environ.get("TENTHLEGION_FENCE_SANDBOX") or "/usr/bin/sandbox-exec"


def confine(c, job_state) -> dict:
    """What dispatch applies to an Initiative job's claude process (dispatch.confined)."""
    return {"wrap": [sandbox(), "-p", profile(c, job_state)], "deny": DENY_TOOLS, "model": c["job_model"]}


def preflight(c, job_state) -> str:
    """Prove the boundary on this machine before trusting it: '' when home is writable and a protected tree is not."""
    r = ensure(c)
    probe, target = r / ".sandbox-probe", Path(PROTECTED[0]).expanduser() / ".initiative-sandbox-probe"
    script = f"touch {_q(probe)} && ! touch {_q(target)}"
    try:
        p = subprocess.run([sandbox(), "-p", profile(c, job_state), "/bin/sh", "-c", script], capture_output=True,
                           text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return f"sandbox unavailable: {e}"
    ok = p.returncode == 0 and probe.exists() and not target.exists()
    probe.unlink(missing_ok=True)
    target.unlink(missing_ok=True)
    return "" if ok else f"sandbox probe failed (exit {p.returncode}): {p.stderr[-160:]}"


def _q(p) -> str:
    return "'" + str(p).replace("'", "'\\''") + "'"
