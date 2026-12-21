#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Draft check: drafts Tenth Legion wrote follow the matter, and go once they are sent, replaced or settled.

(the reminder check's rule applied to
mail). Three stale drafts sat in Gmail's Drafts: an older version Outlook had since replaced, an empty reply
(the real one went out from Outlook) and an empty old reply. Where they came from (Envelope Index +.emlx
headers):
 a. Gmail is linked to the Outlook mailbox both ways (mail to the Outlook address, Outlook sent items and Outlook
 drafts show in Gmail 3-4 min later as `Delivered-To: <gmail>` with Outlook's own Message-ID; the reply
 draft came in). It is not a snapshot: deleting that copy in Gmail deletes the Outlook draft itself. The main session once deleted the Gmail copy by Apple Mail and with it the real Outlook draft (the
 one a timed dispatch sends later) was in Deleted Items; this job moved it back to Drafts (unchanged, read back). The copy's body in Apple Mail lags behind Outlook (it showed an older wording), which is why
 it looked stale. The link is his account setting and stays; such a copy is never deleted from the Gmail side, only
 its Outlook draft by the Outlook rules (the copy follows).
 b. Apple Mail's own compose window: an agent ran AppleScript `reply m with opening window` on the Gmail copy of
 a notice mail and the window it left saved an empty reply into Gmail's Drafts. Rule 8 below denies
 composing in Apple Mail by AppleScript at the source; mail is written only through the mail MCP (Graph).

