# SPDX-License-Identifier: MIT
"""Do it yourself: the one rule for what may be handed to the user, shared by every layer that could leak it.

Three results in a row handed the user work an agent could do: jobhunt held a step "wait for the user to log in to a job portal",
RESEARCH asked the user to log in to two social / business-lookup sites, and a RESEARCH dossier wrote "these sites cannot be scraped by Claude, the user must verify manually",
which AI Legion relayed as "you can check it yourself". Nothing checked for it: the dispatch note itself listed "a login, a
verification code" as his, the supervisor accepted it as need_user, pending / patrol asked him, the chat passed it on.
The rule since: logins, codes, lookups and verification are always the agent's; only what the law
requires of him personally goes to him: face verification, a payment, signing.

1. RULE: the wording every prompt carries (dispatch SYSTEM_NOTE, supervisor verdict, patrol judge, chat prompt).
2. handoffs(text): the sentences of a reply / report that hand such work to him (quoted text is ignored, a sentence
 that names a personal step is not one). The supervisor sends the job back on a hit; the chat holds the reply once.
3. agent_can(step): a leftover step "for him" that an agent can do (a login, a code, a lookup): pending keeps it the
 agent's and brings it back into the session, patrol pushes it, nothing asks him.
4. personal(step): a step only he can do by law (face verification, payment, signing): pending makes it one
 "Zhongyao Shixiang" (Important Items) reminder ahead of its deadline and the job ends there.
5. agent_paperwork(text): a job-application follow-up form (authorization / info-collection form, supplementary
 materials) the agent fills; timeline-plan's write gate (tl_ledger.py) and add_reminder.swift refuse it as a row /
 reminder for the user (a job-application authorization form). CLI: `selfdo.py plan TEXT...` exits 4 on a hit;
 the same CLI also refuses a job event inside a travel window.
6. A login the agent tried that only his own phone / face can pass (scan a QR with his app, approve on his phone,
 re-link a device: blocked.needs_him, and the agent's `BLOCKED:` line) is not a handoff: blocked.py tells him at
 once and keeps an important-matters reminder.
7. A missing macOS permission is the agent's too where this Mac allows it. PERMS (part of
   RULE) says that with SIP off and password-less sudo the agent backs up TCC.db and grants it itself, and that this
 screencapture error on a closed lid (AppleClamshellState) is no permission problem, and a native app's window is
 still captured by tools/wincap.py; handoffs also catches
 "no ... permission" and "you need to enable it in Settings" (perm_claims), agent_can takes such a step back from the user.
8. Testing and acceptance are the agent's too. TESTS (part of RULE) says the
 agent verifies end to end itself (simulator through the real relay, a test device identity on this Mac, its own
 client) and reads real-device evidence only passively from the user's everyday use; handoffs catches "please tap /
 "open it and see if it works / try it / test it for me" (test_asks), agent_can takes "wait for the user to tap / try once" back from the user
 (test_wait), so pending never holds it, patrol and "needs your answer" never put it to the user, the supervisor sends it back.
9. A closed lid is no reason to say a screenshot cannot be taken (
 the chat session claimed a screenshot was impossible with the lid closed without trying a window capture). handoffs catches "cannot screenshot /
 cannot screenshot / lid closed" (capture_claim) unless the sentence names what was tried and its result; the nudge
 points at tenthlegion/tools/wincap.py (one window by ScreenCaptureKit, works with the lid closed).
10. The native app's push is never his step: while a native phone app is paired, a sentence asking him to open
 Safari / add the page to the home screen / allow Web Push (link/pushroute.py wrong_ask) is a handoff in a reply and
 `plan` refuses it as a reminder (exit 4); that app's push is APNs, an agent's continuation once the developer
 account opens.
11. A login his live approval passes is his, and nobody opens it while he is away (the user:
 (00:02-01:41 a phone-bill project refreshed GovID codes while he slept).
 live_login: GovID, a bank app, a scan or approval on his phone; agent_can never calls it an agent's and
 handoffs never sends an agent back for naming it. live_demand: a wish to open, refresh, watch or hand over such a
 code, dropped by supervise and refused by waitguard unless at_hand: he said within two hours that he does it now.
12. What may still reach him at all;
 his held six "needs you personally" reminders: a choice of Bilibili bio, an internal UI fix read as outward, a dead
 process's empty result, whether to build comment / DM sending, what to do with his own browsers' logins, an optional
 GitHub picture; only the avatar he wanted to see). his_part(x) names why a step is his: a payment, a face check or a
 signature (PERSONAL / HIS_OWN), a login only his live approval passes, a fact only he knows (pending HIS_FACT), or
 what he said he looks at himself (HIS_LOOK: his own avatar / portrait); "" for everything else (a choice, whether to
 do it, whether it goes outward, and whether to do an optional step at all), which pending.ask hands to AI Legion to
 decide (pending rule 24), never to him; only AI Legion's own verdict on such a step (`decided`) may come back as his.
13. Whether our own code goes live is never his (at 09:07 the
 going live with two release-gate fixes, commit 33d9074d, offered as a choice): own_code(x) names such a step
 and pending.main_review gives it to AI Legion's main session, which reads the diff and approves and hands it in
 outside the fence. His stay a payment, a face check, a signature, a login only he passes, and what he said he reads
 first (HIS_REVIEW). fence.py's approval rule is untouched: a fenced agent still cannot approve.
14. Nothing AI Legion can finish waits for his nod (2026-12-28: passed
 own_code, which knew no "install", and came back as AI Legion's own `decided` verdict; 11:00 / 11:30 two reminders gave
 him a whole online errand of which one approval was his; ended a reply).
 offers(text, said): work that can be ready now but waits for "just say the word" / "do you want me to…", in replies and job results; whether
 our own code goes live, and a mail he already ordered put to him again, in replies only (SAID given: a fenced agent
 cannot approve). errand(text): a reminder that gives him online clerical work must name his own step in its notes,
 "waiting only on you: <step>", and that step must be his by his_part; `plan` refuses it otherwise (exit 4), and an own_code
 question too. `--judged`: pending.py weighed the step already, these two are skipped.
Python 3.9 compatible (imported by the AI Legion service and by dispatch.py).
"""
from __future__ import annotations

