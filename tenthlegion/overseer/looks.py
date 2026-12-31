# SPDX-License-Identifier: MIT
"""The look itself: pictures registered at a checkpoint (dispatch/checkpoint.py) are opened and judged within minutes.

The overseer knew a job was running, not what it made. Here a
read-only Opus call opens the new pictures beside the version he approved and holds them against each of his words in
the ledger, the rules for such work and the earlier verdicts.

1. tick runs on its own thread in the service (ops.looks_keeper), never on the event loop. It is called when the
 store changed or a minute passed, and asks the model only for rows in state `pending`: no new picture, no call.
2. The model proposes, code decides (settle): `back` stands only on a finding that quotes words he really said, names a
 listed rule, or departs from a version he approved. Taste never sends work back.
 2a. Beside his words every look answers the fixed list CHECKS, each with what was seen and where. Held only
 against his words, a film with imitation screens passed twice and he turned it down at once. A check that is `bad` sends back by itself, whatever verdict stands beside
 it; from `prerender` on so does one that could not be seen: not seen is never passed (listed).
 2b. Work that shows our own product is laid beside the real one (productshots.py).
 2c. Work asked to look like the system's own is compared with the system's app part by part (PARTS), the whole
 impression before sizes. A part that differs or could not be compared sends back by itself: a blurred band round the
 controls had been seen here, written down as taste, and passed. Only his own words keep a difference (compared).
3. Back -> dispatch.follow with what was seen, his words and the change; the stage stays shut in checkpoint.py. Pass ->
 nothing is said: the agent reads it with `wait`, he is not disturbed.
4. He hears one line only when the whole direction was off, a stage slips, or looking itself keeps failing; at night or
 in an interview the line waits (aloud), the send-back does not.
5. Cost: one call per registration (two when only the look itself finds our product in it), DAY_CAP a day, tokens of every call kept on its row (stats).
 A finished piece has FINAL_CAP of its own and goes first; those used up too, AI Legion itself looks (own_look). He is told by name what waits: on
 2026-12-17 the day's looks were gone at 13:00 and a finished film lay `pending` without a word.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from core import i18n, localtz, tokens

from . import keeper, ledger, productshots, promises, view

MODEL = os.environ.get("TENTHLEGION_LOOKS_MODEL") or "opus"
TIMEOUT_S = 420
DAY_CAP = int(os.environ.get("TENTHLEGION_LOOKS_DAY") or 60)
FINAL_CAP = int(os.environ.get("TENTHLEGION_LOOKS_FINAL_DAY") or 40)     # finished pieces only, beside DAY_CAP
OWN_S, OWN_TRIES = 1800, 3          # AI Legion's own look without a verdict is asked for again after this, so often
EVERY_S, STAT_S = 60, 10            # a round at least this often (due times) / how often the store is stat'ed
RETRY_S = (0, 120, 600, 1800)       # wait before the next try of a look that failed
TELL_TRIES, TELL_BACKS = 3, 4       # failures / send-backs of one stage he is told about
NUDGE_S = 1200                      # between the two reminders, and before he is told
EARLY_S = 300                       # the first reminder goes out this long before a stage is due, so a later time is named in time
SLIP_MIN = 30                       # an agent's own new time is worth a line from this much later
SAID_CHARS, TASK_CHARS, RULES = 6000, 3500, 12
QUOTE_MIN = 4                       # characters of his a finding must quote; one common word grounds nothing
MAX_NEW = 16                        # pictures of the new work in one call, close views included
CHECKS = ("ui_real", "same_person", "story_logic", "device", "covered", "repeated", "timeline", "data", "motion", "sound")
MOVING = ("motion", "sound")        # asked of the finished film only
CORE = ("ui_real", "same_person", "story_logic")    # wrong already in a draft; the others may still be rough there
PARTS = ("material", "around", "layout", "size")    # ours beside the system's own app; the last may be rough in a draft
PART = {"type": "object", "properties": {
    "part": {"type": "string", "enum": list(PARTS)}, "ours": {"type": "string"}, "theirs": {"type": "string"}, "where": {"type": "string"},
    "state": {"type": "string", "enum": ["same", "differs", "unclear"]}, "kept": {"type": "string"}, "fix": {"type": "string"}},
    "required": ["part", "ours", "theirs", "where", "state", "kept", "fix"]}
CHECK = {"type": "object", "properties": {
    "item": {"type": "string", "enum": list(CHECKS)}, "state": {"type": "string", "enum": ["ok", "bad", "unclear", "na"]},
    "seen": {"type": "string"}, "where": {"type": "string"}, "fix": {"type": "string"}}, "required": ["item", "state", "seen", "where", "fix"]}
SCHEMA = {"type": "object", "properties": {
    "checks": {"type": "array", "items": CHECK}, "product_ui": {"type": "boolean"},
    "verdict": {"type": "string", "enum": ["pass", "back"]}, "major": {"type": "boolean"}, "summary": {"type": "string"},
    "findings": {"type": "array", "items": {"type": "object", "properties": {
        "shown": {"type": "string"}, "basis": {"type": "string", "enum": ["his", "rule", "approved", "taste"]},
        "quote": {"type": "string"}, "fix": {"type": "string"}, "must": {"type": "boolean"}},
        "required": ["shown", "basis", "quote", "fix", "must"]}}},
    "required": ["checks", "product_ui", "verdict", "major", "summary", "findings"]}


def schema_for(asked) -> dict:
    """SCHEMA, with the comparison answered first when the work was ASKED to look like the system's own."""
    if not asked:
        return SCHEMA
    return {**SCHEMA, "properties": {"system": {"type": "array", "items": PART}, **SCHEMA["properties"]}, "required": ["system", *SCHEMA["required"]]}


