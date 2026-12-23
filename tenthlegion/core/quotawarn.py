#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Plan quota warnings (the Claude week ran out on 12/16
and 12/18, the Codex week on each found only once jobs failed).

 python3 tenthlegion/core/quotawarn.py status each backend: its windows, burn, when it fills, when it resets
 python3 tenthlegion/core/quotawarn.py tick what to tell him now, one line each (tokens.py tick runs it)
 python3 tenthlegion/core/quotawarn.py replay [--backend claude|codex] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]

1. Readings, no model call: Claude from initiative/quota.jsonl (its free /usage, at most 15 min apart: the week, and the 5-hour
 session row whenever /usage prints one); Codex from the rate_limits Codex writes into its own rollouts
 (~/.codex/sessions), read incrementally into STATE/tokens/codex_quota.jsonl with its tokens per hour and project.
2. One rule for live and replay (judge): the week at 50 / 75 / 90 %, and once the burn of the last RATE_H hours says it
 fills before it resets; the 5-hour window at 90 %. Each level once per window (backend + window + reset time); the
 projection again every REPEAT_S while it still holds (
 told once at 01:24 at 10 %, then nothing while it ran on at about 2 %/h).
3. The backends in use are the providers of the roles chat / dispatch / judge (ai.store). A switch is said at once with
 the new backend's reading; one whose usage cannot be read is said so and estimated from local token counts (tokens
 per percent learned from a window that could be read), and the estimate goes through the same rules, marked as an estimate.
4. Each line: used, when it fills at this pace (or what it reaches by the reset), the reset, where the tokens went.
 Python 3.9, stdlib only; runs in tokens.py's niced child, never on the service's event loop.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home, i18n, localtz  # noqa: E402

LEVELS, FIVE_LEVELS = (50, 75, 90), (90,)
RATE_H, RATE_MIN_H = 6, 1.0          # burn over the last 6 h, at least 1 h of readings
FLOOR, MARGIN_S = 10, 3600           # a projection says nothing under 10 % used; full must come 1 h before the reset
REPEAT_S = 12 * 3600                 # a projection still saying it fills before the reset is told again after this
STALE_S = 1800                       # a reading older than this is topped up by an estimate when tokens went since
GAP_S = 2 * 3600                     # replay: readings that stop this long after 95 % mean it was spent
KEEP_S = 9 * 86400                   # Codex rollouts and readings looked at
TAIL = 400_000                       # bytes of quota.jsonl read live (about a day of readings)
CODEX = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
WINDOWS = {10080: "week", 300: "five"}


def state() -> Path:
    return home.state("tokens")


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _iso(s) -> float:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=localtz.STORE)).timestamp()


def key(r) -> str:
    """One window: backend, window, reset hour (a new account or plan comes with its own reset)."""
    return f"{r['backend']}|{r['window']}|{int(round(r['resets'] / 3600))}"


# ---------------------------------------------------------------- readings

def claude_rows(path=None, tail=TAIL) -> list:
    """Claude readings {backend, window, used, resets, at, account}, oldest first; TAIL=None reads the whole file."""
    out = []
    try:
        with open(path or home.state("initiative", "quota.jsonl"), "rb") as fh:
            if tail:
                fh.seek(max(0, os.fstat(fh.fileno()).st_size - tail))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return out
    for line in lines:
        with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
            r = json.loads(line)
            if not r.get("ok") or str(r.get("account") or "").startswith("codex-"):     # Idle work on Codex reads its plan into the same file
                continue
            for name, window in (("seven_day", "week"), ("five_hour", "five")):
                w = r.get(name)
                if w and w.get("resets"):
                    out.append({"backend": "claude", "window": window, "used": float(w["used"]), "resets": _iso(w["resets"]),
                                "at": _iso(r["at"]), "account": r.get("account") or ""})
    return out


def _project(cwd) -> str:
    cwd = re.sub(r"/\.claude/worktrees/.*$", "", cwd or "")
    return Path(cwd).name or "scratch"


