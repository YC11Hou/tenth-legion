# SPDX-License-Identifier: MIT
"""Timeline voice record: work he does by voice on one of the day's plan rows opens and pauses that row by itself.

Why: practice problems worked through with the wake phrase for a whole evening were never recorded, and the
planned Timeline row
stayed ⊘; timeline_auto.py records dispatched matters only. This module is its sibling for the voice focus chain:

 source his spoken messages (state/web/chat.jsonl, role user + voice; each one kept in our state as it is seen,
 since that file keeps only its last 400 items), the voice focus (state/voicechat/focus.json:
 task + the pointer's trail, voicechat/focus.py mark) and whether a voice conversation is open
 (state/voicechat/activity/*.json)
 row the day's one plan row (○ / ⊘ / ◐, never an auto row) the focus task names (tl_service.plan_score, best;
 a tie goes to ◐, then ⊘, then the earliest row); no row or no task -> nothing is written; a ◐ row on the
 task's subject takes over from then on, and a row
 closed ● is never reopened: it is let go
 segment starts at his first relevant voice message (it names a question, asks to read / solve one, or the pointer
 moved for the task within ANCHOR_S of it); goes on while such messages are under BREAK apart (chatter
 about other things in between neither starts nor stretches it); paused at the last of them once BREAK
 passed or the conversation closed END_GRACE ago, with the tail
 "(paused: this voice segment did Q1.8-Q1.10)" (the question current at the start + every question reached)
 write tl_service.start / close / reopen through tl_service.transact (lock + freshness + readback); a row already
 ◐ from within BREAK of the segment's start (started by hand) is adopted and paused the same way; a refusal
 (he edited the row) leaves the row alone for the rest of the day; a past stretch half or more held by
 another row already (held_elsewhere) is never written again

Runs as a thread in the service (main.py, cfg "timeline_voice", default on); `cd tenthlegion && python3 -m
core.timeline_voice tick [--dry] | status` runs one round by hand.
"""
import json
import re
import sys
import threading
import time
from datetime import datetime, timedelta

from . import i18n, localtz
from .config import STATE_DIR, log, read_json, write_json

STATE_FILE = STATE_DIR / "timeline_voice.json"
CHAT_FILE = STATE_DIR / "web" / "chat.jsonl"
FOCUS_FILE = STATE_DIR / "voicechat" / "focus.json"
ACTIVITY_DIR = STATE_DIR / "voicechat" / "activity"
POLL_S = 30
BREAK = timedelta(minutes=10)         #: his messages this far apart (or more) are separate stretches
END_GRACE = timedelta(minutes=3)      # a closed conversation pauses the row only after this long without a word
ANCHOR_S = 120                        # a pointer move this soon after a message (brain / AI Legion acting on it) anchors it
FRESH_S = 30                          # an activity file not rewritten this long belongs to a process that is gone
CHAT_TAIL = 400_000                   # bytes of chat.jsonl read each round (the newest ~15 min; older ones are kept in state)
MSG_KEEP = 200                        # characters of each message kept in state (enough to judge relevance)
# sub-parts and blanks named by number count too (they matched nothing before)
RELEVANT = re.compile(r"(?i:\bQ\s*\d)|" + i18n.pattern("patterns.timeline_voice.relevant"))


def relevant(text):
    """Whether a spoken line is about the work itself (a question, reading / solving it), not chatter about AI Legion."""
    from voicechat import focus
    return bool(RELEVANT.search(text or "")) or focus.part_for(text) is not None


def voice_msgs(day, path=CHAT_FILE):
    """[(datetime, text)] of his spoken messages on DAY (YYYY-MM-DD), oldest first."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - CHAT_TAIL))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not (m.get("role") == "user" and m.get("voice") and m.get("ts")):
            continue
        at = localtz.from_store(m["ts"])    # chat.jsonl stamps are the record clock; the day is his
        if at.strftime("%Y-%m-%d") == day:
            out.append((at, m.get("text") or ""))
    return sorted(out, key=lambda x: x[0])


def remember(state, msgs):
    """Today's voice messages so far: those kept in STATE plus MSGS, kept back into STATE. chat.jsonl holds only the last
 CHAT_KEEP (400) items and one voice session writes ~10 a minute (over 200 in about 20 minutes), so the start of a
 stretch falls out of the file while it still runs; a segment's first message must stay its start."""
    kept = {(datetime.fromtimestamp(a, localtz.zone()), t) for a, t in state.get("msgs", [])}
    out = sorted(kept | {(t, (text or "")[:MSG_KEEP]) for t, text in msgs}, key=lambda x: x[0])
    state["msgs"] = [[t.timestamp(), text] for t, text in out]
    return out


