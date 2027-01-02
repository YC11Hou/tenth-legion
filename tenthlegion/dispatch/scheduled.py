# SPDX-License-Identifier: MIT
"""Scheduled dispatch: `dispatch.py run... --at "YYYY-MM-DD HH:MM"` (the user's local
time, tenthlegion/core/localtz.py; stored on the record clock) keeps the whole job on disk and the AI Legion
service starts it at that time.

A session-only cron dies with the session. So the schedule lives in the service, not in any Claude session:

1. Register (`add`, called by `dispatch.py run --at`): every check `run` makes (brief outward gate, credguard,
 images, project exists) runs now, at registration, and the finished prompt plus every submit argument (resume /
 continue, origin, --new, --mcp, urgent) is written to STATE/scheduled.json. A time already past is refused.
2. Fire (`tick`, every STANDING_EVERY_S on the service's standing-keeper thread, core/ops.py): a pending entry whose
 time has come is claimed (status firing, saved), submitted, then recorded fired with its job id; the job carries
 `scheduled=<id>`. The service reads the file on start, so after a service or whole-machine restart an entry whose
 time passed while it was down is dispatched at the first tick, once, with a line saying how late.
3. Only once: the whole tick holds a file lock (a second service process, a hand-run tick or a `cancel` never
 races it). An entry left `firing` by a crash between claim and record is matched to the job it made (`scheduled`
 mark, or same prompt created after the claim) before it is ever submitted again.
4. A submit that raises is retried every RETRY_SEC up to TRIES times, then marked failed and said in chat.
5. `dispatch.py scheduled list [--all]` / `cancel ID` / `returned`; the web Agent panel lists pending ones (kind 'scheduled').
6. Wall clock (dispatches made while away, timed "after I return", were kept as
 and, once he was home and the zone switched back, sat at 5 a.m. the next day): an entry keeps the wall time it
 was given (`wall`, in zone `wall_tz`). When his zone changes, every pending entry is moved to the same wall time in the
 new zone at the next tick (`rebase`), so stays never 05:00. An `--at` with an explicit offset is
 an absolute moment (`fixed`) and never moved; an entry from before this rule adopts its current time on his clock.
7. Back from a trip: an entry about his return (`on_return`, set by later.py) registered while he was away (zone not
 HOME, or a travel window of skills/timeline/tl_travel.py over that day) fires at the first tick after he is back (zone
 switched home and no window over today; or `dispatch.py scheduled returned` when he says so and nothing changed).
8. Refused unless grounded (
: three self-made recheck timers were still standing). `add`, the only writer of a new entry, takes a
 `ground` and checks it against records an agent does not write (`ground_of`), so no wording gets through by itself:
 a. his own words (`--when-said`): verbatim in a message of his (the chat logs and the ledger beside STATE), about this
 matter, setting a time that --at agrees with (a push or a deadline sets none: it wants the work done before);
 b. an outside date or result (`--outside WHO --outside-date DAY --basis FILE`): WHO is no part of AI Legion and no AI vendor,
 the task names it, and FILE exists and has WHO and DAY next to each other. That FILE is genuine is not provable here.
 Refused with any ground: a wait for an AI (`backend_wait`). Refused unless he set the time himself: AI Legion's own recheck,
 device acceptance or look after a night run (`self_check`): done now, or folded into the job it checks.
 The caller gets the reason and what to do now. Entries already on file are not judged again and fire as registered.

State: STATE/scheduled.json {"<id>": {...}}. Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.localtz
from core import localtz  # noqa: E402 the user's local zone: --at is read and shown in it; stored on TZ
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)
from core import steady  # noqa: E402 the lock is taken every 5 s

TZ = localtz.STORE
HOME = localtz.DEFAULT   # his home zone: back in it (with no travel window over today) = back from a trip
TRAVEL = Path(__file__).resolve().parents[2] / "skills" / "timeline"   # tl_travel.py: the travel windows
FILE = "scheduled.json"
RETRY_SEC = 60
TRIES = 3
LATE_SEC = 120          # fired this much after its time: the chat line says it was a catch-up
SHOWN = ("pending", "firing", "failed")
NEAR_DAYS = 14          # rule 8 b: --at within this many days of the outside date
ROOT = Path(__file__).resolve().parents[2]


class Refused(ValueError):
    """Rule 8: nothing is registered; the text says why and what to do now."""


class BackendWait(Refused):
    """The entry only waits for an AI backend; do it now instead."""


class Ungrounded(Refused):
    """The entry has neither his words nor an outside date behind it, or is AI Legion's own recheck; `why`: the reason alone."""

    def __init__(self, text, why=""):
        super().__init__(text)
        self.why = why or text