import re

import blocked
import sys
import time
from datetime import datetime
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n, owner  # noqa: E402 interface language (core/i18n.py)

RULE = (
    i18n.t("prompts.selfdo.rule_a") + i18n.t("prompts.selfdo.rule_accounts"))
PERMS = (
    i18n.t("prompts.selfdo.rule_b"))
TESTS = (
    i18n.t("prompts.selfdo.rule_c"))
RULE += PERMS + TESTS

# What only he can do by law; a sentence or step naming one of these is never a handoff.
PERSONAL = re.compile(i18n.pattern("patterns.selfdo.personal"),
                      re.I)
# Work an agent does itself: logins, codes, lookups, verification.
VERB = (("(?:" + i18n.pattern("patterns.selfdo.verb") + ")"))
WHO = ("(?:" + i18n.pattern("patterns.selfdo.who") + ")")
ASK = ("(?:" + i18n.pattern("patterns.selfdo.ask") + ")")
SELF = ("(?:" + i18n.pattern("patterns.selfdo.self") + ")")
GAP = r"[^\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]{0,10}?"
def _rx(key):
    """A pack pattern with its {NAME} pieces filled from this module's fragments."""
    out = i18n.pattern(key)
    for name in re.findall(r"\{([A-Z_]+)\}", out):
        out = out.replace("{" + name + "}", globals()[name])
    return out


HANDOFF = re.compile(
    _rx("patterns.selfdo.handoff") + "|"
    r"\b(please (log|sign) ?in|you (can|could|may|might|should|need to|will need to|have to) (\w+ ){0,2}?"
    r"(log ?in|sign ?in|check|verify|look (it )?up|search|register)|manual(ly)? (verif|check)|"
    r"(the )?user (must|needs? to|should) (verify|check|log ?in|sign ?in))", re.I)
