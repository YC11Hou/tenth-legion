# SPDX-License-Identifier: MIT
"""Pending tail steps: what a finished job left undone is kept, watched and brought back until it is done.

Why: a job built a file the user asked to have sent over a chat app and ended with "cannot send, paste it
yourself"; later another job fixed the chat app's permission and added file sending, saying "it can be sent
after the session restarts". Nobody went back to send it until the user asked: supervise.py judged each
job on its own turn; the step one job could not finish and another job unblocked fell between them.

1. Capture: the supervisor's verdict on a job's last turn also lists its leftover steps (supervise.VERDICT_SCHEMA
 `leftover`: the step, who can do it, what it waits on). When the job ends, the service's dispatch watcher stores
 each as an item under state/dispatch/pending/ (disk, so a service restart forgets nothing) and says so in the report.
2. Watch: whenever another job ends, one small judge call (only while items are open) reads its request and result
 and says which open items it unblocked (the tool / permission / fix they waited on now exists) and which it
 already did itself (so nothing is done twice). An item that waits on nothing and that an agent may do (including a
 send he already asked for) is ready at once.
3. Bring back: a ready item goes back into its own job's session (dispatch.follow), told what cleared and to check
 first that nobody did it meanwhile; the chat gets one line. When that continuation ends, the item is done if the
 verdict is done, else it is reopened with the new blocker; after MAX_TRIES returns it is marked stuck and reported.
4. Route: only steps an agent will take
 up by itself (waiting on a tool, a fix, a time) are held. A step only he can do (a decision, a phone setting, a
 call, a payment) is never held: it is asked in the chat (ask, recorded in asks.json) and the report gets one
 line. A step the evidence shows already done is closed at once. Open "user" items stored before this rule are
 migrated the same way on the next tick.
5. Settle every return: three items went back in one tick, the first started a
 continuation and the other two joined it as follow-ups; the job kept only the last item's id, so when it ended done
 only that one was settled and the other two stayed "resumed" (shown as "taken back into the original session" beside the new job of
 the same number). Now a job settles every item that points at it (resumed_as, or its pending_items list); with
 several, each takes the leftover that restates it (MATCH) and the rest are new steps. Every tick, sweep settles a
 resumed item whose job ended without settling it (or follows the continuation that took its session over), and
 resumed items get no panel row of their own (rule 10).
6. Ask the user: an application needed a personal detail only the user knows; the
 verdict stored the step as who=agent with blocked_on "waiting for the user to provide a value", so it only sat on the panel.
 Now a step whose step / blocked_on waits on the user himself is "user"
 whatever the verdict said (leftovers, and migrate for items already held).
7. Ask in chat, once, and remind: a step only he can do (a payment, a
 face check, a signature, a login he approves, a decision) ends its job at once. ask records it in asks.json; take_asks
 puts the records of one job into one "Zhongyao Shixiang" (Important Items) reminder (remind_him: what, where, the deadline, ringing ahead of it and by
 day, blocked.plan_due) unless one on the same matter stands already (same_matter), and tells the chat once, in the
 morning when it is night. A write that fails is tried again; one the reminder gates refuse (a trip's interview, agent
 paperwork) is not. Once he did it or answered, closed_reminders tells remindcheck.py, which deletes it.
8. A standing round's own steps are not held: jobhunt's application line /
 standing-line rounds left retry / chase / re-check items, each already written into the project's own
 deferred-tasks ledger and taken up by the line's next round (it restarts within minutes, standing.py), so holding them
 here only doubled the line's own queue on the panel. capture now says one line for an agent step of a standing
 round (its `standing` mark) and holds nothing; a step for the user is still asked (rule 7).
9. AI Legion's own duty is done at once, never held: a project recorded that
 an accepted interview left a reminder-note edit marked "needs AI Legion to rebuild"
 (an agent may only add / delete reminders); it sat on the panel as held until he saw it. A step that is AI Legion's own
 duty is who="tenthlegion"
 (the verdict says so, or TENTHLEGION_DUTY backstops it): capture stores it as status "duty" (never on the panel), and the
 dispatch watcher runs AI Legion itself on it in the workspace right away (dispatch.pending_duties: claim_duties ->
 duty_request -> finish_duty); the chat gets one line with the result (duty_notices). Only a duty step that waits on an
 outside condition (waits_outside) is held, and once cleared it goes to AI Legion, not back into the agent's session.
 If AI Legion finds it needs the user it is asked (rule 7); if it fails it stops as stuck with the reason.
10. One topic, one row: a job waiting for him to enable USB debugging left 4 steps, stored as 4 open items and 4
 panel rows; another job added 2 more, and when its session was continued its open items stayed beside the live
 continuation, 7 rows for one topic. Now sweep marks an open agent item whose job was continued as resumed into the
 latest continuation (that session is doing it; silent), and panel_rows shows one row per source job ("N steps in all")
 for open / stuck items only: a resumed item is already on the panel as the live job it went back into.
11. Hold only a wait that something will clear:
 a lookup was answered from the published facts, yet a sentence about confirming once a later announcement is published was held, and
 jobhunt's "if the contact still has not replied by a date, check the other portal instead" too; neither waited on anyone. A step is held only while it waits on
 another agent / job adding a tool, fix, result or resource within the day (a reply from someone outside is not
 such a wait, rule 15); a step on the user doing something is asked (rule 7). A step that only waits for a date to come or for information to be published later (time_only: the
 blocker names a date / announcement and nothing that will answer or be built) is not held: the chat gets one line,
 the project's own patrol or next job takes it up then, and only a concrete deadline (a deadline word + a day) becomes a
 AI Legion duty to add an important-items reminder. A lookup reported from what is known now is done, not a leftover
 (supervise VERDICT_SYSTEM). settle and migrate release such items the same way.
 Onboarding papers: a project held "check the contract terms once the formal contract is issued" blocked on "waiting for the other side to issue it",
 which only arrives at onboarding; no date word, so time_only missed it, and a held item is pushed by
 the patrol, which can send an agent to ask HR for it. A step that waits for a document the other side only hands over
 at onboarding / formal signing (labour contract, NDA, non-compete, onboarding papers), or for onboarding itself
 (onboard_doc), is time-only too: not held, never a reminder duty, and its line says nobody asks the company for it;
 at most the project notes it in its own ledger (supervise VERDICT_SYSTEM says the same to the verdict).
12. Self-do: jobhunt held "Deng ta denglu Guopin" (wait for him to log in to Guopin) and RESEARCH asked him to log in to two lookup sites. A step
 marked as his that an agent can do itself (a login, a code, a lookup: selfdo.agent_can) is never his: leftovers keeps
 it the agent's with nothing to wait on, so it goes straight back into its session, migrate clears such a held item the
 same way, and waits_on_him no longer counts it. What used to follow here, opening the entry to his own step first and a
 row in his Timeline (2026-11-21), ended with rule 7: codes opened for him at night were dead before he saw them
 (a phone-bill project). migrate turns such an old item into his reminder.
13. A channel only he can unblock: a step that is a login the agent already tried
 and that needs his own phone or face (scan a QR with his app, approve on his phone, re-link a device:
 blocked.needs_him) is neither held nor sent back to the agent (rule 12 would loop it) nor asked: leftovers marks
 it who="block", capture / settle / migrate report it to blocked.py, which tells him once and makes a
 "Zhongyao Shixiang" (Important Items) reminder (deleted once the channel works again). When the same job also leaves a step of his, the login he
 approves is written into that one reminder instead: it is opened only when he says he does it now.
14. Never bring back what only his word may start:
 a project's held step "after sending is enabled, resume the outreach line and run one real send" (another project's checklist's
 wording) was judged unblocked and went back into the project's session while another project was asking the user whether to resume
 the line; the project lifted the pause and sent messages on its own. Now hold_back,
 run on every tick before anything goes back: (a) an agent step that is a real outward send or resumes a paused line
 (outward.gated) is never brought back by itself: it is asked once in the chat ("shall I pick it up now?"; the user's answer reaches
 the job's session the usual way) and leaves the hold; (b) a step on a matter he has an unanswered question about
 (asks.json, put within ANSWER_HOURS: the same job, the job that cleared it, or the same topic) waits for his answer
 (`waits_answer`, one line), and ready keeps both back. resume_text tells the agent the same rule.
15. Never hold a wait on someone outside: a job left "wait for the other side's reply; follow up once in the same thread if no reply by a date" blocked on "wait for their reply (at the latest
 follow-up)", and it was held because a reply counted as a wait something will clear.
 Now a step that waits on a reply or an act from someone outside (HR, a company, a school, a landlord, customer
 service; with or without "follow up if no reply by some date": external_wait) is never held, whoever it was given to: capture
 says one line (the project's own standing line / patrol follows it, and follows up if nothing comes), settle
 releases a returned item whose new blocker is one, and migrate releases such open, stuck or resumed items already
 held. A wait on the user is still asked (rule 7), a wait on another agent / job still held (patrol rule 11).
16. What he already handed to AI Legion is done, not held:
 the user said that once three conditions are met AI Legion sends some files over a chat app;
 the project confirmed the conditions, yet the verdict's leftover "AI Legion, per the user's words ... send the files"
 was stored as an agent's held step and kept back (rule 14 b) until the user
 asked again. A step that names AI Legion as the doer and cites his words, whose job's request or follow-ups really carry
 the user's own words from within AUTH_HOURS of its end that hand it to AI Legion ("you do it", or an explicit
 instruction) and share the step's matter, and that waits on nothing of his (authorized) is
 AI Legion's (who "tenthlegion", kind "authorized", his words kept on it): with nothing blocking it is a duty run at once
 (rule 9; duty_request tells AI Legion to check the condition and that nobody did it already, then do only that; the
 run gets the MCP servers the step needs, dispatch.run_duty), the report gets one "not held" line; still blocked by
 another job, it is held and, once cleared, goes to AI Legion. A send rule 14 gates still needs his explicit words.
17. Closed only on a verified done (after an "all tasks done" claim once rested on a half-loaded
 page): a held step is closed as done (settle, the judge's apply_verdicts) only when the job's result passes
 donecheck.verify, the completion gate shared with supervise, blocked and the chat reply; otherwise it stays open,
 `unproven` saying why, and comes back like any open step.
18. Hold only a wait on another agent's delivery:
 a project held "download and archive a document before an account is closed" blocked on "the document is
 not issued" for two days; rules 11 and 15 missed it (no date word in the blocker, no reply). Now a
 step is held only when it waits on nothing (it goes back at once) or its blocker names an agent / job delivery
 (agent_wait: AGENT_WORK, DELIVERY or a registered project's name). Any other blocker (an outside event, a date, the
 other side's act, a document not issued yet: outside) and every time-only step of rule 11 except onboarding papers
 and a concrete deadline is never held and never lost: later.route turns it into a persistent timed dispatch into its
 own project at the expected date (check first, then do), or, with no date, a start condition the Initiative planner
 reads every plan. capture, settle and migrate route the same way; the same matter is never scheduled twice.
19. Read live before asking (see blocked.py rule 12): a step for the user is put to the user only after
 the matter's live sources are read again at that moment (take_asks -> still_his -> livecheck.settled): his own words
 or a later agent of the same session saying it was done mark it settled and it is not sent. A question still waits
 for his answer. Its reminder is made after the same reading, so a step already done gets none. One sentence settles
 one question (2026-12-17: one about another matter closed four, livecheck rule 5); a record closed wrongly goes
 back with `dispatch.py pending reopen ID --why`.
20. No trip interview put to the user: a step that asks the user to decide an interview /
 test inside a travel window (tripjob.asks) is never asked; ask returns the rule as the report line instead.
21. No wait for the user to try it (a step was held waiting for the user to tap a PDF on the phone): a step that waits for the user to tap, open, try or test
 something (selfdo.test_wait, selfdo rule 8) is the agent's with nothing to wait on: leftovers and migrate clear
 its blocked_on and prefix it with SELF_TEST, so it goes straight back into its session to be verified there
 (simulator through the real relay, a test device identity, passive logs of his everyday use); never asked.
22. Superseded by the other side's reply: a vendor's
 support answered an open case by mail, yet a held step (a message to the same vendor on another channel,
 stuck at that channel's login) stayed held. When core/inboxwatch.py hands a message back to the project whose matter
 it answers (dispatch/echo.py), supersede drops that project's open / stuck held steps from the matched jobs that
 are blocked on something and name the matter (a case number, the sender's address or organisation): the reply
 replaces the route they wait on. Steps of other projects, other jobs or other matters stay as they are.

23. A choice on a matter he left to AI Legion (the ledger held
 a choice already left to the program must not be asked again). ask, which every question passes, looks at the user's
 words up (overseer view.entrusted): the choice becomes a duty item of kind `entrusted`. AI Legion itself decides by the
 agent's advice and the standing rules and goes on in the same session by follow; the outward gate stays, whether his
 words cover such a step is AI Legion's call, never the agent's. Still his: a payment, a face check, a signature, a fact only
 he knows, a paused line, what AI Legion hands back (`decided`), and the same question a third time (TRUST_MAX).
24. Only his own part reaches him; his
 held six "needs you personally" reminders, five of them a choice, an internal step or a dead job's empty result).
 takeover, run by ask and capture before anything is recorded for him: a step that is the empty result of a
 process that broke off is carried on by liveness / the patrol (one line, nothing for him); a promotion step that
 would send something other than the Bilibili / X video is dropped, never sent nor asked (outward.promo_never); every
 step selfdo.his_part does not name his (payment, face check, signature, a login only he approves, a fact only he
 knows, his own avatar) becomes a duty item of kind `decide` (or `entrusted`, rule 23): AI Legion decides it by the
 standing rules, hands it back by follow and writes the reason into the ledger. What AI Legion itself hands back
 (`decided`) is his only when it is no outward choice. remind_all makes no reminder for a record that is not his
 (`not_his`), whatever path stored it. The Bilibili / X video itself (posting, which one, editing its description;
 outward.promo_video) is a `decide` item with `release` platforms: AI Legion decides and sends it through the release gate
 (release.py check / register / go), never with --no-outward and never asks him (rule 24 d, same words).
25. Not started is not held: a step of a job whose ledger matter waits for his schedule (overseer
 ledger.notyet, `cli.py next ID notyet`) is no held step: capture keeps none for it (one line says so), ready brings
 none back, the panel and `pending list` do not count it, the patrol leaves it. His own part (payment, face, signature)
 still goes to him as before.
26. No wait for an AI: a step of an
 agent or AI Legion that waits for a backend's quota, rate limit or free slot has nothing to wait on. leftovers and
 migrate clear its blocked_on and prefix it with NOW_ON, so it goes back at once on the AI in use, never timed or held.
 The same for AI Legion's own recheck, device acceptance or look after a night run that only waits for its hour (OWN_ON;
 what can be done is done now, the rest goes into that job's own acceptance as not
 verified. Once per job: what it still leaves after that is a start condition (later.py 3), so it neither loops nor is lost.
27. Our own code going live is AI Legion's main session's: main_review, run
 by takeover before anything is recorded for him, puts it on the ledger matter as `next` of who tenthlegion (read the
 diff, approve and hand in outside the fence), also when AI Legion's own step handed it back as `decided`.
29. A wait is a wait only while something outside will clear it (six
 matters stood as "waiting on external conditions" on steps AI Legion or an agent could do at once): real_wait tells the overseer whether an
 open step still waits. It does not once its blocker only says who may run it (the fence, the main session), names a
 time that has passed, or has stood for HOLD_MAX_S (rule 11: within the day). The overseer then plans the matter afresh,
 is shown the step (lapsed), and hand_on closes it, so it is never done twice. A step the fence refused is no wait
 either, but it stays held and no other route runs it: AI Legion's own run outside the fence is told to leave it alone.
28. A WeChat send he ordered always has a sender: no agent may send, so leftovers
 makes that step AI Legion's whoever the verdict gave it to, and capture adds it when the verdict left it out. It waits,
 untried, while his words close the screen, and is off once he takes it back.

Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

import blocked
import donecheck
import later
import livecheck
import outward
import remindcheck
import selfdo
import tripjob
import wechatguard
from blocked import localtz  # the user's local zone (core/localtz.py), one import path
from core import steady
from core import outlet  # what each line is for him, said where it is written
from blocked import i18n, owner  # interface language (core/i18n.py) of the chat lines

TZ = localtz.STORE
HOLD_MAX_S = 24 * 3600         # rule 29
MAX_TRIES = int(os.environ.get("PENDING_MAX_TRIES") or 2)
RETRY_SEC = 300             # a failed unblock check is retried at most this often (the judge may be down)
REMIND_LIST = localtz.setting("reminders_list", "AI Legion")   # the Reminders list (config `reminders_list`)
ASK_DEDUPE_DAYS = 7         # the same question is not asked again within this many days
ANSWER_HOURS = 12           # a follow of the user's into a job asked within this many hours answers that question
REMIND_DIR = Path(__file__).resolve().parents[2] / "skills" / "reminders-date"
MATCH = 0.6                 # step-text similarity at which a leftover restates one of several items a job took back
TOPIC_CHARS = 6             # a shared run this long (normalized) puts a held step on the matter of a question (rule 14)
OPEN = ("open", "resumed")
# A step that waits on the user himself (his answer, a value, a decision, his login): only he can do it.
WAITS_ON_HIM = re.compile(i18n.pattern("patterns.pending.waits_on_him"), re.I)
ASKING = re.compile(i18n.pattern("patterns.pending.asking"))   # a blocker that asks him for an answer
CHOICE, HIS_FACT = re.compile(i18n.pattern("patterns.pending.choice"), re.I), re.compile(i18n.pattern("patterns.pending.his_fact"), re.I)      # rule 23
WAITS_CHOICE = re.compile(i18n.pattern("patterns.pending.waits_choice"), re.I)
TRUST_MAX, TRUST_MARK = 2, "\U0001f9ed"
MAX_OPTIONS = 12
SHOWN = ("open", "stuck")      # resumed items show as the live job they went back into (rule 10)
# AI Legion's own duty (rule 9): its reminders, and its four writable Notes folders; code / page work is never duty.
TENTHLEGION_DUTY = re.compile(i18n.pattern("patterns.pending.tenthlegion_duty"), re.I)
NOT_DUTY = re.compile(i18n.pattern("patterns.pending.not_duty"), re.I)
OUTSIDE = re.compile(i18n.pattern("patterns.pending.outside"))
NOT_OUTSIDE = re.compile(i18n.pattern("patterns.pending.not_outside"), re.I)
# Rule 11: a blocker that is only a date / a later publication, and one that something will clear (tool, result, reply).
WHEN = re.compile(i18n.pattern("patterns.pending.when"))
FENCED = re.compile(i18n.pattern("patterns.pending.fenced"), re.I)      # rule 29: who may run it, no condition
NAMED_TIME = re.compile(r"(20\d\d-\d\d-\d\d)(?:[ T](\d\d:\d\d))?")
CLEARS = re.compile(i18n.pattern("patterns.pending.clears"), re.I)
# Rule 11 onboarding papers: issued by the other side only at onboarding / formal signing, or onboarding itself.
_PAPER = ("(?:" + i18n.pattern("patterns.pending.paper") + ")")
_ISSUE = ("(?:" + i18n.pattern("patterns.pending.issue") + ")")
ONBOARD_PAPER = re.compile(_ISSUE + r"[^\uff0c\u3002\uff1b,]{0,8}" + _PAPER + "|" + _PAPER + r"[^\uff0c\u3002\uff1b,]{0,8}" + _ISSUE)
ONBOARD_WHEN = re.compile(i18n.pattern("patterns.pending.onboard_when"))
# Rule 15: a wait on someone outside (a reply or an act), and the agent work that makes a wait one an agent clears.
_REPLY = (("(?:" + i18n.pattern("patterns.pending.reply") + ")"))
EXT_WAIT = re.compile(i18n.pattern("patterns.pending.ext_wait").replace("{REPLY}", _REPLY), re.I)
EXT_STEP = re.compile(i18n.pattern("patterns.pending.ext_step"))
AGENT_WORK = re.compile(i18n.pattern("patterns.pending.agent_work"), re.I)
# Rule 18: a blocker that is another agent's / job's delivery (with AGENT_WORK or a registered project's name).
DELIVERY = re.compile(i18n.pattern("patterns.pending.delivery"), re.I)
OTHER_SIDE = re.compile(i18n.pattern("patterns.pending.other_side"), re.I)   # the outside side's own system / document / act
HUMAN = re.compile(i18n.pattern("patterns.pending.human"), re.I)   # his / a person's act: other rules
DATE_STEP = re.compile(i18n.pattern("patterns.pending.date_step"))
DEADLINE = re.compile(i18n.pattern("patterns.pending.deadline"), re.I)
DAY = re.compile(i18n.pattern("patterns.pending.day"))
# Rule 16: a step that names AI Legion as its doer and cites the user's words; his own quoted words in a job's request.
TENTHLEGION_DOER = re.compile(i18n.pattern("patterns.pending.tenthlegion_doer"), re.I)
CITES = re.compile(i18n.pattern("patterns.pending.cites"), re.I)
QUOTE = re.compile(i18n.pattern("patterns.pending.quote"))
ASSIGN = re.compile(i18n.pattern("patterns.pending.assign"), re.I)   # his words handing it to AI Legion
RUN_CHARS = 2               # shared run that puts his words on the step's matter
AUTH_HOURS = 12             # his words this long before a job ended still count as tonight's (rule 16)
DUTY_STALE_SEC = 1200       # a duty claimed this long ago with no result (the service restarted) is run again
GATED_EXIT = (3, 4)         # add_reminder.swift refused it by a rule (abandoned company, agent paperwork, a trip's interview)
DONE_DAYS = 7               # a reminder he ticked off or removed this lately answers the same matter
AMOUNT = re.compile(r"(?:[$\uffe5\u00a5]|USD|SGD|RMB|CNY)\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*\.\d{2}(?!\d)", re.I)
BRACKET = re.compile(r"\s*[\uff08(][^\uff08\uff09()]*[\uff09)]")
SAME_RUN, SAME_PAIRS = 8, 0.6   # shared run / share of word pairs at which two texts are one matter
DUTY_SCHEMA = {
    "type": "object",
    "properties": {"outcome": {"type": "string", "enum": ["done", "needs_him", "failed"]}, "result": {"type": "string"},
                   "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}, "told": {"type": "string"}},
    "required": ["outcome", "result", "question", "options", "told"],
}

UNBLOCK_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"}, "state": {"type": "string", "enum": ["unblocked", "done", "still"]},
        "why": {"type": "string"}}, "required": ["id", "state", "why"]}}},
    "required": ["items"],
}
UNBLOCK_SYSTEM = owner.fill("""You help AI Legion, <NAME>'s assistant, keep track of steps that dispatched jobs left unfinished.
You get the open items (each: the step, the job it came from, what it waits on) and one job that has just ended
(its project, request and final result). For every item answer:
- "done": the ended job itself already did this step (e.g. it sent the very file to the very person). Never let a
  step be done twice.
