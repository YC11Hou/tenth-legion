#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""What shows that his interview or test is on when he said nothing: nothing may disturb him in it,
also when he forgot to say so. examtime.watch decides with look:
 live "recording": the screen recorder is writing (its status file, read only); "call": a meeting app holds the
 microphone, or plays while it already counts; WeChat or a browser in the microphone around a planned one; "talk":
 WeChat, QQ, WhatsApp or a browser that records and plays at once, at any hour (a voice message or dictation only records)
 sessions planned ones: his reminders (state/reminders.json) and the planned rows of today's Timeline, each with its start
Everything here only reads; an unreadable source is no sign.

 python3 tenthlegion/core/examsigns.py what is seen now
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TENTHLEGION = Path(__file__).resolve().parents[1]
for p in (TENTHLEGION, TENTHLEGION / "dispatch"):
    if str(p) not in sys.path:
        sys.path.append(str(p))
from core import examtime, home, i18n, localtz  # noqa: E402

RECORDER = Path.home() / ".recorder-status.json"
MEETING = ("com.larksuite.", "com.electron.lark", "com.bytedance.lark", "com.bytedance.ee.", "com.tencent.meeting", "us.zoom.",
           "com.microsoft.teams", "com.cisco.webex", "com.webex.", "com.tencent.wework",
           "com.skype.", "com.apple.facetime")
OTHER = ("com.tencent.xinwechat", "com.google.chrome", "com.apple.safari", "com.apple.webkit", "com.microsoft.edgemac", "com.openai.atlas",
         "company.thebrowser.", "org.mozilla.", "com.tencent.qq", "net.whatsapp.")
CHAT = ("com.tencent.xinwechat", "com.tencent.qq", "net.whatsapp.")          # what still plays keeps their call; a browser also plays music
LEN_S, NEAR_S, ROWS_S = 90 * 60, 15 * 60, 60       # a planned one without an end; round it any call counts; the Timeline at most this often
WHEN = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})\s*(?:[(\uff08][^)\uff09]{1,4}[)\uff09])?\s*(\d{1,2}):(\d{2})(?:\s*[-\u2013~\uff5e]\s*(\d{1,2}):(\d{2}))?")
_audio = {"thread": None, "got": ((), ())}
_rows = {}