def enabled() -> bool:
    return os.environ.get("TENTHLEGION_LOOKS", "1") not in ("", "0", "false", "no")


# ---------------------------------------------------------------- what the judge is given

def matter_of(d, job):
    """The open matter JOB's chain belongs to, or None."""
    roots = view.roots(d, job)
    return next((it for it in ledger.items() if roots & set(it["jobs"])), None)


def family(d, c) -> list:
    """The jobs of card C, oldest first, with the jobs they came from: 5980 alone only said "go on"."""
    out, seen = [], set()
    def read(i):
        try:
            return d.read_job(i)
        except Exception:                           # noqa: BLE001 a record that is gone
            return None
    for i in c["jobs"]:
        for x in view.roots(d, read(i) or {"id": i}) - seen:
            seen.add(x)
            out += [j for j in [read(x)] if j]
    return sorted(out, key=lambda j: j.get("created") or "")


def said_of(it, until) -> list:
    return [(s["at"][:16].replace("T", " "), " ".join(s["words"].split())) for s in (it or {}).get("said") or [] if s["at"] <= until]


def told_of(jobs, until) -> list:
    """What the agents were handed, newest last, the judge's own send-backs left out (they are listed as verdicts)."""
    mine, out = i18n.t("prompts.looks.head"), [" ".join((jobs[0].get("prompt") or "").split())[:1500]] if jobs else []
    late = [(f.get("at") or "", f["text"]) for j in jobs for f in j.get("followups") or [] if not f["text"].startswith(mine)]
    return out + [f"{at[:16].replace('T', ' ')} {' '.join(t.split())[:700]}" for at, t in sorted(late) if at <= until][-5:]


def rules_for(d, text, until) -> list:
    """Library rules about visual work that this work's words reach, the newest RULES of them known by UNTIL."""
    out = []
    for r in d.requirements.rules():
        at = (re.findall(r"\d{4}-\d\d-\d\d \d\d:\d\d", r["source"]) or [""])[0]
        if r["keywords"] and d.checkpoint.mentions(" ".join(r["keywords"])) and any(k in text for k in r["keywords"]) and at <= until.replace("T", " "):
            out.append((at, r))
    return [r for _, r in sorted(out, key=lambda x: x[0])][-RULES:]


def refs_of(it, rows, data) -> list:
    """[(image, how it stands)]: the newest version he approved and the newest he turned down; with none approved, the
 last picture of this work that passed."""
    mine = [r for r in data["refs"] if it and r["matter"] == it["id"] and Path(r["image"]).exists()]
    out = [next(r for r in reversed(mine) if r["kind"] == k) for k in ("liked", "disliked") if any(r["kind"] == k for r in mine)]
    got = [(r["image"], r["kind"], r) for r in out]
    last = next((r for r in reversed(rows) if r["state"] == "pass" and Path(r["images"][0]).exists()), None)
    if last and not any(k == "liked" for _, k, _ in got):
        got.append((last["images"][0], "passed", {}))
    return got