def _words(name) -> str:
    return i18n.heard("patterns.scheduled." + name)


def backend_wait(text) -> str:
    """Rule 8: the sentence of TEXT that waits for an AI backend's quota, rate limit or free slot, "" when none does."""
    ai, quota, back, wait, then, idle, have, only = (f"(?:{_words(k)})" for k in (
        "backend", "quota", "back", "wait", "then", "idle", "have", "only"))
    gap = r"[^\uff0c,]{0,30}?(?:[\uff0c,][\d\s:/~.A-Za-z\u7ea6\u5e74\u6708\u65e5\u53f7-]{0,25}?)?"      # past a comma only a date may follow
    shapes = [f"{wait}.{{0,40}}?{quota}{gap}{back}", f"{quota}{gap}{back}.{{0,6}}?{then}",
              f"{quota}{gap}{only}.{{0,3}}?{back}", f"{wait}.{{0,20}}?{have}.{{0,4}}?{quota}", f"{have}{quota}.{{0,3}}?{then}"]
    slots = [f"{wait}.{{0,12}}?{ai}.{{0,12}}?(?:{idle}|{back})", f"{ai}.{{0,12}}?{idle}.{{0,4}}?{then}",
             f"{ai}\\s*{back}.{{0,4}}?{then}"]
    for line in str(text or "").splitlines():
        if re.match(rf"\s*(?:{_words('story')})", line, re.I):
            continue
        for part in re.split(r"[\u3002\uff1b\uff01\uff1f;!?]", line):
            named = re.search(ai, part, re.I)
            if not named and (re.search(_words("foreign"), line, re.I) or not re.search(_words("bare"), part, re.I)):
                continue        # another platform's limit is an outside wait
            if any(re.search(s, part, re.I) for s in (shapes + slots if named else shapes)) or named and _ai_state(part, ai):
                return part.strip()[:120]
    return ""


def _ai_state(part, ai) -> bool:
    """Whether PART waits for a state of an AI in whatever words ("Codex X-ed, then go on"), not for work it does or news of it."""
    for m in re.finditer(ai, part, re.I):
        before, after = part[max(0, m.start() - 14):m.start()], part[m.end():m.end() + 24]
        if re.search(rf"(?:{_words('ai_used')})[\s\u300c\"']*$", before, re.I):
            continue
        waits = re.search(rf"(?:{_words('ai_wait')})[^\uff0c,]{{0,8}}$", before, re.I)
        then = re.match(rf"[^\uff0c,]{{1,14}}?[\uff0c,]?\s*(?:{_words('ai_then')})", after, re.I)
        if (waits or then) and not re.search(_words("ai_work"), then.group(0) if then else re.split("[\uff0c,]", after)[0], re.I):
            return True
    return False


def self_check(text, outside=False) -> str:
    """Rule 8: the words of TEXT that make it AI Legion's own recheck, "" when none do. A plain "review" in a line that names an
 outside body or its notice is that body's; a night run, a device acceptance or a background run of ours never is. OUTSIDE: an outside
 body was given, so only the title and the first line count, not a test or log named further down."""
    lines = [ln for ln in str(text or "").splitlines() if ln.strip() and not re.match(rf"\s*(?:{_words('story')})", ln, re.I)]
    for i, ln in enumerate(lines):
        m = re.search(_words("own"), ln, re.I) if i < 2 or not outside else None
        if not m and i < 3 and not outside and not re.search(f"{_words('org')}|{_words('event')}", ln, re.I):
            m = re.search(_words("check"), ln, re.I)
        if m:
            return m.group(0).strip()[:60]
    return ""


