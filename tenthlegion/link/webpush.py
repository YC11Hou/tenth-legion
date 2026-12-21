# SPDX-License-Identifier: MIT
"""Web Push (RFC 8030 / 8291 / 8292) to the home-screen web app: Tenth Legion's own system notifications without a developer account.

Until the
developer account makes APNs possible for the native app, an iPhone home-screen web app (iOS 16.4+) or any browser that
allowed notifications subscribes here (static/js/push.js -> POST /api/push/sub); the Base's notifier encrypts each
notification for every subscription and posts it to its push service (web.push.apple.com for Safari). The service
worker acks every push it showed (POST /api/push/ack), which is the delivery proof read back from his own device.
Files (state/link, git-ignored): vapid.pem (the VAPID key), webpush.json (subscriptions), webpush-ack.jsonl (acks).
"""
import base64
import json
import os
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from . import crypto  # noqa: F401 (puts tenthlegion/vendor on sys.path)
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SUBJECT = "mailto:tenthlegion@example.com"   # RFC 8292 contact; Apple only checks it is a mailto: / https: URL
TTL = 24 * 3600
MAX_SUBS = 16


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    s = str(s or "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _hkdf(salt: bytes, info: bytes, ikm: bytes, n: int) -> bytes:
    return HKDF(hashes.SHA256(), n, salt=salt, info=info).derive(ikm)


def _raw_pub(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes = None, eph=None) -> bytes:
    """aes128gcm body for one subscription (RFC 8291): salt | rs | keyid(our ephemeral public key) | ciphertext."""
    ua_pub, secret = unb64u(p256dh), unb64u(auth)
    eph = eph or ec.generate_private_key(ec.SECP256R1())
    as_pub = _raw_pub(eph)
    shared = eph.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = _hkdf(secret, b"WebPush: info\x00" + ua_pub + as_pub, shared, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, b"Content-Encoding: aes128gcm\x00", ikm, 16)
    nonce = _hkdf(salt, b"Content-Encoding: nonce\x00", ikm, 12)
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + AESGCM(cek).encrypt(nonce, payload + b"\x02", None)


def decrypt(body: bytes, ua_key, auth: str) -> bytes:
    """The browser's side of encrypt (tests and the self-check use it)."""
    salt, idlen = body[:16], body[20]
    as_pub, ct = body[21:21 + idlen], body[21 + idlen:]
    ua_pub = _raw_pub(ua_key)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = _hkdf(unb64u(auth), b"WebPush: info\x00" + ua_pub + as_pub, shared, 32)
    cek = _hkdf(salt, b"Content-Encoding: aes128gcm\x00", ikm, 16)
    nonce = _hkdf(salt, b"Content-Encoding: nonce\x00", ikm, 12)
    plain = AESGCM(cek).decrypt(nonce, ct, None)
    return plain[:plain.rindex(b"\x02")]


class Keys:
    """This Mac's VAPID key (made once, 0600) and the signed Authorization header per push service."""

    def __init__(self, root: Path):
        self.path = Path(root) / "vapid.pem"
        self.lock = threading.Lock()
        self._key, self._jwt = None, {}

    def key(self):
        with self.lock:
            if self._key is None:
                if self.path.exists():
                    self._key = serialization.load_pem_private_key(self.path.read_bytes(), None)
                else:
                    self._key = ec.generate_private_key(ec.SECP256R1())
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(self._key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
            return self._key

    def public(self) -> str:
        return b64u(_raw_pub(self.key()))

    def header(self, endpoint: str, subject: str = SUBJECT, now: float = None) -> str:
        """`vapid t=<ES256 JWT>, k=<public key>` for the endpoint's origin, reused for an hour."""
        u = urlparse(endpoint)
        aud, now = f"{u.scheme}://{u.netloc}", now or time.time()
        hit = self._jwt.get(aud)
        if not hit or hit[0] < now + 3600:
            exp = int(now) + 12 * 3600
            head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
            body = b64u(json.dumps({"aud": aud, "exp": exp, "sub": subject}, separators=(",", ":")).encode())
            r, s = decode_dss_signature(self.key().sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
            hit = self._jwt[aud] = (exp, f"{head}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}")
        return f"vapid t={hit[1]}, k={self.public()}"


class Subs:
    """The subscriptions pages sent (one per browser / home-screen app), keyed by endpoint."""

    def __init__(self, root: Path):
        self.path = Path(root) / "webpush.json"
        self.lock = threading.Lock()

    def read(self) -> list:
        try:
            return list(json.loads(self.path.read_text(encoding="utf-8")).get("subs") or [])
        except (OSError, ValueError, AttributeError):
            return []

    def _write(self, subs: list):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"subs": subs}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def add(self, sub: dict, form: str = "", standalone: bool = False, ua: str = "", sess: str = "") -> dict:
        sub = sub if isinstance(sub, dict) else {}
        end, keys = str(sub.get("endpoint") or ""), sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
        if not end.startswith("https://") or len(end) > 1024:
            raise ValueError("bad endpoint")
        if len(unb64u(keys.get("p256dh"))) != 65 or len(unb64u(keys.get("auth"))) != 16:
            raise ValueError("bad keys")
        rec = {"endpoint": end, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}, "form": str(form or "")[:20],
               "standalone": bool(standalone), "ua": str(ua or "")[:160], "sess": str(sess or "")[:24], "at": int(time.time())}
        with self.lock:
            subs = [s for s in self.read() if s.get("endpoint") != end]
            self._write((subs + [rec])[-MAX_SUBS:])
        return rec

    def remove(self, endpoint: str) -> bool:
        with self.lock:
            subs = self.read()
            keep = [s for s in subs if s.get("endpoint") != endpoint]
            if len(keep) != len(subs):
                self._write(keep)
            return len(keep) != len(subs)

    def public(self) -> list:
        return [{"host": urlparse(s.get("endpoint", "")).netloc, "form": s.get("form"), "standalone": s.get("standalone"),
                 "at": s.get("at")} for s in self.read()]


def ack(root: Path, body: dict, ua: str = "") -> dict:
    """A service worker's receipt: the push was shown (or tapped) on that device."""
    rec = {"at": int(time.time()), "id": str((body or {}).get("id") or "")[:40],
           "event": str((body or {}).get("event") or "")[:12], "standalone": bool((body or {}).get("standalone")),
           "ua": str(ua or "")[:160]}
    p = Path(root) / "webpush-ack.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


class WebPush:
    """Sends one notification to every subscription; drops the ones the push service says are gone (404 / 410)."""

    def __init__(self, root: Path, subject: str = SUBJECT, post=None):
        self.root = Path(root)
        self.keys, self.subs = Keys(root), Subs(root)
        self.subject = subject or SUBJECT
        self.post = post             # async (url, headers, data) -> (status, text); default aiohttp

    def ready(self) -> list:
        return [] if self.subs.read() else ["webpush.subscription"]

    async def _post(self, url, headers, data):
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.post(url, headers=headers, data=data) as r:
                return r.status, (await r.text())[:200]

    async def push(self, payload: dict, want=None) -> list:
        """Push PAYLOAD to every subscription WANT (sub -> bool) keeps (default all): a browser whose page is in front is left out."""
        data = json.dumps(payload, ensure_ascii=False).encode()
        out = []
        for sub in self.subs.read():
            if want and not want(sub):
                continue
            end, host = sub["endpoint"], urlparse(sub["endpoint"]).netloc
            try:
                body = encrypt(data, sub["keys"]["p256dh"], sub["keys"]["auth"])
                headers = {"TTL": str(TTL), "Urgency": "high", "Content-Encoding": "aes128gcm",
                           "Content-Type": "application/octet-stream", "Authorization": self.keys.header(end, self.subject)}
                status, text = await (self.post or self._post)(end, headers, body)
            except Exception as e:      # one broken subscription never stops the others
                out.append({"host": host, "form": sub.get("form"), "ok": False, "error": str(e)[:200]})
                continue
            gone = status in (404, 410)
            if gone:
                self.subs.remove(end)
            out.append({"host": host, "form": sub.get("form"), "ua": sub.get("ua", "")[:40], "standalone": sub.get("standalone"), "status": status,
                        "ok": 200 <= status < 300, "gone": gone, **({} if 200 <= status < 300 else {"reason": text})})
        return out

    def acks(self, since: float = 0) -> list:
        try:
            rows = [json.loads(x) for x in (self.root / "webpush-ack.jsonl").read_text(encoding="utf-8").splitlines() if x]
        except (OSError, ValueError):
            return []
        return [r for r in rows if r.get("at", 0) >= since]
