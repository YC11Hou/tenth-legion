# SPDX-License-Identifier: MIT
"""Process-level duties outside the chat: dispatch result relay, macOS privacy grants, restart notice, code reload."""

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import ai        # which AI each role runs on (ai/README.md)
import submodel  # no subagent on a small model
import strays  # programs left running by ended jobs and dead test runs
import dispatch  # project dispatch: finished jobs are reported back to the chat they came from
import blocked  # dispatch/blocked.py: a channel only the user can unblock, told once, kept as a reminder
import remindcheck  # dispatch/remindcheck.py: reminders AI Legion built, deleted once the matter no longer needs them
from overseer import looks  # pictures of visual work, opened and judged at its checkpoints
from overseer import promises  # what he was told he would get and when: handed over as it lands, lateness said in time
from overseer import keeper as overseer  # what he handed over, kept until it is really done
import draftcheck  # dispatch/draftcheck.py: drafts AI Legion wrote (Outlook) and their Gmail copies, deleted once stale

from . import home as jvhome
from . import backlog
from . import backlog_audit
from . import deploy, examtime
from . import i18n, localtz, memsync, timeline_conf, tokens
from . import outlet, quiet  #: whatever AI Legion sends by itself goes out through outlet.gate / report
from .claude import ClaudeRunner, claude_env
from .config import TENTHLEGION, RESTART_FILE, STATE_DIR, WORKSPACE, log, read_json, write_json
from .heartbeat import HEARTBEAT_LOCK, broadcast
from .rich import compose, deliver


def report_media(text):
    """A dispatch report that attaches files (the report a job wrote, dispatch/deliver.py) as a core.rich Reply whose
 media each channel sends as real files; None when it attaches nothing."""
    if "![" not in text:
        return None
    try:
        reply = compose(text, WORKSPACE)
    except Exception:
        log.exception("dispatch report media failed, sending it as text")
        return None
    return reply if reply.media else None


def dispatch_watcher(channels, stop_after=None):
    """Post every finished dispatch job to the chat it came from (its --origin), else to every chat channel. A job
 whose process was lost or that timed out is first continued in its own session (dispatch.recover_lost), and only
 that one-line notice is posted; any other abnormal end is reported with its reason first (liveness.end_line).
 Steps a job left undone are kept with its report and brought back once unblocked (pending_tick, dispatch/pending.py);
 every few minutes all stuck work is patrolled and pushed on (patrol_tick, dispatch/patrol.py); agents are paused
 while this Mac is tight and resumed once it has room (governor_tick, dispatch/governor.py); projects marked standing
 are kept running all day on their own faster thread (standing_keeper, dispatch/standing.py). A job whose resumes
 ran out is handed to the patrol at once (patrol.kick), never left standing still. Every ended job's result is read
 for a channel only the user can unblock (BLOCKED / UNBLOCKED lines, blocked.scan_job), told and reminded by
 blocked_tick. In his test or interview held steps and the patrol wait (their judge calls too); ENDED keeps the jobs until then."""
    by_name = {c.name: c for c in channels}
    ended = []
    while True:
        still = bool(examtime.silence())
        try:
            account_tick(channels, by_name)
            for job in dispatch.unreported():
                if hold_net_job(job, channels, by_name):
                    continue
                if stop_after is None and dispatch.told.late(job, dispatch.update_job, dispatch.supervise.judge_bin(dispatch.claude_bin())):
                    continue                    # its conclusion is being written: told on a later round, the others go on
                try:
                    nxt = dispatch.recover_lost(job)
                except Exception:
                    log.exception("dispatch auto-resume of %s failed, reporting it instead", job["id"])
                    nxt = None
                text = dispatch.liveness.notice_text(job, nxt) if nxt else dispatch.report(job)
                text = outlet.gate(text, "dispatch") if nxt else outlet.report(job, text)
                try:
                    blocked.scan_job(dispatch.STATE, job)
                except Exception:
                    log.exception("blocked-channel scan of %s failed", job["id"])
                if not nxt:
                    if dispatch.liveness.exhausted(job):
                        dispatch.patrol.kick(dispatch.STATE)    # resumes used up: AI Legion's patrol takes it up now
                    remindcheck.poke()     # a job ended: the reminder keeper reads it at once
                    overseer.poke()
                    text = ((text or "") + techview_ingest(job)).strip() or None
                    try:
                        first, rest = dispatch.pending.lead(dispatch.pending_capture(job))
                        first, rest = ([g for g in (outlet.gate(l, "pending") for l in part) if g] for part in (first, rest))
                        text = "\n".join(first + ([text] if text else []) + rest) if first or rest or text else None
                        ended.append(job)
                    except Exception:
                        log.exception("pending capture of %s failed", job["id"])
                origin = job.get("origin") or {}
                ch = by_name.get(origin.get("channel"))
                if not text:                                # nothing for him in it: the record and panel keep it all
                    dispatch.update_job(job["id"], notified=True)
                    continue
                try:
                    text = promises.unsent(text)            # a piece already sent the moment it landed is not sent again
                    reply = report_media(text)
                    if ch:
                        cid = origin.get("chat_id") or ch.chat_id
                        ch.send_report(cid, text, job, reply=reply) if reply else ch.send_report(cid, text, job)
                    elif reply:
                        for c in channels:
                            if c.name != "web":
                                c.send_rich(c.chat_id, reply)
                    else:
                        broadcast([c for c in channels if c.name != "web"], text)
                    dispatch.update_job(job["id"], notified=True)
                except Exception:
                    log.exception("dispatch report for %s failed, will retry", job["id"])
            if not still:
                pending_tick(channels, by_name, ended)
                ended = []
        except Exception:
            log.exception("dispatch watcher tick failed")
        try:
            longrun_tick(channels, by_name)
        except Exception:
            log.exception("long-running task watch failed")
        try:
            still or stop_after is not None or handback_tick()      # a test's single round starts no job
        except Exception:
            log.exception("hand-over of failed background tasks failed")
        try:
            blocked_tick(channels, by_name)
        except Exception:
            log.exception("blocked-channel watch failed")
        try:
            still or patrol_tick(channels, by_name)
        except Exception:
            log.exception("dispatch patrol failed")
        try:
            with dispatch.one_read():
                governor_tick(channels, by_name)
        except Exception:
            log.exception("dispatch governor failed")
        try:
            if stop_after is None and strays.due():          # a test's single round ends nothing on this Mac
                threading.Thread(target=end_strays, daemon=True).start()
        except Exception:
            log.exception("strays round failed")
        if stop_after is not None:
            return
        between_rounds(channels, by_name)


