# SPDX-License-Identifier: MIT
"""Incognito chat: a conversation with AI Legion that leaves nothing behind (README 4.3 item 16).

Each room is one `claude -p --no-session-persistence` stream of its own, never the shared Discord / web session: no
sessions.json entry, no Claude transcript, no chat.jsonl line, no intent router, no prompt text in tenthlegion.log. Its
messages live only in this process's memory and are dropped when the page ends the room, stops polling (closed tab,
refresh), or the service restarts; so are the files he attached, kept meanwhile in the room's own folder.
It reads anything the normal chat reads. It edits nothing itself: work on files goes, when he asks for it, to an agent of
that project that keeps no record either (dispatch/unkept.py), reached over this process's own socket; its answer comes
back into the room and nowhere else. The room can run on a second AI (core/chatai.py) like any conversation.
No single tool call holds a room (core/toolclock.py): the watch thread ends one past its time, his word one at once; a process
that does not obey is replaced, and what he said meanwhile is carried over from the room's memory, never from a file.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

from core.claude import GUARD, ClaudeRunner, ClaudeStream, clean_reply
from core import chatai, home, i18n, owner, localtz, toolclock
from core.config import log
from core.prompts import PromptBuilder

MAX_ROOMS = 3              # open incognito rooms at once (each may hold one claude process)
MAX_TEXT = 8000            # characters per message
MAX_FILES = 10             # files with one message
MAX_JOBS = 3               # agents of one room at work at once
IDLE_S = 600               # a room nobody polled for this long is closed (tab gone without saying so); not while its agent works
POLL_S = 25                # long-poll wait before answering "nothing new"
MIND = 4000                # characters of the running turn's thoughts the page gets, the newest
MIND_S = 0.2               # at most one new version this often while they come
CARRY = 60_000             # characters of the room so far handed to a fresh process (another AI, or the old one exited)
LOOK_S = 2                 # how often the watch thread looks for a hung call and a room to close
SETTLED_S = 30             # a turn begins within seconds of the one before when a message still waits in the process
TRIES = 2                  # fresh processes in a row without an answer, then he is told
TMP = "tenthlegion-inc-"
NOTE = (
    "## Incognito chat\n"
    f"This conversation is an incognito chat {owner.ref()} opened on the web page: nothing of it may be kept. Do not write, "
    "edit or create any file, Apple Note (Timeline), reminder, memory, preference or log yourself, and do not "
    "send messages or e-mails or make drafts. This overrides every instruction above to record preferences, write "
    "Timeline, set reminders or add to a ledger. If he asks for something that would leave such a trace, say it cannot be done in incognito chat and "
    "that he can ask again in the normal chat.\n"
    "Reading is open: any file on this Mac (Read for text and pictures; `python3 tenthlegion/tools/readfile.py <file>` for a PDF, Word file, sheet, slides, "
    "zip or recording, in project folders too), the files he attaches here, the web, and the connectors, to read.\n"
    "When he asks here for work on files, or to send an agent, hand it over as usual: `python3 tenthlegion/dispatch/dispatch.py run <project> "
    "\"<the request in full>\" --background \"…\" --problem \"…\" --goal \"…\"` (no --origin). "
    "Here it keeps no record, `run` and `abort <id>` are the only commands, and the agent's answer appears in this chat by itself: say in one line that it has started "
    "and do not wait for it. Never hand anything over unasked. Reply in plain markdown; no NO_REPLY.")


def note() -> str:
    """NOTE, with the second AIs of this Mac he may name for a task (core/chatai.py); none in most installs."""
    return NOTE + "".join(f" `--ai {a['id']}` on `run` only when he names {a['name']} for that task here (no --ai-said needed), never of your own accord; while this chat is switched to {a['name']} what you hand over runs on it by itself. Say which AI the receipt names." for a in chatai.offers())


def settings() -> str:
    """--settings for an incognito stream: every file-edit tool denied everywhere; the dispatch guard still checks Bash."""
    hook = {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(GUARD))}", "timeout": 20}
    hooks = {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [hook]}]}
    import wechatguard
    wechatguard.merge(hooks, sys.executable)
    import sendguard            # nothing said here is on record, so no mail can be shown to be his order
    sendguard.merge(hooks, sys.executable)
    import acctguard            # no password page
    acctguard.merge(hooks, sys.executable)
    return json.dumps({"permissions": {"deny": ["Edit", "Write", "MultiEdit", "NotebookEdit"]}, "hooks": hooks})


class Ended(KeyError):
    __str__ = Exception.__str__      # a KeyError shows its text in quotes, and the page shows this one


class Room:
    def __init__(self, rid, folder):
        self.id, self.msgs, self.v, self.dir = rid, [], 0, folder
        self.files = {}                 # key -> (name, path) of what he attached
        self.stream, self.step, self.seen, self.began = None, "", time.monotonic(), time.time()
        self.mind, self.minds, self.told = "", set(), 0.0       # the running turn's thoughts, the blocks they come in, when the page last heard
        self.owed, self.left, self.rested = [], 0, 0.0          # [(row, prompt)] perhaps unanswered, messages the process has yet to end a turn for, when one last ended
        self.cut, self.asked, self.tries = "", False, 0         # note of the last ended call, whether his words went with it, fresh processes since an answer
        self.jobs, self.news, self.past, self.named = {}, [], [], False     # unkept.Job by id -> what it is doing; results the model has not read; ever on a second AI

    def busy(self):
        return bool(self.stream and self.stream.busy())

    @property
    def conv(self):
        return f"incognito:{self.id}"

    def view(self):
        return {"id": self.id, "v": self.v, "busy": self.busy(), "step": self.step, "mind": self.mind[-MIND:], "msgs": self.msgs, "ai": chatai.of(self.conv),
                "jobs": [{"id": j.id, "project": j.project, "step": step} for j, step in self.jobs.values()]}


class Incognito:
    """All incognito rooms of this process; thread-safe (the web loop and claude reader threads both touch rooms)."""

    def __init__(self, cfg, folder=None):
        self.cfg, self.rooms, self.lock = cfg, {}, threading.RLock()
        self.runner, self.prompts, self.sock = None, None, ""
        self.home = Path(folder or home.state("incognito"))
        shutil.rmtree(self.home, ignore_errors=True)         # files of rooms a service went down under
        threading.Thread(target=self._sweep, name="incognito-sweep", daemon=True).start()
        threading.Thread(target=self._reaper, name="incognito-reaper", daemon=True).start()

    def open(self) -> dict:
        with self.lock:
            if len(self.rooms) >= MAX_ROOMS:
                oldest = min(self.rooms.values(), key=lambda r: r.seen)
                self._close(oldest)
            rid = secrets.token_urlsafe(12)
            room = Room(rid, self.home / secrets.token_hex(8))
            self.rooms[room.id] = room
            return room.view()

    def get(self, rid) -> Room:
        room = self.rooms.get(str(rid or ""))
        if not room:
            raise Ended(i18n.t("server.web.incognito_ended"))
        room.seen = time.monotonic()
        return room

    def say(self, rid, text, files=()) -> dict:
        text, files = str(text or "").strip()[:MAX_TEXT], list(files or [])[:MAX_FILES]
        if not text and not files:
            raise ValueError(i18n.t("server.web.empty"))
        with self.lock:
            room = self.get(rid)
            kept = [room.files[k] for k in files if k in room.files]
            if room.stream and not room.stream.busy() and room.stream.on != chatai.of(room.conv):
                self._drop(room)
            fresh = not (room.stream and room.stream.alive())
            before = self._so_far(room) if fresh else ""
            if fresh:
                room.stream, room.left = self._start(room), 0
            room.named = room.named or bool(chatai.of(room.conv))
            row = {"role": "user", "text": text, "ts": localtz.now().strftime("%H:%M"), **({"files": [n for n, _ in kept]} if kept else {})}
            his = "\n\n".join(x for x in ("\n".join(f"[Attached file {n}: {p}]" for n, p in kept), text) if x)
            if not fresh and not room.stream.busy() and time.monotonic() - room.rested > SETTLED_S:
                room.owed, room.left = [], 0
            room.msgs.append(row)
            room.owed.append((row, his))
            room.step = i18n.t("server.incognito.thinking")
            if not room.stream.busy():
                room.mind, room.minds = "", set()
            room.v += 1
            news, room.news = room.news, []
            prompt = "\n\n".join(x for x in (before, *([] if fresh else news), his) if x)
            calls = [(c[1], c[2]) for c in toolclock.running(room.stream)] if toolclock.unstick(text) else []
            if calls and self._let_go(room, toolclock.asked_note(calls), prompt):
                log.info("incognito: %s ended on his word", ", ".join(c[0] for c in calls))
            else:
                room.left += 1
                room.stream.send(prompt)
            return room.view()

    def keep(self, rid, given) -> dict:
        """An upload of the chat's own way in, moved out of the chat's media into the room at once; for a room closed meanwhile, deleted."""
        root, name = Path(home.state("media")), str(given.get("name") or "file").replace("/", "_")[-120:]
        src = (root / str(given.get("id") or "")).resolve()
        if root.resolve() not in src.parents or not re.search(r"_web[0-9a-f]{8}(?:\.\w+)?$", src.name) or not src.is_file():
            raise ValueError(i18n.t("server.web.bad_request"))
        with self.lock:
            if str(rid) not in self.rooms:
                src.unlink(missing_ok=True)
            room, key = self.get(rid), secrets.token_hex(4)
            room.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            dest = room.dir / f"{key}{src.suffix}"
            shutil.move(str(src), dest)
            room.files[key] = (name, dest)
        return {"key": key}

    def switch(self, rid, pid) -> dict:
        """The room runs on PID from its next message ("" = the default); a turn under way ends on the AI it began with."""
        self.get(rid)
        chatai.switch(f"incognito:{rid}", pid)          # raises what is missing: nothing is switched then
        with self.lock:
            room = self.get(rid)
            room.v += 1
            return room.view()

    def end(self, rid):
        with self.lock:
            room = self.rooms.get(str(rid or ""))
            if room:
                self._close(room)

    def count(self) -> int:
        return len(self.rooms)

    def _let_go(self, room, note, his="") -> bool:
        """End the call the room's turn waits for; the turn goes on with NOTE and HIS words. False when nothing is left to end or it is being ended already."""
        s = room.stream
        if s.cut:
            return False
        room.cut, room.asked, room.step, room.v = note, bool(his), i18n.t("server.incognito.thinking"), room.v + 1
        if s.interrupt(f"{note}\n\n{his}".strip()):
            return True
        if s.cuts or not s.busy():
            return False
        self._hand(room)
        return True

    def _hand(self, room):
        """The room's process does not let go of a call: it goes, and a fresh one gets the words so far and, in order, every message of his that may have no answer."""
        self._drop(room)
        room.tries += 1
        try:
            room.stream = self._start(room) if room.tries <= TRIES else None
        except Exception as e:      # noqa: BLE001
            log.error("incognito: no fresh process: %s", type(e).__name__)
        if not room.stream:
            room.tries, room.step, room.mind = 0, "", ""
            return self._tell(room, i18n.t("server.incognito.exited"), note=True)
        last = max((n for n, m in enumerate(room.msgs) if m["role"] != "user" and not m.get("note")), default=-1)
        new = [row for row, _ in room.owed if any(row is m for m in room.msgs[last + 1:])]
        before = self._so_far(room, new)
        room.left, room.named = 1, room.named or bool(chatai.of(room.conv))
        room.step, room.mind, room.minds, room.v = i18n.t("server.incognito.thinking"), "", set(), room.v + 1
        room.stream.send("\n\n".join(x for x in (before, room.cut, "[His messages, oldest first; one already answered above needs nothing more:]", *(p for _, p in room.owed)) if x))

    def check(self):
        """No tool call holds a room (core/toolclock.py): one past its time is ended, a process that does not obey is replaced."""
        for room in list(self.rooms.values()):
            with self.lock:
                s = room.stream
                if room.id not in self.rooms or not s or not s.busy():
                    continue
                if s.cut:
                    if time.monotonic() - s.cut_at >= toolclock.OBEY_S:
                        log.warning("incognito: the interrupt was not obeyed in %d s, process ended", toolclock.OBEY_S)
                        self._hand(room)
                    continue
                call = toolclock.late(s)
                if call:
                    log.warning("incognito: %s hung %.0f s, ended", call[0], call[2])
                    self._let_go(room, toolclock.late_note(call))

    def _so_far(self, room, skip=()) -> str:
        """The room's words for a process that was not there: another AI, or a new one after the old one exited."""
        rows = [f"{'He' if m['role'] == 'user' else 'You'} ({m['ts']}): {m['text']}" + "".join(f" [file {f}]" for f in m.get("files") or []) for m in room.msgs if not m.get("note") and not any(m is x for x in skip)]
        if not rows:
            return ""
        room.news = []
        at = f" His files are in {room.dir}." if room.dir.is_dir() else ""
        return ("[This incognito chat so far, by its words; what was read or looked up on the way is not here, read it again when you need it." + at + "]\n"
                + "\n".join(rows)[-CARRY:] + "\n[Now:]")

    def _start(self, room) -> ClaudeStream:
        if self.runner is None:
            self.runner, self.prompts = ClaudeRunner(self.cfg), PromptBuilder(self.cfg)
        prompt = self.prompts.build(main_session=True, heartbeat=False, channel="Web") + "\n\n" + note()
        import unkept
        return ClaudeStream(self.runner, self.cfg["workspace"], prompt, None, False,
                            lambda s, res: self._result(room, s, res), on_event=lambda s, ev: self._event(room, s, ev),
                            persist=False, settings=settings(), on=chatai.of(room.conv),
                            extra={unkept.ENV: room.id, unkept.SOCK: self._listen(), unkept.DIR: str(room.dir)})

    def _event(self, room, s, ev):
        kind = ev.get("type")
        if s is not room.stream:
            return
        if kind == "tool":
            room.step, room.v = str(ev.get("label") or ev.get("name") or "")[:80], room.v + 1
        elif kind == "step_open" and ev.get("kind") == "thinking" and not ev.get("parent"):
            room.minds.add(ev.get("id"))
            room.mind += "\n\n" if room.mind else ""
            room.step = i18n.t("server.incognito.thinking")
        elif kind == "delta" and ev.get("id") in room.minds:
            room.mind = (room.mind + str(ev.get("text") or ""))[-2 * MIND:]
            if time.monotonic() - room.told > MIND_S:
                room.told, room.v = time.monotonic(), room.v + 1

    def _tell(self, room, text, note=False):
        room.msgs.append({"role": "tenthlegion", "text": text, "ts": localtz.now().strftime("%H:%M"), **({"note": True} if note else {})})
        room.v += 1

    def _result(self, room, s, res):
        with self.lock:
            if s is not room.stream or room.id not in self.rooms:
                return
            if res is None and s.cut:
                return self._hand(room)     # it went down on the interrupt
            if res is None:
                room.stream = None          # exited: the next message starts a fresh process with the room's words
                if room.step:
                    self._tell(room, i18n.t("server.incognito.exited"), note=True)
            else:
                self._tell(room, clean_reply(res["text"]) or i18n.t("server.incognito.no_reply"))
                room.rested, room.tries, room.left = time.monotonic(), 0, room.left - 1
            room.step = room.mind = ""
            room.v += 1
            if res and res.get("unsent") and room.asked:
                room.step, room.left = i18n.t("server.incognito.thinking"), room.left + 1
                s.send(res["unsent"])
            elif res and room.left <= 0:
                room.owed, room.left = [], 0

    def _drop(self, room):
        s, room.stream = room.stream, None
        if s:
            threading.Thread(target=s.stop, name="incognito-stop", daemon=True).start()

    def _close(self, room):
        self.rooms.pop(room.id, None)
        self._drop(room)
        with contextlib.suppress(Exception):
            chatai.switch(room.conv, "")
        room.msgs.clear()
        room.news.clear()
        room.owed.clear()
        # an agent still at work finishes what he asked for and cleans up after itself; nobody reads its answer
        threading.Thread(target=self._wipe, args=(room,), name="incognito-wipe", daemon=True).start()
        log.info("incognito chat closed (%d open)", len(self.rooms))

    def _wipe(self, room):
        for j, _ in list(room.jobs.values()):
            j.proc.wait()                   # it may still be reading a file he attached
        shutil.rmtree(room.dir, ignore_errors=True)
        if room.named:
            import unkept
            unkept.forget_pictures(room.began)

    def reap(self):
        """Close every room nobody polled for IDLE_S (the page went away without ending it), one with an agent at work after it."""
        with self.lock:
            for room in list(self.rooms.values()):
                if room.jobs:
                    room.seen = max(room.seen, time.monotonic() - IDLE_S / 2)
                elif time.monotonic() - room.seen > IDLE_S:
                    self._close(room)

    def _reaper(self):
        while True:
            time.sleep(LOOK_S)
            try:
                self.reap()
                self.check()
            except Exception as e:      # noqa: BLE001 (the kind alone: its text could hold his words)
                log.error("incognito watch failed: %s", type(e).__name__)

    def _sweep(self):
        """Records of tasks whose worker went down with the Mac."""
        with contextlib.suppress(Exception):
            import unkept
            unkept.sweep()

    # ------------------------------------------------------------ work he hands over in the room (dispatch/unkept.py)

    def _listen(self) -> str:
        """The socket a room's `dispatch.py run` reaches this process by: this user's only, a room's id as the key."""
        if self.sock:
            return self.sock
        rooms = self

        class Ask(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    out = rooms.asked(json.loads(self.rfile.readline(1 << 20).decode("utf-8")))
                except Exception as e:      # noqa: BLE001 (said to the model that asked)
                    out = {"ok": False, "error": str(e)[:600]}
                self.wfile.write(json.dumps(out, ensure_ascii=False).encode() + b"\n")
        path = os.path.join(tempfile.mkdtemp(prefix=TMP), "s")
        srv = socketserver.ThreadingUnixStreamServer(path, Ask)
        srv.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=srv.serve_forever, name="incognito-sock", daemon=True).start()
        self.sock = path
        return path

    def asked(self, req) -> dict:
        import unkept
        import whichai
        with self.lock:
            room = self.rooms.get(str(req.get("room") or ""))
            if not room:
                raise Ended(i18n.t("server.web.incognito_ended"))
            if req.get("do") == "abort":
                hit = room.jobs.get(str(req.get("job") or ""))
                if not hit:
                    raise ValueError("no such task in this chat; at work: " + (", ".join(room.jobs) or "none"))
                hit[0].stop()
                return {"ok": True, "text": f"{hit[0].id} is being stopped"}
            if len(room.jobs) >= MAX_JOBS:
                raise unkept.full(MAX_JOBS)
            on, text = chatai.of(room.conv), str(req.get("text") or "")
            want = req.get("ai") or on              # the room runs on it, and so does what it gives out
            pid = "" if want == "default" else want
            no = whichai.refused(text, None, room.past, whichai.now(), room.id) if pid else {}
            if pid and (no or pid != on):
                row = chatai.ai.catalog.PROVIDERS.get(pid) or {}
                if not row.get("named") or not any(row["asks"](m["text"]) for m in room.msgs[no.get("seen", 0):] if m["role"] == "user"):
                    if not no or req.get("ai"):
                        raise unkept.unnamed(pid)
                    pid = ""                        # the default AI declined it: not handed on by itself
            if pid:
                chatai.ai.check(pid)
            import registry
            project = registry.require_active(registry.project(req.get("project") or ""))["name"]
            job = unkept.Job(project, text, pid, req.get("mcp") or (), lambda *a: self._heard(room, *a))
            job.asked, job.ai = text, pid
            room.jobs[job.id] = (job, i18n.t("server.incognito.job_starts"))
            room.v += 1
        return {"ok": True, "text": f"{job.id} started in {project}" + f"; AI: {whichai.name(pid)}" + (f" ({whichai.name(on)} only if he names it now: the default AI declined this)" if no and not pid else "") + "; its answer comes into this chat by itself and is recorded nowhere. Do not wait for it."}

    def _heard(self, room, job, kind, text):
        import whichai
        with self.lock:
            if kind == "said":
                if job.id in room.jobs:
                    room.jobs[job.id] = (job, text)
                    room.v += 1
                return
            room.jobs.pop(job.id, None)
            room.seen = max(room.seen, time.monotonic() - IDLE_S / 2)
            if room.id not in self.rooms:
                return
            room.past.append({"status": "done" if kind == "end" else "failed", "ai": job.ai, "prompt": job.asked, "result": text,
                              "finished": whichai.now(), "origin": {"chat_id": room.id}, "seen": len(room.msgs)})
            head = i18n.t("server.incognito.job_done" if kind == "end" else "server.incognito.job_failed", project=job.project)
            self._tell(room, f"**{head}**\n\n{text}".strip())
            room.news.append(f"[The agent he sent to {job.project} from this chat has answered; he has seen this:]\n{text[:6000]}")
