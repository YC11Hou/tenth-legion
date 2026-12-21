# SPDX-License-Identifier: MIT
"""Secret gate: a password the user sends in any chat never lands in a record, and no reply ever says one back.

the user sent a password in plain text in the web chat (three spellings); it landed in chat.jsonl,
the lanes saw it and one lane echoed two spellings back ("be professional, keep it secret").

1. Inbound (`inbound` / `inbound_msg`, called where every channel's message enters: web.server Room.prepare_chat /
 post_said and core.chat ChatWorker.put): a secret is replaced by `server.secretgate.mask` naming a password-vault
 entry before anything is written. Found by (a) core.vault.find, (b) a known fingerprint, (c) a
 password context (keyword in this message or one of the previous CONTEXT_MSGS of the same conversation within
 CONTEXT_S) plus a password-like token, RULES below. New secrets go to `vault put` in a worker thread (never on the
 caller's thread); until stored, and for good if the vault fails, the value lives only in this process's memory.
2. Outbound (`outbound`, `event`): a lane's reply (core.chat on_result, before router / lane ledger / channels) and
 every rich.deliver send, plus live progress events, have every known secret replaced by the same mask; tenthlegion.log
 gets one line naming the entry, never the value.
3. Known secrets are fingerprints only: `<state>/secretgate/fingerprints.json` holds per entry (length, HMAC-SHA256)
 keyed by a key derived from the veil data key (core.veil.key); text is scanned by windows of those lengths over its
 printable-ASCII runs (windows start and end where letters-and-digits meet anything else). No value is stored here.
4. Records already written (`scrub_web`, web.server WebApp.scrub_secrets): at service start before any log is loaded, and
 every SECRET_SWEEP_S on the chat writer thread, chat.jsonl, conv/*.jsonl, conv-titles.jsonl and the index lose every
 known secret, JSON-aware, untouched lines byte-identical; a loaded log is cleaned in memory first, then rewritten.

CLI: secretgate.py status | check (text on stdin; prints hit entry names) | refresh [ENTRY...]
"""
import fcntl
import hashlib
import hmac
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

try:
    from . import home as jvhome, i18n, vault, veil
except ImportError:     # run as a script or imported with tenthlegion/core on sys.path
    import i18n
    from core import home as jvhome, vault, veil

log = logging.getLogger("tenthlegion.secretgate")

RULES = {
    "min_len": 6, "max_len": 64, "fp_min_len": 4,
    "context_s": 600, "context_msgs": 3,
    "short_number": 8,          # digits only and shorter than this: never a secret by context alone
    "near_chars": 60,           # in a mixed message, tokens this close after a keyword
    "only_tokens_max": 5,       # a message of at most this many ASCII tokens and nothing else is "token-only"
    "retry_s": 60,
    "not_secret": [             # whole-token patterns that are never a secret
        r"(?i)[a-z][a-z0-9+.-]*://.*", r"(?i)www\..*", r"(?:~|\.{1,2})?/.*", r"[\w-]+(?:/[\w.-]+)+",
        r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}", r"[0-9a-f]{7,40}",
        r"(?i)[\w-]+\.(?:py|js|ts|json|jsonl|md|txt|png|jpe?g|gif|pdf|html?|css|sh|swift|log|ya?ml|zip|mp4|mov)",
        r"[A-Z]{1,3}\d{3,6}", r"v?\d+(?:\.\d+)+", r"[\d:./-]+", r"[@#].*",
    ],
    "common_words": "password passwd passcode secret account username login thanks thank please hello sorry okay "
                    "tenthlegion claude github google huggingface hugging chrome safari iphone macbook outlook gmail "
                    "wechat discord telegram python script update change reset forgot remember",
}
KW = re.compile(r"(?:" + i18n.heard("patterns.vault.secret_kw") + r")|(?<![A-Za-z])(?i:password|passwd|passcode|"
                r"pwd|pw|pin)(?![A-Za-z])")
