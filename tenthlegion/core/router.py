# SPDX-License-Identifier: MIT
"""Intent router: every chat message is sorted before it reaches the AI Legion chat session.

 duty -> the chat session (Timeline, reminders, message digests, preferences, quick answers)
 project -> the runtime dispatches it itself (dispatch.submit, or dispatch.follow into the job already on that
 topic); the chat session only hears that it happened, so it never takes project work on

A message can be split: the duty part goes to the chat session, each project part to its project. tenthlegion-workspace
is a project like any other: changes to AI Legion's own code go to its agent too. The project list comes from the one
routing table (dispatch/registry.py); live jobs come from dispatch. Deciding is one small model call (classify);
messages that are plainly duty (slash commands, Timeline shorthand, Timeline details) skip it. When the classifier
fails, the keyword table still dispatches a message that names a project; only the rest falls back to the chat
session, whose tools cannot edit project folders anyway (core.claude.chat_settings).

INITIATIVE (the Initiative module's home project) only holds what AI Legion does unasked in free time: a part sent
there goes to the dedicated project on the same topic unless his own words ask for initiative work; with no such project
the message stays with the chat session, which is told to create one (gate_initiative).

Work no project in the routing table truly owns gets a project of its own (putting Google
A wallet task on someone else's Android phone went to machine-setup, this Mac's own setup, on the shared words "install /
set up"): the classifier answers project NEW with a folder name and a one-line purpose (rules 2, 5, 10), decide checks
them (new_part), and send carries out the same two steps as `dispatch.py new` + `run`: registry.create, then
dispatch.submit into it. A name the classifier cannot give validly keeps the part with the chat session, told to do
those two steps itself.

A split message reaches each project as its own part only, with a line saying which project (or AI Legion) has the rest
(prompt). When the user's words hold work back for AI Legion itself ("align with me first", "don't dispatch jobhunt", "what does jobhunt have to do with it", "wrong dispatch"),
the held parts are not dispatched: the chat session gets them with a note to align with him first (held_back, Router.decide).
Questions the user puts to AI Legion itself (facts, results, deadlines, "is it", "how long", "tell me") and choices that are the user's to
make are never only passed on: the
question sentences of every project part go to the chat session to be answered on the spot, a part that is nothing but
questions is not dispatched at all, and the project work in a mixed part is still dispatched (questions, Router.decide).
No dispatch goes out without a concrete background / current limits or problem / goal understood from the conversation, for a follow-up
too (brief_gaps): a part the classifier could not write them for, a failed classifier and a reroute without them all
stay with the chat session, which understands the message first and dispatches itself or asks him.
Every part dispatched here is something he handed over himself, so it goes out urgent (his
input-method fix sat held 10 min behind a standing line): a new job starts at once even when the Mac is tight,
a follow-up green-lights the job it joins (dispatch.follow urgent), and the governor freezes other work for it.

A message that names no project but points at "the thing now" ("today's practice problems", "what I'm doing now", "open it") is read
against today's Timeline (a request to open today's practice problems went to a coding-practice project on the word "practice"
while the user's row was a practice task with an open segment): the anchor row is the running hand row, else the not-started row whose
slot covers now, else the next ○ row (timeline_focus). The classifier sees it, and a vague reference is dispatched to
the project that row belongs to (by the routing table's keywords on the row name), with the row named in the prompt
(anchor_vague). A message naming a project keeps the ordinary routing.

Every routing is recorded (state/router/routes.jsonl) so it can be shown and changed: reroute(id, target) aborts the
jobs it started (or corrects the job it followed into) and sends the same words to TARGET, a project or "tenthlegion".
"""

import json
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import ai
import dispatch

from . import features, i18n, owner, localtz
from .home import desk
from .config import STATE_DIR, log

TENTHLEGION_TARGET = "tenthlegion"
ROUTES_FILE = STATE_DIR / "router" / "routes.jsonl"
ROUTES_KEEP = 300
ROUTER_MODEL = "sonnet"
ROUTER_TIMEOUT_S = 60
INITIATIVE_PROJECT = "INITIATIVE"     # default of cfg["initiative"]["home_project"]


def _p(name):
    """One recognizer of his words from every language pack (patterns.router.NAME), as a non-capturing group."""
    return "(?:" + i18n.pattern("patterns.router." + name) + ")"


CHAT_ONLY = re.compile(_p("chat_only"), re.I)
INITIATIVE_WORDS = ("initiative",) + tuple(i18n.pattern("patterns.router.initiative_words").split("|"))
NEW_TARGET = "NEW"                    # the classifier's project for work no project owns
# His words keeping work with AI Legion itself: the whole message (no project named), or the projects named in HOLD_ONE.
HOLD_ALL = (_p("hold_align"), _p("hold_talk_first"), _p("hold_your_view"), _p("hold_your_reading"), _p("hold_no_dispatch"),
            _p("hold_tenthlegion_first"), _p("hold_tenthlegion_handle"), _p("hold_talk_to_me"))
MISROUTE = _p("misroute")   # about the routing itself: always AI Legion's, even when a project is named
NEG = "(" + i18n.pattern("patterns.router.neg") + ")"
HOLD_ONE = (NEG + _p("hold_one_send"), _p("hold_one_part") + NEG + _p("hold_one_do"), _p("hold_one_unrelated"),
            _p("hold_one_not_its"))
# (CS101 exercise sheet): "discuss it first / don't rush to dispatch / wait for my confirmation" also holds the topic until he says go.
HOLD_TOPIC = (_p("hold_align"), _p("hold_talk_first"), _p("hold_no_dispatch"),
              _p("topic_discuss_first"), _p("topic_clear_first"), _p("topic_settle_before"),
              NEG + _p("topic_rush"),
              NEG + _p("topic_dispatch_tail"),
              NEG + _p("topic_let_it"),
              _p("topic_wait_me"))
HOLD_ALL += HOLD_TOPIC
# Talking it through with AI Legion itself: his view asked, a table / plan / explanation wanted from AI Legion (not from a project).
TALK = (_p("talk_discuss"), _p("talk_view"), _p("talk_table"), _p("talk_table_where"), _p("talk_table_fix"),
        _p("talk_explain"))
# Handing it on in the same breath ("have jobhunt list a table"): not a talk with AI Legion, the classifier decides.
DELEGATE = _p("delegate")
# His criticism of AI Legion itself: AI Legion owns it; never passed on to whatever job shares a word with it.
CRITIC = (_p("critic_irresponsible"), _p("critic_your_fault"), _p("critic_talk_direct"), _p("critic_beyond_dispatch"),
          _p("critic_separate"), _p("critic_misdispatch"))