def codex_ingest(root=None, now=None, st=None) -> int:
    """Read what Codex appended to its rollouts since last time: rate_limits -> codex_quota.jsonl, token totals -> tokens
 per hour and project (codex_tokens.json). Returns readings added."""
    now, root, st = now or time.time(), Path(root or CODEX), Path(st or state())
    idx = _load(st / "codex_index.json", {})
    hours = _load(st / "codex_tokens.json", {})
    added = []
    for p in sorted(root.glob("*/*/*/*.jsonl")):
        with contextlib.suppress(OSError):
            s = p.stat()
            if s.st_mtime < now - KEEP_S:
                continue
            off, cwd, total = idx.get(str(p), [0, "", 0])
            if s.st_size <= off:
                continue
            with open(p, "rb") as fh:
                fh.seek(off)
                data = fh.read()
            end = data.rfind(b"\n") + 1
            for line in data[:end].splitlines():
                if not off and not cwd and b'"session_meta"' in line[:200]:
                    with contextlib.suppress(ValueError):
                        cwd = json.loads(line)["payload"].get("cwd") or ""
                if b'"token_count"' not in line:
                    continue
                with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                    r = json.loads(line)
                    pay, at = r["payload"], _iso(r["timestamp"])
                    t = ((pay.get("info") or {}).get("total_token_usage") or {}).get("total_tokens")
                    if t and t > total:
                        h = datetime.fromtimestamp(at, localtz.STORE).strftime("%Y-%m-%dT%H")
                        cell = hours.setdefault(h, {})
                        cell[_project(cwd)] = cell.get(_project(cwd), 0) + t - total
                        total = t
                    rl = pay.get("rate_limits") or {}
                    if rl.get("limit_id") != "codex":
                        continue
                    for w in (rl.get("primary"), rl.get("secondary")):
                        if w and WINDOWS.get(w.get("window_minutes")) and w.get("resets_at"):
                            added.append({"backend": "codex", "window": WINDOWS[w["window_minutes"]], "used": float(w["used_percent"]),
                                          "resets": float(w["resets_at"]), "at": at, "account": rl.get("plan_type") or ""})
            idx[str(p)] = [off + end, cwd, total]
    if added:
        added.sort(key=lambda r: r["at"])
        st.mkdir(parents=True, exist_ok=True)
        with open(st / "codex_quota.jsonl", "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in added)
    old = datetime.fromtimestamp(now - 30 * 86400, localtz.STORE).strftime("%Y-%m-%dT%H")
    idx = {k: v for k, v in idx.items() if Path(k).exists()}
    _save(st / "codex_index.json", idx)
    _save(st / "codex_tokens.json", {h: v for h, v in hours.items() if h >= old})
    return len(added)


def codex_rows(st=None, tail=TAIL) -> list:
    out = []
    try:
        with open(Path(st or state()) / "codex_quota.jsonl", "rb") as fh:
            if tail:
                fh.seek(max(0, os.fstat(fh.fileno()).st_size - tail))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return out
    for line in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return sorted(out, key=lambda r: r["at"])


# ---------------------------------------------------------------- where the tokens went

def _tok(c) -> int:
    return sum(c.get(k, 0) for k in ("in", "read", "write", "out"))


def tokens_between(backend, t0, t1, st=None) -> dict:
    """{"source": {..}, "project": {..}, "all": n}: tokens from T0 to T1. Claude by day (pro-rated at the edges) from
 tokens.py's daily.json, Codex by hour from its rollouts."""
    st = Path(st or state())
    src, proj, whole = defaultdict(float), defaultdict(float), 0.0
    if backend == "codex":
        for h, cell in _load(st / "codex_tokens.json", {}).items():
            at = datetime.strptime(h, "%Y-%m-%dT%H").replace(tzinfo=localtz.STORE).timestamp()
            if t0 - 3600 < at <= t1:
                for p, n in cell.items():
                    proj[p] += n
                    whole += n
        return {"source": {}, "project": dict(proj), "all": whole}
    for day, d in _load(st / "daily.json", {}).items():
        d = (d.get("by") or {}).get("claude") or ({} if d.get("by") else d)      # tokens.py also counts Codex's rollouts
        a = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=localtz.STORE).timestamp()
        share = max(0.0, min(t1, a + 86400) - max(t0, a)) / 86400
        if share:
            for s, c in d.get("source", {}).items():
                src[s] += _tok(c) * share
            for p, c in d.get("project", {}).items():
                proj[p] += _tok(c) * share
            whole += _tok(d.get("all", {})) * share
    return {"source": dict(src), "project": dict(proj), "all": whole}


def where(backend, t0, t1, st=None) -> str:
    """Top sources and projects of a span, as shares of its tokens."""
    u = tokens_between(backend, t0, t1, st)
    if not u["all"]:
        return i18n.t("server.quota.where_none")
    top = lambda d, n: [(k, v) for k, v in sorted(d.items(), key=lambda kv: -kv[1])[:n] if v / u["all"] >= 0.05]  # noqa: E731
    sep, sep2 = i18n.t("server.quota.sep"), i18n.t("server.quota.sep2")
    parts = [sep.join(f"{i18n.t('server.tokens.source.' + k)} {100 * v / u['all']:.0f}%" for k, v in top(u["source"], 3)),
             sep.join(f"{k} {100 * v / u['all']:.0f}%" for k, v in top(u["project"], 2))]
    return i18n.t("server.quota.where", total=f"{u['all'] / 1e8:.1f}", parts=sep2.join(x for x in parts if x))


