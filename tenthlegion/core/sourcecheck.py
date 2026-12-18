# SPDX-License-Identifier: MIT
"""Source check before a chat reply is sent.

A reply that tells the user how an outward matter stands (what customer service / HR / the other side said, how far it
got) must rest on the original source read in this same turn: the conversation itself (WhatsApp, WeChat, mail,
iMessage) or the responsible agent's latest log. The main lane said "one step left, just tap approve and lane 1 will send the link
sent" from the agent's own narration while the WhatsApp chat already held an error code and a resend request.

Tenth Legion's own system is no outward matter (a reply on the App's false offline
banner and a message stuck on the phone, read from tenthlegion.log, was held for "needs to read WeChat" and a warning notice reached
his chat): a status sentence about the App / Mac / logs / dispatched agents with no outside party in it is a `self`
claim, satisfied by any read of this turn, local logs and files included; an outward claim still needs its original
source, which a local read never is. A reply that stays unsourced is redone silently and never replaced by a notice.

claims(reply) -> status sentences in the reply ([] = nothing to check)
split(found) -> (outward claims, self claims)
channels(text) -> conversation channels a text names (whatsapp / wechat / mail / sms)
reads(tools) -> sources this turn's tool calls read (channels + "agent" + "local")
told(claim, known) -> whether a claim only repeats the main lines code read from the ledgers for this session
missing(reply, tools) -> what is unread for the reply's claims (None = fine)
strip(reply, claims) -> the reply without the unsourced sentences (the last resort, no notice)
"""

import re

from core import localtz

try:
    from . import i18n, owner, localtz
except ImportError:          # loaded as a top-level module by tests
    from core import i18n, localtz, owner

# A clause that is only a condition, a plan or a rule is no status: dropped before the claim test.
CLAUSE = r"[^\uff0c\u3002\uff1b\uff01\uff1f\n]"
HYPO = re.compile(CLAUSE + r"*(" + i18n.pattern("patterns.sourcecheck.hypo") + r")" + CLAUSE + r"*")
# Hedges that state no fact ("not known yet"): removed so the rest of the sentence is judged alone.
HEDGE = re.compile(i18n.pattern("patterns.sourcecheck.hedge"))
# A capitalised name is a counterpart (Evelyn, Reyven), our own tools are not.
TOOLS = (r"(?!(?:Claude|Tenth Legion|Python|Opus|Bash|Chrome|Safari|Git|Mac|Notes|Timeline|Discord|App|Outlook|Gmail|Google|"
         r"Apple|WiFi|Wi|Graph|Canvas|VPN|Doubao|Whisper|Fable|Sonnet|Haiku|Base|Relay|Worker|Cloudflare|Xcode|"
         r"TestFlight|Simulator|Agent|Swift|Web|Link)\b)")
