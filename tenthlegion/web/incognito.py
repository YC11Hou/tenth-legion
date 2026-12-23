# SPDX-License-Identifier: MIT
"""Incognito chat: a conversation with Tenth Legion that leaves nothing behind (README 4.3 item 16).

Each room is one `claude -p --no-session-persistence` stream of its own, never the shared Discord / web session: no
sessions.json entry, no Claude transcript, no chat.jsonl line, no intent router (so nothing is dispatched or remembered),
no prompt text in tenthlegion.log. Its messages live only in this process's memory and are dropped when the page ends the
room, stops polling (closed tab, refresh), or the service restarts. File-edit tools are denied outright and the system
prompt asks for read-only work, so the conversation cannot be written anywhere by the model either.
"""

from __future__ import annotations

import json
import secrets
import shlex
import sys
import threading
import time

from core.claude import GUARD, ClaudeRunner, ClaudeStream, clean_reply
from core import i18n, owner, localtz
from core.config import log
from core.prompts import PromptBuilder

MAX_ROOMS = 3              # open incognito rooms at once (each may hold one claude process)
MAX_TEXT = 8000            # characters per message
IDLE_S = 600               # a room nobody polled for this long is closed (tab gone without saying so)
POLL_S = 25                # long-poll wait before answering "nothing new"
NOTE = (
    "## Incognito chat\n"
    f"This conversation is an incognito chat {owner.ref()} opened on the web page: nothing of it may be kept. Do not write, "
    "edit or create any file, Apple Note (Timeline), reminder, memory, preference or log; do not "
    "dispatch work to projects or start background jobs; do not send messages or e-mails. Reading files, notes and "
    "the web to answer is fine. If he asks for something that would leave a trace, say it cannot be done in incognito "
    "chat and that he can ask again in the normal chat. This overrides every instruction above to record preferences, "
    "write Timeline, set reminders or dispatch. Reply in plain markdown; no NO_REPLY.")


def settings() -> str:
    """--settings for an incognito stream: every file-edit tool denied everywhere; the dispatch guard still checks Bash."""
    hook = {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(GUARD))}", "timeout": 20}
    hooks = {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [hook]}]}
    import wechatguard
    wechatguard.merge(hooks, sys.executable)
    import sendguard            # nothing said here is on record, so no mail can be shown to be his order
    sendguard.merge(hooks, sys.executable)
    return json.dumps({"permissions": {"deny": ["Edit", "Write", "MultiEdit", "NotebookEdit"]}, "hooks": hooks})


class Ended(KeyError):
    __str__ = Exception.__str__      # a KeyError shows its text in quotes, and the page shows this one


class Room:
    def __init__(self, rid):
        self.id, self.msgs, self.v = rid, [], 0
        self.stream, self.step, self.seen = None, "", time.monotonic()

    def busy(self):
        return bool(self.stream and self.stream.busy())

    def view(self):
        return {"id": self.id, "v": self.v, "busy": self.busy(), "step": self.step, "msgs": self.msgs}


class Incognito:
    """All incognito rooms of this process; thread-safe (the web loop and claude reader threads both touch rooms)."""

    def __init__(self, cfg):
        self.cfg, self.rooms, self.lock = cfg, {}, threading.Lock()
        self.runner, self.prompts = None, None
        threading.Thread(target=self._reaper, name="incognito-reaper", daemon=True).start()

    def open(self) -> dict:
        with self.lock:
            if len(self.rooms) >= MAX_ROOMS:
                oldest = min(self.rooms.values(), key=lambda r: r.seen)
                self._close(oldest)
            room = Room(secrets.token_urlsafe(12))
            self.rooms[room.id] = room
            return room.view()

    def get(self, rid) -> Room:
        room = self.rooms.get(str(rid or ""))
        if not room:
            raise Ended(i18n.t("server.web.incognito_ended"))
        room.seen = time.monotonic()
        return room

    def say(self, rid, text) -> dict:
        text = str(text or "").strip()[:MAX_TEXT]
        if not text:
            raise ValueError(i18n.t("server.web.empty"))
        with self.lock:
            room = self.get(rid)
            if not (room.stream and room.stream.alive()):
                room.stream = self._start(room)
            room.msgs.append({"role": "user", "text": text, "ts": localtz.now().strftime("%H:%M")})
            room.step = i18n.t("server.incognito.thinking")
            room.v += 1
            room.stream.send(text)
            return room.view()

    def end(self, rid):
        with self.lock:
            room = self.rooms.get(str(rid or ""))
            if room:
                self._close(room)

    def count(self) -> int:
        return len(self.rooms)

    def _start(self, room) -> ClaudeStream:
        if self.runner is None:
            self.runner, self.prompts = ClaudeRunner(self.cfg), PromptBuilder(self.cfg)
        prompt = self.prompts.build(main_session=True, heartbeat=False, channel="Web") + "\n\n" + NOTE
        return ClaudeStream(self.runner, self.cfg["workspace"], prompt, None, False,
                            lambda s, res: self._result(room, s, res), on_event=lambda s, ev: self._event(room, s, ev),
                            persist=False, settings=settings())

    def _event(self, room, s, ev):
        if s is room.stream and ev.get("type") == "tool":
            room.step, room.v = str(ev.get("label") or ev.get("name") or "")[:80], room.v + 1

    def _result(self, room, s, res):
        with self.lock:
            if s is not room.stream or room.id not in self.rooms:
                return
            if res is None:
                room.stream = None          # exited: the next message starts a fresh process (context is lost)
                if room.step:
                    room.msgs.append({"role": "tenthlegion", "text": i18n.t("server.incognito.exited"),
                                      "ts": localtz.now().strftime("%H:%M")})
            else:
                text = clean_reply(res["text"]) or i18n.t("server.incognito.no_reply")
                room.msgs.append({"role": "tenthlegion", "text": text, "ts": localtz.now().strftime("%H:%M")})
            room.step = ""
            room.v += 1

    def _close(self, room):
        self.rooms.pop(room.id, None)
        s, room.stream = room.stream, None
        room.msgs.clear()
        if s:
            threading.Thread(target=s.stop, name="incognito-stop", daemon=True).start()
        log.info("incognito chat closed (%d open)", len(self.rooms))

    def reap(self):
        """Close every room nobody polled for IDLE_S (the page went away without ending it)."""
        with self.lock:
            for room in [r for r in self.rooms.values() if time.monotonic() - r.seen > IDLE_S]:
                self._close(room)

    def _reaper(self):
        while True:
            time.sleep(20)
            self.reap()