# ---------------------------------------------------------------- the rule

def burn(series, now) -> float | None:
    """Percent per hour over the last RATE_H hours of one window's readings; None with under RATE_MIN_H of them."""
    inside = [r for r in series if now - RATE_H * 3600 <= r["at"] <= now]
    if len(inside) < 2 or inside[-1]["at"] - inside[0]["at"] < RATE_MIN_H * 3600:
        return None
    return max(inside[-1]["used"] - inside[0]["used"], 0.0) / ((inside[-1]["at"] - inside[0]["at"]) / 3600)


def outlook(series, now) -> dict:
    """{used, rate, full (epoch or None), at_reset (percent at the reset at this pace)} of the newest reading."""
    cur = series[-1]
    rate = burn(series, now)
    full = cur["at"] + (100 - cur["used"]) / rate * 3600 if rate and cur["used"] < 100 else (cur["at"] if cur["used"] >= 100 else None)
    at_reset = min(100.0, cur["used"] + (rate or 0) * max(cur["resets"] - cur["at"], 0) / 3600)
    return {"used": cur["used"], "rate": rate, "full": full if full and full < cur["resets"] else None, "at_reset": at_reset}


def judge(series, now, fired) -> dict | None:
    """What one window says now, at most one event: the highest new level, or the projection that it fills before it
 resets. FIRED (the window's ledger entry) is updated in place. None when nothing new."""
    cur = series[-1]
    if cur["resets"] <= now or now - cur["at"] > STALE_S and not cur.get("est"):
        return None
    levels = LEVELS if cur["window"] == "week" else FIVE_LEVELS
    done = fired.setdefault("levels", [])
    new = [lv for lv in levels if cur["used"] >= lv and lv not in done]
    o = outlook(series, now)
    soon = (cur["window"] == "week" and cur["used"] >= FLOOR and o["full"] and o["full"] < cur["resets"] - MARGIN_S
            and now - (fired.get("full") or float("-inf")) >= REPEAT_S)
    if not new and not soon:
        return None
    fired["levels"] = sorted(set(fired["levels"]) | {lv for lv in levels if cur["used"] >= lv})
    if soon:
        fired["full"] = now
    return {"kind": f"level{max(new)}" if new else "full", "level": max(new) if new else None, "soon": bool(soon), **o,
            "backend": cur["backend"], "window": cur["window"], "resets": cur["resets"], "at": cur["at"], "est": bool(cur.get("est"))}


# ---------------------------------------------------------------- estimates for a backend that cannot be read

def per_percent(backend, rows, st=None) -> float | None:
    """Tokens per percent of the week, from the newest window that could be read across at least 20 points."""
    by = defaultdict(list)
    for r in rows:
        if r["window"] == "week":
            by[key(r)].append(r)
    for k in sorted(by, key=lambda k: -by[k][-1]["at"]):
        s = by[k]
        lo = next((r for r in s if r["used"] >= 1), None)
        if lo and s[-1]["used"] - lo["used"] >= 20:
            n = tokens_between(backend, lo["at"], s[-1]["at"], st)["all"]
            if n:
                return n / (s[-1]["used"] - lo["used"])
    return None


def estimate(series, now, rows, st=None) -> list:
    """SERIES with an estimated reading at NOW appended when the newest one is old and tokens went since."""
    cur = series[-1]
    if now - cur["at"] <= STALE_S or cur["resets"] <= now:
        return series
    tpp = per_percent(cur["backend"], rows, st)
    gone = tokens_between(cur["backend"], cur["at"], now, st)["all"]
    if not tpp or not gone:
        return series
    return series + [dict(cur, used=min(100.0, round(cur["used"] + gone / tpp, 1)), at=now, est=True)]


# ---------------------------------------------------------------- words

def when(ts) -> str:
    d = datetime.fromtimestamp(ts, localtz.zone())
    return d.strftime("%m/%d %H:%M ") + localtz.abbr(d)


