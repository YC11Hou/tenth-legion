#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Live smoke check: does the service that is running right now really work? Run it after a deploy.

 python3 tenthlegion/tools/smoke.py [--json] [--head SHA] [--only web,claude] [--no-model]

Exit 0 only if every check passes. All checks run in parallel, the whole run ends within LIMIT_S; one that has not
answered by then fails. Nobody is told anything: no channel, mail or phone is touched. The message test is a room of
the incognito API (web/incognito.py), which lives in the service's memory and never reaches chat.jsonl; the web session
made for the run is ended again.

service state/service.json: pid alive, beat fresh, no committed change of a loaded file still waiting to be loaded
 (edits nobody committed are named, not failed: they belong to no deploy); --head demands that very commit
page 8787: auth state, the index, a static file the index names
session a signed-in session reads /api/chat and /api/jobs
events the event stream's first event within SSE_S
claude a fresh service interpreter with the plist's environment imports the service, builds claude_env and the
 runner, and one real one-word `claude -p` returns through them (2026-12-15: a missing `privacy` import)
message one message through an incognito room of the live service is answered (about $1.9: the whole chat prompt is
 written to the cache; --no-message leaves it out)
connector launchd ai.tenthlegion.link up and not crash-looping, its socket answers, its relay is connected
discord the gateway values the starvation watchdog writes (core/starve.py): ready, acknowledged, fresh
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[1]
PY = os.environ.get("TENTHLEGION_PYTHON") or "/Library/Developer/CommandLineTools/usr/bin/python3"
if __name__ == "__main__" and sys.version_info[:2] != (3, 9) and os.path.exists(PY) and not os.environ.get("TENTHLEGION_SMOKE_PY"):
    os.execve(PY, [PY, *sys.argv], {**os.environ, "TENTHLEGION_SMOKE_PY": "1"})       # the vendored libraries need it
sys.path[:0] = [str(TENTHLEGION), str(TENTHLEGION / "web")]
from core import deploy, home as jvhome, i18n  # noqa: E402
sys.path.append(str(TENTHLEGION / "dispatch"))
from liveness import QUOTA  # noqa: E402 (the usage-limit words, one definition for the agents' and this check)
WS, STATE = TENTHLEGION.parent, jvhome.own_state()

LIMIT_S = 43.0
LAT_N, LAT_P95_MS = 20, 1000      # signed requests per route in the latency check, and the p95 it must stay under
LAST = "smoke-last.json"          # the latest run's rows and timings, readable by agents inside the fence
SSE_S = 10.0
BEAT_S = 60.0
LABELS = ("ai.tenthlegion.bot", "ai.tenthlegion.link")
ASK = "Reply with the single word OK. Use no tools."
PROBE = ("import json, sys; sys.path[:0] = [{j!r}, {w!r}]\n"
         "import core.main, channels, server\n"
         "from core import backlog\nfrom core.claude import ClaudeRunner, claude_env\nfrom core.config import load_config\n"
         "cfg = load_config(); env = claude_env(); cmd = ClaudeRunner(cfg).base_cmd()\n"
         "print('BUILT', len(env), cmd[0], flush=True)\n"
         "import ai\n"
         "print('PING ' + json.dumps(backlog.cli_ping(ai.bin('chat', cfg['claude_bin']), env, {t})))\n")
T = lambda key, **k: i18n.t("server.smoke." + key, **k)