def _squash(text) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _his_messages(state):
    """(record-clock time, text) of every message of his kept beside STATE: the web chat logs and the ledger's quotes. Found
 from STATE alone, so no environment variable can point it at another file."""
    base = Path(state).resolve().parent
    for p in [base / "web" / "chat.jsonl", *sorted((base / "web" / "conv").glob("*.jsonl"))]:
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if '"user"' not in line:
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("role") == "user" and parse(str(m.get("ts") or "")[:19]):
                yield parse(m["ts"][:19]), str(m.get("text") or "")
    for p in sorted((base / "overseer").glob("*/M*.json")):
        try:
            said = json.loads(p.read_text(encoding="utf-8")).get("said") or []
        except (OSError, ValueError, AttributeError):
            continue
        for q in said:
            if q.get("msg") and parse(str(q.get("at") or "")[:19]):
                yield parse(q["at"][:19]), str(q.get("words") or "")


DIGITS = {c: str(i) for i, c in enumerate("\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d")}
DIGITS["\u4e24"] = "2"


def _numerals(text) -> str:
    """Spoken Chinese numbers up to 99 as digits; "a bit" (which reads "one o'clock") is dropped first."""
    text, one = re.sub(_words("a_bit"), "", text), "".join(DIGITS)
    text = re.sub(f"([{one}]?)\u5341([{one}]?)", lambda m: str(int(DIGITS.get(m.group(1), "1")) * 10 + int(DIGITS.get(m.group(2), "0"))), text)
    return re.sub(f"[{one}]", lambda m: DIGITS[m.group(0)], text)


def _each(name, text):
    """Matches of a word table with named groups, one language pack after another (joined, the group names would clash)."""
    for code in list(i18n.LANGS) if i18n.lang() == i18n.DEFAULT else [i18n.lang()]:
        yield from re.finditer(i18n.pattern("patterns.scheduled." + name, code), text, re.I)


