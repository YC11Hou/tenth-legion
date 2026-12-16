# SPDX-License-Identifier: MIT
"""Spoken brief: the few words Tenth Legion says aloud for a reply on the voice channel; the full text goes to the screen.

Three inputs, one rule: say progress only (who the work went to, how far it is, how long is left), never read
out long text, lists, tables, code, links or paths. Tenth Legion is asked (core/prompts.py, channel Voice) to start a
voice reply with a `🔊 …` line; when it does, that line is the brief. Otherwise an extractive fallback keeps the
opening sentence plus the sentences that carry progress cues, up to MAX_CHARS. Pure stdlib, Python 3.9.
"""
import functools
import re

from core import i18n  # spoken words in the interface language; recognizers take every pack


@functools.lru_cache(maxsize=None)
def _rx(key):
    """The compiled recognizer of KEY over every language pack (packs do not change while running)."""
    return re.compile(i18n.pattern(key))


MAX_CHARS = 60            # about 12 s of Mandarin TTS at the default rate
MORE = i18n.t("server.voice.brief.more")
PENDING = i18n.t("server.voice.brief.pending")     # no reply within the wait of one Siri request
NOTED = i18n.t("server.voice.brief.noted")                                       # the turn ended without anything to say
STILL = i18n.t("server.voice.brief.still")                                # a Siri poll with nothing new yet: he hears Tenth Legion is still on it
# the 🔊 line: it and the lines right below it, up to a blank line or a markdown block (list, table, heading, code,
# **Answer**, a remembered / lesson-recorded line); under the speaker line were never read
BLOCK_STOP = i18n.pattern("patterns.voice.brief.block_stop")
VOICE_LINE = re.compile('^[ \\t>*_-]*\U0001f50a[ \\t:\uff1a]*(.+(?:\\n(?!' + BLOCK_STOP + r")[^\n]*\S[^\n]*)*)$", re.M)
# a brain answer in the Mac conversation is read as its whole 🔊 part: plain paragraphs after blank lines too, up to
# a markdown block; the brief keeps VOICE_LINE
VOICE_PART = re.compile('^[ \\t>*_-]*\U0001f50a[ \\t:\uff1a]*(.+(?:\\n+(?!' + BLOCK_STOP + r")[^\n]*\S[^\n]*)*)$", re.M)
CUES = tuple(i18n.pattern("patterns.voice.brief.cues").split("|"))
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿️‍]")
SENT_END = re.compile('(?<=[\u3002\uff01\uff1f!?\uff1b;])|\\n+|(?<=[a-z0-9)]\\.)\\s+')


def clean(text):
    """Markdown and machine noise out, words in: what a speaker can say (oral turns what is left into speech)."""
    t = re.sub(r"```.*?(```|\Z)", " ", text or "", flags=re.S)
    t = re.sub(r"!\[[^\]\n]*\]\([^)\n]*\)", " ", t)                              # images, rich placeholders
    t = re.sub(r"\[([^\]\n]+)\]\([^)\n]*\)", r"\1", t)                           # links -> their words
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"`([^`\n]*)`", lambda m: "" if re.search(r"[\\=]|--", m.group(1)) else m.group(1), t)
    t = PATH.sub(path_words, t)                                                  # file paths -> the file's name
    t = re.sub(r"^\s*\|.*\|\s*$", " ", t, flags=re.M)                            # table rows
    t = re.sub(r"^\s*([-*_])(?:\s*\1){2,}\s*$", "", t, flags=re.M)               # horizontal rules
    t = re.sub(r"^\s{0,3}(#{1,6}|>)\s+", "", t, flags=re.M)                      # headings, quotes
    t = items(t)                                                                 # list marks -> "first point" / "first,"
    t = re.sub(r"\*\*|__|~~|(?<!\w)[*_](?!\s)|(?<!\s)[*_](?!\w)", "", t)
    t = re.sub(_rx("patterns.voice.brief.report_footer").pattern, "", t, flags=re.M)                # dispatch report footer
    t = EMOJI.sub("", t)
    t = re.sub(r"(?:US)?\$\s?(\d+(?:\.\d+)?)", i18n.t("server.voice.brief.usd"), t)
    return oral(re.sub(r"[ \t]+", " ", t)).strip()


