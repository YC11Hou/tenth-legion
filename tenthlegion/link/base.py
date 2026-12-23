# SPDX-License-Identifier: MIT
"""The Base connector (design 3, PROTOCOL.md 3-6): one outbound socket to the relay, pairing, per-device web sessions,
request forwarding to the local web page, revocation, and push for new replies.

Runs as its own launchd agent (ai.tenthlegion.link, `tenthlegionctl link start`) on the service interpreter, so a fault here
never takes the Tenth Legion service down and the service needs no change. Control: unix socket state/link/link.sock.
"""
import asyncio
import json
import logging
import os
import sys
import time
import zlib
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parent.parent
if str(TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(TENTHLEGION))

from core import home as jvhome, i18n  # noqa: E402 (data root, interface language)
from link import crypto  # noqa: E402
from link.apns import Apns  # noqa: E402
from link.appnotice import AppNotice  # noqa: E402
from link.notify import Notifier  # noqa: E402
from link.store import PENDING_TTL, Store  # noqa: E402

import aiohttp  # noqa: E402 (tenthlegion/vendor, put on sys.path by link.crypto)

log = logging.getLogger("link")
PING_S = 30
PONG_LOST_S = 3 * PING_S + 5   # no pong this long: the socket is half dead (relay closed it, NAT dropped it)
PROBE_S = 120                  # how often each ingress is checked (HTTPS GET /v1/status), so a stopped one is never handed out
PROBE_TIMEOUT_S = 6
PROBE_TRIES, PROBE_AGAIN_S = 3, 3  # an ingress is down only after this many failures in a row, this far apart
BODY_CAP = 64 * 1024 * 1024
CHUNK = 24 * 1024              # one whole message must reach a slow phone well within the 4 s its probe waits (12/15)
SSE_LINE_CAP = 4 * 1024 * 1024 # one event of the page's stream; the agent panel's alone passes 128 KB on a busy day
WINDOW, WINDOW_MAX = 48 * 1024, 1024 * 1024    # response bytes on their way to a device that reports `got` (PROTOCOL.md 5.2)
WINDOW_FAST, WINDOW_SLOW = 0.25, 0.5           # s a piece waited beyond the path's own round trip: grow below, shrink above
GOT_LOST_S = 30                                # nothing reported this long: that response is given up with an error
SIDE_RETRY_S = 5               # a side task that failed starts again after this long
RELOAD_EVERY_S, RELOAD_SETTLE_S = 15, 20   # own code checked this often; a change goes live once untouched this long


class CodeWatch:
    """The connector's own code reloader. `tenthlegionctl redeploy` and the merge queue restart only the Tenth Legion service, never
 this launchd agent, so a merged change to tenthlegion/link/ stayed off until a hand restart (2026-12-21: notify.py per-device
 rules live on main the connector still on 12/17 code). Its loaded tenthlegion/link/*.py that changed, sit committed,
 rest RELOAD_SETTLE_S and import cleanly, with no request or upload in flight, end the process; launchd's KeepAlive starts
 it again on the new code. Broken or uncommitted code is left alone (logged once)."""

    def __init__(self, clock=time.time, files=None, committed=None, imports=None):
        self.clock = clock
        self.files = files or self.loaded
        self.committed = committed or self.git_clean
        self.imports = imports or self.import_ok
        self.seen = self.stamp()
        self.told = set()

    @staticmethod
    def loaded() -> list:
        root = str(TENTHLEGION / "link") + os.sep      # its own modules only: core/ changes many times a day and is not its code
        return sorted({f for m in list(sys.modules.values()) for f in [getattr(m, "__file__", None) or ""]
                       if f.startswith(root) and f.endswith(".py")})

    def stamp(self) -> dict:
        out = {}
        for f in self.files():
            try:
                out[f] = os.stat(f).st_mtime
            except OSError:
                pass
        return out

    @staticmethod
    def git_clean(paths) -> bool:
        import subprocess
        r = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "--", *paths], cwd=str(TENTHLEGION.parent),
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0 and not r.stdout.strip()

    @staticmethod
    def import_ok() -> bool:
        import subprocess
        r = subprocess.run([sys.executable, "-c", "import link.base"], cwd=str(TENTHLEGION), capture_output=True, text=True, timeout=60)
        return r.returncode == 0

    def due(self, busy=False) -> list:
        """The changed files when the connector should restart now, else []."""
        now, changed = self.clock(), []
        for f, mt in self.stamp().items():
            if mt != self.seen.get(f):
                changed.append((f, mt))
        if not changed or busy or any(now - mt < RELOAD_SETTLE_S for _, mt in changed):
            return []
        paths = [f for f, _ in changed]
        key = tuple(sorted(f"{f}@{mt}" for f, mt in changed))
        if not self.committed(paths) or not self.imports():
            if key not in self.told:
                self.told.add(key)
                log.info("code changed but not reloaded (uncommitted or does not import): %s", paths)
            return []
        return paths



