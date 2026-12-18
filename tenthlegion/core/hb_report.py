# SPDX-License-Identifier: MIT
"""The Heartbeat report as data: keep the newest round of step replies, and turn its text into cards for the web page.

Pure functions, no I/O (core/heartbeat.py stores the round, web/server.py serves view); the text is the very reply
Discord gets, so the two can never disagree. Parsing is deterministic (no model call) and never drops a line: the
reply is free-form model output, so anything unrecognised lands in a generic card, and the page also shows the source.
"""
import re
from datetime import datetime, timedelta

from . import i18n


def _chars(key):
    """The characters of a punctuation-class pattern key over every language pack."""
    return "".join(dict.fromkeys("".join(i18n.table(c).get(key) or "" for c in i18n.LANGS)))


def _rx(name):
    return i18n.pattern("patterns.hb_report." + name)


EMOJI = "\U0001F000-\U0001FAFF⏩-⏺☀-➿⬀-⯿️‍"
HEAD = re.compile(rf"^\s*(?:\*\*)?\s*([{EMOJI}]+)\s*(.*)$")
BOLD_HEAD = re.compile(r"^\*\*[^*]+\*\*")
BULLET = re.compile(r"^\s*(?:[-•*]|\d+[." + _chars("patterns.hb_report.enum_mark") + r"])\s+(.*)$")
LABELS = i18n.Words({k: "server.hb_report.label." + k
                     for k in ("heartbeat-md", "job-radar", "timeline-ops", "timeline-plan", "hb-audit", "lessons-merge")})
KINDS = [(k, r"whatsapp" if k == "whatsapp" else _rx("kind_" + k))
         for k in ("alert", "arrived", "urgent", "mail", "whatsapp", "imessage", "wechat", "waiting", "calendar", "reminders",
                   "cost", "next")]
_C, _O, _E = _chars("patterns.hb_report.colon"), _chars("patterns.hb_report.paren_open"), _chars("patterns.hb_report.paren_close")


def new_round(started):
    return {"started": started, "steps": []}


def add_step(rnd, name, header, state, text, at, main=False):
    rnd["steps"].append({"name": name, "header": header, "state": state, "text": text or "", "at": at, "main": main})


def merge(prev, rnd, final, at):
    """The file's next content. Only a finished round that produced the message report replaces the whole report;
 a round in progress, or a night round with one maintenance step, updates its own steps and keeps the rest."""
    if final and any(s["main"] and s["text"] for s in rnd["steps"]):
        return {"finished": at, "checked": at, "steps": rnd["steps"]}
    out = dict(prev or {"finished": None, "steps": []})
    said = {s["name"]: s for s in rnd["steps"] if s["text"]}
    out["steps"] = [said.pop(s["name"], s) for s in out["steps"]] + list(said.values())
    if any(s["text"] for s in rnd["steps"]):
        out["finished"] = at
    out["checked"] = at
    return out


def split_item(line):
    """One list line -> {lead, text}: a bold lead-in, or a short label before the first full-width colon."""
    m = re.match(rf"^\*\*(.+?)\*\*\s*[{_C}:]?\s*(.*)$", line, re.S)
    if m and m.group(2):
        return {"lead": m.group(1).rstrip(_C + ": "), "text": m.group(2)}
    cut = line.find(_C)
    if 0 < cut <= 24 and not re.search(_rx("fullstop"), line[:cut]) and "*" not in line[:cut]:
        return {"lead": line[:cut], "text": line[cut + 1:].strip()}
    return {"lead": None, "text": line}


def split_head(rest):
    """Heading text after the emoji -> (title, note, inline body); the template and the model's variations all land here."""
    t = rest.replace("**", "").strip()
    m = re.match(rf"^([^{_C}:{_O}(]+?)\s*[{_O}(](.+?)[{_E})]\s*[{_C}:]?\s*(.*)$", t)
    if m:
        return m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    m = re.match(rf"^((?:[^{_C}:]|(?<=\d):(?=\d))+?)\s*(?!(?<=\d):\d)[{_C}:]\s*(.*)$", t)   # the colon inside 22:00 is no label
    if m:
        return m.group(1).strip(), None, m.group(2).strip()
    return t.rstrip(_C + ":"), None, ""


def kind_of(emoji, title):
    if "⏱" in emoji:
        return "next"
    if "⚠" in emoji:
        return "alert"
    return next((k for k, rx in KINDS if re.search(rx, title, re.I)), "other")


