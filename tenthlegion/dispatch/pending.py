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
7. Ask in chat, once, never a reminder (the user: only time-bound items are important reminders; questions for the user
 you may ask proactively"): once every step for the user had become a next-day reminder, dozens of them, the same
 question two or three times. Now a question or manual step for him is only asked in the chat: ask records it in
 asks.json unless the same step was already asked (same normalized question / step text within ASK_DEDUPE_DAYS,
 or the same job / session and step; old reminders.json records that were asked count too), and asks puts every
 not-yet-asked one to him at once, one merged message per chat (the patrol folds them into its digest). His reply
 reaches the job's own session the usual way (the router follows the job named in the message). Only a step with a
 real time node (interview, exam, deadline) may become a reminder: dated_reminder is that single place, off
 (DATED_REMINDERS) since leftovers carry no due time yet. reminders.json is kept as history and no longer written,
 retried or deleted from.
8. A standing round's own steps are not held: jobhunt's application line /
 standing-line rounds left retry / chase / re-check items, each already written into the project's own
 deferred-tasks ledger and taken up by the line's next round (it restarts within minutes, standing.py), so holding them
 here only doubled the line's own queue on the panel. capture now says one line for an agent step of a standing
 round (its `standing` mark) and holds nothing; a step for the user is still asked (rule 7).
9. Tenth Legion's own duty is done at once, never held: a project recorded that
 an accepted interview left a reminder-note edit marked "needs Tenth Legion to rebuild"
 (an agent may only add / delete reminders); it sat on the panel as held until he saw it. A step that is Tenth Legion's own
 duty is who="tenthlegion"
 (the verdict says so, or TENTHLEGION_DUTY backstops it): capture stores it as status "duty" (never on the panel), and the
 dispatch watcher runs Tenth Legion itself on it in the workspace right away (dispatch.pending_duties: claim_duties ->
 duty_request -> finish_duty); the chat gets one line with the result (duty_notices). Only a duty step that waits on an
 outside condition (waits_outside) is held, and once cleared it goes to Tenth Legion, not back into the agent's session.
 If Tenth Legion finds it needs the user it is asked (rule 7); if it fails it stops as stuck with the reason.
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
 Tenth Legion duty to add an important-items reminder. A lookup reported from what is known now is done, not a leftover
 (supervise VERDICT_SYSTEM). settle and migrate release such items the same way.
 Onboarding papers: a project held "check the contract terms once the formal contract is issued" blocked on "waiting for the other side to issue it",
 which only arrives at onboarding; no date word, so time_only missed it, and a held item is pushed by
 the patrol, which can send an agent to ask HR for it. A step that waits for a document the other side only hands over
 at onboarding / formal signing (labour contract, NDA, non-compete, onboarding papers), or for onboarding itself
 (onboard_doc), is time-only too: not held, never a reminder duty, and its line says nobody asks the company for it;
 at most the project notes it in its own ledger (supervise VERDICT_SYSTEM says the same to the verdict).
12. Self-do, and the user's own steps scheduled: jobhunt held "wait for the user to log in to a job portal" and RESEARCH
 asked the user to log in to third-party sites. A step marked as the user's that an agent can do itself (a login, a code, a lookup:
 selfdo.agent_can) is never his: leftovers keeps it the agent's with nothing to wait on, so it goes straight back
 into its session, migrate clears such a held item the same way, and waits_on_him no longer counts it. A step
 only he can do by law (face verification, payment, signing: selfdo.personal) is not only told to him either: ask
 turns it into a Tenth Legion duty (kind "schedule") that writes a ○ row into his Timeline at his next working slot
 (where, how long, deadline) and, with a deadline, an important-items reminder;
 the chat gets one line saying where it was scheduled. Questions and decisions are still asked (rule 7).
 Entry first: a face-verification row only said
 a bare app path to face verification, and the user had nothing to act on. Now ask first makes an agent item (kind "entry") that
 goes back into the step's own job session (dispatch.follow, entry_text): open the entry and end with one
 `ENTRY: <...>` line, a QR-page screenshot (absolute PNG path) for a scan / face step (SCAN), the page's https link
 for any other. settle_entry reads it from the continuation's result (entry_of: the screenshot must exist, the link
 must be https): with one, the chat gets the entry (the screenshot as an image) and only then the "schedule" duty is
 made, carrying the entry, so the Timeline row and the 📅 line both say where it is. Without one nothing is
 scheduled and he is not told to do it: the item goes back once more, then stops stuck (one line saying the agent
 could not open it, nothing put on him). A "schedule" duty without an entry (made before this) is turned back into
 an entry item first (claim_duties).
