# SPDX-License-Identifier: MIT
"""The ledger's store: one JSON file per matter the user handed over, nothing that another module already records.

Design: dev/plan/2026-12-15-tenthlegion-overseer-design.md. Dispatch status, resume chains, freezes and held steps are never
copied here: view.py reads them live. Every write is a read-modify-write under one file lock, lands by an atomic
replace and is then copied to bak/; a file that is unreadable or gone is restored from there with its last words, the
damaged one kept in corrupt/ (12/17: a copy of the version before, and none of a matter just opened, lost his last one).
A requirement is `met` only with a proof {at, how, result, ref} whose reference code can find. That something exists
(a file, a commit, a page) makes it `claimed`, "produced, to be checked": `met` also needs `asked`, his own words on it,
and `shown`, what the opened result shows, so a README or a setup made another way than he said is never reported as
done (11:23). Only a probe, a chat answer or a command's read-back stands without them. A matter
closes only when every requirement is met, void or watch: the fix is live and what is left is only that the fault stays
away, looked at in the background and open again by itself when it comes back (watch, the user matters whose standard was "seven days in a row" never closed and held the places of the others). Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import fcntl
import functools
import json
import os
import pickle
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402 record clock

ROOT = TENTHLEGION.parent
VERSION = 1
STATES = ("open", "claimed", "met", "him", "void", "watch")
SETTLED = ("met", "void", "watch")
REF = re.compile(r"^(commit|msg|job|file|url|cmd):\S")
WORDS_MAX, LOG_MAX, TITLE_MAX, REQ_MAX = 400, 40, 48, 160
ARCHIVE_DAYS = 3
READ_MAX, SETTLE_NS = 2000, 50_000_000
LOCK_WAIT_S, LITTER_S = 30, 3600        # a writer gives up after this and says so; a half-written file older than this is cleared
MIGRATE = {}                    # {from_version: fn(item) -> item of the next version}
_mutex, _held = threading.RLock(), threading.local()


class LedgerError(ValueError):
    pass


def state_dir() -> Path:
    return jvhome.state()


def home() -> Path:
    return Path(os.environ.get("TENTHLEGION_OVERSEER_DIR") or state_dir() / "overseer")


def now_iso(ts=None) -> str:
    return datetime.fromtimestamp(ts or time.time(), localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def ts_of(iso) -> float:
    return _ts_of(str(iso)[:19], localtz.STORE)


@functools.lru_cache(maxsize=16384)
def _ts_of(iso, zone) -> float:
    try:
        return datetime.fromisoformat(iso).replace(tzinfo=zone).timestamp()
    except ValueError:
        return 0.0


def _take(fh):
    """The file lock, waited for at most LOCK_WAIT_S: a holder stopped in the middle of a write never hangs the service."""
    end = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            return fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() > end:
                raise LedgerError(f"the ledger has been locked by another process for {LOCK_WAIT_S} s") from None
            time.sleep(0.01)


@contextmanager
def locked():
    """One lock for every writer in every process; re-entrant within a thread."""
    with _mutex:
        if getattr(_held, "n", 0):
            _held.n += 1
            try:
                yield
            finally:
                _held.n -= 1
            return
        home().mkdir(parents=True, exist_ok=True)
        with open(home() / "lock", "a") as fh:
            _take(fh)
            _held.n = 1
            try:
                yield
            finally:
                _held.n = 0
                fcntl.flock(fh, fcntl.LOCK_UN)


def write_json(path: Path, data, backup=False, indent=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=indent))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:                                     # a full disk: the file stays as it was, nothing is left behind
        tmp.unlink(missing_ok=True)
        raise
    if backup:
        _copy(path)


def _copy(path: Path):
    """The second copy of PATH, in bak/."""
    bak = home() / "bak" / path.name
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, str(bak) + ".tmp")
    os.replace(str(bak) + ".tmp", bak)


def tidy(now=None):
    """Once a round: files a killed writer left half written are cleared, a matter whose copy is missing or older gets one."""
    with locked():
        for p in [*home().glob("*.tmp"), *home().glob("*/*.tmp")]:
            if (now or time.time()) - p.stat().st_mtime > LITTER_S:
                p.unlink()
        for p in (home() / "items").glob("M*.json"):
            bak = home() / "bak" / p.name
            if (not bak.exists() or bak.stat().st_mtime_ns < p.stat().st_mtime_ns) and _shape(_stored(p)):
                _copy(p)
        for p in (home() / "archive").glob("*/M*.json"):
            if not (home() / "items" / p.name).exists():
                (home() / "bak" / p.name).unlink(missing_ok=True)


def _stored(path: Path):
    """What PATH holds, None when it is gone or broken. One that cannot be opened for a moment (too many open files, no
 permission) raises: taken for a broken one, the next write would put nothing in its place."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


