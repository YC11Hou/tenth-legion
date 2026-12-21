# SPDX-License-Identifier: MIT
"""Push filter: which of Tenth Legion's own lines reach his chat, decided in one place.

the user ("why send me so many error messages"): within 16 minutes the chat got queued / started
notices, three identical "Codex quota used up, waiting for you" failures, a public-gate refusal and an overseer
"over the expected time" while he was watching a film. Every proactive line (not a reply to his message) that ops.py, the overseer keeper and
autopush send goes through gate first:

1. PROCESS lines (queued, started, paused, resumed, pushed on by the patrol, a step taken back, the public gate, over
 the expected time) never reach the chat; they are kept in state/quiet/held.jsonl and tenthlegion.log.
2. FAILURE lines (Tenth Legion could not do a step, the patrol could not push a job, a push failed, a usage limit, a
 background task that failed) never reach the chat either: Tenth Legion takes them up itself; a step that truly needs him
 reaches him through its own template (a blocked channel, a step for him), never as a failure (2026-12-21 replay: six
 lines said "waiting for you" and "not yours to handle" at once). conclude stays for callers that need one sentence.
3. RESULT lines (a background task finished, a held step done, a reminder deleted) go out without paths, ids,
 commits, branches, receipts, test names and ASCII state words (untech); tenthlegion.log and the Agent panel keep the full line.
4. TOLD lines (a promise's later time, a review's later time, a question for him, his blocked channel) go out without
 the same ids, a sentence leaning on one dropped so the rest still reads (smooth); kept instead: a block whose own
 words say he is not needed (and its close), a question asking him to run a command, a later
 time already gone or told for the same piece within MOVED_WINDOW_S (tidy for the promise keeper).
5. Everything else (results, what only he can do, his blocked channels, reminders) goes out unchanged. A line this
 module does not know is pushed: the filter never swallows a result.

report does the same for the report of a dispatched job that ended abnormally: one the patrol takes up by itself is
kept, and so is a usage limit. The job record (Agent panel) keeps the full
report either way. Lines are recognized by the very language-pack templates that wrote them, so a language switch or a
reworded template keeps working. Called only from the service's worker threads, never on the web event loop.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import i18n, localtz
from .config import STATE_DIR, log, read_json, write_json

PROCESS = ("server.gov.held_start", "server.gov.room", "server.gov.paused", "server.gov.parked",
           "server.overseer.late", "server.overseer.restored", "server.overseer.damaged",
           "server.publicgate.notice_head", "server.patrol.pushed", "server.patrol.handed_back", "server.patrol.done",
           "server.pending.resumed", "server.liveness.resumed", "server.net.job_held", "server.net.job_resumed",
           "server.account.resumed", "server.account.ask", "server.scheduled.fired", "server.scheduled.rebased",
           "server.standing.many_rounds", "server.tokens.hold", "server.tokens.worse", "server.remind.resurrected",
           "server.blocked.redeleted", "server.draft.gmail_again", "server.backlog.stalled",
           # 2026-12-21 sweep: what the governor, pending, later, checkpoints and the job panel say about their own work
           "server.gov.overdue_line", "server.gov.heavy_line", "server.gov.unhold_line", "server.gov.requeued",
           "server.gov.revoke_line", "server.gov.emergency_line", "server.gov.front_line", "server.gov.gate_told",
           "server.governor.throttled", "server.governor.ended_frozen", "server.pending.same_question",
           "server.pending.decide", "server.pending.release", "server.pending.entrusted", "server.pending.authorized",
           "server.pending.decide_again", "server.pending.decide_held",
           "server.pending.not_yet", "server.pending.unproven", "server.pending.checked", "server.pending.defer_failed",
           "server.progress.paused", "server.later.later", "server.later.scheduled", "server.dispatch.pace_nudge",
           "server.dispatch.rename_queued", "server.overseer.stuck", "server.looks.again", "server.looks.broken", "server.looks.cap", "server.looks.cap_final",
           "server.pending.gone", "server.pending.promo_never", "server.tokens.go")
FAILURE = ("server.pending.duty_failed", "server.pending.duty_stuck", "server.pending.stuck",
           "server.pending.unproven_stuck", "server.dispatch.pending_lost", "server.patrol.no_session",
           "server.autopush.notice_head", "server.account.resume_failed", "server.scheduled.failed",
           "server.standing.start_fail", "server.longrun.give_up", "server.blocked.remind_failed",
           "server.blocked.undelete", "server.blocked.redelete_failed", "server.remind.not_deleted",
           "server.draft.outlook_failed", "server.draft.gmail_failed", "server.backlog.stuck",
           "server.autoupdate.dev_failed", "server.autoupdate.mac_failed", "server.autoupdate.tf_failed",
           "server.heartbeat.step_failed")
FAILED_MARKS = ("\u274c", "\u26a0\ufe0f", "\u26a0")      # the longrun icons of a failed or lost task
RESULT = ("server.longrun.line", "server.pending.done", "server.pending.duty_done", "server.pending.checked_done",
          "server.pending.done_elsewhere", "server.blocked.deleted", "server.blocked.no_login", "server.blocked.recovered")
TOLD = ("server.looks.moved", "server.blocked.tell", "server.promise.late", "server.promise.late_nobody", "server.promise.fix_at", "server.promise.stuck",
        "server.promise.stuck_now", "server.pending.ask_you", "server.pending.ask_many", "server.pending.answer")
VARYING = {"project", "label", "step", "title", "job", "n", "max", "id", "seq", "tries", "nxt_id", "mins", "mb"}
CAUSE_WINDOW_H = float(os.environ.get("TENTHLEGION_QUIET_WINDOW_H") or 12)
HELD_MAX = 2_000_000          # bytes of held.jsonl kept before the older half is dropped
TECH = re.compile(r"[\uff08(][\x00-\x7f]{3,}?[\uff09)]|`[^`]*`|(?:~|/Users|/private|/tmp|/opt)/[^\s\uff0c\u3002\uff1b\uff09)]+"
                  r"|(?:\B\.claude/|\b(?:tenthlegion|tests|dev|skills|context|reference)/)[\w./-]+"
                  r"|\b[QPRS]\d{8}-\d{4,6}(?:-[0-9a-f]{4})?\b"            # merge / pending / round / scheduled receipts
                  r"|\b(?:fix|feat|hotfix|chore|refactor|docs|release|wip-backup)/[A-Za-z0-9_./-]+"  # a branch such as fix/fence-anchor-ac67
                  r"|\b\d{6}-[0-9a-f]{4}\b"                                   # a job's short number such as 010024-4ebc
                  r"|\b[a-z][a-z0-9]*-[0-9a-f]{6}\b"                             # a branch such as daily-231b27
                  r"|\b\d{1,2}\.[a-z][a-z_]*(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_.])"             # a test unit such as 7.fence_cases
                  r"|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"  # a commit such as b3691efe
                  r"|\bC\d{3,4}\b"                                            # a review checkpoint such as C207
                  r"|\b[\w-]+(?:\.[\w-]+)*\.(?:py|jsonl?|md|js|css|swift|sh|txt|log|png|jpe?g|pdf)\b"  # a file name
                  r"|\bJ\d{8}-\d{6}-[0-9a-f]{4}\b|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\bclaude\s+--resume\s+\S+")
RESUME = re.compile(r"\n[^\n]*--resume\b[^\n]*")
_lock = threading.Lock()


def home() -> Path:
    return Path(os.environ.get("TENTHLEGION_QUIET_DIR") or STATE_DIR / "quiet")


@functools.lru_cache(maxsize=256)
def _rx(template: str):
    """A start-anchored regex for one template: its literal text escaped, each {field} a lazy group."""
    out, seen, pos = [], set(), 0
    for m in re.finditer(r"\{(\w+)(?:[:!][^{}]*)?\}", template):     # {retry:%H:%M} is a field too
        out.append(re.escape(template[pos:m.start()]))
        name = m.group(1)
        out.append(f"(?P<{name}>.*?)" if name not in seen and name.isidentifier() else ".*?")
        seen.add(name)
        pos = m.end()
    out.append(re.escape(template[pos:]))
    return re.compile("".join(out), re.S)


def classify(text: str):
    """(kind, key, fields) for TEXT: kind "process", "failure" or "push"."""
    body = (text or "").lstrip()
    bare = re.sub(r"^[^\w\s\[\uff08(\u300c]+\s*", "", body)      # a question sent with a mark before it (a pin)
    for kind, keys in (("process", PROCESS), ("failure", FAILURE), ("result", RESULT), ("told", TOLD)):
        for key in keys:
            for code in i18n.LANGS:            # a line written before a language switch is still known
                tpl = i18n.t(key, code)
                if tpl == key or not tpl.strip():
                    continue
                m = _rx(tpl.rstrip()).match(body) or (kind == "told" and _rx(tpl.rstrip()).match(bare))
                if m:
                    return kind, key, {k: v for k, v in m.groupdict().items() if v is not None}
    return "push", "", {}


def cause(key: str, fields: dict, text: str) -> str:
    """What makes two failures the same: the template and its non-varying fields (digits and ids left out)."""
    parts = [key] + [f"{k}={fields[k]}" for k in sorted(fields) if k not in VARYING]
    if key == "server.autopush.notice_head":
        parts.append(text)
    raw = re.sub(r"[0-9a-f]{6,}|\d+", "#", "\n".join(parts))
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def plain(text: str) -> str:
    """One line without technical detail: the first non-empty line, code spans and ASCII-only brackets taken out."""
    first = next((l for l in (text or "").splitlines() if l.strip()), "")
    return untech(first)


def untech(text: str) -> str:
    """TEXT without technical detail (code spans, ASCII-only brackets, paths, job and session ids, resume commands), and
 without what pointed at them (a 'results in' left with nothing after it, an empty bracket, a doubled separator)."""
    out = re.sub(i18n.heard("patterns.quiet.dangling"), "", TECH.sub("", text or ""))
    out = re.sub(r"(?<=[\s\uff08(])@\s*(?=[\s\uff09)\uff0c,\u3002]|$)", "", out)     # 'branch @ commit' with both gone
    out = re.sub(r"[\uff08(]\s*[\uff09)]", "", out)
    out = re.sub(r"(?<=[\uff08(\u3001\uff0c])\s+|[ \t]+(?=[\uff0c\u3002\uff1b\uff1a\uff09)])", "", out)     # space left before a mark
    out = re.sub(r"\s*([\uff1b;\uff0c,])\s*(?=[\uff1b;\uff0c,\u3002]|$)", "", out, flags=re.M)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def conclude(key: str, text: str) -> str:
    """One sentence for a failure line: what failed (its first line, or its first item when the first line is only a
 heading,) and that it is not his to handle."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    items = [untech(re.sub(r"^\d+[.)]\s*", "", l)) for l in lines[1:] if re.match(r"\d+[.)]\s", l)]
    if key == "server.autopush.notice_head" and items:
        return i18n.t("server.quiet.autopush", n=len(items), first=items[0][:120])
    line = untech(lines[0]) if lines else ""
    if line.rstrip().endswith(("\uff1a", ":")) and len(lines) > 1:
        line = line.rstrip()[:-1].rstrip() + "\uff1a" + (items[0] if items else untech(lines[1]))
    return i18n.t("server.quiet.self", line=line.rstrip("\u3002. ")) if line else ""


