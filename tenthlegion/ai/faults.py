# SPDX-License-Identifier: MIT
"""What went wrong with another AI and what to do about it, in the user's language, from the error texts of every runtime.

explain is the one place both the connection page's test message and a failed chat turn or agent run get their words
from. A text it does not recognize comes back as it was. Claude's own errors are left to Claude Code.
"""
from __future__ import annotations

import re
import time
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai import catalog, store         # noqa: E402
from core import i18n                 # noqa: E402

ONLINE_URL = "http://captive.apple.com/hotspot-detect.html"     # answers "Success" wherever there is a network
NETWORK = ("address", "cut")        # could also be this Mac's own network
FATAL = ("key", "balance", "plan", "model", "address", "odd")       # asking again changes nothing
LOCAL = ("127.0.0.1", "localhost", "::1")
# First match wins: a service may send "no money" as 402, 403 or 429, and "no such model" as 400, 403 or 404.
# A service answers in its own language whatever the interface speaks, so the words of every language pack count.
KINDS = [(kind, re.compile("|".join([rx, *(w for c in i18n.LANGS if (w := i18n.table(c).get(f"patterns.ai.fault_{kind}")))]), re.I)) for kind, rx in (
    ("cut", r"mid-response|stream (closed|disconnected)|before (response\.)?completed|incomplete (chunked )?read|socket hang up|ECONNRESET|connection to the api was lost|response stopped arriving|no chunk received|ended before a finish"),
    ("odd", r"not a model service|empty or malformed response|unexpected token|not valid json|failed to parse|error decoding response"),
    ("plan", r"usage limit|limit (will )?reset|\b(message|monthly|weekly|daily|hourly|free|plan|subscription|spending)( \w+)? limit|request allowance|free_usage_exhausted|out of (free )?(credits|messages|usage)"),
    ("balance", r"\b402\b|insufficient[ _](balance|quota|credit|funds)|exceeded your current quota|quota exceeded|credit balance|no credits|arrears"),
    ("model", r"model(?:[^.\n]|\.(?=\S)){0,120}(not exist|not found|does not support|not supported|no access|not have access)|model_not_found|unknown model|no such model|invalid model|issue with the selected model"),
    ("rate", r"\b429\b|rate.?limit|too many requests"),
    ("key", r"\b401\b|\b403\b|/login|(invalid|incorrect|wrong)[ _](api[ _-]?|x-api-)key|authentication|unauthori[sz]ed|sign in again|(not|no longer) signed in|sign-in has expired|refresh token"),
    ("gone", r"^[\w ()/.-]+ ended( before it was done\b.*)?$"),
    ("slow", r"no answer within|did not answer \S+ in \d+ s|timed? ?out|\b408\b|\b504\b"),
    ("down", r"\b5\d\d\b|overloaded|high demand|unavailable"),
    ("address", r"\b404\b|\b405\b|invalid url|routing discovery|connection (refused|error|reset|failed)|unable to connect|can't reach|error sending request|ECONN|ENOTFOUND|EHOSTUNREACH|nodename nor servname|name or service"))]

USED_UP = ("codex_plan", "plan", "balance")
PITCH = re.compile("|".join([r"upgrade|purchas|\bbuy\b|top.?up|add (more )?(credits?|funds)|billing|pricing|subscribe|(chatgpt|grok)\.com",
                            *(w for c in i18n.LANGS if (w := i18n.table(c).get("patterns.ai.pitch")))]), re.I)
RESET = re.compile("|".join([r"open again \((?P<ours>[^)]+)\)|(?:resets?|try again|available again|renews)(?: at| on| in)? (?P<theirs>[^.;(]{0,30}\d[^.;(]{0,20})",
                            *(w for c in i18n.LANGS if (w := i18n.table(c).get("patterns.ai.reset")))]), re.I)


def again(words: str) -> str:
    """When a used-up plan opens again, as far as WORDS say."""
    m = RESET.search(words)
    if not m:
        return i18n.t("ai.fault.again_unknown")
    return i18n.t("ai.fault.again", at=m["ours"]) if m["ours"] else i18n.t("ai.fault.again_theirs", at=(m["theirs"] or m["zh"]).strip())


def quotable(words: str, what: str) -> str:
    """The service's own words as far as he should read them: of a used-up plan none, else all but the parts that ask him to pay."""
    if what in USED_UP:
        return ""
    if not PITCH.search(words):
        return words
    return " ".join(x for x in re.split(r"(?<=[.!?;,])\s+|(?<=[\u3002\uff01\uff1f\uff1b\uff0c])", words) if x and not PITCH.search(x)).rstrip(" ,;\uff0c\uff1b")


def kind(text: str) -> str:
    """Which fault TEXT tells of ("" when it is none of them)."""
    return next((k for k, rx in KINDS if rx.search(text or "")), "")


def discovery(text):
    return "workspace routing discovery timed out" in (text or "").lower()