def span(s) -> str:
    h = max(0, int(round(s / 3600)))
    return i18n.t("server.quota.span_d", d=h // 24, h=h % 24) if h >= 24 else i18n.t("server.quota.span_h", h=h)


def name(backend) -> str:
    return i18n.t(f"server.quota.backend.{backend}") if backend in ("claude", "codex") else backend


def pace_text(o) -> str:
    """When it fills at this pace, or what it reaches by the reset; O: outlook plus "resets"."""
    rate = f"{o['rate']:.1f}" if o["rate"] is not None else ""
    if o["full"]:
        return i18n.t("server.quota.full", rate=rate, full=when(o["full"]), lead=span(o["resets"] - o["full"]))
    return i18n.t("server.quota.nofull", rate=rate, at_reset=f"{o['at_reset']:.0f}") if rate else i18n.t("server.quota.norate")


def line(ev, st=None) -> str:
    win = i18n.t(f"server.quota.window.{ev['window']}")
    pace = pace_text(ev)
    start = ev["resets"] - (7 * 86400 if ev["window"] == "week" else 5 * 3600)
    return i18n.t("server.quota.line", name=name(ev["backend"]), win=win, used=f"{ev['used']:.0f}",
                  est=i18n.t("server.quota.est") if ev.get("est") else "",
                  head=(i18n.t("server.quota.head_level", level=ev["level"]) if ev["level"] else i18n.t("server.quota.head_full")),
                  pace=pace, resets=when(ev["resets"]),
                  where=where(ev["backend"], start, ev["at"], st))


# ---------------------------------------------------------------- live

def in_use() -> dict:
    """{provider: [roles]} of the roles chat / dispatch / judge."""
    out = defaultdict(list)
    with contextlib.suppress(Exception):
        from ai import store
        for role in store.ROLES:
            out[store.route(role).provider].append(role)
    return dict(out) or {"claude": ["chat", "dispatch", "judge"]}


def series_of(backend, now, st=None, quota=None) -> dict:
    """{window key: readings, oldest first} of BACKEND's current week and 5-hour window, each topped up by an estimate
 when it is old. Current = read last: an account switched away from keeps a later reset but is no longer read."""
    rows = claude_rows(quota) if backend == "claude" else codex_rows(st) if backend == "codex" else []
    by, newest = defaultdict(list), {}
    for r in rows:
        by[key(r)].append(r)
        newest[r["window"]] = key(r)
    return {k: estimate(by[k], now, rows, st) for k in newest.values() if by[k][-1]["resets"] > now - 86400}


def switch_line(backend, roles, now, st=None, quota=None) -> str:
    live = {k: s for k, s in series_of(backend, now, st, quota).items() if s[-1]["resets"] > now}
    week = [s for s in live.values() if s[-1]["window"] == "week"]
    if week:
        s = max(week, key=lambda s: s[-1]["at"])
        o = outlook(s, now)
        return i18n.t("server.quota.switch", name=name(backend), roles="/".join(roles), used=f"{o['used']:.0f}",
                      est=i18n.t("server.quota.est") if s[-1].get("est") else "", resets=when(s[-1]["resets"]),
                      read=when(s[-1]["at"]), pace=pace_text(dict(o, resets=s[-1]["resets"])),
                      after=i18n.t("server.quota.after_late" if o["used"] >= 90 else "server.quota.after"))
    day = tokens_between("codex" if backend == "codex" else "claude", now - 86400, now, st)["all"]
    return i18n.t("server.quota.blind", name=name(backend), roles="/".join(roles), day=f"{day / 1e8:.1f}",
                  where=where("codex" if backend == "codex" else "claude", now - 86400, now, st))


def tick(now=None, st=None, quota=None, codex_root=None, uses=None) -> list:
    """Lines to tell him now: a switch of backend, and each window's new level or projection."""
    now, st = now or time.time(), Path(st or state())
    with contextlib.suppress(Exception):
        codex_ingest(codex_root, now, st)
    led = _load(st / "quotawarn.json", {})
    fired, uses = led.setdefault("fired", {}), uses or in_use()
    out = []
    was = led.get("uses")
    if was is not None:
        for b in sorted(set(uses) - set(was)):
            out.append(switch_line(b, uses[b], now, st, quota))
    for b in uses:
        for k, s in series_of(b, now, st, quota).items():
            f = fired.setdefault(k, {})
            if was is not None and b not in was:          # the switch line already said where it stands
                f["levels"] = sorted({lv for lv in LEVELS + FIVE_LEVELS if s[-1]["used"] >= lv} | set(f.get("levels", [])))
                if s[-1]["window"] == "week" and outlook(s, now)["full"]:
                    f["full"] = now
                continue
            ev = judge(s, now, f)
            if ev:
                out.append(line(ev, st))
    led.update(uses=uses, fired={k: v for k, v in fired.items() if int(k.rsplit("|", 1)[1]) * 3600 > now - 86400}, at=now)
    _save(st / "quotawarn.json", led)
    return out


def status(now=None, st=None, quota=None) -> list:
    now = now or time.time()
    out = []
    for b, roles in {**{"claude": [], "codex": []}, **in_use()}.items():
        for k, s in series_of(b, now, st, quota).items():
            if s[-1]["resets"] <= now:
                continue
            o = outlook(s, now)
            out.append({"backend": b, "roles": roles, "window": s[-1]["window"], "used": o["used"], "est": bool(s[-1].get("est")),
                        "rate_per_h": o["rate"] and round(o["rate"], 2), "full": o["full"] and when(o["full"]),
                        "at_reset": round(o["at_reset"]), "resets": when(s[-1]["resets"]), "read": when(s[-1]["at"])})
        if b not in ("claude", "codex"):
            out.append({"backend": b, "roles": roles, "readable": False})
        elif not any(x["backend"] == b and x.get("window") == "five" for x in out):
            out.append({"backend": b, "roles": roles, "window": "five", "readable": False,
                        "why": "/usage prints no session row" if b == "claude" else "no 5-hour limit in the newest reading"})
    return out


# ---------------------------------------------------------------- replay

def replay(rows, since=0.0, until=None, st=None) -> list:
    """Every reading of ROWS in time order through judge, as if live at that moment. One dict per window: its events
 with how long before the window really ran out each came (out = the first reading at 100 %, or one at 95 % or more
 after which its readings stopped for GAP_S, e.g. the account was switched because it was nearly spent)."""
    until = until or time.time()
    by = defaultdict(list)
    for r in sorted(rows, key=lambda r: r["at"]):
        if since <= r["at"] <= until:
            by[key(r)].append(r)
    out = []
    for k, s in by.items():
        f, events = {}, []
        for i in range(len(s)):
            ev = judge(s[: i + 1], s[i]["at"], f)
            if ev:
                events.append(dict(ev, text=line(ev, st)))
        hit = next((r["at"] for r in s if r["used"] >= 100), None)
        last = s[-1]
        gone = next((r["at"] for i, r in enumerate(s) if r["used"] >= 95
                     and (i + 1 == len(s) or s[i + 1]["at"] - r["at"] > GAP_S)), None)
        out_at = min(x for x in (hit, gone, float("inf")) if x is not None)
        out_at = None if out_at == float("inf") else out_at
        out.append({"key": k, "backend": s[0]["backend"], "window": s[0]["window"], "resets": s[0]["resets"],
                    "first": s[0]["at"], "last": last["at"], "max": max(r["used"] for r in s), "out": out_at,
                    "out_exact": out_at == hit, "events": [dict(e, lead=(out_at - e["at"]) if out_at else None) for e in events]})
    return sorted(out, key=lambda w: w["first"])


def _day(s) -> float:
    return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=localtz.STORE).timestamp()