- "unblocked": the ended job removed what the item waits on (built or fixed the tool, granted the permission, produced
  the file, finished the work it depended on), so the step can now be done.
- "still": anything else, including when unsure.
"why": one short Chinese sentence citing the ended job's result. Answer with JSON only.""")


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


def home(state) -> Path:
    return Path(state) / "pending"


def save(state, it):
    p = home(state) / f"{it['id']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(it, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def load(state, pid) -> dict:
    return json.loads((home(state) / f"{pid}.json").read_text(encoding="utf-8"))


_ITEMS_CACHE: dict = {}     # path -> ((mtime_ns, size), marshal bytes); the panel once re-read every item every 2 s
ITEMS_RESCAN_S = 1.0        # save replaces files, which moves the folder's mtime; an in-place edit shows after this
_LOOK = threading.local()   #.kept of the running one_look block: folder -> (its mtime_ns, when listed, listing)


@contextlib.contextmanager
def one_look():
    """Within this block, on this thread, items looks at the files again only when the folder changed or ITEMS_RESCAN_S
 passed: a round of the watcher or the overseer asks 11 to 26 times, ~800 stats each (2026-12-22)."""
    if getattr(_LOOK, "kept", None) is not None:
        yield
        return
    _LOOK.kept = {}
    try:
        yield
    finally:
        _LOOK.kept = None


def items(state, statuses=OPEN) -> list:
    """Items whose status is in STATUSES; unchanged files come from a stat-keyed cache, each call gets fresh copies."""
    import marshal
    return [marshal.loads(raw) for st, raw in _listed(str(home(state))) if statuses is None or st in statuses]


def _listed(folder) -> list:
    """[(status, marshal bytes)] of every item in FOLDER by name; only changed files are parsed. Read-only, shared."""
    import marshal
    out, now, kept = [], time.monotonic(), getattr(_LOOK, "kept", None)
    try:
        moved = os.stat(folder).st_mtime_ns     # taken before the files: a write meanwhile is seen next time
        hit = kept.get(folder) if kept else None
        if hit and hit[0] == moved and now - hit[1] < ITEMS_RESCAN_S:
            return hit[2]
        with os.scandir(folder) as d:
            ents = sorted((e for e in d if e.name.startswith("P") and e.name.endswith(".json")), key=lambda e: e.name)
    except OSError:
        return []
    for e in ents:
        try:
            st = e.stat()
            sig, hit = (st.st_mtime_ns, st.st_size), _ITEMS_CACHE.get(e.path)
            if hit is None or hit[0] != sig:
                it = json.loads(Path(e.path).read_text(encoding="utf-8"))
                hit = _ITEMS_CACHE[e.path] = (sig, marshal.dumps(it), it.get("status"))
            out.append((hit[2], hit[1]))
        except (OSError, ValueError):
            continue
    if kept is not None:
        kept[folder] = (moved, now, out)
    return out