13. A channel only he can unblock: a step that is a login the agent already tried
 and that needs his own phone or face (scan a QR with his app, approve on his phone, re-link a device:
 blocked.needs_him) is neither held nor sent back to the agent (rule 12 would loop it) nor asked: leftovers marks
 it who="block", capture / settle / migrate report it to blocked.py, which tells him at once and makes a
 reminder if the user has not acted in 30 minutes (deleted once the channel works again).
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
16. What he already handed to Tenth Legion is done, not held:
 the user said that once three conditions are met Tenth Legion sends some files over a chat app;
 the project confirmed the conditions, yet the verdict's leftover "Tenth Legion, per the user's words ... send the files"
 was stored as an agent's held step and kept back (rule 14 b) until the user
 asked again. A step that names Tenth Legion as the doer and cites his words, whose job's request or follow-ups really carry
 the user's own words from within AUTH_HOURS of its end that hand it to Tenth Legion ("you do it", or an explicit
 instruction) and share the step's matter, and that waits on nothing of his (authorized) is
 Tenth Legion's (who "tenthlegion", kind "authorized", his words kept on it): with nothing blocking it is a duty run at once
 (rule 9; duty_request tells Tenth Legion to check the condition and that nobody did it already, then do only that; the
 run gets the MCP servers the step needs, dispatch.run_duty), the report gets one "not held" line; still blocked by
 another job, it is held and, once cleared, goes to Tenth Legion. A send rule 14 gates still needs his explicit words.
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
 for his answer. A dated reminder (dated_reminder, switched off by DATED_REMINDERS) reads the same sources since its
 job started before it is made.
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

Python 3.9 compatible (imported by the Tenth Legion service).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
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
import selfdo
import tripjob
from blocked import localtz  # the user's local zone (core/localtz.py), one import path
from blocked import i18n, owner  # interface language (core/i18n.py) of the chat lines

TZ = localtz.STORE
MAX_TRIES = int(os.environ.get("PENDING_MAX_TRIES") or 2)
RETRY_SEC = 300             # a failed unblock check is retried at most this often (the judge may be down)
REMIND_LIST = localtz.setting("reminders_list", "Tenth Legion")   # the Reminders list (config `reminders_list`)
DATED_REMINDERS = False     # only a step with an explicit due time may become a reminder; none carries one yet
ASK_DEDUPE_DAYS = 7         # the same question is not asked again within this many days
ANSWER_HOURS = 12           # a follow of the user's into a job asked within this many hours answers that question
REMIND_DIR = Path(__file__).resolve().parents[2] / "skills" / "reminders-date"
MATCH = 0.6                 # step-text similarity at which a leftover restates one of several items a job took back
TOPIC_CHARS = 6             # a shared run this long (normalized) puts a held step on the matter of a question (rule 14)
OPEN = ("open", "resumed")
# A step that waits on the user himself (his answer, a value, a decision, his login): only he can do it.
WAITS_ON_HIM = re.compile(i18n.pattern("patterns.pending.waits_on_him"), re.I)
ASKING = re.compile(i18n.pattern("patterns.pending.asking"))   # a blocker that asks him for an answer
MAX_OPTIONS = 12
SHOWN = ("open", "stuck")      # resumed items show as the live job they went back into (rule 10)
# Tenth Legion's own duty (rule 9): its reminders, and its four writable Notes folders; code / page work is never duty.
TENTHLEGION_DUTY = re.compile(i18n.pattern("patterns.pending.tenthlegion_duty"), re.I)
NOT_DUTY = re.compile(i18n.pattern("patterns.pending.not_duty"), re.I)
OUTSIDE = re.compile(i18n.pattern("patterns.pending.outside"))
NOT_OUTSIDE = re.compile(i18n.pattern("patterns.pending.not_outside"), re.I)
# Rule 11: a blocker that is only a date / a later publication, and one that something will clear (tool, result, reply).
WHEN = re.compile(i18n.pattern("patterns.pending.when"))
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
# Rule 16: a step that names Tenth Legion as its doer and cites the user's words; his own quoted words in a job's request.
TENTHLEGION_DOER = re.compile(i18n.pattern("patterns.pending.tenthlegion_doer"), re.I)
CITES = re.compile(i18n.pattern("patterns.pending.cites"), re.I)
QUOTE = re.compile(i18n.pattern("patterns.pending.quote"))
ASSIGN = re.compile(i18n.pattern("patterns.pending.assign"), re.I)   # his words handing it to Tenth Legion
RUN_CHARS = 2               # shared run that puts his words on the step's matter
AUTH_HOURS = 12             # his words this long before a job ended still count as tonight's (rule 16)
DUTY_STALE_SEC = 1200       # a duty claimed this long ago with no result (the service restarted) is run again
# Rule 12 entry: a step done by scanning (QR / face) needs a QR-page screenshot, any other step its page's link.
SCAN = re.compile(i18n.pattern("patterns.pending.scan"), re.I)
ENTRY_LINE = re.compile(r"^[\s>*`-]*ENTRY\s*[:\uff1a]\s*(.+?)\s*$", re.M | re.I)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic"}
DUTY_SCHEMA = {
    "type": "object",
    "properties": {"outcome": {"type": "string", "enum": ["done", "needs_him", "failed"]}, "result": {"type": "string"},
                   "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}},
    "required": ["outcome", "result", "question", "options"],
}

UNBLOCK_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"}, "state": {"type": "string", "enum": ["unblocked", "done", "still"]},
        "why": {"type": "string"}}, "required": ["id", "state", "why"]}}},
    "required": ["items"],
}
UNBLOCK_SYSTEM = owner.fill("""You help Tenth Legion, <NAME>'s assistant, keep track of steps that dispatched jobs left unfinished.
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


def items(state, statuses=OPEN) -> list:
    """Items whose status is in STATUSES; unchanged files come from a stat-keyed cache, each call gets fresh copies."""
    import marshal
    out = []
    for p in sorted(home(state).glob("P*.json")) if home(state).exists() else []:
        try:
            st = p.stat()
            sig, hit = (st.st_mtime_ns, st.st_size), _ITEMS_CACHE.get(str(p))
            if hit is None or hit[0] != sig:
                hit = _ITEMS_CACHE[str(p)] = (sig, marshal.dumps(json.loads(p.read_text(encoding="utf-8"))))
            it = marshal.loads(hit[1])
        except (OSError, ValueError):
            continue
        if statuses is None or it.get("status") in statuses:
            out.append(it)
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
    """Whether a step (its text or what it is blocked on) waits on the user himself; a login / code / lookup never does,
 nor opening the entry to his own step (rule 12)."""
    if x.get("kind") == "entry":
        return False
    return bool(WAITS_ON_HIM.search(f"{x.get('step') or ''} {x.get('blocked_on') or ''}")) and not selfdo.agent_can(x)


def is_duty(x) -> bool:
    """Whether a step is Tenth Legion's own duty (reminders, Timeline / Cycle / Gym / Events notes), not project work."""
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
    if onboard_doc(x):
        return True
    if b:
        return bool(WHEN.search(b)) and not CLEARS.search(b)
    return bool(DATE_STEP.search(step)) and not CLEARS.search(step.split(i18n.pattern("patterns.pending.still_not"))[0])


def external_wait(x) -> bool:
    """Rule 15: a step that waits on a reply or an act from someone outside (HR, a company, a landlord, support), not on
 the user (asked, rule 7) nor on another agent / job (held)."""
    b, step = x.get("blocked_on") or "", x.get("step") or ""
    if x.get("kind") == "entry" or WAITS_ON_HIM.search(f"{step} {b}"):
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
    if not b.strip():
        return True
    if AGENT_WORK.search(b):
        return True
    if OTHER_SIDE.search(b):
        return False
    return bool(DELIVERY.search(b)) or any(n.lower() in b.lower() for n in _projects())


def outside(x) -> bool:
    """Rule 18: a step an agent / Tenth Legion would hold that waits on the outside world (an event, a date, the other side's
 act, a document not issued yet), not on another agent, the user or a step of his own."""
    if x.get("who") in ("user", "block", "done") or x.get("kind") in ("entry", "schedule", "authorized"):
        return False
    if HUMAN.search(x.get("blocked_on") or "") or selfdo.agent_can(x):
        return False
    return not waits_on_him(x) and not agent_wait(x)


def defer(state, job, x, pid="") -> str:
    """Rule 18: route a future action waiting on the outside world to a timed dispatch or a start condition (later.py)."""
    try:
        return later.route(state, x, job, pid)[2]
    except Exception as e:      # noqa: BLE001 a failed schedule still keeps the step as a start condition
        row = later.remember(state, x, job, pid)
        return i18n.t("server.pending.defer_failed", step=x['step'][:120], error=e, project=row['project'], id=row['id'])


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


def authorized(x, job) -> list:
    """Rule 16: his words that hand step X to Tenth Legion, when X names Tenth Legion as its doer, cites them, is not code work and
 waits on nothing of his; [] otherwise. A send rule 14 gates needs one of them to be an explicit instruction."""
    step = x.get("step") or ""
    if x.get("kind") == "entry" or NOT_DUTY.search(step) or waits_on_him(x):
        return []
    if not (TENTHLEGION_DOER.search(step) and CITES.search(step)):
        return []
    words = [w for w in his_words(job or {}) if (ASSIGN.search(w) or outward.explicit(w)) and _shares(w, step)]
    if words and outward.gated(step) and not any(outward.explicit(w) for w in words):
        return []
    return words


def _shares(a, b) -> bool:
    """Whether his words A and step B share a run of RUN_CHARS (normalized): the words are about this step."""
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b)).size >= RUN_CHARS


