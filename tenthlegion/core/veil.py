# SPDX-License-Identifier: MIT
"""Veil: configured place and network words in Tenth Legion's own records are masked with same-shape codes, so the
records never state them plainly.

1. Codebook: each sensitive phrase has a code of the same shape (same number of characters, wide where the phrase is
 wide, ASCII where it is ASCII), so a code takes exactly the bytes, the JSON-escaped bytes and the terminal columns of
 the phrase. Records are therefore rewritten in place without moving any offset: append-only logs, terminal replays
 (.tty), byte-offset tails and JSON all stay valid, and a running writer is never disturbed.
2. The codebook lives only in `<state>/veil/index.enc`, encrypted; nothing in git names a phrase. `lookup CODE` reads
 a code's meaning back.
3. Coordinates: a pair of high-precision numbers inside the region's box is masked to zeros of the same length; his
 phone's fixes themselves are sealed in the endpoints store (core/endpoints.py) and read back in memory only.
4. Key: one random 32-byte data key kept in password-vault (entry `tenthlegion-veil`), fetched per process through
 `vault get --exec-env` (audited) and held in memory only. Crypto is stdlib: HMAC-SHA256 counter-mode keystream,
 encrypt-then-MAC (separate derived keys), zlib inside. Tests pass a key in TENTHLEGION_VEIL_KEY (hex).
5. Writes: `text` at the write points (tenthlegion.log formatter, chat logs, job records, agent stream logs, worklog);
 `sweep` everything else under the state folder, run by the service every minute over files changed since the
 last pass (core/ops.py veil_keeper). Never blocks a writer: until the codebook is loaded, text passes unchanged
 and the next sweep catches it.

CLI: veil.py status | init | lookup CODE | rules | add (JSON lines on stdin) | keep [--unrelated] (names on stdin)
 | scan [PATH..] | apply [--all] [PATH..] | unveil (JSON lines on stdin) | verify STAMP | restore STAMP PATH
"""
import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
import zlib
from datetime import datetime
from pathlib import Path

try:
    from . import home as jvhome, i18n
except ImportError:     # run as a script or imported with tenthlegion/core on sys.path
    import i18n
    from core import home as jvhome      # i18n put tenthlegion/ on sys.path

TENTHLEGION = Path(__file__).resolve().parent.parent
WORKSPACE = TENTHLEGION.parent
VAULT_CLI = os.environ.get("TENTHLEGION_VAULT_CLI") or os.path.expanduser(str((json.loads(
    jvhome.own_config().read_text(encoding="utf-8")) if jvhome.own_config().exists() else {}).get("vault_cli") or ""))   # config `vault_cli`
VAULT_SITE = "tenthlegion-veil"
MAGIC = b"VEIL1"
LAT, LON = (18.0, 54.0), (73.0, 135.0)          # the region's bounding box; outside it no number is touched
COORD_GAP = 80                                   # max characters between the two numbers of one pair
TEXT_EXT = re.compile(r"\.(json|jsonl|log|md|txt|tty|brief|turns|html|status|out|err|csv|tsv|yaml|yml|patch|diff)"
                      r"(\.\d+)?$|\.log\.\d+$")
SKIP_DIRS = {"ios-build", "ios-release", "DerivedData", "node_modules", ".git", "__pycache__", "veil",
             "publish"}                          # the public version being made: a code in it would go out, or break its tools
SKIP_FILES = {"endpoints.json"}                  # sealed by core/endpoints.py itself; masking would zero its fixes
MAX_BYTES = 400_000_000
REC_TZ = "%Y%m%d-%H%M%S"


def state_dir() -> Path:
    return jvhome.state()


def home() -> Path:
    return Path(os.environ.get("TENTHLEGION_VEIL_DIR") or state_dir() / "veil")


def enabled() -> bool:
    return (home() / "index.enc").exists()


# ------------------------------------------------------------------ key and crypto

_key, _key_lock = None, threading.Lock()


def _fetch_key(timeout=60) -> bytes:
    env = os.environ.get("TENTHLEGION_VEIL_KEY")
    if env:
        return bytes.fromhex(env)
    child = [sys.executable, "-c", "import os,sys;sys.stdout.write(os.environ['TENTHLEGION_VEIL_KEY'])"]
    r = subprocess.run([VAULT_CLI, "get", VAULT_SITE, "--purpose", "tenthlegion: veil records data key",
                        "--exec-env", "TENTHLEGION_VEIL_KEY", "--"] + child, capture_output=True, timeout=timeout)
    if r.returncode or len(r.stdout) < 40:
        raise RuntimeError(f"vault get {VAULT_SITE} failed (exit {r.returncode})")
    return base64.b64decode(r.stdout.strip())


def key() -> bytes:
    global _key
    with _key_lock:
        if _key is None:
            k = _fetch_key()
            if len(k) != 32:
                raise RuntimeError("veil key must be 32 bytes")
            _key = k
        return _key


def _sub(master, label):
    return hmac.new(master, label, hashlib.sha256).digest()


def _stream(k, nonce, n):
    base, out, c = hmac.new(k, digestmod=hashlib.sha256), [], 0
    while c * 32 < n:
        h = base.copy()
        h.update(nonce + c.to_bytes(8, "big"))
        out.append(h.digest())
        c += 1
    return b"".join(out)[:n]


def _xor(a, b):
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big") if a else b""


def seal_bytes(data: bytes, aad: str = "", master: bytes = None) -> bytes:
    master = master or key()
    ek, mk = _sub(master, b"veil-enc"), _sub(master, b"veil-mac")
    nonce, body = secrets.token_bytes(16), zlib.compress(data, 6)
    ct = _xor(body, _stream(ek, nonce, len(body)))
    tag = hmac.new(mk, aad.encode() + b"\0" + nonce + ct, hashlib.sha256).digest()
    return MAGIC + nonce + ct + tag