NOT_SECRET = [re.compile(p) for p in RULES["not_secret"]]
COMMON = set(RULES["common_words"].split())
RUN = re.compile(r"[!-~]+")
LEAD, TRAIL = "\"'([{<:=", ".,;:)]}>'\""
KW_VALUE = re.compile(r"(?i)^(?:password|passwd|pwd|pw|pin|pass)[:=](.+)$")


def mask(entry: str) -> str:
    return i18n.t("server.secretgate.mask").format(entry)


def protect():
    """Masks already in a text (this gate's and core.vault's, any language): never scanned again."""
    out = []
    for key, name in (("server.secretgate.mask", r"[a-z0-9._-]+"), ("server.vault.mask", r"[^\]\s]+")):
        for code in i18n.LANGS:
            out.append(re.escape(i18n.t(key, code)).replace(r"\{\}", name))
    return re.compile("|".join(out))
FP_LABEL = b"secretgate-fp"


def home():
    return jvhome.state("secretgate")


# ------------------------------------------------------------------ fingerprint key and store

_gkey, _gkey_lock, _gkey_loading = None, threading.Lock(), False


def _derive(master: bytes) -> bytes:
    return hmac.new(master, FP_LABEL, hashlib.sha256).digest()


def gate_key(wait=False):
    """The fingerprint key, or None while the veil key is still loading (never blocks the caller unless WAIT)."""
    global _gkey, _gkey_loading
    if _gkey is not None:
        return _gkey
    if wait or os.environ.get("TENTHLEGION_VEIL_KEY"):
        with _gkey_lock:
            if _gkey is None:
                _gkey = _derive(veil.key())
        return _gkey
    with _gkey_lock:
        if not _gkey_loading:
            _gkey_loading = True
            threading.Thread(target=_bg_key, daemon=True, name="secretgate-key").start()
    return None


def _bg_key():
    global _gkey_loading
    try:
        gate_key(wait=True)
    except Exception as e:
        log.warning("secretgate: fingerprint key not loaded: %s", type(e).__name__)
    finally:
        _gkey_loading = False


def fp(k: bytes, value: str) -> str:
    return hmac.digest(k, value.encode("utf-8"), "sha256")[:16].hex()


_stores = {}                    # fingerprints.json path -> (mtime, entries)


def _path(store=None):
    return (store or home()) / "fingerprints.json"


def _version(store=None):
    try:
        return _path(store).stat().st_mtime
    except OSError:
        return None


def entries(store=None) -> dict:
    """{entry: [{"n": length, "h": fingerprint}]}, cached until the file changes. STORE: another gate folder (a page's)."""
    p = _path(store)
    mt = _version(store)
    if mt is None:
        return {}
    got = _stores.get(p)
    if got is None or got[0] != mt:
        try:
            got = (mt, json.loads(p.read_text(encoding="utf-8")).get("entries", {}))
        except (OSError, ValueError):
            got = (mt, {})
        _stores[p] = got
    return got[1]


def add_fingerprint(entry: str, n: int, h: str, store=None):
    """Add one fingerprint under a file lock (the service and the CLI may both write)."""
    p = _path(store)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {"v": 1, "entries": {}}
        rows = data.setdefault("entries", {}).setdefault(entry, [])
        if not any(r["n"] == n and r["h"] == h for r in rows):
            rows.append({"n": n, "h": h, "at": time.strftime("%Y-%m-%d %H:%M")})
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(p)


# ------------------------------------------------------------------ matching known secrets

_pending = {}                  # entry -> secret, only until it is stored and fingerprinted (memory only)
_pending_lock = threading.Lock()


def known(store=None) -> bool:
    return bool(_pending) or bool(entries(store))


def ready(store=None) -> bool:
    """Whether hits sees every known secret now (the fingerprint key is loaded, or there are no fingerprints)."""
    return not entries(store) or gate_key() is not None


def _edge(run, i):
    """A window may start / end at I: a run edge, or where letters-and-digits meet anything else."""
    return i == 0 or i == len(run) or run[i - 1].isalnum() != run[i].isalnum()