def authorized_line(x) -> str:
    said = i18n.t("prompts.pending.quote_join").join(x.get("his_words") or [])[:80]
    return i18n.t("server.pending.authorized", step=x['step'][:120], said=said)


def external_line(project, x) -> str:
    return i18n.t("server.pending.external", step=x['step'], project=project)


def deadline_duty(x):
    """Rule 11: a time-only step with a concrete deadline day becomes Tenth Legion's reminder duty; None otherwise."""
    text = f"{x.get('step') or ''} {x.get('blocked_on') or ''}"
    if not (DEADLINE.search(text) and DAY.search(text)):
        return None
    return dict(x, step=i18n.t("server.pending.deadline_duty", step=x['step'])[:300], who="tenthlegion", blocked_on="")


SELF_TEST = i18n.t("server.pending.self_test")


def self_test(x) -> dict:
    """Rule 21: the fields that turn a step waiting for his try into the agent's own end-to-end check."""
    step = x.get("step") or ""
    return {"who": "agent", "blocked_on": "", "question": "", "options": [],
            "step": step if step.startswith(SELF_TEST) else (SELF_TEST + step)[:300]}


def leftovers(job) -> list:
    """The leftover steps of a job's final verdict, normalised; [] when it left nothing (or was not judged). A step
 the verdict gave to an agent but that waits on the user himself is his (who=user)."""
    rounds = (job.get("supervise") or {}).get("rounds") or []
    out = []
    for x in (rounds[-1].get("leftover") if rounds else None) or []:
        step = " ".join(str((x or {}).get("step") or "").split())
        if not step:
            continue
        opts = [" ".join(str(o).split())[:80] for o in (x.get("options") or []) if str(o).strip()][:MAX_OPTIONS]
        it = {"step": step[:300], "who": x.get("who") if x.get("who") in ("user", "done", "tenthlegion") else "agent",
              "blocked_on": " ".join(str(x.get("blocked_on") or "").split())[:300],
              "question": " ".join(str(x.get("question") or "").split())[:300], "options": opts}
        if selfdo.test_wait(it):            # rule 21: a test he would run is the agent's own
            it.update(self_test(it))
        elif blocked.needs_him(i18n.t("server.pending.step_dot", step=it['step'], blocked_on=it['blocked_on'])) or blocked.not_his(
                {"subject": it["step"], "reason": it["blocked_on"]}):     # rule 13; blocked rule 14 drops a native-push ask
            it["who"] = "block"
        elif it["who"] == "user" and selfdo.agent_can(it):    # rule 12: his login / lookup is the agent's own step
            it.update(who="agent", blocked_on="")
        elif it["who"] in ("agent", "tenthlegion") and authorized(it, job):     # rule 16: he already handed it to Tenth Legion
            it.update(who="tenthlegion", kind="authorized", his_words=authorized(it, job)[-3:])
        elif it["who"] in ("agent", "tenthlegion") and waits_on_him(it):
            it["who"] = "user"
        elif it["who"] == "agent" and is_duty(it):
            it["who"] = "tenthlegion"
        if it["who"] == "tenthlegion" and not waits_outside(it) and it.get("kind") != "authorized":
            it["blocked_on"] = ""           # "an agent cannot edit a reminder" is why it is Tenth Legion's, not a wait
        out.append(it)
    return out