def between_rounds(channels, by_name, secs=dispatch.governor.TICK_SEC, sleep=None):
    """The watcher's pause; while a start of his has just been held the governor alone looks again every SOON_SEC of it
 (M0195). What cannot be read never ends the watcher: it pauses the usual time."""
    left = secs
    while left > 0:
        try:
            step = min(left, dispatch.governor.SOON_SEC) if dispatch.governor.hurried(dispatch) else left
        except Exception:
            log.exception("the governor's pace could not be read")
            step = left
        (sleep or time.sleep)(step)
        left -= step
        if left > 0:
            try:
                with dispatch.one_read():
                    governor_tick(channels, by_name)
            except Exception:
                log.exception("dispatch governor failed")


def end_strays():
    try:
        strays.sweep(dispatch, log=log.info)
    except Exception:
        log.exception("strays sweep failed")


def _tell(channels, by_name, origin, text, source="ops"):
    text = outlet.gate(text, source)
    if not text:
        return
    ch = by_name.get((origin or {}).get("channel"))
    if ch:
        ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
    else:
        broadcast([c for c in channels if c.name != "web"], text)


def gated_broadcast(channels, text, source):
    """broadcast behind the one exit."""
    text = outlet.gate(text, source)
    if text:
        broadcast(channels, text)


def hold_net_job(job, channels, by_name) -> bool:
    """A job that stopped on a network error is not reported as "waiting for your decision": it goes to the network backlog
 (core.backlog `dispatch`), one line says so, and resume_net_job continues it once the API answers. True when held."""
    try:
        if not backlog_audit.net_stopped(job) or dispatch.continued_to(job):
            return False
        it = backlog.add_item(**backlog_audit.job_item(job, "dispatch-watcher"))
        backlog.mark_down(backlog_audit.last_output(job), via="dispatch")
        dispatch.update_job(job["id"], notified=True, net_held=it.get("id"))
    except Exception:
        log.exception("net backlog hold of %s failed, reporting it instead", job["id"])
        return False
    try:
        _tell(channels, by_name, job.get("origin"),
              i18n.t("server.net.job_held", project=job['project'], seq=job.get('seq') or '?'))
    except Exception:
        log.exception("net hold notice for %s failed", job["id"])
    return True


NET_RESUME = (i18n.t("prompts.ops.net_resume"))


def resume_net_job(channels, by_name):
    """core.backlog handler for `dispatch` items: continue the stopped job in its own session (dispatch.follow), once."""
    def handle(item):
        try:
            job = dispatch.read_job(item["job"])
        except dispatch.DispatchError:      # no such job (gone, or another state dir's): nothing to continue, settled
            log.warning("net backlog: dispatch %s has no job record, settled without retrying", item.get("job"))
            return "done", "no such job, settled"
        later = dispatch.continued_to(job)
        if later:
            return "done", i18n.t("server.net.taken_over", job=later)
        if job["status"] in dispatch.LIVE:
            return "done", i18n.t("server.net.still_running")
        r = dispatch.follow(job["id"], NET_RESUME)
        nxt = r.get("continued") or r.get("job") or {}
        try:
            _tell(channels, by_name, job.get("origin"),
                  i18n.t("server.net.job_resumed", project=job['project'], seq=job.get('seq') or '?', job=nxt.get('id')))
        except Exception:
            log.exception("net resume notice for %s failed", job["id"])
        return "done", i18n.t("server.net.continued_as", job=nxt.get('id'))
    return handle


