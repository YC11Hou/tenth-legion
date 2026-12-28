# SPDX-License-Identifier: MIT
"""Conversations (Recent chats): the index of AI Legion chats on the web page, iPhone app and TenthLegion.app, and their message logs.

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
from .home import desk
from .config import STATE_DIR, log

HOME = "home"
RETITLE = "retitle-all"         # reason of a naming by the `retitle` command
HOME_TITLE = "AI Legion"
ID = re.compile(r"^(home|c_[0-9a-f]{8})$")
TITLE_MAX = 40
SEARCH_MAX = 60
TITLE_TIMEOUT_S = 90
TITLE_MODEL = "opus"            #: the latest Opus, never a small model; config `conv_title_model` overrides
RETITLE_GROWTH = 2.5            # named again once it holds this many times the messages it had when last named...
RETITLE_MIN_NEW = 6             #... and at least this many more
RESUME_GAP_H = 2                # a message after this long a pause opens a new stretch (often a new matter)...
RESUME_MIN_NEW = 4              #... named again once it holds this many new messages...
RESUME_GROWTH = 1.3             #... and has grown this much: a few new words never change what a long one is about
RETRY_MIN = 10                  # a failed naming is tried again on a reply this long after it
DIGEST_MAX = 6000               # characters of the whole conversation one naming call reads
TITLE_RULE = 2                  # the naming rules a title was made by (`title_rule` of its row); raise it when they change
PAST_MAX = 5                    # earlier titles of the conversation a naming call is shown
OTHERS_MAX = 20                 # titles of other conversations it is shown, so two on a like theme stay apart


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


HOUSE_TERMS = ((re.compile(r"(?<![A-Za-z])tokens?(?![A-Za-z])", re.I), "Token"),)


def shown_title(c):
    """A conversation's title as lists show it: an automatic one in the house spelling of terms (Token, never token),
 so one list never spells a word two ways; a title he gave stays exactly his (M0003, 12/18)."""
    t = c.get("title") or ""
    if c.get("title_auto", True):
        for rx, word in HOUSE_TERMS:
            t = rx.sub(word, t)
    return t


# What Markdown writes for the eye of a renderer only: fences, table rules, rulers, heading and quote marks.
_MARKS = re.compile(r"```[^\n]*|(?m:^\s*\|?(?:\s*:?-{3,}:?\s*\|)+.*$)|(?m:^[ \t]*(?:[-*_][ \t]*){3,}$)|(?m:^\s{0,3}(?:#{1,6}|(?:>\s?)+)[ \t]+)")
_ITEM = re.compile(r"(?m)^[ \t]*(?:[-*+\u2022]|\d{1,3}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?")
_PAIRS = re.compile(r"(\*\*|~~)(?=\S)(.+?)(?<=\S)\1|(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])", re.S)


def plain(text):
    """A message as one line of words for a search hit: no Markdown mark left; list items and table cells parted by a middle dot."""
    t = _MARKS.sub(" ", str(text or ""))
    t = re.sub(r"!?\[([^\]]*)\]\((?:<[^>\n]*>|(?:https?:|rich:|file:|/)[^)\s]*)\)", r"\1", t)
    t = re.sub(r"(?m)^\s*\|(.*)\|\s*$", lambda m: " \u00b7 ".join(c.strip() for c in m[1].split("|") if c.strip()), t)
    t = _PAIRS.sub(lambda m: m[2] or m[3], _ITEM.sub(" \u00b7 ", t))
    t = " ".join(re.sub(r"\*\*|`", "", t).split())
    t = re.sub(r"(?<=[\uff1a\u3002\uff1b\uff0c]) \u00b7 ?|(?<=[:;,.]) \u00b7(?= )|^\u00b7 | \u00b7(?= \u00b7 |$)", "", t)
    return t


LEAD, TAIL = 24, 80             # how much of the message stands before and after the words searched for


def snippet(text, at, n):
    """(the part of TEXT around TEXT[at:at+n], where the hit is in it): an ellipsis wherever it was cut, never through a Latin word or number."""
    start, end = max(0, at - LEAD), min(len(text), at + n + TAIL)
    word = re.compile(r"[A-Za-z0-9_'-]")
    if start:
        while start < at and word.match(text[start - 1]) and word.match(text[start]):
            start += 1
        start += len(text[start:at]) - len(text[start:at].lstrip(" .\u2026\u00b7,\uff0c\u3002\u3001;\uff1b:\uff1a"))
    if end < len(text):
        back = end
        while back > at + n and word.match(text[back - 1]) and word.match(text[back]):
            back -= 1
        end = back if back > at + n else end    # one word longer than the room (a link): cut in it
        end = max(at + n, len(text[:end].rstrip(" .\u2026\u00b7,\uff0c\u3001;\uff1b:\uff1a")))
    head, tail = "\u2026" if start else "", "\u2026" if end < len(text) else ""
    return head + text[start:end] + tail, at - start + len(head)


def fallback_title(said, reply=""):
    """His first words (else the reply's), cut to a sidebar title, when the model call fails; never New chat while either has words."""
    for text in (said, reply):
        t = clean_title(plain(re.sub(r"!\[[^\]]*\]\([^)]*\)|https?://\S+", " ", text or "")), 24)
        if t:
            return t
    return i18n.t("server.convs.new_chat")


NOTICE = re.compile(r"^(?:\u23f8|\u25b6|\u23f9|\u23f3|\u23f0|\u23f1|\U0001f501|\U0001f4cc|\U0001f5bc)")


def notice(item):
    """A service status line in the log (agent paused / resumed / queued, timed dispatch, picture checkpoint): never
 what the conversation is about."""
    return item.get("role") == "tenthlegion" and not item.get("trace") and bool(NOTICE.match((item.get("text") or "").strip()))


def placeholder(title):
    """True for an empty title or the New chat placeholder in any interface language."""
    t = (title or "").strip()
    return not t or t in {i18n.t("server.convs.new_chat", code) for code in ("zh-CN", "en")}


def _stamp_age_h(stamp, now):
    try:
        return (now - datetime.fromisoformat(stamp).replace(tzinfo=localtz.STORE)).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def title_due(item, now=None):
    """Why conversation ITEM is named (again) at this reply: first / grown / resumed, or '' (his own title, not due,
 or a failure retried too soon). Pure: reads only the row, so the event loop can ask it for free."""
    n = int(item.get("talk", item.get("n") or 0) or 0) if item else 0
    if not item or item.get("id") == HOME or not item.get("title_auto", True) or n < 2:
        return ""
    now = now or datetime.now(localtz.STORE)
    tried = _stamp_age_h(item.get("title_try_at"), now)
    if tried is not None and tried * 60 < RETRY_MIN:
        return ""
    named = int(item.get("title_n") or 0)
    if not named or placeholder(item.get("title")):
        return "first"
    if n >= max(named * RETITLE_GROWTH, named + RETITLE_MIN_NEW):
        return "grown"
    if int(item.get("resumed_n") or 0) > named and n >= max(named * RESUME_GROWTH, named + RESUME_MIN_NEW):
        return "resumed"
    return ""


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

    def touch(self, cid, ts=None, added=1, talk=True, his=False):
        """A message landed in CID: it moves to the top of Recent (an archived one comes back, as ChatGPT does). TALK: it is
 his or AI Legion's words, not a status notice (counted in `talk`, what naming follows); HIS: his message, which opens
 a new stretch (`resumed_n`) after RESUME_GAP_H without talk."""
        def go(item, _):
            stamp = ts or now_stamp()
            said = int(item.get("talk", item.get("n") or 0) or 0)
            if his and said:
                try:
                    at = datetime.fromisoformat(stamp).replace(tzinfo=localtz.STORE)
                except ValueError:
                    at = datetime.now(localtz.STORE)
                gap = _stamp_age_h(item.get("last_talk") or item.get("last_active"), at)
                if gap is not None and gap >= RESUME_GAP_H:
                    item["resumed_n"] = said
            if talk:
                item["talk"], item["last_talk"] = said + added, stamp
            item["last_active"] = stamp
            item["n"] = int(item.get("n") or 0) + added
            item["archived_at"] = None
        try:
            return self._edit(cid, go)
        except KeyError:
            return None

    def rename(self, cid, title, auto=False, mark=None):
        """His rename (AUTO False) wins for good; an automatic one only lands while the title is still automatic, and
 with it MARK (title_n / title_at of a model naming)."""
        title = clean_title(title)
        if not title:
            raise ValueError(i18n.t("server.convs.title_empty"))

        def go(item, _):
            if auto and not item.get("title_auto", True):
                return dict(item)
            item["title"], item["title_auto"] = title, bool(auto)
            if auto and mark:
                item.update(mark)
                item.pop("title_try_at", None)
        return self._edit(cid, go)

    def title_failed(self, cid):
        """A naming call failed: tried again on a reply RETRY_MIN later (title_due)."""
        def go(item, _):
            item["title_try_at"] = now_stamp()
        try:
            return self._edit(cid, go)
        except KeyError:
            return None

    def prune_empty(self, older_h=24, keep=None):
        """Drop rows of conversations opened and never written in (n 0, no log) older than OLDER_H: never listed, never
 named, they only kept New chat rows in the index. Returns their ids."""
        now = datetime.now(localtz.STORE)
        with self._locked():
            data = self._read()
            gone = [c["id"] for c in data["items"] if c["id"] not in (HOME, keep) and not int(c.get("n") or 0)
                    and (_stamp_age_h(c.get("created"), now) or 0) >= older_h and not self.log_path(c["id"]).exists()]
            if gone:
                data["items"] = [c for c in data["items"] if c["id"] not in gone]
                self._write(data)
        return gone

    def messages(self, cid):
        """His and AI Legion's messages of CID from its log, oldest first: [(role, text)]."""
        out = []
        try:
            lines = self.log_path(cid).read_text(encoding="utf-8").splitlines()
        except OSError:
            return out
        for line in lines:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            text = (m.get("text") or "").strip()
            if m.get("role") == "user" and text or m.get("role") == "tenthlegion" and text and not notice(m):
                out.append((m["role"], text))
        return out

    def record_title(self, row):
        """One naming call in <web>/conv-titles.jsonl: reason, before / after, model, tokens."""
        try:
            with open(self.dir / "conv-titles.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now_stamp(), **row}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def past_titles(self, cid):
        """The different titles naming calls gave CID, oldest first; those before a `retitle` run belong to older rules."""
        out = []
        try:
            lines = (self.dir / "conv-titles.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return out
        for line in lines:
            if cid not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("conv") != cid or not r.get("after"):
                continue
            if r.get("reason") == RETITLE:
                out = []
            if r["after"] not in out:
                out.append(r["after"])
        return out

    def other_titles(self, cid):
        """Titles of the other conversations in the sidebar, latest active first (OTHERS_MAX at most)."""
        return [shown_title(c) for c in self.listing() if c["id"] not in (HOME, cid)
                and not placeholder(c.get("title"))][:OTHERS_MAX]

    def name(self, cid, claude_bin, model=TITLE_MODEL, reason="", caller=None):
        """Name CID from its whole conversation (model call, blocking: run it off the event loop), told its title now,
 its earlier ones and the other conversations' (a RETITLE run starts afresh, without its own old titles). The new
 title lands only while the title is still automatic; a failed call keeps a named title, else his first words,
 and is retried. Returns (before, after, ok)."""
        row = self.get(cid)
        if not row:
            return None, None, False
        msgs = self.messages(cid)
        before, n = row.get("title") or "", len(msgs)
        current = "" if placeholder(before) or reason == RETITLE else before
        past = [t for t in self.past_titles(cid) if t != current][-PAST_MAX:] if current else []
        title, usage = (caller or name_from)(digest(msgs), claude_bin, current=current, model=model, past=past,
                                             others=self.other_titles(cid))
        self.record_title({"conv": cid, "reason": reason, "n": n, "before": before, "after": title, "model": model,
                           **(usage or {})})
        if title:
            try:
                after = self.rename(cid, title, auto=True, mark={"title_n": n, "title_rule": TITLE_RULE, "talk": max(n, int(row.get("talk") or 0)),
                                                                     "title_at": now_stamp()})["title"]
            except (KeyError, ValueError):
                return before, before, False
            return before, after, True
        self.title_failed(cid)
        if placeholder(before):
            said = next((t for r, t in msgs if r == "user"), "")
            reply = next((t for r, t in msgs if r == "tenthlegion"), "")
            try:
                return before, self.rename(cid, fallback_title(said, reply), auto=True)["title"], False
            except (KeyError, ValueError):
                pass
        return before, before, False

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
                shown, pos = snippet(text, at, len(k))
                out.append({"conv": c["id"], "title": shown_title(c), "archived": bool(c.get("archived_at")),
                            "id": m.get("id"), "role": m.get("role"), "ts": m.get("ts") or "",
                            "snippet": shown, "at": pos})
        out.sort(key=lambda r: r["ts"], reverse=True)
        return out[:limit]


def digest(msgs, limit=DIGEST_MAX):
    """The whole conversation as lines a naming call reads within LIMIT characters: his words carry the matter, so they
 are kept first; when too long, AI Legion's replies are cut shorter, then all but the opening one dropped (the last ones
 are often job notices), then his own words sampled evenly, so each topic weighs what it took and the latest no more."""
    def line(role, text, cut):
        words = plain(re.sub(r"!\[[^\]]*\]\([^)]*\)|https?://\S+", " ", text))
        return (i18n.t("prompts.convs.him") if role == "user" else "AI Legion") + "\uff1a" + clean_title(words, cut)
    total = lambda rs: sum(len(x) + 1 for _, x in rs)
    rows = [(r, line(r, t, 200 if r == "user" else 160)) for r, t in msgs]
    if total(rows) > limit:
        rows = [(r, line(r, t, 160 if r == "user" else 60)) for r, t in msgs]
    if total(rows) > limit:
        rows = [x for i, x in enumerate(rows) if x[0] == "user" or i < 2]
    if total(rows) > limit:
        end = max(3, len(rows) - 4)
        head, mid, tail = rows[:3], [x for x in rows[3:end] if x[0] == "user"], rows[end:]
        room = limit - total(head) - total(tail) - 80
        k = min(len(mid), int(len(mid) * room / max(total(mid), 1)) + 1)
        picked = mid
        while k > 0:
            picked = [mid[i * len(mid) // k] for i in range(k)]
            if total(picked) <= room:
                break
            k -= 1
        rows = head + (picked if k > 0 else []) + tail
        rows.insert(0, ("", i18n.t("prompts.convs.sampled", v1=len(msgs), v2=len(rows))))
    return "\n".join(x for _, x in rows)


TITLE_MIN = 4                   # a shorter answer is no title: kept as a failure


def pick_title(result):
    """The title in a naming call's answer: its first line of TITLE_MIN+ characters; '' when none."""
    for line in str(result or "").splitlines():
        t = clean_title(re.sub(r"^\s*(?:\u6807\u9898|title)\s*[:\uff1a]\s*", "", line, flags=re.I))
        if len(t) >= TITLE_MIN:
            return t
    return ""


def title_prompt(text, current="", past=(), others=()):
    """What a naming call reads: the rules, the other conversations' titles, this one's title now and before, its digest."""
    sep = "\n- "
    return (i18n.t("prompts.convs.title")
            + (i18n.t("prompts.convs.others", v1=sep + sep.join(others)) if others else "")
            + (i18n.t("prompts.convs.current", v1=current) if current else "")
            + (i18n.t("prompts.convs.past", v1=" \u2192 ".join(past)) if current and past else "")
            + i18n.t("prompts.convs.body") + text)


def name_from(text, claude_bin, current="", model=TITLE_MODEL, past=(), others=()):
    """One claude -p call (no tools, no CLAUDE.md, no session kept) naming a conversation from its digest TEXT;
 (title, usage) with title '' on failure."""
    from .claude import claude_env
    env = {**claude_env(), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    prompt = title_prompt(text, current, past, others)
    cmd = [ai.bin("judge", claude_bin), "-p", prompt, "--effort", "medium", "--model", model, "--tools", "", "--strict-mcp-config",
           "--no-session-persistence", "--disable-slash-commands", "--output-format", "json"]
    usage = {}
    try:
        r = subprocess.run(cmd, cwd=desk(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=TITLE_TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        u = data.get("usage") or {}
        usage = {"in": u.get("input_tokens"), "cache_read": u.get("cache_read_input_tokens"),
                 "cache_write": u.get("cache_creation_input_tokens"), "out": u.get("output_tokens"),
                 "usd": data.get("total_cost_usd")}
        if data.get("is_error"):            # the AI's failure in its own words is no title
            raise RuntimeError("the call failed")
        return pick_title(data.get("result")), usage
    except Exception as err:
        log.warning("conversation title call failed (%s)", type(err).__name__)
        return "", usage


def model_title(said, reply, claude_bin, model=TITLE_MODEL):
    """The first exchange alone named (name_from over a two-line digest); '' on failure."""
    return name_from(digest([("user", said or ""), ("tenthlegion", reply or "")]), claude_bin, model=model)[0]


def usage_by_day(web_dir=None):
    """Naming calls per day from conv-titles.jsonl: {day: {calls, failed, in, cache_read, cache_write, out, usd}}."""
    days = {}
    try:
        lines = (Path(web_dir or STATE_DIR / "web") / "conv-titles.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return days
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        d = days.setdefault(r.get("ts", "")[:10], {"calls": 0, "failed": 0, "in": 0, "cache_read": 0, "cache_write": 0,
                                                    "out": 0, "usd": 0.0})
        d["calls"] += 1
        d["failed"] += 0 if r.get("after") else 1
        for k in ("in", "cache_read", "cache_write", "out"):
            d[k] += int(r.get(k) or 0)
        d["usd"] += float(r.get("usd") or 0)
    return days


def drifted(s, c):
    """Whether automatic row C needs a `retitle`: its title was changed by a later naming, or joins matters with a dot;
 one named once for its single matter is left alone."""
    return "\u00b7" in (c.get("title") or "") or len(s.past_titles(c["id"])) > 1


def asked_file(s):
    return s.dir / "retitle.json"


def asked(s):
    """Ids a `retitle ID... --ask` left for the service to name afresh at its next start; [] when none or unreadable."""
    try:
        ids = json.loads(asked_file(s).read_text(encoding="utf-8"))
        return [i for i in ids if isinstance(i, str) and ID.match(i) and i != HOME] if isinstance(ids, list) else []
    except (OSError, ValueError):
        return []


def ask(s, ids):
    """Leave IDS for the service (none left: the file goes)."""
    if ids:
        asked_file(s).write_text(json.dumps(list(dict.fromkeys(ids))), encoding="utf-8")
    else:
        asked_file(s).unlink(missing_ok=True)


def rule_due(s, c):
    """Whether row C is named afresh once because the rules changed: listed, automatic, drifted, named by older rules."""
    return (c["id"] != HOME and not c.get("archived_at") and bool(int(c.get("n") or 0)) and c.get("title_auto", True)
            and int(c.get("title_rule") or 0) < TITLE_RULE and drifted(s, c))


def main(argv=None):
    """python3 -m core.convs retitle [ID...] [--all] [--dry] [--ask] [--web DIR] | usage [--web DIR]: name the automatic
 conversations that drifted (or ID..., or --all) again from their whole log (his own titles skipped, empty ones
 pruned), printing before / after; naming calls per day."""
    import argparse
    ap = argparse.ArgumentParser(prog="convs")
    ap.add_argument("cmd", choices=("retitle", "usage"))
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ask", action="store_true", help="leave ID... for the service to name at its next start")
    ap.add_argument("--web")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--model", default=TITLE_MODEL)
    ap.add_argument("--claude", default="claude")
    ap.add_argument("--lang", help="interface language of the titles (default: the configured one)")
    a = ap.parse_intermixed_args(argv)
    if a.lang:
        i18n.lang = lambda: a.lang
    if a.cmd == "usage":
        for day, d in sorted(usage_by_day(a.web).items()):
            print(f"{day}  calls {d['calls']}  failed {d['failed']}  in {d['in']}  cache_read {d['cache_read']}  "
                  f"cache_write {d['cache_write']}  out {d['out']}  usd {d['usd']:.4f}")
        return 0
    s = Store(a.web)
    if a.ask:
        ask(s, asked(s) + a.ids)
        print("left for the service:", *asked(s))
        return 0
    if not a.dry:
        for cid in s.prune_empty():
            print(f"{cid}\tpruned (no message, never listed)")
    for c in s.all():
        if c["id"] == HOME or c.get("archived_at") or not int(c.get("n") or 0):
            continue
        if not c.get("title_auto", True):
            print(f"{c['id']}\t{c['title']}\t(his own title, kept)")
            continue
        if c["id"] not in a.ids if a.ids else not (a.all or drifted(s, c)):
            print(f"{c['id']}\t{c['title']}\t(kept: named for its one matter)")
            continue
        if a.dry:
            print(f"{c['id']}\t{c['title']}\t{len(s.messages(c['id']))} messages, digest {len(digest(s.messages(c['id'])))} chars")
            continue
        before, after, ok = s.name(c["id"], a.claude, model=a.model, reason=RETITLE)
        print(f"{c['id']}\t{before}\t{after}\t{'ok' if ok else 'FAILED'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
