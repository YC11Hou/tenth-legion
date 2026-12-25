#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""No agent logs in to, switches to or wakes another macOS user's session while he is at the Mac.

A queued job that starts by itself may log another user in through a loopback screen-sharing session, and his screen moves
under his hands, in an interview too. The front gate knew no such action, and it lets urgent jobs through.

1. what(command): the part of a Bash command that does it, typed or inside the scripts it runs (shell, Python, Swift,
 AppleScript, a compiled helper; the scripts those start, DEPTH deep): `launchctl asuser` / gui, user and login domains
 of another uid, the screen-sharing service, a VNC client, CGSession, the login framework's switch calls, a login shell
 of another person's account. Reading or searching such a script, or naming it in a message, is none.
2. In a test or an interview (examtime.silence) it is denied at the moment of the call, for every agent and chat lane, no
 exemption, urgent or not (procguard.py; frontgate.py for a call that was waiting when it began).
3. Otherwise a dispatched agent's call waits like any other that takes the front (frontgate.py) until he is not at the
 Mac: busy. `front open` and `front allow JOB` are his words and let it through.
The hooks are read from disk on every call, so a job started before this module, or before the interview, has them too.
Files of the AI Legion repo itself (tenthlegion/, tests/) are not read: they only name these commands. Errors allow the call.

 sessionguard.py check '<command>'
"""
from __future__ import annotations

import os
import pwd
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent):
    if str(p) not in sys.path:
        sys.path.append(str(p))
DEPTH, MAX_FILES, MAX_BYTES = 3, 40, 2_000_000
RUNNERS = {"bash", "sh", "zsh", "dash", "source", ".", "eval", "swift", "osascript", "ruby", "perl", "node"}
# only read, name or copy a file: nothing in it runs
TALK = {"git", "gh", "grep", "egrep", "rg", "sed", "awk", "ls", "cat", "head", "tail", "mdfind", "find", "echo", "printf", "diff", "wc",
        "file", "stat", "chmod", "cp", "mv", "rm", "ln", "trash", "less", "nl", "man", "which", "shellcheck", "swiftc", "ssh", "scp", "touch"}
SCRIPT = re.compile(r"[\w.~/-]*[\w-]\.(?:sh|bash|zsh|command|py|swift|scpt|applescript|rb|js)\b")
IMPORT = re.compile(r"^\s*(?:from|import)\s+([\w, ]+)", re.M)
HEREDOC = re.compile(r"HEREDOC(\d+)")
SWITCH = (r"SACSwitchTo|SACLockScreen|\bCGSession\b|\bsacswitch\b|-switchToUserID|RFB 003\.|\bvnc://|com\.apple\.screensharing\b"
          r"|ARDAgent\.app|Screen Sharing\.app")
MINE = re.compile(r"\"?\$\(id -u\)\"?|`id -u`|\$UID\b|\$\{UID\}|\{os\.getuid\(\)\}")
ASSIGN = re.compile(r"(?:^|[;&|(\s])(\w+)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|()]+)")


def _code(me) -> re.Pattern:
    """In the text of a script that runs, or code given to an interpreter (after plain)."""
    return re.compile(rf"{SWITCH}|launchctl[\"',\s]+asuser[\"',\s]+(?!{me}\b)\S"
                      r"|launchctl[\"',\s]+(?:bootstrap|bootout|kickstart|enable|attach|kill|reboot)\b[^\n;|&]*?"
                      rf"\b(?:gui|user|login)/(?!{me}\b)\d"
                      r"|tell\s+app(?:lication)?\s+\\?[\"']loginwindow", re.I)


def plain(text) -> str:
    """TEXT with this user's own id and its simple shell variables filled in: S=/x/open.sh; bash "$S"."""
    text = MINE.sub(str(os.getuid()), text)
    for m in ASSIGN.finditer(text):
        value = m.group(2).strip("\"'")
        if value and "$" not in value and f"${m.group(1)}" in text or "${" + m.group(1) + "}" in text and "$" not in value:
            text = re.sub(rf"\$(?:{m.group(1)}\b|\{{{m.group(1)}\}})", lambda _: value, text)     # noqa: B023
    return text


def person(name) -> bool:
    """NAME is the account of someone else (not root, not a system account, not this user)."""
    try:
        uid = pwd.getpwnam(name).pw_uid
    except (KeyError, TypeError, ValueError):
        return False
    return uid >= 500 and uid != os.getuid()


