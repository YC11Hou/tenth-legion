#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Going on with a session after the user signed in to another Claude account: only the switch he spoke of.

On switching to another account: every agent's session belonged to the old account. Claude Code's terminal then stops on
"This session belongs to another account, so nothing was sent" and a four-way dialog; liveness typed into that dialog and
the jobs stood for minutes as `running`. The terminal goes on by that dialog's "Copy to <account> and continue" (Dialog: the
whole history in a new session of the account signed in now), `claude -p --resume` by --allow-account-switch. This module
is the one place that says when either may be used; dispatch.py, core/claude.py and the chat lanes only ask it.

1. Who: a transcript names its account (`session-owner` lines), Claude Code's global config the one signed in now. Only
 these ids are read, never a credential, and the sign-in is never changed. One that cannot be read counts as no switch.
2. state(cwd, sid): `same`; `allowed` (he spoke of this switch: flags gives the option); `ask` (he did not).
3. The register, state/account_switch.json: one row per switch {from, to, words, msg, at}. His own message of the last
 WORDS_HOURS that says he changes accounts (says) authorizes one pair, once; never every account, never "don't ask
 again". With no such message a dispatched job is re-homed by dispatch.rehome (a new session of the account signed in
 now, the task handed over;, 2026-12-21), never asked; allow with his words still opens the old session itself.
4. A job stopped by this before 2026-12-21 waits in the register and goes on by itself (dispatch.account_tick, due).

 accountswitch.py show [CWD SESSION] | allow --said "<his words>" | drop ID
Python 3.9 compatible (imported by dispatch.py and the service).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core, ai
import terminal  # noqa: E402 where Claude Code keeps its config and transcripts
from core import home, i18n, localtz  # noqa: E402

FLAG = "--allow-account-switch"
STUCK = re.compile(r"\s*(?:This session belongs to another account\b|Nothing was sent: this session can't continue on your current sign-in)")
OWNER = re.compile(rb'"type":"session-owner","accountUuid":"([0-9a-fA-F-]+)"(?:,"organizationUuid":"([0-9a-fA-F-]+)")?')
HEAD, TAIL, LOG_TAIL = 256 << 10, 64 << 10, 2 << 20
WORDS_HOURS = 24
KEEP = 50
UNKNOWN = "?"
_p = lambda name: re.compile(i18n.pattern("patterns.accountswitch." + name), re.I)     # noqa: E731
TERM, NOT_BEFORE, ASKED = _p("term"), _p("not_before"), _p("asked")
CLAUSE = re.compile(r"[^\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]?")
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"")
_seen = {}


class Refused(ValueError):
    """Words that authorize nothing; the text says why."""


def store() -> Path:
    return Path(os.environ.get("TENTHLEGION_ACCOUNT_SWITCH") or home.state() / "account_switch.json")


def _key(account, org) -> str:
    return f"{account}/{org or ''}"


def current() -> str:
    """The account signed in now, "" when unknown; the config is parsed again only when it changed."""
    path = terminal.config_path()
    try:
        mark = (str(path), path.stat().st_mtime_ns)
        if _seen.get("mark") != mark:
            who = json.loads(path.read_text(encoding="utf-8")).get("oauthAccount") or {}
            _seen.update(mark=mark, key=_key(who["accountUuid"], who.get("organizationUuid")))
        return _seen["key"]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return ""


def owner(cwd, sid) -> str:
    """The account session SID belongs to, from the newest owner line in its head or tail (a transcript may be huge)."""
    try:
        with open(terminal.transcript_path(os.path.realpath(cwd), sid), "rb") as fh:
            head = fh.read(HEAD)
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - TAIL))
            got = OWNER.findall(fh.read()) or OWNER.findall(head)
    except (OSError, TypeError):
        return ""
    return _key(*(x.decode() for x in got[-1])) if got else ""


def _claude(role, sid) -> bool:
    """Only Claude Code on his own sign-in has accounts; a provider with a key of its own never asks."""
    try:
        import ai
        return ai.route(role, sid).provider == "claude"
    except Exception:                            # noqa: BLE001 (no such setting: the default is Claude Code)
        return True


def _load() -> dict:
    try:
        got = json.loads(store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    got = got if isinstance(got, dict) else {}
    return {"rows": [], "asks": [], "jobs": [], "last": 0, **got}


@contextlib.contextmanager
def _edit():
    """The register under a lock, written back atomically; one that cannot be read is an error, never emptied."""
    p = store()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if p.exists():
            json.loads(p.read_text(encoding="utf-8"))
        got = _load()
        yield got
        tmp = p.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
        tmp.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, p)