def resend(by_name):
    """core.backlog handler for `send` items: the very message, marked as a late send, on the unguarded method (a
 network error raises back to the keeper, which keeps it waiting)."""
    def handle(item):
        ch = by_name.get(item.get("channel"))
        if not ch:
            return "done", i18n.t("server.net.channel_gone")
        raw = getattr(ch, "_raw", None) or {m: getattr(ch, m) for m in backlog.GUARDED}
        at = datetime.fromtimestamp(item["at"], localtz.zone()).strftime("%H:%M")
        head = i18n.t("server.net.late_head", at=at)
        reply = compose(head + item["rich_source"], WORKSPACE) if item.get("rich_source") else None
        if reply is not None and reply.media:
            raw["send_rich"](item["chat_id"], reply)
        else:
            raw["send"](item["chat_id"], head + (item.get("text") or ""))
        return "done", i18n.t("server.net.resent")
    return handle


def start_net_backlog(cfg, channels, workers, heartbeat):
    """Wire the network backlog: the real ping on the CLI's own path, one handler per kind, and
 the keeper thread that settles items once the API answers and audits the raw records."""
    by_name = {c.name: c for c in channels}
    backlog.PING = lambda: backlog.cli_ping(ai.bin("chat", cfg["claude_bin"]), claude_env())
    backlog.register("send", resend(by_name))
    backlog.register("dispatch", resume_net_job(channels, by_name))
    backlog.register("scheduled", heartbeat.catch_up)

    def busy():
        return any(w.busy() or any(b.busy() for b in w.brains()) for w in workers)
    keeper = backlog.Keeper(notify=lambda text: gated_broadcast([c for c in channels if c.name != "web"], text, "backlog"),
                            busy=busy, audit=backlog_audit.audit)
    keeper.start()
    return keeper


def techview_ingest(job) -> str:
    """A finished job's research output in techview blocks lands in the technical cognition cards (skills/techview)."""
    try:
        here = str(Path(__file__).resolve().parents[2] / "skills" / "techview")
        if here not in sys.path:
            sys.path.insert(0, here)
        import techview_service
        note = techview_service.ingest_note(str(job.get("result") or ""), job.get("id", ""),
                                             job.get("cwd") or "")
        return "\n\n" + note if note else ""
    except Exception:
        log.exception("techview ingest of %s failed", job.get("id"))
        return ""


def pending_tick(channels, by_name, ended):
    """Pending tail steps (dispatch/pending.py): what the jobs that just ended unblocked or did, and every ready step
 brought back into its own session; one line each to the chat the step's job came from."""
    try:
        with dispatch.pending.one_look():
            lines = dispatch.pending_tick(ended)
    except Exception:
        log.exception("pending tick failed")
        return
    for origin, text in lines:
        text = outlet.gate(text, "pending")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:      # rich: an entry screenshot (pending rule 12) is shown as an image
                deliver(ch, (origin or {}).get("chat_id") or ch.chat_id, text, WORKSPACE)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("pending notice failed: %s", text)


def patrol_tick(channels, by_name):
    """Every DISPATCH_PATROL_MIN minutes (dispatch/patrol.py): stuck jobs pushed on, one digest of what needs the user."""
    if not dispatch.patrol.due(dispatch.STATE):
        return
    for origin, text in dispatch.patrol.tick(dispatch):
        text = outlet.gate(text, "patrol")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:
                ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("patrol notice failed: %s", text)


def account_tick(channels, by_name):
    """Jobs stopped because he signed in to another Claude account (dispatch/accountswitch.py): resumed, or one question."""
    try:
        for origin, text in dispatch.account_tick():
            _tell(channels, by_name, origin, text)
    except Exception:
        log.exception("account switch tick failed")


def governor_tick(channels, by_name):
    """Resource governor (dispatch/governor.py): agents paused / held while this Mac is tight, resumed once it has room;
 one line per action to the chat the job came from."""
    for origin, text in dispatch.governor.tick(dispatch):
        text = outlet.gate(text, "governor")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:
                ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("governor notice failed: %s", text)


STANDING_EVERY_S = float(os.environ.get("STANDING_EVERY_S") or 5)


