# SPDX-License-Identifier: MIT
"""What he is working on right now, kept in one place for both voice layers.

One small JSON file (state/voicechat/focus.json): the task (his Timeline ◐ row), the files he works from, the
question pointer ("Paper A Q1.7"), and the materials prepared for the current and next question (original text,
meaning, steps, answer, variants, where in the notes), and the pointer's trail (when each question was reached, read by
core/timeline_voice.py to open and pause his Timeline row). The fast voice (brain.persona) and every turn handed to Tenth Legion
(brain.Brain.send) carry it, so "this question / read the next one" resolve without the user naming paper and number; the prepared
material is Tenth Legion's reference only and is never read out by the voice layers (an English final
answer was read in the middle of his derivation); only Tenth Legion's own 🔊 lines are said. Tenth Legion maintains it with this CLI:

 python3 tenthlegion/voicechat/focus.py show
 python3 tenthlegion/voicechat/focus.py set --task "<task>" --files "a.pdf" "b.md" --question "<paper> Q1.7"
 python3 tenthlegion/voicechat/focus.py material --question "Paper A Q1.7" --part original --text "..."
 python3 tenthlegion/voicechat/focus.py next --question "Paper A Q1.8"
"""
import argparse
import json
import os
import functools
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # `voicechat.prefetch` also when run as a script
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 prompt words in the interface language; recognizers take every pack


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))

PATH = jvhome.state("voicechat", "focus.json")
PARTS = {"original": tuple(i18n.pattern("patterns.voice.focus.part_original").split("|")),
         "meaning": _words("patterns.voice.focus.part_meaning"),
         "steps": _words("patterns.voice.focus.part_steps"),
         "answer": _words("patterns.voice.focus.part_answer"),
         "variants": _words("patterns.voice.focus.part_variants"),
         "where": _words("patterns.voice.focus.part_where")}
NEXT_WORDS = tuple(i18n.pattern("patterns.voice.focus.next_words").split("|"))
# prepared material is the brain's reference, never spoken: kept under REFS, not the old "materials" key, so a listener
# still running pre-f389a3e code (its take read "materials" aloud) finds nothing
REFS, OLD_REFS = "refs", "materials"
CN_NUM = {c: i for i, c in enumerate('\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341')}
POINT = re.compile(i18n.pattern("patterns.voice.focus.point"))                # names Q1.3 without the word "question"
# asked Tenth Legion and still moved the pointer four times
NEXT_ASKED = re.compile(i18n.pattern("patterns.voice.focus.next_asked"))
PART_OF = re.compile(i18n.pattern("patterns.voice.focus.part_of"))


def load(path=PATH):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return migrate(d) if isinstance(d, dict) else {}


def migrate(d):
    """An old writer's "materials" move under REFS, so the old key is never read back or written again."""
    for q, parts in (d.pop(OLD_REFS, None) or {}).items():
        d.setdefault(REFS, {}).setdefault(q, {}).update({k: v for k, v in (parts or {}).items() if v})
    return d


def save(data, path=PATH):
    migrate(data)
    old = load(path)
    for k in ("task", "files", "questions"):        # a write from an empty read once dropped them
        if k not in data and old.get(k):
            data[k] = old[k]
    data["updated"] = time.time()
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return data


def line(data=None):
    """One sentence for a prompt: the task, the files, the question now and next."""
    d = load() if data is None else data
    if not d.get("task") and not d.get("question"):
        return ""
    s = i18n.t("prompts.voice.focus.line_task", v=d.get('task') or i18n.t("prompts.voice.focus.unrecorded"))
    if d.get("files"):
        s += i18n.t("prompts.voice.focus.line_files", join=i18n.t("prompts.voice.focus.list_sep").join(d['files']))
    if d.get("question"):
        s += i18n.t("prompts.voice.focus.line_question", question=d['question'])
    if d.get("next"):
        s += i18n.t("prompts.voice.focus.line_next", next=d['next'])
    return s + i18n.t("prompts.voice.focus.line_end")


ASKS_BACK = re.compile(i18n.pattern("patterns.voice.focus.asks_back"))
READ_VERBS = tuple(i18n.pattern("patterns.voice.focus.read_verbs").split("|"))
READ_ASK = re.compile(i18n.pattern("patterns.voice.focus.read_ask"))    # "read the next question", "read this question aloud"


