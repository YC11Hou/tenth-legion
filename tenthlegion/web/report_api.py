# SPDX-License-Identifier: MIT
"""POST /api/report: "Report this reply" from the page (static/js/report.js), kept on this Mac and sent to nobody.

One line per report in state/web/reply_reports.jsonl: {"ts", "id" (the message), "reason", "note"}; the file keeps its newest
KEEP lines. The answer carries config `support_email`, so the page can offer a mail the user writes and sends himself.
"""
import json
import os
import re
import threading
from datetime import datetime, timezone

from aiohttp import web

from core import i18n

REASONS = ("harmful", "wrong", "privacy", "other")
NOTE_MAX, BODY_MAX, KEEP = 1000, 16 * 1024, 500
MID = re.compile(r"[\w.:-]{1,80}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_lock = threading.Lock()


def support_email(cfg: dict) -> str:
    v = str(cfg.get("support_email") or "").strip()
    return v if EMAIL.fullmatch(v) else ""


def save(root, mid, reason, note=""):
    """Append one report; ValueError when it is not one."""
    if not (isinstance(mid, str) and MID.fullmatch(mid)) or reason not in REASONS or not isinstance(note, str) or len(note) > NOTE_MAX:
        raise ValueError(i18n.t("server.web.bad_request"))
    row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": mid, "reason": reason, "note": note.strip()}
    path = root / "reply_reports.jsonl"
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        tmp = path.with_suffix(".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write("\n".join([*old[-(KEEP - 1):], json.dumps(row, ensure_ascii=False)]) + "\n")
        os.replace(tmp, path)
    return row


def wire(r, blocking, root, cfg):
    """Add the route to the app's router; the login and origin checks are server.guard's."""
    async def post(request):
        if (request.content_length or 0) > BODY_MAX:
            return web.json_response({"error": i18n.t("server.web.too_long")}, status=413)
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError(i18n.t("server.web.bad_request"))
        await blocking(save, root, body.get("id"), body.get("reason"), body.get("note") or "")
        return web.json_response({"ok": True, "support_email": support_email(cfg)})

    r.add_post("/api/report", post)