def standing_keeper(channels, stop_after=None):
    """Standing lines on their own thread (a patrol judge call in the dispatch watcher can take a minute): every few
 seconds, so a line whose round ended is running again within seconds (dispatch/standing.py); timed dispatches
 whose time has come go out on the same beat (scheduled_tick, dispatch/scheduled.py), and queued project renames
whose folder is free now are carried out (rename_tick); what he was promised by a time is watched here too
(overseer/promises.py: the beat only looks, whatever takes longer runs beside it)."""
    by_name = {c.name: c for c in channels}
    while True:
        # nothing of its own in his test or interview, what waited is taken up after it; only a promised time is still watched
        examtime.stand_by(stop_after, each=lambda exam: promise_tick(channels, by_name, exam))
        try:
            standing_tick(channels, by_name)
        except Exception:
            log.exception("standing dispatch failed")
        try:
            scheduled_tick(channels, by_name)
        except Exception:
            log.exception("scheduled dispatch failed")
        try:
            rename_tick(channels)
        except Exception:
            log.exception("queued project rename failed")
        promise_tick(channels, by_name)
        if stop_after is not None:
            return
        time.sleep(STANDING_EVERY_S)


def promise_tick(channels, by_name, exam=None):
    try:
        promises.tick(dispatch, lambda chan, text: hand_over(channels, by_name, chan, text), lambda chan: turn_on(by_name, chan), exam=exam)
    except Exception:
        log.exception("promises failed")


def hand_over(channels, by_name, chan, text):
    """A line of overseer/promises.py into the conversation the promise was made in, its files as media that open there;
 raises when it did not go out, so it is sent again. The main session is told, for his next question."""
    said = quiet.tidy(text)                                         # a later time without job ids; the note keeps them
    ch, said = by_name.get(chan["channel"]), said and outlet.check(said, "promises", asked=True)
    if not said:                                                    # a later time already gone or told: kept
        return
    if ch:
        deliver(ch, chan["chat_id"] or ch.chat_id, said, WORKSPACE)
    else:
        for c in [c for c in channels if c.name != "web"]:
            deliver(c, c.chat_id, said, WORKSPACE)
    memsync.add_note(i18n.t("prompts.promise.note", text=text))


    release_lines(channels, by_name, later)


def release_lines(channels, by_name, later, now=None):
    """The release gate's lines, each said once in the conversation he ordered in. A changed post a job is at work on
 waits for that job's report, and is dropped when the report told him; a job that said nothing of it leaves it here."""
    now, rows = now or time.time(), read_json(later, [])
    for row in list(rows):
        mark = (re.search(r"BV[0-9A-Za-z]{10}", row["text"]) or re.search(r"https?://\S+", row["text"])) if row["edit"] else None
        who = dispatch.told.on_post(mark.group(0), row["at"] - 600, dispatch.job_index(), dispatch.read_job) if mark else ""
        if who == "live" and now - row["at"] < 6 * 3600:
            continue
        if who != "said":
            for ch in [by_name["web"]] if "web" in by_name else channels:
                deliver(ch, ("web" if row["conv"] in ("", "home") else row["conv"]) if ch.name == "web" else ch.chat_id, row["text"], WORKSPACE)
        rows.remove(row)
        write_json(later, rows)


def turn_on(by_name, chan) -> bool:
    """AI Legion is answering in that conversation right now, and may be attaching the same piece itself."""
    ch = by_name.get(chan["channel"])
    room = ch.room(chan["chat_id"]) if hasattr(ch, "room") else None
    return bool(room and room.turn is not None)


def standing_tick(channels, by_name):
    """Standing dispatch (dispatch/standing.py): the heartbeat of projects kept running all day; a new round whenever
 one has no live job. Only problems (start failed, many rounds) get a chat line; the web panel shows the rest."""
    for origin, text in dispatch.standing.tick(dispatch):
        text = outlet.gate(text, "standing")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:
                ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("standing notice failed: %s", text)


def rename_tick(channels):
    """Queued project renames (dispatch.py rename, registry.rename): carried out once nothing runs in the project's
 folder; the report (folder, table, MAP.md, documents rewritten) goes to the chat channels."""
    for text in dispatch.renames_tick():
        try:
            gated_broadcast([c for c in channels if c.name != "web"], text, "rename")
        except Exception:
            log.exception("rename notice failed: %s", text)


def scheduled_tick(channels, by_name):
    """Timed dispatches (dispatch/scheduled.py, `run --at`): every entry whose time has come, also one missed while the
 service was down, is dispatched once; one line to the chat it was registered from."""
    for origin, text in dispatch.scheduled.tick(dispatch):
        text = outlet.gate(text, "scheduled")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:
                ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("scheduled dispatch notice failed: %s", text)


