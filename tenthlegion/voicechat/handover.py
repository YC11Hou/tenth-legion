# SPDX-License-Identifier: MIT
"""Listener hand-over: the new listener is up and checked before the old one leaves, and it leaves in a gap.

An update must switch over verified and with no gap, not wait for him to fall silent (he talks
all the time). One launchd label cannot hold two processes (bootstrap fails while the old one still exits), so
voicectl alternates two labels (ai.tenthlegion.voice / ai.tenthlegion.voice.b) and runs `listener.py check` first:
1. new process, standby: everything is built (wake model, VAD, recognizer, mic, service link) before it looks at
 STATE/voicechat/listener.pid; if that older listener is alive it writes STATE/voicechat/handover.json
 {pid, old, ready}, throws its own mic frames and link lines away (the old one still answers), and waits until the
 old process has gone (at most TAKEOVER_MAX_S, then SIGKILL), then records itself in listener.pid and goes live; an
 open conversation reopens there (ImeChat.resume).
2. voicectl waits READY_S for that ready mark; none -> it boots the new label out and the old listener keeps serving
 (the fallback); ready -> it boots the old label out (SIGTERM).
3. old process, Retire: SIGTERM does not stop it; it serves on until its successor is ready and alive and no exchange
 is in flight (or RETIRE_MAX_S after ready), then exits. The plist's ExitTimeOut keeps launchd from killing it first.
4. turned off (voicectl stop): STATE/voicechat/stopped.json is written before the labels are booted out, so the
 SIGTERM is not taken for a hand-over and the listener exits at once (.b kept listening); voicectl start
 clears it, and a redeploy hand-over does not start a listener that was turned off.
Every step leaves a line in voice.log (activity.note). Stdlib only.
"""
import json
import os
import signal
import time

from voicechat import activity
from core import i18n  # log lines in the interface language

TAKEOVER_MAX_S = 4 * 3600.0   # a new listener waits this long for the old one: never mid-conversation 
RETIRE_MAX_S = 20.0        # an old listener leaves at most this long after its successor is ready, gap or not
RETIRE_OWED_MAX_S = 90.0   #... unless a brain answer is still owed or playing (17 cut one mid-sentence)


def _paths(state=None):
    d = activity.state_dir(state) / "voicechat"
    return d / "listener.pid", d / "handover.json"


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def stopped(state=None):
    """Voice was turned off by voicectl stop and not started again: {at, by} or None."""
    return _read(activity.state_dir(state) / "voicechat" / "stopped.json")


def standby(drain, state=None, sleep=time.sleep, clock=time.time):
    """Call once the new process is fully built. Returns the old pid it took over from (None: there was none)."""
    pidfile, hand = _paths(state)
    me, old = os.getpid(), (_read(pidfile) or {}).get("pid")
    if old and old != me and pid_alive(old):
        t0 = clock()
        activity._write(hand, {"pid": me, "old": old, "ready": t0})
        activity.note(i18n.t("server.voice.handover.ready", me=me, old=old), state)
        while pid_alive(old) and clock() - t0 < TAKEOVER_MAX_S:
            drain()
            sleep(0.05)
        if pid_alive(old):
            os.kill(old, signal.SIGKILL)
            activity.note(i18n.t("server.voice.handover.forced", old=old, int=int(TAKEOVER_MAX_S)), state)
        drain()
        activity.note(i18n.t("server.voice.handover.took_over", me=me, int=int((clock() - t0) * 1000)), state)
    else:
        old = None
    activity._write(pidfile, {"pid": me, "at": clock()})
    return old


class Retire:
    """SIGTERM = a successor is coming: keep serving until it is ready, then leave in the next gap."""

    def __init__(self, state=None, clock=time.time, install=True):
        self.state, self.clock, self.asked = state, clock, None
        if install:
            signal.signal(signal.SIGTERM, self.term)

    def term(self, *_):
        if self.asked is None:
            self.asked = self.clock()
            activity.note(i18n.t("server.voice.handover.handover_asked", getpid=os.getpid()), self.state)

    def due(self, busy, owed=False, talking=False):
        """True when this process should exit now (BUSY = an exchange is in flight, OWED = a brain answer is
 still owed or being said: it waits up to RETIRE_OWED_MAX_S; TALKING = his conversation is open: never,
)."""
        if self.asked is None:
            return False
        if stopped(self.state):                 # voice turned off, not a hand-over: leave now
            activity.note(i18n.t("server.voice.handover.exit_off", getpid=os.getpid()), self.state)
            return True
        h = _read(_paths(self.state)[1]) or {}
        if h.get("old") != os.getpid() or not pid_alive(h.get("pid")):
            return False                        # no live successor yet: this one stays the ear (fallback)
        if talking:
            return False
        late = self.clock() - (h.get("ready") or 0) >= (RETIRE_OWED_MAX_S if owed else RETIRE_MAX_S)
        if busy and not late:
            return False
        activity.note(i18n.t("server.voice.handover.exit_handed", getpid=os.getpid(), v=i18n.t("server.voice.handover.gap") if not busy else i18n.t("server.voice.handover.waited_full", n=int(RETIRE_MAX_S)), get=h.get('pid')), self.state)
        return True


def leave_note(tid, texts, state=None):
    """The old listener's last reply that was not fully voiced, for the successor to read whole."""
    if texts:
        activity._write(_paths(state)[1].with_name("handover-unsaid.json"), {"at": time.time(), "tid": tid, "texts": texts})


def take_note(state=None, max_age=300.0):
    """The note leave_note left, once, if fresh; else None."""
    p = _paths(state)[1].with_name("handover-unsaid.json")
    note = _read(p)
    try:
        p.unlink()
    except OSError:
        pass
    return note if note and note.get("texts") and time.time() - note.get("at", 0) < max_age else None


def drain_queue(q):
    """Throw away what a standby process heard: the old listener is still the one answering."""
    def go():
        try:
            while True:
                q.get_nowait()
        except Exception:                       # noqa: BLE001 (queue.Empty)
            pass
    return go