def keep(text: str, source: str, kind: str, key: str = "", why: str = "") -> None:
    """Record a line that did not go to the chat: held.jsonl (read by `list`) and tenthlegion.log."""
    log.info("quiet: kept off the chat (%s, %s%s): %s", source, kind, f", {why}" if why else "", (text or "")[:300])
    rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source, "kind": kind, "key": key, "why": why, "text": text}
    path = home() / "held.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            if path.exists() and path.stat().st_size > HELD_MAX:
                lines = path.read_text(encoding="utf-8").splitlines()
                path.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        log.exception("quiet: held log not written")


def first_time(sig: str, now: float | None = None) -> bool:
    """True the first time cause SIG is seen within CAUSE_WINDOW_H (and records it)."""
    now = time.time() if now is None else now
    path = home() / "causes.json"
    with _lock:
        seen = {k: v for k, v in (read_json(path, {}) or {}).items() if now - v < CAUSE_WINDOW_H * 3600}
        fresh = sig not in seen
        if fresh:
            seen[sig] = now
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, seen)
        except OSError:
            log.exception("quiet: cause record not written")
    return fresh


MOVED_WINDOW_S = 300           # one later time per finished piece within this window (34: three in one second)
_moved: dict = {}               # (title, stage) -> when its later time was last told
_unasked: dict = {}             # channel of a block whose own words say he is not needed -> when it was held
SENTENCE = re.compile(r"[^\u3002\uff1b\uff1f\uff01;\n]*(?:[\u3002\uff1b\uff1f\uff01;\n]|$)")


