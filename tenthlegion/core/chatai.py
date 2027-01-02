# SPDX-License-Identifier: MIT
"""The AI one conversation runs on when the user switched it there (a `named` catalogue row, ai/catalog.py).

Kept in this process only: a new conversation and a restarted service are on the default AI. The switch covers what he
types in that conversation on the page or in the app; a call, Discord and every other conversation stay on the default.
"""
import threading

import ai
from . import i18n

NotReady = ai.store.NotReady
_on, _lock = {}, threading.Lock()


def offers() -> list:
    """The named AIs this Mac has: [{id, name, site}], empty in an install without one."""
    return [{"id": k, "name": v["name"], "site": v.get("site", "")} for k, v in ai.catalog.PROVIDERS.items() if v.get("named")]


def of(conv, channel="web") -> str:
    """The named AI of CONV for a message from CHANNEL, "" for the default."""
    with _lock:
        return _on.get(str(conv), "") if channel == "web" else ""


def switch(conv, pid):
    """CONV runs on PID from its next message, "" = the default again. Raises what is missing; nothing is switched then."""
    if pid:
        if pid not in {o["id"] for o in offers()}:
            raise ValueError(i18n.t("server.web.bad_request"))
        ai.check(pid)
    with _lock:
        _on.pop(str(conv), None)
        if pid:
            _on[str(conv)] = pid
