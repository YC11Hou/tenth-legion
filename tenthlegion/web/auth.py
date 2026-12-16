# SPDX-License-Identifier: MIT
"""Passkey (WebAuthn) login for the Tenth Legion web page, plus cookie sessions.

The page is public on the internet (Tailscale Funnel), so every API call needs a session. A session is
created only by a passkey assertion (Face ID on the iPhone, Touch ID on the Mac; iCloud Keychain syncs the
passkey between them). Registering a passkey needs a one-time enrollment code from `tenthlegionctl web-enroll`,
which is shown in the terminal and sent to the Discord chat, so nobody can enroll a device of their own.

State (tenthlegion/state/web/auth.json, git-ignored): credentials (id, public key, sign count), hashed session
tokens with expiry, the hashed enrollment code with expiry. Pending challenges live in memory only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

SESSION_DAYS = 90          # sliding: every day of use pushes expiry 90 days out, so a used device never logs in again
ENROLL_MIN = 15
CHALLENGE_SEC = 300


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


class Auth:
    def __init__(self, state_dir: Path, rp_id: str, origin: str, user_name="Tenth Legion user", local=""):
        self.path = state_dir / "auth.json"
        self.rp_id, self.origin, self.user_name = rp_id, origin, user_name
        self.local = local              # http://localhost:PORT, the page on this Mac: a WebAuthn party of its own
        self.lock = threading.Lock()
        self.challenges = {}            # nonce -> (kind, challenge bytes, expiry)
        self.failures = []              # timestamps of failed verifications (crude rate limit)

    # ------------------------------------------------------------ storage

    def _load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"user_id": b64u(secrets.token_bytes(16)), "credentials": [], "sessions": {}, "enroll": None}

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ sessions

    def new_session(self, label="passkey") -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            data = self._load()
            now = time.time()
            data["sessions"] = {k: v for k, v in data["sessions"].items() if v["expires"] > now}
            data["sessions"][digest(token)] = {"expires": now + SESSION_DAYS * 86400, "created": now, "label": label}
            self._save(data)
        return token

    def check(self, token) -> bool:
        if not token:
            return False
        key, now = digest(token), time.time()
        s = self._load()["sessions"].get(key)
        if not (s and s["expires"] > now):
            return False
        if s["expires"] - now < (SESSION_DAYS - 1) * 86400:   # renew at most once a day
            with self.lock:
                data = self._load()
                if key in data["sessions"]:
                    data["sessions"][key]["expires"] = now + SESSION_DAYS * 86400
                    self._save(data)
        return True

    def label(self, token) -> str:
        """What a live session was made for ("link:<device id>", "passkey:<name>", "cli-debug"); "" if none."""
        s = self._load()["sessions"].get(digest(token or ""))
        return str(s.get("label") or "") if s and s["expires"] > time.time() else ""

    def end_session(self, token):
        with self.lock:
            data = self._load()
            data["sessions"].pop(digest(token or ""), None)
            self._save(data)

    # ------------------------------------------------------------ enrollment code

    def new_enroll_code(self) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        with self.lock:
            data = self._load()
            data["enroll"] = {"hash": digest(code), "expires": time.time() + ENROLL_MIN * 60}
            self._save(data)
        return code

    def _enroll_ok(self, code) -> bool:
        e = self._load().get("enroll")
        return bool(e and e["expires"] > time.time() and secrets.compare_digest(e["hash"], digest(code or "")))

    def state(self) -> dict:
        data = self._load()
        e = data.get("enroll")
        return {"enrolled": len(data["credentials"]), "enroll_open": bool(e and e["expires"] > time.time())}

    # ------------------------------------------------------------ WebAuthn ceremonies

    def party(self, origin) -> tuple:
        """(rp id, origin) a ceremony is checked against: this Mac's localhost page when it asks, else the public one."""
        return ("localhost", self.local) if self.local and origin == self.local else (self.rp_id, self.origin)

    def _throttled(self):
        now = time.time()
        self.failures = [t for t in self.failures if now - t < 600]
        return len(self.failures) >= 10

    def _remember(self, kind, challenge) -> str:
        nonce = secrets.token_urlsafe(16)
        now = time.time()
        self.challenges = {k: v for k, v in self.challenges.items() if v[2] > now}
        self.challenges[nonce] = (kind, challenge, now + CHALLENGE_SEC)
        return nonce

    def _take(self, nonce, kind) -> bytes:
        c = self.challenges.pop(nonce or "", None)
        if not c or c[0] != kind or c[2] < time.time():
            raise PermissionError("challenge expired, try again")
        return c[1]

    def register_options(self, code, origin="") -> dict:
        if self._throttled():
            raise PermissionError("too many failed attempts, wait 10 minutes")
        if not self._enroll_ok(code):
            self.failures.append(time.time())
            raise PermissionError("enrollment code wrong or expired (run: tenthlegionctl web-enroll)")
        data = self._load()
        opts = generate_registration_options(
            rp_id=self.party(origin)[0], rp_name="Tenth Legion", user_id=unb64u(data["user_id"]), user_name=self.user_name,
            user_display_name=self.user_name,
            exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64u(c["id"])) for c in data["credentials"]],
            authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                                   user_verification=UserVerificationRequirement.REQUIRED))
        return {"nonce": self._remember("reg", opts.challenge), "options": json.loads(options_to_json(opts))}

    def register_verify(self, nonce, credential: dict, label: str, origin="") -> str:
        challenge = self._take(nonce, "reg")
        rp_id, origin = self.party(origin)
        try:
            v = verify_registration_response(credential=json.dumps(credential), expected_challenge=challenge,
                                             expected_origin=origin, expected_rp_id=rp_id,
                                             require_user_verification=True)
        except Exception as e:
            self.failures.append(time.time())
            raise PermissionError(f"passkey registration failed: {e}")
        with self.lock:
            data = self._load()
            data["credentials"].append({"id": b64u(v.credential_id), "public_key": b64u(v.credential_public_key),
                                        "sign_count": v.sign_count, "label": label[:40], "created": time.time()})
            data["enroll"] = None   # one code, one device
            self._save(data)
        return self.new_session("passkey:" + label[:40])

    def login_options(self, origin="") -> dict:
        if self._throttled():
            raise PermissionError("too many failed attempts, wait 10 minutes")
        opts = generate_authentication_options(rp_id=self.party(origin)[0], user_verification=UserVerificationRequirement.REQUIRED)
        return {"nonce": self._remember("auth", opts.challenge), "options": json.loads(options_to_json(opts))}

    def login_verify(self, nonce, credential: dict, origin="") -> str:
        challenge = self._take(nonce, "auth")
        rp_id, origin = self.party(origin)
        data = self._load()
        cred = next((c for c in data["credentials"] if c["id"] == credential.get("id")), None)
        if not cred:
            self.failures.append(time.time())
            raise PermissionError("unknown passkey")
        try:
            v = verify_authentication_response(credential=json.dumps(credential), expected_challenge=challenge,
                                               expected_rp_id=rp_id, expected_origin=origin,
                                               credential_public_key=unb64u(cred["public_key"]),
                                               credential_current_sign_count=cred["sign_count"],
                                               require_user_verification=True)
        except Exception as e:
            self.failures.append(time.time())
            raise PermissionError(f"passkey check failed: {e}")
        with self.lock:
            data = self._load()
            for c in data["credentials"]:
                if c["id"] == cred["id"]:
                    c["sign_count"] = v.new_sign_count
            self._save(data)
        return self.new_session("passkey:" + cred.get("label", ""))