def clauses(sent: str) -> list:
    """SENT cut at its commas, never inside brackets (a side note in brackets stays with its clause)."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(sent):
        depth += ch in "\uff08(\u300c" and 1 or (ch in "\uff09)\u300d" and -1 or 0)
        if ch in "\uff0c," and depth <= 0:
            parts.append(sent[start:i + 1])
            start = i + 1
    return parts + [sent[start:]] if sent[start:] else parts


@functools.cache
def _not_needed():
    return re.compile(i18n.heard("patterns.blocked.not_needed"), re.I)


def smooth(text: str) -> str:
    """TEXT without technical detail that still reads: an id in brackets is a side note and goes alone (untech); a
 clause leaning on a bare id, path or file goes, and its whole sentence when that is the sentence's first clause,
 keeping the line's lead-in up to a colon (54: "fixed <> merged by <> into main; the live service
 runs <>," read as nonsense)."""
    out, cut_short = [], False
    for sent in SENTENCE.findall(text or ""):
        kept = []
        for n, part in enumerate(clauses(sent)):
            bare = re.sub(r"[\uff08(][^\uff08\uff09()]*[\uff09)]", "", part)
            hit = TECH.search(bare)
            if not hit:
                kept.append(part)
                continue
            cut_short = True
            lead = bare[:hit.start()]
            head = max(lead.rfind("\uff1a"), lead.rfind(":"))
            if head >= 0 and not out and (n == 0 or kept):     # the line's own lead-in ("...done:") stays
                kept.append(part[:part.find(lead[head:]) + 1])
                break
            if n == 0:
                kept = []
                break
        if kept:
            out.append("".join(kept))
    line = untech("".join(out))
    if not cut_short:
        return line or untech(text)
    line = re.sub(r"[\uff0c,\uff1a:]\s*(?=[\u3002\uff1b;]|$)", "\u3002", line, flags=re.M)   # left with nothing after it
    line = line.strip()
    if line and "\n" not in line and not re.search(r"[\u3002\uff01\uff1f.!?\uff09)\u300d\u300f]$", line):
        line += "\u3002"                       # a one-line sentence cut short still ends as one
    return line or untech(text)


