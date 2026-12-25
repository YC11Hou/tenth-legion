# SPDX-License-Identifier: MIT
"""WeChat policy for tool calls, independent of idle time and dispatch priority."""
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402 interface language (core/i18n.py)

MATCHER = "Bash|mcp__wechat__.*|mcp__computer-use__.*|mcp__remote-devices__computer.*"
READ = {"wechat_list_sessions", "wechat_get_messages", "wechat_get_image", "wechat_search", "wechat_current_chat"}
WX = re.compile(r"wechat|weixin|com\.tencent\.xinwechat|\u5fae\u4fe1", re.I)
UI = re.compile(r"\b(?:wechat-send|activate_wechat|relogin\.swift|(?:sender|ui|injection)\."
                r"(?:open_chat|send_\w+|_open_target)|wxauto|wxpy)\b|weixin://", re.I)
INPUT = re.compile(r"\b(?:cliclick|pyautogui|pynput|CGEvent\w*Post\w*|CGEventCreateKeyboardEvent|"
                   r"AXUIElement(?:PerformAction|SetAttributeValue)|keyboard\.(?:press|write)|"
                   r"pbcopy|NSPasteboard|chrome_keys\.py)\b", re.I)
KEYS = re.compile(r"\b(?:keystroke|key\s+(?:code|down)|click|perform\s+action|set\s+(?:the\s+)?clipboard)\b", re.I)


def merge(hooks, python):
    cmd = f'{json.dumps(python)} {json.dumps(str(Path(__file__).with_name("frontgate.py")))} hook'
    hooks.setdefault("PreToolUse", []).insert(0, {"matcher": MATCHER, "hooks": [
        {"type": "command", "command": cmd, "timeout": 20}]})
    return hooks


def foreground():
    """Only the application bundle ID. An unknown input destination is unsafe."""
    try:
        front = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True,
                               timeout=2, check=True).stdout.strip()
        if not front.startswith("ASN:"):
            return True
        r = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "bundleid", front],
                           capture_output=True, text=True, timeout=2, check=True)
        m = re.search(r'\bbundleid\s*=\s*"([^"]+)"', r.stdout, re.I)
        return not m or bool(WX.search(m[1]))
    except (OSError, subprocess.SubprocessError):
        return True


def action(tool, inp, cwd, fg):
    if tool.startswith("mcp__wechat__"):
        name = tool.split("__")[-1]
        return "" if name in READ else name
    if tool.startswith(("mcp__computer-use__", "mcp__remote-devices__computer")):
        return "input" if WX.search(str(inp)) or foreground() else ""
    if tool != "Bash":
        return ""
    cmd = inp.get("command") or ""
    # The incident used a path in W and separate status and shot commands.
    if UI.search(cmd) or (re.search(r"\bwechat\.sh\b", cmd, re.I) and
                          re.search(r"\b(?:shot|open|send|enter|type|clear|scroll)\b", cmd, re.I)):
        return "script"
    scripts = fg.script_sources(cmd, cwd)
    target = WX.search(cmd) or any(WX.search(s) for s, _ in scripts)
    if target and (fg.script_grabs(cmd, cwd) or re.search(
            r"\bopen\s+(?:-[A-Za-z]+\s+)*-[ab]\b|\b(?:wincap(?:\.py)?|activate\w*|setFrontmost|openApplication\w*|"
            r"launchApplication\w*|open_chat|switch_chat|send_text|send_file|setValue|AXPress|"
            r"AXRaise|AXSelected|AXFocused|AXFrontmost|setHidden|unminimize)\b", cmd, re.I)):
        return "window"
    if INPUT.search(cmd) or any(KEYS.search(s) for s, _ in scripts):
        if target or foreground():
            return "input"
    return ""


SEND = ("wechat_send_text", "wechat_send_file")
ASK = re.compile(r"\u53d1|\u4f20|\u8f6c|\u544a\u8bc9|\u8ddf.{0,12}\u8bf4|\u56de\u590d|\u56de\u4e00?\u4e0b|\bsend\b|\bforward\b|\btell\b|\breply\b", re.I)
ASK_WINDOW = 1800
RECENT = 3                  # in his newest messages naming the contact beside a send is enough; an older one must direct it there
SHORT = 12                  # a stop this short is about what is under way
FOLLOW_ON = 300             # further files of one order: this long after its first send
BENIGN = re.compile(i18n.heard("patterns.wechatguard.benign"), re.I)   # holds a word of refusal, refuses nothing
STOP = re.compile(i18n.heard("patterns.wechatguard.stop"), re.I)
HOLD = re.compile(i18n.heard("patterns.wechatguard.hold"), re.I)       # said after an order: wait, or send elsewhere
ORDER = re.compile(i18n.heard("patterns.wechatguard.order"), re.I)
NAMED = re.compile(i18n.heard("patterns.wechatguard.named"), re.I)
TO = i18n.heard("patterns.wechatguard.to")


