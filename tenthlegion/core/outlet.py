# SPDX-License-Identifier: MIT
"""The one way out for every line AI Legion pushes by itself (M0191, 2026-12-22): what it is comes from where it was written.

quiet.py knows a line by the template that wrote it and pushes what it does not know, so each new line leaked once before
a rule for it existed (16 pushes of 12/22, 9 with receipts, paths, requirement lists or his own words in them). Here:

1. The writer of a line says what it is: result, ask, process, message return a Line (a str with a `kind`).
 process: AI Legion's own work, kept in held.jsonl. ask: his decision or step, never held. message: someone else's words
 or a figure he asked for (a new mail, a plan warning), passed on letter for letter.
2. gate / report are the only exit. Whatever comes through is checked for what never belongs in his chat (faults:
 a path, an id, a command, a long quotation, a requirement list, a cut-off stub) by its form, not by its template.
 A faulty line is written again from its `plain` conclusion, else without the sentences at fault; with nothing left it
 is kept. Links and attachments are what he was given and are never touched.
3. A finished job is told by job["told"] {result, changed, ask}, written once when it ends (dispatch/told.py), not by sentences
 dug out of the agent's report; without it (the writer failed) only his step
 and the files go out, and with neither the report is kept: its own sentences are never pushed.

Regular expressions only, on the service's worker threads, never on the web event loop.
"""
from __future__ import annotations

import re

from . import i18n, quiet
from .config import log

LONG_QUOTE, MANY = 60, 9            # a quotation this long, a list of this many items: not a conclusion
RELAYS = {"heartbeat"}              # a digest of other people's messages: their quotations, lists and formats are its content
LINK = re.compile(r"!?\[[^\]\n]*\]\([^)\n]*\)|https?://[^\s\uff0c\u3002\uff1b\uff09\u300d]+")
FAULTS = {
    "path": re.compile(r"(?:~|/Users|/private|/tmp|/opt|/var)/(?:[^\s\uff0c\u3002\uff1b\uff09)\u300d]| (?=[A-Za-z0-9&]))*?\.[A-Za-z0-9]{2,5}(?![\w/.-])"     # a folder name may hold spaces
                       r"|(?:~|/Users|/private|/tmp|/opt|/var)/[^\s\uff0c\u3002\uff1b\uff09)\u300d]*"
                       r"|(?<![\w/.-])(?:\.claude|tenthlegion|tests|dev|skills|context|reference|scripts|experiments)/[\w./-]+"),
    "id": re.compile(r"(?<![0-9A-Za-z])(?:J\d{8}-\d{6}-[0-9a-f]{4}|[QPRS]\d{8}-\d{1,6}(?:-[0-9a-f]{1,4})?|C\d{3,4}|M\d{4}|K-[a-z]+-\d+)(?![0-9A-Za-z])"
                     r"|(?<![0-9A-Za-z])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![0-9A-Za-z])"
                     r"|(?<![0-9A-Za-z])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9A-Za-z])"),
    "rule": re.compile(r"(?<![0-9A-Za-z])[PR]\d{2,3}(?![0-9A-Za-z])"),
    "command": re.compile(r"`[^`\n]*`|(?<![\w-])--[a-z][\w-]*|(?<![\w./-])[\w-]+\.(?:py|jsonl?|js|css|swift|sh|log|tsx?)(?![\w.])"
                          r"|(?<![0-9A-Za-z_@.])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![0-9A-Za-z_])"),
    "quote": re.compile("\u300c[^\u300d]{%d,}\u300d|\u201c[^\u201d]{%d,}\u201d" % (LONG_QUOTE, LONG_QUOTE)),
    "stub": re.compile("\u2026[\uff09)\u300d]"),
}
TOKENS = ("path", "id", "rule", "command")
RELAYED = ("path", "id")
SIDE = re.compile(r"[\uff08(][^\uff08\uff09()\n]*[\uff09)]")
HEADING = re.compile(r"^\W*\[[^\]]+\] \S+(?: \u00b7 \$[\d.]+)?$")


class Line(str):
    """A line that carries what it is (`kind`) and, when its full wording may hold detail, its bare conclusion (`plain`)."""
    kind, plain = "", ""

    def __new__(cls, text, kind, plain=""):
        self = super().__new__(cls, text or "")
        self.kind, self.plain = kind, plain
        return self


def result(text, plain="") -> Line:
    return Line(text, "result", plain)


def ask(text) -> Line:
    return Line(text, "ask")


def process(text) -> Line:
    return Line(text, "process")


def message(text) -> Line:
    return Line(text, "message")


