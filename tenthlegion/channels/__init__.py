# SPDX-License-Identifier: MIT
"""Chat transports for Tenth Legion. Each channel turns inbound messages into one common dict and
offers send / typing / download; everything in core/ is channel-agnostic.

Inbound message dict:
 {"channel": name, "chat_id": str (where to reply), "session_key": str (which Claude session; Discord
 uses one key for all of Tenth Legion's channels so memory is shared), "message_id": str, "sender_id": str, "sender": str,
 "date": epoch seconds, "text": str, "quoted": str | None,
 "attachments": [{"kind": label, "ref": channel-specific handle, "name": filename}]}
"""

from core.config import STATE_DIR

from .base import Channel, split_message, urlopen
from .discord_channel import RESTART_MODE_DESC, SKILL_ARG_DESC, SLASH_COMMANDS, Discord, discord_setup, registered_skills, skill_commands
from .telegram import Telegram, md_to_html
from .voice_channel import Voice
from .web_page import Web

__all__ = ["Channel", "Discord", "RESTART_MODE_DESC", "SKILL_ARG_DESC", "SLASH_COMMANDS", "Telegram", "Voice", "Web", "build_channels",
           "discord_setup", "md_to_html", "registered_skills", "skill_commands", "split_message", "urlopen"]


def build_channels(cfg):
    """Instantiate every channel named in cfg['channels'] (legacy configs: top-level Telegram keys)."""
    out = []
    for name in cfg["channels"]:
        if name == "telegram":
            out.append(Telegram(cfg.get("telegram") or cfg))
        elif name == "discord":
            out.append(Discord(cfg["discord"], skills=skill_commands(cfg["workspace"])))
        elif name == "web":
            out.append(Web(cfg, STATE_DIR / "web"))
        elif name == "voice":
            out.append(Voice(cfg, STATE_DIR))
        else:
            raise SystemExit(f"config.local.json: unknown channel '{name}'")
    for ch in out:
        if ch.name == "voice":
            ch.mirror = next((c for c in out if c.name == ch.share_with), None)   # where the full text is shown
            for web in (c for c in out if c.name == "web"):
                web.app.voice_channel = ch                                         # serves /api/voice/say (Hey Siri)
                ch.web = web                                                       # voice turns show in its chat too
    return out
