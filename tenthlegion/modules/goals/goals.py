#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Goals: everything the page, the assistant and the hourly check say about a period is worked out here, once.

 goals.py data on stdin -> the view as JSON; with {"action": "close", "args": {...}} -> {"ops": [...]} or {"error": text}
 goals.py due data on stdin -> says once that the period is over

A goal judged by days, hours or times counts finished Timeline entries that hold one of its words (hours: paused ones too),
without those the user took out, plus what was logged by hand. Both count only on the days of the period. Python 3.9, standard
library only.
"""
import calendar
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

AUTO = ("days", "hours", "times")
COPIED = ("name", "judge", "target", "match", "unit", "words")
PROOF = 7800


def words():
    try:
        return json.loads((Path(__file__).parent / "texts" / f"{os.environ.get('MODULE_LANG')}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def t(text, **kw):
    return words().get(text, text).format(**kw)


def last_day(start, length, unit):
    """The last day of a period; one counted in months ends the day before the same date, or the month's last day."""
    if unit != "month":
        return start + timedelta(days=length * (7 if unit == "week" else 1) - 1)
    y, m = divmod(start.year * 12 + start.month - 1 + length, 12)
    return date(y, m + 1, min(start.day, calendar.monthrange(y, m + 1)[1])) - timedelta(days=1)


def pattern(match):
    """The words of a goal: whole words with their usual endings in a script with spaces, anywhere in one without."""
    out = []
    for w in filter(None, (x.strip() for x in re.split(r"[,;\n\uff0c\uff1b\u3001]", match or ""))):
        rx = r"\s+".join(map(re.escape, w.split()))
        if re.match(r"[a-z0-9]", w, re.I):
            rx = r"(?<![a-z0-9])" + rx
        if re.search(r"[a-z]$", w, re.I):
            rx += rf"(?:{w[-1]}?(?:ing|ed|er)|e?s)?(?![a-z0-9])"
        elif w[-1].isascii() and w[-1].isdigit():
            rx += r"(?![a-z0-9])"
        out.append(rx)
    return re.compile("|".join(out) or r"(?!)", re.I)


def tidy(n):
    n = round(n, 2)
    return int(n) if n == int(n) else n


def standing(g, d, first, last):
    """How goal G stands on the entries from FIRST to LAST: {value, met, rows, log}."""
    mine = [{**x, "day": x.get("day") or x["at"][:10]} for x in d["lists"].get("log", []) if x["goal"] == g["id"]]
    log = [x for x in mine if first <= x["day"] <= last]
    added = sum(x.get("amount", 0) for x in log)
    rows, value = [], None
    if g["judge"] in AUTO:
        rx, states = pattern(g.get("match")), ("done", "paused") if g["judge"] == "hours" else ("done",)
        gone = {(x["day"], x["name"]): x["id"] for x in d["lists"].get("out", []) if x["goal"] == g["id"]}
        for r in d.get("timeline", []):
            if first <= r["day"] <= last and r["state"] in states and rx.search(r["name"]) and (g["judge"] != "hours" or r["minutes"]):
                rows.append({"day": r["day"], "name": r["name"], "minutes": r["minutes"], "out": gone.get((r["day"], r["name"]))})
        rows.sort(key=lambda r: r["day"], reverse=True)
        counted = [r for r in rows if not r["out"]]
        if g["judge"] == "days":
            value = len({r["day"] for r in counted} | {x["day"] for x in log})
        elif g["judge"] == "hours":
            value = sum(r["minutes"] for r in counted) / 60 + added
        else:
            value = len(counted) + sum(x.get("amount", 1) for x in log)
    elif g["judge"] == "number":
        value = added
    met = value + 1e-9 >= g["target"] if value is not None else g.get("done") is True
    return {"value": None if value is None else tidy(value), "met": met, "rows": rows, "log": [x if x in log else {**x, "outside": True} for x in mine[::-1]]}


def shown(g, how):
    return {**{k: g[k] for k in ("id", *COPIED) if k in g}, **how}


def earlier(p, d):
    """A closed period as it was closed; one closed before results were kept is worked out from its log."""
    out = []
    for g in d["lists"]["goals"]:
        if g.get("period") != p["number"]:
            continue
        how = standing({**g, "match": ""}, d, p["start"], p["end"])
        how["log"] = [x for x in how["log"] if "outside" not in x]
        if "reached" in g:
            kept = json.loads(g.get("proof") or "{}")
            how.update(met=g["reached"], value=g.get("value"), rows=[dict(zip(("day", "minutes", "name"), r), out=None) for r in kept.get("rows", [])], more=kept.get("more", 0))
        out.append(shown(g, how))
    return {"number": p["number"], "start": p["start"], "end": p["end"], "reached": sum(g["met"] for g in out), "goals": out}