def brief(d, row, data=None) -> dict:
    """{request, said, rules, refs, title, job}: all the judge gets for ROW, from what was known when it was registered."""
    cp, data = d.checkpoint, data or d.checkpoint.index()
    c, rows = data["cards"][row["card"]], [r for r in cp.rows_of(row["card"], data) if r["id"] != row["id"]]
    job, jobs, until = d.read_job(c["job"]), family(d, c), row["at"]
    it = matter_of(d, job)
    said, told = said_of(it, until), told_of(jobs, until)
    keep, n = [], 0
    for at, w in reversed(said):                    # the newest words always fit; they override the older ones
        n += len(w) + 20
        if n > SAID_CHARS:
            break
        keep.insert(0, f"- {at} \u300c{w}\u300d")
    rules = rules_for(d, "\n".join([w for _, w in said] + told + [(it or {}).get("title") or ""]), until)
    before = [cp.row_text(r) for r in rows if r.get("verdict") and not r["verdict"].get("carried")][-4:]
    return {"job": job, "it": it, "title": (it or {}).get("title") or " ".join((job.get("prompt") or "").split())[:60], "said": [w for _, w in said] + told, "his": [w for _, w in said],
            "rules": rules, "refs": refs_of(it, rows, data), "lines": {"said": keep, "task": told, "rules": [f"{r['id']}: {r['rule'][:260]}" for r in rules], "before": before}}


def request(b, row, new, refs, real, beside=()) -> str:
    none = i18n.t("prompts.looks.none")
    first = i18n.t("prompts.looks.system_pics", pics="\n".join(beside), made="\n".join(row.get("made") or []) or none) if beside else ""
    return first + i18n.t("prompts.looks.request", title=b["title"], project=b["job"].get("project"), stage=row["stage"], note=row.get("note") or none,
                  new="\n".join(new), sound=row.get("sound") or none, refs="\n".join(refs) or none, real="\n".join(real) or i18n.t("prompts.looks.no_real"),
                  **{k: "\n".join(v)[-TASK_CHARS if k == "task" else 0:] or none for k, v in b["lines"].items()})


def media():
    p = str(Path(__file__).resolve().parents[2] / "skills" / "daily-check")
    if p not in sys.path:
        sys.path.append(p)
    import media as m
    return m


def close(src, sub) -> list:
    """SRC whole, then its four quarters when the whole view shrinks what is on it (a 2578 px sheet of small screens)."""
    m = media()
    got = [str(p) for p in m.prepare_images(src, sub)]
    w, h = m.image_size(src)
    if len(got) > 1 or max(w, h) < 1.25 * m.MODEL_EDGE:
        return got
    cw, ch = int(w * 0.54), int(h * 0.54)
    for i, (x, y) in enumerate(((0, 0), (w - cw, 0), (0, h - ch), (w - cw, h - ch)), 1):
        dst = Path(sub) / f"quarter{i}.jpg"
        subprocess.run([m._tool("ffmpeg"), "-loglevel", "error", "-y", "-noautorotate", "-i", str(src), "-vf",
                        f"crop={cw}:{ch}:{x}:{y},scale='min(iw,{m.MODEL_EDGE})':-2", "-q:v", "2", "-frames:v", "1", str(dst)],
                       stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=120)
        got.append(str(dst))
    return got


def real_screens(tmp, store) -> list:
    """The lines naming our product's real pictures, put under TMP; the cut ones are kept in STORE."""
    m, out = media(), []
    for s in productshots.current():
        for kept in productshots.pieces(s, store / "real", m._tool("ffmpeg"), m.image_size):
            p = shutil.copyfile(kept, Path(tmp) / f"real-{Path(kept).name}")
            out.append(i18n.t("prompts.looks.real", path=p, shows=s["shows"], at=ledger.now_iso(s["at"])[:16].replace("T", " ")))
    return out


