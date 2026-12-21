# SPDX-License-Identifier: MIT
"""WeChat policy for tool calls, independent of idle time and dispatch priority."""
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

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
NO = re.compile(r"\u522b|\u4e0d\u8981|\u4e0d\u7528|\u5148\u4e0d|\u52ff|\bdon'?t\b|\bdo not\b|\bnever\b", re.I)
ASK_WINDOW = 1800


def matches(kind, inp, words, resolve):
    """His words name this recipient and ask for a send, and the tool's wxid is that contact's. Text and file are the
 assistant's to compose, as for any send he hands over. Never raw UI input."""
    if kind not in SEND:
        return False
    who, wxid = inp.get("to"), inp.get("to_wxid")
    value = inp.get("text" if kind == "wechat_send_text" else "path")
    if not all(isinstance(s, str) and s.strip() for s in (who, wxid, value)):
        return False
    return who.strip() in words and bool(ASK.search(words)) and not NO.search(words) and resolve(who.strip()) == wxid


def room_of(key):
    """Conversation of a sessions.json key: c_<id> is its own room, every channel key of the main chat is home."""
    base = key.split("#")[0]
    return base if base.startswith("c_") else "home"


def quiet_since(fg):
    """When his words closed the front gate; only a later ask of his opens a send (inf when unknown)."""
    q = fg.read().get("quiet") or {}
    try:
        return q.get("since_ts") or datetime.strptime(q["since"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=fg.TZ).timestamp()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def authorized(kind, payload, env, fg):
    """A send he asked for: the chat lane's MCP send backed by his own recent message in that room, or an authorized
 pending duty whose grant names the recipient. Dispatched jobs, heartbeat steps and raw UI input never qualify."""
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
    if not asks or NO.search(asks[-1][1]):
        return False
    return any(at > quiet and matches(kind, inp, words, sendguard.contact_wxid) for at, words in asks[-3:])