def hits(text, store=None):
    """[(start, end, entry)] of every known secret in TEXT, longest first where they overlap."""
    if not text or not isinstance(text, str):
        return []
    out = []
    with _pending_lock:
        plain = list(_pending.items())
    for entry, secret in plain:
        i = text.find(secret)
        while i >= 0:
            out.append((i, i + len(secret), entry))
            i = text.find(secret, i + 1)
    table = entries(store)
    k = gate_key() if table else None
    if k:
        by_len = {}
        for entry, rows in table.items():
            for r in rows:
                by_len.setdefault(r["n"], {})[r["h"]] = entry
        for m in RUN.finditer(text):
            run, base = m.group(), m.start()
            edges = [i for i in range(len(run) + 1) if _edge(run, i)]
            ends = set(edges)
            for n, fps in by_len.items():
                for i in edges:
                    if i + n not in ends:
                        continue
                    e = fps.get(fp(k, run[i:i + n]))
                    if e:
                        out.append((base + i, base + i + n, e))
    out.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    keep, end = [], -1
    for h in out:
        if h[0] >= end:
            keep.append(h)
            end = h[1]
    return keep


def _replace(text, spans):
    out, last = [], 0
    for a, z, entry in sorted(spans):
        if a < last:
            continue
        out += [text[last:a], mask(entry)]
        last = z
    return "".join(out) + text[last:]


def outbound(text, where="reply"):
    """TEXT with every known secret replaced by the mask; logged by entry name only."""
    if not text or not isinstance(text, str) or not known():
        return text
    found = hits(text)
    if not found:
        return text
    log.warning("secretgate: %s held and rewritten: known secret of %s replaced", where,
                ",".join(sorted({e for _, _, e in found})))
    return _replace(text, found)


EVENT_KEYS = ("text", "thinking", "summary", "title", "detail", "output", "result", "input")


def event(ev):
    """A live progress event with its shown text fields passed through outbound."""
    if not isinstance(ev, dict) or not known():
        return ev
    changed = {k: v for k in EVENT_KEYS if isinstance(ev.get(k), str) for v in [outbound(ev[k], "progress")] if v != ev[k]}
    return {**ev, **changed} if changed else ev


# ------------------------------------------------------------------ new secrets in inbound text

_context = {}                   # conversation -> deque[(time, has_keyword, site)]; no text kept
_ctx_lock = threading.Lock()


def _classes(t):
    return sum((any(c.islower() for c in t), any(c.isupper() for c in t), any(c.isdigit() for c in t),
                any(not c.isalnum() for c in t)))


def _clean(tok, start):
    a, z = 0, len(tok)
    while a < z and tok[a] in LEAD:
        a += 1
    while z > a and tok[z - 1] in TRAIL:
        z -= 1
    m = KW_VALUE.match(tok[a:z])
    if m:
        a += m.start(1)
    return tok[a:z], start + a


def candidate(tok) -> bool:
    """A token that could be a password at all (length, not a URL / path / email / id / common word / short number)."""
    if not RULES["min_len"] <= len(tok) <= RULES["max_len"]:
        return False
    if tok.isdigit():
        return len(tok) >= RULES["short_number"]
    if tok.isalpha() and (tok.lower() in COMMON or KW.fullmatch(tok)):
        return False
    return not any(p.fullmatch(tok) for p in NOT_SECRET)


def _alpha_ok(tok):
    return not tok.isalpha() or (len(tok) >= 8 or tok[1:] != tok[1:].lower()) and tok.lower() not in COMMON


