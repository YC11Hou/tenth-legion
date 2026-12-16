# SPDX-License-Identifier: MIT
"""Key-step screenshots for errands: the one rule and the one machine check for "show me each step" proofs.

Once the user had a private project file an arrival declaration with a screenshot at every step, then
said this holds for every errand from now on (key steps always need this evidence;,
extending completion proofs and account operations). Until then each dispatch had to ask for screenshots
and the supervisor never checked them.

1. RULE: the paragraph every dispatched job's system note carries (dispatch.SYSTEM_NOTE) and the supervisor prompts.
2. asks(text): the request is an errand done on his behalf through a page or an account (an application, a form, a
 submission, a sign-up, an account change, a booking, a portal send); code / rule work that only talks about
 errands is not one.
3. claims(text): a relay says the errand went through (submitted / submission succeeded / activated / submitted...); git commits are not.
4. lacking(text, root): what the relay's proofs miss: the review page before submitting, the success page, an image
 that does not exist, one kept outside the evidence store, one not registered in its INDEX.md.
 supervise.self_proof sends the job back on any.
5. MAIL_RULE / mail_proof(text) (the supervisor had sent an agent back for a shot of a sent mail's
 window in the Mac Mail app, and that window came up over the user's film): a sent mail is proven by its read-back from
 Sent Items through the mail MCP (isDraft=false, time, recipient); no proof ever needs a native app's window opened.
WeChat sends go out through their own tool with a read-back (sendguard), so they are told the rule but only page errands
are machine-checked.
Python 3.9 compatible (imported by dispatch.py and supervise.py).
"""
from __future__ import annotations

import re
from pathlib import Path
import sys
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz, owner  # noqa: E402 interface language (core/i18n.py)

EVIDENCE = Path(localtz.setting("evidence_home") or jvhome.own_state("evidence")).expanduser()   # chosen in first-run setup


def shown(path=None) -> str:
    """The store as prompts name it: below the checkout relative to it, elsewhere from home."""
    path, top = str(path or EVIDENCE), str(jvhome.WORKSPACE) + "/"
    return path[len(top):] if path.startswith(top) else path.replace(str(Path.home()), "~", 1)


RULE = (
    f"Key-step screenshots for errands: when "
    "the task does something on his behalf through a page, an app or an account (an application, filling in a form, "
    "a submission, a sign-up, a booking, an account operation at a bank / carrier / any site, an outward send), "
    "screenshot every key step: the entry page once open, each page after it is filled, the review page before "
    "submitting, and the success page (or the changed setting / sent item read back). Mask card numbers, PINs and "
    "passwords. Save them in " + str(EVIDENCE) + i18n.t("prompts.proofshot.rule_names")
    + str(EVIDENCE / "INDEX.md") + " (| Date | Item | Proof | Checked |, Proof = the path under evidence/), and "
    "attach them in your final message as `![name](<absolute path>)`, at least the review page before submitting and "
    "the success page. A report that says the errand went through without both is sent back.")

MAIL_RULE = i18n.t("prompts.proofshot.mail_rule")    # goes over any screenshot demand, K-proof-1 / K-proof-2 included

ASK = re.compile(
    i18n.pattern("patterns.proofshot.ask"), re.I)
META = re.compile(i18n.pattern("patterns.proofshot.meta"), re.I)
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|`[^`\n]*`")
GIT = re.compile(i18n.pattern("patterns.proofshot.git"), re.I)
CLAIM = re.compile(
    i18n.pattern("patterns.proofshot.claim"), re.I)
IMAGE = re.compile(r"(?:!\[([^\]]*)\]\(<?([^)>\s]+)>?\))|((?:~|/)[^\s()<>`'\"]+\.(?:png|jpe?g|webp|heic))", re.I)
REVIEW = re.compile(i18n.pattern("patterns.proofshot.review"), re.I)
SUCCESS = re.compile(i18n.pattern("patterns.proofshot.success"),
                     re.I)