def part_for(text):
    """Which prepared part his words ask for ('original', 'meaning', …), or None. A yes/no question back to Tenth Legion
 is never a request unless it says read."""
    text = text or ""
    if ASKS_BACK.search(text) and not any(v in text for v in READ_VERBS):
        return None
    if READ_ASK.search(text):
        return "original"
    for part, words in PARTS.items():
        if any(w in (text or "") for w in words):
            return part
    return None


def answer_from(text, data=None, moved=False, context=()):
    """A lookup, never spoken: the prepared material that answers TEXT (current question, or the next one for
 "next question" unless the user's words already MOVED the pointer there), or None when it is not covered or the talk is about
 another question (CONTEXT: the conversation's lines since the pointer last moved)."""
    d = load() if data is None else data
    part = part_for(text)
    if not part:
        return None
    q = d.get("next") if any(w in text for w in NEXT_WORDS) and not moved else d.get("question")
    if off_question(q, text, context, d):
        return None
    return ((d.get(REFS) or {}).get(q) or {}).get(part) or None


def off_question(q, text, context=(), d=None):
    """His words, else the newest line of CONTEXT that names one, are about another question than Q (he was
 on Q3b, the pointer said Q1.2, and "what are the steps?" read Q1.2's steps): a "sub-question b" under a one-line choice
 question, or a named label that resolves elsewhere. Then the prepared material is not read."""
    d = d or {}
    for line in [text or ""] + list(reversed(list(context or []))):
        if PART_OF.search(line) and re.search(r"Q\d+\.\d+$", q or ""):
            return True
        named = [resolve(m, d) for m in POINT.finditer(line)]
        named = [x for x in named if x]
        if named:
            return named[-1] != q
    return False


HEADING = re.compile(r"^#{2,4}\s*<span class=.qid.>([^<]+)</span>\s*(Q[0-9A-Za-z.()]+)", re.M)


def paper(qid):
    """a short year pair is written out, a full one kept."""
    m = re.fullmatch(r"(\d{2})/(\d{2})", qid.strip())
    return f"20{m.group(1)}/{m.group(2)}" if m else qid.strip()


def outline(files):
    """The ordered question labels of the task's answer collection (its `<span class='qid'>` headings), so the
 pointer follows the real numbering (Q1.1-Q1.11, Q2a, Q2b, Q3) instead of guessing."""
    out = []
    for f in files or []:
        try:
            text = Path(f).expanduser().read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        for m in HEADING.finditer(text):
            label = f"{paper(m.group(1))} {m.group(2)}"
            if out and label.startswith(out[-1]) and label != out[-1]:
                out.pop()                       # "Q3" with Q3a / Q3b / Q3c under it: the parts count
            if label not in out:
                out.append(label)
        if out:
            break
    return out


def questions(d):
    return d.get("questions") or []


def cn_int(n):
    """Chinese numeral eleven -> "11", twenty -> "20", "7" / "1.7" kept."""
    if re.fullmatch(r"[0-9.]+", n) or any(c not in CN_NUM for c in n):
        return n
    tens, _, ones = n.partition('\u5341')
    if '\u5341' not in n:
        return str(CN_NUM[n]) if len(n) == 1 else n
    return str((CN_NUM[tens] if tens else 1) * 10 + (CN_NUM[ones] if ones else 0))


def succ(label, d=None):
    """The question after LABEL: the next in the task's outline, else its last number plus one."""
    qs = questions(d or {})
    if label in qs:
        i = qs.index(label)
        return qs[i + 1] if i + 1 < len(qs) else None
    m = list(re.finditer(r"\d+", label or ""))
    if not m:
        return None
    last = m[-1]
    return label[:last.start()] + str(int(last.group()) + 1) + label[last.end():]


def window(d):
    """The questions worth preparing now: the current one and the next two."""
    q = d.get("question")
    n1 = d.get("next") or succ(q, d)
    return [x for x in (q, n1, d.get("next2") or succ(n1, d)) if x]


TRAIL_KEEP_S = 2 * 86400


def mark(d, question):
    """Append (time, question, task) to the pointer's trail, read by core/timeline_voice.py for the Timeline segment."""
    now = time.time()
    trail = [e for e in d.get("trail") or [] if now - e.get("at", 0) < TRAIL_KEEP_S]
    if question and not (trail and trail[-1].get("q") == question and trail[-1].get("task") == d.get("task")):
        trail.append({"at": now, "q": question, "task": d.get("task") or ""})
    d["trail"] = trail[-300:]