def unseal_bytes(blob: bytes, aad: str = "", master: bytes = None) -> bytes:
    master = master or key()
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 48:
        raise ValueError("not a veil blob")
    ek, mk = _sub(master, b"veil-enc"), _sub(master, b"veil-mac")
    nonce, ct, tag = blob[5:21], blob[21:-32], blob[-32:]
    if not hmac.compare_digest(tag, hmac.new(mk, aad.encode() + b"\0" + nonce + ct, hashlib.sha256).digest()):
        raise ValueError("veil blob failed authentication")
    return zlib.decompress(_xor(ct, _stream(ek, nonce, len(ct))))


def seal(obj, aad: str = "") -> str:
    """A JSON value sealed into one ASCII string (for fields inside JSON records)."""
    return "veil1:" + base64.b64encode(seal_bytes(json.dumps(obj, ensure_ascii=False).encode(), aad)).decode()


def unseal(s: str, aad: str = ""):
    if not isinstance(s, str) or not s.startswith("veil1:"):
        raise ValueError("not a sealed value")
    return json.loads(unseal_bytes(base64.b64decode(s[6:]), aad))


def sealed(s) -> bool:
    return isinstance(s, str) and s.startswith("veil1:")


# ------------------------------------------------------------------ codebook

def _cls(ch):
    if ord(ch) < 128:
        return "a"
    return "w" if unicodedata.east_asian_width(ch) in ("W", "F") else None


def shape_ok(plain: str, code: str) -> bool:
    """Same shape: equal length, each position ASCII-for-ASCII or wide-for-wide, no JSON / line breaking characters."""
    if not plain or len(plain) != len(code) or plain == code:
        return False
    for p, c in zip(plain, code):
        if _cls(p) is None or _cls(p) != _cls(c) or c in "\"\\\n\r\t" or ord(c) < 32:
            return False
    return all(ord(c) <= 0xFFFF for c in plain + code)


def _esc(s):
    return "".join(c if ord(c) < 128 else "\\u%04x" % ord(c) for c in s)


GEN_KEEP = set(i18n.pattern("patterns.veil.gen_keep").replace("|", "")) - set("(?!)")   # generic place-name suffixes kept in a code


def gen_code(name: str) -> str:
    """A code for a learned place name: a placeholder letter first, generic suffix kept, the rest masked; ASCII left as is."""
    out = []
    wide = [i for i, c in enumerate(name) if _cls(c) == "w"]
    for i, c in enumerate(name):
        if _cls(c) != "w":
            out.append(c)
        elif i == wide[0]:
            out.append(i18n.t("server.veil.code_first"))
        elif i == wide[-1] and c in GEN_KEEP:
            out.append(c)
        else:
            out.append(i18n.t("server.veil.code_other"))
    return "".join(out)


def _bounded(plain: str, keep: bool = False) -> str:
    """Regex for PLAIN; an ASCII word edge must not touch another word character (ids, base64 and sealed blobs hold
 letter runs like the ASCII phrases). A KEEP phrase holds from its first letter on, whatever comes before it (a
 terminal's cursor code ends in a letter: ESC[103G glued to "Bilibili's firewall" in a.tty)."""
    word = re.compile(r"[A-Za-z0-9]")
    pre = r"(?<![A-Za-z0-9_+/=-])" if word.match(plain[0]) and not keep else ""
    post = r"(?![A-Za-z0-9_])" if word.match(plain[-1]) else ""
    return pre + re.escape(plain) + post


class Book:
    """The decrypted codebook: rules [{plain, code, kind, meaning}], compiled for str and for raw bytes."""

    def __init__(self, data: dict):
        self.data = data
        rules = [r for r in data.get("rules", []) if r.get("kind") != "keep" and shape_ok(r.get("plain", ""), r.get("code", ""))]
        self.rules = rules
        self.table = {r["plain"]: r["code"] for r in rules}
        # keep: names left as they are although they hold a phrase (an institution's name; an existing file or folder,
        # so every path in a record still opens); matched first, being longer, and replaced by themselves
        self.keeps = sorted({r["plain"] for r in data.get("rules", []) if r.get("kind") == "keep" and r.get("plain")})
        self.table.update({k: k for k in self.keeps})
        plains = sorted(self.table, key=len, reverse=True)
        self.rx = re.compile("|".join(_bounded(p, self.table[p] == p) for p in plains)) if plains else None
        btab = {}
        for p, c in self.table.items():
            btab[p.encode()] = c.encode()
            if _esc(p) != p:
                btab[_esc(p).encode()] = _esc(c).encode()
                btab[_esc(p).upper().replace("\\U", "\\u").encode()] = _esc(c).upper().replace("\\U", "\\u").encode()
        self.btab = btab
        bp = sorted(btab, key=len, reverse=True)
        raw = {p.encode() for p in self.table}       # JSON-escaped variants end in hex digits: never word-bounded
        self.brx = re.compile(b"|".join(_bounded(x.decode(), btab[x] == x).encode() if x in raw else re.escape(x) for x in bp)) if bp else None
        self.hunt = [p for p, c in self.table.items() if p != c]      # what a text must hold before rx is worth running
        self.bhunt = [p for p, c in btab.items() if p != c]

    def coded(self, s: str) -> str:
        """S with its phrases replaced. rx tries every phrase at every character (0.8 MB/s); a plain search rules
 most texts out first at a small part of that (2026-12-16: a sweep never finished within its 30 min)."""
        return self.rx.sub(lambda m: self.table[m.group(0)], s) if any(p in s for p in self.hunt) else s

    def spots(self, data: bytes):
        """(start, end) of each stretch of DATA covered by phrases and kept names, touching ones joined, in order: brx
 can match nowhere else, and not across two of them. END is one byte past, for brx's look at what follows."""
        hits = [(at, at + len(p)) for p in self.bhunt for at in _finds(data, p)]
        if not hits:
            return []
        hits += [(at, at + len(p)) for p, c in self.btab.items() if p == c for at in _finds(data, p)]
        out = []
        for a, z in sorted(hits):
            if out and a <= out[-1][1]:
                out[-1][1] = max(out[-1][1], z)
            else:
                out.append([a, z])
        return [(a, z + 1) for a, z in out]