class Window:
    """Keeps at most `size` bytes of one response on their way to the device, so a chat message or a receipt sent
 meanwhile waits behind a fraction of a second of file, never behind a whole one."""

    def __init__(self):
        self.size, self.sent, self.got, self.times, self.more = WINDOW, 0, 0, [], asyncio.Event()
        self.lost = False           # the relay socket carrying unreported bytes is gone
        self.trip = None            # the shortest time from sending a piece to its `got`: the path itself, no queue

    def arrived(self, n: int):
        now, self.got = time.monotonic(), max(self.got, n)
        took = None
        while self.times and self.times[0][0] <= self.got:
            took = now - self.times.pop(0)[1]
        if took is not None:
            self.trip = took if self.trip is None else min(self.trip, took)
            queued = took - self.trip
            self.size = min(WINDOW_MAX, self.size + CHUNK) if queued < WINDOW_FAST else \
                max(CHUNK, self.size - CHUNK) if queued > WINDOW_SLOW else self.size
        self.more.set()

    def dropped(self):
        if self.got < self.sent:
            self.lost = True
            self.more.set()

    async def room(self, n: int):
        while self.lost or self.sent and self.sent + n - self.got > self.size:
            if self.lost:
                raise ConnectionError("pieces lost with the relay socket")
            self.more.clear()
            await asyncio.wait_for(self.more.wait(), GOT_LOST_S)
        self.sent += n
        self.times.append((self.sent, time.monotonic()))


class FileLog:
    """One link.log line per file a device fetched (path with its signature cut, status, bytes sent of the length,
 ms, outcome), so a phone's "the PDF won't open" can be read back from the Base."""

    def __init__(self, dev: str, path: str):
        self.dev, self.t0, self.status, self.length, self.bytes, self.closed = dev, time.monotonic(), None, None, 0, False
        base, _, query = path.partition("?")
        keep = [q for q in query.split("&") if q and not q.startswith("sig=")]
        self.path = base + ("?" + "&".join(keep) if keep else "")

    def head(self, status, length):
        self.status, self.length = status, length

    def sent(self, n: int):
        self.bytes += n

    def done(self, outcome: str):
        if self.closed:
            return
        self.closed = True
        log.info("file %s dev=%s status=%s bytes=%d/%s ms=%d %s", self.path, self.dev, self.status, self.bytes,
                 self.length or "?", (time.monotonic() - self.t0) * 1000, outcome)


DROP_REQ = {"origin", "host", "cookie", "content-length", "connection", "accept-encoding", "referer", "x-link-accept"}
DROP_RES = {"set-cookie", "content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive"}
DEFLATE_MIN, DEFLATE_MAX = 1024, 8 << 20
DEFLATE_TYPES = ("text/", "application/javascript", "application/json", "image/svg+xml", "application/x-javascript")


def deflatable(asked: bool, status: int, headers) -> bool:
    """Compress this response for the device (PROTOCOL.md 5.1): it asked, a 200 text-like file of known size, not a stream."""
    ctype = (headers.get("Content-Type") or "").lower()
    try:
        size = int(headers.get("Content-Length") or -1)
    except ValueError:
        return False
    return (asked and status == 200 and not headers.get("Content-Encoding") and ctype.startswith(DEFLATE_TYPES)
            and "text/event-stream" not in ctype and DEFLATE_MIN <= size <= DEFLATE_MAX)


def deflate(data: bytes) -> bytes:
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


async def stream_lines(content, cap: int = None):
    """Lines of a response body without aiohttp's 128 KB line limit (12/15: one long `jobs` event raised LineTooLong
 and ended the Base 260 times); a line over `cap` is dropped and logged, the ones after it still arrive."""
    cap = cap or SSE_LINE_CAP
    buf, dropped = bytearray(), 0
    async for data in content.iter_any():
        *ended, rest = data.split(b"\n")
        for i, part in enumerate(ended + [rest]):
            if dropped or len(buf) + len(part) > cap:
                dropped += len(buf) + len(part)
                buf.clear()
            else:
                buf += part
            if i == len(ended):
                break
            if dropped:
                log.warning("event stream: skipped a line of %d bytes (cap %d)", dropped, cap)
                dropped = 0
            else:
                yield bytes(buf)
                buf.clear()


