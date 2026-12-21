# SPDX-License-Identifier: MIT
"""Timeline auto-record, part two: matters he only talks through in the chat, never dispatched.

the user ("we did this all morning, and there is no row at all"): 09:56-11:21 he worked through
one matter with Tenth Legion in one conversation, no dispatch, and the auto-record (timeline_auto, which reads dispatch
jobs) wrote nothing. This module gives such matters their row, under the same rule:

 source his own messages of the day in every web conversation log (state/web/conv/*.jsonl), read incrementally;
 only times and labels are kept in state, never his words
 taken a message timeline_auto already placed on a dispatched matter (chat_times) is that matter's, left alone
 label messages SETTLE_S old are labelled in batches by one small model call (haiku, no tools): the matter each one
 deals with, an existing matter name copied exactly (today's rows, dispatched matters, earlier chat matters),
 a reply-pace follow-on taking its predecessor's, "-" for small talk; a failed call is tried again next round
 matter a label naming a dispatched matter of the day adds its minutes to that thread (its row grows); any other
 label is a chat thread (kind "chat") with MIN_MSGS messages or more before it gets a row; a chat thread whose
 matter a dispatch takes later is merged into it (its own row taken back)
 row "<matter> (discussed in chat; auto)", segments = clusters of his messages (a gap of BREAK or more breaks, so does
 a detour of DETOUR on other matters inside a gap), ◐ while he is still in one, ● after; a hand row of the same stem is joined, one of the same matter nearby covers it,
 and a row he edited or deleted is left alone (tl_service.track, as for dispatched matters)

Cost: a call carries at most BATCH messages (≤ 160 characters each, the reply before each ≤ 100) plus the day's
matter names, ~2-3K tokens; batches form only after a pause of SETTLE_S, so a day of ~150 messages is ~40-80 calls.
"""
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timedelta

from . import i18n, localtz
from .config import log

SETTLE_S = 180          # a message is labelled once this old: a dispatch it starts has been matched by then
BATCH = 40
CONTEXT = 4             # earlier messages of the same conversation shown with each batch, labelled
PACE = timedelta(minutes=2)      # reply pace: a message this soon after another of the same conversation
DETOUR = timedelta(minutes=3)   # his messages on other matters spanning this long inside a gap: he did something else
MIN_MSGS = 2            # a chat matter with fewer messages of his in the day is no row (one passing question)
TEXT_MAX, REPLY_MAX = 160, 100
LABEL_TIMEOUT_S = 90
LINE = re.compile(r"^\s*\[?(\d+)\]?\s*[\t:\uff1a.\u3001)\]]\s*(.+?)\s*$")
NONE = "-"

_cache = {}             # path -> {"ino", "pos", "day", "msgs": [...]}: his messages of the day, text in memory only


def _stamp(iso):
    return datetime.fromisoformat(iso).replace(tzinfo=localtz.STORE).astimezone(localtz.zone())


def scan(directory, now):
    """His messages of NOW's day in every conversation log: [{room, key, at, text, reply}] in time order (reply = Tenth Legion's
 last reply before it). Each log is read from where the last round stopped."""
    day = now.strftime("%Y-%m-%d")
    out = []
    try:
        paths = sorted(directory.glob("*.jsonl"))
    except OSError:
        return out
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_mtime < start.timestamp() - 60:
            _cache.pop(path, None)
            continue
        c = _cache.get(path)
        if not c or c["ino"] != st.st_ino or c["day"] != day or st.st_size < c["pos"]:
            c = _cache[path] = {"ino": st.st_ino, "pos": 0, "day": day, "msgs": [], "reply": ""}
        if st.st_size > c["pos"]:
            try:
                with path.open("rb") as f:
                    f.seek(c["pos"])
                    chunk = f.read()
            except OSError:
                chunk = b""
            end = chunk.rfind(b"\n") + 1
            c["pos"] += end
            for raw in chunk[:end].splitlines():
                if day.encode() not in raw:
                    continue
                try:
                    item = json.loads(raw)
                    at = _stamp(item["ts"])
                except (KeyError, TypeError, ValueError):
                    continue
                text = item.get("text")
                if at.strftime("%Y-%m-%d") != day or not isinstance(text, str):
                    continue
                if item.get("role") == "user" and text.strip():
                    c["msgs"].append({"room": path.stem, "key": f"{path.stem}|{item['ts']}", "at": at,
                                      "text": " ".join(text.split())[:TEXT_MAX], "reply": c["reply"]})
                elif item.get("role") == "tenthlegion" and item.get("trace"):
                    c["reply"] = " ".join(text.split())[:REPLY_MAX]
        out.extend(m for m in c["msgs"] if m["at"] <= now)
    return sorted(out, key=lambda m: m["at"])


