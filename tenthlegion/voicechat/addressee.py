# SPDX-License-Identifier: MIT
"""Who his words are for.

Once he retold to someone nearby what a third person had said; the voice lane answered it and read on,
and only got a goodbye ~10 s later, the stale
answer kept playing meanwhile. Three pure rules, no model, no clock (Brain in brain.py applies them):

1. disowns(text): his new words say the last answer was not for him
 or is wrong. -> ("aside" | "wrong", the rest of his words). The answer's unsaid part is
 void at once and nothing brings it back; the rest is handled like any turn ("wrong" sends the whole turn on).
2. aside(text): high precision only (never swallow a turn meant for Tenth Legion): he retells a third
 party's words to people who heard them with him, or talks to the people present,
with no request, no question to Tenth Legion and no Tenth Legion word. Such a turn is held, not sent.
3. recalls(text): "why aren't you talking" / "I was talking to you": a held aside turn was for Tenth Legion after all, send it now.
"""
import functools
import re

from core import i18n  # recognizers take every language pack


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


PUNCT = '\uff0c,\u3002.\uff01!\uff1f?\u3001 ~\u2026\uff1a:\uff1b;\u201c\u201d"\'\u300c\u300d\uff08\uff09()'
SPLIT = re.compile('[\uff0c,\u3002.\uff01!\uff1f?\uff1b;\\n]+')
NAME = re.compile(i18n.pattern("patterns.voice.addressee.name"))

# phrases saying the user was not talking to Tenth Legion, never "didn't I tell you" (a complaint to Tenth Legion)
NOT_YOU = re.compile(i18n.pattern("patterns.voice.addressee.not_you"))
OTHERS = i18n.pattern("patterns.voice.addressee.others")
TO_OTHERS = re.compile(i18n.pattern("patterns.voice.addressee.to_others_head") + OTHERS + i18n.pattern("patterns.voice.addressee.to_others_tail"))
NONE_OF_YOURS = re.compile(i18n.pattern("patterns.voice.addressee.none_of_yours"))
WRONG = re.compile(i18n.pattern("patterns.voice.addressee.wrong"))
END = i18n.pattern("patterns.voice.addressee.end")   # the phrase ends its clause: a sentence that merely contains the phrase mid-clause is not one
OPENING = 2                # a disowning is in the first clauses of his turn
LEAD = re.compile(i18n.pattern("patterns.voice.addressee.lead"))

RETOLD = re.compile(i18n.pattern("patterns.voice.addressee.retold"))
TO_GROUP = re.compile(i18n.pattern("patterns.voice.addressee.to_group"))
FOR_TENTHLEGION = re.compile(i18n.pattern("patterns.voice.addressee.for_tenthlegion"))

RECALL = re.compile(i18n.pattern("patterns.voice.addressee.recall"))


def core(text):
    return "".join(ch for ch in (text or "") if ch not in PUNCT)


def clauses(text):
    return [c for c in (core(x) for x in SPLIT.split(text or "")) if c]


def disowns(text):
    """("aside" | "wrong", REST) when his words void the last answer, else None. REST: his other clauses, in order.
 Only words that open his turn count: a long turn that quotes such a
 phrase is not a disowning."""
    kind, rest, n = None, [], 0
    for c in clauses(NAME.sub("", text or "")):
        if not LEAD.sub("", c) and not WRONG.match(c) and kind is None and not rest:
            continue                                # a leading "no," in front of it
        n += 1
        if n <= OPENING and len(c) <= 16 and any(re.search(r.pattern + END, c) for r in (NOT_YOU, TO_OTHERS, NONE_OF_YOURS)):
            kind = "aside"
        elif n <= OPENING and WRONG.match(c):
            kind = kind or "wrong"
            rest.append(c)
        else:
            rest.append(c)
    if kind is None:
        return None
    return kind, '\uff0c'.join(rest) + ('\u3002' if rest else "")


def aside(text, last_bot=""):
    """Why TEXT reads as talk to the people around him, or "" (then it is for Tenth Legion, the default)."""
    t = text or ""
    if not t or NAME.search(t) or FOR_TENTHLEGION.search(t) or (last_bot or "").rstrip().endswith(('\uff1f', "?")):
        return ""
    if any(q in t for q in _words("patterns.voice.addressee.ask_marks")):
        return ""
    if RETOLD.search(core(t)):
        return "retells to the people with him what someone told them"
    if TO_GROUP.match(t.strip()):
        return "talks to the people present"
    return ""


def recalls(text):
    """He says Tenth Legion should have answered (a held aside turn was for it)."""
    return bool(RECALL.search(core(NAME.sub("", text or ""))))