def look(d, row, data=None, ask=None) -> dict:
    """One call over ROW's pictures; {verdict..., secs, cost, tokens}. Raises on any failure."""
    b, t0, ask = brief(d, row, data), time.time(), ask or ask_default(d)
    asked = d.checkpoint.system_asked(row["card"])
    if asked and not row.get("system"):             # registered before he asked for it: no call, the pictures are owed
        why = i18n.t("prompts.checkpoint.system_missing", tool=d.checkpoint.tool())
        return {"verdict": "back", "said": "", "major": False, "summary": i18n.t("prompts.looks.no_system"), "checks": [], "system": [],
                "findings": [{"shown": i18n.t("prompts.looks.no_system"), "basis": "unseen", "quote": "", "fix": why, "must": True}]}
    with tempfile.TemporaryDirectory(prefix="tenthlegion-look-") as tmp:
        def put(src, label, crops):
            sub = Path(tmp) / label
            sub.mkdir()
            return close(src, sub) if crops else [str(p) for p in media().prepare_images(src, sub)[:1]]
        views, whole, new = row.get("views") or [], len(row["images"]), []
        for i, x in enumerate(row["images"]):
            say = views[i] if i < len(views) else ""
            got = put(x, f"new{i + 1}", not say and len(new) + 5 + whole - i - 1 <= MAX_NEW)
            new += [got[0] + (f" = {say}" if say else "")] + [i18n.t("prompts.looks.close", path=p, n=i + 1) for p in got[1:]]
        refs = [i18n.t("prompts.looks." + k, path=put(x, f"ref{i}", False)[0], at=(r.get("at") or "")[:16].replace("T", " "), words=r.get("words") or "")
                for i, (x, k, r) in enumerate(b["refs"], 1)]
        beside = []
        for i, x in enumerate(row["system"] if asked else (), 1):
            got = put(x, f"system{i}", True)
            beside += [got[0]] + [i18n.t("prompts.looks.close", path=p, n=f"system{i}") for p in got[1:]]
        about = "\n".join([b["title"], row.get("note") or "", *b["said"]])
        real = real_screens(tmp, d.checkpoint.store()) if productshots.named(about) else []
        system = i18n.t("prompts.looks.system") + (i18n.t("prompts.looks.system_like") if asked else "")
        call = lambda: ask(system, request(b, row, new, refs, real, beside), schema_for(asked), tmp, len(new) + len(refs) + len(real) + len(beside))     # noqa: E731
        out, use = call()
        if out.get("product_ui") and not real and (real := real_screens(tmp, d.checkpoint.store())):
            out, more = call()
            use = {"cost": round(use["cost"] + more["cost"], 4), "turns": use["turns"] + more["turns"], "tokens": {k: v + more["tokens"][k] for k, v in use["tokens"].items()}}
    return dict(settle(out, b, row["stage"], bool(real), asked), real=len(real), secs=round(time.time() - t0, 1), **use)


def ask_default(d):
    """A read-only Opus call: only Read, no MCP, no CLAUDE.md, no memory, no session kept."""
    def ask(system, text, schema, cwd, images):
        env = {k: v for k, v in os.environ.items() if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "DISPATCH_JOB")}
        env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
        r = subprocess.run([d.supervise.judge_bin(d.claude_bin()), "-p", text, "--effort", "medium", "--model", MODEL, "--tools", "Read", "--allowedTools=Read", "--max-turns",
                            str(4 + images), "--strict-mcp-config", "--system-prompt", system, "--no-session-persistence", "--disable-slash-commands",
                            "--output-format", "json", "--json-schema", json.dumps(schema)],
                           cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_S)
        data = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        if r.returncode or data.get("is_error") or not (data.get("structured_output") or data.get("result")):
            raise RuntimeError(str(data.get("result") or r.stderr or "no answer")[:200])
        res = data.get("result") or ""
        out = data.get("structured_output") or json.loads(res[res.find("{"):res.rfind("}") + 1])
        u = data.get("usage") or {}
        tokens.note("overseer", u, MODEL)
        return out, {"cost": round(data.get("total_cost_usd") or 0, 4), "turns": data.get("num_turns"), "tokens": {
            "in": u.get("input_tokens", 0), "cache_write": u.get("cache_creation_input_tokens", 0), "cache_read": u.get("cache_read_input_tokens", 0),
            "out": u.get("output_tokens", 0)}}
    return ask