def conversation_open(now, adir=ACTIVITY_DIR):
    """Whether any voice process (Mac listener, Doubao realtime, call page) has a conversation open right now."""
    for p in adir.glob("*.json") if adir.is_dir() else []:
        d = read_json(p, {})
        if (d.get("open") or d.get("active")) and now.timestamp() - float(d.get("at") or 0) < FRESH_S:
            return True
    return False


def plan_row(day, task):
    """The day's plan row TASK names: a non-auto ○ / ⊘ / ◐ row, best by plan_score; a tie goes to the row already
 running, then a paused one, then the first in the day (and its two "(cont.)" rows tied, so
 the drill was never recorded); None when no row scores."""
    import tl_line
    import tl_service
    if not task:
        return None
    rank = {"running": 0, "paused": 1, "todo": 2}
    hits = [(tl_service.plan_score(r.name, task), rank[r.status], i, r) for i, r in enumerate(day.rows)
            if r.status in rank and not tl_line.is_auto(r)]
    hits = sorted((h for h in hits if h[0]), key=lambda h: (-h[0], h[1], h[2]))
    return hits[0][3] if hits else None


def trail_of(focus_data, task, day):
    """[(datetime, question)] of the pointer's trail for TASK on DAY."""
    out = []
    for e in focus_data.get("trail") or []:
        at = datetime.fromtimestamp(float(e.get("at") or 0), localtz.zone())
        if e.get("task") == task and e.get("q") and at.strftime("%Y-%m-%d") == day:
            out.append((at, e["q"]))
    return out


def anchor(msgs, at_):
    """The message a pointer move at AT_ acted on: his latest message at most ANCHOR_S before it (None if none)."""
    hits = [t for t, _ in msgs if timedelta(seconds=-5) <= at_ - t <= timedelta(seconds=ANCHOR_S)]
    return max(hits, default=None)


def stretches(msgs, trail, now, is_open, since=None):
    """[[start, end or None, last]] of his voice work: clusters of his messages about it, i.e.
 relevant ones and those the pointer moved for; chatter in between neither starts nor stretches one. A cluster stays
 open (end None) while he may still go on, else it ends at its last message."""
    first_move = trail[0][0] if trail else None
    since = since or (first_move - BREAK if first_move else None)
    moved = {anchor(msgs, at_) for at_, _ in trail} - {None}
    about = [t for t, text in msgs if t in moved or (since and t >= since and relevant(text))]
    out = []
    for t in about:
        if out and t - out[-1][2] < BREAK:
            out[-1][2] = t
        else:
            out.append([t, None, t])
    for s in out:
        quiet = now - s[2]
        if s is not out[-1] or quiet >= BREAK or (not is_open and quiet >= END_GRACE):
            s[1] = s[2]
    return out


def done_range(trail, start, end):
    """'Paper A Q1.8-Q1.10': the question current when the stretch began, then every question reached in it."""
    before = [q for at, q in trail if at <= start]
    qs = before[-1:] + [q for at, q in trail if start < at <= end + timedelta(minutes=1)]
    seen = [q for i, q in enumerate(qs) if q not in qs[:i]]
    if not seen:
        return ""
    if len(seen) == 1:
        return seen[0]
    first, last = seen[0], seen[-1]
    head = first[:first.rfind(" ") + 1] if " " in first else ""
    return f"{first}–{last[len(head):] if head and last.startswith(head) else last}"


def note_of(trail, start, end):
    rng = done_range(trail, start, end)
    return i18n.t("server.timeline_voice.note_done", rng=rng) if rng else i18n.t("server.timeline_voice.note_chat")


def desired(msgs, trail, now, is_open, since=None):
    """[{start, end, note}] (HH:MM) the row should show from today's voice work (SINCE: no earlier word counts)."""
    out = []
    for a, b, last in stretches(msgs, trail, now, is_open, since):
        out.append({"start": a.strftime("%H:%M"), "end": b.strftime("%H:%M") if b else None,
                    "note": note_of(trail, a, b or last) if b else None})
    return out