def ready(it) -> bool:
    """An item an agent may do and that waits on nothing goes back at once, unless only his word may start it or it
 waits for his answer (rule 14)."""
    return (it["status"] == "open" and it["who"] == "agent" and not it.get("blocked_on")
            and not it.get("waits_answer") and not gated(it))


def gated(it) -> list:
    """Rule 14 (a): what in an agent's step only the user's explicit word may start (outward.gated labels)."""
    if it.get("kind") == "entry" or it.get("who") not in ("agent", None):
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
    ask(state, job, {"step": it["step"], "blocked_on": i18n.t("server.pending.gate_blocked", what=what),
                     "question": i18n.t("server.pending.gate_question", step=it['step'][:80], what=what,
                                        project=it['project']),
                     "options": [], "gate": True}, schedule=False)
    it.update(status="asked", who="user", closed=now_iso(), closed_by="", gated=labels)
    save(state, it)
    return i18n.t("server.pending.gate_line", project=it['project'], step=it['step'][:80], what=what)


def hold_back(state) -> list:
    """Rule 14, every tick before anything goes back: a gated step is asked instead of brought back; a step on a matter
 he has an unanswered question about waits for his answer. Returns [(origin, chat line)]."""
    out, recs = [], ask_records(state)
    for it in items(state, ("open", "stuck")):
        if gated(it) and (it["status"] == "stuck" or not it.get("blocked_on")):
            out.append((it.get("origin"), gate(state, it)))
            continue
        if it["status"] != "open" or it.get("who") != "agent" or it.get("kind") == "entry":
            continue                # opening the entry to his own step (rule 12) is what his record waits for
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


def held_for(state, job) -> list:
    """Items brought back into JOB and not yet settled by it: named on the job (pending_items, or the older single
 pending_item) or pointing at it (resumed_as)."""
    ids = set(job.get("pending_items") or []) | ({job["pending_item"]} if job.get("pending_item") else set())
    return [it for it in items(state, OPEN) if (it["id"] in ids or it.get("resumed_as") == job["id"])
            and job["id"] not in (it.get("from_jobs") or [])]


def match(it, left):
    """The leftover that restates IT when a job took back several items: the most similar step, None below MATCH."""
    score = lambda x: SequenceMatcher(None, it["step"], x["step"]).ratio()
    best = max(left, key=score, default=None)
    return best if best is not None and score(best) >= MATCH else None


def settle(state, job, it, ok, left) -> list:
    """Close, reopen, hand to the user or stop one item after the job it went back into ended; returns chat lines."""
    if it.get("kind") == "entry":
        return settle_entry(state, job, it)
    lines = []
    it["from_jobs"] = (it.get("from_jobs") or []) + [job["id"]]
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
        elif nxt["who"] == "tenthlegion":    # rule 9: Tenth Legion takes it over at once
            it.update(status="open" if nxt["blocked_on"] else "duty", who="tenthlegion", blocked_on=nxt["blocked_on"])
        else:
            it.update(status="open", who="agent", blocked_on=nxt["blocked_on"])
            lines.append(i18n.t("server.pending.not_yet", project=it['project'], step=it['step'],
                                blocked=it['blocked_on'] or i18n.t("server.pending.see_result")))
    save(state, it)
    return lines


def unproven(it, job) -> str:
    """Rule 17: why JOB's result does not prove IT done ("" = it does), by the shared completion gate."""
    try:
        res = donecheck.verify(str(job.get("result") or ""), f"{it.get('step') or ''}\n{job.get('prompt') or ''}",
                               by=job.get("id") or "", items=donecheck.matters.item_keys(it.get("step") or ""))
    except Exception as e:      # noqa: BLE001 a broken check never closes a step
        return i18n.t("server.pending.check_error", error=repr(e))[:120]
    return "" if res["ok"] else i18n.t("server.pending.sep").join(res["problems"][:3])