NEGATED = re.compile(i18n.pattern("patterns.selfdo.negated"))
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"|`[^`\n]*`")
SENTENCE = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+")
STEP_VERB = re.compile(VERB, re.I)
MAX_HITS = 5
# A claimed missing macOS permission or a "turn it on in Settings" ask (rule 7): the agent grants it itself.
PRIV = (("(?:" + i18n.pattern("patterns.selfdo.priv") + ")"))
CLAUSE = r"[^\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]"
PERM_CLAIM = re.compile(
    _rx("patterns.selfdo.perm_claim") + "|"
    r"\b(no|missing|lacks?|without|not granted)\b[^.;\n]{0,30}?\b(screen ?recording|screen capture|accessibility|"
    r"full disk access|automation|camera|microphone)\b[^.;\n]{0,15}?permission|"
    r"\b(enable|grant|turn on|allow)\b[^.;\n]{0,40}?\bin System (Settings|Preferences)\b", re.I)
PRIV_WORD = re.compile(PRIV + i18n.pattern("patterns.selfdo.priv_word"), re.I)
# Already fixed, ruled out, or the clamshell diagnosis: the sentence reports, it does not hand anything over.
PERM_DONE = re.compile(i18n.pattern("patterns.selfdo.perm_done"), re.I)
PERM_STEP = re.compile(PRIV + i18n.pattern("patterns.selfdo.perm_step"), re.I)

# Asking the user to test / accept (rule 8): a tap, an open, a try, an install, or "does it work" put to the user.
WHO_ANY = ("(?:" + i18n.pattern("patterns.selfdo.who_any") + ")")
TEST_VERB = (("(?:" + i18n.pattern("patterns.selfdo.test_verb") + ")"))
TEST_QUESTION = ("(?:" + i18n.pattern("patterns.selfdo.test_question") + ")")
TEST_ASK = re.compile(
    _rx("patterns.selfdo.test_ask") + "|"
    r"\b(please|can you|could you|would you)\b[^.;\n]{0,30}?\b(try|test|tap|click|open|launch|install|reinstall|"
    r"reload|refresh)\b|\blet (me|us) know (if|whether) it (works|opens|loads)", re.I)
# Passive evidence from his own next use, or a sentence that reports / restates the rule: not an ask.
TEST_NOT = re.compile(i18n.pattern("patterns.selfdo.test_not"))
# A held step waiting for him to try it once.
TEST_WAIT = re.compile(TEST_ASK.pattern + "|" + _rx("patterns.selfdo.test_wait"), re.I)

# Follow-up paperwork after an application: the agent's, not his.
PAPERWORK = re.compile(i18n.pattern("patterns.selfdo.paperwork"),
                       re.I)
PAPERWORK_WEAK = re.compile(i18n.pattern("patterns.selfdo.paperwork_weak"))
RECRUIT = re.compile(i18n.pattern("patterns.selfdo.recruit"), re.I)
# His own steps are never paperwork, even beside a form word.
HIS_STEP = re.compile(i18n.pattern("patterns.selfdo.his_step"))
# Steps on the user's own identity (e.g. an e-business-license face check + screenshot): only the user can, even inside a background check.
HIS_OWN = re.compile(i18n.pattern("patterns.selfdo.his_own"), re.I)
# Rule 12: a fact only he knows, and what he said he looks at himself (his own avatar / portrait).
HIS_FACT = re.compile(i18n.pattern("patterns.pending.his_fact"), re.I)
HIS_LOOK = re.compile(i18n.pattern("patterns.selfdo.his_look"), re.I)
HIS_DEVICE = re.compile(i18n.pattern("patterns.selfdo.his_device"), re.I)   # his own hands: his phone, a call, in person
HIS_VALUE = re.compile(i18n.pattern("patterns.selfdo.his_value"), re.I)   # a value about him only he can give
OWN_CODE = [re.compile(i18n.heard("patterns.selfdo." + k), re.I) for k in ("code_ship", "code_piece", "code_yes")]     # rule 13
HIS_REVIEW = re.compile(i18n.heard("patterns.selfdo.his_review"), re.I)
CODE_WAIT = re.compile(i18n.heard("patterns.selfdo.code_wait"), re.I)
OPTIONAL = re.compile(i18n.pattern("patterns.selfdo.optional"), re.I)   # whether to do an optional step at all is AI Legion's