def _finds(data, p):
    at = data.find(p)
    while at >= 0:
        yield at
        at = data.find(p, at + 1)


NUM = re.compile(r"(?<![\d.])\d{1,3}\.\d{4,}(?![\d])")
BNUM = re.compile(rb"(?<![\d.])\d{1,3}\.\d{4,}(?![\d])")


ESCAPES = re.compile(r"(?:\x1b|\\+(?:u001b|x1b|033))\[[0-9;?]*[A-Za-z]|\\+u[0-9a-fA-F]{4}|%[0-9A-Fa-f]{2}")
APART = re.compile(r"(?<![A-Za-z0-9_])\d|\][^\[\],]*\w[^\[\],]*\[")      # another number, or a named second list
OTHER = re.compile(r"(?!(?:float|double|decimal)\d*\()(?<![A-Za-z])[A-Za-z_]\w{2,}(?:[\\\"'\s]{0,6}[:=]|\()|\].*[A-Za-z]{4}", re.S)  # a field of its own
ROW = re.compile(r"[\s,\d.+-]*")                                                # a list of bare numbers
NAMED = re.compile(r"(?i)(?:(?<![a-z])|job|geo|start|end|dest|min|max|center)(?:lat|lon|lng|long|lot|(?:lat|lon)[a-z]*tude)(?:_[a-z]+)?\W*$")  # the second number is called latitude / longitude


def _joined(gap) -> bool:
    """Whether the text between two numbers lets them be one point: a score and the next metric, or the last mean and
 the first deviation, are not (2026-12-14: video scores and image statistics were zeroed as coordinates)."""
    if len(gap) > COORD_GAP:
        return False
    gap = ESCAPES.sub(" ", gap.decode("utf-8", "replace") if isinstance(gap, (bytes, bytearray)) else gap)
    return bool(NAMED.search(gap)) or not (APART.search(gap) or OTHER.search(gap))


CURSOR = re.compile(r"(?:\x1b|\\+(?:u001[bB]|x1b|033))\[\d*[CG]")
QUOTING = re.compile(r"""\\+(?=["'])""")


def _display_parts(text_, a, z):
    """Read a bounded display window without moving either offset in the original record."""
    t = text_[max(0, a - 200):z + 200]
    t = t.decode("latin-1") if isinstance(t, (bytes, bytearray)) else t
    at = min(a, 200)
    return tuple(QUOTING.sub("", CURSOR.sub(" ", part))
                 for part in (t[:at], t[at:at + z - a], t[at + z - a:]))


def _in_row(parts) -> bool:
    """Whether the pair at A..Z stands in a longer list of bare numbers that is no point with a height and no box of
 two points (2026-12-17: the widths of a page's columns were zeroed)."""
    before, pair, after = parts
    t = before + pair + after
    at = len(before)
    left, right = t.rfind("[", 0, at), t.find("]", at + len(pair))
    if left < 0 or right < 0 or not ROW.fullmatch(t[left + 1:right]):
        return False
    try:
        row = [float(x) for x in t[left + 1:right].split(",")]
    except ValueError:
        return False
    box = [LAT[0] <= v <= LAT[1] or LON[0] <= v <= LON[1] for v in row]
    return len(row) > 2 and not (all(box[:2]) if len(row) == 3 else all(box))


NEAR = re.compile(r"[\s,\"'\\]{1,24}(\d{1,3}\.\d+)(?![\d.])")
RAW = re.compile(r"\d+\.\d{12,}(?:\s|\\+[nrt]|(?:\x1b|\\+(?:u001[bB]|x1b))\[\d*[CG])+\d+\.\d{12,}")  # unrounded results side by side
LISTED = re.compile(r"([A-Za-z_]\w{2,})[\s\"'\\]*[:=]\s*\[[\s\"'\\]*\d{1,3}\.\d+[\s,\"'\\]+$")    # second of a named list


def _ranges(parts) -> bool:
    """Whether one of the two numbers is an end of a span (68.3333-75.5667), or the pair only meets where one couple of
 bare numbers ends and the next begins, its neighbours of the same kind far off (2026-12-17: the times of a film's
 pieces were zeroed; the box of a place has its neighbours close by). Two unrounded results side by side (sizes in
 GB printed by a script) are no place either: a recorded fix is named or has a comma. A list named after something else is none."""
    left, pair, right = parts
    left, right = left[-48:], right[:48]
    first, second = (re.match(r"[\d.]+", pair).group(0), re.search(r"[\d.]+$", pair).group(0))
    if re.search(r"\d-$", left) or re.match(r"-\d", right) or pair == first + "-" + second \
            or RAW.fullmatch(pair):
        return True
    on = NEAR.match(right)
    back = re.search(r"(?<![\d.])(\d{1,3}\.\d+)[\s,\"'\\]{1,24}$", left)
    named = LISTED.search(left)
    if back and on and named and not re.search(r"(?i)box|bound|extent|view|lat|lon|lng|geo|coord", named.group(1)):
        return True
    kind = lambda v: "lat" if LAT[0] <= v <= LAT[1] else "lon" if LON[0] <= v <= LON[1] else None
    return any(m and kind(float(m.group(1))) == kind(float(v)) and abs(float(m.group(1)) - float(v)) > 2
               for m, v in ((back, first), (on, second)))


