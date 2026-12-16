#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Multi-item matters: one checklist per affair such as a background check, onboarding papers or a visa,
drawn from every message that asked for something (SMS, mail, WeChat) and from pages read back, each item with its
source, ticked off only with a proof that donecheck.py verified.

A multi-step check was reported to the user as fully done: an SMS had asked for an authorization,
then sent an info-collection link, and that page listed one more task, a record lookup. Nothing held the three as one
list, so the unverified read-back of the collection page closed the whole matter; a later SMS about the
deadline found it still open.

1. A matter is named by its organisation and kind (org + background check); find(text) knows it by both, the organisation also by
 abbreviation (short organisation name ~ full name) and the kind by alias (short form ~ "background check").
2. Items are canonical task names (VOCAB: authorisation, info collection, record lookup, ...), each with every source that asked for it.
3. sync(name) reads the sources (readers injectable for tests) at most every SYNC_MIN minutes.
4. tick(name, key, proof) is called only by donecheck after the proof passed; open_items is what is still unverified.
CLI: matters.py list | show NAME | new NAME --org ORG --kind KIND | sync NAME | add NAME ITEM --source TEXT
Python 3.9 compatible (imported by the Tenth Legion service through donecheck.py).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 interface language (core/i18n.py)

ROOT = Path(__file__).resolve().parents[2]
STORE = Path(os.environ.get("TENTHLEGION_MATTERS") or jvhome.own_state("matters.json"))
SYNC_MIN = 10
LOOKBACK_DAYS = 30

KINDS = {
    i18n.t("server.matters.kind_bgcheck"): i18n.pattern("patterns.matters.kind_bgcheck"),
    i18n.t("server.matters.kind_onboard"): i18n.pattern("patterns.matters.kind_onboard"),
    i18n.t("server.matters.kind_visa"): i18n.pattern("patterns.matters.kind_visa"),
    i18n.t("server.matters.kind_offer"): i18n.pattern("patterns.matters.kind_offer"),
    i18n.t("server.matters.kind_reimburse"): i18n.pattern("patterns.matters.kind_reimburse"),
}
KIND_ANY = re.compile("|".join(f"(?:{p})" for p in KINDS.values()), re.I)
# Canonical task names; first match wins, so the more specific come first.
VOCAB = [
    (i18n.t("server.matters.item_medical_ins"), i18n.pattern("patterns.matters.item_medical_ins")),
    (i18n.t("server.matters.item_social_sec"), i18n.pattern("patterns.matters.item_social_sec")),
    (i18n.t("server.matters.item_directorship"), i18n.pattern("patterns.matters.item_directorship")),
    (i18n.t("server.matters.item_esign"), i18n.pattern("patterns.matters.item_esign")),
    (i18n.t("server.matters.item_info"), i18n.pattern("patterns.matters.item_info")),
    (i18n.t("server.matters.item_auth"), i18n.pattern("patterns.matters.item_auth")),
    (i18n.t("server.matters.item_degree"), i18n.pattern("patterns.matters.item_degree")),
    (i18n.t("server.matters.item_medical"), i18n.pattern("patterns.matters.item_medical")),
    (i18n.t("server.matters.item_no_crime"), i18n.pattern("patterns.matters.item_no_crime")),
    (i18n.t("server.matters.item_credit"), i18n.pattern("patterns.matters.item_credit")),
    (i18n.t("server.matters.item_leaving"), i18n.pattern("patterns.matters.item_leaving")),
    (i18n.t("server.matters.item_bank_card"), i18n.pattern("patterns.matters.item_bank_card")),
    (i18n.t("server.matters.item_passport"), i18n.pattern("patterns.matters.item_passport")),
    (i18n.t("server.matters.item_photo"), i18n.pattern("patterns.matters.item_photo")),
    (i18n.t("server.matters.item_funds"), i18n.pattern("patterns.matters.item_funds")),
    (i18n.t("server.matters.item_employment"), i18n.pattern("patterns.matters.item_employment")),
    (i18n.t("server.matters.item_itinerary"), i18n.pattern("patterns.matters.item_itinerary")),
]
VOCAB_RE = [(k, re.compile(p, re.I)) for k, p in VOCAB]
ORG_BEFORE = re.compile(r"([\u4e00-\u9fff]{2,4}?)(?:" + i18n.pattern("patterns.matters.org_suffix") + r")?(?:"
                        + i18n.pattern("patterns.matters.org_of") + r")?(" + "|".join(KINDS.values()) + ")", re.I)