def parse(text):
    """A message report -> (title, sent-at, sections). Sections keep source order; every source line ends up in one."""
    title, when, sections, cur, gap = None, None, [], None, True
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            gap = True
            continue
        head, bold = HEAD.match(s), gap and BOLD_HEAD.match(s) and not BULLET.match(s)
        if head and title is None and not sections and re.search(_rx("report"), head.group(2)):
            m = re.search(r"\d{1,2}:\d{2}", head.group(2))
            title, when = re.sub(r"[\s\[" + _chars("patterns.hb_report.title_open") + r"(]*\d.*$", "", head.group(2).replace("**", "")).strip(), m and m.group(0)
        elif head or bold:
            emoji, rest = (head.group(1), head.group(2)) if head else ("", s)
            if "⏱" in emoji:
                rest = i18n.t("server.hb_report.next_prefix") + re.sub(
                    r"^\s*\d{1,2}:\d{2}\s*[" + _chars("patterns.hb_report.bar") + r"|]\s*(" + _rx("next_lead") + r")?", "", rest)
            name, note, inline = split_head(rest)
            kind = kind_of(emoji, name)
            if kind == "other" and name.endswith(tuple(_chars("patterns.hb_report.fullstop"))):     # a bold sentence is text, not a heading
                name, inline = i18n.t("server.hb_report.summary"), name
            cur = {"kind": kind, "title": name, "note": note, "body": [inline] if inline else [], "items": []}
            sections.append(cur)
        else:
            if cur is None:
                cur = {"kind": "other", "title": i18n.t("server.hb_report.other"), "note": None, "body": [], "items": []}
                sections.append(cur)
            b = BULLET.match(s)
            if b:
                cur["items"].append(split_item(b.group(1)))
            else:
                cur["body"].append(s)
        gap = False
    for c in sections:
        c["body"] = "\n".join(c["body"])
    return title, when, sections


def parse_step(text):
    """A maintenance step's reply -> what to read (lead), its to-do list (todos), and the working notes (detail)."""
    lead, todos, detail = [], [], []
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        lines = [x for x in block.splitlines() if x.strip()]
        if not lines:
            continue
        if re.search(_rx("todo"), lines[0]) and len(lines) > 1 and all(BULLET.match(x) for x in lines[1:]):
            todos += [split_item(BULLET.match(x).group(1)) for x in lines[1:]]
        elif "|" in lines[0] and len(lines) > 2 or all(re.match(_rx("stage"), x) for x in lines):
            if lead and re.fullmatch(r"\*\*[^*\n]+\*\*", lead[-1].strip()):
                detail.append(lead.pop())        # a heading follows its table, not left stranded
            detail.append(block)
        else:
            lead.append(block)
    # A long reply stays one glance: its conclusion and anything addressed to the user; the rest folds into the notes.
    keep = [b for i, b in enumerate(lead) if i == 0 or re.search(r"(?:" + _rx("for_you") + r")|⚠", b)] if len(lead) > 2 else lead
    return {"lead": keep, "todos": todos, "detail": [b for b in lead if b not in keep] + detail}


def label(step):
    return LABELS.get(step["name"]) or re.sub(rf"[{EMOJI}]", "", step.get("header") or step["name"]).split(_O)[0].strip()


def state_of(raw):
    return "error" if raw.startswith("error") else "skipped" if raw.startswith("skipped") else "silent" if raw == "silent" else "ok"


def next_run(hb, now):
    """When the next round starts: the next multiple of every_minutes past the hour, moved out of the quiet hours."""
    every = hb.get("every_minutes", 60)
    start, end = hb.get("quiet_hours", [0, 6])
    t = now.replace(minute=0, second=0, microsecond=0)
    while t <= now:
        t += timedelta(minutes=every)
    while start <= t.hour <= end:
        t += timedelta(minutes=every)
    return t


def stats(sections, cards):
    find = lambda kind: next((s for s in sections if s["kind"] == kind), None)
    mail, rem = find("mail"), find("reminders")
    count = re.search(r"(\d+)\s*(?:" + _rx("mail_count") + r")", (mail or {}).get("note") or "") if mail else None
    added = None if not rem else len(rem["items"]) or (0 if re.match(r"\s*(" + _rx("none") + r")", rem["body"]) else 1)
    return {"urgent": sum(len(s["items"]) for s in sections if s["kind"] == "urgent"), "todos": sum(len(c["todos"]) for c in cards),
            "reminders": added, "mail": int(count.group(1)) if count else None}


def wall(iso, tz):
    """A stored aware stamp on the wall clock TZ (a round written before a zone switch keeps its old offset)."""
    d = datetime.fromisoformat(iso)
    return d.astimezone(tz).isoformat() if d.tzinfo else iso


def view(raw, hb, now):
    """The JSON the page renders. RAW = the stored report (or None), HB = config heartbeat block, NOW = aware datetime
 on the user's wall clock (core/localtz.py): next / finished / card times and `today` are all read on it."""
    tz = now.tzinfo
    out = {"next": next_run(hb, now).isoformat(), "tz": getattr(tz, "key", None), "report": None}
    if not raw or not raw.get("steps"):
        return out
    main = next((s for s in raw["steps"] if s["main"]), None)
    title, when, sections = parse(main["text"]) if main else (None, None, [])
    cards = [{"name": s["name"], "label": label(s), "at": wall(s["at"], tz), "state": state_of(s["state"]), **parse_step(s["text"])}
             for s in raw["steps"] if s["text"] and not s["main"]]
    checked = datetime.fromisoformat(raw.get("checked") or raw["finished"])
    start, end = hb.get("quiet_hours", [0, 6])
    finished = wall(raw["finished"], tz)
    out["report"] = {"finished": finished, "today": finished[:10] == now.date().isoformat(), "title": title or i18n.t("server.hb_report.title"), "when": when, "sections": sections, "cards": cards,
                     "steps": [{"label": label(s), "state": state_of(s["state"])} for s in raw["steps"]],
                     "stats": stats(sections, cards), "source": main["text"] if main else "",
                     "stale": not start <= now.hour <= end and now - checked > timedelta(minutes=hb.get("every_minutes", 60) + 20)}
    return out