def _coord_spans(matches):
    """Spans of numbers that form a (lat, lon) pair inside the box, in either order, within COORD_GAP characters. A
 negative number is outside the box."""
    out, prev = set(), None
    for m in matches:
        v, text_, a = float(m.group(0)), m.string, m.start()
        sign = text_[a - 1:a] in ("-", b"-") and not text_[max(0, a - 2):max(0, a - 1)].isdigit()
        kind = None if sign else "lat" if LAT[0] <= v <= LAT[1] else "lon" if LON[0] <= v <= LON[1] else None
        if kind and prev and prev[0] != kind and _joined(text_[prev[1].end():a]):
            parts = _display_parts(text_, prev[1].start(), m.end())
            if not _in_row(parts) and not _ranges(parts):
                out.update({prev[1].span(), m.span()})
        prev = (kind, m) if kind else None
    return out


def _mask(s):
    return s[:0] + (b"0." if isinstance(s, bytes) else "0.") + (b"0" if isinstance(s, bytes) else "0") * (len(s) - 2)


_book, _book_lock, _loading = None, threading.Lock(), False
_book_mtime = 0.0


def load(force=False) -> "Book | None":
    """Decrypt the index (blocking; fetches the key once per process). None when the veil is not set up here."""
    global _book, _book_mtime
    path = home() / "index.enc"
    if not path.exists():
        return None
    mt = path.stat().st_mtime
    with _book_lock:
        if _book is None or force or mt != _book_mtime:
            _book = Book(json.loads(unseal_bytes(path.read_bytes(), "veil-index")))
            _book_mtime = mt
        return _book


def book(wait=False):
    """The codebook if loaded; never blocks a writer unless WAIT (first call starts loading in the background)."""
    global _loading
    if _book is not None:
        try:
            if (home() / "index.enc").stat().st_mtime != _book_mtime and not _loading:
                _loading = True
                threading.Thread(target=_bg_load, daemon=True, name="veil-load").start()
        except OSError:
            pass
        return _book
    if not enabled():
        return None
    if wait:
        try:
            return load()
        except Exception:
            return None
    if not _loading:
        _loading = True
        threading.Thread(target=_bg_load, daemon=True, name="veil-load").start()
    return None


def _bg_load():
    global _loading
    try:
        load()
    except Exception as e:
        sys.stderr.write(f"veil: codebook not loaded: {type(e).__name__}\n")
    finally:
        _loading = False


def text(s, wait=False):
    """S with every phrase replaced by its code and region coordinate pairs masked; same length, same shape."""
    if not isinstance(s, str) or not s:
        return s
    b = book(wait)
    if b is None:
        return s
    if b.rx:
        s = b.coded(s)
    spans = _coord_spans(NUM.finditer(s))
    if spans:
        chars = list(s)
        for a, z in spans:
            chars[a:z] = list(_mask(s[a:z]))
        s = "".join(chars)
    return s


def patches(data: bytes, b: Book):
    """(offset, old, new) for every phrase (raw or JSON-escaped) and coordinate pair in DATA."""
    out = []
    if b.brx:
        out += [(m.start(), m.group(0), b.btab[m.group(0)]) for a, z in b.spots(data) for m in b.brx.finditer(data, a, z) if b.btab[m.group(0)] != m.group(0)]
    out += [(a, data[a:z], _mask(data[a:z])) for a, z in _coord_spans(BNUM.finditer(data))]
    return sorted(out)


def keep_names(names, unrelated=False) -> int:
    """Record existing file / folder names (stems) that hold a phrase as keep rules, so records naming them still
 point at them; with UNRELATED, whole phrases where a word means something else (a continent, a company, a site's
 own firewall: 2026-12-18 a reply on Napoleon was coded) are kept as written. Returns how many were new."""
    b = load()
    if b is None or b.rx is None:
        return 0
    have, new = set(b.table), []
    meaning = i18n.t("server.veil.unrelated_meaning" if unrelated else "server.veil.keep_meaning")
    for n in names:
        stem = n.rsplit(".", 1)[0] if "." in n[1:] and not unrelated else n
        if stem and stem not in have and any(p in stem for p in b.hunt) and any(b.table.get(m.group(0)) != m.group(0) for m in b.rx.finditer(stem)):
            new.append({"plain": stem, "code": stem, "kind": "keep", "meaning": meaning, "added": time.time()})
            have.add(stem)
    if new:
        save_rules(b.data.get("rules", []) + new, b.data)
    return len(new)


def named(root=None):
    """Every file and folder name under ROOT (the state folder) -- for keep_names."""
    for dirpath, dirs, files in os.walk(root or state_dir()):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith("ios-build") and not d.endswith(".app")]
        yield from dirs
        yield from files


def learn(names, meaning=i18n.t("server.veil.place_meaning")):
    """Add place names (from his own fixes) to the codebook with generated codes; returns how many were new."""
    b = load()
    if b is None:
        return 0
    have = set(b.table)
    new = []
    for n in names:
        n = " ".join(str(n or "").split())
        if len(n) < 2 or n in have or not any(_cls(c) == "w" for c in n):
            continue
        code = gen_code(n)
        if shape_ok(n, code) and not any(p in code for p in have):
            new.append({"plain": n, "code": code, "kind": "place", "meaning": meaning, "added": time.time()})
            have.add(n)
    if new:
        save_rules(b.data.get("rules", []) + new, b.data)
    return len(new)


