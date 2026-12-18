#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Crash and abnormal-exit reports from the native apps.

The iPhone app keeps a run record (start, every foreground / background switch, its bundle path) and a crash file its
signal / exception handlers write (LinkKit ExitLog.swift); MetricKit adds Apple's own diagnostics. On the next launch
anything unclean is POSTed to /api/client/crash (through the relay or the Funnel) and lands here:
 state/crash/reports/<record date>/<HHMMSS>-<kind>.json the report as sent, plus `cause` and matching phone actions
 state/crash/reports.jsonl one index line per report
Kinds: crash (signal / uncaught exception, with stack), metrickit (Apple's crash / hang diagnostic), reinstalled (a new
build replaced the running app), exit-fg (ended while in front without a crash: killed by a devicectl launch / install,
the watchdog or memory), exit-bg (reclaimed in the background, normal iOS). The cause names an agent's phone action
(dispatch/phoneguard.py ledger) around the exit when there is one.
Errors of the web page itself (static/js/errors.js, /api/client/error, 2026-12-17 "Maximum call stack size exceeded") land in
state/crash/page-errors.jsonl, see PageErrors below.
CLI: crashlog.py list [--hours N] | show <file> | pages [--hours N]. Python 3.9 compatible, stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402 record clock (config record_timezone)
STORE_TZ = localtz.STORE
KINDS = ("crash", "metrickit", "reinstalled", "exit-fg", "exit-bg")
MAX_BYTES = 2 << 20


def root() -> Path:
    return Path(os.environ.get("TENTHLEGION_CRASH_DIR") or jvhome.state("crash"))


def phone_actions(since: float, until: float) -> list:
    sys.path.insert(0, str(TENTHLEGION / "dispatch"))
    try:
        import phoneguard
        return phoneguard.actions(since, until)
    except Exception:
        return []


def cause(rep: dict) -> str:
    """One Chinese line: why the app went away."""
    kind = rep.get("kind")
    acts = rep.get("phone_actions") or []
    if kind == "crash":
        what = (rep.get("exception") or {}).get("name") or rep.get("signal") or "?"
        return i18n.t("server.crashlog.crash", what=what) + (i18n.t("server.crashlog.crash_reason", reason=(rep.get('exception') or {}).get('reason')) if (rep.get("exception") or {}).get("reason") else "")
    if kind == "metrickit":
        return i18n.t("server.crashlog.metrickit") + str(rep.get("summary") or i18n.t("server.crashlog.metrickit_see"))
    if acts:
        a = acts[-1]
        return i18n.t("server.crashlog.phone_action", v1=a.get('job') or '?', v3=a.get('command', '')[:120])
    if kind == "reinstalled":
        return i18n.t("server.crashlog.reinstalled")
    if kind == "exit-fg":
        return i18n.t("server.crashlog.exit_fg")
    return i18n.t("server.crashlog.exit_bg")


