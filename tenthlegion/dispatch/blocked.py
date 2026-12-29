# SPDX-License-Identifier: MIT
"""Blocked channels: a channel only the user can unblock is told to the user at once, then kept in the important-items reminder list.

Why: a project hit risk control on a login and quietly switched to other sources; the user
was not told. And logins are the agent's own unless the user is strictly required: selfdo.py keeps every login the
agent can do (password, SMS / email code, slider) the agent's; this module covers only what remains after the agent
tried: a step on his own phone or face (scan a QR with his app, approve on his phone, re-link a device, face check).

1. Detect: needs_him(text) is one such block (a step only his phone / face can do, in a login / risk-control context,
 on a named channel); scan(text) reads a job result: the agent's own `BLOCKED: <channel> | <why> | <entry> | tried:
 <what>` lines first, else free-text sentences; `UNBLOCKED: <channel>` lines mark recovery.
2. Report (report): the single record per channel (the dedupe key); a second report of an open channel only refreshes
 it. Sources: the dispatch watcher on every ended job (ops.dispatch_watcher -> scan_job), pending.py leftovers and
 held items (rule 12 would send such a login back to the agent forever), patrol.py "user" items, and hb_doctor's
 checks that only he can fix (CLI `blocked.py report`, cleared on the next OK probe).
3. Tell (tick, every 15 s in the service's dispatch watcher): a new block gets one chat line: channel, why, entry, what the
 agent tried, and that it is in "Zhongyao Shixiang" (Important Items); in the morning when it is night for him (quiet).
4. Remind, at once:
 one "Zhongyao Shixiang" (Important Items) reminder "Xuyao ni lai deng yixia <channel> (<entry>)" (you need to log in to <channel> (<entry>)) via skills/reminders-date/add_reminder.swift (EventKit, his local
 zone), once per block, ringing ahead of the matter's deadline and never at night (deadline_of, plan_due; one rang in his sleep), never with the link of a live code (no_code); a failed write is retried every RETRY_MIN.
 pending.py plans the reminders of his other steps with the same functions.
5. Recover (clear): an `UNBLOCKED:` line, hb_doctor's OK probe, or `blocked.py clear <channel>` (AI Legion when he says it
 is done) closes the record; the next tick deletes its reminder (delete_reminder.swift, by its exact title) and says
 so in one line. A later block of the same channel opens a new record.
6. Settled elsewhere (settle / reconcile; two login records stayed open although
 later jobs had submitted the form / found the step void, and AI Legion listed both to him as logins he still owed):
 a later job on the same matter (same Claude session as a source job, the record's entry link, or its own subject
 words in the same project) whose result's conclusion says it went through (submitted / done ...) or is void (voided /
 cannot be done ...) clears the record like an UNBLOCKED line; the same job reporting the block again, or a sentence on the
 matter saying it still waits, keeps it open. Checked on every ended job (scan_job), every RECHECK_MIN in the
 service's tick, and before a listing for him (`list`), newest related job first; system_note stays read-only (a
 test building a prompt must never change the live records,).
7. Admit by matter, not channel name (a follow-up opened a closed matter's entry again under
 another channel name, from free text with no entry / tried, in a result that itself said the step was no longer needed): a job's
 result opens a record only from a `BLOCKED:` line carrying both an entry and what was tried (the free-text fallback
 stays for pending / patrol / hb_doctor), and not when that job's own conclusion says the matter is done or void, nor
 when its words (subject, reason, entry, tried) name a matter a closed record already ended (admit). `clear` deletes
 the reminder at once and confirms in the reminders list that it is gone (drop_reminders); a deletion counts only once a
 read-back no longer finds the title (delete_reminder).
8. His own step done (a payment he made
 stayed open for three hours): reconcile also reads two completion signals of a step only he could do. (a) His
 own words after the block was told (state/web/chat.jsonl, web and voice): a sentence naming the matter (its channel,
 or any 4-character run of its own words, e.g. a vendor name) with paid / already paid / logged in / scanned / signed / done ..., not about
 AI Legion's own work and not negated (his_said). (b) A probe the agent left on its BLOCKED line,
 `| check: python3 tenthlegion/tools/checks/<name>.py` (only committed read-only scripts in that folder are ever run, no
 shell; done = exit 0 AND a `state=paid|done` line AND no arrears / unpaid / failure words), run by the service tick
 and `list` every RECHECK_MIN, never by system_note (probe); a matter with a known check (a cloud top-up ->
 cloud_balance.py) gets it even when its record has none (MATTER_CHECKS). A reminder that fails to delete is told in
 chat once and retried every tick.
9. Not reopened right after it ended (the user paid one bill and told AI Legion to handle another account itself): a channel
 he closed (AI Legion's `clear` on his word, his own words, a check) or a job settled is not reopened for QUIET_H hours by
 a job, pending, the patrol or hb_doctor; and a matter whose read-only check already says done (MATTER_CHECKS) is
 not opened at all. `blocked.py report` (AI Legion, on his word) still reopens it.
10. Closed only on a verified done (after an "all tasks done" claim once rested on a
 half-loaded page): a job's "done" settles a record only when that job's supervisor accepted it and its result passes
 donecheck.verify (the one completion gate shared with supervise, pending and the chat reply); otherwise the record
 stays open with `unproven` saying why. A void (voided / cannot be done) needs no proof, unless it is void because it was done.
11. Deleted is checked again (a reminder deleted and read back
 gone was still on his list the next morning with the same EventKit id: iCloud sync put
 it back after the delete). A closed record's reminder is read again every VERIFY_EVERY_MIN for VERIFY_H hours after
 it was deleted and deleted again if it came back, with one chat line. Every closed record is also noted to
 remindcheck.py (reminder check), which checks the other reminders AI Legion built against it.
12. One state, read live right before the user is told or reminded (the user scanned and said "done, authorised"
 the running agent logged "authorization succeeded", the remaining check was done shortly after, and then the 30-minute timer
 still produced a "you need to log in to X" item). The record
 was one copy and the matter's real state another, and the timer fired from the record alone. Now every tick reads
 the matter's live sources through livecheck.py and writes what they say into the record at once (settle_by_him):
 the user's words (also a short "done, authorized" answering a AI Legion line that names the matter within CTX_MIN, or, with only
 one record open, any phone-step done word), an agent on the matter (running or ended, started after the block)
 writing that the login / authorization went through (agent_said), and the matters.py item this login was for
 verified (matter_said); and right before a tell or a reminder the full reconcile (later jobs, probes) runs first,
 so nothing goes out for a step no longer on him.
13. Only the matter's own evidence closes it (was closed as done by
 a project's job-site login job, because its result carried a QR page on the same AI Legion host and the
 agent line "the login success page only appears after the code is scanned" passed as a login done). A link that is only a site's root (the AI Legion host
 itself) ties no job to a record; an agent's progress line counts only when it names the matter, or comes from a job
 handed this matter in its prompt or running in the source job's own session; a "login success page / screen" is a page, not a login done.
14. Not his at all: a block asking him to open Safari / add
 the page to the home screen / allow Web Push is never opened, kept or reminded while a native phone app is paired
 (link/pushroute.py wrong_ask): that app's push is APNs, waiting on the developer account, an agent's continuation.
15. A progress line is evidence only as a result (was
 closed and its reminder deleted on "in the browser where you are signed in to Google", half a sentence of the agent's instruction in a
 message that began "still not changed... no usable Google sign-in"). agent_said took any sentence of the log with a login-done word,
 alone, whatever its message and the job's result said. Now the word must report the event, not describe a place
 (livecheck.placed); the newest message that speaks of the matter decides, and one that says it is still open voids
 itself and everything before it (still_open); an ended job whose result says so closes nothing.
State: <dispatch state>/blocked/state.json. CLI: `blocked.py report|clear|list [--open]|tick`.
Python 3.9 compatible (imported by the AI Legion service, pending.py, patrol.py, hb_doctor.py).
"""
from __future__ import annotations

