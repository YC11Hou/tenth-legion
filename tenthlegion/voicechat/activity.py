#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Voice activity: is a spoken exchange in flight right now, or is this a gap between sentences?

On a redeploy restarted the service, and an agent restarted the listener, while the user was mid
conversation with the wake phrase; both cut him off. Every voice process now beats a small file here, and whatever switches
the service or the listener over to new code (core/deploy.py: the code reloader and `./tenthlegionctl redeploy`; voicectl
start's hand-over, handover.py) asks hold and switches in the next gap. A switch that is verified
first never waits for him to fall silent (he talks all the time); it only waits for the end of the sentence being
said or answered, GAP_S of quiet, and never longer than the caller's cap.

1. Beacon(source): a voice process (the Mac listener "mac", Doubao realtime "doubao", the phone call page "call")
 calls beat(active, open) as often as it likes; the file STATE/voicechat/activity/<source>.json is rewritten on
 every change and every EVERY_S while active or open: {source, pid, active, open, at, last_active}. ACTIVE = an
 exchange is under way (someone talking, an answer awaited); OPEN = the conversation is open, maybe silent (only
 used to reopen it after a listener restart, last).
2. hold(grace) -> reason or None: busy while any source is active and fresh (beat within FRESH_S), or its last
 activity was under GRACE_S (the gap, 1.5 s) ago; an active file whose process stopped beating counts as ended at
 its last beat.
3. note(text): one timestamped line in STATE/logs/voice.log (the listener's own log), so every restart, deferred or
 done, is explained where the voice turns are.
4. wait(why, max_min): block until a gap; past MAX_MIN it returns False and the caller goes ahead anyway (a verified
 switch holds no words back: the listener keeps a sentence said meanwhile and sends it on reconnect).
5. CLI (stdlib, any python): `activity.py status | hold | note TEXT | wait --why TEXT [--max-min N] | standby` (wait
 exits 0 in a gap, 1 if none came within N minutes).
6. standby / standby_asked:: turning voice off means closing the open
 conversation and waiting for the wake word again, never stopping the listener; `activity.py standby` leaves a
 request the running listener takes within a second (realtime.py tick).
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

GRACE_S = float(os.environ.get("VOICE_GRACE_S") or 1.5)    # quiet this long after a sentence = a gap to switch in
WAIT_MAX_MIN = float(os.environ.get("VOICE_WAIT_MAX_MIN") or 3)   # a switch never waits longer than this for a gap
FRESH_S = 10.0                                              # an active source silent this long has gone away
EVERY_S = 2.0
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 log lines in the interface language
REC_TZ = localtz.STORE
NAMES = {"mac": i18n.t("server.voice.activity.name_mac"), "doubao": i18n.t("server.voice.activity.name_doubao"), "call": i18n.t("server.voice.activity.name_call")}


def state_dir(state=None):
    return Path(state or jvhome.state())


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class Beacon:
    def __init__(self, source, state=None, clock=time.time):
        self.source, self.clock = source, clock
        self.path = state_dir(state) / "voicechat" / "activity" / f"{source}.json"
        self.active, self.open, self.at, self.last_active = None, None, 0.0, 0.0

    def beat(self, active, open_=False):
        active, open_, t = bool(active), bool(open_), self.clock()
        if active:
            self.last_active = t
        if (active, open_) == (self.active, self.open) and (not (active or open_) or t - self.at < EVERY_S):
            return
        self.active, self.open, self.at = active, open_, t
        try:
            _write(self.path, {"source": self.source, "pid": os.getpid(), "active": active, "open": open_, "at": t,
                               "last_active": self.last_active})
        except OSError:
            pass                    # never let bookkeeping break the conversation

    def resume(self, open_):
        """This process restarts itself (audio device changed): its successor reopens the conversation if OPEN_."""
        try:
            _write(self.path, {"source": self.source, "pid": os.getpid(), "active": False, "open": bool(open_),
                               "resume": bool(open_), "at": self.clock(), "last_active": self.last_active})
        except OSError:
            pass


def sources(state=None):
    out = []
    for p in sorted((state_dir(state) / "voicechat" / "activity").glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def last(source, state=None):
    """SOURCE's latest record, or None."""
    try:
        return json.loads((state_dir(state) / "voicechat" / "activity" / f"{source}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def hold(grace=None, state=None, t=None):
    """Why a restart must wait now (Chinese, for logs), or None when no conversation is on or just ended."""
    grace, t = GRACE_S if grace is None else grace, t or time.time()
    why = []
    for s in sources(state):
        name = NAMES.get(s.get("source"), s.get("source") or "?")
        last = s.get("last_active") or 0
        if s.get("active") and t - (s.get("at") or 0) < FRESH_S:
            why.append(i18n.t("server.voice.activity.active", name=name))
        elif s.get("active"):
            last = max(last, s.get("at") or 0)
            if t - last < grace:
                why.append(i18n.t("server.voice.activity.heartbeat_lost", name=name, v=t - last))
        elif last and t - last < grace:
            why.append(i18n.t("server.voice.activity.just_said", name=name, v=t - last))
    return i18n.t("server.voice.activity.sep").join(why) or None


def note(text, state=None):
    p = state_dir(state) / "logs" / "voice.log"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"voice: [restart {datetime.now(REC_TZ):%m-%d %H:%M:%S}] {text}\n")
    except OSError:
        pass


def wait(why, max_min=None, state=None, poll=0.2, out=print):
    """Block until a gap (logging the wait once in voice.log); False when none came within MAX_MIN: go ahead then."""
    max_min = WAIT_MAX_MIN if max_min is None else max_min
    end, said = time.time() + max_min * 60, False
    while True:
        h = hold(state=state)
        if not h:
            if said:
                note(i18n.t("server.voice.activity.gap_found", why=why), state)
            return True
        if not said:
            note(i18n.t("server.voice.activity.gap_wait", why=why, h=h), state)
            out(i18n.t("server.voice.activity.gap_wait_out", h=h))
            said = True
        if time.time() >= end:
            note(i18n.t("server.voice.activity.gap_timeout", max_min=max_min, why=why), state)
            return False
        time.sleep(poll)


def standby(state=None):
    """Ask the running listener to close its conversation and wait for the wake phrase (the listener keeps running)."""
    p = state_dir(state) / "voicechat" / "standby.request"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(time.time()), encoding="utf-8")
    note(i18n.t("server.voice.activity.standby"), state)


def standby_asked(state=None):
    """True once per request (the file is consumed)."""
    p = state_dir(state) / "voicechat" / "standby.request"
    try:
        p.unlink()
        return True
    except OSError:
        return False


def _fill(key, args):
    """i18n text of KEY with NAME=VALUE ARGS (values kept verbatim, leading spaces included)."""
    return i18n.t(key, **dict(x.split("=", 1) for x in args if "=" in x))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("hold")
    sub.add_parser("standby")
    n = sub.add_parser("note")
    n.add_argument("text")
    n.add_argument("args", nargs="*", help="NAME=VALUE placeholders when --key is given")
    n.add_argument("--key", action="store_true", help="TEXT is an i18n key (server.voice.ctl.*), filled from ARGS")
    tx = sub.add_parser("text")      # print an i18n text, for shell callers (voicectl)
    tx.add_argument("key")
    tx.add_argument("args", nargs="*")
    w = sub.add_parser("wait")
    w.add_argument("--why", required=True)
    w.add_argument("--max-min", type=float, default=None)
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(sources(), ensure_ascii=False, indent=1))
        print(hold() or "free")
        return 0
    if a.cmd == "hold":
        h = hold()
        print(h or "free")
        return 1 if h else 0
    if a.cmd == "standby":
        standby()
        print("standby requested: the conversation closes, the listener waits for 'the wake phrase'")
        return 0
    if a.cmd == "note":
        note(_fill(a.text, a.args) if a.key else a.text)
        return 0
    if a.cmd == "text":
        print(_fill(a.key, a.args))
        return 0
    return 0 if wait(a.why, a.max_min) else 1


if __name__ == "__main__":
    sys.exit(main())