def wrote(text: str, *keys) -> bool:
    """Was TEXT written from one of the templates KEYS? For a writer whose own code is not changed for its wording: the
 release gate and the merge queue guard what goes live (dispatch/fence.py)."""
    return any(quiet._rx(i18n.t(k, code).rstrip()).match(text.strip()) for k in keys for code in i18n.LANGS)


def queue_lines(text: str) -> list:
    """A merge-queue round (core/mergeq.py summary) line by line: what went live is a result; what came back, was red
 already, waits for the night or broke off is the queue's own work; what still cannot be tested after several tries is told."""
    return [result(l, i18n.t("server.mergeq.up_bare")) if wrote(l, "server.mergeq.up") else result(l) if wrote(l, "server.mergeq.stuck") else process(l)
            for l in text.splitlines() if l.strip()]


def faults(text: str, source: str = "") -> list:
    """What in TEXT never belongs in his chat, by name; links and attachments are left out of the look."""
    bare = LINK.sub("", text or "")
    names = RELAYED if source in RELAYS else [*TOKENS, "quote", "stub"]
    out = [n for n in names if FAULTS[n].search(bare)]
    if source not in RELAYS and any(len(re.split("[\uff1b;]", l)) >= MANY for l in bare.splitlines()):
        out.append("list")
    return out


def clean(text: str, source: str = "") -> str:
    """TEXT with the ids, paths and commands taken out word by word and nothing else lost (what he must see)."""
    parts, pos = [], 0
    for m in [*LINK.finditer(text or ""), None]:            # links stay as they are
        chunk = (text or "")[pos:m.start() if m else None]
        for name in RELAYED if source in RELAYS else TOKENS:
            chunk = FAULTS[name].sub("", chunk)
        parts.append(chunk + (m.group(0) if m else ""))
        pos = m.end() if m else 0
    out = "".join(parts)
    return "\n".join(quiet.mend(l) if l.strip() else l for l in out.split("\n")) if out != text else out


def _asks(line: str) -> bool:
    return bool(re.search(i18n.heard("patterns.quiet.his_step"), line))


def _unquoted(line: str) -> str:
    """LINE without its long quotations and what leads into them; a clause that was little more than one goes too."""
    line = re.sub("(?:" + i18n.heard("patterns.outlet.quote_lead") + ")?(?:" + FAULTS["quote"].pattern + ")", "\0", line)
    out = "".join(c for sent in quiet.SENTENCE.findall(line) for c in quiet.clauses(sent) if "\0" not in c or len(re.sub(r"[\W_]", "", c)) > 4)
    return re.sub("[\uff0c,\u3001\uff1a: ]+$", "\u3002", re.sub("[\uff1a:]?\\s*\0", "", out))


def _again(line: str, source: str) -> str:
    """One faulty LINE without what is at fault: side notes first, then a list back to its heading, then whole
 sentences; a line that asks something of him only loses the ids."""
    was = None
    while was != line:
        was = line
        line = SIDE.sub(lambda m: "" if faults(m.group(0), source) else m.group(0), line)
    if not faults(line, source):
        return quiet.mend(line)
    if source not in RELAYS and FAULTS["quote"].search(line):       # whole, before any split: its own full stops would hide it
        line = _unquoted(line)
        if not faults(line, source):
            return quiet.mend(line) if line.strip() else ""
    if source in RELAYS or _asks(line):
        return clean(line, source)
    if "list" in faults(line):
        head = re.match("(?:\u300c[^\u300d]*\u300d|[^\uff1a\u300c])*", line).group(0)
        line = head.rstrip("\uff0c, ") + "\u3002" if 0 < len(head) < len(line) else ""
    out = []
    for sent in quiet.SENTENCE.findall(line):
        good = []
        for part in quiet.clauses(sent):
            if faults(part):
                break
            good.append(part)
        said = "".join(good)
        if said and said != sent:
            said = said.rstrip("\uff0c,\u3001\uff1a: ") + "\u3002"
        out.append(said)
    return "".join(out).strip()


def rewrite(text: str, source: str = "") -> str:
    """TEXT without what is at fault, '' when nothing but a bare heading is left."""
    lines = []
    for l in text.splitlines():
        new = l if not faults(l, source) else _again(l, source)
        if new.strip() or not l.strip():
            lines.append(new)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return "" if all(HEADING.match(l) for l in out.splitlines() if l.strip()) else out


