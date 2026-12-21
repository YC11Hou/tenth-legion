# SPDX-License-Identifier: MIT
"""One chat worker per conversation (multi-conversation): the web page's conversations besides the main one (core/convs.py).

The main conversation keeps its worker from core/main.py (Discord, voice and the page share it). Every other
conversation gets its own ChatWorker here on its first message, with its own Claude session (session key = the
conversation id, never renewed daily: core/sessions.py), its own router context and network backlog owner; its
replies, progress and dispatch reports land in its own room (channels/web_page.py routes by chat id). An idle one
closes its Claude process after IDLE_S and resumes the same session on its next message; at most MAX_LIVE keep a
process while idle. Long-term memory stays one: every worker's messages carry core/memsync.py's note.
"""

import threading
import time

from .chat import ChatWorker
from .config import SESSION_FILE, log, write_json
from . import backlog, convs, memsync

IDLE_S = 600            # an idle conversation's Claude process is closed after this long (resumed on its next message)
MAX_LIVE = 3            # idle conversations keeping a process at most; the least recently used closes first
TICK_S = 30


class ConvChannel:
    """The web channel as one conversation sees it: every send and progress event goes to conversation CONV, whatever
 chat id the worker holds (it is None before the first message; the main room must never get those)."""
    BOUND = ("send", "send_quiet", "send_rich", "send_report", "send_route", "typing", "progress", "routed", "settle")

    def __init__(self, web, conv):
        self.web, self.conv = web, conv

    name = property(lambda self: self.web.name)
    chat_id = property(lambda self: self.conv)
    heartbeat_chat_id = property(lambda self: None)

    def __getattr__(self, attr):
        if attr == "web":
            raise AttributeError(attr)
        fn = getattr(self.web, attr)
        if attr in self.BOUND:
            return lambda _chat_id, *a, **k: fn(self.conv, *a, **k)
        return fn


class ConvHub:
    def __init__(self, cfg, web, runner, prompts, sessions):
        self.cfg, self.web, self.runner, self.prompts, self.sessions = cfg, web, runner, prompts, sessions
        self.workers = {}               # conversation id -> ChatWorker
        self.used = {}                  # conversation id -> last message time
        self.lock = threading.Lock()
        self.ledger = None              # the main worker's lane ledger (ChatWorker.replies), set by core/main.py

    def __iter__(self):
        return iter(list(self.workers.values()))

    def worker(self, conv):
        with self.lock:
            w = self.workers.get(conv)
            if w is None:
                w = ChatWorker(self.cfg, ConvChannel(self.web, conv), self.runner, self.prompts, self.sessions)
                w.name = f"chat-{conv}"
                w.conv = conv
                if self.ledger is not None:
                    w.lane_replies = self.ledger     # one lane ledger for every conversation (core/lanesync.py)
                w.start()
                self.workers[conv] = w
                log.info("conversation %s: chat worker started", conv)
            return w

    def put(self, msg):
        conv = msg.get("conv")
        self.used[conv] = time.time()
        self.worker(conv).put(msg)
        self.trim(keep=conv)

    def live(self, w):
        return bool(w.stream) or any(b.stream for b in w.brains())

    def close(self, conv, why):
        w = self.workers.get(conv)
        if not w:
            return
        log.info("conversation %s: %s, Claude process closed (resumed on its next message)", conv, why)
        w.drop_stream()
        for b in w.brains():
            if b.stream and not b.busy():
                b.stop()

    def trim(self, keep=None):
        idle = [c for c, w in list(self.workers.items()) if c != keep and self.live(w) and w.idle()]
        idle.sort(key=lambda c: self.used.get(c, 0))
        for c in idle[:max(0, len(idle) - MAX_LIVE)]:
            self.close(c, f"more than {MAX_LIVE} idle conversations open")

    def tick(self):
        now = time.time()
        for c, w in list(self.workers.items()):
            if self.live(w) and w.idle() and now - self.used.get(c, 0) > IDLE_S:
                self.close(c, f"idle {now - self.used.get(c, 0):.0f} s")
        self.trim()

    def purge(self, conv):
        """An archived conversation deleted for good: its process, its sessions and its memory mark go too."""
        self.close(conv, "deleted")
        self.workers.pop(conv, None)
        with self.sessions.lock:
            gone = [k for k in self.sessions.data if k == conv or k.startswith(conv + "#")]
            for key in gone:
                self.sessions.data.pop(key, None)
            if gone:
                write_json(SESSION_FILE, self.sessions.data)
        try:
            memsync.forget(conv)
        except Exception:
            log.exception("memsync forget failed")

    def run(self):
        # A conversation with messages kept while the network was down gets its worker back at once (it replays them).
        try:
            for c in convs.Store().all():
                if c["id"] != convs.HOME and backlog.waiting(c["id"]):
                    self.used[c["id"]] = time.time()
                    self.worker(c["id"])
        except Exception:
            log.exception("conversation backlog check failed")
        while True:
            time.sleep(TICK_S)
            try:
                self.tick()
            except Exception:
                log.exception("conversation hub tick failed")

    def start(self):
        threading.Thread(target=self.run, name="conv-hub", daemon=True).start()
        return self
