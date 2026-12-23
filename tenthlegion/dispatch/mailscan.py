#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Every mail one Bash command would send, read out of the command itself (sendguard.py rule 9).

2026-12-23: the send hook knew one shape, a literal `send_email.py --real`; a command it could not split, a script name put
together from variables, a renamed copy, Python importing the Graph client, curl to Graph or the mail MCP started by hand
all passed unseen. scan returns the mails it can read in full (recipients, subject, body, attachments) and, for a
command that does send mail in a way it cannot read, why: the gate refuses those and names the plain form.
 1. Shell read here: quotes, comments, heredocs, `$(...)`, VAR=value, functions with $1..$9, `for x in a b`, `cd`,
 `bash -c` / `eval` / a script piped or fed to a shell.
 2. A mail script = any word ending in send_email.py; --real is what makes it a send (test mode mails the operator).
 3. Code that is run (-c, a heredoc fed to an interpreter, a script file named on the line) sends mail when it names
 a mail route (ROUTE) and a sending call (CALL). Reading, searching, editing or committing such text runs nothing.
Obfuscated code (base64, a module importing another) is beyond a reader of commands: that has to be stopped at the sending
call itself. Python 3.9 compatible.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

LIT, GAP = "\x01", "\x02"              # a dollar sign that is only text; a value this reader cannot know
SCRIPT = "send_email.py"
ROUTE = re.compile(r"graph\.microsoft\.com|graph_client|mail[-_]mcp|\bmail\.(?:drafts|graph)\b|send_email|travel_reply_line")
CALL = re.compile(r"sendMail\b|/send\b|\bsend_(?:mail|draft|message)\b|mail_send_draft|--real\b")
INTERPRETER = re.compile(r"^(?:python[\d.]*|node|deno|bun|ruby|perl|php|osascript)$")
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
FETCH = {"curl", "wget", "http", "https", "httpie", "xh", "nc", "openssl"}
PREFIX = {"nice", "nohup", "time", "env", "command", "exec", "caffeinate", "then", "do", "else", "if", "while", "until", "!", "{", "builtin",
          "taskpolicy", "arch", "sudo", "stdbuf"}
# The service's own code and the tests name these routes as text; both are reviewed before they run anywhere.
OWN = re.compile(r"/tenthlegion-workspace/(?:\.claude/worktrees/[^/]+/)?(?:tenthlegion|tests|dev)/")
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_]\w*)\2")
MAX_DEPTH, MAX_STEPS, MAX_FILE = 4, 400, 1 << 20


class Unreadable(ValueError):
    """The command cannot be read as shell."""


def _heredocs(cmd):
    """(CMD with each heredoc's body taken out, the bodies in order)."""
    out, bodies, lines, i = [], [], cmd.split("\n"), 0
    while i < len(lines):
        line, i = lines[i], i + 1
        ends = [(m.group(3), bool(m.group(1))) for m in HEREDOC.finditer(line)]
        n = iter(range(len(bodies), len(bodies) + len(ends)))
        out.append(HEREDOC.sub(lambda m: f" <<HERE{next(n)} ", line))
        for word, tabs in ends:
            body = []
            while i < len(lines) and (lines[i].lstrip("\t") if tabs else lines[i]) != word:
                body.append(lines[i])
                i += 1
            i += 1
            bodies.append("\n".join(body))
    return "\n".join(out), bodies


def _closing(s, i, opening, close):
    """Index just past the CLOSE that ends the OPENING before I, quotes skipped."""
    depth = 1
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 1
        elif c == "'":
            i = s.find("'", i + 1)
            if i < 0:
                break
        elif c == opening:
            depth += 1
        elif c == close:
            depth -= 1
            if not depth:
                return i + 1
        i += 1
    raise Unreadable("unbalanced " + close)


