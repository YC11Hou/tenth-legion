# SPDX-License-Identifier: MIT
"""Mail that answers what a matter waits for brings the matter back in the same round.

A matter can wait until a set time while the very mail it waits for already lies in the mailbox, and nobody is on it. Each round
of the keeper reads the senders and subjects of the mail that came since the last one (Mail's index, no body, no model,
nothing marked read). A mail whose sender's organisation (or address) stands in a waiting matter's title, projects or
plan ends the wait: the plan's time is now, `next` names the mail, and the planner reads it this round. A wrong match
costs one look; nothing is sent. came is the other way in: the inbox watch (core/awaited.py) read a message itself and says which matter, or which agreement
of the memory, it is what was waited for; the main session gets the step at once.
With the inbox watch switched off no mail is read here either. Codes, promotions and matters with an agent on them are left out.
Python 3.9 compatible.
"""
from __future__ import annotations

import re
import time

from core import i18n

from . import ledger

ROUNDS = 5                      # batches read in one round


def on() -> bool:
    """Read mail only while the inbox watch is on: whoever turned that off meant his mail to be left alone."""
    from core import config
    from core.main import inbox_on
    cfg = ledger.read_json(config.CONFIG_FILE, None)
    return bool(cfg) and inbox_on(cfg) and bool((cfg.get("inbox_watch") or {}).get("mail", True))


def mails(after) -> tuple:
    """(new mail items after row AFTER, the new watermark); the first look only sets the mark."""
    from core import inboxwatch
    if after is None:
        return [], inboxwatch.mail_max()
    out = []
    for _ in range(ROUNDS):
        rows = inboxwatch.mail_rows(after)
        if not rows:
            break
        after = rows[-1][0]
        out += [i for _, i in rows if i and not i.get("junk") and inboxwatch.rule(i) not in ("skip:otp", "skip:promo", "skip:self")]
    return out, after


def waits(it, now) -> bool:
    """IT stands still until a time or an event, and is no plan of his own for later."""
    if it.get("closed") or ledger.notyet(it, now) or not any(r["state"] == "open" for r in it["reqs"]):
        return False
    p, at = (it.get("plans") or [{}])[-1], ledger.now_iso(now)
    return ((it.get("next") or {}).get("until") or "") > at or p.get("action") == "wait" and (p.get("until") or "") > at


def names(it, jobs, mail) -> str:
    """The word of MAIL's sender that matter IT is about, "" when it is another matter's."""
    import echo
    p, nx = (it.get("plans") or [{}])[-1], it.get("next") or {}
    text = " ".join(str(x or "") for x in (it["title"], nx.get("what"), p.get("method"), p.get("text"), *(j["project"] for j in jobs))).lower()
    addr = (mail.get("address") or "").lower()
    for w in (addr, echo.org(mail)):
        if w and re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text):
            return w
    return ""


def look(d, every, now, read=mails) -> list:
    """Bring back every waiting matter a new mail is about; returns their ids."""
    from . import view
    if read is mails and not on():
        return []
    was = ledger.meta().get("mail_at")
    new, at = read(was)
    if at != was:
        ledger.edit_meta(lambda m: m.update(mail_at=at))
    out = []
    for it in every if new else []:
        if not waits(it, now):
            continue
        jobs = view.leaves(d, it)
        mail = next((m for m in reversed(new) if names(it, jobs, m)), None)
        if not mail or any(j["status"] in d.LIVE for j in jobs):
            continue
        what = i18n.t("server.overseer.mail_came", sender=ledger._clip(mail["sender"], 40), subject=ledger._clip(mail["subject"], 60))

        def go(x, what=what):
            x["next"] = {"who": "tenthlegion", "what": ledger._clip(what, 120)}
            if (x.get("plans") or [{}])[-1].get("action") == "wait":
                x["plans"][-1]["until"] = ledger.now_iso(now)
        ledger.update(it["id"], go, f"{mail['key']} came: the wait is over")
        for project in {j["project"] for j in jobs}:
            d.pending.supersede(d.STATE, project, [j["id"] for j in jobs], [names(it, jobs, mail)], by=mail["key"], why=what)
        out.append(it["id"])
    return out


def came(hit, mail, now=None) -> bool:
    """MAIL is what matter HIT["key"] waited for, or what an agreement of the memory names (then a matter is opened for what is
 left to do): AI Legion's own step now, run by the keeper. False when an agent is on it or it no longer waits."""
    import dispatch as d

    from . import keeper, planner, view
    now = now or time.time()
    what = i18n.t("server.overseer.mail_came", sender=ledger._clip(mail.get("sender"), 40), subject=ledger._clip(mail.get("subject") or mail.get("text"), 60))
    step = i18n.t("prompts.overseer.wake_came", what=what, mail=mail["key"], agreed=hit["title"], do=hit.get("do") or "-", given="\n".join(hit.get("give") or []) or "-")
    if hit["kind"] == "ledger":
        it = ledger.load(hit["key"])
        if not waits(it, now) or any(j["status"] in d.LIVE for j in view.leaves(d, it)):
            return False
    else:
        it = ledger.new(hit["title"], [], [hit["do"]], why=f"{mail['key']} came: agreed in the memory")
    planner.record(it, "own", i18n.t("server.overseer.came_method"), step, [r["n"] for r in it["reqs"] if r["state"] == "open"], what,
                   {"who": "tenthlegion", "what": ledger._clip(what, 120)}, wake="came", at=ledger.now_iso(now))
    keeper.poke()
    return True