async def aiter_list(items):
    for item in items:
        yield item


def load_cfg() -> dict:
    try:
        cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    link = dict(cfg.get("link") or {})
    link.setdefault("port", int((cfg.get("web") or {}).get("port", 8787)))
    link.setdefault("reload", True)     # the live connector reloads its own code (CodeWatch); a Base built in a test does not
    return link


class WebSessions:
    """One web session per device (design 4.1): ended when the device is removed."""

    def __init__(self, state_web: Path):
        self.state_web = state_web

    def _auth(self):
        from web.auth import Auth
        return Auth(self.state_web, rp_id="localhost", origin="http://127.0.0.1")

    def new(self, label: str) -> str:
        return self._auth().new_session(label=label)

    def end(self, token: str):
        if token:
            self._auth().end_session(token)

    def valid(self, token: str) -> bool:
        return self._auth().check(token)


class Base:
    def __init__(self, cfg: dict, store: Store = None, sessions: WebSessions = None):
        self.cfg = cfg
        self.store = store or Store()
        self.sessions = sessions or WebSessions(jvhome.own_state("web"))
        self.apns = Apns(cfg.get("apns") or {})
        self.local = f"http://127.0.0.1:{cfg.get('port', 8787)}"
        self.ws = None
        self.state = "off" if not cfg.get("relay") else "connecting"
        self.online = set()          # device ids the relay says are connected
        self.foreground = set()      # device ids with the app in front
        self.pending = {}            # sid -> pairing request waiting for Allow
        self.pong_at = 0.0           # when the relay socket last brought anything
        self.relay_at = 0            # which ingress of relays the Base is using
        self.down = set()            # ingresses whose last status probe failed (e.g. a parked ingress)
        self.inflight = {}           # (dev, id) -> forwarding task
        self.windows = {}            # (dev, id) -> Window of a response whose device reports what arrived
        self.uploads = {}            # (dev, id) -> request waiting for its streamed body
        self.cut = set()             # (dev, id) whose response lost pieces while the relay was down: ended on reconnect
        self.http = None
        self.pushed = []             # (time, dev, kind, ok, detail) for status and tests
        self.appnotice = AppNotice(self, self.store.root)       # the app's own notifications without APNs
        self.notifier = Notifier(cfg.get("notify") or {}, self, self.store.root)   # APNs or the iMessage bridge

    # ------------------------------------------------------------ relay connection

    def relays(self) -> list:
        """Every ingress to the one relay, preferred first: `relay` plus `relays` (PROTOCOL.md 5, op relays)."""
        out = []
        for r in [self.cfg.get("relay")] + list(self.cfg.get("relays") or []):
            if r and r not in out:
                out.append(r)
        return out

    def device_relays(self) -> list:
        """The list devices get: the configured order (`relay` first), only ingresses that answer their status probe
. Never the Base's own current ingress
 first: what this Mac reaches says nothing of the phone's network; one lost connect at left the
 Base on workers.dev and every phone cold start from 21:35 waited 6 s on it (7.2-7.8 s). All down: the whole list."""
        urls = self.relays()
        live = [u for u in urls if u not in self.down]
        return live or urls

    @staticmethod
    def status_url(relay: str, hid: str) -> str:
        base = relay.rstrip("/")
        base = "https://" + base[6:] if base.startswith("wss://") else "http://" + base[5:] if base.startswith("ws://") else base
        return f"{base}/v1/status/{hid}"

    async def probe_relays(self) -> bool:
        """One status GET per ingress; returns whether the set of down ingresses changed."""
        hid = self.store.host_id()

        # One lost GET took the preferred ingress off every phone's list for 2 min while the Base's own socket ran through
        # it, leaving only the one some networks block: tried again, and never the one in use.
        async def one(u):
            for n in range(PROBE_TRIES):
                if n:
                    await asyncio.sleep(PROBE_AGAIN_S)
                try:
                    async with self.http.get(self.status_url(u, hid), timeout=aiohttp.ClientTimeout(total=PROBE_TIMEOUT_S)) as r:
                        if r.status < 500:
                            return True
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
                    pass
                if self.state == "connected" and urls[self.relay_at % len(urls)] == u and time.time() - self.pong_at < PING_S + 10:
                    return True
            return False
        urls = self.relays()
        oks = await asyncio.gather(*(one(u) for u in urls))
        down = {u for u, ok in zip(urls, oks) if not ok}
        changed, self.down = down != self.down, down
        if changed:
            log.info("relay ingress down: %s", ", ".join(sorted(down)) or "none")
        return changed

    async def watch_relays(self):
        """Keeps `down` current and hands online devices the new list the moment it changes."""
        while True:
            try:
                if await self.probe_relays():
                    for dev in list(self.online):
                        await self.to_device(dev, {"op": "relays", "urls": self.device_relays()})
            except Exception as e:      # a probe bug must never stop the Base
                log.warning("relay probe: %s", e)
            await asyncio.sleep(PROBE_S)

    def relay_url(self, role="host") -> str:
        urls = self.relays()
        return urls[self.relay_at % len(urls)].rstrip("/") + f"/v1/{role}/{self.store.host_id()}"

    async def run(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10))
        tasks = [asyncio.ensure_future(self.side("control socket", self.control_server))]
        if self.cfg.get("relay"):
            tasks.append(asyncio.ensure_future(self.relay_loop()))
            tasks.append(asyncio.ensure_future(self.side("event stream", self.watch_replies)))
            tasks.append(asyncio.ensure_future(self.side("notifier", self.notifier.run)))
            if len(self.relays()) > 1:
                tasks.append(asyncio.ensure_future(self.side("relay probe", self.watch_relays)))
        if self.cfg.get("reload"):
            tasks.append(asyncio.ensure_future(self.side("code reload", self.watch_code)))
        try:
            await asyncio.gather(*tasks)
        finally:
            await self.http.close()

    async def watch_code(self):
        """Restart on new committed code of the connector (CodeWatch); launchd KeepAlive brings it back at once."""
        watch = CodeWatch()
        while True:
            await asyncio.sleep(RELOAD_EVERY_S)
            busy = bool(self.inflight or self.uploads or self.notifier.batch)
            paths = await asyncio.get_running_loop().run_in_executor(None, watch.due, busy)
            if paths:
                log.warning("own code changed, restarting to load it: %s", [os.path.relpath(p, TENTHLEGION) for p in paths])
                logging.shutdown()
                os._exit(0)

    @staticmethod
    async def side(name: str, start):
        """Runs a task beside the relay connection: whatever it raises is logged and it starts again, the socket stays up."""
        while True:
            try:
                await start()
                log.warning("%s ended, starting it again", name)
            except Exception:
                log.exception("%s failed, starting it again in %ss", name, SIDE_RETRY_S)
            await asyncio.sleep(SIDE_RETRY_S)

    async def relay_loop(self):
        delay = 1
        while True:
            self.state = "connecting"
            try:
                await self.connect_once()
                delay = 1
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, crypto.LinkError) as e:
                log.warning("relay: %s", e)
                if len(self.relays()) > 1:
                    self.relay_at += 1
                    urls = self.relays()
                    for _ in urls:              # skip an ingress the probe found down, unless every one is
                        if urls[self.relay_at % len(urls)] not in self.down or len(self.down) >= len(urls):
                            break
                        self.relay_at += 1
                    log.info("relay: trying %s next", self.relays()[self.relay_at % len(self.relays())])
            self.ws, self.state, self.online = None, "connecting", set()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def connect_once(self):
        async with self.http.ws_connect(self.relay_url(), heartbeat=None, max_msg_size=2 * 1024 * 1024) as ws:
            first = await ws.receive_json(timeout=15)
            if first.get("t") != "challenge":
                raise crypto.LinkError("no challenge")
            key, hid = self.store.host_key(), self.store.host_id()
            sig = crypto.sign(key, crypto.relay_challenge_msg("host", hid, first["n"]))
            await ws.send_json({"t": "auth", "pub": crypto.b64u(self.store.host_pub()), "sig": crypto.b64u(sig)})
            ready = await ws.receive_json(timeout=15)
            if ready.get("t") != "ready":
                raise crypto.LinkError(f"auth refused: {ready}")
            self.ws, self.state, self.online = ws, "connected", set(ready.get("devices") or [])
            log.info("relay connected as %s, %d device(s) online, %s queued", hid, len(self.online), ready.get("mail"))
            await self.send_relay({"t": "revoked", "list": self.store.revocation_doc()})
            await self.send_push_tokens()
            await self.end_cut()
            for w in list(self.windows.values()):  # what was on its way went with the old socket: ended now, asked again
                w.dropped()
            for dev in list(self.online):          # a switch of ingress reaches the phones now, not at their next hello
                await self.to_device(dev, {"op": "relays", "urls": self.device_relays()})
            self.pong_at = time.time()
            pinger = asyncio.ensure_future(self.ping(ws))
            try:
                async for m in ws:
                    if m.type == aiohttp.WSMsgType.TEXT and m.data == "pong":
                        self.pong_at = time.time()
                    elif m.type == aiohttp.WSMsgType.TEXT:
                        self.pong_at = time.time()
                        await self.on_frame(json.loads(m.data))
                    elif m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                        break
            finally:
                pinger.cancel()
            log.warning("relay closed: %s", ws.close_code)

    async def ping(self, ws):
        while not ws.closed:
            if time.time() - self.pong_at > PONG_LOST_S:
                log.warning("relay silent for %ds, reconnecting", int(time.time() - self.pong_at))
                await ws.close()
                return
            try:
                await ws.send_str("ping")
            except (ConnectionError, RuntimeError):
                await ws.close()
                return
            await asyncio.sleep(PING_S)

    async def send_relay(self, frame: dict) -> bool:
        if not self.ws or self.ws.closed:
            return False
        try:
            await self.ws.send_str(json.dumps(frame, ensure_ascii=False, separators=(",", ":")))
        except (ConnectionError, RuntimeError):
            return False
        return True

    async def send_push_tokens(self):
        toks = [{"dev": d["dev"], "token": d["push"]["token"], "env": d["push"]["env"]}
                for d in self.store.read()["devices"].values() if d.get("push")]
        await self.send_relay({"t": "push", "tokens": toks})

    async def to_device(self, dev: str, payload: dict) -> bool:
        d = self.store.device(dev)
        if not d:
            return False
        box = crypto.seal_json(self.store.host_key(), crypto.unb64u(d["kpub"]), payload)
        return await self.send_relay({"t": "msg", "to": dev, "d": box})

    # ------------------------------------------------------------ frames from the relay

    async def on_frame(self, f: dict):
        t = f.get("t")
        if t == "msg":
            await self.on_msg(f)
        elif t == "presence":
            log.info("device %s %s", f.get("dev"), "online" if f.get("online") else "offline")
            (self.online.add if f.get("online") else self.online.discard)(f.get("dev"))
            # kept on disk for phoneguard / autoupdate: never kill or reinstall the app while he is in it
            self.store.touch(f.get("dev") or "", online=bool(f.get("online")), **({} if f.get("online") else {"fg": False}))
            if f.get("online"):
                await self.end_cut()
            else:
                self.foreground.discard(f.get("dev"))
                self.cancel_device(f.get("dev"))
        elif t == "pair_req":
            await self.on_pair_req(f)

    async def on_msg(self, f: dict):
        dev = f.get("from")
        d = self.store.device(dev or "")
        if f.get("id") is not None:
            await self.send_relay({"t": "ack", "id": f["id"]})
        if not d:
            return
        try:
            p = crypto.open_json(self.store.host_key(), crypto.unb64u(d["kpub"]), f.get("d", ""))
        except crypto.LinkError:
            log.warning("undecryptable message from %s", dev)
            return
        op = p.get("op")
        if op == "got":             # one per piece: no write to disk
            return self.on_got(dev, p)
        self.store.touch(dev, last_seen=int(time.time()))
        if op == "req":
            self.start_request(dev, d, p)
        elif op == "bchunk":
            up = self.uploads.get((dev, p.get("id")))
            if up is not None:
                up["body"] += crypto.unb64u(p.get("data", ""))
                if len(up["body"]) > BODY_CAP:
                    self.uploads.pop((dev, p.get("id")), None)
                    await self.to_device(dev, {"op": "end", "id": p.get("id"), "error": "body too large"})
        elif op == "bend":
            up = self.uploads.pop((dev, p.get("id")), None)
            if up is not None:
                self.spawn(dev, d, up["req"], bytes(up["body"]))
        elif op == "cancel":
            task = self.inflight.pop((dev, p.get("id")), None)
            if task:
                task.cancel()
        elif op in ("hello", "fg"):
            on = p.get("fg") if op == "hello" else p.get("on")
            (self.foreground.add if on else self.foreground.discard)(dev)
            self.store.touch(dev, fg=bool(on), fg_at=int(time.time()))
            if op == "hello":
                self.store.touch(dev, app=str(p.get("app") or "")[:40] or None, local=p.get("local") is True)
                await self.to_device(dev, {"op": "relays", "urls": self.device_relays()})
                if p.get("local") is True:
                    await self.to_device(dev, {"op": "keepalive", "on": self.notifier.local_on()})
        elif op == "notified":
            self.appnotice.notified(dev, p)
        elif op == "alive":
            self.appnotice.alive(dev, p)
        elif op == "leave":   # the device unpaired itself (App Review 5.1.1(v)): the Base forgets it too, same as a revoke
            log.info("device %s left (unpaired on the device)", dev)
            await self.revoke(dev)
        elif op == "push":
            tok = str(p.get("token") or "")
            if tok and all(c in "0123456789abcdefABCDEF" for c in tok):
                env = "sandbox" if p.get("env") == "sandbox" else "production"
                self.store.touch(dev, push={"token": tok.lower(), "env": env, "topic": p.get("topic")})
                await self.send_push_tokens()

    # ------------------------------------------------------------ forwarding (PROTOCOL.md 5)

    def on_got(self, dev: str, p: dict):
        w = self.windows.get((dev, p.get("id")))
        if w:
            w.arrived(int(p.get("n") or 0))

    def start_request(self, dev: str, d: dict, p: dict):
        if p.get("stream"):
            self.uploads[(dev, p.get("id"))] = {"req": p, "body": bytearray()}
            return
        self.spawn(dev, d, p, crypto.unb64u(p["body"]) if p.get("body") else None)

    def spawn(self, dev, d, p, body):
        key = (dev, p.get("id"))
        task = asyncio.ensure_future(self.forward(dev, d, p, body))
        self.inflight[key] = task
        task.add_done_callback(lambda _t: self.inflight.pop(key, None) if self.inflight.get(key) is _t else None)

    async def forward(self, dev: str, d: dict, p: dict, body):
        rid, path = p.get("id"), str(p.get("path") or "/")
        if not path.startswith("/") or path.startswith("//"):
            await self.to_device(dev, {"op": "end", "id": rid, "error": "bad path"})
            return
        asked = any(k.lower() == "x-link-accept" and "deflate" in str(v).lower() for k, v in (p.get("headers") or {}).items())
        headers = {k: v for k, v in (p.get("headers") or {}).items() if k.lower() not in DROP_REQ}
        headers["Accept-Encoding"] = "identity"     # else the page packs it, aiohttp unpacks it and the phone gets it whole
        cookies = {"jv_session": d.get("session") or ""}
        # one line per file a phone opens and per write it sends (a chat post whose answer never reached the phone)
        window = self.windows[(dev, rid)] = Window() if p.get("ack") else None
        seen = FileLog(dev, path) if path.startswith("/api/media/") or str(p.get("method") or "GET").upper() != "GET" else None
        try:
            async with self.http.request(str(p.get("method") or "GET").upper(), self.local + path, data=body,
                                         headers=headers, cookies=cookies, allow_redirects=False,
                                         timeout=aiohttp.ClientTimeout(total=None, sock_connect=5)) as r:
                head = {k: v for k, v in r.headers.items() if k.lower() not in DROP_RES}
                if r.headers.get("Content-Length") and not r.headers.get("Content-Encoding"):
                    head["X-Link-Length"] = r.headers["Content-Length"]     # the bytes the device will get: its progress
                seen and seen.head(r.status, r.headers.get("Content-Length"))
                packed = None
                if deflatable(asked, r.status, r.headers):
                    packed = await asyncio.get_running_loop().run_in_executor(None, deflate, await r.read())
                    head["X-Link-Encoding"], head["X-Link-Length"] = "deflate", str(len(packed))
                if not await self.to_device(dev, {"op": "res", "id": rid, "status": r.status, "headers": head}):
                    seen and seen.done("device gone")
                    return self.cut.add((dev, rid))
                pieces = (packed[i:i + CHUNK] for i in range(0, len(packed), CHUNK)) if packed is not None else None
                async for piece in (aiter_list(pieces) if pieces is not None else r.content.iter_chunked(CHUNK)):
                    if window:
                        await window.room(len(piece))
                    if not await self.to_device(dev, {"op": "chunk", "id": rid, "data": crypto.b64u(piece)}):
                        seen and seen.done("device gone")
                        return self.cut.add((dev, rid))     # a gap in an event stream loses replies: end it, the page resyncs
                    seen and seen.sent(len(piece))
            await self.to_device(dev, {"op": "end", "id": rid})
            seen and seen.done("ok")
        except asyncio.CancelledError:
            seen and seen.done("cancelled (device stopped it or went away)")
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            seen and seen.done(f"local: {type(e).__name__}")
            if not await self.to_device(dev, {"op": "end", "id": rid, "error": f"local: {type(e).__name__}"}):
                self.cut.add((dev, rid))
        finally:
            self.windows.pop((dev, rid), None)

    async def end_cut(self):
        """After a relay drop: end every response that lost pieces, so the page reopens its event stream and reloads the chat."""
        for dev, rid in sorted(self.cut, key=str):
            if dev in self.online and await self.to_device(dev, {"op": "end", "id": rid, "error": "relay reconnected"}):
                self.cut.discard((dev, rid))

    def cancel_device(self, dev):
        for key in [k for k in self.inflight if k[0] == dev]:
            self.inflight.pop(key).cancel()

    # ------------------------------------------------------------ pairing (PROTOCOL.md 4)

    def waiting_tokens(self):
        return {p["token_id"] for p in self.pending.values()}

    async def on_pair_req(self, f: dict):
        sid = f.get("sid")
        try:
            spub, kpub, proof = (crypto.unb64u(f[k]) for k in ("spub", "kpub", "proof"))
            crypto.pub_from_raw(spub), crypto.pub_from_raw(kpub)
        except (KeyError, ValueError, crypto.LinkError):
            await self.send_relay({"t": "pair_no", "sid": sid, "why": "bad request"})
            return
        tok = self.store.token_for_proof(spub, kpub, proof, waiting=self.waiting_tokens())
        if not tok:
            await self.send_relay({"t": "pair_no", "sid": sid, "why": "code expired"})
            return
        self.expire_pending()
        self.pending[sid] = {"sid": sid, "spub": spub, "kpub": kpub, "token_id": tok["id"],
                             "name": str(f.get("name") or i18n.t("server.link.device"))[:60], "model": str(f.get("model") or "")[:60],
                             "code": crypto.pair_code(crypto.unb64u(tok["token"]), self.store.host_pub(), spub, kpub),
                             "ts": int(time.time())}
        log.info("pairing request %s from %s, code %s", sid, self.pending[sid]["name"], self.pending[sid]["code"])

    def expire_pending(self):
        now = time.time()
        for sid in [s for s, p in self.pending.items() if now - p["ts"] > PENDING_TTL]:
            self.pending.pop(sid)

    async def approve(self, sid: str) -> dict:
        self.expire_pending()
        p = self.pending.pop(sid, None)
        if not p:
            return {"ok": False, "error": i18n.t("server.link.err.no_request")}
        dev = crypto.key_id(p["spub"])
        session = self.sessions.new(f"link:{dev}")
        cert = self.store.add_device(p["spub"], p["kpub"], p["name"], p["model"], session)
        self.store.retire_token(p["token_id"])
        await self.send_relay({"t": "revoked", "list": self.store.revocation_doc()})
        sent = await self.send_relay({"t": "pair_ok", "sid": sid, "cert": cert})
        return {"ok": sent, "dev": dev} if sent else {"ok": False, "error": i18n.t("server.link.err.relay_down"), "dev": dev}

    async def deny(self, sid: str) -> dict:
        if self.pending.pop(sid, None) is None:
            return {"ok": False, "error": i18n.t("server.link.err.no_request")}
        await self.send_relay({"t": "pair_no", "sid": sid, "why": "denied"})
        return {"ok": True}

    async def revoke(self, dev: str) -> dict:
        if not self.store.device(dev):
            return {"ok": False, "error": i18n.t("server.link.err.no_device")}
        await self.to_device(dev, {"op": "bye", "why": "removed"})
        gone, doc = self.store.revoke(dev)
        self.sessions.end((gone or {}).get("session"))
        self.cancel_device(dev)
        await self.send_relay({"t": "revoked", "list": doc})
        await self.send_push_tokens()
        return {"ok": True}

    # ------------------------------------------------------------ push (PROTOCOL.md 6)

    async def push(self, kind: str, title: str, body: str, only=None, conv=None) -> list:
        """Push to every device with a token that is not looking at the app right now."""
        out = []
        for d in list(self.store.read()["devices"].values()):
            if not d.get("push") or d["dev"] in self.foreground or (only and d["dev"] not in only):
                continue
            payload = Apns.payload(self.store.host_key(), crypto.unb64u(d["kpub"]), kind, title, body, conv=conv)
            ok, status, reason = await asyncio.get_running_loop().run_in_executor(
                None, self.apns.send, d["push"]["token"], d["push"]["env"], payload)
            if status == 410 or reason in ("BadDeviceToken", "Unregistered"):
                self.store.touch(d["dev"], push=None)
            self.pushed = (self.pushed + [(int(time.time()), d["dev"], kind, ok, reason or status)])[-20:]
            out.append({"dev": d["dev"], "ok": ok, "status": status, "reason": reason})
        return out

    async def pages_front(self) -> list:
        """Tenth Legion pages in front on any device right now (GET /api/presence on the local page, web/presence.py)."""
        token = self.store.read().get("events_session")
        if not token or not self.http:
            return []
        async with self.http.get(self.local + "/api/presence", cookies={"jv_session": token},
                                 timeout=aiohttp.ClientTimeout(total=3)) as r:
            return (await r.json()).get("front") or [] if r.status == 200 else []

    async def watch_replies(self):
        """Follow the page's own event stream; new Tenth Legion messages → the notifier (one notification per batch)."""
        token = self.store.read().get("events_session")
        while True:
            try:
                if not token or not self.sessions.valid(token):
                    token = self.sessions.new("link:events")
                    with self.store.edit() as data:
                        data["events_session"] = token
                async with self.http.get(self.local + "/api/events", cookies={"jv_session": token},
                                         timeout=aiohttp.ClientTimeout(total=None, sock_read=90)) as r:
                    async for line in stream_lines(r.content):
                        item = reply_item(line)
                        if item:
                            self.notifier.add(item)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                log.info("event stream: %s", e)
            await asyncio.sleep(5)

    # ------------------------------------------------------------ control socket

    def status(self) -> dict:
        self.expire_pending()
        tok = self.store.live_token(waiting=self.waiting_tokens()) if self.cfg.get("relay") else None
        return {"ok": True, "host_id": self.store.host_id(), "relay": self.cfg.get("relay") or "",
                "relay_state": self.state, "devices_online": sorted(self.online),
                "relays_given": self.device_relays(), "relays_down": sorted(self.down),
                "pending": [{k: p[k] for k in ("sid", "name", "model", "code", "ts")} for p in self.pending.values()],
                "pair": self.pair_info(tok) if tok else None, "apns_missing": self.apns.ready(),
                "pushed": self.pushed[-5:], "notify": self.notifier.status()}

    def pair_info(self, tok: dict) -> dict:
        url = crypto.pair_url(self.cfg["relay"], self.store.host_pub(), crypto.unb64u(tok["token"]), tok["expires"])
        return {"url": url, "expires": tok["expires"]}

    async def command(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "status":
            return self.status()
        if cmd == "pair":
            if not self.cfg.get("relay"):
                return {"ok": False, "error": i18n.t("server.link.err.no_relay")}
            return dict(ok=True, **self.pair_info(self.store.live_token(waiting=self.waiting_tokens())))
        if cmd == "approve":
            return await self.approve(str(req.get("sid")))
        if cmd == "deny":
            return await self.deny(str(req.get("sid")))
        if cmd == "devices":
            return {"ok": True, "devices": self.store.public_devices(self.online)}
        if cmd == "revoke":
            return await self.revoke(str(req.get("dev")))
        if cmd == "push":
            return {"ok": True, "results": await self.push(str(req.get("kind") or "reply"), "Tenth Legion",
                                                             str(req.get("body") or i18n.t("server.link.push_test")), only=req.get("only"))}
        if cmd == "notify":
            self.notifier.add({"id": f"ctl-{time.time()}", "conv": "home", "text": str(req.get("body") or i18n.t("server.link.notify_test"))})
            return {"ok": True, "result": await self.notifier.flush()}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    async def control_server(self):
        path = self.store.root / "link.sock"
        if path.exists():
            path.unlink()

        async def serve(reader, writer):
            try:
                line = await asyncio.wait_for(reader.readline(), 10)
                try:
                    out = await self.command(json.loads(line or b"{}"))
                except ValueError:
                    out = {"ok": False, "error": "bad json"}
                writer.write((json.dumps(out, ensure_ascii=False) + "\n").encode())
                await writer.drain()
            except (asyncio.TimeoutError, ConnectionError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_unix_server(serve, path=str(path))
        os.chmod(path, 0o600)
        async with server:
            await server.serve_forever()


def reply_item(line: bytes):
    """The new Tenth Legion chat message (id, conv, text) in one SSE line, else None."""
    if not line.startswith(b"data: "):
        return None
    try:
        ev = json.loads(line[6:])
    except ValueError:
        return None
    item = ev.get("item") or {}
    if ev.get("type") != "chat" or item.get("role") != "tenthlegion" or not str(item.get("text") or "").strip():
        return None
    if item.get("nopush"):          # a command's own line: no banner on any device
        return None
    return {"id": str(item.get("id") or ""), "conv": item.get("conv") or ev.get("conv") or "home",
            "text": str(item["text"])}


def reply_event(line: bytes):
    """The text of a new Tenth Legion reply in one SSE line, else None."""
    item = reply_item(line)
    if not item:
        return None
    text = " ".join(item["text"].split())
    return text[:178] + "…" if len(text) > 180 else text


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(Base(load_cfg()).run())


if __name__ == "__main__":
    main()
