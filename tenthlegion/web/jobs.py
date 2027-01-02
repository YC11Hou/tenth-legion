# SPDX-License-Identifier: MIT
"""Live execution traces of dispatched project agents, for the web chat.

A job is tracked once AI Legion's trace links a `dispatch.py run` step to it, or when a running job with origin web
shows up in the dispatch state dir. While a tracked job runs, poll tails its raw stream-json log
(state/dispatch/<job>.log) from the last offset, maps the new lines with the same core.stream.StreamMapper the chat
uses (so labels, outcomes and subagent nesting match) and folds them into a per-job trace (exectrace.py), publishing
each change as a {"type": "job"} event. A finished job's compact trace is kept in <state>/job_traces/<job>.json;
jobs nobody tracked live (e.g. started from Discord) are rebuilt from their log when their report is shown.
Python 3.9 compatible.
"""
import json
import logging
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import lean
import exectrace as trace

TENTHLEGION = Path(__file__).resolve().parent.parent
for _p in (TENTHLEGION, TENTHLEGION / "dispatch"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import dispatch                          # noqa: E402
import progress                          # noqa: E402 (what each agent is doing and how far: chain + brief)
import eta                               # noqa: E402 (estimated remaining: remaining-time estimate from history + checklist)
import replay                            # noqa: E402 (a round without a recording, drawn as terminal output from its log)
import jobfiles                          # noqa: E402 (an ended job's log / recording may sit gzipped in the archive)
import approval                          # noqa: E402 (an agent's permission dialog, answered from the page)
import jobname                           # noqa: E402 (short title: the short name every form shows instead of the prompt)
from core.stream import StreamMapper, without_pictures     # noqa: E402
from core import i18n, localtz  # noqa: E402 record clock (config record_timezone)


def ai_name(pid) -> str:
    """The name shown on a job he put on an AI of its own (dispatch.py --ai)."""
    return (dispatch.ai.store.catalog.PROVIDERS.get(pid) or {}).get("name") or str(pid)

log = logging.getLogger("tenthlegion.web.jobs")
TZ = localtz.STORE
READ_MAX = 4 * 1024 * 1024              # bytes of log read per job per tick; the rest waits for the next tick
BURST = 30                              # more changed steps than this in one tick -> one "sync" event instead
SCAN_HOURS = 6                          # only records touched this recently are considered by scan
LIVE_STEPS = 200
TTY_MAX = 4 * 1024 * 1024                # bytes of a job's terminal output per /api/jobs/<id>/tty call
SMALL_RAW = 256 * 1024                   # a recording gone through whole even for a page that only might open it
LATEST_RAW = (2, 8)                     # recording bytes read per digest byte asked for, tried in turn, see tty_latest
DIGESTS_KEPT = 8                        # recordings kept compacted in memory, see tty_digest
PANEL_HOURS = 2                         # jobs that ended this recently stay in the panel data (page links, not shown as rows)
ENDED = dispatch.ENDED
DIGESTS, DIGEST_LOCK = {}, threading.Lock()   # job -> (compacted recording, raw bytes it covers), newest last


def epoch(iso):
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=TZ).timestamp() if iso else None
    except ValueError:
        return None


JOB_ID = re.compile(r"J\d{8}-\d{6}-[0-9a-f]{4}")
# The note dispatch.py opens a resumed job with (its {result} is cut text, so brackets in it may not close), both languages.
RESUMED = [tuple(re.sub(r"<NAME>.*", "", x).strip() for x in re.split(r"\{job_id\}|\{result\}", i18n.table(la)["prompts.dispatch.resume_head"]))
           for la in i18n.LANGS]
# The overseer opens a step it gives out with a note naming the matter; up to that name, both languages.
OVERSEEN = jobname.OVERSEEN


