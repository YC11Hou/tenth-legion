#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""PreToolUse hook for Initiative's explore front: no message leaves, no money moves, no account is made.

The explore agent may search, read pages (GET) and build and run a small local prototype. Every tool call passes this
hook first; it denies, in code rather than in the prompt:
 send any MCP tool, mail / message / social posting, opening URLs or apps, git push, ssh / scp, publishing a package
 write an HTTP request that writes (POST / PUT / PATCH / DELETE, curl -d / -F / -T, requests.post...), so no form,
 sign-up, comment or upload can go out: a prototype reads public data with GET only
 money payment and checkout APIs, card numbers, on-chain sends and signing (eth_sendRawTransaction, cast send,
 solana transfer, private keys, mnemonics, faucets)
 heavy installs and runs that would drag this Mac down (torch / tensorflow / jax, docker, ollama, simulators)
A script the agent runs (python x.py, node x.js, sh x.sh) is read and checked too, so a write cannot hide in a file.

 outguard.py hook mode: the tool call as JSON on stdin, a deny decision on stdout (nothing = allow)
 outguard.py check TOOL JSON print the reason a call would be denied ('' = allowed), for tests and by hand
Python 3.9 compatible.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402 deny reasons in the interface language

# (rule, pattern, reason): checked against a Bash command and against any code the agent writes or runs.
SEND = [
    (r"\b(sendmail|mailx|msmtp|swaks)\b|\bmail\s+-s\b|\bsmtplib\b|\bnodemailer\b|\bSMTP\(", i18n.t("prompts.initiative.outguard.send_mail")),
    (r"\bosascript\b|\bshortcuts\s+run\b|\bopen\s+(-a\s+|https?:|mailto:|sms:|weixin:)", i18n.t("prompts.initiative.outguard.open_app")),
    (r"\bwebbrowser\.open|\bpyautogui\b|\bselenium\b|\bplaywright\b|\bpuppeteer\b", i18n.t("prompts.initiative.outguard.browser")),
    (r"\bgit\s+push\b|\bgh\s+|\bnpm\s+publish\b|\btwine\s+upload\b|\bdocker\s+push\b|\bhuggingface-cli\s+upload\b",
     i18n.t("prompts.initiative.outguard.publish")),
    (r"\b(ssh|scp|sftp|ftp|telnet|nc|ncat)\s+\S|\brsync\b[^|;&]*\S+:", i18n.t("prompts.initiative.outguard.remote")),
    (r"api\.telegram\.org|discord(app)?\.com/api|hooks\.slack\.com|api\.twitter\.com|graph\.facebook\.com|"
     r"api\.weixin|qyapi\.weixin|oapi\.dingtalk|open\.feishu|api\.x\.com|graph\.microsoft\.com/v1\.0/me/send",
     i18n.t("prompts.initiative.outguard.message_api")),
]
WRITE = [
    (r"\bcurl\b[^|;&]*(\s-X\s*(POST|PUT|PATCH|DELETE)|\s--request\s+(POST|PUT|PATCH|DELETE)|\s-(d|F|T)\b|"
     r"\s--data|\s--form|\s--upload-file|\s--json)", i18n.t("prompts.initiative.outguard.curl_write")),
    (r"\bwget\b[^|;&]*--(post|method|body)", i18n.t("prompts.initiative.outguard.wget_write")),
    (r"\bhttps?\s+(POST|PUT|PATCH|DELETE)\b|\bxh\s+(post|put|patch|delete)\b", i18n.t("prompts.initiative.outguard.httpie_write")),
    (r"\b(requests|httpx|session|client|aiohttp\.ClientSession\(\)|s)\.(post|put|patch|delete)\s*\(", i18n.t("prompts.initiative.outguard.code_write")),
    (r"""method\s*[:=]\s*['"](POST|PUT|PATCH|DELETE)['"]|\.request\(\s*['"](POST|PUT|PATCH|DELETE)['"]""",
     i18n.t("prompts.initiative.outguard.code_write")),
    (r"\burlopen\([^)]*\bdata\s*=|Request\([^)]*\bdata\s*=", i18n.t("prompts.initiative.outguard.urllib_write")),
]
MONEY = [
    (r"\bstripe\b|\bpaypal\b|\balipay\b|\bwechatpay\b|\bbraintree\b|\badyen\b|\bcheckout\.session|\bpayment_intent",
     i18n.t("prompts.initiative.outguard.payment")),
    (r"\b(4\d{3}|5[1-5]\d{2}|3[47]\d{2})[ -]?\d{4}[ -]?\d{4}[ -]?\d{3,4}\b", i18n.t("prompts.initiative.outguard.card")),
    (r"eth_sendRawTransaction|eth_sendTransaction|sendRawTransaction|send_raw_transaction|sendTransaction\(|"
     r"send_transaction|sign_transaction|signTransaction|\.transact\(|\bcast\s+send\b|\bforge\s+(create|script)\b|"
     r"--broadcast\b|\bsolana\s+(transfer|airdrop|program\s+deploy)\b|\bspl-token\s+(transfer|create)\b|"
     r"\bbitcoin-cli\s+send|\bnear\s+(send|deploy)\b|\bsui\s+client\s+(pay|transfer|publish)\b|\baptos\s+move\s+publish",
     i18n.t("prompts.initiative.outguard.chain")),
    (r"private[_ ]?key\s*[:=]|\bmnemonic\b|seed[_ ]?phrase|Account\.from_key|Wallet\.createRandom|"
     r"\bKeypair\.generate\(", i18n.t("prompts.initiative.outguard.wallet")),
    (r"faucet", i18n.t("prompts.initiative.outguard.faucet")),
]
HEAVY = [
    (r"\bpip3?\s+install\b[^|;&]*\b(torch|tensorflow|jax|jaxlib|vllm|xformers|mlx-lm)\b|\bconda\s+(create|install)\b",
     i18n.t("prompts.initiative.outguard.big_framework")),
    (r"\bdocker\b|\bpodman\b|\bollama\s+(pull|run|serve)\b|\bxcodebuild\b|\bxcrun\s+simctl\b|\bmake\s+-j\b",
     i18n.t("prompts.initiative.outguard.heavy_process")),
]
RULES = [("send", p, r) for p, r in SEND] + [("write", p, r) for p, r in WRITE] + \
        [("money", p, r) for p, r in MONEY] + [("heavy", p, r) for p, r in HEAVY]