import fcntl
import functools
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.localtz
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 the user's local zone: what he is shown; records stay on TZ
from core import i18n, owner, steady  # noqa: E402 interface language of the chat lines and reminders
from core import quiet as pushfilter  # noqa: E402 what reaches his chat carries no technical detail
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
import livecheck  # noqa: E402 the matter's live sources, read right before any nag (rule 12)
from link import pushroute  # noqa: E402 rule 14: a home-screen / Web Push ask is not his while the native app is paired

TZ = localtz.STORE
ROOT = Path(__file__).resolve().parents[2]
REMIND_DIR = ROOT / "skills" / "reminders-date"
REMIND_LIST = localtz.setting("reminders_list", "AI Legion")   # the Reminders list (config `reminders_list`)
REMIND_MIN = float(os.environ.get("BLOCKED_REMIND_MIN") or 0)      #: he is away by default, so at once
WAKING = (8, 22)                # his local hours in which a reminder may ring
QUIET_HOURS = "0-8"             #... and in which the chat is left alone (env PENDING_QUIET_HOURS, "" = none)
AWAKE_SEC = 1800                # he wrote this recently: he is up, quiet hours or not
RETRY_MIN = 10
KEEP_DAYS = 30
QUIET_H = 12
RECHECK_MIN = 5
VERIFY_H = 24
VERIFY_EVERY_MIN = 10
TITLE = i18n.t("server.blocked.title")

# A step only his own phone / face can do; a password, an SMS / email code or a slider is the agent's (selfdo.py).
MUST_HIM = re.compile(
    i18n.pattern("patterns.blocked.him"), re.I)