def title(rec, depth=8) -> str:
    """What REC is about, on one line: its task without the opening note that only says which job it continues; one that
 merely goes on after a break (liveness, a restart) has the title of the job it continues, never the note's own words;
 a step the overseer gave out has the name of its matter. Every form shows the job's short name (jobname.py, M0003
 12/18), never the opening words of a dispatch or a voice message: the one on its record, for a job from before it
 the ledger matter it belongs to, else its own words tidied into one."""
    text = " ".join((rec.get("prompt") or "").split())
    matter = jobname.matter_in(text)
    if matter:
        return matter
    if rec.get("name"):
        return rec["name"]
    ledger = jobname.matter_of(rec, dispatch.jobs_named)
    if ledger:
        return ledger
    before = (rec.get("decision") or {}).get("of")
    if not before:
        return jobname.tidy(text) or text
    if any(text.startswith(a + " " + before) or text.startswith(a + before) for a, _, _ in RESUMED):
        prev = dispatch.jobs_named([before]) if depth else []
        rest = next((text.rpartition(c)[2] for _, _, c in RESUMED if c and c in text), "")
        return (title(prev[0], depth - 1) if prev else "") or jobname.tidy(rest) or str(rec.get("project") or "")
    own, close = text, {"(": ")", "\uff08": "\uff09"}.get(text[:1])
    if close:
        level = 0
        for i, c in enumerate(text):
            level += (c == text[0]) - (c == close)
            if not level:
                own = text[i + 1:].strip() if JOB_ID.search(text[:i]) else text
                break
    inner = jobname.matter_in(own) if own else ""
    if inner:                                   # a follow-up of an overseer step: the matter's name, never the note's own words
        return inner
    if own and not (rec.get("liveness") or {}).get("from"):
        return jobname.tidy(own) or own
    prev = dispatch.jobs_named([before]) if depth else []
    return title(prev[0], depth - 1) if prev else jobname.tidy(own or text) or text


def phase(rec, place) -> dict:
    """What the panel says of a live job: `doing`, `paused` (begun, its memory given back or about to be) or `queued` (not
 begun), and how many waiting jobs go before a paused one (PLACE, governor.place). The one place that decides what the Agent
 list shows: a job under way or paused keeps its row, so a closed process never makes one disappear (the user); one not begun has no row and no part in the count until it starts."""
    if rec.get("status") not in dispatch.LIVE:
        return {}
    if not rec.get("paused"):
        return {"phase": "queued" if rec.get("status") == "queued" else "doing"}      # queued: its worker is up, not let go yet
    if not (rec.get("started") and dispatch.governor.begun(rec)):
        return {"phase": "queued"}
    return {"phase": "paused", "ahead": place.get(rec["id"], 0)}


