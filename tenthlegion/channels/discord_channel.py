# SPDX-License-Identifier: MIT
"""Discord: gateway receive (discord.py, fast reconnect, backfill), REST send, slash commands, one-time setup."""

import asyncio
import json
import logging
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

from core import examtime, i18n
from core.config import STATE_DIR

from .base import Channel, multipart, split_message, urlopen

log = logging.getLogger("tenthlegion.channels")
logging.getLogger("discord.client").setLevel(logging.ERROR)   # silence the "voice not supported" warnings

DISCORD_MAX_LEN = 1900
DISCORD_API = "https://discord.com/api/v10"
DISCORD_MAX_FILE = 10 * 1024 * 1024    # bot upload cap in a server without boosts
REROUTE_PREFIX = "reroute:"     # custom_id of the router notice's buttons: reroute:<route id>:<target>


SLASH_COMMANDS = [("new", i18n.t("server.discord.cmd_new")), ("clear", i18n.t("server.discord.cmd_clear")),
                  ("restart", i18n.t("server.discord.cmd_restart")),
                  ("stop", i18n.t("server.discord.cmd_stop")), ("status", i18n.t("server.discord.cmd_status")),
                  ("heartbeat", i18n.t("server.discord.cmd_heartbeat")), ("help", i18n.t("server.discord.cmd_help"))]
RESTART_MODE_DESC = i18n.t("server.discord.restart_mode")   # /restart's one choice, also listed by the web composer
SKILL_ARG_DESC = i18n.t("server.discord.skill_arg")


def discord_rest(token, method, path, body=None):
    req = urllib.request.Request(f"{DISCORD_API}{path}", method=method,
                                 data=json.dumps(body).encode("utf-8") if body is not None else (b"" if method == "POST" else None),
                                 headers={"Authorization": f"Bot {token}", "Content-Type": "application/json",
                                          "User-Agent": "DiscordBot (tenthlegion, 1.0)"})
    try:
        with urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"discord {method} {path}: {e.code} {e.read().decode('utf-8', 'replace')[:300]}")


def discord_upload(token, path, payload, files):
    """POST a message with attachments: PAYLOAD is the JSON body, FILES [(filename, bytes)] become files[n]."""
    body, ctype = multipart({"payload_json": json.dumps(payload)}, [(f"files[{i}]", n, d) for i, (n, d) in enumerate(files)])
    req = urllib.request.Request(f"{DISCORD_API}{path}", method="POST", data=body,
                                 headers={"Authorization": f"Bot {token}", "Content-Type": ctype,
                                          "User-Agent": "DiscordBot (tenthlegion, 1.0)"})
    try:
        with urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"discord upload {path}: {e.code} {e.read().decode('utf-8', 'replace')[:300]}")


class FastReconnectBackoff:
    """Stand-in for discord.py's ExponentialBackoff in Client.connect: that one doubles up to ~17 min and only resets
 after 34 quiet minutes, so a short network blip left AI Legion deaf for 10 min. Here the wait is
 1, 2, 4, 8, then at most CAP seconds with jitter, and a fresh outage starts again from 1 s."""
    CAP, FRESH_AFTER = 15.0, 120.0

    def __init__(self, *args, **kwargs):
        self._exp, self._last = 0, time.monotonic()

    def delay(self):
        now = time.monotonic()
        if now - self._last > self.FRESH_AFTER:
            self._exp = 0
        self._last = now
        d = min(self.CAP, 2.0 ** self._exp)
        self._exp = min(self._exp + 1, 10)
        return random.uniform(d / 2, d)


LAST_SEEN = STATE_DIR / "discord_last_seen.json"
BACKFILL_MAX_AGE, BACKFILL_LIMIT = timedelta(hours=6), 20


