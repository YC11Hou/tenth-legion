# SPDX-License-Identifier: MIT
"""Short system tools of the service start with posix_spawn, never fork.

A fork marks every writable page of the parent copy-on-write: the service (~800 MB, ~100 children a minute) then took
about 9,000 page faults a second touching its own memory again, six times any other process of this Mac (2026-12-22).
subprocess already has a posix_spawn path; it only wants close_fds=False and a full program path, which use fills in
for the calls that differ in nothing else. Python's own file descriptors are close-on-exec, so the child sees the same
ones; only tools that end within seconds are listed, since one being created that very moment may slip into the child.
"""
import functools
import os
import shutil
import subprocess

TOOLS = {"ps", "lsof", "sysctl", "vm_stat", "ioreg", "iostat", "pmset", "memory_pressure", "scutil", "dig", "sw_vers",
         "git", "osascript", "launchctl", "defaults", "ifconfig", "route", "pgrep", "tailscale", "true"}
# anything else in a call (cwd, preexec_fn, pass_fds, a new session,...) keeps the fork
PLAIN = {"stdin", "stdout", "stderr", "env", "text", "universal_newlines", "encoding", "errors", "bufsize"}


def plain(args, kw) -> dict:
    """KW with what posix_spawn needs added when the call is one of TOOLS and differs in nothing else; KW itself if not."""
    if isinstance(args, (str, bytes, os.PathLike)) or not args or not set(kw) <= PLAIN:
        return kw
    head = args[0]
    if not isinstance(head, str) or os.path.basename(head) not in TOOLS:
        return kw
    env = os.environ if kw.get("env") is None else kw["env"]
    path = head if os.path.dirname(head) else shutil.which(head, path=env.get("PATH", os.defpath))
    return dict(kw, executable=os.path.abspath(path), close_fds=False) if path else kw


def use():
    """Every subprocess call of this process goes through plain from now on; a second call changes nothing."""
    init = subprocess.Popen.__init__
    if getattr(init, "spawns", False):
        return

    @functools.wraps(init)
    def started(self, args, *rest, **kw):
        return init(self, args, *rest, **(kw if rest else plain(args, kw)))
    started.spawns = True
    subprocess.Popen.__init__ = started