# Spoken form:
# the brain is asked for a spoken script (core/chat.py SPOKEN_SCOPE 6); this is the backstop on the side that speaks,
# so a list mark, an enumeration-comma chain, a bare line or a preference id left in the text is still said as speech.
PATH = re.compile(r"(?<![\w/])(?:~|\.{1,2})?/[\w./@+-]*[\w@+-]/?|(?<![\w/.])[\w.-]+(?:/[\w.@+-]+)+\.[A-Za-z]\w{0,4}\b"
                  r"|(?<![\w/.])[\w-]+(?:\.[\w-]+)*\.(?:py|md|json|js|css|html|txt|pdf|png|jpg|swift|sh|log|csv)\b")
CN_DIGITS = '\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d'
ITEM = re.compile('^([ \\t]*)(?:(\\d{1,2})(?:[.)](?=\\s|$)|[\u3001\uff09])|[\uff08(](\\d{1,2})[)\uff09]|([\u2460-\u2473])|([-*+\u2022\xb7])(?=\\s))[ \\t]*')
INLINE_ITEM = re.compile('([\uff1a:\uff1b;\u3002])[ \\t]*(\\d{1,2})[\u3001.\uff09)](?=[^\\d\\s.\u3001\uff09)])')
PREF_ID = re.compile(i18n.pattern("patterns.voice.brief.pref_id"))
LINE_END = '\u3002\uff01\uff1f!?\uff1b;\uff0c,\uff1a:\u2026.\u3001'
JOINS = tuple(i18n.pattern("patterns.voice.brief.joins").split("|"))


