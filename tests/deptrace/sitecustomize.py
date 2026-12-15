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

    sys.addaudithook(hook)
    if sys.argv and sys.argv[0] and sys.argv[0] not in ("-c", "-m"):
        hook("open", (sys.argv[0],))
    import threading
    sys.settrace(tracer)
    threading.settrace(tracer)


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
    _install()
    _chain()
except Exception:
    pass