def save_rules(rules, base=None):
    data = dict(base or {})
    data["rules"] = rules
    data["updated"] = time.time()
    path = home() / "index.enc"
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(seal_bytes(json.dumps(data, ensure_ascii=False).encode(), "veil-index"))
    os.replace(tmp, path)
    return load(force=True)


# ------------------------------------------------------------------ records on disk

def roots_of(roots) -> list:
    return list(map(Path, roots or [state_dir(), jvhome.context("RECENT.md"), jvhome.context("MEMORY.md"), jvhome.skill("worklog", "state")]))


def walked(name) -> bool:
    return name not in SKIP_DIRS and not name.startswith("ios-build") and not name.endswith(".app")


def wanted(name) -> bool:
    return name not in SKIP_FILES and bool(TEXT_EXT.search(name))


def targets(roots=None):
    """Text records under the state folder (and the generated recent-work index), skipping builds and the veil itself."""
    for root in roots_of(roots):
        if root.is_file():
            yield root
            continue
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if walked(d)]
            for f in files:
                if wanted(f) and not os.path.islink(os.path.join(dirpath, f)):
                    yield Path(dirpath) / f          # a link leads to a file that is no record of this folder


FULL_WALK_S = 900.0         # every record is looked at this often; in between only the lately changed ones
LATELY_S = 6 * 3600.0       # a record untouched this long that is appended to again waits for the next full look


def changed(since, mark: Path, now=None) -> list:
    """[(mtime, path, stat)] of the targets changed after SINCE. Looking at all 44,000 of them every minute took 6 s of a
 core each time: between full looks only the folders whose listing changed (a record made or replaced)
 and the records changed in the last hours are read; both are kept beside MARK. A full look reaches back to the one
 before it, so an old record appended to in between is not missed."""
    now, keep = now or time.time(), mark.with_name("sweep-walk.json")
    try:
        memo = json.loads(keep.read_text(encoding="utf-8"))
        last, dirs, hot = memo["at"], memo["dirs"], memo["hot"]
    except (OSError, ValueError, KeyError, TypeError):
        last, dirs, hot = 0.0, {}, []
    full = not 0 <= now - last < FULL_WALK_S or now - since > LATELY_S
    since = min(since, last - 5) if full and last else since
    out, late = {}, []

    def look(path):
        with contextlib.suppress(OSError):
            st = os.stat(path)
            if st.st_mtime >= since:
                out[path] = (st.st_mtime, Path(path), st)
            if now - st.st_mtime < LATELY_S:
                late.append(path)

    def read(folder):
        """FOLDER's records, and every folder below it that is not known yet."""
        todo = [folder]
        while todo:
            d = todo.pop()
            try:
                dirs[d] = os.stat(d).st_mtime_ns     # before the listing: a record made meanwhile is seen next time
                with os.scandir(d) as it:
                    ents = [(e.name, e.path, e.is_dir(follow_symlinks=False), e.is_symlink()) for e in it]
            except OSError:
                dirs.pop(d, None)
                continue
            for name, path, folder_, link in ents:
                if folder_ and walked(name) and path not in dirs:
                    todo.append(path)
                elif not folder_ and not link and wanted(name):
                    look(path)
    roots = [str(r) for r in roots_of(None)]
    if full:
        dirs, moved = {}, [r for r in roots if os.path.isdir(r)]
    else:
        for path in hot:
            look(path)
        moved = [d for d, was in dirs.items() if (os.stat(d).st_mtime_ns if os.path.isdir(d) else 0) != was]
    for d in moved:
        read(d)
    for path in roots:
        if os.path.isfile(path):
            look(path)
    tmp = keep.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": now if full else last, "dirs": dirs, "hot": sorted(set(late))}), encoding="utf-8")
    tmp.replace(keep)
    return list(out.values())


def _rel(p: Path) -> str:
    p = Path(p).resolve()
    for base in (state_dir().resolve(), WORKSPACE.resolve()):
        try:
            return str(p.relative_to(base))
        except ValueError:
            continue
    return str(p).lstrip("/")