def prompt(batch, context, known):
    """The labelling prompt: per conversation (a follow-on belongs to its own conversation, never to one beside it), its
 CONTEXT lines (already placed, with their matter) then its numbered messages of BATCH."""
    lines, rooms = [], list(dict.fromkeys(m["room"] for m in batch))
    for i, room in enumerate(rooms, 1):
        lines.append(i18n.t("prompts.timeline_auto.chat_room", n=i))
        lines += [i18n.t("prompts.timeline_auto.chat_context", hm=m["at"].strftime("%H:%M"), matter=lab, text=m["text"])
                  for m, lab in context if m["room"] == room]
        for n, m in enumerate(batch, 1):
            if m["room"] != room:
                continue
            if m["reply"]:
                lines.append(i18n.t("prompts.timeline_auto.chat_reply", text=m["reply"]))
            lines.append(f"[{n}] {m['at'].strftime('%H:%M')} {m['text']}")
    listed = "\n".join(f"- {k}" for k in known) or i18n.t("prompts.timeline_auto.none")
    return i18n.t("prompts.timeline_auto.chat_prompt", known=listed) + "\n".join(lines)


def parse(answer, batch, known):
    """{key: matter or NONE} for every numbered line of ANSWER; a name equal to a KNOWN one (spaces aside) is taken as it."""
    from .timeline_auto import _key, clean_title
    out = {}
    for line in (answer or "").splitlines():
        m = LINE.match(line)
        if not m or not 1 <= int(m.group(1)) <= len(batch):
            continue
        name = clean_title(m.group(2), 40)
        if not name or set(name) <= set("-—_ "):
            name = NONE
        else:
            name = next((k for k in known if _key(k) == _key(name)), name)
        out[batch[int(m.group(1)) - 1]["key"]] = name
    return out


