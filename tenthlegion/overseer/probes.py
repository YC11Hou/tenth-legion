"""Read the real result of a requirement instead of believing a report: one small read-only check per kind.

A requirement may carry `probe`; when it does, only the probe decides. Each returns (ok, what it read, reference);
ok None means it could not be read now (network down, tool missing): the requirement keeps its state.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import ledger

TIMEOUT = 25
CHECKS = ledger.TENTHLEGION / "tools" / "checks"


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL, **kw)


def visibility(p):
    """{kind: visibility, repo: OWNER/NAME (NAME may hold *), want: PUBLIC}: GitHub's own answer."""
    owner, _, name = str(p.get("repo") or "").partition("/")
    want = str(p.get("want") or "PUBLIC").upper()
    r = _run(["gh", "repo", "list", owner, "--limit", "300", "--json", "name,visibility"])
    if r.returncode:
        return None, (r.stderr or "gh failed").strip()[:120], f"cmd:gh repo list {owner}"
    rows = [x for x in json.loads(r.stdout or "[]") if fnmatch.fnmatch(x["name"].lower(), name.lower())]
    good = [x["name"] for x in rows if x["visibility"].upper() == want]
    said = ", ".join(f"{x['name']}={x['visibility']}" for x in rows) or f"no repository {name}"
    return bool(good), said[:150], f"url:https://github.com/{owner}/{good[0] if good else name}"


def http(p):
    """{kind: http, url, contains}: the page answers 200 and shows the text."""
    url, need = str(p.get("url") or ""), str(p.get("contains") or "")
    if not url.startswith("https://"):
        return None, "not an https address", "url:" + url
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=TIMEOUT) as r:
            code, body = r.status, r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}", "url:" + url
    except OSError as e:
        return None, f"{type(e).__name__}", "url:" + url
    ok = code == 200 and (not need or need.lower() in body.lower())
    return ok, f"HTTP {code}" + (f", {'shows' if ok else 'no'} \"{need}\"" if need else ""), "url:" + url


def page_text(url) -> str:
    """The visible text of a public page, '' when it does not answer."""
    if not url.startswith("https://"):
        return ""
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=TIMEOUT) as r:
        body = r.read(3_000_000).decode("utf-8", "replace")
    return " ".join(re.sub(r"(?is)<(script|style)\b.*?</\1>|<[^>]+>", " ", body).split())


def file(p):
    """{kind: file, path}: the file is there (a * pattern needs at least `count` matches)."""
    path = os.path.expanduser(str(p.get("path") or ""))
    base = Path(path)
    hits = list(base.parent.glob(base.name)) if any(c in base.name for c in "*?[") else [base] if base.exists() else []
    ok = len(hits) >= int(p.get("count") or 1)
    return ok, f"{len(hits)} file(s)" if ok else f"missing: {base.name}", "file:" + (str(hits[0]) if hits else path)


def check(p):
    """{kind: check, script: NAME.py}: a committed read-only script of tenthlegion/tools/checks (state=paid|done, exit 0)."""
    name = Path(str(p.get("script") or "")).name
    script = CHECKS / name
    if not re.fullmatch(r"[a-z0-9_]+\.py", name) or not script.exists():
        return None, f"no check script {name}", "cmd:" + name
    r = _run([sys.executable, str(script)], cwd=str(ledger.ROOT))
    said = " ".join((r.stdout or r.stderr).split())[-140:]
    return r.returncode == 0 and bool(re.search(r"state=(paid|done)", r.stdout)), said, f"cmd:python3 tenthlegion/tools/checks/{name}"


KINDS = {"visibility": visibility, "http": http, "file": file, "check": check}


def run(p) -> tuple:
    """(ok | None, what was read, reference) for probe P; never raises."""
    fn = KINDS.get((p or {}).get("kind"))
    if not fn:
        return None, f"unknown probe {(p or {}).get('kind')}", ""
    try:
        return fn(p)
    except Exception as e:                          # noqa: BLE001 (a probe that breaks proves nothing)
        return None, f"{type(e).__name__}: {e}"[:120], ""
