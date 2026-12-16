# SPDX-License-Identifier: MIT
"""the wake phrase on / off: what is really running, read from the one off mark voicectl keeps plus launchd.

STATE/voicechat/stopped.json is the only switch state (written by voicectl alone). No mark = on is wanted. The mark's
"phase" says why it is there: absent = turned off, "starting" = a start is checking itself, "failed" + "why" = the last
start did not come up, so everything was put back to off. The settings page, `./tenthlegionctl voice...` and the chat all
go through voicectl; nothing here starts or stops anything.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voicechat import activity, handover

LABEL = "ai.tenthlegion.voice"
STARTING_MAX_S = 150.0      # a start that died half way leaves its mark; after this it counts as off


def labels():
    base = os.environ.get("VOICE_LABEL") or LABEL
    return [base, base + ".b"]


def label_pid(label, run=subprocess.run):
    """(loaded, pid or None) of a launchd label."""
    r = run(["launchctl", "list", label], capture_output=True, text=True, timeout=10)
    if r.returncode:
        return False, None
    pid = next((l.split("=")[1].strip(" ;") for l in r.stdout.splitlines() if '"PID"' in l), "")
    return True, int(pid) if pid.isdigit() else None


def wanted(state=None):
    """May anything that serves only the wake phrase run now? One stat call, for the service's own loops."""
    return not (activity.state_dir(state) / "voicechat" / "stopped.json").exists()


def status(state=None, probe=label_pid, clock=time.time):
    """{"phase": off | starting | on | stopping | failed, "why", "since", "pid"}; "on" only once the listener has
 finished building itself and taken over (handover.standby writes its pid then)."""
    mark = handover.stopped(state)
    if mark is None and not wanted(state):
        mark = {}                                   # unreadable mark: still off
    found = [probe(l) for l in labels()]
    loaded, pids = any(l for l, _ in found), [p for _, p in found if p]
    if mark is not None:
        since = mark.get("at")
        if mark.get("phase") == "starting" and clock() - (since or 0) < STARTING_MAX_S:
            return {"phase": "starting", "why": "", "since": since, "pid": None}
        if loaded:
            return {"phase": "stopping", "why": "", "since": since, "pid": pids[0] if pids else None}
        if mark.get("phase") == "failed":
            return {"phase": "failed", "why": mark.get("why") or "", "since": since, "pid": None}
        return {"phase": "off", "why": "", "since": since, "pid": None}
    if not loaded:
        return {"phase": "off", "why": "", "since": None, "pid": None}
    ear = handover._read(activity.state_dir(state) / "voicechat" / "listener.pid") or {}
    if ear.get("pid") in pids:
        return {"phase": "on", "why": "", "since": ear.get("at"), "pid": ear["pid"]}
    return {"phase": "starting", "why": "", "since": None, "pid": pids[0] if pids else None}


def mark(phase, by="", why="", state=None):
    """Write the off mark (voicectl's only writer besides `rm`): PHASE off / starting / failed."""
    d = {"at": int(time.time()), "by": by}
    if phase != "off":
        d["phase"] = phase
    if why:
        d["why"] = " ".join(why.split())[:300]
    activity._write(activity.state_dir(state) / "voicechat" / "stopped.json", d)


def main(argv):
    if argv[:1] == ["mark"] and len(argv) >= 3:
        mark(argv[1], argv[2], argv[3] if len(argv) > 3 else "")
        return 0
    if argv[:1] == ["starting"]:                    # still my start? (a stop given meanwhile rewrote the mark)
        return 0 if (handover.stopped() or {}).get("phase") == "starting" else 1
    print(json.dumps(status(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