# A bare QR login is the agent's; it counts only with his phone / app, risk
# control or "only by scanning" beside it.
QR = re.compile(i18n.pattern("patterns.blocked.qr"), re.I)
QR_HIM = re.compile(i18n.pattern("patterns.blocked.qr_him"), re.I)
CONTEXT = re.compile(i18n.pattern("patterns.blocked.context"), re.I)
NEGATED = re.compile(i18n.pattern("patterns.blocked.negated"))
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|`[^`\n]*`")
SENTENCE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+")
LINE = re.compile(r"^\s*[-*]?\s*BLOCKED:\s*(.+)$", re.M)
UNLINE = re.compile(r"^\s*[-*]?\s*UNBLOCKED:\s*(.+)$", re.M)
URL = re.compile(r"https?://[^\s\uff0c,\u3002\uff1b;\uff09)\u300d]+")
SHOT = re.compile(r"/[^\s\uff0c,\u3002\uff1b;\uff09)\u300d]+\.(png|jpe?g)", re.I)
# Canonical channel names; first match wins (a sentence names the channel it is about).
CHANNELS = (
    (i18n.t("server.blocked.ch_boss"), i18n.pattern("patterns.blocked.ch_boss")), (i18n.t("server.blocked.ch_xhs"), i18n.pattern("patterns.blocked.ch_xhs")), (i18n.t("server.blocked.ch_maimai"), i18n.pattern("patterns.blocked.ch_maimai")),
    (i18n.t("server.blocked.ch_guopin"), i18n.pattern("patterns.blocked.ch_guopin")), (i18n.t("server.blocked.ch_zhilian"), i18n.pattern("patterns.blocked.ch_zhilian")), (i18n.t("server.blocked.ch_liepin"), i18n.pattern("patterns.blocked.ch_liepin")), (i18n.t("server.blocked.ch_51job"), i18n.pattern("patterns.blocked.ch_51job")),
    (i18n.t("server.blocked.ch_nowcoder"), i18n.pattern("patterns.blocked.ch_nowcoder")), ("LinkedIn", i18n.pattern("patterns.blocked.ch_linkedin")), (i18n.t("server.blocked.ch_aiqicha"), i18n.pattern("patterns.blocked.ch_aiqicha")), (i18n.t("server.blocked.ch_qcc"), i18n.pattern("patterns.blocked.ch_qcc")),
    (i18n.t("server.blocked.ch_tianyancha"), i18n.pattern("patterns.blocked.ch_tianyancha")), (i18n.t("server.blocked.ch_zhihu"), i18n.pattern("patterns.blocked.ch_zhihu")), (i18n.t("server.blocked.ch_wechat"), i18n.pattern("patterns.blocked.ch_wechat")), ("WhatsApp", r"WhatsApp"),
    ("iMessage", r"iMessage"), ("Google", i18n.pattern("patterns.blocked.ch_google")), ("Outlook", r"Outlook|Microsoft"), ("Mail", r"Mail\.app"),
    ("GovID", r"GovID"), (i18n.t("server.blocked.ch_taobao"), i18n.pattern("patterns.blocked.ch_taobao")), (i18n.t("server.blocked.ch_jd"), i18n.pattern("patterns.blocked.ch_jd")), (i18n.t("server.blocked.ch_alipay"), i18n.pattern("patterns.blocked.ch_alipay")),
    (i18n.t("server.blocked.ch_bilibili"), i18n.pattern("patterns.blocked.ch_bilibili")), (i18n.t("server.blocked.ch_douyin"), i18n.pattern("patterns.blocked.ch_douyin")), (i18n.t("server.blocked.ch_feishu"), i18n.pattern("patterns.blocked.ch_feishu")), (i18n.t("server.blocked.ch_dingtalk"), i18n.pattern("patterns.blocked.ch_dingtalk")),
)


def now_ts() -> float:
    return time.time()


# ---------------------------------------------------------------- when his reminder rings (rule 4)

_DATE = r"(?<![\d./-])(?P<m>1[0-2]|0?[1-9])\s*[/\u6708]\s*(?P<d>3[01]|[12]\d|0?[1-9])(?!\d|/\d)\s*\u65e5?(?:\s*[\uff08(][^\uff09)]{1,3}[\uff09)])?" \
        r"(?:\s*(?P<h>[01]?\d|2[0-3])[:\uff1a](?P<mi>[0-5]\d))?"
DUE_RES = (re.compile("(?:" + i18n.pattern("patterns.blocked.due_word") + r")[^\n\uff0c,\u3002\uff1b;\d]{0,12}" + _DATE, re.I),
           re.compile(_DATE + r"\s*(?:" + i18n.pattern("patterns.blocked.due_after") + ")", re.I))
NOT_HIS_TAG = "says he is not needed: "
NOT_NEEDED = re.compile(i18n.heard("patterns.blocked.not_needed"), re.I)
LIVE_CODE = re.compile(r"(?:https?://)?[^\s<>()\uff08\uff09]*(?:qrlogin|swk_qr|singpass\.gov)[^\s<>()\uff08\uff09]*", re.I)


def local_now() -> datetime:
    return datetime.fromtimestamp(now_ts(), localtz.zone())


def deadline_of(text, now=None):
    """The deadline TEXT states, on his clock; None when its dates are no deadline."""
    now = now or local_now()
    m = next((m for rx in DUE_RES for m in [rx.search(str(text or ""))] if m), None)
    if not m:
        return None
    try:
        at = now.replace(month=int(m["m"]), day=int(m["d"]), hour=int(m["h"] or 23), minute=int(m["mi"] or (0 if m["h"] else 59)),
                         second=0, microsecond=0)
        return at if at > now - timedelta(days=60) else at.replace(year=at.year + 1)
    except ValueError:
        return None


def plan_due(end, now=None):
    """When his reminder rings: 10:00 three days ahead of END (five or more left), one day ahead, else the next waking
 moment before it; without a deadline, or past it, the next 10:00. Never at night."""
    now = now or local_now()
    at10 = lambda d: d.replace(hour=10, minute=0, second=0, microsecond=0)
    next10 = at10(now) if now.hour < 10 else at10(now + timedelta(days=1))
    if not end or end <= now:
        return next10
    for ahead in ((3, 1) if end - now >= timedelta(days=5) else (1,)):
        if at10(end - timedelta(days=ahead)) > now:
            return at10(end - timedelta(days=ahead))
    if WAKING[0] <= now.hour < WAKING[1]:
        return (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
    day = now if now.hour < WAKING[0] else now + timedelta(days=1)
    return day.replace(hour=WAKING[0], minute=0, second=0, microsecond=0)


def no_code(text) -> str:
    """TEXT without the link of a live login code: it is dead within minutes, so it is never his entry."""
    return LIVE_CODE.sub("", str(text or "")).strip()


def quiet(now=None) -> bool:
    """Night on his clock and he has not just written: nothing goes to the chat (a fake claude means a test: off)."""
    hours = os.environ.get("PENDING_QUIET_HOURS", "" if os.environ.get("DISPATCH_CLAUDE_BIN") else QUIET_HOURS)
    now = now or now_ts()
    a, _, b = hours.partition("-")
    if not b or not int(a) <= datetime.fromtimestamp(now, localtz.zone()).hour < int(b):
        return False
    return not livecheck.his_words(now - AWAKE_SEC, CHAT_FILE)


def fmt(ts) -> str:
    """An epoch on the user's wall clock, labelled."""
    d = datetime.fromtimestamp(ts, localtz.zone())
    return f"{d:%m/%d %H:%M} {localtz.abbr(d)}"


def default_state() -> Path:
    """The dispatch state dir as dispatch.py computes it (hb_doctor runs outside the service)."""
    base = os.environ.get("DISPATCH_STATE") or jvhome.state("dispatch")
    return Path(base)


def path_of(state) -> Path:
    return Path(state) / "blocked" / "state.json"


@contextmanager
def locked(state):
    p = path_of(state)
    p.parent.mkdir(parents=True, exist_ok=True)
    with steady.lock(p.with_suffix(".lock")) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load(state) -> dict:
    try:
        st = json.loads(path_of(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("records", [])
    return st


def save(state, st):
    p = path_of(state)
    steady.once(p, json.dumps(st, ensure_ascii=False, indent=1))


def channel_of(text) -> str:
    for name, pat in CHANNELS:
        if re.search(pat, str(text or ""), re.I):
            return name
    return ""


def key_of(channel) -> str:
    return channel_of(channel) or re.sub(r"\s+", "", str(channel or "")).lower()


def entry_of(text) -> str:
    m = URL.search(str(text or "")) or SHOT.search(str(text or ""))
    return m.group(0) if m else ""


def needs_him(text) -> dict | None:
    """One block only the user can clear (his phone / face, in a login or risk-control context, on a named channel):
 {channel, reason, entry}; None otherwise (an agent-doable login, a vague sentence, a negated one)."""
    for s in SENTENCE.findall(QUOTED.sub("", str(text or ""))):
        m = MUST_HIM.search(s) or (QR.search(s) if QR_HIM.search(s) else None)
        if not m or not CONTEXT.search(s) or NEGATED.search(s[:m.start()]):
            continue
        ch = channel_of(s)
        if ch:
            return {"channel": ch, "reason": " ".join(s.split())[:160], "entry": entry_of(s)}
    return None


def parse_line(body) -> dict | None:
    parts = [p.strip() for p in str(body).split("|")]
    if not parts or not parts[0]:
        return None
    rec = {"channel": channel_of(parts[0]) or parts[0][:40], "subject": parts[0][:120],
           "reason": parts[1][:200] if len(parts) > 1 else "",
           "entry": parts[2][:300] if len(parts) > 2 else "", "tried": ""}
    for p in parts[3:]:
        m = re.match(r"^(check|" + i18n.pattern("patterns.blocked.check_word") + r")\s*[:\uff1a]\s*(.+)$", p, flags=re.I)
        if m:
            rec["check"] = m.group(2).strip()[:400]
        else:
            rec["tried"] = re.sub(r"^(tried|" + i18n.pattern("patterns.blocked.tried_word") + r")\s*[:\uff1a]\s*", "", p, flags=re.I)[:200]
    return rec


def scan(text) -> tuple:
    """(blocks, recovered channels) in a job's result: explicit BLOCKED / UNBLOCKED lines, else free-text blocks."""
    text = str(text or "")
    blocks = [b for b in (parse_line(m) for m in LINE.findall(text)) if b]
    if not blocks:
        b = needs_him(LINE.sub("", text))
        blocks = [dict(b, tried="", subject="")] if b else []
    ups = [channel_of(m) or m.split("|")[0].strip()[:40] for m in UNLINE.findall(text)]
    up_keys = {key_of(u) for u in ups}
    return [b for b in blocks if key_of(b["channel"]) not in up_keys], ups


def report(state, channel, reason="", entry="", tried="", source="", origin=None, project="", job="", now=None,
           subject="", check="") -> dict:
    """Open (or refresh) the one record of CHANNEL; returns it. Dedupe: an open record is never opened twice."""
    now = now or now_ts()
    k = key_of(channel)
    with locked(state):
        st = load(state)
        rec = next((r for r in st["records"] if r["key"] == k and r["status"] == "open"), None)
        done = next((r for r in st["records"] if r["key"] == k and r["status"] != "open" and source.startswith("job ")
                     and source in r["sources"]), None)
        if done and not rec:        # a job's old block, seen again after he cleared it, does not reopen it
            return dict(done)
        quiet = next((r for r in st["records"] if r["key"] == k and r["status"] != "open" and source != "cli"
                      and now - (r.get("cleared_at") or 0) < QUIET_H * 3600
                      and (r.get("cleared_by") in ("cli", owner.ref(), "check") or (r.get("settled") or {}).get("kind"))), None)
        if quiet and not rec:       # rule 9: he (or a check) just ended it; only `blocked.py report` reopens it
            return dict(quiet)
        if rec:
            rec["last_seen"] = now
            rec["seen"] = rec.get("seen", 1) + 1
            rec["entry"] = rec.get("entry") or entry
            rec["tried"] = rec.get("tried") or tried
            rec["origin"] = rec.get("origin") or origin
            rec["subject"] = rec.get("subject") or subject
            rec["check"] = check or rec.get("check") or ""
            if source and source not in rec["sources"]:
                rec["sources"].append(source)
        else:
            rec = {"key": k, "channel": channel_of(channel) or str(channel)[:40], "subject": subject, "check": check, "reason": reason,
                   "entry": entry,
                   "tried": tried, "sources": [source] if source else [], "origin": origin, "project": project,
                   "job": job, "status": "open", "since": now, "last_seen": now, "seen": 1, "told_at": None,
                   "reminder": None}
            st["records"].append(rec)
        save(state, st)
        return dict(rec)


def clear(state, channel=None, by="", now=None, source=None) -> bool:
    """Mark CHANNEL (or every open record SOURCE reported) recovered; the next tick deletes its reminder. False when
 nothing was blocked."""
    now = now or now_ts()
    k = key_of(channel) if channel else None
    with locked(state):
        st = load(state)
        hit = False
        for r in st["records"]:
            if r["status"] == "open" and (r["key"] == k or source and source in r["sources"]):
                r.update(status="cleared", cleared_at=now, cleared_by=by)
                hit = True
        if hit:
            save(state, st)
        return hit


def open_records(state, recheck=True) -> list:
    """Open records; first re-checked against the latest related job results (reconcile), so a list never shows a
 matter another job has since finished or found void."""
    if recheck:
        try:
            reconcile(state)
        except OSError:
            pass
    return [r for r in load(state)["records"] if r["status"] == "open"]


def admit(state, b, job) -> str:
    """Why a job's block must not be opened ("" = open it): no entry / tried, the job's own conclusion says the matter
 is done or void, or its words name a matter a closed record already ended (rule 7)."""
    if not (b.get("entry") or "").strip() or not (b.get("tried") or "").strip():
        return "no entry / tried"
    if not_his(b):
        return "not his: " + not_his(b)[:60]
    cand = {"key": key_of(b["channel"]), "channel": b["channel"], "subject": b.get("subject") or "",
            "entry": b.get("entry") or "", "project": job.get("project") or ""}
    kind, ev = outcome(cand, dict(job, result=LINE.sub("", str(job.get("result") or ""))), strong=False)
    if kind in ("done", "void"):
        return f"job says {kind}: {ev[:80]}"
    text = " ".join(str(b.get(k) or "") for k in ("subject", "reason", "entry", "tried"))
    for r in load(state)["records"]:
        if r["status"] != "open" and r["key"] != cand["key"] and anchors(r)[1] and mentions(text, anchors(r)[1]):
            return f"same matter as closed {r['channel']}"
    return ""


def not_his(rec) -> str:
    """Rule 14: why this block is no step of his at all (a home-screen / Web Push ask while a native app is paired, or the
 agent's own words say the user is not needed:)."""
    said = NOT_NEEDED.search(" ".join(str(rec.get(k) or "") for k in ("subject", "reason")))
    if said:
        return NOT_HIS_TAG + said.group(0)
    return pushroute.wrong_ask(" ".join(str(rec.get(k) or "") for k in ("channel", "subject", "reason", "entry")))


def drop_not_his(state, now=None) -> list:
    """Rule 14: close every open record that is no step of his (void, the reminder deleted on this tick)."""
    now = now or now_ts()
    out = []
    with locked(state):
        st = load(state)
        for r in st["records"]:
            why = r["status"] == "open" and not_his(r)
            if why:
                r.update(status="cleared", cleared_at=now, cleared_by="pushroute",
                         settled={"kind": "void", "job": "pushroute", "evidence": why})
                out.append(r["channel"])
        if out:
            save(state, st)
    return out


def already_done(b) -> str:
    """A new block whose matter has a read-only check that already says done (paid): its evidence, else ""."""
    return probe({"channel": b.get("channel"), "subject": b.get("subject"), "reason": b.get("reason"),
                  "check": b.get("check") or ""}) if check_of(b) else ""


def scan_job(state, job) -> list:
    """Every ended job's result: report its explicit, complete blocks (rule 7), clear its recoveries, settle the open
 records it finished or voided. Returns the channels it reported."""
    text = str(job.get("result") or "")
    blocks = [b for b in (parse_line(m) for m in LINE.findall(text)) if b]
    ups = scan(text)[1]
    up_keys = {key_of(u) for u in ups}
    for u in ups:
        clear(state, u, by=job.get("id") or "")
    kept = []
    for b in blocks:
        if key_of(b["channel"]) in up_keys:
            continue
        why = admit(state, b, job) or (already_done(b) and "check says done")
        if why and not any(r["key"] == key_of(b["channel"]) for r in open_records(state, recheck=False)):
            continue
        got = report(state, b["channel"], b["reason"], b["entry"], b.get("tried", ""), source=f"job {job.get('id')}",
                     origin=job.get("origin"), project=job.get("project") or "", job=job.get("id") or "",
                     subject=b.get("subject") or "", check=b.get("check") or "")
        if got["status"] == "open":
            kept.append(b)
    settle_with(state, [job])
    return [b["channel"] for b in kept]


# ---------------------------------------------------------------- settled by a later job (rule 6)

JOB_ID = re.compile(r"J\d{8}-\d{6}-[0-9a-f]{4}")
DONE = re.compile(i18n.pattern("patterns.blocked.done"), re.I)
VOID = re.compile(i18n.pattern("patterns.blocked.void"), re.I)
NOT_YET = re.compile(i18n.pattern("patterns.blocked.not_yet"))
FAILED = re.compile(r"^[^\uff0c,\uff1b;]{0,6}(" + i18n.pattern("patterns.blocked.failed") + ")")
STILL = re.compile(i18n.pattern("patterns.blocked.still"))
NO_LOGIN = re.compile(i18n.pattern("patterns.blocked.no_login"), re.I)
SPLIT = re.compile(r"[\u3001\uff0c,\uff08\uff09()\u300c\u300d\u300a\u300b\s/|\uff1a:\u00b7\-\u2014]+")


def ts_of(job):
    try:
        return datetime.fromisoformat(job.get("finished") or job.get("created") or "").replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return None


def anchors(rec) -> tuple:
    """(entry links, subject words) that tie a job to this record's matter; a bare channel name (GovID) is no tie."""
    urls, words = _anchors(str(rec.get("entry") or ""), str(rec.get("subject") or ""), str(rec.get("channel") or ""),
                           i18n.pattern("patterns.blocked.entry_word"))
    return set(urls), set(words)


@functools.lru_cache(maxsize=512)
def _anchors(entry, subject, channel, entry_word) -> tuple:
    """anchors of these texts, worked out once: a tick asks ~1900 times about a few records."""
    urls = {u for u in URL.findall(f"{entry} {subject}")
            if re.search(r"^https?://[^/]+/[^/\s]", u)}     # rule 13: a bare site root ties nothing
    words = set()
    for part in SPLIT.split(f"{subject} {channel}"):
        part = re.sub(r"^(entry|" + entry_word + ")", "", part.strip(), flags=re.I)
        if len(part) >= 4 and re.search(r"[\u4e00-\u9fff]", part) and not any(
                re.fullmatch(pat, part, re.I) for _, pat in CHANNELS):
            words.add(part)
    return urls, words


def mentions(text, words) -> bool:
    """A subject word, or any 6-character run of a longer one, appears in TEXT (a long app name matches its shorter core name)."""
    for w in words:
        if w in text or any(w[i:i + 6] in text for i in range(max(0, len(w) - 5))):
            return True
    return False


def names(rec, text) -> bool:
    """TEXT names this record's matter: its entry link, its own subject words, or its channel."""
    urls, words = anchors(rec)
    pat = next((p for n, p in CHANNELS if n == rec.get("channel")), None)
    return any(u in text for u in urls) or mentions(text, words) or bool(pat and re.search(pat, text, re.I))


def related(rec, job, sessions) -> str:
    """"strong" = the job was handed this matter (its prompt names it), "weak" = only the same session or a mention in
 its result, "" = unrelated."""
    prompt = str(job.get("prompt") or "")
    same_session = bool(job.get("session") and job["session"] in sessions)
    urls, words = anchors(rec)
    if any(u in prompt for u in urls) or (same_session and names(rec, prompt)) or (
            words and (not rec.get("project") or rec["project"] == job.get("project")) and mentions(prompt, words)):
        return "strong"
    result = str(job.get("result") or "")
    if same_session or any(u in result for u in urls) or (
            words and (not rec.get("project") or rec["project"] == job.get("project")) and mentions(result, words)):
        return "weak"
    return ""


def outcome(rec, job, strong=True, others=()) -> tuple:
    """("open"|"done"|"void"|"", evidence) for one related job's result: open = it still reports or describes the
 block; done / void = a sentence on the matter (or, when the job was handed this matter, its lead lines) says it
 went through or is void; a sentence naming another record's matter and not this one never counts (a follow-up saying a different step was done once closed an unrelated record); "" = nothing decisive."""
    text = str(job.get("result") or "")
    if not text.strip():
        return "", ""
    blocks, ups = scan(text)
    if any(b["channel"] and key_of(b["channel"]) == rec["key"] for b in blocks):
        return "open", i18n.t("server.blocked.again")
    if any(key_of(u) == rec["key"] for u in ups):
        return "done", "UNBLOCKED"
    _, words = anchors(rec)
    body = QUOTED.sub("", LINE.sub("", text))
    lead = "\n".join(l for l in body.strip().splitlines()[:3])
    for s in SENTENCE.findall(body):
        if words and mentions(s, words) and STILL.search(s):
            return "open", " ".join(s.split())[:120]
    for s in SENTENCE.findall(body):
        own = names(rec, s)
        if not (own or (strong and s in lead)) or (not own and any(names(o, s) for o in others)):
            continue
        for kind, pat in (("void", VOID), ("done", DONE)):
            for m in pat.finditer(s):
                if NOT_YET.search(s[max(0, m.start() - 4):m.start()]) or (kind == "done" and FAILED.search(s[m.end():])):
                    continue
                return kind, " ".join(s.split())[:120]
    return "", ""


def source_ids(rec) -> set:
    return set(JOB_ID.findall(" ".join(rec.get("sources") or []) + " " + (rec.get("job") or "")))


def source_sessions(state, rec) -> set:
    out = set()
    for jid in source_ids(rec):
        try:
            sid = json.loads((Path(state) / f"{jid}.json").read_text(encoding="utf-8")).get("session")
        except (OSError, ValueError):
            continue
        if sid:
            out.add(sid)
    return out


def verdict(rec, jobs, sessions=(), others=()) -> tuple:
    """The newest decisive related job: (kind, job id, evidence) or None. A source job counts only for a result it wrote
 after the block was last reported (a later turn of the same job)."""
    srcs = source_ids(rec)
    sessions = set(sessions) | {j.get("session") for j in jobs if j.get("id") in srcs and j.get("session")}
    for job in sorted(jobs, key=lambda j: ts_of(j) or 0, reverse=True):
        t = ts_of(job)
        if t is not None and t < (rec["last_seen"] if job.get("id") in srcs else rec["since"]):
            continue
        if job.get("id") in srcs and t is None:
            continue
        tie = related(rec, job, sessions)
        if not tie:
            continue
        kind, ev = outcome(rec, job, tie == "strong", others)
        if kind == "open":
            return None
        if kind:
            return kind, job.get("id") or "", ev
    return None


def job_records(state, since=None) -> list:
    """Ended jobs with a result, those that ended from SINCE on when given: verdict looks at no older one. Every
 recheck (5 min) read all ~3200, which kept them in the service's memory for good (M0007, 2026-12-29)."""
    d = livecheck._shared_jobs(state)
    if d:
        ended = d.jobs_named([r["id"] for r in d.job_index() if r["status"] not in ("queued", "running")
                              and (since is None or (ts_of(r) or since) >= since)])
        return [j for j in ended if j.get("status") not in ("queued", "running") and j.get("result")]
    out = []
    for p in Path(state).glob("J*.json"):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if j.get("status") not in ("queued", "running") and j.get("result"):
            out.append(j)
    return out


def settle_with(state, jobs, now=None) -> list:
    """Close every open record that JOBS show finished or void (the next tick deletes its reminder and says so).
 Returns [(channel, kind, job id, evidence)]."""
    now = now or now_ts()
    out = []
    with locked(state):
        st = load(state)
        live = [r for r in st["records"] if r["status"] == "open"]
        if not live:
            return out
        changed = False
        for r in live:
            v = verdict(r, jobs, source_sessions(state, r), [o for o in st["records"] if o is not r and o["key"] != r["key"]])
            if not v:
                continue
            kind, jid, ev = v
            why = unproven(r, kind, next((j for j in jobs if j.get("id") == jid), {}), ev)
            if why:                 # rule 10: a "done" the completion check does not pass keeps the record open
                if r.get("unproven") != why:
                    r["unproven"], changed = why, True
                continue
            r.pop("unproven", None)
            r.update(status="cleared", cleared_at=now, cleared_by=jid, settled={"kind": kind, "job": jid, "evidence": ev})
            out.append((r["channel"], kind, jid, ev))
        if out or changed:
            save(state, st)
    return out


def unproven(rec, kind, job, ev="") -> str:
    """Rule 10: why JOB's "done" must not close REC ("" = it may): its own supervisor did not accept it, or the shared
 completion check (donecheck.verify) fails its result. A void needs no proof, unless it is void because it was done
."""
    import donecheck            # lazy: hb_doctor imports this module outside the service
    if not job or (kind != "done" and not any(donecheck.claim_sentences(ev))):
        return ""
    sup = (job.get("supervise") or {}).get("verdict")
    if sup not in (None, "done", "need_user", "unchecked"):
        return i18n.t("server.blocked.unaccepted", sup=sup)
    about = " ".join(str(rec.get(k) or "") for k in ("channel", "subject", "reason", "entry")) + "\n" + str(job.get("prompt") or "")
    try:
        res = donecheck.verify(str(job.get("result") or ""), about, by=job.get("id") or "",
                               items=donecheck.matters.item_keys(" ".join(str(rec.get(k) or "") for k in ("channel", "subject"))))
    except Exception as e:      # noqa: BLE001 a broken check never closes a record
        return i18n.t("server.blocked.check_err", e=e)[:120]
    return "" if res["ok"] else i18n.t("server.blocked.sep").join(res["problems"][:3])


CHAT_FILE = Path(os.environ.get("BLOCKED_CHAT_FILE") or default_state().parent / "web" / "chat.jsonl")
CHAT_TAIL = livecheck.CHAT_TAIL
CTX_MIN = 30                # a AI Legion line this recent names the matter his short answer is about (rule 12)
HIS_DONE, NOT_HIS = livecheck.HIS_DONE, livecheck.NOT_HIS


def his_messages(since, chat=None) -> list:
    """the user's own chat / voice messages after SINCE: [(ts, text)], newest last."""
    return [(w["at"], w["own"]) for w in livecheck.his_words(since, chat or CHAT_FILE)]


def loose_names(rec, text) -> bool:
    """Like names, but any 4-character run of the matter's own words counts (the user says the vendor name, not the full "vendor top-up payment")."""
    if names(rec, text):
        return True
    words = anchors(rec)[1] | {w for w in SPLIT.split(rec.get("channel") or "") if len(w) >= 4}
    return any(w[i:i + 4] in text for w in words for i in range(len(w) - 3))


def his_said(rec, chat=None, sole=False, others=()) -> str:
    """The sentence in which he said, after the block was told, that he did this step himself ("" if none). The
 sentence names the matter, or it names nothing and (rule 12) the AI Legion line he answered within CTX_MIN put only
 this matter to him, none of OTHERS, or SOLE (the only record, open then too) and the sentence is about a step on his phone
 (authorization succeeded / scanning done / logged in)."""
    known = " ".join(str(rec.get(k) or "") for k in ("channel", "subject", "reason"))
    for w in reversed(livecheck.his_words(rec.get("told_at") or rec["since"], chat or CHAT_FILE)):
        text = w["own"]
        ctx = w["before"] if w["at"] - w["before_at"] <= CTX_MIN * 60 else ""
        for s in re.split(r"[\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]+", text):
            own = loose_names(rec, s) or loose_names(rec, text[:max(0, text.find(s))])
            hit = livecheck.his_done(s)
            if hit and not own:
                bare = not livecheck.names_else(livecheck.clause(text, s), known)
                one = bare and livecheck.puts_one(ctx, lambda x: loose_names(rec, x), [lambda x, o=o: names(o, x) for o in others])
                alone = sole and not any(o["since"] <= w["at"] <= (o.get("cleared_at") or w["at"]) for o in others)
                hit = hit if one else livecheck.his_done(s, step_only=True) if bare and alone else ""
            if hit:
                return " ".join(s.split())[:120]
    return ""


def live_jobs(state, since) -> list:
    """Job records (running or ended) touched since SINCE (minus an hour): the matter's live sources."""
    return livecheck.jobs_since(state, since)


def still_open(rec, text) -> bool:
    """TEXT (an agent's message or result) says REC's matter still waits: its BLOCKED line again, or a sentence naming it."""
    if outcome(rec, {"result": text})[0] == "open":
        return True
    b = needs_him(LINE.sub("", text))
    return bool(b and key_of(b["channel"]) == rec["key"]) or any(
        names(rec, s) and (STILL.search(s) or livecheck.STILL.search(s) or NO_LOGIN.search(s)) for s in SENTENCE.findall(QUOTED.sub("", text)))


def agent_said(state, rec, jobs, others=()) -> tuple:
    """(job id, sentence) in which an agent working on this matter (running or ended, started after the block) wrote
 that the login / authorization went through (rule 12), else None. A sentence not naming the matter counts only in
 a job tied to no other open record."""
    srcs = source_ids(rec)
    sessions = source_sessions(state, rec) | {j.get("session") for j in jobs if j.get("id") in srcs and j.get("session")}
    for job in sorted(jobs, key=lambda j: j.get("started") or j.get("created") or "", reverse=True):
        t = _iso_ts(job.get("started") or job.get("created"))
        if job.get("id") in srcs or t is None or t < rec["since"] - 120 or not related(rec, job, sessions):
            continue
        tie = related(rec, job, sessions)
        shared = any(related(o, job, source_sessions(state, o)) for o in others)
        if job.get("status") not in ("running", "queued") and still_open(rec, str(job.get("result") or "")):
            continue                # rule 15: its result outranks its progress
        for note in reversed(livecheck.agent_notes(state, job["id"])):
            if still_open(rec, note):
                break
            for s in reversed(livecheck.sentences(note)):
                own = names(rec, s) or loose_names(rec, s)
                if (own or (not shared and (tie == "strong" or job.get("session") in sessions))) and not (not own and any(names(o, s) for o in others)) and livecheck.passed(s):
                    return job["id"], " ".join(s.split())[:120]
    return None


def matter_said(rec, jobs) -> str:
    """Rule 12: the matters.py checklist item this login was for was verified done after the block ("" if not)."""
    import matters              # lazy: matters is light, but hb_doctor imports this module outside the service
    keys = matters.item_keys(f"{rec.get('channel') or ''} {rec.get('subject') or ''}")
    if not keys:
        return ""
    srcs = source_ids(rec)
    text = " ".join(str(rec.get(k) or "") for k in ("channel", "subject", "reason", "entry")) + " " + " ".join(
        str(j.get("prompt") or "")[:2000] for j in jobs if j.get("id") in srcs)
    for m in matters.find(text):
        its = [(k, (m.get("items") or {}).get(k) or {}) for k in keys]
        if all(it.get("status") == "verified" and float(it.get("verified_at") or 0) >= rec["since"] for _, it in its):
            return i18n.t("server.blocked.matter_done", name=m.get('name') or '', items=i18n.t("server.blocked.join").join(k for k, _ in its))
    return ""


def _iso_ts(iso):
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return None


CHECK_DIR = ROOT / "tenthlegion" / "tools" / "checks"
# A matter whose own read-only check exists here is checked even when its record carries none (records made before).
MATTER_CHECKS = ((re.compile(i18n.pattern("patterns.blocked.volc"), re.I), re.compile(i18n.pattern("patterns.blocked.pay")),
                  "cloud_balance.py"),)
CHECK_OK = re.compile(r"\bstate=(paid|done)\b")
CHECK_BAD = re.compile(i18n.pattern("patterns.blocked.check_bad"), re.I)


def check_of(rec) -> str:
    own = (rec.get("check") or "").strip()
    if own:
        return own
    text = f"{rec.get('channel') or ''} {rec.get('subject') or ''} {rec.get('reason') or ''}"
    return next((f"python3 {CHECK_DIR / name}" for who, what, name in MATTER_CHECKS
                 if who.search(text) and what.search(text)), "")


def check_argv(cmd) -> list:
    """The argv of a check command, or [] when it is not one: only `python3 tenthlegion/tools/checks/<name>.py [args]`, no
 shell (the scripts there are committed, reviewed and read-only by contract; an agent cannot hand the service an
 arbitrary command that could pay or change an account)."""
    import shlex
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return []
    if len(argv) < 2 or Path(argv[0]).name not in ("python3", "python") or any(re.search(r"[;&|`$<>]", a) for a in argv):
        return []
    script = Path(argv[1]) if Path(argv[1]).is_absolute() else ROOT / argv[1]
    script = script.resolve()
    if script.parent != CHECK_DIR.resolve() or script.suffix != ".py" or not script.is_file():
        return []
    return [sys.executable, str(script)] + argv[2:]


