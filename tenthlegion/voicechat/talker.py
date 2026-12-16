# SPDX-License-Identifier: MIT
"""The fast voice of the Mac conversation: its own light dialogue loop.

Every turn he speaks first reaches this, not the main session: a model with a small context (the last few exchanges,
today's recent-work summary, the time), no tools, streaming. Its words are cut into sentences as they arrive and each
is said at once, so the reply starts with the model's first sentence instead of after its whole answer. Chat,
confirmations, opinions and simple questions end here. Anything that needs his data, tools, files or a dispatch: the
fast voice says in one sentence what goes to the background and ends with HANDOFF; the caller then hands his words to
the slow layer (the main session), whose spoken brief comes back later and joins this loop's history.

Speed: a claude process answers its first request 4-6 s late (start-up, auth, first connection; measured 6.46 s vs
1.01 s for the second request in the same process), so Pool keeps processes that have already answered a tiny priming
request; each real turn takes one (its history goes in the message, so a turn can be cancelled by killing its process)
and a fresh one is primed behind it.
"""
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from core import owner  # the owner's formal name in the spoken lines (config `owner`)
from core import i18n  # prompts in the interface language
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODEL = "opus"                # the newest Opus, kept fast by a small context and streaming
HANDOFF = i18n.t("prompts.voice.talker.handoff")
from core import localtz  # noqa: E402 record clock (config record_timezone)
REC_TZ = localtz.STORE
FIRST_S, TURN_S = 12.0, 60.0  # no first word by FIRST_S / no end by TURN_S: the turn gives up
POOL, MAX_AGE_S = 3, 1800    # 3: a turn sent early and re-sent merged uses two
HISTORY = 12                  # exchanges kept for the next turn's context
RECENT_CHARS = 1200
CUT = '\u3002\uff01\uff1f!?\uff1b;\n'           # a sentence ends here; a comma ends one once it is SOFT characters long
SOFT = 14

SYSTEM = i18n.t("prompts.voice.talker.system")
SYSTEM = owner.fill(SYSTEM)   # the owner's formal name (config `owner`)

FLAGS = ["--model", MODEL, "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
         "--system-prompt", owner.fill(SYSTEM), "--no-session-persistence", "--disable-slash-commands", "--include-partial-messages",
         "--setting-sources", "project",      # no user hooks: a Stop hook (network call) delays the next request
         "--effort", "low"]                  # a spoken reply needs no long deliberation before its first word


def sentences(buf, final=False):
    """(complete sentences, rest) of streamed text BUF; the HANDOFF token and its prefixes are never spoken."""
    out, start = [], 0
    for i, ch in enumerate(buf):
        if ch in CUT or (ch in '\uff0c,' and i - start >= SOFT):
            s = buf[start:i + 1].strip()
            if s:
                out.append(s)
            start = i + 1
    rest = buf[start:]
    if final:
        rest = rest.replace(HANDOFF, "").strip()
        return out + ([rest] if rest else []), ""
    return out, rest


def clean(s):
    return s.replace(HANDOFF, "").strip(" \n")


def recent(path, chars=RECENT_CHARS):
    """The head of today's recent-work summary (context/RECENT.md), or ''."""
    try:
        return Path(path).read_text(encoding="utf-8")[:chars]
    except OSError:
        return ""


class Pool:
    """Primed claude processes waiting for one real turn each."""

    def __init__(self, claude_bin, env_fn=lambda: dict(os.environ), popen=subprocess.Popen, size=POOL, log=lambda *_: None):
        self.claude_bin, self.env_fn, self.popen, self.size, self.log = claude_bin, env_fn, popen, size, log
        self.ready, self.lock, self.priming = [], threading.Lock(), 0
        self.shut = False                       # the wake phrase is off: nothing is kept primed until keep is called again

    def raw(self):
        """A new process, not primed (its first request pays the start-up)."""
        env = {**(self.env_fn() or {}), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        return self.popen([self.claude_bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                           "--verbose", *FLAGS], cwd=tempfile.gettempdir(), env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)

    def start(self):
        """A new process, primed: it has answered one tiny request, so the next one starts at model speed."""
        p = self.raw()
        p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": i18n.t("prompts.voice.talker.warmup")}},
                                 ensure_ascii=False) + "\n")
        p.stdin.flush()
        for line in p.stdout:
            if line.startswith("{") and json.loads(line).get("type") == "result":
                return p
        raise OSError("priming produced no result")

    def fill(self):
        while True:
            with self.lock:
                if self.shut:
                    return
                fresh = [(p, t) for p, t in self.ready if p.poll() is None and time.time() - t < MAX_AGE_S]
                for p, t in self.ready:
                    if (p, t) not in fresh:
                        p.kill()
                self.ready = fresh
                if len(self.ready) + self.priming >= self.size:
                    return
                self.priming += 1
            try:
                p = self.start()
                with self.lock:
                    late = self.shut            # turned off while this one was priming
                    if not late:
                        self.ready.append((p, time.time()))
                if late:
                    p.kill()
            except (OSError, ValueError) as e:
                self.log(f"voice talker: priming failed: {e}")
                time.sleep(5)
            finally:
                with self.lock:
                    self.priming -= 1

    def keep(self):
        self.shut = False
        threading.Thread(target=self.fill, daemon=True).start()

    def close(self):
        """End every primed process and prime no more (the wake phrase turned off)."""
        with self.lock:
            self.shut, gone, self.ready = True, self.ready, []
        for p, _ in gone:
            p.kill()

    def take(self):
        with self.lock:
            while self.ready:
                p, t = self.ready.pop(0)
                if p.poll() is None:
                    break
            else:
                p = None
        if not self.shut:
            self.keep()
        return p


