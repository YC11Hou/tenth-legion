#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Completion check: the one function that decides whether "it is done" is proven, used by every place
that can turn a claim into a closed record or a sentence to the user.

an agent read back an info-collection page, saw "info-collection task completed" on a page that had
not finished loading, saved that screenshot as proof, and the relay "all tasks done" was accepted by the supervisor,
closed the blocked record and was told to the user. The page really listed one open task, found only later
when an SMS asked for it by the weekend.

verify(text, about) is the shared gate. A text that claims completion passes only when
1. every screenshot it cites as a completion proof is read independently (on-device OCR, tools/ocr.swift) and shows a
 finished page: readable, not blank, not loading, no open to-do left on it, and not a near-empty page whose only
 words are a generic "task completed" naming no task (a shot with two lines on a 2498x1456 page);
2. a multi-item matter it names (matters.py: background check, onboarding papers, visa) has every item it claims, or
 all items for "all / everything done", verified with such a proof; items a page lists as still open join the matter;
3. an errand claim (a matter, or a request that is an errand) rests on at least one passing proof, not a sentence.
Callers: supervise.self_done (acceptance), blocked.settle_with (closing a record), pending.settle / apply_verdicts
(closing a held step), core/chat.check_done (Tenth Legion's reply). A failure sends the job back / keeps the record open /
holds the reply.
CLI: donecheck.py shot IMG [IMG2] judge one screenshot (two reads >=3 s apart: also whether the page had settled)
 donecheck.py text FILE|- run verify on a relay
Python 3.9 compatible.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import matters  # noqa: E402
import proofshot  # noqa: E402
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

ROOT = Path(__file__).resolve().parents[2]
OCR_SRC = ROOT / "tenthlegion" / "tools" / "ocr.swift"
OCR_BIN = jvhome.own_state("bin", "ocr")
CACHE = jvhome.own_state("donecheck", "ocr-cache.json")
SPARSE_LINES = 3            # a full page this empty is a half-loaded page, unless its one sentence names the action
FULL_PAGE_PX = 1_000_000

RULE = (
    i18n.t("prompts.donecheck.note_a") + str(Path(__file__).resolve()) + i18n.t("prompts.donecheck.note_b") + str(Path(matters.__file__).resolve()) + i18n.t("prompts.donecheck.note_c"))

LOADING = re.compile(i18n.pattern("patterns.donecheck.loading"), re.I)
PENDING = re.compile(i18n.pattern("patterns.donecheck.pending"), re.I)
DONE_PAGE = re.compile(i18n.pattern("patterns.donecheck.done_page"), re.I)
GENERIC = re.compile(i18n.pattern("patterns.donecheck.generic"), re.I)
CLAIM_ALL = re.compile(i18n.pattern("patterns.donecheck.claim_all"), re.I)
CLAIM_DONE = re.compile(i18n.pattern("patterns.donecheck.claim_done"))
HEDGE = re.compile(i18n.pattern("patterns.donecheck.hedge"))
SAID = re.compile(i18n.pattern("patterns.donecheck.said"))   # his own word, a date or two may sit before the verb
SENT = re.compile(r"[^\u3002\uff01\uff1f!?\n\uff1b;]+")


# ---------------------------------------------------------------- reading a screenshot

def _ocr_bin() -> Path:
    if OCR_BIN.is_file() and OCR_BIN.stat().st_mtime >= OCR_SRC.stat().st_mtime:
        return OCR_BIN
    OCR_BIN.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["swiftc", "-O", str(OCR_SRC), "-o", str(OCR_BIN)], check=True, capture_output=True, timeout=300)
    return OCR_BIN


def _digest(path) -> str:
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def _cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ocr(path) -> dict:
    """{"w", "h", "lines": [{"t",...}]} for an image, cached by content; raises when it cannot be read."""
    key = _digest(path)
    cache = _cache()
    if key in cache:
        return cache[key]
    out = subprocess.run([str(_ocr_bin()), str(path)], capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "ocr failed").strip()[:120])
    res = json.loads(out.stdout)
    cache[key] = res
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE)
    return res


READ = ocr      # tests swap in a recorded reader