def find_new(text, ctx_kw=False):
    """[(start, end, secret)] the context rules see in TEXT; CTX_KW: a password was mentioned just before."""
    shielded = [(m.start(), m.end()) for m in protect().finditer(text)]
    kws = [m.end() for m in KW.finditer(text)]
    if not kws and not ctx_kw:
        return []
    toks = []
    for m in RUN.finditer(text):
        if any(a < m.end() and m.start() < z for a, z in shielded):
            continue
        tok, at = _clean(m.group(), m.start())
        if tok:
            toks.append((at, tok))
    rest = RUN.sub("", text).strip()
    only = not rest and 0 < len(toks) <= RULES["only_tokens_max"]
    accounts = {m.group(1).rstrip(vault.TRAIL) for m in vault.ACCOUNT_RE.finditer(text)}
    out = []
    for at, tok in toks:
        if not candidate(tok) or tok in accounts:
            continue
        near = any(0 <= at - k <= RULES["near_chars"] for k in kws)
        if only and (ctx_kw or kws):
            ok = _alpha_ok(tok)
        elif near:
            ok = _classes(tok) >= 2 or _alpha_ok(tok) and any(0 <= at - k <= 4 for k in kws)
        else:
            ok = ctx_kw and not kws and _classes(tok) >= 2 and any(not c.isalpha() for c in tok)
        if ok:
            out.append((at, at + len(tok), tok))
    return out


def _context_of(key, now):
    with _ctx_lock:
        rows = [r for r in _context.get(key, ()) if now - r[0] <= RULES["context_s"]]
    return any(r[1] for r in rows), next((r[2] for r in reversed(rows) if r[2]), "")


def _remember(key, now, has_kw, site):
    with _ctx_lock:
        _context.setdefault(key, deque(maxlen=RULES["context_msgs"])).append((now, has_kw, site))


_seq, _seq_lock = 0, threading.Lock()


def _name(site):
    global _seq
    with _seq_lock:
        _seq += 1
        return f"chat-{site + '-' if site and site != 'chat' else ''}{time.strftime('%y%m%d%H%M%S')}-{_seq}"


def inbound(text, key="", remember=True, now=None):
    """TEXT with every secret replaced by the mask; new ones queued for the vault. KEY: the conversation."""
    if not isinstance(text, str) or not text:
        return text
    now = now or time.time()
    ctx_kw, ctx_site = _context_of(key, now)
    has_kw = bool(KW.search(text))
    spans = list(hits(text))
    taken = lambda a, z: any(a < s[1] and s[0] < z for s in spans)
    new = [(a, z, v) for a, z, v in vault.find(text) if not taken(a, z)]
    new += [(a, z, v) for a, z, v in find_new(text, ctx_kw) if not taken(a, z) and not any(a < n[1] and n[0] < z for n in new)]
    site = ""
    if new:
        accounts = [m.group(1).rstrip(vault.TRAIL) for m in vault.ACCOUNT_RE.finditer(text)]
        rest = list(text)
        for a, z, _ in new + spans:         # the entry name never comes from a secret itself
            rest[a:z] = " " * (z - a)
        site = vault._site(KW.sub(" ", "".join(rest)), set(accounts))
        site = ctx_site if site == "chat" and ctx_site and not has_kw else site     # a value sent after its site was named
        names = {}
        for a, z, v in sorted(new):
            names.setdefault(v, None)
            if names[v] is None:
                names[v] = _queue(site, accounts[0] if accounts else "", v)
            spans.append((a, z, names[v]))
    elif has_kw:
        site = vault._site(KW.sub(" ", text), set())
        site = "" if site == "chat" else site
    if remember:
        _remember(key, now, has_kw, site)
    return _replace(text, spans) if spans else text


def inbound_msg(msg):
    """A channel message dict with its text and quoted text passed through inbound (in place, returned). The web
 page already did its own message at Room.prepare_chat, so a web message does not count twice as context."""
    key = str(msg.get("conv") or msg.get("chat_id") or "")
    for k in ("text", "quoted"):
        if isinstance(msg.get(k), str) and msg[k]:
            msg[k] = inbound(msg[k], key, remember=k == "text" and msg.get("channel") != "web")
    return msg


# ------------------------------------------------------------------ vault writer (off every caller's thread)

_jobs = queue.Queue()
_worker = None
_worker_lock = threading.Lock()
_idle = threading.Event()
_idle.set()