def _words(s, inner):
    """S as [word | separator tuple]; commands inside $(...) and backticks go to INNER, their values unknown (GAP)."""
    out, cur, i, n = [], None, 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            if s[i + 1:i + 2] != "\n":
                cur = (cur or "") + s[i + 1:i + 2].replace("$", LIT)
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise Unreadable("unbalanced quote")
            cur, i = (cur or "") + s[i + 1:j].replace("$", LIT), j + 1
        elif c == '"':
            cur, i = cur or "", i + 1
            while i < n and s[i] != '"':
                if s[i] == "\\" and s[i + 1:i + 2] in ('"', "\\", "$", "`", "\n"):
                    cur += s[i + 1].replace("$", LIT).replace("\n", "")
                    i += 2
                elif s.startswith("$(", i) or s[i] == "`":
                    i, val = _inner(s, i, inner)
                    cur += val
                else:
                    cur, i = cur + s[i], i + 1
            if i >= n:
                raise Unreadable("unbalanced quote")
            i += 1
        elif s.startswith("$(", i) or c == "`":
            i, val = _inner(s, i, inner)
            cur = (cur or "") + val
        elif s.startswith("${", i):
            j = _closing(s, i + 2, "{", "}")
            cur, i = (cur or "") + s[i:j], j
        elif c in " \t\r":
            if cur is not None:
                out.append(cur)
            cur, i = None, i + 1
        elif c == "#" and cur is None:
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c in ";|&()\n":
            if cur is not None and c == "&" and (cur.endswith(">") or s[i + 1:i + 2] == ">"):      # 2>&1, &>file
                cur, i = cur + c, i + 1
                continue
            if cur is not None:
                out.append(cur)
            j = i
            while j < n and s[j] == c and c in ";|&":
                j += 1
            j = max(j, i + 1)
            out.append((s[i:j],))
            cur, i = None, j
        else:
            cur, i = (cur or "") + c, i + 1
    if cur is not None:
        out.append(cur)
    return out


def _inner(s, i, inner):
    if s[i] == "`":
        j = s.find("`", i + 1)
        if j < 0:
            raise Unreadable("unbalanced backtick")
        inner.append(s[i + 1:j])
        return j + 1, GAP
    j = _closing(s, i + 2, "(", ")")
    if s.startswith("$((", i):
        return j, GAP
    inner.append(s[i + 2:j - 1])
    return j, GAP


def _fill(word, env):
    """WORD with its variables put in; what is not known becomes GAP."""
    def one(m):
        name = m.group(1) or m.group(2)
        return env.get(name, GAP) if name else GAP
    return re.sub(r"\$(?:([A-Za-z_]\w*|\d)|\{([A-Za-z_]\w*|\d)\}|\{[^}]*\}|[@*#?$!-])", one, word)


def _text(path, cwd):
    """A file's text; None when it is not there, too big or no text."""
    try:
        p = Path(os.path.expanduser(path))
        p = p if p.is_absolute() else Path(cwd or ".") / p
        if not p.is_file() or p.stat().st_size > MAX_FILE:
            return None
        return p.read_text(encoding="utf-8", errors="ignore")
    except (OSError, ValueError):
        return None