class Talker:
    """One fast turn at a time per id; turn streams sentences to on_sentence and returns the reply and handoff."""

    def __init__(self, claude_bin, env_fn=lambda: dict(os.environ), recent_path=None, pool=None, clock=time.time,
                 log=lambda *_: None):
        self.pool = pool or Pool(claude_bin, env_fn, log=log)
        self.recent_path, self.clock, self.log = recent_path, clock, log
        self.history, self.live, self.lock = [], {}, threading.Lock()

    def note(self, who, text):
        """Add one line to the conversation's history (user / assistant / background)."""
        if text:
            with self.lock:
                self.history = (self.history + [(who, " ".join(text.split()))])[-HISTORY:]

    def prompt(self, text):
        from core import localtz   # the user's local zone (tenthlegion/ is on sys.path here)
        now = localtz.now()
        lines = [i18n.t("prompts.voice.talker.now", now=now, cn=localtz.cn())]
        r = recent(self.recent_path) if self.recent_path else ""
        if r:
            lines.append(i18n.t("prompts.voice.talker.recent") + r)
        if self.history:
            lines.append(i18n.t("prompts.voice.talker.history") + "\n".join(i18n.t("prompts.voice.talker.history_line", w=w, t=t) for w, t in self.history))
        lines.append(i18n.t("prompts.voice.talker.he_said", text=text))
        return "\n\n".join(lines)

    def cancel(self, tid):
        p = self.live.pop(tid, None)
        if p and p.poll() is None:
            p.kill()
            return True
        return False

    def turn(self, tid, text, on_sentence):
        """-> {'text', 'handoff', 'first_ms', 'ms', 'cancelled'}; on_sentence(sentence) for each one as it is ready."""
        t0 = self.clock()
        p = self.pool.take()
        if p is None:
            p = self.pool.raw()                    # nothing primed: pay the start-up in this turn, not twice
        self.live[tid] = p
        got, said, buf, first, handoff = queue.Queue(), [], "", None, False

        def read():
            try:
                for line in p.stdout:
                    if line.startswith("{"):
                        got.put(json.loads(line))
            except (OSError, ValueError):
                pass
            got.put(None)
        threading.Thread(target=read, daemon=True).start()
        try:
            p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": self.prompt(text)}},
                                     ensure_ascii=False) + "\n")
            p.stdin.close()
        except OSError:
            pass
        end = t0 + FIRST_S
        while True:
            try:
                d = got.get(timeout=max(0.05, end - self.clock()))
            except queue.Empty:
                break
            if d is None or d.get("type") == "result":
                break
            ev = (d.get("event") or {}) if d.get("type") == "stream_event" else {}
            delta = (ev.get("delta") or {}) if ev.get("type") == "content_block_delta" else {}
            if delta.get("type") != "text_delta":
                continue
            if first is None:
                first, end = self.clock(), t0 + TURN_S
            buf += delta.get("text") or ""
            done, buf = sentences(buf)
            for s in done:
                handoff = handoff or HANDOFF in s
                s = clean(s)
                if s and tid in self.live:
                    said.append(s)
                    on_sentence(s)
        cancelled = tid not in self.live
        done, _ = sentences(buf, final=True)
        handoff = handoff or HANDOFF in buf
        for s in done:
            s = clean(s)
            if s and not cancelled:
                said.append(s)
                on_sentence(s)
        self.live.pop(tid, None)
        if p.poll() is None:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
        reply = "".join(said)
        self.note(i18n.t("prompts.voice.talker.who_him"), text)
        self.note(i18n.t("prompts.voice.talker.who_you"), reply)
        return {"text": reply, "handoff": handoff, "cancelled": cancelled, "ms": int((self.clock() - t0) * 1000),
                "first_ms": int((first - t0) * 1000) if first else None}
