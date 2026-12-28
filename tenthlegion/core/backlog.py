#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Network backlog: everything the network kept from being done is collected here and finished in order
once the API answers again. Before it only chat messages whose turn ended on the CLI's connection-failure text were kept, and one outage showed what that missed: six heartbeat rounds whose claude calls all ended on `API Error` (HTTP 403 /
ENOTFOUND) were recorded `ok` and never run again; their Discord sends failed 12 times and nothing was resent; four
dispatched jobs stopped on the same error and waited for "continue"; a message handed to the spare1 lane was lost
when that lane's claude exited without a result.

1. One store, `state/net_backlog.json` (flock + atomic replace, survives restarts; the `chat_backlog.json` is
 migrated on first read). Each item: kind, source, first failure `at`, `count` of merged failures, `tries`, `progress`
 (what was already done), `found_by` (live / audit). Kinds (KINDS):
 chat his message whose turn failed or whose lane exited without a reply (core.chat: park);
 send a channel send that failed on a network error (guard_channels wraps every channel's send methods);
 scheduled a timed automatic run (the heartbeat) whose steps ended on a network error; any number of failed rounds
 is one item, and one full run after recovery settles it (core.heartbeat);
 dispatch a dispatched job that stopped on a network error (core.ops dispatch_watcher), continued in its own
 session once the network is back (dispatch.follow), never waiting for a "continue".
2. One reachability state (`net`), set by real calls (mark_down / mark_up) and by poll: a cheap HTTPS probe on the
 CLI's own proxy path (environment variables only, as Node reads them; never the macOS system proxy urllib would add)
 every PROBE_S, and a real one-turn `claude -p` ping (PING, wired by core.main) with backoff PING_S whenever the
 probe disagrees with a real call or says down. A replay that fails while the probe said up marks the probe
 untrusted for that outage: only the real ping can then end it.
3. Keeper (thread started by core.main): while anything waits or the net is down it polls; once up it settles
 items oldest first through the handler registered for their kind (core.ops: send, dispatch; core.heartbeat:
 scheduled); chat items are replayed by their chat worker (core.chat drain_backlog), one per turn. A handler answers
 done / running / wait or raises; MAX_TRIES failures that are not network errors make an item `stuck`, told once.
4. Two layers against a leak: items registered where the failure is seen, and an independent audit (backlog_audit.py)
 at each recovery and every AUDIT_S that reads the raw records (chat intake ledger and chat.jsonl, dispatch job
 records, heartbeat report, tenthlegion.log) and adds what the store lacks, logged as a reconciliation pickup.
5. A message handled once is settled for good (`net_backlog_settled.jsonl`, one line per id, append-only): no path takes
 it in again unless he hands it over anew. 12-14's 74e0f5c9e81a came back on 12-21 and 12-28, each time as its 7-day
 history entry was cut while its intake still stood open.
6. CLI: `./tenthlegionctl backlog list | done ID | replay ID | outages | history | audit [--dry] | status`.

Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import fcntl
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

if __package__ in (None, ""):                       # run as a script:./tenthlegionctl backlog...
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import core  # noqa: F401 (puts dispatch/ on sys.path for the audit)
    from core import i18n, owner, localtz
    from core.config import STATE_DIR, log, read_json, write_json
else:
    from . import i18n, localtz, owner
    from .config import STATE_DIR, log, read_json, write_json
import ai  # noqa: E402

FILE = Path(os.environ.get("TENTHLEGION_NET_BACKLOG") or STATE_DIR / "net_backlog.json")   # tests/run.py: never the live one
LEGACY = STATE_DIR / "chat_backlog.json"
KINDS = i18n.Words({k: "server.backlog.kind." + k for k in ("chat", "send", "scheduled", "dispatch")})


def kind_label(kind) -> str:
    """KINDS label in the interface language (core/i18n.py); a kind with no resource keeps its KINDS text."""
    text = i18n.t("server.backlog.kind." + kind)
    return KINDS.get(kind, kind) if text.startswith("server.") else text

PROBE_S = 20                    # seconds between cheap probes while something waits or the net is down
PING_S = (60, 120, 300)         # backoff of the real claude ping while down
MAX_TRIES = 3                   # non-network failures before an item is stuck and told
AUDIT_S = 600                   # independent audit cadence (also at every recovery)
INFLIGHT_S = 30 * 60
RUNNING_S = 2 * 3600            # a non-chat item running longer than this is tried again # an intake older than this, with no lane busy, is unanswered
KEEP_DONE_S = 7 * 86400         # history shown by `backlog history`; that a message is settled outlives it (settled)
SLACK_S = 30 * 60               # a message up to this long before the first failure may have been in the failed turn
LIVE = ("waiting", "running")   # what is being finished; stuck, old and held by an outside state are not
PROBE_URL = "https://api.anthropic.com/v1/models"
_LOCK = threading.RLock()
PROBE_STUCK_S = 180             # a check holding the probe longer than this is dead: freed by force (watchdog)
STALE_S = 120                   # net down and no check written for this long: the probe chain is dead, self-heal
TRANSIENT_S = (3, 10)           # in-turn retries (backoff, s) of a connection that dropped mid-response
NET_STALL_S = 60                # a chat turn silent this long once the outage is confirmed is cut and kept
NET_STALL_TOOL_S = 240          # the same while one of its tool calls still runs (a local tool may still finish)
_PROBE = {"gen": 0, "at": 0.0, "busy": False}       # the one running check (gen: a forced-free one cannot free a later)
_PROBE_MX = threading.Lock()
PING = None                     # real one-turn CLI call -> (ok, text); core.main wires cli_ping
HANDLERS = {}                   # kind -> fn(item) -> "done" | "running" | "wait"

# The CLI's own connection-failure texts (tenthlegion.log 2026-11 / 12): refused, DNS, reset, dropped, unreachable, TLS
# intercepted by a proxy, region block. Quota / auth / overload errors are not here.
NET = re.compile(r"ECONNREFUSED|ENOTFOUND|ECONNRESET|ETIMEDOUT|EHOSTUNREACH|ENETUNREACH|EAI_AGAIN|EPIPE|"
                 r"Connection (refused|dropped|lost|error|reset|timed out)|Can't reach the API|Unable to connect|"
                 r"fetch failed|socket hang up|network (is )?unreachable|certificate|request came from isn't allowed|"
                 r"response stopped arriving", re.I)
# A drop that usually clears in seconds: retried in the same turn before the turn is parked.
TRANSIENT = re.compile(r"Connection (lost|dropped|reset|error)|ECONNRESET|EPIPE|ETIMEDOUT|socket hang up|"
                       r"fetch failed|response stopped arriving", re.I)
NET_EXC = re.compile(r"nodename nor servname|Name or service not known|getaddrinfo|Temporary failure in name|"
                     r"timed out|Connection (refused|reset|aborted)|Network is unreachable|No route to host|"
                     r"Remote end closed|EOF occurred|Cannot connect to host|SSL", re.I)


def net_down(text) -> bool:
    """A claude result whose text is the CLI's connection-failure error."""
    t = (text or "").strip()
    return t.startswith("API Error") and bool(NET.search(t[:600]))


def transient(text) -> bool:
    """A connection error worth retrying in the same turn (a drop), not an outage or a region block (HTTP 403)."""
    t = (text or "").strip()
    return net_down(t) and bool(TRANSIENT.search(t[:600])) and "isn't allowed" not in t[:600]


def net_exc(e) -> bool:
    """An exception from a send / fetch that means the network, not the request, failed."""
    import socket
    import ssl
    import http.client
    if isinstance(e, (socket.gaierror, socket.timeout, ConnectionError, ssl.SSLError, http.client.RemoteDisconnected,
                      TimeoutError)):
        return True
    if isinstance(e, urllib.error.HTTPError):
        return False
    if isinstance(e, urllib.error.URLError):
        return True
    text = f"{type(e).__name__} {e}"
    return bool(NET_EXC.search(text)) and not re.search(r": [1-5]\d\d\b", str(e)[:200])     # an HTTP answer is no outage


# ---- store --------------------------------------------------------------------------------------------------------

@contextmanager
def _locked():
    with _LOCK:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(FILE.with_suffix(".lock"), "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                d = _read()
                yield d
                _write(d)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _read() -> dict:
    d = read_json(FILE, None)
    if not isinstance(d, dict):
        d = {}
    for k, v in (("items", []), ("done", []), ("outages", []), ("inflight", {}), ("net", {"up": True})):
        d.setdefault(k, v)
    if LEGACY.exists():                             # store: its waiting messages become chat items
        for e in read_json(LEGACY, []) or []:
            e = dict(e, kind="chat", source=e.get("source") or "chat", found_by="live")
            e.setdefault("key", _mid(e) or e.get("id"))
            if not any(i.get("key") == e["key"] for i in d["items"]):
                d["items"].append(_norm(e))
        _write(d)                                   # persisted before the old file goes, so nothing is lost
        try:
            LEGACY.rename(LEGACY.with_suffix(".json.migrated"))
        except OSError:
            pass
    return d


def _write(d):
    cut = time.time() - KEEP_DONE_S
    d["done"] = [x for x in d["done"] if x.get("done_at", 0) >= cut][-500:]
    d["outages"] = d["outages"][-50:]
    d["items"].sort(key=lambda e: e.get("at", 0))
    write_json(FILE, d, again=True)


_SETTLED = {}                   # {"file", "ino", "size", "ids"}: what was read of the ledger so far


def _ledger() -> Path:
    return FILE.with_name(FILE.stem + "_settled.jsonl")


def settled_ids() -> set:
    """Ids of the messages handled for good; only lines added since the last call are read (another process may append)."""
    with _LOCK:
        p = _ledger()
        try:
            st = p.stat()
        except OSError:
            st = None
        c = _SETTLED
        if c.get("file") != p or (st.st_ino if st else None) != c.get("ino") or (st and st.st_size < c["size"]):
            c.clear()
            c.update(file=p, ino=st.st_ino if st else None, size=0, ids=set())
        if st and st.st_size > c["size"]:
            with open(p, "rb") as fh:
                fh.seek(c["size"])
                new = fh.read()
            for line in new[:new.rfind(b"\n") + 1].splitlines():
                try:
                    r = json.loads(line)
                    (c["ids"].discard if r.get("open") else c["ids"].add)(r["mid"])
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
            c["size"] += new.rfind(b"\n") + 1
        return c["ids"]


def settled(mid) -> bool:
    return mid in settled_ids()


def _settle(mids, opened=False):
    """MIDS are handled for good (or, OPENED, handed over anew). Called under _locked. A disk that refuses the line must
 not cost him the turn: the id then stands for this process, and in the history for KEEP_DONE_S."""
    ids = settled_ids()
    new = [m for m in dict.fromkeys(mids) if m and (m in ids) == opened]
    if not new:
        return
    rows = "".join(json.dumps({"mid": m, "at": round(time.time(), 1), **({"open": 1} if opened else {})}) + "\n" for m in new)
    try:
        with open(_ledger(), "ab+") as fh:
            if fh.seek(0, os.SEEK_END):
                fh.seek(-1, os.SEEK_END)
                rows = rows if fh.read(1) == b"\n" else "\n" + rows     # a torn last line costs only itself
            fh.write(rows.encode())
    except OSError:
        log.exception("net backlog: settled ids not written: %s", ", ".join(new))
        (ids.difference_update if opened else ids.update)(new)


def reopen(mid):
    """He hands a message over anew (/reroute, a fresh intake): what was settled about it no longer holds."""
    with _locked():
        _settle([mid], opened=True)


def _norm(e) -> dict:
    now = time.time()
    e.setdefault("id", uuid.uuid4().hex[:10])
    e.setdefault("at", now)
    e.setdefault("last_at", e["at"])
    e.setdefault("count", 1)
    e.setdefault("tries", 0)
    e.setdefault("status", "waiting")
    e.setdefault("progress", [])
    e.setdefault("found_by", "live")
    e.pop("replaying", None)
    return e


def _mid(e):
    m = re.search(r'"message_id":\s*"([^"]+)"', e.get("prompt") or "")
    return e.get("mid") or (m.group(1) if m else None)


def load() -> dict:
    with _LOCK:
        return _read()


def add_item(kind, key, error="", source="", owner=None, at=None, progress=None, found_by="live", summary="",
             **payload) -> dict:
    """Keep one item (KIND, KEY): a second failure of the same thing is merged into it (count, last error, progress),
 never a second item. A message settled once is never taken again, by the audit or live; of the other kinds the audit
 leaves alone what was settled within KEEP_DONE_S. Returns the item ({} when not taken)."""
    now = time.time()
    with _locked() as d:
        if kind == "chat":
            if settled(key):
                log.info("net backlog: %s %s was handled before, not taken again (%s)", KINDS.get(kind, kind), key, source)
                return {}
            d["inflight"].pop(key, None)            # the item stands for it from here on
            if found_by == "live":
                payload.setdefault("kept", now)
        cur = next((i for i in d["items"] if i["kind"] == kind and i["key"] == key), None)
        if cur:
            cur.update(count=cur.get("count", 1) + 1, last_at=now, error=(error or cur.get("error") or "")[:300])
            cur["progress"] = _merge(cur.get("progress"), progress)
            cur.update({k: v for k, v in payload.items() if v is not None})
            if cur.get("status") == "running":
                cur["status"] = "waiting"
            return dict(cur)
        if found_by == "audit" and kind != "chat" and any(x["kind"] == kind and x["key"] == key for x in d["done"]):
            return {}
        it = _norm(dict(payload, kind=kind, key=key, owner=owner, source=source, at=at or now, found_by=found_by,
                        error=(error or "")[:300], progress=list(progress or []), summary=summary[:200]))
        d["items"].append(it)
        if kind == "chat" and owner:
            d["owner"] = owner
    log.info("net backlog: %s %s kept (%s)%s", KINDS.get(kind, kind), key, summary[:60] or source,
             i18n.t("server.backlog.audit_mark") if found_by == "audit" else "")
    return dict(it)


def _merge(old, new) -> list:
    out = list(old or [])
    for p in new or []:
        if p not in out:
            out.append(p)
    return out[-40:]


def items(kind=None, owner=None, status=None) -> list:
    with _LOCK:
        return [dict(i) for i in _read()["items"] if (kind is None or i["kind"] == kind)
                and (owner is None or i.get("owner") == owner) and (status is None or i.get("status") == status)]


def update(item_id, **fields) -> dict:
    with _locked() as d:
        it = next((i for i in d["items"] if i["id"] == item_id), None)
        if it:
            it.update(fields)
        return dict(it or {})


def resolve(item_id, how="") -> dict:
    """An item settled (replayed, resent, resumed, run): out of the queue into the 7-day history."""
    with _locked() as d:
        it = next((i for i in d["items"] if i["id"] == item_id or i["key"] == item_id), None)
        if not it:
            return {}
        d["items"].remove(it)
        if it["kind"] == "chat":
            _settle([it["key"], _mid(it)])
            for m in (it["key"], _mid(it)):
                d["inflight"].pop(m, None)
        d["done"].append({k: it.get(k) for k in ("id", "kind", "key", "at", "count", "summary", "source", "found_by",
                                                 "said", "mid")} | {"done_at": time.time(), "how": how[:200]})
    log.info("net backlog: %s %s settled (%s)", KINDS.get(it["kind"], it["kind"]), it["key"], how[:80])
    return it


def retry(item_id, error="", net=True) -> dict:
    """Back to waiting after a failed attempt; only a failure that is not the network counts toward MAX_TRIES."""
    with _locked() as d:
        it = next((i for i in d["items"] if i["id"] == item_id), None)
        if not it:
            return {}
        it["status"], it["error"] = "waiting", (error or it.get("error") or "")[:300]
        it["replays"] = it.get("replays", 0) + 1
        if not net:
            it["tries"] = it.get("tries", 0) + 1
            if it["tries"] >= MAX_TRIES:
                it["status"] = "stuck"
        return dict(it)


# ---- chat (core.chat) ---------------------------------------------------------------------------------------------

def waiting(owner=None) -> bool:
    return bool(chat_items(owner))


def chat_items(owner=None) -> list:
    return [i for i in items("chat") if i.get("status") in LIVE and (owner is None or i.get("owner") in (owner, None))]


def add(entries, error="", owner=None, progress=None, net=True):
    """Keep ENTRIES ({prompt, said, channel, chat_id, session_key, mid[, at]}) of worker OWNER in arrival order; a
 replay that failed again goes back to its place. Their intake is closed. True when OWNER had none waiting."""
    was_empty = not waiting(owner)
    for e in entries:
        e = dict(e)
        if e.pop("replaying", None) and e.get("id"):
            retry(e["id"], error, net=net)
            if progress:
                update(e["id"], progress=_merge(e.get("progress"), progress))
            continue
        key = _mid(e) or e.get("id") or hashlib.sha1(f"{e.get('said')}{e.get('at')}".encode()).hexdigest()[:12]
        add_item("chat", key, error=error, source=e.pop("source", "chat"), owner=owner, at=e.pop("at", None),
                 progress=progress, summary=e.get("said", ""), **{k: v for k, v in e.items() if k != "id"})
    answered([_mid(e) for e in entries], how="kept in net backlog", handled=False)
    return was_empty


def take(owner=None):
    """OWNER's oldest waiting chat message, marked running (resolve on its answer, add puts it back)."""
    with _locked() as d:
        # an item with no owner (found by the audit before any worker had registered) is adopted by the first taker
        first = next((i for i in d["items"] if i["kind"] == "chat" and i.get("owner") in (owner, None)
                      and i.get("status") == "waiting"), None)
        if first is None:
            return None
        first["status"] = "running"
        if first.get("owner") is None:
            first["owner"] = first["session_key"] = owner
        return dict(first, replaying=True)


def intake(entry, lane):
    """A message of his handed to a lane: open until that lane answers it (answered), the audit's raw record."""
    mid = _mid(entry)
    if not mid:
        return
    with _locked() as d:
        _settle([mid], opened=True)
        d["inflight"][mid] = dict(entry, lane=lane, opened=time.time())
        if len(d["inflight"]) > 300:
            for k in sorted(d["inflight"], key=lambda k: d["inflight"][k].get("opened", 0))[:-300]:
                d["inflight"].pop(k)


def answered(mids, how="answered", handled=True):
    """The intakes of MIDS are closed; HANDLED (not merely kept in the backlog) is for good."""
    mids = [m for m in mids or [] if m]
    if not mids:
        return
    with _locked() as d:
        for m in mids:
            d["inflight"].pop(m, None)
        if handled:
            _settle(mids)


def settle_history():
    """What the history says was settled is settled for good, and no intake stays open behind it (the store written before
 12-28 left ten open). An intake opened after that is him handing the message over anew."""
    d = load()
    past = {m: x.get("done_at", 0) for x in d["done"] if x.get("kind") == "chat" for m in (x.get("key"), _mid(x)) if m}
    new = [m for m, t in past.items() if not settled(m) and d["inflight"].get(m, {}).get("opened", 0) <= t]
    if new or any(settled(m) for m in d["inflight"]):
        with _locked() as d:
            _settle(new)
            for m in [m for m in d["inflight"] if settled(m)]:
                d["inflight"].pop(m)


def outage_of(e, outages=None):
    """The outage that kept message E from being answered, None when none did. A live item knows when it was kept; of one
 the audit found only its time is known, within SLACK_S before the outage."""
    at = e.get("at") or 0
    last = max(e.get("kept") or 0, at) if e.get("kept") else at + SLACK_S
    outages = load()["outages"] if outages is None else outages
    return next((o for o in reversed(outages) if o["down"] <= last and (o.get("up") or time.time()) >= at), None)


def replay_prompt(e, tz=None) -> str:
    tz = tz or localtz.STORE_NAME
    from datetime import datetime
    from zoneinfo import ZoneInfo
    d = datetime.fromtimestamp(e["at"], ZoneInfo(tz))
    at = d.strftime("%m-%d %H:%M ") + localtz.ABBR.get(tz, d.tzname() or tz)   # his local zone
    done = e.get("progress") or []
    did = ("\nBefore the connection dropped, the interrupted turn had already done these steps (do NOT repeat any "
           "action among them; verify their effect if needed and continue from there):\n- " + "\n- ".join(done)
           ) if done else ""
    why, now, cause = (("while the API was unreachable, so it got no answer then", "The network is back: handle", "outage")
                       if outage_of(e) else ("and its turn ended without an answer (a restart or a crash)", "Handle", "delay"))
    return (f"[Runtime: network backlog replay. This message arrived at {at} {why}. "
            f"{now} it now as if it just came, answer "
            f"it on its own (other waiting messages follow one by one), and check first whether anything it asks about "
            f"has a time that is close or already passed. Do not mention the {cause} beyond one short clause.{did}]\n\n"
            + e["prompt"])


def steps_of(res) -> list:
    """What a turn did before it failed, one line per tool call (its kind and target), for replay_prompt."""
    out = []
    for t in (res or {}).get("tools") or []:
        a = t.get("input") or {}
        arg = (a.get("command") or a.get("file_path") or a.get("url") or a.get("path") or a.get("description")
               or a.get("prompt") or a.get("query") or json.dumps(a, ensure_ascii=False))
        out.append(f"{t.get('name')}: {' '.join(str(arg).split())[:160]}")
    return out


def _clock(ts, tz):
    """HH:MM with his zone's label (K-time-1), e.g.; a time of another day carries its date."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    d = datetime.fromtimestamp(ts, ZoneInfo(tz))
    today = d.date() == datetime.fromtimestamp(time.time(), d.tzinfo).date()
    return d.strftime("%H:%M " if today else "%m-%d %H:%M ") + localtz.ABBR.get(tz, d.tzname() or tz)


def down_notice(n, tz=None) -> str:
    since = state().get("since") if not is_up() else None
    at = i18n.t("server.backlog.since", at=_clock(since, tz)) if since and tz else ""
    return i18n.t("server.backlog.down", since=at, n=n)


def back_notice(n, tz=None, owner=None) -> str:
    """The first line after an outage: how long it was down,
 in his zone, and which messages are being answered now (time + first words). The outage named is the one that held
 these messages; when none did (a restart cut their turn) the line speaks of no network."""
    rest = [f"{kind_label(k)} {c}" for k, c in counts().items() if k != "chat" and c]
    mine, outs = chat_items(owner), load()["outages"]
    held = [o for o in (outage_of(e, outs) for e in mine) if o]
    span, o = "", max(held, key=lambda o: o["down"]) if held else None
    if o and o.get("up") and tz:
        span = i18n.t("server.backlog.span", mins=max(1, round((o['up'] - o['down']) / 60)), down=_clock(o['down'], tz),
                      up=_clock(o['up'], tz))
    msgs = ""
    if tz:
        lines = [i18n.t("server.backlog.msg_item", at=_clock(e['at'], tz), said=' '.join((e.get('said') or '').split())[:24])
                 for e in mine if e.get("at")]
        msgs = i18n.t("server.backlog.msgs_lead") + i18n.t("server.backlog.msgs_sep").join(lines) if lines else ""
    return (i18n.t("server.backlog.back" if held or not mine else "server.backlog.back_late", span=span, n=n, msgs=msgs)
            + (i18n.t("server.backlog.back_rest", rest=i18n.t("server.backlog.list_sep").join(rest)) if rest else ""))


def counts() -> dict:
    """How many of each kind are being finished (LIVE)."""
    out = {k: 0 for k in KINDS}
    for i in (i for i in items() if i.get("status") in LIVE):
        out[i["kind"]] = out.get(i["kind"], 0) + 1
    return out


# ---- reachability -------------------------------------------------------------------------------------------------

def state() -> dict:
    return dict(load()["net"])


def is_up() -> bool:
    return bool(state().get("up", True))


def mark_down(error="", via="call"):
    """A real call failed on the network. A failure soon after the cheap probe said up makes the probe untrusted for
 this outage: from then on only the real claude ping (PING) can end it."""
    # One channel's send failing while this Mac is online stops nothing else; a failed AI call still marks the outage,
    # since the AI's own route (proxy) can be down while the open web answers, and only the real ping may end that.
    if via.endswith("-send") and ai.faults.online():
        log.warning("network reachable, isolated failure via %s: %s", via, ai.store.redact(error)[:120])
        return
    now = time.time()
    with _locked() as d:
        n = d["net"]
        if n.get("up", True):
            d["outages"].append({"down": now, "up": None, "error": (error or "")[:200], "via": via})
            n.update(up=False, since=now, cheap_ok=True, ping_n=0, next_ping=now + PING_S[0])
            log.warning("net backlog: network down (%s: %s)", via, (error or "")[:120])
        if via != "probe" and n.get("last_up_via") == "probe" and now - n.get("since_up", 0) < 300 and n.get("cheap_ok", True):
            n["cheap_ok"] = False
            log.warning("net backlog: the probe said up but a real call still failed; the real ping decides from now")
        n.update(error=(error or "")[:200], checked=now, via=via)


def mark_up(via="call"):
    now = time.time()
    with _locked() as d:
        n = d["net"]
        if not n.get("up", True):
            if d["outages"] and d["outages"][-1].get("up") is None:
                d["outages"][-1]["up"] = now
            log.info("net backlog: network back (%s) after %.0f min", via, (now - n.get("since", now)) / 60)
            # the outage is over, and with it the distrust: kept, a waiting item had a claude started every 30 s, 725 times
            n.update(up=True, since_up=now, last_up_via=via, just_up=True, cheap_ok=True)
        elif via == "call":
            n["last_up_via"] = "call"               # a real call went through: the probe's last word is moot
        n.update(checked=now, via=via)


def confirmed_down() -> bool:
    """The outage is confirmed: the net is down and a real claude ping failed since it began, not just one failed send
 or the cheap probe."""
    st = state()
    return not st.get("up", True) and st.get("ping_down_at", 0) >= st.get("since", time.time())


def stalled_turn(started, last_out, tool_open=False, retrying=False, now=None) -> bool:
    """A chat turn held by the CLI's own API retries once the outage is confirmed (the real ping had already failed,
 yet the turn ended on ENOTFOUND only 26 min after the outage began): silent for
 NET_STALL_S (NET_STALL_TOOL_S while a tool call of it still runs and the CLI is not retrying the API). Never while
 the network is up, so a long turn on a working network is never cut."""
    now = now or time.time()
    if not started or not confirmed_down():
        return False
    limit = NET_STALL_TOOL_S if tool_open and not retrying else NET_STALL_S
    return now - started >= limit and now - (last_out or started) >= limit


def _env_proxy():
    """The proxy the claude CLI (Node) uses: environment variables only."""
    return {k: v for k, v in urllib.request.getproxies_environment().items() if k in ("http", "https", "no")}


def online(url=None, timeout=8) -> bool:
    """The API host answers over HTTPS on the CLI's path (any status but a region block)."""
    url = url or ai.probe_url(PROBE_URL)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(_env_proxy()))
        opener.open(urllib.request.Request(url, method="GET"), timeout=timeout)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 403:
            try:
                return "not allowed" not in e.read(2000).decode("utf-8", "replace")
            except Exception:
                return False
        return True
    except Exception:
        return False


