# SPDX-License-Identifier: MIT
"""Credential-trial wording gate: no account-login dispatch asks an agent to try credentials.

Once Tenth Legion told an account-login job to list candidate passcodes built a few ways and try them one by
one at a login page. The model's cyber safeguard flagged it, fell the session back to an older model, and the
flagged text kept firing on every later turn: the chat session, spare1 and that job stayed on the fallback all night.
The user asked for the sentence that caused it to be found and handled. So the wording is stopped at the source: a run /
follow whose prompt or three points (background / problem / goal) is about logging in or authenticating an account and asks to
try, enumerate, guess or construct credentials is refused before anything is dispatched. Account logins go only
through his own channel (a face check, a code he types, a saved session).

1. hits(text): labels of the credential-trial wordings TEXT asks for. Quoted text and negated clauses (forbidden / must not /
 never...) are ignored, so a task that only names the ban passes. A clause counts only in an account-login context
 (login / auth / account / password words in the same text), except terms that are credential attacks by
 themselves.
2. refusal(text): why `dispatch.py run` / `follow` refuses, or "". The message never echoes the flagged wording, so
 the refusal itself cannot put it back into the caller's context.
Python 3.9 compatible (imported by dispatch.py).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

_CRED = "(" + i18n.pattern("patterns.credguard.cred") + ")"
_GAP = r"[^\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]{0,14}"
LOGIN = re.compile(i18n.pattern("patterns.credguard.login"), re.I)


def _rx(key):
    """A wording pattern from the language packs with {GAP} / {CRED} filled in."""
    return re.compile(i18n.pattern(key).replace("{GAP}", _GAP).replace("{CRED}", _CRED), re.I)


# (label, pattern, standalone): standalone terms need no separate login context.
WORDING = [
    (i18n.t("server.credguard.brute"), _rx("patterns.credguard.brute"), True),
    (i18n.t("server.credguard.enum"), _rx("patterns.credguard.enum"), False),
    (i18n.t("server.credguard.variant"), _rx("patterns.credguard.variant"), False),
    (i18n.t("server.credguard.trial"), _rx("patterns.credguard.trial"), False),
]
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"|`[^`\n]*`")
CLAUSE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\uff0c,\n]+")
NEGATED = re.compile(i18n.pattern("patterns.credguard.negated"), re.I)


def hits(text) -> list:
    """Labels of the credential-trial wordings TEXT asks for (quoted and negated clauses ignored), each once."""
    plain = QUOTED.sub("", str(text or ""))
    context = bool(LOGIN.search(plain))
    found = []
    for clause in CLAUSE.findall(plain):
        for label, rx, standalone in WORDING:
            m = rx.search(clause)
            if label in found or not m or NEGATED.search(clause[:m.start()]):
                continue
            if standalone or context:
                found.append(label)
    return [label for label, _, _ in WORDING if label in found]


def refusal(text) -> str:
    """Why this dispatch must not go out, or "" when it may."""
    if not hits(text):
        return ""
    return (i18n.t("prompts.credguard.refusal"))