1. Ledger (Outlook, only Tenth Legion's own): a PostToolUse hook on the mail MCP's create / reply / update tools, in every
 dispatched agent and chat lane, records the draft id and the time Tenth Legion last wrote it (`touched_at`). Drafts made
 before the ledger are adopted once by `adopt` (their id stands in a Claude Code transcript's mail tool call).
2. Outlook rules, read through the mail MCP itself: a ledger draft is deleted when
 a message of its thread (same conversation, or same subject and a shared recipient) was sent after Tenth Legion last
 wrote it, when a newer draft of the same mail exists, or when the fixed checks of remindcheck (lock entry, abandon
 abandoned, matters verified) end its matter. A draft changed after Tenth Legion's last write (he edited or scheduled it)
 is his and never touched again; nothing outside the ledger is touched.
3. Gmail rules (Apple Mail's Gmail Drafts, read from the Envelope Index, never Exchange / institutional mailboxes): a draft from
 the Outlook address (the linked view of an Outlook draft, 1a) is never touched here; a reply with no text of its own
 (only the quote) goes once that mail was answered (sent after it) or after EMPTY_DAYS days. Anything else in Gmail
 (his own drafts with text) is never touched.
4. Delete, never send: Outlook by the mail MCP's mail_delete_draft (refuses non-drafts, reads back 404), Gmail by
 Apple Mail `delete` (to Gmail's Trash) by message id, read back from the index on the next tick and deleted again
 once if it came back; one chat line per deletion, a failure told once.
5. Triggers: the reminder keeper thread (core/ops.py) runs `tick` at most every EVERY_MIN minutes and at once (after
 MIN_GAP_S) when a job ended; the heartbeat runs `tick(full=True)` as the backstop (core/heartbeat.py).
6. Tests: TENTHLEGION_DRAFTS set → tick only works with injected readers / removers, never his mailboxes.
7. Source fix: `pre` (PreToolUse on Bash, agents and chat lanes) denies an osascript that tells Mail to reply / forward
 / make an outgoing message (naming the mail MCP) or to delete messages (a Gmail copy of Outlook mail takes the
 Outlook original with it, 1a; stale drafts are this module's job). Reading Apple Mail is unaffected.
CLI: `draftcheck.py list | tick [--full] | adopt [--dry] | post|pre (hooks)`. Python 3.9 compatible.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import fcntl
import glob
import html as htmlmod
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(ROOT / "tenthlegion") not in sys.path:
    sys.path.append(str(ROOT / "tenthlegion"))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 (interface language of the chat lines)
STORE = Path(os.environ.get("TENTHLEGION_DRAFTS") or jvhome.own_state("drafts.json"))
MAIL_ROOT = Path(os.path.expanduser("~/Library/Mail"))
CLAUDE_JSON = Path(os.path.expanduser("~/.claude.json"))
PROJECTS = Path(os.path.expanduser("~/.claude/projects"))
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")) / "sessions"
EVERY_MIN = 15
MIN_GAP_S = 120
HIS_SLACK_S = 180           # Graph stamps lastModified a little after the call that wrote it
EMPTY_DAYS = 7
ADOPT_DAYS = 30
MAIL_TOOLS = r"mcp__mail__mail_(create_draft|create_reply_draft|update_draft)"
PREFIX = re.compile(r"^\s*((" + i18n.pattern("patterns.draftcheck.prefix") + r")\s*[:\uff1a]\s*)+", re.I)
QUOTE = re.compile(r"(?m)^\s*(" + i18n.pattern("patterns.draftcheck.quote") + r"|-{3,}\s*Original Message|_{10,}|>)")
OUTLOOK_ID = re.compile(r"(?i)outlook\.com>?\s*$")
COMPOSE = re.compile(r'(?is)\b(reply\s+\S|forward\s+\S|redirect\s+\S|make\s+new\s+outgoing\s+message)')
DELETE = re.compile(r'(?is)\bdelete\s+(\(|m\b|d\b|msg|message|every|the\s+first|first|ms\b|item|\w+\s+of\s+)')
MAIL_APP = re.compile(r'(?i)(application|process)\s+(id\s+)?"(mail|com\.apple\.mail)"')
_last = {"at": 0.0}


def now_ts() -> float:
    return time.time()


def fmt(ts) -> str:
    sys.path.insert(0, str(ROOT / "tenthlegion"))
    from core import localtz
    dt = datetime.fromtimestamp(ts, localtz.zone())
    return f"{dt:%m/%d %H:%M} {localtz.abbr(dt)}"


@contextmanager
def locked():
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE.with_suffix(".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load() -> dict:
    try:
        st = json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("entries", {})
    st.setdefault("gmail", {})
    return st


def save(st):
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def norm(subject) -> str:
    return re.sub(r"\s+", " ", PREFIX.sub("", subject or "")).strip().lower()


def iso_ts(s) -> float:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def addrs(xs) -> set:
    return {str(x).lower() for x in xs or [] if x}


def same_mail(a, b) -> bool:
    """Two Outlook digests (or a Gmail draft and a digest) are the same mail: one conversation, or the same subject
 and a shared recipient."""
    if a.get("conversationId") and a.get("conversationId") == b.get("conversationId"):
        return True
    return bool(norm(a.get("subject"))) and norm(a.get("subject")) == norm(b.get("subject")) and \
        bool(addrs(a.get("to")) & addrs(b.get("to")))


# ---------------------------------------------------------------- 1. ledger (PostToolUse hook)

def record(draft_id, subject="", to=None, conversation="", by="", now=None) -> dict:
    now = now or now_ts()
    with locked():
        st = load()
        e = st["entries"].get(draft_id) or {"id": draft_id, "created_at": now, "status": "live"}
        e.update(touched_at=now, by=by or e.get("by") or "")
        if subject:
            e["subject"] = subject
        if to:
            e["to"] = sorted(addrs(to))
        if conversation:
            e["conversationId"] = conversation
        if e.get("status") != "live" and e["status"] != "his":
            e["status"] = "live"
        st["entries"][draft_id] = e
        save(st)
        return dict(e)


def _response_json(resp):
    """The mail MCP's JSON result out of a PostToolUse tool_response (text block list, dict or string)."""
    if isinstance(resp, dict) and "content" in resp:
        resp = resp["content"]
    if isinstance(resp, list):
        resp = "".join(str(b.get("text") or "") for b in resp if isinstance(b, dict))
    if isinstance(resp, dict):
        return resp
    try:
        return json.loads(resp)
    except (TypeError, ValueError):
        m = re.search(r'"draft_id"\s*:\s*"([^"]+)"', str(resp or ""))
        return {"draft_id": m.group(1)} if m else {}


def post(payload) -> None:
    tool = str(payload.get("tool_name") or "")
    if not re.fullmatch(MAIL_TOOLS, tool):
        return
    inp, out = payload.get("tool_input") or {}, _response_json(payload.get("tool_response"))
    if out.get("ok") is False:
        return
    did = inp.get("draft_id") if tool.endswith("update_draft") else (out.get("draft_id") or out.get("id"))
    if not did:
        return
    d = (out.get("verification") or {}).get("draft") or {}
    record(did, subject=inp.get("subject") or d.get("subject") or "", to=inp.get("to") or d.get("to"),
           by=os.environ.get("DISPATCH_JOB") or os.environ.get("TENTHLEGION_LANE") or "chat")


# ---------------------------------------------------------------- 7. source: no composing in Apple Mail

def pre(payload) -> str:
    if payload.get("tool_name") != "Bash":
        return ""
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if not re.search(r"(?m)(^|[\s;&|(])(\S*/)?osascript(\s|$)", command):
        return ""
    texts = [command]
    for tok in re.findall(r"\S+\.(?:scpt|applescript)\b", command):
        p = Path(os.path.expanduser(tok.strip("'\"")))
        try:
            raw = p.read_bytes()[:1 << 20]
            if raw.startswith(b"FasdUAS"):
                raw = subprocess.run(["osadecompile", str(p)], capture_output=True, timeout=5).stdout
            texts.append(raw.decode("utf-8", "ignore"))
        except (OSError, subprocess.SubprocessError):
            continue
    text = "\n".join(texts)
    if MAIL_APP.search(text) and DELETE.search(text):
        return (i18n.t("prompts.draftcheck.no_delete"))
    if MAIL_APP.search(text) and COMPOSE.search(text):
        return (i18n.t("prompts.draftcheck.no_compose"))
    return ""


def hook(event) -> int:
    try:
        payload = json.load(sys.stdin)
        if event == "pre":
            reason = pre(payload)
            if reason:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": reason}}, ensure_ascii=False))
        else:
            post(payload)
    except Exception as e:                      # noqa: BLE001 (fail open)
        print(f"tenthlegion draftcheck error (allowing): {e!r}", file=sys.stderr)
    return 0


def hook_entries(python) -> dict:
    cmd = lambda ev: {"type": "command", "timeout": 20,
                      "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__)))} {ev}"}
    return {"PreToolUse": [{"matcher": "Bash", "hooks": [cmd("pre")]}],
            "PostToolUse": [{"matcher": MAIL_TOOLS, "hooks": [cmd("post")]}]}


def merge(hooks, python) -> dict:
    for ev, entries in hook_entries(python).items():
        hooks.setdefault(ev, []).extend(entries)
    return hooks


# ---------------------------------------------------------------- 2. Outlook through the mail MCP (stdio)

class Mail:
    """A short-lived stdio client of the registered `mail` MCP server (the one mail channel); call returns the
 tool's JSON result."""

    def __init__(self):
        cfg = json.loads(CLAUDE_JSON.read_text(encoding="utf-8"))["mcpServers"]["mail"]
        env = dict(os.environ, **(cfg.get("env") or {}))
        self.p = subprocess.Popen([cfg["command"], *cfg.get("args", [])], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True)
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "tenthlegion-draftcheck", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, msg):
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params, timeout=90):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
        end = time.time() + timeout
        while time.time() < end:
            line = self.p.stdout.readline()
            if not line:
                raise OSError("mail MCP closed")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise OSError(f"mail MCP {method}: {msg['error']}")
                return msg.get("result") or {}
        raise OSError(f"mail MCP {method}: timeout")

    def call(self, tool, **args) -> dict:
        res = self.rpc("tools/call", {"name": tool, "arguments": args})
        text = "".join(b.get("text", "") for b in res.get("content") or [] if b.get("type") == "text")
        try:
            out = json.loads(text)
        except ValueError:
            raise OSError(f"{tool}: {text[:200]}")
        if out.get("ok") is False and tool != "mail_delete_draft":
            raise OSError(f"{tool}: {out.get('err')} {out.get('hint', '')}")
        return out

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def outlook_read() -> dict:
    """{'drafts': [...], 'sent': [...], 'account': addr} from the mail MCP; raises OSError when unreachable."""
    m = Mail()
    try:
        return {"drafts": m.call("mail_list_drafts", top=50)["drafts"],
                "sent": m.call("mail_find_messages", folder="sentitems", top=50)["messages"],
                "account": str(m.call("mail_status").get("account") or "").lower()}
    finally:
        m.close()


def outlook_delete(ids) -> dict:
    """{id: (state, detail)}: 'deleted' once mail_delete_draft read the draft back as gone."""
    out, m = {}, Mail()
    try:
        for did in ids:
            r = m.call("mail_delete_draft", draft_id=did)
            out[did] = ("deleted", "") if r.get("ok") and r.get("deleted") else \
                ("gone", "") if r.get("err") == "NOT_FOUND" else ("error", f"{r.get('err')} {r.get('hint', '')}"[:200])
    finally:
        m.close()
    return out


# ---------------------------------------------------------------- 3. Gmail drafts through Apple Mail's index

def _snapshot():
    hits = sorted(glob.glob(str(MAIL_ROOT / "V*" / "MailData" / "Envelope Index")))
    if not hits:
        raise OSError("Envelope Index not found")
    d = tempfile.mkdtemp(prefix="draftcheck-")
    for s in ("", "-wal", "-shm"):
        if os.path.exists(hits[-1] + s):
            shutil.copy(hits[-1] + s, f"{d}/ei{s}")
    return d, sqlite3.connect(f"{d}/ei"), Path(hits[-1]).parents[1]


def _emlx(vdir, url, rowid):
    """The.emlx of message ROWID in the mailbox at URL (imap://UUID/a/b → V*/UUID/a.mbox/b.mbox)."""
    parts = [urllib.parse.unquote(p) for p in url.split("://", 1)[1].split("/")]
    base = vdir / parts[0] / "/".join(p + ".mbox" for p in parts[1:])
    for pat in (f"{rowid}.emlx", f"{rowid}.partial.emlx"):
        found = glob.glob(glob.escape(str(base)) + f"/**/Messages/{pat}", recursive=True)   # "[Gmail]" is no class
        if found:
            return found[0]
    return None


def own_text(msg) -> str:
    """The text of the draft above its quote ('' = an empty reply)."""
    body = msg.get_body(preferencelist=("plain", "html")) if hasattr(msg, "get_body") else None
    try:
        text = body.get_content() if body is not None else ""
    except Exception:
        text = ""
    if body is not None and body.get_content_type() == "text/html":
        text = re.sub(r"(?is)<blockquote.*", "", text)
        text = htmlmod.unescape(re.sub(r"(?s)<[^>]+>", "\n", re.sub(r"(?is)<(style|head)[^>]*>.*?</\1>", "", text)))
    m = QUOTE.search(text)
    return re.sub(r"\s+", " ", text[:m.start()] if m else text).strip()


def gmail_read(now=None) -> dict:
    """{'drafts': [...], 'sent': [(norm subject, ts)]} of every Gmail account in Apple Mail (accounts with a
 [Gmail] folder; Exchange and other accounts are never read for this)."""
    now = now or now_ts()
    d, c, vdir = _snapshot()
    try:
        boxes = c.execute("select ROWID, url from mailboxes where url like 'imap://%'").fetchall()
        gmail = {u.split("/")[2] for _, u in boxes if "/%5BGmail%5D/" in u}
        drafts_box = {r: u for r, u in boxes if u.split("/")[2] in gmail and
                      re.search(r"/(%5BGmail%5D/)?Drafts$", u)}
        sent_box = [r for r, u in boxes if u.split("/")[2] in gmail and u.endswith("/%5BGmail%5D/Sent%20Mail")]
        drafts = []
        if drafts_box:
            q = ",".join("?" * len(drafts_box))
            for rowid, box, date in c.execute(f"select ROWID, mailbox, date_sent from messages where deleted=0 "
                                              f"and mailbox in ({q})", list(drafts_box)):
                path = _emlx(vdir, drafts_box[box], rowid)
                if not path:
                    continue
                raw = open(path, "rb").read()
                head, _, rest = raw.partition(b"\n")
                raw = rest if head.strip().isdigit() else raw       #.emlx: a byte-count line, then the message
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                drafts.append({"rowid": rowid, "subject": str(msg.get("Subject") or ""),
                               "from": email.utils.parseaddr(str(msg.get("From") or ""))[1].lower(),
                               "to": [a for _, a in email.utils.getaddresses([str(msg.get("To") or "")])],
                               "message_id": str(msg.get("Message-ID") or "").strip(),
                               "in_reply_to": str(msg.get("In-Reply-To") or "").strip(),
                               "date": float(date or 0), "own": own_text(msg)})
        sent = []
        if sent_box:
            q = ",".join("?" * len(sent_box))
            for subj, ts in c.execute(f"select s.subject, m.date_sent from labels l join messages m on m.ROWID="
                                      f"l.message_id left join subjects s on s.ROWID=m.subject where l.mailbox_id in "
                                      f"({q}) and m.date_sent > ?", [*sent_box, now - 400 * 86400]):
                sent.append((norm(subj), float(ts or 0)))
        return {"drafts": drafts, "sent": sent}
    finally:
        c.close()
        shutil.rmtree(d, ignore_errors=True)


def gmail_delete(rowids) -> dict:
    """Apple Mail `delete` by message id (Gmail: to its Trash); {rowid: (state, detail)}. Read back on the next tick."""
    out = {}
    for rid in rowids:
        script = (f'tell application "Mail"\nset ms to (messages of drafts mailbox whose id is {int(rid)})\n'
                  f'set n to count of ms\nrepeat with m in ms\ndelete m\nend repeat\nreturn n\nend tell')
        try:
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60)
            n = r.stdout.strip()
            out[rid] = ("deleted", "") if r.returncode == 0 and n not in ("", "0") else \
                ("gone", "") if r.returncode == 0 else ("error", r.stderr.strip()[:200])
        except subprocess.SubprocessError as e:
            out[rid] = ("error", str(e)[:200])
    return out


# ---------------------------------------------------------------- 2/3. rules

def outlook_reasons(st, ol, ctx) -> tuple:
    """({draft id: why}, {draft id: 'his'}) for the ledger's live Outlook drafts."""
    drop, his = {}, {}
    current = {d["id"]: d for d in ol["drafts"]}
    for e in st["entries"].values():
        if e.get("status") != "live" or e["id"] not in current:
            continue
        d = current[e["id"]]
        if iso_ts(d.get("modified")) > e["touched_at"] + HIS_SLACK_S:
            his[e["id"]] = "his"
            continue
        sent = [s for s in ol["sent"] if same_mail(d, s) and iso_ts(s.get("received")) > e["touched_at"]]
        newer = [o for o in ol["drafts"] if o["id"] != d["id"] and same_mail(d, o)
                 and iso_ts(o.get("modified")) > iso_ts(d.get("modified"))]
        if sent:
            drop[e["id"]] = i18n.t("server.draft.sent", at=fmt(iso_ts(sent[0].get('received'))))
        elif newer:
            drop[e["id"]] = i18n.t("server.draft.newer", at=fmt(iso_ts(newer[0].get('modified'))))
        else:
            import remindcheck
            why = remindcheck.fixed_reason({"title": d.get("subject") or "", "notes": d.get("preview") or ""}, ctx) \
                if ctx else ""
            if why:
                drop[e["id"]] = why
    return drop, his


def gmail_reasons(st, gm, ol, now) -> dict:
    """{rowid: why} for Gmail's own empty replies past their use (never the linked view of an Outlook draft)."""
    drop = {}
    acct = ol.get("account") or ""
    for g in gm["drafts"]:
        if (acct and g["from"] == acct) or (not acct and OUTLOOK_ID.search(g["message_id"])):
            continue        # the linked view of an Outlook draft: deleting it here deletes the Outlook original
        if g["own"]:
            continue
        answered = [ts for s, ts in gm["sent"] if s == norm(g["subject"]) and ts > g["date"]] + \
                   [iso_ts(s.get("received")) for s in ol["sent"] if norm(s.get("subject")) == norm(g["subject"])
                    and iso_ts(s.get("received")) > g["date"]]
        if answered:
            drop[g["rowid"]] = i18n.t("server.draft.empty_answered", at=fmt(max(answered)))
        elif now - g["date"] > EMPTY_DAYS * 86400:
            drop[g["rowid"]] = i18n.t("server.draft.empty_old", day=f"{datetime.fromtimestamp(g['date']):%Y-%m-%d}")
    return drop


# ---------------------------------------------------------------- 4/5. tick

def due(full=False, poked=False, now=None) -> bool:
    now = now or now_ts()
    gap = now - _last["at"]
    return full or gap >= EVERY_MIN * 60 or (poked and gap >= MIN_GAP_S)


def tick(full=False, poked=False, now=None, ol_reader=None, gm_reader=None, ol_remover=None, gm_remover=None,
         ctx=None) -> list:
    """Delete the drafts that no longer apply; returns chat lines."""
    now = now or now_ts()
    if os.environ.get("TENTHLEGION_DRAFTS") and ol_reader is None:
        return []       # a test ledger never reads or deletes his real mailboxes
    if not due(full, poked, now):
        return []
    _last["at"] = now
    ol_reader, gm_reader = ol_reader or outlook_read, gm_reader or gmail_read
    ol_remover, gm_remover = ol_remover or outlook_delete, gm_remover or gmail_delete
    try:
        ol = ol_reader()
    except Exception:
        return []       # Outlook unreachable: no rule can be judged safely this tick
    try:
        gm = gm_reader()
    except Exception:
        gm = {"drafts": [], "sent": []}
    if ctx is None:
        try:
            import remindcheck
            ctx = remindcheck.context()
        except Exception:
            ctx = {}
    st = load()
    o_drop, his = outlook_reasons(st, ol, ctx)
    g_drop = gmail_reasons(st, gm, ol, now)
    lines = []
    o_res = ol_remover(list(o_drop)) if o_drop else {}
    with locked():
        st = load()
        for did in his:
            st["entries"][did]["status"] = "his"
        present = {d["id"] for d in ol["drafts"]}
        for e in st["entries"].values():
            if e.get("status") == "live" and e["id"] not in present and now - e.get("touched_at", now) > 600:
                e["status"] = "gone"        # sent or deleted elsewhere
        for did, why in o_drop.items():
            e, res = st["entries"][did], (o_res.get(did) or ("unknown", ""))
            subj = e.get("subject") or next((d.get("subject") for d in ol["drafts"] if d["id"] == did), "")
            if res[0] in ("deleted", "gone"):
                e.update(status="deleted", deleted_at=now, reason=why, subject=subj)
                lines.append(i18n.t("server.draft.outlook_deleted", subject=subj, why=why))
            elif not e.get("told_fail"):
                e["told_fail"] = now
                lines.append(i18n.t("server.draft.outlook_failed", subject=subj, why=why, res=res[1] or res[0]))
        save(st)
    g_res = gm_remover(list(g_drop)) if g_drop else {}
    with locked():
        st = load()
        subj = {g["rowid"]: g["subject"] for g in gm["drafts"]}
        for key in [k for k, g in st["gmail"].items() if now - g.get("at", now) > 7 * 86400]:
            st["gmail"].pop(key)
        for rid, why in g_drop.items():
            res, prior = g_res.get(rid) or ("unknown", ""), st["gmail"].get(str(rid))
            ent = {"subject": subj.get(rid, ""), "why": why, "at": now, "tries": (prior or {}).get("tries", 0) + 1,
                   "told_fail": (prior or {}).get("told_fail")}
            if res[0] in ("deleted", "gone") and not prior:
                lines.append(i18n.t("server.draft.gmail_deleted", subject=ent['subject'], why=why))
            elif res[0] in ("deleted", "gone") and ent["tries"] == 2:
                lines.append(i18n.t("server.draft.gmail_again", subject=ent['subject']))
            elif res[0] not in ("deleted", "gone") or ent["tries"] > 2:
                if not ent["told_fail"]:
                    ent["told_fail"] = now
                    lines.append(i18n.t("server.draft.gmail_failed", subject=ent['subject'], why=why, res=res[1] or res[0]))
            st["gmail"][str(rid)] = ent
        st["checked_at"] = now
        save(st)
    return lines


# ---------------------------------------------------------------- adoption of drafts made before the ledger

def adopt(dry=False, ol=None, projects=None, now=None, codex=None) -> list:
    """Outlook drafts written before the ledger: those whose id stands in a Claude Code transcript's mail tool call
 (create / reply / update) of the last ADOPT_DAYS days, or in a Codex rollout's (CODEX, default ~/.codex/sessions
 when PROJECTS is the default too: an McpToolCall item line carries tool and result, an exec call's code carries
 tools.mcp__mail__mail_update_draft and its id); touched_at = that call's time."""
    now = now or now_ts()
    ol = ol or outlook_read()
    st = load()
    want = {d["id"]: d for d in ol["drafts"] if d["id"] not in st["entries"]}
    if not want:
        return []
    codex = codex or (CODEX_SESSIONS if projects is None else None)
    files = [p for root in (Path(projects or PROJECTS), *([Path(codex)] if codex else [])) for p in root.rglob("*.jsonl")
             if now - p.stat().st_mtime < ADOPT_DAYS * 86400]
    found = {}
    for p in files:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "mail_" not in line or not any(i in line for i in want):
                        continue
                    for did in [i for i in want if i in line]:
                        try:
                            ts = iso_ts(json.loads(line).get("timestamp") or "")
                        except ValueError:
                            ts = 0
                        if ts and ts > found.get(did, 0) and re.search(MAIL_TOOLS.replace("mcp__mail__", ""), line):
                            found[did] = ts
        except OSError:
            continue
    out = []
    for did, ts in found.items():
        d = want[did]
        out.append((did, d.get("subject") or ""))
        if not dry:
            record(did, d.get("subject") or "", d.get("to"), d.get("conversationId") or "", by="adopted", now=now)
            with locked():
                s = load()
                s["entries"][did]["touched_at"] = ts
                s["entries"][did]["created_at"] = ts
                save(s)
    return out


def main(argv) -> int:
    if argv and argv[0] in ("pre", "post"):
        return hook(argv[0])
    if argv and argv[0] == "tick":
        for line in tick(full="--full" in argv):
            print(line)
        return 0
    if argv and argv[0] == "adopt":
        for did, subj in adopt(dry="--dry" in argv):
            print(f"{'would adopt' if '--dry' in argv else 'adopted'} {did[-12:]} {subj}")
        return 0
    if argv and argv[0] == "list":
        st = load()
        for e in sorted(st["entries"].values(), key=lambda e: e.get("created_at", 0)):
            print(f"{e.get('status', ''):8} {fmt(e.get('touched_at', 0))}  {e.get('subject', '')[:70]}  "
                  f"{e.get('reason', '')[:50]}")
        for k, g in st["gmail"].items():
            print(f"gmail    {fmt(g['at'])}  {g['subject'][:70]}  {g['why'][:50]}")
        return 0
    print("usage: draftcheck.py list | tick [--full] | adopt [--dry] | pre|post (hooks, JSON on stdin)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
