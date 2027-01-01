# SPDX-License-Identifier: MIT
"""Does a piece of Python only carry text about, or run anything? For sessionguard.py, on the syntax tree, nothing is executed.

data_only(code, run, word): True only when every call and every name in CODE is on the lists below: text and container work,
reading and writing files, functions defined in CODE itself, and programs started with constant arguments that run (the
shell judge; "" = harmless) lets by. Strings are then data, whatever they say. Anything else is False, and the caller falls
back to its rule for text that runs: no syntax tree, ctypes, getattr, exec / eval, an unknown module or method, a name
matching WORD, arguments put together at run time."""
from __future__ import annotations

import ast
import builtins
import importlib
import shlex
import types
import warnings

PLAIN = frozenset("re json textwrap string itertools collections math time datetime hashlib base64 difflib io pathlib glob fnmatch shutil csv html "
                  "unicodedata random ast copy uuid tempfile __future__".split())
PARTS = {"os": frozenset("path sep linesep makedirs mkdir remove unlink getcwd listdir scandir walk stat replace rename chmod getpid getuid fsync".split()),
         "sys": frozenset("argv stdin stdout stderr exit executable version version_info platform".split()),
         "subprocess": frozenset("PIPE DEVNULL STDOUT CalledProcessError TimeoutExpired".split())}
STARTS = frozenset("subprocess.run subprocess.call subprocess.check_call subprocess.check_output subprocess.Popen subprocess.getoutput "
                   "subprocess.getstatusoutput os.system os.popen".split())
START_ARGS = frozenset("capture_output text check timeout shell stdout stderr encoding errors universal_newlines".split())
BUILTINS = frozenset("open len print str repr int float bool bytes bytearray list dict set tuple frozenset range enumerate zip map filter sorted reversed min "
                     "max sum any all abs round isinstance issubclass type chr ord hex bin oct next iter slice divmod hash id format ascii super object input "
                     "property staticmethod classmethod exit quit True False None Ellipsis NotImplemented __name__ __file__ __doc__".split()) | {
    n for n, v in vars(builtins).items() if isinstance(v, type) and issubclass(v, BaseException)}
METHODS = frozenset((
    "replace count index rindex find rfind split rsplit splitlines join strip lstrip rstrip startswith endswith format encode decode lower upper title "
    "capitalize zfill ljust rjust center expandtabs partition rpartition removeprefix removesuffix translate casefold isdigit isalpha isalnum isspace "
    "append extend insert pop remove sort reverse copy clear update get items keys values setdefault add discard union intersection difference "
    "read readline readlines write writelines close flush seek tell truncate read_text read_bytes write_text write_bytes exists is_file is_dir mkdir unlink "
    "rename resolve absolute relative_to with_name with_suffix with_stem joinpath touch stat expanduser as_posix iterdir glob rglob chmod open "
    "group groups groupdict start end span sub subn finditer findall search match fullmatch communicate wait poll hexdigest digest "
    "isoformat strftime timestamp total_seconds date").split())


class Runs(Exception):
    """CODE does, or may do, more than carry data."""