class Discord(Channel):
    name = "discord"
    retries = True         # _serve waits for the network; the start-up probe alone kept the service down on 12/24

    def __init__(self, cfg, skills=()):
        import discord
        self.skills = list(skills)      # (name, description): each becomes a slash command forwarded as "/name text"
        self.token = cfg["bot_token"]
        self.guild_id = int(cfg["guild_id"])
        self.allowed_users = {str(x) for x in cfg["allowed_user_ids"]}
        self._chat_id = str(cfg["chat_channel_id"])
        self._hb_id = str(cfg.get("heartbeat_channel_id") or cfg["chat_channel_id"])
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.dm_messages = intents.message_content = True
        discord.client.ExponentialBackoff = FastReconnectBackoff   # only Client.connect resolves this module name
        self.client = discord.Client(intents=intents)
        self.tree = discord.app_commands.CommandTree(self.client)
        self.ready = threading.Event()
        self._down_since = None
        self._delivered = set()
        try:
            self._last_seen = json.loads(LAST_SEEN.read_text())
        except (OSError, ValueError):
            self._last_seen = {}

    @property
    def chat_id(self):
        return self._chat_id

    @property
    def heartbeat_chat_id(self):
        return self._hb_id

    def probe(self):
        me = discord_rest(self.token, "GET", "/users/@me")
        return f"discord @{me.get('username')}"

    # Sending, typing and downloads go over REST so one-shot commands (--send, --grant) work without the
    # gateway client; the client is only ever used to receive.
    def flags(self):
        """4 = no link previews; 4096 = delivered without a push to his phone, while he is in a test or an interview."""
        return 4 | (4096 if examtime.active() else 0)

    def send(self, chat_id, text):
        flags = self.flags()
        if flags & 4096 and chat_id == self._hb_id != self._chat_id:
            examtime.hold([{"text": text}])     # chat lines reach link/notify.py by the web page, a heartbeat report only here
        for chunk in split_message(text, DISCORD_MAX_LEN):
            discord_rest(self.token, "POST", f"/channels/{chat_id}/messages", {"content": chunk, "flags": flags})

    def send_rich(self, chat_id, reply):
        """Text first, then every media item as an attachment of one message (images show inline in Discord)."""
        files = [m for m in reply.media if m.path]          # a card without an image is all text
        fits = [m for m in files if m.path.stat().st_size <= DISCORD_MAX_FILE]
        big = [m for m in files if m not in fits]
        text = reply.plain() + "".join(i18n.t("server.discord.too_big", v1=m.caption or m.path.name, path=m.path) for m in big)
        if text.strip():
            self.send(chat_id, text)
        if fits:
            payload = {"content": "", "flags": self.flags(),
                       "attachments": [{"id": i, "filename": m.path.name, **({"description": m.caption[:1000]} if m.caption else {})}
                                       for i, m in enumerate(fits)]}
            discord_upload(self.token, f"/channels/{chat_id}/messages", payload,
                           [(m.path.name, m.path.read_bytes()) for m in fits])

    def send_route(self, chat_id, text, rec, options):
        """The router's notice with one button per reroute target; a click arrives as `/reroute <id> <target>`."""
        buttons = [{"type": 2, "style": 2, "custom_id": f"{REROUTE_PREFIX}{rec['id']}:{t}"[:100],
                    "label": i18n.t("server.discord.reroute_button", v1=i18n.t('server.router.tenthlegion_duty') if t == 'tenthlegion' else t)[:80]} for t in options[:5]]
        body = {"content": text[:DISCORD_MAX_LEN] + i18n.t("server.discord.reroute_hint", id=rec['id']), "flags": self.flags()}
        if buttons:
            body["components"] = [{"type": 1, "components": buttons}]
        discord_rest(self.token, "POST", f"/channels/{chat_id}/messages", body)

    def typing(self, chat_id):
        try:
            discord_rest(self.token, "POST", f"/channels/{chat_id}/typing")
        except Exception:
            pass

    def download(self, att, dest_dir):
        dest_dir.mkdir(parents=True, exist_ok=True)
        ext = Path(att.get("name") or "").suffix
        dest = dest_dir / f"{int(time.time())}_{att['ref'].id}{ext}"
        req = urllib.request.Request(att["ref"].url, headers={"User-Agent": "DiscordBot (tenthlegion, 1.0)"})  # CDN rejects urllib's default UA
        with urlopen(req, timeout=180) as r:
            dest.write_bytes(r.read())
        return dest

    def _accept(self, m):
        if m.author.bot or str(m.author.id) not in self.allowed_users:
            return False
        if m.guild is None:
            return True
        return m.guild.id == self.guild_id and str(m.channel.id) in (self._chat_id, self._hb_id)

    def normalize(self, m):
        atts = []
        for a in m.attachments:
            ctype = a.content_type or ""
            kind = "Image" if ctype.startswith("image/") else "Audio" if ctype.startswith("audio/") else \
                "Video" if ctype.startswith("video/") else "File"
            atts.append({"kind": kind, "ref": a, "name": a.filename})
        quoted = None
        ref = m.reference.resolved if m.reference else None
        if ref is not None and hasattr(ref, "content"):
            quoted = ref.content[:2000]
        return {"channel": self.name, "chat_id": str(m.channel.id), "session_key": self._chat_id, "message_id": str(m.id),
                "sender_id": str(m.author.id), "sender": m.author.display_name,
                "date": m.created_at.timestamp(), "text": m.content.strip(), "quoted": quoted, "attachments": atts}

    def _seen(self, channel_id, message_id):
        cid = str(channel_id)
        if int(message_id) > int(self._last_seen.get(cid, 0)):
            self._last_seen[cid] = str(message_id)
            LAST_SEEN.parent.mkdir(parents=True, exist_ok=True)
            tmp = LAST_SEEN.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._last_seen))
            os.replace(tmp, LAST_SEEN)

    def _deliver(self, deliver, m):
        if m.id in self._delivered:
            return
        self._delivered.add(m.id)
        self._seen(m.channel.id, m.id)
        deliver(self.normalize(m))

    async def _backfill(self, deliver):
        """A RESUME replays missed events itself; after a fresh IDENTIFY (session invalidated, process restarted)
 messages sent while AI Legion was deaf are gone, so fetch them from channel history once."""
        import discord
        cutoff = discord.utils.utcnow() - BACKFILL_MAX_AGE
        for cid in dict.fromkeys((self._chat_id, self._hb_id)):
            try:
                ch = self.client.get_channel(int(cid)) or await self.client.fetch_channel(int(cid))
                last = self._last_seen.get(cid)
                if not last:   # first run: start tracking from the newest message, replay nothing
                    async for m in ch.history(limit=1):
                        self._seen(cid, m.id)
                    continue
                async for m in ch.history(after=discord.Object(id=int(last)), limit=BACKFILL_LIMIT, oldest_first=True):
                    if m.created_at >= cutoff and self._accept(m):
                        log.info("discord: backfill message %s sent while disconnected", m.id)
                        self._deliver(deliver, m)
            except Exception:
                log.exception("discord: backfill of channel %s failed", cid)

    async def _echo(self, interaction, line):
        # The 3 s ack window is missed when the gateway reconnects; the command must still reach AI Legion.
        try:
            await interaction.response.send_message(line)
        except Exception as e:
            log.warning("discord: slash ack failed (%s), echoing via REST and delivering anyway", e)
            try:
                await asyncio.to_thread(self.send, str(interaction.channel_id), line)
            except Exception:
                log.exception("discord: REST echo failed")

    def _reconnected(self, how):
        if self._down_since is not None:
            log.info("discord: gateway back via %s after %.0fs offline", how, time.monotonic() - self._down_since)
            self._down_since = None

    async def _serve(self, client):
        """client.run with a login that waits for the network: discord.com could not be reached, the
 failed login ended this receiver, and with it the whole service every 12 s, web page and app included."""
        import aiohttp
        async with client:
            wait = 5
            while True:
                try:
                    await client.login(self.token)
                    break
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    log.warning("discord: cannot log in (%s: %s), again in %d s; every other channel goes on", type(e).__name__, e, wait)
                    await asyncio.sleep(wait)
                    wait = min(wait * 2, 60)
            # gateway.discord.gg was unreachable while discord.com was not: the first handshake failing
            # leaves client.ws None and connect dies on it, which ended the whole service every 20 s; wait it out instead.
            wait = 5
            while True:
                try:
                    await client.connect(reconnect=True)
                    return
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError, AttributeError) as e:
                    if self._down_since is None:
                        self._down_since = time.monotonic()
                    log.warning("discord: gateway unreachable (%s: %s), again in %d s; every other channel goes on", type(e).__name__, e, wait)
                    await asyncio.sleep(wait)
                    wait = min(wait * 2, 60)

    def run(self, on_message):
        import discord
        client, tree, deliver = self.client, self.tree, on_message

        @client.event
        async def on_ready():
            guild = discord.Object(id=self.guild_id)
            tree.copy_global_to(guild=guild)
            await tree.sync(guild=guild)
            self.ready.set()
            log.info("discord: online as %s, slash commands synced to guild %s", client.user, self.guild_id)
            self._reconnected("identify")
            await self._backfill(deliver)

        @client.event
        async def on_resumed():
            self._reconnected("resume")

        @client.event
        async def on_disconnect():
            if self._down_since is None:
                self._down_since = time.monotonic()

        @client.event
        async def on_interaction(interaction):
            cid = (interaction.data or {}).get("custom_id", "") if interaction.type == discord.InteractionType.component else ""
            if not cid.startswith(REROUTE_PREFIX) or str(interaction.user.id) not in self.allowed_users:
                return
            rid, _, target = cid[len(REROUTE_PREFIX):].partition(":")
            try:
                await interaction.response.defer()
            except Exception as e:
                log.warning("discord: reroute ack failed (%s), delivering anyway", e)
            deliver({"channel": self.name, "chat_id": str(interaction.channel_id), "session_key": self._chat_id,
                     "message_id": str(interaction.id), "sender_id": str(interaction.user.id),
                     "sender": interaction.user.display_name, "date": time.time(),
                     "text": f"/reroute {rid} {target}", "quoted": None, "attachments": []})

        @client.event
        async def on_message(m):
            if not self._accept(m):
                if not m.author.bot:
                    log.warning("discord: ignored message from %s in %s", m.author.id, m.channel.id)
                return
            self._deliver(deliver, m)

        def make(cmd, desc):
            @tree.command(name=cmd, description=desc)
            async def _cmd(interaction: discord.Interaction):
                if str(interaction.user.id) not in self.allowed_users or \
                        (interaction.guild_id and str(interaction.channel_id) not in (self._chat_id, self._hb_id)):
                    await interaction.response.send_message("not allowed", ephemeral=True)
                    return
                await self._echo(interaction, f"/{cmd}")   # public, so the user's side of the dialogue stays visible
                deliver({"channel": self.name, "chat_id": str(interaction.channel_id), "session_key": self._chat_id,
                            "message_id": str(interaction.id), "sender_id": str(interaction.user.id),
                            "sender": interaction.user.display_name, "date": time.time(),
                            "text": f"/{cmd}", "quoted": None, "attachments": []})

        def make_restart(cmd, desc):
            @tree.command(name=cmd, description=desc)
            @discord.app_commands.describe(mode=RESTART_MODE_DESC)
            @discord.app_commands.choices(mode=[discord.app_commands.Choice(name="compact", value="compact")])
            async def _restart(interaction: discord.Interaction, mode: discord.app_commands.Choice[str] = None):
                if str(interaction.user.id) not in self.allowed_users or \
                        (interaction.guild_id and str(interaction.channel_id) not in (self._chat_id, self._hb_id)):
                    await interaction.response.send_message("not allowed", ephemeral=True)
                    return
                line = f"/{cmd} {mode.value}" if mode else f"/{cmd}"
                await self._echo(interaction, line)
                deliver({"channel": self.name, "chat_id": str(interaction.channel_id), "session_key": self._chat_id,
                         "message_id": str(interaction.id), "sender_id": str(interaction.user.id),
                         "sender": interaction.user.display_name, "date": time.time(),
                         "text": line, "quoted": None, "attachments": []})

        for cmd, desc in SLASH_COMMANDS:
            (make_restart if cmd == "restart" else make)(cmd, desc)

        def make_skill(cmd, desc):
            # Telegram passed "/timeline 09:00 start work" through as plain text; Discord only shows registered
            # commands, so every skill gets one with a free-text argument and is forwarded verbatim.
            @tree.command(name=cmd, description=desc)
            @discord.app_commands.describe(text=SKILL_ARG_DESC)
            async def _skill(interaction: discord.Interaction, text: str = ""):
                if str(interaction.user.id) not in self.allowed_users or \
                        (interaction.guild_id and str(interaction.channel_id) not in (self._chat_id, self._hb_id)):
                    await interaction.response.send_message("not allowed", ephemeral=True)
                    return
                line = f"/{cmd} {text}".strip()
                await self._echo(interaction, line[:2000])
                deliver({"channel": self.name, "chat_id": str(interaction.channel_id), "session_key": self._chat_id,
                         "message_id": str(interaction.id), "sender_id": str(interaction.user.id),
                         "sender": interaction.user.display_name, "date": time.time(),
                         "text": line, "quoted": None, "attachments": []})

        for name, desc in registered_skills(self.skills):
            make_skill(name, desc)
        asyncio.run(self._serve(client))
        raise RuntimeError("discord client stopped")


