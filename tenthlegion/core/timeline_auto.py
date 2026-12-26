# SPDX-License-Identifier: MIT
"""Timeline auto-record: matters that pop up beside his own work and get handled land in the Timeline by themselves.

The user records his own tasks by hand, but what suddenly comes up while he works (one
dispatch after another) was never recorded unless he asked. Source of truth = the
dispatch job records, because every such matter he hands over becomes a job:

 eligible urgent jobs (his own request), never a standing line's round, never Initiative
 thread jobs of one matter: the same claude session, a job carrying on an earlier one (a follow on an ended
 job, a restart, or a stopped job handed on to another project after a rename; see
 carries), or the same project within MERGE_GAP of the thread's last activity unless the router judged the
 new job unrelated (decision "new"); a continuation without his own words (patrol push, liveness resume)
 only extends a thread already recorded, it never opens one; a thread found to carry on another later
 (the hand-over note came after its job was assigned) is merged into it and its own row taken back
 matter one row per matter per day: the
 thread's one title call (haiku) also sees the day's row stems and answers two lines, the matter name (an
 existing stem, character for character, when it is the same matter, else a new short "<project> <matter>") and
 the detail line; no answer: same project and module sharing a word with a short stem;
 a thread whose matter already has a thread today is absorbed into it (its jobs, his messages, its detail),
 and one whose matter is a hand row's stem (e.g. the row AI Legion merged by hand) is added into that row
 (tl_service.join_hand: stretches merged and re-clustered, detail appended, his words kept; a row he has
 open himself, e.g. his ◐ plan row, is never closed or set ● by a dispatch's end); `adopt` binds
 threads to such a hand row by hand
 row "<matter> (<detail>; ...; dispatch <project> #<n>; auto-recorded)": the stem says what the user is doing, everything about the
 dispatches sits in the details bracket, the marker closes it (a detail is what he was dealing with,
 never the "-> fix" plan); segments = clusters of the user's messages on the matter (a gap
 of 10 min or more breaks; agents' background time never counts; chat turns matched to jobs, quotes
 in briefs and legacy router records), minus minutes another row of his already
 holds (tl_service.clip_busy: no voice-fix stretch over his own voice session),
 open while the user is still talking, then done when the jobs are done, cancelled while they still run (agent running), stopped
 (interrupted) or ended waiting on the user (your call); a job stopped and carried on elsewhere is no interruption of the matter;
 title from one small model call per thread, a full line a stranger can read (said nothing): project and module, what is wrong, what it is fixed into; a failed call is retried for
 TITLE_RETRY before the brief's problem / goal lines stand in; no row when a hand row already records the matter: it
 names the project, or it is the same matter by its words (e.g. "check applications" ~ "open the application pages not checked in two days") and was
 in progress or worked on within COVER_BEFORE of the dispatch (tl_service.covering, outcome covered);
 no row either when the matter serves one of the day's plan rows by its words (opening today's
 study PDFs ~ a planned practice row): a planned row starts only when a job asks to open its material for the user,
 at his message to that job (tl_service.planned_row, outcome started; an agent's own work for a
 matter, preparing an entry or sending a message, never starts his row), a planned row already running covers it
 write tl_service.track through note_write (lock + freshness + readback); no reflow, no on-time flag, and
 tl_line keeps auto rows out of reflow obstacles and review-line idle holes, so the user's own plan is untouched;
 our row is found by its stem (the details grow); a row he edits (any change to what we last wrote, name
 included) or deletes is left alone from then on

Matters he only talks through in a conversation, never dispatched, are recorded the same way by timeline_chat (12/21).

Runs as a thread in the service (main.py, cfg "timeline_auto", default on); `cd tenthlegion && python3 -m
core.timeline_auto tick [--dry [--day D]] | status | adopt <day> <stem> <thread id>...` runs one round / binds threads by hand.
"""
import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

import ai
from . import examtime, i18n, localtz
from .home import desk
from .config import STATE_DIR, log, read_json, write_json

STATE_FILE = STATE_DIR / "timeline_auto.json"
ROUTES_FILE = STATE_DIR / "router" / "routes.jsonl"
RUN_FILE = STATE_DIR / "timeline_auto_run.json"     # how the last round went (tools/hb_doctor.py) and the days still owed
POLL_S = 30
MERGE_GAP = timedelta(minutes=30)     # a new job of the same project this soon after the last one is the same matter
BREAK = timedelta(minutes=10)         #: his messages this far apart (or more) are separate stretches
QUOTE_BACK = timedelta(minutes=60)    # a quoted "the user HH:MM" older than this before its hand-over is not a new message
BLIP_S = 120                          # a job aborted this soon (a duplicate dispatch) is no matter at all
HANDOVER = timedelta(minutes=5)       # a stopped job named by a job started at most this long after the stop was handed on
SETTLE_S = 90                         # an ended job may be resumed within seconds (liveness): wait before closing
GRACE_S = 180                         # a new row waits this long, so a row AI Legion writes for it by hand comes first
COVER_BEFORE = timedelta(minutes=10)  # a hand row naming the project (or the same matter, this long either side) covers it
KEEP_DAYS = 3
ENDED = ("done", "failed", "aborted")
DATA_ERRORS = (AttributeError, IndexError, KeyError, TypeError, ValueError)   # a record that cannot be read: its matter waits, the others go on
INITIATIVE = "INITIATIVE"
JOB_ID = re.compile(r"\bJ\d{8}-\d{6}-[0-9a-f]{4}\b")
HIS_WORDS = re.compile(i18n.t("patterns.timeline_auto.his_words"))
# Briefs: "voice verbatim HH:MM", "voice verbatim (HH:MM)", "voice verbatim", "web verbatim HH:MM / HH:MM"
SAID_RE = re.compile(i18n.t("patterns.timeline_auto.said"))
HEAD = re.compile(i18n.t("patterns.timeline_auto.head"), re.M)
LEAD = re.compile(i18n.t("patterns.timeline_auto.lead"), re.S)


def _chars(key):
    """The characters of a punctuation-class pattern key over every language pack."""
    return "".join(dict.fromkeys("".join(i18n.table(c).get(key) or "" for c in i18n.LANGS)))
