"""The demo's web page and API: the real front end over invented data (sample.json) and fixed answers.

Standalone on purpose: it imports nothing that can reach a model, a project, a note, a message or a file of the user.
Every session (one per paired device) has its own copy of the sample, in memory only; nothing typed is written down.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import sys
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parent.parent
for _p in ("web", "vendor", ""):
    if str(TENTHLEGION / _p) not in sys.path:
        sys.path.insert(0, str(TENTHLEGION / _p) if _p else str(TENTHLEGION))
from core import localtz  # noqa: E402
import webindex  # noqa: E402

from aiohttp import web  # noqa: E402

STATIC = TENTHLEGION / "web" / "static"
SAMPLE = json.loads((Path(__file__).parent / "sample.json").read_text(encoding="utf-8"))
COOKIE = "jv_session"
API_VERSION = 1                 # the same contract as web/server.py API_VERSION
AI_SERVICE = "Prepared demo answers, no AI service"
NOT_HERE = "Not part of the demo."
TEXT_MAX, ITEMS_MAX, CONVS_MAX, TALKS_MAX, JOBS_MAX = 2000, 120, 8, 60, 12
TICK_S = 1.0
TTY = {"cols": 92, "rows": 18}


def stamp(t: float) -> str:
    return datetime.fromtimestamp(t, localtz.STORE).strftime("%Y-%m-%dT%H:%M:%S")


class Job:
    """One sample agent: what it shows is a function of the seconds since it began (and of the answer it was given)."""

    def __init__(self, key: str, now: float, n: int = 0, conv: str = "home"):
        self.key, self.spec, self.t0, self.conv = key, SAMPLE["jobs"][key], now, conv
        self.seq = self.spec["seq"] + n
        self.id = f"J{datetime.fromtimestamp(now - self.spec['ago'], localtz.STORE):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        self.answer = self.answered = None
        self.told = bool((self.spec.get("end") or {}).get("quiet"))

    @property
    def end(self):
        return self.spec.get("end") or (self.spec[self.answer] if self.answer else None)

    def ended(self, now):
        at = (self.answered or self.t0) + self.end["after"] if self.end else None
        return at if at is not None and at <= now else None

    def stage(self, now) -> int:
        return max(i for i, s in enumerate(self.spec["stages"]) if s["at"] <= max(0, now - self.t0))

    def version(self, now):
        return self.stage(now), self.answer, bool(self.ended(now))

    def steps(self, now) -> list:
        out, who = [], f"{self.spec['project']} · agent {self.seq}"
        done = self.ended(now) or self.answer
        for i, st in enumerate(self.spec["stages"][:self.stage(now) + 1]):
            for k, s in enumerate(st["steps"]):
                out.append({"id": f"s{i}-{k}", "parent": None, "t": float(st["at"] + k), "by": who, "dur": 1,
                            **{x: v for x, v in s.items() if x != "run"}, "state": "run" if s.get("run") and not done else "done"})
        return out

    def screen(self) -> bytes:
        """The terminal of an agent that has one, up to what it was answered."""
        rows = self.spec["tty"] + (self.spec[f"tty_{self.answer}"] if self.answer else [])
        return "\r\n".join(rows).encode()

    def head(self, now) -> dict:
        end = self.ended(now)
        start = self.t0 - self.spec["ago"]
        return {"id": self.id, "project": self.spec["project"], "seq": self.seq, "actor": f"{self.spec['project']} · agent {self.seq}",
                "status": "done" if end else "running", "started": start, "now": now, "paused": False,
                "secs": int((end or now) - start), "n": 0, "cost": self.end["cost"] if end else None, "turns": None}

    def row(self, now) -> dict:
        end, st, n = self.ended(now), self.spec["stages"][self.stage(now)], len(self.spec["items"])
        ask = dict(self.spec["ask"], at=self.t0 - 30) if self.spec.get("ask") and not self.answer else None
        last = self.end and (self.answered or self.t0) + self.end["after"]
        eta = None if end or ask else {"state": "est", "end": last, "lo": last - 10, "hi": last + 20, "n": 1,
                                       "basis": f"checklist {st['done']}/{n}", "key": f"{self.id}-{st['at']}"}
        brief = None if end else {"doing": st["doing"], "said": "", "done": st["done"], "of": n, "calls": len(self.steps(now)),
                                  "active": now - 3, "key": f"{st['at']}/{self.answer}"}
        return {**self.head(now), "task": self.spec["task"], "ended": end, "followups": [], "decision": None, "tty": dict(TTY) if self.spec.get("tty") else None,
                "brief": brief, "ask": ask, "eta": eta, **({} if end else {"phase": "doing"})}

    def detail(self, now) -> dict:
        row, end, steps = self.row(now), self.ended(now), self.steps(now)
        st = self.spec["stages"][self.stage(now)]
        done = len(self.spec["items"]) if end else st["done"]
        items = [{"text": t, "state": "done" if i < done else "doing" if i == done else "todo"} for i, t in enumerate(self.spec["items"])]
        chain = [{"k": "text", "text": s["text"], "calls": 0, "tools": []} for s in steps if s["kind"] == "text"]
        tools = [s for s in steps if s["kind"] == "tool"]
        row["brief"] = {**(row["brief"] or {"doing": "", "said": "", "done": done, "of": len(items), "calls": 0, "active": None, "key": "end"}),
                        "brief": {"at": self.t0 + st["at"], "doing": "" if end else st["doing"], "done": [], "next": "", "items": items,
                                  "seen": 99, "calls": None, "cost": None, "error": None},
                        "chain": chain, "more": 0, "since": 0, "last": f"{tools[-1]['label']}({tools[-1]['arg']})" if tools else ""}
        return {**row, "progress": "", "result": self.end["result"] if end else "", "session": None, "model": None,
                "created": stamp(row["started"]), "finished": stamp(end) if end else None, "steps": steps, "omitted": 0}


class Talk:
    """One device's copy of the sample: conversations, agents, the pages listening."""

    def __init__(self, now: float):
        self.used, self.away, self.queues, self.seen = now, 0.0, set(), {}
        self.jobs, self.newest = OrderedDict(), {}          # by id; key in sample.json -> its newest agent
        for k in ("website", "travel", "budget"):
            self.start(k, now)
        self.convs = OrderedDict(home={"id": "home", "title": "Tenth Legion", "title_auto": False, "created": stamp(now - 86400), "items": [], "turn": None})
        for m in SAMPLE["chat"]:
            at = now - m["ago"]
            extra = {"trace": self.trace(m["steps"])} if m.get("steps") else {}
            if m.get("job"):
                extra["job"] = self.newest[m["job"]].head(now)
            self.add("home", m["role"], m["text"], at, **extra)

    def add(self, conv: str, role: str, text: str, at: float, **extra) -> dict:
        item = {"id": secrets.token_hex(6), "role": role, "text": text, "ts": stamp(at), "conv": conv, **extra}
        items = self.convs[conv]["items"]
        items.append(item)
        del items[:-ITEMS_MAX]
        return item

    def step(self, i: int, s: dict, state="done") -> dict:
        out = {"id": f"d{i}", "parent": None, "t": 0.4 * (i + 1), "by": "Tenth Legion", "state": state,
               **{k: v for k, v in s.items() if k != "job" and (state == "done" or k != "out")}}
        if s["kind"] == "tool":
            out["dur"] = 0.4
            if s.get("job"):
                out["dispatch"] = True
                if state == "done":
                    out["out"] = s["out"].replace("{seq}", str(self.newest[s["job"]].seq))
                    out["jobs"] = [self.newest[s["job"]].id]
        return out

    def trace(self, steps: list) -> dict:
        return {"secs": 2, "n": sum(s["kind"] == "tool" for s in steps), "actor": "Tenth Legion", "steps": [self.step(i, s) for i, s in enumerate(steps)]}

    def publish(self, ev: dict):
        for q in list(self.queues):
            if q.qsize() < 500:
                q.put_nowait(ev)

    def panel(self, now) -> list:
        return [j.row(now) for j in self.jobs.values()]

    def advance(self, now):
        """Agents that moved on since the last look: their rows go to the open pages, a finished one reports in the chat."""
        moved = False
        for j in self.jobs.values():
            v = j.version(now)
            if self.seen.get(j.id) == v:
                continue
            first, self.seen[j.id] = j.id not in self.seen, v
            if first and v[0] == 0 and not v[2]:
                continue
            moved = True
            self.publish({"type": "job", "op": "sync", "job": {**j.head(now), "steps": j.steps(now), "omitted": 0}})
            if v[2] and not j.told:
                j.told = True
                conv = j.conv if j.conv in self.convs else "home"
                item = self.add(conv, "tenthlegion", f"📦 **{j.spec['project']}: done**\n\n{j.end['result']}", j.ended(now), job=j.head(now))
                self.publish({"type": "chat", "item": item, "conv": conv})
        if moved:
            self.publish({"type": "jobs", "items": self.panel(now)})

    def start(self, key: str, now: float, conv: str = "home"):
        while len(self.jobs) >= JOBS_MAX:
            self.jobs.popitem(last=False)
        job = Job(key, now, sum(j.key == key for j in self.jobs.values()), conv)
        self.jobs[job.id] = self.newest[key] = job

    def view(self, c: dict) -> dict:
        items = c["items"]
        return {"id": c["id"], "title": c["title"], "title_auto": c["title_auto"], "created": c["created"],
                "last_active": items[-1]["ts"] if items else c["created"], "n": len(items), "archived_at": None, "busy": bool(c["turn"])}


