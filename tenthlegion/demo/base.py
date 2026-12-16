# SPDX-License-Identifier: MIT
"""The demo Base process: link/base.py with its own keys, its own page (app.py) and nobody to ask for approval.

Started by democtl.py with TENTHLEGION_HOME at the demo's own folder; refuses to run anywhere else.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parent.parent
if str(TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(TENTHLEGION))
from core import home as jvhome  # noqa: E402
from demo.app import Demo  # noqa: E402 (puts tenthlegion/vendor and tenthlegion/web on sys.path)
from link import base as linkbase, crypto  # noqa: E402
from link.store import Store  # noqa: E402

from aiohttp import web  # noqa: E402

log = logging.getLogger("demo")
MARK = "demo.json"              # written by democtl: this folder is a demo's, not a person's
TOKEN_DAYS = 365                # one code for a whole review period: it is printed in the review notes and built into the app
DEVICES_MAX = 100
IDLE_S = 30 * 86400             # a reviewer's device unused this long is removed


class DemoStore(Store):
    """One long-lived pairing code that many devices use, instead of a five-minute one per device."""

    def live_token(self, now=None, waiting=()) -> dict:
        return super().live_token(now, waiting, ttl=TOKEN_DAYS * 86400)

    def retire_token(self, tid: str):
        """Kept: the next reviewer pairs with the same code (democtl `payload --new` replaces it)."""


class Sessions:
    """A device's page session is valid exactly while the device is paired; nothing is stored beside link.json."""

    def __init__(self, store: Store):
        self.store, self.demo = store, None

    def new(self, label: str) -> str:
        return crypto.b64u(os.urandom(24))

    def end(self, token: str):
        if token and self.demo:
            self.demo.forget(token)

    def valid(self, token: str) -> bool:
        return bool(token) and any(d.get("session") == token for d in self.store.read()["devices"].values())


class Quiet:
    """No notification of any kind leaves a demo."""

    def add(self, item):
        pass

    def status(self):
        return {"off": "demo"}

    async def flush(self):
        return self.status()

    async def run(self):
        await asyncio.Event().wait()


class DemoBase(linkbase.Base):
    def __init__(self, cfg: dict, store: Store = None):
        store = store or DemoStore()
        sessions = Sessions(store)
        super().__init__({"relay": cfg.get("relay"), "port": cfg.get("port") or 0}, store, sessions)
        self.notifier = Quiet()
        self.demo = sessions.demo = Demo(sessions.valid, self.blackout, float(cfg.get("pace") or 1.0))
        self.away = {}                  # device id -> until when the demo plays an unreachable Mac for it

    def blackout(self, token: str, secs: float):
        dev = next((d["dev"] for d in self.store.read()["devices"].values() if d.get("session") == token), None)
        if dev:
            self.away[dev] = time.time() + secs
            self.cancel_device(dev)

    def dark(self, dev) -> bool:
        return self.away.get(dev, 0) > time.time()

    async def on_msg(self, f: dict):
        if self.dark(f.get("from")):
            return
        await super().on_msg(f)

    async def to_device(self, dev: str, payload: dict) -> bool:
        return False if self.dark(dev) else await super().to_device(dev, payload)

    async def on_pair_req(self, f: dict):
        await super().on_pair_req(f)
        if f.get("sid") in self.pending:
            await self.prune(DEVICES_MAX - 1)
            out = await self.approve(f["sid"])
            log.info("demo device %s let in: %s", out.get("dev"), out.get("ok"))

    async def prune(self, keep: int):
        """Devices idle for a month, and the longest-unused ones beyond KEEP, make room."""
        used = lambda d: d.get("last_seen") or d["paired"]
        rows = sorted(self.store.read()["devices"].values(), key=used)
        old = [d for d in rows if used(d) < time.time() - IDLE_S]
        for d in old + [d for d in rows if d not in old][:max(0, len(rows) - len(old) - keep)]:
            if d["dev"] not in self.online or len(rows) > keep:
                await self.revoke(d["dev"])

    async def watch_replies(self):
        await asyncio.Event().wait()

    async def push(self, *a, **k) -> list:
        return []

    async def run(self):
        runner = web.AppRunner(self.demo.app(), access_log=None, shutdown_timeout=1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", int(self.cfg.get("port") or 0))
        await site.start()
        self.local = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        log.info("demo page on %s", self.local)
        try:
            await super().run()
        finally:
            await runner.cleanup()


def main():
    home = jvhome.root()
    if not home or not (home / MARK).is_file():
        sys.exit(f"demo: TENTHLEGION_HOME must be the demo's own folder (it holds {MARK}); use ./tenthlegionctl demo start")
    os.environ.pop("TENTHLEGION_LINK_DIR", None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(DemoBase(linkbase.load_cfg()).run())


if __name__ == "__main__":
    main()