def patch_file(path: Path, b: Book, backup: Path = None, start=0) -> int:
    """Patch PATH in place (same inode, same offsets, each patch re-checked right before it is written); with START only
 what follows it, beginning past a number that START may cut in two."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return 0
        with open(path, "r+b") as f:
            f.seek(start)
            data = f.read()
            if start:
                cut = len(data) - len(data.lstrip(b"0123456789."))
                start, data = start + cut, data[cut:]
            todo = [(start + off, old, new) for off, old, new in patches(data, b)]
            if not todo:
                return 0
            if backup is not None:
                dst = backup / (_rel(path) + ".veil")
                dst.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(seal_bytes(data, "veil-backup"))
            n = 0
            for off, old, new in todo:
                f.seek(off)
                if f.read(len(old)) == old:
                    f.seek(off)
                    f.write(new)
                    n += 1
            f.flush()
            return n
    except (OSError, PermissionError):
        return 0


PACE_MB_S = float(os.environ.get("TENTHLEGION_VEIL_PACE_MB_S") or 8)   # read budget: a pass never hogs disk or CPU
DUTY = float(os.environ.get("TENTHLEGION_VEIL_DUTY") or 0.25)          # CPU share a paced pass may take (one core at most)


TAIL_MIN = 1 << 20          # a record at least this big is remembered, and read on from its last end
TAIL_OVER = 1 << 16         # read again before that end: a phrase or a pair of coordinates may straddle it
TAIL_FULL_S = 86400.0       # and read whole once a day all the same


class Seen:
    """How far each big growing record (a log, a stream) was read, kept beside the mark. 2026-12-16: every pass read
 49 MB of log again for the few KB added since the last one."""

    def __init__(self, path: Path, now=None):
        self.path, self.now = path, now or time.time()
        self.book = (home() / "index.enc").stat().st_mtime_ns if (home() / "index.enc").exists() else 0
        try:
            self.rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.rows = {}

    @staticmethod
    def _edge(path, size) -> str:
        with open(path, "rb") as f:
            f.seek(max(0, size - 4096))
            return hashlib.sha1(f.read(min(size, 4096))).hexdigest()

    def start(self, p: Path, st) -> int:
        """Where to begin in P: 0 unless it only grew since it was last read, under the same codebook, within the day."""
        r = self.rows.get(str(p))
        try:
            if r and r["ino"] == st.st_ino and r["size"] <= st.st_size and r["book"] == self.book \
                    and 0 <= self.now - r["full"] < TAIL_FULL_S and r["edge"] == self._edge(p, r["size"]):
                return max(0, r["size"] - TAIL_OVER)
        except (OSError, KeyError, TypeError):
            pass
        return 0

    def note(self, p: Path, st, start):
        """P was read from START up to the size it had in ST (what came after is read next time)."""
        if st.st_size < TAIL_MIN:
            self.rows.pop(str(p), None)
            return
        try:
            full = self.rows[str(p)]["full"] if start else self.now
            self.rows[str(p)] = {"ino": st.st_ino, "size": st.st_size, "edge": self._edge(p, st.st_size), "book": self.book, "full": full}
        except (OSError, KeyError):
            self.rows.pop(str(p), None)

    def save(self):
        self.rows = {k: r for k, r in self.rows.items() if self.now - r.get("full", 0) < TAIL_FULL_S}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.rows), encoding="utf-8")
        tmp.replace(self.path)


def background():
    """This process and its children at background priority (PRIO_DARWIN_BG: efficiency cores, throttled I/O) and
 nice 15: a sweep is batch work, never beside the service's chat, web and Discord (starvation)."""
    for which, prio in ((4, 0x1000), (os.PRIO_PROCESS, 15)):
        try:
            os.setpriority(which, 0, prio)
        except (OSError, AttributeError):
            pass


