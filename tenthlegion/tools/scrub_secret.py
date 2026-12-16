#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Wipe one leaked secret from Tenth Legion's own records, touching only the lines that hold it.

 python3 tenthlegion/tools/scrub_secret.py --service <keychain service> [--dry] [--skip-before REGEX] FILE...
 vault get <site> --purpose "..." --exec-env SECRET -- python3 tenthlegion/tools/scrub_secret.py --env SECRET FILE...

The secret is read from the keychain or from an environment variable that password-vault's --exec-env set (never
from argv, never printed). Only standalone occurrences are replaced with
[the vault placeholder] (not glued to other letters / digits, so an ID number or uuid that merely contains the same digits stays);
--skip-before leaves an occurrence alone when the text just before it matches (e.g. 'DOB ' for a birth date). Each
file is checked before it is written: every changed line differs from the old one only by that replacement, a JSON
line that parsed before still parses, and the file is rewritten in place (same inode, so open log handles and
appenders keep working) only if it did not grow meanwhile. No copy of the old content is kept anywhere.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import i18n  # noqa: E402

MASK = i18n.t("server.scrub_secret.mask")


def secret(service):
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        sys.exit(f"no keychain item {service}")
    return r.stdout.rstrip("\n")


def pattern(s):
    return re.compile(r"(?:(?<![0-9A-Za-z])|(?<=\\[nt]))" + re.escape(s) + r"(?![0-9A-Za-z])")


def scrub_line(line, rx, skip):
    def sub(m):
        if skip and skip.search(line[max(0, m.start() - 12):m.start()]):
            return m.group(0)
        return MASK
    return rx.sub(sub, line)


def parses(text):
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


def scrub_file(path, s, rx, skip, dry):
    for _ in range(3):
        st = os.stat(path)
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", "surrogateescape")
        old_lines = text.splitlines(keepends=True)
        new_lines = [scrub_line(l, rx, skip) for l in old_lines]
        changed = [(o, n) for o, n in zip(old_lines, new_lines) if o != n]
        for o, n in changed:
            assert n == scrub_line(o, rx, skip) and o.replace(s, "") != o, path
            if parses(o) and not parses(n):
                raise SystemExit(f"{path}: a JSON line would stop parsing; nothing written")
        if path.endswith(".json") and parses(text) and not parses("".join(new_lines)):
            raise SystemExit(f"{path}: the JSON file would stop parsing; nothing written")
        replaced = sum(o.count(s) - n.count(s) for o, n in changed)
        if dry or not changed:
            return len(changed), replaced
        data = "".join(new_lines).encode("utf-8", "surrogateescape")
        if os.stat(path).st_size != st.st_size:
            continue                     # an appender wrote meanwhile: read again
        with open(path, "r+b") as f:
            f.write(data)
            f.truncate()
        return len(changed), replaced
    raise SystemExit(f"{path}: kept growing while being scrubbed; try again")


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--service")
    src.add_argument("--env")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--skip-before")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    s = secret(a.service) if a.service else os.environ.get(a.env, "")
    if not s:
        sys.exit("empty secret")
    rx, skip = pattern(s), re.compile(a.skip_before) if a.skip_before else None
    tl = tr = 0
    for p in a.files:
        lines, n = scrub_file(p, s, rx, skip, a.dry)
        body = open(p, "rb").read().decode("utf-8", "surrogateescape")
        left = sum(1 for m in rx.finditer(body) if not (skip and skip.search(body[max(0, m.start() - 12):m.start()])))
        print(f"{lines:4d} lines {n:4d} replaced  standalone left {left}  embedded/skipped {body.count(s) - left}  {p}")
        tl, tr = tl + lines, tr + n
    print(f"total: {tl} lines, {tr} occurrences {'would be ' if a.dry else ''}replaced in {len(a.files)} files")


if __name__ == "__main__":
    main()