class JobTraces:
    def __init__(self, state_dir: Path, publish):
        self.dir = Path(state_dir) / "job_traces"
        self.publish = publish
        self.lock = threading.RLock()
        self.jobs = {}                   # job id -> {"rec", "trace", "mapper", "off", "ended", "seen"}

    # ------------------------------------------------------------ records

    @staticmethod
    def record(job_id):
        try:
            rec = dispatch.read_job(job_id)
            return (dispatch.reconcile(rec) or [rec])[0]       # a vanished worker reads as aborted, not running forever
        except (dispatch.DispatchError, ValueError, OSError):
            return None

    @staticmethod
    def header(rec, t=None) -> dict:
        """What a page needs to label and time a job, without its steps."""
        started = epoch(rec.get("started")) or epoch(rec.get("created")) or time.time()
        started += rec.get("paused_secs") or 0.0      # time frozen by the governor is not time used
        end = epoch(rec.get("finished")) if rec.get("status") in ENDED else None
        seq = rec.get("seq") or 0
        return {"id": rec["id"], "project": rec["project"], "seq": seq, "actor": trace.job_actor(rec["project"], seq),
                "status": rec.get("status") or "queued", "started": started, "now": time.time(),
                "paused": end is None and bool(rec.get("paused") or not rec.get("started")),      # the page stops its clock at secs; started stays put, so no push per tick
                "secs": round(end - started if end else eta.used_secs(rec)), "n": t["n"] if t else 0, "cost": rec.get("cost_usd"),
                "turns": rec.get("turns"), **({"ai": ai_name(rec["ai"])} if rec.get("ai") else {})}

    # ------------------------------------------------------------ tracking

    def track(self, job_id):
        """Start following a job (any thread); returns its live view or None when there is no such job."""
        with self.lock:
            if job_id in self.jobs:
                return self.view(job_id)
            rec = self.record(job_id)
            if not rec:
                return None
            rec["seq"] = dispatch.job_seq(rec)
            h = self.header(rec)
            j = {"rec": rec, "trace": trace.new(h["actor"], h["started"]), "mapper": StreamMapper(role="dispatch"), "off": 0,
                 "ended": False, "seen": False}
            self.jobs[job_id] = j
            self._read(job_id, j)
            v = self.view(job_id)
        self.publish({"type": "job", "op": "start", "job": v})
        return v

    def active(self) -> bool:
        return any(not j["ended"] for j in self.jobs.values())

    def poll(self, scan=False):
        """One tick (blocking file reads; run it off the event loop): tail every running job, pick up new ones."""
        if scan:
            self.scan()
        with self.lock:
            ids = [k for k, j in self.jobs.items() if not j["ended"]]
        for jid in ids:
            try:
                with self.lock:
                    self._tick(jid)
            except Exception:
                log.exception("job trace %s failed", jid)

    def scan(self):
        """Running jobs that were dispatched from the web chat but not linked to a step (e.g. after a restart)."""
        cutoff = time.time() - SCAN_HOURS * 3600
        for rec in sorted(dispatch.job_index(), key=lambda r: r["id"]):    # slim rows, only changed files parsed
            if rec["id"] in self.jobs or (rec.get("mtime") or 0) < cutoff:
                continue
            if rec.get("status") in ("queued", "running") and (rec.get("origin") or {}).get("channel") == "web":
                self.track(rec["id"])

    def _tick(self, jid):
        j = self.jobs[jid]
        rec = self.record(jid) or j["rec"]
        status_changed = rec.get("status") != j["rec"].get("status") or rec.get("started") != j["rec"].get("started") \
            or bool(rec.get("paused")) != bool(j["rec"].get("paused"))
        if status_changed and rec.get("started") and not j["trace"]["steps"]:
            j["trace"]["started"] = epoch(rec["started"]) or j["trace"]["started"]
        rec["seq"] = j["rec"].get("seq") or rec.get("seq")
        j["rec"] = rec
        changed, more = self._read(jid, j)
        if len(changed) > BURST:
            self.publish({"type": "job", "op": "sync", "job": self.view(jid)})
        else:
            for st in changed:
                self.publish({"type": "job", "op": "step", "id": jid, "step": st, "n": j["trace"]["n"]})
        if rec.get("status") in ENDED and not more:
            j["ended"] = True
            self._save(jid, j)
            status_changed = True
        if status_changed:
            self.publish({"type": "job", "op": "status", "job": self.header(rec, j["trace"])})

    def _read(self, jid, j):
        """Fold the log lines written since the last read; returns (changed steps, more bytes pending)."""
        path = dispatch.STATE / f"{jid}.log"
        try:
            with jobfiles.open(path) as f:
                f.seek(j["off"])
                chunk = f.read(READ_MAX)
                size = f.seek(0, 2)
        except OSError:
            return [], False
        end = chunk.rfind(b"\n") + 1
        j["off"] += end
        now = None if j["seen"] else 0.0       # the backlog read at first sight carries no timing
        j["seen"] = True
        changed = {}
        for line in chunk[:end].split(b"\n"):
            try:
                data = json.loads(without_pictures(line))
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            for ev in j["mapper"].map(data):
                trace.trim(j["trace"])
                st = trace.fold(j["trace"], ev, now)
                if st:
                    if jid in (st.get("jobs") or []):      # a job never dispatches itself: it only read its own dispatch
                        st["jobs"] = [x for x in st["jobs"] if x != jid]
                    changed[st["id"]] = st
        return list(changed.values()), j["off"] < size

    # ------------------------------------------------------------ views

    def view(self, jid, steps=True) -> dict:
        j = self.jobs[jid]
        v = self.header(j["rec"], j["trace"])
        if steps:
            v["steps"] = j["trace"]["steps"][-LIVE_STEPS:]
            v["omitted"] = j["trace"].get("omitted", 0) + max(0, len(j["trace"]["steps"]) - LIVE_STEPS)
        return v

    @staticmethod
    def brief(v, tail) -> dict:
        steps = (v or {}).get("steps")
        if not steps or len(steps) <= tail:
            return v
        kept = steps[len(steps) - tail:]
        return dict(v, steps=kept, omitted=(v.get("omitted") or 0) + len(steps) - len(kept), tail=True)

    def _save(self, jid, j):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            out = {"job": self.header(j["rec"], j["trace"]), "trace": trace.compact(j["trace"], self.header(j["rec"])["secs"])}
            tmp = self.dir / f"{jid}.tmp"
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.dir / f"{jid}.json")
        except OSError:
            log.exception("saving job trace %s failed", jid)

    def final(self, jid):
        """(header, compact trace) of a finished job for its report message: live, saved, or rebuilt from the log."""
        with self.lock:
            j = self.jobs.get(jid)
            if j and not j["ended"]:
                for _ in range(50):
                    self._tick(jid)
                    if j["ended"] or not (self.record(jid) or {}).get("status") in ENDED:
                        break
            if j:
                h = self.header(j["rec"], j["trace"])
                return h, trace.compact(j["trace"], h["secs"])
        try:
            saved = json.loads((self.dir / f"{jid}.json").read_text(encoding="utf-8"))
            return saved["job"], saved["trace"]
        except (OSError, ValueError, KeyError):
            pass
        rec = self.record(jid)
        if not rec:
            return None, None
        self.track(jid)
        with self.lock:
            j = self.jobs[jid]
            for _ in range(50):
                self._tick(jid)
                if j["ended"]:
                    break
            h = self.header(j["rec"], j["trace"])
            return h, trace.compact(j["trace"], h["secs"])

    # ------------------------------------------------------------ task panel (every job, whatever channel it came from)

    @classmethod
    def summary(cls, rec) -> dict:
        """One panel row: the header plus a one-line task, when it ended, and (live jobs) what it is doing now and the
 remaining-time estimate (eta.py)."""
        rec = dict(rec, seq=dispatch.job_seq(rec))
        return dict(cls.header(rec), task=title(rec)[:140], ended=epoch(rec.get("finished")) if rec.get("status") in ENDED else None,
                    followups=cls.followups(rec), decision=rec.get("decision"), tty=cls.screen_of(rec),
                    brief=progress.row(rec) if rec.get("status") in dispatch.LIVE else None,
                    ask=rec.get("ask") if rec.get("status") in dispatch.LIVE else None,
                    eta=eta.estimate(rec, progress.read_brief(rec["id"]).get("items")) if rec.get("status") in dispatch.LIVE else None)

    @staticmethod
    def screen_of(rec) -> dict:
        """What the page's terminal shows REC in: its recording, or the same box drawn from its log (dispatch/replay.py)."""
        own = rec.get("tty")
        return own if own and jobfiles.exists(dispatch.STATE / f"{rec['id']}.tty") else dict(replay.GRID)

    def replayed(self, jid):
        """The bytes drawn for a job without a recording, None for one that has its own; b"" before it has begun."""
        rec = self.record(jid) if re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or "") else None
        if not rec or not self.screen_of(rec).get("replay"):
            return None
        drawn = replay.screen(jid, dispatch.STATE / f"{jid}.log") or b""
        return drawn + (replay.ending(rec.get("result"), drawn) if rec.get("status") in ENDED else b"")

    @staticmethod
    def followups(rec) -> list:
        """Supplements the user sent into this job: when, what, and whether (how) its agent got them."""
        return [{"n": f.get("n"), "at": epoch(f.get("at")), "text": f.get("text") or "",
                 "delivered": epoch(f.get("delivered")), "via": f.get("via")} for f in rec.get("followups") or []]

    def panel(self) -> list:
        """Live jobs (the ones under way, then the waiting ones in the order they go on), jobs that ended within PANEL_HOURS (newest first), then held tail steps (kind
 'pending', dispatch/pending.py) and the projects kept running all day (kind 'standing', dispatch/standing.py). The page lists the live ones that have begun (phase) and the held steps; the
 others let replies that name them link to their sheet."""
        dispatch.reconcile()
        cutoff = time.time() - PANEL_HOURS * 3600
        idx = dispatch.job_index()      # slim rows; only the shown records are loaded whole (avoids GIL starvation)
        ended = [r for r in idx if r.get("status") in ENDED and (epoch(r.get("finished")) or 0) >= cutoff]
        ended.sort(key=lambda r: r.get("finished") or "", reverse=True)
        live = dispatch.jobs_named([r["id"] for r in reversed(idx) if r.get("status") in dispatch.LIVE])
        ended = [r for r in dispatch.jobs_named([r["id"] for r in ended]) if r.get("status") in ENDED]
        for r in live:
            progress.kick(dict(r, seq=dispatch.job_seq(r)))      # a stale brief is remade in the background; the next tick shows it
        held = dispatch.pending.panel_rows(dispatch.STATE, {r["id"] for r in live})   # Held-step rows, one per source job (resumed: none)
        place = dispatch.governor.place(live)
        live.sort(key=lambda r: place.get(r["id"], -1))      # stable: the ones under way stay oldest first
        return [lean.slim(dict(self.summary(r), **phase(r, place))) for r in live + ended] + held + dispatch.standing.panel_rows(dispatch) + dispatch.scheduled.panel_rows(dispatch.STATE)   # Standing + scheduled rows

    @staticmethod
    def panel_key(rows) -> list:
        """What a panel change means: membership, status, timing, cost and the estimate's minute, not the ticking clock;
 a standing line's heartbeat counts every 30 s, so its age on the page never drifts from the server's."""
        return [(r["id"], r["status"], r["started"], r["ended"], r["cost"], r["seq"],
                 [(f["n"], f["delivered"]) for f in r.get("followups") or []], (r.get("brief") or {}).get("key"), (r.get("ask") or {}).get("at"), r.get("paused"), r.get("phase"), r.get("ahead"),
                 (r.get("eta") or {}).get("key"), int((r.get("beat") or 0) // 30)) for r in rows]   # Standing heartbeat: re-pushed every 30 s

    def detail(self, jid):
        """Everything the job sheet shows: summary, full task, latest progress or result, the trace steps, and the brief pane (progress.sheet)."""
        rec = self.record(jid) if re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or "") else None
        if not rec:
            return None
        if rec.get("status") in ENDED:
            h, t = self.final(jid)
            steps, omitted = (t or {}).get("steps") or [], 0
        else:
            v = self.track(jid) or {}
            steps, omitted = v.get("steps") or [], v.get("omitted", 0)
            rec = self.jobs[jid]["rec"] if jid in self.jobs else rec
        out = self.summary(rec)
        out.update(title=out["task"], task=rec.get("prompt") or "", progress=rec.get("progress") or "", result=rec.get("result") or "",
                   session=rec.get("session"), model=rec.get("model"), created=rec.get("created"),
                   finished=rec.get("finished"), steps=steps, omitted=omitted, brief=progress.sheet(rec))
        return out

    def tty_chunk(self, jid, off, tail=0):
        """(bytes from OFF, file size, OFF used, grid) of a terminal job's PTY output, exactly as written; None if it has
 none. TAIL > 0 instead starts at the line that begins within the last TAIL bytes (a page opening a long
 recording); grid is then the (cols, rows) in effect there (the last size mark before it, terminal.size_at)."""
        if not re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or ""):
            return None
        drawn = self.replayed(jid)
        if drawn is not None:
            off = drawn.find(b"\n", len(drawn) - tail) + 1 if tail and len(drawn) > tail else min(off, len(drawn))
            return drawn[off:off + TTY_MAX], len(drawn), off, None
        try:
            with jobfiles.open(dispatch.STATE / f"{jid}.tty") as f:
                size = f.seek(0, 2)
                if tail and size > tail:
                    f.seek(size - tail)
                    head = f.read(tail)
                    cut = head.find(b"\n")
                    off = size - tail + (cut + 1 if cut >= 0 else 0)
                f.seek(min(off, size))
                data = f.read(TTY_MAX)
        except OSError:
            return None
        grid = dispatch.terminal.size_at(dispatch.STATE / f"{jid}.tty", min(off, size)) if tail and off > 0 else None
        return data, size, min(off, size), grid

    @staticmethod
    def tty_latest(path, tail):
        """tty_digest's answer for about the last TAIL digest bytes (half of them at least), read from the recording's end
 alone, or None when that takes the whole recording: a first open never waits for tens of MB to be gone through."""
        term = dispatch.terminal
        try:
            with jobfiles.open(path) as f:
                size = f.seek(0, 2)
                for more in LATEST_RAW:
                    start = size - more * tail
                    if start <= 0:
                        return None
                    f.seek(start)
                    raw = f.read(size - start)
                    lead = raw.find(term.FRAME)
                    body, used = term.compact(raw[lead:]) if lead >= 0 else (b"", 0)
                    body += raw[lead + used:] if body else b""
                    if len(body) > tail // 2:
                        break
                else:
                    return None
        except OSError:
            return None
        at = body.find(b"\n", max(0, len(body) - tail)) + 1
        if not at:
            return None
        marks = list(term.MARK_RE.finditer(body, 0, at))
        grid = (int(marks[-1].group(2)), int(marks[-1].group(1))) if marks else term.size_at(path, start + lead)
        return body[at:], size, size, at, grid

    @staticmethod
    def small(jid, ext) -> bool:
        """Whether job JID's log / recording is short enough to be gone through for a page that only might open it."""
        try:
            return jobfiles.size(dispatch.STATE / f"{jid}.{ext}") <= SMALL_RAW
        except OSError:
            return False

    def tty_digest(self, jid, tail=0, cheap=False):
        """(recording without its spinner redraws, raw offset to go on from, whole file size, start of the bytes in the
 digest, grid) for a page opening a job; TAIL > 0 keeps only the last TAIL digest bytes, from a line start. The
 last redraw, maybe unfinished, comes as it is, so one answer fills the page. A running job's digest grows by what
 was added since the last open. CHEAP (a page filling its memory ahead, term.js warm): None unless the answer can be
 read off the recording's end, so no row on screen makes the server go through a whole recording."""
        if not re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or ""):
            return None
        if cheap and not self.small(jid, "log") and self.screen_of(self.record(jid) or {}).get("replay"):
            return None
        drawn = self.replayed(jid)
        if drawn is not None:
            at = drawn.find(b"\n", len(drawn) - tail) + 1 if tail and len(drawn) > tail else 0
            return drawn[at:], len(drawn), len(drawn), at, None
        path = dispatch.STATE / f"{jid}.tty"
        quick = self.tty_latest(path, tail) if tail and (cheap or jid not in DIGESTS) else None
        if quick:
            return quick
        if cheap and not self.small(jid, "tty"):
            return None
        with DIGEST_LOCK:
            had = jid in DIGESTS
            body, done = DIGESTS.pop(jid, (b"", 0))
            try:
                with jobfiles.open(path) as f:
                    size = f.seek(0, 2)
                    f.seek(done)
                    fresh = f.read()
            except OSError:
                return None
            more, used = dispatch.terminal.compact(fresh)
            body, done = body + more, done + used
            if had or not cheap:        # a page only looking ahead pushes nobody's recording out
                DIGESTS[jid] = (body, done)
            body, done = body + fresh[used:], size
            while len(DIGESTS) > DIGESTS_KEPT:
                del DIGESTS[next(iter(DIGESTS))]
        at, grid = 0, None
        if tail and len(body) > tail:
            at = body.find(b"\n", len(body) - tail) + 1 or len(body) - tail
            marks = list(dispatch.terminal.MARK_RE.finditer(body, 0, at))
            grid = (int(marks[-1].group(2)), int(marks[-1].group(1))) if marks else None
        return body[at:], done, size, at, grid

    def answer(self, jid, choice) -> bool:
        """the user's yes / no to the permission dialog job JID shows now; its worker presses the key (approval.py)."""
        rec = self.record(jid) if re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or "") else None
        ok = bool(rec) and approval.request(dispatch.STATE, rec, choice)
        if ok:
            log.info("job %s: permission %s from the page", jid, choice)
        return ok

    @staticmethod
    def ask_size(jid, cols, rows, phone=False) -> bool:
        """Ask a running terminal job's PTY for COLS x ROWS (a computer page's terminal box); its worker applies it,
 and the box is kept as the size new jobs start at (dispatch.terminal.start_size). A phone is refused: the PTY
 is shared and Claude Code never re-wraps printed output, so the page reflows on the phone instead (term.js)."""
        if phone or not re.fullmatch(r"J[0-9A-Za-z-]{1,40}", jid or ""):
            return False
        try:
            rec = json.loads((dispatch.STATE / f"{jid}.json").read_text())
            cols, rows = int(cols), int(rows)
        except (OSError, ValueError, TypeError):
            return False
        if not (rec.get("tty") or {}).get("resizable") or rec.get("status") not in ("running", "queued"):
            return False
        (dispatch.STATE / f"{jid}.winsize").write_text(json.dumps({"cols": cols, "rows": rows}))
        (dispatch.STATE / dispatch.terminal.LAST_SIZE).write_text(json.dumps({"cols": cols, "rows": rows}))
        return True

    def views_for(self, items, tail=None, near=()) -> dict:
        """Job views for GET /api/chat: every job the shown messages link to, plus the running ones. A job whose
 report message is among the items comes without steps (the report carries them). With TAIL (a phone, a catch-up)
 a job linked from ITEMS or NEAR has only its last TAIL steps and another running one none, marked `tail`: the
 page adds them to what it holds. Every running agent's 200 steps made each "anything new?" 900 KB (12/15)."""
        if tail is not None:
            seen = [s for m in [*items, *near] for s in (m.get("trace") or {}).get("steps") or []]
            shown = {jid for s in seen for jid in s.get("jobs") or []}
            return {jid: self.brief(v, tail if jid in shown else 0) for jid, v in self.views_for(items).items()}
        reported = {m["job"]["id"] for m in items if isinstance(m.get("job"), dict)}
        linked = [jid for m in items for s in ((m.get("trace") or {}).get("steps") or []) for jid in s.get("jobs") or []]
        out = {}
        with self.lock:
            for jid, j in self.jobs.items():
                if not j["ended"] or jid in reported or jid in linked:
                    out[jid] = self.view(jid, steps=jid not in reported)
        for jid in dict.fromkeys(linked):
            if jid in out:
                continue
            rec = self.record(jid)
            if not rec:
                continue
            if rec.get("status") not in ENDED:
                out[jid] = self.track(jid)
            elif jid in reported:
                rec["seq"] = dispatch.job_seq(rec)
                out[jid] = self.header(rec)
            else:
                h, t = self.final(jid)
                if h:
                    out[jid] = dict(h, steps=t["steps"], omitted=0)
        return out