def apply(doc, header, name, want, written):
    """Bring row NAME in line with WANT given what was WRITTEN before; returns the new written list. ActionError passes."""
    import tl_line
    import tl_service
    day = tl_service.find_day(doc, header)
    bound = next((r for r in day.rows if same_row(r, name)), None)
    if bound is not None and bound.status == "done":
        raise tl_service.ActionError(f"row done: {name}")     # closed ● (by him / AI Legion): never reopened by us
    done = [dict(w) for w in written]
    for k, w in enumerate(want):
        if k < len(done):
            cur = done[k]
            if cur.get("skip") or (cur["end"], cur.get("note")) == (w["end"], w["note"]):
                continue
            if cur["end"] is not None:
                tl_service.reopen(doc, header, name, cur["end"], cur["note"])
            if w["end"] is not None:
                row = next(r for r in day.rows if same_row(r, name))
                tl_service.close(doc, header, w["end"], "pause", name=row.name, note=w["note"])
            cur.update(end=w["end"], note=w["note"])
            continue
        row = next((r for r in day.rows if same_row(r, name)), None)
        if row is None or row.status == "done":
            raise tl_service.ActionError(f"row gone or done: {name}")
        start = w["start"]
        if w["end"] is not None and held_elsewhere(day, row, start, w["end"]):
            done.append({"start": start, "end": w["end"], "note": w["note"], "skip": True})
            continue                      # another row already holds this stretch: never write it twice
        if row.status == "running":
            open_at = row.segs[-1][0] if row.segs and row.segs[-1][1] is None else None
            if open_at is None or abs(tl_line.hm(open_at) - tl_line.hm(start)) > BREAK.seconds // 60:
                done.append({"start": start, "end": w["end"], "note": w["note"], "skip": True})
                continue                  # running from another start of his own: not ours to pause
            start = open_at               # started by hand for this very stretch: adopt it
        else:
            tl_service.start(doc, header, row.name, start)
            row = next(r for r in day.rows if same_row(r, name))
        if w["end"] is not None:
            tl_service.close(doc, header, w["end"], "pause", name=row.name, note=w["note"])
        done.append({"start": start, "end": w["end"], "note": w["note"]})
    return done


def held_elsewhere(day, row, start, end):
    """Whether half or more of START-END is already held by the day's other non-auto rows (the morning drill,
 recorded on a plan row, was written again into its continuation row)."""
    import tl_line
    import tl_service
    a, b = tl_line.hm(start), tl_line.hm(end)
    over = sum(max(0, min(b, d) - max(a, c)) for c, d in tl_service.busy_spans(day, row))
    return b > a and over * 2 >= b - a


def live_row(day, task):
    """The one non-auto ◐ row on TASK's subject: when the day's plan is split into such rows, the one he is on now is where the voice work goes."""
    import tl_line
    import tl_service
    words = tl_service.name_tokens(task, raw=True) - tl_service.GENERIC_TOKENS
    hits = [r for r in day.rows if r.status == "running" and not tl_line.is_auto(r)
            and len(tl_service.name_tokens(tl_service.plan_name(r.name)) & words) >= 2]
    return hits[0] if len(hits) == 1 else None


def rebind(st, row, want):
    """Bind the task to ROW from now on: the stretches already over stay where they were written (never copied over);
 the stretch going on now adopts ROW's open segment, so his last word pauses it."""
    import tl_service
    st["row"] = tl_service.plan_name(row.name).strip() if row is not None else None
    st["written"] = [dict(w, skip=True) for w in want if w["end"] is not None]
    if row is not None and row.open and want and want[-1]["end"] is None:
        st["written"].append({"start": row.segs[-1][0], "end": None, "note": None})


def changed(want, written):
    """Whether WANT asks for any write beyond WRITTEN (an adopted start or a skipped segment needs none)."""
    return len(want) > len(written) or any(not w.get("skip") and (w["end"], w.get("note")) != (x["end"], x["note"])
                                           for w, x in zip(written, want))


def same_row(r, stem):
    import tl_service
    return tl_service.plan_name(r.name).strip() == stem


def until_of(trails, task):
    """When TASK's stretch must end: the first pointer move of another task after TASK's last one (None = open-ended)."""
    last = max((at for at, _ in trails.get(task, [])), default=None)
    later = [at for t, tr in trails.items() if t != task for at, _ in tr if last and at > last]
    return min(later, default=None)