def _boss_receipt(p, rows):
    """Only a complete outgoing bubble or a verified transition from two files to one."""
    import unicodedata

    def text(row):
        return str(row.get("t") or "").strip()

    def compact(s):
        return "".join(unicodedata.normalize("NFKC", s).split())

    def previous(label, limit):
        paths = (q for q in p.parent.glob(f"JobSite-{label}-??????.png")
                 if q.stem[-6:].isdigit() and q.stem[-6:] < limit)
        q = max(paths, default=None)
        if q:
            return q.stem[-6:], READ(q)["lines"]
        return "", []

    if "\u5c97\u4f4d\u8be2\u95ee" in p.name:
        rows = [r for r in rows if text(r)]
        if len(rows) < 3 or not all(all(isinstance(r.get(k), (int, float)) and 0 <= r[k] <= 1
                                       for k in ("x", "y")) for r in rows):
            return
        ordered = sorted(rows, key=lambda r: r["y"])
        lines = list(map(text, ordered))
        if (not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", lines[0]) or lines[-1] != "\u9001\u8fbe"
                or lines.count("\u9001\u8fbe") != 1 or re.search(r"\u672a\u9001\u8fbe|\u53d1\u9001\u5931\u8d25|\u53d1\u9001\u4e2d|\u91cd\u65b0\u53d1\u9001", "".join(lines))
                or not all(r["x"] > ordered[-1]["x"] and ordered[0]["y"] < r["y"] < ordered[-1]["y"]
                           for r in ordered[1:-1])):
            return
        # Only the order of the status label may drift. Never sort message text to make it match.
        if [text(r) for r in rows if text(r) != "\u9001\u8fbe"] != lines[:-1]:
            return
        when, draft = previous("\u5c97\u4f4d\u8be2\u95ee\u53d1\u9001\u524d", p.stem[-6:])
        body = "".join(lines[1:-1])
        if len(draft) != 1 or lines[0] != when[:2] + ":" + when[2:4]:
            return
        # Vision sometimes reads the input caret after the question mark as a glyph.
        expected = text(draft[0])
        if body.endswith(("?", "\uff1f")) and expected in (body, body + "1", body + "\u4e00"):
            return lines
        return

    def listing(values, count):
        words = [compact(text(r)) for r in values if text(r)]
        words = [w for w in words if w not in ("+", ":", "\u53ef\u540c\u6b65")]
        if words[:3] != ["\u9644\u4ef6\u7ba1\u7406", "\u6587\u4ef6", f"({count}/3)"] or len(words) != 3 + 2 * count:
            return
        files = []
        for name, stamp in zip(words[3::2], words[4::2]):
            pdf = re.fullmatch(r"(.+?)\.?[pP][dD][fF](?:\u53ef\u540c\u6b65)?", name)
            if not pdf or not re.fullmatch(r"\d+(?:\.\d+)?(?:KB|MB)\u66f4\u65b0\u4e8e\d{4}\.\d\d\.\d\d[0-2]\d:[0-5]\d", stamp):
                return
            files.append((pdf[1], stamp))
        return files

    current = listing(rows, 1)
    if not current:
        return
    uploaded, both = previous("\u4e0a\u4f20\u540e\u6838\u5bf9", p.stem[-6:])
    _, entry = previous("\u9644\u4ef6\u7ba1\u7406\u5165\u53e3", uploaded)
    prior, old = listing(both, 2), listing(entry, 1)
    if not old or not prior or current == old or old[0] not in prior or current[0] not in prior:
        return
    stamp = current[0][1].split("\u66f4\u65b0\u4e8e")[1]
    other = old[0]
    if stamp.startswith(p.parent.name.replace("-", ".")) and stamp > other[1].split("\u66f4\u65b0\u4e8e")[1]:
        return [text(r) for r in rows if text(r)]


