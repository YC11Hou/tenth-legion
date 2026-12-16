# SPDX-License-Identifier: MIT
"""Which way a phone notification may take, and which asks about it are never the user's (push routing).

On an important-items reminder "please enable Tenth Legion system push on the phone (entry: open ... in the phone browser ->
Share -> Add to Home Screen ...)" was built for the user, although the user uses the paired native Tenth Legion App on that iPhone.
Web Push exists only for a page / home-screen web app; the native app's system push is APNs, which waits on the
Apple developer account's APNs key (app-store-account), never a step of his.

1. native_phones(devices): paired native phone apps (app "ios/…" on an iPhone / iPad model; a simulator or Mac test
 identity is not his phone). Read from link.json directly, so dispatch code (blocked.py, selfdo.py) can ask without
 the Link's crypto stack.
2. Notifier (notify.py): while a native phone app is paired, no Web Push goes to him; before the APNs key exists the
 fallback is the iMessage bridge to his own number. Web Push stays for anyone who only uses the web page.
3. homescreen_ask(text): a sentence asking him to open Safari / add the page to the home screen / allow web
 notifications to get Tenth Legion push. While a native phone app is paired (wrong_ask), blocked.py never opens or keeps a
 record for it, selfdo.py refuses it as a reminder (`plan` exit 4) and as a handoff in a reply.
Python 3.9 compatible (imported by the Tenth Legion service and dispatch tools).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

try:
    from core import home as jvhome, i18n
except ImportError:     # loaded without tenthlegion/ on sys.path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core import home as jvhome, i18n

PHONE_MODEL = re.compile(r"^(iPhone|iPad)", re.I)
HOMESCREEN = re.compile(i18n.pattern("patterns.pushroute.homescreen"), re.I)
PUSH = re.compile(i18n.pattern("patterns.pushroute.push"), re.I)
WHY = (i18n.t("server.pushroute.why"))


def link_file() -> Path:
    base = os.environ.get("TENTHLEGION_LINK_DIR") or jvhome.own_state("link")
    return Path(base) / "link.json"


def devices(path=None) -> dict:
    try:
        return json.loads(Path(path or link_file()).read_text(encoding="utf-8")).get("devices") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def native_phones(devs=None) -> list:
    """Paired native phone apps (dicts from link.json)."""
    devs = devices() if devs is None else devs
    return [d for d in devs.values() if isinstance(d, dict) and str(d.get("app") or "").startswith("ios/")
            and PHONE_MODEL.search(str(d.get("model") or ""))]


NOT_ASK = re.compile(i18n.pattern("patterns.pushroute.not_ask"))
WRONG = re.compile(i18n.pattern("patterns.pushroute.wrong"))


def homescreen_ask(text) -> bool:
    """TEXT asks for the web-app push route (Safari, home screen, Web Push) to get notifications; a sentence saying it
 is not needed or was wrong is no ask."""
    t = str(text or "")
    m = HOMESCREEN.search(t)
    return bool(m and PUSH.search(t) and not NOT_ASK.search(t[:m.start()]) and not WRONG.search(t))


def wrong_ask(text, devs=None) -> str:
    """Why TEXT must never reach him (a home-screen / Web Push ask while a native phone app is paired), else ""."""
    return WHY if homescreen_ask(text) and native_phones(devs) else ""
