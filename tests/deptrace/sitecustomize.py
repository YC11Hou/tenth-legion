# SPDX-License-Identifier: MIT
"""Dependency trace for tests/run.py, loaded through PYTHONPATH by every interpreter a benchmark starts.

Appends to $TENTHLEGION_DEP_TRACE/<pid>.txt every repo file the process opens (modules, scripts, data, served pages) as
`path`, and every repo function it calls as `path<TAB>function name` (`<module>` = the file was imported), a method also as
`path<TAB>Class.name`.
tests/affected.py matches changed functions against these, so a benchmark runs only for code it really executed.
Chains to any other sitecustomize on the path."""
import os
import sys


def _install():
    out_dir, root = os.environ.get("TENTHLEGION_DEP_TRACE"), os.environ.get("TENTHLEGION_DEP_ROOT")
    if not out_dir or not root:
        return
    root = root.rstrip("/") + "/"
    seen, codes = set(), {}
    state = {"fh": None}

    def rel(path):
        if not path.startswith("/"):
            path = os.path.abspath(path)
        at = path.find(root)            # also under a pycache prefix (Apple's python: ~/Library/Caches/com.apple.python)
        if at < 0:
            return None
        path = path[at + len(root):]
        if path.endswith(".pyc"):
            head, _, name = path.replace("__pycache__/", "").rpartition("/")
            path = (head + "/" if head else "") + name.split(".", 1)[0] + ".py"
        return path

    def emit(line):
        if line in seen:
            return
        seen.add(line)
        try:
            if state["fh"] is None:
                os.makedirs(out_dir, exist_ok=True)
                state["fh"] = open(os.path.join(out_dir, f"{os.getpid()}.txt"), "a", buffering=1)
            state["fh"].write(line + "\n")
        except Exception:
            pass

    def hook(event, args):
        if event == "open" and args and isinstance(args[0], str):
            p = rel(args[0])
            if p:
                emit(p)

    def once(code, offset):
        """Python 3.12 on: told of a function's first call only, so every later one costs nothing."""
        tracer(sys._getframe(1), "call", None)
        return sys.monitoring.DISABLE

    def tracer(frame, event, arg):
        code = frame.f_code
        if code not in codes:
            p = rel(code.co_filename) if code.co_filename[:1] in "/." or "/" in code.co_filename else None
            codes[code] = p
            if p and not p.startswith(("tests/", ".")):
                emit(f"{p}\t{code.co_name}")
                owner = defining_class(frame, code)
                if owner:
                    emit(f"{p}\t{owner}.{code.co_name}")
        return None

    def defining_class(frame, code):
        """Name of the class whose own method CODE is (self / cls first argument), so a changed ChatLog.__init__ is
 told from every other __init__ in the file; None for plain functions and static methods."""
        try:
            if not code.co_argcount or code.co_varnames[0] not in ("self", "cls"):
                return None
            obj = frame.f_locals.get(code.co_varnames[0])
            for c in (obj if isinstance(obj, type) else type(obj)).__mro__:
                v = c.__dict__.get(code.co_name)
                v = getattr(v, "__func__", None) or getattr(v, "fget", None) or v
                while v is not None and getattr(v, "__code__", None) is not code and hasattr(v, "__wrapped__"):
                    v = v.__wrapped__
                if getattr(v, "__code__", None) is code:
                    return c.__name__
        except Exception:
            pass
        return None

    def native():
        """calls.c built for this interpreter (tests/common.py trace_env), or None: settrace slows every opcode, nine times in all."""
        at = os.environ.get("TENTHLEGION_DEP_CALLS")
        if not at or sys.version_info[:2] != (3, 9) or not os.path.exists(at):
            return None
        from importlib import machinery, util
        try:
            spec = util.spec_from_loader("calls", machinery.ExtensionFileLoader("calls", at))
            mod = util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        except ImportError:
            return None

    def move(to):
        """Go on in folder TO, starting with all seen so far (a server forked from a warm one, tests/warmserver.py)."""
        nonlocal out_dir
        lines, out_dir, state["fh"] = list(seen), to, None
        seen.clear()
        [emit(x) for x in lines]

    sys._tenthlegion_trace_to = move
    sys.addaudithook(hook)
    if sys.argv and sys.argv[0] and sys.argv[0] not in ("-c", "-m"):
        hook("open", (sys.argv[0],))
    import threading
    mon = getattr(sys, "monitoring", None)
    if mon and not mon.get_tool(mon.PROFILER_ID):
        mon.use_tool_id(mon.PROFILER_ID, "tenthlegion-deptrace")
        mon.register_callback(mon.PROFILER_ID, mon.events.PY_START, once)
        mon.set_events(mon.PROFILER_ID, mon.events.PY_START)
        return
    calls = native()
    if calls:
        calls.start(lambda frame: tracer(frame, "call", None))
        threading.setprofile(calls.attach)
        return
    sys.settrace(tracer)
    threading.settrace(tracer)


def _pace():
    """File changes of a gate run at one shared rate (tenthlegion/core/filepace.py), read by path: no part of the product is imported."""
    if os.environ.get("TENTHLEGION_FILE_PACE"):
        at = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../tenthlegion/core/filepace.py")
        with open(at, encoding="utf-8") as fh:
            made = {"__name__": "filepace"}
            exec(compile(fh.read(), at, "exec"), made)
        made["install"]()


def _chain():
    import importlib.machinery
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    mine = os.path.join("tests", "deptrace")              # of any checkout: two of them on the path chained each other forever
    rest = [p for p in sys.path if os.path.abspath(p or ".") != here and not os.path.abspath(p or ".").endswith(mine)]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec and spec.origin and os.path.abspath(spec.origin) != os.path.abspath(__file__):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)


try:
    _pace()
except Exception:
    pass
try:
    _install()
    _chain()
except Exception:
    pass