def cli_ping(claude_bin, env=None, timeout=90):
    """One real one-turn claude call, the very path every turn uses -> (ok, text)."""
    import submodel
    cmd = [claude_bin, "-p", "Reply with the single word OK.", "--effort", "medium", "--output-format", "json", "--max-turns", "1",
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence", *submodel.flags(sys.executable)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**(os.environ if env is None else env), **submodel.env(env)}, stdin=subprocess.DEVNULL,
                           cwd=str(STATE_DIR))
    except Exception as e:
        return False, f"ping failed to run: {e}"
    text = ""
    for line in reversed((r.stdout or "").strip().splitlines()):
        if line.strip().startswith("{"):
            try:
                text = json.loads(line).get("result") or ""
                break
            except ValueError:
                continue
    text = text or (r.stderr or r.stdout or "")[-300:]
    return (not net_down(text) and "API Error" not in text[:20] and r.returncode == 0), text


def _check(ping_now=False):
    """One reachability check: the cheap probe on the CLI path, then the real ping when the probe cannot be trusted
 (it said up while real calls failed) or says down and the ping is due; PING_NOW skips the ping's backoff."""
    st, now = state(), time.time()
    cheap = online()
    if cheap and (st.get("cheap_ok", True) or PING is None):
        if not st.get("up", True):
            mark_up("probe")
        log.info("net backlog: probe -> up")
        return
    if not cheap:
        log.info("net backlog: probe -> down")
    if PING is None or (now < st.get("next_ping", 0) and not ping_now):
        if not cheap:
            with _locked() as d:
                d["net"]["checked"] = now
        return
    ok, text = PING()
    refused = not net_down(text) and ai.faults.kind(text) in {"plan", "balance", "rate", "key", "model"}
    if not ok and (refused or ai.faults.discovery(text)):
        log.warning("AI probe failed independently of network: %s", ai.store.redact(text)[:120])
        mark_up("independent")
        return
    log.info("net backlog: real claude ping -> %s %s", "up" if ok else "down", "" if ok else text[:100])
    if ok:
        mark_up("ping")
        with _locked() as d:                          # the open web may still answer nothing while the AI's own route is up
            d["net"].update(ping_n=0, next_ping=now + PING_S[-1])
        return
    with _locked() as d:
        n = d["net"]
        k = n.get("ping_n", 0) + 1
        n.update(ping_n=k, next_ping=now + PING_S[min(k, len(PING_S) - 1)], checked=now, error=text[:200],
                 ping_down_at=now)
        if n.get("up", True):
            n.update(up=False, since=now)
            d["outages"].append({"down": now, "up": None, "error": text[:200], "via": "ping"})


