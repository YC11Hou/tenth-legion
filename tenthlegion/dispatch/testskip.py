#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Skipping tests: only on the user's own words, only for the matter he said it about.

This module is the one place that defines the rule: tests are skipped only when skipping is explicitly authorized, and otherwise the default behavior applies:
every dispatched job's system prompt carries RULE and one line saying whether THIS job may skip (system_note), and the
supervisor judges by the same line. Docs only point here.

1. says(text): the clauses of his words that give it: the phrase itself, not negated, conditional, quoted or asked.
2. The register, state/test_skips.json: one row per authorization {id, what, words, msg, at, matter, jobs}. register
 takes a row only for words that stand in his own messages in the chat log, and one message gives it to one matter.
3. A job has it when its own or an earlier job of its chain is in the row, when its prompt / follow-ups carry the line
 handed wrote, or when it is an overseer step of the row's matter. Everything else is tested as usual.
4. `dispatch.py run / follow --skip-tests "<his words>"` registers and hands it on; --said words that give it without
 a choice are refused until Tenth Legion says which matter they are about (--skip-tests or --tests-as-usual).

 testskip.py list | show JOB | add --words W --what T [--matter M0007] [--job J]... | drop ID
Python 3.9 compatible (imported by dispatch.py).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home, i18n  # noqa: E402 the data root; interface language

_p = lambda name: i18n.pattern("patterns.testskip." + name)     # noqa: E731
RULE = i18n.t("prompts.testskip.rule")
TERM = re.compile(_p("term"), re.I)
NOT_BEFORE = re.compile(_p("not_before"), re.I)
NOT_AFTER = re.compile(_p("not_after"), re.I)
ASKED = re.compile(_p("asked"), re.I)
MATTER = re.compile(_p("matter"), re.I)
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|\"[^\"\n]*\"")
CLAUSE = re.compile(r"[^\uff0c,\u3002\uff01!\uff1f?\uff1b;\n]+[\uff1f?]?")
LEAD = 400          # the overseer names its matter in a prompt's first lines; a later mention is only about another one


class Refused(ValueError):
    """Words that authorize nothing; the text tells Tenth Legion why."""


def state_dir() -> Path:
    return home.state()


def store() -> Path:
    return Path(os.environ.get("TENTHLEGION_TEST_SKIPS") or state_dir() / "test_skips.json")


def says(text) -> list:
    """Rule 1: the clauses of his words TEXT that authorize skipping tests."""
    out = []
    for c in CLAUSE.findall(QUOTED.sub("", str(text or ""))):
        m = TERM.search(c)
        if m and not (ASKED.search(c) or NOT_BEFORE.search(c[:m.start()]) or NOT_AFTER.match(c[m.end():])):
            out.append(c.strip())
    return out


def _norm(text) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def heard(words):
    """His newest own message that holds WORDS, from the conversation logs; None when he never wrote them."""
    want, best = _norm(words), None
    web = state_dir() / "web"
    for f in [web / "chat.jsonl"] + sorted((web / "conv").glob("*.jsonl")):
        with contextlib.suppress(OSError):
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"user"' not in line:
                        continue
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(m, dict) and m.get("role") == "user" and want in _norm(m.get("text")) \
                            and (best is None or str(m.get("ts")) > best["at"]):
                        best = {"msg": str(m.get("id") or ""), "at": str(m.get("ts") or "")}
    return best


def rows() -> list:
    try:
        return json.loads(store().read_text(encoding="utf-8"))["rows"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


@contextlib.contextmanager
def _edit():
    """The rows under a lock, written back atomically. A register that cannot be read is an error, never emptied."""
    p = store()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        got = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"rows": [], "last": 0}
        yield got
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, p)


def register(words, what, matter="", jobs=(), src=None) -> dict:
    """Rule 2: the row for his WORDS about WHAT. SRC ({msg, at}) is the message itself when the caller holds it."""
    words, what = " ".join(str(words or "").split()), " ".join(str(what or "").split())[:120]
    if not says(words):
        raise Refused(i18n.t("prompts.testskip.refuse_words", words=words[:120]))
    src = src or heard(words)
    if not src:
        raise Refused(i18n.t("prompts.testskip.refuse_unheard", words=words[:120]))
    with _edit() as got:
        for r in got["rows"]:
            if not r["msg"] or r["msg"] != src["msg"]:
                continue
            same = set(jobs) & set(r["jobs"]) or (matter and matter == r["matter"]) or _norm(what) == _norm(r["what"])
            if not same and (r["jobs"] or r["matter"]):
                raise Refused(i18n.t("prompts.testskip.refuse_used", id=r["id"], what=r["what"]))
            r.update(what=r["what"] if same else what, matter=r["matter"] or matter,
                     jobs=list(dict.fromkeys([*r["jobs"], *jobs])))
            return dict(r)
        got["last"] += 1
        row = {"id": f"W{got['last']}", "what": what, "words": words, "msg": src["msg"], "at": src["at"],
               "matter": matter, "jobs": list(jobs)}
        got["rows"].append(row)
        return dict(row)