def longrun_tick(channels, by_name):
    """One line per milestone of a background task an agent left running (dispatch/longrun.py), to its job's chat; a
 failure goes on the hand-over's list instead (dispatch/handback.py), which gives it to a job and says which."""
    for rec, text in dispatch.longrun.tick(dispatch.STATE):
        if rec.get("fault") and dispatch.handback.take(dispatch.STATE, rec, text):
            continue
        text = outlet.gate(text, "longrun")
        if not text:
            continue
        origin = rec.get("origin") or {}
        ch = by_name.get(origin.get("channel"))
        try:
            if ch:
                ch.send(origin.get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "web"], text)
        except Exception:
            log.exception("long-running task notice for %s failed: %s", rec["id"], text)


_handing = threading.Lock()


def handback_tick():
    """Failed background tasks handed to a job, on a thread of its own: a dispatch takes seconds and holds up nothing."""
    if not dispatch.handback.due(dispatch.STATE) or not _handing.acquire(blocking=False):
        return None

    def work():
        try:
            dispatch.handback.run(dispatch, quiet.keep)
        except Exception:
            log.exception("hand-over of failed background tasks failed")
        finally:
            _handing.release()
    th = threading.Thread(target=work, daemon=True, name="handback")
    th.start()
    return th


def blocked_tick(channels, by_name, now=None, remind=None, unremind=None):
    """A channel only the user can unblock (dispatch/blocked.py): told at once to the chat the block came from (every chat
 but voice when it came from hb_doctor), a "Zhongyao Shixiang" (Important Items) reminder at once, deleted once it works."""
    for origin, text in blocked.tick(dispatch.STATE, now=now, remind=remind, unremind=unremind):
        text = outlet.gate(text, "blocked")
        if not text:
            continue
        ch = by_name.get((origin or {}).get("channel"))
        try:
            if ch:
                ch.send((origin or {}).get("chat_id") or ch.chat_id, text)
            else:
                broadcast([c for c in channels if c.name != "voice"], text)
        except Exception:
            log.exception("blocked-channel notice failed: %s", text)


def reminder_keeper(channels, stop_after=None, **kw):
    """Reminder check on its own thread (dispatch/remindcheck.py; a judge call can take a minute): every
 remindcheck.EVERY_S seconds, at once when poked (a job ended, a blocked record or a matter item closed), the
 reminders AI Legion built are read against what changed; the draft check (dispatch/draftcheck.py) rides along at its
 own pace. One chat line per deletion, to every chat but voice."""
    while True:
        examtime.stand_by(stop_after)
        poked = remindcheck.POKE.is_set()
        remindcheck.POKE.clear()
        try:
            for text in filter(None, (outlet.gate(t, "reminders") for t in remindcheck.tick(**kw) + (draftcheck.tick(poked=poked) if not kw else []))):
                try:
                    broadcast([c for c in channels if c.name != "voice"], text)
                except Exception:
                    log.exception("reminder check notice failed: %s", text)
        except Exception:
            log.exception("reminder check failed")
        if stop_after is not None:
            return
        remindcheck.POKE.wait(remindcheck.EVERY_S)


def overseer_keeper(channels, stop_after=None):
    """The overseer's rounds on their own thread (overseer/keeper.py): at once when poked (his message, an ended job), a
 minute later while new messages settle, else every keeper.EVERY_S; its few lines go to the chat the matter came from."""
    by_name = {c.name: c for c in channels}
    while True:
        examtime.stand_by(stop_after)
        poked = overseer.POKE.is_set()
        overseer.POKE.clear()
        try:
            with dispatch.pending.one_look():
                lines = overseer.tick(dispatch)
            for origin, text in lines:
                try:
                    _tell(channels, by_name, origin, text, "overseer")
                except Exception:
                    log.exception("overseer notice failed: %s", text)
        except Exception:
            log.exception("overseer round failed")
        if stop_after is not None:
            return
        overseer.POKE.wait(min(overseer.EVERY_S, overseer.intake.QUIET_S + 10) if poked else overseer.EVERY_S)


def mainlines_keeper(prompts, stop_after=None, every=60):
    """Where his main lines stand (skills/mainlines) kept current while nobody asks: once a minute a look that costs some
 stats, a line read again only when its ledger changed; each change is recorded with "timer" as what set it off."""
    while True:
        prompts.mainlines("timer")
        if stop_after is not None:
            return
        time.sleep(every)


def token_keeper(channels, stop_after=None, tick=None):
    """Token use (core/tokens.py): every SCAN_S a niced child counts what is new, reads the weekly pace and checks the
 token-saving parts against how often jobs are sent back; what it prints is told in chat, a line each."""
    tick = tick or (lambda: subprocess.run(["/usr/bin/nice", "-n", "15", sys.executable, tokens.__file__, "tick"],
                                           capture_output=True, text=True, timeout=900).stdout)
    from . import batchguard
    while True:
        while stop_after is None and not batchguard.may_start("tokens", 3600)[0]:
            time.sleep(30)
        try:
            for text in filter(None, (outlet.gate(x.strip(), "tokens") for x in (tick() or "").splitlines() if x.strip())):
                broadcast([c for c in channels if c.name != "voice"], text)
        except Exception:
            log.exception("token round failed")
        if stop_after is not None:
            return
        time.sleep(tokens.SCAN_S)


