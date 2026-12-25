#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""First-run setup: every value AI Legion needs from its user, asked once, each with why it is asked, each skippable.

One table, QUESTIONS, lists everything the running system reads about its user (language, who they are, where they
are, how the phone reaches the Mac, chat channels, the folders each generic feature writes to, macOS settings and
permissions, MCP connectors). Groups are one screen each. A value that can be detected is detected first and only
confirmed. A skipped question keeps the stated default and never blocks. Answers go to tenthlegion/config.local.json
(and the dispatch registry's projects.local.json for the projects root); folders are created where the user chose.
The same table and the same progress (config `onboarding`: answered, skipped, done) drive the conversation that
opens a first run (onboard_chat.py: /setup on the page and `./tenthlegionctl setup` in a terminal), the grouped form "All
settings" (/setup/all, GET / POST /api/onboard) and the chat (prompts.py adds a note while setup is unfinished). Features built for one
person's own affairs are not asked; the summary ends with one line on adding such folders later.

 onboard.py run [--group G] # the terminal conversation (also the very first start, before any channel)
 onboard.py status [--json] # every question: value, default, detected, skipped, done
 onboard.py set KEY VALUE # answer one question (and apply it: create a folder,...); read back
 onboard.py skip KEY # keep the default
 onboard.py finish # mark setup done (after the summary)
 onboard.py questions [--md] # the question list: what, why, default, which code reads it
 onboard.py init # only what the service needs to start: context files from their templates, config
 onboard.py data-folder PATH # `tenthlegionctl install`: make and check the folder the user wants their data in
 onboard.py migrate # an existing install: record its current values, mark done, ask nothing
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]                 # tenthlegion/
WORKSPACE = ROOT.parent
EXAMPLE = ROOT / "config.example.json"
VERSION = 1
HOME = str(Path.home())
CN_ZONES = {"Asia/Shanghai", "Asia/Chongqing", "Asia/Harbin", "Asia/Urumqi", "Asia/Kashgar"}

try:
    from . import home as jvhome, i18n, timeline_conf
except ImportError:                                        # run as a script
    sys.path.insert(0, str(ROOT))
    from core import home as jvhome, i18n, timeline_conf   # noqa: E402
CONFIG = jvhome.config()
REGISTRY = Path(os.environ.get("DISPATCH_REGISTRY") or jvhome.registry())


# ---------------------------------------------------------------- config access

def load() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(cfg: dict):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG)


def get(cfg: dict, key: str):
    cur = cfg
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def put(cfg: dict, key: str, value):
    parts = key.split(".")
    cur = cfg
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


def registry_get(key):
    try:
        return json.loads(REGISTRY.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError):
        return None


def registry_put(key, value):
    try:
        reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        reg = {"projects": []}
    reg[key] = value
    tmp = REGISTRY.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, REGISTRY)


def tilde(p) -> str:
    s = str(p)
    return "~" + s[len(HOME):] if s.startswith(HOME) else s


# ---------------------------------------------------------------- detection

def sh(*cmd, timeout=10) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def system_zone() -> str:
    try:
        return os.readlink("/etc/localtime").split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        return "UTC"


def region_of(zone: str) -> str:
    return "cn" if zone in CN_ZONES else "global"


def full_name() -> str:
    return sh("id", "-F") or ""


def sip() -> str:
    out = sh("csrutil", "status").lower()
    return "disabled" if "disabled" in out else ("enabled" if "enabled" in out else "unknown")


def sudo_ok() -> bool:
    return subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0


def can_read(path: str) -> bool:
    try:
        with open(os.path.expanduser(path), "rb") as f:
            f.read(16)
        return True
    except OSError:
        return False


TCC_USER = Path.home() / "Library/Application Support/com.apple.TCC/TCC.db"
TCC_SYSTEM = Path("/Library/Application Support/com.apple.TCC/TCC.db")
TCC_IN_SYSTEM = {"kTCCServiceAccessibility", "kTCCServiceScreenCapture", "kTCCServiceSystemPolicyAllFiles"}


