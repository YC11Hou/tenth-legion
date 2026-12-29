# SPDX-License-Identifier: MIT
"""A next step the facts have overtaken is rewritten in the round that sees it (M0102, 2026-12-29: two matters still said
"to be reviewed" with their commits live, a third still waited for the owner's own step hours after he had done it).

1. landed: the step hands in, reviews or ships a commit, and every commit it names (none: those the open requirements stand
 on) runs live already. The held steps of its jobs that say the same are closed with it (dispatch/pending.py).
2. he_did: the step, or a requirement marked his, waits for his payment, login, signature or face check, and he said on this
 very matter, after it was written, that he did it. What he said is no proof of the result: the new step checks that first.
Rules only, no model call; the planner decides what follows in the same round, since nothing waits any more.
Python 3.9 compatible.
"""
from __future__ import annotations

import re

from core import i18n
from . import ledger

SHA = re.compile(r"(?<![0-9A-Za-z-])(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,40}(?![0-9A-Za-z-])")
HAND_IN = re.compile(i18n.heard("patterns.overseer.hand_in"), re.I)
IS_LIVE = re.compile(i18n.heard("patterns.overseer.is_live"), re.I)
HIS_TURN = re.compile(i18n.heard("patterns.overseer.his_turn"), re.I)
HIS_DONE = re.compile(i18n.heard("patterns.overseer.his_done"), re.I)
KINDS = {k: re.compile(i18n.heard(f"patterns.overseer.his_{k}"), re.I) for k in ("pay", "login", "sign", "face")}
_live = set()                   # commits seen live: what is live stays so


def live(sha) -> bool:
    if sha not in _live and ledger.live(sha):
        _live.add(sha)
    return sha in _live


def landed(it, text) -> str:
    """The commits TEXT wants reviewed or shipped when all of them are live, '' otherwise."""
    if not HAND_IN.search(text or "") or IS_LIVE.search(text):
        return ""
    named = SHA.findall(text) or [h for r in it["reqs"] if r["state"] in ("open", "claimed") and (r.get("proof") or {}).get("ref", "").startswith("commit:")
                                  for h in [r["proof"]["ref"][7:]] if "@" not in h and HAND_IN.search(r["proof"].get("result") or "")]
    return ", ".join(dict.fromkeys(h[:8] for h in named)) if named and all(live(h) for h in named) else ""


def kinds(text) -> set:
    return {k for k, p in KINDS.items() if p.search(text or "")}


def he_did(it, text, since) -> dict:
    """{at, words}: his sentence on IT, said after SINCE, that he did the step TEXT; {} when there is none, or when it is about
 something the step does not name. One without a kind of its own counts when it names nothing else."""
    import livecheck            # dispatch/, on sys.path once the service or the CLI runs
    want = kinds(text)
    for s in reversed(it.get("said") or []) if want else ():
        if s["at"] <= since:
            break
        for part in livecheck.sentences(s["words"]):
            asked = s["words"][s["words"].find(part) + len(part):].lstrip()[:1] in ("?", "\uff1f")
            other = livecheck.names_else(livecheck.clause(s["words"], part), text)
            if livecheck.his_done(part) and not asked and (kinds(part) & want or not kinds(part)) and len(other) < 2:
                return {"at": s["at"], "words": part}
    return {}


def written(it) -> str:
    """When the next step of IT was written: its own stamp, else the end of the last plan."""
    p = (it.get("plans") or [{}])[-1]
    return (it.get("next") or {}).get("at") or p.get("ran") or p.get("at") or it["created"]


def look(d, it, jobs) -> dict:
    """IT with an overtaken next step rewritten, its wait ended; IT itself when the step still stands."""
    if it.get("closed") or (it.get("next") or {}).get("who") == ledger.NOTYET:
        return it
    ids = {j["id"] for j in jobs}
    for p in d.pending.items(d.STATE, ("open",)):
        sha = landed(dict(it, reqs=[]), p.get("step")) if ids & set([p["job"]] + list(p.get("from_jobs") or [])) else ""
        if sha:
            d.pending.hand_on(d.STATE, [p], f"overseer {it['id']}: {sha} is live")
    nx = it.get("next") or {}
    text, on = nx.get("what") or "", any(j["status"] in d.LIVE for j in jobs)
    asks = nx.get("who") == "him" or HIS_TURN.search(text) and not HIS_DONE.search(text)       # a step of ours may name what he did
    sha, did = landed(it, text), he_did(it, text, written(it)) if asks else {}
    his = [(r["n"], h) for r in it["reqs"] if r["state"] == "him"
           for h in [he_did(it, f"{r['text']}\n{(r.get('proof') or {}).get('result') or ''}", (r.get("proof") or {}).get("at") or it["created"])] if h]
    for n, h in his:
        ledger.set_req(it["id"], n, "open", i18n.t("server.overseer.by_words"), f"\u300c{h['words'][:80]}\u300d")
    did = did or (his[0][1] if his and nx.get("who") == "him" else {})
    if not (sha or did):
        return ledger.load(it["id"]) if his else it
    left = next((r["text"] for r in ledger.load(it["id"])["reqs"] if r["state"] in ("open", "claimed")), it["title"])
    what = i18n.t("server.overseer.now_live", sha=sha, left=left) if sha else i18n.t(
        "server.overseer.now_done", at=did["at"][5:16].replace("T", " "), words=did["words"], left=left)

    def go(x):
        x["next"] = {"who": "agent" if on else "tenthlegion", "what": ledger._clip(what, 120)}
        last = (x.get("plans") or [{}])[-1]
        if last.get("action") == "wait":
            last["until"] = ledger.now_iso()
    why = f"{sha} is live" if sha else f"he did it: {did['words'][:60]}"
    return ledger.update(it["id"], go, f"next step overtaken ({why}), was: {text[:80]}")
