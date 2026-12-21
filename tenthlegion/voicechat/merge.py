# SPDX-License-Identifier: MIT
"""Replace or append: a newer brain reply arrives while an older one is still being said.

Until now the newer reply cut the older at once (brain.newest,). He lost the rest of the first answer when
he had asked two questions, and heard the same sentences twice. Now (README.md 2.13):

1. Rules first, no model (instant): the new reply corrects the old
 or answers his earlier turn as well (the service's `covers`) -> replace.
2. Else a fast model (Haiku, a warm claude process kept while the conversation runs) reads both questions and both
 answers: replace only when the new answer overturns the old or makes everything the old has still to say
 worthless (the same question, corrected or answered better); another question or a supplement -> append.
3. Anything else -> append: no verdict within JUDGE_TIMEOUT_S, the old answer finished first, a crash, bad output.
 Appending never loses a word; replacing drops what was not yet said, so only a clear verdict replaces.
4. Appending: the new answer's sentences the old one already contains, near word for word (core text equal, or
 long and SequenceMatcher >= DUP_RATIO), are not said again; anything reworded is kept. One short bridge line opens it.

Transport-free: Brain (brain.py) calls rules / Judge.__call__ on a worker thread and keeps the clock itself.
"""
import difflib
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import ai
from core import i18n  # bridge lines in the interface language; correction words of every pack

JUDGE_TIMEOUT_S = 4.0      # from the newer reply's first line: no verdict by then -> append (the old keeps playing)
GATHER_CHARS = 30          # the judge reads the newer reply once this much of it came...
GATHER_S = 0.8             #... or this long after its first line, whichever is first
DUP_RATIO = 0.95           #: only near word-for-word sentences count as already said
DUP_MIN = 8                # a sentence shorter than this (core chars) is dropped only when exactly equal
MODEL = "haiku"
MAX_AGE_S = 1800           # a warm process older than this is replaced
IDLE_S = 300               # a warm process unused this long is stopped (the conversation ended)

CORRECTION = tuple(i18n.pattern("patterns.voice.merge.correction").split("|"))
BRIDGE = {"other": i18n.t("server.voice.merge.bridge_other"), "more": i18n.t("server.voice.merge.bridge_more")}
PUNCT = '\uff0c,\u3002.\uff01!\uff1f?\u3001 ~\u2026\uff1a:\uff1b;\u201c\u201d"\'\u300c\u300d\uff08\uff09()'
SPLIT = re.compile('(?<=[\u3002\uff01\uff1f!?\uff1b;\\n])')

SYSTEM = """You decide how a voice assistant continues when a NEW answer arrives while an OLD answer is still being
read aloud to the user. Reply with JSON only: {"verdict": "replace" | "append", "kind": "same" | "other" | "more"}.
- "replace" ONLY when the new answer corrects or overturns the old one, or answers the same question completely and
  better, so that what the old answer has still to say is wrong or worthless. kind "same".
- "append" when the new answer is about another question (kind "other"), or adds to the old one without making its
  rest worthless (kind "more"). Also "append" whenever you are unsure: appending never loses information."""
SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["replace", "append"]},
                                           "kind": {"type": "string", "enum": ["same", "other", "more"]}},
          "required": ["verdict", "kind"]}
FLAGS = ["--model", MODEL, "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--system-prompt",
         SYSTEM, "--no-session-persistence", "--disable-slash-commands", "--setting-sources", "project",
         "--effort", "medium", "--json-schema", json.dumps(SCHEMA)]


def core(text):
    return "".join(ch for ch in (text or "") if ch not in PUNCT).lower()


def similar(a, b):
    return difflib.SequenceMatcher(None, core(a), core(b), autojunk=False).ratio()


def rules(new_text, covers_old=False):
    """(verdict, why) decided without a model, or None."""
    if any(w in (new_text or "") for w in CORRECTION):
        return "replace", "correction"
    if covers_old:
        return "replace", "covers"
    return None


def sentences(text):
    return [s for s in SPLIT.split(text or "") if s.strip()]


def said_already(sentence, old):
    c = core(sentence)
    if not c:
        return False
    for o in old:
        oc = core(o)
        if c == oc or len(c) >= DUP_MIN and difflib.SequenceMatcher(None, c, oc, autojunk=False).ratio() >= DUP_RATIO:
            return True
    return False


