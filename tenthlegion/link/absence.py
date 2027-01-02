# SPDX-License-Identifier: MIT
"""Is the phone's own app there, since when not, and why (the user a notification came as a text
message 109 s after he had closed the app in the app switcher, and nothing on record said so).

notify.py asks before it uses the iMessage bridge:
1. wait: seconds the bridge still holds back. The app is usually back soon (a dropped connection in seconds, a closed
 app by iOS's app refresh or when he opens it), and then it shows the message itself. HOLD_S after it went, or after the
 oldest message that waits, whichever is earlier; while it stays away one iMessage per FOLD_S carries all of them.
2. why: what goes into state/link/notify.jsonl with every iMessage:
 closed the app said so itself as it was ended (`alive` what=term, KeepAlive.swift ending)
 closed_likely it was gone within GOING_S of going to the background, which only closing it in the switcher does
 install a build was installed on the phone just then, which ends the app (dispatch/phoneguard.py ledger)
 no_answer its socket is up but it did not answer: suspended or stuck
 refused it answered that it may not show notifications, or could not
 lost the connection ended in the middle of a stay: no network, suspended or ended by iOS, not told apart here
 no_app no build that can show its own notifications is paired, or that is switched off
`python3 tenthlegion/link/absence.py [DAYS]` prints every iMessage of the last days with its reason.
Python 3.9 compatible.
"""
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

HOLD_S = 300
FOLD_S = 900
GOING_S = 3
INSTALL_S = 180      # an install is noted right before it starts; the app's socket ends with it


def phone_actions(since: float, until: float) -> list:
    folder = str(Path(__file__).resolve().parents[1] / "dispatch")
    if folder not in sys.path:
        sys.path.append(folder)
    try:
        import phoneguard
        return phoneguard.actions(since, until)
    except Exception:      # a reason is a note, never a cause to lose the notification
        return []


class Absence:
    def __init__(self, hold_s: float = HOLD_S, fold_s: float = FOLD_S, actions=phone_actions, clock=time.time):
        self.hold_s, self.fold_s, self.actions, self.clock = hold_s, fold_s, actions, clock
        self.devs = {}           # dev -> {gone, silent, enter, term}
        self.texted = 0.0        # when the last iMessage went out
        self.on_back = None      # called once a missing app is heard of again

    def of(self, dev: str) -> dict:
        return self.devs.setdefault(dev, {"gone": None, "silent": False, "enter": 0.0, "term": False})

    def presence(self, dev: str, online: bool, at: float = None):
        d = self.of(dev)
        if online:
            return self.heard(dev)
        if d["gone"] is None or d["silent"]:
            d["gone"], d["silent"] = self.clock() if at is None else at, False

    def heard(self, dev: str, what: str = ""):
        """Any word of the app itself: it runs, unless that word is that it is being ended."""
        d, now = self.of(dev), self.clock()
        if what == "term":
            d["term"], d["gone"], d["silent"] = True, now, False
            return
        if what == "enter":
            d["enter"] = now
            if d["term"] and now - d["gone"] < GOING_S:      # sent just before the last word, came just after it
                return
        was, d["gone"], d["silent"], d["term"] = d["gone"], None, False, False
        if was is not None and self.on_back:
            self.on_back()

    def unanswered(self, dev: str):
        d = self.of(dev)
        if d["gone"] is None:
            d["gone"], d["silent"] = self.clock(), True

    def since(self, dev: str) -> float:
        d = self.of(dev)
        if d["gone"] is None:       # never seen since this connector started
            d["gone"] = self.clock()
        return d["gone"]

    def wait(self, dev: str, oldest: float) -> float:
        now, gone = self.clock(), self.since(dev)
        until = self.texted + self.fold_s if self.texted >= gone else min(gone, oldest) + self.hold_s
        return max(0.0, until - now)

    def why(self, dev: str) -> dict:
        d, gone = self.of(dev), self.since(dev)
        if d["term"]:
            why = "closed"
        elif d["silent"]:
            why = "no_answer"
        elif self.actions(gone - INSTALL_S, gone + GOING_S):
            why = "install"
        elif 0 <= gone - d["enter"] <= GOING_S:
            why = "closed_likely"
        else:
            why = "lost"
        return {"why": why, "gone": round(gone, 1), "away_s": int(self.clock() - gone)}


def main(argv) -> int:
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from core import home, localtz
    path = Path(os.environ.get("TENTHLEGION_LINK_DIR") or home.own_state("link")) / "notify.jsonl"
    since = time.time() - 86400 * float(argv[0] if argv else 7)
    try:
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError) as e:
        print(f"no record yet: {e}")
        return 1
    rows = [r for r in rows if r.get("way") == "imessage" and r["at"] >= since]
    for r in rows:
        why = r.get("reason") or {}
        away = f"  app away {why['away_s'] // 60} min" if "away_s" in why else ""
        print(f"{datetime.fromtimestamp(r['at'], localtz.zone()):%m-%d %H:%M:%S %Z}  messages {r['n']}"
              f"  why={why.get('why', 'not recorded')}{away}{'' if r.get('ok') else '  NOT SENT'}")
    print(f"{len(rows)} iMessages")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
