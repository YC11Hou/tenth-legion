# SPDX-License-Identifier: MIT
"""The AI settings over HTTP, over ai/setup.py: which AI runs Tenth Legion, how to connect one, a real test, the choice.

GET /api/ai[?lang=] -> state: options found on this Mac, what each lacks, what is in use (never a key)
POST /api/ai {"do": "connect", "id", "key"?, "base_url"?, "model"?, "small_model"?, "runtime"?}
 {"do": "test", "id"} | {"do": "choose", "id", "roles"?}
"""
from aiohttp import web

from ai import setup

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
            return web.json_response({"ok": False, "error": "bad request"}, status=400)
        if what == "connect":
            given = {k: str(body[k]) for k in FIELDS if body.get(k) is not None}
            out = await blocking(lambda: setup.connect(pid, **given))
        elif what == "test":
            out = await blocking(setup.test, pid)
        elif what == "choose":
            out = await blocking(setup.choose, pid, tuple(body.get("roles") or setup.ROLES))
        else:
            return web.json_response({"ok": False, "error": "bad request"}, status=400)
        return web.json_response(out)

    r.add_get("/api/ai", get)
    r.add_post("/api/ai", post)
