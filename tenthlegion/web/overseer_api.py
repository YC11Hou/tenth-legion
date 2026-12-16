# SPDX-License-Identifier: MIT
"""Routes of the ledger panel: GET /api/overseer (index) and /api/overseer/{id} (one matter), see overseer/page.py."""
from __future__ import annotations

from aiohttp import web

from overseer import ledger, page


def wire(router, blocking):
    async def index(request):
        return web.json_response(await blocking(page.index))

    async def matter(request):
        try:
            return web.json_response(await blocking(page.matter, request.match_info["id"]))
        except (ledger.LedgerError, FileNotFoundError, KeyError) as e:
            return web.json_response({"error": str(e)}, status=404)

    router.add_get("/api/overseer", index)
    router.add_get("/api/overseer/{id}", matter)
