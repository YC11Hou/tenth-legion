# SPDX-License-Identifier: MIT
"""A reference Circle device in Python (PROTOCOL.md 3.2, 3.3, 5): pairs from a pair URL, then sends page requests.

Used by tests/32-link and by `python3 link/device.py probe <pair-url>` to check a live relay end to end without a phone.
Software keys only; the iPhone keeps its keys in the Secure Enclave (tenthlegion/web/linkkit).
"""
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from link import crypto  # noqa: E402

import aiohttp  # noqa: E402


def parse_pair_url(url: str) -> dict:
    u = urlparse(url)
    if u.scheme != "tenthlegion-pair" or u.netloc != "v1":
        raise crypto.LinkError("not a pair url")
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    host_pub = crypto.unb64u(q["k"])
    if crypto.key_id(host_pub) != q["h"]:
        raise crypto.LinkError("host id does not match key")
    return {"relay": unquote(q["r"]), "host": q["h"], "host_pub": host_pub, "token": crypto.unb64u(q["t"]),
            "expires": int(q["e"])}


class Device:
    def __init__(self, name="Probe", model="python"):
        self.sign_key, self.agree_key = crypto.new_key(), crypto.new_key()
        self.name, self.model = name, model
        self.cert = self.relay = self.host = self.host_pub = None
        self.code = None

    @property
    def spub(self):
        return crypto.pub_raw(self.sign_key)

    @property
    def kpub(self):
        return crypto.pub_raw(self.agree_key)

    @property
    def id(self):
        return crypto.key_id(self.spub)

    async def pair(self, http, url: str, timeout=60) -> dict:
        p = parse_pair_url(url)
        self.code = crypto.pair_code(p["token"], p["host_pub"], self.spub, self.kpub)
        proof = crypto.pair_proof(p["token"], p["host"], self.spub, self.kpub)
        async with http.ws_connect(f"{p['relay'].rstrip('/')}/v1/pair/{p['host']}") as ws:
            await ws.send_json({"t": "pair_req", "spub": crypto.b64u(self.spub), "kpub": crypto.b64u(self.kpub),
                                "name": self.name, "model": self.model, "proof": crypto.b64u(proof)})
            ans = await ws.receive_json(timeout=timeout)
        if ans.get("t") != "pair_ok":
            return ans
        body = crypto.read_doc(p["host_pub"], ans["cert"])
        if body["dev"] != self.id or body["host"] != p["host"]:
            raise crypto.LinkError("certificate is not for this device")
        self.cert, self.relay, self.host, self.host_pub = ans["cert"], p["relay"], p["host"], p["host_pub"]
        return ans

    async def connect(self, http):
        ws = await http.ws_connect(f"{self.relay.rstrip('/')}/v1/device/{self.host}", max_msg_size=2 * 1024 * 1024)
        chal = await ws.receive_json(timeout=10)
        sig = crypto.sign(self.sign_key, crypto.relay_challenge_msg("device", self.host, chal["n"]))
        await ws.send_json({"t": "auth", "cert": self.cert, "sig": crypto.b64u(sig)})
        ready = await ws.receive_json(timeout=10)
        if ready.get("t") != "ready":
            await ws.close()
            raise crypto.LinkError(f"refused: {ready}")
        return ws, ready

    async def send(self, ws, payload: dict):
        await ws.send_json({"t": "msg", "d": crypto.seal_json(self.agree_key, self.host_pub, payload)})

    def open(self, frame: dict) -> dict:
        return crypto.open_json(self.agree_key, self.host_pub, frame["d"])

    async def request(self, ws, rid: int, method: str, path: str, body: bytes = None, timeout=20):
        """One page request; returns (status, headers, body bytes, error)."""
        req = {"op": "req", "id": rid, "method": method, "path": path, "headers": {}}
        if body is not None:
            req["body"] = crypto.b64u(body)
        await self.send(ws, req)
        status, head, data = None, {}, b""
        while True:
            f = await ws.receive_json(timeout=timeout)
            if f.get("t") != "msg":
                continue
            p = self.open(f)
            if p.get("id") != rid:
                continue
            if p["op"] == "res":
                status, head = p["status"], p["headers"]
            elif p["op"] == "chunk":
                data += crypto.unb64u(p["data"])
            elif p["op"] == "end":
                return status, head, data, p.get("error")


async def probe(url: str):
    dev = Device()
    async with aiohttp.ClientSession() as http:
        task = asyncio.ensure_future(dev.pair(http, url, timeout=300))
        await asyncio.sleep(0.5)
        print("confirmation code", dev.code, "→ approve on the Mac (menu bar or tenthlegionctl link approve <sid>)", flush=True)
        ans = await task
        print("pair:", ans.get("t"))
        if ans.get("t") != "pair_ok":
            return 1
        ws, ready = await dev.connect(http)
        print("ready:", json.dumps(ready))
        status, _, body, err = await dev.request(ws, 1, "GET", "/api/auth/state")
        print("GET /api/auth/state →", status, body[:200], err or "")
        await ws.close()
        return 0 if status == 200 else 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "probe":
        sys.exit(asyncio.run(probe(sys.argv[2])))
    print("usage: device.py probe <tenthlegion-pair://...>")
    sys.exit(2)
