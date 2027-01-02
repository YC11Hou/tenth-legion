# SPDX-License-Identifier: MIT
"""WeChat policy for tool calls, independent of idle time and dispatch priority.

A send passes on evidence, never on a stray word:
1. For: a message of his that hands this recipient a send. Once found it is a record (orders.json) every lane reads; what he
 says about anything else leaves it standing until it is carried out, taken back or ASK_WINDOW old.
2. Against: a later message, or a part of the same one, that speaks of this send (against). A word of refusal about
 something else is no evidence. Without evidence against, no order counts as taken back.
3. Both, and what he meant cannot be told: refused with both sentences, to be put to him once; his "send it" settles it.
4. No evidence for: refused, as ever. Each verdict is kept with its sentences; `wechatguard.py orders | verdicts [N]`.
"""
import contextlib
import fcntl
import hashlib
import json
import os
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
TINY = 4                    # nothing but a word of refusal: it may well mean this
SHORT = 12                  # a halt this short is about what is under way
FOLLOW_ON = 300             # further files of one order: this long after its first send
BENIGN = re.compile(i18n.heard("patterns.wechatguard.benign"), re.I)   # holds a word of refusal, refuses nothing
STOP = re.compile(i18n.heard("patterns.wechatguard.stop"), re.I)
ORDER = re.compile(i18n.heard("patterns.wechatguard.order"), re.I)
ABOUT = re.compile(i18n.heard("patterns.wechatguard.about"), re.I)     # speaks of the send: whom it goes to, what is sent
ONLY = re.compile(i18n.heard("patterns.wechatguard.only"), re.I)       # "only to X": nobody else any more
NAMED = re.compile(i18n.heard("patterns.wechatguard.named"), re.I)
TO = i18n.heard("patterns.wechatguard.to")
UNSEND, REDIRECT, BARE, LOOK, WHOM, OTHER, ASKING, SENDS, GO = (re.compile(i18n.heard("patterns.wechatguard." + k), re.I) for k in (
    "unsend", "redirect", "bare", "look", "whom", "other", "asking", "sends", "go"))
PAST = i18n.heard("patterns.wechatguard.past")
KEEP, KEEP_S = 500, 14 * 86400      # verdicts and orders kept
COUNTED = r"(?!\d|\s*[\u70b9\u4e2a\u4efd\u5f20\u6761\u904d\u6b21\u53f7\u5206\u5c0f\u5929])"     # a name's digit, not "1 copy" or "1 o'clock"


def stops(words):
    """Whether a text that is not his (a task handed on) holds a word of refusal at all."""
    return bool(STOP.search(BENIGN.sub(" ", words)))


def parts(words):
    """His message clause by clause: he parts them with punctuation, with two spaces, or with one between Chinese words."""
    return [c.strip() for c in re.split(r"[\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]+|\s{2,}|(?<=[\u4e00-\u9fff])\s(?=[\u4e00-\u9fff])", words) if c.strip()]


def against(words, inp=None, later=True):
    """("stop" | "unclear" | "", clause): what WORDS hold against the send INP. stop: the clause is about sending, or the
 whole message is a bare halt. unclear: a halt that may mean this send or something else. LATER: said after the order,
 where wait, look first and send elsewhere count too."""
    names, found = called(inp or {}), ("", "")
    clauses = [(c, BENIGN.sub(" ", c)) for c in parts(words)]
    here = lambda c: any(re.search(spoken(n), c) or (n.rstrip("0123456789 ") or n) in c for n in names)
    if later and names and ONLY.search(words) and not here(words):
        return "stop", words
    bare = lambda c: bool(BARE.search(c) or LOOK.search(c))
    for c, left in clauses:
        if ASKING.search(c):
            continue
        if UNSEND.search(left):
            if not (names and OTHER.search(left) and not here(c)):
                return "stop", c
            if not here(words):                      # not to somebody else, and no word of whom instead
                found = ("unclear", c)
        elif later and REDIRECT.search(left) and names and not here(c):
            return "stop", c
        elif bare(left) and (later or not LOOK.search(left) and STOP.search(left)):
            if len(words.strip()) <= SHORT or all(bare(x) for _, x in clauses):
                return "stop", c
            found = ("unclear", c)
        elif STOP.search(left) and (here(c) or WHOM.search(c) or ABOUT.search(left) or SENDS.search(left) or len(words.strip()) <= TINY):
            found = found if found[0] else ("unclear", c)
    return found


