# SPDX-License-Identifier: MIT
"""First-run setup over HTTP: the conversation (/setup) over core/onboard_chat.py and the form "All settings"
(/setup/all) over core/onboard.py, two views of one question table and one progress.

GET /api/onboard[?lang=] -> every group and question with its text, value, default and detected value
POST /api/onboard {"key", "value"} | {"key", "skip": true} | {"seen": key} | {"finish": true} -> the value read back
GET /api/onboard/chat -> the conversation: messages, answers to tap, input kind, progress
POST /api/onboard/chat {"seq", "text" | "chip" | "connected"} -> the same after that turn
"""
from pathlib import Path

from aiohttp import web

import webindex
from core import onboard, onboard_chat

STATIC = Path(__file__).resolve().parent / "static"


def wire(r, blocking):
    """Add the routes to the app's router; blocking runs a function off the event loop."""
    async def page(request):
        """The conversation while a fresh install is being set up; afterwards /setup is the form, as before."""
        name = "setup.html" if request.path == "/setup" and onboard_chat.fresh() else "onboard.html"
        text = await blocking(lambda: webindex.filled((STATIC / name).read_text(encoding="utf-8")))
        return web.Response(text=text, content_type="text/html", headers={"Cache-Control": "no-cache"})

    async def chat(request):
        return web.json_response(await blocking(onboard_chat.view))

    async def chat_turn(request):
        return web.json_response(await blocking(onboard_chat.act, await request.json()))

    async def get(request):
        return web.json_response(await blocking(onboard.state, request.query.get("lang") or None))

    async def post(request):
        body = await request.json()
        if body.get("finish"):
            return web.json_response(await blocking(onboard.finish))
        if body.get("seen"):                     # a status item read in the form
            return web.json_response(await blocking(onboard.mark, str(body["seen"])))
        return web.json_response(await blocking(onboard.answer, str(body["key"]), body.get("value"), bool(body.get("skip"))))

    r.add_get("/setup", page)
    r.add_get("/setup/all", page)
    r.add_get("/api/onboard/chat", chat)
    r.add_post("/api/onboard/chat", chat_turn)
    r.add_get("/api/onboard", get)
    r.add_post("/api/onboard", post)


def pending(logged_in: bool) -> bool:
    """The home page sends a logged-in visitor to /setup only while a fresh install's setup (bootstrap wrote
 onboarding.done = false) is unfinished and the user has not put it off; a config without that entry (older
 installs, test servers) never is."""
    return logged_in and onboard_chat.fresh() and not onboard.setup().get("later")