def entry_kind(x) -> str:
    """Rule 12: "scan" for a step done by scanning a code / the face (needs a QR-page screenshot), else "link"."""
    return "scan" if SCAN.search(f"{x.get('personal_step') or x.get('step') or ''}") else "link"


def entry_of(it, result):
    """Rule 12: the entry the agent handed over in RESULT (its last `ENTRY:` line): an existing screenshot for a scan
 step, an https link for any other; None when there is none usable."""
    scan = entry_kind(it) == "scan"
    for raw in reversed(ENTRY_LINE.findall(str(result or ""))):
        v = raw.strip().rstrip("\u3002.\uff0c,\uff1b;").strip("`<>*\"' ")
        m = re.match(r"!?\[[^\]]*\]\(\s*<?([^)>\s]+)>?\s*\)", v)
        v = (m.group(1) if m else v).rstrip("\u3002.\uff0c,\uff1b;")
        if scan:
            f = Path(v[7:] if v.startswith("file://") else v).expanduser()
            if f.is_absolute() and f.suffix.lower() in IMAGE_EXT and f.is_file() and f.stat().st_size > 0:
                return str(f)
        elif re.fullmatch(r"https://\S+", v):
            return v
    return None


def entry_line(it) -> str:
    """The chat line that hands the user the entry (a screenshot is shown as an image, rich.py)."""
    head = i18n.t("server.pending.entry_head", project=it['project'], step=it.get('personal_step'))
    if entry_kind(it) == "scan":
        return i18n.t("server.pending.entry_scan", head=head, step=it.get('personal_step'), entry=it['entry'])
    return i18n.t("server.pending.entry_link", head=head, entry=it['entry'])


def settle_entry(state, job, it) -> list:
    """Rule 12: after the session asked to open the entry ended: with an entry, hand it over and make the schedule duty
 (carrying it); without one, back once more, then stuck. Never scheduled or put on him without an entry."""
    it["from_jobs"] = (it.get("from_jobs") or []) + [job["id"]]
    entry = entry_of(it, job.get("result"))
    if entry:
        it.update(status="done", closed=now_iso(), closed_by=job["id"], entry=entry)
        save(state, it)
        src = {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")}
        new_item(state, src, {"step": i18n.t("server.pending.to_timeline", personal_step=it['personal_step'])[:300], "who": "tenthlegion",
                              "blocked_on": "", "kind": "schedule", "personal_step": it["personal_step"],
                              "personal_why": it.get("personal_why") or "", "entry": entry,
                              "entry_kind": entry_kind(it), "entry_from": job["id"]}, "duty")
        return [entry_line(it)]
    why = i18n.t("server.pending.no_entry_scan" if entry_kind(it) == "scan" else "server.pending.no_entry_link")
    if it.get("tries", 0) >= MAX_TRIES:
        it.update(status="stuck", blocked_on=why)
        save(state, it)
        return [i18n.t("server.pending.entry_stuck", project=it['project'], step=it['personal_step'], tries=it['tries'],
                       why=why)]
    it.update(status="open", blocked_on="")
    save(state, it)
    return [i18n.t("server.pending.entry_retry", project=it['project'], step=it['personal_step'], why=why)]


def capture(state, job) -> tuple:
    """On a job's end: settle the items it was working on, store its new leftovers. Returns (items touched, chat lines).
 Idempotent per job (job id recorded on every item it created or settled)."""
    seen = any(job["id"] in (it.get("from_jobs") or []) for it in items(state, None))
    held = held_for(state, job)
    if seen and not held:
        return [], []
    left, touched, lines = leftovers(job), list(held), []
    ok = job.get("status") == "done" and (job.get("supervise") or {}).get("verdict") in ("done", None)
    if len(held) == 1:              # one item: every leftover of this turn is about it
        lines += settle(state, job, held[0], ok, left)
        return touched, [x for x in lines if x]
    for it in held:                 # several: each takes the leftover that restates it, the rest are new steps
        m = match(it, left)
        left = [x for x in left if x is not m]
        lines += settle(state, job, it, ok, [m] if m else [])
    if seen:
        return touched, [x for x in lines if x]
    line = job.get("standing")     # the mark standing.tick stamps on every round its line owns
    for x in left:
        if x["who"] == "done":
            lines.append(i18n.t("server.pending.checked", step=x['step']))
            continue
        if x["who"] == "block":         # rule 13: blocked.py tells him and keeps the reminder
            blocked.report_step(state, job, x)
            continue
        if x["who"] == "user":
            lines.append(ask(state, job, x))
            continue
        if x["who"] == "tenthlegion" and not x["blocked_on"]:     # rule 9: done by Tenth Legion now, its result is the line
            touched.append(new_item(state, job, x, "duty"))
            if x.get("kind") == "authorized":               # rule 16: say why it is not held
                lines.append(authorized_line(x))
            continue
        if line and x["who"] != "tenthlegion":    # rule 8: the line's next round takes it up by itself
            lines.append(i18n.t("server.pending.standing", step=x['step'], line=line.split('/')[-1]))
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
        it = new_item(state, job, x, "open")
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
    return touched, [x for x in lines if x]


def not_held_line(project, x) -> str:
    if onboard_doc(x):
        return i18n.t("server.pending.onboard", step=x['step'], project=project)
    when = x.get("blocked_on") or i18n.t("server.pending.some_date")
    return i18n.t("server.pending.time_only", step=x['step'], when=when, project=project)


def new_item(state, job, x, status) -> dict:
    it = {"id": "P" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4], "job": job["id"],
          "project": job["project"], "seq": job.get("seq"), "origin": job.get("origin"), "status": status,
          "created": now_iso(), "tries": 0, "from_jobs": [job["id"]], "history": [], **x}
    save(state, it)
    return it