def _claim(now):
    """Take the probe for one check -> its generation, or None while a live check holds it. A check holding it past
 PROBE_STUCK_S is dead (a disk-full write leaked the old lock and no probe ran for 40 min): it is
 freed by force, logged, and its late end can no longer free a newer check."""
    with _PROBE_MX:
        if _PROBE["busy"]:
            if now - _PROBE["at"] < PROBE_STUCK_S:
                return None
            log.error("net backlog: probe held %.0f s, freed by force (watchdog)", now - _PROBE["at"])
        _PROBE.update(gen=_PROBE["gen"] + 1, at=now, busy=True)
        return _PROBE["gen"]


def _free(gen):
    with _PROBE_MX:
        if _PROBE["gen"] == gen:
            _PROBE["busy"] = False


def probing() -> bool:
    with _PROBE_MX:
        return _PROBE["busy"]


def poll(force=False, ping_now=False) -> bool:
    """Reachability now: a check runs in the background when due (shared by the Keeper and every chat worker). The
 probe is freed whatever fails on the way (a full disk, a thread that cannot start); PING_NOW runs the real ping at
 once, past its backoff."""
    st, now = state(), time.time()
    if not (force or ping_now or now - st.get("checked", 0) >= PROBE_S):
        return st.get("up", True)
    gen = _claim(now)
    if gen is None:
        return st.get("up", True)
    started = False
    try:
        try:
            with _locked() as d:
                d["net"]["checked"] = now
        except Exception:
            log.exception("net backlog: could not record the check time, probing anyway")

        def run():
            try:
                _check(ping_now)
            except Exception:
                log.exception("net backlog check failed")
            finally:
                _free(gen)
        threading.Thread(target=run, name="backlog-probe", daemon=True).start()
        started = True
    finally:
        if not started:
            _free(gen)
    return st.get("up", True)


