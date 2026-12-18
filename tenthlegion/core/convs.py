# SPDX-License-Identifier: MIT
"""Conversations (Recent chats): the index of Tenth Legion chats on the web page, iPhone app and TenthLegion.app, and their message logs.

Design:
dev/plan/2026-12-09-tenthlegion-multi-chat-design.md. Each conversation has its own Claude session (core/convhub.py) and its
own log `<web>/conv/<id>.jsonl`; `home` is the main conversation (Discord + voice share it, its session key is the
Discord channel id as before). `<web>/chat.jsonl` stays the mirror of the newest items of every conversation, so the
modules that read his words there (blocked, remindcheck, livecheck, initiative, inboxwatch, backlog_audit) see them all.
Incognito rooms never come here. Deleting archives; only an archived one is purged.
"""

import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import ai
from . import i18n, localtz
from .config import STATE_DIR, log

HOME = "home"
HOME_TITLE = "Tenth Legion"
ID = re.compile(r"^(home|c_[0-9a-f]{8})$")
TITLE_MAX = 40
SEARCH_MAX = 60
TITLE_TIMEOUT_S = 40
TITLE_PROMPT = (i18n.t("prompts.convs.title"))


def now_stamp():
    return datetime.now(localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def clean_title(text, n=TITLE_MAX):
    t = " ".join(str(text or "").replace("\n", " ").split()).strip(" \"'\u300c\u300d\u300e\u300f\u201c\u201d\u3002.,\uff0c:\uff1a")
    if len(t) <= n:
        return t
    cut = t[:n - 1]
    if re.match(r"[A-Za-z0-9]", t[n - 1]):      # never through a word: \u300cECHO\u300d once read \u300cECH\u300d
        cut = re.sub(r"[A-Za-z0-9'_-]+$", "", cut) or cut
    return cut.rstrip(" ,.:;-\u3001\uff0c") + "\u2026"


def plain(text):
    """A message as one line of words for a search hit: Markdown marks, table bars and rules dropped."""
    t = re.sub(r"```\w*|(?m:^\s*\|?(?:\s*:?-{3,}:?\s*\|)+.*$)|(?m:^\s{0,3}(?:#{1,6}|>)\s+)", " ", str(text or ""))
    t = re.sub(r"!?\[([^\]]*)\]\((?:https?:|/)[^)\s]*\)", r"\1", t)
    t = re.sub(r"(?m)^\s*\|(.*)\|\s*$", lambda m: " \u00b7 ".join(c.strip() for c in m[1].split("|") if c.strip()), t)
    return " ".join(re.sub(r"\*\*|`", "", t).split())


def fallback_title(said):
    """His first words, cut to a sidebar title, when the model call fails."""
    t = clean_title(re.sub(r"!\[[^\]]*\]\([^)]*\)|https?://\S+", " ", said or ""), 24)
    return t or i18n.t("server.convs.new_chat")


class Store:
    """The conversation index and logs under WEB (state/web): one instance per web server, safe across threads."""

    def __init__(self, web_dir=None):
        self.dir = Path(web_dir or STATE_DIR / "web")
        self.index = self.dir / "conversations.json"
        self.logs = self.dir / "conv"
        self.lock = threading.RLock()

    # ------------------------------------------------------------ index file

    @contextmanager
    def _locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.lock, open(self.dir / "conversations.lock", "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _read(self):
        try:
            data = json.loads(self.index.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("items"), list) else {"items": []}
        except (OSError, ValueError):
            return {"items": []}

    def _write(self, data):
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.index)

    def _edit(self, cid, fn):
        with self._locked():
            data = self._read()
            item = next((c for c in data["items"] if c["id"] == cid), None)
            if item is None:
                raise KeyError(cid)
            out = fn(item, data)
            self._write(data)
            return out if out is not None else dict(item)

    # ------------------------------------------------------------ reads

    def all(self):
        return self._read()["items"]

    def get(self, cid):
        return next((dict(c) for c in self.all() if c["id"] == cid), None)

    def listing(self, archived=False, limit=None, keep=None):
        """Conversations newest first (home pinned on top of the live list); ones with no message yet are left out but KEEP."""
        rows = [c for c in self.all() if bool(c.get("archived_at")) == bool(archived)
                and (c.get("n") or c["id"] == HOME or c["id"] == keep)]
        rows.sort(key=lambda c: c.get("archived_at") if archived else c.get("last_active") or c.get("created") or "",
                  reverse=True)
        if not archived:
            rows.sort(key=lambda c: c["id"] != HOME)
        return rows[:limit] if limit else rows

    def log_path(self, cid):
        if not ID.match(cid or ""):
            raise ValueError(f"bad conversation id {cid!r}")
        return self.logs / f"{cid}.jsonl"

    # ------------------------------------------------------------ writes

    def create(self, title=""):
        with self._locked():
            data = self._read()
            cid = f"c_{secrets.token_hex(4)}"
            while any(c["id"] == cid for c in data["items"]):
                cid = f"c_{secrets.token_hex(4)}"
            stamp = now_stamp()
            item = {"id": cid, "title": clean_title(title) or i18n.t("server.convs.new_chat"), "title_auto": not title, "created": stamp,
                    "last_active": stamp, "n": 0, "archived_at": None}
            data["items"].append(item)
            self._write(data)
            return dict(item)

    def ensure_home(self):
        with self._locked():
            data = self._read()
            if not any(c["id"] == HOME for c in data["items"]):
                stamp = now_stamp()
                data["items"].insert(0, {"id": HOME, "title": HOME_TITLE, "title_auto": False, "created": stamp,
                                         "last_active": stamp, "n": 0, "archived_at": None})
                self._write(data)

    def touch(self, cid, ts=None, added=1):
        """A message landed in CID: it moves to the top of Recent (an archived one comes back, as ChatGPT does)."""
        def go(item, _):
            item["last_active"] = ts or now_stamp()
            item["n"] = int(item.get("n") or 0) + added
            item["archived_at"] = None
        try:
            return self._edit(cid, go)
        except KeyError:
            return None

    def rename(self, cid, title, auto=False):
        """His rename (AUTO False) wins for good; an automatic one only lands while the title is still automatic."""
        title = clean_title(title)
        if not title:
            raise ValueError(i18n.t("server.convs.title_empty"))

        def go(item, _):
            if auto and not item.get("title_auto", True):
                return dict(item)
            item["title"], item["title_auto"] = title, bool(auto)
        return self._edit(cid, go)

    def archive(self, cid):
        if cid == HOME:
            raise ValueError(i18n.t("server.convs.main_undeletable"))

        def go(item, _):
            item["archived_at"] = item.get("archived_at") or now_stamp()
        return self._edit(cid, go)

    def restore(self, cid):
        def go(item, _):
            item["archived_at"] = None
        return self._edit(cid, go)

    def purge(self, cid):
        """Delete an archived conversation for good: its index row and log. Returns the removed row."""
        if cid == HOME:
            raise ValueError(i18n.t("server.convs.main_undeletable"))
        with self._locked():
            data = self._read()
            item = next((c for c in data["items"] if c["id"] == cid), None)
            if item is None:
                raise KeyError(cid)
            if not item.get("archived_at"):
                raise ValueError(i18n.t("server.convs.only_archived"))
            data["items"] = [c for c in data["items"] if c["id"] != cid]
            self._write(data)
        try:
            self.log_path(cid).unlink()
        except OSError:
            pass
        return item

    # ------------------------------------------------------------ migration of the single main chat

    def migrate(self, chat_file):
        """Idempotent: the main chat's chat.jsonl becomes conv/home.jsonl, backed up first. True when it ran. When
 home.jsonl is already there, main-chat items of chat.jsonl
 it lacks are merged in by id, in time order."""
        home = self.log_path(HOME)
        if home.exists():
            added = self._fill_home(home, Path(chat_file))
            self.ensure_home()
            return added > 0
        self.logs.mkdir(parents=True, exist_ok=True)
        chat_file = Path(chat_file)
        n, last = 0, None
        if chat_file.exists():
            backup = self.dir.parent / "backup" / f"conv-{datetime.now(localtz.STORE):%Y%m%d-%H%M%S}"
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(chat_file, backup / chat_file.name)
            lines = [l for l in chat_file.read_text(encoding="utf-8").splitlines() if l.strip()]
            n = len(lines)
            try:
                last = json.loads(lines[-1]).get("ts") if lines else None
            except ValueError:
                last = None
            tmp = home.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            os.replace(tmp, home)
        else:
            home.touch()
        self.ensure_home()
        with self._locked():
            data = self._read()
            for c in data["items"]:
                if c["id"] == HOME:
                    c["n"], c["last_active"] = max(int(c.get("n") or 0), n), last or c.get("last_active")
            self._write(data)
        log.info("conversations: main chat migrated into %s (%d messages)", home, n)
        return True

    def _fill_home(self, home, chat_file):
        """Main-chat items (no conv, or conv home) in CHAT_FILE that HOME lacks, merged in by ts; both backed up first."""
        def rows(f):
            out = []
            for l in f.read_text(encoding="utf-8").splitlines() if f.exists() else []:
                try:
                    out.append(json.loads(l)) if l.strip() else None
                except ValueError:
                    continue
            return out
        have = rows(home)
        ids = {m.get("id") for m in have}
        missing = [m for m in rows(chat_file) if m.get("id") not in ids and (m.get("conv") or HOME) == HOME]
        if not missing:
            return 0
        backup = self.dir.parent / "backup" / f"conv-fill-{datetime.now(localtz.STORE):%Y%m%d-%H%M%S}"
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(home, backup / home.name)
        shutil.copy2(chat_file, backup / chat_file.name)
        merged = sorted(have + missing, key=lambda m: str(m.get("ts") or ""))
        tmp = home.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in merged), encoding="utf-8")
        os.replace(tmp, home)
        with self._locked():
            data = self._read()
            for c in data["items"]:
                if c["id"] == HOME:
                    c["n"] = int(c.get("n") or 0) + len(missing)
                    c["last_active"] = max(str(c.get("last_active") or ""), str(merged[-1].get("ts") or "")) or None
            self._write(data)
        log.info("conversations: %d main-chat messages missing from %s merged in from %s", len(missing), home, chat_file)
        return len(missing)

    # ------------------------------------------------------------ search over every conversation

    def search(self, q, limit=SEARCH_MAX):
        """Messages holding Q in any conversation (archived ones marked), newest first: {conv, title, archived, id, role, ts, snippet}."""
        k = " ".join(str(q or "").split()).lower()
        if not k:
            return []
        out = []
        for c in self.all():
            try:
                lines = self.log_path(c["id"]).read_text(encoding="utf-8").splitlines()
            except (OSError, ValueError):
                continue
            for line in lines:
                if k not in line.lower():   # cheap pre-filter on the raw line, then the text itself
                    continue
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                text = plain(m.get("text"))
                at = text.lower().find(k)
                if at < 0:
                    continue
                start = max(0, at - 24)
                out.append({"conv": c["id"], "title": c.get("title") or "", "archived": bool(c.get("archived_at")),
                            "id": m.get("id"), "role": m.get("role"), "ts": m.get("ts") or "",
                            "snippet": ("…" if start else "") + text[start:at + len(k) + 80], "at": at - start + (1 if start else 0)})
        out.sort(key=lambda r: r["ts"], reverse=True)
        return out[:limit]


def model_title(said, reply, claude_bin):
    """One small claude -p call (haiku, no tools, no CLAUDE.md) naming a conversation from its first exchange; '' on failure."""
    from .claude import claude_env
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    text = i18n.t("prompts.convs.excerpt", v1=(said or '')[:800], v3=(reply or '')[:600])
    cmd = [ai.bin("judge", claude_bin), "-p", TITLE_PROMPT + text, "--model", "haiku", "--tools", "", "--strict-mcp-config",
           "--no-session-persistence", "--disable-slash-commands", "--output-format", "json"]
    try:
        r = subprocess.run(cmd, cwd=tempfile.gettempdir(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=TITLE_TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        if data.get("is_error"):            # the AI's failure in its own words is no title
            raise RuntimeError("the call failed")
        return clean_title((data.get("result") or "").strip().splitlines()[0])
    except Exception as err:
        log.warning("conversation title call failed (%s), using his first words", type(err).__name__)
        return ""