def tick(now=None, state_file=STATE_FILE, msgs=None, focus_data=None, is_open=None, load=None, save=None, dry=False):
    """One round over every task the focus named today; returns report lines. LOAD -> doc and SAVE(fn) running fn(doc)
 as one transaction default to today's Timeline note (tests pass their own)."""
    import tl_line
    import tl_service
    now = now or localtz.now()
    day = now.strftime("%Y-%m-%d")
    header = tl_service.header(now.date())
    state = read_json(state_file, {})
    if state.get("day") != day:
        state = {"day": day, "tasks": {}}
    if focus_data is None:
        from voicechat import focus
        focus_data = focus.load(FOCUS_FILE)
    tasks = state["tasks"]
    cur = focus_data.get("task") or ""
    names = set(tasks) | ({cur} if cur else set()) | {e.get("task") for e in focus_data.get("trail") or [] if e.get("task")}
    trails = {}
    for task in names:        # the trail kept in our state survives a focus file rewritten without it
        kept = [(datetime.fromtimestamp(a, localtz.zone()), q) for a, q in (tasks.get(task) or {}).get("trail", [])]
        trails[task] = sorted(set(kept) | set(trail_of(focus_data, task, day)))
    msgs = remember(state, voice_msgs(day) if msgs is None else msgs)
    is_open = conversation_open(now) if is_open is None else is_open
    out = []
    for task in sorted(names, key=lambda t: min((a for a, _ in trails[t]), default=now)):
        st = tasks.setdefault(task, {"row": None, "written": [], "off": False})
        st["trail"] = [[a.timestamp(), q] for a, q in trails[task]]
        if st["off"] or not trails[task]:
            continue
        until = until_of(trails, task)
        first = trails[task][0][0]
        before = any(at_ < first for t, tr in trails.items() if t != task for at_, _ in tr)
        since = (anchor(msgs, first) or first) if before else None    # he came from another task: only from the switch on
        if until:             # he moved on to another task: this one's stretch ends at his last word before it
            cut = anchor(msgs, until) or until
            want = desired([m for m in msgs if m[0] < cut], trails[task], cut + BREAK, False, since)
        else:
            want = desired(msgs, trails[task], now, is_open, since)
        if not changed(want, st["written"]):
            continue
        if load is None:
            nid = (tl_service.note_for(tl_service.list_notes(), now.date()) or {}).get("id")
            if not nid:
                return out + ["no note for today"]
            load = lambda: tl_line.parse_body(tl_service.body_of(nid))
            save = lambda fn: tl_service.transact(nid, fn)
        today = tl_service.find_day(load(), header)
        live = live_row(today, task)
        if live is not None and not (st["row"] and same_row(live, st["row"])):
            if st["row"] or st.get("let_go"):
                rebind(st, live, want)    # he moved on to another ◐ row of the task (a split plan)
            else:
                st["row"] = tl_service.plan_name(live.name).strip()
        if not st["row"] and st.get("let_go"):
            out.append(f"no ◐ row for task {task!r} since its row was closed")
            continue                      # after a ● row only a ◐ row he is on takes over, never another ○ row
        if not st["row"]:
            row = plan_row(today, task)
            if row is None:
                out.append(f"no single plan row for task {task!r}")
                continue
            st["row"] = tl_service.plan_name(row.name).strip()
        if dry:
            out.append(f"would write {st['row']}: {want} (written {st['written']})")
            continue
        box = {}
        try:
            save(lambda d: box.update(w=apply(d, header, st["row"], want, st["written"])))
            st["written"] = box["w"]
            out.append(f"{st['row']}: {want}")
        except tl_service.ActionError as err:
            if str(err).startswith("row done"):
                rebind(st, None, want)    # finished ●: let go of it, a ◐ row of the task may take over later
                st["let_go"] = True
                out.append(f"let go: {err}")
                continue
            st["off"] = True
            log.info("timeline voice: %s left alone for today (%s)", st["row"], err)
            out.append(f"left alone: {err}")
    if not dry:
        write_json(state_file, state, again=True)
    return out


def live_tick(dry=False):
    return tick(dry=dry)


class VoiceRecord(threading.Thread):
    def __init__(self, cfg):
        super().__init__(name="timeline-voice", daemon=True)
        self.cfg = cfg

    def run(self):
        while True:
            try:
                for line in live_tick():
                    log.info("timeline voice: %s", line)
            except Exception:
                log.exception("timeline voice record failed")
            time.sleep(POLL_S)


def main(argv):
    if not argv or argv[0] not in ("tick", "status"):
        print("usage: python3 -m core.timeline_voice tick [--dry] | status")
        return 2
    if argv[0] == "status":
        print(json.dumps(read_json(STATE_FILE, {}), ensure_ascii=False, indent=1))
        return 0
    for line in live_tick(dry="--dry" in argv):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