def main(argv) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("status", [])
    if cmd == "tick":
        print("\n".join(tick()))
    elif cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    elif cmd == "replay":
        opt = dict(zip(rest[::2], rest[1::2]))
        backend = opt.get("--backend", "all")
        codex_ingest()
        rows = (claude_rows(tail=None) if backend in ("all", "claude") else []) + (codex_rows(tail=None) if backend in ("all", "codex") else [])
        res = replay(rows, _day(opt["--since"]) if "--since" in opt else 0.0,
                     _day(opt["--until"]) + 86400 if "--until" in opt else None)
        if "--json" in rest:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        for w in res:
            if not w["events"] and w["max"] < 50:
                continue
            out_at = (when(w["out"]) + ("" if w["out_exact"] else i18n.t("server.quota.r_cut"))) if w["out"] else i18n.t("server.quota.r_none")
            print("\n== " + i18n.t("server.quota.r_head", name=name(w["backend"]), win=i18n.t(f"server.quota.window.{w['window']}"),
                                    resets=when(w["resets"]), first=when(w["first"]), last=when(w["last"]), max=f"{w['max']:.0f}", out=out_at))
            for e in w["events"]:
                lead = i18n.t("server.quota.r_lead", lead=span(e["lead"])) if e["lead"] is not None else "-"
                print(f"  {when(e['at'])}  {e['kind']:<8} {e['used']:.0f}%  {lead}\n    {e['text']}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
