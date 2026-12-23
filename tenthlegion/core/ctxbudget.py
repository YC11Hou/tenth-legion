#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""What a compaction must never lose (no tokens wasted, and not the smallest loss of function:
an agent that cannot see its context will not do).

A long session is compacted by the CLI (a dispatched job at ~367K tokens, measured) and its first message, the task
as he gave it, is then only what the summary says about it. One hook, `ctxbudget.py hook [PART]`, merged into every
agent (inbox.hook_settings) and chat lane (claude.chat_settings):
1. PreCompact tells the summary what to keep and writes the whole record (every message of his, every note the agent
 wrote, files changed, last to-do list) to STATE/compact/<session>.md, so nothing has to be taken from the summary.
2. SessionStart after a compaction puts back, word for word and from the records: the task, the tasks of the jobs this
 one continues, every later message of his (also one that never reached a job that stopped), the acceptance
 checklist, what the supervisor sent back, files changed, the to-do list and the agent's notes (12/16: of the last five
 alone, steps finished early were lost in three live jobs), with the paths
 of the full record and the raw transcript.
 The requirements and standing preferences sit in the system prompt, which a compaction records anew.
3. SessionStart on a resume: until that next compaction the CLI goes on sending the system prompt it recorded when the
 session began (2.1.351, --system-prompt-snapshot), so a job going on in an older session did not see its own
 checklist, key and requirements. own_note hands over what its note says and the recorded one does not. Sending a
 new system prompt instead would write the whole history to the cache again.
The CLI cuts one hook's output to a 2 KB preview past ~10,000 characters (measured 2026-12-16), so PARTS entries each
return one numbered piece.
4. env: the window is pinned for every dispatched agent. The CLI compacted most of them at ~367K but, on the same day
 and version, let others run to 500-965K (2026-12-15: 1,387 calls past 370K, a quarter of the day's tokens). Pinned
 at the point most already had, and no lower: below it a compaction costs more than it saves
 (dev/plan/2026-12-16-token-budget.md). Chat lanes compact between turns
 (chat.COMPACT_AT; the main session too since 12/16, it had no rule and reached 656K); CHAT_WINDOW is their ceiling.
Switches: `tokens.py switch keep|window off`. Python 3.9, stdlib only; a failure
never stops a session.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home, tokens  # noqa: E402

WINDOW = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "400000"}     # the CLI compacts ~33K before it
CHAT_WINDOW = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "500000"}   # ~467K, above chat.COMPACT_AT: only a turn that never pauses meets it
PART, PARTS = 9_300, 8
TASK_MAX, EARLIER_MAX, SAID_MAX, NOTE_MAX = 14_000, 6_000, 2_500, 4_000   # characters put back of one text of each kind, once the whole does not fit
CHAIN_DEPTH, NEAR, OLDER_MAX = 30, 3, 1_500    # a job chain of one session (12/18: 17 jobs, the 3 nearest alone came back); older tasks head and tail
CHAT_KEEP, NOTES_ALL, FILES_KEEP = 12, 24_000, 60
ENVELOPE = re.compile(r"^Conversation info \(untrusted metadata\):\n```json\n.*?\n```\n\n", re.S)
HEADER = re.compile(r"Conversation info \(untrusted metadata\):\n```json\n(.*?)\n```\n\n", re.S)
OWN = "## This session goes on with a new job,"
WRITES = ("Edit", "Write", "MultiEdit", "NotebookEdit")
KEEP = """Keep all of this in the summary, in the language it was written in:
1. The goal of the task and every requirement, limit and correction the user gave, quoted word for word.
2. The complete list of steps: what is done (with file paths, commit ids, queue receipts, measured numbers), what is
   not done yet, and the step in progress with the exact next action.
3. Decisions already made and why, approaches that failed and must not be tried again, and every file, date, number or
   source found to be outdated or wrong, by name, with what holds instead.
4. Anything running in the background and how to read its result; worktree, branch and file paths in use."""