_READ: dict = {}                        # {path: (inode, mtime, size, what it held, pickled)}


def _fresh(path: Path):
    """_stored(PATH), parsed again only when the file changed: one round of the keeper reads all matters many times over.
 Every caller gets a copy of its own to change; a broken or missing file is never kept."""
    try:
        st = os.stat(path)
    except OSError:
        return _stored(path)
    sig, got = (st.st_ino, st.st_mtime_ns, st.st_size), _READ.get(str(path))
    if got and got[0] == sig:
        return pickle.loads(got[1])
    data = _stored(path)
    if data is None:
        _READ.pop(str(path), None)
        return None
    if time.time_ns() - st.st_mtime_ns > SETTLE_NS:     # one written this instant may be written again under the same stamp
        if len(_READ) >= READ_MAX:
            _READ.clear()
        _READ[str(path)] = sig, pickle.dumps(data, pickle.HIGHEST_PROTOCOL)
    return data


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _shape(it) -> bool:
    return isinstance(it, dict) and bool(it.get("id")) and isinstance(it.get("v"), int) \
        and all(isinstance(it.get(k), list) for k in ("said", "reqs", "jobs"))


def _upgrade(it):
    while it["v"] < VERSION and it["v"] in MIGRATE:
        it = MIGRATE[it["v"]](it)
    return it


def _restore(path: Path):
    """PATH is broken or gone: keep it in corrupt/, bring back its copy, note it in meta for one chat line."""
    with locked():
        path = _path(path.stem)                         # archived meanwhile: read there
        it = _stored(path)
        if _shape(it):                                  # another thread restored it meanwhile
            return _upgrade(it)
        keep = home() / "corrupt" / f"{path.stem}-{int(time.time())}.json"
        keep.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            os.replace(path, keep)
        old = _stored(home() / "bak" / path.name)
        ok = _shape(old)
        if ok:
            write_json(path, old)
        elif (home() / "bak" / path.name).exists():         # both are broken: out of the way, told once, built again (intake.recall)
            os.replace(home() / "bak" / path.name, keep.with_name(f"{keep.stem}-bak.json"))
        edit_meta(lambda m: m.setdefault("damaged", []).append({"id": path.stem, "at": now_iso(), "restored": ok}))
        return _upgrade(old) if ok else None


def _path(mid) -> Path:
    if not re.fullmatch(r"M\d{4,}", str(mid or "")):
        raise LedgerError(f"no such matter: {mid}")
    live = home() / "items" / f"{mid}.json"
    if live.exists():
        return live
    old = list((home() / "archive").glob(f"*/{mid}.json"))
    if old:
        return old[0]
    if (home() / "bak" / live.name).exists():
        return live                                     # the file vanished: load restores it
    raise LedgerError(f"no such matter: {mid}")


def load(mid) -> dict:
    p = _path(mid)
    it = _fresh(p)
    it = _upgrade(it) if _shape(it) else _restore(p)
    if it is None:
        raise LedgerError(f"{mid} is damaged and has no earlier version (kept in {home() / 'corrupt'})")
    return it


def live_ids() -> list:
    """Every matter not archived, also one of which only the copy is left: load brings it back."""
    ids = {p.stem for p in (home() / "items").glob("M*.json")}
    lone = {p.stem for p in (home() / "bak").glob("M*.json")} - ids
    if lone:                                            # an archived one loses its copy right after it was moved
        lone -= {p.stem for p in (home() / "archive").glob("*/M*.json")}
    return sorted((i for i in ids | lone if re.fullmatch(r"M\d+", i)), key=lambda s: int(s[1:]))


def items() -> list:
    """Every matter not archived yet, oldest first; a file beyond repair is skipped (it was reported)."""
    out = []
    for mid in live_ids():
        try:
            out.append(load(mid))
        except LedgerError:
            continue
    return out


def meta() -> dict:
    """The marks and the keeper's notes; broken or gone, from its copy, and without one the mark of what was read is set
 from the matters themselves: started at "now" instead, everything he had said meanwhile was never placed."""
    m = _fresh(home() / "meta.json")
    m = m if isinstance(m, dict) and m else _stored(home() / "bak" / "meta.json")
    if isinstance(m, dict) and m:
        return m
    said = [s["at"] for p in (home() / "items").glob("M*.json") for s in (_stored(p) or {}).get("said") or []]
    return {"seen": max(said), "jobs_seen": max(said)} if said else {}


