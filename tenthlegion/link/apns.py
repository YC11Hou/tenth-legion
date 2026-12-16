# SPDX-License-Identifier: MIT
"""APNs sender for the Base (PROTOCOL.md 6): token-based (.p8) JWT, HTTP/2 through the system curl, sealed body.

Config (tenthlegion/config.local.json → link.apns): key_path (.p8, outside the repo), key_id, team_id, topic (app bundle id).
Unverified until the Apple developer account exists; `ready` says what is missing.
"""
import json
import subprocess
import time
from pathlib import Path

from core import i18n  # interface language (tenthlegion/ is on sys.path wherever link runs)

from . import crypto

HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
JWT_LIFE = 50 * 60


class Apns:
    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self._jwt, self._jwt_at = None, 0.0

    def ready(self) -> list:
        """What is missing before a push can go out (empty = ready)."""
        miss = [k for k in ("key_path", "key_id", "team_id", "topic") if not self.cfg.get(k)]
        if self.cfg.get("key_path") and not Path(self.cfg["key_path"]).expanduser().is_file():
            miss.append("key_path file")
        return miss

    def jwt(self, now=None) -> str:
        now = now or time.time()
        if self._jwt and now - self._jwt_at < JWT_LIFE:
            return self._jwt
        from cryptography.hazmat.primitives import serialization
        key = serialization.load_pem_private_key(Path(self.cfg["key_path"]).expanduser().read_bytes(), password=None)
        head = crypto.b64u(json.dumps({"alg": "ES256", "kid": self.cfg["key_id"]}, separators=(",", ":")).encode())
        body = crypto.b64u(json.dumps({"iss": self.cfg["team_id"], "iat": int(now)}, separators=(",", ":")).encode())
        signing = f"{head}.{body}".encode()
        self._jwt, self._jwt_at = f"{head}.{body}.{crypto.b64u(crypto.sign(key, signing))}", now
        return self._jwt

    @staticmethod
    def payload(host_key, device_kpub: bytes, kind: str, title: str, body: str, generic=None, conv=None) -> dict:
        """Only a generic line travels in clear; the real title and body are sealed to the device. `c` = the
 conversation a tap opens (an opaque id)."""
        sealed = crypto.seal_json(host_key, device_kpub, {"title": title, "body": body})
        generic = i18n.t("server.push.generic") if generic is None else generic
        out = {"aps": {"alert": {"title": "Tenth Legion", "body": generic}, "mutable-content": 1, "sound": "default",
                       "thread-id": conv or kind}, "k": kind, "e": sealed}
        if conv:
            out["c"] = conv
        return out

    def send(self, token: str, env: str, payload: dict, push_type="alert", timeout=15) -> tuple:
        """(ok, status, reason). One curl --http2 call; APNs answers 200 or a JSON reason."""
        miss = self.ready()
        if miss:
            return False, 0, "apns not configured: " + ", ".join(miss)
        url = f"{HOSTS.get(env, HOSTS['production'])}/3/device/{token}"
        cmd = ["/usr/bin/curl", "-sS", "--http2", "-o", "-", "-w", "\n%{http_code}", "-X", "POST", url,
               "-H", f"authorization: bearer {self.jwt()}", "-H", f"apns-topic: {self.cfg['topic']}",
               "-H", f"apns-push-type: {push_type}", "-H", "apns-priority: 10",
               "--data-binary", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, 0, "timeout"
        text, _, code = out.stdout.rpartition("\n")
        status = int(code) if code.strip().isdigit() else 0
        if status == 200:
            return True, 200, ""
        try:
            reason = json.loads(text).get("reason", text)
        except ValueError:
            reason = text or out.stderr.strip()
        return False, status, reason