def order(words):
    """Whether his words order a WeChat send (named: and say to whom), for a job that is handed them."""
    return bool(ORDER.search(words)) and not against(words, later=False)[0]


def named(words):
    return bool(NAMED.search(words))


def called(inp):
    """The names his words may give the recipient of a send: `to`, and for the file helper, by its exact wxid, every name
 it has (he said the Chinese one, his WeChat shows File Transfer)."""
    import sendguard
    who, helper = str(inp.get("to") or "").strip(), sendguard.helper_names()
    return helper if inp.get("to_wxid") == "filehelper" and who in helper else (who,) if who else ()


def spoken(who):
    """Regex for a contact's name in his words, spaces aside: he types 'Ann 1' for the contact Ann1."""
    name = "".join(who.split())
    loose = r"[ \t\u3000]*".join(map(re.escape, name))
    head, tail = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", name) else "", ""
    if re.search(r"[A-Za-z0-9]$", name):
        tail = COUNTED if name[-1].isdigit() else r"(?![A-Za-z0-9])"
    return f"(?:{re.escape(who)}|{head}{loose}{tail})"


def fault(kind, inp, resolve):
    """What is wrong with the call itself, "" when it names one real recipient by name and wxid and has something to send."""
    who, wxid = inp.get("to"), inp.get("to_wxid")
    value = inp.get("text" if kind == "wechat_send_text" else "path")
    if kind not in SEND or not all(isinstance(s, str) and s.strip() for s in (who, wxid, value)):
        return "call"
    return "" if resolve(who.strip()) == wxid else "wxid"


def orders_it(words, inp, direct=False):
    """Whether WORDS hand this recipient a send: directed at the name, or (not DIRECT) naming it beside a send that is
 still to be made, or the bare name in answer to whom. Text and file are the assistant's to compose."""
    name = "(?:" + "|".join(map(spoken, called(inp))) + ")"
    if re.search(TO.replace("{WHO}", name), words, re.I):
        return True
    if direct or not re.search(name, words) or re.search(PAST.replace("{WHO}", name), words, re.I):
        return False
    rest = re.sub(name, " ", words)
    return bool(SENDS.search(rest)) or not re.search(r"\w\w", rest)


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


def taken_back(words, origin, since, inp=None):
    """The message, (at, words, clause, kind), that speaks against an order handed to a job, in the conversation it came
 from and after he gave it (SINCE when the chat log no longer has it); None when there is none. Of INP None only a
 plain stop counts."""
    import livecheck
    room = str((origin or {}).get("chat_id") or "")
    room = room if room.startswith("c_") else "home"
    said = [(at, w) for at, role, w, r in livecheck._rows() if role == "user" and r == room]
    flat = lambda w: " ".join(w.split())
    given = max((at for at, w in said if any(flat(x) in flat(w) for x in words)), default=since)
    return standing([(at, w) for at, w in said if at > given], inp, unclear=inp is not None)


def standing(later, inp, unclear=True):
    """The first message of LATER that stops the send, else the last UNCLEAR one his plain "send it" did not settle."""
    open_ = None
    for at, w in later:
        kind, clause = against(w, inp)
        if kind == "stop":
            return at, w, clause, kind
        if kind and unclear:
            open_ = (at, w, clause, kind)
        elif GO.search(w):
            open_ = None
    return open_