class Look:
    """One command: its simple commands, the files they run and what is in those."""

    def __init__(self, cwd=None):
        self.cwd, self.seen, self.code = Path(cwd or os.getcwd()), set(), _code(os.getuid())
        self.written, self.bodies = {}, []

    def path(self, word, base=None):
        p = Path(os.path.expandvars(os.path.expanduser(word)))
        return p if p.is_absolute() else (base or self.cwd) / p

    def file(self, path, depth) -> str:
        """What the file at PATH, or a script it names beside itself, does."""
        try:
            path = Path(os.path.realpath(path))
            if path in self.seen or len(self.seen) >= MAX_FILES or depth > DEPTH or own_code(path):
                return ""
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                return self.text(self.written.get(path.name, ""), path.parent, depth, path.name)
            self.seen.add(path)
            data = path.read_bytes()
        except OSError:
            return ""
        if b"\0" in data[:4096]:                     # a compiled helper: its strings tell
            return path.name if re.search(rb"SACSwitchTo|SACLockScreen|RFB 003\.", data) else ""
        return self.text(self.written.get(path.name) or data.decode("utf-8", "replace"), path.parent, depth, path.name)

    def text(self, text, base, depth, name) -> str:
        """NAME when the running code TEXT does it, else the script it starts that does."""
        text = plain(re.sub(r"^\s*(?:#|//).*$", "", text, flags=re.M))
        if not text.strip():
            return ""
        if self.code.search(text):
            return name
        beside = [m.group(0) for m in SCRIPT.finditer(text)]
        beside += [f"{w.strip()}.py" for m in IMPORT.finditer(text) for w in m.group(1).split(",") if w.strip()]
        for word in dict.fromkeys(beside):
            for p in (self.path(word, base), base / os.path.basename(word)):
                hit = self.file(p, depth + 1) if p.is_file() else ""
                if hit:
                    return hit
        return ""

    def words(self, words, depth) -> str:
        """One simple command."""
        while words and re.fullmatch(r"\w+=.*", words[0], re.S):
            words = words[1:]
        while words and words[0] in ("do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"):
            words = words[1:]
        if not words:
            return ""
        first = os.path.basename(words[0])
        given = [self.bodies[int(m.group(1))] for w in words for m in [HEREDOC.fullmatch(w)] if m]
        if first == "cd" and len(words) > 1:
            self.cwd = self.path(words[1])
            return ""
        if first in TALK:
            return ""
        if first == "open":
            return "open" if any(re.match(r"vnc://|Screen Sharing|com\.apple\.ScreenSharing", w, re.I) for w in words[1:]) else ""
        for i, w in enumerate(words):
            name, rest = os.path.basename(w), words[i + 1:]
            if name == "launchctl" and self.code.search("launchctl " + " ".join(rest)):
                return f"launchctl {rest[0]}"
            if name in ("CGSession", "sacswitch", "vncviewer") or name == "kickstart" and "ARDAgent" in w:
                return name
            if name in ("killall", "pkill") and "loginwindow" in rest:
                return f"{name} loginwindow"
            if name in ("su", "login") and any(person(x) for x in rest):
                return name
            if name == "sudo" and {"-i", "--login"} & set(rest) and any(person(x) for x in rest):
                return "sudo -i"
            if name in RUNNERS or name.startswith("python"):
                hit = self.run(name, rest, given, depth)
                if hit:
                    return hit
        return self.file(self.path(words[0]), depth) if "/" in words[0] else ""

    def run(self, name, args, given, depth) -> str:
        """An interpreter with ARGS: inline code, a heredoc, or a script file."""
        shell = name in ("bash", "sh", "zsh", "dash", "eval")
        if name == "eval":
            return self.command(" ".join(args), depth + 1)
        if shell and "-n" in args[:1]:               # a syntax check runs nothing
            return ""
        script, i = "", 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] in ("-c", "-lc", "-ic", "-e") and i + 1 < len(args):
                code = args[i + 1]
                hit = self.command(code, depth + 1) if shell else self.text(code, self.cwd, depth, name)
                if hit or args[i] != "-e":
                    return hit
                i += 1
            elif args[i] == "-m":
                return ""
            i += 1
        if i < len(args) and not HEREDOC.fullmatch(args[i]):
            script = args[i]
        for body in given:
            hit = self.command(body, depth + 1) if shell else self.text(body, self.cwd, depth, name)
            if hit:
                return hit
        return self.file(self.path(script), depth) if script else ""

    def command(self, cmd, depth=0) -> str:
        """What the shell text CMD does."""
        if depth > DEPTH:
            return ""
        import frontgate
        flat, bodies = frontgate._heredocs(cmd.replace("\\\n", " "))
        flat = re.sub(r"\bHEREDOC(\d+)\b", lambda m: f"HEREDOC{int(m.group(1)) + len(self.bodies)}", flat)
        self.bodies += bodies
        flat = plain(flat)
        lex = shlex.shlex(flat, posix=True, punctuation_chars=";|&()<>\n")
        lex.whitespace, lex.whitespace_split = " \t\r", True
        try:
            tokens = list(lex)
        except ValueError:                           # not plain shell: judged as a text that runs
            return self.text(flat, self.cwd, depth, "the command") if first_runs(flat) else ""
        parts, cur, skip = [], [], False
        for t in tokens:
            if re.fullmatch(r"[;|&()<>\n]+", t):
                if "<" in t or ">" in t:
                    skip = t                         # the next word is a file it reads or writes
                else:
                    parts, cur = parts + [cur] * bool(cur), []
                continue
            if skip:
                body = next((self.bodies[int(m.group(1))] for w in cur for m in [HEREDOC.fullmatch(w)] if m), None)
                if ">" in skip and body is not None:
                    self.written[os.path.basename(t)] = body
                elif ">" in skip:
                    cur.append(">" + os.path.basename(t))
                skip = False
                continue
            cur.append(t)
        parts += [cur] * bool(cur)
        for words in parts:                          # cat > x.sh <<E... E; bash x.sh
            to = next((w[1:] for w in words if w[:1] == ">" and len(w) > 1), None)
            body = next((self.bodies[int(m.group(1))] for w in words for m in [HEREDOC.fullmatch(w)] if m), None)
            if to and body is not None:
                self.written[to] = body
        for words in parts:
            words = [w for w in words if not (w[:1] == ">" and len(w) > 1)]
            hit = self.words(words, depth)
            for w in words if not hit else ():
                for inner in re.findall(r"\$\(([^()]+)\)|`([^`]+)`", w):
                    hit = hit or self.command(inner[0] or inner[1], depth + 1)
            if hit:
                return hit
        return ""