def listed(out, stage, real) -> tuple:
    """(the fixed list as answered, the findings it makes binding). An item left out, or our interface judged without the
 real one beside it, counts as not seen."""
    got = {c.get("item"): {k: str(c.get(k) or "") for k in ("item", "state", "seen", "where", "fix")} for c in out.get("checks") or []}
    checks = [got.get(i) or {"item": i, "state": "unclear", "seen": i18n.t("prompts.looks.unanswered"), "where": "", "fix": ""} for i in CHECKS]
    if out.get("product_ui") and checks[0]["state"] in ("ok", "na"):
        checks[0].update({} if real and checks[0]["state"] == "ok" else {"state": "unclear", "seen": checks[0]["seen"] or i18n.t("prompts.looks.no_real")})
    must = [{"shown": " ".join(x for x in (c["where"], c["seen"]) if x), "basis": "check", "quote": c["item"], "fix": c["fix"], "must": True}
            for c in checks if c["state"] == "bad" and (stage != "draft" or c["item"] in CORE)]
    blind = [c for c in checks if c["state"] == "unclear" and stage != "draft" and (c["item"] not in MOVING or stage == "final")]
    if blind:
        must.append({"shown": "; ".join(f"{name_of(c['item'])}: {c['seen']}" for c in blind), "basis": "unseen", "quote": "",
                     "fix": i18n.t("prompts.looks.show_it"), "must": True})
    return checks, must


def compared(out, his, stage) -> tuple:
    """(ours beside the system's own as answered, the findings it makes binding), the whole impression first. A part that
 differs stands only when KEPT quotes HIS own words; one left out was not compared."""
    got, words, rows, must = {p.get("part"): p for p in out.get("system") or []}, ledger.norm("\n".join(his)), [], []
    for part in PARTS:
        p = {k: str((got.get(part) or {}).get(k) or "") for k in ("ours", "theirs", "where", "state", "kept", "fix")}
        q = ledger.norm(p["kept"])
        seen = i18n.t("prompts.looks.beside", ours=p["ours"], theirs=p["theirs"]) if p["ours"] and p["theirs"] else ""
        state = {"same": "ok", "differs": "ok" if len(q) >= QUOTE_MIN and q in words else "bad"}.get(p["state"], "unclear") if seen else "unclear"
        rows.append({"item": part, "state": state, "seen": seen or i18n.t("prompts.looks.unanswered"), "where": p["where"], "fix": p["fix"]})
        if state != "ok" and (stage != "draft" or part != PARTS[-1]):
            must.append({"shown": " ".join(x for x in (p["where"], rows[-1]["seen"]) if x), "basis": "system", "quote": part,
                         "fix": p["fix"] or i18n.t("prompts.looks.show_it"), "must": True})
    return rows, must


def settle(out, b, stage="draft", real=False, asked=False) -> dict:
    """Rule 2: a finding is binding only on a ground that exists; `back` without one becomes a pass with remarks."""
    if out.get("verdict") not in ("pass", "back"):
        raise RuntimeError("no verdict")
    words, ids = ledger.norm("\n".join(b["said"])), {r["id"] for r in b["rules"]}
    checks, must = listed(out, stage, real)
    beside, unlike = compared(out, b["his"], stage) if asked else ([], [])
    must, found = unlike + must, []
    for f in (out.get("findings") or [])[:6]:
        q = ledger.norm(f.get("quote"))
        ok = {"his": len(q) >= QUOTE_MIN and q in words, "rule": str(f.get("quote") or "").strip() in ids,
              "approved": any(k == "liked" for _, k, _ in b["refs"])}.get(f.get("basis"), False)
        found.append(dict({k: f.get(k) or "" for k in ("shown", "basis", "quote", "fix")}, must=bool(f.get("must")) and ok))
    his = out["verdict"] == "back" and any(f["must"] for f in found)
    summary = out.get("summary") or ""
    if must and out["verdict"] == "pass":           # its own sentence says the work holds; the list says it does not
        summary = i18n.t("prompts.looks.by_list", items=i18n.t("prompts.looks.sep").join(name_of(f["quote"]) if f["quote"] else i18n.t("prompts.looks.basis_unseen") for f in must))
    return {"verdict": "back" if his or must else "pass", "said": out["verdict"], "major": (his or any(f["quote"] for f in must)) and bool(out.get("major")),
            "summary": summary, "findings": must + found, "checks": checks, "system": beside}


def name_of(item) -> str:
    return i18n.t("prompts.looks.check_" + item)


# ---------------------------------------------------------------- the round

def reason(f) -> str:
    return i18n.t("prompts.looks.basis_" + f["basis"], quote=name_of(f["quote"]) if f["basis"] in ("check", "system") else f["quote"])