# His go-ahead that ends a topic hold: "go do it / dispatch it / ok / do it like this"; a negated one ("don't go do it directly") is none.
GO = (_p("go_do"), _p("go_dispatch"), _p("go_as_said"), _p("go_like_this"), _p("go_ok_then"))
GO_BARE = _p("go_bare")
TOPIC_HOLD_TTL_S = 90 * 60      # a topic hold he never lifted lapses this long after the last message on it
TOPIC_RECENT_S = 10 * 60        # jobs touched this shortly before "discuss it first" are the topic being held
HOLDS_FILE = STATE_DIR / "router" / "holds.json"
FILE_LOCK = threading.Lock()   # shared by every Router (one per conversation, core/convhub.py)
# Questions he asks AI Legion itself. A sentence counts when, after its rhetorical tail tag is dropped, it still
# ends in a question mark / question particle, holds a question word or an A-not-A pair, or asks for the answer outright.
ASK_TAG = _p("ask_tag")
# A suggestion or a complaint said as a question ("...wouldn't that just work", "why is this so quiet"): not one to answer.
ASK_RHETORIC = _p("ask_rhetoric")
# A question placed after one of these is a job or a spec ("figure out when we leave tomorrow", "look at which project
# fits"), or a doubt ("not sure whether it will clash"), not his question to AI Legion, unless it still ends in a question
# mark or asks for the answer outright (ASK_MARKS[:2]).
ASK_TASK = _p("ask_task")
# An action inside a question sentence ("...why do you keep pausing, hurry and just do it"): the part is still dispatched, the question copied.
ASK_DO = _p("ask_do")
ASK_MARKS = (r"[\uff1f?]\s*$", _p("ask_answer_me"), _p("ask_particle"), _p("ask_words"), _p("ask_a_not_a"))
ASK_MIN_REST = 6     # what is left of a part once its questions are out must say at least this much to be dispatched
# "The thing now" without naming it: today's / now's task, "it" / "this" to open.
VAGUE = (_p("vague_today"), _p("vague_now"), _p("vague_open_it"), _p("vague_it_open"))
VAGUE_DO = _p("vague_do")
# A one-step ask he waits for at the Mac: open / show him a file or page. Not "opened" / "mode opened" (a report), not a
# negation, not a progress query; the clause must read as an ask (OPEN_ASK before it, or the verb leads / takes a softener).
OPEN_NOW = _p("open_now")
OPEN_ASK = _p("open_ask")
OPEN_WHY = i18n.t("server.router.open_why")
OPEN_NOTE = (i18n.t("prompts.router.open_note"))
FOCUS_WORD = {"running": i18n.t("server.router.focus_running"), "current": i18n.t("server.router.focus_current"), "next": i18n.t("server.router.focus_next")}
TIMELINE_TTL_S = 30
DUTIES = (i18n.t("prompts.router.duties"))
SCHEMA = {
    "type": "object",
    "properties": {
        "duty": {"type": "string"},
        "work": {"type": "array", "items": {"type": "object", "properties": {
            "project": {"type": "string"}, "follow": {"type": "string"}, "task": {"type": "string"},
            "background": {"type": "string", "description": "State the task context in Chinese (at least 6 Chinese characters, no placeholders)."},
            "problem": {"type": "string", "description": "Describe the specific issue or constraint in Chinese (at least 6 Chinese characters, no placeholders)."},
            "goal": {"type": "string", "description": "State the requested outcome in Chinese (at least 6 Chinese characters, no placeholders)."},
            "why": {"type": "string"}, "new_name": {"type": "string"}, "new_purpose": {"type": "string"},
            "new_routes": {"type": "array", "items": {"type": "string"}}},
            "required": ["project", "follow", "task", "background", "problem", "goal", "why"]}},
    },
    "required": ["duty", "work"],
}

SYSTEM = i18n.t("prompts.router.system_head") + dispatch.URGENT_RULE + i18n.t("prompts.router.system_tail")
REQUEST = owner.fill("""Live jobs (and recently STOPPED / WAITING ON <NAME_CAPS> ones):
{jobs}

Recent conversation (oldest first):
{recent}

<NAME>'s Timeline now:
{timeline}

Message to route:
{text}""")


def now_iso():
    return datetime.now(localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def _registry():
    """(prompt table, project names) from the one routing table; dispatch re-exports it when registry.py is absent."""
    try:
        import registry
        with_sync = getattr(registry, "sync", None)
        if with_sync:
            with_sync()
        return registry.prompt_rows(), [p["name"] for p in registry.active_projects()]
    except ImportError:
        return dispatch.registry_prompt(), [p["name"] for p in dispatch.projects()]


def _line(job):
    """The standing line a job is a round of (dispatch/standing.py), or None; never fails the routing."""
    try:
        return dispatch.line_of(job)
    except Exception:
        return None


def _waiting(job):
    """What a job ended waiting for the user to do ("" when it did not); never fails the routing."""
    try:
        return dispatch.waiting_on_him(job)
    except Exception:
        return ""


def _jobs_table(jobs):
    return "\n".join(i18n.t("prompts.router.jobs_row", id=j['id'], project=j['project'], v5=j.get('seq') or '?')
                     + (f" WAITING ON {owner.ref().upper()} ({need[:160]})" if (need := _waiting(j)) else
                        " STOPPED" if j.get("status") in dispatch.ENDED else "")
                     + (f" STANDING {line}" if (line := _line(j)) else "")
                     + f": {' '.join(j['prompt'].split())[:200]}" for j in jobs) or "(none)"


def _routing_result(r):
    """Validate the final judge response before any project or task is resolved."""
    if r.returncode or not r.stdout.strip():
        raise ValueError("judge process failed or returned no result")
    data = json.loads(r.stdout.strip().splitlines()[-1])
    if (not isinstance(data, dict) or data.get("is_error") or data.get("error")
            or data.get("type", "result") != "result" or data.get("subtype", "success") != "success"):
        raise ValueError("judge did not complete successfully")
    out = data.get("structured_output")
    if out is None:
        res = data.get("result")
        if not isinstance(res, str):
            raise ValueError("missing judge answer")
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    if not isinstance(out, dict) or not isinstance(out.get("duty"), str) or not isinstance(out.get("work"), list):
        raise ValueError("invalid routing decision")
    item = SCHEMA["properties"]["work"]["items"]
    unique, seen = [], set()
    for part in out["work"]:
        if not isinstance(part, dict) or not all(key in part for key in item["required"]):
            raise ValueError("incomplete routing task")
        for key, spec in item["properties"].items():
            if key not in part:
                continue
            value = part[key]
            if spec["type"] == "array":
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise ValueError("invalid routing list")
            elif not isinstance(value, str):
                raise ValueError("invalid routing field")
        # Some judges repeat a task in one answer. Never merge distinct briefs or follow targets.
        identity = json.dumps(part, sort_keys=True, ensure_ascii=False)
        if identity not in seen:
            seen.add(identity)
            unique.append(part)
    return data, {**out, "work": unique}


def model_classify(cfg, text, recent, table, jobs, timeline=""):
    """Ask the selected tool-free judge for a routing decision, or raise."""
    home = (cfg.get("initiative") or {}).get("home_project") or INITIATIVE_PROJECT
    system = SYSTEM.format(duties=DUTIES, table=table, initiative=home)          # stable across calls, so it stays cached
    request = REQUEST.format(jobs=_jobs_table(jobs), recent=recent or "(none)", timeline=timeline or "(none)", text=text)
    cmd = ai.Call(prompt=request, model=cfg.get("router_model", ROUTER_MODEL), effort="medium", system=system,
                  connectors=[], persist=False, schema=SCHEMA).command(ai.bin("judge", cfg["claude_bin"]))
    from .claude import claude_env
    # No CLAUDE.md, memory or skills: they are ~25K tokens rewritten into the cache on every call (~$0.10 vs ~$0.005).
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=cfg.get("router_timeout_s", ROUTER_TIMEOUT_S))
    data, out = _routing_result(r)
    u = data.get("usage") or {}
    log.info("router classify cost=%s dur=%sms in=%s cache_w=%s cache_r=%s", data.get("total_cost_usd"),
             data.get("duration_ms"), u.get("input_tokens"), u.get("cache_creation_input_tokens"),
             u.get("cache_read_input_tokens"))
    return out