def quiet_since(fg):
    """When his words closed the front gate; only a later ask of his opens a send (inf when unknown)."""
    q = fg.read().get("quiet") or {}
    try:
        return q.get("since_ts") or datetime.strptime(q["since"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=fg.TZ).timestamp()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def store():
    import sendguard
    return sendguard.state_path().parent


@contextlib.contextmanager
def book():
    """The orders on record, {id: order}, under one lock for every lane; a damaged file starts anew, the chat log has all of it."""
    p = store() / "wechat_orders.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(str(p) + ".lock", "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(p.read_text())
            data = {k: o for k, o in data.items() if time.time() - o["at"] < KEEP_S}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            data = {}
        yield data
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, p)


def quote(at, words, clause=""):
    """One sentence of his as evidence: message id, time, words, and the clause that counts."""
    import livecheck
    mid = ""
    try:
        with open(livecheck.CHAT_FILE, "rb") as f:
            f.seek(max(0, os.path.getsize(livecheck.CHAT_FILE) - livecheck.CHAT_TAIL))
            for line in f.read().decode("utf-8", "replace").splitlines()[1:]:
                if words in line or json.dumps(words)[1:-1] in line:
                    m = json.loads(line)
                    if m.get("text") == words and livecheck._ts(m.get("ts")) == at:
                        mid = str(m.get("id") or "")
    except (OSError, ValueError, AttributeError):
        pass
    return {"msg": mid, "at": at, "time": clock(at), "words": words, **({"clause": clause} if clause and clause != words else {})}


def clock(at):
    from core import localtz
    return datetime.fromtimestamp(at, localtz.STORE).strftime("%m-%d %H:%M:%S")


def weigh(room, said, inp, now, since=0):
    """(why, order) for the send INP on SAID, his messages of ROOM [(at, words)] in ASK_WINDOW: "" when an order stands.
 Orders found are put on record; one on record stands however far back it is by now."""
    wxid, best = inp["to_wxid"], ("none", None)
    rank = ("none", "sent", "stopped", "unclear").index
    with book() as orders:
        for i in range(len(said) - 1, -1, -1):
            at, words = said[i]
            key = f"{room}:{at:.0f}:{wxid}:{hashlib.md5(words.encode()).hexdigest()[:6]}"
            if at <= since or not any(re.search(spoken(n), words) for n in called(inp)) or \
                    key not in orders and not orders_it(words, inp, direct=i < len(said) - RECENT):
                continue
            o = orders.setdefault(key, {"room": room, "wxid": wxid, "at": at, "until": at + ASK_WINDOW, "for": quote(at, words), "what": []})
            o["to"] = inp["to"]
            o["what"] = list(dict.fromkeys(o["what"] + [label(inp)]))[-20:]
            own = against(words, inp, later=False)
            no = (at, words, own[1], own[0]) if own[0] else standing(said[i + 1:], inp)
            if own[0] == "unclear" and any(GO.search(w) for _, w in said[i + 1:]):
                no = standing(said[i + 1:], inp)
            o["against"] = quote(*no[:3]) if no else None
            why = {"stop": "stopped", "unclear": "unclear"}[no[3]] if no else "sent" if spent(wxid, at, now) else ""
            o["state"] = why or "open"
            if not why:
                return "", dict(o)
            if rank(why) > rank(best[0]):
                best = (why, dict(o))
    return best


def label(inp):
    """Which thing: the file's name, or the start of the text."""
    return os.path.basename(inp["path"]) if inp.get("path") else " ".join(str(inp.get("text") or "").split())[:40]