def retry(state, add=None, every=None) -> list:
    """Job ids whose unblock check failed (judge error): ADD one, or take them all once EVERY seconds have passed."""
    p = home(state) / "retry.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {"ids": [], "at": 0}
    if not add and (not rec["ids"] or time.time() - rec["at"] < (RETRY_SEC if every is None else every)):
        return []
    p.parent.mkdir(parents=True, exist_ok=True)
    new = {"ids": sorted(set(rec["ids"] + [add])), "at": time.time()} if add else {"ids": [], "at": time.time()}
    p.write_text(json.dumps(new), encoding="utf-8")
    return [] if add else rec["ids"]


def waits_on_him(x) -> bool:
    """Whether a step (its text or what it is blocked on) waits on the user himself; a login / code / lookup never does."""
    return bool(WAITS_ON_HIM.search(f"{x.get('step') or ''} {x.get('blocked_on') or ''}")) and not selfdo.agent_can(x)


def is_duty(x) -> bool:
    """Whether a step is AI Legion's own duty (reminders, Timeline notes), not project work."""
    text = f"{x.get('step') or ''} {x.get('blocked_on') or ''}"
    return bool(TENTHLEGION_DUTY.search(text)) and not NOT_DUTY.search(text)


def waits_outside(x) -> bool:
    """Whether a duty step waits on an outside condition (a date fixed, a reply), not on who may do it."""
    b = x.get("blocked_on") or ""
    return bool(OUTSIDE.search(b)) and not NOT_OUTSIDE.search(b)


def onboard_doc(x) -> bool:
    """Rule 11: a step waiting for papers the other side only issues at onboarding / formal signing, or for onboarding."""
    b, step = x.get("blocked_on") or "", x.get("step") or ""
    text = f"{step} {b}"
    return bool(ONBOARD_PAPER.search(text)) or bool(ONBOARD_WHEN.search(text)) and not CLEARS.search(b)


def time_only(x) -> bool:
    """Rule 11: a step that only waits for a date or a later publication, with nothing that will answer or be built."""
    b, step = x.get("blocked_on") or "", x.get("step") or ""
    if x.get("depends_on"):
        return False
    if onboard_doc(x):
        return True
    if b:
        return bool(WHEN.search(b)) and not CLEARS.search(b)
    return bool(DATE_STEP.search(step)) and not CLEARS.search(step.split(i18n.pattern("patterns.pending.still_not"))[0])


def real_wait(it, now=None) -> str:
    """Rule 29: "queued" (it goes back by itself), "wait" (something outside it will clear it), "" (nobody will)."""
    now, b = now or time.time(), it.get("blocked_on") or ""
    if it.get("status") in ("resumed", "duty", "doing"):
        return "queued"
    if it.get("waits_answer") or it.get("depends_on") or gated(it):
        return "wait"
    if not b.strip():
        return "queued"
    if FENCED.search(b):
        return ""
    named = [stamp(f"{d[0]}T{d[1] or '23:59'}:00") for d in NAMED_TIME.findall(b)]
    if named:                                       # its own time decides, however long ago it was held
        return "wait" if max(named) > now else ""
    born = stamp(it.get("created") or it.get("at") or "")
    return "" if born and now - born > HOLD_MAX_S else "wait"


def backed(it, now=None) -> bool:
    """Rule 29: the wait of IT stands on something on record: his answer or word, the step before it, a time still to come.
 Any other is only what an agent wrote as it left; standstill.py has the main session look at it."""
    named = [stamp(f"{d[0]}T{d[1] or '23:59'}:00") for d in NAMED_TIME.findall(it.get("blocked_on") or "")]
    return bool(it.get("waits_answer") or it.get("depends_on") or gated(it) or max(named, default=0) > (now or time.time()))


def lapsed(state, jobs, now=None) -> list:
    """Rule 29: the open steps of JOBS that nothing will clear any more."""
    return [it for it in items(state, ("open",)) if set(jobs) & set([it.get("job")] + list(it.get("from_jobs") or []))
            and not real_wait(it, now)]


def fenced(it) -> bool:
    """The fence refused this step; only a way approved for it may run it, never AI Legion itself in the agent's place."""
    return bool(FENCED.search(it.get("blocked_on") or ""))


def hand_on(state, rows, by) -> None:
    """Rule 29: ROWS went into the overseer's next plan BY; closed here so that they never come back a second time."""
    for it in rows:
        it.update(status="dropped", closed=now_iso(), closed_by=by)
        save(state, it)


def external_wait(x) -> bool:
    """Rule 15: a step that waits on a reply or an act from someone outside (HR, a company, a landlord, support), not on
 the user (asked, rule 7) nor on another agent / job (held)."""
    b, step = x.get("blocked_on") or "", x.get("step") or ""
    if WAITS_ON_HIM.search(f"{step} {b}"):
        return False
    if not b and not EXT_STEP.search(step):     # no blocker: only a step that itself says it waits
        return False
    text = b or step
    return bool(EXT_WAIT.search(text)) and not AGENT_WORK.search(text)


def _projects() -> list:
    try:
        import registry
        return [p["name"] for p in registry.projects() if len(p.get("name") or "") >= 3]
    except Exception:       # noqa: BLE001 no registry (tests): the word lists decide alone
        return []


def agent_wait(x) -> bool:
    """Rule 18: whether step X waits only on another agent / job delivering (or on nothing, so it goes back at once)."""
    b = x.get("blocked_on") or ""
    if x.get("depends_on") or not b.strip():
        return True
    if AGENT_WORK.search(b):
        return True
    if OTHER_SIDE.search(b):
        return False
    return bool(DELIVERY.search(b)) or any(n.lower() in b.lower() for n in _projects())


def outside(x) -> bool:
    """Rule 18: a step an agent / AI Legion would hold that waits on the outside world (an event, a date, the other side's
 act, a document not issued yet), not on another agent, the user or a step of his own."""
    if x.get("who") in ("user", "block", "done") or x.get("kind") == "authorized":
        return False
    if HUMAN.search(x.get("blocked_on") or "") or selfdo.agent_can(x):
        return False
    return not waits_on_him(x) and not agent_wait(x)


def defer(state, job, x, pid="") -> str:
    """Rule 18: route a future action waiting on the outside world to a timed dispatch or a start condition (later.py)."""
    try:
        return outlet.process(later.route(state, x, job, pid)[2])
    except Exception as e:      # noqa: BLE001 a failed schedule still keeps the step as a start condition
        row = later.remember(state, x, job, pid)
        return outlet.process(i18n.t("server.pending.defer_failed", step=x['step'][:120], error=e, project=row['project'], id=row['id']))


def _at(v):
    try:
        return datetime.fromisoformat(str(v or "")).replace(tzinfo=TZ)
    except ValueError:
        return None


def his_words(job) -> list:
    """Rule 16: the user's own quoted words in JOB's request and follow-ups, said within AUTH_HOURS of its end."""
    end = _at(job.get("finished")) or datetime.now(TZ)
    texts = [(job.get("created"), job.get("prompt"))] + [(f.get("at"), f.get("text")) for f in job.get("followups") or []]
    out = []
    for at, text in texts:
        when = _at(at)
        if when is None or end - when <= timedelta(hours=AUTH_HOURS):
            out += [" ".join(w.split()) for w in QUOTE.findall(str(text or "")) if w.strip()]
    return out


def stamp(v) -> float:
    at = _at(v)
    return at.timestamp() if at else 0.0


def said_at(job, words) -> float:
    """When JOB was handed WORDS (record time), its start when no part of it holds them."""
    parts = [(job.get("created"), job.get("prompt"))] + [(f.get("at"), f.get("text")) for f in job.get("followups") or []]
    at = [_at(a) for a, text in parts if any(w in " ".join(str(text or "").split()) for w in words)] or [_at(job.get("created"))]
    return max((a.timestamp() for a in at if a), default=0.0)


def authorized(x, job) -> list:
    """Rule 16: his words that hand step X to AI Legion, when X names AI Legion as its doer, cites them, is not code work and
 waits on nothing of his; [] otherwise. A send rule 14 gates needs one of them to be an explicit instruction."""
    step = x.get("step") or ""
    if NOT_DUTY.search(step) or waits_on_him(x):
        return []
    if not (TENTHLEGION_DOER.search(step) and CITES.search(step)):
        return []
    explicit = lambda w: outward.explicit(w) or wechatguard.order(w)
    words = [w for w in his_words(job or {}) if (ASSIGN.search(w) or explicit(w)) and _shares(w, step)]
    if words and outward.gated(step) and not any(explicit(w) for w in words):
        return []
    return words


def _shares(a, b) -> bool:
    """Whether his words A and step B share a run of RUN_CHARS (normalized): the words are about this step."""
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b)).size >= RUN_CHARS


def authorized_line(x) -> str:
    said = i18n.t("prompts.pending.quote_join").join(x.get("his_words") or [])[:80]
    return i18n.t("server.pending.authorized", step=x['step'][:120], said=said)


def choice(x) -> bool:
    """Rule 23: X is a choice AI Legion can make for him, not something only he can do or know."""
    text = "\n".join(str(x.get(k) or "") for k in ("step", "question", "blocked_on")) + "\n" + "\n".join(map(str, x.get("options") or []))
    if selfdo.PERSONAL.search(text) or selfdo.HIS_OWN.search(text) or selfdo.live_login(text) or HIS_FACT.search(text) \
            or outward.PAUSED_LABEL in outward.gated(text):
        return False
    return bool(len(x.get("options") or []) > 1 or CHOICE.search(text))


def entrust(state, job, x) -> str:
    """Rule 23: X as AI Legion's own duty when he left the choices of its matter to AI Legion; the chat line, '' when it is his."""
    if x.get("decided") or not choice(x):
        return ""
    key = norm(x.get("question") or x["step"])
    was = [it for it in items(state, None) if it.get("kind") == "entrusted" and norm(it.get("question") or it["step"]) == key]
    if len(was) >= TRUST_MAX:
        return ""
    try:
        import dispatch
        from overseer import ledger, view
        it = view.entrusted(dispatch, job)
        said = ledger.trusted(it) if it else ""
    except Exception:                                # noqa: BLE001 (no ledger to read: the question is his)
        return ""
    if not said:
        return ""
    line = i18n.t("server.pending.entrusted", mark=TRUST_MARK, what=(x.get("question") or x["step"])[:120], said=said[:60])
    if any(job.get("id") in (w.get("from_jobs") or []) for w in was):
        return line
    new_item(state, {"project": "tenthlegion-workspace", **job}, dict({k: x.get(k) for k in ("step", "question", "blocked_on", "after")},
             options=list(x.get("options") or []), who="tenthlegion", kind="entrusted", matter=it["id"], his_words=[said]), "duty")
    return line


P223_WORDS = "server.pending.p223_words"


def _text(x) -> str:
    return "\n".join(str(x.get(k) or "") for k in ("step", "question", "blocked_on")) + "\n" + "\n".join(map(str, x.get("options") or []))


def _matter_of(job) -> str:
    """Rule 24: the open ledger matter JOB (or the chain it came from) belongs to, "" when none."""
    try:
        import dispatch
        from overseer import ledger, view
        ids = view.roots(dispatch, dispatch.read_job(job["id"]))
        return next((it["id"] for it in ledger.items() if not it.get("closed") and (it["id"] in ids or ids & set(it["jobs"]))), "")
    except Exception:                                # noqa: BLE001 (no job record, no ledger: the decision is logged by worklog)
        return ""


def notyet_of(job_id, its=None) -> str:
    """Rule 25: the ledger matter that has not started yet (his own future plan) JOB_ID belongs to, "" when none. ITS:
 waiting already read by a caller that asks for many jobs."""
    try:
        import dispatch
        from overseer import view
        its = waiting() if its is None else its
        if not its:
            return ""
        ids = view.roots(dispatch, dispatch.read_job(job_id))
        return next((it["id"] for it in its if it["id"] in ids or ids & set(it["jobs"])), "")
    except Exception:                                # noqa: BLE001 (no ledger, no record: held as before)
        return ""


def waiting() -> list:
    """The matters that have not started yet. Reads index.json first, so nothing more is opened while none waits."""
    try:
        from overseer import ledger
        rows = (ledger.read_json(ledger.home() / "index.json") or {}).get("rows") or []
        return [it for it in (ledger.load(r["id"]) for r in rows if r.get("status") == "notyet") if ledger.notyet(it)]
    except Exception:                                # noqa: BLE001 (no ledger: nothing waits)
        return []


def decide(state, job, x, release=None) -> str:
    """Rule 24: X as AI Legion's own duty of kind `decide`; the chat line. RELEASE: the platforms of the Bilibili / X
 video he allowed, sent by AI Legion through the release gate (rule 24 d)."""
    what = (x.get("question") or x["step"])[:120]
    line = i18n.t("server.pending.release", mark=TRUST_MARK, what=what, places=" / ".join(release)) if release else \
        i18n.t("server.pending.decide", mark=TRUST_MARK, what=what)
    key = norm(x.get("question") or x["step"])
    was = [it for it in items(state, None) if it.get("kind") in ("entrusted", "decide") and norm(it.get("question") or it["step"]) == key]
    if any(job.get("id") in (w.get("from_jobs") or []) for w in was):
        return line
    if len(was) >= TRUST_MAX:
        return i18n.t("server.pending.decide_again", mark=TRUST_MARK, what=what, n=len(was))
    new_item(state, {"project": "tenthlegion-workspace", **job}, dict({k: x.get(k) for k in ("step", "question", "blocked_on", "after")},
             options=list(x.get("options") or []), who="tenthlegion", kind="decide", matter=_matter_of(job),
             his_words=[i18n.t("server.pending.p223_video_words" if release else P223_WORDS)], **({"release": list(release)} if release else {})), "duty")
    return line


