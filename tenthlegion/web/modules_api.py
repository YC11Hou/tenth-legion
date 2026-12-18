# SPDX-License-Identifier: MIT
"""Routes of the user's own modules (core/modules.py). The app fetches a module's page as text and shows it in a sandboxed
frame, so no module file is ever served under this origin; the frame reaches its data only through the app (js/modules.js).

 GET /api/modules every module and sample as settings show them
 POST /api/modules {op: enable, id, pin} | {op: disable, id} | {op: order, ids} -> the list again
 GET /api/modules/<id> its page, setup questions and data (?data: the data alone)
 POST /api/modules/<id> {ops: [...]} on its data, or {act, args} for its program -> the data | {problem: text} what its page reported ('' = it opened)
"""
from __future__ import annotations

import logging

from aiohttp import web

from core import i18n, modules

log = logging.getLogger("tenthlegion.modules")


def guarded(fn, default):
    try:
        return fn()
    except Exception:       # sign-in and the event stream never depend on a module folder
        log.exception("modules not read")
        return default


def some() -> bool:
    """Without a module nothing here costs a worker thread."""
    return modules.some()


def boot() -> dict:
    """What the first answer of a page load carries: {} while there is no module."""
    rows = guarded(modules.installed, [])
    return {"modules": [modules.public(r) for r in rows], "mods": modules.stamp(rows)} if rows else {}


def stamp() -> dict:
    s = guarded(modules.stamp, "")
    return {"mods": s} if s else {}


def listed() -> dict:
    rows = modules.installed()
    return {"items": [modules.public(r) for r in rows], "samples": [modules.public(r) for r in modules.samples([r["id"] for r in rows])], "mods": modules.stamp(rows)}


def change(b) -> dict:
    op = b.get("op")
    if op == "enable":
        modules.enable(b.get("id"), b.get("pin") or "")
    elif op == "disable":
        modules.disable(b.get("id"))
    elif op == "order":
        modules.arrange(b.get("ids"))
    else:
        raise ValueError(i18n.t("server.web.bad_request"))
    return listed()


def write(mid, b) -> dict:
    if "problem" in b:
        modules.find(mid)
        modules.problem(mid, "page", str(b["problem"] or ""))
        return {"ok": True}
    if "act" in b:
        return modules.act(mid, b["act"], b.get("args") or {})
    return modules.apply(mid, b.get("ops"))


def wire(router, blocking):
    async def get_all(request):
        return web.json_response(await blocking(listed))

    async def post_all(request):
        return web.json_response(await blocking(change, await request.json()))

    async def get_one(request):
        data = "data" in request.query
        return web.json_response(await blocking((lambda mid: modules.view(modules.find(mid, on=True))) if data else modules.page, request.match_info["id"]))

    async def post_one(request):
        return web.json_response(await blocking(write, request.match_info["id"], await request.json()))

    router.add_get("/api/modules", get_all)
    router.add_post("/api/modules", post_all)
    router.add_get("/api/modules/{id}", get_one)
    router.add_post("/api/modules/{id}", post_one)