def probe(rec, run=None) -> str:
    """Run the record's read-only check; its last output line when it says the step is done (exit 0 AND a
 `state=paid|done` line AND no arrears / unpaid / failure words), else "" (rule 8)."""
    argv = check_argv(check_of(rec))
    if not argv:
        return ""
    try:
        r = (run or subprocess.run)(argv, capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    last = (r.stdout.strip().splitlines() or [""])[-1][:160]
    return last if r.returncode == 0 and CHECK_OK.search(last) and not CHECK_BAD.search(last) else ""


def settle_by_him(state, now=None, probes=True, chat=None, jobs=None) -> list:
    """Close open records whose step is no longer on him, read from the matter's live sources (rules 8, 12): his own
 words, an agent's progress line, the matter checklist, or the record's probe (only when PROBES)."""
    now = now or now_ts()
    found = []
    live = [r for r in load(state)["records"] if r["status"] == "open"]
    if live and jobs is None:
        jobs = live_jobs(state, min(r["since"] for r in live))
    lately = [r for r in load(state)["records"] if r["since"] >= now - 7 * 86400]
    for r in live:
        others = [o for o in live if o is not r]
        said = his_said(r, chat, sole=not others, others=[o for o in lately if o["key"] != r["key"]])
        ag = None if said else agent_said(state, r, jobs or [], others)
        mt = "" if said or ag else matter_said(r, jobs or [])
        got = "" if said or ag or mt or not probes else probe(r)
        ev = ((owner.ref(), i18n.t("server.blocked.he_said", said=said)) if said else (ag[0], i18n.t("server.blocked.agent_progress", ag=ag[1])) if ag else
              ("matters", mt) if mt else ("check", i18n.t("server.blocked.check", got=got)) if got else None)
        if ev:
            found.append((r["key"], r["since"], ev))
    out = []
    if not found:
        return out
    with locked(state):
        st = load(state)
        for key, since, (by, text) in found:
            for r in st["records"]:
                if r["key"] == key and r["since"] == since and r["status"] == "open":
                    r.update(status="cleared", cleared_at=now, cleared_by=by,
                             settled={"kind": "done", "job": by, "evidence": text})
                    out.append((r["channel"], "done", by, text))
        save(state, st)
    return out


def reconcile(state, now=None, probes=False) -> list:
    """Re-check every open record against all ended jobs in STATE (newest related first; see settle_with), then
 against his own words and, when PROBES, its check command (settle_by_him)."""
    live = [r for r in load(state)["records"] if r["status"] == "open"]
    if not live:
        return []
    out = settle_with(state, job_records(state, min(r["since"] for r in live)), now=now)
    return out + settle_by_him(state, now=now, probes=probes)


def report_step(state, job, x) -> bool:
    """pending.py / patrol.py: a leftover / stuck step that is such a block is reported here instead of held / asked."""
    b = needs_him(i18n.t("server.blocked.join_dot", step=x.get('step') or '', blocked_on=x.get('blocked_on') or '')) or needs_him(
        f"{x.get('step') or ''} {x.get('blocked_on') or ''}")
    if not_his({"subject": x.get("step"), "reason": x.get("blocked_on")}):
        return True             # rule 14: handled (never his), so pending / patrol do not hold or ask it either
    if not b:
        return False
    report(state, b["channel"], b["reason"], b["entry"] or entry_of(job.get("result") or ""), source=f"job {job.get('id')}",
           origin=job.get("origin"), project=job.get("project") or "", job=job.get("id") or "")
    return True


def title_of(rec) -> str:
    return TITLE.format(channel=rec["channel"])


def remind_cmd(rec, now) -> list:
    here = datetime.fromtimestamp(now, localtz.zone())
    due = plan_due(deadline_of(f"{rec.get('subject') or ''} {rec.get('reason') or ''}", here), here)
    where = no_code(rec.get("entry")) or i18n.t("server.blocked.entry_default")
    title = i18n.t("server.blocked.remind_title", title_of=title_of(rec), where=where[:80], abbr=localtz.abbr(due), due=due)
    notes = i18n.t("server.blocked.notes", channel=rec['channel'], reason=rec.get('reason') or i18n.t("server.blocked.reason_short"),
                   where=where, tried=rec.get('tried') or i18n.t("server.blocked.tried_default"))
    return ["swift", str(REMIND_DIR / "add_reminder.swift"), "--title", title, "--due", f"{due:%Y-%m-%d %H:%M}",
            "--tz", localtz.name(), "--list", REMIND_LIST, "--notes", notes, "--priority", "high", "--allow-agent"]


def run_swift(cmd) -> tuple:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)[:300]


