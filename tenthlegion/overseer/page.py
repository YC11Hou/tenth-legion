# SPDX-License-Identifier: MIT
"""The ledger for the web page (GET /api/overseer, js/overseer.js): the generated index plus one matter's details on
demand. Read only; runs in the web server's worker thread."""
from __future__ import annotations

from core import i18n, localtz

from . import ledger, planner, view

GROUPS = (("him", ("him",)), ("stuck", ("broken", "frozen", "idle")), ("verify", ("verify", "check")),
          ("doing", ("doing",)), ("paused", ("paused",)), ("wait", ("wait",)), ("notyet", ("notyet",)), ("done", ("done",)))


def index() -> dict:
    """Every matter not archived, grouped in the order he needs them; a matter partly waiting for him is in `him` too."""
    idx = ledger.read_json(ledger.home() / "index.json") or {"rows": [], "at": ""}
    out = []
    for key, states in GROUPS:
        rows = [dict(r, label=view.label(r["status"]), who_label=i18n.t(f"server.overseer.who_{r['who'] or 'none'}"))
                for r in idx["rows"] if r["status"] in states]
        if key == "done":
            rows.sort(key=lambda r: (r.get("closed") or {}).get("at") or r["updated"], reverse=True)
        out.append({"key": key, "rows": rows})
    n = view.tally(idx["rows"])                     # the same count as the head line and MAINLINES
    return {"at": idx["at"], "abbr": localtz.abbr(), "groups": out, "open": n["open"], "his": n["his"], "inner": n["inner"], "backlog": n["backlog"]}


def matter(mid) -> dict:
    """One matter: his words, each requirement with its state and proof, why it counts as closed."""
    it = ledger.load(mid)
    reqs = [{"text": q["text"], "state": q["state"], "label": i18n.t("server.overseer.req_" + q["state"]),
             "proof": {k: (q.get("proof") or {}).get(k) for k in ("at", "how", "result", "asked", "shown")} if q.get("proof") else None}
            for q in it["reqs"]]
    plans = [{"at": p["at"], "act": i18n.t("server.overseer.act_" + p["action"]), "method": p["method"], "job": p.get("job") or "",
              "back": p.get("back") or "", "moved": planner.moved(it, p)} for p in reversed(it.get("plans") or [])]
    return {"id": it["id"], "plans": plans, "title": it["title"], "said": [{"at": s["at"], "words": s["words"]} for s in it["said"]], "reqs": reqs,
            "jobs": it["jobs"], "closed": it.get("closed"), "next": it.get("next")}