# The other side as subject; "with / ask / to customer service" is us acting on it, he / she is as often the user or a family member.
COUNTER = r"((?:" + i18n.pattern("patterns.sourcecheck.counter") + r")|" + TOOLS + r"[A-Z][a-z]{2,9}\b)"
SAID = r"(" + i18n.pattern("patterns.sourcecheck.said") + r")"
CLAIM = [
    re.compile(COUNTER + CLAUSE + r"{0,10}?" + SAID),
    re.compile(i18n.pattern("patterns.sourcecheck.claim")),
]
# Tenth Legion's own system as the subject; OUTSIDE = a party or matter outside it, which keeps a sentence outward.
SELF = re.compile(i18n.pattern("patterns.sourcecheck.self"), re.I)
NAMES = "|".join(re.escape(n) for n in localtz.setting("sourcecheck.contacts", []) or [] if n)   # people by name (config)
OUTSIDE = re.compile(COUNTER + r"|" + i18n.pattern("patterns.sourcecheck.outside") + (r"|" + NAMES if NAMES else ""), re.I)
CHANNELS = {
    "whatsapp": re.compile(r"whats\s*app", re.I),
    "wechat": re.compile(i18n.pattern("patterns.sourcecheck.wechat"), re.I),
    "mail": re.compile(i18n.pattern("patterns.sourcecheck.mail"), re.I),
    "sms": re.compile(i18n.pattern("patterns.sourcecheck.sms"), re.I),
}
# Tool calls that read a source: MCP read tools by name, Bash / Read by what they open.
MCP_READS = {
    "whatsapp": re.compile(r"^mcp__whatsapp__whatsapp_(get_messages|search|new_messages|current_chat|get_image|list_sessions)$"),
    "wechat": re.compile(r"^mcp__wechat__wechat_(get_messages|search|current_chat|get_image|list_sessions)$"),
    "mail": re.compile(r"^mcp__mail__mail_(get_message|find_messages)$"),
}
SHELL_READS = {
    "whatsapp": re.compile(r"ChatStorage\.sqlite|whatsapp", re.I),
    "wechat": re.compile(r"wechat_chat\.py|chat-reader|wechat_images\.py|wechat_voice\.py"),
    "mail": re.compile(r"mail_recent\.py|graph_client|/me/messages|Envelope Index"),
    "sms": re.compile(r"chat\.db"),
    "agent": re.compile(r"dispatch\.py\s+(tail|status)\s+J\d{8}-\d{6}-[0-9a-f]{4}|state/dispatch/J\d{8}-\d{6}-[0-9a-f]{4}\.(log|json)"
                       r"|state/evidence/|" + re.escape(str(localtz.setting("evidence_home", "state/evidence")).replace("~/", "", 1).rstrip("/")) + "/"),
}
# Local reads (logs, state, diagnostics) count for Tenth Legion's own status only; context/ (memory, notes) is no source.
LOCAL = re.compile(r"\.(log|jsonl?|txt|plist|db|sqlite|csv|out|err|tty|ips|crash)\b|tenthlegion/state/|/logs?/|Library/Logs|"
                   r"DiagnosticReports|crashlog\.py|tests/run\.py|\bgit\s+(log|show|diff|status)\b|\bps\s|\blsof\b|"
                   r"\blaunchctl\s+(list|print)\b|\bdevicectl\b|\blog\s+show\b|tenthlegionctl\s+(status|logs?|backlog|link|tz)\b|"
                   r"dispatch\.py\s+(status|tail|show|governor|pending)\b")
OUTWARD_KINDS = ("whatsapp", "wechat", "mail", "sms", "agent")


def sentences(text):
    return [s.strip() for s in re.split(r"[\u3002\uff01\uff1f!?\n\uff1b;]+", text or "") if s.strip()]


def claims(reply):
    """Sentences of REPLY that state how an outward matter stands."""
    out = []
    for s in sentences(reply):
        core = HEDGE.sub("", HYPO.sub("", s))
        if any(p.search(core) for p in CLAIM):
            out.append(s)
    return out


def split(found):
    """(outward, self): a claim naming Tenth Legion's own system and no outside party is about Tenth Legion itself."""
    own = [c for c in found if SELF.search(c) and not OUTSIDE.search(c)]
    return [c for c in found if c not in own], own


def channels(text):
    return {name for name, p in CHANNELS.items() if p.search(text or "")}


def reads(tools):
    """Sources the turn's tool calls read: {"whatsapp", "wechat", "mail", "sms", "agent", "local"} subset."""
    got = set()
    for t in tools or []:
        name, inp = t.get("name") or "", t.get("input") or {}
        got |= {k for k, p in MCP_READS.items() if p.match(name)}
        if name in ("Bash", "Read", "Grep"):
            arg = " ".join(str(inp.get(k) or "") for k in ("command", "file_path", "path", "pattern"))
            got |= {k for k, p in SHELL_READS.items() if p.search(arg)}
            rest = re.sub(r"\S*context/\S*", "", arg)
            if (name != "Bash" and rest.strip()) or LOCAL.search(rest):
                got.add("local")
    return got


