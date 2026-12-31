# SPDX-License-Identifier: MIT
"""The hourly heartbeat (config heartbeat.steps), its read-only dry run, and the debugging watchdog tick."""

import fcntl
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import pref_service  # long-term preferences: context for decisions
import tripjob  # noqa: E402 

from . import home as jvhome
from . import backlog, batchguard, examtime, tokens
from . import hb_report, inboxwatch
from . import i18n, owner, localtz
from . import outlet as pushfilter
from .claude import clean_reply
from .config import (DRYRUN_FILE, HEARTBEAT_FILE, HEARTBEAT_REPORT_FILE, STATE_DIR, WATCHDOG_FILE, log, read_json,
                     sync_claude_bin, write_json)

DRYRUN_SUFFIX = ("\n\nDRY RUN (debugging, nobody watching): run every read/check step exactly as you normally "
                 "would, but make NO changes at all: do not write Apple Notes, Reminders, ledgers, memory or "
                 "any file, and do not send anything. Where you would write, say what you would have written. "
                 "Report every command failure verbatim (error text, exit code). Your reply goes to a log file.")



def broadcast(channels, text, heartbeat=False):
    """Send one text to every active channel; a failing channel is logged, never fatal."""
    for ch in channels:
        try:
            ch.send(ch.heartbeat_chat_id if heartbeat else ch.chat_id, text)
        except Exception:
            log.exception("%s send failed", ch.name)


HEARTBEAT_TRIGGER = threading.Event()
OWED_FILE = STATE_DIR / "heartbeat_owed.json"   # {since, steps, forced}: what his test or interview kept from running
OWED_LOOK_S, OWED_JOIN_S = 15, 600   # how often to look whether it is over; a full round this near makes it up itself
MERGE_LOCK, MERGE_HOLD_S = STATE_DIR / "mergeq" / "round.lock", 15 * 60    # a merge round holds it to its live check; the longest it is waited for
ROUND_END = "round-end"              # the checks after the last step, owed like a step
HEARTBEAT_LOCK = threading.Lock()   # shared with ChatWorker.restart so a restart never cuts a heartbeat step