def back_text(cp, row) -> str:
    v = row["verdict"]
    must = [f for f in v["findings"] if f["must"]]
    return i18n.t("prompts.looks.back", id=row["id"], stage=cp.name(row["stage"]), step=row["stage"], summary=v["summary"], tool=cp.tool(),
                  items="\n".join(i18n.t("prompts.looks.item", i=i, shown=f["shown"].rstrip("\u3002. "), basis=reason(f), fix=f["fix"].rstrip("\u3002. ")) for i, f in enumerate(must, 1)))


def clock(ts) -> str:
    at = datetime.fromtimestamp(ts, localtz.zone())
    return f"{at:%H:%M} {localtz.abbr(at)}"


def piece(d, row) -> bool:
    """A finished piece, or one he was promised by a time."""
    return row["stage"] == d.checkpoint.STAGES[-1] or bool(row.get("promised"))


def take(d, row, now):
    """Today's allowance for ROW: True, or "cap" the first time its share is used up, False after that. One registration
 is charged once, however often its look is cut off or fails (30 looks had used up 60 on 2026-12-17)."""
    day, final = ledger.now_iso(now)[:10], piece(d, row)
    pool, cap, told = ("finals", FINAL_CAP, "told_final") if final else ("looks", DAY_CAP, "told")

    def go(x):
        t = x["days"].setdefault(day, {"looks": 0, "told": False})
        for old in sorted(x["days"])[:-31]:
            x["days"].pop(old)
        if row["id"] in t.setdefault("ids", []):
            return True
        if t.setdefault(pool, 0) < cap:
            t[pool] += 1
            t["ids"].append(row["id"])
            return True
        first, t[told] = not t.get(told), True
        return "cap" if first else False
    return d.checkpoint.edit(go)


def own_look(d, row, now, run=None) -> list:
    """No look left today for a finished piece: AI Legion's main agent opens it and writes the verdict (cli.py judged)."""
    own = row.get("own") or {"n": 0, "next": 0}
    if own["n"] >= OWN_TRIES or now < own["next"]:
        return []
    cp, b = d.checkpoint, brief(d, row)
    cp.edit(lambda x: [r.update(own={"n": own["n"] + 1, "next": now + OWN_S}) for r in x["rows"] if r["id"] == row["id"]] and None)
    step = i18n.t("prompts.looks.own", id=row["id"], title=b["title"], note=row.get("note") or "", images="\n".join(row["images"] + row["src"]),
                  said="\n".join(b["lines"]["said"][-12:]), tool=f"python3 {Path(__file__).with_name('cli.py')} judged {row['id']}") + (
        i18n.t("prompts.looks.own_system", pics="\n".join(row.get("system") or []), parts=" ".join(PARTS)) if cp.system_asked(row["card"]) else "")
    promises.SPAWN(lambda: (run or d.run_duty)({"job": b["job"]["id"], "project": b["job"].get("project"), "step": step}))
    return [] if own["n"] else [(b["job"].get("origin"), i18n.t("server.looks.cap_final", title=b["title"], id=row["id"], n=FINAL_CAP))]


def judged(d, cid, verdict, why, same=()) -> dict:
    """The verdict AI Legion itself reached on registration CID; one sent back goes to the agent as always. SAME: the parts
 found like the system's own, all of them needed to pass work that was asked to look so."""
    cp = d.checkpoint

    def go(x):
        r = next((r for r in x["rows"] if r["id"] == cid), None)
        if r is None or r["state"] != cp.PENDING:
            raise ledger.LedgerError(f"{cid} is not waiting for a look")
        if verdict == "pass" and cp.system_asked(r["card"], x) and not (r.get("system") and set(PARTS) <= set(same)):
            raise ledger.LedgerError(f"asked to look like the system's own: compare the side-by-side first, then --same {' '.join(PARTS)}")
        f = {"shown": why, "basis": "unseen", "quote": "", "fix": why, "must": True}
        r.update(state=cp.PASS if verdict == "pass" else cp.BACK, judged=cp.iso(),
                 verdict={"verdict": verdict, "said": verdict, "major": False, "summary": why, "findings": [f] if verdict == "back" else [], "checks": [], "by": "tenthlegion"})
        x["cards"][r["card"]].update(since=time.time(), asked=0)
        return dict(r)
    if len(why.strip()) < 6:
        raise ledger.LedgerError("say what was seen")
    row = cp.edit(go)
    job = d.read_job(cp.index()["cards"][row["card"]]["job"])
    if verdict == "back" and (job["status"] in d.LIVE or job["status"] == "done"):
        d.follow(job["id"], i18n.t("prompts.looks.back", id=row["id"], stage=cp.name(row["stage"]), step=row["stage"], summary=why, tool=cp.tool(), items=""))
    return row


