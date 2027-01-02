#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Front-end changes: run only the WebKit page tests of the modules touched, side by side on one WebKit, never a backend part.

 python3 tests/front.py FILE... the page tests covering these files (+ node --check on touched JS)
 python3 tests/front.py --staged the staged code changes (dev/hooks/pre-commit); exit 3 = not front-end only
 python3 tests/front.py --plan FILE... only print which tests would run

A file under tenthlegion/web/static/ maps to the page tests of its own module (MAP); the page shell (app.js, app.css,
index.html, icons) and any static file MAP does not know run every page test. Page test files run themselves.
Markdown is neutral; anything else (Python, hooks, a harness a backend part shares) is not front-end: --staged
exits 3 and the hook falls back to the benchmarks. Logs: tests/private/logs/front-<test>-<time>.log.
"""
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "4-ui"))
from harness import PW_PY  # noqa: E402
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("bench_run", HERE / "run.py")
bench = importlib.util.module_from_spec(_spec)   # tests/run.py: its Mac-wide page-test slot (page_slot)
_spec.loader.exec_module(bench)

# key -> (script, args); listed slowest first so the pool starts the long ones early
TESTS = {"4": ("tests/4-ui/run.py", ["--no-palette"]), "8": ("tests/8-trace/ui.py", []), "palette": ("tests/4-ui/palette.py", []),
         "12s": ("tests/12-terminal/stress.py", []), "12": ("tests/12-terminal/ui.py", []), "11": ("tests/11-diff/ui.py", []),
         "10": ("tests/10-rich/ui.py", []), "hb": ("tests/14-heartbeat/ui.py", []), "ini": ("tests/15-initiative/ui.py", []),
         "scroll": ("tests/4-ui/chat_scroll.py", []), "voice": ("tests/4-ui/voice.py", []), "sendkey": ("tests/4-ui/sendkey.py", []),
         "incognito": ("tests/4-ui/incognito.py", []), "macshell": ("tests/4-ui/macshell.py", []), "features": ("tests/4-ui/features.py", []), "named": ("tests/4-ui/named.py", []), "report": ("tests/4-ui/report.py", []), "style": ("tests/4-ui/style.py", []), "unity": ("tests/4-ui/unity.py", []), "polish": ("tests/4-ui/polish.py", []), "overseer": ("tests/4-ui/overseer.py", []), "agents": ("tests/8-trace/agent_list.py", []),
         "outbox": ("tests/4-ui/outbox.py", []), "chatcache": ("tests/4-ui/chatcache.py", []), "reach": ("tests/4-ui/reach.py", []), "slowlink": ("tests/4-ui/slowlink.py", []), "manypics": ("tests/4-ui/manypics.py", []), "coldsync": ("tests/4-ui/coldsync.py", []), "media": ("tests/4-ui/media_keep.py", []), "film": ("tests/4-ui/film.py", []), "reopen": ("tests/4-ui/reopen.py", []), "forms": ("tests/4-ui/forms.py", []), "glass": ("tests/4-ui/glass.py", []), "desk": ("tests/4-ui/desk.py", []), "rail": ("tests/4-ui/rail.py", []), "rowclash": ("tests/4-ui/rowclash.py", []), "stripdrag": ("tests/4-ui/stripdrag.py", []), "taskcard": ("tests/4-ui/taskcard.py", []), "seven": ("tests/4-ui/seven.py", []), "blockedge": ("tests/4-ui/blockedge.py", []), "coldend": ("tests/4-ui/coldend.py", []), "tsgap": ("tests/4-ui/tsgap.py", []), "midline": ("tests/4-ui/midline.py", []), "aligned": ("tests/4-ui/aligned.py", []), "thinkstale": ("tests/4-ui/thinkstale.py", []), "mdlist": ("tests/4-ui/mdlist.py", []), "transitions": ("tests/4-ui/transitions.py", []),
         "convs": ("tests/4-ui/convs.py", []), "presence": ("tests/4-ui/presence.py", []), "fresh": ("tests/4-ui/fresh.py", []),
         "push": ("tests/4-ui/push.py", []), "lang": ("tests/4-ui/lang.py", []), "setup": ("tests/41-setup/ui.py", []), "modules": ("tests/46-modules/ui.py", []),
         "pageerr": ("tests/8-trace/page_errors.py", []),
         "native": ("tests/33-native/run.py", ["--quick"])}
ALL = list(TESTS)
STATIC = "tenthlegion/web/static/"
MAP = [(r"js/edges\.js", ["seven", "blockedge", "polish", "convs"]),
       (r"legal/.+", ["lang", "desk"]),
       (r"(js/term\.js|css/term\.css|vendor/xterm/.*)", ["12s", "12", "midline"]),
       (r"(js/jobs\.js|css/jobs\.css)", ["seven", "12s", "12", "8", "rail", "rowclash", "agents"]),
       (r"js/glassdock\.js", ["glass", "voice", "outbox"]),
       (r"(js/phone\.js|css/phone\.css)", ["stripdrag", "glass", "seven", "rowclash", "tsgap", "midline", "forms", "transitions", "4", "scroll", "incognito", "reach", "convs", "sendkey", "agents"]),
       (r"(js/trace\.js|css/trace\.css)", ["seven", "8", "11", "pageerr", "coldsync", "tsgap", "taskcard"]),
       (r"(js/mind\.js|css/mind\.css)", ["8", "tsgap", "taskcard"]),
       (r"js/errors\.js", ["pageerr"]),
       (r"(js/diff\.js|css/diff\.css)", ["11"]),
       (r"(js/rich\.js|css/rich\.css|js/lightbox\.js|js/pics\.js|js/clips\.js)", ["10", "tsgap", "slowlink", "manypics", "media", "film", "reopen"]),
       (r"(js/commands\.js|css/commands\.css)", ["seven", "palette"]),
       (r"(js/heartbeat\.js|css/heartbeat\.css)", ["hb", "ini"]),
       (r"(js/initiative\.js|css/initiative\.css)", ["ini"]),
       (r"(js/voice\.js|css/voice\.css)", ["voice", "sendkey", "midline"]),
       (r"(js/incognito\.js|css/incognito\.css)", ["incognito", "macshell", "midline"]),
       (r"(js/voicelog\.js|css/voicelog\.css)", ["4"]),
       (r"js/native\.js", ["macshell", "incognito", "4"]),
       (r"(js/tabbar\.js|js/pages\.js|css/tabbar\.css)", ["4", "hb", "ini"]),
       (r"(js/shell\.js|js/desk\.js|css/shell\.css)", ["seven", "4", "midline", "desk", "rail", "rowclash", "hb", "ini", "8", "12", "convs"]),
       (r"(js|css)/(routes|reroute)\.(js|css)", ["4"]),
       (r"(js/convs\.js|css/convs\.css)", ["seven", "convs", "desk"]),
       (r"(js/features\.js|css/features\.css)", ["features"]),
       (r"(js/named\.js|css/named\.css)", ["named", "incognito"]),
       (r"((js|css)/(modules|modulekit)\.(js|css))", ["seven", "modules"]),
       (r"(js/report\.js|css/report\.css)", ["report"]),
       (r"(js/overseer\.js|css/overseer\.css)", ["overseer"]),
       (r"js/outbox\.js", ["outbox", "reach", "4", "convs"]),
       (r"js/chatcache\.js", ["chatcache", "coldend", "incognito", "scroll", "convs"]),
       (r"js/reach\.js", ["reach", "outbox", "4"]),
       (r"offline\.html$", ["reach"]),
       (r"sw\.js$", ["reach", "push"]),
       (r"js/presence\.js", ["presence"]),
       (r"js/fresh\.js", ["fresh", "scroll"]),
       (r"(js/push\.js|css/push\.css)", ["push"]),
       (r"((js|css)/(setup|onboard)\.(js|css)|(setup|onboard)\.html)", ["setup"]),
       (r"(js/phone\.js|css/phone\.css|js/jobs\.js)", ["forms", "transitions", "4", "scroll", "incognito", "reach", "convs", "sendkey"])]
# Every front-end change is seen in all four forms.
# and in the real native shells: iPhone app under XCUITest, TenthLegion.app.
ALWAYS = ["style", "aligned", "unity", "forms", "transitions", "native"]
PAGE_TESTS = {"tests/4-ui/run.py": ["4"], "tests/4-ui/palette.py": ["palette"], "tests/8-trace/ui.py": ["8"], "tests/8-trace/mind_ui.py": ["8"], "tests/8-trace/mind_box.py": ["8"], "tests/8-trace/agent_list.py": ["agents"], "tests/8-trace/page_errors.py": ["pageerr"],
              "tests/10-rich/ui.py": ["10"], "tests/11-diff/ui.py": ["11"], "tests/12-terminal/ui.py": ["12"],
              "tests/12-terminal/stress.py": ["12s"], "tests/12-terminal/parts.py": ["12", "12s", "10"], "tests/14-heartbeat/ui.py": ["hb"], "tests/15-initiative/ui.py": ["ini"],
              "tests/4-ui/chat_scroll.py": ["scroll"], "tests/4-ui/features.py": ["features"], "tests/4-ui/named.py": ["named"], "tests/4-ui/report.py": ["report"], "tests/4-ui/style.py": ["style"], "tests/4-ui/unity.py": ["unity"], "tests/4-ui/polish.py": ["polish"], "tests/4-ui/overseer.py": ["overseer"], "tests/4-ui/voice.py": ["voice", "sendkey"], "tests/4-ui/sendkey.py": ["sendkey"], "tests/4-ui/incognito.py": ["incognito"], "tests/4-ui/voicelog.py": ["4"],
              "tests/4-ui/macshell.py": ["macshell"], "tests/4-ui/macshell/main.swift": ["macshell"], "tests/4-ui/outbox.py": ["outbox"], "tests/4-ui/stripdrag.py": ["stripdrag"], "tests/4-ui/chatcache.py": ["chatcache"], "tests/4-ui/reach.py": ["reach"], "tests/4-ui/slowlink.py": ["slowlink", "manypics"], "tests/4-ui/manypics.py": ["manypics"], "tests/4-ui/coldsync.py": ["coldsync"], "tests/4-ui/media_keep.py": ["media"], "tests/4-ui/film.py": ["film"], "tests/4-ui/reopen.py": ["reopen"], "tests/4-ui/film.swift": ["film"],
              "tests/4-ui/blockedge.py": ["blockedge"], "tests/4-ui/coldend.py": ["coldend"], "tests/4-ui/forms.py": ["forms"], "tests/4-ui/glass.py": ["glass"], "tests/4-ui/desk.py": ["desk"], "tests/4-ui/convs.py": ["convs"], "tests/4-ui/presence.py": ["presence"], "tests/4-ui/fresh.py": ["fresh"], "tests/4-ui/push.py": ["push"], "tests/41-setup/ui.py": ["setup"], "tests/46-modules/ui.py": ["modules"], "tests/4-ui/rail.py": ["rail"], "tests/4-ui/rowclash.py": ["rowclash"], "tests/4-ui/taskcard.py": ["taskcard"], "tests/4-ui/seven.py": ["seven"], "tests/4-ui/tsgap.py": ["tsgap"], "tests/4-ui/midline.py": ["midline"], "tests/4-ui/aligned.py": ["aligned"], "tests/4-ui/thinkstale.py": ["thinkstale"], "tests/4-ui/mdlist.py": ["mdlist"], "tests/4-ui/fakejobs.py": ["rail"], "tests/4-ui/transitions.py": ["transitions"],
              "tests/33-native/run.py": ["native"], "tests/33-native/mac_ax.swift": ["native"],
              "tests/4-ui/harness.py": ["4", "palette", "10", "11", "12", "12s", "hb", "ini", "scroll", "voice", "incognito", "macshell", "outbox", "chatcache", "reach", "forms", "desk", "rail", "transitions", "mdlist", "thinkstale"],
              "tests/4-ui/lang.py": ["lang"], "tests/4-ui/langseed.py": ["lang"], "tests/4-ui/langscreens.py": ["lang"], "tests/4-ui/langwords.py": ["lang"],
              "tests/front.py": ["12s"]}


def plan(files):
    """(test keys, js files) for FILES, or None if one of them is not front-end."""
    keys, js = set(), []
    for f in files:
        if f.endswith(".md"):
            continue
        if f in PAGE_TESTS:
            keys.update(PAGE_TESTS[f])
        elif f.startswith(STATIC):
            rel = f[len(STATIC):]
            keys.update(next((k for rx, k in MAP if re.fullmatch(rx, rel)), ALL))
            keys.update(ALWAYS)
            if f.endswith(".js") and not rel.startswith("vendor/") and (ROOT / f).exists():
                js.append(f)
        else:
            return None
    return [k for k in TESTS if k in keys], js


def staged():
    sys.path.insert(0, str(ROOT / "dev/tools"))
    from code_changed import changed
    out = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    return [f for f in out if changed(f)]


def run(key, stamp):
    script, args = TESTS[key]
    log = ROOT / f"tests/private/logs/front-{key}-{stamp}.log"
    t0 = time.time()
    with open(log, "w") as out:
        # the native shells' XCUITest queues on the Mac-wide simulator lock like every other run
        lock = [sys.executable, str(ROOT / "tenthlegion/dispatch/heavylock.py"), "run", "--"] if key == "native" else []
        # every browser page test queues on the one Mac-wide page-test slot, shared with tests/run.py
        page = bench.page_slot(f"tests/front.py {key}", lambda m: (print(m, flush=True), out.write(m + "\n"), out.flush())) \
            if key != "native" else (lambda: None)
        # "4" spreads its own parts over the shared page budget; every other test is one page task of it
        token = bench.common.take_slot() if key not in ("4", "native") else None
        t0 = time.time()
        try:
            rc = subprocess.call(lock + [PW_PY, script, *args], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                 env={**os.environ, bench.PAGE_ENV: str(os.getpid())})
        finally:
            token and token.close()
            page()
    text = log.read_text(errors="replace").splitlines()
    tail = [l for l in text if l.startswith("== ")] or text[-1:]
    fails = [l for l in text if l.startswith("FAIL")][:10]
    return key, rc, time.time() - t0, "; ".join(tail)[:200], fails, log


def native_hold():
    """Why the native shells' simulator test must not start now ('' = it may): runlock's rule for benchmark 33."""
    sys.path.insert(0, str(ROOT / "tenthlegion/dispatch"))
    import runlock
    return runlock.native_hold()


def main():
    argv = sys.argv[1:]
    files = staged() if "--staged" in argv else [a for a in argv if not a.startswith("--")]
    p = plan(files) if files else None
    if p is None:
        if "--staged" in argv:
            return 3
        print(__doc__)
        return 2
    keys, js = p
    print(f"front: {len(files)} file(s) -> page tests {' '.join(keys) or '(none)'}; node --check {len(js)}", flush=True)
    if "--plan" in argv:
        return 0
    hold = native_hold() if "native" in keys else ""
    if hold:                                 # simulators only while he is away
        print(f"front: native DEFERRED: {hold}; the nightly pass runs it (TENTHLEGION_RUN_33=1 when he asks for it now)",
              flush=True)
        keys = [k for k in keys if k != "native"]
    bad = [(f, r.stderr.strip()[:200]) for f in js for r in [subprocess.run(["node", "--check", f], cwd=ROOT, capture_output=True, text=True)]
           if r.returncode]
    for f, e in bad:
        print(f"FAIL node --check {f}: {e}")
    (ROOT / "tests/private/logs").mkdir(parents=True, exist_ok=True)
    stamp, t0 = time.strftime("%Y%m%d-%H%M%S"), time.time()
    failed = bool(bad)
    width = bench.page_jobs(bench.machine_cap())     # 10 page tasks at once, 4 while he is at the Mac (tests/run.py)
    if keys:
        bench.make_tokens(bench.machine_cap())
        os.environ[bench.common.TOKENS_ENV] = os.environ.get(bench.PAGE_TOKENS_ENV) or os.environ[bench.common.TOKENS_ENV]
        os.environ.setdefault(bench.BENCH_JOBS_ENV, str(width))
        bench.page_browser(["4"])
    with ThreadPoolExecutor(max_workers=width) as pool:
        native = [k for k in keys if k == "native"]      # simulators only once the pages are done, never beside them
        pages = pool.map(lambda k: run(k, stamp), [k for k in keys if k != "native"])
        for key, rc, secs, tail, fails, log in (r for part in (pages, map(lambda k: run(k, stamp), native)) for r in part):
            print(f"{'PASS' if rc == 0 else 'FAIL'}  {key:<8} {secs:5.1f}s  {tail}" + ("" if rc == 0 else f"\n      log: {log.relative_to(ROOT)}"), flush=True)
            for l in fails:
                print("      " + l[:240])
            failed |= rc != 0
    print(f"== front: {len(keys)} page test(s) in {time.time() - t0:.1f}s -> " + ("FAILED" if failed else "ALL PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
