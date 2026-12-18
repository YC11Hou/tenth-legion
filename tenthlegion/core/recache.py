# SPDX-License-Identifier: MIT
"""Compiled regular expressions kept on disk, as Python keeps the bytecode of a module but not of its patterns.

dispatch.py alone compiles about 400 patterns at import: a third of the 0.35 s CPU that every agent hook, status call and
test process paid again (2026-12-18). install makes `re` look a pattern up by its text and flags before compiling it.

1. Only patterns compiled while a module is being imported are kept; those made at run time may hold paths or his words.
2. One file per Python build under state/recache (TENTHLEGION_RECACHE: another folder; "off": no cache), read at the first
 pattern, replaced whole at exit when something was added, started anew past MAX_BYTES.
3. Anything odd (no file, a damaged one, another Python) means compiling as before; the result is the same re.Pattern.
Standard library only, Python 3.9.
"""
import atexit
import marshal
import os
import re
import sys
from _thread import _local

MAX_BYTES = 4_000_000
_on = {}


def folder():
    given = os.environ.get("TENTHLEGION_RECACHE")
    if given:
        return None if given == "off" else given
    from . import home
    return str(home.state("recache"))


def _importing():
    """Is some module's own code on the stack (the main script's is always there and does not count)."""
    f = sys._getframe(2)
    while f is not None:
        if f.f_code.co_name == "<module>" and f.f_globals.get("__name__") != "__main__":
            return True
        f = f.f_back
    return False


def install():
    """Put the cache under re.compile and friends, once per process; False when it is off or this Python has other insides."""
    comp, at = getattr(re, "_compiler", None) or getattr(re, "sre_compile", None), folder()
    if _on or getattr(getattr(comp, "_sre", None), "recache", False):    # core and tenthlegion.core are two modules of one file
        return True
    if not at or not hasattr(getattr(comp, "_sre", None), "compile") or not hasattr(comp, "compile"):
        return False
    sre, plain = comp._sre, comp.compile
    path = os.path.join(at, f"{sys.implementation.cache_tag}-{sys.hexversion:x}-{sre.MAGIC}.bin")
    state, mine = {"have": None, "new": {}}, _local()

    class Spy:
        """`_sre` as the compiler module sees it: notes what the last pattern was compiled to."""
        recache = True

        def __getattr__(self, name):
            return getattr(sre, name)

        @staticmethod
        def compile(*args):
            mine.made = args
            return sre.compile(*args)

    def load():
        try:
            with open(path, "rb") as f:
                got = marshal.loads(f.read())
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError, EOFError, TypeError):
            return {}

    def compile_(p, flags=0):
        if type(p) not in (str, bytes) or int(flags) & re.DEBUG:
            return plain(p, flags)
        if state["have"] is None:
            state["have"] = load()
        key = (p, int(flags))               # str and bytes of the same text never compare equal
        hit = state["have"].get(key)
        if hit is not None:
            try:
                return sre.compile(p, *hit)
            except (TypeError, ValueError, RuntimeError, OverflowError):
                state["have"].pop(key, None)
        mine.made = None
        out, made = plain(p, flags), mine.made
        if made and made[0] is p and len(made) == 6 and _importing():
            _, fl, code, groups, index, names = made
            state["new"][key] = (int(fl), [int(x) for x in code], int(groups), dict(index), tuple(names))
        return out

    def save(me=os.getpid()):
        if not state["new"] or os.getpid() != me:       # a fork leaves it to the process that imported
            return
        try:
            os.makedirs(at, mode=0o700, exist_ok=True)
            data = marshal.dumps({**load(), **state["new"]})
            data = data if len(data) <= MAX_BYTES else marshal.dumps(state["new"])
            tmp = f"{path}.{me}"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except (OSError, ValueError):
            pass

    comp._sre, comp.compile = Spy(), compile_
    atexit.register(save)
    _on.update(path=path, state=state, plain=plain)
    return True