def retry_now(why="") -> bool:
    """A new message of his while the net is down is a real retry (twelve messages only queued
 behind a dead probe): one real claude ping at once, past the backoff; the backlog replays once it answers."""
    if is_up():
        return True
    log.info("net backlog: real retry now (%s)", why or "asked")
    return poll(force=True, ping_now=True)


# ---- channel guard (send) -----------------------------------------------------------------------------------------

GUARDED = ("send", "send_rich", "send_report", "send_route")


def guard_channels(channels):
    """Wrap each channel's send methods: a send that fails on the network is kept as a `send` item and resent once
 the network is back (core.ops resend); any other error still raises. The originals stay as ch._raw[method]."""
    for ch in channels:
        if getattr(ch, "_raw", None) or ch.name in ("web", "voice"):     # local transports: never a network error
            continue
        ch._raw = {m: getattr(ch, m) for m in GUARDED}
        for m in GUARDED:
            setattr(ch, m, functools.partial(_guarded, ch, m))
    return channels


def _guarded(ch, method, chat_id, *args, **kw):
    try:
        return ch._raw[method](chat_id, *args, **kw)
    except Exception as e:
        if not net_exc(e):
            raise
        text, source = _send_text(method, args, kw)
        key = hashlib.sha1(f"{ch.name}|{chat_id}|{text}".encode("utf-8")).hexdigest()[:16]
        add_item("send", key, error=repr(e), source=f"{ch.name}.{method}", channel=ch.name, chat_id=str(chat_id),
                 method=method, text=text, rich_source=source, summary=text.strip().splitlines()[0] if text.strip() else "")
        mark_down(repr(e), via=f"{ch.name}-send")
        return None


