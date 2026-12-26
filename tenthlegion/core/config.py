# SPDX-License-Identifier: MIT
"""Paths, config loading, logging, small JSON state helpers and the fixed-path claude binary."""

import filecmp
import json
import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import home as jvhome
from . import localtz
from . import steady

TENTHLEGION = Path(__file__).resolve().parent.parent          # tenthlegion/
WORKSPACE = TENTHLEGION.parent
CONFIG_FILE = jvhome.own_config()
STATE_DIR = jvhome.state()   # core/home.py; tests point this at a temp dir
LOG_DIR = STATE_DIR / "logs"
MEDIA_DIR = STATE_DIR / "media"
SESSION_FILE = STATE_DIR / "sessions.json"
HEARTBEAT_FILE = STATE_DIR / "heartbeat_last.json"
HEARTBEAT_REPORT_FILE = STATE_DIR / "heartbeat_report.json"   # the newest round's replies, for the web page (core/hb_report.py)
DRYRUN_FILE = STATE_DIR / "dryrun_last.json"
WATCHDOG_FILE = STATE_DIR / "watchdog.json"
RESTART_FILE = STATE_DIR / "restart_notice.json"

log = logging.getLogger("tenthlegion")


def load_config():
    path = CONFIG_FILE
    if not path.exists():
        from . import onboard   # a clean checkout: start with the web page only, first-run setup asks the rest
        onboard.bootstrap()
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("workspace"):
        sys.exit("config.local.json: 'workspace' is required")
    # Channel selection: explicit `channels` list, else discord if configured, else legacy top-level Telegram keys.
    if not cfg.get("channels"):
        cfg["channels"] = ["discord"] if cfg.get("discord") else ["telegram"] if cfg.get("bot_token") else ["web"]
    for name in cfg["channels"]:
        block = cfg.get(name) or (cfg if name == "telegram" else {})
        need = {"telegram": ("bot_token", "allowed_chat_ids"),
                "discord": ("bot_token", "guild_id", "allowed_user_ids", "chat_channel_id")}.get(name, ())
        for key in need:
            if not block.get(key):
                sys.exit(f"config.local.json: '{name}.{key}' is required (run: ./tenthlegionctl discord-setup)")
    cfg["workspace"] = str(Path(cfg["workspace"]).expanduser())
    cfg.setdefault("claude_bin", "claude")
    cfg.setdefault("model", "opus")
    cfg.setdefault("timezone", localtz.DEFAULT)
    cfg.setdefault("session_reset_hour", 4)
    cfg.setdefault("chat_timeout_min", 60)
    cfg["chat_effort"] = "medium"  # a previous persistent override must not affect later turns
    cfg.setdefault("router", False)         # classifier before the chat session (core/router.py); off since AI Legion routes itself
    cfg.setdefault("web", {})
    cfg.setdefault("heartbeat", {})
    hb = cfg["heartbeat"]
    hb.setdefault("enabled", True)
    hb.setdefault("every_minutes", 60)
    hb.setdefault("quiet_hours", [0, 6])
    hb.setdefault("step_timeout_min", 45)
    hb.setdefault("steps", [])
    return cfg


def sync_claude_bin(cfg):
    # bin/claude is a fixed-path copy (TCC grants bind to the path); keep it byte-identical to the
    # globally installed Claude Code so model aliases like "opus" track the latest release.
    dst = Path(cfg["claude_bin"])
    if dst.parent != TENTHLEGION / "bin":
        return
    src = shutil.which("claude", path=os.pathsep.join([str(Path.home() / ".local/bin"), os.environ.get("PATH", "")]))
    if not src:
        return
    src = Path(src).resolve()
    if dst.exists() and src.stat().st_size == dst.stat().st_size and filecmp.cmp(src, dst, shallow=False):
        return
    tmp = dst.with_suffix(".new")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        ver = subprocess.run([str(dst), "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        log.info("bin/claude refreshed from %s (%s)", src, ver)
    except Exception as e:
        log.error("bin/claude refresh failed: %s", e)
        tmp.unlink(missing_ok=True)


class VeilFormatter(logging.Formatter):
    """tenthlegion.log and stdout lines pass through the veil codebook before they are written."""

    def format(self, record):
        line = super().format(record)
        try:
            from . import veil
            return veil.text(line)
        except Exception:
            return line


def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = VeilFormatter("%(asctime)s %(levelname)s %(threadName)s %(message)s")
    fh = logging.handlers.RotatingFileHandler(LOG_DIR / "tenthlegion.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[fh, sh])


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data, again=False):
    """AGAIN: a file looked at every few seconds and mostly unchanged: the same content is not written again (core/steady.py)."""
    if again:
        steady.once(path, json.dumps(data, ensure_ascii=False, indent=2))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
