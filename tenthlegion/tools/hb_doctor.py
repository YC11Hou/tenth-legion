#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Heartbeat doctor: probe every local channel and MCP service, repair what a safe local action can repair, report the rest.

 hb_doctor.py [--no-fix] one line per check, then a summary; always exit 0 unless the doctor itself breaks
 hb_doctor.py dispatched NAME JOB record that fault NAME was handed to project agent JOB (no second job for 72 h)

Line format: `OK name | detail`, `FIXED name | cause | action`, `FAIL name | cause | tried | needs`, `COOL name | detail`
(a service holding itself back on purpose: cool-down or limit; not a fault, never repaired). A probe returns (ok, detail)
or (COOL / ALERT, detail[, needs]); ALERT is a FAIL that is never repaired here. A repair runs at most
once per REPAIR_COOLDOWN_H for each check, so a stuck fault never flashes the screen every hour. Probes only read; repairs
only start or restart local services. Nothing here touches another project's files, VPN settings or any message.
State: tenthlegion/state/hb_doctor.json. Code faults (owner "mcps") are reported as a dispatch request, never patched here.
A fault only the user's own phone can clear (HIM: WhatsApp re-link) is reported to tenthlegion/dispatch/blocked.py, which tells
the user in chat at once and keeps an important-matters reminder until the next OK probe clears it.
"""
import argparse
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tenthlegion" / "dispatch"))
import registry  # noqa: E402
import blocked  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)
from core import deploy, examtime, i18n, localtz  # noqa: E402 record clock (config record_timezone)

REC_TZ = localtz.STORE
DAILY = ROOT / "skills" / "daily-check"
STATE = jvhome.state("hb_doctor.json")
XHS_LOG = Path("~/Library/Logs/mcps/social/server.err.log").expanduser()
# The mcps social-app gate (its own MCP dir, a launchd gate service) on 18060; its upstream MCP service is on 18061.
XHS_STATUS_URL = "http://127.0.0.1:18060/api/v1/social/status"
XHS_COOL_KINDS = ("platform_warning", "manual")
XHS_COOL_CODES = ("QUIET_HOURS", "CAP_REACHED", "BUSY")
XHS_UPSTREAM = "upstream launchd com.example.social-mcp on 127.0.0.1:18061"
XHS_ALERT_NEEDS = ("agent: alert only, no restart and no re-login from here; a re-login only through the gate's relogin window "
                   "(mcps/social-mcp/README.md section 5: client.py relogin-begin, never while a risk breaker is open)")
COOL, ALERT = "cool", "alert"
REPAIR_COOLDOWN_H = 6
DISPATCH_COOLDOWN_H = 72
INBOX_STALE_S = 600    # it polls every 30 s; a slow judge call or a restart stays well below this
AUTO_STALE_S = 900     # a round every 30 s; several model or Notes timeouts in one still end before this
AUTO_FAILS = 3         # one or two failed rounds are a busy Notes, not a stop
INIT = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"hb-doctor","version":"1"}}}\n'


def run(cmd, timeout=30, **kw):
    """(exit code, last meaningful output line); a timeout or missing binary is a failed run, not a crash."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, str(e)[:160]
    lines = [l for l in (r.stdout + "\n" + r.stderr).splitlines() if l.strip()]
    return r.returncode, (lines[-1][:200] if lines else "")


def port_open(port):
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def mcps_root():
    if localtz.setting("mcp_home"):   # first-run setup's MCP folder
        return Path(localtz.setting("mcp_home")).expanduser()
    for p in registry.projects():
        if p["name"] == "mcps":
            return Path(p["path"]).expanduser()
    raise LookupError("mcps is not in the project registry")


def probe_mail():
    # Readable is not enough: a stopped Mail.app leaves a readable but frozen index (Outlook included).
    code, out = run([sys.executable, str(DAILY / "mail_recent.py"), "--health"])
    if code == 0:
        return True, "index readable and syncing"
    return False, out if code == 3 else f"mail index unreadable: {out}"


def fix_mail():
    if subprocess.run(["pgrep", "-x", "Mail"], capture_output=True).returncode == 0:
        return "Mail.app already running, nothing safe to restart"
    run(["open", "-g", "-a", "Mail"], timeout=10)
    time.sleep(20)
    return "opened Mail.app in the background"


