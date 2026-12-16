# SPDX-License-Identifier: MIT
"""One resumable Claude Code session per chat key, renewed daily at session_reset_hour (state/sessions.json); a web
conversation's own key (`c_…`, core/convs.py) is never renewed: an old conversation picks up where it left off."""

import threading
import uuid
from datetime import datetime, timedelta

from . import localtz
from .config import SESSION_FILE, read_json, write_json


class Sessions:
    tz = property(lambda self: localtz.zone())   # the user's local zone, read live (core/localtz.py)

    def __init__(self, cfg):
        self.cfg = cfg
        self.data = read_json(SESSION_FILE, {})
        self.lock = threading.Lock()

    def _boundary(self):
        now = datetime.now(self.tz)
        b = now.replace(hour=self.cfg["session_reset_hour"], minute=0, second=0, microsecond=0)
        if b > now:
            b -= timedelta(days=1)
        return b

    def get(self, chat_id):
        """A conversation of the web page's own (`c_…`, core/convs.py) keeps its session for good; the main one is daily."""
        with self.lock:
            s = self.data.get(str(chat_id))
            if s and (str(chat_id).startswith("c_") or datetime.fromisoformat(s["created"]) >= self._boundary()):
                return s["id"], True
            return self.reset(chat_id), False

    def reset(self, chat_id):
        sid = str(uuid.uuid4())
        self.data[str(chat_id)] = {"id": sid, "created": datetime.now(self.tz).isoformat()}
        write_json(SESSION_FILE, self.data)
        return sid

    def mark_started(self, chat_id, sid):
        with self.lock:
            s = self.data.get(str(chat_id))
            if s and s["id"] == sid:
                s["started"] = True
                write_json(SESSION_FILE, self.data)

    def started(self, chat_id, sid):
        s = self.data.get(str(chat_id))
        return bool(s and s["id"] == sid and s.get("started"))