# A login or authorization only his live approval passes (GovID, a bank app, a scan with his phone; rule 11), and a
# demand to open, refresh or hand over such a code now.
LIVE = re.compile(i18n.pattern("patterns.selfdo.live"), re.I)
LIVE_OPEN = re.compile(i18n.pattern("patterns.selfdo.live_open"), re.I)
LIVE_NOT = re.compile(i18n.pattern("patterns.selfdo.live_not"), re.I)      # work on the code that opens them, or a ban on it
MERE_ASK = re.compile(i18n.pattern("patterns.selfdo.mere_ask"), re.I)
CAPTCHA = re.compile(i18n.pattern("patterns.selfdo.captcha"), re.I)
PRESENT = re.compile(i18n.pattern("patterns.governor.present"), re.I)
AT_HAND_SEC = 2 * 3600


# Saying a screenshot cannot be taken (rule 9): only after naming what was tried, never because the lid is closed.
CAPTURE_CLAIM = re.compile(i18n.pattern("patterns.selfdo.capture_claim"), re.I)
CAPTURE_OK = re.compile(i18n.pattern("patterns.selfdo.capture_ok"), re.I)

# Rule 14: work held back for his nod, a mail he ordered put to him again, and online errands in a reminder.
_does = lambda *kinds: re.compile(i18n.heard("patterns.selfdo.offer").replace(
    "{DOES}", "|".join(i18n.heard("patterns.selfdo." + k) for k in kinds)), re.I)
OFFER, OFFER_SHIP = _does("prepare"), _does("ship")
OFFER_DONE = re.compile(i18n.heard("patterns.selfdo.offer_done"), re.I)
RESEND = re.compile(i18n.heard("patterns.selfdo.resend"), re.I)
ERRAND = re.compile(i18n.heard("patterns.selfdo.errand"), re.I)
ERRAND_NOT = re.compile(i18n.heard("patterns.selfdo.errand_not"), re.I)
HIS_LINE = re.compile(i18n.heard("patterns.selfdo.his_line"), re.I)
ASKED = re.compile(r"[^\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]?")
DRAFT_BLOCK = re.compile(r"```.*?(?:```|\Z)|^[ \t]*>.*$", re.S | re.M)


def capture_claim(s) -> bool:
    """Sentence S says a screenshot cannot be taken without naming what was tried (rule 9)."""
    return bool(CAPTURE_CLAIM.search(s)) and not CAPTURE_OK.search(s)


def _sentences(text):
    return [s.strip() for s in SENTENCE.findall(QUOTED.sub("", str(text or ""))) if s.strip()]


def perm_claim(s) -> bool:
    """Sentence S claims a missing macOS permission or asks him to turn one on in Settings (rule 7)."""
    if PERM_DONE.search(s) or not PRIV_WORD.search(s):
        return False
    return any(not NEGATED.search(s[:m.start()]) for m in PERM_CLAIM.finditer(s))


def perm_claims(text) -> list:
    """The sentences of TEXT that hand him a macOS permission (at most MAX_HITS)."""
    return [s[:160] for s in _sentences(text) if perm_claim(s)][:MAX_HITS]


def test_ask(s) -> bool:
    """Sentence S asks the user to test or accept something himself (rule 8)."""
    return not TEST_NOT.search(s) and any(not NEGATED.search(s[:m.start()]) for m in TEST_ASK.finditer(s))