def explicit_initiative(text):
    """His own words ask for initiative work (the only way a part may go to the Initiative home project)."""
    t = (text or "").lower()
    return any(w in t for w in INITIATIVE_WORDS)


def held_back(text, projects):
    """What his words keep with AI Legion itself: (hold_all, {project names}). PROJECTS are registry rows; a project
 counts by its name or an alias. A project-specific hold narrows a general one unless the message is about a
 wrong routing (MISROUTE), which is always AI Legion's."""
    t = " ".join((text or "").lower().split())
    named = set()
    for p in projects:
        for w in {p["name"], *p.get("aliases", [])}:
            if w and any(re.search(pat.format(w=re.escape(w.lower())), t) for pat in HOLD_ONE):
                named.add(p["name"])
    general = any(re.search(pat, t) for pat in HOLD_ALL)
    return bool(re.search(MISROUTE, t) or (general and not named)), named


def _flat(text):
    return " ".join((text or "").lower().split())


def talks_to_tenthlegion(text):
    """His words talk it through with AI Legion itself (TALK) without handing it on to a project in the same breath."""
    t = _flat(text)
    return any(re.search(p, t) for p in TALK) and not re.search(DELEGATE, t)


def criticises_tenthlegion(text):
    """His words criticise AI Legion's own behaviour (CRITIC)."""
    t = _flat(text)
    return any(re.search(p, t) for p in CRITIC)


def goes_ahead(text):
    """The user's words give the go-ahead (GO / GO_BARE); a go-word right after a negation ("don't just go do it") is none."""
    t = _flat(text)
    if re.search(GO_BARE, t):
        return True
    for s in re.findall(r"[^\u3002\uff01\uff1f!?\uff1b;\n]+[\u3002\uff01\uff1f!?\uff1b;]*", t):
        if asks_tenthlegion(s):
            continue                  # "should I do A or B?" asks, it does not say go
        for p in GO:
            for m in re.finditer(p, s):
                if not re.search(NEG + r"\S{0,4}$", s[max(0, m.start() - 6):m.start()]):
                    return True
    return False


def asks_tenthlegion(sentence):
    """True when SENTENCE is a question for AI Legion to answer (ASK_MARKS), not a rhetorical tag or suggestion."""
    t = re.sub(ASK_TAG, "", " ".join((sentence or "").split()))
    t = t.rstrip("\u3001\uff0c,~ ")
    if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", t) or re.search(ASK_RHETORIC, t):
        return False
    look = re.search(ASK_TASK, t)
    cut = look.start() if look else len(t)
    return any(re.search(m, t) for m in ASK_MARKS[:2]) or any(
        (hit := re.search(m, t)) and hit.start() < cut for m in ASK_MARKS[2:])


def questions(task):
    """(question sentences, only_questions) of one project part's words. ONLY_QUESTIONS is True when what is
 left once they are out says too little to dispatch, so the whole part stays with the chat session."""
    sents = [x.strip() for x in re.findall(r"[^\u3002\uff01\uff1f!?\uff1b;\n]+[\u3002\uff01\uff1f!?\uff1b;]*", task or "") if x.strip()]
    asks = [x for x in sents if asks_tenthlegion(x)]
    rest = re.sub(r"[\W_]+", "", "".join(x for x in sents if x not in asks))
    return asks, bool(asks) and len(rest) < ASK_MIN_REST and not any(re.search(ASK_DO, x) for x in asks)


BRIEF_MIN_CHARS = 6   # a point shorter than this says nothing an agent can use


def brief_gaps(part):
    """Labels of the background / current constraints or problems / goal a part lacks: empty, a placeholder, too short, or not Chinese.
 A part with any gap is not dispatched."""
    gaps = dispatch.brief_missing(*(part.get(k) or "" for k in ("background", "problem", "goal")))
    for (key, label) in dispatch.BRIEF:
        v = " ".join((part.get(key) or "").split())
        if label not in gaps and (len(v) < BRIEF_MIN_CHARS or not re.search(r"[\u4e00-\u9fff]", v)):
            gaps.append(label)
    return [label for _, label in dispatch.BRIEF if label in gaps]


def plainly_duty(text, msg):
    """Messages that never need the classifier: commands, Timeline-details notes, Timeline shorthand, and anything
 said by voice (the user a spoken turn is one conversation with AI Legion, never cut up and sent to
 projects piecemeal; the chat session still dispatches what it decides is project work)."""
    if text.startswith("/") or msg.get("sender_id") == "timeline" or msg.get("forced_duty") or msg.get("channel") == "voice":
        return True
    if not msg.get("attachments") and CHAT_ONLY.fullmatch(text.strip()):
        return True
    if features.named(text):                 # Turning the wake phrase on or off: the chat session flips the switch itself
        return True
    try:
        import tl_service
        return tl_service.parse_say(text, localtz.now()) is not None
    except Exception:
        return False


_timeline_cache = {}


def read_timeline(now):
    """Today's Timeline section (tl_line.Day) for NOW, or None; read-only, cached TIMELINE_TTL_S, never fails the routing."""
    key = now.date()
    hit = _timeline_cache.get(key)
    if hit and time.time() - hit[0] < TIMELINE_TTL_S:
        return hit[1]
    try:
        import tl_line
        import tl_service
        body = tl_service.settled_read(key)[2]
        day = tl_line.day_in(tl_line.parse_body(body), tl_service.header(key))
    except Exception as e:
        log.info("router: Timeline not read: %r", e)
        day = None
    _timeline_cache.clear()
    _timeline_cache[key] = (time.time(), day)
    return day


def timeline_focus(day, now, home=""):
    """The row of today's Timeline DAY he is on at NOW: the newest ◐ running row he keeps himself, else the ○ row
 whose slot covers NOW, else the next ○ row by slot. Auto-recorded rows (dispatched work) never count. Returns
 {kind, name, slot, project} (PROJECT: the registered project the row's name routes to, never HOME), or None."""
    if day is None:
        return None
    try:
        import tl_line
        import tl_service
    except ImportError:
        return None
    rows = [r for r in day.rows if not tl_line.is_auto(r) and r.name not in tl_line.PLACEHOLDERS]
    t = now.hour * 60 + now.minute
    running = sorted((r for r in rows if r.status == "running" and r.segs), key=lambda r: tl_line.hm(r.segs[-1][0]))
    timed = sorted((r for r in rows if r.status == "todo" and r.slot and len(r.slot) >= 11), key=lambda r: r.slot)
    current = [r for r in timed if tl_line.hm(r.slot[:5]) <= t < tl_line.hm(r.slot[6:11])]
    upcoming = [r for r in timed if tl_line.hm(r.slot[:5]) > t]
    kind, row = (("running", running[-1]) if running else ("current", current[0]) if current
                 else ("next", upcoming[0]) if upcoming else (None, None))
    if row is None:
        return None
    name = tl_service.plan_name(row.name).strip() or row.name
    try:
        hits = [p["name"] for p in dispatch.route(name) if p.get("registered", True) and p["name"].lower() != home.lower()]
    except Exception:
        hits = []
    return {"kind": kind, "name": name, "slot": row.slot or "", "project": hits[0] if hits else ""}


