# SPDX-License-Identifier: MIT
"""File changes at an even rate: every created, renamed or removed file is work for fseventsd, and a few thousand of them in
one second hold it at 80 to 180% and make the Mac stick (2026-12-21 / 22). `share` paces this process and every Python it
starts, `install` one process; reading and lock files cost nothing. Standard library only: tests/deptrace/sitecustomize.py
runs this file by path in every interpreter of a gate run."""
import os
import sys

COUNT, RATE = "TENTHLEGION_FILE_PACE", "TENTHLEGION_FILE_PACE_S"
COST = {"os.rename": 2, "os.remove": 1, "os.rmdir": 1, "os.link": 1, "os.symlink": 1, "os.truncate": 1}
GIT, QUIET = 15, {"rev-parse", "log", "show", "diff", "ls-files", "ls-tree", "cat-file", "rev-list", "status", "merge-base", "for-each-ref", "show-ref", "config", "ls-remote"}


def share(at, per_s) -> dict:
    """The environment that makes processes count together in the file AT, PER_S changes a second."""
    os.makedirs(os.path.dirname(str(at)), exist_ok=True)
    if not os.path.exists(at) or os.path.getsize(at) != 8:      # never emptied under a process that has it mapped
        with open(at, "wb") as f:
            f.write(bytes(8))
    return {COUNT: str(at), RATE: str(per_s)}


def begin(at, per_s) -> bool:
    """Pace this process and what it starts, by the count it was given by its parent or else by the one in AT."""
    if not os.environ.get(COUNT):
        os.environ.update(share(at, per_s))
    return install()


def install(env=os.environ) -> bool:
    """Pace this process as ENV says; nothing without a count or a rate, or when it is paced already."""
    at, per_s = env.get(COUNT), float(env.get(RATE) or 0)
    if hasattr(sys, "_file_pace") or not at or per_s <= 0:
        return False
    import mmap
    import struct
    import time
    fd = os.open(at, os.O_RDWR)
    due = mmap.mmap(fd, 8)                    # changed in memory only: no event; a lost update between two processes costs nothing
    os.close(fd)
    tick, which, sleep, exists, burst = time.clock_gettime, time.CLOCK_MONOTONIC, time.sleep, os.path.lexists, 0.1     # monotonic starts at 0 in each process of Python 3.9

    def hook(event, args):
        if event == "open":
            path, _, flags = args
            if not (flags or 0) & (os.O_WRONLY | os.O_RDWR) or not isinstance(path, str) or path.startswith("/dev/") or path.endswith("lock"):
                return
            n = 1
        elif event == "subprocess.Popen":      # a git writes a dozen files of its own (objects, index, refs), a clone or checkout more
            cmd = args[1] if isinstance(args[1], (list, tuple)) else str(args[1]).split()
            n = GIT if cmd and os.path.basename(str(cmd[0])) == "git" and not QUIET & {str(c) for c in cmd[1:6]} else 0
        elif event == "os.mkdir":
            n = 0 if exists(args[0]) else 1
        else:
            n = COST.get(event, 0)
        if n:
            now = tick(which)
            last = struct.unpack_from("d", due)[0]
            then = max(last if last < now + 10 else now, now - burst) + n / per_s     # further ahead: left from before a restart of the Mac
            struct.pack_into("d", due, 0, then)
            if then - now > 0.05:             # a background process sleeps some 0.1 s however little it asks for: seldom and long
                sleep(min(then - now, 0.5))
    sys.addaudithook(hook)
    sys._file_pace = at                       # on the interpreter: a gate run loads this file by path, the product imports it
    return True