def tcc_user() -> Path:
    """This user's TCC.db: in ~/Library up to macOS 26; from 27 in a protected container only its open file names."""
    if TCC_USER.exists():
        return TCC_USER
    names = [x[1:] for x in sh("lsof", "-a", "-u", str(os.getuid()), "-c", "tccd", "-Fn").split("\n") if x.startswith("n/")]
    return next((Path(x) for x in names if x.endswith("/com.apple.TCC/TCC.db") and x != str(TCC_SYSTEM)), TCC_USER)


def tcc_clients(service: str):
    """Who holds a TCC service (bundle ids / program names), or None when the database that decides it cannot be read."""
    user = tcc_user()
    if not can_read(str(TCC_SYSTEM if service in TCC_IN_SYSTEM else user)):
        return None
    found = set()
    for db in (TCC_SYSTEM, user):
        if can_read(str(db)):
            found.update(sh("sqlite3", "-readonly", str(db),
                            f"select client from access where service='{service}' and auth_value=2").split("\n"))
    return sorted(os.path.basename(x) for x in found if x)


def tcc_granted(service: str) -> str:
    """'yes' / 'no' / 'unknown' for a TCC service (kTCCService...)."""
    who = tcc_clients(service)
    return "unknown" if who is None else "yes" if who else "no"


def own_clients() -> set:
    """The programs of this install macOS asks about: the interpreter the service runs on (every name macOS may record
 for it) and the Claude Code it starts. Another app's grant is not ours (2026-12-18: any python counted as on)."""
    ver, base = f"{sys.version_info[0]}.{sys.version_info[1]}", sys.base_prefix
    paths = {sys.executable, os.path.realpath(sys.executable), getattr(sys, "_base_executable", sys.executable),
             f"{base}/bin/python{ver}", f"{base}/bin/python3", f"{base}/Resources/Python.app/Contents/MacOS/Python",
             str(Path(__file__).resolve().parents[1] / "bin" / "claude")}
    claude = claude_path()
    return {os.path.realpath(x) for x in paths | ({claude} if claude else set())} | paths


def tcc_own(service: str) -> list:
    """Which of own_clients hold SERVICE (full client paths), or None when the database that decides it cannot be read."""
    db = TCC_SYSTEM if service in TCC_IN_SYSTEM else tcc_user()
    if not can_read(str(db)):
        return None
    mine = own_clients()
    rows = sh("sqlite3", "-readonly", str(db), f"select client from access where service='{service}' and auth_value=2").split("\n")
    return sorted(x for x in rows if x and (x in mine or os.path.realpath(x) in mine))


def tcc_on(service: str) -> str:
    """'yes' / 'no' / 'unknown': is SERVICE granted to this install's own programs."""
    got = tcc_own(service)
    return "unknown" if got is None else "yes" if got else "no"


def claude_path() -> str:
    path = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    return path if os.path.exists(path) else ""


def ai_state(lang=None) -> dict:
    """The AI connection as ai.setup.state gives it; without that package, Claude Code's own sign-in alone."""
    try:
        from ai import setup as ai_setup
        return ai_setup.state(lang or i18n.lang())
    except ImportError:
        pass
    path, signed = claude_path(), False
    if path:
        try:
            signed = bool(json.loads(sh(path, "auth", "status", timeout=8) or "{}").get("loggedIn"))
        except (ValueError, AttributeError):
            signed = False
    login = "claude auth login" if path else "curl -fsSL https://claude.ai/install.sh | bash"
    return {"ready": signed, "current": "claude", "options": [
        {"id": "claude", "name": "Claude Code", "installed": bool(path), "signed_in": signed, "detail": "", "need": "",
         "lose": [], "kind": "cli", "login": login, "key_url": "", "models": [], "recommended": True}]}


# ---------------------------------------------------------------- the question table