def move(question, after=None, data=None, kick=True):
    """Point at QUESTION (next = AFTER or its successor), keep only the window's materials, start preparing it."""
    d = load() if data is None else data
    mark(d, question)
    if not questions(d) and d.get("files"):
        d["questions"] = outline(d["files"])
    d["question"], d["next"] = question, after or succ(question, d)
    d["next2"] = succ(d["next"], d)
    mats = d.get(REFS) or {}
    d[REFS] = {k: v for k, v in mats.items() if k in window(d)}   # keep it small
    save(d)
    if kick:
        from voicechat import prefetch
        prefetch.kick()
    return d


def resolve(m, d):
    """The question label a POINT match names, read against the current one: its paper first ("Q3" on a paper's Q3a is
 Q3a, not an older paper's Q3), "question 4" on Q4a stays on Q4a (not Q1.4), another paper only for a
 label the current paper lacks. None when the number cannot be read."""
    cur = d.get("question") or ""
    head = cur[:cur.upper().rfind("Q")] if "Q" in cur.upper() else ""
    if m.group(1):
        name = re.sub(r"\s+", "", m.group(1)).upper()
    else:
        n = cn_int(m.group(2) or m.group(3))
        if not re.fullmatch(r"\d+(\.\d+)?", n):
            return None
        sub = re.search(r"Q(\d+)\.\d+", cur)
        dotted = [x for x in questions(d) if x.startswith(head) and re.search(rf"Q\d+\.{n}$", x)]
        if "." not in n and re.search(rf"Q{n}[A-Za-z(]", cur):
            return cur
        name = (f"Q{n}" if "." in n else f"Q{sub.group(1)}.{n}" if sub
                else dotted[0][len(head):] if dotted else f"Q{n}")   # from Q2a, "the eleventh question" is Q1.11
    qs = questions(d)
    known = {x.upper(): x for x in qs}
    if (head + name).upper() in known:
        return known[(head + name).upper()]
    family = [x for x in qs if x.startswith(head) and re.fullmatch(rf"{re.escape(name)}[A-Z(].*", x[len(head):].upper())]
    if family:
        return cur if cur in family else family[0]
    return next((x for x in qs if x.upper().endswith(" " + name)), None) or head + name


def point(text, data=None, kick=True):
    """The user's words move the pointer: "next question" to the next question (not when asking whether to go on), "question 7 /
 Q1.7" to that one (read in the current paper). Returns the new label, or None when the words name no question."""
    d = load() if data is None else data
    if not d.get("questions"):                       # an empty or partial read: resolve against the file on disk
        d.update({k: v for k, v in load().items() if k not in d})
    t = text or ""
    m = POINT.search(t)                              # a named question wins: "the next one is question 8" is Q8, not the next one
    if not m and d.get("question") and any(any(w in c for w in NEXT_WORDS) and not NEXT_ASKED.search(c)
                                           for c in re.split('[\uff0c,\u3002\uff1f?\uff01!\uff1b;]', t)):
        q = d.get("next") or succ(d["question"], d)
    elif not m:
        return None
    else:
        q = resolve(m, d)
    if not q or q == d.get("question"):
        return q or None
    move(q, data=d, kick=kick)
    return q


def main(argv=None):
    ap = argparse.ArgumentParser(description="the voice layers' shared focus (task, files, question pointer, materials)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    s = sub.add_parser("set")
    s.add_argument("--task")
    s.add_argument("--files", nargs="*")
    s.add_argument("--question")
    s.add_argument("--next")
    m = sub.add_parser("material")
    m.add_argument("--question", required=True)
    m.add_argument("--part", required=True, choices=sorted(PARTS))
    m.add_argument("--text", required=True)
    n = sub.add_parser("next")
    n.add_argument("--question", required=True, help="the question the pointer moves to")
    n.add_argument("--after", help="the one after it (default: its successor), prepared too")
    a = ap.parse_args(argv)
    d = load()
    if a.cmd == "set":
        for k in ("task", "files", "question", "next"):
            if getattr(a, k) is not None:
                d[k] = getattr(a, k)
        if a.files is not None:
            d["questions"] = outline(a.files)
        if a.question and a.next is None:
            d["next"] = succ(a.question, d)
        if a.question:
            d["next2"] = succ(d.get("next"), d)
            mark(d, a.question)
        save(d)
        if a.question or a.files:
            from voicechat import prefetch
            prefetch.kick()
    elif a.cmd == "material":
        d.setdefault(REFS, {}).setdefault(a.question, {})[a.part] = a.text
        save(d)
    elif a.cmd == "next":
        move(a.question, a.after, d)
    print(json.dumps(load(), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
