# SPDX-License-Identifier: MIT
"""The AI Legion web page as a chat channel; the HTTP server itself is web/server.py."""

import sys
from pathlib import Path

from core.config import TENTHLEGION

from .base import Channel


def mark(voice):
    """Keyword for a message said in a voice turn (shown as voice); typed messages pass nothing, as before."""
    return {"voice": True} if voice else {}


class Web(Channel):
    """The AI Legion web page as a chat channel (server in web/server.py). Its main conversation has no session of its
 own: messages typed there carry the session key of the channel it shares with (Discord by default), so both feed
 one Claude conversation. Every other conversation (core/convs.py) is a chat id of its own (`c_…`): sends and
 progress addressed to it land in its room, and its messages go to its own chat worker (core/convhub.py)."""
    name = "web"

    def __init__(self, cfg, state_dir):
        sys.path.insert(0, str(TENTHLEGION / "web"))
        from server import WebApp
        self.app = WebApp(cfg, state_dir)
        self.share_with = (cfg.get("web") or {}).get("share_session_with", "discord")
        self.session_key = "web"      # replaced by main with the shared channel's chat id
        self.hub = None               # core/convhub.ConvHub: the other conversations' chat workers, set by main

    @property
    def chat_id(self):
        return "web"

    @property
    def heartbeat_chat_id(self):
        return None                  # heartbeat reports stay out of the chat: the page has its own Heartbeat tab

    def heartbeat_updated(self):
        self.app.publish({"type": "heartbeat"})

    def probe(self):
        return f"web: 127.0.0.1:{self.app.port} → {self.app.origin}"

    def room(self, chat_id):
        """The conversation a send addressed to CHAT_ID lands in: "web" / the shared key = main, a `c_…` id = that one."""
        return self.app.room_for(chat_id)

    def send(self, chat_id, text, voice=False):
        if chat_id is None:
            return
        self.room(chat_id).post_reply(text, **mark(voice))

    def send_quiet(self, chat_id, text, voice=False):
        """Shown in the chat, never pushed to a device (link/base.py reply_item skips `nopush`)."""
        if chat_id is not None:
            self.room(chat_id).post_reply(text, nopush=True, **mark(voice))

    def said(self, text):
        """A spoken request (channels.voice_channel): the user's own message on the page, marked as voice."""
        self.app.post_said(text)

    def send_rich(self, chat_id, reply, voice=False):
        if chat_id is None:
            return
        self.room(chat_id).post_reply(reply.text, rich=[self.item(m) for m in reply.media], source=reply.source, **mark(voice))

    @staticmethod
    def item(m):
        """One media entry of a chat item (static/js/rich.js); a card's strip images get their /api/media urls."""
        out = {"kind": m.kind, "caption": m.caption, "name": m.path.name if m.path else "",
               "url": f"/api/media/{m.ref}" if m.path else ""}
        if m.kind in ("video", "file") and m.path:
            if str(TENTHLEGION / "web") not in sys.path:
                sys.path.append(str(TENTHLEGION / "web"))      # a process without the page calls this too (initiative/daily.py)
            import lean
            lean.warm(m.path)        # its cover or first page, made in the background before a page asks
        if m.card:
            out["card"] = {**m.card, "gallery": [{"url": f"/api/media/{g['ref']}", "caption": g.get("caption", "")}
                                                 for g in m.card.get("gallery", [])]}
        return out

    def send_report(self, chat_id, text, job, reply=None, voice=False):
        if chat_id is None:
            return
        if reply is not None and reply.media:
            self.room(chat_id).post_report(reply.text, job, rich=[self.item(m) for m in reply.media], source=reply.source,
                                           **mark(voice))
        else:
            self.room(chat_id).post_report(text, job, **mark(voice))

    def send_route(self, chat_id, text, rec, options, voice=False):
        if chat_id is not None:
            self.room(chat_id).post_route(text, rec, options, **mark(voice))

    def typing(self, chat_id):
        self.room(chat_id).turn_alive()

    def progress(self, chat_id, event):
        self.room(chat_id).progress(event)

    def settle(self, chat_id):
        r = self.room(chat_id)
        if r.turn is not None:
            r.progress({"type": "end", "has_reply": False})

    def has_pending(self):
        return any(r.burst for r in list(self.app.rooms.values()))

    def download(self, att, dest_dir):
        return Path(att["ref"])      # uploads are saved into state/media/<date>/ by the server already

    def run(self, on_message):
        """The main conversation's messages go to ON_MESSAGE (the main chat worker) with the shared session key; another
 conversation's go to the hub (core/convhub.py), which keeps one chat worker per conversation."""
        def take(m):
            conv = m.get("conv")
            if conv and conv != "home" and self.hub is not None:
                self.hub.put({**m, "session_key": conv})
            else:
                on_message({**m, "chat_id": "web", "session_key": self.session_key})
        self.app.on_message = take
        self.app.serve_forever()