def discord_setup(token):
    """One-time bootstrap over REST: find the server the bot was invited to, take its owner as the only
 allowed user, create #tenthlegion-chat / #tenthlegion-heartbeat if missing, and return the config block."""
    guilds = discord_rest(token, "GET", "/users/@me/guilds")
    if len(guilds) != 1:
        raise RuntimeError(f"bot is in {len(guilds)} servers, expected exactly 1: {[g['name'] for g in guilds]}")
    gid = guilds[0]["id"]
    owner = discord_rest(token, "GET", f"/guilds/{gid}")["owner_id"]
    channels = {c["name"]: c["id"] for c in discord_rest(token, "GET", f"/guilds/{gid}/channels") if c["type"] == 0}
    ids = {}
    for name, topic in (("tenthlegion-chat", i18n.t("server.discord.topic_chat")), ("tenthlegion-heartbeat", i18n.t("server.discord.topic_heartbeat"))):
        if name not in channels:
            channels[name] = discord_rest(token, "POST", f"/guilds/{gid}/channels", {"name": name, "type": 0, "topic": topic})["id"]
        ids[name] = channels[name]
    return {"bot_token": token, "guild_id": gid, "guild_name": guilds[0]["name"], "allowed_user_ids": [owner],
            "chat_channel_id": ids["tenthlegion-chat"], "heartbeat_channel_id": ids["tenthlegion-heartbeat"]}


def skill_commands(workspace):
    """(name, description) for every workspace and user-level skill, in the order Claude Code resolves them."""
    out, seen = [], set()
    for skill_md in sorted(Path(workspace).glob("skills/*/SKILL.md")) + sorted(Path.home().glob(".claude/skills/*/SKILL.md")):
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        m = re.match(r"^---\n([\s\S]*?)\n---", text)
        fm = dict((k.strip(), v.strip()) for k, v in (l.split(":", 1) for l in (m.group(1).splitlines() if m else []) if ":" in l))
        name = fm.get("name", skill_md.parent.name).lower()
        desc = fm.get("description", "").strip().strip('"\'').split("Use when")[0].strip(" \uff1a:\u3002")
        if name not in seen:
            seen.add(name)
            out.append((name, desc if desc and desc not in ("|", ">", "|-", ">-") else name))
    return out


def registered_skills(skills):
    """The skills that become Discord slash commands: valid names not shadowing a built-in, description cut to 100."""
    out, taken = [], {c for c, _ in SLASH_COMMANDS}
    for name, desc in skills:
        if name not in taken and re.fullmatch(r"[a-z0-9_-]{1,32}", name):
            out.append((name, (desc or name)[:100]))
            taken.add(name)
    return out