def model_label(text, claude_bin):
    """One small claude -p call (haiku, no tools, no CLAUDE.md); '' on any failure."""
    from .claude import claude_env
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    cmd = [claude_bin, "-p", text, "--effort", "medium", "--model", "haiku", "--tools", "", "--strict-mcp-config",
           "--no-session-persistence", "--disable-slash-commands", "--output-format", "json"]
    try:
        r = subprocess.run(cmd, cwd=tempfile.gettempdir(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=LABEL_TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        log.info("timeline chat label cost=%s", data.get("total_cost_usd"))
        return "" if data.get("is_error") else (data.get("result") or "")
    except Exception as err:
        log.warning("timeline chat: label call failed (%s)", type(err).__name__)
        return ""


def label_round(msgs, labels, taken, known, labeler, now, name_of=lambda tid: NONE):
    """Label the oldest settled messages nobody has placed yet (one call); returns how many got a label."""
    owned = lambda m: m["at"] in taken
    todo = [m for m in msgs if m["key"] not in labels and not owned(m)
            and (now - m["at"]).total_seconds() >= SETTLE_S][:BATCH]
    if not todo or labeler is None:
        return 0
    context = []
    for room in dict.fromkeys(m["room"] for m in todo):
        first = next(m["at"] for m in todo if m["room"] == room)
        before = [m for m in msgs if m["room"] == room and m["at"] < first][-CONTEXT:]
        context += [(m, labels.get(m["key"]) or name_of(taken[m["at"]]) if m["at"] in taken else labels.get(m["key"], NONE))
                    for m in before]
    got = parse(labeler(prompt(todo, context, known)), todo, known)
    labels.update(got)
    return len(got)


def thread_id(day, matter):
    from .timeline_auto import _key
    return f"chat-{day}-" + hashlib.sha1(_key(matter).encode()).hexdigest()[:8]


def update(state, threads, msgs, taken, known, labeler, now, name_of):
    """One round: label what is new, then put every labelled message on its matter. Returns {dispatch thread id: set of
 minutes} to add to that thread's observed chat minutes. NAME_OF(thread) is a thread's matter name."""
    from .timeline_auto import _key
    day = now.strftime("%Y-%m-%d")
    box = state.setdefault("chat", {})
    if box.get("day") != day:
        box.clear()
        box["day"] = day
    labels = box.setdefault("labels", {})
    label_round(msgs, labels, taken, known, labeler, now, lambda tid: name_of(threads[tid]) if tid in threads else NONE)
    dispatched = {}
    for t in sorted(threads.values(), key=lambda x: x["id"]):
        if t.get("kind") != "chat" and t["day"] == day and t["state"] not in ("removed", "merged") and name_of(t):
            dispatched.setdefault(_key(name_of(t)), t["id"])
    extra, per = {}, {}
    names = [t["matter"] for t in sorted(threads.values(), key=lambda x: min(x.get("times") or ["~"]))
             if t.get("kind") == "chat" and t["day"] == day] + [name_of(t) for t in threads.values()
                                                                if t["id"] in dispatched.values()] + list(known)
    for m in msgs:
        name = opening(m, msgs, labels, taken)
        if not name or name == NONE or m["at"] in taken:
            continue
        name = canonical(name, names)
        minute = m["at"].replace(second=0, microsecond=0)
        if _key(name) in dispatched:
            extra.setdefault(dispatched[_key(name)], set()).add(minute)
        else:
            per.setdefault(name, []).append(m["at"])
    for t in threads.values():
        if t.get("kind") == "chat" and t["day"] == day and t["state"] == "active" and _key(t["matter"]) in dispatched:
            t["state"], t["into"] = "merged", dispatched[_key(t["matter"])]
    elsewhere = sorted(m["at"] for m in msgs if m["at"] in taken or labels.get(m["key"], NONE) != NONE)
    for name, times in per.items():
        tid = thread_id(day, name)
        t = threads.get(tid)
        if t is None:
            if len(times) < MIN_MSGS:
                continue
            t = threads[tid] = {"id": tid, "kind": "chat", "project": "", "day": day, "sessions": [], "jobs": [],
                                "title": name, "matter": name, "details": [i18n.t("server.timeline_auto.chat_detail")],
                                "written": None, "state": "active"}
        t["times"] = sorted({a.replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M") for a in times})
        t["cuts"] = [b.replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M") for a, b in zip(times, times[1:])
                     if detour([x for x in elsewhere if a < x < b and x not in times])]
    return extra


def opening(m, msgs, labels, taken):
    """M's matter; a message judged small talk that opens a stretch (the next one of the same conversation follows at
 reply pace, PACE, and has a matter) is that matter's first message ("how do we ask about that?" began it)."""
    name = labels.get(m["key"])
    if name != NONE:
        return name
    nxt = next((x for x in msgs if x["room"] == m["room"] and x["at"] > m["at"]), None)
    if nxt is None or nxt["at"] in taken or (nxt["at"] - m["at"]) > PACE:
        return name
    follow = labels.get(nxt["key"])
    return follow if follow and follow != NONE else name


def _head(name):
    from .timeline_auto import _key
    return re.split("[:\uff1a]", _key(name), maxsplit=1)[0]


def canonical(name, names):
    """One matter, one name: NAME
 becomes the first of NAMES with the same key or head, or whose key starts the other's (4+ characters); else it is
 added to NAMES as it stands."""
    from .timeline_auto import _key
    k, h = _key(name), _head(name)
    for n in names:
        kn = _key(n)
        if kn == k or _head(n) == h or min(len(kn), len(k)) >= 4 and (kn.startswith(k) or k.startswith(kn)):
            return n
    names.append(name)
    return name


def detour(between):
    """ "or doing something else in between": his messages on other matters inside a gap spanning DETOUR or more break the stretch."""
    return bool(between) and between[-1] - between[0] >= DETOUR


def desired(thread, now):
    """(segs, status, tail) of a chat matter's row: clusters of his messages (a gap of BREAK or more breaks), each from
 its first through its last message's minute (one minute for a single message), a detour on other matters
 breaking it too (cuts); ◐ while he is still in the last."""
    from .timeline_auto import BREAK
    times = sorted(datetime.fromisoformat(x).replace(tzinfo=localtz.zone()) for x in thread.get("times") or ())
    if len(times) < MIN_MSGS:
        return None
    cuts = {datetime.fromisoformat(x).replace(tzinfo=localtz.zone()) for x in thread.get("cuts") or ()}
    spans = [[times[0], times[0]]]
    for t in times[1:]:
        if t - spans[-1][1] >= BREAK or t in cuts:
            spans.append([t, t])
        else:
            spans[-1][1] = t
    segs = [[a.strftime("%H:%M"), (b if a < b else b + timedelta(minutes=1)).strftime("%H:%M")] for a, b in spans]
    if now - spans[-1][1] < BREAK:
        segs[-1][1] = None
        return segs, "running", ""
    return segs, "done", ""


def first_time(thread):
    return datetime.fromisoformat(min(thread["times"])).replace(tzinfo=localtz.zone())