def judge(d, row, ask, now) -> list:
    """Look at one pending ROW, write the verdict, send back; the lines for him."""
    cp = d.checkpoint

    def put(**kw):
        def go(x):
            r = next((r for r in x["rows"] if r["id"] == row["id"]), None)
            if r is None or r["state"] != cp.PENDING:      # replaced by a newer picture meanwhile
                return None
            r.update(kw)
            return dict(r)
        return cp.edit(go)
    try:
        v = look(d, row, ask=ask)
    except Exception as e:                          # noqa: BLE001 quota, network, a picture gone: it stays shut and is tried again
        n = row["tries"] + 1
        put(tries=n, next=now + RETRY_S[min(n, len(RETRY_S) - 1)], error=f"{type(e).__name__}: {e}"[:200])
        if n == TELL_TRIES:
            b = brief(d, row)
            return [(b["job"].get("origin"), i18n.t("server.looks.broken", title=b["title"], stage=cp.name(row["stage"]), n=n, why=str(e)[:60]))]
        return []
    got = put(state=cp.BACK if v["verdict"] == "back" else cp.PASS, verdict=v, judged=cp.iso())
    if not got:
        return []
    k = row["card"]

    def again(x):                                   # the clock of the next pictures starts with the verdict
        x["cards"][k].update(since=now, frozen=frozen(d, d.read_job(x["cards"][k]["job"]), now), asked=0)
        return sum(r["state"] == cp.BACK and r["stage"] == row["stage"] for r in cp.rows_of(k, x))
    backs = cp.edit(again)
    if v["verdict"] == "pass":
        return []
    job = d.read_job(cp.index()["cards"][k]["job"])
    if job["status"] in d.LIVE or job["status"] == "done":
        d.follow(job["id"], back_text(cp, got))
    title = brief(d, row)["title"]
    if backs == TELL_BACKS:
        return [(job.get("origin"), i18n.t("server.looks.again", title=title, stage=cp.name(row["stage"]), n=backs, summary=v["summary"]))]
    return [(job.get("origin"), i18n.t("server.looks.major", title=title, stage=cp.name(row["stage"]), summary=v["summary"]))] if v["major"] else []


def frozen(d, job, now) -> float:
    return d.governor.frozen_secs(job, now)


