#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""AI Legion's own hands on the ledger of what the user handed over (overseer/ledger.py).

 cli.py list [--all] the index, one line per matter
 cli.py show ID one matter in full: his words, requirements, proofs, dispatch chain
 cli.py find WORD... old and archived matters too
 cli.py check ID read the real results now (probes) and print the matter
 cli.py add --title T [--msg ID]... --req R... [--job J]... [--due "YYYY-MM-DDTHH:MM:SS"]
 cli.py more ID [--msg ID]... [--req R]... [--void N]... [--job J]... a supplement or correction
 cli.py unlink ID JOB "WHY" a job that is none of this matter: off it for good, what it proved is judged again
 cli.py req ID N met|open|him|claimed|void [--how H --result R --ref REF --asked HIS_WORDS --shown WHAT_IT_SHOWS]
 cli.py next ID tenthlegion|agent|him|none "WHAT"
 cli.py next ID notyet "WHAT" [--until "YYYY-MM-DD[ HH:MM]"] [--key WORD]... not started: his own future plan, waits
 until he schedules it (a Timeline row naming it), says to start, or UNTIL
 cli.py watch ID N --fix COMMIT --sign RELAPSE --read WHAT [--days D] [--script NAME.py] the fix is live, only days are
 missing: looked at in the background, holds nothing open, open again when it comes back
 cli.py again ID N... --why WHAT a settled requirement came back: open again
 cli.py same ID N INTO "WHY" requirement N asks what INTO asks: one of them is worked on
 cli.py close ID "WHY" | reopen ID "WHY" | merge ID INTO
 cli.py liked|disliked ID IMAGE --words HIS_WORDS the version he approved / turned down, held beside later drafts
 cli.py judged CID pass|back --why WHAT_YOU_SAW [--same PART...] your own verdict on a waiting picture (the day's looks are used up)
 cli.py promises [--all] what he was told he would get and when, sent or still open
 cli.py looks checkpoints of visual work: every verdict, looks and tokens a day
 cli.py tick one keeper round now, printing the lines instead of sending them
 cli.py seed FILE opening entries (once, into an empty ledger)

REF is commit:HASH[@REPO] | msg:ID | file:PATH | url:https://... | cmd:COMMAND | job:ID; `met` is refused when code
cannot find it. That a file, commit or page exists is `claimed` (produced, to be checked); for `met` open it, compare it
with the way and form he asked for, and give both: --asked (his words, verbatim) and --shown (what you saw). A matter closes only when every requirement is met,
void or watched.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (str(HERE.parent / "dispatch"), str(HERE.parent)):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE]
import dispatch  # noqa: E402
from overseer import keeper, ledger, looks, promises, view  # noqa: E402


def said(ids) -> list:
    out = []
    for m in ids or []:
        row = ledger.message(m)
        if not row:
            raise ledger.LedgerError(f"no message {m} in the conversation logs")
        out.append(ledger.said_row(row["id"], row["ts"], row["text"]))
    return out


