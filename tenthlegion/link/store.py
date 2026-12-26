# SPDX-License-Identifier: MIT
"""Base-side state of the Link (PROTOCOL.md 2, 4): host key, paired devices, revocation list, pairing tokens.

Everything lives in tenthlegion/state/link/ (git-ignored). One JSON file, written atomically under a lock; the daemon and
the CLI may both touch it.
"""
import fcntl
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from core import home as jvhome
from core import steady
from . import crypto

PAIR_TTL = 300          # a pairing code lives 5 minutes (design 4.2)
SEEN_EVERY = 30         # seconds between two writes of last_seen alone (a page of requests wrote link.json 100 times a minute)
PENDING_TTL = 120       # an unanswered request is dropped after the relay's pairing socket closes


def default_dir() -> Path:
    return Path(os.environ.get("TENTHLEGION_LINK_DIR") or jvhome.own_state("link"))


class Store:
    def __init__(self, root: Path = None):
        self.root = Path(root or default_dir())
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.path = self.root / "link.json"
        self.key_path = self.root / "host_key.pem"
        self.mutex = threading.Lock()
        self._key = None

    # ------------------------------------------------------------ host identity

    def host_key(self):
        if self._key is None:
            if not self.key_path.exists():
                crypto.save_key(crypto.new_key(), self.key_path)
            self._key = crypto.load_key(self.key_path)
        return self._key

    def host_pub(self) -> bytes:
        return crypto.pub_raw(self.host_key())

    def host_id(self) -> str:
        return crypto.key_id(self.host_pub())

    # ------------------------------------------------------------ file

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("devices", {})
        data.setdefault("revoked", {"ver": 0, "ids": []})
        data.setdefault("tokens", [])
        return data

    @contextmanager
    def edit(self):
        with self.mutex, steady.lock(self.root / ".lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            was = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) == was and self.path.exists():
                return                           # nothing changed: no write
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    def read(self) -> dict:
        with self.mutex:
            return self._read()

    # ------------------------------------------------------------ pairing tokens

    def live_token(self, now=None, waiting=(), ttl=PAIR_TTL) -> dict:
        """The current pairing token; a new one once it expired, unless a request on it still waits (K-login-3)."""
        now = now or time.time()
        with self.edit() as data:
            keep = [t for t in data["tokens"] if t["expires"] > now or t["id"] in waiting]
            live = [t for t in keep if t["expires"] > now]
            if not live:
                live = [{"id": secrets.token_hex(4), "token": crypto.b64u(secrets.token_bytes(16)),
                         "expires": int(now + ttl)}]
                keep += live
            data["tokens"] = keep
            return dict(live[-1])

    def token_for_proof(self, spub: bytes, kpub: bytes, proof: bytes, now=None, waiting=()):
        """The token this proof was made with, if any is still valid (or still has a request waiting)."""
        now = now or time.time()
        hid = self.host_id()
        for t in self.read()["tokens"]:
            if t["expires"] <= now and t["id"] not in waiting:
                continue
            want = crypto.pair_proof(crypto.unb64u(t["token"]), hid, spub, kpub)
            if secrets.compare_digest(want, proof):
                return t
        return None

    def retire_token(self, tid: str):
        with self.edit() as data:
            data["tokens"] = [t for t in data["tokens"] if t["id"] != tid]

    # ------------------------------------------------------------ devices

    def add_device(self, spub: bytes, kpub: bytes, name: str, model: str, web_session: str, now=None) -> dict:
        now = int(now or time.time())
        cert = crypto.make_cert(self.host_key(), spub, kpub, name, model, iat=now)
        dev = crypto.key_id(spub)
        with self.edit() as data:
            data["devices"][dev] = {"dev": dev, "spub": crypto.b64u(spub), "kpub": crypto.b64u(kpub), "name": name[:60],
                                    "model": model[:60], "role": "owner", "paired": now, "last_seen": None,
                                    "session": web_session, "push": None, "app": None}
            data["revoked"]["ids"] = [i for i in data["revoked"]["ids"] if i != dev]
        return cert

    def device(self, dev: str):
        return self.read()["devices"].get(dev)

    def touch(self, dev: str, **fields):
        """FIELDS of the device DEV. Its last_seen alone, set by every message, is kept to SEEN_EVERY seconds."""
        d = self.device(dev)
        if d is None or all(k in d and (d[k] == v or k == "last_seen" and 0 <= v - (d[k] or 0) < SEEN_EVERY) for k, v in fields.items()):
            return
        with self.edit() as data:
            d = data["devices"].get(dev)
            if d is not None:
                d.update(fields)

    def revoke(self, dev: str):
        """Drop the device, add it to the signed list; returns (removed record or None, signed list)."""
        with self.edit() as data:
            gone = data["devices"].pop(dev, None)
            ids = sorted(set(data["revoked"]["ids"]) | {dev})
            data["revoked"] = {"ver": data["revoked"]["ver"] + 1, "ids": ids}
            rev = dict(data["revoked"])
        return gone, self.revocation_doc(rev)

    def revocation_doc(self, rev=None) -> dict:
        rev = rev or self.read()["revoked"]
        return crypto.signed_doc(self.host_key(), {"v": crypto.VERSION, "host": self.host_id(), "ver": rev["ver"],
                                                   "ids": rev["ids"], "iat": int(time.time())})

    def public_devices(self, online=()) -> list:
        out = []
        for d in self.read()["devices"].values():
            out.append({"dev": d["dev"], "name": d["name"], "model": d["model"], "role": d["role"],
                        "paired": d["paired"], "last_seen": d["last_seen"], "online": d["dev"] in online,
                        "push": bool(d.get("push")), "app": d.get("app")})
        return sorted(out, key=lambda d: d["paired"])