def asked_back(job) -> bool:
    """Rule 24: whether his latest word on the matter of JOB takes its choices back, so they stay his."""
    mid = _matter_of(job)
    if not mid:
        return False
    try:
        from overseer import ledger
        said = ledger.load(mid).get("said") or []
    except Exception:                                # noqa: BLE001 (no ledger: nothing taken back)
        return False
    for s in sorted(said, key=lambda s: s["at"], reverse=True):
        if re.search(i18n.pattern("patterns.overseer.trusts_not"), s["words"]):
            return True
        if re.search(i18n.pattern("patterns.overseer.trusts"), s["words"]):
            return False
    return False


OWN_PROJECTS = ("tenthlegion-workspace", "mcps")        # AI Legion's own code; another project's release is decided by rule 24


def reads_first(job) -> bool:
    """Rule 27: whether he said about the matter of JOB that he looks at the change himself before it goes live."""
    mid = _matter_of(job)
    if not mid:
        return False
    from overseer import ledger
    return any(selfdo.HIS_REVIEW.search(s["words"]) for s in ledger.load(mid)["said"])


def main_review(job, x) -> bool:
    """Rule 27: X, whether our own code goes live, becomes the next step of AI Legion's main session in its ledger matter."""
    if job.get("project") not in OWN_PROJECTS or not selfdo.own_code(x):
        return False
    mid = _matter_of(job)
    if not mid or reads_first(job):                  # no matter to keep it on: rule 24 decides it
        return False
    from overseer import ledger
    ledger.update(mid, lambda m: m.update(next=ledger.main_step(_text(x))), "our own code, not his: the main session reads the diff")
    return True


def ours_again(it, ans, job=None) -> bool:
    """AI Legion put approving / installing our own change back to him: no answer. The duty runs again, unless he reads
 it first or main_review has a matter to keep it on."""
    job = job or {"id": it.get("job"), "project": it.get("project")}
    x = {"step": it.get("step"), "question": ans.get("question"), "options": ans.get("options")}
    return ans.get("outcome") == "needs_him" and selfdo.own_code(x) and not reads_first(job) and not asked_back(job) \
        and not (_matter_of(job) and job.get("project") in OWN_PROJECTS)


def takeover(state, job, x) -> str:
    """Rule 24: the chat line when step X does not go to the user (carried on, dropped, or decided by AI Legion); '' when it is his."""
    text, what = _text(x), (x.get("question") or x.get("step") or "")[:120]
    if i18n.t("server.dispatch.gone") in text:
        return i18n.t("server.pending.gone", mark=TRUST_MARK, what=what)
    if outward.promo_never(text) and not selfdo.PERSONAL.search(text):
        return i18n.t("server.pending.promo_never", mark=TRUST_MARK, what=what)
    if selfdo.his_part(x) or asked_back(job) or selfdo.own_code(x) and reads_first(job):
        return ""
    if main_review(job, x):
        return i18n.t("server.pending.own_code", mark=TRUST_MARK, what=what)
    places = outward.promo_video(text)
    if places:
        return decide(state, job, x, release=places)
    if x.get("decided"):
        return i18n.t("server.pending.decide_held", mark=TRUST_MARK, what=what, why=(x.get("blocked_on") or "")[:80]) \
            if outward.gated(text) or selfdo.own_code(x) else ""
    return entrust(state, job, x) or decide(state, job, x)


def his_record(r) -> bool:
    """Rule 24: whether ask record R may become a reminder (his own part, or AI Legion's own verdict that is no outward choice)."""
    if r.get("his") or selfdo.his_part(r):              # "his" = what ask judged when it stored R
        return True
    return bool(r.get("decided")) and not selfdo.own_code(r) and not outward.gated(_text(r)) and not outward.promo_never(_text(r))


def lead(lines) -> tuple:
    """(the lines that go above a report, because they say who answers its question; the rest)."""
    return [l for l in lines if l.startswith(TRUST_MARK)], [l for l in lines if not l.startswith(TRUST_MARK)]


def external_line(project, x) -> str:
    return outlet.process(i18n.t("server.pending.external", step=x['step'], project=project))


def deadline_duty(x):
    """Rule 11: a time-only step with a concrete deadline day becomes AI Legion's reminder duty; None otherwise."""
    text = f"{x.get('step') or ''} {x.get('blocked_on') or ''}"
    if not (DEADLINE.search(text) and DAY.search(text)):
        return None
    return dict(x, step=i18n.t("server.pending.deadline_duty", step=x['step'])[:300], who="tenthlegion", blocked_on="")


SELF_TEST = i18n.t("server.pending.self_test")
NOW_ON = i18n.t("server.pending.no_backend_wait")
OWN_ON = i18n.t("server.pending.no_self_timer")


def self_test(x) -> dict:
    """Rule 21: the fields that turn a step waiting for his try into the agent's own end-to-end check."""
    step = x.get("step") or ""
    return {"who": "agent", "blocked_on": "", "question": "", "options": [],
            "step": step if step.startswith(SELF_TEST) else (SELF_TEST + step)[:300]}


def own_wait(x) -> bool:
    """Rule 26: whether X is AI Legion's own recheck that only waits for its hour, not for another agent, him or someone outside."""
    b = x.get("blocked_on") or ""
    if not b or x.get("who") not in ("agent", "tenthlegion") or x.get("kind") == "authorized" or agent_wait(x) or external_wait(x) or waits_on_him(x):
        return False
    return bool(later.scheduled.self_check(f"{x.get('step') or ''} {b}")) and not later.scheduled.backend_wait(b)


def now_on(x, job=None) -> dict:
    """Rule 26: the fields that send a step waiting for an AI backend, or AI Legion's own recheck waiting for its hour, back at
 once; {} for any other step, and for one JOB was already sent back with (what it still leaves goes to later.route)."""
    step, b = x.get("step") or "", x.get("blocked_on") or ""
    if x.get("who") not in ("agent", "tenthlegion") or step.startswith((NOW_ON, OWN_ON)):
        return {}
    sent = " ".join([str((job or {}).get("prompt") or "")] + [str(f.get("text") or "") for f in (job or {}).get("followups") or []])
    if own_wait(x):
        return {} if OWN_ON in sent else {"blocked_on": "", "step": (OWN_ON + step)[:300]}
    if NOW_ON in sent:
        return {}
    if not later.scheduled.backend_wait(b):         # a blocker of its own (another side, another agent) still counts
        if not later.scheduled.backend_wait(step) or b and (agent_wait(x) or external_wait(x) or OTHER_SIDE.search(b)):
            return {}
    return {"blocked_on": "", "step": (NOW_ON + step)[:300]}


def leftovers(job) -> list:
    """The leftover steps of a job's final verdict, normalised; [] when it left nothing (or was not judged). A step
 the verdict gave to an agent but that waits on the user himself is his (who=user)."""
    import wechatduty
    rounds = (job.get("supervise") or {}).get("rounds") or []
    last, out = rounds[-1] if rounds else {}, []
    need = str(last.get("need") or "") if (job.get("supervise") or {}).get("verdict") == "need_user" else ""
    for x in last.get("leftover") or ([{"step": need, "who": "user"}] if need and not tripjob.asks(need) else []):
        step = " ".join(str((x or {}).get("step") or "").split())
        if not step:
            continue
        opts = [" ".join(str(o).split())[:80] for o in (x.get("options") or []) if str(o).strip()][:MAX_OPTIONS]
        it = {"step": step[:300], "who": x.get("who") if x.get("who") in ("user", "done", "tenthlegion") else "agent",
              "blocked_on": " ".join(str(x.get("blocked_on") or "").split())[:300],
              "question": " ".join(str(x.get("question") or "").split())[:300], "options": opts}
        mine = wechatduty.claim(it, job)
        if mine:                            # rule 28: his WeChat send is AI Legion's, never the agent's or his own
            it.update(mine)
        elif selfdo.test_wait(it):            # rule 21: a test he would run is the agent's own
            it.update(self_test(it))
        elif selfdo.OPTIONAL.search(it["step"]) and (it["who"] == "user" or waits_on_him(it)):
            it["who"] = "user"              # rule 24: whether to do an optional step at all is AI Legion's (takeover)
        elif blocked.needs_him(i18n.t("server.pending.step_dot", step=it['step'], blocked_on=it['blocked_on'])) or blocked.not_his(
                {"subject": it["step"], "reason": it["blocked_on"]}):     # rule 13; blocked rule 14 drops a native-push ask
            it["who"] = "block"
        elif selfdo.live_login(f"{it['step']} {it['blocked_on']}") and (it["who"] == "user" or waits_on_him(it)):
            it["who"] = "block"
        elif it["who"] == "user" and selfdo.agent_can(it):    # rule 12: his login / lookup is the agent's own step
            it.update(who="agent", blocked_on="")
        elif it["who"] in ("agent", "tenthlegion") and authorized(it, job):     # rule 16: he already handed it to AI Legion
            it.update(who="tenthlegion", kind="authorized", his_words=authorized(it, job)[-3:])
        elif it["who"] in ("agent", "tenthlegion") and waits_on_him(it):
            it.update(who="user", follows=True)
        elif it["who"] == "agent" and is_duty(it):
            it["who"] = "tenthlegion"
        if it["who"] == "tenthlegion" and not waits_outside(it) and it.get("kind") != "authorized":
            it["blocked_on"] = ""           # "an agent cannot edit a reminder" is why it is AI Legion's, not a wait
        it.update(now_on(it, job))          # rule 26
        out.append(it)
    return out


def still_blocked(why) -> bool:
    return bool(re.search(i18n.pattern("patterns.pending.still_blocked"), why or "", re.I))


def clearance(why) -> bool:
    """A proposed next move is not evidence that a blocker has gone away."""
    return bool(why and not still_blocked(why)
                and re.search(i18n.pattern("patterns.pending.resolved"), why, re.I))


def archived(project):
    """Use the registry's lifecycle predicate when available, including older purpose-only rows."""
    import registry
    try:
        row = next((r for r in registry.projects() if r["name"] == project), None)
    except (OSError, ValueError, registry.DispatchError):
        return False
    if not row:
        return False
    if hasattr(registry, "archived"):
        return registry.archived(row)
    return bool(row.get("archived") is True or row.get("status") in ("archived", "closed", "retired", "ended")
                or re.search(i18n.heard("patterns.pending.archive_scope"), row.get("purpose") or "", re.I))


def priority(it):
    """Review returned work before dispatch; then prefer explicit deadlines and oldest ready work."""
    return (not bool(it.get("reports") or it.get("delivery")), str(it.get("deadline") or it.get("due") or "9999"),
            it.get("ready_at") or it.get("created") or "", it["id"])


_MATTERS = [None, None]


def _matters():
    """The ledger, read again only when a matter file was written (atomic renames touch the folder): retired runs
 for every held step of a tick, 89 matter files each."""
    from overseer import ledger
    folder = ledger.home() / "items"
    try:
        key = (str(folder), folder.stat().st_mtime_ns)
    except OSError:
        key = None
    if key is None or _MATTERS[0] != key:
        _MATTERS[:] = [key, ledger.items()]
    return _MATTERS[1]


def retired(it, d) -> bool:
    """A stopped continuation or a settled parent cannot be restarted by a stray held step."""
    from overseer import view
    ids = set(it.get("from_jobs") or []) | {it["job"]}
    latest = it.get("resumed_as") or it["job"]
    try:
        job = d.read_job(latest)
    except (OSError, KeyError, ValueError, d.DispatchError):
        return True
    if archived(job.get("project") or it.get("project")):
        return True
    if job.get("status") == "aborted" and not (job.get("liveness") or {}).get("lost"):
        return True
    ids.update(view.roots(d, job))
    parents = [m for m in _matters() if ids.intersection(m["jobs"])]
    return view.settled_parents(parents)


def ready(it) -> bool:
    """An item an agent may do and that waits on nothing goes back at once, unless only his word may start it or it
 waits for his answer (rule 14)."""
    return (it["status"] == "open" and it.get("tries", 0) < MAX_TRIES and not it.get("closed") and not it.get("depends_on")
            and it["who"] == "agent" and not it.get("blocked_on")
            and not it.get("waits_answer") and not gated(it) and not notyet_of(it["job"]))


def gated(it) -> list:
    """Rule 14 (a): what in an agent's step only the user's explicit word may start (outward.gated labels)."""
    if it.get("who") not in ("agent", None):
        return []
    return outward.gated(it.get("step"))


def related(rec, it) -> bool:
    """Rule 14 (b): whether the question REC put to him is about the matter of item IT."""
    jobs = {it.get("job"), it.get("cleared_by"), it.get("resumed_as")} | set(it.get("from_jobs") or [])
    if rec.get("job") in jobs - {None}:
        return True
    a, b = norm(f"{rec.get('step')}{rec.get('question')}"), norm(it.get("step"))
    m = SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return m.size >= TOPIC_CHARS


