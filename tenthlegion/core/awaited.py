# SPDX-License-Identifier: MIT
"""What was agreed for the moment something arrives ("once X is here, do Y"), for whoever reads incoming messages.

An employer's letter of intent once reached the mailbox while the memory (MEMORY.md) had long said that he is given his
three questions in the very turn it comes; the inbox watch judged the mail by its own words alone and pushed it
as "nothing to do", and the questions reached him only when he asked at 20:22.

1. standing lists what is agreed now: entries of context/MEMORY.md with an open trigger line (settled entries, and those a
 later note cancels or replaces, are out), and matters of the overseer's ledger that wait for something from outside.
2. brief is that list for the judge, every line numbered; hits turns the judge's answer back into those very lines, so
 what he is given is the wording agreed on, never the model's.
3. A memory agreement is kept once (KEY goes into the watch's state) unless it says every time; a changed wording is a new one.
4. wake gives what is left to do to the main session through the ledger (overseer/arrivals.py); nothing is sent outward here.

`python3 tenthlegion/core/awaited.py` prints what is agreed now. Python 3.9 compatible, on the inbox watch's thread only.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import core.awaited
    sys.exit(core.awaited.main())

import hashlib
import re
import time

from . import home, i18n
from .config import WORKSPACE, log

ENTRIES, ENTRY_MAX, LEDGER_MAX = 12, 1800, 200      # entries shown to the judge, characters of one


def _rx(key):
    return re.compile(i18n.heard("patterns.awaited." + key), re.I)


TRIGGER, OFF, EVERY, COMES, WAITS, HIS, MAJOR = (_rx(k) for k in ("trigger", "off", "every", "comes", "waits", "his", "major"))
ITEM = re.compile(r"^\s*\d+[.\u3001)]\s*\S")
SIDE = re.compile(r"[\uff08(][^\uff08\uff09()]*[\uff09)]")


def memory_text() -> str:
    try:
        return home.context("MEMORY.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def _sections(text):
    head, body = "", []
    for line in [*text.splitlines(), "# end"]:
        if line.startswith("#"):
            if head:
                yield head, body
            head, body = line.lstrip("# ").strip(), []
        elif line.strip() and line.strip() != "---":
            body.append(line.strip())


def from_memory(text) -> list:
    """The entries of MEMORY TEXT with a trigger still open: {"kind", "key", "title", "lines", "triggers"}."""
    out = []
    for head, body in _sections(text):
        if head.startswith("\U0001f512"):
            continue
        cut, size = [], 0
        for line in body:
            size += len(line)
            if size > ENTRY_MAX:
                break
            cut.append(line)
        triggers = [i for i, l in enumerate(body) if TRIGGER.search(l) and not OFF.search(l)]
        if not triggers and (not TRIGGER.search(head) or any(OFF.search(l) for l in body)):
            continue
        cut += [body[i] for i in triggers if i >= len(cut)]         # a trigger far down a long entry is never cut off
        said = "\n".join(body[i] for i in triggers) or head
        out.append({"kind": "memory", "key": hashlib.sha1((head + said).encode()).hexdigest()[:12], "title": SIDE.sub("", head).strip() or head,
                    "lines": cut, "triggers": [cut.index(body[i]) for i in triggers], "every": bool(EVERY.search(said))})
    return out


def from_ledger(now=None) -> list:
    """The ledger's matters that stand still until something outside comes; one that waits for his own word or act is not one."""
    from overseer import arrivals, ledger
    out, now = [], now or time.time()
    for it in ledger.items():
        nx, plan = it.get("next") or {}, (it.get("plans") or [{}])[-1]
        what = " ".join(str(x) for x in (nx.get("what"), nx.get("on")) if x)
        if arrivals.waits(it, now) and WAITS.search(what) and not HIS.search(what):
            line = f"{what} {plan.get('text') or ''}" if plan.get("action") == "wait" else what
            out.append({"kind": "ledger", "key": it["id"], "title": it["title"], "lines": [re.sub(r"\s+", " ", line)[:LEDGER_MAX]], "triggers": [0], "every": True})
    return out