def make_reminder(rec, now) -> tuple:
    cmd = remind_cmd(rec, now)
    ok, out = run_swift(cmd)
    return ok, cmd[cmd.index("--title") + 1], out


def reminder_count(title) -> int:
    """Incomplete reminders in REMIND_LIST whose title contains TITLE (delete_reminder.swift's dry run); -1 unknown."""
    ok, out = run_swift(["swift", str(REMIND_DIR / "delete_reminder.swift"), REMIND_LIST, title])
    m = re.search(r"dry-run: (\d+) match", out)
    return int(m.group(1)) if ok and m else -1


def delete_reminder(rec) -> tuple:
    """Delete this block's reminder by its exact title (never completes anything); ok only once a read-back finds no
 such title left (a zero-exit deletion that missed it, or one he already removed, is told apart by the read-back)."""
    title = rec["reminder"]["title"]
    ok, out = run_swift(["swift", str(REMIND_DIR / "delete_reminder.swift"), REMIND_LIST, title, "--yes"])
    left = reminder_count(title)
    if left == 0:
        return True, f"{out[-120:]}; read-back: gone"
    return False, f"{out[-160:]}; read-back: {'still there' if left > 0 else 'unreadable'} ({left})"


def drop_reminders(state, now=None, unremind=None) -> list:
    """Delete (and read back) the reminders of cleared records now, not on the next tick; the tick still tells the
 chat. Returns [(channel, ok, detail)]."""
    now = now or now_ts()
    unremind = unremind or delete_reminder
    out = []
    with locked(state):
        st = load(state)
        for r in st["records"]:
            rem = r.get("reminder") or {}
            if r["status"] == "cleared" and rem.get("made") and not rem.get("deleted_at"):
                ok, detail = unremind(r)
                rem.update(deleted_at=now) if ok else rem.update(delete_error=detail)
                out.append((r["channel"], ok, detail))
        save(state, st)
    return out