def stops(words, later=False):
    """Whether WORDS refuse the send; LATER: said after the order, where a plain wait or another contact ends it too."""
    left = BENIGN.sub(" ", words)
    return bool(STOP.search(left) or later and HOLD.search(left))


def order(words):
    """Whether his words order a WeChat send (named: and say to whom), for a job that is handed them."""
    return bool(ORDER.search(words)) and not stops(words)


def named(words):
    return bool(NAMED.search(words))


def matches(kind, inp, words, resolve, direct=False):
    """His words name this recipient and ask for a send, and the tool's wxid is that contact's. Text and file are the
 assistant's to compose, as for any send he hands over. DIRECT: the send must be directed at the name. Never raw UI input."""
    if kind not in SEND:
        return False
    who, wxid = inp.get("to"), inp.get("to_wxid")
    value = inp.get("text" if kind == "wechat_send_text" else "path")
    if not all(isinstance(s, str) and s.strip() for s in (who, wxid, value)):
        return False
    who = who.strip()
    if who not in words or stops(words) or not ASK.search(words):
        return False
    return (not direct or bool(re.search(TO.replace("{WHO}", re.escape(who)), words, re.I))) and resolve(who) == wxid


def spent(wxid, since, now):
    """Whether an order given at SINCE was carried out: a send to WXID went out after it, FOLLOW_ON ago or more."""
    import sendguard
    try:
        sends = json.loads(sendguard.state_path().read_text())["sends"]
    except FileNotFoundError:
        return False
    first = min((s["at"] for s in sends if s["rcpt"] == "wechat:" + str(wxid) and s["state"] == "sent" and s["at"] >= since), default=now)
    return now - first >= FOLLOW_ON


def room_of(key):
    """Conversation of a sessions.json key: c_<id> is its own room, every channel key of the main chat is home."""
    base = key.split("#")[0]
    return base if base.startswith("c_") else "home"


def taken_back(words, origin, since):
    """Whether he took back an order handed to a job: a stop in the conversation it came from, after he gave it (SINCE
 when the chat log no longer has it). A long remark counts only when it speaks of sending."""
    import livecheck
    room = str((origin or {}).get("chat_id") or "")
    room = room if room.startswith("c_") else "home"
    said = [(at, " ".join(w.split())) for at, role, w, r in livecheck._rows() if role == "user" and r == room]
    given = max((at for at, w in said if any(" ".join(x.split()) in w for x in words)), default=since)
    return any(at > given and stops(w, later=True) and (len(w) <= SHORT or ASK.search(w) or WX.search(w)) for at, w in said)


def quiet_since(fg):
    """When his words closed the front gate; only a later ask of his opens a send (inf when unknown)."""
    q = fg.read().get("quiet") or {}
    try:
        return q.get("since_ts") or datetime.strptime(q["since"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=fg.TZ).timestamp()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def authorized(kind, payload, env, fg):
    """A send he asked for: the chat lane's MCP send backed by his own message in that room, or an authorized pending
 duty whose grant names the recipient. An order holds ASK_WINDOW, however much he says after it, until it is carried
 out or he takes it back. Dispatched jobs,
 heartbeat steps and raw UI input never qualify."""
    if kind not in SEND or env.get("DISPATCH_JOB"):
        return False
    import sendguard
    inp = payload.get("tool_input") or {}
    duty = env.get("TENTHLEGION_WECHAT_DUTY")
    if duty:
        import pending
        if fg.by_words() or not re.fullmatch(r"[\w-]+", duty):
            return False
        item = pending.load(fg.STATE, duty)
        if item.get("status") != "doing" or item.get("kind") != "authorized" or item.get("id") != duty:
            return False
        job = json.loads((fg.STATE / (item["job"] + ".json")).read_text())
        grants = pending.authorized(item, job)
        if taken_back(item.get("his_words") or [], job.get("origin"), pending.said_at(job, item.get("his_words") or [])):
            return False
        return any(words in grants and matches(kind, inp, words + "\n" + (item.get("step") or ""), sendguard.contact_wxid)
                   for words in item.get("his_words") or [])
    sid = payload.get("session_id")
    if not sid or env.get(fg.CHAT_ENV) != "1":
        return False
    import livecheck
    from core.config import SESSION_FILE
    sessions = json.loads(SESSION_FILE.read_text())
    key = next((k for k, s in sessions.items() if (s or {}).get("id") == sid), "")
    if not key:
        return False
    room, now = room_of(key), time.time()
    quiet = quiet_since(fg) if fg.by_words() else 0
    asks = [(at, words) for at, role, words, r in livecheck._rows() if r == room and role == "user" and 0 <= now - at <= ASK_WINDOW]
    live = [(at, words, i >= len(asks) - RECENT) for i, (at, words) in enumerate(asks)
            if at > quiet and not any(stops(w, later=True) for _, w in asks[i + 1:])]
    return any(matches(kind, inp, words, sendguard.contact_wxid, direct=not recent)
               and (recent or not spent(inp.get("to_wxid"), at, now)) for at, words, recent in live)