def standing(done=(), now=None) -> list:
    """What is agreed now, memory first, each with the id the judge names it by; DONE: keys already kept."""
    rows = [e for e in from_memory(memory_text()) if e["every"] or e["key"] not in done]
    try:
        rows += from_ledger(now)
    except Exception:                               # an unreadable ledger must not stop a message
        log.exception("awaited: ledger unreadable")
    if len(rows) > ENTRIES:
        log.warning("awaited: %d agreements, the last %d are not shown to the judge", len(rows), len(rows) - ENTRIES)
    return [dict(e, id=f"A{n}") for n, e in enumerate(rows[:ENTRIES], 1)]


def brief(entries) -> str:
    """The judge's part of the request, "" when nothing is agreed."""
    if not entries:
        return ""
    return "\n" + i18n.t("prompts.inboxwatch.awaited") + "\n" + "\n".join(
        f"[{e['id']}] {e['title']}\n" + "\n".join(f"  {i}| {l}" for i, l in enumerate(e["lines"], 1)) for e in entries)


def _give(entry, picked) -> list:
    """The lines to hand him: PICKED (0-based), a numbered list always whole; with none, all but the triggers and notes."""
    lines = entry["lines"]
    want = {i for i in picked if 0 <= i < len(lines)} - set(entry["triggers"])
    if any(ITEM.match(lines[i]) for i in want):
        want |= {i for i, l in enumerate(lines) if ITEM.match(l)}
    return [re.sub(r"^[-*]\s+", "", lines[i]) for i in sorted(want) if not OFF.search(lines[i])]


def hits(verdict, entries) -> list:
    """The agreements VERDICT says this message meets: {"kind", "key", "title", "give", "do", "every"}."""
    by, out = {e["id"]: e for e in entries or []}, []
    for a in (verdict or {}).get("awaited") or []:
        e = by.pop(str(a.get("id") or "").strip(), None)
        if not e:
            continue
        do, give = str(a.get("do") or "").strip(), []
        if e["kind"] == "memory":
            give = _give(e, [int(n) - 1 for n in a.get("lines") or [] if str(n).isdigit()])
            if not give and not do:                 # never "it came" with nothing of what was agreed
                give = _give(e, range(len(e["lines"])))
        out.append({k: e[k] for k in ("kind", "key", "title", "every")} | {"give": give, "do": do})
    return out


def sure(item, entries) -> list:
    """Without the model: memory agreements whose awaited thing and whose subject both stand in the message."""
    text, out = f"{item.get('subject') or ''}\n{item.get('text') or ''}", []
    for e in entries or []:
        if e["kind"] != "memory":
            continue
        name = lambda m: next(g for g in m.groups() if g)      # noqa: E731 (one group per language pack)
        things = [name(m) for i in e["triggers"] for m in COMES.finditer(e["lines"][i])]
        head = COMES.search(e["title"])
        for t in things:
            who = (name(head) if head else re.split(r"[\s\uff1a:\uff0c,=\uff1d]", e["title"])[0]).replace(t, "").strip()
            if t in text and len(who) >= 2 and who in text:
                out.append({k: e[k] for k in ("kind", "key", "title", "every")} | {"give": _give(e, range(len(e["lines"]))), "do": ""})
                break
    return out


def settled(text) -> bool:
    """TEXT names a company or matter he has closed for good (an entry that ends it whole, e.g. an offer not taken)."""
    d = str(WORKSPACE / "skills" / "timeline")
    if d not in sys.path:
        sys.path.append(d)
    import tl_locks
    return bool(tl_locks.hits(text, [dict(l, phrases=[]) for l in tl_locks.parse(memory_text()) if l["anchors"] and not l["families"]]))


def major(item, verdict) -> bool:
    """A result he waits for (offer, letter of intent, contract to sign...), by the judge or by the message's own title."""
    if item.get("settled") or item.get("security"):
        return False
    title = item.get("subject") or "" if item.get("source") == "mail" else item.get("text") or ""
    return bool((verdict or {}).get("major")) or bool(MAJOR.search(title)) and (verdict is None or bool(verdict.get("push")))


def wake(item, hit) -> bool:
    """What HIT leaves to do goes to the main session at once; True when it was given over."""
    from overseer import arrivals
    return arrivals.came(hit, item)


def main():
    for e in standing():
        print(f"[{e['id']}] {e['kind']} {e['key']} {e['title']}")
        for i, line in enumerate(e["lines"]):
            print(f"   {'*' if i in e['triggers'] else ' '} {line[:160]}")
    return 0