def save(rep: dict, received: float = None) -> dict:
    """Store one report; returns the index line written."""
    received = time.time() if received is None else received
    kind = rep.get("kind") if rep.get("kind") in KINDS else "exit-fg"
    rep = dict(rep, kind=kind, received=received)
    run = rep.get("run") or {}
    last = float(run.get("last") or run.get("start") or received - 600)
    rep["phone_actions"] = phone_actions(last - 120, float(rep.get("detected") or received) + 5)
    rep["cause"] = cause(rep)
    stamp = datetime.fromtimestamp(received, STORE_TZ)
    day = root() / "reports" / stamp.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"{stamp.strftime('%H%M%S')}-{kind}-{int(received * 1000) % 1000:03d}.json"
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    line = {"received": round(received, 3), "kind": kind, "cause": rep["cause"], "app": rep.get("app"),
            "device": rep.get("model"), "exit_at": run.get("last"), "file": str(path.relative_to(root()))}
    with (root() / "reports.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line


def accept(body) -> tuple:
    """(index line, None) or (None, error) for one POSTed body (a report or a list of reports)."""
    reps = body if isinstance(body, list) else [body]
    if not reps or not all(isinstance(r, dict) for r in reps) or len(json.dumps(body)) > MAX_BYTES:
        return None, "bad report"
    lines = [save(r) for r in reps[:20]]
    return lines, None


def rows(hours: float = 48) -> list:
    out, cut = [], time.time() - hours * 3600
    try:
        for raw in (root() / "reports.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            if float(r.get("received") or 0) >= cut:
                out.append(r)
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- errors of the web page

FRAME = re.compile(r"^\s*(?:at\s+(?P<fn8>[^()]*?)\s*\(?|(?P<fn>[^@\s]{0,80})@)(?P<url>\S+?):(?P<line>\d+):(?P<col>\d+)\)?\s*$")
NATIVE = re.compile(r"^\s*(?P<fn>[\w.$ ]{0,60})@?\[native code\]\s*$")
QUOTED = re.compile(r"\"[^\"]*\"?|'[^']*'?|`[^`]*`?|\u201c[^\u201d]*\u201d?|\u300c[^\u300d]*\u300d?")
OF_CODE = re.compile(r"\((?:evaluating|reading|near) '[^']{0,120}'\)")       # the engine quoting our source, not data
LINK_DOWN = re.compile(r"Load failed|Failed to fetch|NetworkError|network connection|AbortError|aborted|timed? ?out", re.I)
WORD = re.compile(r"[^\w.:/-]", re.A)


def said(message) -> str:
    """An error's message without what it quotes: a parser quotes the text it choked on, which may be a chat message."""
    text, code = " ".join(str(message or "").split()), []

    def hold(m):
        code.append(m.group(0))
        return f"\0{len(code) - 1}\0"
    text = QUOTED.sub('"..."', OF_CODE.sub(hold, text))
    return re.sub(r"\0(\d+)\0", lambda m: code[int(m.group(1))], text)[:300]


def place(url) -> str:
    """/static/js/app.js?v=12 of a script's address; anything else (a data: or blob: address) only by its scheme."""
    m = re.search(r"/static/[\w./-]{1,120}", str(url or ""), re.A)
    if m:
        v = re.search(r"[?&]v=(\d{1,12})", str(url))
        return m.group(0) + (f"?v={v.group(1)}" if v else "")
    return "(page)" if re.match(r"(https?|tenthlegion):", str(url or "")) else WORD.sub("", str(url or "").split(":")[0])[:20]


def frames(stack) -> list:
    """The stack's call lines, "function file:line:col"; any other line (V8 repeats the message there) is dropped."""
    out = []
    for raw in str(stack or "").splitlines()[:200]:
        m = FRAME.match(raw)
        if m:
            fn = re.sub(r"[^\w.$<> ]", "", m.group("fn8") or m.group("fn") or "", flags=re.A)[:80]
            out.append(f"{fn or '(top)'} {place(m.group('url'))}:{m.group('line')}:{m.group('col')}")
        elif NATIVE.match(raw):
            out.append(f"{NATIVE.match(raw).group('fn').strip() or '?'} [native code]")
    return out


def culprit(rows) -> str:
    """The frame that names an error: the first of ours, or in endless recursion one of the loop (its top is chance)."""
    ours = [r for r in rows if "/static/" in r]
    many = Counter(ours)
    most = max(many.values(), default=0)
    return "" if not ours else ours[0] if most < 4 else min(r for r, k in many.items() if k * 2 >= most)


class PageErrors:
    """One line per error in state/crash/page-errors.jsonl and tenthlegion.log. The same one (message + culprit) is written once
 in AGAIN seconds with how often it came between, HOURLY lines an hour at most; one with a script's line that was not
 seen in a day goes to TELL(line), DAILY of them a day. Called off the event loop."""
    AGAIN, HOURLY, DAILY, KEEP = 600, 60, 3, 2 << 20

    def __init__(self, tell=None):
        self.tell, self.lock = tell, threading.Lock()
        self.last, self.hour, self.told = None, deque(), deque()     # last: error -> [when written, how often since]

    def path(self) -> Path:
        return root() / "page-errors.jsonl"

    def known(self, now) -> dict:
        """What the last day's lines hold, read once after a start: a restart neither repeats nor tells again."""
        out = {}
        try:
            for raw in self.path().read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(raw)
                    if now - r["received"] < 86400:
                        out[r["key"]] = [r["received"], 0]
                        if r.get("told"):
                            self.told.append(r["received"])
                except (ValueError, KeyError, TypeError):
                    continue
        except OSError:
            pass
        return out

    def add(self, body, device="", now=None):
        """(line written or None, "logged" | "repeat" | "limited" | "bad")."""
        now = time.time() if now is None else now
        if not isinstance(body, dict) or not (body.get("message") or body.get("stack")):
            return None, "bad"

        def num(k):
            try:
                return max(0, int(float(body.get(k) or 0)))
            except (TypeError, ValueError, OverflowError):
                return 0

        def word(k, n=24):
            return WORD.sub("", str(body.get(k) or ""))[:n]
        rows, text = frames(body.get("stack")), said(body.get("message"))
        where = f"{place(body.get('file'))}:{num('line')}:{num('col')}" if body.get("file") else ""
        from_ = culprit(rows) or (where if "/static/" in where else "")
        key = f"{text[:160]} | {re.sub(r'[?]v=[0-9]+', '', from_)}"
        with self.lock:
            if self.last is None:
                self.last = self.known(now)
            was = self.last.get(key)
            if was and now - was[0] < self.AGAIN:
                was[1] += 1 + num("more")
                return None, "repeat"
            while self.hour and now - self.hour[0] >= 3600:
                self.hour.popleft()
            if len(self.hour) >= self.HOURLY:
                return None, "limited"
            self.hour.append(now)
            while self.told and now - self.told[0] >= 86400:
                self.told.popleft()
            new = (not was or now - was[0] >= 86400) and bool(from_) and not LINK_DOWN.search(text) and len(self.told) < self.DAILY
            if new:
                self.told.append(now)
            at = num("at") / 1000
            line = {"received": round(now, 3), "at": at if 0 < at <= now else round(now, 3), "kind": word("kind") or "error", "message": text,
                    "from": from_, "where": where, "page": word("page"), "conv": word("conv"), "ui": num("ui"), "device": device,
                    "shell": word("shell"), "form": word("form"), "again": num("more") + (was[1] if was else 0), "told": new, "key": key, "stack": rows}
            self.last[key] = [now, 0]
            if len(self.last) > 500:
                self.last = dict(sorted(self.last.items(), key=lambda kv: -kv[1][0])[:250])
            p = self.path()
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists() and p.stat().st_size > self.KEEP:
                p.replace(p.with_suffix(".old.jsonl"))
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        if new and self.tell:
            self.tell(line)
        return line, "logged"

    @staticmethod
    def brief(line) -> str:
        """An error for the chat that is asked to look into it: what, where, on which page, the top of its stack."""
        return i18n.t("prompts.crashlog.page_error", at=local(line["at"]), message=line["message"], place=line["from"], page=line["page"] or "?",
                      conv=line["conv"] or "?", ui=local(line["ui"]) if line["ui"] else "?", device=line["device"] or line["shell"] or "?",
                      stack="\n".join(line["stack"][:12]))


def page_rows(hours: float = 48) -> list:
    out, cut, p = [], time.time() - hours * 3600, PageErrors().path()
    for f in (p.with_suffix(".old.jsonl"), p):
        try:
            for raw in f.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                if float(r.get("received") or 0) >= cut:
                    out.append(r)
        except OSError:
            continue
    return out


def local(ts) -> str:
    sys.path.insert(0, str(TENTHLEGION))
    try:
        from core import localtz
        dt = datetime.fromtimestamp(float(ts), localtz.zone())
        return dt.strftime("%m/%d %H:%M:%S ") + localtz.abbr(dt)
    except Exception:
        return datetime.fromtimestamp(float(ts), STORE_TZ).strftime("%m/%d %H:%M:%S ") + localtz.STORE_ABBR


def main(argv) -> int:
    if argv[:1] == ["list"]:
        hours = float(argv[argv.index("--hours") + 1]) if "--hours" in argv else 48
        for r in rows(hours):
            when = local(r["exit_at"]) if r.get("exit_at") else local(r["received"])
            print(f"{when}  {r['kind']:<11} {r.get('app') or '?':<12} {r['cause']}  [{r['file']}]")
        return 0
    if argv[:1] == ["pages"]:
        hours = float(argv[argv.index("--hours") + 1]) if "--hours" in argv else 48
        for r in page_rows(hours):
            print(f"{local(r['at'])}  {r['kind']}  {r['message']}  [{r['page'] or '?'} {r['conv']} {r['device'] or r['shell']} ui {local(r['ui']) if r['ui'] else '?'}"
                  + (f", {r['again']} more before" if r["again"] else "") + "]" + "".join(f"\n    {x}" for x in r["stack"] or [r["where"]]))
        return 0
    if argv[:1] == ["show"] and len(argv) > 1:
        p = Path(argv[1])
        p = p if p.is_absolute() else root() / p
        print(p.read_text(encoding="utf-8"))
        return 0
    print(re.sub(r"\n\s*", "\n", "usage: crashlog.py list [--hours N] | show <file> | pages [--hours N]"), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
