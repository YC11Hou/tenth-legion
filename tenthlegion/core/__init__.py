# SPDX-License-Identifier: MIT
"""Tenth Legion runtime, channel-agnostic. Modules import only towards the left of this chain:

 config -> stream -> claude -> prompts / sessions / router -> heartbeat -> chat -> ops -> main
 (timeline_watch uses only config; main wires it to a chat worker; timeline_auto uses config + claude, reads dispatch, main starts it; rich uses only config and serves prompts + chat;
 diffs uses nothing and serves stream, and web/exectrace for the stored size; hb_report uses nothing and serves
 heartbeat, and web/server for the Heartbeat page; nightly uses config + heartbeat, main starts it; deploy uses nothing (stdlib, also a CLI) and serves ops + main;
 recache uses nothing (stdlib) and is installed below, before anything else compiles its patterns;
 localtz uses nothing (stdlib, also a CLI:./tenthlegionctl tz) and serves every human-facing clock, also in dispatch/, web/ and skills/)
`tenthlegion/initiative` (free-time work) sits beside dispatch: it uses dispatch only, and main starts its thread.

`channels/` (transports) uses only core.config; core.main wires channels and workers together.
Importing the package puts the runtime's import roots on sys.path: tenthlegion/vendor (discord.py, aiohttp, webauthn),
tenthlegion/dispatch (project dispatch), tenthlegion/initiative (free-time work), skills/preferences (pref_service) and skills/timeline (tl_service, for the router).
"""
import sys
from pathlib import Path

_TENTHLEGION = Path(__file__).resolve().parent.parent
for _p in (_TENTHLEGION / "vendor", _TENTHLEGION / "dispatch", _TENTHLEGION / "initiative", _TENTHLEGION.parent / "skills" / "preferences",
           _TENTHLEGION.parent / "skills" / "timeline"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from . import recache  # noqa: E402 (compiled patterns from disk: a third of what importing dispatch costs)

recache.install()