def past(at: str, now: float) -> bool:
    """Does the clock time in AT lie before NOW on his clock, the same day (a later time already gone)?"""
    m = re.search(r"(?:(\d{1,2})/(\d{1,2})\s*)?(\d{1,2}):(\d{2})", at or "")
    if not m:
        return False
    from datetime import datetime
    t = datetime.fromtimestamp(now, localtz.zone())
    mon, day = (int(m.group(1)), int(m.group(2))) if m.group(1) else (t.month, t.day)
    return (mon, day, int(m.group(3)), int(m.group(4))) < (t.month, t.day, t.hour, t.minute)


def told(key: str, fields: dict, text: str, source: str, now: float):
    """A TOLD line as it reaches him, or None when it is kept: a block that says itself he is not needed, a question
 asking him to run a command, a later time already gone or told for the same piece."""
    if key == "server.blocked.tell" and _not_needed().search(fields.get("reason", "") + text):
        _unasked[fields.get("channel", "").strip()] = now
        keep(text, source, "process", key, why="its own words say he is not needed")
        return None
    if key.startswith("server.pending.") and re.search(i18n.heard("patterns.quiet.his_command"), text):
        keep(text, source, "process", key, why="asks him to run a command: Tenth Legion decides")
        return None
    if key == "server.looks.moved":
        piece = (fields.get("title", "").strip(), fields.get("stage", "").strip())
        if past(fields.get("at", ""), now) or now - _moved.get(piece, -1e9) < MOVED_WINDOW_S:
            keep(text, source, "process", key, why="a later time already gone or already told for this piece")
            return None
        _moved[piece] = now
    return smooth(text) or text