def tell_line(rec) -> str:
    """The chat line for a block: no job id, path or command in it, an entry only as a web link."""
    link = URL.search(no_code(rec.get("entry")))
    entry = i18n.t("server.blocked.entry", entry=link.group(0)) if link else i18n.t("server.blocked.entry_none")
    tried = pushfilter.untech(rec.get("tried") or "")
    tried = i18n.t("server.blocked.tried", tried=tried) if tried else ""
    who = i18n.t("server.blocked.who", project=rec['project'], job=rec['job']) if rec.get("job") else ""
    return i18n.t("server.blocked.tell", channel=rec['channel'], who=who, entry=entry, tried=tried,
                  reason=rec.get('reason') or i18n.t("server.blocked.reason"),
                  title=title_of(rec), list=REMIND_LIST)


def settled_line(r) -> str:
    s = r.get("settled") or {}
    if not s:
        return i18n.t("server.blocked.recovered", channel=r['channel'])
    what = i18n.t("server.blocked.done") if s["kind"] == "done" else i18n.t("server.blocked.void")
    job = s['job'] if re.match(r"J\d{8}-", str(s.get('job') or "")) else ""
    evidence = i18n.t("server.blocked.not_his_said") if str(s.get('evidence') or "").startswith(NOT_HIS_TAG) else s['evidence'][:60]
    return i18n.t("server.blocked.settled", subject=r.get('subject') or r['channel'], job=job, what=what,
                  evidence=pushfilter.untech(evidence))