def _queue(site, account, secret):
    global _worker
    name = _name(site)
    with _pending_lock:
        _pending[name] = secret
    _idle.clear()
    _jobs.put((name, account))
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, daemon=True, name="secretgate-vault")
            _worker.start()
    return name


def _put(name, account, secret) -> bool:
    body = json.dumps({"username": account, "password": secret}, ensure_ascii=False)
    try:
        r = subprocess.run([vault.VAULT_CLI, "put", name, "--purpose", "tenthlegion: secret typed in a chat (secret gate)",
                            "--note", "from a Tenth Legion chat message"], input=body, capture_output=True, text=True, timeout=60)
    except Exception as e:
        log.error("secretgate: vault put %s failed: %s; kept in memory only", name, type(e).__name__)
        return False
    if r.returncode:
        log.error("secretgate: vault put %s failed (exit %s); kept in memory only", name, r.returncode)
        return False
    return True


def _work():
    retry = []
    while True:
        try:
            job = _jobs.get(timeout=RULES["retry_s"] if retry else None)
        except queue.Empty:
            job = retry.pop(0)
        name, account = job
        with _pending_lock:
            secret = _pending.get(name)
        if secret is None:
            continue
        if not _put(name, account, secret):
            retry.append(job)
        else:
            log.info("secretgate: secret from chat stored as %s", name)
            try:
                add_fingerprint(name, len(secret), fp(gate_key(wait=True), secret))
                with _pending_lock:
                    _pending.pop(name, None)
            except Exception as e:      # no fingerprint key: the value stays in memory so replies are still masked
                log.warning("secretgate: %s stored but not fingerprinted (%s); kept in memory", name, type(e).__name__)
        if _jobs.empty():
            _idle.set()             # failures wait in RETRY; every queued secret was tried once


def drain(timeout=10.0) -> bool:
    """Wait until every queued secret was tried once (tests, shutdown)."""
    return _idle.wait(timeout)


def pending():
    """Entry names still only in memory (never the values)."""
    with _pending_lock:
        return sorted(_pending)


# ------------------------------------------------------------------ records already written (the web service's own logs)

_seen_clean, _clean_ver = set(), None     # hashes of lines found clean at the current fingerprint version


def scrub_obj(obj, store=None):
    """(OBJ with every known secret in its strings masked, entries found); dicts and lists are changed in place."""
    found = set()

    def walk(x):
        if isinstance(x, str):
            sp = hits(x, store)
            if sp:
                found.update(e for _, _, e in sp)
                return _replace(x, sp)
            return x
        if isinstance(x, dict):
            for k in list(x):
                v = walk(x[k])
                if v is not x[k]:
                    x[k] = v
        elif isinstance(x, list):
            for i, v in enumerate(x):
                w = walk(v)
                if w is not v:
                    x[i] = w
        return x
    return walk(obj), found


def scrub_lines(text, store=None):
    """(TEXT of JSON lines with known secrets masked inside their strings, entries); untouched lines byte-identical.
 Lines found clean are remembered until the fingerprints change, so a later pass only reads what is new."""
    global _seen_clean, _clean_ver
    ver = (str(_path(store)), _version(store), tuple(pending()))
    if ver != _clean_ver:
        _seen_clean, _clean_ver = set(), ver
    out, found = [], set()
    for line in text.split("\n"):
        h = hashlib.blake2b(line.encode("utf-8"), digest_size=16).digest()
        if not line.strip() or h in _seen_clean:
            out.append(line)
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if obj is None:
            sp = hits(line, store)
            new, got = (_replace(line, sp) if sp else line), {e for _, _, e in sp}
        else:
            obj, got = scrub_obj(obj, store)
            new = json.dumps(obj, ensure_ascii=False) if got else line
        if got:
            found |= got
        else:
            _seen_clean.add(h)
        out.append(new)
    return "\n".join(out), found