def focus_line(focus):
    """One line naming the anchor row, for the classifier and the dispatched prompt."""
    if not focus:
        return ""
    slot = i18n.t("prompts.router.focus_slot", slot=focus['slot']) if focus.get("slot") else ""
    return i18n.t("prompts.router.focus_row", v0=FOCUS_WORD[focus['kind']], name=focus['name'], slot=slot) + (i18n.t("prompts.router.focus_project", project=focus['project']) if focus["project"] else "")


def vague_reference(text):
    """His words point at "the thing now" without naming it (VAGUE)."""
    t = " ".join((text or "").split())
    return any(re.search(p, t) for p in VAGUE)


def opens_now(text):
    """His words ask to open / show him something right now (OPEN_NOW)."""
    for clause in re.split(r"[\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]", text or ""):
        m = re.search(OPEN_NOW, clause, re.I)
        if m and (re.search(OPEN_ASK, clause[:m.end()], re.I) or not clause[:m.start()].strip()
                  or re.match(_p("open_tail"), clause[m.end():])):
            return True
    return False


def names_project(text, projects):
    """His words name a project: a routing-table keyword, or a project's name / alias."""
    t = (text or "").lower()
    try:
        if dispatch.route(text or ""):
            return True
    except Exception:
        pass
    return any(w and w.lower() in t for p in projects for w in {p["name"], *p.get("aliases", [])})