def release_keeper(channels, note=None, stop_after=None, run=None, every=1200):
    """Major releases in the directions he follows (skills/techview/releases.py), in a niced child: a round reads public
 headlines once an hour and calls a model only when there is something new. A line it prints is one push; it is printed
 again each round until told, so one that failed to leave is not lost."""
    script = Path(__file__).resolve().parents[2] / "skills" / "techview" / "releases.py"
    run = run or (lambda *args: subprocess.run(["/usr/bin/nice", "-n", "15", sys.executable, str(script), *args],
                                               capture_output=True, text=True, timeout=3600, check=True).stdout)
    from . import batchguard
    while script.exists():              # not in the public version
        while stop_after is None and not batchguard.may_start("releases", 3600)[0]:
            time.sleep(30)
        try:
            for row in map(json.loads, (run("tick") or "").splitlines()):
                text = outlet.gate(outlet.result(row["text"]), "releases")
                if text:
                    broadcast([c for c in channels if c.name != "voice"], text)
                    if note:
                        note(row["note"])
                run("told", *row["keys"])
        except Exception:
            log.exception("release round failed")
        if stop_after is not None:
            return
        time.sleep(every)


def looks_keeper(channels, stop_after=None):
    """Checkpoints of visual work (overseer/looks.py) on their own thread: one stat every looks.STAT_S; a round when the
 store changed or a due time may have passed. A look takes a minute or two and never holds up anything else."""
    by_name = {c.name: c for c in channels}
    seen, last = None, 0.0
    while True:
        examtime.stand_by(stop_after)
        try:
            mark = dispatch.checkpoint.mark()
            if mark != seen or time.monotonic() - last >= looks.EVERY_S:
                seen, last = mark, time.monotonic()
                for origin, text in looks.tick(dispatch):
                    try:
                        _tell(channels, by_name, origin or overseer.WEB, text)
                    except Exception:
                        log.exception("looks notice failed: %s", text)
        except Exception:
            log.exception("looks round failed")
        if stop_after is not None:
            return
        time.sleep(looks.STAT_S)


def veil_keeper(every=60, stop_after=None):
    """Veil sweep: every EVERY seconds, records under the state folder changed since the last pass
 have their plain phrases replaced by codes in place (same length; writers undisturbed). The mark of the last pass
 survives restarts (veil/sweep.json) and the child keeps it as it goes, so a redeploy or a pass cut at its timeout
 resumes where it stopped instead of rescanning everything."""
    import subprocess
    from . import batchguard, veil
    while True:
        try:
            if veil.enabled() and batchguard.may_start("veil", 600)[0]:
                mark = veil.home() / "sweep.json"
                since = read_json(mark, {}).get("since", 0.0)
                done = veil.sweep_out(since=since - 5 if since else 0.0, mark=mark)   # background child, paced
                if done:
                    log.info("veil sweep: %d files, %d patches", len(done), sum(done.values()))
        except subprocess.TimeoutExpired:
            log.warning("veil sweep cut at its timeout; the next pass resumes from %s", read_json(mark, {}).get("since"))
        except Exception:
            log.exception("veil sweep failed")
        if stop_after is not None:
            return
        time.sleep(every)


# ---------------------------------------------------------------- permissions

# Each script must read real data: asking an app only for its `name` is answered without any TCC check.
GRANT_APPLESCRIPT = [
    ("Mail", 'tell application "Mail" to get name of every account'),
    ("Notes", 'tell application "Notes" to get name of folders'),
    ("Reminders", 'tell application "Reminders" to get name of lists'),
    ("Messages", 'tell application "Messages" to get count of chats'),
    ("Calendar", 'tell application "Calendar" to get name of calendars'),
    ("System Events", 'tell application "System Events" to get name of first process'),
]


def grant_scripts():
    """The apps to ask for; Notes only where the Timeline is kept in it."""
    return [x for x in GRANT_APPLESCRIPT if x[0] != "Notes" or timeline_conf.in_notes()]


GRANT_SWIFT = """
import EventKit
import Foundation
let store = EKEventStore()
let sem = DispatchSemaphore(value: 0)
var results: [String] = []
store.requestFullAccessToReminders { ok, _ in results.append("Reminders(EventKit)=" + (ok ? "ok" : "denied")); sem.signal() }
sem.wait()
store.requestFullAccessToEvents { ok, _ in results.append("Calendar(EventKit)=" + (ok ? "ok" : "denied")); sem.signal() }
sem.wait()
print(results.joined(separator: "\\n"))
"""