_PEEK: dict = {}


def peek() -> dict:
    """meta to read only: parsed again when the file changed, since one round looks at it several times a matter."""
    try:
        st = (home() / "meta.json").stat()
    except OSError:
        return meta()
    sig = (str(home()), st.st_ino, st.st_mtime_ns, st.st_size)
    if _PEEK.get("sig") != sig:
        _PEEK.update(m=meta(), sig=sig)
    return _PEEK["m"]


def edit_meta(fn):
    with locked():
        path, m = home() / "meta.json", meta()
        before = json.dumps(m, sort_keys=True)
        out = fn(m)
        if json.dumps(m, sort_keys=True) != before or not path.exists():
            if path.exists() and _stored(path) is None:
                (home() / "corrupt").mkdir(parents=True, exist_ok=True)
                os.replace(path, home() / "corrupt" / f"meta-{int(time.time())}.json")
            write_json(path, m, backup=True, indent=None)      # every note of a round is written: one line takes a tenth of the time
        return out


# ---------------------------------------------------------------- rules every write passes

def message(msg_id, files=None):
    """The chat row MSG_ID from the conversation logs, or None."""
    web = state_dir() / "web"
    needle = f'"{msg_id}"'
    for f in files or [web / "chat.jsonl"] + sorted((web / "conv").glob("*.jsonl")):
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    if needle in line[:200]:
                        row = json.loads(line)
                        if row.get("id") == msg_id:
                            return row
        except (OSError, ValueError):
            continue
    return None


def ref_ok(ref, cwd=None) -> bool:
    """Whether REF points at something that exists: a commit on the repository's HEAD, a message, a job, a file."""
    if not REF.match(ref or ""):
        return False
    kind, what = ref.split(":", 1)
    if kind == "commit":
        h, _, repo = what.partition("@")
        if not re.fullmatch(r"[0-9a-f]{7,40}", h):
            return False
        where = os.path.expanduser(repo) or str(cwd or ROOT)
        return os.path.isdir(where) and subprocess.run(
            ["git", "-C", where, "merge-base", "--is-ancestor", h, "HEAD"], capture_output=True, timeout=30).returncode == 0
    if kind == "msg":
        return message(what) is not None
    if kind == "job":
        return (state_dir() / "dispatch" / f"{what}.json").exists()
    if kind == "file":
        return Path(os.path.expanduser(what)).exists()
    return what.startswith("https://") if kind == "url" else True


def check(it):
    """Refuse a record that would make the ledger lie."""
    if not str(it.get("title") or "").strip():
        raise LedgerError("a matter needs a title")
    if not it["reqs"]:
        raise LedgerError("a matter needs at least one requirement")
    for r in it["reqs"]:
        if r.get("state") not in STATES or not str(r.get("text") or "").strip():
            raise LedgerError(f"requirement {r.get('n')}: bad state or empty text")
        p = r.get("proof") or {}
        if r["state"] == "met" and not (all(p.get(k) for k in ("at", "how", "result")) and REF.match(p.get("ref") or "")):
            raise LedgerError(f"requirement {r.get('n')}: met needs a proof with at, how, result and ref")
        if r["state"] == "met" and not opened(p):
            raise LedgerError(f"requirement {r.get('n')}: that it exists is only `claimed`; met needs his words (asked) and "
                              "what the opened result shows (shown)")
        w = r.get("watch") or {}
        if r["state"] == "watch" and not (all(w.get(k) for k in ("fix", "until", "sign")) and p.get("result")):
            raise LedgerError(f"requirement {r.get('n')}: watch needs the live fix, what a relapse looks like, until when, and what was read")
    if it.get("closed") and any(r["state"] not in SETTLED for r in it["reqs"]):
        raise LedgerError(f"{it['id']}: cannot close, requirements still open")


def opened(p) -> bool:
    """Whether proof P rests on the result itself, not on its existence."""
    return (p.get("ref") or "").split(":")[0] in ("msg", "cmd") or p.get("by") == "probe" or bool(p.get("asked") and p.get("shown"))


def norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def trusted(it) -> str:
    """His words in matter IT that leave its choices to AI Legion, "" when he never said so or
 took it back later. Read here by everything that would put a question to him or show one as waiting for him."""
    for s in sorted(it.get("said") or [], key=lambda s: s["at"], reverse=True):
        rest = re.sub(i18n.pattern("patterns.overseer.trusts"), "\0", s["words"])
        if re.search(i18n.pattern("patterns.overseer.trusts_not"), rest):
            return ""
        if "\0" in rest:
            return s["words"]
    return ""