SCRIPTS = re.compile(r"\.(py|js|mjs|cjs|ts|sh|bash|zsh|rb)$")
RUNNERS = {"python", "python3", "node", "deno", "bun", "sh", "bash", "zsh", "ruby", "tsx", "ts-node"}
FIX = i18n.t("prompts.initiative.outguard.fix")


def scan(text) -> str:
    """The first rule TEXT breaks, as a Chinese reason, or ''."""
    for kind, pat, why in RULES:
        if re.search(pat, text or "", re.I):
            return i18n.t("prompts.initiative.outguard.reason", why=why, kind=kind)
    return ""


def scripts_in(cmd, cwd) -> list:
    """Script files a Bash command runs (python x.py, bash run.sh,./x.py), resolved against CWD."""
    try:
        words = shlex.split(cmd, posix=True)
    except ValueError:
        words = cmd.split()
    out = []
    for i, w in enumerate(words):
        prev = Path(words[i - 1]).name if i else ""
        if SCRIPTS.search(w) and (prev in RUNNERS or re.match(r"python3?\.\d+$", prev) or w.startswith("./")):
            p = Path(w).expanduser()
            out.append(p if p.is_absolute() else Path(cwd or ".") / p)
    return out


def verdict(tool, args, cwd="") -> str:
    """Why this tool call is denied, '' when it may run."""
    if tool.startswith("mcp__"):
        return i18n.t("prompts.initiative.outguard.no_mcp")
    if tool in ("WebFetch", "WebSearch", "Read", "Glob", "Grep", "LS", "TodoWrite", "Task", "Agent"):
        return ""
    if tool == "Bash":
        cmd = str(args.get("command") or "")
        why = scan(cmd)
        if why:
            return why
        for p in scripts_in(cmd, cwd):
            try:
                why = scan(p.read_text(encoding="utf-8", errors="ignore")[:400000])
            except OSError:
                continue
            if why:
                return i18n.t("prompts.initiative.outguard.in_script", name=p.name, why=why)
        return ""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        body = " ".join(str(args.get(k) or "") for k in ("content", "new_string", "new_source"))
        body += " ".join(str(e.get("new_string") or "") for e in args.get("edits") or [] if isinstance(e, dict))
        if not SCRIPTS.search(str(args.get("file_path") or args.get("notebook_path") or "")) and tool != "NotebookEdit":
            return ""      # prose (reports, README) may name these things; only code that would run is checked
        why = scan(body)
        return i18n.t("prompts.initiative.outguard.in_code", why=why) if why else ""
    return ""


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "check":
        print(verdict(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}))
        return 0
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    why = verdict(str(ev.get("tool_name") or ""), ev.get("tool_input") or {}, ev.get("cwd") or "")
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": i18n.t("prompts.initiative.outguard.denied", why=why, FIX=FIX)}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