def judge_shot(path) -> dict:
    """One screenshot read independently: {path, state, why, lines, items, pending_items}. state is one of
 done (a finished page) / info (a step page with no completion on it) / pending / loading / blank / sparse /
 unreadable / missing."""
    p = Path(path).expanduser()
    if not p.is_absolute() and not p.is_file() and (proofshot.EVIDENCE / p).is_file():
        p = proofshot.EVIDENCE / p                   # INDEX.md cites a proof by its path under evidence/
    out = {"path": str(p), "lines": [], "items": [], "pending_items": []}
    if not p.is_file():
        return dict(out, state="missing", why=i18n.t("server.donecheck.missing"))
    try:
        res = READ(p)
    except Exception as e:                           # noqa: BLE001
        return dict(out, state="unreadable", why=i18n.t("server.donecheck.unreadable", str=str(e)[:60]))
    lines = [str(x.get("t") or "").strip() for x in res.get("lines") or [] if str(x.get("t") or "").strip()]
    text = "\n".join(lines)
    out.update(lines=lines, items=matters.item_keys(text + " " + p.name))
    if not lines:
        return dict(out, state="blank", why=i18n.t("server.donecheck.blank"))
    if LOADING.search(text):
        return dict(out, state="loading", why=i18n.t("server.donecheck.loading"))
    pend = [l for l in lines if PENDING.search(l)]
    if pend:
        # The tasks a list page still shows: the pending lines and the short task names under them.
        below = [l for l in lines if not PENDING.search(l) and not l.startswith(("\uff08", "("))]
        out["pending_items"] = matters.item_keys("\n".join(pend + below))
        return dict(out, state="pending", why=i18n.t("server.donecheck.pending") + i18n.t("server.donecheck.sep").join(pend[:3])
                    + (i18n.t("server.donecheck.paren_open") + i18n.t("server.donecheck.join").join(out["pending_items"]) + i18n.t("server.donecheck.paren_close") if out["pending_items"] else ""))
    if re.fullmatch(r"JobSite-(?:\u5c97\u4f4d\u8be2\u95ee\u8bfb\u56de|\u9644\u4ef6\u8bfb\u56de|\u9644\u4ef6\u590d\u6838)[12]-[0-9]{6}\.png", p.name):
        try:
            receipt = _boss_receipt(p, res["lines"])
        except Exception as e:
            return dict(out, state="unreadable", why=i18n.t("server.donecheck.unreadable", str=str(e)[:60]))
        if not receipt:
            return dict(out, state="info", why=i18n.t("server.donecheck.no_done"))
        detail = receipt[-1] if receipt[-1] == "\u9001\u8fbe" else next(line for line in receipt if "\u66f4\u65b0\u4e8e" in line)
        return dict(out, state="done", lines=receipt, why=i18n.t("server.donecheck.done_page") + detail[:60])
    done = [l for l in lines if DONE_PAGE.search(l)]
    if not done:
        return dict(out, state="info", why=i18n.t("server.donecheck.no_done"))
    if all(GENERIC.search(l.replace(" ", "")) for l in done) and len(lines) <= SPARSE_LINES and \
            (res.get("w") or 0) * (res.get("h") or 0) >= FULL_PAGE_PX:
        return dict(out, state="sparse", why=i18n.t("server.donecheck.sparse", len=len(lines), done=done[0]))
    return dict(out, state="done", why=i18n.t("server.donecheck.done_page") + done[0][:40])


def settled(a, b) -> bool:
    """Two reads of the same page some seconds apart show the same words: the page had finished changing."""
    return judge_shot(a)["lines"] == judge_shot(b)["lines"]


# ---------------------------------------------------------------- the shared gate

def claim_sentences(text) -> tuple:
    """(sentences claiming something is done, sentences claiming all of it is done), hedged ones dropped."""
    body = proofshot.GIT.sub(" ", proofshot.QUOTED.sub(" ", text or ""))
    some, alls = [], []
    for s in SENT.findall(body):
        for pat, bucket in ((CLAIM_ALL, alls), (CLAIM_DONE, some), (proofshot.CLAIM, some)):
            m = pat.search(s)
            if m and not HEDGE.search(s[max(0, m.start() - 5):m.start()]) and not SAID.search(s[:m.start()]):
                bucket.append(s.strip())
                break
    return some, alls


def claimed_clauses(sentences) -> list:
    """The clauses that carry the claim."""
    out = []
    for s in sentences:
        for c in re.split(r"[\uff0c,\uff1a:\uff08\uff09()]", s):
            if any(p.search(c) for p in (CLAIM_ALL, CLAIM_DONE, proofshot.CLAIM)):
                out.append(c)
    return out


def cited(label, shot) -> bool:
    """The text offers this shot as a completion proof: its name / caption says so, or its page shows completion."""
    return bool(proofshot.SUCCESS.search(label) or shot["state"] in ("done", "sparse"))


