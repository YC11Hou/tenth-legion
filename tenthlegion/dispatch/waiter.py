# SPDX-License-Identifier: MIT
"""What a dispatch worker becomes while its job is held or parked (dispatch.step_aside): same pid, about 10 MB instead of
100-143. Standard library only, run with -I -S. Arguments: the job's record, the governor's state file, how old that may
be, then the command to turn back into once the job is let go or no service ticks any more (the worker then judges itself)."""
import json
import os
import sys
import time

POLL = 2.0


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except ValueError:
        return default


def main():
    record, beat, stale, back, seen, job = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4:], None, {}
    while True:
        try:
            at = os.stat(record).st_mtime_ns
            if at != seen:                           # read only when it changed
                job, seen = load(record, None), at
                if job is None:                      # caught half written
                    job, seen = {"status": "running", "paused": True}, None
                job = {"status": job.get("status"), "paused": bool(job.get("paused"))}
        except FileNotFoundError:
            return
        if job["status"] not in ("queued", "running"):
            return
        try:
            ticking = time.time() - (load(beat, {}).get("at") or 0) <= stale
        except OSError:
            ticking = False
        if not job["paused"] or not ticking:
            os.execv(back[0], back)
        time.sleep(POLL)


if __name__ == "__main__":
    main()