def seed(path) -> str:
    """Opening entries: {matters: [{title, created, said, reqs, jobs, next, closed}]}; every rule of ledger.new holds."""
    if ledger.live_ids():
        raise ledger.LedgerError("the ledger is not empty")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    n, last = 0, ""
    for x in sorted(data["matters"], key=lambda x: x["created"]):
        rows = [ledger.said_row(s["msg"], s["at"], s["words"]) for s in x["said"]]
        for r in x["reqs"]:
            p = r.get("proof") or {}
            if r["state"] == "met" and not ledger.ref_ok(p.get("ref")):
                print(f"  {x['title']}: proof not found ({p.get('ref')}), kept as claimed")
                r["state"] = "claimed"
            elif r["state"] == "met" and not ledger.opened(p):
                print(f"  {x['title']} / {r['text']}: only known to exist, kept as claimed")
                r["state"] = "claimed"
        closed = x.get("closed") if all(r["state"] in ledger.SETTLED for r in x["reqs"]) else None
        it = ledger.new(x["title"], rows, x["reqs"], x.get("jobs") or [], x["created"], x.get("next"), x.get("due"), closed,
                        why="opening entry")
        ended = [j["id"] for j in view.leaves(dispatch, it) if j["status"] not in dispatch.LIVE]
        keeper.act(it["id"], judged=ended, told={"done@" + closed["at"][:16] if closed else "late": ledger.now_iso()})
        n, last = n + 1, max([last] + [s["at"] for s in rows])
    last = max([last] + [m.get("at") or "" for m in data.get("not_matters") or []])
    jobs = max([j["created"] for j in dispatch.all_jobs() if j["id"] in {i for x in data["matters"] for i in x.get("jobs") or []}] or [last])
    ledger.edit_meta(lambda m: m.update(seen=last, jobs_seen=jobs))
    return f"{n} matters, messages seen up to {last}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("list"); q.add_argument("--all", action="store_true")
    for name in ("show", "check"):
        sub.add_parser(name).add_argument("id")
    sub.add_parser("find").add_argument("words", nargs="+")
    q = sub.add_parser("add"); q.add_argument("--title", required=True); q.add_argument("--due")
    q2 = sub.add_parser("more"); q2.add_argument("id"); q2.add_argument("--void", action="append", type=int, default=[])
    for x in (q, q2):
        for flag in ("--msg", "--req", "--job"):
            x.add_argument(flag, action="append", default=[])
    q = sub.add_parser("req"); q.add_argument("id"); q.add_argument("n", type=int)
    q.add_argument("state", choices=[s for s in ledger.STATES if s != "watch"])
    for flag in ("--how", "--result", "--ref", "--asked", "--shown"):
        q.add_argument(flag, default="")
    q = sub.add_parser("next"); q.add_argument("id"); q.add_argument("who", choices=("tenthlegion", "agent", "him", "none", ledger.NOTYET)); q.add_argument("what", nargs="?", default="")
    q.add_argument("--until", default=""); q.add_argument("--key", action="append", default=[])
    for name in ("close", "reopen"):
        q = sub.add_parser(name); q.add_argument("id"); q.add_argument("why")
    q = sub.add_parser("inner"); q.add_argument("id"); q.add_argument("on", choices=("on", "off")); q.add_argument("why")
    q = sub.add_parser("measure"); q.add_argument("id"); q.add_argument("n", type=int); q.add_argument("text")
    q = sub.add_parser("watch"); q.add_argument("id"); q.add_argument("n", type=int); q.add_argument("--days", type=float, default=ledger.WATCH_D); q.add_argument("--script", default="")
    for flag in ("--fix", "--sign", "--read"):
        q.add_argument(flag, required=True)
    q = sub.add_parser("again"); q.add_argument("id"); q.add_argument("n", type=int, nargs="+"); q.add_argument("--why", required=True)
    q = sub.add_parser("same"); q.add_argument("id"); q.add_argument("n", type=int); q.add_argument("into", type=int); q.add_argument("why")
    q = sub.add_parser("unlink"); q.add_argument("id"); q.add_argument("job"); q.add_argument("why")
    q = sub.add_parser("merge"); q.add_argument("id"); q.add_argument("into")
    for name in ("liked", "disliked"):
        q = sub.add_parser(name); q.add_argument("id"); q.add_argument("image"); q.add_argument("--words", required=True)
    sub.add_parser("looks")
    sub.add_parser("promises").add_argument("--all", action="store_true")
    q = sub.add_parser("judged"); q.add_argument("id"); q.add_argument("verdict", choices=("pass", "back")); q.add_argument("--why", required=True)
    q.add_argument("--same", nargs="+", default=[], choices=looks.PARTS)
    sub.add_parser("tick")
    sub.add_parser("seed").add_argument("file")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "find":
            print("\n".join(f"{r['id']} {r['created'][:10]} {r['title']}" + (f" [closed {r['closed']['at'][:10]}]" if r.get("closed") else "")
                            for r in ledger.find(a.words)) or "nothing found")
            return 0
        if a.cmd == "looks":
            print(looks.stats(dispatch) + "\n\n" + dispatch.checkpoint.show())
            return 0
        if a.cmd == "promises":
            print(promises.text(a.all))
            return 0
        if a.cmd == "judged":
            r = looks.judged(dispatch, a.id, a.verdict, a.why, a.same)
            print(f"{r['id']} -> {r['state']}")
            return 0
        if a.cmd in ("liked", "disliked"):
            r = looks.keep_ref(dispatch, a.id, a.image, a.cmd, a.words)
            print(f"{a.cmd}: {r['image']} ({r['at'][:16]})")
            return 0
        if a.cmd == "add":
            it = ledger.new(a.title, said(a.msg), a.req, a.job, due=a.due)
        elif a.cmd == "more":
            it = ledger.add_said(a.id, said(a.msg), a.req, a.void)
            for j in a.job:
                it = ledger.add_job(a.id, j, by_hand=True)
        elif a.cmd == "req":
            it = ledger.set_req(a.id, a.n, a.state, a.how, a.result, a.ref, asked=a.asked, shown=a.shown)
        elif a.cmd == "next" and a.who == ledger.NOTYET:
            if not a.what.strip():
                raise ledger.LedgerError("next ID notyet needs WHAT: what waits for his schedule")
            until = ledger.until_iso(a.until)
            it = ledger.update(a.id, lambda x: x.update(next=ledger.not_yet(a.what, until, len(x["said"]), a.key)),
                               f"not started: waits for his schedule{' until ' + until if until else ''}", wake=True)
        elif a.cmd == "next":
            if a.key or a.until and a.who != "tenthlegion":
                raise ledger.LedgerError("--key goes with notyet only, --until with notyet or tenthlegion")
            until = ledger.wait_until(a.until, a.what)
            it = ledger.update(a.id, lambda x: x.update(next=None if a.who == "none" else dict({"who": a.who, "what": ledger._clip(a.what, 80)}, **({"until": until} if until else {}))), wake=True)
        elif a.cmd == "inner":
            it = ledger.inner(a.id, a.on == "on", a.why)
        elif a.cmd == "measure":
            it = ledger.measure(a.id, a.n, a.text)
        elif a.cmd == "watch":
            it = ledger.watch(a.id, a.n, a.fix, a.sign, a.read, a.days, a.script)
        elif a.cmd == "again":
            it = ledger.recur(a.id, a.n, a.why)
        elif a.cmd == "same":
            it = ledger.fold(a.id, a.n, a.into, a.why)
        elif a.cmd == "close":
            it = ledger.close(a.id, a.why)
            keeper.tell(a.id, "done@" + it["closed"]["at"][:16], None)      # AI Legion closed it in a turn: it says so itself
        elif a.cmd == "reopen":
            it = ledger.reopen(a.id, a.why)
        elif a.cmd == "unlink":
            chains = {r: view.chain_ids(dispatch, r) for r in ledger.load(a.id)["jobs"]}
            root = a.job if a.job in chains else next((r for r, ids in chains.items() if a.job in ids), a.job)
            it, lost = ledger.unlink(a.id, root, a.why, chains.get(root) or ())
            print(f"{root} is off {a.id}; requirements that rested on it: {', '.join(map(str, lost)) or 'none'}\n")
        elif a.cmd == "merge":
            it = ledger.merge(a.id, a.into)
        elif a.cmd == "seed":
            print(seed(a.file))
        elif a.cmd == "tick":
            print("\n".join(t for _, t in keeper.tick(dispatch)) or "nothing to say")
        elif a.cmd == "check":
            keeper.probe_reqs(ledger.load(a.id), ledger.time.time(), force=True)
        idx = view.index(dispatch, dispatch.governor.process_table(envs=False))
        if a.cmd in ("show", "check"):
            print(view.detail(dispatch, a.id))
        elif a.cmd in ("list", "tick", "seed"):
            print(view.text(idx, 10 ** 6, closed=getattr(a, "all", False)))
        else:
            print(view.detail(dispatch, it["id"]))
        return 0
    except (ledger.LedgerError, OSError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