def _send_text(method, args, kw):
    """(plain text, markdown source with media) of one send call."""
    if method == "send_rich":
        reply = args[0] if args else kw.get("reply")
        return reply.plain(refs=True), getattr(reply, "source", "") or ""
    text = args[0] if args else kw.get("text", "")
    reply = kw.get("reply") or (args[2] if method == "send_report" and len(args) > 2 else None)
    return text, (getattr(reply, "source", "") or "") if reply is not None else ""


# ---- keeper -------------------------------------------------------------------------------------------------------

def register(kind, fn):
    HANDLERS[kind] = fn


class Keeper(threading.Thread):
    """Drives reachability while anything waits, settles items oldest first once up, audits, tells stuck items once.
 NOTIFY(text) sends one line to the user; BUSY says a chat lane is mid-turn (the audit then leaves intakes alone)."""

    def __init__(self, notify=None, busy=None, audit=None, tick_s=5):
        super().__init__(name="net-backlog", daemon=True)
        self.notify, self.busy, self.tick_s = notify, busy or (lambda: False), tick_s
        self.audit = audit
        self.last_audit = self.last_heal = 0.0
        self.stale_told = False

    def run(self):
        for it in items(status="running"):        # a replay / run cut by a restart goes back to waiting
            update(it["id"], status="waiting")
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("net backlog tick failed")
            time.sleep(self.tick_s)

    def tick(self, now=None):
        now = now or time.time()
        st = state()
        waiting_now = any(i.get("status") in LIVE for i in items())
        if waiting_now or not st.get("up", True):
            poll()
            st = state()
        if not st.get("up", True):
            self.heal(now, st)
            return
        self.stale_told = False
        if st.get("just_up") or now - self.last_audit >= AUDIT_S:
            self.run_audit(now)
            if st.get("just_up"):
                with _locked() as d:
                    d["net"]["just_up"] = False
                self.tell_back()
        for it in items(status="running"):        # a run whose end never came back (crash, lost thread)
            if it["kind"] != "chat" and now - it.get("started", now) > RUNNING_S:
                update(it["id"], status="waiting")
        for it in items(status="waiting"):
            if it["kind"] == "chat" or it["kind"] not in HANDLERS:
                continue
            if it.get("next_attempt", 0) <= now:
                self.settle(it)
            if not is_up():
                break
        self.tell_stuck()
        self.tell_old()

    def heal(self, now, st):
        """Liveness of the probe chain: down with no check written for STALE_S means it died (a leaked probe lock). Logged,
 told once per such stall, and restarted with a real ping at once; at most once per STALE_S."""
        age = now - st.get("checked", 0)
        if age < STALE_S:
            self.stale_told = False
            return
        if now - self.last_heal < STALE_S:
            return
        self.last_heal = now
        log.error("net backlog: network down and no check for %.0f s: probe chain stalled, restarting it", age)
        poll(force=True, ping_now=True)
        if self.notify and not self.stale_told:
            self.stale_told = True
            try:
                self.notify(i18n.t("server.backlog.stalled", mins=f"{age / 60:.0f}"))
            except Exception:
                log.exception("net backlog: stall notice failed")

    def settle(self, it):
        update(it["id"], status="running", started=time.time())
        try:
            r = HANDLERS[it["kind"]](it)
        except Exception as e:
            net = net_exc(e)
            log.warning("net backlog: %s %s failed: %r", it["kind"], it["key"], e)
            retry(it["id"], repr(e), net=net)
            if net:
                mark_down(repr(e), via=it["kind"])
                if is_up():
                    update(it["id"], next_attempt=time.time() + PING_S[min(it.get("replays", 0), len(PING_S) - 1)])
            return
        if r == "done" or (isinstance(r, tuple) and r[0] == "done"):
            resolve(it["id"], r[1] if isinstance(r, tuple) else "done")
        elif r == "wait":
            update(it["id"], status="waiting")

    def run_audit(self, now):
        self.last_audit = now
        if not self.audit:
            return
        try:
            added = self.audit(busy=self.busy())
            if added:
                log.warning(i18n.t("server.backlog.audit_log"), len(added))
        except Exception:
            log.exception("net backlog audit failed")

    def tell_back(self):
        c = counts()
        if not self.notify or c.get("chat") or not any(c.values()):
            return                                  # chat items: the chat worker's own back_notice tells
        self.notify(i18n.t("server.backlog.back_kinds", kinds=i18n.t("server.backlog.list_sep").join(
            f"{kind_label(k)} {n}" for k, n in c.items() if n)))

    def tell_stuck(self):
        stuck = [i for i in items(status="stuck") if not i.get("told")]
        if not stuck or not self.notify:
            return
        lines = [i18n.t("server.backlog.stuck_line", kind=kind_label(i['kind']), summary=i.get('summary') or i['key'],
                        tries=i.get('tries'), error=(i.get('error') or '')[:80]) for i in stuck]
        self.notify(i18n.t("server.backlog.stuck") + "\n".join(lines))
        for i in stuck:
            update(i["id"], told=time.time())

    def tell_old(self):
        """A message found unanswered long after it was sent is his to call: told once, never replayed as if just sent."""
        old = [i for i in items("chat", status="old") if not i.get("told")]
        if not old or not self.notify:
            return
        tz = localtz.name()
        self.notify(i18n.t("server.backlog.old", n=len(old), msgs=i18n.t("server.backlog.msgs_sep").join(
            i18n.t("server.backlog.msg_item", at=_clock(i["at"], tz), said=" ".join((i.get("said") or "").split())[:24]) for i in old)))
        for i in old:
            update(i["id"], told=time.time())