def visible(worker, reply, result):
    """Share a short fault window across lanes of one conversation."""
    with worker.lock:
        if result.get("ok"):
            worker.last_failure = None
        elif result.get("fault") and reply:
            now = time.monotonic()
            last = getattr(worker, "last_failure", None)
            if last and last[0] == reply and now - last[1] < 60:
                return ""
            worker.last_failure = (reply, now)
    return reply


def online() -> bool:
    """Whether this Mac has a network at all, whoever the AI is."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    proxies = urllib.request.getproxies_environment()
    def probe(url, via):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler(via))
            with opener.open(url, timeout=2) as response:
                return response.status == 204 or b"Success" in response.read(400)
        except (OSError, ValueError):
            return False
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        direct = pool.submit(probe, ONLINE_URL, {})
        other = pool.submit(probe, "https://www.gstatic.com/generate_204", proxies)
        return any(done.result() for done in as_completed((direct, other)))
    finally:
        pool.shutdown(wait=False)


def explain(route, text: str, here=False, role="chat") -> str:
    """TEXT of a failed run on ROUTE as cause, next step and the original words, those that ask for money left to the log.
 HERE: shown beside the fields to fix."""
    spec, words = catalog.PROVIDERS.get(route.provider) or {}, " ".join(store.redact(text).split())
    what = kind(words)
    if route.runtime == "codex" and discovery(words):
        return i18n.t("ai.fault.discovery")
    if not what or route.provider == "claude":
        return text
    program = route.runtime == "acp" or route.runtime == "codex" and not route.key       # signed in through its own program
    host = urlsplit(route.base_url).hostname or ""
    plan = spec.get("group") == "plan" and route.runtime != "codex"         # Codex with a key is billed by use
    if program and (what in ("address", "odd") or what == "cut" and route.runtime == "acp"):       # between its program and its service: no address of ours
        what = "reach"
    if program and what in ("plan", "balance") and route.runtime == "codex":
        what = "codex_plan"
    elif what == "balance" and plan:
        what = "plan"
    elif what == "plan" and not plan:
        what = "balance"
    elif what == "address" and (spec.get("local") and route.provider != "custom" or route.provider == "custom" and host in LOCAL):
        what = "local"
    elif what in ("address", "odd") and route.provider != "custom" and not spec.get("needs_url") and not spec.get("cloud"):
        answered = what == "odd" or re.search(r"\b40[45]\b|invalid url", words, re.I)
        what = "fixed" if answered else "unreached"         # an address he did not type and cannot correct
    elif what == "cut" and route.runtime in ("codex", "claude-code"):
        what = "codex_cut"      # its words do not tell a web page or another broken answer from a pause in the middle
    elif what == "model" and route.runtime == "codex":
        what = "codex_plan_model" if program else "codex_model"
    elif what == "model" and "issue with the selected model" in words:
        what = "claude_model"   # Claude Code's words for any 404, a moved address too
    elif what == "model" and not route.model:
        what = "own_model"      # the program picked it
    t = i18n.table(i18n.lang())
    name = t.get(f"ai.name.{route.provider}") or spec.get("name") or route.provider
    if route.provider == "custom":
        name = i18n.t("ai.fault.custom")
    at = route.base_url or (catalog.PROVIDERS["openai"]["openai_url"] if route.runtime == "codex" else "")
    if spec.get("named"):       # one conversation's or one task's: turned off there, not in the settings
        said = i18n.t("ai.fault.named" if role == "chat" else "ai.fault.named_job", name=name)
    elif program and what == "key":
        said = i18n.t("ai.error.codex_login" if route.runtime == "codex" else "ai.error.acp_login", name=name, login=spec.get("login", ""))
    else:
        said = i18n.t(f"ai.fault.{what}", name=name, model=route.model or "-", at=at or name, again=again(words), where=i18n.t("ai.fault.here" if here else "ai.fault.settings", name=name),
                      other=i18n.t("ai.fault.other_ai" if program or route.runtime == "codex" else "ai.fault.other_model"))     # no field for a model on their row
    for side in (f"{name} ", f" {name}"):       # no space where Chinese meets Chinese
        if not side.strip()[-1 if side[-1] == " " else 0].isascii():
            said = said.replace(side, name)
    words = quotable(re.sub(r"^API Error:?\s*", "", words), what)[:300]
    own = "" if not words or "/login" in words or program and what == "key" else f"\n\n{i18n.t('ai.fault.words')}{words}"      # Claude Code's words for any refused key: not his way in
    return said + own + ("" if here else f"\n\n{i18n.t('ai.fault.kept_job' if role == 'dispatch' else 'ai.fault.kept')}")


def theirs(route, text: str, role="chat") -> str:
    """The explanation of a connection failure that is the service's own (wrong address, stopped server), "" while this
 Mac itself is offline: then the message is better kept and answered once the network is back."""
    if route.provider == "claude":
        return ""
    host = urlsplit(route.base_url).hostname or ""
    if host not in LOCAL and not online():
        return ""
    said = explain(route, text, role=role)
    return "" if said == text else said
