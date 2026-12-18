# SPDX-License-Identifier: MIT
"""The AI settings over HTTP, over ai/setup.py: which AI runs Tenth Legion, how to connect one, a real test, the choice.

GET /api/ai[?lang=] -> state: options found on this Mac, what each lacks, what is in use (never a key)
POST /api/ai {"do": "connect", "id", "key"?, "base_url"?, "model"?, "small_model"?, "runtime"?}
 {"do": "test", "id",...the same fields: saved only when they answered}
 {"do": "choose", "id", "roles"?} | {"do": "remove", "id"}
"""
from aiohttp import web

from ai import setup
from core import i18n

FIELDS = ("key", "base_url", "model", "small_model", "runtime")


def wire(r, blocking):
    """Add the routes to the app's router; blocking runs a function off the event loop."""
    async def get(request):
        return web.json_response(await blocking(setup.state, request.query.get("lang") or None))

    async def post(request):
        try:
            body = await request.json()
            what, pid = body.get("do"), str(body.get("id") or "")
        except (ValueError, AttributeError):
            return web.json_response({"ok": False, "error": i18n.t("server.web.bad_request")}, status=400)
        given = {k: str(body[k]) for k in FIELDS if body.get(k) is not None}
        if what == "connect":
            out = await blocking(lambda: setup.connect(pid, **given))
        elif what == "test":
            out = await blocking(lambda: setup.test(pid, **given))
        elif what == "remove":
            out = await blocking(setup.remove, pid)
        elif what == "choose":
            out = await blocking(setup.choose, pid, tuple(body.get("roles") or setup.ROLES))
        else:
            return web.json_response({"ok": False, "error": i18n.t("server.web.bad_request")}, status=400)
        return web.json_response(out)

    r.add_get("/api/ai", get)
    r.add_post("/api/ai", post)
