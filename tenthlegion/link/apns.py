# SPDX-License-Identifier: MIT
"""APNs sender for the Base (PROTOCOL.md 6): token-based (.p8) JWT, HTTP/2 through the system curl, sealed body.

Config (tenthlegion/config.local.json → link.apns): key_id, team_id, topic (app bundle id) and where the.p8 is: `vault` = the name of its
password-vault entry (password = the file's text; read through the audited CLI, held in memory only), or key_path = a file
outside the repo. `ready` says what is missing.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from core import i18n  # interface language (tenthlegion/ is on sys.path wherever link runs)
from core import vault

from . import crypto

HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
JWT_LIFE = 50 * 60
CHILD = "import os,sys;sys.stdout.write(os.environ['APNS_P8'])"


def missing(cfg: dict) -> list:
    """The config keys still to fill in, the key's file included; the vault entry itself is only opened to sign."""
    miss = [] if cfg.get("vault") or cfg.get("key_path") else ["key_path"]
    miss += [k for k in ("key_id", "team_id", "topic") if not cfg.get(k)]
    if not cfg.get("vault") and cfg.get("key_path") and not Path(cfg["key_path"]).expanduser().is_file():
        miss.append("key_path file")
    return miss


class Apns:
    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self._jwt, self._jwt_at, self._key = None, 0.0, None

    def ready(self) -> list:
        """What is missing before a push can go out (empty = ready)."""
        return missing(self.cfg)

    def _pem(self) -> bytes:
        site = self.cfg.get("vault")
        if not site:
            return Path(self.cfg["key_path"]).expanduser().read_bytes()
        r = subprocess.run([vault.VAULT_CLI, "get", site, "--purpose", "tenthlegion: sign APNs pushes", "--exec-env", "APNS_P8", "--",
                            sys.executable, "-c", CHILD], capture_output=True, timeout=60)
        if r.returncode or b"PRIVATE KEY" not in r.stdout:
            raise RuntimeError(f"vault get {site} failed (exit {r.returncode})")
        return r.stdout

    def jwt(self, now=None) -> str:
        now = now or time.time()
        if self._jwt and now - self._jwt_at < JWT_LIFE:
            return self._jwt
        from cryptography.hazmat.primitives import serialization
        self._key = self._key or serialization.load_pem_private_key(self._pem(), password=None)
        head = crypto.b64u(json.dumps({"alg": "ES256", "kid": self.cfg["key_id"]}, separators=(",", ":")).encode())
        body = crypto.b64u(json.dumps({"iss": self.cfg["team_id"], "iat": int(now)}, separators=(",", ":")).encode())
        signing = f"{head}.{body}".encode()
        self._jwt, self._jwt_at = f"{head}.{body}.{crypto.b64u(crypto.sign(self._key, signing))}", now
        return self._jwt

    @staticmethod
    def payload(host_key, device_kpub: bytes, kind: str, title: str, body: str, generic=None, conv=None) -> dict:
        """Only a generic line travels in clear; the real title and body are sealed to the device. `c` = the
 conversation a tap opens (an opaque id)."""
        sealed = crypto.seal_json(host_key, device_kpub, {"title": title, "body": body})
        generic = i18n.t("server.push.generic") if generic is None else generic
        out = {"aps": {"alert": {"title": "AI Legion", "body": generic}, "mutable-content": 1, "sound": "default",
                       "thread-id": conv or kind}, "k": kind, "e": sealed}
        if conv:
            out["c"] = conv
        return out

    def send(self, token: str, env: str, payload: dict, push_type="alert", timeout=15) -> tuple:
        """(ok, status, reason). One curl --http2 call; APNs answers 200 or a JSON reason."""
        miss = self.ready()
        if miss:
            return False, 0, "apns not configured: " + ", ".join(miss)
        try:
            bearer = self.jwt()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:      # the next channel takes the notice
            return False, 0, f"apns key: {type(e).__name__}" + (f": {e}" if isinstance(e, RuntimeError) else "")
        url = f"{HOSTS.get(env, HOSTS['production'])}/3/device/{token}"
        cmd = ["/usr/bin/curl", "-sS", "--http2", "-o", "-", "-w", "\n%{http_code}", "-X", "POST", url,
               "-H", f"authorization: bearer {bearer}", "-H", f"apns-topic: {self.cfg['topic']}",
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
