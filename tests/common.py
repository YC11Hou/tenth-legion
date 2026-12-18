# SPDX-License-Identifier: MIT
"""Shared bits for the benchmarks: paths, interpreters, PASS/FAIL bookkeeping, free ports. Never touches live state."""
import ast
import atexit
import functools
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TENTHLEGION = ROOT / "tenthlegion"
PY39 = os.environ.get("TENTHLEGION_PYTHON", "/Library/Developer/CommandLineTools/usr/bin/python3")   # the service interpreter
LIVE_PORT = 8787
# No test ever opens System Settings on the Mac it runs on: the flag makes every in-app
# opener a stand-in and tools/shims/open catches the rest, for this process and everything it starts (core/privacy.py).
SHIMS = str(TENTHLEGION / "tools" / "shims")
os.environ["TENTHLEGION_NO_SETTINGS"] = "1"
os.environ["TENTHLEGION_NO_REMINDERS"] = "1"      # nor writes his "Zhongyao Shixiang" (Important Items): the swift scripts refuse
os.environ["PATH"] = os.pathsep.join([SHIMS] + [p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if p != SHIMS])
# Nor does a test's browser window show there: Playwright finds core/screen.py's stand-ins.
_spec = importlib.util.spec_from_file_location("tenthlegion_screen", TENTHLEGION / "core" / "screen.py")
screen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(screen)
os.environ.update(screen.offscreen(os.environ))


# Waits for the end of its stdin, which only the owner holds open, so it runs however the owner ended; again after a
# second and three, as a server it left behind writes on until it sees that its owner is gone.
REAPER = 'cat >/dev/null; for s in 0 1 3; do sleep $s; rm -rf -- "$1"; done'


def gone_at_exit(folder):
    """FOLDER, deleted when this process ends, so results in it can still be read after its server stopped (2026-12-17:
 12,000 server folders nobody deleted held 26 GB and filled the disk). Python runs no atexit on a signal, and the gate
 ends a unit at its budget by one (428 folders, 4.7 GB, left the same day), so a small process of its own watches too."""
    me = os.getpid()
    reaper = subprocess.Popen(["/bin/sh", "-c", REAPER, "reaper", str(Path(folder).resolve())], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True, cwd="/", env={"PATH": "/usr/bin:/bin"})
    atexit.register(lambda: reaper.pid and os.getpid() == me and shutil.rmtree(folder, ignore_errors=True))
    return folder


class Report:
    """Collects checks, prints one PASS/FAIL line each, and a summary; exit code 1 if anything failed."""

    def __init__(self, name):
        self.name, self.passed, self.failed, self.known = name, 0, [], []

    def check(self, label, ok, info=""):
        ok = bool(ok)
        print(("PASS " if ok else "FAIL ") + label + (f"  {info}" if info not in ("", None) and not ok else ""), flush=True)
        if ok:
            self.passed += 1
        else:
            self.failed.append(label)
        return ok

    def known_failure(self, label, reason):
        print(f"KNOWN {label}  ({reason})", flush=True)
        self.known.append(label)

    def done(self):
        extra = f", {len(self.known)} known failure(s)" if self.known else ""
        status = "ALL PASS" if not self.failed else f"{len(self.failed)} FAILED: " + "; ".join(self.failed)
        print(f"== {self.name}: {self.passed} passed{extra} -> {status}", flush=True)
        return 0 if not self.failed else 1


