# SPDX-License-Identifier: MIT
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

from core import i18n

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


OWN_REPO, PUSH_STALE_S = "tenthlegion-workspace", 24 * 3600
PUSH_TAIL = 400_000             # bytes of the round record read from its end
PUSHES = re.compile(i18n.heard("patterns.overseer.pushes"), re.I)
GUARDS = re.compile(i18n.heard("patterns.overseer.push_guards"), re.I)


def tail(path, size) -> str:
    """The last SIZE bytes of a file as text, from its first whole line on."""
    with open(path, "rb") as fh:
        end = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, end - size))
        raw = fh.read()
    if end > size and b"\n" in raw:
        raw = raw.split(b"\n", 1)[1]
    return raw.decode("utf-8", "replace")


def autopush(p):
    """{kind: autopush, path, repos: [names], after: commit}: the newest periodic push that touched main of every named
 repository succeeded, within a day, and went past commit `after`."""
    path, seen, newest = str(p.get("path")), {}, 0.0
    for text in tail(path, PUSH_TAIL).splitlines():
        row = json.loads(text) if text.strip() else {}
        if row.get("dry") or not row.get("ended"):
            continue
        newest = max(newest, ledger.ts_of(row["ended"]))
        for repo in row.get("repos") or []:
            heads = {k: next((x for x in repo.get(k) or [] if x.get("ref") == "main"), None) for k in ("pushed", "failed")}
            if heads["pushed"] or heads["failed"]:
                seen[repo.get("name")] = (heads["pushed"], heads["failed"], row["ended"])
    ref, said = "file:" + path, []
    for name in p.get("repos") or [OWN_REPO]:
        good, bad, at = seen.get(name) or (None, None, "")
        if not at or ledger.time.time() - newest > PUSH_STALE_S:
            return None, f"{name}: no recent round on record", ref
        if not good:
            return False, f"{name} main: {(bad or {}).get('why') or 'failed'} ({at[5:16].replace('T', ' ')})"[:150], ref
        after, head = p.get("after"), str(good.get("head") or "")
        if after and (head.startswith(after) or after.startswith(head)
                      or _run(["git", "-C", str(ledger.ROOT), "merge-base", "--is-ancestor", after, head]).returncode == 1):
            return False, f"{name} main at {head}, not past {after}", ref
        said.append(i18n.t("server.overseer.pushed", repo=name, head=head, at=at[5:16].replace("T", " ")))
    return True, " ".join(said)[:150], ref


def implied(req) -> dict:
    """The probe a requirement about pushing has without naming one, when its evidence is the periodic push's own record."""
    kind, _, path = ((req.get("proof") or {}).get("ref") or "").partition(":")
    text = req.get("text") or ""
    if kind != "file" or not path.endswith("autopush/rounds.jsonl") or not PUSHES.search(text) or GUARDS.search(text):
        return {}
    names = set(re.findall(r'"name": ?"([\w.-]+)"', tail(os.path.expanduser(path), PUSH_TAIL))) if os.path.exists(os.path.expanduser(path)) else set()
    named = [n for n in sorted(names) if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text)]
    after = re.search(r"(?<![0-9a-zA-Z])(?=[0-9a-f]*\d)[0-9a-f]{7,40}(?![0-9a-zA-Z])", text)
    return {"kind": "autopush", "path": os.path.expanduser(path), "repos": named, "after": after.group(0) if after else ""}


KINDS = {"visibility": visibility, "http": http, "file": file, "check": check, "autopush": autopush}
NEEDS = {"visibility": "repo", "http": "url", "file": "path", "check": "script", "autopush": "path"}


def usable(p) -> bool:
    """P can read something: a known kind with the field it needs filled. The intake can write every field empty
; such a probe proves nothing and must not hide a requirement from
 the judge."""
    kind = (p or {}).get("kind") if isinstance(p, dict) else None
    return kind in NEEDS and bool(str(p.get(NEEDS[kind]) or "").strip())


def run(p) -> tuple:
    """(ok | None, what was read, reference) for probe P; never raises."""
    fn = KINDS.get((p or {}).get("kind"))
    if not fn:
        return None, f"unknown probe {(p or {}).get('kind')}", ""
    try:
        return fn(p)
    except Exception as e:                          # noqa: BLE001 (a probe that breaks proves nothing)
        return None, f"{type(e).__name__}: {e}"[:120], ""
