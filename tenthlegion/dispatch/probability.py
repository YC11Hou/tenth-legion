# SPDX-License-Identifier: MIT
"""Probability / risk judgements: the one rule and the one machine check for "how likely is X" reports.

A judgement that rests on one table, or that weights the cases of one question as separate dimensions, comes out
wrong by a factor of several. The procedure is skills/probability-judgement/SKILL.md (also
the global skill ~/.claude/skills/probability-judgement, a symlink to it); its section 5 fixes a report format this
module parses.

1. RULE: the sentence every dispatched job's system note carries (dispatch.SYSTEM_NOTE) and the supervisor prompts.
2. asks(text): the request asks for such a judgement (will it rain / will the bid win / how big is the risk ...).
3. concludes(text): a text states a probability / risk conclusion (a percentage, "very likely", "low risk"...). In a report built
 on a weighted decision matrix a bare percentage is a weight or a quoted result, so there only
 a worded one counts ("probability about 30%", "very likely", "there is a 30% chance"); lacking is [] for such a report that states none.
4. lacking(text, full): what a report misses or gets wrong: the dimension table and its columns, confidence, raise /
 lower per dimension, one question split into several dimensions; with FULL (a report file) also one sub-item table
 per dimension, cases that repeat or do not sum to 1, one piece of evidence (one original source) counted twice,
 two source ids for the same original. supervise.self_prob sends the job back on any.
5. report_text(path): the text checked for a report file; a PDF is checked through its same-named.md source.
6. CLI: `probability.py check FILE...` exits 0 when nothing is missing, 1 otherwise.
Python 3.9 compatible (imported by dispatch.py and supervise.py).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import i18n  # noqa: E402 interface language (core/i18n.py)

STANDARD = Path(__file__).resolve().parents[2] / "skills" / "probability-judgement" / "SKILL.md"
SUM_TOL = 0.02

RULE = (
    i18n.t("prompts.probability.note_a") + str(STANDARD) + " before concluding: preset several "
    "non-overlapping dimensions (one question is one dimension; its cases, e.g. rain of 5 / 10 / 20 mm, are "
    "mutually exclusive cases inside it with likelihoods summing to 1, never separate dimensions), check each fully "
    "(real cases across several sites, a repost counted once by its original source), score every dimension on its "
    "own value and the value of the information found, combine them into its weight, compose the key unknown from "
    "the dimensions and multiply by your own situation's distribution, say whether each dimension raises or lowers "
    "the result, and give the final probability with a confidence. The report must use the fixed format of section 5 "
    "there (dimension table, one sub-item table per dimension with original-source ids, a source table; a PDF keeps "
    "its same-named .md source beside it) and pass `python3 " + str(Path(__file__).resolve()) + " check <report>`; "
    "one that does not is sent back. A weighted decision matrix (dimensions x options, scores of 1-10, weights "
    "adding up to 100%, a weighted total) that states no probability is not such a judgement: its weights and the "
    "percentages quoted from sources are no probabilities, and it needs none of these columns or tables.")

ASK = re.compile(
    i18n.pattern("patterns.probability.ask"), re.I)
CONCLUDE = re.compile(
    i18n.pattern("patterns.probability.claim"), re.I)
BARE = re.compile(r"\d+(\.\d+)?\s*[%\uff05]|\u767e\u5206\u4e4b")
NEAR = re.compile(i18n.pattern("patterns.probability.claim_near"), re.I)
SCORE = re.compile(r"(10|\d)(\.\d+)?(?![\d.])(?!\s*[%\uff05])")
QUOTED = re.compile(r"\u300c[^\u300d]*\u300d|\u300e[^\u300f]*\u300f|\u201c[^\u201d]*\u201d|`[^`\n]*`")

COLUMNS = ((i18n.t("prompts.probability.col_dim"), i18n.pattern("patterns.probability.col_dim")), (i18n.t("prompts.probability.col_info"), i18n.pattern("patterns.probability.col_info")),
           (i18n.t("prompts.probability.col_weight"), i18n.pattern("patterns.probability.col_weight")), (i18n.t("prompts.probability.col_prob"), i18n.pattern("patterns.probability.col_prob")), (i18n.t("prompts.probability.col_evidence"), i18n.pattern("patterns.probability.col_evidence")))
TEXT_NEEDS = ((i18n.t("prompts.probability.need_conf"), re.compile(i18n.pattern("patterns.probability.conf"), re.I)),
              (i18n.t("prompts.probability.need_dir"), re.compile(i18n.pattern("patterns.probability.dir"), re.I)))
DIM_ID = re.compile(r"\bD\s*(\d+)\b", re.I)
SRC_ID = re.compile(r"\bS\s*(\d+)\b", re.I)
NUM = re.compile(r"\d+(?:\.\d+)?")
FILLER = re.compile(i18n.pattern("patterns.probability.filler"))
FILLER_EN = re.compile(r"\b(case|scenario|if|at|is|the|line)\b", re.I)
NOISE = re.compile(r"[\s\d.%\uff05=\uff1d<>\u2264\u2265~\uff5e\-\u2014\u2013:\uff1a,\uff0c\u3001;\uff1b()\uff08\uff09\[\]\u3010\u3011/|*`'\"\u201c\u201d\u300c\u300d]+")
URLISH = re.compile(r"^(https?://)?(www\.)?|[?#].*$|/+$", re.I)

# Layout, not prose: HTML tags (<img style='width:62%'>), link targets and bare addresses (%20-style escapes).
MARKUP = re.compile(r"</?[A-Za-z][^<>]*>|(?<=\])\([^()\s]*\)|https?://[^\s<>()|\u3000-\u9fff\uff00-\uffef]+")


def asks(text) -> bool:
    """The request asks for a probability / risk judgement (quoted text is ignored)."""
    return bool(ASK.search(QUOTED.sub(" ", text or "")))


def concludes(text, matrix=None) -> bool:
    """TEXT states a probability or risk conclusion. MATRIX: read it as (the relay of) a decision-matrix report, where a
 bare percentage is no conclusion; None = decide from TEXT itself. Percent signs inside markup never count."""
    plain = QUOTED.sub(" ", MARKUP.sub(" ", text or ""))
    if not (has_matrix(text) if matrix is None else matrix):
        return bool(CONCLUDE.search(plain))
    return bool(NEAR.search(plain)) or any(not BARE.fullmatch(m.group()) for m in CONCLUDE.finditer(plain))


def tables(text) -> list:
    """Markdown tables in TEXT: [{heading, header: [cells], rows: [[cells]]}] (separator rows dropped)."""
    out, cur, heading = [], None, ""
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            heading, cur = s.lstrip("#").strip(), None
            continue
        if not s.startswith("|"):
            cur = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if cur is None:
            cur = {"heading": heading, "header": cells, "rows": []}
            out.append(cur)
        else:
            cur["rows"].append(cells)
    return out


def _col(header, pattern) -> int:
    return next((i for i, h in enumerate(header) if re.search(pattern, h, re.I)), -1)


def _topic(name) -> str:
    """What a dimension / case is about with its values stripped: "rain = 5 mm" and "rain 10 mm" -> "rain"."""
    t, prev = NOISE.sub("", FILLER_EN.sub(" ", DIM_ID.sub("", name or "")).lower()), None
    while t != prev:
        t, prev = FILLER.sub("", t), t
    return t


def _plain(name) -> str:
    return re.sub(r"\s+", "", DIM_ID.sub("", name or "")).lower()


def _prob(cell) -> float:
    m = NUM.search(cell or "")
    if not m:
        return -1.0
    v = float(m.group())
    return v / 100 if re.search(r"[%\uff05]", cell) or v > 1 else v


def decision_matrix(tab) -> bool:
    """TAB is a weighted decision matrix: dimensions x two or more options scored 0-10, weights adding up to 100%, a
 weighted total row, and no column of the probability format."""
    h = tab["header"]
    col = lambda key: _col(h, i18n.pattern("patterns.probability." + key))
    di, wi = col("col_dimension"), col("col_weight")
    if di < 0 or wi < 0 or max(col("col_dim"), col("col_info"), col("col_prob")) >= 0:
        return False
    total = re.compile(i18n.pattern("patterns.probability.total_row"), re.I)
    bare = [[c.replace("*", "").strip() for c in r] + [""] * (len(h) - len(r)) for r in tab["rows"]]
    rows = [r for r in bare if not total.search(r[di])]
    if len(rows) < 3 or len(rows) == len(bare):
        return False
    weights = [_prob(r[wi]) for r in rows]
    if min(weights) < 0 or abs(sum(weights) - 1) > SUM_TOL:
        return False
    return sum(all(SCORE.match(r[i]) for r in rows) for i in range(len(h)) if i not in (di, wi)) >= 2


def has_matrix(text) -> bool:
    return any(decision_matrix(t) for t in tables(text))


def _main(tabs):
    tabs = [t for t in tabs if not decision_matrix(t)]
    return next((t for t in tabs if _col(t["header"], i18n.pattern("patterns.probability.col_dimension")) >= 0 and _col(t["header"], i18n.pattern("patterns.probability.col_weight")) >= 0), None)


def _dimension_overlap(main) -> list:
    """Dimensions of the main table that are one question with different values (one threshold's cases counted as three)."""
    seen, out = {}, []
    for r in main["rows"]:
        name = r[0] if r else ""
        key = _topic(name)
        if not key:
            continue
        if key in seen and _plain(seen[key]) != _plain(name):
            out.append(i18n.t("prompts.probability.overlap", seen=seen[key], name=name))
        elif key in seen:
            out.append(i18n.t("prompts.probability.dup_dim", name=name))
        seen.setdefault(key, name)
    return out


def _full(tabs, main) -> list:
    """Sub-item tables, cases summing to 1, evidence and source de-duplication (section 5 of the standard)."""
    out = []
    dims = {}
    for r in main["rows"]:
        m = DIM_ID.search(r[0] if r else "")
        if not m:
            out.append(i18n.t("prompts.probability.no_id", v1=(r[0] if r else '')[:20]))
        else:
            dims.setdefault(m.group(1), r[0])
    subs = [t for t in tabs if _col(t["header"], i18n.pattern("patterns.probability.col_sub")) >= 0 and _col(t["header"], i18n.pattern("patterns.probability.col_source")) >= 0]
    srcs = next((t for t in tabs if _col(t["header"], i18n.pattern("patterns.probability.col_source_id")) >= 0 and t not in subs), None)
    by_dim = {}
    for t in subs:
        m = DIM_ID.search(t["heading"])
        if m:
            by_dim.setdefault(m.group(1), []).append(t)
    for d, name in dims.items():
        if d not in by_dim:
            out.append(i18n.t("prompts.probability.no_sub", name=name, d=d))
    ev_seen = {}
    for d, ts in by_dim.items():
        cases, total, case_keys = 0, 0.0, {}
        for t in ts:
            h = t["header"]
            ci, ki, si, pi = 0, _col(h, i18n.pattern("patterns.probability.col_kind")), _col(h, i18n.pattern("patterns.probability.col_source")), _col(h, i18n.pattern("patterns.probability.col_likelihood"))
            for r in t["rows"]:
                cell = lambda i: r[i] if 0 <= i < len(r) else ""
                kind = cell(ki)
                if re.search(i18n.pattern("patterns.probability.case"), kind, re.I):
                    cases += 1
                    p = _prob(cell(pi))
                    if p < 0:
                        out.append(i18n.t("prompts.probability.no_likelihood", d=d, cell=cell(ci)))
                    else:
                        total += p
                    nums = tuple(NUM.findall(cell(ci)))
                    key = (_topic(cell(ci)), nums) if nums else ("", NOISE.sub("", cell(ci)).lower())
                    if key in case_keys:
                        out.append(i18n.t("prompts.probability.dup_case", d=d, case_keys=case_keys[key], cell=cell(ci)))
                    case_keys.setdefault(key, cell(ci))
                else:
                    for sid in SRC_ID.findall(cell(si)):
                        if sid in ev_seen:
                            out.append(i18n.t("prompts.probability.dup_source", sid=sid, ev_seen=ev_seen[sid], d=d, cell=cell(ci)[:20]))
                        ev_seen.setdefault(sid, i18n.t("prompts.probability.ev_ref", d=d, cell=cell(ci)[:20]))
        if cases and abs(total - 1) > SUM_TOL:
            out.append(i18n.t("prompts.probability.sum", d=d, total=total))
    if not srcs:
        out.append(i18n.t("prompts.probability.no_sources"))
        return out
    oi = _col(srcs["header"], i18n.pattern("patterns.probability.col_original"))
    origin = {}
    for r in srcs["rows"]:
        m = SRC_ID.search(r[0] if r else "")
        o = URLISH.sub("", (r[oi] if 0 <= oi < len(r) else "").strip().lower())
        if m and o:
            if o in origin and origin[o] != m.group(1):
                out.append(i18n.t("prompts.probability.same_origin", origin=origin[o], group=m.group(1), o=o[:40]))
            origin.setdefault(o, m.group(1))
    known = {SRC_ID.search(r[0]).group(1) for r in srcs["rows"] if r and SRC_ID.search(r[0])}
    unknown = sorted(set(ev_seen) - known, key=int)
    if unknown:
        out.append(i18n.t("prompts.probability.unknown_ids", join=', '.join(('S' + s for s in unknown))))
    return out


def lacking(text, full=False) -> list:
    """What TEXT (a whole report; FULL for a report file) misses or gets wrong against the standard; [] when it passes."""
    tabs = tables(text)
    if any(decision_matrix(t) for t in tabs) and not concludes(text, matrix=True):
        return []
    main = _main(tabs)
    if not main:
        out = [i18n.t("prompts.probability.no_main")]
    else:
        out = [i18n.t("prompts.probability.no_col", label=label) for label, pat in COLUMNS if _col(main["header"], pat) < 0]
        out += _dimension_overlap(main)
    out += [label for label, pat in TEXT_NEEDS if not pat.search(text or "")]
    if full and main:
        out += _full(tabs, main)
    return out


def report_text(path) -> str:
    """Text of a report file for the check: a PDF's same-named.md source when present (tables survive there), else
 pdftotext -layout; anything else as UTF-8. Empty when unreadable."""
    p = Path(path)
    try:
        if p.suffix.lower() == ".pdf":
            md = p.with_suffix(".md")
            if md.is_file():
                return md.read_text(encoding="utf-8", errors="replace")
            r = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True, timeout=30)
            return r.stdout if r.returncode == 0 else ""
        return p.read_text(encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def check_files(files) -> list:
    """lacking over report FILES (full format); a PDF without its.md source is itself a missing item."""
    out = []
    for f in files:
        p = Path(f)
        if p.suffix.lower() == ".pdf" and not p.with_suffix(".md").is_file():
            out.append(i18n.t("prompts.probability.no_md", name=p.name))
            continue
        out += [i18n.t("prompts.probability.file_item", name=p.name, m=m) for m in lacking(report_text(p), full=True)]
    return out


def missing_line(miss) -> str:
    """The supervisor's `missing` entry for a report that lacks MISS (Chinese)."""
    return (i18n.t("prompts.probability.missing", join=i18n.t("prompts.probability.sep").join(miss[:8]), STANDARD=STANDARD, resolve=Path(__file__).resolve()))


def main(argv) -> int:
    if len(argv) < 2 or argv[0] != "check":
        print("usage: probability.py check FILE...", file=sys.stderr)
        return 2
    missing = [f for f in argv[1:] if not Path(f).is_file()]
    if missing:
        print("not found: " + " ".join(missing))
        return 1
    miss = check_files(argv[1:])
    judged = [f for f in argv[1:] if not has_matrix(report_text(f)) or concludes(report_text(f))]
    print(("ok: dimension table, sub-item tables, sources, weights, confidence all pass" if judged
           else "ok: weighted decision matrix, no probability stated; the probability format does not apply") if not miss
          else "missing:\n" + "\n".join(f"- {m}" for m in miss))
    return 1 if miss else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