def cn_num(n):
    """1..99 in Chinese numerals (ordinal "point N"), else the digits."""
    if n < 10:
        return CN_DIGITS[n]
    if n < 100:
        return ("" if n < 20 else CN_DIGITS[n // 10]) + '\u5341' + (CN_DIGITS[n % 10] if n % 10 else "")
    return str(n)


def path_words(m):
    """A file path said as its file name: ~/a/project_plan.md -> "a project plan file", a folder -> "... folder"."""
    p = m.group(0)
    seg = [s for s in p.split("/") if s not in ("", "~", ".", "..")]
    if not seg:
        return " "
    name = re.sub(r"\.[A-Za-z]\w{0,4}$", "", seg[-1])
    words = re.sub(r"[_.-]+", " ", name).strip()
    kind = i18n.t("server.voice.brief.folder") if p.endswith("/") else i18n.t("server.voice.brief.file") if name != seg[-1] else ""
    return f" {words} {kind} " if words else " "


def items(text):
    """Markdown list marks said as order words: top-level "1. / - " -> "first point,", nested -> "one is"; a lone bullet
 just loses its mark (nothing to count)."""
    lines, marks = text.split("\n"), []
    for i, line in enumerate(lines):
        m = ITEM.match(line)
        if m:
            level = 1 if len(m.group(1).expandtabs(4)) >= 2 else 0
            n = int(m.group(2) or m.group(3) or 0) or (ord(m.group(4)) - 0x245F if m.group(4) else 0)
            marks.append((i, level, n, m.end()))
    count, runs, last = {}, {}, {}
    for i, level, n, _ in marks:                    # number bullets within each run of same-level items
        if n == 0:
            prev = last.get(level)
            gap = prev is not None and any(lines[j].strip() and not ITEM.match(lines[j])
                                           and len(lines[j]) - len(lines[j].lstrip()) <= (1 if level else 0)
                                           for j in range(prev + 1, i))
            run = runs.get(level) if prev is not None and not gap else None
            if run is None:
                run = runs[level] = [0]
            run[0] += 1
            count[i] = (run, run[0])
        last[level] = i
        if level == 0:
            runs.pop(1, None)
            last.pop(1, None)
    for i, level, n, end in marks:
        if n == 0:
            run, k = count[i]
            n = k if run[0] > 1 else 0
        word = (i18n.t("server.voice.brief.item_top", cn_num=cn_num(n)) if level == 0 else i18n.t("server.voice.brief.item_nested", cn_num=cn_num(n))) if n else ""
        lines[i] = word + lines[i][end:]
    return "\n".join(lines)


def chain(clause):
    """An enumeration-comma chain said with spoken joins: two short items "A and B", three or more "A, B, and also C"; never an enumeration-comma pause."""
    parts = clause.split('\u3001')
    if len(parts) < 2 or any(not p.strip() for p in parts):
        return clause.replace('\u3001', '\uff0c')
    if len(parts) == 2:
        short = all(len(p.strip()) <= 6 for p in parts)
        return parts[0] + (i18n.t("server.voice.brief.and_short") if short else '\uff0c') + parts[1]
    last = parts[-1].lstrip()
    return '\uff0c'.join(parts[:-1]) + ('\uff0c' if last.startswith(JOINS) else i18n.t("server.voice.brief.and_more")) + last


def oral(text):
    """Plain text said as speech: preference ids out, inline ": 1, ...; 2, ..." as order words, enumeration chains joined, and every
 line but the last ending in a stop so it is not run into the next."""
    t = PREF_ID.sub("", text or "")
    t = INLINE_ITEM.sub(lambda m: i18n.t("server.voice.brief.inline_item", group=m.group(1), cn_num=cn_num(int(m.group(2)))), t)
    t = re.sub('[^\uff0c,\u3002\uff01\uff1f!?\uff1b;\uff1a:\\n\uff08\uff09()]+', lambda m: chain(m.group(0)) if '\u3001' in m.group(0) else m.group(0), t)
    lines = [x.rstrip() for x in t.split("\n")]
    last = max([i for i, x in enumerate(lines) if x.strip()] or [-1])
    for i, s in enumerate(lines[:last]):            # the last line's stop is added by whoever says it (brain.say_result)
        if s.strip() and s[-1] not in LINE_END and not re.search(r"[A-Za-z0-9]\.$", s):
            lines[i] = s + '\u3002'
    return "\n".join(lines)


def whole_line(text):
    """The 🔊 line in full (no cap), else the whole reply: what the Doubao fast voice reads for a brain turn (a
 capped brief broke the line at its first full stop and every option after it was lost, a later cap cut at 120)."""
    m = VOICE_PART.search(text or "")
    return "\n".join(once(clean(m.group(1)).split("\n"))).strip() if m else full(text)


def once(parts):
    """Each paragraph / piece of the 🔊 part said once (the same paragraph once came twice in one reply)."""
    seen, out = set(), []
    for p in parts:
        key = re.sub(r"\s+", "", p)
        if not key or key not in seen:
            out.append(p)
        seen.add(key)
    return out


MEMO = re.compile(i18n.pattern("patterns.voice.brief.memo"), re.M)


def memo(text):
    """the reply's "remembered: ... (P...)" / "lesson recorded: ... (L...)" lines, said after the speaker line (ids dropped)."""
    rest = VOICE_PART.sub("", text or "")                 # one inside the 🔊 part is said with it already
    lines = [re.sub('[\uff08(]\\s*[PLG]\\d+[^\uff09)]*[\uff09)]', "", clean(m.group(0))).strip() for m in MEMO.finditer(rest)]
    return '\u3002'.join(x.rstrip('\u3002') for x in lines if x)


def full(text):
    """The whole reply as plain speech (no speaker-marked part, no "remembered" / "lesson recorded" line: memo says those once, they were read twice;
 no markdown, no length cap: Doubao's SayHello read 637 chars whole)."""
    return clean(MEMO.sub("", VOICE_PART.sub("", text or ""))).strip()


def sentences(text):
    return [s.strip(' \uff0c,\u3001') for s in SENT_END.split(clean(text)) if s and len(s.strip(' \uff0c,\u3001\u3002')) > 1]


def cap(s, n=MAX_CHARS):
    """At most N chars, cut at the last clause mark inside the limit, ending in a full stop."""
    s = s.strip()
    if len(s) > n:
        cut = max(s.rfind(p, 0, n) for p in '\u3002\uff01\uff1f\uff1b\uff0c,')
        s = s[:cut] if cut >= n // 3 else s[:n]
    s = s.rstrip(' \uff0c,\u3001\uff1b;\uff1a:')
    return s + ("" if not s or s[-1] in '\u3002\uff01\uff1f!?.' else '\u3002')


def spoken(text, limit=MAX_CHARS):
    """The brief for one reply: Tenth Legion's own 🔊 line if present, else the opening plus progress sentences."""
    m = VOICE_LINE.search(text or "")
    if m:
        return cap(clean(m.group(1)), limit * 2)
    parts = sentences(text)
    if not parts:
        return ""
    whole = '\u3002'.join(p.rstrip('\u3002\uff01\uff1f!?') for p in parts)
    if len(whole) <= limit:
        return cap(whole, limit)
    keep, used = [parts[0]], len(parts[0])
    for p in parts[1:]:
        if any(c in p for c in CUES) and used + len(p) <= limit:
            keep.append(p)
            used += len(p)
    body = cap('\u3002'.join(k.rstrip('\u3002\uff01\uff1f!?') for k in keep), limit)
    return body + MORE


def route_brief(text):
    """The router's notice (core/router.py notice): '-> new <PROJECT> job 3 (...)' -> 'Dispatched to <PROJECT>, job 3.'"""
    out = []
    for line in (text or "").splitlines():
        m = _rx("patterns.voice.brief.route_new").search(line)
        if m:
            out.append(i18n.t("server.voice.brief.route_opened", group=m.group(2), group2=m.group(3)) if m.group(1) == i18n.t("server.voice.brief.opened_word")
                       else i18n.t("server.voice.brief.route_merged", group=m.group(2), group2=m.group(3)))
            continue
        m = _rx("patterns.voice.brief.route_failed").search(line)
        if m:
            out.append(i18n.t("server.voice.brief.send_failed", group=m.group(1)))
        elif i18n.t("server.voice.brief.rerouted_word") in line:
            m = re.search(r"→\s*(.+)$", line)
            out.append(i18n.t("server.voice.brief.rerouted_to", strip=m.group(1).strip()) if m else i18n.t("server.voice.brief.rerouted"))
        elif i18n.t("server.voice.brief.self_word") in line:
            out.append(i18n.t("server.voice.brief.rest_mine"))
    return "".join(out) or spoken(text)


def report_brief(text, job=None):
    """A finished dispatch job (dispatch.report): '<project> job <n> is done' + the result's progress gist."""
    job = job or {}
    m = re.match(r"\s*\S*\s*\[([^\]]+)\]\s*(\S+)", text or "")
    project = job.get("project") or (m.group(1) if m else "")
    word = {"done": i18n.t("server.voice.brief.done"), "failed": i18n.t("server.voice.brief.failed"), "aborted": i18n.t("server.voice.brief.aborted")}.get(job.get("status"))
    if not word and m:
        word = {i18n.t("server.voice.brief.status_done"): i18n.t("server.voice.brief.done"), i18n.t("server.voice.brief.status_failed"): i18n.t("server.voice.brief.failed"), i18n.t("server.voice.brief.status_aborted"): i18n.t("server.voice.brief.aborted")}.get(m.group(2), m.group(2))
    seq = i18n.t("server.voice.brief.seq", seq=job['seq']) if job.get("seq") else ""
    head = i18n.t("server.voice.brief.head", project=project, seq=seq, v=word or i18n.t("server.voice.brief.has_result")) if project else ""
    body = (text or "").split("\n", 1)[1] if "\n" in (text or "") and m else (text or "")
    if i18n.t("server.voice.brief.cut_word") in (text or "") and i18n.t("server.voice.brief.resumed_word") in (text or ""):
        return i18n.t("server.voice.brief.resumed", project=project, seq=seq)
    gist = spoken(body, MAX_CHARS - len(head))
    return head + gist.replace(MORE, "") + (MORE if gist.endswith(MORE) else "")