class Heartbeat(threading.Thread):
    tz = property(lambda self: localtz.zone())   # the user's local zone, read live (core/localtz.py)

    def __init__(self, cfg, channels, runner, prompts):
        super().__init__(name="heartbeat", daemon=True)
        self.cfg, self.channels, self.runner, self.prompts = cfg, channels, runner, prompts
        self.hb = cfg["heartbeat"]
        self.lock = HEARTBEAT_LOCK
        self.dry = False
        self.dry_lines = []
        self.round, self.reply = None, ""
        self.net, self.net_error = [], ""     # steps of this round cut by the network (core.backlog)

    def run(self):
        if not self.hb["enabled"]:
            log.info("heartbeat disabled")
            return
        while True:
            wait = self.seconds_to_next()
            log.info("next heartbeat in %d min", wait // 60)
            turn = self.wait_turn(wait)
            if turn == "asked":
                HEARTBEAT_TRIGGER.clear()
                self.run_once(forced=True)
            elif turn == "hour" and self.merging() and not self.in_quiet_hours() and not examtime.silence():
                self.owe([s["name"] for s in self.hb["steps"]] + [ROUND_END])
                log.info("heartbeat waits for the merge round, whose restart would wait for it")
            else:
                for _ in range(20):              # a round is heavy too: up to 5 min for room, less once he asks for one
                    if batchguard.may_start("heartbeat")[0] or HEARTBEAT_TRIGGER.wait(timeout=15):
                        break
                self.run_once(forced=False, owed=turn == "owed")

    def wait_turn(self, wait):
        """Sleep until the next round: "asked" (HEARTBEAT_TRIGGER), "hour", or "owed" once the test or interview that held
 a round is over. Inside quiet hours it waits for the morning, as catch_up does."""
        end = time.monotonic() + wait
        while True:
            left, owed = end - time.monotonic(), bool(self.owed())
            if HEARTBEAT_TRIGGER.wait(timeout=min(left, OWED_LOOK_S) if owed else left):
                return "asked"
            if time.monotonic() >= end:
                return "hour"
            if owed and not self.in_quiet_hours() and not examtime.silence() and not self.joins_next() \
                    and (not self.merging() or self.owed_for() >= MERGE_HOLD_S):
                return "owed"

    @staticmethod
    def merging():
        """A merge round is under way: it restarts the service once the heartbeat is idle, so a round begun now makes it wait
 to its end."""
        try:
            with open(MERGE_LOCK) as f:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        return False

    def owed_for(self):
        """Seconds since the first round that is owed; an unreadable time counts as long ago."""
        try:
            return time.time() - datetime.fromisoformat(self.owed()["since"]).timestamp()
        except (KeyError, TypeError, ValueError):
            return MERGE_HOLD_S

    def joins_next(self):
        """The next hourly round is near and a full one: it makes up what is owed, so nothing runs twice."""
        start, end = self.hb["quiet_hours"]
        left = self.seconds_to_next()
        return left <= OWED_JOIN_S and not start <= datetime.fromtimestamp(time.time() + left, self.tz).hour <= end

    @staticmethod
    def owed():
        was = read_json(OWED_FILE, None)
        return was if isinstance(was, dict) and isinstance(was.get("steps"), list) else {}

    def owe(self, steps=(), done=(), forced=False):
        """Add STEPS to what is owed, take DONE off. On disk, so a restart loses nothing; many held rounds are one."""
        was = self.owed()
        if self.dry:
            return
        want = (set(was.get("steps", [])) | set(steps)) - set(done)
        names = [n for n in [s["name"] for s in self.hb["steps"]] + [ROUND_END] if n in want]
        if names:
            write_json(OWED_FILE, {"since": was.get("since") or datetime.now(self.tz).isoformat(), "steps": names,
                                   "forced": bool(was.get("forced") or forced)})
        else:
            OWED_FILE.unlink(missing_ok=True)

    def seconds_to_next(self):
        every = self.hb["every_minutes"] * 60
        now = time.time()
        return max(30, every - int(now) % every)

    def in_quiet_hours(self):
        start, end = self.hb["quiet_hours"]
        return start <= datetime.now(self.tz).hour <= end

    def run_once(self, forced=False, owed=False):
        """One round. In his test or interview (examtime.silence) none starts and a running one stops after its step; what is
 left is owed and made up once (OWED: only that). A round he asks for meanwhile (/heartbeat) runs."""
        if not self.lock.acquire(blocking=False):
            log.info("heartbeat already running, skip")
            return
        try:
            silent = bool(examtime.silence())
            asked = silent and forced and not self.dry
            if silent and not asked:
                quiet_now = self.in_quiet_hours() and not forced
                self.owe([s["name"] for s in self.hb["steps"] if s.get("run_in_quiet") or not quiet_now] + [ROUND_END], forced=forced)
                log.info("heartbeat held: he is in a test or an interview, made up once afterwards")
                return
            if not self.dry and getattr(self, "initiative_wake", None):
                self.initiative_wake.set()
            sync_claude_bin(self.cfg)
            quiet_now = self.in_quiet_hours() and not forced
            steps = [s for s in self.hb["steps"] if s.get("run_in_quiet")] if quiet_now else self.hb["steps"]
            if owed:
                todo = self.owed()
                forced = bool(todo.get("forced"))
                if not any(i["key"] == "heartbeat" for i in backlog.items("scheduled")):   # that one needs a full round
                    steps = [s for s in steps if s["name"] in todo.get("steps", [])]
                log.info("heartbeat: making up what was held since %s: %s", todo.get("since"), [s["name"] for s in steps])
            if not steps and not owed:
                log.info("quiet hours, heartbeat skipped")
                write_json(HEARTBEAT_FILE, {"finished": datetime.now(self.tz).isoformat(), "summary": "quiet hours"})
                return
            summary, quiet, self.net = [], [], []
            self.round = hb_report.new_round(datetime.now(self.tz).isoformat())
            left = None
            for i, step in enumerate(steps):
                if not asked and examtime.silence():
                    left = steps[i:]
                    break
                name = step["name"]
                if not forced and step.get("every_n_runs", 1) > 1 and not self.due(name, step["every_n_runs"]):
                    summary.append(f"{name}: skipped (not due)")
                    self.keep(step, "skipped")
                    continue
                if step.get("precheck") and not self.precheck_ok(step):
                    summary.append(f"{name}: skipped (precheck)")
                    self.keep(step, "skipped")
                    continue
                try:
                    status = self.run_step(step)
                    summary.append(f"{name}: {status}")
                    self.keep(step, status, self.reply)
                    if step.get("quiet") and status != "net-down":
                        quiet.append(f"{step.get('header', name)} {'✅' if status == 'ok' else '⚠️ ' + status}")
                except Exception as e:
                    log.exception("heartbeat step %s failed", name)
                    summary.append(f"{name}: error {e}")
                    self.keep(step, "error", i18n.t("server.heartbeat.step_failed", name=name, e=e))
                    self.safe_send(i18n.t("server.heartbeat.step_failed", name=name, e=e))
            if left is None and not asked and examtime.silence():
                left = []
            cut = left is not None
            if cut:
                self.owe([s["name"] for s in left] + [ROUND_END], forced=forced)
                summary.append("held for his test or interview: " + ", ".join([s["name"] for s in left] + [ROUND_END]))
            told = "" if quiet_now or cut else self.modules()
            if told:
                summary.append(f"modules: {told}")
            self.keep_report(final=True)
            if not self.dry and not cut:
                summary.append(f"reminder-check: {self.reminder_check()}")
                summary.append(f"app-update: {self.app_update()}")
                if not quiet_now:
                    self.owe(done=[ROUND_END])
            if not self.dry:
                self.net_backlog(quiet_now or cut or len(steps) < len(self.hb["steps"]))
            if quiet and not self.net:      # a round cut by the network says nothing: its catch-up run reports
                self.safe_send(i18n.t("server.heartbeat.quiet_done") + " · ".join(quiet) + i18n.t("server.heartbeat.quiet_tail", strftime=datetime.now(self.tz).strftime('%H:%M'), abbr=localtz.abbr()))
            if self.dry:
                write_json(DRYRUN_FILE, {"finished": datetime.now(self.tz).isoformat(),
                                         "summary": "; ".join(summary), "replies": self.dry_lines})
            else:
                write_json(HEARTBEAT_FILE, {"finished": datetime.now(self.tz).isoformat(),
                                            "summary": "; ".join(summary), "runs": self.run_count() + (0 if cut else 1)})
            log.info("%s finished: %s", "dry run" if self.dry else "heartbeat", "; ".join(summary))
        finally:
            self.lock.release()

    def net_backlog(self, partial):
        """a round whose steps
 ended on the network error is one `scheduled` item, however many rounds fail; a full round without that error
 (the catch-up run or the next hourly one) settles it."""
        if self.net:
            at = datetime.now(self.tz).strftime("%m-%d %H:%M")
            backlog.add_item("scheduled", "heartbeat", error=self.net_error, source="heartbeat",
                             progress=[i18n.t("server.heartbeat.net_round_failed", at=at, join=i18n.t("server.heartbeat.list_sep").join(self.net))],
                             summary=i18n.t("server.backlog.heartbeat_summary"))
            backlog.mark_down(self.net_error, via="heartbeat")
        elif not partial:
            for it in backlog.items("scheduled"):
                if it["key"] == "heartbeat":
                    backlog.resolve(it["id"], i18n.t("server.heartbeat.full_round", strftime=datetime.now(self.tz).strftime('%H:%M'), abbr=localtz.abbr()))

    def catch_up(self, item):
        """core.backlog handler for the `scheduled` heartbeat item once the network is back: one full forced round,
 outside quiet hours (inside them it waits for the morning) and outside a test or interview; that round settles the item (net_backlog)."""
        if self.in_quiet_hours() or self.lock.locked() or self.owed() or examtime.silence():
            return "wait"
        log.info("heartbeat: catch-up round after the network came back (net backlog %s)", item["id"])
        HEARTBEAT_TRIGGER.set()
        return "running"

    def keep(self, step, state, text=""):
        """One step's reply, the very text Discord got, into this round's report for the web page; a dry run keeps nothing."""
        if not self.dry:
            self.owe(done=[step["name"]])
            hb_report.add_step(self.round, step["name"], step.get("header", ""), state, text,
                               datetime.now(self.tz).isoformat(), main=step.get("kind") == "heartbeat_md")
            if text:
                self.keep_report()

    def keep_report(self, final=False):
        """Store the report and tell open pages once; a failure here must never touch the heartbeat or its Discord report."""
        if self.dry:
            return
        try:
            at = datetime.now(self.tz).isoformat()
            write_json(HEARTBEAT_REPORT_FILE, hb_report.merge(read_json(HEARTBEAT_REPORT_FILE, None), self.round, final, at))
            if any(s["text"] for s in self.round["steps"]):
                for ch in self.channels:
                    ch.heartbeat_updated()
        except Exception:
            log.exception("heartbeat report not stored")

    def run_dry(self):
        """Same steps, same identity, but read-only prompts and replies logged instead of sent."""
        self.dry = True
        self.run_once(forced=True)

    def run_count(self):
        return int(read_json(HEARTBEAT_FILE, {}).get("runs", 0))

    def due(self, name, every_n):
        return self.run_count() % every_n == 0

    def precheck_ok(self, step):
        """A step's `precheck` shell command decides whether it is worth spawning Claude this hour (exit 0 = run)."""
        cwd = str(Path(step.get("cwd") or self.cfg["workspace"]).expanduser())
        try:
            # `python3` must be the service's own: osascript under launchd with Homebrew python as parent wedges Notes for 120 s.
            env = {**os.environ, "PATH": f"{Path(sys.base_prefix) / 'bin'}:{os.environ.get('PATH', '')}"}
            r = subprocess.run(step["precheck"], shell=True, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        except Exception as e:
            log.warning("precheck for %s failed to run: %s", step["name"], e)
            return False
        log.info("precheck %s exit=%s: %s", step["name"], r.returncode, (r.stdout or r.stderr).strip()[:300])
        return r.returncode == 0

    def run_step(self, step):
        cwd = str(Path(step.get("cwd") or self.cfg["workspace"]).expanduser())
        kind = step.get("kind", "prompt")
        if kind == "heartbeat_md":
            sys_prompt = self.prompts.build(main_session=False, heartbeat=True)
            prompt = ("Read context/HEARTBEAT.md if it exists (workspace context). Follow it strictly. Do not infer or "
                      "repeat old tasks from prior chats. If nothing needs attention, reply HEARTBEAT_OK.\n"
                      f"When reading HEARTBEAT.md, use workspace file {jvhome.user('context/HEARTBEAT.md', cwd)} (exact case).\n"
                      + self.prompts.now_line())
            seen = inboxwatch.heartbeat_note()      # pushed live already: daily-check must not report them twice
            if seen:
                prompt += "\n\n" + seen
        else:
            sys_prompt = step.get("system_prompt") or None
            prompt = step["prompt"] + "\n\n" + self.prompts.now_line() + (
                "\nThis run was started automatically by the AI Legion heartbeat, with nobody watching. Do not "
                "ask questions; decide by the rules in the skill, finish, and end with the skill's standard "
                f"report. Your final reply is sent verbatim to {owner.ref()} in the chat.\n" + i18n.reply_rule())
        if step.get("pref_scope"):
            prompt = pref_service.context(step["pref_scope"], known=(sys_prompt or "") if tokens.on("slim") else "") + "\n" + prompt
        trip = tripjob.note()       #: job-radar / timeline-plan put trip interviews to the user
        if trip:
            prompt += "\n\n" + trip
        if self.dry:
            prompt += DRYRUN_SUFFIX
        sid, timeout = str(uuid.uuid4()), step.get("timeout_min", self.hb["step_timeout_min"])
        res = self.runner.run(prompt, cwd=cwd, system_prompt=sys_prompt, session_id=sid, resume=False,
                              timeout_min=timeout, strict_mcp=step.get("strict_mcp", False), brief=True)
        hits = [] if backlog.net_down(res["text"]) or not res["ok"] else tripjob.asks(res["text"])
        if hits:                    # a report asking the user to decide a trip interview is sent back once
            log.info("heartbeat step %s: report asks a trip job decision, sent back once: %s", step["name"], hits[0])
            res = self.runner.run(tripjob.nudge(hits), cwd=cwd, system_prompt=sys_prompt, session_id=sid,
                                  resume=True, timeout_min=timeout, strict_mcp=step.get("strict_mcp", False), brief=True)
        if backlog.net_down(res["text"]):
            # six rounds ended on `API Error`, logged ok and sent as the report; never again.
            self.reply, self.net_error = "", res["text"][:300]
            self.net.append(step["name"])
            log.warning("heartbeat step %s cut by the network: %s", step["name"], res["text"][:120])
            return "net-down"
        backlog.mark_up("call")
        reply = self.reply = clean_reply(res["text"])
        if step.get("quiet"):
            # Full report stays in tenthlegion.log only; run_once sends one line for all quiet steps.
            log.info("quiet step %s report:\n%s", step["name"], reply)
            return "ok" if res["ok"] else "error: " + reply[:200]
        if reply:
            header = step.get("header", "")
            self.safe_send((header + "\n" if header else "") + reply)
            return "sent" if res["ok"] else "error sent"
        return "silent"

    def modules(self):
        """Timed steps of the user's own modules (core/modules.py): each in a process of its own, a failing one only shows in Settings."""
        if self.dry:
            return ""
        from . import modules
        said = modules.tick()
        for name, text in said:
            self.keep({"name": "module", "header": name}, "sent", text)
            self.safe_send(f"{name}\n{text}")
        return f"{len(said)} told" if said else ""

    def reminder_check(self):
        """Backstop of the reminder check: every round, also in quiet hours, a full sweep
 of the reminders AI Legion built (states refreshed, older ones adopted) and of its mail drafts (draftcheck.py);
 one chat line per deletion."""
        try:
            import remindcheck
            import draftcheck
            lines = remindcheck.tick(full=True) + draftcheck.tick(full=True)
        except Exception as e:
            log.exception("heartbeat reminder check failed")
            return f"error {e}"
        for text in lines:
            self.safe_send(text)
        return f"{len(lines)} deleted / told"

    def app_update(self):
        """Every end on the newest build: starts what is due in the
 background, tells results and the one ask (phone onto the Mac's Wi-Fi before a free-signed build expires)."""
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web" / "release"))
            import autoupdate
            lines = autoupdate.tick()
        except Exception as e:
            log.exception("heartbeat app update failed")
            return f"error {e}"
        for text in lines:
            self.safe_send(text)
        return f"{len(lines)} told"

    def safe_send(self, text):
        if self.dry:
            self.dry_lines.append(text)
            log.info("dry run reply (not sent):\n%s", text)
            return
        text = pushfilter.gate(text, "heartbeat")      # a failed step or app update is told once, as a conclusion
        if not text:
            return
        broadcast(self.channels, text, heartbeat=True)


def watchdog_tick(cfg, channels, runner, prompts):
    """Background debugging: flag a stale real heartbeat and run a read-only dry run every N minutes.
 Never sends to chat; results land in state/dryrun_last.json and tenthlegion.log."""
    wd = read_json(WATCHDOG_FILE, None)
    if not wd:
        log.info("watchdog: no watchdog.json, nothing to do")
        return
    now = localtz.now()
    if now > datetime.fromisoformat(wd["until"]):
        log.info("watchdog: expired at %s, idle (run `tenthlegionctl watchdog stop`)", wd["until"])
        return
    hb = read_json(HEARTBEAT_FILE, {})
    every = cfg["heartbeat"]["every_minutes"]
    start, end = cfg["heartbeat"]["quiet_hours"]
    if hb.get("finished") and not (start <= now.hour <= end):
        age_min = (now - datetime.fromisoformat(hb["finished"])).total_seconds() / 60
        if age_min > every + 20:
            log.error("watchdog: STALE heartbeat, last finished %s (%.0f min ago)", hb["finished"], age_min)
    last_dry = wd.get("last_dry")
    if last_dry and (now - datetime.fromisoformat(last_dry)).total_seconds() < wd.get("dry_every_min", 60) * 60:
        return
    if now.minute < 15:
        log.info("watchdog: real heartbeat window, dry run postponed")
        return
    wd["last_dry"] = now.isoformat()
    write_json(WATCHDOG_FILE, wd)
    Heartbeat(cfg, channels, runner, prompts).run_dry()
