#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Recent-work index: what was researched, dispatched and concluded, in tiers (today, yesterday, last 7 / 100 days).

 worklog_service.py refresh rebuild the index and context/RECENT.md (the prompt builder calls it)
 worklog_service.py find WORD [WORD...] any word (aliases: Chinese name + English name; a project name also finds
 its other names, so a renamed project's old name still works) in a
 matter's ask, result,
 [--days 100] [--limit 10] or in every text data file beside its reports (raw data too);
 newest first, each data file shown once
 worklog_service.py show ID one matter in full: every job of the chain, result text, paths
 worklog_service.py list [--days 7] [--project P]
 worklog_service.py add --title T --conclusion C [--path P]... [--project P]
 a conclusion Tenth Legion reached itself in chat (no dispatch job behind it)

Source of truth stays where it is: dispatch job records (tenthlegion/state/dispatch/J*.json) and the files the jobs wrote.
This module only indexes them; a matter is a job plus the follow-ups that resumed it, keyed by the first job's id.
"""
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tenthlegion"))
from core import home as jvhome  # noqa: E402 (the data root)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import i18n  # noqa: E402 the index's words in the interface language

HERE = Path(__file__).resolve().parent
WS = HERE.parents[1].resolve()
JOBS = jvhome.own_state("dispatch")
STATE = jvhome.skill("worklog", "state")
CACHE, MANUAL = STATE / "jobs.json", STATE / "manual.jsonl"
RECENT = jvhome.context("RECENT.md")
REC_TZ = localtz.STORE
WINDOW_DAYS = 100
INDEX_VERSION = 2      # bump when _load_job's fields change, so the cache is rebuilt
TEXT_EXT = {".md", ".json", ".jsonl", ".csv", ".tsv", ".txt", ".html", ".tex", ".yaml", ".yml"}
MAX_FILE = 64 << 20
HOME = str(Path.home())


def _veil(text):
    """Records written here hold codes for phrases (tenthlegion/core/veil.py); plain when the veil is not set up."""
    try:
        if str(WS / "tenthlegion") not in sys.path:
            sys.path.append(str(WS / "tenthlegion"))
        from core import veil
        return veil.text(text, wait=True)
    except Exception:
        return text

LINK = re.compile(r"\]\(<([^>]+)>\)|\]\((/[^)\s]+)\)")
TICK = re.compile(r"`([^`\n]{3,200})`")
LEAD = re.compile(r"^(?:" + i18n.pattern("patterns.worklog.lead") + ")")
CONCLUSION = tuple(i18n.pattern("patterns.worklog.conclusion").split("|"))
CONCLUSION_RE = re.compile(r"^(?:" + "|".join(CONCLUSION) + ")" + '[^\uff1a:]*[\uff1a:]?\\s*')
GOAL = re.compile(r"^(?:" + i18n.pattern("patterns.worklog.goal") + r")" + '[:\uff1a]\\s*(.+)$', re.M)


def _now():
    return datetime.now(REC_TZ)


def _clip(text, n):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _plain(line):
    return re.sub(r"\*\*|__|^#+\s*|^[-*]\s+|^\d+\.\s+", "", line.strip()).strip()


def _short(path):
    return path.replace(HOME, "~", 1)


def title_of(prompt):
    """The ask in a few words: Tenth Legion's own goal line when present, else the first line of the prompt."""
    m = GOAL.search(prompt or "")
    if m:
        return m.group(1).strip()
    first = (prompt or "").strip().splitlines()[0] if (prompt or "").strip() else ""
    return LEAD.sub("", first).strip()


def conclusion_of(result):
    """The result's own conclusion line, else its first meaningful line."""
    lines = [_plain(x) for x in (result or "").splitlines()]
    lines = [x for x in lines if x and not x.startswith("![")]
    for i, line in enumerate(lines):
        if line.startswith(CONCLUSION):
            rest = CONCLUSION_RE.sub("", line).strip()
            return rest or (lines[i + 1] if i + 1 < len(lines) else "")
    return lines[0] if lines else ""


def paths_of(job):
    """Existing files / folders a job pointed to: reported files, markdown links, backticked paths (relative ones
 resolved against the project and the folders of the files already found)."""
    reg = _registry()
    moved = reg.moves() if reg else []
    text, cwd = job.get("result") or "", Path(reg.current_path(job.get("cwd") or str(WS), moved) if moved else job.get("cwd") or WS)
    found = [str(p) for p in job.get("reports") or []]
    found += [a or b for a, b in LINK.findall(text)]
    if moved:     # a renamed project's files are where its folder is now
        found = [reg.current_path(str(Path(p).expanduser()), moved) for p in found]
    bases = [cwd] + sorted({Path(p).parent for p in found if p.startswith("/")})
    for raw in TICK.findall(text):
        if "/" not in raw or " " in raw.strip() or raw.startswith(("http", "python", "git ")):
            continue
        cand = Path(raw.strip().rstrip("/")).expanduser()
        if moved and cand.is_absolute():
            cand = Path(reg.current_path(str(cand), moved))
        hits = [cand] if cand.is_absolute() else [b / cand for b in bases]
        found += [str(h) for h in hits if h.exists()][:1]
    out = []
    for p in found:
        p = str(Path(p).expanduser())
        if p not in out and Path(p).exists() and p != str(cwd):
            out.append(p)
    return out


def _load_job(path):
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    dec = d.get("decision") or {}
    return {"id": d.get("id") or path.stem, "project": d.get("project") or "?", "created": d.get("created") or "",
            "status": d.get("status") or "", "standing": d.get("standing") or "", "finished": d.get("finished") or "",
            "of": dec.get("of") if dec.get("kind") == "follow" else None,
            "title": title_of(d.get("prompt")), "conclusion": conclusion_of(d.get("result")),
            "paths": paths_of(d), "cwd": d.get("cwd") or ""}


def jobs(days=WINDOW_DAYS):
    """Indexed jobs of the window; a job file is re-read only when its mtime changed (cache in state/jobs.json)."""
    try:
        cache = json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if cache.get("_v") != INDEX_VERSION:
        cache = {}
    floor = (_now() - timedelta(days=days)).strftime("J%Y%m%d")
    # A short window (since asks for 3 days) keeps the older rows cached, or the next 100-day read reloads every job.
    out, fresh = [], {"_v": INDEX_VERSION}
    for f in sorted(JOBS.glob("J*.json")):
        if f.stem[:9] < floor:
            if f.stem in cache:
                fresh[f.stem] = cache[f.stem]
            continue
        mt = f.stat().st_mtime
        row = cache.get(f.stem)
        if not row or row.get("_mt") != mt:
            row = _load_job(f)
            if row is None:
                continue
            row["_mt"] = mt
        fresh[f.stem] = row
        out.append(row)
    if fresh != cache:
        STATE.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(_veil(json.dumps(fresh, ensure_ascii=False)), encoding="utf-8")
    reg = _registry()
    moved = reg.moves() if reg else []
    if moved:     # a renamed project's folder moved: its old jobs' paths are read where the files are now
        out = [dict(r, paths=[reg.current_path(p, moved) for p in r["paths"]], cwd=reg.current_path(r["cwd"], moved))
               for r in out]
    return out


def _registry():
    try:
        sys.path.insert(0, str(HERE.parents[1] / "tenthlegion" / "dispatch"))
        import registry
        return registry
    except Exception:
        return None


def _names(word):
    """WORD plus every other name of the project it names (a renamed project's old and new names)."""
    reg = _registry()
    return reg.names_of(word) if reg else [word]


def manual(days=WINDOW_DAYS):
    floor = (_now() - timedelta(days=days)).isoformat()
    rows = []
    if MANUAL.exists():
        for line in MANUAL.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("created", "") >= floor[:19]:
                rows.append(r)
    return rows


def matters(days=WINDOW_DAYS):
    """Jobs folded into matters (a job + its follow-ups); standing rounds folded per line and day."""
    rows = jobs(days)
    by_id = {r["id"]: r for r in rows}

    def root(r):
        seen = set()
        while r.get("of") and r["of"] in by_id and r["id"] not in seen:
            seen.add(r["id"])
            r = by_id[r["of"]]
        return r["id"] if not r.get("standing") else f"{r['standing']}@{r['created'][:10]}"

    groups = {}
    for r in rows:
        groups.setdefault(root(r), []).append(r)
    out = []
    for key, chain in groups.items():
        chain.sort(key=lambda r: r["created"])
        done = [r for r in chain if r["status"] == "done"] or chain
        last = done[-1]
        paths = []
        for r in chain:
            paths += [p for p in r["paths"] if p not in paths]
        title = chain[0]["title"]
        if "<" in title and paths:
            title = Path(paths[0]).stem    # a templated goal (Initiative) says less than the report's own name
        if chain[0]["standing"]:
            title = i18n.t("prompts.worklog.standing", standing=chain[0]['standing'], len=len(chain))
        out.append({"id": chain[0]["id"], "project": chain[0]["project"], "created": chain[0]["created"],
                    "updated": chain[-1]["created"], "title": title, "conclusion": last["conclusion"],
                    "status": last["status"], "finished": last.get("finished") or "",
                    "jobs": [r["id"] for r in chain], "paths": paths,
                    "standing": bool(chain[0]["standing"])})
    for r in manual(days):
        out.append({"id": r["id"], "project": r.get("project") or "Tenth Legion", "created": r["created"],
                    "updated": r["created"], "title": r["title"], "conclusion": r["conclusion"], "status": "done",
                    "finished": r["created"],
                    "jobs": [], "paths": r.get("paths") or [], "standing": False})
    out.sort(key=lambda m: m["created"])
    return out


def _line(m, n_title, n_concl):
    s = f"- {m['created'][11:16]} {m['project']} · {_clip(m['title'], n_title)}"
    if n_concl and m["conclusion"] and not m["standing"]:
        s += f" → {_clip(m['conclusion'], n_concl)}"
    if m["status"] in ("failed", "cancelled"):
        s += i18n.t("prompts.worklog.status", status=m['status'])
    return s + i18n.t("prompts.worklog.id_tail", id=m['id'])


def _by_project(rows, n_titles, n_chars, n_projects=99):
    per = {}
    for m in rows:
        per.setdefault(m["project"], []).append(m)
    out = []
    for proj, ms in sorted(per.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        topics = i18n.t("prompts.worklog.topic_sep").join(_clip(m["title"], n_chars) for m in ms[::-1][:n_titles])
        out.append(i18n.t("prompts.worklog.project_line", proj=proj, len=len(ms), created=ms[-1]['created'][5:10], topics=topics))
    if len(out) > n_projects:
        rest = out[n_projects:]
        out = out[:n_projects] + [i18n.t("prompts.worklog.rest", len=len(rest), sum=sum(len(per[k]) for k in sorted(per, key=lambda k: (-len(per[k]), k))[n_projects:]))]
    return out


def render(ms=None):
    """context/RECENT.md: summaries only, detail stays in the job records and is pulled with find / show."""
    ms = matters() if ms is None else ms
    now = _now()
    today, yday = now.date(), (now - timedelta(days=1)).date()
    week_floor = (now - timedelta(days=7)).date()

    def day(m):
        return datetime.fromisoformat(m["created"]).date()

    def kept(m):
        return not m["standing"] and m["status"] == "done"

    t = [m for m in ms if day(m) == today and not m["standing"]]
    y = [m for m in ms if day(m) == yday and kept(m)]
    w = [m for m in ms if week_floor <= day(m) < yday and kept(m)]
    older = [m for m in ms if day(m) < week_floor and kept(m)]
    return "\n".join([
        i18n.t("prompts.worklog.title"),
        "",
        i18n.t("prompts.worklog.intro", now=now),
        "",
        i18n.t("prompts.worklog.today", today=today),
        *([_line(m, 34, 48) for m in t] or [i18n.t("prompts.worklog.none_yet")]),
        "",
        i18n.t("prompts.worklog.yesterday", yday=yday),
        *([_line(m, 34, 48) for m in y] or [i18n.t("prompts.worklog.none")]),
        "",
        i18n.t("prompts.worklog.week", week_floor=week_floor, v=yday - timedelta(days=1)),
        *(_by_project(w, 4, 16) or [i18n.t("prompts.worklog.none")]),
        "",
        i18n.t("prompts.worklog.older", WINDOW_DAYS=WINDOW_DAYS),
        *(_by_project(older, 2, 16, 14) or [i18n.t("prompts.worklog.none")]),
    ]) + "\n"


def since(stamp, limit=8):
    """One note line for matters finished after stamp, for a chat session whose RECENT.md was loaded
 earlier in the day; empty when nothing new."""
    rows = [m for m in matters(3) if not m["standing"] and m["status"] == "done" and (m["finished"] or "") > stamp]
    if not rows:
        return ""
    rows.sort(key=lambda m: m["finished"])
    items = i18n.t("prompts.worklog.topic_sep").join(i18n.t("prompts.worklog.since_item", finished=m['finished'][11:16], project=m['project'], clip=_clip(m['title'], 30), clip2=_clip(m['conclusion'], 40), id=m['id']) for m in rows[-limit:])
    return i18n.t("prompts.worklog.since", len=len(rows), items=items)


def refresh():
    text = _veil(render())
    if not RECENT.exists() or RECENT.read_text(encoding="utf-8") != text:
        RECENT.write_text(text, encoding="utf-8")
    return text


def _snip(text, words, n=90):
    m = re.search("|".join(re.escape(w) for w in words), text, re.I)
    if not m:
        return ""
    return _clip(text[max(0, m.start() - n // 2): m.end() + n], n * 2)


SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "worktrees", ".claude"}


def _hit_files(roots, words):
    """Text files under the roots holding any word (case-insensitive), listed by one grep so big raw data stays fast."""
    roots = [r for r in roots if Path(r).exists()]
    if not roots:
        return []
    pats = [x for w in words for x in ("-e", w)]
    r = subprocess.run(["grep", "-r", "-I", "-l", "-i", "-F", *pats,
                        *[f"--include=*{e}" for e in sorted(TEXT_EXT)],
                        *[f"--exclude-dir={d}" for d in sorted(SKIP_DIRS)], "--", *roots],
                       capture_output=True, text=True, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    return [Path(x) for x in r.stdout.splitlines() if Path(x).suffix.lower() in TEXT_EXT]


def _grep_paths(paths, words, memo):
    """Text data files under the matter's paths that hold any word, with a snippet. memo holds every path any matter
 scans; the outermost ones are grepped once and each matter takes the hits under its own paths."""
    if "_hits" not in memo:
        tops = sorted(set(memo["_all"]), key=lambda x: len(Path(x).parts))
        outer = []
        for t in tops:
            if not any(t == o or t.startswith(o.rstrip("/") + "/") for o in outer):
                outer.append(t)
        found = {}
        with ThreadPoolExecutor(4) as pool:
            listed = [f for part in pool.map(lambda o: _hit_files([o], words), outer) for f in part]
        for f in listed:
            if f.stat().st_size <= MAX_FILE:
                snip = _snip(f.read_text(encoding="utf-8", errors="replace"), words)
                if snip:
                    found[str(f)] = snip
        memo["_hits"] = found
    out = []
    for f, snip in memo["_hits"].items():
        if any(f == p or f.startswith(p.rstrip("/") + "/") for p in paths):
            out.append((f, snip))
    return out


def _blocked():
    """Registered project roots and every folder above them: never grepped whole."""
    try:
        roots = {Path(p["path"]).expanduser().resolve() for p in _registry().projects()}
    except Exception:
        roots = set()
    return roots | {a for r in roots for a in r.parents} | {WS}


def _scan_paths(m, cwd, blocked):
    """A report sits beside its data, so the folder holding each report is searched too, but never a whole project
 or a top-level folder (then only the file itself), and never Tenth Legion's own workspace (its job texts are searched)."""
    out = []
    root = Path(cwd).resolve() if cwd else None
    for p in m["paths"]:
        q = Path(p).resolve()
        d = q if q.is_dir() else q.parent
        if d in blocked or (root and (d == root or d in root.parents)) or len(d.parts) <= 5:
            d = q if q.is_file() else None
        if d and str(d) not in out and not (d == WS or WS in d.parents):
            out.append(str(d))
    return out


def find(words, days, limit=10):
    words = list(dict.fromkeys(x for w in words for x in [w] + _names(w)))
    words = list(dict.fromkeys(words + [_veil(w) for w in words]))     # plain words also find their coded records
    ms = matters(days)
    full, wanted = {}, {j for m in ms for j in m["jobs"]}
    for f in JOBS.glob("J*.json"):
        if f.stem in wanted:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            full[f.stem] = (d.get("prompt") or "") + "\n" + (d.get("result") or "")
    cwds = {r["id"]: r["cwd"] for r in jobs(days)}
    blocked = _blocked()
    scans = {m["id"]: _scan_paths(m, cwds.get(m["id"]), blocked) for m in ms if not m["standing"]}
    memo, owner, hits = {"_all": [p for v in scans.values() for p in v]}, {}, []
    for m in reversed(ms):
        if m["standing"]:
            continue
        text = "\n".join([m["title"], m["conclusion"], m["project"]] + [full.get(j, "") for j in m["jobs"]])
        data = _grep_paths(scans[m["id"]], words, memo)
        for f, _ in data:
            # a data file belongs to the matter that named it most precisely (longest path prefix), newest on a tie
            depth = max((len(Path(q).parts) for q in m["paths"] if f == q or f.startswith(q.rstrip("/") + "/")),
                        default=0)
            if f not in owner or depth > owner[f][1]:
                owner[f] = (m["id"], depth)
        hits.append((m, _snip(text, words), data))
    n = more = 0
    for m, own, data in hits:
        data = [h for h in data if owner[h[0]][0] == m["id"]]
        if not own and not data:
            continue
        if n >= limit:
            more += 1
            continue
        n += 1
        print(f"■ {m['id']} · {m['created'][:16].replace('T', ' ')} · {m['project']} · {_clip(m['title'], 70)}")
        if own:
            print(i18n.t("server.worklog.find_own", own=own))
        for f, snip in data[:6]:
            print(i18n.t("server.worklog.find_data", short=_short(f), snip=snip))
        if len(data) > 6:
            print(i18n.t("server.worklog.find_more_files", v=len(data) - 6))
    if more:
        print(i18n.t("server.worklog.find_more", more=more))
    if not n:
        print(i18n.t("server.worklog.find_none", days=days, join=' / '.join(words)))
    return 0


def show(mid):
    for m in matters(WINDOW_DAYS):
        if m["id"] == mid or mid in m["jobs"]:
            print(json.dumps({k: v for k, v in m.items()}, ensure_ascii=False, indent=1))
            for j in m["jobs"]:
                d = json.loads((JOBS / f"{j}.json").read_text(encoding="utf-8"))
                print(f"\n===== {j} ({d.get('status')}) =====\n{d.get('result') or ''}")
            return 0
    print(f"no matter {mid} in the last {WINDOW_DAYS} days", file=sys.stderr)
    return 1


def add(title, conclusion, paths, project):
    now = _now()
    row = {"id": now.strftime("W%Y%m%d-%H%M%S"), "created": now.strftime("%Y-%m-%dT%H:%M:%S"), "project": project,
           "title": title, "conclusion": conclusion, "paths": [str(Path(p).expanduser()) for p in paths]}
    STATE.mkdir(parents=True, exist_ok=True)
    with MANUAL.open("a", encoding="utf-8") as fh:
        fh.write(_veil(json.dumps(row, ensure_ascii=False)) + "\n")
    refresh()
    print(row["id"])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("refresh")
    p = sub.add_parser("find")
    p.add_argument("words", nargs="+")
    p.add_argument("--days", type=int, default=WINDOW_DAYS)
    p.add_argument("--limit", type=int, default=10)
    p = sub.add_parser("show")
    p.add_argument("id")
    p = sub.add_parser("list")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--project")
    p = sub.add_parser("add")
    p.add_argument("--title", required=True)
    p.add_argument("--conclusion", required=True)
    p.add_argument("--path", action="append", default=[])
    p.add_argument("--project", default="Tenth Legion")
    a = ap.parse_args(argv)
    if a.cmd == "refresh":
        text = refresh()
        print(f"{RECENT} {len(text.encode())} bytes")
        return 0
    if a.cmd == "find":
        return find(a.words, a.days, a.limit)
    if a.cmd == "show":
        return show(a.id)
    if a.cmd == "list":
        for m in matters(a.days):
            if not a.project or m["project"].lower() in [n.lower() for n in _names(a.project)]:
                print(_line(m, 70, 120).replace("- ", f"- {m['created'][5:10]} ", 1))
        return 0
    return add(a.title, a.conclusion, a.path, a.project)


if __name__ == "__main__":
    sys.exit(main())
