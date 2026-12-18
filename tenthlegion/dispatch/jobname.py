# SPDX-License-Identifier: MIT
"""Job names (short titles): every dispatched job carries a short name of its matter, shown by every form instead of its prompt.

M0003 review (2026-12-18): the rail, TenthLegion.app, the iPhone drawer and the phone page showed the opening words of a
dispatch or of his voice message. One name per job, kept on its record as `name`:

1. At dispatch (`dispatch.run`, no model call): a step the overseer gives out is named by its matter; a job that goes on
 from another keeps that job's name; anything else gets `tidy` of its own words (first clause, spoken fillers and the
 opening note dropped, at most MAX characters).
2. The checklist call the supervisor already makes before the agent starts (`supervise.begin`) also returns a name, so a
 better one costs no extra call; `refine` takes it unless the name came from a matter or an earlier job.
3. Jobs from before this have no `name`: `of` names them by the ledger matter they belong to, else by `tidy`.

Python 3.9 compatible (imported by the Tenth Legion service and the dispatch CLI).
"""
from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import i18n, owner  # noqa: E402 interface language, the owner's name in a filled note

MIN, MAX = 2, 14
JOB_ID = re.compile(r"J\d{8}-\d{6}-[0-9a-f]{4}")


def _overseen(la, key):
    """The opening of an overseer note up to its matter name, with whatever owner name the table was filled with."""
    head, _, rest = i18n.table(la)[key].partition("{title}")
    rx = re.sub(r"<NAME>|\\{n\\}", ".{1,60}?", re.escape(head))
    who = re.escape(owner.ref())
    rx = rx.replace(who, ".{1,60}?") if who else rx
    return re.compile(rx + "(.+?)" + re.escape(rest.partition("{id}")[0]) + r"M\d")


OVERSEEN = [_overseen(la, k) for la in i18n.LANGS for k in ("prompts.overseer.push", "prompts.overseer.plan_task")]
CLOSE = {"(": ")", "\uff08": "\uff09", "[": "]", "\u3010": "\u3011"}


def matter_in(text) -> str:
    """The matter an overseer step names in its opening note, or ""."""
    text = " ".join((text or "").split())
    for t in (text, _drop_note(text)):          # a follow-up opens with its own note before the overseer's
        m = next((m for m in (x.match(t) for x in OVERSEEN) if m), None)
        if m:
            return short(m[1])
    return ""


def _drop_note(text) -> str:
    """TEXT without an opening bracketed note."""
    close = CLOSE.get(text[:1])
    if not close:
        return text
    level = 0
    for i, c in enumerate(text):
        level += (c == text[0]) - (c == close)
        if not level:
            return text[i + 1:].strip()
    return text


def tidy(text, n=MAX) -> str:
    """A name from free words, with no model: the first clause of TEXT after its opening note, the spoken fillers
 (patterns.jobname.filler) taken off its front, cut at N characters on a clause or word edge."""
    text = " ".join((text or "").split())
    for _ in range(3):
        text = _drop_note(text)
    words = "|".join(i18n.pattern("patterns.jobname.filler", la) for la in i18n.LANGS)   # words in any language
    filler = re.compile(r"^(?:(?:" + words + r")[\s,\uff0c\u3001:\uff1a.\u3002!\uff01~\uff5e]*)+", re.I)
    text = re.sub(r"^[^\uff1a:]{0,20}\bM\d{4}\b[^\uff1a:]{0,12}[\uff1a:]\s*", "", text)     # 'Ledger M0026 item 6:'
    head = re.split(r"[\u3002\uff01\uff1f!?\uff1b;\n]|(?<=[^\d])[.](?=\s|$)", text, maxsplit=1)[0]
    for _ in range(4):
        cut = filler.sub("", head).strip(" ,\uff0c\u3001:\uff1a")
        if cut == head:
            break
        head = cut
    head = re.sub(r"[\u300c\u300d\u300e\u300f\"\u201c\u201d*`#]", "", head).strip()
    if len(head) <= n:
        return head
    edge = max(head.rfind(c, 0, n + 1) for c in "\uff0c,\u3001 ")
    return (head[:edge] if edge >= n // 2 else head[:n - 1]).rstrip(" \uff0c,\u3001:\uff1a") + "\u2026"


def width(text) -> float:
    """TEXT's length in characters: a CJK or full-width character counts 1, a Latin letter, digit or space half."""
    return sum(1 if ord(c) > 0x2E7F else 0.5 for c in text or "")


def short(name) -> str:
    """A matter title as a job name: whole up to MAX characters (width), else cut on its last clause edge within MAX with no
 ellipsis, else tidy."""
    name = " ".join((name or "").split())
    if width(name) <= MAX:
        return name
    edges = [i for i, c in enumerate(name) if c in "\uff0c,\u3001\uff1b;" and width(name[:i]) <= MAX]
    return name[:edges[-1]].rstrip(" :\uff1a") if edges and width(name[:edges[-1]]) >= MAX / 2 else tidy(name)


def fit(name) -> str:
    """NAME if it is a usable short name (MIN..MAX characters, one line, no job id), else ""."""
    name = " ".join((name or "").split()).strip(" \u3002.\uff0c,\u300c\u300d\"")
    return name if MIN <= len(name) <= MAX + 2 and not JOB_ID.search(name) else ""


def initial(prompt, before=None) -> dict:
    """The name a new job's record starts with: {"name", "name_by"} (matter / inherit / tidy)."""
    matter = matter_in(prompt)
    if matter:
        return {"name": matter, "name_by": "matter"}
    if before and before.get("name"):
        return {"name": before["name"], "name_by": "inherit"}
    return {"name": tidy(prompt) or "", "name_by": "tidy"}


def refine(job, said) -> dict:
    """The fields to update JOB with once the checklist call named it SAID: a model name replaces only a tidy one."""
    good = fit(said)
    if not good or job.get("name_by") in ("matter", "inherit"):
        return {}
    return {"name": good, "name_by": "model"}


_CACHE, _LOCK = {"key": None, "map": {}}, threading.Lock()


def _ledger_map() -> dict:
    """job id -> matter title over the overseer's ledger (live and archived), read again only when it changed."""
    try:
        from overseer import ledger
        root = ledger.home()
        key = (str(root),) + tuple(p.stat().st_mtime_ns for p in (root / "index.json", root / "items", root / "archive" / "index.jsonl")
                    if p.exists())
    except Exception:                                  # noqa: BLE001 (no ledger: no matter names)
        return {}
    with _LOCK:
        if _CACHE["key"] == key:
            return _CACHE["map"]
        out = {}
        for it in _all_items(ledger, root):
            for j in it.get("jobs") or []:
                out.setdefault(j, it.get("title") or "")
        _CACHE.update(key=key, map=out)
        return out


def _all_items(ledger, root) -> list:
    """Every matter: the live ones whole, the archived ones by their index rows (title and jobs are kept there)."""
    import json
    items = list(ledger.items())
    try:
        rows = (root / "archive" / "index.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        rows = []
    for line in rows:
        try:
            it = json.loads(line)
        except ValueError:
            continue
        if isinstance(it, dict):
            items.append(it)
    return items


def matter_of(rec, find=None, depth=8) -> str:
    """The ledger matter REC (or a job it goes on from) belongs to; FIND(id) reads a record (dispatch.jobs_named)."""
    names = _ledger_map()
    while rec and depth:
        if names.get(rec.get("id")):
            return short(names[rec["id"]])
        before = (rec.get("decision") or {}).get("of")
        rec = (find([before]) or [None])[0] if before and find else None
        depth -= 1
    return ""
