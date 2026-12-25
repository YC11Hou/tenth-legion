# SPDX-License-Identifier: MIT
"""index.html as a server sends it: file versions on every /static/ URL, the owner's name, the interface language.

Shared by the AI Legion web page (server.py) and the demo Base (demo/app.py); nothing else of the service is imported here.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from core import home, i18n, localtz, owner


def index(static: Path) -> bytes:
    """index.html with every /static/ URL stamped by its file's mtime, so those files can be cached forever."""
    def stamp(m):
        f = static / m.group(2)
        return f'{m.group(1)}/static/{m.group(2)}?v={int(f.stat().st_mtime)}"' if f.is_file() else m.group(0)
    page = re.sub(r'((?:href|src)=")/static/([^"?]+)(?:\?[^"]*)?"', stamp, (static / "index.html").read_text(encoding="utf-8"))
    return localized(page.replace("</head>", owner_meta() + "</head>", 1), static).encode()


def page_head() -> dict:
    """What the page's <head> carries, as data: owner_meta here, /api/page for an app that ships its own front end."""
    o = owner.get()   # only what the page shows: never profile / context
    return {"name": o["name"], "address": o["address"], "lang": i18n.lang(), "record_tz": localtz.STORE_NAME}


def owner_meta() -> str:
    """The owner's name / address as <meta> tags the page reads at first paint (app.js OWNER): no flicker, no API call."""
    h = page_head()
    meta = "".join(f'<meta name="jv-owner-{k}" content="{html.escape(h[k], quote=True)}">' for k in ("name", "address"))
    return (meta + f'<meta name="jv-lang" content="{h["lang"]}">'
            f'<meta name="jv-record-tz" content="{html.escape(h["record_tz"], quote=True)}">')


def localized(page: str, static: Path) -> str:
    """index.html in the interface language: {{ui.*}} / {{lang}} filled, and the page's table (i18n/<lang>/ui.json)
 inlined ahead of js/i18n.js, so the first paint is already in that language."""
    code = i18n.lang()
    try:
        ui = json.loads((static / "i18n" / code / "ui.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ui = {}
    esc = lambda v: v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    page = re.sub(r"\{\{(ui\.[\w.]+)\}\}", lambda m: esc(ui.get(m.group(1), m.group(1))), page).replace("{{lang}}", code)
    page = page.replace("{{copyright}}", esc(home.copyright_line()))
    blob = json.dumps({"lang": code, "ui": ui}, ensure_ascii=False).replace("</", "<\\/")
    return page.replace('<script src="/static/js/i18n.js', f"<script>window.JV_I18N={blob};</script>" + '<script src="/static/js/i18n.js', 1)


def filled(page: str) -> str:
    """A page outside index.html (first-run setup) in the interface language: {{lang}} and {{any.key}} filled."""
    return re.sub(r"\{\{([a-z]+\.[\w.]+)\}\}", lambda m: html.escape(i18n.t(m.group(1)), quote=True), page).replace("{{lang}}", i18n.lang())


def ui_version(static: Path) -> int:
    """Newest mtime under static/: an open page that sees it change reloads itself, so a front-end fix shows without ⌘R."""
    return int(max((f.stat().st_mtime for f in static.rglob("*") if f.is_file()), default=0))