def says(text) -> bool:
    """Whether his words TEXT say he changes accounts: not quoted, negated, conditional or asked."""
    for c in CLAUSE.findall(QUOTED.sub("", str(text or ""))):
        m = TERM.search(c)
        if m and not (ASKED.search(c) or NOT_BEFORE.search(c[:m.start()])):
            return True
    return False


def _now() -> datetime:
    return datetime.now(localtz.STORE)


def _messages() -> list:
    """His own messages of the last WORDS_HOURS in every conversation, newest first; only each log's tail is read."""
    web, out, seen = home.state() / "web", [], set()
    floor = datetime.fromtimestamp(time.time() - WORDS_HOURS * 3600, localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")
    for f in [web / "chat.jsonl", *(web / "conv").glob("*.jsonl")]:
        with contextlib.suppress(OSError):
            if f.stat().st_mtime < time.time() - WORDS_HOURS * 3600:
                continue
            with open(f, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - LOG_TAIL))
                lines = fh.read().decode("utf-8", "replace").splitlines()
            for line in lines:
                if '"user"' not in line:
                    continue
                with contextlib.suppress(ValueError):
                    m = json.loads(line)
                    if isinstance(m, dict) and m.get("role") == "user" and str(m.get("ts") or "")[:19] >= floor \
                            and m.get("id") not in seen:
                        seen.add(m.get("id"))
                        out.append({"msg": str(m.get("id") or ""), "at": str(m["ts"])[:19], "words": str(m.get("text") or "")})
    return sorted(out, key=lambda m: m["at"], reverse=True)


def _grant(got, frm, to, msg) -> dict:
    """One message opens one switch: the pair of ids it was first used for."""
    if any(r["msg"] == msg["msg"] for r in got["rows"]):
        raise Refused(i18n.t("server.account.used", words=msg["words"][:60]))
    got["last"] += 1
    row = {"id": f"A{got['last']}", "from": frm, "to": to, "words": msg["words"][:200], "msg": msg["msg"], "at": msg["at"]}
    got["rows"] = (got["rows"] + [row])[-KEEP:]
    return row


def _pair(rows, frm, to) -> bool:
    """Whether a row opens FRM -> TO; a FRM that could not be read (UNKNOWN) counts as the one he left."""
    return any(r["to"] == to and frm in (r["from"], UNKNOWN) for r in rows)


def _decide(frm, to) -> str:
    """`allowed` or `ask` for the switch FRM -> TO; a message of his that speaks of it is written down on first use."""
    got = _load()
    if _pair(got["rows"], frm, to):
        return "allowed"
    used = {r["msg"] for r in got["rows"]}
    msg = next((m for m in _messages() if m["msg"] not in used and says(m["words"])), None)
    with _edit() as got:
        for r in got["rows"]:                    # the account he left is known now: the row covers only that one
            if r["from"] == UNKNOWN and r["to"] == to:
                r["from"] = frm
        if _pair(got["rows"], frm, to):
            return "allowed"
        if msg:
            with contextlib.suppress(Refused):
                _grant(got, frm, to, msg)
                return "allowed"
        if not any(a["from"] == frm and a["to"] == to for a in got["asks"]):
            got["asks"] = (got["asks"] + [{"from": frm, "to": to, "at": _now().isoformat(timespec="seconds"), "told": False}])[-KEEP:]
    return "ask"


def state(cwd, sid, role="dispatch", stuck=False) -> str:
    """Rule 2. STUCK: Claude Code itself said the session belongs to another account, whatever could be read here."""
    if not sid:
        return "same"
    frm, to = owner(cwd, sid), current()
    if not stuck and (not frm or not to or frm == to or not _claude(role, sid)):
        return "same"
    if frm and frm == to:
        return "same"
    try:
        return _decide(frm or UNKNOWN, to or UNKNOWN)
    except (OSError, ValueError):                # an unreadable register never gives leave by itself
        return "ask"


def flags(cwd, sid, role="dispatch") -> list:
    """What `claude -p --resume SID` needs on top: the option, only for a switch he spoke of."""
    return [FLAG] if state(cwd, sid, role) == "allowed" else []


def stuck(text) -> bool:
    """TEXT (a whole message of Claude Code's own, never part of an agent's words) is its another-account stop."""
    return bool(STUCK.match(text or ""))


