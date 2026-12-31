#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Cross-lane outward-send ledger: the same send never goes out twice from two AI Legion lanes.

Once the main chat turn sent 4 PDFs to a contact on a chat app (wechat_send_file, read back), and
seconds later the spare1 lane, answering his next message, sent the same 4 files again. Each lane saw only its own
turn; the WeChat MCP has no dedup. Installed as hooks in every AI Legion chat lane (core.claude.chat_settings: main, voice, spare1..N) and every
dispatched job (inbox.hook_settings), on the outward-send tools (SEND_MATCHER) and on Bash, where the send scripts
are recognised (bash_sends: a project's mail send script with `--real`, the shared job-site client `send_*`):
 1. pre (PreToolUse): the send's recipient (contact id / contact / job-site conversation / mail address / mail draft) and
 content digest (file md5, normalised text, subject + body + attachment md5) are looked up in one shared ledger (state/dispatch/sendlog.json, flock). The same
 recipient + content already sent within WINDOW_S (2 h) by any lane is denied with "already sent by <lane> at HH:MM";
 one another lane is sending right now is waited for, then denied the same way.
 2. claim: the first send to a recipient claims that recipient for its lane until the lane's turn ends (Stop hook)
 or CLAIM_IDLE_S pass without a send. Another lane's send to the same recipient waits (up to WAIT_S) for the
 claim to end, then is judged by rule 1; still claimed after the wait -> denied "<lane> is handling it". So one
 matter is never sent by two lanes in parallel.
 3. post (PostToolUse): the send is marked sent, or dropped when the tool reported a failure (a retry may go out).
 4. stop (Stop): the lane's claims are released.
 withdraw: a WeChat send its own gate refused never went out, so its row and claim go at once (a
 refused one of spare2 stood as "sending" and held up the main turn). The two hooks run side by side; when the
 refusal comes first its call id is kept and pre records nothing for it.
 5. One chat contact, one key: a send naming only the contact resolves to its contact id (ledger aliases learnt from
 earlier sends that carried both, else the local read-only chat-reader contact list), and the name stays an
 alternate key, so name-only and contact-id sends of the same content meet.
 6. CLI: `list` shows the ledger; `allow <recipient>` clears a recipient's records, only on the user's explicit
 words this turn to send it again.
 7. One mail channel (wrong_mail_channel, checked first): outward mail leaves only from the Outlook personal
 mailbox through Graph (mail MCP mail_send_draft, the send_email.py default graph channel), read back in Sent
 Items. Apple Mail sends (AppleScript `send`, System Events ⌘⇧D / a Send button in process "Mail", inline,
 heredoc or a script file run by osascript), Gmail sends (a Gmail MCP send tool, smtp.gmail.com, the Gmail API
 messages.send) and send_email.py --channel applescript are denied, naming the Outlook channel. Mails sent by Apple Mail + Gmail never showed on the user's phone or Outlook.
 8. Draft only on his word: a mail he asked for is sent
 directly, but while the job's newest line, or in a chat lane his newest message about mail (30 min),
 says "leave it as a draft / I will review", every mail send (mail_send_draft, send_email.py --real) is denied: it stays a draft.
 9. A mail needs a basis (2026-12-23; mailmode.hold): his words, a draft he released or a registered permission.
 mailscan.py reads every mail a Bash command sends; one sent in a way it cannot read is denied.
 10. What cannot be judged is not sent. For a mail, bad input, any exception, a damaged or lost ledger, PRE_S passing
 or the hook process dying is a deny with its reason, kept in state/dispatch/mailgate.jsonl. Claude Code runs the
 tool when a hook times out, is killed or exits 1 (measured 2026-12-23, 2.1.357), so the hook command is a shell
 line that turns any such end into exit 2 when the call reads as a mail (MAILISH). Every other call (WeChat, JobSite,
 plain Bash) is still allowed on an internal error, never wedged. Python 3.9 compatible.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shlex
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

ROOT = Path(__file__).resolve().parents[2]
TZ = localtz.STORE
WINDOW_S = 2 * 3600
CLAIM_IDLE_S = 180
SENDING_STALE_S = 300
WAIT_S = float(os.environ.get("SENDGUARD_WAIT_S", "100"))
POLL_S = float(os.environ.get("SENDGUARD_POLL_S", "2"))
HOOK_TIMEOUT = 130
PRE_S = float(os.environ.get("SENDGUARD_PRE_S", "110"))        # a mail not judged by then is denied, before Claude Code gives up
SHELL_S = 122
SEND_MATCHER = ("mcp__wechat__wechat_send_(text|file)|mcp__mail__mail_send_draft|"
                "mcp__.*jobsite.*__jobsite_(send_message|start_chat|send_resume|exchange_contact)")
GMAIL_MATCHER = "mcp__.*gmail.*__.*send.*|mcp__.*__gmail_.*send.*"
HOOK_MATCHER = "Bash|" + SEND_MATCHER + "|" + GMAIL_MATCHER  # Bash: send scripts (bash_sends) + rule 7; others pass
# What makes raw hook input a mail send when nothing better can read it; MAILISH_SH is the same for the shell line.
MAILISH = re.compile(r"mail_send_draft|send_email.*--real|--real.*send_email|sendMail|graph_client.*send|graph\.microsoft.*send|travel_reply_line", re.S)
MAILISH_SH = "*mail_send_draft*|*send_email*--real*|*--real*send_email*|*sendMail*|*graph_client*send*|*graph.microsoft*send*|*travel_reply_line*"
LANES = {"": i18n.t("server.sendguard.main_lane"), "voice": i18n.t("server.sendguard.voice_lane")}


def state_path() -> Path:
    base = os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch")
    return Path(base) / "sendlog.json"


def hhmm(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def lane_of(payload: dict) -> str:
    """Who is sending: a dispatched job (DISPATCH_JOB), else the chat lane whose session id this is (sessions.json)."""
    job = os.environ.get("DISPATCH_JOB")
    if job:
        return i18n.t("server.sendguard.job_lane", job=job)
    sid = str(payload.get("session_id") or "")
    try:
        sessions = json.loads(jvhome.state("sessions.json").read_text())
        for key, s in sessions.items():
            if s.get("id") == sid:
                lane = key.split("#", 1)[1] if "#" in key else ""
                return LANES.get(lane, i18n.t("server.sendguard.lane", lane=lane))
    except (OSError, ValueError, AttributeError):
        pass
    return i18n.t("server.sendguard.session", sid=sid[:8]) if sid else i18n.t("server.sendguard.unknown")


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(os.path.expanduser(path), "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def text_digest(text: str) -> str:
    return hashlib.md5(" ".join(str(text or "").split()).encode()).hexdigest()


def _wechat_who(inp: dict):
    """(canonical key, alternate keys, alias) for a chat-app send: the contact id when known (given, or the contact list
 resolves the name), else the name; the name stays an alternate key so a name-only send and a contact-id send meet."""
    name, wxid = str(inp.get("to") or "").strip(), str(inp.get("to_wxid") or "").strip()
    alts = {"wechat:name:" + name} if name else set()
    if not wxid and name:
        wxid = contact_wxid(name)
    if wxid:
        return "wechat:" + wxid, alts | {"wechat:" + wxid}, (name, wxid) if name else None
    return "wechat:name:" + name, alts, None


def helper_names() -> tuple:
    """Every name of WeChat's own file helper (wxid filehelper): its UI name follows WeChat's language, not his words."""
    return ("filehelper", "File Transfer", *i18n.pattern("patterns.sendguard.filehelper").split("|"))


def contact_wxid(name: str) -> str:
    """The contact id whose remark / nickname / alias is exactly this name, from the local read-only chat-reader contact list
 (SENDGUARD_CHAT_READER, default 127.0.0.1:5030); "" when unreachable or not exactly one match."""
    import urllib.parse
    import urllib.request
    addr = os.environ.get("SENDGUARD_CHAT_READER", "127.0.0.1:5030")
    if name in helper_names():
        return "filehelper"
    if not addr:
        return ""
    try:
        url = f"http://{addr}/api/v1/contact?" + urllib.parse.urlencode({"keyword": name, "format": "json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=2) as r:
            items = json.loads(r.read().decode() or "{}").get("items") or []
    except Exception:                           # noqa: BLE001 (best effort; the ledger aliases still apply)
        return ""
    hits = {i.get("userName") for i in items if name in (i.get("remark"), i.get("nickName"), i.get("alias"), i.get("userName"))}
    return hits.pop() if len(hits) == 1 else ""


def _item(rcpt, digest, label, alts=(), alias=None):
    return {"rcpt": rcpt, "alts": sorted(set(alts) | {rcpt}), "digest": digest, "label": label, "alias": alias}


def identify(tool: str, inp: dict, cwd=None) -> list:
    """The outward sends one tool call makes (MCP send tools, or a Bash command running a send script); [] if none."""
    if tool == "Bash":
        return bash_sends(str(inp.get("command") or ""), cwd)
    name = tool.rsplit("__", 1)[-1]
    if name in ("wechat_send_file", "wechat_send_text"):
        rcpt, alts, alias = _wechat_who(inp)
        if name == "wechat_send_file":
            path = str(inp.get("path") or "")
            try:
                digest = "md5:" + file_md5(path)
            except OSError:
                digest = "path:" + path
            return [_item(rcpt, digest, i18n.t("server.sendguard.file_open") + os.path.basename(path) + i18n.t("server.sendguard.close"), alts, alias)]
        text = str(inp.get("text") or "")
        return [_item(rcpt, "text:" + text_digest(text), i18n.t("server.sendguard.text_open") + " ".join(text.split())[:30] + i18n.t("server.sendguard.close"), alts, alias)]
    if name == "mail_send_draft":
        if not inp.get("confirm"):
            return []                           # confirm=false only previews
        return [_item("mail-draft:" + str(inp.get("draft_id") or ""), "draft", i18n.t("server.sendguard.mail_draft"))]
    if name in ("jobsite_send_message", "boss_start_chat"):
        who = inp.get("conversation") or inp.get("encrypt_job_id") or inp.get("company") or ""
        text = str(inp.get("text") or "")
        return [_item("jobsite:" + str(who), "text:" + text_digest(text), i18n.t("server.sendguard.jobsite_open") + " ".join(text.split())[:30] + i18n.t("server.sendguard.close"))]
    if name == "jobsite_send_resume":
        return [_item("jobsite:" + str(inp.get("conversation") or ""), "resume", i18n.t("server.sendguard.jobsite_resume"))]
    if name == "boss_exchange_contact":
        return [_item("jobsite:" + str(inp.get("conversation") or ""), "exchange:" + str(inp.get("kind") or ""),
                      i18n.t("server.sendguard.jobsite_contact"))]
    return []


def _content_md5(paths) -> str:
    h = hashlib.md5()
    for path in paths:
        try:
            h.update(file_md5(path).encode())
        except OSError:
            h.update(("path:" + path).encode())
    return h.hexdigest()


def _mail_item(mail: dict):
    """A mail mailscan read out of a command: key = primary recipient, content = subject + HTML body + attachments."""
    subject = re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", mail["subject"], flags=re.I)
    digest = "mail:" + hashlib.md5((text_digest(subject) + _content_md5(mail["html_file"] + sorted(mail["attach"])))
                                   .encode()).hexdigest()
    return {**_item("mail:" + mail["to"][0].lower(), digest, i18n.t("server.sendguard.mail_open") + " ".join(subject.split())[:40] + i18n.t("server.sendguard.close")),
            "mail": mail}


def bash_sends(command: str, cwd=None) -> list:
    """The sends inside one Bash command: its mails (mailscan.py) and the shared JobSite client's `jobsite_send_* '<json>'`.
 Quoted text is one token (shlex), so a commit message naming them is not a call."""
    import mailscan
    mails, why = mailscan.scan(command, cwd)
    out = [_mail_item(m) for m in mails]
    if why:
        out.append({**_item("mail:?", "unread", i18n.t("server.sendguard.mail_open") + "?" + i18n.t("server.sendguard.close")),
                    "unclear": i18n.t("server.mailmode.blind_" + why)})
    if "client.py" not in command:
        return out
    for seg in _segments(command):
        for i, t in enumerate(seg):
            if t.endswith("jobsite-mcp/client.py") and i + 1 < len(seg) and seg[i + 1].startswith("boss_"):
                try:
                    args = json.loads(seg[i + 2]) if i + 2 < len(seg) else {}
                except ValueError:
                    args = {}
                out += identify("mcp__jobsite__" + seg[i + 1], args if isinstance(args, dict) else {})
    return out


MAIL_TARGET = re.compile(r'(?i)(application|process)\s+(id\s+)?"(mail|com\.apple\.mail)"')
MAIL_SEND = re.compile(r'(?im)((^|[;\n]|\bto)\s*send\s+[^\s"]|keystroke\s+"d"\s+using\s+\{[^}]*(command[^}]*shift|'
                       r'shift[^}]*command)[^}]*\}|click\s+(menu\s+item|button)\s+"(send|' + i18n.pattern("patterns.sendguard.send_button")
                       + r')")')
GMAIL_SEND = re.compile(r'(?is)(smtplib|sendmail|msmtp|swaks|curl\b.*smtps?://).*smtp\.(gmail|googlemail)\.com|'
                        r'curl\b.*gmail\.googleapis\.com\S*/send|messages\(\)\s*\.\s*send\(')


def mail_sender() -> str:
    """The one outward mailbox (config.local.json "mail_sender"), or a description of it."""
    try:
        cfg = json.loads(jvhome.config().read_text())
        return str(cfg.get("mail_sender") or "") or i18n.t("server.sendguard.outlook")
    except (OSError, ValueError):
        return i18n.t("server.sendguard.outlook")


def _script_texts(command: str) -> str:
    """The command plus the text of every script file it hands to osascript (compiled.scpt via osadecompile)."""
    import subprocess
    texts = [command]
    try:
        tokens = shlex.split(command, comments=False)
    except ValueError:
        tokens = command.split()
    for tok in tokens:
        p = Path(os.path.expanduser(tok))
        if not re.search(r"\.(scpt|applescript|as|txt)$", tok, re.I) or not p.is_file() or p.stat().st_size > 1 << 20:
            continue
        try:
            raw = p.read_bytes()
            if raw.startswith(b"FasdUAS"):
                raw = subprocess.run(["osadecompile", str(p)], capture_output=True, timeout=5).stdout
            texts.append(raw.decode("utf-8", "ignore"))
        except (OSError, subprocess.SubprocessError):
            continue
    return "\n".join(texts)


def wrong_mail_channel(tool: str, inp: dict) -> str | None:
    """Rule 7: the off-channel mail send this call makes ("Apple Mail" / "Gmail" /...), or None."""
    if re.fullmatch(GMAIL_MATCHER, tool):
        return i18n.t("server.sendguard.gmail_tool", tool=tool)
    if tool != "Bash":
        return None
    command = re.sub(r"""(\bgit\b[^\n]*?\s(-m|--message)(=|\s+))('[^']*'|"(\\.|[^"\\])*")""", r"\1''",
                     str(inp.get("command") or ""))      # a commit message naming a channel is not a send
    if re.search(r"(?m)(^|[\s;&|(])(\S*/)?osascript(\s|$)", command):
        text = _script_texts(command)
        if MAIL_TARGET.search(text) and MAIL_SEND.search(text):
            return i18n.t("server.sendguard.apple_mail")
    if GMAIL_SEND.search(command):
        return i18n.t("server.sendguard.gmail_smtp")
    if "send_email.py" in command and any(_send_email_applescript(seg) for seg in _segments(command)):
        return i18n.t("server.sendguard.outlook_as")
    return None


def _segments(command: str) -> list:
    """The command's simple commands as token lists (shlex: quoted text is one token); [] when it cannot be split."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    out, seg = [], []
    for tok in tokens + [";"]:
        if tok and set(tok) <= set(";&|()"):
            out, seg = out + [seg], []
        else:
            seg.append(tok)
    return [s for s in out if s]


def _send_email_applescript(seg: list) -> bool:
    """A private project's send_email.py --real on its legacy applescript channel (Outlook automation, not Graph)."""
    for i, tok in enumerate(seg):
        if tok.endswith("send_email.py"):
            args = seg[i + 1:]
            chan = [args[j + 1] for j, a in enumerate(args[:-1]) if a == "--channel"] + \
                   [a.split("=", 1)[1] for a in args if a.startswith("--channel=")]
            return "--real" in args and "applescript" in chan
    return False


def mail_channel_deny(channel: str) -> str:
    return (i18n.t("prompts.sendguard.mail_channel", mail_sender=mail_sender(), channel=channel))


MAIL_RULE = i18n.t("prompts.sendguard.mail_rule")


@contextmanager
def ledger():
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(str(p) + ".lock", "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        lost = False
        try:
            data = json.loads(p.read_text())
            lost = not all({"rcpt", "digest", "lane", "at", "state", "label"} <= set(r) for r in data.get("sends", [])) or \
                not all({"lane", "since", "last"} <= set(c) for c in data.get("claims", {}).values())
        except (OSError, ValueError, TypeError, AttributeError):
            lost = True
        if lost:
            data = {"sends": mailed()}
        data.setdefault("sends", [])
        data.setdefault("claims", {})
        data.setdefault("aliases", {})
        data["lost"] = lost and (p.exists() or bool(data["sends"]))       # neither file nor mail log: a new install
        yield data
        data.pop("lost", None)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, p)


def mailed(now=None) -> list:
    """The mails let out within WINDOW_S by the mail log, as ledger rows: what a lost ledger still has to know."""
    now, out = time.time() if now is None else now, []
    try:
        rows = state_path().with_name("mailgate.jsonl").read_text(encoding="utf-8").splitlines()[-200:]
    except OSError:
        return out
    for line in rows:
        try:
            r = json.loads(line)
            at = datetime.fromisoformat(r["at"]).replace(tzinfo=TZ).timestamp()
            if r["verdict"] == "allow" and now - at < WINDOW_S:
                out += [{"rcpt": m["rcpt"], "alts": [m["rcpt"]], "digest": m["digest"], "label": m["label"], "at": at, "state": "sent",
                         "lane": i18n.t("server.sendguard.session", sid=r.get("job") or r.get("session"))} for m in r["mails"]]
        except (ValueError, KeyError, TypeError):
            continue
    return out


def prune(data: dict, now: float):
    data["sends"] = [s for s in data["sends"] if now - s["at"] < WINDOW_S
                     and not (s["state"] == "sending" and now - s["at"] > SENDING_STALE_S)]
    data["claims"] = {r: c for r, c in data["claims"].items() if now - c["last"] < CLAIM_IDLE_S}


def resolve(data: dict, item: dict) -> dict:
    """Name <-> contact id: a name the ledger has seen with a contact id maps to it; a contact id also answers to every name seen with it."""
    alts = set(item["alts"])
    if item.get("alias"):
        alts.add("wechat:name:" + item["alias"][0])
    if item["rcpt"].startswith("wechat:name:") and item["rcpt"][12:] in data["aliases"]:
        item["rcpt"] = "wechat:" + data["aliases"][item["rcpt"][12:]]
    if item["rcpt"].startswith("wechat:"):
        alts |= {"wechat:name:" + n for n, w in data["aliases"].items() if "wechat:" + w == item["rcpt"]}
    item["alts"] = sorted(alts | {item["rcpt"]})
    return item


def _named_only(key: str) -> bool:
    return key.startswith("wechat:name:")


def same_rcpt(rec: dict, item: dict) -> bool:
    """Two contact ids decide alone (one display name can sit on two contacts); a name links only a send that has no contact id."""
    if rec["rcpt"].startswith("wechat:") and item["rcpt"].startswith("wechat:") \
            and not _named_only(rec["rcpt"]) and not _named_only(item["rcpt"]):
        return rec["rcpt"] == item["rcpt"]
    return bool(set(rec.get("alts") or [rec["rcpt"]]) & set(item["alts"]))


def duplicate(data: dict, item: dict):
    return next((s for s in data["sends"] if s["digest"] == item["digest"] and same_rcpt(s, item)), None)


def claim_on(data: dict, item: dict, lane: str):
    return next((c for r, c in data["claims"].items() if c["lane"] != lane
                 and same_rcpt({"rcpt": r, "alts": c.get("alts") or [r]}, item)), None)


def withdraw(payload: dict, now=time.time):
    """Rule 4: the call in PAYLOAD was refused by another hook: what pre recorded for it, or is about to, goes."""
    call = payload.get("tool_use_id")
    if not call or not identify(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, payload.get("cwd")):
        return
    with ledger() as data:
        t = now()
        data["refused"] = {**{k: at for k, at in (data.get("refused") or {}).items() if t - at < SENDING_STALE_S}, call: t}
        for s in [s for s in data["sends"] if s.get("id") == call and s["state"] == "sending"]:
            data["sends"].remove(s)
            c = data["claims"].get(s["rcpt"])
            if c and c["lane"] == s["lane"] and c["since"] == s["at"]:      # taken by this very call, not by an earlier send
                del data["claims"][s["rcpt"]]


def deny_text(prev: dict, who: str) -> str:
    verb = i18n.t("server.sendguard.sent") if prev["state"] == "sent" else i18n.t("server.sendguard.sending")
    return (i18n.t("prompts.sendguard.dup", label=prev['label'], lane=prev['lane'], hhmm=hhmm(prev['at']), verb=verb, who=who, Path=Path(__file__), rcpt=prev['rcpt']))


def _who(payload: dict, item: dict) -> str:
    return str((payload.get("tool_input") or {}).get("to") or item["rcpt"].split(":", 1)[-1])


def pre(payload: dict, now=time.time, sleep=time.sleep) -> str | None:
    """Rules 7, 1, 2: the deny reason, or None to let the send(s) go out (recorded as sending, recipients claimed)."""
    channel = wrong_mail_channel(str(payload.get("tool_name") or ""), payload.get("tool_input") or {})
    if channel:
        return mail_channel_deny(channel)
    items = identify(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, payload.get("cwd"))
    if not items:
        return None
    import mailmode                             # rules 8, 9: no mail without his word, none he asked to see first
    held = mailmode.hold(payload, items)
    if held:
        return held
    lane = lane_of(payload)
    deadline = now() + WAIT_S
    while True:
        with ledger() as data:
            t = now()
            if data["lost"] and any(i["rcpt"].startswith("mail") for i in items):
                return refuse(payload, "ledger")
            prune(data, t)
            if payload.get("tool_use_id") and payload["tool_use_id"] in (data.get("refused") or {}):
                return None                     # already refused by the WeChat gate: nothing goes out, nothing to record
            waiting = None
            for item in items:
                resolve(data, item)
                prev = duplicate(data, item)
                if prev and prev["state"] == "sending" and prev["lane"] == lane:
                    data["sends"].remove(prev)  # its own earlier try, stopped by another hook: a retry, not a repeat
                    prev = None
                if prev and prev["state"] == "sent":
                    return deny_text(prev, _who(payload, item))
                claim = claim_on(data, item, lane)
                if (prev or claim) and not waiting:
                    waiting = (item, prev, claim)
            if not waiting:
                for item in items:
                    data["sends"].append({"rcpt": item["rcpt"], "alts": item["alts"], "digest": item["digest"],
                                          "label": item["label"], "lane": lane, "at": t, "state": "sending",
                                          "id": payload.get("tool_use_id") or ""})
                    old = data["claims"].get(item["rcpt"]) or {}
                    data["claims"][item["rcpt"]] = {"lane": lane, "since": old.get("since", t), "last": t,
                                                    "alts": item["alts"]}
                    if item.get("alias"):
                        data["aliases"][item["alias"][0]] = item["alias"][1]
                break
            if t >= deadline:
                item, prev, claim = waiting
                if prev:
                    return deny_text(prev, _who(payload, item))
                return (i18n.t("prompts.sendguard.busy", lane=claim['lane'], hhmm=hhmm(claim['since']), _who=_who(payload, item), int=int(WAIT_S)))
        sleep(POLL_S)
    mails = [i for i in items if i["rcpt"].startswith("mail")]
    if mails:
        mailmode.record(payload, mails, "allow", mails[0].get("basis") or "")
    return None


def failed(response) -> bool:
    text = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
    return bool(re.search(r'\\?"ok\\?"\s*:\s*false|\\?"(error|refused)\\?"\s*:\s*\\?"', text)) or \
        bool(isinstance(response, dict) and (response.get("is_error") or response.get("interrupted")))


def post(payload: dict, now=time.time):
    """Rule 3: the sends recorded by pre become sent, or are dropped when the tool reported a failure."""
    items = [i for i in identify(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, payload.get("cwd"))
             if not i.get("unclear")]
    if not items:
        return
    lane, bad = lane_of(payload), failed(payload.get("tool_response"))
    with ledger() as data:
        t = now()
        for item in items:
            resolve(data, item)
            mine = [s for s in data["sends"] if s["digest"] == item["digest"] and same_rcpt(s, item)
                    and s["lane"] == lane and s["state"] == "sending"]
            for s in mine[:1]:
                if bad:
                    data["sends"].remove(s)
                else:
                    s.update(state="sent", at=t)
            if not mine and not bad:
                data["sends"].append({"rcpt": item["rcpt"], "alts": item["alts"], "digest": item["digest"],
                                      "label": item["label"], "lane": lane, "at": t, "state": "sent"})
            if item.get("alias") and not bad:
                data["aliases"][item["alias"][0]] = item["alias"][1]
            c = data["claims"].get(item["rcpt"])
            if c and c["lane"] == lane:
                c["last"] = t


def stop(payload: dict):
    """Rule 4: the lane's turn ended, its claims go."""
    lane = lane_of(payload)
    with ledger() as data:
        data["claims"] = {r: c for r, c in data["claims"].items() if c["lane"] != lane}


def allow(rcpt: str) -> int:
    keys = {rcpt, "wechat:" + rcpt, "wechat:name:" + rcpt, "mail:" + rcpt.lower(), "jobsite:" + rcpt}
    with ledger() as data:
        n = len(data["sends"])
        data["sends"] = [s for s in data["sends"] if not (set(s.get("alts") or [s["rcpt"]]) | {s["rcpt"]}) & keys]
        for k in keys:
            data["claims"].pop(k, None)
        return n - len(data["sends"])


def refuse(payload, why, error="") -> str:
    """Rule 10: the reason for a mail that cannot be judged, kept in the mail log."""
    import mailmode
    mailmode.record(payload if isinstance(payload, dict) else {}, [], "deny", why + (": " + error if error else ""))
    return mailmode.unsure(why)


def deny(reason: str):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False), flush=True)


def mailish(payload, raw: str) -> bool:
    """Whether a call the gate failed on is to be treated as a mail: by its tool, else by what the raw input names."""
    tool = str(payload.get("tool_name") or "") if isinstance(payload, dict) else ""
    return tool.endswith("mail_send_draft") or (tool in ("", "Bash") and bool(MAILISH.search(raw)))


def _watch(state: dict):
    """Rule 10: the deny a mail gets when its verdict is not there after PRE_S."""
    import threading

    def late():
        if not state["done"] and mailish(state["payload"], state["raw"]):
            state["done"] = True
            try:
                deny(refuse(state["payload"], "time"))
                os._exit(0)
            except Exception:                   # noqa: BLE001 (the shell line refuses)
                os._exit(2)
    t = threading.Timer(PRE_S, late)
    t.daemon = True
    t.start()


def hook(event: str) -> int:
    state = {"done": False, "payload": {}, "raw": ""}
    try:
        state["raw"] = sys.stdin.read()
        if event == "pre":
            _watch(state)
        payload = state["payload"] = json.loads(state["raw"])
        if event == "pre":
            reason = pre(payload)
            if state["done"]:                   # the watch has already answered
                time.sleep(5)
            state["done"] = True
            if reason:
                deny(reason)
        elif event == "post":
            post(payload)
        elif event == "stop":
            stop(payload)
    except Exception as e:                      # noqa: BLE001 (rule 10: a mail is refused, all else goes on)
        state["done"] = True
        print(f"tenthlegion sendguard error: {e!r}", file=sys.stderr)
        if event == "pre" and mailish(state["payload"], state["raw"]):
            try:
                deny(refuse(state["payload"], "error", repr(e)))
            except Exception:                   # noqa: BLE001 (the shell line refuses with the text on stderr)
                return 2
    return 0


def shell_line(python: str) -> str:
    """Rule 10: the hook command. The Python gate runs under an alarm; if it ends any way but well, a call that reads as a
 mail is refused (exit 2) and logged, any other goes on."""
    q = shlex.quote
    row = '{"at":"%s","verdict":"deny","why":"gate process ended %s","mails":[]}\\n'
    return (f'in=$(cat); out=$(printf %s "$in" | /usr/bin/perl -e "alarm {SHELL_S}; exec @ARGV" {q(python)} {q(str(Path(__file__)))} pre); rc=$?; '
            f'if [ $rc -eq 0 ]; then printf %s "$out"; exit 0; fi; '
            f'case "$in" in {MAILISH_SH}) printf {q(row)} "$(date +%Y-%m-%dT%H:%M:%S)" "$rc" >> {q(str(state_path().with_name("mailgate.jsonl")))}; '
            f'printf "%s\\n" {q(i18n.t("prompts.mailmode.refuse_unsure", why=i18n.t("server.mailmode.why_error")))} >&2; exit 2;; esac; exit 0')


def hook_entries(python: str) -> dict:
    """The hook entries a Claude Code --settings JSON merges in: pre / post on the send tools, stop at turn end."""
    cmd = lambda ev, t=20: {"type": "command", "timeout": t,
                            "command": f"{json.dumps(python)} {json.dumps(str(Path(__file__)))} {ev}"}
    return {"PreToolUse": [{"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "timeout": HOOK_TIMEOUT, "command": shell_line(python)}]}],
            "PostToolUse": [{"matcher": HOOK_MATCHER, "hooks": [cmd("post")]}],
            "Stop": [{"hooks": [cmd("stop")]}]}


def merge(hooks: dict, python: str) -> dict:
    for ev, entries in hook_entries(python).items():
        hooks.setdefault(ev, []).extend(entries)
    return hooks


def main(argv) -> int:
    if argv and argv[0] in ("pre", "post", "stop"):
        return hook(argv[0])
    if argv and argv[0] == "allow" and len(argv) > 1:
        print(f"cleared {allow(argv[1])} record(s) for {argv[1]}")
        return 0
    if argv and argv[0] == "list":
        with ledger() as data:
            prune(data, time.time())
            for s in data["sends"]:
                print(f"{hhmm(s['at'])} {s['state']:7} {s['lane']} -> {s['rcpt']} {s['label']}")
            for r, c in data["claims"].items():
                print(f"claim {r}: {c['lane']} since {hhmm(c['since'])}")
        return 0
    print("usage: sendguard.py pre|post|stop (hook, JSON on stdin) | list | allow <recipient>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