def grant_via_claude(cfg):
    """The AI the chat runs on (Claude Code, or Codex through ai/shim.py) is the TCC responsible process for everything
 it spawns, so the same prompts must also be triggered once from inside a run of that AI (M0157)."""
    cmds = [f"osascript -e '{s}'" for _, s in grant_scripts() if "\n" not in s]
    cmds += ["osascript -e 'tell application \"Calendar\" to get name of calendars'",
             "ls ~/Desktop | head -1", "head -c 16 ~/Library/Messages/chat.db | wc -c",
             "find ~/Library/Mail -maxdepth 3 -name 'Envelope Index' | head -1 | xargs -I{} head -c 16 {} | wc -c",
             "swift " + str(Path(cfg["workspace"]) / "skills/reminders-date/audit_reminders.swift") + i18n.t("server.ops.reminders_list_arg")]
    prompt = ("Permission probe. Run each of the following shell commands with the Bash tool, one call per "
              "command, never skip one even if an earlier one fails, then reply with one line per command in "
              "the form '<n>: ok' or '<n>: FAIL <error>' and nothing else.\n" +
              "\n".join(f"{i + 1}. {c}" for i, c in enumerate(cmds)))
    cmd = [ai.bin("chat", cfg["claude_bin"]), "-p", prompt, "--effort", "medium", "--model", "haiku", "--output-format", "json",
           "--permission-mode", "bypassPermissions", "--allowedTools", "Bash", "--max-turns", str(len(cmds) + 4),
           "--strict-mcp-config", "--no-session-persistence", *submodel.flags(sys.executable)]
    env = {**os.environ, **submodel.env()}
    env.pop("CLAUDECODE", None)
    try:
        r = subprocess.run(cmd, cwd=cfg["workspace"], env=env, capture_output=True, text=True, timeout=600)
        data = ClaudeRunner._parse(r.stdout, r.stderr, r.returncode, None)
        return (data["text"] or "no output").strip().splitlines()
    except subprocess.TimeoutExpired:
        return ["claude probe: timeout (prompt not answered)"]


def grant_permissions(cfg, channels):
    """Trigger every macOS privacy prompt AI Legion needs, so they can be approved in one sitting.

 Must run under launchd (tenthlegionctl grant) so the responsible process is the same python
 binary the service uses; run from a terminal the grants would go to the terminal app.
 """
    lines = []
    # AppleScript `launch` cannot start Calendar itself (-600 when not running); `open` can.
    subprocess.run(["open", "-g", "-a", "Calendar"], capture_output=True)
    time.sleep(4)
    for label, script in grant_scripts():
        try:
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180)
            lines.append(f"{label}: {'ok' if r.returncode == 0 else 'DENIED ' + r.stderr.strip()[:120]}")
        except subprocess.TimeoutExpired:
            lines.append(f"{label}: timeout (prompt not answered)")
    with tempfile.NamedTemporaryFile("w", suffix=".swift", delete=False) as f:
        f.write(GRANT_SWIFT)
        swift_path = f.name
    try:
        r = subprocess.run(["swift", swift_path], capture_output=True, text=True, timeout=240)
        lines.extend((r.stdout or r.stderr).strip().splitlines() or ["EventKit: no output"])
    except subprocess.TimeoutExpired:
        lines.append("EventKit: timeout (prompt not answered)")
    finally:
        os.unlink(swift_path)
    for folder in ("Desktop", "Documents", "Downloads"):
        try:
            os.listdir(Path.home() / folder)
            lines.append(f"{folder} folder: ok")
        except OSError as e:
            lines.append(f"{folder} folder: DENIED {e}")
    for label, p in (("Messages chat.db", Path.home() / "Library/Messages/chat.db"),
                     ("Mail Envelope Index", next((Path.home() / "Library/Mail").glob("V*/MailData/Envelope Index"), None))):
        try:
            if p is None:
                raise FileNotFoundError("not found")
            with open(p, "rb") as fh:
                fh.read(16)
            lines.append(f"{label}: ok")
        except OSError as e:
            lines.append(f"{label}: DENIED (needs Full Disk Access) {e.__class__.__name__}")
    lines.append("--- via " + ai.bin("chat", cfg["claude_bin"]) + " ---")
    lines.extend(grant_via_claude(cfg))
    report = i18n.t("server.ops.grant_report") + "\n".join(lines)
    log.info(report)
    write_json(STATE_DIR / "grant_last.json", {"finished": datetime.now(ZoneInfo(cfg["timezone"])).isoformat(), "lines": lines})
    broadcast(channels, report)


