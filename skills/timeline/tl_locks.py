#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Settled decisions (🔒 entries in context/MEMORY.md) that end a matter: plan rows for it are dropped, never carried.

 tl_locks.py list every ending lock: heading, anchors, activity families, banned phrases
 tl_locks.py check TEXT... exit 3 + one line per lock TEXT falls under; exit 0 = clear

timeline-plan's tl_plan.py calls hits in `stale` (a hit ○ row from today on is listed LOCKED and dropped) and in
`carry` (a hit row is not copied forward). A matter was locked as fully ended yet
"<course> practice part five: 3 problems" was carried into the next day.

A lock heading ends a matter when it says all ended / fully ended / ended here / ended / = not doing / not going / no (more) reply / void /
do-not-schedule-again. Its subject (the heading before the equals sign / opening parenthesis) gives anchors (names: ASCII words, CJK words left after activity and
generic words are removed) and activity families (practice, assessment, reimbursement...). A row hits when it names an anchor AND an
activity of the same family, both in the row's stem (bracket notes removed); a lock with no activity (e.g. "not going") covers every row naming it. Besides, any lock entry's
"quoted" text after a "do not schedule again" phrase is banned as a phrase (all its words in the row). Rule of the
design: conservative, a miss only leaves a row in place, a false hit would delete a real plan.
MEMORY path: TL_LOCKS_FROM (tests) else <workspace>/context/MEMORY.md; unreadable -> no locks (fail open).
"""
import os
import re
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[2] / "tenthlegion") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 lock words in every pack, family names in the interface language

WS = Path(os.environ.get("TENTHLEGION_WORKSPACE", Path(__file__).resolve().parents[2]))
FAMILIES = {i18n.t("server.timeline.locks.family." + f): tuple(dict.fromkeys(i18n.pattern("patterns.timeline.locks." + f).split("|")))
            for f in ("practice", "assessment", "claim", "reply", "interview", "review")}
REPLY = i18n.t("server.timeline.locks.family.reply")
VERB_FAMILY = {w: REPLY for w in i18n.pattern("patterns.timeline.locks.reply_verbs").split("|")}
END_RE = re.compile(i18n.pattern("patterns.timeline.locks.end"))
BAN_RE = re.compile(r"(?:" + i18n.pattern("patterns.timeline.locks.ban") + ")" + '[^\u3002\uff1b\n]*')
OBJ_RE = re.compile(r"(?:" + i18n.pattern("patterns.timeline.locks.obj_ban") + r")\s*" + '([^\uff0c\u3002\uff1b\u3001\n\u300c\u300d*]+)')
GENERIC_CJK = tuple(i18n.pattern("patterns.timeline.locks.generic").split("|"))
SETTLED_RE = re.compile(r"^#*\s*\U0001f512\s*(?:(?:" + i18n.pattern("patterns.timeline.locks.settled") + ")" + '[:\uff1a])?\\s*')
ENDED_RE = re.compile(r"(?:" + i18n.pattern("patterns.timeline.locks.ended") + r").*$")
NO_REPLY_RE = re.compile(i18n.pattern("patterns.timeline.locks.no_reply"))
GENERIC_ASCII = {"AI", "SGT", "LINKEDIN", "PHD", "the university", "JobSite", "HR", "PDF", "SRE", "THE", "AND"}


def _families(text):
    low = text.lower()
    return {f for f, words in FAMILIES.items() if any(w.lower() in low for w in words)}


def _anchors(subject):
    out = set()
    for tok in re.findall('[A-Za-z][A-Za-z0-9]*|[\u4e00-\u9fff]+', subject):
        if tok.isascii():
            if len(tok) >= 3 and tok.upper() not in GENERIC_ASCII:
                out.add(tok)
            continue
        for w in sorted({w for ws in FAMILIES.values() for w in ws} | set(GENERIC_CJK), key=len, reverse=True):
            tok = tok.replace(w, " ")
        out |= {t for t in tok.split() if len(t) >= 2}
    return out


def _subject(heading):
    s = SETTLED_RE.sub("", heading)
    s = re.split('[\uff1d=\uff08(]', s, maxsplit=1)[0]
    return ENDED_RE.sub("", s).strip()


def parse(text):
    """[{heading, anchors, families, phrases}] for every 🔒 entry that bans anything."""
    locks, cur = [], None
    for line in text.splitlines() + ["### end"]:
        if line.startswith("#") or line.strip() == "---":
            if cur:
                locks.append(cur)
            cur = None
            if line.startswith("#") and "🔒" in line:
                cur = {"heading": line.lstrip("# ").strip(), "body": ""}
            continue
        if cur:
            cur["body"] += line + "\n"
    out = []
    for e in locks:
        h, body = e["heading"], e["body"]
        phrases = [p.strip() for seg in BAN_RE.findall(h + "\n" + body) for p in re.findall('\u300c([^\u300d]+)\u300d', seg)]
        lock = {"heading": h, "anchors": set(), "families": set(), "phrases": [p for p in phrases if p]}
        end = END_RE.search(h)
        if end:
            subj = _subject(h)
            lock["anchors"] = _anchors(subj)
            fams = _families(subj)
            verb = NO_REPLY_RE.search(h)
            if verb:
                fams.add(REPLY)
            for obj in OBJ_RE.findall(body):
                fams |= _families(obj)
            lock["families"] = fams
        if lock["anchors"] or lock["phrases"]:
            out.append(lock)
    return out


def load():
    path = Path(os.environ.get("TL_LOCKS_FROM") or jvhome.user("context/MEMORY.md", WS))
    try:
        return parse(path.read_text(encoding="utf-8"))
    except OSError as e:
        print(f"tl_locks: cannot read {path} ({e}); no settled locks applied", file=sys.stderr)
        return []


def _has(row, word):
    if word.isascii():
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", row, re.I) is not None
    return word in row


def stem(text):
    """The task itself: bracket notes (nested too) are context, e.g. "print ... (1. past-paper set ...)" is printing, not practising problems."""
    prev = None
    while prev != text:
        prev, text = text, re.sub('[\uff08(][^\uff08\uff09()]*[\uff09)]', '', text)
    return text.strip()


def hits(text, locks):
    """Locks the plan row TEXT falls under, judged on its stem only (empty = keep it)."""
    text, out = stem(text), []
    for lk in locks:
        by_phrase = any(all(_has(text, w) for w in p.split()) for p in lk["phrases"])
        by_subject = lk["anchors"] and any(_has(text, a) for a in lk["anchors"]) \
            and (not lk["families"] or lk["families"] & _families(text))
        if by_phrase or by_subject:
            out.append(lk)
    return out


def short(lock):
    return re.sub(r"\s+", " ", lock["heading"].replace("🔒", "").strip())[:60]


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("list", "check"):
        sys.exit(__doc__)
    locks = load()
    if sys.argv[1] == "list":
        for lk in locks:
            print(f"{short(lk)} | anchors {sorted(lk['anchors'])} | families {sorted(lk['families'])} | phrases {lk['phrases']}")
        return
    found = hits(" ".join(sys.argv[2:]), locks)
    for lk in found:
        print(f"LOCKED 🔒 {short(lk)}")
    sys.exit(3 if found else 0)


if __name__ == "__main__":
    main()