def told(claim, known) -> bool:
    """CLAIM says nothing beyond KNOWN, the main lines this session was given: every number in it stands there and so
 do three fifths of its Chinese character pairs (two fifths when a clock time pins the sentence to one entry), words for
 him left out on both sides. Three fifths, not two thirds (2026-12-18 live questions): a fair summary of a digest entry
 scored 0.62 and its hold sent the session to re-read every source for the rest of the day, while the false
 statements tried scored 0.56 at most. Anything he would hear for the first time still needs its source."""
    person = i18n.pattern("patterns.sourcecheck.person")          # "you" in a reply is "he himself" in the digest
    claim, known = re.sub(person, "", claim), re.sub(person, "", known)
    han = re.findall(r"[\u4e00-\u9fff]+", claim)
    pairs = {w[i:i + 2] for w in han for i in range(len(w) - 1)}
    numbers = set(re.findall(r"\d+", claim))
    clock = re.search(r"\d{1,2}:\d\d", claim)
    share = sum(p in known for p in pairs) / (len(pairs) or 1)
    return numbers <= set(re.findall(r"\d+", known)) and share >= (2 / 5 if clock and clock.group() in known else 3 / 5)


def missing(reply, tools, known=""):
    """None when REPLY states no status or this turn read its source; else {"claims", "need", "read"}. Outward claims:
 a reply that names a conversation channel needs a read of one of the channels it names (the agent's narration of
 a chat is not the chat), otherwise any outward source; a local read never counts. Claims about Tenth Legion itself: any
 read of this turn, local logs and files included."""
    outward, own = split([c for c in claims(reply) if not (known and told(c, known))])
    got = reads(tools)
    if outward:
        named = channels(reply)
        if not ((got & named) if named else (got & set(OUTWARD_KINDS))):
            return {"claims": outward, "need": sorted(named) or ["any"], "read": sorted(got)}
    if own and not got:
        return {"claims": own, "need": ["local"], "read": []}
    return None


WHERE = ("WhatsApp: mcp__whatsapp__whatsapp_get_messages; WeChat: mcp__wechat__wechat_get_messages or "
         "skills/daily-check/wechat_chat.py; mail: mcp__mail__mail_find_messages / mail_get_message; the agent: "
         "python3 tenthlegion/dispatch/dispatch.py tail <job id>")


def nudge(miss, last=False):
    quoted = "\n".join(f"- {c}" for c in miss["claims"][:5])
    if miss["need"] == ["local"]:
        return ("[Runtime source check: your reply was NOT sent. It states how Tenth Legion's own system stands (App, Mac, "
                "logs, dispatched agents) but this turn read nothing. Read the log / state / agent record it rests on "
                "(tenthlegion/state/logs/tenthlegion.log, python3 tenthlegion/dispatch/dispatch.py status / tail <job id>), then answer "
                f"again from what you read; do not mention this check to {owner.ref()}.\n"
                f"Sentences in question:\n{quoted}]")
    if last:
        return ("[Runtime source check, second time: your reply was again NOT sent, its status sentences are still "
                f"unread this turn. Read the source now ({WHERE}) or leave those sentences out and say plainly what is "
                f"not confirmed yet. Do not mention this check to {owner.ref()}.\n"
                f"Sentences in question:\n{quoted}]")
    need = "any original source" if miss["need"] == ["any"] else "the conversation itself on " + " / ".join(miss["need"])
    return (i18n.t("prompts.sourcecheck.outward_nudge", need=need, v3=', '.join(miss['read']) or 'nothing', WHERE=WHERE, quoted=quoted))


def strip(reply, found):
    """REPLY without the unsourced status sentences: what goes out once the silent redos are used up (no status claim without a read
 conclusion), never a notice about the check in the user's chat. Empty -> nothing is sent."""
    out = reply or ""
    for c in found:
        out = out.replace(c, "")
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(l for l in out.splitlines() if re.search(r"[\w\u4e00-\u9fff]", l) or not l.strip()))
    return out.strip() if re.search(r"[\w\u4e00-\u9fff]{4,}", out) else ""
