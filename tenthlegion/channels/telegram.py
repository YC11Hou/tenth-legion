# SPDX-License-Identifier: MIT
"""Telegram: getUpdates long polling (the original channel, kept optional)."""

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html import escape
from pathlib import Path

from core.config import STATE_DIR

from .base import Channel, _read_json, _write_json, multipart, split_message, urlopen

log = logging.getLogger("tenthlegion.channels")

TG_MAX_LEN = 4000


class Telegram(Channel):
    name = "telegram"
    retries = True

    def __init__(self, cfg):
        self.token = cfg["bot_token"]
        self.allowed = [str(x) for x in cfg["allowed_chat_ids"]]
        self.offset_file = STATE_DIR / "telegram_offset.json"
        self.base = f"https://api.telegram.org/bot{self.token}"
        self.file_base = f"https://api.telegram.org/file/bot{self.token}"

    @property
    def chat_id(self):
        return self.allowed[0]

    def _post(self, method, params, timeout):
        req = urllib.request.Request(f"{self.base}/{method}", data=json.dumps(params).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode("utf-8"))
            except ValueError:
                return {"ok": False, "error_code": e.code, "description": str(e)}

    def call(self, method, timeout=30, **params):
        data = self._post(method, params, timeout)
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method}: {data.get('error_code')} {data.get('description')}")
        return data["result"]

    def probe(self):
        me = self.call("getMe")
        return f"telegram @{me.get('username')}"

    def typing(self, chat_id):
        try:
            self.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass

    def send(self, chat_id, text):
        for chunk in split_message(text, TG_MAX_LEN):
            params = {"chat_id": chat_id, "text": md_to_html(chunk), "parse_mode": "HTML",
                      "disable_web_page_preview": True}
            try:
                self.call("sendMessage", **params)
            except Exception as e:
                log.warning("HTML send failed (%s), falling back to plain text", e)
                params.pop("parse_mode")
                params["text"] = chunk
                self.call("sendMessage", **params)

    def send_rich(self, chat_id, reply):
        """Text first, then each item as a photo (images) or a document (pages and other files)."""
        text = reply.plain()
        if text.strip():
            self.send(chat_id, text)
        for m in (x for x in reply.media if x.path):     # a card without an image is all text
            method, field = ("sendPhoto", "photo") if m.kind in ("image", "card") and m.path.suffix.lower() != ".svg" \
                else ("sendDocument", "document")
            body, ctype = multipart({"chat_id": chat_id, "caption": m.caption[:1000]}, [(field, m.path.name, m.path.read_bytes())])
            req = urllib.request.Request(f"{self.base}/{method}", data=body, headers={"Content-Type": ctype})
            with urlopen(req, timeout=120) as r:
                data = json.loads(r.read().decode("utf-8"))
            if not data.get("ok"):
                raise RuntimeError(f"telegram {method}: {data.get('description')}")

    def download(self, att, dest_dir):
        file_id = att["ref"]
        info = self.call("getFile", file_id=file_id)
        remote = info["file_path"]
        ext = Path(remote).suffix or Path(att.get("name") or "").suffix
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{int(time.time())}_{file_id[:12]}{ext}"
        with urlopen(f"{self.file_base}/{remote}", timeout=120) as r:
            dest.write_bytes(r.read())
        return dest

    def normalize(self, msg):
        frm = msg.get("from", {})
        atts = []
        if msg.get("photo"):
            best = max(msg["photo"], key=lambda p: p.get("file_size", 0))
            atts.append({"kind": "Image", "ref": best["file_id"], "name": "photo.jpg"})
        for key, label in (("document", "File"), ("voice", "Voice message"), ("audio", "Audio"),
                           ("video", "Video"), ("video_note", "Video note")):
            if msg.get(key):
                atts.append({"kind": label, "ref": msg[key]["file_id"], "name": msg[key].get("file_name", key)})
        quoted = None
        if msg.get("reply_to_message"):
            quoted = (msg["reply_to_message"].get("text") or msg["reply_to_message"].get("caption") or "")[:2000]
        return {"channel": self.name, "chat_id": str(msg["chat"]["id"]), "session_key": str(msg["chat"]["id"]),
                "message_id": str(msg.get("message_id")),
                "sender_id": str(frm.get("id")),
                "sender": " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x),
                "date": msg.get("date", time.time()), "text": (msg.get("text") or msg.get("caption") or "").strip(),
                "quoted": quoted, "attachments": atts}

    def run(self, on_message):
        offset = _read_json(self.offset_file).get("offset")
        last_ok = time.time()
        backoff = 2
        while True:
            try:
                data = self._post("getUpdates", {"offset": offset, "timeout": 50, "allowed_updates": ["message"]}, 70)
                if not data.get("ok"):
                    if data.get("error_code") == 409:
                        log.error("getUpdates conflict: another bot instance is polling - %s", data.get("description"))
                        time.sleep(30)
                        continue
                    raise RuntimeError(f"getUpdates: {data.get('description')}")
                last_ok = time.time()
                backoff = 2
                for upd in data["result"]:
                    offset = upd["update_id"] + 1
                    _write_json(self.offset_file, {"offset": offset})
                    msg = upd.get("message")
                    if not msg:
                        continue
                    if str(msg["chat"]["id"]) not in self.allowed:
                        log.warning("telegram: ignored message from unallowed chat %s", msg["chat"]["id"])
                        continue
                    on_message(self.normalize(msg))
            except Exception as e:
                log.warning("telegram poll error: %s (retry in %ss)", e, backoff)
                if time.time() - last_ok > 900:
                    raise RuntimeError("no successful telegram poll for 15 min")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)


def token_known(token, timeout=6):
    """True / False as Telegram says, None when it cannot be asked."""
    try:
        with urlopen(f"https://api.telegram.org/bot{urllib.parse.quote(token, safe=':')}/getMe", timeout=timeout) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("ok"))
    except urllib.error.HTTPError as e:
        return False if e.code in (401, 404) else None
    except (OSError, ValueError):
        return None


def md_to_html(text):
    """Convert the markdown subset Claude tends to emit into Telegram HTML."""
    out = []
    parts = re.split(r"(```[\s\S]*?```)", text)
    for part in parts:
        if part.startswith("```") and part.endswith("```"):
            body = part[3:-3]
            body = body.split("\n", 1)[1] if "\n" in body else body
            out.append(f"<pre>{escape(body)}</pre>")
            continue
        segs = re.split(r"(`[^`\n]+`)", part)
        buf = []
        for seg in segs:
            if seg.startswith("`") and seg.endswith("`") and len(seg) > 2:
                buf.append(f"<code>{escape(seg[1:-1])}</code>")
                continue
            s = escape(seg)
            s = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", s, flags=re.M)
            s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
            s = re.sub(r"__(.+?)__", r"<b>\1</b>", s)
            s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
            s = re.sub(r"~~(.+?)~~", r"<s>\1</s>", s)
            s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', s)
            s = re.sub(r"^(\s*)[-*]\s+", r"\1• ", s, flags=re.M)
            buf.append(s)
        out.append("".join(buf))
    return "".join(out)