def awaiting(state, it, recs=None):
    """Rule 14 (b): the newest question to him on IT's matter put within ANSWER_HOURS and not answered, or None."""
    cutoff = datetime.now(TZ) - timedelta(hours=ANSWER_HOURS)
    for r in reversed(ask_records(state) if recs is None else recs):
        try:
            fresh = datetime.fromisoformat(r.get("asked") or r.get("created") or "").replace(tzinfo=TZ) >= cutoff
        except ValueError:
            fresh = False
        if fresh and not r.get("answered") and not r.get("scheduled") and not r.get("gate") and related(r, it):
            return r
    return None


def gate(state, it, job=None) -> str:
    """Rule 14 (a): put a gated step to him as a question (his answer goes into its job's session) instead of bringing
 it back; the item leaves the hold. Returns the chat line."""
    labels, what = gated(it), i18n.t("server.pending.join").join(gated(it))
    job = job or {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")}
    line = ask(state, job, {"step": it["step"], "blocked_on": i18n.t("server.pending.gate_blocked", what=what),
                            "question": i18n.t("server.pending.gate_question", step=it['step'][:80], what=what,
                                               project=it['project']),
                            "options": [], "gate": True})
    mine = line.startswith(TRUST_MARK)          # rule 24: AI Legion decides it (or drops it), he is not asked
    it.update(status="dropped" if mine else "asked", who="tenthlegion" if mine else "user", closed=now_iso(),
              closed_by="" if mine else "", gated=labels)
    save(state, it)
    return outlet.process(line) if mine else outlet.ask(i18n.t("server.pending.gate_line", project=it['project'], step=it['step'][:80], what=what))


def hold_back(state) -> list:
    """Rule 14, every tick before anything goes back: a gated step is asked instead of brought back; a step on a matter
 he has an unanswered question about waits for his answer. Returns [(origin, chat line)]."""
    out, recs = [], ask_records(state)
    for it in items(state, ("open", "stuck")):
        if gated(it) and (it["status"] == "stuck" or not it.get("blocked_on")):
            out.append((it.get("origin"), gate(state, it)))
            continue
        if it["status"] != "open" or it.get("who") != "agent" or it.get("blocked_on"):
            continue
        rec = awaiting(state, it, recs)
        q = (rec.get("question") or rec.get("step") or "")[:120] if rec else ""
        if q and it.get("waits_answer") != q:
            it["waits_answer"] = q
            save(state, it)
            out.append((it.get("origin"), i18n.t("server.pending.same_question", project=it['project'], step=it['step'][:80],
                                                 question=q)))
        elif not q and it.get("waits_answer"):
            it.pop("waits_answer")
            save(state, it)
    return out


def held_for(state, job, rows=None) -> list:
    """Items brought back into JOB and not yet settled by it: named on the job (pending_items, or the older single
 pending_item) or pointing at it (resumed_as)."""
    ids = set(job.get("pending_items") or []) | ({job["pending_item"]} if job.get("pending_item") else set())
    return [it for it in (items(state, OPEN) if rows is None else rows) if it.get("status") in OPEN and (it["id"] in ids or it.get("resumed_as") == job["id"])
            and job["id"] not in (it.get("from_jobs") or [])]


def match(it, left):
    """The leftover that restates IT when a job took back several items: the most similar step, None below MATCH."""
    score = lambda x: SequenceMatcher(None, it["step"], x["step"]).ratio()
    best = max(left, key=score, default=None)
    return best if best is not None and score(best) >= MATCH else None


def own(lines) -> list:
    """LINES as they leave this module: a line whose writer said nothing else is AI Legion's own work on a held step, and
 what came of it stands in the report of the job that did it (12/22: six such lines under finished reports)."""
    return [x if getattr(x, "kind", "") else outlet.process(x) for x in lines if x]


def settle(state, job, it, ok, left) -> list:
    """Close, reopen, hand to the user or stop one item after the job it went back into ended; returns chat lines."""
    lines = []
    it["from_jobs"] = (it.get("from_jobs") or []) + [job["id"]]
    given = {*(job.get("pending_items") or []), job.get("pending_item")}
    if ok and not left and it.get("blocked_on") and it["id"] not in given:       # it only rode along with the session and
        it.update(status="open")                                                 # still waits (a retest of
        save(state, it)                                                          # 12/27 told as done)
        return lines
    why = unproven(it, job) if (ok and not left) or (left and all(x["who"] == "done" for x in left)) else ""
    if why and it.get("tries", 0) >= MAX_TRIES:
        it.update(status="stuck", unproven=why, blocked_on=i18n.t("server.pending.unproven_why", why=why)[:200])
        lines.append(i18n.t("server.pending.unproven_stuck", project=it['project'], step=it['step'], tries=it['tries'], why=why))
    elif why:                                                                   # rule 17
        it.update(status="open", unproven=why)
        lines.append(i18n.t("server.pending.unproven", project=it['project'], step=it['step'], why=why))
    elif ok and not left:
        it.update(status="done", closed=now_iso(), closed_by=job["id"])
        lines.append(i18n.t("server.pending.done", project=it['project'], step=it['step'], job=job['id']))
    elif it.get("tries", 0) >= MAX_TRIES:
        it.update(status="stuck", blocked_on=(left[0]["blocked_on"] if left else it.get("blocked_on")) or "")
        lines.append(i18n.t("server.pending.stuck", project=it['project'], step=it['step'], tries=it['tries'],
                            blocked=it.get('blocked_on') or i18n.t("server.pending.see_result")))
    elif left and all(x["who"] == "done" for x in left):
        it.update(status="done", closed=now_iso(), closed_by=job["id"])
        lines.append(i18n.t("server.pending.checked_done", project=it['project'], step=it['step']))
    else:
        nxt = next((x for x in left if x["who"] != "done"), None) or {"who": it["who"],
                                                                     "blocked_on": it.get("blocked_on") or ""}
        if nxt["who"] == "block":                                               # rule 13
            blocked.report_step(state, job, dict(nxt, step=it["step"]))
            it.update(status="dropped", blocked_on=nxt["blocked_on"], closed=now_iso(), closed_by="blocked")
        elif nxt["who"] != "user" and external_wait(dict(nxt, step=it["step"])):     # rule 15
            it.update(status="dropped", blocked_on=nxt["blocked_on"], closed=now_iso(), closed_by="external")
            lines.append(external_line(it["project"], dict(nxt, step=it["step"])))
        elif nxt["who"] != "user" and time_only(dict(nxt, step=it["step"])):     # rule 11
            it.update(status="dropped", blocked_on=nxt["blocked_on"], closed=now_iso(), closed_by="time")
            x = dict(nxt, step=it["step"])
            lines.append(not_held_line(it["project"], x) if onboard_doc(x) else defer(state, job, x, it["id"]))
        elif outside(dict(nxt, step=it["step"], kind=it.get("kind"))):          # rule 18
            it.update(status="dropped", blocked_on=nxt["blocked_on"], closed=now_iso(), closed_by="outside")
            lines.append(defer(state, job, dict(nxt, step=it["step"]), it["id"]))
        elif nxt["who"] == "user":
            it.update(status="asked", blocked_on=nxt["blocked_on"], closed=now_iso(), closed_by=job["id"])
            lines.append(ask(state, job, dict(nxt, step=it["step"])))
        elif nxt["who"] == "tenthlegion":    # rule 9: AI Legion takes it over at once
            it.update(status="open" if nxt["blocked_on"] else "duty", who="tenthlegion", blocked_on=nxt["blocked_on"])
        else:
            it.update(status="open", who="agent", blocked_on=nxt["blocked_on"])
            lines.append(i18n.t("server.pending.not_yet", project=it['project'], step=it['step'],
                                blocked=it['blocked_on'] or i18n.t("server.pending.see_result")))
    save(state, it)
    return own(lines)


def unproven(it, job) -> str:
    """Rule 17: why JOB's result does not prove IT done ("" = it does), by the shared completion gate."""
    try:
        res = donecheck.verify(str(job.get("result") or ""), f"{it.get('step') or ''}\n{job.get('prompt') or ''}",
                               by=job.get("id") or "", items=donecheck.matters.item_keys(it.get("step") or ""))
    except Exception as e:      # noqa: BLE001 a broken check never closes a step
        return i18n.t("server.pending.check_error", error=repr(e))[:120]
    return "" if res["ok"] else i18n.t("server.pending.sep").join(res["problems"][:3])


def _settled_return(job, held, dispatcher):
    """Only discard automated leftovers linked exclusively to settled matters."""
    from overseer import ledger, view
    ids = view.roots(dispatcher, job)
    for item in held:
        ids.add(item["job"])
        ids.update(item.get("from_jobs") or [])
    return view.settled_parents([m for m in ledger.items() if ids.intersection(m["jobs"])])


def identity(step):
    # Do not fold numbers, path case, accounts or release targets.
    return tuple(" ".join(str(step.get(k) or "").split()).rstrip(".\u3002")
                 for k in ("step", "blocked_on", "who", "kind", "deadline", "due", "question", "options"))


def retain(state, job, x, dispatcher=None):
    """Serialize lookup plus insert across the watcher and patrol. Keep receipts and retry budgets."""
    from overseer import view
    ancestors = view.roots(dispatcher, job) if dispatcher is not None else {job["id"], (job.get("decision") or {}).get("of")}
    ancestors.discard(None)
    home(state).mkdir(parents=True, exist_ok=True)
    with (home(state) / "retain.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for it in items(state, ("open", "stuck", "resumed")):
            if it.get("project") != job["project"] or it.get("closed") or not ancestors.intersection(
                    [it.get("job"), *it.get("from_jobs", [])]):
                continue
            if not any(identity(row) == identity(x) for row in [it, *it.get("sources", [])]):
                continue
            if job["id"] not in it.setdefault("from_jobs", []):
                it["from_jobs"].append(job["id"])
                save(state, it)
            return it, False
        return new_item(state, job, x, "open"), True


def capture(state, job, dispatcher=None) -> tuple:
    """On a job's end: settle the items it was working on, store its new leftovers. Returns (items touched, chat lines).
 Idempotent per job (job id recorded on every item it created or settled)."""
    seen = any(job["id"] in (it.get("from_jobs") or []) for it in items(state, None))
    held = held_for(state, job)
    if seen and not held:
        return [], []
    left, touched, lines = leftovers(job), list(held), []
    if (left or held) and archived(job.get("project")):
        for it in held:
            it.update(status="dropped", closed=now_iso(), closed_by="archived")
            save(state, it)
        return touched, []
    # A late verdict can rephrase dropped steps as brand new zero-attempt holds.
    # Keep the verdict itself; neither accept it nor spend another retry.
    if (dispatcher is not None and (job.get("pending_items") or job.get("pending_item"))
            and left and all(x["who"] == "agent" for x in left)
            and _settled_return(job, held, dispatcher)):
        for it in held:
            it.update(status="dropped", closed=now_iso(), closed_by="settled_parent")
            save(state, it)
        return touched, []
    import wechatduty
    send = wechatduty.owed(state, job, left)                     # rule 28: beside whatever else the verdict left
    if send:
        touched.append(new_item(state, job, send, "duty"))
        lines.append(authorized_line(send))
    ok = job.get("status") == "done" and (job.get("supervise") or {}).get("verdict") in ("done", None)
    if len(held) == 1 and len(left) <= 1 and not (left and left[0]["who"] == "agent"
            and left[0].get("blocked_on") and held[0].get("blocked_on") == left[0]["blocked_on"]
            and not match(held[0], left)):
        lines += settle(state, job, held[0], ok, left)
        return touched, own(lines)
    partial = bool(left)
    for it in held:                 # several: each takes the leftover that restates it, the rest are new steps
        m = match(it, left)
        left = [x for x in left if x is not m]
        lines += settle(state, job, it, ok and not partial, [m] if m else [])
    if seen:
        return touched, own(lines)
    approve = [x["step"] for x in left if x["who"] == "block"]
    if approve and any(x["who"] == "user" for x in left):       # rule 13: one reminder for the job, the approval named in it
        left = [dict(x, approve=approve) if x["who"] == "user" else x for x in left if x["who"] != "block"]
    for x in [x for x in left if x["who"] == "user" and not x.get("follows")]:       # rule 23: what only waited for this answer goes on with it
        mine = takeover(state, job, dict(x, after=[y["step"] for y in left if y.get("follows")]))
        if mine:
            lines.append(mine)
            left = [y for y in left if y is not x and (not y.get("follows") or selfdo.personal(y))]
    line = job.get("standing")     # the mark standing.tick stamps on every round its line owns
    parked = notyet_of(job["id"]) if any(x["who"] not in ("done", "block", "user") for x in left) else ""
    for x in left:
        if x["who"] == "done":
            lines.append(i18n.t("server.pending.checked", step=x['step']))
            continue
        if x["who"] == "block":         # rule 13: blocked.py tells him and keeps the reminder
            if not blocked.report_step(state, job, x):
                lines.append(ask(state, job, x))
            continue
        if x["who"] == "user":
            lines.append(ask(state, job, x))
            continue
        if parked:                                       # rule 25: not started, his schedule starts it
            lines.append(i18n.t("server.pending.notyet", step=x["step"], id=parked))
            continue
        if x["who"] == "tenthlegion" and not x["blocked_on"]:     # rule 9: done by AI Legion now, its result is the line
            touched.append(new_item(state, job, x, "duty"))
            if x.get("kind") == "authorized":               # rule 16: say why it is not held
                lines.append(authorized_line(x))
            continue
        if line and x["who"] != "tenthlegion":    # rule 8: the line's next round takes it up by itself
            lines.append(i18n.t("server.pending.standing", step=x['step'], line=line.split('/')[-1]))
            continue
        if own_wait(x):                                        # rule 26: sent back once already, kept as not verified
            lines.append(defer(state, job, x))
            continue
        if external_wait(x):                                   # rule 15: the project's own line follows it
            lines.append(external_line(job["project"], x))
            continue
        if time_only(x):                                       # rule 11: nobody will clear it, a date will
            duty = None if onboard_doc(x) else deadline_duty(x)
            if duty:
                touched.append(new_item(state, job, duty, "duty"))
                continue
            lines.append(not_held_line(job["project"], x) if onboard_doc(x) else defer(state, job, x))
            continue
        if outside(x):                                         # rule 18: only another agent's delivery is held
            lines.append(defer(state, job, x))
            continue
        it, created = retain(state, job, x, dispatcher)
        if not created:
            continue
        touched.append(it)
        if gated(it) and not it["blocked_on"]:      # rule 14: asked, never brought back by itself
            lines.append(gate(state, it, job))
            continue
        if it["who"] == "tenthlegion":
            lines.append(i18n.t("server.pending.held_tenthlegion", step=it['step'], blocked=it['blocked_on']))
            continue
        lines.append(i18n.t("server.pending.held", step=it['step']) + (
            i18n.t("server.pending.held_blocked", blocked=it['blocked_on']) if it["blocked_on"]
            else i18n.t("server.pending.held_now")))
    return touched, own(lines)


def not_held_line(project, x) -> str:
    if onboard_doc(x):
        return outlet.process(i18n.t("server.pending.onboard", step=x['step'], project=project))
    when = x.get("blocked_on") or i18n.t("server.pending.some_date")
    return outlet.process(i18n.t("server.pending.time_only", step=x['step'], when=when, project=project))


def new_item(state, job, x, status) -> dict:
    it = {"id": "P" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4], "job": job["id"],
          "project": job["project"], "seq": job.get("seq"), "origin": job.get("origin"), "status": status,
          "created": now_iso(), "tries": 0, "from_jobs": [job["id"]], "history": [], **x}
    save(state, it)
    return it


def claim_duties(state) -> tuple:
    """Rule 9: the duty items to run now, marked "doing" (a cleared held duty included; a "doing" one whose run was
 lost is retried, stuck after MAX_TRIES). Returns (items to run, [(origin, chat line)] for the stuck)."""
    import frontgate
    import wechatduty
    run, out, now = [], [], time.time()
    for it in items(state, ("duty", "doing", "open")):
        if it["status"] == "open" and (it.get("who") != "tenthlegion" or it.get("blocked_on")) \
                or it.get("kind") in ("entry", "schedule"):       # former rule 12 items: migrate makes them his reminder
            continue
        if it.get("kind") == "authorized" and wechatduty.ours(it) and frontgate.by_words():      # rule 28
            continue
        if it["status"] == "doing":
            try:
                age = now - datetime.fromisoformat(it.get("started") or "").replace(tzinfo=TZ).timestamp()
            except ValueError:
                age = DUTY_STALE_SEC
            if age < DUTY_STALE_SEC:
                continue
        if it.get("tries", 0) >= MAX_TRIES:
            it.update(status="stuck", blocked_on=it.get("blocked_on") or i18n.t("server.pending.duty_unfinished"))
            save(state, it)
            out.append((it.get("origin"), i18n.t("server.pending.duty_stuck", project=it['project'], step=it['step'],
                                                 tries=it['tries'])))
            continue
        it.update(status="doing", started=now_iso(), tries=it.get("tries", 0) + 1)
        save(state, it)
        run.append(it)
    return run, out


def duty_request(it, job=None) -> str:
    """The prompt AI Legion gets in its own workspace for one duty step."""
    job = job or {}
    if it.get("kind") == "authorized":
        return authorized_request(it, job)
    if it.get("kind") == "decide" and it.get("release"):
        return i18n.t("prompts.pending.release_request", project=it["project"], job=it["job"], matter=it.get("matter") or "-",
                      question=it.get("question") or it["step"], options=" / ".join(it.get("options") or []) or "-", step=it["step"],
                      blocked=it.get("blocked_on") or "-", said=it["his_words"][0], places=" / ".join(it["release"]),
                      prompt=(job.get("prompt") or "")[:2000], result=(job.get("result") or "")[:6000])
    if it.get("kind") == "decide":
        return i18n.t("prompts.pending.decide_request", project=it["project"], job=it["job"], matter=it.get("matter") or "-",
                      question=it.get("question") or it["step"], options=" / ".join(it.get("options") or []) or "-", step=it["step"],
                      blocked=it.get("blocked_on") or "-", after="\n".join(f"- {s}" for s in it.get("after") or []) or "-",
                      said=it["his_words"][0], prompt=(job.get("prompt") or "")[:2000], result=(job.get("result") or "")[:6000])
    if it.get("kind") == "entrusted":
        return i18n.t("prompts.pending.entrusted_request", project=it["project"], job=it["job"], matter=it["matter"], question=it.get("question") or it["step"],
                      options=" / ".join(it.get("options") or []) or "-", step=it["step"], after="\n".join(f"- {s}" for s in it.get("after") or []) or "-",
                      said=it["his_words"][0], prompt=(job.get("prompt") or "")[:2000], result=(job.get("result") or "")[:6000])
    why = i18n.t("prompts.pending.why_then", cleared_from=it['cleared_from'] or it.get('blocked_on')) if it.get("cleared_from") else ""
    return (i18n.t("prompts.pending.duty_request", project=it['project'], job=it['job'], step=it['step'], why=why, prompt=(job.get('prompt') or '')[:2000], result=(job.get('result') or '')[:2000]) + i18n.t("server.pending.one_sentence") + i18n.t("prompts.pending.duty_tail"))


def authorized_request(it, job) -> str:
    """Rule 16: the duty prompt for a step the user already handed to AI Legion in his own words, its condition now met."""
    said = i18n.t("prompts.pending.quote_join").join(it.get("his_words") or [])
    ups = "\n".join(f"- {f.get('at')}: {str(f.get('text') or '')[:800]}" for f in (job.get("followups") or [])[-4:])
    return (i18n.t("prompts.pending.authorized_request", project=it['project'], job=it['job'], step=it['step'], said=said, prompt=(job.get('prompt') or '')[:2000], ups=ups or i18n.t("prompts.pending.none_paren"), result=(job.get('result') or '')[:3000]) + i18n.t("server.pending.one_sentence") + i18n.t("prompts.pending.authorized_tail"))


def finish_duty(state, it, ans, job=None):
    """Store what AI Legion did on a duty item (ANS: DUTY_SCHEMA, None when the run itself failed) and the one chat line
 duty_notices posts."""
    ans = ans or {"outcome": "failed", "result": i18n.t("server.pending.duty_no_result")}
    from core import quiet      # same path as core.i18n above
    res = quiet.whole(" ".join(str(ans.get("result") or "").split()), 200)       # whole sentences, never a stub
    whole = str(ans.get("result") or "").strip()[:6000]     # a review's findings are read by whoever mends them; nothing else keeps them
    it["history"] = (it.get("history") or []) + [{"at": now_iso(), "state": ans.get("outcome"), "why": res, **({"full": whole} if len(whole) > len(res) else {})}]
    if ans.get("outcome") == "done":
        told = quiet.whole(" ".join(str(ans.get("told") or "").split()), 200) if "told" in ans else res or it["step"]
        it.update(status="done", closed=now_iso(), closed_by="tenthlegion", result=res, inside=not told and it.get("kind") != "authorized",
                  notice=i18n.t("server.pending.duty_done", project=it['project'], result=told or res or it['step']))
    elif it.get("kind") in ("entrusted", "decide") and it.get("tries", 0) < MAX_TRIES \
            and (ans.get("outcome") == "failed" or ours_again(it, ans, job)):
        it.update(status="doing", started=now_iso(), result=res)        # claim_duties runs it again after DUTY_STALE_SEC
    elif ans.get("outcome") == "needs_him":
        it.update(status="asked", who="user", closed=now_iso(), closed_by="tenthlegion", result=res, notice="")
        line = ask(state, job or {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")},
                   {"step": it["step"], "blocked_on": res, "question": ans.get("question") or "",
                    "options": ans.get("options") or [], "decided": True})
        if line.startswith(TRUST_MARK):             # rule 24: not his after all, it stops here with one line
            it.update(status="stuck", who="tenthlegion", blocked_on=res, notice=line)
    else:
        it.update(status="stuck", blocked_on=res, result=res,
                  notice=i18n.t("server.pending.duty_failed", project=it['project'], step=it['step'], result=res))
    save(state, it)


def duty_notices(state) -> list:
    """The result lines of duty items AI Legion finished since the last call, each posted once: [(origin, line)]."""
    out = []
    for it in items(state, ("done", "stuck")):
        if it.get("notice") and not it.get("noticed"):
            it["noticed"] = now_iso()
            save(state, it)
            out.append((it.get("origin"), outlet.process(it["notice"]) if it.get("inside") else it["notice"]))      # nothing changed for him
    return out


def norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def _tool(name, script) -> list:
    """The reminder command: env PENDING_<NAME>_BIN, else none under a fake claude (tests), else the swift script."""
    v = os.environ.get(f"PENDING_{name}_BIN")
    if v is not None:
        return shlex.split(v)
    return [] if os.environ.get("DISPATCH_CLAUDE_BIN") else ["swift", str(REMIND_DIR / script)]


def _load_list(p) -> list:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_list(p, recs):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def reminders(state) -> list:
    """Reminders made before 2026-11-11 (history only: never written, retried or deleted from now on)."""
    return _load_list(home(state) / "reminders.json")


def ask_records(state) -> list:
    """Every question / manual step put (or to be put) to the user in the chat."""
    return _load_list(home(state) / "asks.json")


def _save_asks(state, recs):
    _save_list(home(state) / "asks.json", recs)


_HELD = threading.local()
ASKS_WAIT_S = 20            # a writer stuck longer than this (a hung reminder tool) no longer holds the others up


@contextlib.contextmanager
def asks_locked(state):
    """One writer of asks.json at a time, across threads and processes; nested use in one thread is free."""
    if getattr(_HELD, "on", False):
        yield
        return
    p = home(state) / "asks.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    with steady.lock(p) as fh:
        end = time.monotonic() + ASKS_WAIT_S
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.05)
        _HELD.on = True
        try:
            yield
        finally:
            _HELD.on = False


def _asks_writer(fn):
    @functools.wraps(fn)
    def run(state, *a, **k):
        with asks_locked(state):
            return fn(state, *a, **k)
    return run


def ask_id(r) -> str:
    """The name of an ask record on the command line (records carry none of their own)."""
    key = f"{r.get('job')}|{r.get('created')}|{r.get('step')}"
    return "A" + re.sub(r"\D", "", r.get("created") or "")[:14] + "-" + hashlib.sha1(key.encode()).hexdigest()[:4]


@_asks_writer
def reopen(state, aid, why) -> dict:
    """Put a record closed by mistake back on him: open again, what closed it kept under `reopened`, a new reminder made
 by the next take_asks (one closed before it was ever sent is then sent too). Raises ValueError when it cannot."""
    recs = ask_records(state)
    r = next((x for x in recs if ask_id(x) == aid), None)
    if r is None or not (r.get("settled") or r.get("answered")):
        raise ValueError(i18n.t("server.pending.reopen_none" if r is None else "server.pending.reopen_open", id=aid))
    if not r.get("reminder"):
        r["asked"] = ""
    r["reopened"] = {"at": now_iso(), "why": why, **{k: r.pop(k) for k in ("settled", "answered", "reminder") if k in r}}
    r["remind"] = True
    _save_asks(state, recs)
    return r


@_asks_writer
def withdraw(state, aid, why) -> dict:
    """Take a question off him that is void (asked twice, overtaken by another job); its reminder goes the way a settled one's does."""
    recs = ask_records(state)
    r = next((x for x in recs if ask_id(x) == aid), None)
    if r is None or r.get("settled") or r.get("answered"):
        raise ValueError(i18n.t("server.pending.withdraw_none", id=aid))
    r.update(settled=why, asked=r.get("asked") or now_iso())
    _save_asks(state, recs)
    return r


def closed_asks(state) -> list:
    """The records closed on him, newest last, as lines for the command line."""
    return [f"{ask_id(r)} [{r.get('project')}] {r.get('step')} \u2014 {r.get('settled') or r.get('answered')}"
            for r in ask_records(state) if r.get("settled") or r.get("answered")]


def _asked_before(state, job, x, recs) -> bool:
    """Whether this step was already asked: same normalized question / step text lately, or same job / session and step."""
    key, step = norm(x.get("question") or x["step"]), norm(x["step"])
    sess = job.get("session") or job.get("resume")
    cutoff = datetime.now(TZ) - timedelta(days=ASK_DEDUPE_DAYS)
    for r in recs + [r for r in reminders(state) if r.get("asked")]:
        same_job = r.get("job") == job.get("id") or (sess and r.get("session") == sess)
        if same_job and norm(r.get("step")) == step:
            return True
        try:
            recent = datetime.fromisoformat(r.get("created") or "").replace(tzinfo=TZ) >= cutoff
        except ValueError:
            recent = False
        if recent and key in (norm(r.get("question") or r.get("step")), norm(r.get("step"))):
            return True
    return False


@_asks_writer
def answering(state, jobs, mark=True) -> list:
    """The open questions the user's follow into JOBS (a job and the ones it continues) answers: asked to him lately,
 for one of those jobs or their session, not yet answered. MARK records them answered now, so a later remark into
 the same job is no longer taken as his answer. He is waiting at hand on the job then (governor.pin `present`)."""
    ids = {j.get("id") for j in jobs if j}
    sess = {j.get("session") or j.get("resume") for j in jobs if j} - {None, ""}
    cutoff = datetime.now(TZ) - timedelta(hours=ANSWER_HOURS)
    recs, hit = ask_records(state), []
    for r in recs:
        if r.get("answered") or not r.get("asked") or r.get("scheduled"):
            continue
        try:
            fresh = datetime.fromisoformat(r["asked"]).replace(tzinfo=TZ) >= cutoff
        except ValueError:
            fresh = False
        if fresh and (r.get("job") in ids or (r.get("session") and r["session"] in sess)):
            hit.append(r)
    own = [r for r in hit if r.get("job") in ids]
    hit = own or hit[-1:]             # the job's own questions; else only the newest asked in its session
    if hit and mark:
        for r in hit:
            r["answered"] = now_iso()
        _save_asks(state, recs)
    return hit


@_asks_writer
def ask(state, job, x, schedule=True) -> str:
    """A step only the user can do: never held, recorded once (take_asks makes its reminder and sends it); returns the
 report line, '' when the same step was already recorded. SCHEDULE is kept for callers and unused."""
    trip = tripjob.asks("\n".join(str(x.get(k) or "") for k in ("step", "question", "blocked_on"))
                        + " " + " ".join(map(str, x.get("options") or [])))
    if trip:                    # rule 20: a trip interview is not the user's decision
        return outlet.process(i18n.t("server.pending.trip", what=trip[0][:60]))
    recs = ask_records(state)
    if _asked_before(state, job, x, recs):
        return ""
    line = takeover(state, job, x)          # rule 24: what is not his never becomes his question or reminder
    if line:
        return outlet.process(line)
    recs.append({"job": job.get("id"), "session": job.get("session") or job.get("resume"), "project": job.get("project"),
                 "seq": job.get("seq"), "origin": job.get("origin"), "step": x["step"],
                 "blocked_on": x.get("blocked_on") or "", "question": x.get("question") or "",
                 "options": list(x.get("options") or []), "created": now_iso(), "since": job.get("created") or "",
                 "asked": "", "gate": bool(x.get("gate")),
                 "approve": list(x.get("approve") or []), "remind": True, "decided": bool(x.get("decided")),
                 "his": selfdo.his_part(x) or ("asked_back" if not x.get("decided") or selfdo.own_code(x) else "")})
    _save_asks(state, recs)
    return outlet.ask(i18n.t("server.pending.ask_you", step=x['step']))


# ---------------------------------------------------------------- rule 7: his step as one reminder

def same_matter(a, b) -> bool:
    """Whether texts A and B are one thing for him to do: other amounts or another deadline are never the same."""
    now = blocked.local_now()
    da, db = blocked.deadline_of(a, now), blocked.deadline_of(b, now)
    if da and db and da.date() != db.date():
        return False
    num = lambda t: {re.sub(r"[^\d.]", "", m) for m in AMOUNT.findall(t)}
    if num(a) and num(b) and not num(a) & num(b):
        return False
    pa, pb = remindcheck.bigrams(a), remindcheck.bigrams(b)
    words = lambda t: {w.lower() for w in remindcheck.WORD.findall(t) if w.upper() not in remindcheck.ASCII_STOP}
    if num(a) & num(b) and (words(a) & words(b) or pa & pb):
        return True
    na, nb = norm(a), norm(b)
    if SequenceMatcher(None, na, nb, autojunk=False).find_longest_match(0, len(na), 0, len(nb)).size >= SAME_RUN:
        return True
    return min(len(pa), len(pb)) >= 4 and len(pa & pb) >= SAME_PAIRS * min(len(pa), len(pb))


def standing_reminder(recs, text):
    """A live "Zhongyao Shixiang" (Important Items) reminder on the matter of TEXT (the ledger of remindcheck.py, then the ones made here): {id, title}."""
    lately = blocked.now_ts() - DONE_DAYS * 86400
    known = [(e["id"], e["title"], e.get("status") == "live" or e.get("status") in remindcheck.HIS.values()
              and (e.get("seen_at") or 0) > lately) for e in remindcheck.load()["entries"].values()]
    ids = {i for i, _, _ in known}
    known += [(m["id"], m["title"], not r.get("settled") and not r.get("answered")) for r in recs
              for m in [r.get("reminder") or {}] if m.get("id") and m["id"] not in ids]
    return next(({"id": i, "title": t} for i, t, live in known if live and same_matter(text, t)), None)


def reminder_command(recs) -> list:
    """The add_reminder.swift arguments for one job's steps RECS (the one with the nearest deadline gives the title)."""
    now, far = blocked.local_now(), datetime.max.replace(tzinfo=TZ)
    when = lambda r: blocked.deadline_of(f"{r['step']} {r.get('question') or ''} {r.get('blocked_on') or ''}", now)
    recs = sorted(recs, key=lambda r: when(r) or far)
    end = when(recs[0])
    due = blocked.plan_due(end, now)
    head = recs[0]["question"] if recs[0]["options"] and recs[0]["question"] else recs[0]["step"]
    label = i18n.t("server.pending.remind_deadline" if end else "server.pending.remind_at", abbr=localtz.abbr(due), at=end or due)
    rows = []
    for r in recs:
        rows += [f"{i}. {o}" if i else o for i, o in enumerate([r["step"]] + r["options"])]
        rows += [r["question"]] if r["question"] and r["question"] != head else []
        rows += [i18n.t("server.pending.remind_why", why=r["blocked_on"])] if r["blocked_on"] else []
        rows += [i18n.t("server.pending.remind_approve", step=s) for s in r.get("approve") or []]
    notes = "\n".join(rows + [i18n.t("server.pending.remind_from", project=recs[0].get("project"), job=recs[0].get("job"))])
    many = i18n.t("server.pending.remind_more", n=len(recs)) if len(recs) > 1 else ""
    return ["--title", blocked.no_code(f"{BRACKET.sub('', head)[:60]}{many} \u2014 {label}"), "--due", f"{due:%Y-%m-%d %H:%M}", "--notes",
            blocked.no_code(notes), "--list", REMIND_LIST, "--tz", localtz.name(), "--judged"]


def remind_him(recs, group) -> None:
    """Give the records GROUP of one job their one reminder: the one that stands on that matter, else a new one."""
    text = " ".join(f"{r['step']} {r['question']}" for r in group)
    had = standing_reminder([r for r in recs if r not in group], text)
    at = blocked.now_ts()
    if had:
        rem = dict(had, shared=True)
    else:
        args, cmd = reminder_command(group), _tool("REMIND", "add_reminder.swift")
        rem = {"title": args[1], "due": args[3], "tried_at": at}
        try:
            r = subprocess.run(cmd + args, capture_output=True, text=True, timeout=90) if cmd else None
            m = re.search(r"^id\s*:\s*(\S+)", r.stdout, re.M) if r else None
            if r and r.returncode == 0:
                rem["id"] = m.group(1) if m else rem["title"]
            elif r:
                rem.update(error=(r.stdout + r.stderr)[-200:], refused=r.returncode in GATED_EXIT)
        except (OSError, subprocess.SubprocessError) as e:
            rem["error"] = str(e)[:200]
    for r in group:
        r["reminder"] = rem


@_asks_writer
def remind_all(state) -> None:
    """Every record of his not yet in "Zhongyao Shixiang" (Important Items) gets its reminder; a failed write is tried again after RETRY_SEC."""
    recs, now, groups, dirty = ask_records(state), blocked.now_ts(), {}, False
    for r in recs:
        rem = r.get("reminder") or {}
        if r.get("remind") and not r.get("settled") and not r.get("answered") and not rem.get("id") \
                and not rem.get("refused") and now - rem.get("tried_at", 0) >= RETRY_SEC:
            for k, v in (("question", ""), ("options", []), ("blocked_on", "")):     # a record of an older version
                r.setdefault(k, v)
            if not his_record(r):           # rule 24: whatever path stored it, no reminder for what is not his
                r.update(remind=False, not_his="")
                dirty = True
                continue
            groups.setdefault(r.get("job"), []).append(r)
    for g in groups.values():
        remind_him(recs, g)
    if groups or dirty:
        _save_asks(state, recs)


@_asks_writer
def closed_reminders(state) -> dict:
    """{reminder id: why} of the reminders whose steps he all did or answered (remindcheck.py deletes them): read live."""
    recs, out, dirty = ask_records(state), {}, False
    for r in recs:
        if (r.get("reminder") or {}).get("id") and not r.get("settled") and not r.get("answered"):
            why = still_his(state, r, recs)
            if why:
                r["settled"], dirty = why, True
    if dirty:
        _save_asks(state, recs)
    for r in recs:
        rid = (r.get("reminder") or {}).get("id")
        if rid:
            out.setdefault(rid, []).append(r.get("settled") or (r.get("answered") and i18n.t("server.pending.remind_answered")))
    return {k: v[0] for k, v in out.items() if all(v)}


def ask_lines(rec) -> list:
    """The lines that ask the user one thing: [head, details...] (question and every option, or the step and why)."""
    seq = i18n.t("server.pending.seq", seq=rec.get('seq')) if rec.get("seq") else ""
    src = f"[{rec.get('project')}]{seq}"
    q = rec.get("question") or (rec.get("blocked_on") if ASKING.search(rec.get("blocked_on") or "") else "")
    rem = rec.get("reminder") or {}
    kept = [i18n.t("server.pending.remind_kept", list=REMIND_LIST, due=rem["due"][5:])] if rem.get("id") and rem.get("due") else []
    if rec.get("options") or q and selfdo.decision(dict(rec, question=q)):
        rows = [i18n.t("server.pending.answer", src=src, question=q or rec['step'])]
        if rec.get("options"):
            rows += [i18n.t("server.pending.options")] + [f"{i}. {o}" for i, o in enumerate(rec["options"], 1)]
        else:
            rows.append(i18n.t("server.pending.no_options"))
        return rows + [i18n.t("server.pending.for", step=rec['step'])] + kept
    return [i18n.t("server.pending.do", src=src, step=rec['step'])] + (
        [i18n.t("server.pending.why_you", why=rec['blocked_on'])] if rec.get("blocked_on") else []) + kept


def numbered(blocks, start=1) -> list:
    """Blocks of lines as one numbered list (details indented under their head)."""
    out = []
    for i, b in enumerate(blocks, start):
        out += [f"{i}. {b[0]}"] + [f"   {x}" for x in b[1:]]
    return out


def ask_text(recs) -> str:
    """One chat message asking the user everything in RECS (one record, or several merged and numbered)."""
    if len(recs) == 1:
        return "\n".join(["📌 " + ask_lines(recs[0])[0]] + ask_lines(recs[0])[1:])
    return "\n".join([i18n.t("server.pending.ask_many", n=len(recs))] + numbered([ask_lines(r) for r in recs]))


def still_his(state, r, recs=None) -> str:
    """Rule 19: why ask record R is no longer on him, read live right before it goes out ("" = ask it). Only a step
 to do (a question waits for his answer): his own words or a later agent of the same session say it was done. RECS are
 all records: one sentence of his settles only one of the matters lately put to him (livecheck rule 5)."""
    if selfdo.decision(r):
        return ""
    try:
        since = datetime.fromisoformat(r.get("since") or r.get("created") or "").replace(tzinfo=TZ).timestamp()
        back = _at((r.get("reopened") or {}).get("at"))
        since = max(since, back.timestamp()) if back else since
    except ValueError:
        return ""
    since_ask = f"{datetime.now(TZ) - timedelta(days=ASK_DEDUPE_DAYS):%Y-%m-%dT%H:%M:%S}"
    step = r.get("step") or ""
    rest = [o["step"] for o in recs or [] if o is not r and o.get("step") and (o.get("created") or "") >= since_ask
            and not same_matter(step, o["step"])]
    return livecheck.settled(state, step, since, r.get("session") or "", chat=blocked.CHAT_FILE, others=rest)


@_asks_writer
def take_asks(state) -> list:
    """The records not yet put to the user, marked asked now (the caller sends them); one whose step the live sources
 show already done (still_his) is marked settled instead and not sent."""
    recs = ask_records(state)
    new = [r for r in recs if not r.get("asked")]
    for r in new:
        why = still_his(state, r, recs)
        if why:
            r.update(settled=why, asked=now_iso())
    if new:
        _save_asks(state, recs)
    remind_all(state)                       # rule 7: the reminder stands at once, the chat line waits for the morning
    if blocked.quiet():
        return []
    recs = ask_records(state)
    new = [r for r in recs if not r.get("asked")]
    for r in new:
        r["asked"] = now_iso()
    if new:
        _save_asks(state, recs)
    return [r for r in new if his_record(r) and (selfdo.decision(r) or not (r.get("reminder") or {}).get("shared"))]


def by_chat(recs) -> dict:
    groups = {}
    for r in recs:
        o = r.get("origin") or {}
        groups.setdefault((o.get("channel"), o.get("chat_id")), []).append(r)
    return groups


def asks(state) -> list:
    """Everything for the user not yet asked: one merged message per chat, each thing asked once. [(origin, message)]."""
    return [({"channel": ch, "chat_id": chat} if ch else None, outlet.ask(ask_text(rs)))
            for (ch, chat), rs in by_chat(take_asks(state)).items()]


def migrate(state) -> list:
    """Open items only the user can do:
 each is asked (ask) and leaves the hold. Its chat message comes from asks, so this returns no lines. Open items
 that only wait for a date (rule 11) or on someone outside (rule 15) are released, one line each; a held step that
 waits on the outside world (rule 18) becomes a timed dispatch or a start condition (later.route)."""
    out = []
    for it in items(state, ("open", "stuck", "resumed", "duty", "doing")):
        if it.get("kind") in ("entry", "schedule"):           # rule 12: the former "open the entry first" items
            ask(state, {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")},
                {"step": it.get("personal_step") or it["step"], "blocked_on": it.get("personal_why") or ""})
            it.update(status="asked", who="user", closed=now_iso(), closed_by="")
            save(state, it)
    for it in items(state, ("open",)):
        if it.get("blocked_on") and now_on(it):               # rule 26
            own = now_on(it)["step"].startswith(OWN_ON)
            it.update(now_on(it), cleared_from=it["blocked_on"], cleared_by="self" if own else "backend", tries=0)
            save(state, it)
    for it in items(state, ("open", "stuck", "resumed")):
        if it.get("who") != "user" and external_wait(it):     # rule 15: the project's own line follows it
            it.update(status="dropped", closed=now_iso(), closed_by="external")
            save(state, it)
            out.append((it.get("origin"), external_line(it["project"], it)))
        elif it.get("status") != "stuck" and outside(it) and not blocked.needs_him(i18n.t("server.pending.step_dot", step=it['step'], blocked_on=it.get('blocked_on') or '')) \
                and not (selfdo.agent_can(it) and WAITS_ON_HIM.search(it.get("blocked_on") or "")):     # rule 18
            it.update(status="dropped", closed=now_iso(), closed_by="outside")
            save(state, it)
            out.append((it.get("origin"), defer(state, {"id": it["job"], "project": it["project"],
                                                        "origin": it.get("origin")}, it, it["id"])))
    for it in items(state, ("open", "stuck")):
        if blocked.needs_him(i18n.t("server.pending.step_dot", step=it['step'], blocked_on=it.get('blocked_on') or '')):     # rule 13
            blocked.report_step(state, {"id": it["job"], "project": it["project"], "origin": it.get("origin")}, it)
            it.update(status="dropped", closed=now_iso(), closed_by="blocked")
            save(state, it)
            continue
        if selfdo.test_wait(it) and (it.get("blocked_on") or it.get("who") != "agent"):     # rule 21
            it.update(self_test(it), status="open", cleared_from=it.get("blocked_on") or "", cleared_by="", tries=0)
            save(state, it)
            continue
        if selfdo.agent_can(it) and (it.get("who") == "user" or WAITS_ON_HIM.search(it.get("blocked_on") or "")):
            it.update(status="open", who="agent", cleared_from=it.get("blocked_on") or "", blocked_on="",
                      cleared_by="", tries=0)       # rule 12: the agent does it itself, back into its session
            save(state, it)
            continue
        if it.get("who") != "user" and not waits_on_him(it) and time_only(it):
            it.update(status="dropped", closed=now_iso(), closed_by="time")
            save(state, it)
            out.append((it.get("origin"), not_held_line(it["project"], it) if onboard_doc(it)
                        else defer(state, {"id": it["job"], "project": it["project"], "origin": it.get("origin")}, it, it["id"])))
            continue
        if it.get("who") != "user" and not waits_on_him(it):
            continue
        job = {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")}
        ask(state, job, {"step": it["step"], "blocked_on": it.get("blocked_on") or "", "question": it.get("question") or "",
                         "options": it.get("options") or []})
        it.update(status="asked", who="user", closed=now_iso(), closed_by="")
        save(state, it)
    return out


def judge_request(open_items, job) -> str:
    rows = "\n".join(i18n.t("prompts.pending.judge_row", id=it['id'], step=it['step'], project=it['project'], job=it['job'], blocked_on=it.get('blocked_on') or i18n.t("prompts.pending.none"), v6=i18n.t("prompts.pending.only_him") if it['who'] == 'user' else 'agent / AI Legion') for it in open_items)
    return (i18n.t("prompts.pending.judge_request", rows=rows, project=job['project'], id=job['id'], status=job.get('status'), prompt=(job.get('prompt') or '')[:3000], result=(job.get('result') or '')[:3000]))


def apply_verdicts(state, open_items, job, answer) -> list:
    """Store the judge's answer: returns [(item, 'done' | 'unblocked', why)] for the items it moved."""
    by = {it["id"]: it for it in open_items}
    moved = []
    for a in sorted((answer or {}).get("items") or [], key=lambda v: v.get("state") != "done"):
        it = by.get(a.get("id"))
        if not it or a.get("state") not in ("done", "unblocked"):
            continue
        try:
            current = load(state, it["id"])
            fields = ("job", "step", "blocked_on", "who", "tries", "from_jobs", "history", "resumed_as")
            if current.get("status") != "open" or current.get("closed") or any(
                    current.get(k) != it.get(k) for k in fields):
                continue
            it = current
            if it.get("depends_on") and load(state, it["depends_on"]).get("status") != "done":
                continue
        except (OSError, ValueError):
            continue
        if a["state"] == "unblocked" and (it.get("tries", 0) >= MAX_TRIES or
                still_blocked(a.get("why")) or not a.get("why") or
                (it.get("blocked_on") and a["why"].strip() == it["blocked_on"].strip())):
            continue
        if any(h.get("job") == job["id"] for h in it.get("history", [])):
            continue
        it["history"] = (it.get("history") or []) + [{"at": now_iso(), "job": job["id"], "state": a["state"],
                                                       "why": a.get("why") or ""}]
        if a["state"] == "done":
            why = unproven(it, job)                                             # rule 17
            if why:
                it.update(unproven=why)
                save(state, it)
                continue
            it.update(status="done", closed=now_iso(), closed_by=job["id"])
        else:
            # What made it his alone is gone, so an agent may do it now.
            it.pop("depends_on", None)
            it.update(ready_at=now_iso(), cleared_from=it.get("blocked_on") or "", blocked_on="", cleared_by=job["id"], cleared_why=a.get("why") or "",
                      who="tenthlegion" if it.get("who") == "tenthlegion" else "agent")
        save(state, it)
        moved.append((it, a["state"], a.get("why") or ""))
    return moved


def supersede(state, project, jobs, words, by="", why="") -> list:
    """Rule 22: drop PROJECT's open / stuck held steps from JOBS that are blocked and name one of WORDS; returns them."""
    keys = [norm(w) for w in words if norm(w)]
    out = []
    for it in items(state, ("open", "stuck")):
        src = set(it.get("from_jobs") or []) | {it.get("job")}
        if it.get("project") != project or not src & set(jobs):
            continue
        if not it.get("blocked_on") and it.get("status") != "stuck":
            continue
        text = norm(f"{it.get('step') or ''} {it.get('blocked_on') or ''}")
        if not any(k in text for k in keys):
            continue
        it.update(status="dropped", closed=now_iso(), closed_by="echo", superseded_by=by, superseded_why=why)
        save(state, it)
        out.append(it)
    return out


def resume_text(it) -> str:
    why = (i18n.t("prompts.pending.cleared", cleared_from=it.get('cleared_from') or i18n.t("prompts.pending.some_condition"), cleared_why=it.get('cleared_why'), cleared_by=it.get('cleared_by')) if it.get("cleared_by") else i18n.t("prompts.pending.no_condition"))
    return (i18n.t("prompts.pending.resume_text", step=it['step'], why=why, tries=it.get('tries', 0), MAX_TRIES=MAX_TRIES))


def notice_resumed(it, nxt_id) -> str:
    why = i18n.t("server.pending.paren", cleared_why=it['cleared_why']) if it.get("cleared_why") else ""
    return outlet.process(i18n.t("server.pending.resumed", project=it['project'], step=it['step'], why=why, nxt_id=nxt_id))


def notice_done_elsewhere(it, job, why) -> str:
    return outlet.process(i18n.t("server.pending.done_elsewhere", project=it['project'], step=it['step'], project2=job['project'], id=job['id'], why=why))


def latest(job_id, read, cont):
    """The last job in the continuation chain that took over JOB_ID's session, or None if it was never continued."""
    seen, nxt = {job_id}, None
    try:
        cur = read(job_id)
        while True:
            jid = cont(cur)
            if not jid or jid in seen:
                return nxt
            seen.add(jid)
            nxt, cur = jid, read(jid)
    except Exception:                        # noqa: BLE001 (a vanished record ends the chain where it is)
        return nxt


def sweep(state, read, cont, ended, dispatcher=None) -> list:
    """Open agent items whose job was continued now go with that session (rule 10: resumed into the latest
 continuation, silently). Resumed items whose job ended without settling them (a capture that missed them, or one
 that ran before every return was settled): when a continuation took that session over the item follows it, else
 the item is settled from that job's end once its report is out. READ(id) -> job record, CONT(job) -> id of the job
 that continued it or None, ENDED = ended job statuses. Returns [(origin, chat line)]."""
    out, rows = [], None            # rows: one reading of every item for the jobs with nothing left to settle
    for it in items(state, ("open",)):
        if it.get("who") == "tenthlegion" or it.get("depends_on") or (it.get("blocked_on") and (it.get("sources") or it.get("tries"))):
            continue
        nxt = latest(it["job"], read, cont)
        if nxt and nxt not in (it.get("from_jobs") or []):       # that one ended and left it open: it would wait there for good (M0007,)
            it.update(status="resumed", resumed_as=nxt)
            save(state, it)
    for it in items(state, ("resumed",)):
        try:
            job = read(it["resumed_as"])
        except Exception:                    # noqa: BLE001 (a vanished record is left to the patrol)
            continue
        if job.get("status") not in ended:
            continue
        nxt = cont(job)
        if nxt:
            it["resumed_as"] = nxt
            save(state, it)
            rows = None
            continue
        if job.get("notified"):
            rows = items(state, None) if rows is None else rows
            if not held_for(state, job, rows) and any(job["id"] in (x.get("from_jobs") or []) for x in rows):
                continue                     # settled before (capture would find nothing): 44 such a round, 2026-12-16
            rows = None
            out += [(it.get("origin"), x) for x in capture(state, job, dispatcher)[1]]
    return out


def panel_rows(state, live=None) -> list:
    """Open / stuck items as rows for the web job panel (kind 'pending'; opening one opens its job), one row per source
 job (rule 10). Resumed items get no row: the live job they went back into is on the panel already. LIVE is kept
 for callers and unused."""
    groups = {}
    for it in items(state, SHOWN):
        groups.setdefault(it["job"], []).append(it)
    held = waiting() if groups else []
    groups = {j: its for j, its in groups.items() if any(x["who"] == "user" for x in its) or not notyet_of(j, held)}     # rule 25
    out = []
    for job, its in groups.items():
        its.sort(key=lambda x: x.get("created") or "")
        first, n = its[0], len(its)
        try:
            t = datetime.fromisoformat(first["created"]).replace(tzinfo=TZ).timestamp()
        except (KeyError, ValueError):
            t = 0
        blocked = next((x.get("blocked_on") for x in its if x.get("blocked_on")), "")
        out.append({"kind": "pending", "id": first["id"], "job": job, "project": first["project"],
                    "seq": first.get("seq"), "task": first["step"] + (i18n.t("server.pending.n_steps", n=n) if n > 1 else ""),
                    "blocked": blocked, "who": "user" if any(x["who"] == "user" for x in its) else first["who"],
                    "status": "pending-stuck" if all(x["status"] == "stuck" for x in its) else "pending-open",
                    "started": t, "ended": None, "cost": None, "followups": [], "brief": None, "ask": None,
                    "items": [x["id"] for x in its]})
    return out
