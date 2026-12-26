# SPDX-License-Identifier: MIT
"""Rewriting a small state file every few seconds without wearing out fseventsd (M0007, 2026-12-26; tenthlegion/README.md 5 no. 62).

fseventsd keeps one record for each (path, inode) it saw and walks all records of a path for each event on it. Writing a new file
and renaming it over the old one gives the path a new inode every time, so the walk grows with every write; its own clean-up stops for
good after 2^23 passes (12 days up: 6.3 million records, 189 in use). Three rules for what is written again and again:
1. once the same content is not written again; other content replaces the file as ever.
2. put for a file whose clock moves with every write: as `once`, but through a partner file (`.NAME.alt`) that changes places with the
 file in one step: readers see the old or the new one whole, and only two inodes are ever used. The partner holds the content
 of one write before, so nothing that must forget (messages, keys, revoked devices) belongs here.
3. lock a lock file is opened without emptying it: emptying it is a write event of its own.
Standard library only: core/batchguard.py loads it without the rest of the package.
"""
from __future__ import annotations

import ctypes
import fcntl
import os
import threading
import time
from pathlib import Path

AT_FDCWD, RENAME_SWAP = -2, 2
REST_S = 0.5          # a file changed places this long ago before it is written into: whoever opened it before has read it by then


def _swap(a, b):
    """A and B change places in one step; OSError where the system or the volume cannot."""
    lib = ctypes.CDLL(None, use_errno=True)
    try:
        call = lib.renameatx_np
    except AttributeError:
        raise OSError("no renameatx_np")
    if call(AT_FDCWD, os.fsencode(a), AT_FDCWD, os.fsencode(b), ctypes.c_uint(RENAME_SWAP)) != 0:
        raise OSError(ctypes.get_errno(), "swap failed")


def same(path, text) -> bool:
    try:
        return Path(path).read_bytes() == text.encode("utf-8")
    except OSError:
        return False


def partner(path) -> Path:
    return Path(path).with_name(f".{Path(path).name}.alt")


def _mode_of(path, fd):
    """The open file FD gets the permissions PATH has, before any content is in it."""
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        return
    if os.fstat(fd).st_mode & 0o777 != mode:
        os.fchmod(fd, mode)


def _in_turn(path, data) -> bool:
    """Through the partner file; False when another writer has it (it may be frozen: never waited for), it
 was the live file a moment ago, or no swap is possible."""
    alt = partner(path)
    fd = os.open(alt, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            me = os.fstat(fd)
            if me.st_size and abs(time.time() - me.st_ctime) < REST_S:
                return False
            if me.st_ino != os.stat(alt).st_ino:                 # it changed places between open and lock: this is the live file now
                return False
        except OSError:
            return False
        _mode_of(path, fd)
        os.ftruncate(fd, 0)
        done = 0
        while done < len(data):
            done += os.pwrite(fd, data[done:], done)
        try:
            _swap(alt, path)
        except FileNotFoundError:                                # the first write of all
            os.replace(alt, path)
        except OSError:
            return False
        return True
    finally:
        os.close(fd)


def once(path, text) -> bool:
    return put(path, text, turn=False)


def put(path, text, turn=True) -> bool:
    """PATH holds TEXT afterwards, whole at every moment. False when it did already and nothing was written."""
    path = Path(path)
    if same(path, text):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    if not turn or not _in_turn(path, data):
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "wb") as fh:
                _mode_of(path, fh.fileno())
                fh.write(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return True


def lock(path):
    """PATH opened to be flocked, created when missing, never emptied."""
    return open(path, "a")