def gate(text: str, source: str = "", now: float | None = None):
    """The text to push for a proactive line, or None when it stays off the chat (kept in the held log)."""
    kind, key, fields = classify(text)
    if kind == "push":
        return text
    if kind == "result" and key == "server.longrun.line" and fields.get("get", "").strip() in FAILED_MARKS:
        keep(text, source, "failure", key, why="a background task that failed is taken up by Tenth Legion")
        return None
    now = time.time() if now is None else now
    if kind == "told":                      # a later time or a question for him goes out, without ids (12/21 replay)
        return told(key, fields, text, source, now)
    for c in [c for c, at in _unasked.items() if now - at > 86400]:
        _unasked.pop(c, None)
    if kind == "result" and any(c and c in text for c in _unasked):     # the close of a block he never heard of
        keep(text, source, "process", key, why="closes a block that was never his")
        return None
    if kind == "result":                    # a result goes out, without the paths and ids the panel keeps
        out = smooth(text)
        if out != text:
            log.info("quiet: result told without detail (%s): %s", source, (text or "")[:300])
        return out or text
    if kind == "process":
        keep(text, source, kind, key)
        return None
    first_time(cause(key, fields, text), now)        # its cause stays on record for `list`
    keep(text, source, kind, key, why="Tenth Legion handles it; only a step of his own is told")
    return None


def tidy(text: str) -> str:
    """TEXT as it may reach him when it must reach him (a promise's later time, a question): ids taken out when it is a
 TOLD line, anything else unchanged."""
    kind, key, fields = classify(text)
    return told(key, fields, text, "promises", time.time()) or "" if kind == "told" else text


def report(job: dict, text: str, now: float | None = None):
    """The chat text for the report of an ended dispatch job, or None. A finished job's report goes out unchanged, a
 stopped one without its session and resume command; an abnormal end the patrol takes up is kept; an account switch
 is kept (the job goes on by itself in a new session of the account signed in now, dispatch.rehome); a usage limit is
 told once per AI and window, as one plain sentence."""
    import liveness             # tenthlegion/dispatch on sys.path (ops imports dispatch first)
    why = liveness.end_reason(job)
    if not why:
        return RESUME.sub("", text) if job.get("status") in ("failed", "aborted") else text
    if why[0] == "account":
        keep(text, "dispatch", "process", "account", why="goes on by itself on the account signed in now")
        return None
    if why[0] == "quota":                   # the plan warnings tell him; a stopped job is Tenth Legion's
        first_time(hashlib.sha1(f"quota:{owner(job)}".encode()).hexdigest()[:16], now)
        keep(text, "dispatch", "failure", "quota", why="usage limit: continued once it is back or on another AI")
        return None
    keep(text, "dispatch", "process", why[0], why="the patrol takes it up")
    return None


def owner(job: dict) -> str:
    """The AI whose session JOB ran in (Claude Code when no other adapter recorded it)."""
    try:
        import ai
        rec = ai.store.session(job.get("session") or job.get("resume") or "") or {}
    except Exception:           # noqa: BLE001 an unreadable record is Claude's own
        rec = {}
    return str(rec.get("provider") or "claude")


def held(limit: int = 30) -> list:
    path = home() / "held.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    return [json.loads(l) for l in lines if l.strip()]


if __name__ == "__main__":
    import sys
    n = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[1] == "list" else 30
    for r in held(n):
        print(f"{r['at']}  {r['source']:<10} {r['kind']:<8} {(r.get('why') or ''):<28} {r['text'][:160]!r}")
