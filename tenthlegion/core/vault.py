# SPDX-License-Identifier: MIT
"""Credential intake: a password / PIN the user types into a chat goes to the vault before any record is written.

The vault is the password-vault project's `bin/vault` (Secure Enclave encrypted, one entry per site, audited);
this repo keeps no secrets and no vault code, it only calls that CLI. `scrub(text)` finds "the password is X", "account X password Y",
"PIN: X"-style secrets, stores each with `vault put chat-<site>` (JSON on stdin, never argv) and returns the text
with the secret replaced by `[stored in vault: chat-<site>]`, so chat.jsonl, router state, logs, dispatch prompts and the
Claude transcript only ever hold the mask. If the CLI is missing or fails, the secret is parked in the login keychain
(service `tenthlegion-vault.pending.<site>`, migrate with `vault put <site> --from-keychain <service>`) and still masked.
Called at the inbox of every channel (core.chat.ChatWorker.put) and, because the web page writes chat.jsonl before
it hands a message on, at web.server.WebApp.post_chat / post_said. Idempotent: masked text has no secret left.
"""
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    from . import home as jvhome, i18n
except ImportError:     # imported standalone, tenthlegion/core on sys.path
    import i18n
    from core import home as jvhome      # i18n put tenthlegion/ on sys.path

log = logging.getLogger("tenthlegion.vault")

VAULT_CLI = os.environ.get("TENTHLEGION_VAULT_CLI") or os.path.expanduser(str((json.loads(
    jvhome.own_config().read_text(encoding="utf-8")) if jvhome.own_config().exists() else {}).get("vault_cli") or ""))   # config `vault_cli`
PENDING = os.environ.get("TENTHLEGION_VAULT_PENDING", "tenthlegion-vault.pending.")
MASK = i18n.t("server.vault.mask")
SECRET_KW = r"(?:" + i18n.pattern("patterns.vault.secret_kw") + r"|PIN|pin|passcode|Passcode|password|Password|PASSWORD|pwd)"
ACCOUNT_KW = r"(?:" + i18n.pattern("patterns.vault.account_kw") + r"|User\s*ID|user\s*id|UserID|userid|username|Username|login)"
SEP = r"\s*(?:" + i18n.pattern("patterns.vault.sep") + r"|=|is)\s*"
VALUE = r"([!-~]{4,64})"               # printable ASCII, no spaces: never swallows Chinese words such as "what is the password"
SECRET_RE = re.compile(rf"{SECRET_KW}(?:(?P<sep>{SEP})|\s+){VALUE}")
VALUE_GROUP = 2                        # SECRET_RE: group 1 = separator, 2 = the secret
ACCOUNT_RE = re.compile(rf"{ACCOUNT_KW}(?:{SEP}|\s+)([!-~]{{2,64}})")
SITE_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9&.-]{1,24})\b")
SITE_STOP = {"pin", "password", "passcode", "pwd", "user", "id", "userid", "username", "login", "is", "the", "my"}
TRAIL = ".,;:!?)]}>'\"\uff0c\u3002\uff1b\uff1a\uff01\uff1f"   # ASCII and full-width closing punctuation


def _cli(args, stdin=None):
    return subprocess.run([VAULT_CLI] + args, input=stdin, capture_output=True, text=True, timeout=60)


def _existing():
    """Site names already in the vault (`vault list`), so a chat secret never overwrites an entry."""
    r = _cli(["list"])
    return {l.split()[0] for l in r.stdout.splitlines() if l.strip()} if r.returncode == 0 else set()


def _store(site, account, secret):
    """Put one secret into password-vault under a fresh name; returns that name or None."""
    taken = _existing()
    name = next(f"chat-{site}" + (f"-{n}" if n > 1 else "") for n in range(1, 1000)
                if f"chat-{site}" + (f"-{n}" if n > 1 else "") not in taken)
    body = json.dumps({"username": account, "password": secret}, ensure_ascii=False)
    r = _cli(["put", name, "--purpose", "tenthlegion: secret typed in a chat, vaulted before any record",
              "--note", "from a Tenth Legion chat message"], stdin=body)
    return name if r.returncode == 0 else None


def _park(site, account, secret):
    """Fallback when the vault CLI is unavailable: login keychain, secret via security's stdin (never argv)."""
    q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    service = PENDING + site
    cmd = f"add-generic-password -U -s {q(service)} -a {q(account)} -l {q(service)} -w {q(secret)}\n"
    r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True, timeout=15)
    return service if r.returncode == 0 and "error" not in (r.stdout + r.stderr).lower() else None


def _site(text, skip):
    """A short name for the entry: the first ASCII word in the message that is not a keyword, the secret or account."""
    for m in SITE_RE.finditer(text):
        w = m.group(1)
        if w.lower() not in SITE_STOP and w not in skip and not any(c.isdigit() for c in w):
            return re.sub(r"[^a-z0-9]+", "-", w.lower()).strip("-")
    return "chat"


def find(text):
    """[(start, end, secret)] for every secret in TEXT (no vault access)."""
    out = []
    for m in SECRET_RE.finditer(text or ""):
        v = m.group(VALUE_GROUP).rstrip(TRAIL)
        if len(v) < 4 or v.startswith("[") or (not m.group("sep") and not any(c.isdigit() for c in v)):
            continue                     # no "is / :" -> only a value with a digit counts ("password reset" is not one)
        out.append((m.start(VALUE_GROUP), m.start(VALUE_GROUP) + len(v), v))
    return out


def scrub(text):
    """TEXT with every secret stored in the vault and replaced by its mask; on a failed store the secret is still masked
 (as "could not be stored") so it never reaches a record."""
    hits = find(text)
    if not hits:
        return text
    accounts = [m.group(1).rstrip(TRAIL) for m in ACCOUNT_RE.finditer(text)]
    account = accounts[0] if accounts else ""
    site = _site(text, {h[2] for h in hits} | set(accounts))
    out, last = [], 0
    for start, end, secret in hits:
        name = None
        for put in (_store, _park):
            try:
                name = put(site, account, secret)
            except Exception:
                log.exception("vault: %s failed", put.__name__)
            if name:
                break
        log.info("vault: secret from chat %s %s", "stored as" if name else "NOT stored", name or "-")
        out += [text[last:start], MASK.format(name) if name else i18n.t("server.vault.mask_failed")]
        last = end
    return "".join(out) + text[last:]


def scrub_msg(msg):
    """A channel message dict with its text and quoted text scrubbed (in place, returned)."""
    for k in ("text", "quoted"):
        if isinstance(msg.get(k), str) and msg[k]:
            msg[k] = scrub(msg[k])
    return msg