def check(text: str, source: str = "", plain: str = "", asked: bool = False, whole: str = ""):
    """TEXT when nothing is at fault, else its conclusion, else None (kept as WHOLE). ASKED: his step, never held."""
    wrong = faults(text, source)
    if not wrong:
        return text
    new = plain if plain and not faults(plain, source) else clean(text, source) if asked else rewrite(text, source)
    if new:
        log.info("outlet: said as its conclusion (%s, %s): %s", source, "/".join(wrong), (whole or text)[:300])
        return new
    if asked:
        return text
    quiet.keep(whole or text, source, "process", "outlet", why="no conclusion for him in it: " + "/".join(wrong))
    return None


def gate(text, source: str = "", now=None):
    """The text to push for a line AI Legion sends by itself, or None when it stays off the chat (held.jsonl has it)."""
    kind, plain = getattr(text, "kind", ""), getattr(text, "plain", "")
    if kind == "process":
        quiet.keep(str(text), source, "process", "declared", why="AI Legion's own work, said by its writer")
        return None
    if kind == "message":
        return str(text)
    asked = kind == "ask" or quiet.classify(text)[0] == "told"
    out = str(text) if kind == "result" else quiet.gate(str(text), source, now)
    return check(out, source, plain, asked, str(text)) if out else out


def unwritten(job: dict) -> bool:
    """Is finished JOB without a conclusion to tell him by? One that says nothing does for a step of AI Legion's own only."""
    told = job.get("told") or {}
    return not told or not (told.get("result") or told.get("ask") or own_step(job))


def _step(line: str) -> str:
    """The part of a report LINE that asks him for something, never lost to an id standing in it; "" when it says none."""
    asks = "".join(x for x in quiet.SENTENCE.findall(line) if _asks(x) and not re.search(i18n.heard("patterns.outlet.no_step"), x.strip()))
    said = quiet.smooth(asks, inner=True)
    return said if said and _asks(said) else clean(asks).strip()


def given(job: dict, text: str) -> list:
    """The picture and file lines of finished JOB, from its whole result too: chat TEXT is cut at a length."""
    got = {}
    for l in (text + "\n" + (job.get("result") or "")).splitlines():
        if quiet.MEDIA.match(l):
            got.setdefault(l.strip().split("](", 1)[1].strip("<>) "), l.strip())
    return list(got.values())


def wants(job: dict, text: str) -> str:
    """What only he can do in finished JOB: the writer's line, else the supervisor's, else those of report TEXT."""
    want = str((job.get("told") or {}).get("ask") or "").strip()
    sup = job.get("supervise") or {}
    him = sup.get("verdict") == "need_user"
    if not want and him:
        want = str(((sup.get("rounds") or [{}])[-1]).get("need") or "").strip()
    if not want and unwritten(job):
        want = "\n".join(dict.fromkeys(x for x in quiet.his_steps((job.get("result") or "").splitlines() or text.splitlines()[1:], _step) if x))
    return clean(want) or want or (i18n.t("server.quiet.his_unnamed") if him else "")


def carries(job: dict, text: str) -> bool:
    """Does finished JOB hold something that goes out even with no conclusion: a step of his, a picture or a file?"""
    return bool(job.get("reports") or given(job, text) or wants(job, text))


def report(job: dict, text: str, now=None):
    """The chat text for an ended job: its heading, what he now has, what only he can do, its pictures and files. With
 no conclusion written, his step and the files go out alone and anything else is kept: the report is never quoted."""
    import liveness             # tenthlegion/dispatch on sys.path (ops imports dispatch first)
    if job.get("status") != "done" or liveness.end_reason(job):
        out = quiet.report(job, text, now)
        return check(out, "dispatch", whole=text) if out else out
    told = job.get("told") or {}
    said, want = str(told.get("result") or "").strip(), wants(job, text)
    said = said if not faults(said) else rewrite(said)
    idle = not said or not told.get("changed", True)
    if idle and not want and not job.get("reports") and own_step(job) and not unwritten(job):
        quiet.keep(text, "dispatch", "process", "report", why="nothing changed for him")
        return None
    pics = given(job, text)
    if not said and not want and not pics:
        quiet.keep(text, "dispatch", "process", "unwritten", why="no conclusion could be written, no step of his, no file")
        return None
    log.info("outlet: %s told by its %s", job.get("id"), "conclusion" if said else "step or files only")
    return "\n".join([x for x in (text.splitlines()[0].strip(), said, want) if x] + ([""] + pics if pics else []))


def own_step(job: dict) -> bool:
    """Did AI Legion give JOB out by itself (the overseer, the patrol, a step taken back), not the user in a message?"""
    return bool(job.get("pending_items") or job.get("pending_item") or job.get("standing")
                or re.match(i18n.heard("patterns.outlet.own_step"), job.get("prompt") or ""))