class Dialog:
    """Answers the terminal's another-account dialog for a switch he spoke of: feed takes what was just drawn and gives
 the key to press. Enter goes only to a row seen under the pointer, "Copy to..." and then "Continue"; never to another.
 A key is sent only once the screen stands still and the one before has been drawn, never twice: a key still on its way
 would move the pointer under the Enter. One that is lost ends in late, and -p takes over."""
    STEPS = ((("belongstoanotheraccount", "Copyto"), r"Copyto.+", b"\x1b[B"), (("Copythissessionto", "GoBack"), "Continue", b"\x1b[A"))
    TRIES, GIVE_UP_SEC = 4, 45.0

    def __init__(self, height=0):
        self.step, self.screen, self.moves, self.was, self.since = 0, terminal.Screen(height), 0, None, time.time()

    @property
    def done(self) -> bool:
        return self.step == len(self.STEPS)

    def late(self) -> bool:
        return not self.done and (self.moves > self.TRIES or time.time() - self.since > self.GIVE_UP_SEC)

    def feed(self, chunk: bytes):
        if self.done or self.late():
            return None
        if chunk:
            return self.screen.feed(chunk)
        (title, also), target, move = self.STEPS[self.step]
        rows = self.screen.rows()
        top = next((i for i in range(len(rows) - 1, -1, -1) if title in rows[i]), None)
        at = [x[1:] for x in rows[top or 0:] if x[:1] == "\u276f"]
        if top is None or not at or not any(also in x for x in rows[top:]):
            return None
        if re.fullmatch(target, at[-1]):
            self.step, self.moves, self.was = self.step + 1, 0, None
            return b"\r"
        if at[-1] == self.was:
            return None
        self.was, self.moves = at[-1], self.moves + 1
        return move


def synthetic(ev) -> bool:
    """A transcript event Claude Code wrote itself: an agent quoting the sentence never counts."""
    return ev.get("type") == "assistant" and (ev.get("message") or {}).get("model") == "<synthetic>"


def wait(job_id, prompt):
    """Rule 4: JOB_ID stopped before PROMPT reached its session."""
    with _edit() as got:
        got["jobs"] = ([j for j in got["jobs"] if j["id"] != job_id] + [{"id": job_id, "prompt": prompt or ""}])[-KEEP:]


def due(job_state) -> list:
    """The waiting jobs that may go on now, taken off the list; JOB_STATE(id) gives `same` / `allowed` / `ask`, None to forget it."""
    if not _load()["jobs"]:
        return []
    now = {j["id"]: job_state(j["id"]) for j in _load()["jobs"]}
    with _edit() as got:
        go = [j for j in got["jobs"] if now.get(j["id"]) in ("same", "allowed")]
        got["jobs"] = [j for j in got["jobs"] if now.get(j["id"], "ask") == "ask"]
    return go


def notices() -> list:
    """The question for each switch he has not spoken of, once per switch."""
    if not any(not a["told"] for a in _load()["asks"]):
        return []
    with _edit() as got:
        new = [a for a in got["asks"] if not a["told"] and not _pair(got["rows"], a["from"], a["to"])]
        for a in got["asks"]:
            a["told"] = True
    return [i18n.t("server.account.ask", n=len(got["jobs"]))] if new else []


def allow(words) -> list:
    """His answer WORDS, which must stand in a message he wrote after being asked, opens the switch he was asked about."""
    want = re.sub(r"[\W_]+", "", str(words or "")).lower()
    with _edit() as got:
        open_ = [a for a in got["asks"] if not _pair(got["rows"], a["from"], a["to"])]
        if not open_:
            raise Refused(i18n.t("server.account.nothing"))
        ask = open_[-1]
        msg = next((m for m in _messages() if want and want in re.sub(r"[\W_]+", "", m["words"]).lower()
                    and m["at"] >= ask["at"][:19]), None)
        if not msg:
            raise Refused(i18n.t("server.account.unheard", words=str(words)[:60]))
        return [_grant(got, ask["from"], ask["to"], msg)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Account switches he spoke of.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("cwd", nargs="?")
    s.add_argument("session", nargs="?")
    sub.add_parser("allow").add_argument("--said", required=True)
    sub.add_parser("drop").add_argument("id")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "show" and a.session:
            print(f"owner {owner(a.cwd, a.session)[:8] or '?'} current {current()[:8] or '?'} -> {state(a.cwd, a.session)}")
        elif a.cmd == "show":
            got = _load()
            print("\n".join(json.dumps(r, ensure_ascii=False) for k in ("rows", "asks", "jobs") for r in got[k]) or "no account switch")
        elif a.cmd == "allow":
            print(json.dumps(allow(a.said), ensure_ascii=False))
        else:
            with _edit() as got:
                got["rows"] = [r for r in got["rows"] if r["id"] != a.id]
    except Refused as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