def script(text: str) -> dict:
    """The prepared answer for TEXT: the first entry whose pattern is in it, else the default."""
    low = text.lower().replace("’", "'")
    return next((s for s in SAMPLE["say"] if re.search(s["match"], low)), {"reply": SAMPLE["default"]})


class Demo:
    """VALID(token) says whether a session is a paired device's; BLACKOUT(token, seconds) plays an unreachable Mac."""

    def __init__(self, valid, blackout=None, pace: float = 1.0):
        self.valid, self.blackout, self.pace = valid, blackout or (lambda token, secs: None), pace
        self.talks = OrderedDict()
        self.tasks = set()

    # ------------------------------------------------------------ sessions

    def talk(self, request) -> Talk:
        token, now = request.cookies.get(COOKIE) or "", time.time()
        t = self.talks.get(token)
        if t is None:
            t = self.talks[token] = Talk(now)
            while len(self.talks) > TALKS_MAX:
                self.talks.popitem(last=False)
        self.talks.move_to_end(token)
        t.used = now
        t.advance(now)
        return t

    def forget(self, token: str):
        self.talks.pop(token, None)

    def spawn(self, coro):
        task = asyncio.ensure_future(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @web.middleware
    async def guard(self, request, handler):
        path = request.path
        if request.method not in ("GET", "HEAD") and request.headers.get("Origin") and not request.headers["Origin"].startswith("http://127.0.0.1"):
            return web.json_response({"error": "bad origin"}, status=403)
        if path.startswith("/api/") and path != "/api/auth/state" and not self.valid(request.cookies.get(COOKIE) or ""):
            return web.json_response({"error": "login required"}, status=401)
        try:
            resp = await handler(request)
        except (ValueError, KeyError, TypeError, AttributeError):
            return web.json_response({"error": "bad request"}, status=400)
        if path.startswith("/static/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query.get("v") else "no-cache"
        return resp

    # ------------------------------------------------------------ chat

    async def chat_get(self, request):
        t, q = self.talk(request), request.query
        c = t.convs.get(q.get("conv") or "home")
        if c is None:
            return web.json_response({"error": NOT_HERE, "gone": True}, status=404)
        now, items, after = time.time(), c["items"], q.get("after") or ""
        at = next((i for i, m in enumerate(items) if m["id"] == after), None) if after else None
        new = items[at + 1:] if at is not None else None
        limit = max(1, min(200, int(q.get("limit") or 200)))
        jobs = {j.id: {**j.head(now), "steps": j.steps(now), "omitted": 0} for j in t.jobs.values()}
        out = {"items": new[-limit:] if new is not None else items[-limit:], "turn": c["turn"], "pending": False, "jobs": jobs, "conv": c["id"]}
        out.update({"after": after, "more": len(new) > limit} if new is not None else {"panel": t.panel(now), "reset": bool(after)})
        return web.json_response(out)

    async def chat_post(self, request):
        body = await request.json()
        text = str(body.get("text") or "").strip()[:TEXT_MAX]
        if not text:
            return web.json_response({"error": "The demo takes text only."}, status=400)
        t, cid = self.talk(request), str(body.get("cid") or "")[:64]
        conv = body.get("conv") if body.get("conv") in t.convs else "home"
        known = cid and next((m for c in t.convs.values() for m in c["items"] if m.get("cid") == cid), None)
        if known:
            return web.json_response({"ok": True, "item": known, "dup": True})
        item = t.add(conv, "user", text, time.time(), cid=cid)
        c = t.convs[conv]
        if c["title_auto"] and not c["title"]:
            c["title"] = text[:40]
            t.publish({"type": "convs"})
        t.publish({"type": "chat", "item": item, "conv": conv})
        self.spawn(self.answer(t, request.cookies.get(COOKIE), conv, text))
        return web.json_response({"ok": True, "item": item})

    async def answer(self, t: Talk, token: str, conv: str, text: str):
        """One prepared turn, at the pace of a real one: start, steps, the words arriving, the reply."""
        c, say, wait = t.convs[conv], script(text), lambda s: asyncio.sleep(s * self.pace)
        c["waiting"] = c.get("waiting", 0) + 1
        while c["turn"] and c["waiting"] <= 4:      # more typed ahead than that gets no answer of its own
            await wait(0.3)
        c["waiting"] -= 1
        if c["turn"]:
            return
        t0 = time.time()
        turn = c["turn"] = {"started": t0, "now": t0, "n": 0, "actor": "Tenth Legion", "steps": []}
        out = lambda ev: t.publish({"type": "turn", "conv": conv, **ev})
        try:
            out({"op": "start", "turn": turn})
            await wait(0.6)
            if say.get("job"):
                t.start(say["job"], time.time(), conv)
            steps = say.get("steps") or []
            for i, s in enumerate(steps):
                for state in ("run", "done"):
                    st = t.step(i, s, state)
                    turn["steps"] = turn["steps"][:i] + [st]
                    turn["n"] += state == "run" and s["kind"] == "tool"
                    out({"op": "step", "step": st, "n": turn["n"]})
                    await wait(0.7)
            if say.get("job"):
                t.publish({"type": "jobs", "items": t.panel(time.time())})
            last = {"id": "answer", "parent": None, "t": round(time.time() - t0, 1), "by": "Tenth Legion", "kind": "text", "state": "run", "text": ""}
            turn["steps"] = turn["steps"] + [last]
            out({"op": "step", "step": dict(last), "n": turn["n"]})
            for piece in re.findall(r"\S+\s*", say["reply"]):
                last["text"] += piece
                out({"op": "delta", "id": "answer", "text": piece})
                await wait(0.03)
            mind = last["t"]
            extra = {"trace": {**t.trace(steps), "secs": round(time.time() - t0, 1), "mind": mind}} if steps else {}
            c["turn"] = None
            out({"op": "end", "has_reply": True})
            t.publish({"type": "chat", "item": t.add(conv, "tenthlegion", say["reply"], time.time(), **extra), "conv": conv})
            if say.get("offline"):
                await wait(1.5)
                self.blackout(token, say["offline"])
        finally:
            c["turn"] = None

    async def events(self, request):
        t = self.talk(request)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await resp.prepare(request)
        q = asyncio.Queue()
        t.queues.add(q)
        send = lambda ev: resp.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
        try:
            await send({"type": "ui", "v": self.ui})
            await send({"type": "jobs", "items": t.panel(time.time())})
            pinged = time.monotonic()
            while True:
                try:
                    await send(await asyncio.wait_for(q.get(), TICK_S))
                except asyncio.TimeoutError:
                    t.advance(time.time())
                if time.monotonic() - pinged >= 20:
                    await send({"type": "ui", "v": self.ui})
                    pinged = time.monotonic()
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            t.queues.discard(q)
        return resp

    # ------------------------------------------------------------ conversations

    async def convs_get(self, request):
        t = self.talk(request)
        return web.json_response({"items": [] if request.query.get("archived") in ("1", "true") else
                                  [t.view(c) for c in [t.convs["home"]] + [c for c in reversed(t.convs.values()) if c["id"] != "home"]]})

    async def convs_new(self, request):
        t = self.talk(request)
        if len(t.convs) >= CONVS_MAX:
            t.convs.pop(next(k for k in t.convs if k != "home"))
        cid = "c" + secrets.token_hex(5)
        t.convs[cid] = {"id": cid, "title": "", "title_auto": True, "created": stamp(time.time()), "items": [], "turn": None}
        return web.json_response({"item": t.view(t.convs[cid])})

    async def convs_change(self, request):
        t, cid = self.talk(request), request.match_info["id"]
        body = await request.json() if request.method == "PATCH" else {"archived": True}
        if body.get("archived"):            # no archive here: gone is gone
            if cid == "home" or t.convs.pop(cid, None) is None:
                return web.json_response({"error": NOT_HERE}, status=400)
            return web.json_response({"ok": True, "item": None})
        title = str(body.get("title") or "").strip()[:60]
        t.convs[cid].update({"title": title, "title_auto": False} if title else {})
        return web.json_response({"ok": True, "item": t.view(t.convs[cid])})

    async def convs_search(self, request):
        t, word = self.talk(request), (request.query.get("q") or "").strip().lower()
        return web.json_response({"items": [{"conv": c["id"], "title": c["title"], "archived": False, "id": m["id"], "role": m["role"], "ts": m["ts"],
                                             "snippet": m["text"][:120]} for c in t.convs.values() for m in c["items"] if word and word in m["text"].lower()][:50]})

    # ------------------------------------------------------------ agents

    def job(self, request):
        t = self.talk(request)
        return t, t.jobs.get(request.match_info["id"])

    async def job_get(self, request):
        _, j = self.job(request)
        return web.json_response({"job": j.detail(time.time())}) if j else web.json_response({"error": NOT_HERE}, status=404)

    async def job_tty(self, request):
        _, j = self.job(request)
        if not j or not j.spec.get("tty"):
            return web.json_response({"error": NOT_HERE}, status=404)
        data = j.screen()
        at = min(len(data), max(0, int(request.query.get("from") or 0)))
        return web.Response(body=data[at:], content_type="application/octet-stream", headers={
            "Cache-Control": "no-store", "X-Tty-Size": str(len(data)), "X-Tty-From": str(at), "X-Tty-Next": str(len(data)), "X-Tty-Grid": f"{TTY['cols']}x{TTY['rows']}"})

    async def job_answer(self, request):
        t, j = self.job(request)
        choice = str((await request.json()).get("choice") or "")
        ok = bool(j and j.spec.get("ask") and not j.answer and choice in ("yes", "no"))
        if ok:
            j.answer, j.answered = choice, time.time()
            t.advance(j.answered)
        return web.json_response({"ok": ok}, status=200 if ok else 409)

    # ------------------------------------------------------------ the other pages

    def week(self) -> dict:
        now = localtz.now()
        mon, names = now.date() - timedelta(days=now.weekday()), ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        days, mins = [], lambda h: int(h[:2]) * 60 + int(h[3:])
        for i in range(7):
            d = mon + timedelta(days=i)
            rows = []
            for k, r in enumerate(SAMPLE["day"] if i < 5 else []):
                live = d < now.date() or (d == now.date() and r["end"] <= f"{now:%H:%M}")
                rows.append({"idx": k, "status": "done" if live else "todo", "glyph": "●" if live else "○", "name": r["name"], "base": r["name"],
                             "slot": f"{r['start']}-{r['end']}", "plan": None, "segs": [[r["start"], r["end"]]] if live else [], "flag": None,
                             "minutes": mins(r["end"]) - mins(r["start"]) if live else 0})
            done = sum(r["status"] == "done" for r in rows)
            days.append({"date": d.isoformat(), "header": f"{names[i]} ({d.month}/{d.day})", "today": d == now.date(), "rows": rows,
                         "counts": {"todo": len(rows) - done, "running": 0, "done": done, "paused": 0}, "running": [], "next": None,
                         "remaining": len(rows) - done, "worked_minutes": sum(r["minutes"] for r in rows), "summary": None, "review": None, "other": []})
        return {"note": {"id": "demo", "name": "Sample week", "week": 1, "start": mon.isoformat(), "end": (mon + timedelta(days=6)).isoformat(), "stamp": "demo"},
                "now": now.strftime("%Y-%m-%dT%H:%M"), "tz": localtz.name(), "days": days, "windows": [["09:00", "12:00"], ["13:00", "18:00"]]}

    def cycle(self) -> dict:
        d = localtz.now().date()
        return {"today": d.isoformat(), "exemption": {"month": f"{d.year}/{d.month}", "state": "available"}, "history": [],
                "current": {"no": 1, "start": d.isoformat(), "end": (d + timedelta(days=2)).isoformat(), "label": "This cycle", "settled": False,
                            "conclusion": None, "adjust_until": "tomorrow 24:00", "settlement": [], "evidence": [],
                            "progress": [{"goal": g, "detail": "", "hit": h, "days": n, "summary": s} for g, s, h, n in SAMPLE["goals"]]}}

    def prefs(self) -> dict:
        d = localtz.now().date().isoformat()
        return {"items": [{"id": f"P{i}", "category": c, "rule": r, "quote": "", "date": d, "source": "Sample", "scopes": ["all"], "impact": "", "status": "active",
                           "superseded_by": None, "supersedes": [], "history": []} for i, (c, r) in enumerate(SAMPLE["prefs"], 1)],
                "categories": {"priority": "🎯 Priority", "gating": "⛓ Ask first", "scope": "🧭 Scope and method", "habits": "⏱ Habits"}, "scopes": ["all"]}

    def initiative(self) -> dict:
        now = localtz.now()
        return {"now": now.isoformat(timespec="seconds"), "enabled": False, "home": "~/Tenth Legion/Initiative", "rules": {"night": [1, 7]},
                "now_state": {"at": None, "mode": None, "mode_label": "Off in the demo", "go": False, "allowed": False, "reason": "", "next_check": None, "tripped": ""},
                "quota": {"ok": False, "week": None, "five_hour": None, "read_at": None, "own_week": 0.0, "cycle_spent": 0.0, "cycle_cap": None, "today_his": 0.0,
                          "today_own": 0.0, "pace": None, "day": None, "own_limit": None},
                "series": [], "running": [], "tasks": [], "backlog": [], "covered": [], "fronts": [], "open_fronts": 0, "decisions": [], "trips": [],
                "reports": {"days": [], "items": [], "total": 0, "zone": localtz.name(), "abbr": localtz.abbr(now)},
                "stats": {"today_done": 0, "week_done": 0, "pending": 0, "running": 0, "plans": 0, "plan_cost_usd": 0.0}}

    def auth_state(self, request) -> dict:
        return {"enrolled": 1, "enroll_open": False, "authed": self.valid(request.cookies.get(COOKIE) or ""), "via": "local",
                "tz": localtz.name(), "tz_abbr": localtz.abbr()}

    async def index(self, request):
        return web.Response(body=webindex.index(STATIC), content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-cache"})

    def app(self) -> web.Application:
        self.ui = webindex.ui_version(STATIC)       # one version per run: no reload in the middle of a review
        app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        r = app.router
        say = lambda make: (lambda request: self.fixed(make(request)))
        projects = [{"name": n, "purpose": p, "aliases": [], "routes": [], "path": "", "auto": False} for n, p in SAMPLE["projects"]]
        for path, make in {
            "/api/auth/state": self.auth_state,
            "/api/about": lambda q: {"head": "demo", "ui": self.ui, "up": "", "api_version": API_VERSION, "ai_service": AI_SERVICE},
            "/api/page": lambda q: webindex.page_head(),       # the App Store app draws its own page from this
            "/api/jobs": lambda q: {"items": self.talk(q).panel(time.time())},
            "/api/timeline/week": lambda q: self.week(),
            "/api/timeline/stamp": lambda q: {"stamp": "demo"},
            "/api/cycle": lambda q: self.cycle(),
            "/api/prefs": lambda q: self.prefs(),
            "/api/initiative": lambda q: self.initiative(),
            "/api/projects": lambda q: {"projects": projects, "problems": []},
            "/api/features": lambda q: {"items": []},
            "/api/chat/commands": lambda q: {"items": []},
            "/api/heartbeat": lambda q: {"next": (localtz.now() + timedelta(minutes=40)).isoformat(timespec="seconds"), "tz": localtz.name(), "report": None},
            "/api/presence": lambda q: {"front": []},
        }.items():
            r.add_get(path, say(make))
        for path in ("/api/presence", "/api/client/metrics", "/api/client/crash", "/api/device/report", "/api/auth/logout", "/api/report"):
            r.add_post(path, say(lambda q: {"ok": True}))           # taken and dropped
        r.add_get("/", self.index)
        r.add_get("/api/chat", self.chat_get)
        r.add_post("/api/chat", self.chat_post)
        r.add_get("/api/events", self.events)
        r.add_get("/api/conversations", self.convs_get)
        r.add_post("/api/conversations", self.convs_new)
        r.add_get("/api/conversations/search", self.convs_search)
        r.add_route("PATCH", "/api/conversations/{id}", self.convs_change)
        r.add_route("DELETE", "/api/conversations/{id}", self.convs_change)
        r.add_get("/api/jobs/{id}", self.job_get)
        r.add_get("/api/jobs/{id}/tty", self.job_tty)
        r.add_post("/api/jobs/{id}/tty/size", say(lambda q: {"ok": True}))
        r.add_post("/api/jobs/{id}/answer", self.job_answer)
        r.add_route("*", "/api/{rest:.*}", lambda q: self.fixed({"error": NOT_HERE}, 404 if q.method == "GET" else 403))
        r.add_static("/static/", STATIC)
        return app

    @staticmethod
    async def fixed(data, status=200):
        return web.json_response(data, status=status)
