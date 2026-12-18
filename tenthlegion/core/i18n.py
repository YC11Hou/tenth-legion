#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Interface language: one setting (`language` in config.local.json) for every form and every user-visible string.

Resources live once, in tenthlegion/web/static/i18n/<lang>/<namespace>.json, and are shared by the four forms (web page,
iPhone app, Mac app, backend): `ui` (page), `native` (Swift shells), `server` (chat notices, pushes, CLI),
`onboard` (first-run setup), `prompts` (model prompts), `patterns` (regex fragments that recognize words typed
or spoken in that language, pattern). Keys are globally unique and start with their namespace ("server.net.back").
A key missing in the chosen language falls back to English, then to the key itself; `{name}` placeholders are
filled from keyword arguments; <NAME> is the owner's name (owner.py), <NAME_RX> its regex in `patterns`. The config is re-read when it changes, so a switch in settings applies at once; a table made at import uses Words, and what else was made at import follows
by a restart of the service once it is idle (core/ops.py stale_language).

 i18n.py show # language in use and the languages available
 i18n.py check # every language has the same keys as English
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

try:
    from . import owner
except ImportError:         # run as a script
    import owner

ROOT = Path(__file__).resolve().parents[1]
try:
    from . import home as jvhome
except ImportError:          # loaded as a top-level module
    sys.path.append(str(ROOT))
    from core import home as jvhome
CONFIG = jvhome.config()
RES = ROOT / "web" / "static" / "i18n"
DEFAULT = "en"
LANGS = {"en": "English", "zh-CN": "简体中文"}
NAMES = {"en": "English", "zh-CN": "Simplified Chinese"}     # how a prompt names the language to the model
_cfg = {"mtime": None, "lang": DEFAULT}
_res: dict = {}
_seen: dict = {}            # code -> monotonic time its files were last stat'ed
RECHECK_S = 1.0             # re-stat a pack at most this often: importing dispatch asks ~440 times (0.1 s CPU)


def lang() -> str:
    """The configured interface language ("en" when unset or unknown)."""
    try:
        mtime = CONFIG.stat().st_mtime
    except OSError:
        return DEFAULT
    if _cfg["mtime"] != mtime:
        try:
            value = str(json.loads(CONFIG.read_text(encoding="utf-8")).get("language") or DEFAULT)
        except (OSError, ValueError):
            value = DEFAULT
        _cfg.update(mtime=mtime, lang=value if value in LANGS else DEFAULT)
    return _cfg["lang"]


def table(code: str) -> dict:
    """All keys of one language (merged namespaces), cached by the files' mtimes (checked at most every RECHECK_S)."""
    hit, now = _res.get(code), time.monotonic()
    if hit and now - _seen.get(code, -RECHECK_S) < RECHECK_S:
        return hit[1]
    _seen[code] = now
    d = RES / code
    files = sorted(d.glob("*.json")) if d.is_dir() else []
    stamp = (owner.ref(), owner.name()) + tuple((f.name, f.stat().st_mtime) for f in files)
    hit = _res.get(code)
    if hit and hit[0] == stamp:
        return hit[1]
    merged = {}
    for f in files:
        try:
            merged.update(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    for k, v in merged.items():
        if isinstance(v, str) and "<NAME" in v:
            merged[k] = owner.fill(v, regex=k.startswith("patterns."))
    _res[code] = (stamp, merged)
    return merged


def t(key: str, code: str | None = None, **kw) -> str:
    """The text of KEY in the configured (or given) language, placeholders filled."""
    text = table(code or lang()).get(key)
    if text is None:
        text = table(DEFAULT).get(key, key)
    try:
        return text.format(**kw) if kw else text
    except (KeyError, IndexError, ValueError):
        return text


def pattern(key: str, code: str | None = None) -> str:
    """A recognizer's regex fragment (namespace `patterns`) in the configured language, English when that pack has
 none; recognizers behave exactly as their language pack says, so a language never changes another's matching."""
    frag = table(code or lang()).get(key)
    if frag is None:
        frag = table(DEFAULT).get(key)
    return frag or "(?!)"


def heard(key: str) -> str:
    """pattern for what the user or an agent wrote: an English install hears the other languages too, since the text
 need not be in the interface's language. The other packs carry the English they need themselves."""
    codes = list(LANGS) if lang() == DEFAULT else [lang()]
    return "|".join(f"(?:{pattern(key, c)})" for c in codes)


class Words(dict):
    """{name: resource key} kept at import, read as {name: text} in the language of the moment: a constant table that
 follows a switch in settings. A value that is no key (a product name) is shown as it is."""

    def __getitem__(self, k):
        return t(super().__getitem__(k))

    def get(self, k, default=None):
        return self[k] if k in self else default

    def values(self):
        return [self[k] for k in self]

    def items(self):
        return [(k, self[k]) for k in self]


def is_zh(code: str | None = None) -> bool:
    return (code or lang()).startswith("zh")


def reply_rule(code: str | None = None) -> str:
    """One prompt line telling a model which language every user-facing reply is written in."""
    return (f"Interface language: {NAMES.get(code or lang(), 'English')}. Write every reply, notice and report the "
            f"user will read in that language, unless the user writes to you in another language in this turn.")


def check() -> list[str]:
    """Problems: keys English has that another language lacks, or the reverse."""
    base = set(table(DEFAULT))
    out = []
    for code in LANGS:
        if code == DEFAULT:
            continue
        keys = set(table(code))
        out += [f"{code}: missing {k}" for k in sorted(base - keys)]
        out += [f"{code}: extra {k}" for k in sorted(keys - base)]
    return out


LOADED = lang()         # what every constant of this process was made in; another language since = core/ops.py restarts it


if __name__ == "__main__":
    cmd = sys.argv[1:2]
    if cmd == ["show"]:
        print(json.dumps({"language": lang(), "available": LANGS, "keys": len(table(DEFAULT))}, ensure_ascii=False))
    elif cmd == ["check"]:
        problems = check()
        print("\n".join(problems) or "OK")
        sys.exit(1 if problems else 0)
    else:
        print(__doc__)
