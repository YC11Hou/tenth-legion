# SPDX-License-Identifier: MIT
"""Background commands Codex leaves running (unified exec): found by process group, ended with the run, never left behind.

Codex 0.169 starts each exec_command shell as a direct child of `codex app-server` leading its own process group; a turn
interrupt does not end it and a crashed (SIGKILLed) app-server leaves it running (probes in
tests/private/m0157-probes-20261221). Groups records every such group while the server runs; end stops them (SIGTERM
+ SIGCONT, then SIGKILL) and reads back that none is left. A reaper (`python3 bgexec.py reap FILE`, the run's child in
its own session) does the same once the run itself is gone, also after a SIGKILL, so no orphan stays. Processes are
read through libproc (microseconds; one `ps` takes ~0.6 s on a busy Mac). Standalone: the reaper imports nothing else.
"""
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SHELLS = (b"zsh", b"bash", b"sh")
TERM_S, BEAT_S = 2.0, 0.5
_lib = None


class _Info(ctypes.Structure):
    """struct proc_bsdinfo (PROC_PIDTBSDINFO)."""
    _fields_ = [(n, ctypes.c_uint32) for n in ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid", "rgid", "svuid",
                                                "svgid", "rfu")] + [
        ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32), ("nfiles", ctypes.c_uint32), ("pgid", ctypes.c_uint32),
        ("pjobc", ctypes.c_uint32), ("tdev", ctypes.c_uint32), ("tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32),
        ("sec", ctypes.c_uint64), ("usec", ctypes.c_uint64)]


def lib():
    global _lib
    _lib = _lib or ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    return _lib


def info(pid: int):
    """(ppid, pgid, start, comm) of a live process; None when it is gone or a zombie."""
    b = _Info()
    if lib().proc_pidinfo(int(pid), 3, ctypes.c_uint64(0), ctypes.byref(b), ctypes.sizeof(b)) != ctypes.sizeof(b):
        return None
    return b.ppid, b.pgid, f"{b.sec}.{b.usec:06d}", b.comm


def _pids(fn, arg) -> list:
    buf = (ctypes.c_int * 4096)()
    n = fn(int(arg), buf, ctypes.sizeof(buf))
    return [p for p in buf[:max(0, min(n, 4096))] if p > 0]


def children(pid: int) -> list:
    return _pids(lib().proc_listchildpids, pid)


def members(group: int) -> dict:
    """pid -> start of the live processes in GROUP."""
    out = {}
    for p in _pids(lib().proc_listpgrppids, group):
        i = info(p)
        if i and i[1] == group:
            out[p] = i[2]
    return out


def ours(group: int, seen: dict) -> bool:
    """GROUP still is the one recorded: its leader with the same start, or (leader gone) one recorded member. A group id
 cannot be reused while any member lives, so a live recorded member proves the group is the same one."""
    live = members(group)
    if group in live:
        return live[group] == seen.get(str(group))
    return any(seen.get(str(p)) == s for p, s in live.items())


def end_groups(groups: dict, wait: float = TERM_S) -> dict:
    """Ends every recorded group that is still ours: {"ended": n, "left": [pids], "secs": time until all were gone}."""
    began = time.monotonic()
    mine = [int(g) for g, seen in groups.items() if ours(int(g), seen)]
    for sig in (signal.SIGTERM, signal.SIGCONT):            # a frozen (SIGSTOPped) group only handles SIGTERM once continued
        for g in mine:
            try:
                os.killpg(g, sig)
            except OSError:
                pass
    left = [g for g in mine if members(g)]
    while left and time.monotonic() - began < wait:
        time.sleep(0.02)
        left = [g for g in left if members(g)]
    for g in left:
        try:
            os.killpg(g, signal.SIGKILL)
        except OSError:
            pass
    until = time.monotonic() + 1
    while left and time.monotonic() < until:
        time.sleep(0.02)
        left = [g for g in left if members(g)]
    return {"ended": len(mine), "left": [p for g in left for p in members(g)], "secs": round(time.monotonic() - began, 3)}


class Groups:
    """The shell groups one app-server started, kept in FILE for the reaper."""

    def __init__(self, server: int, folder):
        self.server, self.path, self.seen, self.reaper = server, Path(folder) / "bg.json", {}, None
        self.start = (info(server) or ("", "", ""))[2]

    def scan(self) -> int:
        """Records each shell group the server leads now and every member it has; the number of groups known."""
        for pid in children(self.server):
            i = info(pid)
            if i and i[1] == pid and i[3] in SHELLS:
                self.seen.setdefault(str(pid), {})[str(pid)] = i[2]
        for g, seen in self.seen.items():
            if ours(int(g), seen):
                seen.update({str(p): s for p, s in members(int(g)).items()})
        if self.seen:
            self.save()
        return len(self.seen)

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"owner": os.getpid(), "server": self.server, "start": self.start, "groups": self.seen}))
        os.replace(tmp, self.path)
        if self.reaper is None:
            self.reaper = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "reap", str(self.path)], start_new_session=True,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)

    def end(self) -> dict:
        """Ends every recorded group; with none left the reaper's file goes and the reaper ends within BEAT_S."""
        out = end_groups(self.seen) if self.seen else {"ended": 0, "left": [], "secs": 0.0}
        if not out["left"]:
            self.path.unlink(missing_ok=True)
        return out


def reap(path: Path, owner: int = 0):
    """Waits while the run that wrote PATH lives; once it is gone (its parent changed), ends its groups and its server."""
    owner = owner or os.getppid()
    while path.exists():
        if os.getppid() != owner:
            try:
                d = json.loads(path.read_text())
            except (OSError, ValueError):
                return
            end_groups(d.get("groups") or {})
            server, start = d.get("server"), d.get("start")
            if isinstance(server, int) and start:
                end_groups({str(server): {str(server): start}}, wait=1.0)      # the server too, only while it is the same process
            path.unlink(missing_ok=True)
            return
        time.sleep(BEAT_S)


if __name__ == "__main__":
    if sys.argv[1:2] == ["reap"] and len(sys.argv) == 3:
        reap(Path(sys.argv[2]))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