def scrub_file(path, store=None, whole=False):
    """Mask known secrets in a JSON-lines file (WHOLE: one JSON document) in place; entries found. Never writes a file
 that has no hit; a file that grew meanwhile is read again."""
    if not known(store) or not ready(store):
        return set()
    for _ in range(3):
        try:
            st = os.stat(path)
            text = open(path, encoding="utf-8").read()
        except OSError:
            return set()
        if whole:
            try:
                obj, found = scrub_obj(json.loads(text), store)
            except ValueError:
                return set()
            new = json.dumps(obj, ensure_ascii=False, indent=1) if found else text
        else:
            new, found = scrub_lines(text, store)
        if not found:
            return set()
        tmp = f"{path}.secretgate.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new)
        os.chmod(tmp, st.st_mode & 0o777)
        if os.stat(path).st_size != st.st_size:
            os.unlink(tmp)
            continue
        os.replace(tmp, path)
        log.warning("secretgate: %s rewritten, known secret of %s masked", os.path.basename(path), ",".join(sorted(found)))
        return found
    return set()


def file_has(path, store=None):
    """Entries whose secret is still in the JSON-lines file at PATH (read only)."""
    if not known(store) or not ready(store):
        return set()
    try:
        return scrub_lines(open(path, encoding="utf-8").read(), store)[1]
    except OSError:
        return set()


def web_files(web_dir):
    """The web service's chat records: every conversation log, the all-conversations mirror, the naming log."""
    web_dir = Path(web_dir)
    return sorted((web_dir / "conv").glob("*.jsonl")) + [web_dir / "conv-titles.jsonl", web_dir / "chat.jsonl"]


def scrub_web(web_dir, store=None):
    """At service start, before any log is loaded: mask known secrets in every chat record file and the index."""
    if not entries(store):
        return set()
    try:
        gate_key(wait=True)
    except Exception as e:
        log.error("secretgate: fingerprint key not loaded, chat records not checked: %s", type(e).__name__)
        return set()
    found = set()
    for p in web_files(web_dir):
        found |= scrub_file(p, store)
    found |= scrub_file(Path(web_dir) / "conversations.json", store, whole=True)
    return found


# ------------------------------------------------------------------ CLI

FP_CHILD = ("import hashlib,hmac,json,os,sys;k=bytes.fromhex(sys.stdin.readline().strip());p=os.environ.pop('SECRETGATE_PW','');"
            "sys.stdout.write(json.dumps({'n':len(p),'h':hmac.new(k,p.encode('utf-8'),hashlib.sha256).hexdigest()[:32]}))")


def refresh(names):
    """Fingerprint each vault entry: its value only ever in `vault get --exec-env`'s child, which prints length + HMAC."""
    k = gate_key(wait=True)
    done = []
    for name in names:
        r = subprocess.run([vault.VAULT_CLI, "get", name, "--purpose", "tenthlegion: secret gate fingerprint (mask chat records and replies)",
                            "--exec-env", "SECRETGATE_PW", "--", sys.executable, "-c", FP_CHILD],
                           input=k.hex() + "\n", capture_output=True, text=True, timeout=90)
        try:
            row = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else None
        except (ValueError, IndexError):
            row = None
        if not row or row.get("n", 0) < RULES["fp_min_len"]:
            print(f"{name}: failed (exit {r.returncode})")
            continue
        add_fingerprint(name, int(row["n"]), str(row["h"]))
        done.append(name)
        print(f"{name}: ok")
    return done


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        table = entries()
        print(f"store={_path()} entries={len(table)}")
        for e in sorted(table):
            print(f"{e}  fingerprints={len(table[e])}")
        return 0
    if cmd == "check":
        gate_key(wait=True)
        names = sorted({e for _, _, e in hits(sys.stdin.read())})
        print("\n".join(names) if names else "none")
        return 1 if names else 0
    if cmd == "refresh":
        names = argv[1:] or sorted(entries())
        if not names:
            print("usage: secretgate.py refresh ENTRY...")
            return 2
        return 0 if len(refresh(names)) == len(names) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