def test_asks(text) -> list:
    """The sentences of TEXT that ask him to tap / open / try something to see if it works (at most MAX_HITS)."""
    return [s[:160] for s in _sentences(text) if not PERSONAL.search(s) and test_ask(s)][:MAX_HITS]


def test_wait(x) -> bool:
    """A step (its text, what it waits on, its question) that waits for him to try or test it (rule 8)."""
    text = f"{_step_text(x)} {(x or {}).get('question') or ''}"
    if PERSONAL.search(text) or TEST_NOT.search(f"{(x or {}).get('blocked_on') or ''}"):
        return False
    return any(not NEGATED.search(text[:m.start()]) for m in TEST_WAIT.finditer(text))


def _asked(text) -> list:
    """The sentences of TEXT with their question marks, without quotes, code and drafts laid out for him."""
    return [s.strip() for s in ASKED.findall(QUOTED.sub("", DRAFT_BLOCK.sub("", str(text or "")))) if s.strip()]


def resends(text) -> list:
    """Rule 14: the sentences of TEXT that put a mail to him again before it goes; wrong once he ordered it."""
    return [s[:160] for s in _asked(text) if RESEND.search(s)][:MAX_HITS]


def offers(text, said=None) -> list:
    """Rule 14: the sentences of TEXT that hold work back for his nod (at most MAX_HITS). SAID: his words this turn, given
 for a chat reply only."""
    out, ordered, reads = [], False, bool(HIS_REVIEW.search(str(said or "")))
    if said:
        import mailmode                              # mailmode imports outward, which nothing here needs at import
        ordered = mailmode.order(said) == "send"
    for s in _asked(text):
        if PERSONAL.search(s) or blocked.needs_him(s) or live_login(s) or OFFER_DONE.search(s):
            continue
        ours = said is not None and not reads and (OFFER_SHIP.search(s) or (s[-1] in "\uff1f?" or CODE_WAIT.search(s))
                                                   and own_code({"question": s}))
        if OFFER.search(s) or ours or ordered and RESEND.search(s):
            out.append(s[:160])
        if len(out) >= MAX_HITS:
            break
    return out


def errand(text) -> bool:
    """Rule 14: a reminder TEXT that gives him online clerical work without naming the one step that is his. Its first line is
 the title, which alone says what it is about; the notes explain."""
    t = str(text or "")
    if HIS_STEP.search(t.split("\n")[0]) or ERRAND_NOT.search(t) or not ERRAND.search(t):
        return False
    step = " ".join(g for m in HIS_LINE.finditer(t) for g in m.groups() if g)
    return not (step and his_part({"step": step}))


def handoffs(text, said=None) -> list:
    """The sentences of TEXT that hand the user work an agent could do itself (at most MAX_HITS); SAID as in offers."""
    out = offers(text, said)
    for s in _sentences(blocked.LINE.sub("", str(text or ""))):
        if PERSONAL.search(s) or blocked.needs_him(s) or live_login(s):
            continue
        if any(not NEGATED.search(s[:m.start()]) for m in HANDOFF.finditer(s)) or perm_claim(s) or test_ask(s) \
                or capture_claim(s) or blocked.pushroute.wrong_ask(s):
            out += [s[:160]] if not any(s[:160] in h for h in out) else []
        if len(out) >= MAX_HITS:
            break
    return out[:MAX_HITS]


def _step_text(x) -> str:
    return f"{(x or {}).get('step') or ''} {(x or {}).get('blocked_on') or ''}"


def personal(x) -> bool:
    """A step only the user can do by law (face verification, payment, signing), not a question for him."""
    return bool(PERSONAL.search(_step_text(x))) and not (x.get("question") or x.get("options"))


def live_login(text) -> bool:
    """Rule 11: TEXT is about a login / authorization that only passes while he approves it on his phone or by his face."""
    return bool(LIVE.search(str(text or "")))