def claim_duties(state) -> tuple:
    """Rule 9: the duty items to run now, marked "doing" (a cleared held duty included; a "doing" one whose run was
 lost is retried, stuck after MAX_TRIES). Returns (items to run, [(origin, chat line)] for the stuck)."""
    run, out, now = [], [], time.time()
    for it in items(state, ("duty", "doing", "open")):
        if it["status"] == "open" and (it.get("who") != "tenthlegion" or it.get("blocked_on")):
            continue
        if it.get("kind") == "schedule" and not it.get("entry"):     # rule 12: no entry yet, open it first
            it.update(status="open", who="agent", kind="entry", blocked_on="", tries=0,
                      step=i18n.t("server.pending.open_entry", personal_step=it.get('personal_step'))[:300])
            save(state, it)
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
    """The prompt Tenth Legion gets in its own workspace for one duty step."""
    job = job or {}
    if it.get("kind") == "schedule":
        return schedule_request(it, job)
    if it.get("kind") == "authorized":
        return authorized_request(it, job)
    why = i18n.t("prompts.pending.why_then", cleared_from=it['cleared_from'] or it.get('blocked_on')) if it.get("cleared_from") else ""
    return (i18n.t("prompts.pending.duty_request", project=it['project'], job=it['job'], step=it['step'], why=why, prompt=(job.get('prompt') or '')[:2000], result=(job.get('result') or '')[:2000]) + i18n.t("server.pending.one_sentence") + i18n.t("prompts.pending.duty_tail"))


def authorized_request(it, job) -> str:
    """Rule 16: the duty prompt for a step the user already handed to Tenth Legion in his own words, its condition now met."""
    said = i18n.t("prompts.pending.quote_join").join(it.get("his_words") or [])
    ups = "\n".join(f"- {f.get('at')}: {str(f.get('text') or '')[:800]}" for f in (job.get("followups") or [])[-4:])
    return (i18n.t("prompts.pending.authorized_request", project=it['project'], job=it['job'], step=it['step'], said=said, prompt=(job.get('prompt') or '')[:2000], ups=ups or i18n.t("prompts.pending.none_paren"), result=(job.get('result') or '')[:3000]) + i18n.t("server.pending.one_sentence") + i18n.t("prompts.pending.authorized_tail"))


def schedule_request(it, job) -> str:
    """Rule 12: the duty prompt that puts a step only the user can do into his Timeline (and a reminder with a deadline),
 with the entry the agent already opened written in the row."""
    why = i18n.t("prompts.pending.personal_why", personal_why=it['personal_why']) if it.get("personal_why") else ""
    where = (i18n.t("prompts.pending.entry_qr", entry=it.get('entry')) if it.get("entry_kind") == "scan" else
             i18n.t("prompts.pending.entry_link", entry=it.get('entry')))
    return (i18n.t("prompts.pending.schedule_request", project=it['project'], job=it['job'], personal_step=it.get('personal_step'), why=why) + where + i18n.t("prompts.pending.schedule_tail", name=localtz.name(), abbr=localtz.abbr(), prompt=(job.get('prompt') or '')[:2000], result=(job.get('result') or '')[:2000], t=i18n.t('server.pending.one_sentence')))


def finish_duty(state, it, ans, job=None):
    """Store what Tenth Legion did on a duty item (ANS: DUTY_SCHEMA, None when the run itself failed) and the one chat line
 duty_notices posts."""
    ans = ans or {"outcome": "failed", "result": i18n.t("server.pending.duty_no_result")}
    res = " ".join(str(ans.get("result") or "").split())[:200]
    it["history"] = (it.get("history") or []) + [{"at": now_iso(), "state": ans.get("outcome"), "why": res}]
    sched = it.get("kind") == "schedule"
    if ans.get("outcome") == "done":
        it.update(status="done", closed=now_iso(), closed_by="tenthlegion", result=res,
                  notice=i18n.t("server.pending.scheduled", project=it['project'], step=it.get('personal_step'),
                                result=res or i18n.t("server.pending.scheduled_default"))
                         + (i18n.t("server.pending.entry_above") if it.get("entry_kind") == "scan" else str(it.get("entry")))
                         if sched else i18n.t("server.pending.duty_done", project=it['project'], result=res or it['step']))
    elif ans.get("outcome") == "needs_him":
        it.update(status="asked", who="user", closed=now_iso(), closed_by="tenthlegion", result=res, notice="")
        ask(state, job or {"id": it["job"], "project": it["project"], "seq": it.get("seq"), "origin": it.get("origin")},
            {"step": it.get("personal_step") or it["step"], "blocked_on": res, "question": ans.get("question") or "",
             "options": ans.get("options") or []}, schedule=False)
    else:
        it.update(status="stuck", blocked_on=res, result=res,
                  notice=i18n.t("server.pending.duty_failed", project=it['project'], step=it['step'], result=res))
    save(state, it)


