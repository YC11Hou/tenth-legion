# SPDX-License-Identifier: MIT
"""`tenthlegionctl link deploy-relay`: put the relay (relay/, a Cloudflare Worker) on the user's own free Cloudflare account.

 deploy-relay [--dry-run] [--replace]

Checks Node.js and wrangler (installed into relay/ on first use), signs in through wrangler's own browser page when a
person is at the terminal, deploys, waits until the new address answers GET /v1/status, then writes it to config
`link.relay` and restarts the connector if it runs. --dry-run stops before anything is installed, signed in, deployed or
written. A relay already configured is left alone unless --replace, which keeps the old address as a fallback, so paired
devices still find the Mac. Exit 0 done, 1 failed (one plain sentence why), 2 wrong use, 3 a relay is already set up.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from core import i18n, onboard  # noqa: E402

RELAY = HERE / "relay"
NODE_MIN = 22                   # what the pinned wrangler asks for (its package.json "engines")
READY_S, EVERY_S = 180, 5       # a new workers.dev address answers "error code: 1042" for a minute or two
ADDRESS = re.compile(r"https://[\w-]+(?:\.[\w-]+)*\.workers\.dev")
SLOW_NET = "--no-network-family-autoselection --dns-result-order=ipv4first"     # relay/README.md 4.1: ETIMEDOUT on slow links


class Stop(Exception):
    """The run cannot go on; the message is already in the user's language."""


def say(key, **kw):
    print(i18n.t(f"server.link.deploy.{key}", **kw), flush=True)


def stop(key, **kw):
    return Stop(i18n.t(f"server.link.deploy.{key}", **kw))


def run(cmd, show=False, timeout=600, **env):
    """(exit code, output) of a command in relay/; SHOW lets the user see and answer it."""
    full = {**os.environ, "WRANGLER_SEND_METRICS": "false", "NODE_OPTIONS": f"{os.environ.get('NODE_OPTIONS', '')} {SLOW_NET}".strip(), **env}
    try:
        p = subprocess.run(cmd, cwd=RELAY, env=full, stdin=None if show else subprocess.DEVNULL, text=True, timeout=timeout,
                           stdout=None if show else subprocess.PIPE, stderr=None if show else subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except OSError as e:
        return 127, str(e)
    return p.returncode, p.stdout or ""


def tail(out) -> str:
    lines = [x.strip() for x in re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines() if x.strip()]
    errors = [x for x in lines if re.search(r"error|failed", x, re.I)]
    return " / ".join((errors or lines)[-3:])[:400]


def check_node():
    code, out = run(["node", "--version"], timeout=20)
    if code == 127:
        raise stop("no_node", min=NODE_MIN)
    m = re.match(r"v(\d+)", out.strip())
    if code or not m or int(m[1]) < NODE_MIN:
        raise stop("old_node", have=out.strip() or "?", min=NODE_MIN)


def wrangler(dry):
    """The pinned wrangler in relay/, installed there when missing ("" in a dry run that would install it)."""
    own = RELAY / "node_modules" / ".bin" / "wrangler"
    if own.exists():
        return str(own)
    if dry:
        say("would_install")
        return ""
    if not shutil.which("npm"):
        raise stop("no_node", min=NODE_MIN)
    say("installing")
    code, out = run(["npm", "install", "--no-audit", "--no-fund"])
    if code or not own.exists():
        raise stop("install_failed", why=tail(out))
    return str(own)


def signed_in(tool) -> bool:
    code, out = run([tool, "whoami"], timeout=60)
    return code == 0 and not re.search(r"not (?:authenticated|logged in)", out, re.I)


def sign_in(tool, person):
    if not person:
        raise stop("sign_in_yourself", cmd=f"cd {onboard.tilde(RELAY)} && npx wrangler login")
    say("signing_in")
    run([tool, "login"], show=True)
    if not signed_in(tool):
        raise stop("not_signed_in")


def deploy(tool) -> str:
    """Deploy the default environment; returns its https address."""
    with tempfile.TemporaryDirectory(prefix="jv-relay-") as d:
        log = Path(d) / "out.ndjson"
        texts = [x for k in ("offline", "back") for x in ("--var", f"HOST_{k.upper()}_TEXT:{i18n.t(f'server.link.deploy.host_{k}')}")]
        code, out = run([tool, "deploy", "--env=", *texts], WRANGLER_OUTPUT_FILE_PATH=str(log))
        told = log.read_text(encoding="utf-8") if log.exists() else ""
    if code:
        if re.search(r"workers\.dev subdomain", out):
            raise stop("no_subdomain")
        raise stop("deploy_failed", why=tail(out))
    for row in (json.loads(x) for x in told.splitlines() if x.startswith("{")):
        found = ADDRESS.search(" ".join(map(str, row.get("targets") or []))) if row.get("type") == "deploy" else None
        if found:
            return found[0]
    found = ADDRESS.search(out)
    if not found:
        raise stop("no_address", why=tail(out))
    return found[0]


def answers(url, hid) -> bool:
    """Whether the relay at URL answers its status question for host id HID."""
    try:
        ask = urllib.request.Request(f"{url}/v1/status/{hid}", headers={"User-Agent": "relay-setup/1"})    # Cloudflare refuses urllib's own (1010)
        with urllib.request.urlopen(ask, timeout=10) as r:
            return "online" in json.loads(r.read(4096))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def wait_ready(url, hid, ask=answers):
    end = time.monotonic() + READY_S
    while not ask(url, hid):
        if time.monotonic() >= end:
            raise stop("no_answer", url=url, min=READY_S // 60)
        time.sleep(EVERY_S)


def write(address):
    """config `link.relay` = ADDRESS, an earlier relay kept as a fallback; the setup conversation counts it as answered."""
    cfg = onboard.load()
    if not cfg:
        raise stop("no_config", path=onboard.tilde(onboard.CONFIG))
    link, mode = cfg.setdefault("link", {}), onboard.CONFIG.stat().st_mode & 0o777
    old = link.get("relay")
    if old and old != address:
        link["relays"] = [old] + [x for x in link.get("relays") or [] if x not in (old, address)]
    link["relay"] = address
    if (cfg.get("onboarding") or {}).get("done") is False:
        onboard.mark("link.relay", cfg=cfg)
    onboard.save(cfg)
    os.chmod(onboard.CONFIG, mode)
    if onboard.get(onboard.load(), "link.relay") != address:
        raise stop("no_config", path=onboard.tilde(onboard.CONFIG))


def main(argv, restart=lambda: False, host_id=lambda: "a" * 16, ask=answers, person=None) -> int:
    """RESTART restarts a running connector (True when it did); HOST_ID gives this Mac's relay id."""
    if set(argv) - {"--dry-run", "--replace"}:
        print(__doc__)
        return 2
    dry, have = "--dry-run" in argv, onboard.get(onboard.load(), "link.relay")
    if have and "--replace" not in argv and not dry:
        say("already", url=have)
        return 3
    try:
        check_node()
        tool = wrangler(dry)
        if dry:
            say("dry_signed_in" if tool and signed_in(tool) else "dry_signed_out")
            say("dry_plan", path=onboard.tilde(onboard.CONFIG))
            return 0
        if not signed_in(tool):
            sign_in(tool, sys.stdin.isatty() if person is None else person)
        say("deploying")
        url = deploy(tool)
        say("waiting", url=url)
        wait_ready(url, host_id(), ask)
        address = "wss://" + url.split("://", 1)[1]
        write(address)
    except Stop as e:
        print(e)
        return 1
    say("done", url=address)
    say("restarted" if restart() else "start_it")
    return 0