def env(chat=False, spared=0) -> dict:
    """What every dispatched agent's (CHAT: every chat lane's) environment gets on top; {} with the part switched off.
 SPARED: tokens its opening carries less than usual. The window shrinks by the same, so the room to work stays exactly
 as it was; left alone, a lighter opening only fills up with more history and a call costs nearly the same."""
    if not tokens.on("window"):
        return {}
    return {k: str(int(v) - spared) for k, v in (CHAT_WINDOW if chat else WINDOW).items()}


def merge(hooks, python) -> dict:
    """HOOKS (a --settings hooks table) plus this module's entries."""
    def cmd(*args):
        return {"type": "command", "timeout": 30, "command": " ".join([json.dumps(python), json.dumps(str(Path(__file__).resolve())), "hook", *args])}
    hooks.setdefault("PreCompact", []).append({"hooks": [cmd()]})
    hooks.setdefault("SessionStart", []).append({"matcher": "compact|resume", "hooks": [cmd(str(i)) for i in range(1, PARTS + 1)]})
    return hooks


def _cut(text, n) -> str:
    """TEXT whole, or its head and tail with the gap named: a requirement often stands at the end."""
    text = (text or "").strip()
    return text if len(text) <= n else f"{text[:n * 2 // 3]}\n[... {len(text) - n} characters left out here, whole in the full record ...]\n{text[-(n // 3):]}"


def _texts(message) -> str:
    c = (message or {}).get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text") or "" for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