TITLE_MAX = 70
TITLE_TIMEOUT_S = 60
TITLE_RETRY = timedelta(minutes=10)   # a title call that failed is tried again each round this long before the fallback
TITLE_PROMPT = (i18n.t("prompts.timeline_auto.title_prompt"))
MATTER_MAX = 20
DETAIL_MAX = 40
FALLBACK_STOP = frozenset({i18n.t("server.timeline_auto.dispatch_word")})   # a module word so common across AI Legion that sharing it says nothing


def rec_time(iso):
    """A record-clock stamp (job / route files, fixed record zone) on the user's wall clock (core/localtz.py)."""
    return datetime.fromisoformat(iso).replace(tzinfo=localtz.STORE).astimezone(localtz.zone()) if iso else None


def eligible(job):
    """A job that may belong to a recorded thread: never a standing round or Initiative work."""
    return not job.get("standing") and not job.get("confine") and job.get("project") != INITIATIVE


def continuation(job):
    return bool(job.get("resume")) or (job.get("decision") or {}).get("kind") == "follow"


def opens_row(job):
    """Only something he handed over himself starts a row: urgent, and a continuation must carry his words."""
    if not (eligible(job) and job.get("urgent")):
        return False
    return not continuation(job) or bool(HIS_WORDS.search(HEAD.sub("", job.get("prompt") or "")[:400]))


def request_text(job):
    """His request out of a dispatched prompt: router headers dropped, background lines kept short."""
    return LEAD.sub("", HEAD.sub("", job.get("prompt") or ""), count=1).strip()


def fallback_title(job):
    """No model: project, then the brief's problem line -> goal line (written by the router), else the user's first sentence; whole
 clauses, never a fragment cut mid-word."""
    prompt = job.get("prompt") or ""
    colon = _chars("patterns.timeline_auto.colon")
    line = lambda key: (re.search(rf"^(?:{i18n.pattern(key)})[{colon}:]\s*(.+)$", prompt, re.M) or [None, ""])[1].strip()
    issue, goal = line("patterns.timeline_auto.issue_label"), line("patterns.timeline_auto.goal_label")
    body = " → ".join(p for p in (issue, goal) if p) or request_text(job).split("\n")[0]
    return clean_title(i18n.t("server.timeline_auto.fallback_title", label=project_label(job['project']), body=body)) if body.strip() else job["project"]