def live_demand(text) -> bool:
    """Rule 11: TEXT wants such a code opened, refreshed, watched or handed over: nobody does that while he is away."""
    text = str(text or "")
    return live_login(text) and bool(LIVE_OPEN.search(text)) and not LIVE_NOT.search(text)


def decision(x) -> bool:
    """A step that needs an answer of his: options, or a question that does not merely ask him to pay / sign / scan."""
    q = x.get("question") or ""
    return bool(x.get("options") or q and not (MERE_ASK.search(q) and PERSONAL.search(f"{_step_text(x)} {q}")))


def his_part(x) -> str:
    """Rule 12: why step X (step, blocked_on, question, options) is the user's own ("personal", "login", "fact", "look", "device"),
 "" when AI Legion decides it."""
    x = x or {}
    asked = "\n".join(str(x.get(k) or "") for k in ("step", "question"))
    text = asked + "\n" + str(x.get("blocked_on") or "") + "\n" + "\n".join(map(str, x.get("options") or []))
    if OPTIONAL.search(asked) and not x.get("decided"):
        return ""
    if PERSONAL.search(text) or HIS_OWN.search(text):
        return "personal"
    if live_login(text) or blocked.needs_him(text):
        return "login"
    if HIS_LOOK.search(asked) or HIS_REVIEW.search(asked) and OWN_CODE[1].search(asked):
        return "look"
    if HIS_DEVICE.search(text):
        return "device"
    said = asked + "\n" + str(x.get("blocked_on") or "")      # options name what AI Legion may pick, never what he knows
    return "fact" if HIS_FACT.search(said) or HIS_VALUE.search(said) else ""


def own_code(x) -> bool:
    """Rule 13: step X only asks whether a fix of our own code may be approved, merged or go live."""
    text = "\n".join([str((x or {}).get(k) or "") for k in ("step", "question")] + [str(o) for o in (x or {}).get("options") or []])
    return all(p.search(text) for p in OWN_CODE) and not his_part(x)


def at_hand(job, now=None) -> bool:
    """Rule 11: his own words in JOB's request or follow-ups, at most AT_HAND_SEC old, say he is there to do it now."""
    now = now or time.time()
    rows = [((job or {}).get("created"), (job or {}).get("prompt"))] + [(f.get("at"), f.get("text")) for f in (job or {}).get("followups") or []]
    for at, text in rows:
        if PRESENT.search(str(text or "")):
            try:
                said = datetime.fromisoformat(str(at)).replace(tzinfo=blocked.TZ).timestamp() if at else now
            except ValueError:
                continue
            if now - said <= AT_HAND_SEC:
                return True
    return False


def agent_can(x) -> bool:
    """A step marked as his that an agent does itself: a login, a code, a lookup, a check of facts, a test (rule 8); a
 login his live approval passes is his (rule 11)."""
    if test_wait(x):
        return True
    text = _step_text(x)
    if live_login(text):
        return False
    return bool(STEP_VERB.search(text) or PERM_STEP.search(text)) and not PERSONAL.search(text) and not x.get("options")


def agent_paperwork(text) -> bool:
    """A job-application follow-up form an agent fills itself (authorization / info-collection form, supplementary
 materials): never a row in the user's Timeline or a reminder for the user; the user's own steps (tests, interviews, checking
 agent-filled forms, signing, paying, face / real-name checks and screenshots of his own) are not."""
    t = str(text or "")
    # Signing an online consent is a click on the form, not a contract he signs.
    if PERSONAL.search(re.sub(i18n.pattern("patterns.selfdo.sign_auth"), "", t)) or HIS_STEP.search(t) or HIS_OWN.search(t):
        return False
    return bool(PAPERWORK.search(t) or (PAPERWORK_WEAK.search(t) and RECRUIT.search(t)))