def link(text, job_id):
    """Put JOB_ID on the row whose line TEXT (its prompt) carries: from then on the words are used."""
    ids = {r["id"] for r in rows() if line(r) in (text or "")}
    if ids:
        with _edit() as got:
            for r in got["rows"]:
                if r["id"] in ids and job_id not in r["jobs"]:
                    r["jobs"].append(job_id)


def line(row) -> str:
    """What the agent reads when it may skip: which words, when, and what they cover."""
    return i18n.t("prompts.testskip.granted", id=row["id"], at=row["at"][5:16].replace("T", " "), words=row["words"],
                  what=row["what"], matter=f" ({row['matter']})" if row["matter"] else "")


def handed(task, said="", skip="", as_usual=False, jobs=()) -> list:
    """Rule 4: the prompt lines of a `run` / `follow`; Refused when the words give nothing or nobody chose."""
    if skip and as_usual:
        raise Refused(i18n.t("prompts.testskip.refuse_both"))
    if skip:
        return [line(register(skip, str(task).strip().split("\n")[0], jobs=jobs))]
    if says(said) and not as_usual:
        raise Refused(i18n.t("prompts.testskip.refuse_choose", words=says(said)[0][:120]))
    return []


def routed(task, whole, msg, split) -> list:
    """The same for the router, which holds his message WHOLE itself. SPLIT over several matters, only the part whose
 own text carries the words has them."""
    if not says(whole) or (split and not says(task)):
        return []
    src = {"msg": str(msg.get("message_id") or ""), "at": _stamp(msg.get("date"))}
    try:
        return [line(register(says(whole)[0] if split else whole, str(task).strip().split("\n")[0], src=src))]
    except (Refused, OSError, ValueError):
        return []


def _stamp(ts) -> str:
    from core import localtz
    from datetime import datetime
    return datetime.fromtimestamp(ts or datetime.now().timestamp(), localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


def _texts(job) -> list:
    return [str(job.get("prompt") or "")] + [str(f.get("text") or "") for f in job.get("followups") or []]


def _line_of_jobs(job) -> list:
    """JOB and the earlier jobs it continues, newest first."""
    folder = Path(os.environ.get("DISPATCH_STATE") or state_dir() / "dispatch")
    out, seen, cur = [], set(), job
    while cur and cur.get("id") not in seen and len(out) < 40:
        out.append(cur)
        seen.add(cur.get("id"))
        d = cur.get("decision") or {}
        try:
            cur = json.loads((folder / f"{d['of']}.json").read_text(encoding="utf-8")) if d.get("kind") == "follow" else None
        except (OSError, ValueError, KeyError):
            cur = None
    return out


def granted(job) -> list:
    """Rule 3: the rows that cover JOB."""
    have = rows()
    if not have:
        return []
    line_ = _line_of_jobs(job)
    ids = {j.get("id") for j in line_}
    said = "\n".join(t for j in line_ for t in _texts(j))
    matters = {m.group(1) for j in line_ for m in [MATTER.search(_texts(j)[0][:LEAD])] if m}
    return [r for r in have if line(r) in said or ids & set(r["jobs"]) or r["matter"] in matters]


def verdict(job) -> str:
    """The line about this job, for its agent and its supervisor. An unreadable register means tests as usual."""
    try:
        got = granted(job)
    except Exception:                           # noqa: BLE001 (never a reason to skip, nor to stop a dispatch)
        got = []
    return "\n".join(map(line, got)) or i18n.t("prompts.testskip.usual")


def system_note(job) -> str:
    return RULE + "\n" + verdict(job)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The register of his skip-tests authorizations.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("show").add_argument("job")
    q = sub.add_parser("add")
    q.add_argument("--words", required=True)
    q.add_argument("--what", required=True)
    q.add_argument("--matter", default="")
    q.add_argument("--job", action="append", default=[])
    sub.add_parser("drop").add_argument("id")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        print("\n".join(json.dumps(r, ensure_ascii=False) for r in rows()) or "no authorization")
    elif a.cmd == "show":
        folder = Path(os.environ.get("DISPATCH_STATE") or state_dir() / "dispatch")
        print(verdict(json.loads((folder / f"{a.job}.json").read_text(encoding="utf-8"))))
    elif a.cmd == "add":
        try:
            print(json.dumps(register(a.words, a.what, a.matter, a.job), ensure_ascii=False))
        except Refused as e:
            print(e, file=sys.stderr)
            return 1
    else:
        with _edit() as got:
            got["rows"] = [r for r in got["rows"] if r["id"] != a.id]
    return 0


if __name__ == "__main__":
    sys.exit(main())
