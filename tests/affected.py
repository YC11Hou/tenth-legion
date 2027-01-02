#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Which benchmarks a change touches, from what each benchmark really imports and runs (not from path patterns).

 python3 tests/affected.py --staged benchmarks for the staged code changes (dev/hooks/pre-commit)
 python3 tests/affected.py --range A..B [...] benchmarks for the commits in these ranges (dev/hooks/pre-push)
 python3 tests/affected.py FILE... benchmarks for these files
 add --why to print, per benchmark, which changed file pulled it in; --deps N prints benchmark N's dependency set

A benchmark depends on every file of its own directory, every source its own files name by path (Swift it builds,
snapshots it loads), every repo file its processes really opened in its last run (modules imported, scripts run,
data read, pages served; recorded by tests/run.py through tests/deptrace/), and, for the page tests, the static
files tests/front.py maps to them. A benchmark with no trace yet falls back to its static import graph (AST, all
imports, followed through the repo). Comment-only edits do not count
(dev/tools/code_changed.py). Benchmark 6 (build + layout) always runs; a change to the runner itself (RUNNER) runs benchmark 6, whose
runner / picker cases drive run.py, the tracer and this picker over fake benchmarks; every benchmark still runs in
the nightly full pass.
Prints the benchmark keys on one line (empty = none).
"""
import ast
import difflib
import io
import os
import re
import subprocess
import sys
import tokenize
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "dev/tools"))
from code_changed import blob, normalize  # noqa: E402

ALWAYS = ["6"]
RUNNER = {"tests/run.py", "tests/affected.py", "tests/deptrace/sitecustomize.py", "dev/tools/code_changed.py"}
SKIP = ("tests/private/", "tenthlegion/vendor/", "tenthlegion/state/", ".claude/")
CODE = (".py", ".swift", ".sh", ".js", ".mjs", ".html", ".css")
STATIC = "tenthlegion/web/static/"
TRACES = HERE / "private" / "deps"
# tests/front.py page-test key -> the benchmark that owns it
FRONT_OWNER = {"glass": "4", "4": "4", "modules": "46", "fresh": "4", "palette": "4", "scroll": "4", "voice": "4", "incognito": "4", "named": "4", "macshell": "4", "outbox": "4", "chatcache": "4", "reach": "4", "slowlink": "4", "manypics": "4", "coldsync": "4", "media": "4", "film": "4", "reopen": "4", "forms": "4", "transitions": "4", "desk": "4", "rail": "4", "rowclash": "4", "stripdrag": "4", "taskcard": "4", "seven": "4", "tsgap": "4", "midline": "4", "aligned": "4", "thinkstale": "4", "mdlist": "4", "convs": "4", "presence": "4", "push": "4", "lang": "4", "8": "8",
               "10": "10", "11": "11", "12": "12", "12s": "12", "hb": "14", "ini": "15", "native": "33", "setup": "41", "features": "4", "report": "4", "style": "4", "unity": "4", "polish": "4", "overseer": "4", "sendkey": "4", "blockedge": "4", "coldend": "4", "agents": "8", "pageerr": "8"}
# Benchmarks that open the whole page: the browser then loads every script and style, so "it opened trace.js" says nothing
# about what they check. A page file pulls them in by tests/front.py's module map (static_owners) or by name only.
PAGE_OPENERS = set(FRONT_OWNER.values()) | {"16"}
CALL_PAGE = re.compile(r"(js|css)/call\.(js|css)")      # the phone call page: 16 part 4 drives it, tests/front.py has no test for it
# Native shell sources: no Python process runs them, so a benchmark without a trace yet would miss them (tests/33-native).
NATIVE = {"tenthlegion/web/iosapp/": "33", "tenthlegion/web/macapp/": "33", "tenthlegion/web/linkkit/": "33"}


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout


@lru_cache(None)
def tracked():
    files = set(git("ls-files", "-co", "--exclude-standard").split("\n")) - {""}
    return sorted(f for f in files if not f.startswith(SKIP) and "/.venv/" not in f and (ROOT / f).is_file())


def benchmarks():
    return {p.name.split("-", 1)[0]: p.name for p in sorted(HERE.iterdir())
            if p.is_dir() and p.name[:1].isdigit() and (p / "run.py").exists()}


@lru_cache(None)
def parsed(path):
    """(imports, literals) of one Python file: imports as (level, module, names), literals as all string constants."""
    try:
        tree = ast.parse((ROOT / path).read_text(errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return (), ()
    imps, lits = [], []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imps += [(0, a.name, ()) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            imps.append((n.level, n.module or "", tuple(a.name for a in n.names)))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 400:
            lits.append(n.value)
        elif isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in ("import_module", "__import__"):
            if n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                imps.append((0, n.args[0].value, ()))
    return tuple(imps), tuple(lits)


@lru_cache(None)
def index():
    """dirs holding Python files, basename counts, and every path as a set for fast lookups."""
    files = tracked()
    dirs = sorted({str(Path(f).parent) for f in files if f.endswith(".py")} | {"."})
    base = {}
    for f in files:
        base.setdefault(Path(f).name, []).append(f)
    return set(files), dirs, base


def module_file(d, dotted):
    files = index()[0]
    rel = dotted.replace(".", "/")
    for cand in (f"{d}/{rel}.py", f"{d}/{rel}/__init__.py"):
        cand = cand[2:] if cand.startswith("./") else cand
        if cand in files:
            return cand
    return None


@lru_cache(None)
def import_roots(importer):
    """Directories an absolute import in IMPORTER is looked up in: its own dir, dirs its literals name (sys.path
 inserts), its ancestors, then tenthlegion/ and the repo root."""
    dirs = index()[1]
    names = set()
    for lit in parsed(importer)[1]:
        parts = [p for p in lit.strip().strip("/").split("/") if p not in ("", ".")]
        names.update("/".join(parts[i:]) for i in range(len(parts)))
    mentioned = [d for d in dirs if d != "." and (d in names or d.split("/")[-1] in names)]
    ancestors = [str(p) for p in Path(importer).parents][1:]
    return tuple([str(Path(importer).parent)] + mentioned + ancestors + ["tenthlegion", "."])


def resolve(importer, level, module, names):
    """Repo files an import statement in IMPORTER can load, best root first; several only when it stays ambiguous."""
    files, dirs, _ = index()
    here = str(Path(importer).parent)
    if level:
        base = Path(importer).parent
        for _ in range(level - 1):
            base = base.parent
        roots = [str(base)]
    else:
        roots = import_roots(importer)
    out = []
    for mods in ([module] if module else []) + [f"{module}.{n}" if module else n for n in names if n != "*"]:
        hit = next((f for r in roots for f in [module_file(r, mods)] if f), None)
        if hit is None and not level:
            hits = [f for d in dirs for f in [module_file(d, mods)] if f]
            hit = hits if 0 < len(hits) <= 3 else None
        for h in (hit if isinstance(hit, list) else [hit] if hit else []):
            out.append(h)
            pkg = Path(h).parent
            while (ROOT / pkg / "__init__.py").exists() and str(pkg) != ".":
                out.append(f"{pkg}/__init__.py")
                pkg = pkg.parent
    return out


def named_files(path, own):
    """Repo files a file names by path in its string literals (scripts it runs, sources it builds)."""
    files, _, base = index()
    out = []
    for lit in parsed(path)[1] if path.endswith(".py") else ():
        s = lit.strip().lstrip("./")
        if not s or "\n" in s or " " in s:
            continue
        if s in files:
            out.append(s)
            continue
        name = s.rsplit("/", 1)[-1]
        cands = base.get(name, [])
        if "/" in s:
            cands = [f for f in cands if f.endswith("/" + s)]
        elif len(cands) != 1 or "." not in name:
            continue
        out += [f for f in cands if own or f.endswith(CODE)]
    return out


@lru_cache(None)
def static_deps(key):
    """Every repo file benchmark KEY could load, from the import graph alone (wide: lazy imports count too)."""
    d = f"tests/{benchmarks()[key]}"
    seen, todo = set(), [f for f in tracked() if f.startswith(d + "/")]
    own = set(todo)
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        if not f.endswith(".py"):
            continue
        for imp in parsed(f)[0]:
            todo += [x for x in resolve(f, *imp) if x not in seen]
        todo += [x for x in named_files(f, f in own) if x not in seen]
    return frozenset(seen)


@lru_cache(None)
def trace(key):
    """{file: names of the functions benchmark KEY ran in it ("<module>" = imported; empty = only opened)} from its last
 three recorded runs (tests/private/deps/KEY/*.txt, written by tests/run.py), or None before its first run."""
    runs = sorted((TRACES / key).glob("*.txt"))[-3:] if (TRACES / key).is_dir() else []
    if not runs:
        return None
    out = {}
    for r in runs:
        for line in r.read_text(errors="replace").splitlines():
            path, _, name = line.partition("\t")
            out.setdefault(path, set())
            if name:
                out[path].add(name)
    return out


@lru_cache(None)
def deps(key):
    """Repo files benchmark KEY depends on: its own directory, the sources its own files name (Swift, data), and every
 file its processes opened or ran code from (trace); without a trace yet, the static import graph."""
    t = trace(key)
    if t is None:
        return static_deps(key)
    d = f"tests/{benchmarks()[key]}"
    own = [f for f in tracked() if f.startswith(d + "/")]
    out = set(own) | set(t)
    for f in own:
        out.update(named_files(f, True))
    return frozenset(out)


def reads_static(key, f):
    """True if benchmark KEY, with a trace, itself reads page file F: its own sources name the path (a bare "app.js" in
 some prompt text is no read), or it opened F and is not one that loads the whole page."""
    d = f"tests/{benchmarks()[key]}/"
    tail = "/" + "/".join(f.split("/")[-2:])
    return (key not in PAGE_OPENERS and f in trace(key)
            or any(tail in "/" + lit for p in tracked() if p.startswith(d) and p.endswith(".py") for lit in parsed(p)[1]))


@lru_cache(None)
def front_plan():
    sys.path.insert(0, str(HERE))
    import front
    return front


def static_owners(f):
    p = front_plan().plan([f])
    return ({FRONT_OWNER[k] for k in p[0]} if p else set()) | ({"16"} if CALL_PAGE.fullmatch(f[len(STATIC):]) else set())


def code_lines(src):
    """Line numbers carrying code: not blank, not only a comment, not part of a docstring."""
    lines = set()
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return set(range(1, src.count("\n") + 2))
    skip = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.COMMENT, tokenize.NL, tokenize.ENDMARKER)
    for i, t in enumerate(toks):
        if t.type in skip:
            continue
        if (t.type == tokenize.STRING and (i == 0 or toks[i - 1].type in skip[:3] + (tokenize.NL, tokenize.COMMENT))
                and i + 1 < len(toks) and toks[i + 1].type in (tokenize.NEWLINE, tokenize.ENDMARKER)):
            continue                                            # docstring: a string that is a statement on its own
        lines.update(range(t.start[0], t.end[0] + 1))
    return lines


def used_names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}


def class_names(src):
    try:
        return {n.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ClassDef)}
    except (SyntaxError, ValueError):
        return set()


def changed_names(path, src, lines, kept=None):
    """What the changed LINES of SRC (one side of a diff) touch: names of the innermost functions holding them, and
 "<module>" for code that runs at import (a class header: its methods, and the class itself if it exists on both
 sides of the diff, KEPT): anything outside a function except an import (it touches the functions
 of this file using the names it binds; benchmark 6 imports every file, so a broken import is caught there) and a
 constant only functions of this file read (it touches those). None if SRC does not parse (= the whole file)."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return None
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    stmts = [n for n in ast.walk(tree) if isinstance(n, ast.stmt) and not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    start = lambda n: min([n.lineno] + [d.lineno for d in n.decorator_list])
    out = set()
    for ln in lines & code_lines(src):
        f = max((n for n in funcs if start(n) <= ln <= n.end_lineno), key=start, default=None)
        if f is not None:
            out.add(qualified(f, tree))
            if ln < f.lineno and not wrapper_only(f, ln):     # a decorator line: one that may register at import
                out.add("<module>")
            continue
        st = max((n for n in stmts if n.lineno <= ln <= n.end_lineno), key=lambda n: n.lineno, default=None)
        if isinstance(st, (ast.Import, ast.ImportFrom)):      # what it binds now reaches the functions using it
            bound = {(a.asname or a.name).split(".")[0] for a in st.names}
            out |= {qualified(n, tree) for n in funcs if used_names(n) & bound}
            continue
        if isinstance(st, ast.ClassDef) and st.body and st.lineno <= ln < st.body[0].lineno:   # class header / bases
            out |= {qualified(n, tree) for n in ast.walk(st) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if kept is None or st.name in kept:             # an existing class changed its base: its users too
                out.add(st.name)
            continue
        if isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = st.targets if isinstance(st, ast.Assign) else [st.target]
            names = {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
            if names and not names_used_elsewhere(path, names):
                out |= {qualified(n, tree) for n in funcs if used_names(n) & names}
                continue
        out.add("<module>")
    return out


# decorators that only wrap the function they sit on (no registry, no import-time effect beyond it)
WRAPPERS = {"staticmethod", "classmethod", "property", "setter", "getter", "deleter", "lru_cache", "cache",
            "cached_property", "wraps", "abstractmethod", "contextmanager", "asynccontextmanager"}


def wrapper_only(f, ln):
    """True if every decorator of F on line LN is a plain wrapper (WRAPPERS): its change touches only F."""
    on = [d for d in f.decorator_list if d.lineno <= ln <= d.end_lineno]
    name = lambda d: getattr(d.func if isinstance(d, ast.Call) else d, "attr", None) or getattr(d.func if isinstance(d, ast.Call) else d, "id", "")
    return bool(on) and all(name(d) in WRAPPERS for d in on)


def qualified(f, tree):
    """F's name as the trace records it: `Class.name` for a method of a class (not a static method), else the name."""
    if any(getattr(d, "id", "") == "staticmethod" for d in f.decorator_list):
        return f.name
    owner = next((c for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and f in c.body), None)
    return f"{owner.name}.{f.name}" if owner else f.name


def ran_any(names, ran):
    """True if a benchmark that ran RAN (trace names of one file) ran one of the changed NAMES. A `Class.name` matches
 exactly when the trace records methods by class (tests/deptrace), else by its bare name."""
    by_class = any("." in r for r in ran)
    return any(n in ran or ("." in n and not by_class and n.rsplit(".", 1)[1] in ran) for n in names)


def names_used_elsewhere(path, names):
    """True if another repo Python file reads one of NAMES from PATH's module: `mod.NAME`, `from …mod import NAME`
 or `from …mod import *`."""
    stem, alt = re.escape(Path(path).stem), "|".join(map(re.escape, names))
    rx = re.compile(rf"\b{stem}\.({alt})\b|from\s+[\w.]*\b{stem}\s+import\s*(\([^)]*|[^\n]*)\b({alt}|\*)")
    for f in tracked():
        if f != path and f.endswith(".py") and not f.startswith("tests/") and rx.search((ROOT / f).read_text(errors="replace")):
            return True
    return False


def touched(path, a, b):
    """Names (see changed_names) a change of Python file PATH from rev A to rev B ("" = index, None = working tree)
 touches on either side, or None when only the whole file can be judged."""
    old, new = blob(a, path), (blob(b, path) if b is not None else (ROOT / path).read_text(errors="replace"))
    if old is None and new is None:
        return None
    old, new = old or "", new or ""                         # an added / deleted file: every line of it changed
    ol, nl = old.splitlines(), new.splitlines()
    olines, nlines = set(), set()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ol, nl, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        olines.update(range(i1 + 1, i2 + 1) if i2 > i1 else ())
        nlines.update(range(j1 + 1, j2 + 1) if j2 > j1 else ())
    kept = class_names(old) & class_names(new)
    o, n = changed_names(path, old, olines, kept), changed_names(path, new, nlines, kept)
    return None if o is None or n is None else o | n


def select(files, why=None, revs=None):
    """Benchmarks to run for changed FILES. With REVS (a, b) a Python file counts per function: a benchmark runs if it
 ran one of the changed functions, or imported the file when the change is import-time code."""
    keys = set(ALWAYS)
    for f in files:
        if f in RUNNER:
            keys.add("6")
            why is not None and why.setdefault("6", []).append(f)
            continue
        names = touched(f, *revs) if revs and f.endswith(".py") and not f.startswith("tests/") else None
        hit = set()
        for k in benchmarks():
            if f not in deps(k) or (f.startswith(STATIC) and trace(k) is not None and not reads_static(k, f)):
                continue
            ran = (trace(k) or {}).get(f)
            if names is None or not ran or "<module>" in names and "<module>" in ran or ran_any(names - {"<module>"}, ran):
                hit.add(k)
        if f.startswith(STATIC):
            hit |= static_owners(f)
        hit |= {k for pre, k in NATIVE.items() if f.startswith(pre) and k in benchmarks()}
        m = re.match(r"tests/(\d+)-", f)
        if m and m.group(1) in benchmarks():
            hit.add(m.group(1))
        if not (ROOT / f).exists() and f.endswith(".py"):       # deleted module: whoever imported it by name
            stem = Path(f).stem
            hit |= {k for k in benchmarks() for g in deps(k) if g.endswith(".py")
                    for _, mod, imported in parsed(g)[0] if stem in mod.split(".") or stem in imported}
        if why is not None:
            for k in hit:
                ran = (trace(k) or {}).get(f)
                hits = {n for n in names or () if ran and ran_any({n}, ran)}
                why.setdefault(k, []).append(f + (f" ({', '.join(sorted(hits))})" if hits else ""))
        keys |= hit
    return sorted(keys, key=int)


def code_changed(path, a, b):
    """True unless PATH differs between revs A and B (b "" = the index) only in comments / blank lines."""
    old, new = blob(a, path), blob(b, path)
    if old is None or new is None:
        return True
    return normalize(path, old) != normalize(path, new)


def staged_files():
    return [(f, "HEAD", "") for f in git("diff", "--cached", "--name-only").split() if code_changed(f, "HEAD", "")]


def range_files(ranges):
    """(file, A, B) for the code files the commits in RANGES (A..B; A empty = everything not on a remote) change."""
    out = set()
    for r in ranges:
        a, _, b = r.partition("..")
        if not a:
            revs = git("rev-list", b, "--not", "--remotes").split()
            if not revs:
                continue
            a = git("rev-parse", f"{revs[-1]}^").strip() or git("hash-object", "-t", "tree", "/dev/null").strip()
        for f in git("diff", "--name-only", a, b).split():
            if code_changed(f, a, b):
                out.add((f, a, b))
    return sorted(out)


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    if argv[0] == "--deps":
        print("\n".join(sorted(deps(argv[1]))))
        return 0
    show = "--why" in argv
    argv = [a for a in argv if a != "--why"]
    if argv[0] == "--staged":
        files = staged_files()
    elif argv[0] == "--range":
        files = range_files(argv[1:])
    else:
        files = argv
    why, keys = {}, set(ALWAYS)
    if not argv[0].startswith("--"):
        files = [(f, "HEAD", None) for f in files]
    for f, a, b in files:
        keys |= set(select([f], why, (a, b)))
    keys = sorted(keys, key=int)
    if show:
        names = benchmarks()
        print(f"select: {len(files)} code file(s) changed", file=sys.stderr)
        for k in keys:
            src = why.get(k, [])
            print(f"  {names[k]:<14} <- " + (", ".join(src[:4]) + (f" +{len(src) - 4}" if len(src) > 4 else "") if src else "(always)"),
                  file=sys.stderr)
    print(" ".join(keys))
    return 0


if __name__ == "__main__":
    sys.exit(main())