def Q(key, group, kind="text", default=None, detect=None, options=None, used_by=(), apply=None, check=None,
      store="config", optional=True, derive=None, when=None, form_only=False):
    """One question. kind: choice / text / path / secret / number / check (a status shown with how to fix it, no
 value) / ai (the AI connection, ai_state). default may be a callable of the current config; detect suggests a value; apply runs after an answer.
 when(cfg): asked only while it holds; form_only: a habit with a good default, shown in "All settings" and not asked."""
    return dict(key=key, group=group, kind=kind, default=default, detect=detect, options=options or [],
                used_by=list(used_by), apply=apply, check=check, store=store, optional=optional, derive=derive,
                when=when, form_only=form_only)


def mkdir(value):
    if value:
        Path(os.path.expanduser(value)).mkdir(parents=True, exist_ok=True)


def mkdirs(values):
    for v in values or []:
        mkdir(v)


def relay_default(cfg):
    return ""


def maps_default(cfg):
    return "amap" if (get(cfg, "region") or region_of(get(cfg, "timezone") or system_zone())) == "cn" else "apple"


GROUPS = ["language", "ai", "you", "connect", "channels", "folders", "system", "mcp", "summary"]

QUESTIONS = [
    Q("language", "language", "choice", i18n.DEFAULT, options=list(i18n.LANGS),
      used_by=["core/i18n.py lang(): every interface string (web, iPhone, Mac, notices, pushes)",
               "core/prompts.py + dispatch/dispatch.py: the language replies and reports are written in"]),
    Q("ai.roles", "ai", "ai",
      used_by=["ai/: which AI runs the chat, the dispatched agents and the small judgements"]),
    Q("owner.name", "you", default="", detect=full_name,
      used_by=["core/owner.py name(): web page header, passkey user name, message sender labels"]),
    Q("owner.address", "you", default=lambda c: get(c, "owner.name") or "",
      used_by=["core/owner.py address(): how AI Legion addresses you in replies, voice greeting (voicechat/realtime.py)"]),
    Q("owner.formal", "you", default=lambda c: get(c, "owner.name") or "",
      used_by=["voicechat/quick.py, talker.py: the polite form in spoken holding lines"]),
    Q("owner.profile", "you", default="",
      used_by=["voicechat/brain.py PERSONA: who you are, in a few words, for the voice persona"]),
    Q("owner.context", "you", default="",
      used_by=["core/inboxwatch.py SYSTEM: your situation, so incoming SMS / mail is screened for what matters to you"]),
    Q("timezone", "you", "text", default=lambda c: system_zone(), detect=system_zone,
      apply=lambda v: _record_zone_once(v),
      used_by=["core/localtz.py name(): every time shown to you (Timeline, reminders, plans, quiet hours)",
               "record_timezone (set once from it): the clock of every stored record"]),
    Q("region", "you", "choice", default=lambda c: region_of(get(c, "timezone") or system_zone()),
      detect=lambda: region_of(system_zone()), options=["global", "cn"],
      used_by=["web/funnel.py RESOLVERS: which DNS resolvers are tried first (cn: one reachable inside China first)",
               "core/onboard.py: the default map provider offered below"]),
    Q("link.relay", "connect", "text", default=relay_default,
      used_by=["link/base.py relays(): the relay your phone reaches the Mac through (see tenthlegion/link/relay)"]),
    Q("link.relays", "connect", "text", default=lambda c: [],
      used_by=["link/base.py relays(): fallback relay addresses, comma separated"]),
    Q("maps", "connect", "choice", default=maps_default, options=["apple", "google", "amap"],
      used_by=["core/endpoints.py map_links(): the preferred directions link; amap adds an Amap link anywhere"]),
    Q("link.notify.imessage_to", "connect", default="",
      used_by=["link/notify.py: phone notifications by iMessage to your own number when no app or web push takes them",
               "core/starve.py: the alert when the service is starved"]),
    Q("inbox_watch.ignore_senders", "connect", default=lambda c: [x for x in [get(c, "link.notify.imessage_to")] if x],
      used_by=["core/inboxwatch.py: your own number(s), whose self-notifications are not screened"]),
    Q("inbox_watch.enabled", "connect", "choice", default=True, options=[True, False],
      used_by=["core/main.py: new SMS / iMessage / mail screened and pushed within a minute (needs Full Disk Access)"]),
    Q("discord.bot_token", "channels", "secret", default="",
      used_by=["channels/discord_channel.py (run ./tenthlegionctl discord-setup for the guild and channel ids)"]),
    Q("telegram.bot_token", "channels", "secret", default="",
      used_by=["channels/telegram.py"]),
    Q("telegram.allowed_chat_ids", "channels", "text", default=lambda c: [],
      used_by=["channels/telegram.py: the only Telegram accounts AI Legion answers"]),
    Q("channels", "channels", "text", default=lambda c: ["web"],
      used_by=["channels/__init__.py: which chat channels start (web, discord, telegram)"]),
    Q("web.port", "channels", "number", default=8787, used_by=["web/server.py: the page on this Mac"]),
    Q("scan_roots", "folders", "path", store="registry", default=lambda c: ["~/Projects"], apply=mkdirs,
      used_by=["dispatch/registry.py scan_roots(): where projects live; dispatch.py new creates new ones here"]),
    Q("initiative.home", "folders", "path", default="~/AI Legion/Initiative", apply=mkdir,
      used_by=["initiative/home.py: the one folder idle-time work may write to (OS-enforced)"]),
    Q("mcp_home", "folders", "path", default=lambda c: (_first_root() + "/mcps"), apply=mkdir,
      used_by=["tools/hb_doctor.py mcps_root(): where connector faults are diagnosed (your own MCP servers' folder)"]),
    Q("reminders_list", "folders", "text", default="AI Legion",
      used_by=["skills/reminders-date/*.swift, dispatch/blocked.py, pending.py, remindcheck.py: the Reminders list "
               "for dated important items"]),
    Q("timeline.store", "folders", "choice", default=lambda c: "notes" if timeline_conf.in_notes(c) else "local", options=list(timeline_conf.STORES),
      used_by=["skills/timeline/notes_store.py: where the weekly plan and time log are kept"]),
    Q("notes.timeline", "folders", "text", default="Timeline", when=timeline_conf.in_notes,
      used_by=["skills/timeline/tl_service.py: the Apple Notes folder of the weekly time log and plan"]),
    Q("timeline.windows", "folders", "text", default=timeline_conf.window_list, form_only=True,
      used_by=["skills/timeline/tl_line.py WINDOWS: the hours plans are laid into; the last one ends the day"]),
    Q("timeline.daily_summary", "folders", "choice", default=True, options=[True, False], form_only=True,
      used_by=["skills/timeline/tl_service.py duties: a closing summary line for every day"]),
    Q("timeline.categories", "folders", "text", default=lambda c: [], form_only=True,
      used_by=["skills/timeline/tl_ops.py template: what a day's summary is sorted by"]),
    Q("timeline.record", "folders", "text", default="", form_only=True,
      used_by=["skills/timeline/tl_ops.py template: what to record and what to leave out"]),
    Q("evidence_home", "folders", "path", default="~/AI Legion/Proofs", apply=mkdir,
      used_by=["dispatch/proofshot.py: where screenshots of every errand's key steps are kept, with their index"]),
    Q("vault_cli", "folders", "path", default="",
      used_by=["core/vault.py, core/veil.py: a password vault CLI; empty = passwords typed in chat are only masked"]),
    Q("system.sip", "system", "check", check=lambda: sip(),
      used_by=["permission grants from the command line (TCC databases), app automation that injects into apps"]),
    Q("system.sudo", "system", "check", check=lambda: "yes" if sudo_ok() else "no",
      used_by=["tenthlegionctl install steps, permission repair, Spotlight exclusions"]),
    Q("system.full_disk", "system", "check", check=lambda: "yes" if can_read("~/Library/Messages/chat.db") else "no",
      used_by=["core/inboxwatch.py (Messages, Mail), skills/daily-check"]),
    Q("system.accessibility", "system", "check", check=lambda: tcc_on("kTCCServiceAccessibility"),
      used_by=["tools/wincap.py text of windows, voice push-to-talk hot key, app automation"]),
    Q("system.screen", "system", "check", check=lambda: tcc_on("kTCCServiceScreenCapture"),
      used_by=["tools/wincap.py window screenshots (proof screenshots of errands)"]),
    Q("system.automation", "system", "check", check=lambda: tcc_on("kTCCServiceAppleEvents"),
      used_by=["Notes (Timeline), Reminders, Mail read through AppleScript"]),
    Q("system.microphone", "system", "check", check=lambda: tcc_on("kTCCServiceMicrophone"),
      used_by=["voicechat/: talking to AI Legion on the Mac"]),
    Q("system.reminders", "system", "check", check=lambda: tcc_on("kTCCServiceReminders"),
      used_by=["skills/reminders-date: EventKit reminders with an explicit time zone"]),
    Q("mcp.connectors", "mcp", "check", check=lambda: _connectors(),
      used_by=["dispatch/toolset.py: which MCP servers a dispatched job may start (from ~/.claude.json)"]),
]
BY_KEY = {q["key"]: q for q in QUESTIONS}
RECOMMENDED_MCP = [
    ("github", "claude mcp add --transport http github https://api.githubcopilot.com/mcp/"),
    ("playwright", "claude mcp add playwright -- npx @playwright/mcp@latest"),
]
NOT_ASKED = ("Features built around one person's own affairs (job-hunting pipelines, private ledgers, course "
             "folders, chat-app readers) are not set up here.")