def first_runs(text) -> bool:
    return os.path.basename((text.split() or [""])[0]) not in TALK


def own_code(path) -> bool:
    """A file of the AI Legion repo or one of its worktrees that went through its merge queue (its state folder did not)."""
    main = Path(str(HERE.parents[1]).split("/.claude/worktrees/")[0])
    try:
        parts = path.relative_to(main).parts
    except ValueError:
        return False
    parts = parts[3:] if parts[:2] == (".claude", "worktrees") else parts
    return parts[:1] in (("tenthlegion",), ("tests",)) and parts[1:2] not in (("state",), ("private",))


def what(command, cwd=None) -> str:
    """The part of COMMAND that logs in to, switches to or wakes another user's session, "" when there is none."""
    try:
        return Look(cwd).command(str(command or ""))
    except Exception as e:                           # noqa: BLE001 (never wedge an agent)
        print(f"tenthlegion sessionguard error (allowing): {e!r}", file=sys.stderr)
        return ""


def verdict(command, cwd=None):
    """None, or why COMMAND is denied now: he is in a test or an interview (2.)."""
    from core import examtime
    exam = examtime.silence()
    hit = exam and what(command, cwd)
    return denial(hit, exam) if hit else None


def denial(hit, exam) -> str:
    return (f"Blocked by AI Legion sessionguard: `{hit}` logs in to, switches to or wakes another macOS user's session, and he is in a test "
            f"or an interview right now ({exam.get('why') or 'exam time'}). Nothing may touch his screen until it is over; no job is exempt, "
            f"urgent ones included. Do not try another way to do the same. Go on with the parts that need no other session; if only "
            f"this is left, end your turn and name the step: it is done after the interview.")


def busy() -> str:
    """Why another user's session has to wait outside of tests and interviews ("" = he is not at the Mac)."""
    import frontgate
    from core import batchguard, i18n
    st = frontgate.status()
    if st["source"] == "open":                       # he freed the front himself
        return ""
    if st["closed"]:
        return st["why"]
    try:
        return "" if batchguard.away() else i18n.t("server.frontgate.at_mac")
    except Exception:                                # noqa: BLE001 (the screen cannot be read: as if he were there)
        return i18n.t("server.frontgate.at_mac")


if __name__ == "__main__":
    if sys.argv[1:2] == ["check"] and len(sys.argv) > 2:
        print(what(sys.argv[2]) or "none")
    else:
        sys.exit("usage: sessionguard.py check '<command>'")