def missing_line(hits) -> str:
    """The supervisor's 'still missing' item for a result that handed such work to him."""
    perm = (i18n.t("prompts.selfdo.perm_line")) if any(perm_claim(h) for h in hits) else ""
    test = (i18n.t("prompts.selfdo.test_line")) \
        if any(test_ask(h) or test_wait({"step": h}) for h in hits) else ""
    push = (i18n.t("prompts.selfdo.sep") + blocked.pushroute.WHY + i18n.t("prompts.selfdo.push_tail")) \
        if any(blocked.pushroute.wrong_ask(h) for h in hits) else ""
    shot = (i18n.t("prompts.selfdo.shot_line")) if any(capture_claim(h) for h in hits) else ""
    offer = i18n.t("prompts.selfdo.offer_line") if any(offers(h) or resends(h) for h in hits) else ""
    return (i18n.t("prompts.selfdo.missing_head") + i18n.t("prompts.selfdo.sep").join(i18n.t("prompts.selfdo.quote", h=h[:60]) for h in hits[:3]) + i18n.t("prompts.selfdo.missing_tail") + perm + test + push + shot + offer)


def chat_nudge(hits, said=None) -> str:
    """The note the chat session gets instead of its reply being sent, once per turn."""
    return (f"[Runtime self-do check: your reply was NOT sent. It hands {owner.ref()} work you or an agent can do yourselves: "
            + " / ".join(i18n.t("prompts.selfdo.quote", h=h[:80]) for h in hits[:3]) + ". " + RULE + i18n.t("prompts.selfdo.nudge_tail")
            + (i18n.t("prompts.selfdo.offer_line") if any(offers(h, said or "") for h in hits) else "")
            + (" A screenshot is never 'impossible' because the lid is closed: run `python3 tenthlegion/tools/wincap.py <App>` "
               "(one window by ScreenCaptureKit, lid closed too, never takes the front; --view / --find / --ocr read its "
               "text) or your browser instance, and show the picture." if any(capture_claim(h) for h in hits) else "")
            + "]")


def main(argv) -> int:
    if not argv or argv[0] != "plan":
        print("usage: selfdo.py plan [--due 'YYYY-MM-DD HH:MM'] [--tz ZONE] [--judged] TEXT...   exit 4 = not a "
              f"row / reminder for {owner.ref()} (agent paperwork, an errand or approval that is AI Legion's, or a job event inside a travel window)")
        return 2
    due = tz = None
    rest = argv[1:]
    while len(rest) >= 2 and rest[0] in ("--due", "--tz"):
        due, tz = (rest[1], tz) if rest[0] == "--due" else (due, rest[1])
        rest = rest[2:]
    judged = "--judged" in rest[:1]
    text = " ".join(rest[judged:])
    if agent_paperwork(text):
        print(f"AGENT {text[:80]}: application follow-up paperwork is the agent's; hand it to jobhunt or drop it")
        return 4
    why = blocked.pushroute.wrong_ask(text)
    if why:
        print(f"NATIVE {text[:80]}: {why} (selfdo rule 10)")
        return 4
    if not judged and not HIS_STEP.search(text.split("\n")[0]) and own_code({"question": text.split("\n")[0]}):
        print(f"OURS {text[:80]}: approving, shipping or installing our own change is AI Legion's: review it, install it, read it back")
        return 4
    if not judged and errand(text):
        print(f"ERRAND {text[:80]}: online clerical work is AI Legion's or an agent's: do it up to the one step only he can take "
              "(payment, face check, signature, a login he approves, a value only he knows), then remind him of that step alone, "
              "with a notes line \u300c\u53ea\u7b49\u4f60\uff1a<that step>\u300d")
        return 4
    import tripjob      #: the reminder gate add_reminder.swift and a project's reminder_add.swift already call
    w = tripjob.refuse(text, due, tz)
    if w:
        print(f"TRIP {tripjob.label(w)}: {text[:80]}: interview / test inside the travel window, no reminder and no "
              f"question for him; move it to after he is back, else let this session pass without replying; not a permanent give-up")
        return 4
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
