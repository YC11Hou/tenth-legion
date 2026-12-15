"""The fast half of a spoken turn: a small model answers within ~3 s, before the main session (Opus, tools) has started.

Voice cannot go silent while the slow model works, so every spoken request first goes through first: one claude -p
call to a fast model with no tools, no CLAUDE.md and no memory, told the current local time. It returns either a
complete answer (final: the request needs none of the user's data, tools or memory, e.g. the time, a date, arithmetic,
general knowledge) or one short holding line that says what is about to be checked ("OK, let me look in the mailbox."), after
which the request goes to the main session as usual. narrate turns the main session's tool steps into short spoken
progress lines, so a long lookup sounds like a person on the phone saying what they are doing.
"""
import json
import subprocess
import queue
import functools
import re
import tempfile
import threading
import time
from datetime import datetime, timezone, timedelta

from voicechat import brief
from core import localtz, owner   # the user's local zone: the time he is told
from core import i18n  # spoken lines and prompts in the interface language; tool words of every pack


@functools.lru_cache(maxsize=None)
def _words(key):
    """The word alternatives of KEY over every language pack."""
    return tuple(i18n.pattern(key).split("|"))


MODEL = "haiku"
TIMEOUT_S = 8
REC_TZ = localtz.STORE   # record clock (config record_timezone)
HOLD = i18n.t("server.voice.quick.hold")
WEEK = i18n.t("prompts.voice.quick.weekdays").split(",")

SYSTEM = i18n.t("prompts.voice.quick.system")
SYSTEM = owner.fill(SYSTEM)   # the owner's formal name (config `owner`)

SCHEMA = {"type": "object", "properties": {"say": {"type": "string"}, "final": {"type": "boolean"}},
          "required": ["say", "final"], "additionalProperties": False}

# (substring of the tool label / name / argument, lowercase) -> what is said while that step runs
STEPS = [(tuple(i18n.pattern("patterns.voice.quick.kw_mail").split("|")), i18n.t("server.voice.quick.step_mail")), (("wechat_send", "wechat-send"), i18n.t("server.voice.quick.step_wechat_send")),
         (_words("patterns.voice.quick.kw_wechat"), i18n.t("server.voice.quick.step_wechat")),
         (("whatsapp",), i18n.t("server.voice.quick.step_whatsapp")), (("imessage", "chat.db"), i18n.t("server.voice.quick.step_sms")),
         (("timeline", "notes", "osascript"), i18n.t("server.voice.quick.step_timeline")), (("cycle",), i18n.t("server.voice.quick.step_cycle")),
         (_words("patterns.voice.quick.kw_remind"), i18n.t("server.voice.quick.step_remind")), (_words("patterns.voice.quick.kw_calendar"), i18n.t("server.voice.quick.step_calendar")),
         (("websearch", "webfetch", "http"), i18n.t("server.voice.quick.step_web")),
         (("agent", "task"), i18n.t("server.voice.quick.step_agent")), (("read", "grep", "glob", "bash", "mdfind"), i18n.t("server.voice.quick.step_read"))]


def now_line(now=None):
    t = now or localtz.now()
    place = getattr(t.tzinfo, "key", localtz.name()).split("/")[-1].replace("_", " ")   # Home zone / travel zone
    return i18n.t("prompts.voice.quick.now_line", place=place, t=t, WEEK=WEEK[t.weekday()])


FLAGS = ["--model", MODEL, "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--system-prompt",
         owner.fill(SYSTEM), "--no-session-persistence", "--disable-slash-commands", "--json-schema", json.dumps(SCHEMA)]