# ---- CLI ----------------------------------------------------------------------------------------------------------

def _fmt(ts):
    from datetime import datetime
    try:
        from core import localtz
        tz = localtz.zone()
    except Exception:
        tz = None
    return datetime.fromtimestamp(ts, tz).strftime("%m-%d %H:%M") if ts else "-"


def main(argv):
    cmd = argv[0] if argv else "list"
    d = load()
    if cmd in ("list", "status"):
        n = d["net"]
        print(f"network: {'up' if n.get('up', True) else 'DOWN since ' + _fmt(n.get('since'))}"
              f" (last check {_fmt(n.get('checked'))} via {n.get('via', '-')}"
              f"{', probe untrusted' if not n.get('cheap_ok', True) else ''})")
        if cmd == "status":
            return 0
        if not d["items"]:
            print("net backlog: empty")
        for i in d["items"]:
            print(f"{i['id']}  {i['kind']:<9} {i.get('status'):<8} first {_fmt(i.get('at'))}  x{i.get('count', 1)}"
                  f"  tries {i.get('tries', 0)}  {i.get('found_by')}  {(i.get('summary') or i['key'])[:70]}")
            for p in i.get("progress") or []:
                print(f"            done before: {p[:110]}")
        open_in = [m for m, e in d["inflight"].items() if time.time() - e.get("opened", 0) > INFLIGHT_S]
        if open_in:
            print(f"intakes open over {INFLIGHT_S // 60} min: {', '.join(open_in)}")
        return 0
    if cmd == "outages":
        for o in d["outages"]:
            print(f"{_fmt(o['down'])} -> {_fmt(o.get('up')) if o.get('up') else 'still down'}  {o.get('via')}  {o.get('error', '')[:90]}")
        return 0
    if cmd == "done" and len(argv) > 1:
        return 0 if resolve(argv[1], "settled by hand (CLI)") else 1
    if cmd == "replay" and len(argv) > 1:           # an old message he wants answered after all, or a stuck one again
        return 0 if update(argv[1], status="waiting", tries=0) else 1
    if cmd == "history":
        for x in d["done"][-30:]:
            print(f"{_fmt(x.get('done_at'))}  {x['kind']:<9} {(x.get('summary') or x['key'])[:60]}  -> {x.get('how', '')[:60]}")
        return 0
    print("usage: backlog.py list | status | outages | history | done ID | replay ID | audit [--dry]")
    return 2


if __name__ == "__main__":
    if sys.argv[1:2] == ["audit"]:
        from core import backlog_audit
        sys.exit(backlog_audit.cli(sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))