def sweep(paths=None, since=0.0, backup: Path = None, pace=0.0, mark: Path = None, mark_every=2.0) -> dict:
    """Patch every target changed after SINCE (epoch), reading at most PACE MB/s when PACE. Returns {relpath: patches}.
 With MARK, files go oldest change first and MARK keeps the progress every few seconds, so a pass cut short (the
 caller's timeout) resumes where it stopped instead of rescanning everything (every full pass once hit 1800 s)."""
    b = book(wait=True)
    if b is None:
        return {}
    lock = None
    if mark:                   # one marked pass at a time: two passes rewound each other's mark 
        import fcntl
        lock = open(mark.with_suffix(".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            print("veil: another marked pass is running; skipped", file=sys.stderr)
            return {}
    if not paths and keep_names(named()):
        b = load()
    start, done, kept = time.time(), {}, time.monotonic()
    todo = changed(since, mark) if mark and since and not paths else []
    for p in () if mark and since and not paths else map(Path, paths) if paths else targets():
        try:
            st = p.stat()
        except OSError:
            continue
        if not (since and st.st_mtime < since):
            todo.append((st.st_mtime, p, st))
    seen = Seen(mark.with_name("sweep-seen.json")) if mark and not backup else None
    if mark:
        todo.sort(key=lambda t: t[0])
    for mtime, p, st in todo:
        if mark and time.monotonic() - kept >= mark_every:
            mark.write_text(json.dumps({"since": mtime}))
            if seen:
                seen.save()
            kept = time.monotonic()
        t0 = time.monotonic()
        at = seen.start(p, st) if seen else 0
        n = patch_file(p, b, backup, at)
        if seen:
            seen.note(p, st, at)
        if n:
            done[_rel(p)] = n
        if pace:               # read budget and CPU duty: work t seconds, rest t * (1 - DUTY) / DUTY
            used = time.monotonic() - t0
            time.sleep(max((st.st_size - at) / (pace * (1 << 20)), used * (1 - DUTY) / DUTY))
    if mark:
        mark.write_text(json.dumps({"since": start}))
        if seen:
            seen.save()
    if lock:
        lock.close()
    return done


def sweep_out(since=0.0, pace=PACE_MB_S, timeout=1800, mark: Path = None) -> dict:
    """The service's sweep, run in a background-priority child process (`veil.py sweep`), never in the caller: one
 pass over 8.8 GB inside the service held its GIL 69 CPU-minutes and starved chat, 8787 and Discord)."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "sweep", "--since", str(since), "--pace", str(pace)]
    cmd += (["--mark", str(mark)] if mark else []) + ["--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, preexec_fn=background)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return json.loads(r.stdout.strip().splitlines()[-1] or "{}")


_UESC = re.compile(r"\\u([0-9a-fA-F]{4})")


def _plain_of(s: str) -> str:
    return _UESC.sub(lambda m: chr(int(m.group(1), 16)), s)


def check_row(ctx: bytes, at: int, old: bytes, new: bytes, b: "Book") -> "str | None":
    """Why the row OLD -> NEW at AT of CTX may not be written, or None. NEW must be what the codebook's own phrases made
 OLD from (a reversal, never other text) and a keep rule must now cover it (else the next sweep codes it again)."""
    if len(old) != len(new) or old == new:
        return "shape"
    if ctx[at:at + len(old)] != old:
        return "changed"
    bare = Book({"rules": [r for r in b.data.get("rules", []) if r.get("kind") != "keep"]})
    try:
        po, pn = _plain_of(old.decode()), _plain_of(new.decode())
    except UnicodeDecodeError:
        return "shape"
    if bare.coded(pn) != po or (b"\\u" in old) != (b"\\u" in new):
        return "not-a-code"
    ctx = ctx[:at] + new + ctx[at + len(old):]
    if any(a < at + len(new) and a + len(o) > at for a, o, _ in patches(ctx, b)):
        return "not-kept"
    return None


def seal_copy(path: Path, stamp: str, data: bytes = None):
    """PATH (or DATA, its bytes now) sealed into backups/STAMP before it is changed; `restore STAMP REL` reads it back."""
    dst = home() / "backups" / stamp / (_rel(path) + ".veil")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(seal_bytes(path.read_bytes() if data is None else data, "veil-backup"))


def queue_file() -> Path:
    return home() / "unveil-queue.jsonl"


def queue(rows):
    """Rows this process may not write (an agent's fence keeps the chat logs read-only), handed to the service: its web
 side puts them back in memory and on disk (WebApp.unveil_records), checked again there."""
    q = queue_file()
    q.parent.mkdir(parents=True, exist_ok=True)
    with open(q, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({k: r[k] for k in ("path", "off", "old", "new")}, ensure_ascii=False) + "\n")


def queued() -> list:
    try:
        return [json.loads(l) for l in queue_file().read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        return []


def settle(rows, results):
    """Queue rows now answered are taken out; what was done or refused is kept beside it (unveil-done.jsonl)."""
    key = lambda r: (r["path"], int(r.get("off", -1)))
    q, gone = queue_file(), {key(r) for r in rows}
    left = [r for r in queued() if key(r) not in gone]
    tmp = q.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in left), encoding="utf-8")
    tmp.replace(q)
    with open(home() / "unveil-done.jsonl", "a", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps({**r, "at": time.time()}, ensure_ascii=False) + "\n")


def recode(paths) -> list:
    """Records still holding phrases the codebook has gained since they were last swept (2026-12-21: 4485 in 112
 files), coded now: in place with a sealed backup where this process may write, else queued for the service
 ({"path", "recode": true}), whose chat logs code them from memory (ChatLog.recode). Returns (path, verdict)."""
    stamp, out, later = datetime.now().strftime(REC_TZ) + "-recode", [], []
    b = load()
    for p in (Path(x).absolute() for x in paths):      # queued rows are read by the service in its own folder
        try:
            data = p.read_bytes()
        except OSError:
            out.append((str(p), "missing"))
            continue
        if not patches(data, b):
            out.append((str(p), "clean"))
            continue
        if not os.access(p, os.W_OK):
            later.append({"path": str(p), "recode": True})
            out.append((str(p), "queued"))
            continue
        done = sweep([p], backup=home() / "backups" / stamp)
        out.append((str(p), f"coded {sum(done.values())}"))
    if later:
        q = queue_file()
        q.parent.mkdir(parents=True, exist_ok=True)
        with open(q, "a", encoding="utf-8") as f:
            for r in later:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return out


def unveil(rows, stamp: str) -> dict:
    """Put back phrases a sweep coded where they meant something unrelated. ROWS:
 {path, off, old, new}, OLD the bytes on disk now, NEW the same length (check_row). Each file is sealed into
 backups/STAMP first; a file this process may not write is queued for the service (verdict "queued").
 Returns {"done": n, "<why>": n} and the per-row verdicts in "rows"."""
    b, out, sealed, later = load(), {"done": 0, "rows": []}, set(), []
    for r in rows:
        path, off, old, new = Path(r["path"]), int(r["off"]), r["old"].encode(), r["new"].encode()
        lo = max(0, off - 64)
        try:
            with open(path, "rb") as f:
                f.seek(lo)
                ctx = f.read(off - lo + len(old) + 64)
            why = check_row(ctx, off - lo, old, new, b)
        except OSError:
            why = "missing"
        if not why:
            try:
                with open(path, "r+b") as f:
                    if path not in sealed:
                        seal_copy(path, stamp)
                        sealed.add(path)
                    f.seek(off)
                    if f.read(len(old)) == old:
                        f.seek(off)
                        f.write(new)
                    else:
                        why = "changed"
            except PermissionError:
                why = "queued"
                later.append(r)
        out[why or "done"] = out.get(why or "done", 0) + 1
        out["rows"].append({**r, "verdict": why or "done"})
    if later:
        queue(later)
    return out


def count(data: bytes, b: Book) -> int:
    return len(patches(data, b))


def verify(stamp: str) -> dict:
    """Each backed-up file against its live copy: the live prefix must equal the backup with only the codebook's
 replacements applied (anything else differing = a change that is not ours). {rel: ok|changed-by-owner|missing}."""
    b, root, out = load(), home() / "backups" / stamp, {}
    for enc in root.rglob("*.veil"):
        rel = str(enc.relative_to(root))[:-5]
        live = (state_dir() / rel) if (state_dir() / rel).exists() else (WORKSPACE / rel)
        orig = unseal_bytes(enc.read_bytes(), "veil-backup")
        want = bytearray(orig)
        for off, old, new in patches(orig, b):
            want[off:off + len(old)] = new
        try:
            cur = live.read_bytes()
        except OSError:
            out[rel] = "missing"
            continue
        out[rel] = "ok" if cur[:len(want)] == bytes(want) and not patches(cur, b) else (
            "changed-by-owner" if cur[:len(want)] != bytes(want) else "new-plain-since")
    return out


# ------------------------------------------------------------------ CLI

def _init():
    """Create the data key in password-vault (once) and an empty codebook."""
    if not os.environ.get("TENTHLEGION_VEIL_KEY"):
        listed = subprocess.run([VAULT_CLI, "list"], capture_output=True, text=True).stdout
        if not any(l.split()[:1] == [VAULT_SITE] for l in listed.splitlines()):
            k = base64.b64encode(secrets.token_bytes(32)).decode()
            r = subprocess.run([VAULT_CLI, "put", VAULT_SITE, "--origin", "https://localhost", "--purpose",
                                "tenthlegion: veil records data key", "--note", "Tenth Legion veil.py data key; never printed"],
                               input=json.dumps({"username": "tenthlegion-veil", "password": k}), text=True, capture_output=True)
            if r.returncode:
                sys.exit(f"vault put failed: {r.stderr.strip()}")
    if not enabled():
        save_rules([], {"version": 1, "created": time.time()})
    print("veil ready:", home() / "index.enc")


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "init":
        _init()
    elif cmd == "status":
        b = load() if enabled() else None
        print(f"enabled={bool(b)} rules={len(b.rules) if b else 0} index={home() / 'index.enc'}")
    elif cmd == "rules":       # local lookup: prints plain meanings, never sent anywhere
        for r in load().rules:
            print(f"{r['code']}\t{r['plain']}\t{r.get('kind', '')}\t{r.get('meaning', '')}")
    elif cmd == "lookup":
        q = argv[1]
        for r in load().rules:
            if q in r["code"]:
                print(i18n.t("server.veil.lookup_line", code_=r['code'], plain=r['plain'], meaning=r.get('meaning', '')))
    elif cmd == "keep":        # names (one per line on stdin) kept as they are: existing files, institutions; --unrelated: phrases
        print(f"new keep rules: {keep_names((l.strip() for l in sys.stdin if l.strip()), unrelated='--unrelated' in argv)}")
    elif cmd == "recode":      # paths: code what the codebook gained since their last sweep (queued when read-only)
        for p, v in recode(argv[1:]):
            print(f"{v}\t{_rel(Path(p))}")
    elif cmd == "unveil":      # JSON lines {path, off, old, new} on stdin: unrelated phrases a sweep coded, put back
        stamp = datetime.now().strftime(REC_TZ) + "-unveil"
        res = unveil([json.loads(l) for l in sys.stdin.read().splitlines() if l.strip()], stamp)
        for r in res.pop("rows"):
            print(json.dumps(r, ensure_ascii=False))
        print(f"stamp\t{stamp}\t" + "\t".join(f"{k}\t{v}" for k, v in sorted(res.items())))
    elif cmd == "add":         # JSON lines {plain, code, kind, meaning} on stdin, so phrases never sit in argv
        b = load()
        rules, have, bad = list(b.data.get("rules", [])), set(b.table), 0
        for line in sys.stdin.read().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if not shape_ok(r["plain"], r["code"]) or r["plain"] in have:
                bad += 1
                continue
            rules.append({**r, "added": time.time()})
            have.add(r["plain"])
        save_rules(rules, b.data)
        print(f"rules={len(rules)} rejected={bad}")
    elif cmd == "scan":        # counts only: which records still hold a phrase
        b, total = load(), 0
        for p in (map(Path, argv[1:]) if argv[1:] else targets()):
            try:
                if p.stat().st_size > MAX_BYTES:
                    continue
                n = count(p.read_bytes(), b)
            except OSError:
                continue
            if n:
                total += n
                print(f"{n}\t{_rel(p)}")
        print(f"total\t{total}")
    elif cmd == "sweep":       # the service's incremental pass, in its own background process (sweep_out)
        background()
        opt = dict(zip(argv[1::2], argv[2::2]))
        done = sweep(since=float(opt.get("--since") or 0), pace=float(opt.get("--pace") or PACE_MB_S),
                     mark=Path(opt["--mark"]) if opt.get("--mark") else None)
        print(json.dumps(done, ensure_ascii=False) if "--json" in argv else f"files\t{len(done)}")
    elif cmd == "apply":       # backup (sealed) then patch in place; prints relpath and count
        background()           # batch: background priority, paced, files untouched since the last pass skipped
        stamp = datetime.now().strftime(REC_TZ)
        backup = home() / "backups" / stamp
        mark = home() / "sweep.json"
        since = 0.0 if "--all" in argv else float((json.loads(mark.read_text()) if mark.exists() else {}).get("since") or 0)
        paths = [a for a in argv[1:] if a != "--all"] or None
        done = sweep(paths, since=0.0 if paths else max(0.0, since - 5), backup=backup, pace=PACE_MB_S,
                     mark=None if paths else mark)
        for k, v in sorted(done.items()):
            print(f"{v}\t{k}")
        print(f"stamp\t{stamp}\tfiles\t{len(done)}\tpatches\t{sum(done.values())}")
    elif cmd == "verify":
        res = verify(argv[1])
        for k, v in sorted(res.items()):
            if v != "ok":
                print(f"{v}\t{k}")
        print(f"checked\t{len(res)}\tok\t{sum(v == 'ok' for v in res.values())}")
    elif cmd == "restore":     # write one file's original back from a backup (to a path you choose)
        enc = home() / "backups" / argv[1] / (argv[2] + ".veil")
        Path(argv[3]).write_bytes(unseal_bytes(enc.read_bytes(), "veil-backup"))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