def said_times(said, at) -> list:
    """The spans [(first, last)] of his wall time that his words SAID, spoken at wall time AT, name; [] when they name none. A bare
 "today" or "this week" names none: nearly any message has one."""
    import later
    text, day = _numerals(said), at.date()
    night = 1 if at.hour < 5 else 0         # after midnight "tomorrow" is often the day that just began
    spans = [(d - timedelta(days=7 if bound else 0), d) for d, bound in later.dates(text, day)]
    for key, first, last in (("tonight", 0, 1), ("tomorrow", 1 - night, 1), ("day_after", 2 - night, 2)):
        if re.search(_words(key), text, re.I):
            spans.append((day + timedelta(days=first), day + timedelta(days=last)))
    monday = day - timedelta(days=day.weekday())
    for m in _each("weekday", text):
        n = int(m.group("day")) - 1 if m.group("day").isdigit() else 6
        d = monday + timedelta(days=n + (7 if m.groupdict().get("next") else 0))
        spans.append((d + timedelta(days=7 if d < day else 0),) * 2)
    if re.search(_words("next_week"), text, re.I):
        spans.append((monday + timedelta(days=7), monday + timedelta(days=13)))
    for m in _each("month_end", text):
        mo = int(m.groupdict().get("month") or day.month)
        if 1 <= mo <= 12:
            y = day.year + (mo < day.month)
            last = (datetime(y + mo // 12, mo % 12 + 1, 1) - timedelta(days=1)).date()
            spans.append((last.replace(day=21), last + timedelta(days=3)))
    clocks = {h for m in _each("clock", text) for c in [int(m.group("hour")) % 24] for h in (c, c + 12 if c < 12 else c)}
    if clocks and not spans:
        spans.append((day, day + timedelta(days=1)))
    out = []
    for a, b in spans:
        for i in range((b - a).days + 1):
            d = datetime.combine(a + timedelta(days=i), datetime.min.time())
            out += [(d + timedelta(hours=h - 2), d + timedelta(hours=h + 2)) for h in sorted(clocks)] or [(d, d + timedelta(hours=23, minutes=59))]
    for key, unit in (("in_minutes", 1), ("in_hours", 60), ("in_days", 1440)):
        for m in _each(key, text):
            n = int(m.group("n")) * unit
            slack = timedelta(minutes=max(15, n // 5))
            out.append((at + timedelta(minutes=n) - slack, at + timedelta(minutes=n) + slack))
    return out


def _topics(text) -> set:
    """Two-character runs and Latin words that carry a subject: none with a function word, a time word or a number."""
    text = re.sub(_words("time_word"), " ", str(text or ""), flags=re.I)
    runs = re.findall("[\u4e00-\u9fff]+", re.sub(_words("filler"), " ", text))
    return {r[i:i + 2] for r in runs for i in range(len(r) - 1)} | {w.lower() for w in re.findall(r"[A-Za-z]{3,}", text)}


def _no(key, **k):
    why = i18n.t("server.scheduled.why_" + key, **k)
    raise Ungrounded(i18n.t("server.scheduled.ungrounded", why=why), why)


def _his_ground(state, text, wall, said, t) -> dict:
    """Rule 8 a, or Ungrounded naming what does not hold. TEXT: title and prompt; WALL: --at on his clock."""
    said = str(said).strip().strip("\u300c\u300d\u201c\u201d\"'")
    key = _squash(said)
    if len(key) < 6:
        _no("short", said=said)
    if re.search(_words("no_timer"), said, re.I):
        _no("forbids", said=said)
    if re.search(_words("deadline"), said, re.I):
        _no("deadline", said=said[:80])
    hits = sorted({(at, m) for at, m in _his_messages(state) if at <= t and key in _squash(m)}, reverse=True)
    if not hits:
        _no("absent", said=said[:80])
    if not _topics(hits[0][1]) & _topics(_squash(text).replace(key, "\uff0c")):
        _no("other_matter", said=said[:80])
    named = False
    for at, _ in hits:
        spans = said_times(said, localtz.from_store(iso(at)).replace(tzinfo=None))
        named = named or bool(spans)
        if any(a <= wall <= b for a, b in spans):
            return {"kind": "his", "said": said, "said_at": iso(at)}
    _no("other_time" if named else "no_time", said=said[:80], at=f"{wall:%Y-%m-%d %H:%M}")


def _beside(text, who, day, t) -> bool:
    """Whether TEXT has WHO with DAY within 200 characters of it, in any usual way of writing a date."""
    import later
    en = {f"{day.day} {day:%b}", f"{day:%b} {day.day}", f"{day.day} {day:%B}", f"{day:%B} {day.day}"}
    for m in re.finditer(re.escape(who), text, re.I):
        near = text[max(0, m.start() - 200):m.end() + 200]
        if any(d == day for d, _ in later.dates(near, t.date())) \
                or any(re.search(rf"(?<!\d){re.escape(e)}(?!\d).{{0,8}}{day.year}", near, re.I) for e in en):
            return True
    return False


def _read(path) -> str:
    """The text of a basis file; a PDF by its text layer. Empty when it cannot be read as text."""
    try:
        data = path.read_bytes() if path.stat().st_size < 20_000_000 else b""
        if data[:5] == b"%PDF-":
            from core import filetext
            return filetext.run("pdftotext", "-layout", path, "-", timeout=60).decode("utf-8", "replace")
        return "" if b"\0" in data[:4096] else data.decode("utf-8", "replace")
    except Exception:       # noqa: BLE001 an unreadable basis proves nothing
        return ""


def _outside_ground(state, text, wall, g, t) -> dict:
    """Rule 8 b, or Ungrounded naming what does not hold. later.py gives the source job's result as `report` instead of a file."""
    who, basis = str(g.get("who") or "").strip(), str(g.get("basis") or "").strip()
    given = parse(str(g.get("date") or "").strip())
    if not (who and given and (basis or g.get("report"))):
        _no("incomplete")
    day = given.date()
    if len(who) < 2 or re.search(_words("not_outside"), who, re.I) or re.search(_words("backend"), who, re.I):
        _no("not_outside", who=who)
    if who.lower() not in text.lower():
        _no("not_named", who=who)
    if abs((wall.date() - day).days) > NEAR_DAYS:
        _no("far", at=f"{wall:%Y-%m-%d}", day=day, n=NEAR_DAYS)
    if g.get("report"):
        said, basis = str(g["report"]), "job:" + str(g.get("job") or "")
        paths = re.findall("(?<![\\w:/])[/~][^\\s\uff0c\u3002\uff1b\uff09)\\]`\"']+", said)
        if not (re.search(r"https?://\S+", said) or any(Path(p).expanduser().is_file() for p in paths)):
            _no("no_source", basis=basis)
    else:
        p, own = Path(basis).expanduser().resolve(), Path(state).resolve().parent
        if not p.is_file():
            _no("no_file", basis=basis)
        if any(d in p.parents for d in (Path(state).resolve(), own / "overseer", own / "web", ROOT / "tests")):
            _no("own_file", basis=basis)
        said, basis = _read(p), str(p)
    if not _beside(said, who, day, t):
        _no("silent", basis=basis, who=who, day=day)
    return {"kind": "outside", "who": who, "date": day.isoformat(), "basis": basis}


def ground_of(state, text, wall, ground, t) -> dict:
    """Rule 8: the checked ground of an entry with TEXT (title and prompt) due at WALL on his clock; raises Refused otherwise."""
    g = {k: v for k, v in (ground or {}).items() if v}
    why = backend_wait(text) or backend_wait(g.get("said"))
    if why:
        raise BackendWait(i18n.t("server.scheduled.backend_wait", why=why, ai=_ai()))
    if g.get("said"):
        return _his_ground(state, text, wall, g["said"], t)
    mine = self_check(text, bool(g.get("who")))
    if mine:
        raise Ungrounded(i18n.t("server.scheduled.own_check", why=mine))
    return _outside_ground(state, text, wall, g, t) if g else _no("none")


def _ai() -> str:
    """The name of the AI that runs dispatched agents now."""
    try:
        from ai import catalog, store
        return catalog.PROVIDERS[(store.settings().get("roles") or {}).get("dispatch", {}).get("provider") or "claude"]["name"]
    except Exception:       # noqa: BLE001 the name is only shown
        return "AI"


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def parse(s):
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _given(s: str) -> datetime:
    t = parse(str(s or "").strip().replace(" ", "T"))
    if not t:
        raise ValueError(f"--at {s!r}: write it as \"YYYY-MM-DD HH:MM\" ({localtz.name()})")
    return t


def parse_at(s: str) -> datetime:
    """'YYYY-MM-DD HH:MM' (or with seconds / a T) on the user's wall clock (or with an offset), naive TZ back."""
    t = _given(s)
    return t.astimezone(TZ).replace(tzinfo=None) if t.tzinfo else localtz.local_to_store(t)


def _windows() -> list:
    try:
        if str(TRAVEL) not in sys.path:
            sys.path.append(str(TRAVEL))
        import tl_travel
        return tl_travel.load()
    except Exception:
        return []


def away(today=None) -> bool:
    """the user is away on a trip: his zone is not HOME, or a travel window covers today on his clock."""
    if localtz.name() != HOME:
        return True
    today = today or localtz.now().date()
    return any(w["from"] <= today < w["back"] for w in _windows())


def shown(at_iso: str) -> str:
    """A stored (TZ) time on his wall clock: ''."""
    d = localtz.from_store(at_iso)
    return f"{d:%Y-%m-%d %H:%M} {localtz.abbr(d)}"


@contextlib.contextmanager
def locked(state):
    Path(state).mkdir(parents=True, exist_ok=True)
    with steady.lock(Path(state) / ".scheduled.lock") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def load(state) -> dict:
    try:
        return json.loads((Path(state) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(state, data):
    p = Path(state) / FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def add(state, at, project, prompt, *, title="", resume=None, cont=False, origin=None, new=None, mcp=(),
        urgent=False, pressing=False, t=None, extra=None, on_return=False,
        ground=None) -> dict:
    """AT: his wall time as a string (kept as `wall`, moved with his zone), one with an offset (a fixed moment), or a
 naive record-clock datetime (its wall time is read on his clock now). GROUND (rule 8): {"said"} or {"who", "date", "basis"}."""
    t = t or now()
    given = _given(at) if isinstance(at, str) else None
    at = parse_at(at) if isinstance(at, str) else at
    fixed = bool(given and given.tzinfo)
    wall = None if fixed else iso(given if given else localtz.from_store(iso(at)).replace(tzinfo=None))
    if at < t - timedelta(minutes=1):
        raise ValueError(f"--at {shown(iso(at))} is already past (now {shown(iso(t))})")
    ground = ground_of(state, f"{title}\n{prompt}", localtz.from_store(iso(at)).replace(tzinfo=None), ground, t)
    sid = "S" + t.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    rec = {"id": sid, "at": iso(at), "project": project, "prompt": prompt, "title": title or (prompt.strip().splitlines() or [""])[0][:80],
           "resume": resume, "cont": bool(cont), "origin": origin, "new": (new or "").strip() or i18n.t("server.scheduled.new", sid=sid),
           "mcp": [m for m in mcp if m], "urgent": bool(urgent), "pressing": bool(pressing), "status": "pending",
           "created": iso(t), "claimed": None, "fired": None, "job": None, "tries": 0, "error": None, "next_try": None,
           "wall": wall, "wall_tz": None if fixed else localtz.name(), "fixed": fixed,
           "on_return": bool(on_return), "away": bool(on_return) and away(), "ground": ground, **(extra or {})}
    with locked(state):
        data = load(state)
        data[sid] = rec
        save(state, data)
    return rec


def items(state, statuses=SHOWN) -> list:
    return sorted((r for r in load(state).values() if not statuses or r.get("status") in statuses), key=lambda r: r["at"])


def cancel(state, sid, why="") -> dict:
    with locked(state):
        data = load(state)
        rec = data.get(sid)
        if not rec:
            raise KeyError(f"no scheduled dispatch {sid}")
        if rec["status"] not in ("pending", "failed"):
            raise ValueError(f"{sid} is {rec['status']}" + (f" (job {rec['job']})" if rec.get("job") else "") + "; nothing to cancel")
        rec.update(status="cancelled", cancelled=iso(now()), cancel_why=why or None)
        save(state, data)
        return rec


def _made(d, rec):
    """The job a claimed entry already made (crash between submit and record), or None."""
    claimed = rec.get("claimed") or ""
    for j in d.all_jobs():
        if j.get("scheduled") == rec["id"] or (j.get("prompt") == rec["prompt"] and j.get("project") == rec["project"]
                                               and (j.get("created") or "") >= claimed[:19]):
            return j
    return None


def _fire(d, rec, t, submit) -> str:
    call = lambda **k: submit(rec["project"], rec["prompt"], rec.get("resume"), rec.get("cont"), rec.get("origin"),      # noqa: E731
                              new=rec.get("new"), mcp=rec.get("mcp") or (), urgent=rec.get("urgent"), **({"on_ai": rec["ai"]} if rec.get("ai") else {}), **k)
    try:
        j = call()
    except Exception as e:          # dispatch.Duplicate: the very same text runs already; other work stands as registered
        if not getattr(e, "job", None):
            raise
        if e.exact:
            return e.job
        j = call(also=rec["id"])
    try:
        d.update_job(j["id"], scheduled=rec["id"])
        if rec.get("pressing"):
            j = d.governor.prioritize(d, j["id"], pressing=True)
    except Exception:
        pass
    return j["id"]


def rebase(data, t, told=None) -> list:
    """Rule 6 and 7 on the pending entries of DATA (changed in place): keep each on its wall time in his current zone,
 bring forward the return entries once he is back. Returns [(origin, text)] chat lines."""
    zn, out, back = localtz.name(), [], None
    for rec in data.values():
        if rec.get("status") != "pending":
            continue
        moved = False
        if not rec.get("fixed") and not rec.get("wall"):
            rec.update(wall=iso(localtz.from_store(rec["at"]).replace(tzinfo=None)), wall_tz=zn)
        elif not rec.get("fixed") and rec.get("wall_tz") != zn:
            was, moved = rec["at"], True
            rec.update(at=iso(localtz.local_to_store(parse(rec["wall"]))), wall_tz=zn)
            rec.setdefault("rebased", []).append({"t": iso(t), "zone": zn, "was": was})
        if rec.get("on_return") and rec.get("away") and parse(rec["at"]) > t:
            back = (not away(localtz.from_store(iso(t)).date())) if back is None else back
            if back or told:
                rec.update(at=iso(t), wall=iso(localtz.from_store(iso(t)).replace(tzinfo=None)), wall_tz=zn,
                           away=False, returned=told or i18n.t("server.scheduled.back_home"))
                continue
        if moved:
            out.append((rec.get("origin"), i18n.t("server.scheduled.rebased", zn=zn, id=rec['id'], replace=rec['wall'][5:16].replace('T', ' '), shown=shown(rec['at']), title=rec['title'])))
    return out


def returned(state, why=i18n.t("server.scheduled.said_back")) -> list:
    """He says he is back while neither his zone nor a travel window changed: the return entries fire at the next tick."""
    with locked(state):
        data = load(state)
        rebase(data, now(), told=why)
        save(state, data)
    return [r for r in data.values() if r.get("returned") == why and r.get("status") == "pending"]


def tick(d, t=None, submit=None) -> list:
    """Dispatch every entry whose time has come, once. Returns [(origin, text)] chat lines."""
    t, out = t or now(), []
    submit = submit or d.submit
    with locked(d.STATE):
        data = load(d.STATE)
        before = json.dumps(data, sort_keys=True)
        out += rebase(data, t)
        if json.dumps(data, sort_keys=True) != before:
            save(d.STATE, data)
        for rec in sorted(data.values(), key=lambda r: r["at"]):
            if rec["status"] == "firing":
                j = _made(d, rec)
                if j:
                    rec.update(status="fired", job=j["id"], fired=rec.get("claimed"))
                    save(d.STATE, data)
                    continue
                rec["status"] = "pending"            # claimed but never submitted: fire it now
            if rec["status"] != "pending" or parse(rec["at"]) > t:
                continue
            if rec.get("next_try") and parse(rec["next_try"]) > t:
                continue
            rec.update(status="firing", claimed=iso(t))
            save(d.STATE, data)
            try:
                jid = _fire(d, rec, t, submit)
            except Exception as e:
                rec["tries"] = rec.get("tries", 0) + 1
                rec["error"] = str(e)[:400]
                if rec["tries"] >= TRIES:
                    rec["status"] = "failed"
                    out.append((rec.get("origin"), i18n.t("server.scheduled.failed", id=rec['id'], project=rec['project'], shown=shown(rec['at'])[5:], tries=rec['tries'], error=rec['error'])))
                else:
                    rec.update(status="pending", next_try=iso(t + timedelta(seconds=RETRY_SEC)))
                save(d.STATE, data)
                continue
            rec.update(status="fired", job=jid, fired=iso(t), error=None)
            save(d.STATE, data)
            late = (t - parse(rec["at"])).total_seconds()
            out.append((rec.get("origin"), i18n.t("server.scheduled.fired", id=rec['id'], project=rec['project'], jid=jid, title=rec['title'])
                                           + (i18n.t("server.scheduled.fired_back", returned=rec['returned']) if rec.get("returned") else
                                              i18n.t("server.scheduled.fired_late", shown=shown(rec['at'])[5:], int=int(late // 60))
                                              if late > LATE_SEC else "")))
    return out


def list_text(state, everything=False) -> str:
    rows = items(state, None if everything else ("pending", "firing", "failed"))
    if not rows:
        return i18n.t("server.scheduled.none") + ("" if everything else i18n.t("server.scheduled.none_hint"))
    return "\n".join(f"{r['id']}  {r['status']:9} {shown(r['at'])}  {r['project']}"
                     + (f"  → {r['job']}" if r.get("job") else "") + (f"  ({r['error']})" if r.get("error") else "")
                     + f"\n    {r['title']}" for r in rows)


def epoch(s):
    t = parse(s)
    return t.replace(tzinfo=TZ).timestamp() if t else None


def panel_rows(state) -> list:
    """Pending / failed entries for the web Agent panel (kind 'scheduled')."""
    n = now().replace(tzinfo=TZ).timestamp()
    return [{"kind": "scheduled", "id": r["id"], "project": r["project"], "seq": None, "task": r["title"],
             "status": "scheduled-" + r["status"], "at": epoch(r["at"]), "error": r.get("error") or "",
             "started": epoch(r["created"]) or 0, "ended": None, "cost": None, "followups": [], "brief": None,
             "ask": None, "now": n} for r in items(state)]