def _first_root() -> str:
    roots = registry_get("scan_roots") or ["~/Projects"]
    return roots[0].rstrip("/")


def _record_zone_once(zone):
    cfg = load()
    if not cfg.get("record_timezone"):
        cfg["record_timezone"] = zone
        save(cfg)


def _connectors() -> str:
    """Recommended connectors present in ~/.claude.json, the file dispatch/toolset.py picks servers from."""
    try:
        names = set(json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8")).get("mcpServers") or {})
    except (OSError, ValueError, AttributeError):
        names = set()
    have = [n for n, _ in RECOMMENDED_MCP if n in names]
    return f"{len(have)}/{len(RECOMMENDED_MCP)}" + (f" ({', '.join(have)})" if have else "")


# ---------------------------------------------------------------- state

def default_of(q, cfg):
    d = q["default"]
    return d(cfg) if callable(d) else d


def value_of(q, cfg):
    if q["store"] == "registry":
        return registry_get(q["key"])
    return get(cfg, q["key"])


def applies(q, cfg) -> bool:
    return not q["when"] or bool(q["when"](cfg))


def setup(cfg=None) -> dict:
    cfg = load() if cfg is None else cfg
    return cfg.get("onboarding") or {}


def text(key, lang=None) -> str:
    """i18n.t with this module's own wording (onboard.chat.*) when another package's strings are not installed."""
    got = i18n.t(key, lang)
    if got != key:
        return got
    own = key.replace("onboard.", "onboard.chat.own.", 1)
    got = i18n.t(own, lang)
    return got if got != own else ""


def progressed(cfg=None) -> set:
    """Keys the user answered or skipped, in whichever front end."""
    ob = setup(cfg)
    return set(ob.get("answered") or []) | set(ob.get("skipped") or [])


def mark(key, skip=False, cfg=None) -> dict:
    """Record KEY as answered (or skipped) in config `onboarding`; saves unless CFG is the caller's to save."""
    mine = load() if cfg is None else cfg
    ob = mine.setdefault("onboarding", {})
    for name, on in (("answered", not skip), ("skipped", skip)):
        keys = set(ob.get(name) or [])
        (keys.add if on else keys.discard)(key)
        ob[name] = sorted(keys)
    if cfg is None:
        save(mine)
    return ob


def mark_later(on: bool):
    """The user stopped setup for now (the home page opens meanwhile) or came back to it."""
    cfg = load()
    ob = cfg.get("onboarding") or {}
    if ob.get("done") is False and bool(ob.get("later")) != on:
        ob["later"] = on
        save(cfg)


def channel_ready(cfg, name) -> bool:
    """Whether a chat channel has everything config.load_config insists on (a half-set one stops the service)."""
    need = {"discord": ("bot_token", "guild_id", "allowed_user_ids", "chat_channel_id"),
            "telegram": ("bot_token", "allowed_chat_ids")}.get(name, ())
    return name == "web" or bool(need) and all((cfg.get(name) or {}).get(k) for k in need)


def option(key, value, lang) -> str:
    """One choice in the words the conversation uses for it."""
    word = str(value).lower() if isinstance(value, bool) else value
    own = f"onboard.chat.opt.{key}.{word}"
    return i18n.t(own if own in i18n.table(lang) else f"onboard.opt.{word}", lang)


def state(lang=None) -> dict:
    """Everything a front end shows: groups of questions with text, current value, default, detected value."""
    cfg = load()
    ob = setup(cfg)
    lang = lang or i18n.lang()
    groups = []
    for g in GROUPS:
        items = []
        for q in (x for x in QUESTIONS if x["group"] == g and applies(x, cfg)):
            item = {"key": q["key"], "kind": q["kind"], "options": q["options"],
                    "labels": dict(i18n.LANGS) if q["key"] == "language" else
                    {str(o).lower() if isinstance(o, bool) else o: option(q["key"], o, lang) for o in q["options"]},
                    "ask": text(f"onboard.q.{q['key']}.ask", lang),
                    "why": text(f"onboard.q.{q['key']}.why", lang),
                    "skipped": q["key"] in (ob.get("skipped") or []), "answered": q["key"] in (ob.get("answered") or [])}
            if q["kind"] == "ai":
                item["ai"] = ai_state(lang)
                item["status"] = "yes" if item["ai"].get("ready") else "no"
                item["fix"] = next((o["login"] for o in item["ai"].get("options") or [] if o.get("login")), "")
            elif q["kind"] == "check":
                item["status"] = q["check"]()
                item["fix"] = i18n.t(f"onboard.q.{q['key']}.fix", lang)
            else:
                item["value"] = value_of(q, cfg)
                item["default"] = default_of(q, cfg)
                if q["detect"]:
                    item["detected"] = q["detect"]()
                if q["kind"] == "secret" and item["value"]:
                    item["value"] = "••••"
            items.append(item)
        groups.append({"id": g, "title": text(f"onboard.group.{g}", lang),
                       "intro": text(f"onboard.group.{g}.intro", lang), "questions": items})
    ui = {k[len("onboard.btn."):]: v for k, v in i18n.table(lang).items() if k.startswith("onboard.btn.")}
    return {"done": bool(ob.get("done")), "version": VERSION, "language": cfg.get("language") or i18n.DEFAULT,
            "groups": groups, "not_asked": i18n.t("onboard.not_asked", lang), "ui": ui}


def _yes(raw) -> bool:
    """A yes typed in any installed language (patterns.onboard.yes)."""
    return bool(re.fullmatch(i18n.pattern("patterns.onboard.yes"), str(raw).strip().lower()))


def parse(q, raw):
    """A typed answer -> the stored value."""
    if q["kind"] == "number":
        return int(raw)
    if q["kind"] == "choice" and q["options"] and isinstance(q["options"][0], bool):
        # The form sends the stored value itself, in no language: read as a word, "true" was a no on a Chinese install, and
        # Next on the page turned the inbox watch off.
        plain = str(raw).strip().lower()
        return plain == "true" if plain in ("true", "false") else _yes(raw)
    if q["key"] == "timeline.windows":
        return timeline_conf.parse_windows(raw) if raw else []
    if q["key"] in ("timeline.categories", "channels", "link.relays", "inbox_watch.ignore_senders", "scan_roots",
                    "telegram.allowed_chat_ids"):
        items = [x.strip() for x in str(raw).split(",") if x.strip()] if isinstance(raw, str) else list(raw)
        return [tilde(os.path.expanduser(x)) for x in items] if q["kind"] == "path" else items
    if q["kind"] == "path" and isinstance(raw, str) and raw:
        return tilde(os.path.expanduser(raw.strip()))
    if q["kind"] == "choice" and q["options"] and raw not in q["options"]:
        raise ValueError(f"{q['key']}: one of {q['options']}")
    return raw.strip() if isinstance(raw, str) else raw


def answer(key, raw=None, skip=False) -> dict:
    """Answer (or skip) one question, apply it, read it back: {"key", "value", "skipped"}."""
    q = BY_KEY.get(key)
    if not q or q["kind"] in ("check", "ai"):
        raise KeyError(f"no question {key}")
    cfg = load()
    kept = value_of(q, cfg) if skip and key not in (setup(cfg).get("answered") or []) else None   # set before setup asked
    value = parse(q, raw) if not skip else kept if kept not in (None, "", []) else default_of(q, cfg)
    if key == "channels":
        wait = [c for c in value if not channel_ready(cfg, c)]
        if wait:
            raise ValueError(i18n.t("onboard.chat.channel_wait", name=", ".join(wait)))
    if q["store"] == "registry":
        registry_put(key, value)
    else:
        put(cfg, key, value)
    mark(key, skip, cfg)
    save(cfg)
    if q["apply"] and value not in (None, "") and not (skip and q["kind"] == "path"):   # a skipped folder is made on first use
        q["apply"](value)
    back = value_of(q, load())
    return {"key": key, "value": back, "skipped": skip}


def finish():
    cfg = load()
    keep_store(cfg)                                        # decided before "done" is set: that reads as an older install
    ob = cfg.setdefault("onboarding", {})
    ob.pop("later", None)
    ob.update(done=True, version=VERSION, at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    cfg.setdefault("record_timezone", cfg.get("timezone") or system_zone())
    save(cfg)
    return ob


def keep_store(cfg) -> bool:
    """Write down where CFG's Timeline is kept when it does not say (timeline_conf.store); True when it was added."""
    if (cfg.get("timeline") or {}).get("store"):
        return False
    put(cfg, "timeline.store", timeline_conf.store(cfg))
    return True


def settle_timeline():
    """At service start: an install from before the choice existed gets it written once, so nothing later can change it."""
    cfg = load()
    if cfg and keep_store(cfg):
        save(cfg)


def done() -> bool:
    return bool(setup().get("done"))


TEMPLATES = ("AGENTS", "context/SOUL", "context/IDENTITY", "context/USER", "context/HEARTBEAT")   # what core/prompts.py loads and a checkout lacks


def seed_context(root=None) -> list:
    """Copy NAME.example.md to NAME.md for each template shipped with the checkout; an existing file is never touched."""
    src_root = Path(root or WORKSPACE)
    root, made = Path(root or jvhome.root() or WORKSPACE), []
    for name in TEMPLATES:
        try:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            with open(src_root / f"{name}.example.md", encoding="utf-8") as src, open(root / f"{name}.md", "x", encoding="utf-8") as dst:
                dst.write(src.read())
            made.append(f"{name}.md")
        except OSError:
            continue
    return made


def bootstrap() -> bool:
    """A clean checkout: its starting context files and the smallest config the service starts with (web page only,
 setup pending). True when a config was created."""
    seed_context()
    if CONFIG.exists():
        return False
    save({"workspace": tilde(WORKSPACE), "channels": ["web"], "language": i18n.DEFAULT,
          "timezone": system_zone(), "web": {"port": 8787}, "evidence_home": BY_KEY["evidence_home"]["default"],
          "timeline": {"store": "local"}, "onboarding": {"done": False, "version": VERSION},
          # Developer upkeep stays off on a new install: pushing its repos to GitHub is outward, nightly test runs cost the Mac.
          "autopush": {"enabled": False}, "nightly_tests": {"enabled": False}})
    if not REGISTRY.exists():
        registry_put("scan_roots", ["~/Projects"])
    return True


def data_folder(raw) -> str:
    """The folder named at install time for everything that belongs to the user, made and proven writable; ValueError says why not."""
    from core import onboard_chat
    full = Path(os.path.abspath(os.path.expanduser(raw.strip())))
    fault = onboard_chat.folder_fault(full)
    error = i18n.t(f"onboard.chat.fault_{fault}", "en", value=tilde(full)) if fault else onboard_chat.make_folder(full)
    if error:
        raise ValueError(error.replace("**", ""))
    return str(full)


def migrate() -> dict:
    """An existing install keeps every value it has; only setup's own record and missing new keys are written."""
    cfg = load()
    cfg.setdefault("language", "en")
    cfg.setdefault("record_timezone", cfg.get("timezone") or system_zone())
    ob = cfg.setdefault("onboarding", {})
    ob.update(done=True, version=VERSION, migrated=True)
    keep_store(cfg)
    save(cfg)
    return ob


def chat_note() -> str:
    """The chat prompt's line while a fresh install's setup is unfinished ("" once done, and for older installs)."""
    if not CONFIG.exists() or setup().get("done") is not False:
        return ""
    missing = [q["key"] for q in QUESTIONS if q["kind"] not in ("check", "ai") and not q["form_only"] and applies(q, load())
               and q["key"] not in progressed()]
    return ("[Runtime first-run setup: not finished. Its own conversation is on the page at /setup (or `./tenthlegionctl "
            "setup`) and continues where it stopped: say so once, in one line, then do what the user asked. If they "
            "would rather do it here, ask one thing at a time and write each answer with `python3 tenthlegion/core/onboard.py set KEY VALUE` (skip KEY to keep the "
            "default), read it back with `onboard.py status`, and end with `onboard.py finish` after showing the "
            f"summary. Still open: {', '.join(missing[:20]) or 'only the summary'}.]")


# ---------------------------------------------------------------- terminal conversation

def show(v):
    if isinstance(v, list):
        return ", ".join(map(str, v)) or "-"
    return "-" if v in (None, "") else str(v)


def run(group=None, inp=input, out=print):
    """The terminal form of the setup conversation (onboard_chat.py), one line of input per answer."""
    from core import onboard_chat
    return onboard_chat.run(group, inp, out)


def summary(lang=None, out=print):
    st = state(lang)
    out(f"\n== {i18n.t('onboard.group.summary', lang)} ==")
    for g in st["groups"]:
        for item in g["questions"]:
            v = item.get("status") if item["kind"] in ("check", "ai") else show(item["value"])
            out(f"  {item['key']:30} {v}{'  (' + i18n.t('onboard.skipped', lang) + ')' if item['skipped'] else ''}")
    out("\n" + st["not_asked"])


def questions_md(lang="en") -> str:
    rows = ["| # | Key | Group | Asks | Why | Default | Read by |", "|---|---|---|---|---|---|---|"]
    cfg = {}
    for n, q in enumerate(QUESTIONS, 1):
        d = "(status check)" if q["kind"] in ("check", "ai") else show(default_of(q, cfg))
        k = q["key"]
        rows.append(f"| {n} | `{k}` | {q['group']} | {text(f'onboard.q.{k}.ask', lang)} | "
                    f"{text(f'onboard.q.{k}.why', lang)} | {d} | {'<br>'.join(q['used_by'])} |")
    return "\n".join(rows)


def main(argv):
    cmd = argv[:1]
    if cmd == ["run"]:
        run(argv[2] if argv[1:2] == ["--group"] else None)
    elif cmd == ["status"]:
        st = state()
        print(json.dumps(st, ensure_ascii=False, indent=1) if "--json" in argv else "")
        if "--json" not in argv:
            summary()
            print(f"\ndone: {st['done']}")
    elif cmd == ["set"] and len(argv) >= 3:
        print(json.dumps(answer(argv[1], " ".join(argv[2:])), ensure_ascii=False))
    elif cmd == ["skip"] and len(argv) == 2:
        print(json.dumps(answer(argv[1], skip=True), ensure_ascii=False))
    elif cmd == ["finish"]:
        print(json.dumps(finish(), ensure_ascii=False))
    elif cmd == ["questions"]:
        print(questions_md(argv[2] if argv[1:2] == ["--lang"] else "en"))
    elif cmd == ["data-folder"] and len(argv) == 2:
        try:
            print(data_folder(argv[1]))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
    elif cmd == ["init"]:
        bootstrap()
    elif cmd == ["migrate"]:
        print(json.dumps(migrate(), ensure_ascii=False))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