def note_closed(r):
    """Tell the reminder check (remindcheck.py) a matter closed, so the other reminders AI Legion built for it are read."""
    try:
        import remindcheck
        s = r.get("settled") or {}
        remindcheck.note("blocked", i18n.t("server.blocked.closed_note", subject=r.get('subject') or r['channel'], settled_line=settled_line(r), evidence=s.get('evidence') or ''),
                         f"blocked.py {r['channel']}")
    except Exception:
        pass


def recheck_deleted(r, now, recount, unremind, out):
    """Rule 11: a deleted reminder that came back (iCloud sync) is deleted again, one chat line."""
    rem = r["reminder"]
    rem["verified_at"] = now
    if recount(rem["title"]) <= 0:
        return
    ok, detail = unremind(r)
    if ok:
        rem.update(resurrected=rem.get("resurrected", 0) + 1, redeleted_at=now)
        rem.pop("redelete_error", None)
        out.append((r.get("origin"), i18n.t("server.blocked.redeleted", title=rem['title'], list=REMIND_LIST, why=settled_line(r))))
    elif not rem.get("redelete_error"):
        rem["redelete_error"] = detail
        out.append((r.get("origin"), i18n.t("server.blocked.redelete_failed", title=rem['title'], list=REMIND_LIST,
                                             detail=detail[-120:], mins=VERIFY_EVERY_MIN)))


