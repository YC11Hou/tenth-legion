#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Did the phone's drawer show the agents that were there? Read only: the receipts his phone left (tenthlegion/web/agentlog.py),
each set against the server's list and the processes read as the receipt came in.

 python3 tenthlegion/tools/agentlist_check.py [--device ID] [--since "YYYY-MM-DD HH:MM"] [--last N] [--raw]

A receipt is right when its ids are the server's, none missing, none extra, every state the same, and it never says none is
running while the server has one. One that reached the server late (the phone was cut off) or crossed a change on its way is
set against the last list that had been sent to that phone. Exit 0: a receipt of an open drawer with agents in it is right and none is wrong; 1: one is wrong;
3: no receipt of an open drawer with agents yet, so nothing is shown either way.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home  # noqa: E402

LATE_S = 5


def read(root, device="", since=""):
    out = []
    for p in sorted(Path(root).glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if (not device or x.get("device") == device) and x.get("at", "") >= since:
                out.append(x)
    return out


def fits(state, stat):
    """Whether a claude process in STAT ("" = none) is what STATE says."""
    return bool(stat) and "T" not in stat if state == "doing" else not stat or "T" in stat if state == "paused" else not stat


def judge(rec, sent):
    """{"ok", "why", "against", "rows": [[id, shown, server, process, same]]} of one receipt; SENT = that phone's `sent` lines."""
    before = [s["agents"] for s in sent if s["at"] <= rec["shown_at"]][-1:]
    now = rec.get("server") if rec["ago"] <= LATE_S else None
    sides = [("server", x) for x in [now] if x is not None] + [("sent", x) for x in before]
    if not sides:
        return {"ok": None, "why": "nothing to compare with", "against": "", "rows": [[j, s, "", "", None] for j, s in rec["agents"]]}
    shown = dict(rec["agents"])
    name, want = next(((n, w) for n, w in sides if dict(w) == shown), sides[0])
    want, why = dict(want), []
    if rec["note"] == "none" and want:
        why.append("says none is running while there are")
    if rec["note"] not in ("loading", "lost"):      # those two say they have no list
        why += [f"missing {j}" for j in want if j not in shown] + [f"extra {j}" for j in shown if j not in want]
        why += [f"{j} shown {shown[j]}, is {want[j]}" for j in want if j in shown and shown[j] != want[j]]
    if len(shown) != len(rec["agents"]):
        why.append("an agent listed twice")
    procs = rec.get("procs") or {} if name == "server" else {}
    rows = [[j, shown.get(j, ""), want.get(j, ""), procs.get(j) if j in procs else None, shown.get(j) == want.get(j)] for j in dict.fromkeys([*shown, *want])]
    return {"ok": not why, "why": "; ".join(why), "against": name, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="")
    ap.add_argument("--since", default="", help="record clock")
    ap.add_argument("--last", type=int, default=5)
    ap.add_argument("--raw", action="store_true", help="the receipts' own lines as well")
    ap.add_argument("--dir", type=Path, default=home.state("agentlist"))
    a = ap.parse_args()
    lines = read(a.dir, a.device, a.since.replace(" ", "T"))
    shown, good, bad = [x for x in lines if x["kind"] == "shown"], 0, 0
    sent = {}
    for x in lines:
        if x["kind"] == "sent":
            sent.setdefault(x["device"], []).append(x)
    judged = [(x, judge(x, sent.get(x["device"], []))) for x in shown]
    bad = sum(j["ok"] is False for _, j in judged)
    good = sum(j["ok"] is True and x["open"] and bool(x["agents"]) and j["against"] == "server" for x, j in judged)
    for x, j in judged[-a.last:]:
        word = {True: "RIGHT", False: "WRONG", None: "NOT COMPARED"}[j["ok"]]
        print(f"\n{x['shown_at']} device {x['device']}, drawer {'open' if x['open'] else 'closed'}, {len(x['agents'])} agents{', note: ' + x['note'] if x['note'] else ''}"
              f" -> {word}{' (' + j['why'] + ')' if j['why'] else ''}{', against ' + {'server': 'the server at that moment', 'sent': 'the last list sent to it'}[j['against']] if j['against'] else ''}")
        if j["rows"]:
            print("| agent | on the phone | server | process | same |\n|---|---|---|---|---|")
        for jid, s, w, p, same in j["rows"]:
            proc = "not read" if p is None else (p or "none") + ("" if fits(w, p) else " (does not fit)")
            print(f"| {jid} | {s or '-'} | {w or '-'} | {proc} | {'yes' if same else 'NO'} |")
        if a.raw:
            print(json.dumps(x, ensure_ascii=False))
    print(f"\nlists sent {len(lines) - len(shown)}, receipts {len(shown)}: wrong {bad}; open drawer with agents, same as the server at that moment {good}."
          + ("" if good or bad else " NOT PROVEN: no receipt of an open drawer with agents yet."))
    return 1 if bad else 0 if good else 3


if __name__ == "__main__":
    sys.exit(main())