def read(transcript) -> dict:
    """{"said": his typed messages, "notes": what the agent wrote, "files": paths it changed, "todo": its last list}."""
    out = {"said": [], "came": [], "notes": [], "files": [], "todo": []}
    with open(transcript, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("isMeta") or r.get("isSidechain") or r.get("isCompactSummary"):
                continue
            text = _texts(r.get("message")).strip()
            if r.get("type") == "user" and text and not text.startswith(("<command-name>", "<local-command", "/compact")):
                out["said"].append(ENVELOPE.sub("", text))
                out["came"].append(text)
            elif r.get("type") == "assistant":
                if text:
                    out["notes"].append(text)
                for b in r["message"].get("content") or []:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    arg = b.get("input") or {}
                    path = arg.get("file_path") or arg.get("notebook_path")
                    if b.get("name") in WRITES and path:
                        out["files"] = [f for f in out["files"] if f != path] + [path]
                    elif b.get("name") == "TodoWrite" and arg.get("todos"):
                        out["todo"] = [f"[{t.get('status')}] {t.get('content')}" for t in arg["todos"]]
    return out


def _marks() -> tuple:
    """How a chat message's envelope opens its ledger (whole / changes only) and its memory notes (chat.envelope)."""
    from core import i18n
    full = i18n.t("prompts.overseer.note_full", at="\x00").split("\x00")
    delta = i18n.t("prompts.overseer.note_delta", at="\x00").split("\x00")
    return full, delta, i18n.t("prompts.memsync.note_head").split("\n")[0][:12]


def came_parts(text, marks=None) -> tuple:
    """(when, [(kind, paragraph)]) of one chat message as it came in: its envelope header gone, but for its time, device
 and spoken input; kind is 'full' / 'delta' (the ledger, whole or only its changes), 'shared' (memory notes) or
 'text' (his words and everything else)."""
    (full, delta, shared) = marks or _marks()
    when = ""
    m = HEADER.search(text)
    if m:
        with contextlib.suppress(ValueError, AttributeError):
            h = json.loads(m.group(1))
            dev = h.get("device") if isinstance(h.get("device"), dict) else {}
            tags = [h.get("timestamp"), dev.get("form") or h.get("channel"), h.get("input") if h.get("input") != "typed" else ""]
            when = " · ".join(str(x) for x in tags if x)
        text = text[:m.start()] + text[m.end():]
    out, kind = [], "text"
    for para in text.split("\n\n"):
        if para.startswith(full[0]) and full[1] in para.split("\n")[0]:
            kind = "full"
        elif para.startswith(delta[0]) and delta[1] in para.split("\n")[0]:
            kind = "delta"
        elif para.startswith(shared):
            kind = "shared"
        elif para.startswith("[") or kind == "text":
            kind = "text"
        out.append((kind, para))
    return when, out


ROW = re.compile(r"^(M\d+) \[")


def slim(came) -> tuple:
    """His messages for the put-back, and the ledger as last given. Each message keeps his words and their time; memory
 notes go (the system prompt is recorded anew at a compaction and holds them), and so do ledgers up to the newest
 whole one, which is returned whole instead; when that one was cut at FULL_MAX, followed by the latest line of every
 matter only an earlier ledger still showed (left out of a whole one otherwise means ended). A message is (its time, its words); the last one keeps its
 envelope header whole, as an auto-compaction mid-turn leaves no later copy of it in the call."""
    marks = _marks()
    parts = [came_parts(t, marks) for t in came]
    last = max((i for i, (_, ps) in enumerate(parts) if any(k == "full" for k, _ in ps)), default=-1)
    said, older, whole = [], {}, []
    for i, (when, ps) in enumerate(parts):
        keep = []
        for k, p in ps:
            if k == "text" or (k == "delta" and i > last):
                keep.append(p)
            elif k == "full" and i == last:
                whole.append(p)
            elif k in ("full", "delta"):
                older.update((m.group(1), x) for x in p.splitlines() for m in [ROW.match(x)] if m)
        head = HEADER.search(came[i]) if i == len(came) - 1 else None
        said.append((head.group(0) if head else f"({when}) " if when else "", "\n\n".join(keep).strip()))
    from core import i18n
    cut = i18n.t("server.overseer.cut", n="\x00").split("\x00")
    if not any(x.startswith(cut[0]) and x.endswith(cut[-1]) for p in whole for x in p.splitlines()):
        return said, whole                           # whole, not cut: a matter it leaves out has ended
    shown = {m.group(1) for p in whole for x in p.splitlines() for m in [ROW.match(x)] if m}
    return said, whole + [x for n, x in older.items() if n not in shown]


def _job(j, title, n) -> list:
    out = [f"## {title}", _cut(j.get("prompt"), n)]
    for i, f in enumerate(j.get("followups") or [], 1):
        late = "" if f.get("delivered") else " [this one had not reached the agent yet]"
        out.append(f"Follow-up {i} ({str(f.get('at') or '')[5:16]}){late}: {_cut(f.get('text'), SAID_MAX if n < 10**6 else n)}")
    return out


def fresh(text, seen) -> list:
    """The lines of TEXT not in SEEN yet, noted there; a heading said before comes again above a line that is new."""
    out, heads = [], []
    for x in (text or "").splitlines():
        k = "".join(x.split())
        if k and k not in seen:
            seen.add(k)
            out += heads + [x.rstrip()]
            heads = []
        elif k:
            heads = [x.rstrip()] if k[-1] in ":\uff1a" else heads
    return out


def once(jobs) -> list:
    """JOBS, oldest first, each line in the newest text that says it: a chain's prompts repeat each other, a hand-over's
 opening most of all, and the repeats had pushed other lines out (12/22: ten rules of one job)."""
    seen, out = set(), []
    for j in reversed(jobs):
        fups = [dict(f, text="\n".join(fresh(f.get("text"), seen))) for f in reversed(j.get("followups") or [])]
        out.insert(0, dict(j, prompt="\n".join(fresh(j.get("prompt"), seen)), followups=[f for f in reversed(fups) if f["text"]]))
    return out


def job_block(job, earlier=(), big=False, dropped=0) -> list:
    """The records of a dispatched JOB that its session needs back, with the jobs it continues before it: the NEAR
 nearest at EARLIER_MAX, older ones at OLDER_MAX, DROPPED oldest only named."""
    whole = 10 ** 6
    out = [f"## {dropped} still earlier jobs of this chain are in the full record"] if dropped else []
    for i, e in enumerate(earlier):
        n = whole if big else EARLIER_MAX if i >= len(earlier) - NEAR else OLDER_MAX
        out += _job(e, f"The earlier job this one continues ({e.get('id')}): its task still holds", n)
    out += _job(job, "The task, as it was given (a later follow-up wins over an earlier line)", whole if big else TASK_MAX)
    sup = job.get("supervise") or {}
    if sup.get("criteria"):
        out += ["## Acceptance checklist"] + [f"{i}. {c}" for i, c in enumerate(sup["criteria"], 1)]
    back = next((r for r in reversed(sup.get("rounds") or []) if r.get("verdict") == "continue" and r.get("missing")), None)
    if back:
        out += ["## Sent back by the supervisor last time for"] + [f"- {m}" for m in back["missing"]]
    return out


def work_block(w, big=False, room=NOTES_ALL) -> list:
    """What the transcript itself says was done; the agent's own notes, newest first to fit into ROOM characters."""
    out = []
    if w["files"]:
        out += ["## Files changed in this session, latest last"] + (w["files"] if big else w["files"][-FILES_KEEP:])
    if w["todo"]:
        out += ["## The to-do list as it last stood"] + w["todo"]
    notes, left = [], min(room - sum(len(t) + 1 for t in out), NOTES_ALL)
    for t in reversed(w["notes"]):
        t = t if big else _cut(t, NOTE_MAX)
        left -= len(t) + 3
        if left < 0 and notes and not big:
            break
        notes.insert(0, f"- {t}")
    if notes:
        gone = len(w["notes"]) - len(notes)
        out += ["## What you wrote, latest last" + (f" ({gone} earlier ones are in the full record)" if gone else "")] + notes
    return out


def recorded(transcript) -> str:
    """The system prompt the CLI recorded for this session and sends on every resume; "" when it keeps none."""
    last = ""
    with open(transcript, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if '"prompt_snapshot"' in line:
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    a = json.loads(line)["attachment"]
                    last = "\n".join(a.get("systemPrompt") or []) or last if a["type"] == "prompt_snapshot" else last
    return last


def news(note, known) -> list:
    """The lines of NOTE that stand nowhere in KNOWN, under their paragraph's first line; a paragraph that opens
 differently is given whole, so a checklist is never missing the items an older one happened to share."""
    def flat(x):
        return re.sub(r"^\s*\d+\.\s|\s", "", x)
    have, out = {flat(x) for x in known.splitlines()}, []
    for para in note.split("\n\n"):
        rows = [x for x in para.splitlines() if x.strip()]
        new = [x for x in rows if flat(x) not in have]
        if new:
            out += rows if new[0] == rows[0] else [rows[0][:300]] + new
    return out


def _untraced(known) -> str:
    """KNOWN with its preferences worded as worker_note words them now, so an older session is not handed them all again."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "preferences"))
    import pref_service
    return pref_service.untraced(known)


def own_note(dispatch, job, transcript) -> list:
    """What JOB was told that the older session it goes on in does not know; [] in a session it opened itself."""
    try:
        known = recorded(transcript)
        if not known or (job.get("key") and job["key"] in known):
            return []
        rows = news(dispatch.worker_note(job), known + "\n" + _untraced(known))
    except Exception as e:                           # noqa: BLE001 (the rest is put back all the same)
        print(f"ctxbudget: {type(e).__name__}: {e}", file=sys.stderr)
        return []
    return rows and [f"{OWN} {job['id']}. The system prompt was recorded when this session began, for an earlier job; below is what is "
                     "new or different now, and it wins: the earlier job's key, acceptance checklist and list of agents at work no longer hold."] + rows


def given(job_id, transcript) -> bool:
    """own_note already stands in the context: handed over on an earlier resume of this job."""
    with open(transcript, encoding="utf-8", errors="ignore") as fh:
        return any(f"{OWN} {job_id}." in line and '"attachment"' in line for line in fh)


def record_path(session) -> Path:
    return home.state("compact") / f"{re.sub(r'[^A-Za-z0-9-]', '', str(session))}.md"


def gather(payload, environ, big=False) -> str:
    """The text put back; BIG = the full record, nothing cut."""
    name = environ.get("DISPATCH_JOB")
    try:
        w = read(payload["transcript_path"])
    except OSError:                                  # a fork compacted before its file exists: the records still hold the task
        w = {"said": [], "came": [], "notes": [], "files": [], "todo": []}
    if name:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dispatch"))
        import dispatch                              # its reader: the record on disk holds codes
        job = dispatch.read_job(name)
        earlier = dispatch.chain(job, depth=CHAIN_DEPTH)
        body = job_block(job, earlier, True)
        room, cut = PART * (PARTS - 2), 0
        if not big and len("\n".join(body)) > room:
            *earlier, job = once(earlier + [job])
            body = job_block(job, earlier, True)
        while not big and len("\n".join(body)) > room:   # only what cannot fit whole is shortened, then the oldest named
            body = job_block(job, earlier[cut:], dropped=cut)
            if cut >= len(earlier) - NEAR:
                break
            cut += 1
    else:
        said, ledger = slim(w["came"][-CHAT_KEEP:]) if not big and tokens.on("slim") else \
            ([("", t) for t in (w["said"] if big else w["said"][-CHAT_KEEP:])], [])
        body = ["## The latest messages of this conversation as they came in, oldest first (ones already answered need no "
                "second answer)"] + [f"{i}. {when}{t if big else _cut(t, SAID_MAX)}" for i, (when, t) in enumerate(said, 1)]
        if ledger:
            body += ["## The overseer ledger as last given with those messages (newest whole one; after it, matters only "
                     "an earlier one still showed); a later message's ledger wins"] + ledger
    if big:
        return "\n".join([f"# Session {payload.get('session_id')}"] + body + work_block(w, True) + ["## Every message received"] + w["said"])
    head = ["From the records, word for word; it wins over the summary. Go on with the step in progress: do not start over, do not redo what is done.",
            f"Anything missing here: the full record is {record_path(payload.get('session_id'))}, the raw transcript with every "
            f"command output is {payload['transcript_path']} (grep it, do not read it whole)."]
    return "\n".join(head + body + work_block(w, room=PART * (PARTS - 1) - sum(len(t) + 1 for t in head + body)))


def pieces(text) -> list:
    """TEXT in at most PARTS pieces of PART characters, broken at line ends where one is near."""
    out = []
    while text and len(out) < PARTS:
        if len(out) == PARTS - 1:
            text = _cut(text, PART - 100)
        end = len(text) if len(text) <= PART else max(text.rfind("\n", PART // 2, PART), 0) or PART
        out.append(text[:end])
        text = text[end:].lstrip("\n")
    return out


def hook(part=None, stdin=sys.stdin, environ=os.environ) -> str:
    try:
        payload = json.load(stdin)
        if not tokens.on("keep"):
            return ""
        if payload.get("hook_event_name") == "PreCompact":
            path = record_path(payload["session_id"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(gather(payload, environ, big=True), encoding="utf-8")
            return KEEP
        if payload.get("hook_event_name") == "SessionStart" and payload.get("source") == "compact" and part:
            rows = pieces(gather(payload, environ))
            return f"[After the compaction, part {part} of {len(rows)}; read the parts in number order]\n{rows[part - 1]}" if part <= len(rows) else ""
        if payload.get("hook_event_name") == "SessionStart" and payload.get("source") == "resume" and part and environ.get("DISPATCH_JOB"):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dispatch"))
            import dispatch
            job, path = dispatch.read_job(environ["DISPATCH_JOB"]), payload["transcript_path"]
            rows = [] if given(job["id"], path) else pieces("\n".join(own_note(dispatch, job, path)))
            return f"[Part {part} of {len(rows)}; read the parts in number order]\n{rows[part - 1]}" if part <= len(rows) else ""
    except Exception as e:                           # noqa: BLE001 (the summary alone still carries the session)
        print(f"ctxbudget: {type(e).__name__}: {e}", file=sys.stderr)
        if not part:
            return KEEP
    return ""


if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"]:
        print(hook(int(sys.argv[2]) if len(sys.argv) > 2 else None), end="")
    else:
        print(__doc__)