def bench_jobs(default):
    """Width of a benchmark's own parallel pool: DEFAULT capped by tests/run.py's budget ($TENTHLEGION_BENCH_JOBS: half the
 cores, halved again while the user is at the Mac), else by half the cores when run on its own."""
    cap = os.environ.get("TENTHLEGION_BENCH_JOBS")
    cap = int(cap) if cap and cap.isdigit() else max(1, (os.cpu_count() or 4) // 2)
    return max(1, min(default, cap))


TOKENS_ENV = "TENTHLEGION_BENCH_TOKENS"   # dir of slot files tests/run.py makes per run: the worker budget all its benchmarks share


class _Free:
    def close(self):
        pass


def take_slot(block=True):
    """One of the run's shared worker tokens, held by one pooled task while it runs (close it after), so the pools of
 all benchmarks in one tests/run.py together keep at most its Mac-wide cap of tasks going (3 4 7 8 each
 took the full width, load 23-50); a no-op outside run.py; with block=False None when every token is taken."""
    import fcntl
    import time
    d = os.environ.get(TOKENS_ENV)
    slots = sorted(Path(d).glob("slot-*")) if d else []
    if not slots:
        return _Free()
    while True:
        for p in slots:
            fh = open(p, "a+")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except BlockingIOError:
                fh.close()
        if not block:
            return None
        time.sleep(0.2)


def slotted(fn):
    """FN wrapped to hold one shared worker token while it runs (for pool.map / submit)."""
    def run(*a, **k):
        slot = take_slot()
        try:
            return fn(*a, **k)
        finally:
            slot.close()
    return run


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_in_use(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def need_py39(script):
    """Re-exec SCRIPT under the service interpreter (the vendored aiohttp / cffi wheels are built for it)."""
    if Path(sys.executable).resolve() != Path(PY39).resolve() and not os.environ.get("TENTHLEGION_TEST_REEXEC"):
        os.environ["TENTHLEGION_TEST_REEXEC"] = "1"
        os.execv(PY39, [PY39, str(script)] + sys.argv[1:])


@functools.lru_cache(None)
def trace_env(folder):
    """What makes the traced interpreters of a run cheap: the call hook tests/deptrace/calls.c built for PY39, the
 compiled patterns of tenthlegion/core/recache.py and Node's compiled scripts (Playwright's driver), all kept in FOLDER. Without a compiler the trace uses settrace."""
    import hashlib
    folder, src = Path(folder), ROOT / "tests" / "deptrace" / "calls.c"
    out = {k: os.environ.get(k) or str(folder / d) for k, d in (("TENTHLEGION_RECACHE", "recache"), ("NODE_COMPILE_CACHE", "node"))}
    headers = Path(PY39).resolve().parents[1] / "include" / "python3.9"
    if os.environ.get("TENTHLEGION_DEP_CALLS") or not src.exists() or not (headers / "Python.h").exists():
        return out
    lib = folder / f"calls-{hashlib.sha1(src.read_bytes() + str(headers).encode()).hexdigest()[:12]}.so"
    if not lib.exists():
        folder.mkdir(parents=True, exist_ok=True)
        tmp = lib.with_suffix(f".{os.getpid()}")
        r = subprocess.run(["clang", "-O2", "-bundle", "-undefined", "dynamic_lookup", f"-I{headers}", str(src), "-o", str(tmp)], capture_output=True, text=True)
        if r.returncode:
            return out
        os.replace(tmp, lib)
    return {**out, "TENTHLEGION_DEP_CALLS": str(lib)}


@functools.lru_cache(None)
def direct_path(folder, path):
    """PATH with a FOLDER holding the real git put before /usr/bin, whose git is a launcher that looks the developer folder up on every call (26 ms of CPU against 9)."""
    parts, real = path.split(os.pathsep), None
    if sys.platform == "darwin" and "/usr/bin" in parts and shutil.which("git", path=path) == "/usr/bin/git":
        real = subprocess.run(["/usr/bin/xcrun", "-f", "git"], capture_output=True, text=True).stdout.strip()
    if not real or not os.access(real, os.X_OK):
        return path
    link = Path(folder) / "direct" / "git"                  # not "bin": git looks for its helpers beside a folder of that name
    if not link.is_symlink() or os.readlink(link) != real:
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(f"git.{os.getpid()}")
        os.symlink(real, tmp)
        os.replace(tmp, link)
    helpers = subprocess.run([str(link), "--exec-path"], capture_output=True, text=True).stdout.strip()
    if not helpers or not os.path.isdir(helpers):
        return path
    parts.insert(parts.index("/usr/bin"), str(link.parent))
    return os.pathsep.join(parts)


@functools.lru_cache(None)
def nodes(src):
    """Every node of SRC's syntax tree, module first: ast.walk's list in one call (its generators took 20 s here under the trace)."""
    out = [ast.parse(src)]
    for n in out:
        for f in n._fields:
            v = getattr(n, f, None)
            if isinstance(v, list):
                out += [x for x in v if isinstance(x, ast.AST)]
            elif isinstance(v, ast.AST):
                out.append(v)
    return out


SWIFT_CACHE = ROOT / "tests" / "private" / "swiftcache"


_SWIFTC_VERSION = []


class SwiftBuildError(RuntimeError):
    """swiftc failed; the message is the tail of its stderr."""


def swift_binary(sources, flags=(), out_name=None):
    """Compile SOURCES once with swiftc and return the cached binary's path; identical inputs (source bytes, names, flags,
 compiler version, and the absolute path of any source using #file / #filePath) reuse it, any change rebuilds.
 A source may be (path, name) to compile it under another file name (e.g. main.swift). Raises SwiftBuildError."""
    import fcntl
    import hashlib
    import shutil
    import subprocess
    import tempfile
    srcs = [(Path(s[0]), s[1]) if isinstance(s, (tuple, list)) else (Path(s), Path(s).name) for s in sources]
    if not _SWIFTC_VERSION:    # xcrun lookup costs ~0.5 s: once per process
        _SWIFTC_VERSION.append(subprocess.run(["swiftc", "--version"], capture_output=True, text=True).stdout)
    version = _SWIFTC_VERSION[0]
    h = hashlib.sha1(version.encode() + b"\0" + "\0".join(flags).encode())
    for path, name in srcs:
        data = path.resolve().read_bytes()
        h.update(b"\0" + name.encode() + b"\0" + data)
        if b"#file" in data:    # the binary bakes in its source path, so a different checkout must not share it
            h.update(b"\0" + str(path.resolve()).encode())
    binary = SWIFT_CACHE / h.hexdigest() / (out_name or srcs[0][1].rsplit(".", 1)[0])
    if binary.exists():
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    with open(binary.parent / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)    # concurrent benchmarks wait for one build instead of racing
        if binary.exists():
            return binary
        tmp = Path(tempfile.mkdtemp(dir=binary.parent))
        try:
            args = []
            for path, name in srcs:
                if name != path.name:
                    shutil.copy(path, tmp / name)
                    path = tmp / name
                args.append(str(path.resolve()))
            r = subprocess.run(["swiftc", *flags, "-o", str(tmp / binary.name), *args], capture_output=True, text=True,
                               timeout=900)
            if r.returncode or not (tmp / binary.name).exists():
                raise SwiftBuildError(r.stderr[-2000:])
            os.replace(tmp / binary.name, binary)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return binary


def swift_script(script, *args):
    """Command line running SCRIPT like `swift SCRIPT ARGS` from its cached binary (compiled once); if it does not
 compile, the interpreted form, so the caller's checks fail on the same compiler error as before."""
    try:
        return [str(swift_binary([script])), *map(str, args)]
    except SwiftBuildError:
        return ["swift", str(script), *map(str, args)]