def verify(text, about="", record=True, readers=None, by="", items=(), mail=True) -> dict:
    """{"ok", "problems", "shots", "matters", "claims"}. ABOUT is the request / record the claim answers (used to
 tell an errand and to find the matter). RECORD ticks matter items that this text proves. ITEMS: the item keys the
 caller's record is about (a blocked record / held step on one item checks that item, not the whole matter).
 A sent mail needs no screenshot: its read-back proves it (proofshot.mail_proof), unless MAIL is False (the caller
 saw that the mail MCP was never called)."""
    some, alls = claim_sentences(text)
    res = {"ok": True, "problems": [], "shots": [], "matters": [], "claims": (alls + some)[:6]}
    if not (some or alls):
        return res
    if mail and not items and proofshot.mail_proof(text, claimed_clauses(some + alls)):
        return res
    shots = []
    for label, p in proofshot.proofs(text):
        shot = judge_shot(p)
        shot["label"] = label.strip()[:80]
        shots.append(shot)
    res["shots"] = shots
    good = [s for s in shots if s["state"] == "done"]
    covered = {k for s in good for k in s["items"]}
    for s in shots:
        if not cited(s["label"], s) or s["state"] in ("done", "info"):
            continue
        if s["state"] == "pending" and s["pending_items"] and set(s["pending_items"]) <= covered:
            continue                       # an earlier step page whose open task a later proof shows finished
        res["problems"].append(i18n.t("prompts.donecheck.shot_fails", name=Path(s['path']).name, why=s['why']))
    # The matter comes from the claim itself (or from an errand request), never from a code job that only talks about it.
    scope = "\n".join(alls + some) + ("\n" + about if proofshot.asks(about) else "")
    found = matters.ensure(scope, readers=readers) if matters.KIND_ANY.search(scope) else []
    for m in found:
        name = m["name"]
        for s in shots:                       # tasks a page still lists join the matter, the page as their source
            if s["state"] == "pending" and s["pending_items"]:
                matters.note_page(name, s["pending_items"], {"via": i18n.t("server.donecheck.via_page"), "at": 0, "when": "", "from": Path(s["path"]).name,
                                                             "text": i18n.t("server.donecheck.sep").join(s["lines"][:6])})
        m = matters.load()["matters"].get(name) or m
        if record:
            for s in good:
                for k in s["items"]:
                    if k in m["items"] and m["items"][k].get("status") != "verified":
                        matters.tick(name, k, s["path"], by=by, why=s["why"])
            m = matters.load()["matters"].get(name) or m
        claimed = set(matters.item_keys(" ".join(claimed_clauses(some)))) | set(items or ())
        left = [it for it in matters.open_items(m) if (alls or it["name"] in claimed or not claimed)
                and it["name"] not in covered]
        if alls and not m["items"]:
            res["problems"].append(i18n.t("prompts.donecheck.no_list", name=name))
        for it in left:
            res["problems"].append(i18n.t("prompts.donecheck.no_proof", name=name, name2=it['name'], source_line=matters.source_line(it)))
        for k in sorted(claimed - set(m["items"]) - covered):     # claimed, but no message listed it: needs its proof
            left.append({"name": k})
            res["problems"].append(i18n.t("prompts.donecheck.said_no_proof", name=name, k=k))
        res["matters"].append({"name": name, "open": [it["name"] for it in left], "items": len(m["items"])})
    errand = bool(found) or proofshot.asks(about) or bool(shots)
    ledger_ok = bool(res["matters"]) and all(x["items"] and not x["open"] for x in res["matters"])
    if errand and not good and not ledger_ok and not res["problems"]:
        res["problems"].append(i18n.t("prompts.donecheck.bare_done"))
    res["ok"] = not res["problems"]
    return res


def missing_line(res) -> str:
    """One `missing` entry for the supervisor / one line for a record that stays open."""
    return (i18n.t("prompts.donecheck.missing_head") + i18n.t("server.donecheck.sep").join(res["problems"][:5])
            + i18n.t("prompts.donecheck.missing_tail"))


def nudge(res) -> str:
    """What Tenth Legion's own reply is told when it says done without a verified proof."""
    probs = "\n".join(f"- {p}" for p in res["problems"][:6])
    return (i18n.t("prompts.donecheck.nudge", probs=probs, resolve=Path(matters.__file__).resolve()))


def blocked_notice(res) -> str:
    return (i18n.t("server.donecheck.notice_head") + i18n.t("server.donecheck.sep").join(res["problems"][:3])
            + i18n.t("server.donecheck.notice_tail"))


def main(argv) -> int:
    if len(argv) >= 2 and argv[0] == "shot":
        shots = [judge_shot(p) for p in argv[1:3]]
        for s in shots:
            print(i18n.t("server.donecheck.shot_line", v1='PASS' if s['state'] == 'done' else 'FAIL', state=s['state'], name=Path(s['path']).name, why=s['why']))
            print(i18n.t("server.donecheck.read") + " / ".join(s["lines"][:12]))
        ok = all(s["state"] == "done" for s in shots)
        if len(shots) == 2 and shots[0]["lines"] != shots[1]["lines"]:
            print(i18n.t("server.donecheck.changed"))
            ok = False
        return 0 if ok else 1
    if len(argv) >= 2 and argv[0] == "text":
        text = sys.stdin.read() if argv[1] == "-" else Path(argv[1]).read_text(encoding="utf-8")
        res = verify(text, " ".join(argv[2:]), record=False)
        print(json.dumps({k: res[k] for k in ("ok", "problems", "claims", "matters")}, ensure_ascii=False, indent=1))
        return 0 if res["ok"] else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