def duty_notices(state) -> list:
    """The result lines of duty items Tenth Legion finished since the last call, each posted once: [(origin, line)]."""
    out = []
    for it in items(state, ("done", "stuck")):
        if it.get("notice") and not it.get("noticed"):
            it["noticed"] = now_iso()
            save(state, it)
            out.append((it.get("origin"), it["notice"]))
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


def ask(state, job, x, schedule=True) -> str:
    """A step only the user can do: never held, asked once in the chat (asks sends it); returns the report line, ''
 when the same step was already asked. A step only he can do by law (rule 12) first goes back into its job's
 session to open its entry, and is scheduled in his Timeline only once that entry is in hand (settle_entry), unless
 SCHEDULE is off (that duty itself needed him)."""
    trip = tripjob.asks("\n".join(str(x.get(k) or "") for k in ("step", "question", "blocked_on"))
                        + " " + " ".join(map(str, x.get("options") or [])))
    if trip:                    # rule 20: a trip interview is not the user's decision
        return i18n.t("server.pending.trip", what=trip[0][:60])
    recs = ask_records(state)
    if _asked_before(state, job, x, recs if schedule else [r for r in recs if not r.get("scheduled")]):
        return ""
    if schedule and selfdo.personal(x):
        recs.append({"job": job.get("id"), "session": job.get("session") or job.get("resume"),
                     "project": job.get("project"), "seq": job.get("seq"), "origin": job.get("origin"),
                     "step": x["step"], "blocked_on": x.get("blocked_on") or "", "question": "", "options": [],
                     "created": now_iso(), "asked": now_iso(), "scheduled": True})
        _save_asks(state, recs)
        new_item(state, job, {"step": i18n.t("server.pending.open_entry_step", step=x['step'])[:300], "who": "agent",
                              "blocked_on": "", "kind": "entry", "personal_step": x["step"],
                              "personal_why": x.get("blocked_on") or ""}, "open")
        return ""
    recs.append({"job": job.get("id"), "session": job.get("session") or job.get("resume"), "project": job.get("project"),
                 "seq": job.get("seq"), "origin": job.get("origin"), "step": x["step"],
                 "blocked_on": x.get("blocked_on") or "", "question": x.get("question") or "",
                 "options": list(x.get("options") or []), "created": now_iso(), "asked": "", "gate": bool(x.get("gate"))})
    _save_asks(state, recs)
    dated = dated_reminder(state, job, x)
    return i18n.t("server.pending.ask_you", step=x['step']) + (i18n.t("server.pending.ask_dated", note=dated) if dated else "")


def dated_reminder(state, job, x) -> str:
    """The single place a step with a real time node
 may become an important-matters reminder. Off (DATED_REMINDERS) and fed no due time yet, so it makes none; returns a note."""
    if not DATED_REMINDERS or not x.get("due"):
        return ""
    try:                        # rule 19: read live first; a step already done gets no reminder
        since = datetime.fromisoformat(job.get("created") or "").replace(tzinfo=TZ).timestamp()
    except ValueError:
        since = time.time() - 3600
    done = livecheck.settled(state, x["step"], since, job.get("session") or job.get("resume") or "",
                             chat=blocked.CHAT_FILE)
    if done:
        return i18n.t("server.pending.reminder_skip", step=x['step'][:40], done=done[:60])
    cmd = _tool("REMIND", "add_reminder.swift")
    title = f"{x['step'][:40]} local {x['due'][5:]}"
    if cmd:
        try:
            ok = subprocess.run(cmd + ["--title", title, "--due", x["due"], "--notes", i18n.t("server.pending.reminder_source", job=job.get('id')),
                                       "--list", REMIND_LIST, "--tz", localtz.STORE_NAME],
                                capture_output=True, text=True, timeout=90).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            return i18n.t("server.pending.reminder_failed", zone=localtz.STORE_ABBR, due=x['due'][5:], list=REMIND_LIST)
    return i18n.t("server.pending.reminder_made", zone=localtz.STORE_ABBR, due=x['due'][5:], list=REMIND_LIST)


def ask_lines(rec) -> list:
    """The lines that ask the user one thing: [head, details...] (question and every option, or the step and why)."""
    seq = i18n.t("server.pending.seq", seq=rec.get('seq')) if rec.get("seq") else ""
    src = f"[{rec.get('project')}]{seq}"
    q = rec.get("question") or (rec.get("blocked_on") if ASKING.search(rec.get("blocked_on") or "") else "")
    if q or rec.get("options"):
        rows = [i18n.t("server.pending.answer", src=src, question=q or rec['step'])]
        if rec.get("options"):
            rows += [i18n.t("server.pending.options")] + [f"{i}. {o}" for i, o in enumerate(rec["options"], 1)]
        else:
            rows.append(i18n.t("server.pending.no_options"))
        return rows + [i18n.t("server.pending.for", step=rec['step'])]
    return [i18n.t("server.pending.do", src=src, step=rec['step'])] + (
        [i18n.t("server.pending.why_you", why=rec['blocked_on'])] if rec.get("blocked_on") else [])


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


def still_his(state, r) -> str:
    """Rule 19: why ask record R is no longer on him, read live right before it goes out ("" = ask it). Only a step
 to do (a question waits for his answer): his own words or a later agent of the same session say it was done."""
    if r.get("question") or r.get("options"):
        return ""
    try:
        since = datetime.fromisoformat(r.get("created") or "").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return ""
    return livecheck.settled(state, r.get("step") or "", since, r.get("session") or "", chat=blocked.CHAT_FILE)