def view(d):
    s = d["setup"]
    if not s:
        return {"period": None}
    start, today = date.fromisoformat(s["start"]), date.fromisoformat(d["today"])
    end, past = last_day(start, s["length"], s["unit"]), d["lists"]["earlier"]
    goals = [shown(g, standing(g, d, s["start"], end.isoformat())) for g in d["lists"]["goals"] if not g.get("period")]
    days = (end - start).days + 1
    follows = (end if today > end else max(today, start)) + timedelta(days=1)
    if last_day(follows, s["length"], s["unit"]) < today:      # away for longer than a period: start afresh today
        follows = today
    return {"period": {"number": len(past) + 1, "start": s["start"], "end": end.isoformat(), "days": days, "day": (today - start).days + 1,
                       "left": max(0, (end - today).days), "state": "waiting" if today < start else "over" if today > end else "running"},
            "goals": goals, "reached": sum(g["met"] for g in goals), "full": s["limit"] == "some" and len(goals) >= s["most"],
            "next": follows.isoformat(),
            "earlier": [earlier(p, d) for p in reversed(past)]}


def proof(rows):
    kept = [[r["day"], r["minutes"], r["name"]] for r in rows if not r["out"]]
    n = len(kept)
    while True:
        text = json.dumps({"rows": kept, "more": n - len(kept)}, ensure_ascii=False)
        if len(text) <= PROOF:
            return text
        kept = kept[: len(kept) * 9 // 10]


def close(d, a):
    """Close the current period with the results as the user leaves them and open the next one."""
    v, s = view(d), d["setup"]
    if not s:
        return {"error": t("Set up the period first")}
    p, ids = v["period"], lambda k: {x.strip() for x in str(a.get(k) or "").split(",") if x.strip()}
    if str(a.get("period")) != str(p["number"]):
        return {"error": t("This period has been closed already")}
    start, carry = str(a.get("next") or v["next"]), ids("carry")
    try:
        first = date.fromisoformat(start)
    except ValueError:
        return {"error": t("The first day must be a date like 2026-01-31")}
    if start <= p["start"]:
        return {"error": t("The next period must start after {day}", day=p["start"])}
    last = min(p["end"], (first - timedelta(days=1)).isoformat())
    results = [{**g, **standing(g, d, p["start"], last)} for g in v["goals"]]      # an early end: only the days before the next one
    reached = ids("reached") if "reached" in a else {g["id"] for g in results if g["met"]}
    odd = (carry | reached) - {g["id"] for g in v["goals"]}
    if odd:
        return {"error": t("There is no such goal in this period: {ids}", ids=", ".join(sorted(odd)))}
    if s["limit"] == "some" and len(carry) > s["most"]:
        return {"error": t("You set at most {n} at a time", n=s["most"])}
    ops = [{"op": "add", "list": "earlier", "item": {"number": p["number"], "start": p["start"], "end": last}}]
    for g in results:
        item = {"period": p["number"], "reached": g["id"] in reached, "proof": proof(g["rows"])}
        ops.append({"op": "change", "list": "goals", "id": g["id"], "item": item if g["value"] is None else {**item, "value": g["value"]}})
    ops += [{"op": "remove", "list": "out", "id": x["id"]} for x in d["lists"].get("out", [])]
    ops += [{"op": "add", "list": "goals", "item": {k: g[k] for k in COPIED if k in g}} for g in v["goals"] if g["id"] in carry]
    return {"ops": ops + [{"op": "setup", "item": {**s, "start": start}}]}


def due(d):
    """Once per period, after its last day, when there was a goal in it."""
    v = view(d)
    if not v["period"] or v["period"]["state"] != "over" or not v["goals"] or any(x["number"] == v["period"]["number"] for x in d["lists"].get("told", [])):
        return ""
    say = t("The period from {start} to {end} is over: {n} of {all} goals reached. Look at the results, change what is wrong and start the next one.",
            start=v["period"]["start"], end=v["period"]["end"], n=v["reached"], all=len(v["goals"]))
    return {"say": say, "ops": [{"op": "add", "list": "told", "item": {"number": v["period"]["number"]}}]}


def main():
    d = json.load(sys.stdin)
    out = due(d) if sys.argv[1:] == ["due"] else view(d) if "action" not in d else close(d, d["args"]) if d["action"] == "close" else {}
    if out or sys.argv[1:] != ["due"]:
        print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