NOT_ORG = re.compile(i18n.pattern("patterns.matters.not_org"))


def now_ts() -> float:
    return time.time()


@contextmanager
def locked():
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(str(STORE) + ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load() -> dict:
    try:
        st = json.loads(STORE.read_text(encoding="utf-8"))
        return st if isinstance(st.get("matters"), dict) else {"matters": {}}
    except (OSError, ValueError):
        return {"matters": {}}


def save(st):
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def item_keys(text) -> list:
    """Canonical task names TEXT asks for or names, in order, once each."""
    out = []
    for k, p in VOCAB_RE:
        if p.search(text or "") and k not in out:
            out.append(k)
    return out


ASK = re.compile(i18n.pattern("patterns.matters.ask"))


def asked_keys(text) -> list:
    """Task names only from sentences that ask for something (a notice's background lines name no task)."""
    return item_keys("\n".join(s for s in re.split(r"[\u3002\uff01\uff1f!?\n\uff1b;]+", text or "") if ASK.search(s)))


def abbr_re(org) -> re.Pattern:
    """An organisation's abbreviation also matches its full name: the abbreviation's characters in order, at most 4 apart."""
    return re.compile(".{0,4}".join(re.escape(c) for c in org))


def kind_of(text) -> str:
    for k, p in KINDS.items():
        if re.search(p, text or "", re.I):
            return k
    return ""


def names(m, text) -> bool:
    """TEXT is about matter M: its organisation (or abbreviation) and its kind both appear."""
    text = text or ""
    return bool(re.search(KINDS.get(m["kind"], re.escape(m["kind"])), text, re.I)) and any(
        o in text or abbr_re(o).search(text) for o in m.get("orgs") or [])


def find(text, st=None) -> list:
    """Matters TEXT is about."""
    st = st or load()
    return [m for m in st["matters"].values() if names(m, text)]


def guess(text) -> tuple:
    """(org, kind) of a matter TEXT names as "<org> background check" (short or full org name), else ("", "")."""
    for m in ORG_BEFORE.finditer(text or ""):
        org = m.group(1)
        if not NOT_ORG.search(org) and not KIND_ANY.search(org):
            return org, kind_of(m.group(2))
    return "", ""


def create(name, org, kind, st=None) -> dict:
    st = st if st is not None else load()
    m = st["matters"].get(name) or {"name": name, "orgs": [org], "kind": kind, "created": now_ts(),
                                     "synced": 0, "items": {}}
    if org not in m["orgs"]:
        m["orgs"].append(org)
    st["matters"][name] = m
    return m


def ensure(text, readers=None) -> list:
    """Matters TEXT is about; one it names but the store lacks is created and synced from the sources."""
    with locked():
        st = load()
        hits = find(text, st)
        if not hits:
            org, kind = guess(text)
            if org and kind:
                hits = [create(org + kind, org, kind, st)]
                save(st)
    return [sync(m["name"], readers=readers) or m for m in hits]


def add_item(m, key, source):
    it = m["items"].setdefault(key, {"name": key, "sources": [], "status": "open"})
    tag = f"{source.get('via')}|{source.get('at')}|{(source.get('text') or '')[:40]}"
    if tag not in {f"{s.get('via')}|{s.get('at')}|{(s.get('text') or '')[:40]}" for s in it["sources"]}:
        it["sources"].append(source)
    return it


def absorb(m, msgs) -> list:
    """Add the items each message in MSGS asks for; returns new item keys."""
    new = []
    for s in msgs:
        if not names(m, s.get("text") or "") and not s.get("trusted"):
            continue
        for k in asked_keys(s.get("text") or ""):
            if k not in m["items"]:
                new.append(k)
            add_item(m, k, {k2: v for k2, v in s.items() if k2 != "trusted"})
    return new


def sync(name, readers=None, force=False) -> dict:
    """Read every source for messages on this matter and add the items they ask for (throttled)."""
    with locked():
        st = load()
        m = st["matters"].get(name)
        if not m:
            return {}
        if (not force and now_ts() - (m.get("synced") or 0) < SYNC_MIN * 60) or readers == []:
            return m                    # readers=[]: the caller (a chat reply) must not wait on the sources
        since = min(m.get("created") or now_ts(), now_ts()) - LOOKBACK_DAYS * 86400
        msgs = []
        for read in (readers if readers is not None else READERS):
            try:
                msgs += read(m, since)
            except Exception:                   # noqa: BLE001 a source that cannot be read: the others still count
                continue
        absorb(m, msgs)
        m["synced"] = now_ts()
        save(st)
        return m


def note_page(name, keys, source) -> list:
    """Items a page read back lists (e.g. a task list showing a record lookup) join the matter with the page as source."""
    with locked():
        st = load()
        m = st["matters"].get(name)
        if not m:
            return []
        new = [k for k in keys if k not in m["items"]]
        for k in keys:
            add_item(m, k, source)
        save(st)
        return new


def tick(name, key, proof, by="", why="") -> bool:
    """Item KEY verified by PROOF (donecheck passed it). False when the matter / item is unknown."""
    with locked():
        st = load()
        m = st["matters"].get(name)
        if not m or key not in m["items"]:
            return False
        m["items"][key].update(status="verified", proof=str(proof), by=by, why=why, verified_at=now_ts())
        save(st)
    try:        # the reminder check (remindcheck.py) reads which reminders this ends
        import remindcheck
        remindcheck.note("matter", i18n.t("server.matters.verified", name=name, v2=key, why=why or proof), f"matters.py {name}")
    except Exception:
        pass
    return True


def open_items(m) -> list:
    return [it for it in (m.get("items") or {}).values() if it.get("status") != "verified"]


def source_line(it) -> str:
    s = (it.get("sources") or [{}])[0]
    return f"{s.get('via') or '?'} {s.get('when') or ''} {s.get('from') or ''}".strip()


# ---------------------------------------------------------------- sources (read-only)

def _fmt(ts) -> str:
    """An epoch on the user's wall clock, labelled."""
    sys.path.insert(0, str(ROOT / "tenthlegion"))
    from core import localtz
    dt = datetime.fromtimestamp(ts, localtz.zone())
    return f"{dt.strftime('%m/%d %H:%M')} {localtz.abbr(dt)}"


def read_sms(m, since) -> list:
    """Service SMS (signed with a bracketed sender tag) in Messages' chat.db naming the matter's kind."""
    db = Path.home() / "Library" / "Messages" / "chat.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    try:
        apple = since - 978307200
        rows = con.execute("select m.date, h.id, m.text from message m left join handle h on m.handle_id=h.ROWID "
                           "where m.is_from_me=0 and m.text like '%\u3010%' and m.date > ?", (int(apple * 1e9),)).fetchall()
    finally:
        con.close()
    out = []
    for date, who, text in rows:
        if text and KIND_ANY.search(text):
            ts = date / 1e9 + 978307200
            out.append({"via": i18n.t("server.matters.via_sms"), "at": ts, "when": _fmt(ts), "from": who or "", "text": text[:400]})
    return out


def read_mail(m, since) -> list:
    sys.path.insert(0, str(ROOT / "skills" / "daily-check"))
    import mail_recent
    from core import localtz
    path = mail_recent.index_path()
    if not path:
        return []
    hours = max(1.0, (now_ts() - since) / 3600)
    out = []
    pat = "|".join(KINDS.values()) + "|" + "|".join(m.get("orgs") or [])
    rows, _ = mail_recent.list_recent(path, hours, pat, False, True)
    mail_recent.describe_attachments = lambda items: ([i18n.t("server.matters.unparsed", n=n) for n, _ in items], 0.0)   # no model calls
    for row in rows[:15]:
        rid = row.split(" | ")[0].strip()
        if not rid.isdigit():
            continue
        body = mail_recent.body(int(rid), 2500) or ""
        out.append({"via": i18n.t("server.matters.via_mail"), "at": 0, "when": (row.split(" | ")[1] + " " + localtz.STORE_ABBR if " | " in row else ""), "from": f"mail#{rid}",
                    "text": (row + "\n" + body)[:2500]})
    return out


def read_wechat(m, since) -> list:
    sys.path.insert(0, str(ROOT / "skills" / "daily-check"))
    try:      # the chat-app readers are optional (not every install has them): no reader, no items from it
        import wechat_images
        import wechat_text
    except ImportError:
        return []
    span = f"{datetime.fromtimestamp(since).date()}~{(datetime.now() + timedelta(days=1)).date()}"
    stamp = datetime.fromtimestamp(since).isoformat()[:19]
    out = []
    sessions = (wechat_images.api("/api/v1/session", format="json", limit=60) or {}).get("items", [])
    for s in [s for s in sessions if (s.get("nTime") or "") >= stamp][:25]:
        kw = m["kind"]
        talker = s.get("userName")
        peer = wechat_text.peer_names(wechat_images.api, talker)
        for msg in wechat_text.fetch(wechat_images.api, talker, span, keyword=kw):
            text = wechat_text.body(msg)
            q = wechat_text.quote(msg, talker, peer=peer)
            text = f"{text}\n{q}" if text and q else text
            if text and not msg.get("isSelf"):
                out.append({"via": i18n.t("server.matters.via_wechat"), "at": 0, "when": (msg.get("time") or "")[5:16].replace("T", " "),
                            "from": s.get("remark") or s.get("nickName") or s.get("userName"), "text": text[:400]})
    return out


# Benchmarks set TENTHLEGION_MATTERS_READERS=none (tests/run.py): they never read his real messages.
READERS = [] if os.environ.get("TENTHLEGION_MATTERS_READERS") == "none" else [read_sms, read_mail, read_wechat]


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "list":
        for m in load()["matters"].values():
            left = open_items(m)
            print(i18n.t("server.matters.list", name=m['name'], len=len(m['items']), len2=len(left)) + i18n.t("server.matters.join").join(i["name"] for i in left))
        return 0
    if cmd in ("show", "sync") and rest:
        m = sync(rest[0], force=True) if cmd == "sync" else load()["matters"].get(rest[0])
        if not m:
            print("no such matter")
            return 2
        for it in m["items"].values():
            mark = "✅" if it.get("status") == "verified" else "☐"
            print(i18n.t("server.matters.item", mark=mark, name=it['name'], source_line=source_line(it)) + (i18n.t("server.matters.proof", proof=it.get('proof')) if it.get("proof") else ""))
        return 0
    if cmd == "new" and rest and "--org" in rest and "--kind" in rest:
        with locked():
            st = load()
            create(rest[0], rest[rest.index("--org") + 1], rest[rest.index("--kind") + 1], st)
            save(st)
        sync(rest[0], force=True)
        return main(["show", rest[0]])
    if cmd == "add" and len(rest) >= 2:
        src = rest[rest.index("--source") + 1] if "--source" in rest else i18n.t("server.matters.manual")
        with locked():
            st = load()
            m = st["matters"].get(rest[0])
            if not m:
                print("no such matter")
                return 2
            add_item(m, rest[1], {"via": i18n.t("server.matters.manual"), "at": now_ts(), "when": _fmt(now_ts()), "from": "", "text": src})
            save(st)
        return main(["show", rest[0]])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