WAIT_MAX_D = 7               # the longest wait the main session may write by hand
MAIN_WAIT_S = 6 * 3600      # how long a step left to the main session keeps the planner off the matter


def main_step(text) -> dict:
    """`next` for our own code waiting to go live (selfdo.own_code): the main session's, naming the commit in TEXT."""
    sha = re.search(r"(?<![0-9a-zA-Z])(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{8,40}(?![0-9a-zA-Z])", str(text or ""))
    return {"who": "tenthlegion", "what": i18n.t("server.overseer.main_review", sha=sha[0][:8] + " " if sha else ""), "until": now_iso(time.time() + MAIN_WAIT_S), "main": True}


NOTYET = "notyet"


def until_iso(text) -> str:
    """--until as the record clock writes it: YYYY-MM-DD (that day's start) or YYYY-MM-DD HH:MM[:SS]; "" when empty."""
    text = str(text or "").strip().replace(" ", "T")
    if not text:
        return ""
    if not re.match(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$", text):
        raise LedgerError(f"--until {text!r}: want YYYY-MM-DD or 'YYYY-MM-DD HH:MM'")
    text = text if "T" in text else text + "T00:00"
    return text if text.count(":") == 2 else text + ":00"


def wait_until(text, what, now=None) -> str:
    """The end of a wait for something outside or for data only days bring; at most WAIT_MAX_D ahead, and it says for what."""
    until = until_iso(text)
    if until and (not str(what or "").strip() or not now_iso(now) < until <= now_iso((now or time.time()) + WAIT_MAX_D * 86400)):
        raise LedgerError(f"--until needs WHAT is waited for and a time within {WAIT_MAX_D} days")
    return until


def not_yet(what, until="", words=0, keys=()) -> dict:
    """`next` of a matter that has not started: his own future plan, never stuck.
 His words said after it (spoke_since; WORDS = how many it holds now, for older records), a row of his Timeline (title
 or KEYS) or UNTIL wakes it (keeper.wake)."""
    keys = [_clip(k, 20) for k in keys if str(k).strip()]
    return dict({"who": NOTYET, "what": _clip(what, 80), "words": int(words), "at": now_iso()},
                **({"until": until} if until else {}), **({"keys": keys} if keys else {}))


def spoke_since(it) -> bool:
    """His words on IT said after it was marked not started; a message he sent before the mark and filed into the matter
 only later (intake runs in the keeper's round) wakes nothing."""
    nx = it.get("next") or {}
    if nx.get("at"):
        return any(str(s.get("at") or "")[:19] > str(nx["at"])[:19] for s in it.get("said") or [])
    return len(it.get("said") or []) > int(nx.get("words") or 0)


def notyet(it, now=None) -> bool:
    """IT waits for him to schedule it: not stuck, not held, nobody is to continue or plan it until it wakes."""
    nx = it.get("next") or {}
    if it.get("closed") or nx.get("who") != NOTYET or spoke_since(it):
        return False
    return not nx.get("until") or str(nx["until"])[:19] > now_iso(now)


def _clip(text, n) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


MEASURE_MAX = 200


def req(n, text, state="open", proof=None, probe=None) -> dict:
    return {"n": n, "text": _clip(text, REQ_MAX), "state": state, "proof": proof or None, "probe": probe or None}


JOB_AT = re.compile(r"J(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)-")      # a job id carries its creation time
RUN = re.compile(i18n.heard("patterns.overseer.days_run"), re.I)


def measure(mid, n, text) -> dict:
    """Say when requirement N counts as done, in something finite that can be measured; its words stay his. A row of days
 is no end of the work: the fix goes live, is tried once, and the days are watch's."""
    if RUN.search(str(text or "")):
        raise LedgerError("a standard of days in a row never lets a matter close: say what one trial after the fix is live shows, "
                          "then `cli.py watch ID N --fix COMMIT --sign RELAPSE --read WHAT` keeps looking in the background")

    def go(it):
        r = next((r for r in it["reqs"] if r["n"] == n), None)
        if not r or not str(text or "").strip():
            raise LedgerError(f"{mid}: no requirement {n}, or an empty measure")
        r["measure"] = _clip(text, MEASURE_MAX)
    return update(mid, go, f"req {n} is done when: {_clip(text, 120)}")


def asks(r) -> str:
    """Requirement R as a model reads it: his words and, where they have no end of their own, when they count as done."""
    return r["text"] + (f" [done when: {r['measure']}]" if r.get("measure") else "")


WATCH_D, WATCH_MAX_D = 7, 30     # how long the fault has to stay away


def live(sha, cwd=None) -> bool:
    """Commit SHA is on HEAD of its repository and, for this one, in the version the service runs."""
    h, _, repo = str(sha or "").partition("@")
    if not ref_ok(f"commit:{sha}", cwd):
        return False
    here = os.path.expanduser(repo) or str(cwd or ROOT)
    head = str((read_json(state_dir() / "service.json") or {}).get("head") or "")
    if Path(here).resolve() != ROOT.resolve() or not head:
        return True
    return subprocess.run(["git", "-C", here, "merge-base", "--is-ancestor", h, head.split("-")[0]], capture_output=True, timeout=30).returncode == 0


def watch(mid, n, fix, sign, read, days=WATCH_D, script="", now=None) -> dict:
    """Requirement N is done but for time: FIX is live, READ is what the records show since, SIGN what a relapse looks like.
 It holds the matter open no more; his words on it again, or SCRIPT (tenthlegion/tools/checks) no longer passing, open it
 (recur)."""
    fix = str(fix or "").replace("commit:", "", 1)
    if not live(fix):
        raise LedgerError(f"{mid} req {n}: {fix or 'no commit'} is not live, so there is nothing to watch yet")
    if not str(sign or "").strip() or not str(read or "").strip():
        raise LedgerError("say what a relapse looks like (sign) and what the records show since the fix (read)")
    until = now_iso((now or time.time()) + min(max(float(days), 1), WATCH_MAX_D) * 86400)

    def go(it):
        r = next((r for r in it["reqs"] if r["n"] == int(n)), None)
        if r is None or r["state"] == "void":
            raise LedgerError(f"{mid} has no requirement {n} to watch")
        r["state"] = "watch"
        r["watch"] = dict({"fix": fix, "sign": _clip(sign, 160), "at": now_iso(now), "until": until}, **({"script": script} if script else {}))
        r["proof"] = {"at": now_iso(now), "how": i18n.t("server.overseer.watch_how"), "result": _clip(read, 160), "ref": f"commit:{fix}"}
    return update(mid, go, f"req {n} -> watched in the background until {until[5:16]}: {fix[:8]} is live; {read}")


def fresh_words(it) -> bool:
    """He spoke on IT after its last plan and after its last job began: what he said is not taken up yet."""
    if not it.get("said") or it.get("closed"):
        return False
    begun = [ts_of(f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}:{m[6]}") for j in it["jobs"] for m in [JOB_AT.match(j)] if m]
    return ts_of(it["said"][-1]["at"]) > max([ts_of(p["at"]) for p in it.get("plans") or []] + begun + [0])


def watched(it, now=None) -> list:
    """The requirements of IT still being watched."""
    return [r for r in it["reqs"] if r["state"] == "watch" and str((r.get("watch") or {}).get("until") or "") > now_iso(now)]


def recur(mid, ns, why, ref="") -> dict:
    """Requirements NS came back (his words, or a check that fails): open again, and the matter with them."""
    def go(it):
        for r in it["reqs"]:
            if r["n"] in ns and r["state"] in ("watch", "met", "claimed"):
                r.update(state="open", proof={"at": now_iso(), "how": i18n.t("server.overseer.recur_how"), "result": _clip(why, 160), "ref": ref}, again=int(r.get("again") or 0) + 1)
                r.pop("watch", None)
                it["closed"] = None
    return update(_revive(mid), go, f"came back, req {', '.join(map(str, ns))} open again: {why}")


def fold(mid, n, into, why) -> dict:
    """Requirement N asks the same as INTO: one of them is worked on, N's words stay readable under it."""
    def go(it):
        by = {r["n"]: r for r in it["reqs"]}
        a, b = by.get(int(n)), by.get(int(into))
        if not a or not b or a is b or b["state"] == "void" or not str(why or "").strip():
            raise LedgerError(f"{mid}: cannot fold {n} into {into}; both must stand, and say why they ask the same")
        if a["state"] == "void":
            raise LedgerError(f"{mid}: requirement {n} is void already")
        if b["state"] in SETTLED and a["state"] not in SETTLED:
            raise LedgerError(f"{mid}: {into} is settled and {n} is not: fold the other way")
        b["same"] = (b.get("same") or []) + [{"n": a["n"], "text": a["text"]}]
        a.update(state="void", into=b["n"], proof={"at": now_iso(), "how": i18n.t("server.overseer.folded", n=b["n"]), "result": _clip(why, 160), "ref": ""})
    return update(mid, go, f"req {n} asks the same as {into}: {why}")


def inner(mid, on, why) -> dict:
    """Mark a matter as AI Legion improving itself (counted apart, one or two at a time), or take the mark off."""
    if not str(why or "").strip():
        raise LedgerError("say why it is, or is not, AI Legion's own improvement")
    return update(mid, lambda it: it.update(inner=bool(on)), f"{'own improvement' if on else 'his matter'}: {why}")


def said_row(msg, at, words) -> dict:
    return {"msg": msg or "", "at": at or now_iso(), "words": _clip(words, WORDS_MAX)}


def note(it, what):
    it["log"] = ((it.get("log") or []) + [{"at": now_iso(), "what": _clip(what, 160)}])[-LOG_MAX:]


def _next_id() -> str:
    """Never reuse a number, also when meta.json was lost: the highest one seen anywhere, plus one."""
    nums = [int(meta().get("last") or 0)]
    for d in ("items", "bak", "corrupt"):
        nums += [int(m.group(1)) for p in (home() / d).glob("M*.json") for m in [re.match(r"M(\d+)", p.stem)] if m]
    nums += [int(m.group(1)) for p in (home() / "archive").glob("*/M*.json") for m in [re.match(r"M(\d+)", p.stem)] if m]
    n = max(nums) + 1
    edit_meta(lambda m: m.update(last=n))
    return f"M{n:04d}"


def new(title, said, reqs, jobs=(), created=None, nxt=None, due=None, closed=None, why="", inner=False, ask=False) -> dict:
    """Open a matter. REQS: texts or {text, state, proof, probe}; SAID: said_rows; JOBS: first job id of each chain."""
    with locked():
        rows = [r if isinstance(r, dict) else {"text": r} for r in reqs]
        it = {"v": VERSION, "id": "M0000", "title": _clip(title, TITLE_MAX),
              "created": created or (said[0]["at"] if said else now_iso()), "updated": now_iso(), "said": list(said),
              "reqs": [req(i, r.get("text"), r.get("state") or "open", r.get("proof"), r.get("probe"))
                       for i, r in enumerate(rows, 1)],
              "jobs": list(dict.fromkeys(jobs)), "due": due, "next": nxt or None, "closed": closed, "log": [], **({"inner": True} if inner else {}), **({"ask": True} if ask else {})}
        check(it)
        it["id"] = _next_id()
        note(it, why or "opened")
        write_json(home() / "items" / f"{it['id']}.json", it, backup=True)
        return it


def update(mid, fn, what="", wake=False) -> dict:
    """Read-modify-write one matter under the lock; FN edits it in place. A record written by newer code is refused.
 A matter that has not started (notyet) keeps its `next`: only WAKE (keeper.wake: his words, his row, its date; or
 AI Legion's own `cli.py next`) moves it, never a settle, a plan or an own step (M0180)."""
    with locked():
        it = load(mid)
        if it["v"] > VERSION:
            raise LedgerError(f"{mid} was written by a newer version ({it['v']}); read only here")
        before = json.dumps(it, sort_keys=True)
        nxt = dict(it.get("next") or {})
        held = None if wake else (it.get("next") if notyet(it) else None)
        fn(it)
        if held and not it.get("closed") and it.get("next") != held:
            it["next"] = held
        now = it.get("next") or {}
        if now and not now.get("at") and now != nxt:            # since when it says so (outdated.py); said again is no news
            again = nxt.get("at") and all(now.get(k) == nxt.get(k) for k in ("who", "what"))
            it["next"] = dict(now, at=nxt["at"] if again else now_iso())
        if json.dumps(it, sort_keys=True) == before:
            return it
        if what:
            note(it, what)
        it["updated"] = now_iso()
        check(it)
        write_json(_path(mid), it, backup=True)
        return it


def set_req(mid, n, state, how="", result="", ref="", cwd=None, asked="", shown="", by="") -> dict:
    """Set requirement N. `met` with a reference that does not exist, or with ASKED not in his words, is refused."""
    if state == "met" and not ref_ok(ref, cwd):
        raise LedgerError(f"proof not found: {ref or '(none)'}")

    def go(it):
        r = next((r for r in it["reqs"] if r["n"] == int(n)), None)
        if r is None:
            raise LedgerError(f"{mid} has no requirement {n}")
        his = norm(" ".join(s["words"] for s in it["said"]))        # several quotes are joined by " / " (keeper.review)
        if state == "met" and asked and norm(asked) not in his and not all(norm(q) and norm(q) in his for q in asked.split(" / ")):
            raise LedgerError(f"not his words: {asked}")
        r["state"] = state
        if how or result or ref:
            r["proof"] = {"at": now_iso(), "how": _clip(how, 120), "result": _clip(result, 160), "ref": ref}
            r["proof"].update({k: _clip(v, 160) for k, v in (("asked", asked), ("shown", shown), ("by", by)) if v})
        elif state == "open":
            r["proof"] = None
        r.pop("watch", None)
    return update(mid, go, f"req {n} -> {state}" + (f": {result}" if result else ""))


def add_said(mid, rows, reqs=(), void=(), again=()) -> dict:
    """Put a later supplement or correction into the matter it belongs to. AGAIN: requirements his words raise once more;
 no new line is written for them (M0102 held nine of one meaning), one that was settled is open again."""
    def go(it):
        have = {s["msg"] for s in it["said"] if s["msg"]}
        fresh = [s for s in rows if not s["msg"] or s["msg"] not in have]
        previous = {norm(s["words"]) for s in it["said"]}
        it["said"] += fresh
        closed = (it.get("closed") or {}).get("at")
        if rows and (not fresh or closed and all(
                (s["msg"] and 0 < ts_of(s["at"]) <= ts_of(closed)) or norm(s["words"]) in previous for s in fresh)):
            note(it, "historical or repeated words retained with the original acceptance")
            return
        for r in it["reqs"]:
            if r["n"] in void:
                r["state"] = "void"
            elif r["n"] in again and r["state"] != "void":
                r["again"] = int(r.get("again") or 0) + 1
                if r["state"] in ("met", "watch", "claimed"):
                    r.update(state="open", proof={"at": now_iso(), "how": i18n.t("server.overseer.recur_how"), "result": _clip(rows[0]["words"] if rows else "", 160),
                                                  "ref": f"msg:{rows[0]['msg']}" if rows and rows[0]["msg"] else ""})
                    r.pop("watch", None)
        texts = {norm(r["text"]) for r in it["reqs"]}
        for x in reqs:
            x = x if isinstance(x, dict) else {"text": x}
            key = norm(_clip(x.get("text"), REQ_MAX))
            if key and key not in texts:
                texts.add(key)
                it["reqs"].append(req(max([r["n"] for r in it["reqs"]] or [0]) + 1, x.get("text"),
                                      probe=x.get("probe")))
        if any(r["state"] not in SETTLED for r in it["reqs"]):
            it["closed"] = None
    return update(_revive(mid), go, f"he added {len(rows)} message(s), {len(reqs)} requirement(s)")


def barred(it) -> set:
    """Every job taken off matter IT by unlink, with the jobs that continued it."""
    return {i for root, x in (it.get("unlinked") or {}).items() for i in [root, *(x.get("ids") or [])]}


def add_job(mid, job_id, by_hand=False) -> dict:
    """Put a chain on the matter. One that was taken off comes back only BY_HAND."""
    def go(it):
        if job_id in barred(it):
            if not by_hand:
                raise LedgerError(f"{job_id} was taken off {mid}")
            it["unlinked"] = {k: v for k, v in it["unlinked"].items() if job_id not in [k, *(v.get("ids") or [])]}
        if job_id not in it["jobs"]:
            it["jobs"].append(job_id)
    return update(_revive(mid), go, f"job {job_id}")


def unlink(mid, job_id, why, chain=()) -> tuple:
    """Take the chain that began with JOB_ID off matter MID (CHAIN = the jobs that continued it): (record, requirements
 whose proof was only that chain). Those are open again, a void one keeps its state, since his words decided it; the
 other jobs' reports are then compared anew, and a closed matter is open again only when it lost such a proof."""
    if not str(why or "").strip():
        raise LedgerError("say why the job does not belong to the matter")
    with locked():
        was = load(mid)
        if job_id not in was["jobs"]:
            raise LedgerError(f"{job_id} was taken off {mid} already" if job_id in barred(was) else f"{job_id} is not on {mid}")
        ids = list(dict.fromkeys([job_id, *chain]))
        lost = [r["n"] for r in was["reqs"] if (r.get("proof") or {}).get("ref") in {f"job:{i}" for i in ids}]
        back = [r["n"] for r in was["reqs"] if r["n"] in lost and r["state"] != "void"]

        def go(it):
            it["jobs"].remove(job_id)
            it["unlinked"] = dict(it.get("unlinked") or {}, **{job_id: {"at": now_iso(), "why": _clip(why, 160), "ids": ids[1:]}})
            for r in it["reqs"]:
                if r["n"] in lost:
                    r.update(proof=None, state="open" if r["n"] in back else r["state"])
            for p in it.get("plans") or []:
                if p.get("job") in ids:
                    del p["job"]
            if back:
                it["closed"] = None
        it = update(_revive(mid) if back else mid, go, f"job {job_id} taken off: {why}")

        def forget(m):
            a = (m.get("acts") or {}).get(mid) or {}
            for k, v in a.items():
                if k in ("judged", "compared") and back:
                    a[k] = []
                elif k in ("judged", "compared", "unjudged", "nudged"):
                    a[k] = [i for i in v if i not in ids]
                elif k in ("wait", "ext", "thaw", "told"):
                    a[k] = {i: x for i, x in v.items() if i.split(":")[-1] not in ids}
        edit_meta(forget)
        return it, lost


def close(mid, why) -> dict:
    def go(it):
        it["closed"], it["next"] = {"at": now_iso(), "why": _clip(why, 200)}, None
    return update(mid, go, f"closed: {why}")


def reopen(mid, why) -> dict:
    return update(_revive(mid), lambda it: it.update(closed=None), f"reopened: {why}")


def merge(mid, into) -> dict:
    """Two records of one matter become one: MID's words, requirements and jobs go to INTO, MID is closed as void."""
    with locked():
        src = load(mid)
        off = barred(add_said(into, src["said"], src["reqs"]))
        for j in src["jobs"]:
            if j not in off:
                add_job(into, j)
        if src.get("unlinked"):                         # his words went along, and with them the reason it would come back
            update(into, lambda it: it.update(unlinked={**{k: v for k, v in src["unlinked"].items() if k not in it["jobs"]}, **(it.get("unlinked") or {})}))

        def go(it):
            it["jobs"] = []
            for r in it["reqs"]:
                r["state"] = "void"
            it["closed"] = {"at": now_iso(), "why": f"merged into {into}"}
        update(mid, go, f"merged into {into}")
        return load(into)


# ---------------------------------------------------------------- archive and lookup

def _revive(mid) -> str:
    """An archived matter he comes back to returns to items/ (its archive line stays; the id now resolves to items)."""
    with locked():
        p = _path(mid)
        if p.parent.name != "items":
            (home() / "items").mkdir(parents=True, exist_ok=True)
            os.replace(p, home() / "items" / p.name)
    return mid


def archive(now=None, days=ARCHIVE_DAYS, keep=()) -> list:
    """Move matters closed for DAYS into archive/<month>/, one summary line each in archive/index.jsonl; not those in KEEP."""
    out, now = [], now or time.time()
    with locked():
        for it in items():
            if not it.get("closed") or it["id"] in keep or watched(it, now) or now - ts_of(it["closed"]["at"]) < days * 86400:
                continue
            dst = home() / "archive" / it["closed"]["at"][:7] / f"{it['id']}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            line = {"id": it["id"], "title": it["title"], "created": it["created"], "closed": it["closed"],
                    "reqs": len(it["reqs"]), "jobs": it["jobs"]}
            with open(home() / "archive" / "index.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            os.replace(home() / "items" / f"{it['id']}.json", dst)
            (home() / "bak" / f"{it['id']}.json").unlink(missing_ok=True)
            out.append(it["id"])
    return out


def find(words, limit=10) -> list:
    """Matters whose title, words or requirements hold every one of WORDS, newest first: live ones in full text,
 archived ones by their index line, then (only when that found nothing) inside the archived details."""
    ws = [w.lower() for w in words if w.strip()]
    hit = lambda text: all(w in text.lower() for w in ws)           # noqa: E731
    out = [{"id": it["id"], "title": it["title"], "created": it["created"], "closed": it.get("closed"), "where": "live"}
           for it in items() if hit(json.dumps([it["id"], it["title"], it["said"], it["reqs"], it["jobs"]], ensure_ascii=False))]
    arch = {}
    for line in _lines(home() / "archive" / "index.jsonl"):
        arch[line.get("id")] = line
    live = set(live_ids())
    old = [dict(r, where="archive") for i, r in arch.items() if i not in live
           and hit(json.dumps([i, r.get("title"), r.get("jobs")], ensure_ascii=False))]
    if not out and not old:
        for p in sorted((home() / "archive").glob("*/M*.json"), reverse=True):
            it = read_json(p)
            if _shape(it) and hit(json.dumps([it["said"], it["reqs"]], ensure_ascii=False)):
                old.append({"id": it["id"], "title": it["title"], "created": it["created"], "closed": it.get("closed"),
                            "where": "archive"})
            if len(old) >= limit:
                break
    return sorted(out + old, key=lambda r: str(r.get("created")), reverse=True)[:limit]


def _lines(path) -> list:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out
