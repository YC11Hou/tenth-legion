# SPDX-License-Identifier: MIT
"""Cross-lane consistency: every Tenth Legion lane (main / spare1.. / voice) sees what the others are saying on the same matter.

Two lanes (the main lane and spare1) once gave the user contradicting states of the same identity
verification, each from its own view. Two pieces:
1. live_block: when a message is handed to a lane, what every other lane is answering right now and has written so far;
2. overlaps: before a reply goes out, the replies other lanes delivered on the same matter while this turn ran (it
 could not see them); the turn is held once to reconcile.
The shared ledger is a plain list of {"t", "lane", "said", "reply"} kept by the main ChatWorker and handed to every
other conversation's worker (core/convhub.py), a lane of another conversation named "<lane>@<conversation id>".
"""

import re
import time

try:
    from . import i18n, localtz
except ImportError:          # loaded as a top-level module by tests
    from core import i18n, localtz

KEEP_S = 1800           # delivered replies kept this long
STOP_LATIN = {"the", "and", "for", "you", "pdf", "png", "jpg", "tenthlegion", "agent", "opus", "web", "http",
              "https", "md", "json", "ok", "no_reply", "mr", "done", "thank", "with", "this", "that", "not", "got"}
STOP_LATIN |= {w.lower() for w in re.findall(r"[A-Za-z]+", " ".join(  # the owner's name / address, the record zone's label
    [str(localtz.setting("owner.name", "")), str(localtz.setting("owner.address", "")), localtz.STORE_ABBR]))}
STOP_BI = set(i18n.pattern("patterns.lanesync.stop_bigrams").split("|"))   # common Chinese bigrams that say nothing about a topic
SAME_AT = 0.3           # share of the smaller side's Chinese bigrams that must overlap


def terms(text):
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)|`[^`]*`", " ", text or "")
    latin = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", text)} - STOP_LATIN
    cjk = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        cjk |= {run[i:i + 2] for i in range(len(run) - 1)}
    return latin, cjk - STOP_BI


def same_topic(a, b):
    """A and B are about the same matter: a shared name / code (an org name, a reference number), or enough shared Chinese."""
    la, ca = terms(a)
    lb, cb = terms(b)
    if la & lb:
        return True
    return bool(ca and cb) and len(ca & cb) / min(len(ca), len(cb)) >= SAME_AT


def record(ledger, lane, said, reply, now=None):
    now = now or time.time()
    ledger[:] = [e for e in ledger if now - e["t"] < KEEP_S] + [{"t": now, "lane": lane, "said": said or "", "reply": reply}]


def overlaps(ledger, lane, said, reply, started):
    """Replies other lanes delivered after STARTED (this turn's start) on the same matter as SAID + REPLY."""
    if not started:
        return []
    mine = f"{said}\n{reply}"
    return [e for e in ledger if e["lane"] != lane and e["t"] >= started and same_topic(mine, f"{e['said']}\n{e['reply']}")]


def _record_zone():
    try:
        from . import localtz
    except ImportError:
        from core import localtz
    return localtz.STORE_NAME


def hhmm(t, tz):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(t, ZoneInfo(tz)).strftime("%H:%M:%S")


def nudge(entries, tz=None):
    tz = tz or _record_zone()
    said = "\n".join(i18n.t("prompts.lanesync.nudge_row", lane=e['lane'], hhmm=hhmm(e['t'], tz), v5=e['said'][:200], v7=e['reply'][:900]) for e in entries[-3:])
    return (i18n.t("prompts.lanesync.nudge", said=said))


def live_block(others):
    """OTHERS: [(lane, said, text so far)] of lanes mid-turn right now -> a note for the lane taking a new message."""
    rows = [i18n.t("prompts.lanesync.live_row", lane=lane, v3=' '.join((said or '').split())[-300:])
            + (f", has written so far: {' '.join(text.split())[-800:]}" if (text or "").strip() else ", nothing written yet")
            for lane, said, text in others]
    if not rows:
        return ""
    return (i18n.t("prompts.lanesync.live_head") + "\n".join(rows))