def verdict(kind, payload, env, fg):
    """{ok, why, for, against,...} for a send, kept on record with its evidence: the chat lane's MCP send backed by his own
 message in that room, or an authorized pending duty whose grant names the recipient. Dispatched jobs, heartbeat steps
 and raw UI input never qualify."""
    inp = payload.get("tool_input") or {}
    v = {"ok": False, "why": "lane", "for": None, "against": None}
    if kind in SEND and not env.get("DISPATCH_JOB"):
        v.update(judged(kind, payload, inp, env, fg))
        v["ok"] = not v["why"]
    if kind in SEND:
        keep({"at": clock(time.time()), "lane": env.get("DISPATCH_JOB") or env.get("TENTHLEGION_WECHAT_DUTY") or str(payload.get("session_id") or ""),
              **({} if env.get("TENTHLEGION_UNKEPT") else {"to": inp.get("to"), "wxid": inp.get("to_wxid"), "what": label(inp)}), **v})
    return v


def authorized(kind, payload, env, fg):
    return verdict(kind, payload, env, fg)["ok"]


def judged(kind, payload, inp, env, fg):
    import sendguard
    duty, sid = env.get("TENTHLEGION_WECHAT_DUTY"), payload.get("session_id")
    if not duty and (not sid or env.get(fg.CHAT_ENV) != "1"):
        return {}
    wrong = fault(kind, inp, sendguard.contact_wxid)
    if wrong:
        return {"why": wrong}
    if duty:
        import pending
        if fg.by_words() or not re.fullmatch(r"[\w-]+", duty):
            return {}
        item = pending.load(fg.STATE, duty)
        if item.get("status") != "doing" or item.get("kind") != "authorized" or item.get("id") != duty:
            return {}
        job = json.loads((fg.STATE / (item["job"] + ".json")).read_text())
        his, since = item.get("his_words") or [], pending.said_at(job, item.get("his_words") or [])
        grants = pending.authorized(item, job)
        words = next((w for w in his if w in grants and not against(w, inp, later=False)[0]
                      and orders_it(w + "\n" + (item.get("step") or ""), inp)), None)
        if words is None:
            return {"why": "none"}
        no = taken_back(his, job.get("origin"), since, inp)
        return {"why": {"stop": "stopped", "unclear": "unclear"}[no[3]] if no else "", "for": quote(since, words),
                "against": quote(*no[:3]) if no else None}
    import livecheck
    from core.config import SESSION_FILE
    sessions = json.loads(SESSION_FILE.read_text())
    key = next((k for k, s in sessions.items() if (s or {}).get("id") == sid), "")
    if not key:
        return {}
    room, now = room_of(key), time.time()
    said = [(at, words) for at, role, words, r in livecheck._rows() if r == room and role == "user" and 0 <= now - at <= ASK_WINDOW]
    why, o = weigh(room, said, inp, now, quiet_since(fg) if fg.by_words() else 0)
    return {"why": why, "for": (o or {}).get("for"), "against": (o or {}).get("against")}


def keep(row):
    """One line per verdict; the oldest go."""
    p = store() / "wechat_verdicts.jsonl"
    with open(str(p) + ".lock", "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        old = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
        tmp = p.with_suffix(".tmp")
        tmp.write_text("\n".join(old[1 - KEEP:] + [json.dumps(row, ensure_ascii=False)]) + "\n", encoding="utf-8")
        os.replace(tmp, p)


def explain(v):
    """Why a send was refused, with his own sentences."""
    say = lambda q: i18n.t("prompts.wechatguard.quote", time=q["time"], words=q["words"][:200], msg=q["msg"] or "-") if q else ""
    return i18n.t("prompts.wechatguard." + v["why"], yes=say(v.get("for")), no=say(v.get("against")))


def main(argv):
    what, n = (argv + ["orders"])[0], int(argv[1]) if len(argv) > 1 else 10
    if what == "verdicts":
        p = store() / "wechat_verdicts.jsonl"
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()[-n:]] if p.exists() else []
    elif what == "orders":
        p = store() / "wechat_orders.json"
        rows = sorted(json.loads(p.read_text()).values(), key=lambda o: o["at"])[-n:] if p.exists() else []
        for o in rows:
            if o["state"] == "open" and o["until"] < time.time():
                o["state"] = "expired"
    else:
        print(__doc__)
        return 2
    print("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