def announce_restart(channels, sessions):
    """After a chat-triggered /restart, confirm in the chat it came from that the bot is back."""
    notice = read_json(RESTART_FILE, None)
    if not notice:
        return
    RESTART_FILE.unlink(missing_ok=True)
    resumed = any(s.get("id") == notice.get("session") for s in sessions.data.values())
    text = (i18n.t("server.ops.restarted", secs=f"{time.time() - notice.get('requested', time.time()):.0f}")
            + (i18n.t("server.ops.session_resumed", session=notice['session'][:8]) if resumed
               else i18n.t("server.ops.session_new"))
            + (i18n.t("server.ops.restart_note", note=notice['note']) if notice.get("note") else ""))
    for ch in channels:
        if ch.name == notice.get("channel"):
            try:
                ch.send(notice["chat_id"], text)
            except Exception:
                log.exception("restart notice send failed")


IMPORT_CHECK = deploy.IMPORT_CHECK
SETUP_QUIET_S = 60       # an answer of first-run setup this recent: he is in the middle of it


def stale_sources(since):
    """Workspace.py files this process has imported that changed on disk after SINCE: (path, mtime) list."""
    out = []
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None) or ""
        if f.endswith(".py") and f.startswith(str(WORKSPACE)) and "/vendor/" not in f:
            try:
                mt = os.stat(f).st_mtime
            except OSError:
                continue
            if mt > since:
                out.append((f, mt))
    return out


def stale_language():
    """{config path: mtime} once the interface language is another than the one this process was loaded in: words made
 at import (recognizers, prompts, channel menus) follow by a restart. First-run setup is left alone while in use."""
    if i18n.lang() == i18n.LOADED:
        return {}
    cfg = read_json(i18n.CONFIG, {})
    at = i18n.CONFIG.stat().st_mtime
    asking = (cfg.get("onboarding") or {}).get("done") is False and time.time() - at < SETUP_QUIET_S
    return {} if asking else {str(i18n.CONFIG): at}


def code_reloader(workers, channels, every=5, started=None):
    """Self-deploy (core/deploy.py): every few seconds stamp the service record, and restart (launchd KeepAlive
 relaunches, the chat session resumes) once deploy.Service.take says so: loaded code changed and committed, the interface
 language switched (stale_language), or a
 redeploy request from an agent (only its own files must be committed), or committed code that waited too long on
 files another agent left uncommitted. It waits until the chat, the web page and the heartbeat are idle (a request
 past its idle_by only for the heartbeat), and switches only in a gap between spoken sentences (take and the
 last check before exit; at most deploy.VOICE_DEFER_S of waiting). New code that does not even import is left undeployed."""
    started = started or time.time()
    svc, refused = deploy.Service(started), None
    # committed listener code a refused hand-over left behind goes live later (real service only, never under tests)
    catchup = deploy.ListenerCatchup() if deploy.STATE == jvhome.own_state() else None
    idle = lambda: all(w.idle() for w in workers) and not any(c.has_pending() for c in channels)
    while True:
        time.sleep(every)
        try:
            catchup and catchup.tick()
        except Exception:
            log.exception("listener catch-up check failed")
        try:
            stale = {os.path.relpath(f, WORKSPACE): mt for f, mt in stale_sources(started) + list(stale_language().items())}
            svc.beat(idle(), stale)
            req = svc.request()
            if not stale and not req:
                continue
            paths = sorted(set(stale) | set((req or {}).get("files") or []))
            # --no-optional-locks: a status every few seconds must never hold the index lock another agent commits on
            dirty = {l[3:] for l in subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "--"] + paths,
                                                   cwd=str(WORKSPACE), capture_output=True, text=True,
                                                   timeout=30).stdout.splitlines()}
            go, why, req, force_busy = svc.take(stale, dirty)
            sig = (max(stale.values(), default=0), (req or {}).get("id"))
            if not go or sig == refused:
                continue
            chk = subprocess.run([sys.executable, "-c", IMPORT_CHECK], cwd=str(TENTHLEGION), capture_output=True,
                                 text=True, timeout=120)
            if chk.returncode:
                refused = sig
                svc.refused(req, chk.stderr)
                log.error("code reload: new code fails to import, keeping the running version: %s", chk.stderr[-800:])
                continue
            if not (idle() or force_busy) or not HEARTBEAT_LOCK.acquire(blocking=False):
                continue
            time.sleep(1)
            if not (idle() or force_busy) or svc.voice_wait():   # a sentence may start mid check
                HEARTBEAT_LOCK.release()
                continue
            for w in workers:
                w.restarting = True
                w.drop_stream()
            svc.restarting(req, why)
            log.info("code reload: %s (%s), idle, restarting to load it", ", ".join(sorted(stale)) or "-", why)
            logging.shutdown()
            os._exit(0)
        except Exception:
            log.exception("code reload check failed")