def take_asks(state) -> list:
    """The records not yet put to the user, marked asked now (the caller sends them); one whose step the live sources
 show already done (still_his) is marked settled instead and not sent."""
    recs = ask_records(state)
    new = [r for r in recs if not r.get("asked")]
    for r in new:
        r["asked"] = now_iso()
        why = still_his(state, r)
        if why:
            r["settled"] = why
    if new:
        _save_asks(state, recs)
    return [r for r in new if not r.get("settled")]


def by_chat(recs) -> dict:
    groups = {}
    for r in recs:
        o = r.get("origin") or {}
        groups.setdefault((o.get("channel"), o.get("chat_id")), []).append(r)
    return groups


def asks(state) -> list:
    """Everything for the user not yet asked: one merged message per chat, each thing asked once. [(origin, message)]."""
    return [({"channel": ch, "chat_id": chat} if ch else None, ask_text(rs))
            for (ch, chat), rs in by_chat(take_asks(state)).items()]


def migrate(state) -> list:
    """Open items only the user can do:
 each is asked (ask) and leaves the hold. Its chat message comes from asks, so this returns no lines. Open items
 that only wait for a date (rule 11) or on someone outside (rule 15) are released, one line each; a held step that
 waits on the outside world (rule 18) becomes a timed dispatch or a start condition (later.route)."""
    out = []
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
        if it.get("kind") == "entry":           # rule 12: opening his entry is the agent's, it waits on nothing
            continue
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
    rows = "\n".join(i18n.t("prompts.pending.judge_row", id=it['id'], step=it['step'], project=it['project'], job=it['job'], blocked_on=it.get('blocked_on') or i18n.t("prompts.pending.none"), v6=i18n.t("prompts.pending.only_him") if it['who'] == 'user' else 'agent / Tenth Legion') for it in open_items)
    return (i18n.t("prompts.pending.judge_request", rows=rows, project=job['project'], id=job['id'], status=job.get('status'), prompt=(job.get('prompt') or '')[:3000], result=(job.get('result') or '')[:3000]))


def apply_verdicts(state, open_items, job, answer) -> list:
    """Store the judge's answer: returns [(item, 'done' | 'unblocked', why)] for the items it moved."""
    by = {it["id"]: it for it in open_items}
    moved = []
    for a in (answer or {}).get("items") or []:
        it = by.get(a.get("id"))
        if not it or a.get("state") not in ("done", "unblocked"):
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
            it.update(cleared_from=it.get("blocked_on") or "", blocked_on="", cleared_by=job["id"], cleared_why=a.get("why") or "",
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
    if it.get("kind") == "entry":
        return entry_text(it)
    why = (i18n.t("prompts.pending.cleared", cleared_from=it.get('cleared_from') or i18n.t("prompts.pending.some_condition"), cleared_why=it.get('cleared_why'), cleared_by=it.get('cleared_by')) if it.get("cleared_by") else i18n.t("prompts.pending.no_condition"))
    return (i18n.t("prompts.pending.resume_text", step=it['step'], why=why, tries=it.get('tries', 0), MAX_TRIES=MAX_TRIES))


def entry_text(it) -> str:
    """Rule 12: what the step's own session is told: open the entry to his step and hand it over, not do the step."""
    why = i18n.t("prompts.pending.paren", personal_why=it['personal_why']) if it.get("personal_why") else ""
    how = (i18n.t("prompts.pending.how_scan") if entry_kind(it) == "scan" else
           i18n.t("prompts.pending.how_link"))
    return (i18n.t("prompts.pending.entry_text", personal_step=it.get('personal_step'), why=why, how=how, tries=it.get('tries', 0), MAX_TRIES=MAX_TRIES))


def notice_resumed(it, nxt_id) -> str:
    why = i18n.t("server.pending.paren", cleared_why=it['cleared_why']) if it.get("cleared_why") else ""
    return i18n.t("server.pending.resumed", project=it['project'], step=it['step'], why=why, nxt_id=nxt_id)


def notice_done_elsewhere(it, job, why) -> str:
    return i18n.t("server.pending.done_elsewhere", project=it['project'], step=it['step'], project2=job['project'], id=job['id'], why=why)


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


def sweep(state, read, cont, ended) -> list:
    """Open agent items whose job was continued now go with that session (rule 10: resumed into the latest
 continuation, silently). Resumed items whose job ended without settling them (a capture that missed them, or one
 that ran before every return was settled): when a continuation took that session over the item follows it, else
 the item is settled from that job's end once its report is out. READ(id) -> job record, CONT(job) -> id of the job
 that continued it or None, ENDED = ended job statuses. Returns [(origin, chat line)]."""
    out = []
    for it in items(state, ("open",)):
        if it.get("who") == "tenthlegion" or it.get("kind") == "entry":   # rule 9 / 12: never silently into a session
            continue
        nxt = latest(it["job"], read, cont)
        if nxt:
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
            continue
        if job.get("notified"):
            out += [(it.get("origin"), x) for x in capture(state, job)[1]]
    return out


def panel_rows(state, live=None) -> list:
    """Open / stuck items as rows for the web job panel (kind 'pending'; opening one opens its job), one row per source
 job (rule 10). Resumed items get no row: the live job they went back into is on the panel already. LIVE is kept
 for callers and unused."""
    groups = {}
    for it in items(state, SHOWN):
        groups.setdefault(it["job"], []).append(it)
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