def chase(d, k, c, now) -> list:
    """A stage about to pass its time: two reminders to the agent, then one line to him; an agent's own later time, one
 line. Neither is said of a stage he has already (promises.has)."""
    cp, job = d.checkpoint, d.read_job(c["job"])
    title = lambda: brief_title(d, job)             # noqa: E731
    out, moved = [], c.get("moved")
    if moved:                                       # the time it stood frozen before the new time was named is no lateness, and is used up by it
        stood = frozen(d, job, now)
        mins = int((moved["to"] - moved.get("was", moved["to"] - moved["min"] * 60) - max(0.0, stood - c.get("frozen", 0.0))) // 60)
        cp.edit(lambda x: (x["cards"][k].pop("moved", None), x["cards"][k].update(frozen=stood)))
        c = dict(c, frozen=stood)
        if mins >= SLIP_MIN and not cp.passed(k, moved["stage"]) and not promises.has(d, job, moved["stage"]):
            out.append((job.get("origin"), i18n.t("server.looks.moved", title=title(), stage=cp.name(moved["stage"]), at=clock(moved["to"]), min=mins, why=moved["why"])))
    if job["status"] != "running" or job.get("paused"):
        return out
    asked = c.get("asked") or 0
    ahead = 0 if asked else EARLY_S
    over = cp.late(k, c, frozen(d, job, now), now + ahead)
    if over <= asked * NUDGE_S or asked > 2:
        return out
    s = cp.stage_now(k)
    at = clock(now + ahead - over)
    cp.edit(lambda x: x["cards"][k].update(asked=asked + 1))
    if asked < 2:
        d.follow(job["id"], i18n.t("prompts.looks.late", stage=cp.name(s), step=s, at=at, tool=cp.tool()))
    elif not promises.covers(d, job) and not promises.has(d, job, s):
        out.append((job.get("origin"), i18n.t("server.looks.silent", title=title(), stage=cp.name(s), at=at)))
    return out


def brief_title(d, job) -> str:
    it = matter_of(d, job)
    return (it or {}).get("title") or " ".join((job.get("prompt") or "").split())[:60]


def tick(d, ask=None, now=None) -> list:
    """One round; returns [(origin, chat line)]. No pending row: no model call."""
    if not enabled() or not d.checkpoint.mark():
        return []
    out, data = [], d.checkpoint.index()
    waiting = [r for r in data["rows"] if r["state"] == d.checkpoint.PENDING]
    for row in sorted(waiting, key=lambda r: not piece(d, r)):      # what he waits for goes first
        t = now or time.time()
        if t < row.get("next", 0):
            continue
        try:
            room = take(d, row, t)
            if room is True:
                out += judge(d, row, ask, t)
            elif piece(d, row):
                out += own_look(d, row, t)
            elif room:
                out.append((brief(d, row)["job"].get("origin"), i18n.t("server.looks.cap", n=DAY_CAP, title=brief(d, row)["title"], id=row["id"])))
        except Exception as e:                      # noqa: BLE001 one work never stops the others
            print(f"looks: {row['id']} {type(e).__name__}: {e}", file=sys.stderr)
    for k, c in d.checkpoint.index()["cards"].items():
        try:
            out += chase(d, k, c, now or time.time()) if not c.get("off") else []
        except Exception as e:                      # noqa: BLE001
            print(f"looks: {k} {type(e).__name__}: {e}", file=sys.stderr)
    return aloud(d, out, now or time.time())


def aloud(d, out, now) -> list:
    """OUT now, or kept on disk for his waking hours / until his interview is over; the send-back itself never waits."""
    talk = keeper.speaking(now)
    if not out and not (talk and d.checkpoint.index()["lines"]):
        return []

    def go(x):
        x["lines"] += [list(line) for line in out]
        if not talk:
            return []
        said, x["lines"] = x["lines"], []
        return [tuple(line) for line in said]
    return d.checkpoint.edit(go)


# ---------------------------------------------------------------- the version he approved, and what it costs

def keep_ref(d, mid, image, kind, words) -> dict:
    """Remember IMAGE as a version he approved / turned down, on words of his that stand in matter MID."""
    it, src = ledger.load(mid), Path(image).expanduser()
    hit = next((s for s in reversed(it["said"]) if len(ledger.norm(words)) >= 4 and ledger.norm(words) in ledger.norm(s["words"])), None)
    if not hit:
        raise ledger.LedgerError(f"these words are not among what he said about {mid}; add the message first (`more {mid} --msg ID`)")
    if not src.is_file() or not d.checkpoint.is_image(src):
        raise ledger.LedgerError(f"not a PNG / JPEG / WebP picture: {src}")
    folder = d.checkpoint.store() / "refs"
    folder.mkdir(parents=True, exist_ok=True)

    def go(x):
        dst = folder / f"{mid}-{kind}-{len(x['refs']) + 1}{src.suffix.lower()}"
        shutil.copyfile(src, dst)
        x["refs"].append({"matter": mid, "image": str(dst), "kind": kind, "words": words, "at": hit["at"]})
        return x["refs"][-1]
    return d.checkpoint.edit(go)


def stats(d, days=7) -> str:
    """Looks a day, their tokens and cost, from the rows themselves."""
    by = {}
    for r in d.checkpoint.index()["rows"]:
        v = r.get("verdict") or {}
        if not v.get("tokens"):
            continue
        t = by.setdefault(r["at"][:10], {"n": 0, "back": 0, "ctx": 0, "out": 0, "cost": 0.0, "secs": 0.0})
        t["n"] += 1
        t["back"] += v["verdict"] == "back"
        t["ctx"] += sum(v["tokens"][k] for k in ("in", "cache_write", "cache_read"))
        t["out"] += v["tokens"]["out"]
        t["cost"] += v.get("cost") or 0
        t["secs"] += v["secs"]
    return "\n".join(f"{day}: {t['n']} looks, {t['back']} sent back, {t['ctx'] // t['n']} tokens read and {t['out'] // t['n']} written per look, "
                     f"{t['secs'] / t['n']:.0f} s each, ${t['cost']:.2f}" for day, t in sorted(by.items())[-days:]) or "no looks yet"