class _Walk:
    def __init__(self, tree, run, word):
        self.run, self.word, self.alias, self.own, self.fixed = run, word, {}, set(), {}
        bound = {}
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                self.imports(n)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.own.add(n.name)
            elif isinstance(n, ast.arg):
                bound[n.arg] = 9
            elif isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                bound[n.id] = bound.get(n.id, 0) + 1
        for n in ast.walk(tree):                     # a name given one constant, once
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                self.fixed.update({t.id: n.value.value for t in n.targets if isinstance(t, ast.Name) and bound.get(t.id) == 1})

    def imports(self, n):
        if isinstance(n, ast.ImportFrom):
            if n.level or not n.module:
                raise Runs("relative import")
            pairs = [(a.asname or a.name, f"{n.module}.{a.name}") for a in n.names]
        else:
            pairs = [(a.asname or a.name.split(".")[0], a.name if a.asname else a.name.split(".")[0]) for a in n.names]
            for a in n.names:
                self.module(a.name)
        for name, full in pairs:
            if name == "*" or self.alias.setdefault(name, full) != full:
                raise Runs("star import, or one name for two things")
            if isinstance(n, ast.ImportFrom):
                self.module(n.module)

    @staticmethod
    def module(name):
        if name.split(".")[0] not in PLAIN and name.split(".")[0] not in PARTS:
            raise Runs(f"module {name}")

    def dotted(self, n) -> str:
        """The full name of N when it is, or is an attribute of, something imported."""
        parts = []
        while isinstance(n, ast.Attribute):
            parts.append(n.attr)
            n = n.value
        if not isinstance(n, ast.Name) or n.id not in self.alias:
            return ""
        return ".".join([self.alias[n.id], *reversed(parts)])

    def allowed(self, full):
        """A function or value of a listed module; never a module found inside one (pathlib.os)."""
        top, *rest = full.split(".")
        if top == "__future__":
            return
        if not rest or top in PARTS and rest[0] not in PARTS[top]:
            raise Runs(full)
        at = importlib.import_module(top)
        for i, part in enumerate(rest):
            at = getattr(at, part, None)
            if at is None or part.startswith("__") or isinstance(at, types.ModuleType) and (top, part) != ("os", "path"):
                raise Runs(full)
            if not isinstance(at, (type, types.ModuleType)) and i < len(rest) - 1:
                if rest[i + 1] in METHODS:
                    return                           # sys.stdout.write
                raise Runs(full)

    def text(self, n) -> str:
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        if isinstance(n, ast.Name) and n.id in self.fixed:
            return self.fixed[n.id]
        if self.dotted(n) == "sys.executable":
            return "python3"
        raise Runs("an argument put together at run time")

    def start(self, n):
        """subprocess / os.system: constant arguments only, judged as the shell command they are."""
        if len(n.args) != 1 or any(k.arg not in START_ARGS for k in n.keywords):
            raise Runs("a program started with more than its words")
        a = n.args[0]
        line = " ".join(shlex.quote(self.text(x)) for x in a.elts) if isinstance(a, (ast.List, ast.Tuple)) else self.text(a)
        if self.run(line):
            raise Runs(line)

    def visit(self, n):
        if isinstance(n, ast.Call):
            full = self.dotted(n.func)
            if full in STARTS:
                self.start(n)
                for k in n.keywords:
                    self.visit(k.value)
                return
            if full:
                self.allowed(full)
            elif isinstance(n.func, ast.Name):
                if n.func.id not in self.own and n.func.id not in BUILTINS:
                    raise Runs(f"{n.func.id}()")
                self.visit(n.func)
            elif isinstance(n.func, ast.Attribute) and (n.func.attr in METHODS or n.func.attr in self.own or n.func.attr == "__init__"):
                self.visit(n.func.value)
            else:
                raise Runs("a call of something unknown")
            for x in [*n.args, *(k.value for k in n.keywords)]:
                self.visit(x)
            return
        if isinstance(n, (ast.Name, ast.Attribute)):
            full, name = self.dotted(n), n.id if isinstance(n, ast.Name) else n.attr
            if self.word.search(name):
                raise Runs(name)
            if full:
                self.allowed(full)
                return
            if isinstance(n, ast.Attribute):
                if name.startswith("__"):
                    raise Runs(name)
            elif name not in BUILTINS and hasattr(builtins, name):
                raise Runs(name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            return
        for x in ast.iter_child_nodes(n):
            self.visit(x)


def data_only(code, run, word) -> bool:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
        walk = _Walk(tree, run, word)
        for name, full in walk.alias.items():
            if full not in STARTS and full not in PLAIN and full not in PARTS:
                walk.allowed(full)
        walk.visit(tree)
        return True
    except Exception:                                # noqa: BLE001 (not read, or more than data: the caller's own rule)
        return False