def quiet_env(env):
    return {**(env or {}), "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


FINAL_MAX = 16            # a spoken request longer than this (characters) is never closed by the fast tier


def trusted(q, text):
    """The fast tier may end a turn only on a short question; on anything longer its line is just the holding line."""
    n = sum(1 for ch in text or "" if ch.strip() and ch not in '\uff0c,\u3002.\uff01!\uff1f?\u3001')
    return bool(q.get("final")) and n <= FINAL_MAX


def answer(data, t0):
    """The result event of a run -> {'say', 'final', 'ms', 'cost'}; raises ValueError / AttributeError on bad output."""
    out = data.get("structured_output")
    if out is None:
        res = data.get("result") or ""
        out = json.loads(res[res.find("{"):res.rfind("}") + 1])
    say = " ".join(str(out.get("say") or "").split())[:60]
    return {"say": say or HOLD, "final": bool(out.get("final")) and bool(say), "ms": int((time.time() - t0) * 1000),
            "cost": data.get("total_cost_usd")}


def first(text, claude_bin, env=None, run=subprocess.run, now=None):
    """{'say', 'final'} for TEXT; any failure (timeout, bad output) gives the plain holding line, never final."""
    cmd = [claude_bin, "-p", f"{now_line(now)}\nRequest: {text}", *FLAGS, "--output-format", "json"]
    t0 = time.time()
    try:
        r = run(cmd, cwd=tempfile.gettempdir(), env=quiet_env(env), stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=TIMEOUT_S)
        return answer(json.loads(r.stdout.strip().splitlines()[-1]), t0)
    except (OSError, ValueError, IndexError, AttributeError, subprocess.TimeoutExpired):
        return {"say": HOLD, "final": False, "ms": int((time.time() - t0) * 1000), "cost": None}


class Warm:
    """first with the claude process already started: a stream-json process sits waiting for the next request, so
 its 2-3 s start-up (measured: 4.7-5.3 s cold vs 2.3-3.3 s warm) is paid before he speaks. One request
 per process, so no history carries over; the next process is started right after. Falls back to first."""
    MAX_AGE_S = 3600

    def __init__(self, claude_bin, env_fn=dict, popen=subprocess.Popen, cold=first):
        self.claude_bin, self.env_fn, self.popen, self.cold = claude_bin, env_fn, popen, cold
        self.lock, self.proc, self.born = threading.Lock(), None, 0.0

    def keep(self):
        """Have a live, not too old process waiting (called on start, after each use and by the voice channel's timer)."""
        with self.lock:
            p = self.proc
            if p and p.poll() is None and time.time() - self.born < self.MAX_AGE_S:
                return
            self.proc = None
        if p and p.poll() is None:
            p.kill()
        try:
            p = self.popen([self.claude_bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                            "--verbose", *FLAGS], cwd=tempfile.gettempdir(), env=quiet_env(self.env_fn()),
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return
        with self.lock:
            self.proc, self.born = p, time.time()

    def take(self):
        with self.lock:
            p, self.proc = self.proc, None
        return p if p and p.poll() is None else None

    def __call__(self, text, claude_bin=None, env=None, now=None):
        p = self.take()
        threading.Thread(target=self.keep, daemon=True).start()
        if p is None:
            return self.cold(text, claude_bin or self.claude_bin, env, now=now)
        t0, got = time.time(), queue.Queue()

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
            p.stdin.write(json.dumps({"type": "user", "message": {"role": "user",
                                      "content": f"{now_line(now)}\nRequest: {text}"}}, ensure_ascii=False) + "\n")
            p.stdin.close()
            data = got.get(timeout=TIMEOUT_S)
            if data is None:
                raise ValueError("no result")
            return {**answer(data, t0), "warm": True}
        except (OSError, ValueError, AttributeError, queue.Empty):
            return {"say": HOLD, "final": False, "ms": int((time.time() - t0) * 1000), "cost": None, "warm": True}
        finally:
            if p.poll() is None:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()


class Aloud:
    """Think-aloud lines from the main session: a text line starting with ALOUD ("<speaking mark> let me check your mail first.") is said the
 moment it is written, before the tool it announces has run (prompts.py asks the voice turn for one per step)."""
    MARK = "🗣"

    def __init__(self, mark=None, cap=60):
        self.mark, self.cap = mark or self.MARK, cap    # mark "🔊": the reply's spoken line, streamed as written
        self.reset()

    def reset(self):
        self.text = {}

    def feed(self, event):
        """Lines to say for one progress event (step_open / delta / step_close of the main session's text)."""
        kind, sid = event.get("type"), event.get("id")
        if kind == "step" and event.get("kind") == "text" and not event.get("parent"):
            self.text[sid], kind = event.get("text") or "", "step_close"    # a whole block that came without deltas
        if kind == "step_open":
            if event.get("kind") == "text" and not event.get("parent"):
                self.text[sid] = ""
            return []
        if sid not in self.text or kind not in ("delta", "step_close"):
            return []
        buf = self.text[sid] + ((event.get("text") or "") if kind == "delta" else "\n")
        done, _, rest = buf.rpartition("\n")
        self.text[sid] = rest
        if kind == "step_close":
            self.text.pop(sid, None)
        out = []
        for line in done.split("\n"):
            line = line.strip()
            line = line if self.mark == self.MARK else line.lstrip(">*_- \t")   # brief.VOICE_LINE's prefixes
            if line.startswith(self.mark):
                say = line[len(self.mark):].strip(' \uff1a:')
                if say:
                    out.append(say[:self.cap] if self.cap else say)
        return out


LIST_NO = re.compile(r"(?:^|\n)[ \t]*\d{1,2}$")      # a list number right before a dot: "\n2. "


class VoiceLine:
    """The reply's 🔊 line, said piece by piece while it is still being written (the
 web page shows it from its first character, the whole line took seconds to write): the first clause once it has
 FIRST_MIN characters, then each sentence, the rest when the part ends (plain paragraphs after a blank line belong
 to it, brief.VOICE_PART; they were once dropped). One 🔊 part per text block: a turn that
 says a "let me check" speech line then looks something up writes its answer's speech line in a later block (never said)."""
    START = re.compile('(?:^|\\n)[ \\t>*_-]*\U0001f50a[ \\t:\uff1a]*')
    END = re.compile(r"\n(?:[ \t]*\n)*" + brief.BLOCK_STOP)   # the 🔊 part ends: same rule as brief.VOICE_PART
    FIRST_CUT, CUT = '\uff0c,\uff1a:\u3002\uff01\uff1f!?\uff1b;', '\u3002\uff01\uff1f!?\uff1b;'     # never at an enumeration comma: a chain is said whole (brief.chain)
    FIRST_MIN, MIN = 6, 4

    def __init__(self, clock=time.time):
        self.clock = clock
        self.reset()

    def reset(self):
        self.text, self.sent, self.done, self.cur, self.shown, self.said = {}, 0, set(), None, 0.0, set()

    def feed(self, event):
        """Pieces to say for one progress event of the main session's text (step_open / delta / step / step_close)."""
        kind, sid = event.get("type"), event.get("id")
        if sid in self.done or event.get("parent") or (kind in ("step", "step_open") and event.get("kind") != "text"):
            return []
        if kind == "step_open":
            self.text[sid] = ""
            return []
        if kind == "step":
            self.text[sid], kind = event.get("text") or "", "step_close"
        elif kind == "delta" and sid in self.text:
            self.text[sid] += event.get("text") or ""
        elif kind != "step_close" or sid not in self.text:
            return []
        m = self.START.search(self.text[sid])
        if not m:
            return []
        if sid != self.cur:
            self.cur, self.sent, self.shown = sid, 0, self.clock()   # this block's line is on the screen now
        line = self.text[sid][m.end():]
        end = self.END.search(line)
        ended = bool(end) or kind == "step_close"
        line = line[:end.start()] if end else line.rstrip("\n") if ended else line
        cut = len(line) if ended else self._cut(line)
        piece = line[self.sent:cut].strip()
        if cut > self.sent:
            self.sent = cut
        if ended:
            self.done.add(sid)
            self.text.pop(sid, None)
        key = re.sub('[\\s\uff0c,\u3002.\uff01!\uff1f?\uff1b;\uff1a:\u3001]+', "", piece)
        if not key or any(key in k for k in self.said):   # said already this turn, in any block
            return []
        self.said.add(key)
        return [piece]

    def _cut(self, line):
        """Where the next piece ends: after the last sentence mark (or, for the first piece, any clause mark) far
 enough past what was sent; a dot only with a space after it (0.5 P_s stays whole)."""
        marks = self.FIRST_CUT if self.sent == 0 else self.CUT
        need = self.sent + (self.FIRST_MIN if self.sent == 0 else self.MIN)
        best = self.sent
        for i, ch in enumerate(line):
            if i + 1 >= need and (ch in marks or ch == "\n" or ch == "." and line[i + 1:i + 2] == " "
                                  and not LIST_NO.search(line, 0, i)):   # cut off alone, said "a bit"
                best = i + 1
        return best


class Narrator:
    """Spoken progress for one turn: one line per new kind of step, at most MAX per turn and one every GAP_S."""
    MAX, GAP_S = 6, 3.0     # say what the brain is doing every ~3 s while it works

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self):
        self.said, self.last = [], -1e9

    def note(self):
        """A think-aloud line was just said: the tool line for the same step would only repeat it."""
        self.last = self.clock()

    def step(self, event):
        """The line to say for one 'tool' progress event, or None."""
        if event.get("type") != "tool" or len(self.said) >= self.MAX or self.clock() - self.last < self.GAP_S:
            return None
        if event.get("dispatch"):
            return None                             # the route notice already says who it went to
        hay = " ".join(str(event.get(k) or "") for k in ("name", "label", "arg")).lower()
        for words, line in STEPS:
            if any(w in hay for w in words):
                if line in self.said:
                    return None
                self.said.append(line)
                self.last = self.clock()
                return line
        return None


# what a long-running tool call is, for LongStep's line
WAITS = [(("wechat_send", "wechat-send"), i18n.t("server.voice.quick.wait_wechat_send")), (tuple(i18n.pattern("patterns.voice.quick.kw_wechat2").split("|")), i18n.t("server.voice.quick.wait_wechat")), (("mail", "outlook"), i18n.t("server.voice.quick.wait_mail")),
         (("agent-browser", "browser", "chrome"), i18n.t("server.voice.quick.wait_browser")), (("timeline", "notes", "osascript"), "Timeline"),
         (("websearch", "webfetch", "http"), i18n.t("server.voice.quick.wait_web")), (("agent", "task"), i18n.t("server.voice.quick.wait_agent")), (("bash",), i18n.t("server.voice.quick.wait_bash"))]


class LongStep:
    """A top-level tool call still running after FIRST_S seconds gets one spoken line saying what is being waited on
 and for how long, then one every EVERY_S, at most MAX per call (wechat_send_file sat 90 s in
 the front gate and the voice said nothing after one "still checking"). Lines carry facts, so they are not the steady
 filler brain.py caps at one per turn."""
    FIRST_S, EVERY_S, MAX = 8.0, 25.0, 3

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self):
        self.open = {}                              # tool id -> [started, what, lines said]

    def watch(self, event):
        """Track one progress event; returns the delay (seconds) after which due should be asked, or None."""
        kind, tid = event.get("type"), event.get("id")
        if kind in ("start", "end"):
            self.reset()
        elif kind == "tool" and tid and not event.get("parent") and not event.get("dispatch"):
            hay = " ".join(str(event.get(k) or "") for k in ("name", "label", "arg")).lower()
            what = next((w for words, w in WAITS if any(x in hay for x in words)), i18n.t("server.voice.quick.wait_step"))
            self.open[tid] = [self.clock(), what, 0]
            return self.FIRST_S
        elif kind in ("tool_done", "tool_bg"):
            self.open.pop(tid, None)
        return None

    def due(self, tid):
        """(line, next delay or None) for tool TID if it is still running and a line is due, else (None, None)."""
        rec = self.open.get(tid)
        if not rec or rec[2] >= self.MAX:
            return None, None
        secs = self.clock() - rec[0]
        if secs + 0.05 < self.FIRST_S + rec[2] * self.EVERY_S:
            return None, self.FIRST_S + rec[2] * self.EVERY_S - secs
        rec[2] += 1
        return i18n.t("server.voice.quick.still_waiting", rec=rec[1], int=int(secs)), (self.EVERY_S if rec[2] < self.MAX else None)