def dedup(lines, old_texts):
    """LINES (tid, text, part) of the newer reply minus sentences the older reply (OLD_TEXTS) already has, near word for
 word; a line left empty is dropped, a reworded sentence is always kept. Returns (lines, dropped sentences)."""
    old = [s for t in old_texts for s in sentences(t)]
    out, dropped = [], []
    for tid, text, part in lines:
        keep = []
        for s in sentences(text):
            (dropped if said_already(s, old) else keep).append(s)
        if "".join(keep).strip():
            out.append((tid, "".join(keep).strip(), part))
    return out, dropped


def bridge(kind, old_q="", new_q=""):
    """The one line that opens an appended answer: another question, or more on the same one."""
    if kind not in BRIDGE:
        kind = "other" if old_q and new_q and similar(old_q, new_q) < 0.6 else "more"
    return BRIDGE[kind]


def prompt(old_q, old_said, old_left, new_q, new_text):
    return (f"OLD question (his words): {old_q or '(unknown)'}\nOLD answer, already read aloud: {old_said or '(nothing yet)'}\n"
            f"OLD answer, still to be read: {old_left or '(nothing)'}\nNEW question (his words): {new_q or '(unknown)'}\n"
            f"NEW answer (start): {new_text}")


def parse(data):
    """A claude result event -> (verdict, kind); raises ValueError on anything else."""
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    verdict, kind = out.get("verdict"), out.get("kind")
    if verdict not in ("replace", "append"):
        raise ValueError(f"bad verdict {verdict!r}")
    return verdict, kind if kind in ("same", "other", "more") else ""


def claude_bin():
    return ai.bin("judge", shutil.which("claude", path=":".join([str(Path.home() / ".local/bin"), "/usr/local/bin", "/opt/homebrew/bin",
                                                 "/usr/bin", "/bin"])) or "claude")


class Judge:
    """The model step: one warm stream-json claude process waits for the next question (start-up paid ahead), one
 question per process. __call__ never raises: any failure is ("append", "", why)."""

    def __init__(self, bin_path=None, popen=subprocess.Popen, timeout=JUDGE_TIMEOUT_S, log=lambda *_: None):
        self.bin, self.popen, self.timeout, self.log = bin_path or claude_bin(), popen, timeout, log
        self.lock, self.proc, self.born, self.used = threading.Lock(), None, 0.0, 0.0

    def _spawn(self):
        env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        return self.popen([self.bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                           *FLAGS], cwd=tempfile.gettempdir(), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True)

    def warm(self):
        """Have a live process waiting (called when a brain answer starts being said: a second may follow it)."""
        with self.lock:
            self.used = time.time()
            p = self.proc
            if p and p.poll() is None and time.time() - self.born < MAX_AGE_S:
                return
            self.proc = None
        if p and p.poll() is None:
            p.kill()
        try:
            p = self._spawn()
        except OSError as e:
            self.log(f"voice merge: judge process failed to start: {e}")
            return
        with self.lock:
            self.proc, self.born = p, time.time()

    def reap(self):
        """Stop the waiting process once the conversation is over (no use for IDLE_S)."""
        with self.lock:
            p = self.proc if self.proc and time.time() - self.used > IDLE_S else None
            if p:
                self.proc = None
        if p and p.poll() is None:
            p.kill()

    def __call__(self, old_q, old_said, old_left, new_q, new_text):
        with self.lock:
            p, self.proc = self.proc, None
        threading.Thread(target=self.warm, daemon=True).start()
        if p is None or p.poll() is not None:
            try:
                p = self._spawn()
            except OSError as e:
                return "append", "", f"no judge process ({e})"
        got = queue.Queue()

        def read():
            try:
                for line in p.stdout:
                    if line.startswith("{") and json.loads(line).get("type") == "result":
                        got.put(json.loads(line))
                        return
            except (OSError, ValueError):
                pass
            got.put(None)
        threading.Thread(target=read, daemon=True).start()
        try:
            p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": prompt(
                old_q, old_said, old_left, new_q, new_text)}}, ensure_ascii=False) + "\n")
            p.stdin.close()
            data = got.get(timeout=self.timeout)
            if data is None:
                return "append", "", "judge gave no result"
            verdict, kind = parse(data)
            return verdict, kind, "model"
        except queue.Empty:
            return "append", "", "judge timed out"
        except (OSError, ValueError, AttributeError) as e:
            return "append", "", f"judge failed ({e})"
        finally:
            if p.poll() is None:
                p.kill()