class _Reader:
    def __init__(self, cwd):
        self.mails, self.why, self.steps = [], "", 0
        self.cwd, self.files = cwd or os.getcwd(), {}

    def blind(self, why):
        self.why = self.why or why

    def run(self, command, env, depth=0):
        if depth > MAX_DEPTH:
            return self.blind("code") if ROUTE.search(command) and CALL.search(command) else None
        flat, bodies = _heredocs(command)
        inner = []
        words = _words(flat, inner)
        for sub in inner:
            self.run(sub, dict(env), depth + 1)
        self.block(words, bodies, env, depth, {})

    def block(self, words, bodies, env, depth, funcs):
        """The simple commands of WORDS in order, functions kept for their calls, a for loop run once per value."""
        i, seg, pipe = 0, [], ""
        words = [*words, (";",)]
        while i < len(words):
            w = words[i]
            if isinstance(w, str):
                if not seg and w == "for" and i + 2 < len(words) and words[i + 2] == "in":
                    i = self.loop(words, i, bodies, env, depth, funcs)
                    continue
                if not seg and w == "function" and isinstance(words[i + 1], str):
                    i += 1
                    if words[i + 1] == "{":
                        words[i + 1:i + 1] = [("(",), (")",)]
                    continue
                seg.append(w)
                i += 1
                continue
            if len(seg) == 1 and words[i:i + 2] == [("(",), (")",)]:
                j = next((k for k in range(i + 2, len(words)) if words[k] == "{"), None)
                if j is not None and all(words[k] == ("\n",) for k in range(i + 2, j)):
                    end = self.brace(words, j)
                    funcs[seg[0]], seg, i = words[j + 1:end], [], end + 1
                    continue
            if seg:
                pipe = self.simple(seg, bodies, env, depth, funcs, pipe) if w == ("|",) else self.simple(seg, bodies, env, depth, funcs, pipe) and ""
            elif w != ("\n",):
                pipe = ""
            seg, i = [], i + 1

    @staticmethod
    def brace(words, j):
        depth = 0
        for k in range(j, len(words)):
            depth += (words[k] == "{") - (words[k] == "}")
            if not depth:
                return k
        raise Unreadable("unbalanced }")

    def loop(self, words, i, bodies, env, depth, funcs):
        j = i + 3
        while isinstance(words[j], str):
            j += 1
        vals = [v for w in words[i + 3:j] for v in _fill(w, env).split()]
        depth_, k = 0, j
        while k < len(words):
            if words[k] in ("for", "while", "until", "select"):
                depth_ += 1
            elif words[k] == "done":
                if not depth_:
                    break
                depth_ -= 1
            k += 1
        body = [w for w in words[j:k]]
        while body and (isinstance(body[0], tuple) or body[0] == "do"):
            body.pop(0)
        for v in vals[:60] or [GAP]:
            env[words[i + 1]] = v
            self.block(list(body), bodies, env, depth, funcs)
        return k + 1

    def simple(self, seg, bodies, env, depth, funcs, pipe):
        """One simple command; returns the text it is seen to print (for the command after a pipe)."""
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Unreadable("too long")
        here = "\n".join(bodies[int(m)] for w in seg for m in re.findall(r"^<<HERE(\d+)$", w) if int(m) < len(bodies))
        words, fed, out = [], [here] if here else [], ""
        it = iter([_fill(w, env) for w in seg if not w.startswith("<<HERE")])
        for w in it:
            m = re.match(r"^(\d*|&)(>>?|<<<|<)(.*)$", w)
            if not m:
                words.append(w)
                continue
            target = m.group(3) or next(it, "")
            if m.group(2) == "<<<":
                fed.append(target)
            elif m.group(2) == "<":
                fed.append(self.read(target) if self.read(target) is not None else GAP)
            elif not m.group(1) and not target.startswith("&"):
                out = target
        while words and (words[0] in PREFIX or re.match(r"^[A-Za-z_]\w*\+?=", words[0]) or (words[0].startswith("-") and len(words) > 1)):
            if "=" in words[0] and not words[0].startswith("-"):
                name, _, val = words[0].partition("=")
                env[name] = val
            words.pop(0)
        if words and words[0] in ("export", "local", "declare", "typeset", "readonly"):
            for w in words[1:]:
                name, eq, val = w.partition("=")
                if eq:
                    env[name] = val
            return ""
        if not words:
            return ""
        name, args = os.path.basename(words[0]), words[1:]
        text = "\n".join([x for x in (pipe, *fed) if x])
        if name == "cd" and args:
            self.cwd = os.path.join(self.cwd, os.path.expanduser(args[-1])) if GAP not in args[-1] else self.cwd
        elif name in funcs and depth <= MAX_DEPTH:
            self.block(list(funcs[name]), bodies, {**env, **{str(n + 1): a for n, a in enumerate(args[:9])}}, depth + 1, funcs)
        elif name in ("cat", "echo", "printf", "tee"):
            said = " ".join(a for a in args if a != "-n") if name in ("echo", "printf") else \
                "\n".join([text, *((self.read(a) or GAP) for a in args if name == "cat" and not a.startswith("-"))])
            if out:
                self.files[self.key(out)] = said
            for a in args if name == "tee" else ():
                self.files[self.key(a)] = text
            return said
        else:
            self.execute(words, name, args, text, env, depth)
        if name in ("sed", "awk", "grep", "tr", "head", "tail", "envsubst", "base64", "jq"):
            return text or (GAP if args else "")
        return ""

    def key(self, path):
        return os.path.normpath(os.path.join(self.cwd, os.path.expanduser(path)))

    def read(self, path):
        """What PATH holds when the command gets there: written earlier in it, else as it is on disk."""
        return self.files.get(self.key(path), _text(path, self.cwd))

    def execute(self, words, name, args, text, env, depth):
        at = next((i for i, w in enumerate(words) if w.endswith(SCRIPT)), None)
        runs = at == 0 or bool(INTERPRETER.match(name)) or name in ("uv", "poetry", "conda", "xargs", "timeout", "gtimeout", "watch", "parallel", "perl")
        if at is not None and runs and not (name == "perl" and "-e" in args[:1] and "exec" not in args[1]):
            return self.script(words[at + 1:])
        if "--real" in words and any(w == "--to" or w.startswith("--to=") for w in words) and name not in ("echo", "git", "grep", "rg"):
            return self.blind("script")
        if name in SHELLS or name in ("eval", "source", "."):
            code = args[args.index("-c") + 1] if "-c" in args[:-1] else " ".join(args) if name == "eval" else None
            plain = [a for a in args if not a.startswith("-")]
            if code is None and plain:
                code = self.read(plain[0])
                if code is not None and OWN.search(self.key(plain[0])):
                    return None
                env = {**env, **{str(n + 1): a for n, a in enumerate(plain[1:10])}}
            code = text if code is None and not plain else code
            if code and GAP in code and ROUTE.search(code) and (CALL.search(code) or SCRIPT in code):
                return self.blind("code")
            return self.nested(code, env, depth) if code else None
        if name in FETCH:
            whole = " ".join(words) + "\n" + text
            return self.blind("code") if re.search(r"graph\.microsoft\.com", whole) and re.search(r"sendMail\b|/send\b", whole) else None
        if INTERPRETER.match(name) or words[0].startswith(("./", "/", "~")) or name in ("uv", "poetry", "conda"):
            self.code(words, name, args, text)
        return None

    def nested(self, code, env, depth):
        try:
            self.run(code.replace(LIT, "$"), dict(env), depth + 1)
        except Unreadable:
            if ROUTE.search(code) and CALL.search(code):
                self.blind("code")

    def code(self, words, name, args, text):
        """Rule 3: what an interpreter is handed on this line."""
        inline = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-c", "-e", "--eval", "-p") and not (name == "perl" and a == "-p")]
        files = [a for a in ([words[0]] if not INTERPRETER.match(name) else []) + args if re.search(r"\.(py|js|mjs|cjs|ts|rb|pl|sh|php)$", a)][:1]
        for a in files:
            if re.search(r"travel_reply_line\.py$", a):
                if "round" in args and not {"--dry", "--no-model"} & set(args):
                    self.blind("child")
                return
            if re.search(r"mail[-_]mcp/(?:\S*/)?server\.py$", self.key(a)) and (GAP in text or "mail_send_draft" in text):
                return self.blind("code")
            body = self.read(a)
            if body is None and GAP in a and ROUTE.search(" ".join(words)):
                return self.blind("script")
            if body and not OWN.search(self.key(a)):
                inline.append(body)
        if not inline or "-" in args:
            inline.append(text)
        for body in inline:
            if ROUTE.search(body) and CALL.search(body):
                return self.blind("code")

    def script(self, args):
        """Rule 2: one send_email.py call as a mail."""
        opt = {"--to": [], "--cc": [], "--attach": [], "--subject": [], "--html-file": []}
        flags, i = set(), 0
        while i < len(args):
            key, _, val = args[i].partition("=")
            if key in opt:
                if not val and i + 1 < len(args):
                    i, val = i + 1, args[i + 1]
                opt[key].append(val.replace(LIT, "$"))
            elif args[i].startswith("--"):
                flags.add(args[i])
            i += 1
        if "--real" not in flags:
            return self.blind("args") if any(GAP in a and not a.startswith("-") and a.strip(GAP) == "" for a in args) and opt["--to"] else None
        if "--check-sent" in flags:
            return None
        if not opt["--to"] or any(GAP in x or "@" not in x for x in opt["--to"] + opt["--cc"]) or GAP in "".join(opt["--subject"]):
            return self.blind("args")
        html = self.read(opt["--html-file"][0]) if opt["--html-file"] and GAP not in opt["--html-file"][0] else None
        self.mails.append({"to": [a.strip() for x in opt["--to"] for a in x.split(",") if a.strip()], "cc": opt["--cc"],
                           "subject": " ".join(opt["--subject"]), "html_file": opt["--html-file"], "attach": opt["--attach"],
                           "body_html": None if html is None or GAP in html else html, "cwd": self.cwd})
        return None


def scan(command, cwd=None):
    """(mails, why): the mails COMMAND sends, and "" or how it sends mail unread: split (no valid shell), args (recipient
 or subject not spelled out), code (a sending interface called in code), child (a subprocess sends), script (unknown)."""
    command = str(command or "")
    r = _Reader(cwd)
    env = {k: os.environ[k] for k in ("HOME", "USER", "PWD", "PATH") if k in os.environ}
    try:
        r.run(command, env)
    except (Unreadable, IndexError, RecursionError):
        if SCRIPT in command or (ROUTE.search(command) and CALL.search(command)):
            r.blind("split")
    return r.mails, r.why
