# SPDX-License-Identifier: MIT
"""Timeline details watch: text the user writes into a Timeline row's details reaches Tenth Legion, who judges whether it is a request.

Every POLL_S seconds the week note's modification stamp is checked (cheap). On a change the week is read; if the body is
not what a tool last wrote through note_write (fingerprint), every row's details are diffed against the last snapshot and
the newly written text goes to the chat as one message from the sender SENDER. The system prompt tells Tenth Legion to act on
requests and reply NO_REPLY to plain notes. The first snapshot of a week note is only recorded, never acted on.
"""
import difflib
import sys
import threading
import time
from datetime import datetime

from . import i18n, localtz, timeline_conf
from .config import STATE_DIR, WORKSPACE, log, read_json, write_json

STATE_FILE = STATE_DIR / "timeline_details.json"
SENDER = i18n.t("server.timeline_watch.sender")
POLL_S = 60
MIN_CHARS = 4
BRACKETS = " \uff08\uff09()"   # full-width and ASCII parentheses


def added_text(old, new):
    """The text NEW has and OLD lacks (insertions and replacements, in order), joined with ' … '."""
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    parts = [new[j1:j2].strip(BRACKETS) for op, _, _, j1, j2 in ops if op in ("insert", "replace")]
    return " … ".join(p for p in parts if p)


def changes(before, after):
    """[(row key, full details, added text)] for every row whose details gained at least MIN_CHARS characters."""
    out = []
    for key, details in after.items():
        add = added_text(before.get(key, ""), details)
        if len(add) >= MIN_CHARS:
            out.append((key, details, add))
    return out


def compose(found):
    lines = [i18n.t("prompts.timeline_watch.compose_head",
                    where=i18n.t("prompts.timeline_watch.compose_where") if timeline_conf.in_notes() else "")]
    for key, details, add in found:
        day, _, stem = key.partition("|")
        lines.append(i18n.t("prompts.timeline_watch.compose_line", replace=day[5:].replace('-', '/'), stem=stem, add=add, details=details))
    return "\n".join(lines)


def tick(tl_service, today, deliver, state_file=STATE_FILE):
    """One poll; returns the composed message when something was delivered, else None."""
    stamp = tl_service.note_stamp(today)
    st = read_json(state_file, {})
    if not stamp or stamp == st.get("stamp"):
        return None
    view = tl_service.week_view(today)
    note, details = view["note"], tl_service.row_details(view)
    text = None
    if st.get("note") == note["id"] and not note.get("by_tool"):
        found = changes(st.get("details") or {}, details)
        if found:
            text = compose(found)
            deliver(text)
            log.info("timeline details: %d row(s) gained text, handed to the chat", len(found))
    write_json(state_file, {"note": note["id"], "stamp": note["stamp"], "details": details})
    return text


class DetailWatch(threading.Thread):
    tz = property(lambda self: localtz.zone())   # the user's local zone, read live (core/localtz.py)

    def __init__(self, cfg, deliver):
        super().__init__(name="timeline-details", daemon=True)
        self.deliver = deliver

    def run(self):
        sys.path.insert(0, str(WORKSPACE / "skills" / "timeline"))
        import tl_service
        while True:
            try:
                tick(tl_service, datetime.now(self.tz).date(), self.deliver)
            except Exception:
                log.exception("timeline details watch failed")
            time.sleep(POLL_S)