def _json(path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 1. a call or a recording

def recording(path=None) -> bool:
    d = _json(path or RECORDER)
    if d.get("state") != "recording" or not isinstance(d.get("pid"), int):
        return False
    try:
        os.kill(d["pid"], 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _ask_audio():
    from voicechat import macaudio
    _audio["got"] = (tuple(macaudio.recorders()), tuple(macaudio.players()))


def audio(wait=3.0) -> tuple:
    """(apps in the microphone, apps playing), asked beside the caller: a stuck coreaudiod never holds up the watch."""
    t = _audio["thread"]
    if t is None or not t.is_alive():
        _audio["got"] = ((), ())
        t = _audio["thread"] = threading.Thread(target=_ask_audio, name="exam-audio", daemon=True)
        t.start()
    t.join(wait)
    return ((), ()) if t.is_alive() else _audio["got"]


def live(mic, playing, near, rec) -> list:
    """MIC / PLAYING: bundle ids. An app that only plays is "heard": it keeps a call going (he is muted), never starts one."""
    def has(apps, names):
        return any(a.lower().startswith(names) for a in apps)
    out = ["recording"] if rec else []
    if has(mic, MEETING) or near and has(mic, OTHER):
        out.append("call")
    elif any(has(mic, (n,)) and has(playing, (n,)) for n in OTHER):
        out.append("talk")
    elif has(playing, MEETING + CHAT):
        out.append("heard")
    return out


# ---------------------------------------------------------------- 2. what is planned

def reminders(now, entries=None) -> list:
    """Interviews and tests with a clock time in their title; a deadline is none, nor is one AI Legion itself deleted."""
    rows, out = _json(home.state("reminders.json")).get("entries") if entries is None else entries, []
    for e in (rows.values() if isinstance(rows, dict) else rows or []):
        title, m = str(e.get("title") or ""), None          # without its brackets: "(about 30 min)" and the like read as the preparing of one
        if e.get("kind") != "deadline" and e.get("status") != "deleted" and examtime.is_exam(re.sub(r"[(\uff08][^()\uff08\uff09]*[)\uff09]", " ", title)):
            m = next((m for m in WHEN.finditer(title) if not re.search(i18n.heard("patterns.tripjob.old") + r"\s*$", title[:m.start()])), None)
        if not m:
            continue
        zone = ZoneInfo("Asia/Shanghai" if re.search(r"(?:local|GMT\+8|UTC\+8|" + i18n.heard("patterns.tripjob.zone") + r")\s*$", title[:m.start()])
                        else e.get("tz") or str(localtz.STORE))
        try:
            at = datetime(datetime.fromtimestamp(now, zone).year, *(int(x) for x in m.groups()[:4]), tzinfo=zone)
            end = at.replace(hour=int(m[5]), minute=int(m[6])) if m[5] else None
            due = datetime.strptime(e["due"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(e.get("tz") or str(localtz.STORE))) if e.get("due") else at
        except (ValueError, KeyError):
            continue
        end = end + timedelta(days=1) if end and end <= at else end
        out.append({"key": str(e.get("id") or title), "at": at.timestamp(), "end": end.timestamp() if end else 0, "why": title[:80],
                    "due": due.timestamp(), "live": e.get("status") == "live"})
    return out


def _read_rows():
    code = ("import json, tl_service as t, tl_line as l\nfrom datetime import datetime\nnow = datetime.now(t.TZ)\nv = t.week_view(now.date(), now)\n"
            "print(json.dumps([[r['base'], r['slot']] for d in v['days'] if d['today'] for r in d['rows'] if r['status'] == 'todo' and r['slot']"
            " and not l.AUTO_RE.search(r['name'])]))")
    import frontgate
    try:
        out = subprocess.run([os.environ.get("DISPATCH_PY") or "python3", "-c", code], cwd=str(frontgate.TIMELINE), capture_output=True, text=True, timeout=20)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def planned(now, read=None) -> list:
    """[[name, "HH:MM-HH:MM"]] of today's Timeline rows not begun, read again only after a note was written or the day turned."""
    import frontgate
    if not _rows or now - _rows["at"] >= ROWS_S:
        mark = [frontgate.notes_store.mark(), str(datetime.fromtimestamp(now, localtz.zone()).date())]
        if not _rows or mark != _rows["mark"] or not mark[0]:
            rows = (read or _read_rows)()
            if rows is not None:
                _rows.update(mark=mark, rows=rows)
        _rows.setdefault("rows", [])
        _rows.setdefault("mark", None)
        _rows["at"] = now
    return _rows["rows"]


def timeline(now, rows) -> list:
    day, out = datetime.fromtimestamp(now, localtz.zone()), []
    for name, slot in rows:
        m = re.fullmatch(r"(\d\d):(\d\d)-(\d\d):(\d\d)", slot or "")
        if m and examtime.is_exam(name) and not re.search(i18n.heard("patterns.exam.about"), name, re.I):
            a, b = (day.replace(hour=int(h) % 24, minute=int(n), second=0, microsecond=0).timestamp() for h, n in ((m[1], m[2]), (m[3], m[4])))
            out.append({"key": f"row {int(a)}", "at": a, "end": b if b > a else 0, "why": name[:80], "due": a, "live": True})
    return out


def known(now) -> list:
    """The planned ones still standing, from what watch's look every 15 s has read already: one small file, no Notes."""
    try:
        stood = _json(home.state("exam.json")).get("plan") or {}        # one he ticked off after its alarm rang is on
        return [s for s in reminders(now) + timeline(now, _rows.get("rows") or []) if s["live"] or stood.get(s["key"], 0) >= s["due"] - 60]
    except Exception:                   # noqa: BLE001 (unreadable: none is known)
        return []


def ends(exam, now) -> float:
    """When the test or interview EXAM is thought to be over: its planned end, else an hour and a half after it began."""
    on = [s for s in known(now) if s["at"] - examtime.EARLY_S - 60 <= max(now, exam["start"]) < (s["end"] or s["at"] + LEN_S)]
    end = max([s["end"] or s["at"] + LEN_S for s in on] or [min(exam["start"] + LEN_S, exam.get("until") or exam["start"] + LEN_S)])
    return end if end > now else now + NEAR_S


def look(now=None) -> dict:
    now = time.time() if now is None else now
    out = {"live": [], "sessions": []}
    for part in (lambda: reminders(now), lambda: timeline(now, planned(now))):
        try:
            out["sessions"] += part()
        except Exception:               # noqa: BLE001 (one unreadable source never hides the others)
            from core.config import log
            log.exception("exam signs: a source could not be read")
    near = any(s["at"] - NEAR_S <= now < (s["end"] or s["at"] + LEN_S) for s in out["sessions"])
    rec = recording()
    out["live"] = live(*audio(), near or rec, rec)
    return out


if __name__ == "__main__":
    print(json.dumps(look(), ensure_ascii=False, indent=1))
