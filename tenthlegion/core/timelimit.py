# SPDX-License-Identifier: MIT
"""An answer he put a time limit on goes out as soon as it is written.

he had 20 seconds before an interview. The answer stood after 14.5 s and reached him after 53.9: the source
check sent it back twice (23.1 s) and the look at learned rules once more (13.9 s). seconds finds a limit put on the answer
itself; a wait, a length of something to make, a time from now or somebody else's time is none. With a limit the reply paths
(chat.py) skip every check that costs a model round: secrets, the guards on tool calls and what code can mend by itself stay.
What the skipped checks would have asked about is looked up after the answer is out, and only a wrong fact brings one more line.

The words are resources (`patterns.timelimit.*`), read per language: <D> in them stands for an amount with its unit.
"""
import re
import time

from . import i18n

MAX_S = 120             # above this the usual checks (about 40 s on that day) fit into the limit
TEXT_MAX = 600          # a longer message is mostly material, pasted or dictated
_built = {}


def _rules(code):
    """Compiled patterns of one language pack, rebuilt when the pack changes."""
    raw = {k: i18n.table(code).get("patterns.timelimit." + k) or "" for k in
           ("numbers", "second", "minute", "give", "ask", "asked", "alone", "wants", "makes", "not", "quoted")}
    hit = _built.get(code)
    if hit and hit[0] == raw:
        return hit[1]
    numbers = dict(p.split("=") for p in raw["numbers"].split())
    words = "|".join(re.escape(w) for w in sorted(numbers, key=len, reverse=True))
    span = rf"(?<![\d.])(\d{{1,4}}|{words})[\s-]*({raw['second']}|{raw['minute']})"
    build = lambda k: re.compile(raw[k].replace("<D>", span) or "(?!)", re.I)
    out = {k: build(k) for k in raw if k not in ("numbers", "second", "minute")}
    out.update(numbers=numbers, minute=re.compile(raw["minute"] or "(?!)", re.I))
    _built[code] = (raw, out)
    return out


def seconds(text):
    """The longest time he gives this answer, in seconds, or None: no limit, or one the usual checks fit into."""
    text = (text or "").strip()
    if not text or len(text) > TEXT_MAX:
        return None
    found = []
    for code in i18n.LANGS:
        r = _rules(code)
        said = r["quoted"].sub(" ", text)
        answer = bool(r["wants"].search(said)) and not r["makes"].search(said)
        for clause in re.split(r"[\uff0c\u3002\uff01\uff1f\uff1b,!?;\n]+|\.(?!\d)", said):
            for m in (r["give"].search(clause), r["ask"].search(clause), r["asked"].search(clause),
                      answer and r["alone"].fullmatch(clause.strip())):
                if m and not r["not"].search(clause[:m.start(m.lastindex - 1)]):
                    n, unit = m.group(m.lastindex - 1).lower(), m.group(m.lastindex)     # a pattern may hold <D> twice
                    found.append(float(r["numbers"].get(n, n)) * (60 if r["minute"].fullmatch(unit) else 1))
    return max(found) if found and 0 < max(found) <= MAX_S else None


def of(said, at):
    """{"limit", "at"} for a message received AT (epoch) whose answer has a limit, else None."""
    limit = seconds(said) if at else None
    return {"limit": limit, "at": at} if limit else None


def note(q):
    return i18n.t("prompts.timelimit.note", limit=f"{q['limit']:g}", gone=f"{max(0.0, time.time() - q['at']):.0f}")


def row(kind, what):
    return i18n.t("prompts.timelimit.row_" + kind, what=" ".join(str(what).split()))


def recheck(q, doubts):
    """What the session is told once the answer is out: the points no check has looked at yet."""
    return i18n.t("prompts.timelimit.recheck", limit=f"{q['limit']:g}", rows="\n".join(f"- {d}" for d in doubts[:6]))