class Router:
    """Decides and carries out the routing of one chat conversation's messages (one per ChatWorker)."""

    def __init__(self, cfg, classify=None, live=None, stopped=None, waiting=None, timeline=None):
        self.cfg = cfg
        self.timeline = timeline or (lambda now: read_timeline(now))
        self.classify = classify or (lambda *a: model_classify(cfg, *a))
        self.live = live or dispatch.live_jobs
        self.stopped = stopped or (dispatch.stopped_jobs if live is None else list)
        self.waiting = waiting or (dispatch.waiting_jobs if live is None else list)
        self.lock = FILE_LOCK      # one per process: every conversation's router writes the same routes / holds files
        self.recent = []          # (who, text) of the latest exchanges, fed to the classifier

    def remember(self, who, text):
        with self.lock:
            self.recent = (self.recent + [(who, " ".join((text or "").split())[:400])])[-10:]

    def recent_text(self):
        return "\n".join(f"{who}: {t}" for who, t in self.recent)

    # ------------------------------------------------------------ deciding

    def initiative_home(self):
        return (self.cfg.get("initiative") or {}).get("home_project") or INITIATIVE_PROJECT

    def formal_project(self, text, part=None):
        """The dedicated project a formal request belongs to, by the routing table's keywords: his message first, then
 the classifier's notes on that part (background / problem / goal, which carry the topic from the conversation).
 Never the Initiative home. Raw recent lines are not searched: they hold other topics and route notices."""
        home = self.initiative_home().lower()
        notes = " ".join((part or {}).get(k) or "" for k in ("background", "problem", "goal"))
        for src in (text, notes):
            try:
                hits = [p for p in dispatch.route(src or "") if p.get("registered", True) and p["name"].lower() != home]
            except Exception:
                hits = []
            if hits:
                return hits[0]["name"]
        return ""

    def gate_initiative(self, text, work, live_jobs=()):
        """parts the classifier gave the Initiative home go to the dedicated project on the topic instead (following
 its newest live job), unless his words ask for initiative work. Returns (work, hint): HINT is set when a part
 found no project, for the chat session to suggest creating one."""
        home = self.initiative_home().lower()
        if explicit_initiative(text) or not any(w["project"].lower() == home for w in work):
            return work, ""
        kept, hint = [w for w in work if w["project"].lower() != home], ""
        for w in work:
            if w["project"].lower() != home:
                continue
            name = self.formal_project(text, w)
            if not name:
                hint = (f"[Runtime router: this is work {owner.ref()} asked for himself, so it must not go to {self.initiative_home()} "
                        f", and no dedicated project "
                        f"in the routing table owns it. Do not do it yourself and do not squeeze it into a similar "
                        f"project: {self.NEW_STEPS}]")
                log.info("router: %s part held back, no dedicated project", self.initiative_home())
                continue
            same = [k for k in kept if k["project"] == name]
            if same:
                if w["task"] not in same[0]["task"]:
                    same[0]["task"] += "\n" + w["task"]
                continue
            follow = next((j["id"] for j in reversed(list(live_jobs)) if j.get("project") == name
                           and j.get("status") not in dispatch.ENDED), "")
            kept.append({**w, "project": name, "follow": follow,
                         "why": i18n.t("server.router.why_initiative_redirect", initiative_home=self.initiative_home(), name=name)})
            log.info("router: %s part redirected to %s", self.initiative_home(), name)
        return kept, hint

    NEW_STEPS = ("create a project of its own now: `dispatch.py new <name> --purpose \"<one line>\"`, then "
                 "dispatch there (`dispatch.py run <name> ...`), and tell him the name and purpose you chose.")

    def new_part(self, w, known):
        """A classifier entry with project NEW (rule 10) as a part that send creates first, or (None, hint) when its
 name / purpose are unusable. A name that already exists (created for an earlier message) is just that project."""
        name = str(w.get("new_name") or "").strip()
        purpose = " ".join(str(w.get("new_purpose") or "").split())
        base = {"follow": "", "task": (w.get("task") or "").strip(),
                **{k: (w.get(k) or "").strip() for k in ("background", "problem", "goal")},
                "why": (w.get("why") or "").strip()}
        if name.lower() in known:
            return {**base, "project": known[name.lower()]}, ""
        try:
            import registry
            ok = registry.NAME_RE.match(name) and 0 < len(purpose) <= registry.PURPOSE_MAX
        except ImportError:
            ok = False
        if not ok:
            log.info("router: NEW part held back, unusable name %r / purpose %r", name, purpose)
            return None, (f"[Runtime router: this is work no project in the routing table owns, so it was not "
                          f"dispatched; the router could not name the new project. Do not do it yourself and do not "
                          f"squeeze it into a similar project: {self.NEW_STEPS}]")
        routes = [r.strip() for r in w.get("new_routes") or [] if isinstance(r, str) and r.strip()][:4]
        return {**base, "project": name, "create": {"purpose": purpose, "routes": routes},
                "why": base["why"] or i18n.t("server.router.why_new_project")}, ""

    @staticmethod
    def thin_hint(project, gaps, why="the router could not write"):
        """The chat session's note for project work that went out nowhere because its brief was missing."""
        return (f"[Runtime router: this looks like work for {project}, but it was NOT dispatched: {why} "
                f"{' / '.join(gaps)} for it from the conversation, and no dispatch goes out without them. Do not do "
                f"the work yourself. Understand it first from the recent conversation and the project's records; if "
                f"you can then write all three concretely in Chinese, dispatch it yourself (dispatch.py run {project} "
                f"... or follow <job> ..., --background / --problem / --goal); if not, ask {owner.ref()} what you are missing.]")

    @staticmethod
    def hold_hint(hold_all, named):
        """The chat session's note for work his words kept with AI Legion itself (rule 8 of the classifier)."""
        what = "any project" if hold_all else ", ".join(sorted(named))
        return (i18n.t("prompts.router.hold_hint", what=what))

    @staticmethod
    def ask_hint(asks, dispatched):
        """The chat session's note for the questions he asked AI Legion itself."""
        quoted = " ".join(i18n.t("prompts.router.ask_quote", join=' '.join(q.split())) for q in asks)
        rest = ("The rest of that message was project work and was dispatched as usual; only these questions are "
                "yours, " if dispatched else "Nothing of it was dispatched; ")
        return (f"[Runtime router: {owner.ref()} asked AI Legion directly and wants the conclusion from you now: {quoted}. "
                f"{rest}answer every one in this reply: look it up first, read-only (the project's files and records, "
                f"dispatch.py status / tail <job> for a live job, mail, notes), then state the conclusion plainly. Never "
                f"reply only that it was passed to an agent. When a question leaves a choice that is his to make (what "
                f"to do when time is short, which option), lay out the options and ask him before dispatching any of "
                f"it. If one of them in fact asks a project to do something, dispatch that part yourself "
                f"(dispatch.py follow <job> / run).]")

    @staticmethod
    def names_ai(text) -> str:
        """The AI kept for single tasks that TEXT names ("" when none): the router's own dispatches always use the default one."""
        try:
            from ai import catalog
            return ", ".join(catalog.named(text))
        except ImportError:
            return ""

    TALK_HINT = (i18n.t("prompts.router.talk_hint"))
    CRITIC_HINT = (i18n.t("prompts.router.critic_hint"))

    @staticmethod
    def topic_hint(hold, held):
        """The chat session's note for parts held because he asked to talk the topic through first (TOPIC_HOLD)."""
        what = ", ".join(sorted({w["project"] for w in held})) or "any project"
        return (i18n.t("prompts.router.topic_hint", v1=hold['since'][11:16], v3=hold['text'][:80], what=what))

    @staticmethod
    def go_hint(hold, paused):
        """The chat session's note when his go-ahead ends a topic hold."""
        rows = "; ".join(i18n.t("prompts.router.go_row", project=j['project'], v2=j.get('seq') or '?', id=j['id']) for j in paused)
        return (i18n.t("prompts.router.go_hint", v1=hold['since'][11:16], v3=hold['text'][:80])
                + (f", and resume the job(s) still paused for the discussion with dispatch.py resume: {rows}" if rows else "")
                + ".]")

    # ------------------------------------------------------------ topic holds (persisted, one per conversation)

    @staticmethod
    def chat_key(msg):
        return f"{msg.get('channel') or ''}:{msg.get('chat_id') or ''}"

    @staticmethod
    def _holds():
        try:
            return json.loads(HOLDS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_holds(self, holds):
        with self.lock:
            HOLDS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = HOLDS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(holds, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(HOLDS_FILE)

    def hold_get(self, msg):
        """The live topic hold of MSG's conversation, or None (one past TOPIC_HOLD_TTL_S since its last message lapses)."""
        if not msg.get("chat_id"):
            return None                  # no conversation, no hold to keep
        h = self._holds().get(self.chat_key(msg))
        if h and time.time() - h.get("last_ts", 0) < TOPIC_HOLD_TTL_S:
            return h
        return None

    def hold_touch(self, msg, hold):
        if not msg.get("chat_id"):
            return
        holds = self._holds()
        holds[self.chat_key(msg)] = {**hold, "last_ts": time.time()}
        self._write_holds(holds)

    def hold_drop(self, msg):
        holds = self._holds()
        if holds.pop(self.chat_key(msg), None) is not None:
            self._write_holds(holds)

    @staticmethod
    def _ts(iso):
        try:
            return datetime.fromisoformat(iso).replace(tzinfo=localtz.STORE).timestamp()
        except (TypeError, ValueError):
            return 0.0

    def hold_open(self, msg, text, projects):
        """Record "discuss first / don't dispatch yet" as a topic hold: the projects the user's words name, the user's Timeline row's project, and the job
 of this conversation touched last within TOPIC_RECENT_S. With none of those it covers every project."""
        now = msg.get("date") or time.time()
        names = set()
        try:
            names |= {p["name"] for p in dispatch.route(text) if p.get("registered", True)}
        except Exception:
            pass
        t = _flat(text)
        names |= {p["name"] for p in projects for w in {p["name"], *p.get("aliases", [])} if w and w.lower() in t}
        focus = self.focus(msg, text, projects)
        if focus and focus.get("project"):
            names.add(focus["project"])
        jobs = []
        try:
            pool = self.live() + self.stopped() + self.waiting()
        except Exception:
            pool = []
        origin = {"channel": msg.get("channel"), "chat_id": msg.get("chat_id")}
        recent = []
        for j in pool:
            if msg.get("chat_id") and j.get("origin") and j["origin"] != origin:
                continue
            touched = [s for s in [self._ts(j.get("created"))] + [self._ts(f.get("at")) for f in j.get("followups") or []]
                       if s and 0 <= now - s <= TOPIC_RECENT_S]
            if touched:
                recent.append((max(touched), j))
        # The topic is the job touched last before his words, plus any AI Legion paused by hand meanwhile to wait for him.
        picked = sorted(recent, key=lambda x: x[0])[-1:] + [x for x in recent if self.tenthlegion_paused(x[1])]
        for _, j in picked:
            if j["id"] not in jobs:
                jobs.append(j["id"])
                names.add(j["project"])
        hold = {"since": now_iso(), "text": " ".join(text.split())[:200], "projects": sorted(names) or None,
                "jobs": jobs}
        self.hold_touch(msg, hold)
        log.info("router: topic hold opened (%s)", ", ".join(hold["projects"] or ["all projects"]))
        return hold

    @staticmethod
    def in_hold(part, hold):
        return hold.get("projects") is None or part["project"] in hold["projects"] or part.get("follow") in hold["jobs"]

    @staticmethod
    def tenthlegion_paused(job):
        """A pause AI Legion made by hand to wait for him (manual, no --for, not the front gate): only he lifts it."""
        p = job.get("paused") or {}
        return bool(p.get("manual")) and not p.get("for") and not p.get("gate")

    def held_paused(self, hold):
        """Live jobs of a topic hold that AI Legion paused by hand for the discussion."""
        try:
            live = self.live()
        except Exception:
            return []
        return [j for j in live if self.tenthlegion_paused(j) and (j["id"] in hold["jobs"] or (
            hold.get("projects") is not None and j["project"] in hold["projects"]))]

    def focus(self, msg, text, projects):
        """The Timeline anchor of a message that names no project, or None; a message naming one needs none."""
        if names_project(text, projects):
            return None
        now = datetime.fromtimestamp(msg.get("date") or time.time(), localtz.zone())   # his Timeline day
        try:
            return timeline_focus(self.timeline(now), now, self.initiative_home())
        except Exception as e:
            log.info("router: Timeline focus failed: %r", e)
            return None

    @staticmethod
    def anchor_vague(text, work, focus, live):
        """a vague reference ("the problems to practise today", "open it") goes to the project of the Timeline anchor row, whatever project a
 shared word suggested; when the classifier dispatched nothing but he asks to open / go on with it, one part is made.
 Every part in that project carries the row's name (part["timeline"]). Returns (work, changed)."""
        if not focus or not focus["project"] or not vague_reference(text):
            return work, False
        proj, row = focus["project"], focus_line(focus)
        tag = i18n.t("prompts.router.timeline_tag", row=row)
        why = i18n.t("server.router.why_timeline", v1=FOCUS_WORD[focus['kind']], name=focus['name'], proj=proj)
        out, changed = [], False
        for w in work:
            if w.get("create") or w["project"] != proj:
                follow = w["follow"] if live.get(w["follow"], {}).get("project") == proj else ""
                w = {**w, "project": proj, "follow": follow, "why": why,
                     "background": i18n.t("prompts.router.timeline_background", row=row) + (w.get("background") or "")}
                w.pop("create", None)
                changed = True
            same = next((k for k in out if k["project"] == proj), None)
            if same:
                if w["task"] not in same["task"]:
                    same["task"] += "\n" + w["task"]
                continue
            out.append({**w, "timeline": tag})
        if not out and re.search(VAGUE_DO, text):
            out.append({"project": proj, "follow": "", "task": text.strip(), "timeline": tag, "why": why,
                        "background": i18n.t("prompts.router.vague_background", v1=' '.join(text.split())[:80], row=row),
                        "problem": i18n.t("prompts.router.vague_problem", name=focus['name']),
                        "goal": i18n.t("prompts.router.vague_goal", name=focus['name'])})
            changed = True
        if changed:
            log.info("router: vague reference anchored to Timeline row %r -> %s", focus["name"], proj)
        return out, changed

    @staticmethod
    def split_open(text, work, running):
        """ in code: an open / show-me ask is never followed into a RUNNING job (it would wait behind that job's long
 work); it starts its own urgent agent in that project, told to do only this one step. A stopped or waiting job
 is still resumed (nothing queued ahead of it). Returns (work, changed)."""
        if not opens_now(text):
            return work, False
        out, changed = [], False
        for w in work:
            job = running.get(w.get("follow") or "")
            if job:
                seq = i18n.t("server.router.seq_label", project=job['project'], seq=job['seq']) if job.get("seq") else job["id"]
                w = {**w, "follow": "", "open_now": True, "why": OPEN_WHY.format(seq=seq)}
                changed = True
                log.info("router: open-now ask split off %s into its own urgent agent", job["id"])
            out.append(w)
        return out, changed

    def decide(self, msg, text):
        """{"duty": str, "work": [{project, follow, task, context, why}], "by": rule|hold|model|keyword|fallback,
 "hint": str}. A message his words keep with AI Legion as a whole skips the classifier (by "hold")."""
        if not self.cfg.get("router") or plainly_duty(text, msg):
            return {"duty": text, "work": [], "by": "rule"}
        try:
            projects = dispatch.projects()
        except Exception:
            projects = []
        try:
            hold_all, named = held_back(text, projects)
        except Exception:
            hold_all, named = False, set()
        topic, go = self.hold_get(msg), goes_ahead(text)
        if criticises_tenthlegion(text):
            log.info("router: criticism of AI Legion itself, kept for AI Legion")
            if topic:
                self.hold_touch(msg, topic)
            return {"duty": text, "work": [], "by": "talk", "hint": self.CRITIC_HINT, "asks": questions(text)[0]}
        if hold_all:
            log.info("router: held for AI Legion by his words")
            if not re.search(MISROUTE, _flat(text)) and any(re.search(p, _flat(text)) for p in HOLD_TOPIC):
                self.hold_open(msg, text, projects)
            asks = questions(text)[0]
            hint = "\n".join([self.hold_hint(True, named)] + ([self.ask_hint(asks, False)] if asks else []))
            return {"duty": text, "work": [], "by": "hold", "hint": hint, "asks": asks}
        if talks_to_tenthlegion(text) and not go:
            log.info("router: a talk with AI Legion itself (view / table / plan), nothing dispatched")
            if topic:
                self.hold_touch(msg, topic)
            return {"duty": text, "work": [], "by": "talk", "hint": self.TALK_HINT, "asks": questions(text)[0]}
        if msg.get("timed"):        # he waits seconds for this one (core/timelimit.py); the classifier alone takes 5 to 60
            log.info("router: an answer with a time limit, kept for AI Legion")
            return {"duty": text, "work": [], "by": "limit"}
        picked = self.names_ai(text)
        if picked:          # which part he wants on it, and with which words, is read by the chat session, never guessed here
            log.info("router: he names %s, kept for AI Legion", picked)
            return {"duty": text, "work": [], "by": "ai", "hint": f"[Runtime router: nothing was dispatched, because {owner.ref()} names {picked} in this "
                    "message. Read whether he wants a task on it: dispatch what he asks yourself, with --ai / --ai-said only on that task; "
                    "everything else on the default AI, without the flag.]", "asks": questions(text)[0]}
        try:
            table, names = _registry()
            live_jobs = [j for j in self.live() if j["project"] in names]
            jobs = live_jobs + [j for j in self.stopped() + self.waiting() if j["project"] in names]
            focus = self.focus(msg, text, projects)
            out = self.classify(text, self.recent_text(), table, jobs, focus_line(focus))
        except Exception as e:
            return self.keyword_fallback(text, e, named, locals().get("focus"))
        known = {n.lower(): n for n in names}
        live = {j["id"]: j for j in jobs}
        work, new_hint = [], ""
        for w in out.get("work") or []:
            if str(w.get("project") or "").strip().upper() == NEW_TARGET and (w.get("task") or "").strip():
                part, h = self.new_part(w, known)
                if part:
                    work.append(part)
                else:
                    new_hint, out["duty"] = h, "\n".join(x for x in (out.get("duty") or "", w["task"]) if x)
                continue
            name = known.get(str(w.get("project") or "").strip().lower())
            if not name or not (w.get("task") or "").strip():
                continue
            follow = w.get("follow") or ""
            if follow not in live or live[follow]["project"] != name:
                follow = ""
            work.append({"project": name, "follow": follow, "task": w["task"].strip(),
                         **{k: (w.get(k) or "").strip() for k in ("background", "problem", "goal")},
                         "why": (w.get("why") or "").strip()})
        work, anchored = self.anchor_vague(text, work, focus, live)
        work, _ = self.split_open(text, work, {j["id"]: j for j in live_jobs})
        work, hint = self.gate_initiative(text, work, live_jobs)
        hint = "\n".join(x for x in (hint, new_hint) if x)
        duty = (out.get("duty") or "").strip().strip('"').strip()
        if anchored and work and " ".join(duty.split()) == " ".join(text.split()):
            duty = ""          # the classifier had kept the whole vague message as duty; it is the row's work
        if topic and go:
            for w in work:
                if w.get("follow") and self.in_hold(w, topic):
                    w["lift"] = True          # send lifts AI Legion's discussion pause once his words are in
            lifted = {w["follow"] for w in work if w.get("lift")}
            hint = "\n".join(x for x in (hint, self.go_hint(topic, [j for j in self.held_paused(topic)
                                                                      if j["id"] not in lifted])) if x)
            self.hold_drop(msg)
            log.info("router: topic hold lifted by his go-ahead")
        elif topic:
            held_t = [w for w in work if self.in_hold(w, topic)]
            if held_t:
                work = [w for w in work if w not in held_t]
                duty = "\n".join(x for x in [duty] + [w["task"] for w in held_t if w["task"] not in duty] if x)
                hint = "\n".join(x for x in (hint, self.topic_hint(topic, held_t)) if x)
                self.hold_touch(msg, topic)
                log.info("router: %s held by the topic hold (no go-ahead yet)", ", ".join(w["project"] for w in held_t))
        asks, pure = [], []
        for w in work:
            q, only = questions(w["task"])
            asks += [x for x in q if x not in asks]
            if only:
                pure.append(w)
        if asks:
            work = [w for w in work if w not in pure]
            duty = "\n".join(x for x in [duty] + [q for q in asks if " ".join(q.split()) not in " ".join(duty.split())] if x)
            log.info("router: %d question(s) kept for AI Legion, %d part(s) not dispatched", len(asks), len(pure))
        if named:
            held = [w for w in work if w["project"] in named]
            work = [w for w in work if w["project"] not in named]
            duty = "\n".join(x for x in [duty] + [w["task"] for w in held if w["task"] not in duty] if x)
            hint = "\n".join(x for x in (hint, self.hold_hint(False, named)) if x)
            log.info("router: %s held for AI Legion by his words", ", ".join(sorted(named)))
        thin = [(w, brief_gaps(w)) for w in work if brief_gaps(w)]
        if thin:
            work = [w for w in work if not brief_gaps(w)]
            duty = "\n".join(x for x in [duty] + [w["task"] for w, _ in thin if w["task"] not in duty] if x)
            hint = "\n".join(x for x in [hint] + [self.thin_hint(w["project"], gaps) for w, gaps in thin] if x)
            log.info("router: %s not dispatched, no %s", ", ".join(w["project"] for w, _ in thin),
                     "/".join(sorted({g for _, gs in thin for g in gs})))
        if not work:
            duty = text          # nothing to dispatch: the whole message is AI Legion's
        if asks:
            hint = "\n".join(x for x in (hint, self.ask_hint(asks, bool(work))) if x)
        return {"duty": duty, "work": work, "by": "model", "hint": hint, "asks": asks}

    def keyword_fallback(self, text, err, held=(), focus=None):
        """Classifier down: nothing is dispatched, since nobody wrote the background / constraints / goal an agent needs (a keyword
 dispatch went out with none on). The message goes to the chat session; when it names a
 registered project (name, alias or route keyword; the Initiative home passes the same gate, projects his
 words HELD are skipped) the note says which, for AI Legion to understand and dispatch itself."""
        try:
            hits = [p for p in dispatch.route(text) if p.get("registered", True) and p["name"] not in held]
        except Exception:
            hits = []
        if not hits and focus and focus["project"] and vague_reference(text) and focus["project"] not in held:
            hits = [{"name": focus["project"]}]          #: the Timeline anchor row says whose work it is
        hints = [self.hold_hint(False, held)] if held else []
        if hits:
            name = hits[0]["name"]
            try:
                live_jobs = self.live()
            except Exception:
                live_jobs = []
            work, gate_hint = self.gate_initiative(text, [{"project": name, "follow": "", "task": text, "why": ""}],
                                                   live_jobs)
            hints.append(gate_hint or self.thin_hint(work[0]["project"], [l for _, l in dispatch.BRIEF],
                                                     why="the router's classifier failed, so nobody wrote"))
        # Subprocess exceptions include argv, which can contain the message and recent history.
        if isinstance(err, subprocess.TimeoutExpired) and type(err.timeout) in (int, float):
            log.warning("router timed out after %s s, message goes to the chat session", err.timeout)
        else:
            log.warning("router failed (%s), message goes to the chat session", type(err).__name__)
        return {"duty": text, "work": [], "by": "fallback", "hint": "\n".join(h for h in hints if h)}

    # ------------------------------------------------------------ carrying out

    @staticmethod
    def prompt(part, msg, text, extra=(), images=(), others=()):
        """The dispatched prompt: his message verbatim when it is all this project's; when it was split, only this
 project's part, plus a line naming who has the rest (OTHERS) so the agent knows its boundary. Attached images
 go along as original files (dispatch.brief marks any description of them as a label)."""
        when = datetime.fromtimestamp(msg.get("date") or time.time(), localtz.zone()).strftime("%H:%M")
        if others or " ".join(part["task"].split()) != " ".join(text.split()):
            lines = [i18n.t("prompts.router.part_lead", when=when, project=part['project'], task=part['task'])]
            if others:
                lines.append(i18n.t("prompts.router.others_line", join=i18n.t('prompts.router.others_sep').join(others)))
        else:
            lines = [i18n.t("prompts.router.whole_lead", when=when, text=text)]
        if msg.get("quoted"):
            lines.append(i18n.t("prompts.router.quoted_line", v1=msg['quoted'][:1500]))
        if part.get("timeline"):
            lines.append(part["timeline"])
        if part.get("open_now"):
            lines.append(OPEN_NOTE)
        lines += list(extra)
        return dispatch.brief("\n".join(lines), part.get("background"), part.get("problem"), part.get("goal"),
                              follow=bool(part.get("follow")), images=images)

    def send(self, part, msg, whole, origin, attachments=(), new_why=None, others=(), on=""):
        """Dispatch one project part: follow the live job it continues, else a new job. Returns the hop record."""
        on = {"on_ai": dispatch.whichai.pick(on)} if on else {}
        images = [path for kind, path in attachments if kind == "Image"]
        extra = [i18n.t("prompts.router.attachment_line", path=path) for kind, path in attachments if kind != "Image"]
        extra += dispatch.testskip.routed(part["task"], whole, msg, bool(others))
        text = self.prompt(part, msg, whole, extra, images, others)
        if part.get("follow"):
            try:
                r = dispatch.follow(part["follow"], text, origin, urgent=True, **on)   # his own words: green light
            except dispatch.Duplicate as e:
                return self.kept(part, e)
            j = r["continued"] or r["job"]
            if part.get("lift") and self.tenthlegion_paused(j):     # only his go-ahead lifts a discussion pause
                j = dispatch.governor.resume(dispatch, j, i18n.t("server.router.resume_reason"))
            return {"project": j["project"], "job": j["id"], "seq": j.get("seq"), "mode": "follow",
                    "n": r["item"]["n"], "why": part.get("why", ""), "ai": dispatch.whichai.shown(j)}
        why = new_why or part.get("why") or i18n.t("server.router.why_unrelated")
        created = self.create(part) if part.get("create") else False
        try:
            j = self.start(part["project"], text, origin, why, **on)
        except dispatch.Duplicate as e:
            if dispatch.read_job(e.job)["status"] != "done":
                return self.kept(part, e)
            j = self.start(part["project"], text, origin, why, also="he said it again after that job was done", **on)
        return {"project": j["project"], "job": j["id"], "seq": j.get("seq"), "mode": "new", "why": part.get("why", ""), "ai": dispatch.whichai.shown(j),
                **({"created": True} if created else {})}

    @staticmethod
    def start(project, text, origin, why, also=None, **on):
        try:
            return dispatch.submit(project, text, origin=origin, new=why if dispatch.live_in(project) else None, urgent=True, also=also, asked=True, **on)
        except dispatch.DispatchError as e:
            if "already has live jobs" not in str(e):
                raise
            return dispatch.submit(project, text, origin=origin, new=why, urgent=True, also=also, asked=True, **on)

    @staticmethod
    def kept(part, dup):
        """The hop of a part another lane handed out first: the live job that has it, nothing sent twice. One that
 ended without doing it is no such job, so the refusal goes on as an error he sees."""
        j = dispatch.read_job(dup.job)
        if j["status"] in dispatch.ENDED:
            raise dup
        return {"project": j["project"], "job": j["id"], "seq": j.get("seq"), "mode": "kept", "why": part.get("why", "")}

    @staticmethod
    def create(part):
        """Step 1 of a NEW part, the same as `dispatch.py new`: folder + git + registry row. Keywords another project
 already owns are dropped rather than failing; a project that appeared meanwhile is used as it is."""
        import registry
        spec = part["create"]
        try:
            registry.create(part["project"], spec["purpose"], spec.get("routes") or ())
        except dispatch.DispatchError as e:
            if "already used by another project" in str(e) and spec.get("routes"):
                return Router.create({**part, "create": {**spec, "routes": []}})
            if re.search(r"already registered|already exists and is not empty", str(e)) or any(
                    p["name"] == part["project"] for p in dispatch.projects()):
                return False
            raise
        log.info("router: created project %s (%s)", part["project"], spec["purpose"])
        return True

    @staticmethod
    def others(part, decision, text):
        """Who has the rest of a split message: the other projects (and AI Legion), by name only, never their words."""
        rows = list(dict.fromkeys(i18n.t("prompts.router.other_project", project=w['project']) for w in decision["work"] if w["project"] != part["project"]))
        duty = (decision.get("duty") or "").strip()
        if duty and " ".join(duty.split()) != " ".join(text.split()):
            rows.append(i18n.t("prompts.router.other_tenthlegion"))
        return rows

    def route(self, msg, text, decision, attachments=(), on=""):
        """Dispatch every project part of DECISION (ON: the named AI his conversation is switched to); returns the stored route record (or None when nothing went out)."""
        if not decision["work"]:
            return None
        origin = {"channel": msg["channel"], "chat_id": msg["chat_id"]}
        hops = []
        for part in decision["work"]:
            try:
                hops.append(self.send(part, msg, text, origin, attachments, others=self.others(part, decision, text), on=on))
            except Exception as e:
                log.exception("router dispatch to %s failed", part["project"])
                hops.append({"project": part["project"], "job": None, "mode": "error", "why": str(e)[:300]})
        rec = {"id": uuid.uuid4().hex[:8], "ts": now_iso(), "text": text, "msg": {k: msg.get(k) for k in (
            "channel", "chat_id", "session_key", "message_id", "sender_id", "sender", "date", "quoted")},
               "parts": decision["work"], "duty": decision["duty"] if decision["duty"] != text else "",
               "hops": hops, "by": decision["by"], "rerouted": [], "asks": decision.get("asks") or [],
               "brief": {k: decision["work"][0].get(k) or "" for k in ("background", "problem", "goal")}}
        self.save(rec)
        return rec

    # ------------------------------------------------------------ records

    @staticmethod
    def load():
        try:
            return [json.loads(l) for l in ROUTES_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            return []

    def save(self, rec):
        with self.lock:
            items = [r for r in self.load() if r["id"] != rec["id"]] + [rec]
            ROUTES_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = ROUTES_FILE.with_suffix(".tmp")
            tmp.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in items[-ROUTES_KEEP:]) + "\n",
                           encoding="utf-8")
            tmp.replace(ROUTES_FILE)

    def get(self, rid):
        hit = [r for r in self.load() if r["id"] == rid]
        if not hit:
            raise dispatch.DispatchError(f"no route {rid}")
        return hit[-1]

    def reroute(self, rid, target, on=""):
        """Undo route RID's hops and send its words to TARGET instead. Returns (record, hops); for TARGET "tenthlegion"
 hops is empty and the caller hands the message to the chat session."""
        rec = self.get(rid)
        names = {n.lower(): n for n in _registry()[1]}
        tgt = TENTHLEGION_TARGET if target.lower() in (TENTHLEGION_TARGET, *i18n.pattern("patterns.router.tenthlegion_target").split("|")) else names.get(target.lower())
        if not tgt:
            raise dispatch.DispatchError(f"unknown target {target!r}")
        notes = rec.get("brief") or next((p for p in rec.get("parts") or [] if not brief_gaps(p)), {})
        notes = {k: notes.get(k) or "" for k in ("background", "problem", "goal")}
        gaps = brief_gaps(notes) if tgt != TENTHLEGION_TARGET else []
        if gaps:          # checked before anything is undone, so a refused reroute changes nothing
            raise dispatch.DispatchError(i18n.t("server.router.reroute_no_brief", join=' / '.join(gaps), tgt=tgt))
        for h in rec["hops"]:
            if not h.get("job") or h["mode"] in ("error", "kept"):     # kept: that job got it from another lane, not from here
                continue
            if h["mode"] == "new":
                dispatch.abort(h["job"], i18n.t("server.router.abort_rerouted", tgt=tgt))
            else:
                dispatch.follow(h["job"], i18n.t("prompts.router.reroute_correction", n=h.get('n'), tgt=tgt))
        msg = rec["msg"]
        hops = []
        if tgt != TENTHLEGION_TARGET:
            origin = {"channel": msg["channel"], "chat_id": msg["chat_id"]}
            part = {"project": tgt, "follow": "", "task": rec["text"], **notes,
                    "why": i18n.t("server.router.why_rerouted_here")}
            hops.append(self.send(part, msg, rec["text"], origin, new_why=i18n.t("server.router.why_rerouted_new"), on=on))
        rec["rerouted"].append({"ts": now_iso(), "from": [h.get("project") for h in rec["hops"]], "to": tgt})
        rec["hops"] = hops
        rec["parts"] = [{"project": tgt, "follow": "", "task": rec["text"], **notes, "why": i18n.t("server.router.why_rerouted")}] if hops else []
        rec["brief"] = notes
        self.save(rec)
        return rec, hops


def candidates(rec, limit=4):
    """Other targets to offer as one-tap reroute buttons: keyword matches first, then AI Legion itself."""
    taken = {h.get("project") for h in rec.get("hops") or []}
    out = []
    try:
        for p in dispatch.route(rec["text"]):
            if p["name"] not in taken and p["name"] not in out:
                out.append(p["name"])
    except Exception:
        pass
    return out[:limit - 1] + [TENTHLEGION_TARGET]


def notice(rec):
    """The one-line chat message saying where a message went (and how to change it)."""
    rows = []
    for h in rec["hops"]:
        if h["mode"] == "error":
            rows.append(i18n.t("server.router.notice_failed", project=h['project'], why=h['why']))
            continue
        if h["mode"] == "kept":
            rows.append(i18n.t("server.router.notice_kept", project=h["project"], seq=h.get("seq") or "?"))
            continue
        how = i18n.t("server.router.how_follow") if h["mode"] == "follow" else i18n.t("server.router.how_new_project") if h.get("created") else i18n.t("server.router.how_new")
        rows.append(i18n.t("server.router.notice_hop", how=how, project=h['project'], v5=h.get('seq') or '?') + (i18n.t("server.router.notice_ai", ai=h["ai"]) if h.get("ai") else "") + (i18n.t("server.router.notice_why", why=h['why']) if h.get("why") else ""))
    if rec.get("rerouted"):
        last = rec["rerouted"][-1]
        rows.insert(0, i18n.t("server.router.notice_rerouted", v1=i18n.t('server.router.from_sep').join(p for p in last['from'] if p) or '—', v3=i18n.t('server.router.tenthlegion_duty') if last['to'] == TENTHLEGION_TARGET else last['to']))
    if rec.get("asks"):
        rows.append(i18n.t("server.router.notice_asks"))
    elif rec.get("duty"):
        rows.append(i18n.t("server.router.notice_duty"))
    return "\n".join(rows)


def chat_note(rec):
    """What the chat session is told about a routing it did not take part in, prepended to its next prompt."""
    hops = "; ".join(f"{h['project']} job {h.get('job')} ({h['mode']})" for h in rec["hops"]) or "nowhere (rerouted to you)"
    return (i18n.t("prompts.router.chat_note", v1=rec['ts'][11:16], v3=' '.join(rec['text'].split())[:300], hops=hops)
            + ("; the questions in it are still yours to answer.]" if rec.get("asks") else ".]"))