def spread(ms) -> dict:
    m = sorted(ms)
    return {"n": len(m), "median_ms": round(m[len(m) // 2], 1), "p95_ms": round(m[min(len(m) - 1, int(len(m) * .95))], 1),
            "max_ms": round(m[-1], 1)}


class Bad(Exception):
    """A check that failed, with the words to show."""


def need(ok, words):
    if not ok:
        raise Bad(words)


def reachable(host) -> bool:
    """Whether a TLS connection to HOST can be made from this Mac, over the proxy the service uses."""
    try:
        urllib.request.urlopen(f"https://{host}/api/v10/gateway", timeout=8).close()
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False
    return True


class Smoke:
    lat = {}                     # {name: spread}, replaced as checks measure

    def __init__(self, head="", model=True):
        self.head, self.model, self.children = head, model, []
        self.t0 = time.monotonic()
        self.cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8"))
        self.port = int((self.cfg.get("web") or {}).get("port") or 8787)
        self.token, self.lock = "", threading.Lock()

    def left(self):
        return max(1.0, LIMIT_S - (time.monotonic() - self.t0))

    # ------------------------------------------------------------ helpers

    def auth(self):
        from auth import Auth
        return Auth(STATE / "web", "localhost", f"http://localhost:{self.port}")

    def session(self):
        with self.lock:
            self.token = self.token or self.auth().new_session("smoke")
            return self.token

    def open(self, path, body=None, signed=True, timeout=12.0):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=min(timeout, self.left()))
        head = {"Cookie": f"jv_session={self.session()}"} if signed else {}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                  {**head, **({"Content-Type": "application/json"} if body is not None else {})})
        return c.getresponse()

    def get(self, path, body=None, signed=True, timeout=12.0):
        r = self.open(path, body, signed, timeout)
        data = r.read()
        need(r.status == 200, T("http", path=path.split("?")[0], status=r.status))
        return data

    def child(self, cmd, env, timeout):
        """(exit code, output) of CMD in its own process group, ended whole when its time is up."""
        p = subprocess.Popen(cmd, env=env, cwd=str(WS), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.children.append(p)
        try:
            out = p.communicate(timeout=timeout)[0]
        except subprocess.TimeoutExpired:
            self.kill(p)
            out = p.communicate()[0]
        return p.returncode, out or ""

    @staticmethod
    def kill(p):
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass

    def close(self):
        for p in self.children:
            self.kill(p)
        if self.token:
            self.auth().end_session(self.token)

    # ------------------------------------------------------------ checks: return the words, raise on failure

    def service(self):
        st = deploy.read(STATE / "service.json", {}) or {}
        need(deploy.pid_alive(st.get("pid")), T("pid_gone", pid=st.get("pid")))
        age = time.time() - (st.get("beat") or 0)
        need(age < BEAT_S, T("beat_old", secs=round(age)))
        have, want = st.get("head") or "", deploy.git(WS, "rev-parse", self.head or "HEAD")
        need(not self.head or have == want, T("head_other", have=have[:7], want=want[:7]))
        behind = set(deploy.git(WS, "diff", "--name-only", have, want).split()) if have != want else set()
        stale = st.get("stale") or []
        late = [f for f in stale if f in behind]
        need(not late, T("not_loaded", files=", ".join(late)))
        return T("service_ok", pid=st["pid"], head=have[:7]) + (T("uncommitted", files=", ".join(stale)) if stale else "")

    def page(self):
        state = json.loads(self.get("/api/auth/state", signed=False))
        need(state.get("enrolled"), T("not_enrolled"))
        index = self.get("/", signed=False).decode("utf-8", "replace")
        m = re.search(r'/static/js/[^"\']+', index)
        need(m, T("no_static"))
        return T("page_ok", file=m[0].split("?")[0], kb=round(len(self.get(m[0], signed=False)) / 1024))

    def signed(self):
        need(json.loads(self.get("/api/auth/state")).get("authed"), T("not_signed"))
        chat = json.loads(self.get("/api/chat?limit=1"))
        jobs = json.loads(self.get("/api/jobs"))
        need(isinstance(chat.get("items"), list) and isinstance(jobs.get("items"), list), T("bad_lists"))
        return T("session_ok", jobs=len(jobs["items"]))

    def latency(self):
        """Signed /api/health and a one-row chat read, LAT_N times each, on the live service."""
        took = {"health": [], "chat": []}
        for _ in range(LAT_N):
            for name, path in (("health", "/api/health"), ("chat", "/api/chat?limit=1")):
                t = time.monotonic()
                self.get(path)
                took[name].append((time.monotonic() - t) * 1000)
        self.lat = {**self.lat, **{k: spread(v) for k, v in took.items()}}
        worst = max(self.lat[k]["p95_ms"] for k in took)
        need(worst < LAT_P95_MS, T("latency_slow", ms=round(worst), line=LAT_P95_MS))
        return T("latency_ok", health=self.lat["health"]["median_ms"], health95=self.lat["health"]["p95_ms"],
                 chat=self.lat["chat"]["median_ms"], chat95=self.lat["chat"]["p95_ms"], n=LAT_N)

    def events(self):
        t = time.monotonic()
        r = self.open("/api/events", timeout=SSE_S)
        need(r.status == 200, T("http", path="/api/events", status=r.status))
        while time.monotonic() - t < SSE_S:
            line = r.fp.readline().strip()
            at = line.find(b"data:")
            if at >= 0:
                return T("events_ok", kind=json.loads(line[at + 5:]).get("type"), secs=f"{time.monotonic() - t:.1f}")
        raise Bad(T("no_event", secs=round(SSE_S)))

    def claude(self):
        plist = plistlib.loads((Path.home() / "Library/LaunchAgents" / f"{LABELS[0]}.plist").read_bytes())
        env = {**{k: os.environ[k] for k in ("USER", "LOGNAME", "TMPDIR", "SHELL") if k in os.environ},
               **(plist.get("EnvironmentVariables") or {})}
        code = PROBE.format(j=str(TENTHLEGION), w=str(TENTHLEGION / "web"), t=round(self.left() - 4)) if self.model else \
            PROBE.split("print('PING")[0].format(j=str(TENTHLEGION), w=str(TENTHLEGION / "web"))
        rc, out = self.child([PY, "-c", code], env, self.left() - 2)
        need("BUILT " in out, T("env_broken", error=(out.strip().splitlines() or ["?"])[-1][:200]))
        if not self.model:
            return T("env_ok")
        m = re.search(r"^PING (.+)$", out, re.M)
        ok, text = json.loads(m[1]) if m else (False, f"rc {rc}")
        if not ok and QUOTA.search(text or ""):     # the plan, not this code (/ 17:56: took a good batch back twice)
            return T("claude_quota", text=text.strip()[:120])
        need(ok and "ok" in text.lower(), T("ping_bad", text=text[:200]))
        return T("claude_ok", text=text.strip()[:20])

    def message(self):
        room = json.loads(self.get("/api/incognito", {}))
        try:
            t = time.monotonic()
            v = json.loads(self.get(f"/api/incognito/{room['id']}", {"text": ASK}))["v"]
            self.lat = {**self.lat, "receipt": spread([(time.monotonic() - t) * 1000])}       # the send's receipt, kept in LAST
            while True:
                view = json.loads(self.get(f"/api/incognito/{room['id']}?v={v}", timeout=30))
                said = [m["text"] for m in view["msgs"] if m["role"] == "tenthlegion"]
                if said:
                    need("ok" in said[-1].lower()[:20], T("answer_bad", text=said[-1][:120]))
                    return T("message_ok", text=said[-1].strip()[:20])
                v = view["v"]
        finally:
            self.get("/api/incognito/end", {"id": room["id"]}, timeout=5)

    def connector(self):
        from link import linkctl
        out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABELS[1]}"], capture_output=True, text=True).stdout
        field = lambda k: (re.search(rf"^\t{k} = (.+)$", out, re.M) or [None, ""])[1]
        pid, code = field("pid"), field("last exit code")
        need(deploy.pid_alive(pid), T("link_down", code=code or "-"))
        up = subprocess.run(["ps", "-o", "etime=", "-p", pid], capture_output=True, text=True).stdout.strip()
        need(len(up) > 5 or up >= "00:30" or code in ("0", "(never exited)"), T("link_loops", up=up, code=code))
        st = linkctl.ask({"cmd": "status"}, timeout=8)
        need(st.get("ok"), T("link_silent", error=st.get("error")))
        need(st.get("relay_state") == "connected", T("relay_off", state=st.get("relay_state")))
        seen = max([d.get("last_seen") or 0 for d in (deploy.read(STATE / "link/link.json", {}) or {}).get("devices", {}).values()] or [0])
        return T("link_ok", pid=pid, up=up, online=len(st.get("devices_online") or []),
                 mins=round((time.time() - seen) / 60) if seen else "-")

    def discord(self):
        if "discord" not in (self.cfg.get("channels") or (["discord"] if self.cfg.get("discord") else [])):
            return T("discord_unused")
        st = deploy.read(STATE / "starve.json", {}) or {}
        age, v = time.time() - (st.get("at") or 0), st.get("values") or {}
        need(age < BEAT_S * 2, T("beat_old", secs=round(age)))
        ack = v.get("discord_ack_age")
        if not v.get("discord_ready") and not reachable("discord.com"):     # the site, not this code (2026-12-17: it took a good batch back)
            return T("discord_away")
        need(v.get("discord_ready") and (ack is None or ack < 90), T("discord_off", ready=v.get("discord_ready"), ack=ack))
        return T("discord_ok", ms=round((v.get("discord") or 0) * 1000), ack=round(ack or 0))


