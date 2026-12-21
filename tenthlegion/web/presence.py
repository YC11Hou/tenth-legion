# SPDX-License-Identifier: MIT
"""Which Tenth Legion pages are in front right now (visible and focused): desktop web, TenthLegion.app, phone web, the iPhone app.

Pages report through POST /api/presence (static/js/presence.js); the Base asks GET /api/presence before a phone
notification and holds it back only on the device whose page is in front (tenthlegion/link/notify.py; the user: per device, like WeChat). Each page carries its device: `dev` (a paired app's id), `sess` (the browser's
session digest, the key its Web Push subscription is kept under) and `who` (iPhone / iPad / Mac from the UA). Memory only:
a report older than TTL_S counts as not in front, so a page that died or was suspended never blocks notifications.
"""
import threading
import time

TTL_S = 45          # pages re-report every 20 s while in front
MAX_PAGES = 64


class Presence:
    def __init__(self, ttl: float = TTL_S, clock=time.time):
        self.ttl, self.clock = ttl, clock
        self.pages = {}
        self.lock = threading.Lock()

    def report(self, page: str, front: bool, conv: str = "", form: str = "", who: str = "", dev: str = "", sess: str = "") -> None:
        page = str(page or "")[:64]
        if not page:
            return
        with self.lock:
            self.pages[page] = {"front": bool(front), "conv": str(conv or "home")[:64], "form": str(form or "")[:24],
                                "who": str(who or "")[:40], "dev": str(dev or "")[:40], "sess": str(sess or "")[:24],
                                "at": self.clock()}
            if len(self.pages) > MAX_PAGES:
                for k in sorted(self.pages, key=lambda k: self.pages[k]["at"])[:len(self.pages) - MAX_PAGES]:
                    del self.pages[k]

    def front(self) -> list:
        """Pages in front now, each with its conversation, form and seconds since its last report."""
        now = self.clock()
        with self.lock:
            return [{"conv": p["conv"], "form": p["form"], "who": p["who"], "dev": p["dev"], "sess": p["sess"],
                     "age": round(now - p["at"], 1)}
                    for p in self.pages.values() if p["front"] and now - p["at"] <= self.ttl]