def clean_title(t, limit=TITLE_MAX):
    t = re.sub(r"[()" + _chars("patterns.timeline_auto.brackets") + r"\"'`*#]", "", " ".join((t or "").split()))
    t = re.sub(r"^(" + i18n.pattern("patterns.timeline_auto.title_label") + r")\s*[:" + _chars("patterns.timeline_auto.colon")
               + r"]\s*", "", t).strip(" :,.;" + _chars("patterns.timeline_auto.trim"))
    if len(t) <= limit:
        return t
    cut = max(t.rfind(c, 0, limit) for c in ",; →" + _chars("patterns.timeline_auto.cut_at"))
    return (t[:cut] if cut >= limit // 2 else t[:limit - 1]).rstrip(" :,;→" + _chars("patterns.timeline_auto.rtrim")) + "…"


def _key(name):
    return re.sub(r"\s+", "", (name or "").partition(i18n.t("server.timeline_auto.paren"))[0])


def thread_matter(thread):
    """The matter (row stem) of a thread; a thread recorded before matters existed is named by its own title."""
    return thread.get("matter") or (thread.get("title") or "").partition(i18n.t("server.timeline_auto.paren"))[0].strip()


def fallback_matter(title, project, known=()):
    """No model answer: a short stem of KNOWN of the same project sharing a word (not the project's) with the title's module
, else "<label> <module>", else the title itself."""
    import tl_service
    label = project_label(project)
    head, sep, _ = (title or "").partition(i18n.t("server.timeline_auto.colon"))
    module = head[len(label):].strip() if sep and head.startswith(label) else ""
    if not module:
        return title
    mine = tl_service.name_tokens(module) - tl_service.GENERIC_TOKENS - FALLBACK_STOP - tl_service.name_tokens(label)
    best = max(((len(mine & tl_service.name_tokens(k)), k) for k in known
                if k.startswith(label) and i18n.t("server.timeline_auto.colon") not in k and len(k) <= MATTER_MAX + 4), default=(0, ""))
    return best[1] if best[0] else clean_title(f"{label} {module}", MATTER_MAX)


def split_title(raw, project, known=()):
    """(matter, title) from a titler's answer: two lines = matter name + detail line (a matter equal to a KNOWN stem is
 taken exactly as that stem), one line = the detail line, its matter by fallback_matter."""
    lines = [l for l in (raw or "").splitlines() if l.strip()]
    if not lines:
        return "", ""
    title = clean_title(lines[-1])
    if len(lines) == 1:
        return fallback_matter(title, project, known), title
    exact = next((k for k in known if _key(k) == _key(clean_title(lines[0], 200))), None)
    return exact or clean_title(lines[0], MATTER_MAX) or fallback_matter(title, project, known), title


def short_detail(title, project):
    """The detail a thread adds to its matter's row: what he was dealing with, i.e. its title without the project label and
 without the "-> <fix>" half, cut at a clause."""
    label = project_label(project)
    t = title[len(label):].lstrip(" :" + _chars("patterns.timeline_auto.colon")) if label and title.startswith(label) else title
    return clean_title(t.partition("→")[0], DETAIL_MAX)


def project_label(project):
    """How a row names the project for a stranger: AI Legion for this workspace, else the project's folder name."""
    return "AI Legion" if project == "tenthlegion-workspace" else (project or "")


def model_title(job, claude_bin, known=()):
    """One small claude -p call (haiku, no tools, no CLAUDE.md): "<matter>\\n<title>" (matter = one of KNOWN, the day's row
 stems, when the same matter); '' on any failure."""
    from .claude import claude_env
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    label = project_label(job.get("project"))
    listed = "\n".join(f"- {k}" for k in known) or i18n.t("prompts.timeline_auto.none")
    cmd = [claude_bin, "-p", TITLE_PROMPT.format(label=label, known=listed) + request_text(job)[:1500], "--effort", "medium", "--model", "haiku", "--tools", "",
           "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands", "--output-format", "json"]
    try:
        r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=TITLE_TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        log.info("timeline auto title cost=%s", data.get("total_cost_usd"))
        if data.get("is_error"):            # the AI's failure in its own words is no title
            raise RuntimeError("the call failed")
        lines = [l for l in (data.get("result") or "").splitlines() if l.strip()][:2]
        if not lines:
            return ""
        title = clean_title(lines[-1])
        title = title if not title or title.startswith(label) else clean_title(f"{label} {title}")
        matter = clean_title(lines[0], 200) if len(lines) == 2 else ""
        if matter and not any(_key(k) == _key(matter) for k in known) and not matter.startswith(label):
            matter = f"{label} {matter}"
        return f"{matter}\n{title}" if matter and title else title
    except Exception as err:
        log.warning("timeline auto: title call failed for %s (%s), using the brief", job.get("id"), type(err).__name__)
        return ""


def plan_text(thread, by_id, said=None):
    """What each job of the matter asked, for matching it to a plan row: [(HH:MM of his first message to the job, its
 brief)], the thread's title leading the first; a plan row starts only at the job that asks for it (a later
 follow-up must not date a start back to the thread's first message)."""
    out = []
    for i in thread["jobs"]:
        j = by_id.get(i)
        if not j or blip(j):
            continue
        times = [t for t in (said or {}).get(i, []) + said_at(j) if t.strftime("%Y-%m-%d") == thread["day"]]
        at = min(times) if times else rec_time(j["created"])
        out.append((at.strftime("%H:%M"), ("" if out else (thread.get("title") or "") + "\n") + request_text(j)[:1500]))
    return sorted(out, key=lambda x: x[0])


def row_name(stem, parts=()):
    """"<stem> (<part>; ...; auto marker)": what the user is doing, then the details, the auto marker closing them (tl_line.AUTO_RE)."""
    return i18n.t("server.timeline_auto.row", stem=stem,
                  parts=i18n.t("server.timeline_auto.part_sep").join([*parts, i18n.t("server.timeline_auto.auto_mark")]))


def dispatch_refs(thread, by_id):
    """'dispatched to tenthlegion-workspace jobs 5/6, net-doctor job 2': the agents the matter went to, by their panel number (seq; a job
 without one by its id's last 4 characters)."""
    per = {}
    for i in thread["jobs"]:
        j = by_id.get(i)
        if j and not blip(j):
            ref = (True, str(j["seq"])) if j.get("seq") else (False, i[-4:])
            refs = per.setdefault(j["project"], [])
            if ref not in refs:
                refs.append(ref)
    out = []
    for p in thread.get("projects") or [thread["project"]]:
        refs = per.get(p, [])
        nums, ids = sorted((r for n, r in refs if n), key=int), [r for n, r in refs if not n]
        out.append(" ".join([p] + ([i18n.t("server.timeline_auto.seq_nums", nums='/'.join(nums))] if nums else []) + (["/".join(ids)] if ids else [])))
    return i18n.t("server.timeline_auto.refs_lead") + i18n.t("server.timeline_auto.list_sep").join(out) if out else ""


def row_parts(thread):
    """The details of the matter's row: each joined thread's detail (none equal to the stem), then the dispatch refs."""
    stem = thread_matter(thread)
    parts = [d for d in dict.fromkeys(thread.get("details") or []) if d and _key(d) != _key(stem)]
    return parts + ([thread["refs"]] if thread.get("refs") else [])


def row_label(thread):
    return row_name(thread_matter(thread), row_parts(thread))


def carries(jobs):
    """{job id: ids of the earlier jobs of the window it carries on}: the job it follows (decision `of`; the old job's
 `continued:` follow-up), and a stopped (aborted / failed) job named in its prompt, decision or follow-ups that ended
 at most HANDOVER before it started, i.e. stopped and handed on (one project renamed to another);
 a later job that only talks about the stopped one (e.g. a bug report on it) is no hand-over."""
    by_id = {j["id"]: j for j in jobs}
    out = {}
    for j in jobs:
        dec = j.get("decision") or {}
        texts = [j.get("prompt") or "", dec.get("why") or ""] + \
            [f.get("text") or "" for f in j.get("followups") or [] if isinstance(f, dict)]
        named = {i for i in JOB_ID.findall("\n".join(texts)) if i in by_id and by_id[i].get("status") in ("aborted", "failed")
                 and by_id[i].get("finished") and by_id[i]["created"] < j["created"]
                 and rec_time(by_id[i]["finished"]) + HANDOVER >= rec_time(j["created"])}
        out[j["id"]] = {i for i in named | {dec.get("of")} if i in by_id and i != j["id"]}
    for j in jobs:
        for f in j.get("followups") or []:
            nxt = (f.get("via") or "")[len("continued:"):] if isinstance(f, dict) and (f.get("via") or "").startswith("continued:") else ""
            if nxt in out and nxt != j["id"]:
                out[nxt].add(j["id"])
    return out


def row_project(thread):
    """The row's project tag: every project the matter went through, in order (a hand-over shows as A → B)."""
    return " → ".join(thread.get("projects") or [thread["project"]])


def last_activity(jobs, now):
    return max((rec_time(j.get("finished")) if j.get("status") in ENDED else now) or rec_time(j["created"]) for j in jobs)


def assign(state, jobs, now):
    """Put every new eligible job of the window into a thread (creating threads); returns the threads touched."""
    by_id = {j["id"]: j for j in jobs}
    seen = set(state.setdefault("skipped", []))
    threads = state.setdefault("threads", {})
    for t in threads.values():
        seen.update(t["jobs"])
    since = rec_time(state["since"])
    links = carries(jobs)
    for j in sorted(jobs, key=lambda x: x["created"]):
        if j["id"] in seen or not eligible(j) or rec_time(j["created"]) < since:
            continue
        day = j["created"][:10]
        live = [t for t in threads.values() if t["day"] == day and t["state"] not in ("removed", "merged")]   # edited / deleted rows still absorb theirs
        hit = next((t for t in live if j.get("session") in t["sessions"]), None)
        if hit is None:
            hit = next((t for t in live if links.get(j["id"], set()) & set(t["jobs"])), None)
        if hit is None and (j.get("decision") or {}).get("kind") != "new":
            near = [t for t in live if t["project"] == j["project"]
                    and last_activity([by_id[i] for i in t["jobs"] if i in by_id] or [j], now) + MERGE_GAP >= rec_time(j["created"])]
            hit = near[-1] if near else None
        if hit is None and opens_row(j):
            hit = threads.setdefault(j["id"], {"id": j["id"], "project": j["project"], "day": day, "sessions": [],
                                               "jobs": [], "title": "", "written": None, "state": "active"})
        if hit is None:
            state["skipped"] = (state["skipped"] + [j["id"]])[-500:]
            seen.add(j["id"])
            continue
        join(hit, j)
        seen.add(j["id"])
    merge_carried(threads, links)
    return threads


def join(thread, job):
    thread["jobs"].append(job["id"])
    if job.get("session") and job["session"] not in thread["sessions"]:
        thread["sessions"].append(job["session"])
    projects = thread.setdefault("projects", [thread["project"]])
    if job["project"] not in projects:
        projects.append(job["project"])


def merge_carried(threads, links):
    """A thread opened by a job that turns out to carry on another thread's job (AI Legion's hand-over note reached it
 after it was assigned) joins that thread; its row, if written, is taken back by tick (state "merged")."""
    order = sorted(threads.values(), key=lambda t: t["id"])
    for t in order:
        if t["state"] != "active":
            continue
        prev = {i for jid in t["jobs"] for i in links.get(jid, ())} - set(t["jobs"])
        into = next((e for e in order if e is not t and e["day"] == t["day"] and e["state"] not in ("removed", "merged")
                     and prev & set(e["jobs"])), None)
        if into is None:
            continue
        absorb(into, t)
        log.info("timeline auto: thread %s carries on %s, merged", t["id"], into["id"])


def absorb(into, t):
    """Thread T becomes part of INTO (its jobs, sessions, projects and details); T's own row, if any, is taken back by tick."""
    for jid in t["jobs"]:
        if jid not in into["jobs"]:
            into["jobs"].append(jid)
    for s in t["sessions"]:
        if s not in into["sessions"]:
            into["sessions"].append(s)
    for p in t.get("projects") or [t["project"]]:
        if p not in into.setdefault("projects", [into["project"]]):
            into["projects"].append(p)
    for d in t.get("details") or []:
        if d not in into.setdefault("details", []):
            into["details"].append(d)
    t["state"], t["into"] = "merged", into["id"]


def blip(job):
    return job.get("status") == "aborted" and job.get("finished") and \
        (rec_time(job["finished"]) - rec_time(job["created"])).total_seconds() < BLIP_S


def said_at(job):
    """Times the user spoke on this matter quoted in a job's prompt and follow-ups ("the user HH:MM verbatim", "the user HH:MM-HH:MM
 decided"), each kept only within QUOTE_BACK before the moment it was handed over (a quote of an older message is no new one)."""
    out = []
    for stamp, text in [(job["created"], job.get("prompt") or "")] + \
            [(f.get("at"), f.get("text") or "") for f in job.get("followups") or [] if isinstance(f, dict) and f.get("at")]:
        try:
            at = rec_time(stamp)
        except (TypeError, ValueError):
            continue
        for m in SAID_RE.finditer(text if isinstance(text, str) else ""):
            for hm in filter(None, m.groups()):
                try:
                    t = at.replace(hour=int(hm[:2]), minute=int(hm[3:]), second=0)
                except ValueError:
                    continue                  # no clock time (27:29, 11:75)
                if at - QUOTE_BACK <= t <= at + timedelta(minutes=1):
                    out.append(t)
    return out


def his_times(thread, jobs, said):
    """Every moment he spoke on the matter: the router's record of each of his messages that reached one of the
 thread's jobs, plus times quoted in the jobs (chat-session dispatch / follow); the first job's start when nothing else."""
    mine = [j for j in jobs if j["id"] in thread["jobs"] and not blip(j)]
    own = {j["id"]: said.get(j["id"], []) + said_at(j) for j in mine}
    # a hand-over of his with no recorded time (router off, unquoted brief) counts its start, so a joined matter keeps it
    times = [t for j in mine for t in own[j["id"]] or ([] if continuation(j) else [rec_time(j["created"])])]
    if not times and mine:
        times = [rec_time(min(j["created"] for j in mine))]
    return sorted(set(t.replace(second=0, microsecond=0) for t in times))


# the main conversation's messages carry chat id "web" but live in conv/home.jsonl (web/server.py Room.chat_id)
MAIN_CHAT_ID, MAIN_LOG = "web", "home"


def chat_times(threads, by_id, directory, now, taken=None):
    """Resolve web turns on the recorder thread. Keep only user minutes, never chat text in state. TAKEN (a dict) receives
 {moment of each of his messages placed on a dispatched matter: its thread id} (timeline_chat leaves those alone)."""
    rooms, result = {}, {}
    for thread in threads.values():
        if thread["state"] == "merged" or thread["day"] != now.date().isoformat():
            continue
        for jid in thread["jobs"]:
            job = by_id.get(jid)
            if not job or blip(job):
                continue
            origin = job.get("origin") or {}
            if not isinstance(origin, dict) or origin.get("channel") != "web":
                continue
            room = origin.get("chat_id")
            room = MAIN_LOG if room == MAIN_CHAT_ID else room
            if isinstance(room, str) and re.fullmatch(r"[\w-]+", room):
                rooms.setdefault(room, {}).setdefault(thread["id"], []).append(job)
    unavailable = set()
    for room, groups in rooms.items():
        try:
            with (directory / (room + ".jsonl")).open(encoding="utf-8", errors="replace") as stream:
                _room_times(stream, groups, now, result, taken)
        except OSError:
            # Do not shorten a previously observed interval on a transient read failure.
            for key in groups:
                if (threads[key].get("written") or {}).get("observed"):
                    unavailable.add(key)
    result.update(dict.fromkeys(unavailable))
    return result


def _room_times(stream, groups, now, result, taken=None):
    # A quote or message id beats context. A project name alone is ambiguous with two matters.
    refs, projects = [], {}
    for key, jobs in groups.items():
        for job in jobs:
            projects.setdefault(job["project"], set()).add(key)
            refs.append((key, rec_time(job["created"]), job.get("prompt") or ""))
            for f in job.get("followups") or ():
                if isinstance(f, dict) and f.get("at") and isinstance(f.get("text"), str):
                    try:
                        refs.append((key, rec_time(f["at"]), f["text"]))
                    except (TypeError, ValueError):
                        continue
    # An older quote in the background of a brief is not part of this handover.
    earliest = {key: min(rec_time(j["created"]) for j in jobs) - BREAK for key, jobs in groups.items()}
    spans = {}
    for key, jobs in groups.items():
        for j in jobs:
            try:
                end = rec_time(j["finished"]) if j.get("finished") else now
            except (TypeError, ValueError):
                end = now
            spans.setdefault((key, j["project"]), []).append((rec_time(j["created"]) - BREAK, end + BREAK))
    seq, pending = [], []       # seq: [at, minute, key | AMBIGUOUS | None] for each of his messages, in order

    def own(entry, key):
        result.setdefault(key, set()).add(entry[1])
        if taken is not None:
            taken[entry[0]] = key
        entry[2] = key
    context = None
    window = timedelta(minutes=2)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    date_keys = {t.astimezone(localtz.STORE).date().isoformat() for t in (start, now)}
    for line in stream:
        if not any(d in line for d in date_keys):
            continue
        try:
            item = json.loads(line)
            at = rec_time(item["ts"])
            if not start <= at <= now:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        text = item.get("text") or ""
        if not isinstance(text, str):
            continue
        if item.get("role") == "user":
            mid = item.get("id")
            hits = {key for key, stamp, brief in refs if earliest[key] < at <= stamp <= now and stamp - at <= QUOTE_BACK
                    and ((isinstance(mid, str) and len(mid) >= 8 and mid in brief)
                         or (8 <= len(text) <= len(brief) and text in brief))}
            if not hits:
                # A spoken project name may be transcribed with spaces instead of hyphens.
                spoken = re.sub(r"[-_ ]+", "", text.casefold())
                # Named while one of that project's jobs of the matter was being handed over or still running.
                hits = {key for p, keys in projects.items() if p and "-" in p
                        and re.sub(r"[-_ ]+", "", p.casefold()) in spoken
                        for key in keys if any(lo < at <= hi for lo, hi in spans.get((key, p), ()))}
            entry = [at, at.replace(second=0, microsecond=0), None]
            seq.append(entry)
            if hits:
                context = None
                pending.clear()
                if len(hits) == 1:
                    own(entry, hits.pop())
                else:
                    entry[2] = AMBIGUOUS
            elif context and timedelta() <= at - context[0] <= window:
                own(entry, context[1])
            else:
                pending.append(entry)
        elif item.get("role") == "tenthlegion" and item.get("trace") and not NOTICE.match(text):
            # Only a direct turn can identify nearby follow-ups. Background notices cannot.
            hits = {key for p, keys in projects.items() if p and p in text for key in keys}
            if not hits:
                continue  # Other fragments of a reply do not restart or cancel the two-minute window.
            context = None
            if len(hits) == 1:
                key = hits.pop()
                if any(rec_time(j["created"]) - BREAK <= at for j in groups[key]):
                    for entry in pending:
                        if timedelta() <= at - entry[0] <= window:
                            own(entry, key)
                    context = (at, key)
            pending.clear()
    _continuity(seq, own, window)


AMBIGUOUS = "?"
NOTICE = re.compile(r"\s*(?:[\u23f3\u23f8\u23f9\u25b6\u26a0\u2705\u274c\U0001f501\U0001f9ed]|\S{0,3}\s*\[[\w.-]+\] )")


def _continuity(seq, own, window):
    """his unplaced messages between two of the same matter, every gap under BREAK, are that stretch too; so are
 the ones that follow a placed message at reply pace (each within WINDOW of the one before). Another matter's message
 or an ambiguous one is never crossed."""
    placed = [i for i, e in enumerate(seq) if e[2] is not None]
    for i, j in zip(placed, placed[1:]):
        key = seq[i][2]
        if j > i + 1 and key != AMBIGUOUS and seq[j][2] == key \
                and all(seq[n + 1][0] - seq[n][0] < BREAK for n in range(i, j)):
            for n in range(i + 1, j):
                own(seq[n], key)
    for i, e in enumerate(seq):
        if e[2] in (None, AMBIGUOUS):
            continue
        for n in range(i + 1, len(seq)):
            if seq[n][2] is not None or seq[n][0] - seq[n - 1][0] > window:
                break
            own(seq[n], e[2])


def desired(thread, jobs, now, waiting=lambda j: "", said=None, carried=frozenset(), chat=()):
    """(segs, status, tail) the thread's row should show now: only the time he spends on it
 counts. Segments = clusters of his messages on the matter (a gap of BREAK or more starts a new one), each from its first
 message through its last observed chat minute (one minute for a singleton or legacy marker).
 The agents' background run time is never his. ◐ while he is still in a
 cluster; then done when the jobs are done, cancelled "your call" / interrupted, or cancelled "agent running" while they still run without the user. A job in
 CARRIED (stopped and carried on by another job) never decides the status: its stop is no interruption of the matter."""
    mine = sorted((j for j in jobs if j["id"] in thread["jobs"] and not blip(j)), key=lambda j: j["created"])
    if not mine:
        return None
    if chat:
        # Real observations supersede synthetic dispatch starts, including retries.
        times = sorted(set(chat).union(t.replace(second=0, microsecond=0) for j in mine
                       for t in (said or {}).get(j["id"], []) + said_at(j)))
    else:
        times = his_times(thread, jobs, said or {})
    times = [t for t in times if t.strftime("%Y-%m-%d") == thread["day"]]
    if not times:
        return None
    spans = [[times[0], times[0]]]
    for t in times[1:]:
        if t - spans[-1][1] >= BREAK:
            spans.append([t, t])
        else:
            spans[-1][1] = t
    day_end = datetime.fromisoformat(thread["day"]).replace(tzinfo=localtz.zone()) + timedelta(hours=23, minutes=59)
    segs = [[a.strftime("%H:%M"), min(b if b in chat and a < b else b + timedelta(minutes=1),
                                      day_end).strftime("%H:%M")] for a, b in spans]
    talking = now - spans[-1][1] < BREAK and now < day_end      # the day's last minute closes it: nobody comes back to it
    ended = all(j.get("status") in ENDED for j in mine)
    last = max([j for j in mine if j["id"] not in carried] or mine, key=lambda j: j.get("finished") or j["created"])
    age = (now - rec_time(last.get("finished") or last["created"])).total_seconds()
    settled = ended and not 0 <= age < SETTLE_S      # below 0: a past day made up later, the job long over
    if talking:
        segs[-1][1] = None
        status, tail = "running", ""
    elif not settled:
        status, tail = "paused", i18n.t("server.timeline_auto.tail_running")
    elif last["status"] == "done" or last["id"] in carried:
        status, tail = ("paused", i18n.t("server.timeline_auto.tail_waiting")) if last["status"] == "done" and waiting(last) else ("done", "")
    else:
        status, tail = "paused", i18n.t("server.timeline_auto.tail_stopped")
    return segs, status, tail


def route_times(path):
    """{job id: [moments]} from the router's record (state/router/routes.jsonl): each of his messages and the jobs it
 started or followed into."""
    out = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
            ts = datetime.fromtimestamp(rec["msg"]["date"], localtz.zone()) if (rec.get("msg") or {}).get("date") else rec_time(rec["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        ids = {h.get("job") for h in rec.get("hops") or []} | {p.get("follow") for p in rec.get("parts") or []}
        for jid in ids - {None, ""}:
            out.setdefault(jid, []).append(ts)
    return out


def write_row(thread, want, dry=False):
    """Write the thread's row through tl_service.track; returns (outcome, segments the row shows, start of a joined hand row's
 segment he holds open himself, tl_service.join_hand) — outcome 'written',
 'same', 'edited', 'gone', …; the segments differ from WANT's where another row already holds the time (clip_busy)."""
    import tl_service
    segs, status, tail = want[:3]
    name = row_label(thread) + tail
    w = thread.get("written")
    prev = ([tuple(s) for s in w["segs"]], w["status"], w.get("name"), w.get("held")) if w else None
    seen = (w or {}).get("details", row_parts(thread) if thread.get("adopted") else [])
    fresh = [p for p in row_parts(thread) if p not in seen]   # only what a joined hand row has not been given yet
    day = datetime.fromisoformat(thread["day"]).date()
    if dry:
        return f"would write {tl_service.header(day)} {status} {segs} {name}"
    n = tl_service.note_for(tl_service.list_notes(), day)
    if not n:
        return "no-note"
    for attempt in range(2):
        box, wrote = {}, {}
        try:
            tl_service.transact(n["id"], lambda doc: box.update(r=tl_service.track(
                doc, tl_service.header(day), name, [tuple(s) for s in segs], status, prev=prev, cover=want[3],
                plan=want[4] if len(want) > 4 else None, details=fresh, wrote=wrote)))
            return box.get("r", "same"), wrote.get("segs"), wrote.get("held")
        except tl_service.note_write.Stale:
            if attempt:
                return "stale"
    return "stale"


def sound(jobs, faults):
    """JOBS whose own stamps can be read; a broken record is left out and named in FAULTS, never the end of the round."""
    out = []
    for j in jobs:
        try:
            for stamp in filter(None, (j["created"], j.get("finished"))):
                rec_time(stamp)
            if not j["id"] or not j["project"] or not j["created"]:
                raise ValueError("no id, project or start")
            out.append(j)
        except DATA_ERRORS as err:
            fault(faults, str(j.get("id") if isinstance(j, dict) else j), err)
    return out


_told = {}              # {matter: its fault already in the log}: one that stays is written there once, not every round


def fault(faults, key, err):
    """One matter that cannot be worked out: kept in FAULTS (the round's record, RUN_FILE), its trace logged once."""
    faults[key] = f"{type(err).__name__}: {err}"[:200]
    if _told.get(key) != faults[key]:
        _told[key] = faults[key]
        log.error("timeline auto: %s left out of this round", key, exc_info=err)


def name_threads(threads, jobs, now, titler, by_id, known_for, waiting, said, carried, faults):
    """Name every new thread that has something to show (matter + title, one titler call each) and fold a thread whose
 matter already has a thread today into it, before anything is written; returns report lines."""
    out = []
    for t in sorted(threads.values(), key=lambda x: x["id"]):
        if t["state"] != "active" or t["title"]:
            continue
        try:
            shows = desired(t, jobs, now, waiting, said, carried)
        except DATA_ERRORS as err:
            fault(faults, t["id"], err)
            continue
        if shows is None:
            continue
        first, known = by_id.get(t["jobs"][0]), known_for(t["day"])
        raw = titler(first, known) if titler and first else ""
        if not raw and titler and first and now - rec_time(first["created"]) < TITLE_RETRY:
            continue                          # the title call failed (e.g. timed out under load): try again next round
        matter, title = split_title(raw, t["project"], known)
        if not title:
            title = fallback_title(first or {"project": t["project"]})
            matter = fallback_matter(title, t["project"], known)
        t["title"], t["matter"], t["details"] = title, matter, [short_detail(title, t["project"])]
        into = next((e for e in sorted(threads.values(), key=lambda x: x["id"]) if e is not t and e["day"] == t["day"]
                     and e.get("kind") != "chat"   # a chat matter a dispatch takes up is merged the other way (timeline_chat)
                     and e["state"] not in ("removed", "merged") and _key(thread_matter(e)) == _key(matter)), None)
        if into is not None:
            absorb(into, t)
            out.append(f"{t['day']} {title}: joins {matter}")
            log.info("timeline auto: thread %s is the matter %s, joined %s", t["id"], matter, into["id"])
        elif not any(_key(k) == _key(matter) for k in known):
            known.append(matter)
    return out


def tick(jobs, now=None, state_file=STATE_FILE, titler=None, writer=write_row, waiting=lambda j: "", dry=False, said=None,
         stems=None, chat_dir=None, labeler=None, faults=None):
    """One round over the dispatch job records and, with CHAT_DIR, the matters he only talks through (timeline_chat;
 LABELER(prompt) -> answer labels his messages); returns report lines. TITLER(job, known) names a new thread (known =
 the day's row stems: STEMS(day) from the note, plus today's matters). A matter whose records cannot be read is left out
 and put into FAULTS ({thread or job id: error}); the others are written all the same."""
    now = now or localtz.now()
    faults = {} if faults is None else faults
    jobs = sound(jobs, faults)
    state = read_json(state_file, {})
    state.setdefault("since", now.replace(hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%S"))
    threads = assign(state, jobs, now)
    by_id = {j["id"]: j for j in jobs}
    carried = {i for ids in carries(jobs).values() for i in ids}
    cache = {}

    def known_for(day):
        if day not in cache:
            mine = [t["matter"] for t in threads.values() if t["day"] == day and t.get("matter")
                    and t["state"] not in ("removed", "merged")]
            cache[day] = list(dict.fromkeys(mine + list(stems(day) if stems else [])))
        return cache[day]
    out = name_threads(threads, jobs, now, titler, by_id, known_for, waiting, said, carried, faults)
    taken = {}
    observed = chat_times(threads, by_id, chat_dir, now, taken) if chat_dir else {}
    today = now.strftime("%Y-%m-%d")
    # the labels are kept for the running day only: a past day made up later must not clear them, and what a row of that day
    # already shows (part of it known from its labels alone) stays
    if (state.get("chat") or {}).get("day", "") > today:
        for t in threads.values():
            if t["day"] == today and t.get("written") and t.get("kind") != "chat" and observed.get(t["id"], ()) is not None:
                observed[t["id"]] = set(observed.get(t["id"]) or ()) | shown_minutes(t)
    elif chat_dir:
        from . import timeline_chat
        extra = timeline_chat.update(state, threads, timeline_chat.scan(chat_dir, now), taken, known_for(today),
                                     labeler, now, thread_matter)
        for tid, minutes in extra.items():
            if tid not in observed or observed[tid] is not None:
                observed[tid] = set(observed.get(tid) or ()) | minutes
    for t in sorted(threads.values(), key=lambda x: x["id"]):
        if t["day"] > today:
            continue                          # a past day is being made up: later rows are not its business
        if t["state"] == "merged" and t.get("written"):
            want = ([], None, "")             # merged into the thread it carries on: take back its own row
        elif t["state"] != "active":
            continue
        elif t.get("kind") == "chat":
            from . import timeline_chat
            want = timeline_chat.desired(t, now)
        else:
            turns = observed.get(t["id"], ())
            if turns is None:
                continue
            try:
                want = desired(t, jobs, now, waiting, said, carried, turns)
            except DATA_ERRORS as err:
                fault(faults, t["id"], err)
                continue
        if want is None:
            if t.get("written") and all(by_id.get(i) and by_id[i].get("status") in ENDED for i in t["jobs"]):
                want = ([], None, "")         # only blips left: take back the row written for it
            else:
                continue
        if not t["title"]:
            continue                          # not named yet (name_threads retries a failed title call)
        chat_row = t.get("kind") == "chat"
        t["refs"] = "" if chat_row else dispatch_refs(t, by_id)
        cur = t.get("written")
        if cur and (cur.get("want", cur["segs"]), cur["status"], cur.get("tail", "")) == (want[0], want[1], want[2]):
            continue
        if chat_row:
            from . import timeline_chat
            first = timeline_chat.first_time(t) if t.get("times") else now
        else:
            first = rec_time(min(by_id[i]["created"] for i in t["jobs"] if i in by_id))
        if not cur and (want[1] is None or (now - first).total_seconds() < GRACE_S):
            continue
        lo = max(first - COVER_BEFORE, first.replace(hour=0, minute=0))
        hi = min(now, lo.replace(hour=23, minute=59))
        near = min(first + COVER_BEFORE, hi)
        # a chat matter names no project: only a row of the same matter nearby covers it, never a word in a row name
        want = want + (("\0" if chat_row else t["project"], lo.strftime("%H:%M"), hi.strftime("%H:%M"), t["title"],
                        near.strftime("%H:%M")), None if chat_row else plan_text(t, by_id, said))
        res = writer(t, want, dry) if writer else "dry"
        res, shown, held = (tuple(res) + (None,))[:3] if isinstance(res, tuple) else (res, None, None)
        out.append(f"{t['day']} {t['title']}: {res}")
        if dry:
            continue
        if t["state"] == "merged":
            t["written"] = None               # removed, or edited / deleted by him: either way never touched again
        elif res == "removed":
            t["written"], t["state"] = None, "removed"
        elif res in ("written", "same", "joined"):
            t["written"] = {"segs": [list(x) for x in shown] if shown is not None else want[0], "want": want[0],
                            **({"observed": True} if observed.get(t["id"]) else {}),
                            "status": want[1], "tail": want[2], "name": row_label(t) + want[2],
                            "details": row_parts(t), **({"hand": True} if res == "joined" or (cur or {}).get("hand") else {}),
                            **({"held": held} if held else {})}
        elif res in ("edited", "gone", "covered", "started"):
            t["state"] = res
            log.info("timeline auto: row of %s %s (by hand or his plan row), left alone from now on", t["title"], res)
        write_json(state_file, state)         # after every write, so a round that dies never orphans a row
    cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    state["threads"] = {k: v for k, v in threads.items() if v["day"] >= cutoff}
    if not dry:
        write_json(state_file, state, again=True)
    return out


def live_tick(cfg=None, dry=False, day=None, faults=None):
    """One round on the live records; DAY ("YYYY-MM-DD"): that past day, as it stood at its end."""
    import dispatch
    from . import timeline_chat
    bin_ = ai.bin("judge", (cfg or {}).get("claude_bin") or dispatch.claude_bin())
    now = localtz.now()
    if day:
        now = datetime.fromisoformat(day).replace(hour=23, minute=59, second=59, tzinfo=localtz.zone())
    today = now.strftime("%Y-%m-%d")
    jobs = dispatch.jobs_named([r["id"] for r in dispatch.job_index() if (r["created"] or "") >= today
                                and (not day or r["created"][:10] == day)])
    return tick(jobs, now=now, faults=faults, titler=None if dry else (lambda j, known: model_title(j, bin_, known)), waiting=dispatch.waiting_on_him,
                dry=dry, said=route_times(ROUTES_FILE), stems=note_stems, chat_dir=STATE_DIR / "web" / "conv",
                labeler=None if dry else (lambda text: timeline_chat.model_label(text, bin_)))


def note_stems(day):
    """The day's row stems in the Timeline note (read only): every row but ○ plan rows, his and ours."""
    import tl_line
    import tl_service
    d = datetime.fromisoformat(day).date()
    n = tl_service.note_for(tl_service.list_notes(), d)
    if not n:
        return []
    rows = tl_service.day_of(n["id"], tl_service.header(d)).rows
    return [r.name.partition(i18n.t("server.timeline_auto.paren"))[0].strip() for r in rows if r.status != "todo" and r.name not in tl_line.PLACEHOLDERS]


def adopt(day, stem, ids, state_file=STATE_FILE):
    """Bind threads to the row STEM (a row AI Legion or he merged by hand): the first thread takes the matter, the others are
 absorbed into it (their own rows, if still there, are taken back), and the details already listed are not re-added."""
    state = read_json(state_file, {})
    threads = state.get("threads", {})
    picked = [threads[i] for i in ids if i in threads and threads[i]["day"] == day]
    if not picked:
        return f"no thread of {day} among {ids}"
    head = picked[0]
    head["details"] = [short_detail(head["title"], head["project"])] if head.get("title") else []
    for t in picked[1:]:
        t.setdefault("details", [short_detail(t["title"], t["project"])] if t.get("title") else [])
        written = t.get("written")
        absorb(head, t)
        t["written"] = written
    head.update(matter=stem, state="active", adopted=True)
    head.pop("written", None)
    write_json(state_file, state)
    return i18n.t("server.timeline_auto.adopted", id=head['id'], stem=stem, jobs=len(head['jobs']), absorbed=[t['id'] for t in picked[1:]])


def shown_minutes(t):
    """First and last minute of every stretch the thread's row shows."""
    at = lambda hm: datetime.fromisoformat(f"{t['day']}T{hm}").replace(tzinfo=localtz.zone())
    return {at(hm) for seg in t["written"]["segs"] for hm in seg if hm}


def note_round(day, error="", path=None, now=None):
    """Write down how a round of DAY went: ERROR counts up `fails` and leaves DAY owed until a clean round of it."""
    path, now = path or RUN_FILE, now or localtz.now()
    rec = read_json(path, {})
    stamp = now.isoformat(timespec="seconds")
    owed = set(rec.get("owed") or ()) - {day}
    new = {"at": stamp, "fails": 0}
    if error:
        owed.add(day)
        new.update(fails=int(rec.get("fails") or 0) + 1, since=rec.get("since") or stamp, error=error[:300])
    cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    new["owed"] = sorted(d for d in owed if d >= cutoff)
    write_json(path, new, again=True)
    return new


def one_round(cfg, live=None, path=None, now=None):
    """What the thread does every POLL_S: today's round, then each past day a failure left owed (every
 round died on one quoted time, and after midnight nobody looked at that day again). Never raises for a failed round."""
    live, faults = live or live_tick, {}
    today = (now or localtz.now()).strftime("%Y-%m-%d")
    try:
        for line in live(cfg, faults=faults):
            log.info("timeline auto: %s", line)
    except Exception as err:
        log.exception("timeline auto-record failed")
        return note_round(today, f"{type(err).__name__}: {err}", path, now)
    rec = note_round(today, "; ".join(f"{k}: {v}" for k, v in faults.items()), path, now)
    for day in [d for d in rec["owed"] if d < today]:
        try:
            lines = live(cfg, day=day, faults={})
        except Exception:
            log.exception("timeline auto: %s not made up yet", day)
            break
        for line in lines:
            log.info("timeline auto: made up %s", line)
        if any(line.endswith(": stale") for line in lines):
            break                             # the note was being changed: next round
        rec["owed"].remove(day)
        write_json(path or RUN_FILE, rec)
        log.info("timeline auto: %s made up", day)
    return rec


class AutoRecord(threading.Thread):
    def __init__(self, cfg):
        super().__init__(name="timeline-auto", daemon=True)
        self.cfg = cfg

    def run(self):
        while True:
            examtime.stand_by()                 # a small model call per matter: taken up after his test or interview
            try:
                one_round(self.cfg)
            except Exception:
                log.exception("timeline auto-record: the round could not be written down")
            time.sleep(POLL_S)


def main(argv):
    if not argv or argv[0] not in ("tick", "status", "adopt") or argv[0] == "adopt" and len(argv) < 4:
        print("usage: python3 -m core.timeline_auto tick [--dry [--day YYYY-MM-DD]] | status | adopt <YYYY-MM-DD> <stem> <thread id>...")
        return 2
    if argv[0] == "adopt":
        print(adopt(argv[1], argv[2], argv[3:]))
        return 0
    if argv[0] == "status":
        st = read_json(STATE_FILE, {})
        for t in st.get("threads", {}).values():
            w = t.get("written") or {}
            print(f"{t['day']} [{t['state']}] {t['title'] or '?'} · {t['project']} · {w.get('status')} {w.get('segs')} · jobs {len(t['jobs'])}")
        return 0
    day = argv[argv.index("--day") + 1] if "--day" in argv[:-1] else None
    if "--day" in argv and (not day or "--dry" not in argv):
        print("a past day is only shown here (--dry --day YYYY-MM-DD); the service writes it, from `owed` in " + RUN_FILE.name)
        return 2
    for line in live_tick(dry="--dry" in argv, day=day):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