MAIL_SENT = re.compile(i18n.pattern("patterns.proofshot.mail_sent"), re.I)
NOT_MAIL = re.compile(i18n.pattern("patterns.proofshot.not_mail"), re.I)
READ_BACK = (re.compile(i18n.pattern("patterns.proofshot.sent_items"), re.I),
             re.compile(r"isDraft[`\"']?\s*(?:[=:\uff1a]|is)\s*`?false", re.I),
             re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), re.compile(r"\b\d{1,2}:\d{2}\b"))


def mail_claim(clause) -> bool:
    """CLAUSE says a mail went out, and nothing else (an application, a form, a payment)."""
    return bool(MAIL_SENT.search(clause)) and not NOT_MAIL.search(clause)


def mail_proof(text, claims=()) -> bool:
    """TEXT proves the mail it says was sent: Sent Items read back with isDraft=false, time and recipient, and every
 claim in it (CLAIMS, the caller's claiming clauses, plus CLAIM's own) is about that mail."""
    body = GIT.sub(" ", text or "")
    if not all(rx.search(body) for rx in READ_BACK):
        return False
    own = [c for c in re.split(r"[\uff0c,\u3002\uff01!\uff1f?\uff1b;\uff1a:\n]", QUOTED.sub(" ", IMAGE.sub(" ", body))) if CLAIM.search(c)]
    said = own + list(claims)
    return all(mail_claim(c) for c in said)


def asks(text) -> bool:
    """The request is an errand done through a page or an account (quoted text ignored; code / rule work excluded)."""
    t = QUOTED.sub(" ", text or "")
    return bool(ASK.search(t)) and not META.search(t)


def claims(text) -> bool:
    """TEXT says the errand went through; a git commit or push is not one."""
    return bool(CLAIM.search(GIT.sub(" ", QUOTED.sub(" ", text or ""))))


def proofs(text) -> list:
    """[(label, Path)] for every image TEXT attaches or names, in order, once each."""
    out, seen = [], set()
    for line in (text or "").splitlines():
        for alt, md, bare in IMAGE.findall(line):
            raw = md or bare
            if not re.search(r"\.(png|jpe?g|webp|heic)$", raw, re.I):
                continue
            p = Path(raw).expanduser()
            if p in seen:
                continue
            seen.add(p)
            own = f"{alt} {p.name}"
            out.append((own if REVIEW.search(own) or SUCCESS.search(own) else f"{own} {line}", p))
    return out


def lacking(text, root=None) -> list:
    """What TEXT's screenshots miss for a submitted errand (empty when complete); ROOT is the evidence store."""
    root = Path(root or EVIDENCE)
    shots = proofs(text)
    if not shots:
        return [i18n.t("prompts.proofshot.none")]
    miss = []
    gone = [p for _, p in shots if not p.is_file()]
    miss += [i18n.t("prompts.proofshot.gone", p=p) for p in gone]
    have = [(label, p) for label, p in shots if p not in gone]
    outside = [p for _, p in have if not _under(p, root)]
    miss += [i18n.t("prompts.proofshot.outside", root=root, p=p) for p in outside]
    index = root / "INDEX.md"
    listed = index.read_text(encoding="utf-8", errors="replace") if index.is_file() else ""
    miss += [i18n.t("prompts.proofshot.unlisted", index=index, name=p.name) for _, p in have if p not in outside and p.name not in listed]
    if not any(REVIEW.search(label) and not SUCCESS.search(label) for label, _ in have):
        miss.append(i18n.t("prompts.proofshot.no_review"))
    if not any(SUCCESS.search(label) for label, _ in have):
        miss.append(i18n.t("prompts.proofshot.no_success"))
    return miss


def _under(p, root) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def missing_line(miss) -> str:
    """One `missing` entry for the supervisor."""
    return (i18n.t("prompts.proofshot.head") + i18n.t("prompts.proofshot.sep").join(miss[:5])
            + i18n.t("prompts.proofshot.tail", EVIDENCE=EVIDENCE))