def probe_whatsapp():
    code, out = run([sys.executable, str(DAILY / "whatsapp_recent.py"), "--health"])
    return code == 0, out


def probe_imessage():
    path = Path("~/Library/Messages/chat.db").expanduser()
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        con.execute("SELECT max(ROWID) FROM message").fetchone()
        con.close()
        return True, "chat.db readable"
    except sqlite3.Error as e:
        return False, f"chat.db unreadable: {e}"


def probe_wechat():
    code, _ = run(["curl", "-sf", "--noproxy", "*", "-m", "3", "http://127.0.0.1:5030/api/v1/session?format=json&limit=1"], timeout=6)
    return code == 0, "chat-reader answering" if code == 0 else "chat-reader is not answering on 5030"


def xhs_status():
    """The gate's status JSON, read locally with no proxy and never deep=1 (no request reaches the social app); None if unreadable."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(XHS_STATUS_URL, timeout=5) as r:
            s = json.loads(r.read())
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) else None


def probe_social():
    """Gate down / upstream down = fault; risk breaker, risk page or logged out = ALERT; cool-down or limits = COOL."""
    if not port_open(18060):
        return False, "social gate (launchd com.example.social-gate) is not listening on 18060"
    s = xhs_status()
    if s is None:
        return False, "social gate on 18060 gave no status JSON at /api/v1/social/status"
    reasons = [str(r) for r in s.get("reasons") or []]
    b, up = s.get("breaker") or {}, s.get("upstream") or {}
    kind = b.get("kind") or ""
    until = f" until {b.get('hold_until_text')}" if b.get("hold_until_text") else ""
    up_down = not (up.get("upstream") and up.get("chrome"))
    # A fail_streak breaker tripped by a dead upstream must not hide that local fault: repair first.
    if b.get("open") and kind not in XHS_COOL_KINDS and not (kind == "fail_streak" and up_down):
        return ALERT, f"risk breaker open ({kind}){until}: {str(b.get('reason') or '')[:120]}", XHS_ALERT_NEEDS
    risk = [r for r in reasons if r.startswith(("RISK_PAGE", "LOGGED_OUT"))]
    if risk:
        return ALERT, risk[0][:160], XHS_ALERT_NEEDS
    if up_down:
        down = "upstream not answering" if not up.get("upstream") else "9222 Chrome not answering"
        tail = XHS_LOG.read_text(errors="replace").splitlines()[-1:] if XHS_LOG.exists() else []
        # After a reboot Chrome answers on 9222 but has no window, so the upstream waits; only place fixes that.
        if not up.get("upstream") and tail and "has no window" in tail[0]:
            down = "upstream waits for its Chrome window on Desktop 2"
        held = "; fail_streak breaker stays open until mcps resets it" if b.get("open") else ""
        return False, f"UPSTREAM_DOWN: {down} ({XHS_UPSTREAM}){held}"
    if b.get("open"):
        auto = "closes by itself" if b.get("auto_close") else "stays until reset in mcps"
        return COOL, (i18n.t("server.hb_doctor.xhs_breaker", kind=kind, until=until, auto=auto))
    cool = [r for r in reasons if r.startswith(XHS_COOL_CODES)]
    if cool:
        return COOL, i18n.t("server.hb_doctor.xhs_cool", v1=cool[0][:140])
    if not s.get("usable"):
        return ALERT, f"gate says not usable: {str(s.get('summary') or reasons[:1])[:160]}", XHS_ALERT_NEEDS
    return True, f"gate usable, upstream and Chrome up: {str(s.get('summary') or '')[:100]}"


def probe_web_inbox():
    """Recruiting-site / social-app DM channel: the jobhunt reader is configured and on disk (web_inbox.py check; opens no browser)."""
    code, line = run([sys.executable, str(DAILY / "web_inbox.py"), "check"], timeout=20)
    return code == 0, line.split("| ", 1)[-1] if line else f"web_inbox.py check exit {code}"


def probe_hub():
    return (True, "hub listening on 18070") if port_open(18070) else (False, "mcp-hub is not listening on 18070")


def probe_12306():
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    try:
        p = subprocess.run([node, str(mcps_root() / "12306-mcp" / "build" / "index.js")], input=INIT, capture_output=True,
                           text=True, timeout=20)
        out, err = p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        out, err = (e.stdout or b"").decode(errors="replace"), (e.stderr or b"").decode(errors="replace")
    except OSError as e:
        return False, f"cannot start node: {e}"
    if '"result"' in out:
        return True, "server starts"
    why = next((l.strip() for l in err.splitlines() if l.strip().startswith("Error")), "no reply to initialize")
    return False, f"server exits at startup: {why[:160]}"


def probe_google_login():
    # Every running browser instance should hold its own Gmail sign-in; websockets lives in Homebrew python3.
    py = shutil.which("python3") or "/opt/homebrew/bin/python3"
    code, out = run([py, str(mcps_root() / "browser" / "google_login.py"), "doctor"], timeout=90)
    return code == 0, out


def jread(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def probe_service():
    """The AI Legion service record (core/deploy.py service.json): its pid runs and its code reloader beats."""
    st = jread(STATE.parent / "service.json")
    if not st:
        return False, "no service.json (service not started with core/deploy.py yet)"
    age = time.time() - st.get("beat", 0)
    if not alive(st.get("pid")):
        return False, f"service pid {st.get('pid')} is gone (last beat {fmt(st.get('beat', 0))})"
    if age > 120:
        return False, f"service pid {st['pid']} runs but its reloader has not beaten for {age:.0f}s"
    good = jread(STATE.parent / "last_good.json")
    return True, (f"pid {st['pid']} up since {fmt(st.get('started', 0))}, head {str(st.get('head'))[:10]}, "
                  f"last good {str(good.get('head'))[:10]}")


def fix_service():
    """Start the service if launchd is not running it (never -k: a live service is restarted only by redeploy)."""
    code, out = run(["launchctl", "kickstart", f"gui/{os.getuid()}/ai.tenthlegion.bot"], timeout=15)
    return f"launchctl kickstart ai.tenthlegion.bot (exit {code}{', ' + out if code else ''})"


def standing_lines():
    """(key, state record, wants a round now) for every standing line (dispatch/standing.py)."""
    import standing
    d = type("D", (), {"STATE": STATE.parent / "dispatch", "projects": staticmethod(registry.projects)})
    data = standing.load(d.STATE)
    return [(k, data.get(k) or {}, standing.wants(d, k)) for k, *_ in standing.lines(d)], standing


def probe_standing():
    """Every standing line in its hours has a round running, or one starting within seconds, and a fresh beat."""
    rows, standing = standing_lines()
    if not rows:
        return True, "no standing line"
    now, bad, parts = time.time(), [], []
    for key, s, want in rows:
        beat = standing.epoch(s.get("beat")) or 0
        nxt = standing.epoch(s.get("next_at")) or 0
        st = s.get("state") or "?"
        if not want:
            parts.append(f"{key} {st}")
            continue
        if now - beat > standing.STALE_SEC:
            bad.append(f"{key}: keeper not ticking (beat {now - beat:.0f}s ago)")
        elif st == "error":
            bad.append(f"{key}: start failed ({(s.get('error') or '')[:80]})")
        elif not s.get("alive") and st not in ("restarting",) and nxt and now - nxt > 120:
            bad.append(f"{key}: no round since {fmt(nxt)}")
        parts.append(f"{key} {st}" + (f" {s.get('job')}" if s.get("alive") else f" next {fmt(nxt)}" if nxt else ""))
    return (not bad), "; ".join(bad) if bad else "; ".join(parts)


def fix_standing():
    """One locked standing tick by hand (starts whatever line is due; never doubles a round)."""
    code, out = run([sys.executable, str(ROOT / "tenthlegion" / "dispatch" / "dispatch.py"), "standing", "tick"], timeout=120)
    return f"dispatch.py standing tick (exit {code})"


def probe_inbox_watch():
    """The inbox watch (core/inboxwatch.py) is on and polls: the service record carries the time of its last poll (its
 own file is written only when something came,). Off is a fault unless the config says who wanted it
 (`inbox_watch.off_reason`, the user's own words)."""
    conf = localtz.setting("inbox_watch", {})
    if localtz.setting("onboarding.done", True) is False:
        return COOL, "first-run setup not finished: nothing is read before that"
    if not conf.get("enabled", True):
        why = str(conf.get("off_reason") or "").strip()
        if why:
            return COOL, f"turned off by the user: {why[:120]}"
        return ALERT, "not running: inbox_watch.enabled is false and no off_reason says the user wanted that"
    at, started = deploy.last_poll("inbox", STATE.parent)
    if not at:
        up = time.time() - started
        return (True, f"the service started {up:.0f}s ago, first poll not in yet") if up <= INBOX_STALE_S else \
            (ALERT, "not running: on in the config, but it has never polled since the service started")
    age = time.time() - at
    if age > INBOX_STALE_S:
        return ALERT, f"not running: on in the config, last poll {fmt(time.time() - age)} ({age / 60:.0f} min ago)"
    st = jread(STATE.parent / "inbox_watch.json")
    return True, f"last poll {age:.0f}s ago, watermarks chat {st.get('chat_rowid')} mail {st.get('mail_rowid')}"


def probe_timeline_auto():
    """The Timeline auto-record's last round (core/timeline_auto.py RUN_FILE): failing in a row, or no round at all."""
    if localtz.setting("timeline_auto", True) is False:
        return COOL, "turned off in config.local.json (timeline_auto)"
    rec = jread(STATE.parent / "timeline_auto_run.json")
    try:
        last = datetime.fromisoformat(rec["at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return ALERT, "no round on record"
    fails = int(rec.get("fails") or 0)
    if fails >= AUTO_FAILS:
        return ALERT, f"{fails} rounds failed in a row since {str(rec.get('since'))[:16]}: {str(rec.get('error'))[:200]}"
    age = time.time() - last
    if age > AUTO_STALE_S:
        if examtime.silence():
            return COOL, "waits until the test or interview is over"
        return ALERT, f"no round since {fmt(last)} ({age / 60:.0f} min ago)"
    owed = f", still to make up: {', '.join(rec['owed'])}" if rec.get("owed") else ""
    return True, f"last round {age:.0f}s ago" + (f", {fails} failed" if fails else "") + owed


def restart_service(suffix):
    """launchctl kickstart of the one job whose label ends with suffix; labels are looked up, not written here."""
    listing = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    labels = [l.split()[-1] for l in listing.splitlines() if l.strip().endswith(suffix)]
    if not labels:
        return f"no launchd job ending in {suffix}"
    code, _ = run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{labels[0]}"], timeout=15)
    time.sleep(10)
    return f"restarted {labels[0]} (exit {code})"


def fix_whatsapp():
    if subprocess.run(["pgrep", "-x", "WhatsApp"], capture_output=True).returncode == 0:
        return "app already running, nothing safe to restart"
    run(["open", "-g", "-a", "WhatsApp"], timeout=10)
    time.sleep(6)
    return "opened WhatsApp in the background"


def fix_wechat():
    """Only restore the local reader. An offline client stays offline."""
    root = mcps_root() / "chat-mcp"
    code, out = run([sys.executable, "-c", "from wechat import reader; reader.ensure_server()"], timeout=20, cwd=str(root))
    return "started chat-reader through chat-mcp" if code == 0 else f"chat-reader start failed: {out}"


def place_xhs_window():
    # cdp_window.py needs websockets; plain `python3` may resolve to an interpreter without it (browser/README.md).
    path = f"{Path.home() / 'miniconda3' / 'bin'}:{os.environ.get('PATH', '')}"
    env = {**os.environ, "PATH": path, "AUTO_BROWSER_PROFILE": str(Path("~/.cache/social-chrome").expanduser()), "AUTO_BROWSER_PORT": "9222"}
    code, out = run(["bash", str(mcps_root() / "browser" / "auto_browser.sh"), "social-mcp", "place"], timeout=90, env=env)
    for _ in range(4):
        time.sleep(5)
        if ((xhs_status() or {}).get("upstream") or {}).get("chrome"):
            break
    return f"built the Chrome window on Desktop 2 (exit {code})"


def fix_social():
    """Only local restarts: the gate when 18060 is down, else the upstream; never a login or anything sent to the social app."""
    detail = probe_social()[1]
    if "social gate" in detail:
        return restart_service("social-gate")
    if "window" in detail:
        return place_xhs_window()
    # A restart relaunches the 9222 Chrome windowless, so it must end with place or the upstream waits until the cooldown ends.
    done = restart_service("social-mcp")
    if "window" in probe_social()[1]:
        done += "; " + place_xhs_window()
    return done


def fix_hub():
    return restart_service(".mcp-hub")


# Faults only his own phone can clear: check name -> (channel, detail pattern that means logged out, why, entry).
# A quiet store (no message for 48 h) is not a lost link, so only the pattern counts; any FAIL detail that
# blocked.needs_him reads as such a block counts too.
HIM = {
    "whatsapp": ("WhatsApp", r"has not synced|not linked|logged out|log ?in|link",
                 i18n.t("server.hb_doctor.whatsapp_why"),
                 i18n.t("server.hb_doctor.whatsapp_entry")),
}


def report_him(name, ok, detail):
    """OK clears the blocked channel of check NAME; a logged-out failure is reported (deduped in blocked.py)."""
    channel, when, why, entry = HIM.get(name) or (None, None, "", "")
    hit = None if ok else blocked.needs_him(detail)
    if hit:
        channel, why, entry = hit["channel"], hit["reason"], hit["entry"]
    try:
        if ok:
            blocked.clear(blocked.default_state(), channel, by="hb_doctor", source=f"hb_doctor:{name}")
        elif hit or channel and re.search(when, detail, re.I):
            blocked.report(blocked.default_state(), channel, i18n.t("server.hb_doctor.why_detail", why=why, v2=detail[:120]) if not hit else why, entry,
                           tried=i18n.t("server.hb_doctor.tried"), source=f"hb_doctor:{name}")
    except OSError as e:
        print(f"INFO blocked | could not record {channel}: {e}")


# name, probe, repair, who acts when the repair is not enough.
CHECKS = [
    ("mail", probe_mail, fix_mail, "user: Full Disk Access for the service python; if an account is offline, re-sign in to it in Mail.app"),
    ("whatsapp", probe_whatsapp, fix_whatsapp, "user: re-link WhatsApp for Mac from the phone (Linked devices)"),
    ("imessage", probe_imessage, None, "user: Full Disk Access for the service python"),
    ("wechat", probe_wechat, fix_wechat, "user: log in to WeChat for Mac if it is logged out; else dispatch mcps"),
    ("web-inbox", probe_web_inbox, None, "tenthlegion-workspace: fill web_inbox in skills/daily-check/config.local.json; a broken reader → dispatch jobhunt"),
    ("mcp-hub", probe_hub, fix_hub, "dispatch mcps"),
    ("social", probe_social, fix_social,
     "agent: launchctl kickstart -k the gate com.example.social-gate (18060) or the upstream com.example.social-mcp (18061); "
     "still down → dispatch mcps"),
    ("12306", probe_12306, None, "dispatch mcps"),
    ("google-login", probe_google_login, None,
     # the user: Google sign-in is the agent's job, never his; so not in HIM, no blocked entry or reminder.
     "agent-owned, not a user step: Google tasks run in the research instance and the instance is re-signed in only "
     "by the scheduled recovery-link job (mcps browser/README.md section 9 item 15.9-15.10); never run signin, do not dispatch"),
    ("tenthlegion-service", probe_service, fix_service, "tenthlegion-workspace: ./tenthlegionctl redeploy --restart (core/deploy.py)"),
    ("standing", probe_standing, fix_standing, "tenthlegion-workspace: dispatch.py standing status; dispatch the fault"),
    ("inbox-watch", probe_inbox_watch, None,
     "tenthlegion-workspace: find out who turned it off; the user's own words → write them into inbox_watch.off_reason, else turn it "
     "on again (tenthlegion/README.md section 5 item 41.11); on but not polling → dispatch the fault"),
    ("timeline-auto", probe_timeline_auto, None,
     "tenthlegion-workspace: dispatch the fault with this error (core/timeline_auto.py); the missed day is made up by itself afterwards"),
]


def recheck_images():
    """Images that ran out of attempts come back as soon as chat-reader can serve them, e.g. once opened in the chat app."""
    db = jvhome.skill("daily-check", "state", "wechat_images.sqlite")
    if not db.exists():
        return None
    con = sqlite3.connect(db, timeout=5)
    week = time.time() - 7 * 86400
    rows = con.execute("SELECT md5 FROM images WHERE status='fail' AND attempts>=3 AND msg_time>=? ",
                       (datetime.fromtimestamp(week, REC_TZ).isoformat(),)).fetchall()
    back = [m for (m,) in rows if run(["curl", "-sf", "--noproxy", "*", "-m", "5", "-o", "/dev/null", f"http://127.0.0.1:5030/image/{m}"], timeout=8)[0] == 0]
    for m in back:
        con.execute("UPDATE images SET attempts=0 WHERE md5=?", (m,))
    con.commit()
    con.close()
    return len(rows) - len(back), len(back)


def load():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))


def fmt(ts):
    return datetime.fromtimestamp(ts, REC_TZ).strftime("%m-%d %H:%M")


def examine(name, probe, repair, needs, state, fix=True):
    """One check against its stored fault record; returns (verdict, line)."""
    now = time.time()
    ok, detail, *own = probe()
    needs = own[0] if own else needs
    rec = state.get(name)
    if ok == COOL:
        state.pop(name, None)
        return "cool", f"COOL {name} | {detail}"
    if ok and ok != ALERT:
        state.pop(name, None)
        return "ok", f"OK {name} | {detail}"
    rec = rec or {"since": now}
    state[name] = rec
    tried = "no automatic repair for this"
    if ok == ALERT:
        tried = "alert only: no automatic repair for this"
    elif repair and fix and now - rec.get("repaired", 0) >= REPAIR_COOLDOWN_H * 3600:
        rec["repaired"] = now
        tried = repair()
        ok_after, after, *_ = probe()
        if ok_after and ok_after != ALERT:
            state.pop(name, None)
            return "fixed", f"FIXED {name} | {detail} | {tried}"
        detail = after
    elif repair and fix:
        tried = f"repair already tried at {fmt(rec['repaired'])}"
    elif repair:
        tried = "--no-fix"
    job = rec.get("job")
    if job and now - rec.get("job_at", 0) < DISPATCH_COOLDOWN_H * 3600:
        needs = f"already dispatched as {job}, wait for it"
    return "fail", f"FAIL {name} | {detail} | {tried} | needs: {needs} | since {fmt(rec['since'])}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-fix", action="store_true", help="probe only (dry runs)")
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("dispatched")
    d.add_argument("name")
    d.add_argument("job")
    a = ap.parse_args(argv)
    state = load()
    if a.cmd == "dispatched":
        state.setdefault(a.name, {"since": time.time()}).update(job=a.job, job_at=time.time())
        save(state)
        print(f"recorded {a.job} for {a.name}")
        return 0
    tally = {"ok": 0, "fixed": 0, "fail": 0, "cool": 0}
    # Checks touch separate services and separate state keys, so they run at once; lines still print in CHECKS order.
    with ThreadPoolExecutor(len(CHECKS)) as pool:
        futures = [pool.submit(examine, name, probe, repair, needs, state, fix=not a.no_fix)
                   for name, probe, repair, needs in CHECKS]
        for (name, *_), f in zip(CHECKS, futures):
            verdict, line = f.result()
            tally[verdict] += 1
            print(line, flush=True)
            if not a.no_fix:
                report_him(name, verdict != "fail", line.split(" | ", 1)[-1][:160])
    save(state)
    images = None if a.no_fix else recheck_images()
    if images:
        missing, back = images
        if back:
            print(f"FIXED wechat-images | {back} image(s) now on disk | will be parsed by the next scan")
        if missing:
            print(f"INFO wechat-images | {missing} image(s) from the last 7 days have no original on this Mac (chat-reader 404) | "
                  "they appear once opened in WeChat; state this once, not as a retry")
    cool = f", {tally['cool']} cooling" if tally["cool"] else ""
    print(f"== doctor: {tally['ok']} ok, {tally['fixed']} fixed, {tally['fail']} failed{cool}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