CHECKS = {"service": Smoke.service, "page": Smoke.page, "session": Smoke.signed, "events": Smoke.events,
          "latency": Smoke.latency, "claude": Smoke.claude, "message": Smoke.message, "connector": Smoke.connector, "discord": Smoke.discord}


def keep(rows, head, lat, state=None):
    """Write the run's rows and timings to state/smoke-last.json (atomic; a failure to write never fails the check)."""
    try:
        path = Path(state or STATE) / LAST
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "head": head, "latency": lat, "checks": rows},
                                  ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    except OSError:
        pass


def run(head="", only=None, model=True) -> list:
    """[{"check", "ok", "detail", "secs"}] in CHECKS order."""
    s, done = Smoke(head, model), {}
    names = [n for n in CHECKS if (not only or n in only) and (model or n != "message")]

    def one(name):
        t = time.monotonic()
        try:
            ok, detail = True, CHECKS[name](s)
        except Bad as e:
            ok, detail = False, str(e)
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"[:300]
        done[name] = {"check": name, "ok": ok, "detail": detail, "secs": round(time.monotonic() - t, 1)}

    threads = [threading.Thread(target=one, args=(n,), daemon=True) for n in names]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, LIMIT_S - (time.monotonic() - s.t0)))
        late = {"ok": False, "detail": T("late", secs=round(LIMIT_S)), "secs": LIMIT_S}
        rows = [done.get(n) or dict(late, check=n) for n in names]
        keep(rows, head, s.lat)
        return rows
    finally:
        s.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--head", default="", help="the commit the service must run")
    ap.add_argument("--only", default="", help="comma-separated checks: " + ",".join(CHECKS))
    ap.add_argument("--no-message", action="store_true", help="skip the message test (it loads the whole chat prompt, about $1.9)")
    ap.add_argument("--no-model", action="store_true", help="no model calls: skip the ping and the message test")
    a = ap.parse_args(argv)
    only = [x for x in a.only.split(",") if x] or [n for n in CHECKS if n != "message" or not a.no_message]
    if set(only) - set(CHECKS):
        ap.error("unknown check: " + ", ".join(set(only) - set(CHECKS)))
    t = time.monotonic()
    rows = run(a.head, only, not a.no_model)
    ok = all(r["ok"] for r in rows)
    if a.json:
        print(json.dumps({"ok": ok, "secs": round(time.monotonic() - t, 1), "checks": rows}, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print(f"{'✅' if r['ok'] else '❌'} {T('name.' + r['check'])} ({r['secs']}s): {r['detail']}")
        print(T("all_ok" if ok else "some_bad", n=len(rows), bad=sum(not r["ok"] for r in rows), secs=f"{time.monotonic() - t:.0f}"))
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)          # a check past its limit still sits in its thread; nothing is left to wait for