def tick(state, now=None, remind=None, unremind=None, recount=None) -> list:
    """Tell, remind, clean up. Returns [(origin, chat line)]. REMIND / UNREMIND / RECOUNT are injectable for tests; with
 UNREMIND injected and no RECOUNT, the rule-11 re-read is skipped (never a real Reminders read from a test)."""
    now = now or now_ts()
    if recount is None and unremind is None:
        recount = reminder_count
    remind, unremind = remind or make_reminder, unremind or delete_reminder
    out = []
    drop_not_his(state, now=now)
    live = [r for r in load(state)["records"] if r["status"] == "open"]
    due = any(not r.get("told_at") or (not (r.get("reminder") or {}).get("made") and now - (r.get("told_at") or now) >= REMIND_MIN * 60
                                        and now - (r.get("reminder") or {}).get("tried_at", 0) >= RETRY_MIN * 60)
              for r in live)
    if due or now - load(state).get("rechecked_at", 0) >= RECHECK_MIN * 60:
        reconcile(state, now=now, probes=True)      # rule 12: re-read the matter right before telling / reminding him
        with locked(state):
            st = load(state)
            st["rechecked_at"] = now
            save(state, st)
    elif live:
        settle_by_him(state, now=now, probes=False)  # his words / agents' progress / checklist: every tick, cheap
    with locked(state):
        st = load(state)
        for r in st["records"]:
            rem = r.get("reminder") or {}
            if r["status"] == "open":
                if not r.get("told_at") and not quiet(now):
                    r["told_at"] = now
                    out.append((r.get("origin"), tell_line(r)))
                if not rem.get("made") and now - (r.get("told_at") or now) >= REMIND_MIN * 60 \
                        and now - rem.get("tried_at", 0) >= RETRY_MIN * 60:
                    ok, title, detail = remind(r, now)
                    r["reminder"] = {"title": title, "made": ok, "tried_at": now, "detail": detail}
                    if not ok and not rem.get("detail"):        # told once; a success is already in the line above
                        out.append((r.get("origin"), i18n.t("server.blocked.remind_failed", channel=r['channel'], list=REMIND_LIST,
                                                            detail=detail[-120:], mins=RETRY_MIN)))
            elif r["status"] == "cleared":
                if rem.get("made"):
                    ok, detail = (True, "") if rem.get("deleted_at") else unremind(r)
                    if not ok:
                        r["reminder"]["delete_error"] = detail
                        if not r["reminder"].get("delete_told"):
                            r["reminder"]["delete_told"] = now
                            out.append((r.get("origin"), i18n.t("server.blocked.undelete", settled=settled_line(r),
                                                                list=REMIND_LIST, title=pushfilter.untech(rem['title']), detail=detail[-120:])))
                        continue
                    r["reminder"]["deleted_at"] = rem.get("deleted_at") or now
                    out.append((r.get("origin"), i18n.t("server.blocked.deleted", settled=settled_line(r), list=REMIND_LIST,
                                                        title=pushfilter.untech(rem['title']))))
                elif r.get("told_at"):
                    out.append((r.get("origin"), i18n.t("server.blocked.no_login", settled=settled_line(r))))
                r["status"] = "closed"
                note_closed(r)
            elif r["status"] == "closed" and recount and rem.get("made") and rem.get("deleted_at") \
                    and now - rem["deleted_at"] < VERIFY_H * 3600 \
                    and now - rem.get("verified_at", rem["deleted_at"]) >= VERIFY_EVERY_MIN * 60:
                recheck_deleted(r, now, recount, unremind, out)
        st["records"] = [r for r in st["records"] if r["status"] != "closed"
                         or now - (r.get("cleared_at") or r["since"]) < KEEP_DAYS * 86400]
        save(state, st)
    return out


def main(argv) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=f"Blocked channels only {owner.ref()} can unblock (tenthlegion/dispatch/blocked.py).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report")
    r.add_argument("channel")
    r.add_argument("--reason", default="")
    r.add_argument("--entry", default="")
    r.add_argument("--tried", default="")
    r.add_argument("--source", default="cli")
    c = sub.add_parser("clear")
    c.add_argument("channel")
    c.add_argument("--by", default="cli")
    ls = sub.add_parser("list")
    ls.add_argument("--open", action="store_true", help="only what still needs him (after re-checking later jobs)")
    a = ap.parse_args(argv)
    state = default_state()
    if a.cmd == "report":
        rec = report(state, a.channel, a.reason, a.entry, a.tried, source=a.source)
        print(f"blocked {rec['channel']} (seen {rec['seen']}x since {fmt(rec['since'])})")
    elif a.cmd == "clear":
        if not clear(state, a.channel, by=a.by):
            print(f"{a.channel} was not blocked")
            return 0
        print(f"cleared {a.channel}")
        bad = 0
        for ch, ok, detail in drop_reminders(state):
            print(f"reminder of {ch}: {'deleted, read back gone' if ok else 'NOT deleted: ' + detail}")
            bad += not ok
        return 1 if bad else 0
    else:
        for ch, kind, jid, ev in reconcile(state, probes=True):
            print(f"settled  {ch:10} by {jid} ({kind}): {ev[:60]}")
        for x in load(state)["records"]:
            if a.open and x["status"] != "open":
                continue
            rem = (x.get("reminder") or {}).get("title") or "-"
            print(f"{x['status']:8} {x['channel']:10} since {fmt(x['since'])}  reminder: {rem}  {x.get('reason', '')[:60]}")
    return 0


def system_note(blocked_py, state=None) -> str:
    """What every dispatched agent is told about a login it cannot get past, with the channels
 blocked now, so an agent that finds one working again can say so."""
    try:
        now = "; ".join(f"{r['channel']} (since {fmt(r['since'])})"
                        for r in open_records(state or default_state(), recheck=False))
    except OSError:
        now = ""
    return (i18n.t("prompts.blocked.system_note", blocked_py=blocked_py) + (f" Blocked now: {now}." if now else ""))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
