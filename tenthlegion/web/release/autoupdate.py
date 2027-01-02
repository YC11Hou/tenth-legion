#!/Library/Developer/CommandLineTools/usr/bin/python3
# SPDX-License-Identifier: MIT
"""Keep every AI Legion end on the newest build (the user phone and computer always on the latest,
guaranteed by the process, on any network).

 autoupdate.py status one line per end: web / Mac / iPhone, latest or not, and why
 autoupdate.py tick decide and start what is due (builds run detached); prints lines to tell him
 autoupdate.py apply mac|ios do one update now (what tick starts in the background)

Ends:
1. Web page and the App pages: one front end (tenthlegion/web/static) served live by the Mac; a change shows on the next
 load, the open page reloads itself when idle. Nothing to ship.
2. TenthLegion.app (Mac): its native sources changed since the installed build -> macapp/build.sh into ~/Applications
 (the only copy), then the running app is restarted.
3. iPhone App: with the developer account (release/asc.py has no missing field) a native change is archived and
 uploaded by release.sh; TestFlight then updates the phone over any network. Before that, the free-Apple-ID build
 expires 7 days after signing: a change or an expiry within 2 days is reinstalled over Wi-Fi by iosapp/build.sh
 when the iPhone is reachable, otherwise he is told once a day to put it on the Mac's Wi-Fi. Xcode signs with its
 cached profile until that has expired, so one close to expiry is set aside first and Apple issues a new one.
"""
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent.parent
WS = TENTHLEGION.parent
if str(TENTHLEGION) not in sys.path:
    sys.path.append(str(TENTHLEGION))
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402
STATE_DIR = jvhome.state()      # tests point this at a temp dir
STATE = Path(os.environ.get("TENTHLEGION_AUTOUPDATE_STATE") or STATE_DIR / "autoupdate.json")
# A test run of the heartbeat (temp TENTHLEGION_STATE_DIR) must never build or install for real; test 32 opts in.
INERT = bool(os.environ.get("TENTHLEGION_STATE_DIR") or jvhome.root()) and not os.environ.get("TENTHLEGION_AUTOUPDATE_STATE")
LOG = jvhome.own_state("logs", "autoupdate.log")
IOS_APP = jvhome.own_state("ios-build") / "derived" / "Build" / "Products" / "Release-iphoneos" / "TenthLegion.app"
MAC_APP = Path.home() / "Applications" / "TenthLegion.app"
SOURCES = {
    "mac": ["web/macapp/*.swift", "web/macapp/build.sh"],
    "ios": ["web/iosapp/*.swift", "web/iosapp/*.yml", "web/iosapp/*.entitlements", "web/iosapp/build.sh",
            "web/linkkit/Package.swift", "web/linkkit/Sources/**/*.swift"],
}
# The profile inside the app now on the phone (build.sh copies it there after an install): a build alone proves nothing.
INSTALLED = jvhome.own_state("ios-build") / "installed.mobileprovision"
PROFILES = [Path.home() / "Library" / "Developer" / "Xcode" / "UserData" / "Provisioning Profiles",
            Path.home() / "Library" / "MobileDevice" / "Provisioning Profiles"]
ASIDE = jvhome.own_state("ios-build") / "old-profiles"
IN_USE = 3              # build.sh: the app came to the front while it was building, not installed
RENEW_DAYS = 2          # reinstall a free-signed build this close to expiry
NAG_EVERY = 24 * 3600   # tell him at most once a day that the phone must join the Mac's Wi-Fi


def source_hash(end: str) -> str:
    h = hashlib.sha256()
    for pat in SOURCES[end]:
        for f in sorted(TENTHLEGION.glob(pat)):
            h.update(str(f.relative_to(TENTHLEGION)).encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:16]


def load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save(st: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False))
    tmp.replace(STATE)


def newest_source(end: str) -> float:
    return max((f.stat().st_mtime for pat in SOURCES[end] for f in TENTHLEGION.glob(pat)), default=0)


def baseline(st: dict) -> dict:
    """First run: an installed build newer than every source of its end counts as current."""
    for end, built in (("mac", MAC_APP / "Contents" / "MacOS" / "AI Legion"), ("ios", IOS_APP)):
        e = st.setdefault(end, {})
        if not e.get("hash") and built.exists() and built.stat().st_mtime > newest_source(end):
            e["hash"] = source_hash(end)
    return st


def read_profile(path: Path) -> dict:
    """A.mobileprovision as a dict; {} when missing or unreadable."""
    if not path.exists():
        return {}
    out = subprocess.run(["security", "cms", "-D", "-i", str(path)], capture_output=True)
    try:
        return plistlib.loads(out.stdout)
    except (ValueError, plistlib.InvalidFileException):
        return {}


def expiry_of(profile: dict):
    exp = profile.get("ExpirationDate")
    return exp.replace(tzinfo=timezone.utc).timestamp() if exp else None


def profile_expiry():
    """Expiry of the signing of the app on his iPhone (free Apple ID: 7 days); before the first record, of the last build."""
    return expiry_of(read_profile(INSTALLED if INSTALLED.exists() else IOS_APP / "embedded.mobileprovision"))


def set_aside_profiles(now: float) -> list:
    """Move Xcode's cached profiles of the AI Legion app that end within RENEW_DAYS away; returns [(from, to)]."""
    moved = []
    for f in [f for d in PROFILES if d.is_dir() for f in d.glob("*.mobileprovision")]:
        prof = read_profile(f)
        exp, app = expiry_of(prof), (prof.get("Entitlements") or {}).get("application-identifier", "")
        if exp and exp - now < RENEW_DAYS * 86400 and ".local.tenthlegion." in app:
            ASIDE.mkdir(parents=True, exist_ok=True)
            moved.append((f, ASIDE / f.name))
            shutil.move(str(f), str(ASIDE / f.name))
    return moved


def put_back(moved: list):
    """A failed build: the old profiles return (unless Xcode fetched the same one again), still good until they end."""
    for src, dst in moved:
        if dst.exists() and not src.exists():
            shutil.move(str(dst), str(src))


def iphone_reachable() -> bool:
    r = subprocess.run([sys.executable, str(TENTHLEGION / "tools" / "checks" / "iphone_connected.py")], capture_output=True, text=True)
    return "state=done" in r.stdout


def phone_in_use() -> bool:
    """The AI Legion app is in front on his iPhone (the Base's record, dispatch/phoneguard.py): no reinstall now."""
    sys.path.insert(0, str(TENTHLEGION / "dispatch"))
    try:
        import phoneguard
        return phoneguard.in_use()[0]
    except Exception:
        return False


def mac_app_front() -> bool:
    """TenthLegion.app is the app he is using on the Mac right now."""
    try:
        front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=10).stdout.strip()
        said = subprocess.run(["lsappinfo", "info", "-only", "bundleid", front], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return '"local.tenthlegion.app"' in said


def unsent(said: dict) -> bool:
    """What `wincap typed` read: words in a box, or the page not saying that every conversation's words and files are sent."""
    return said.get("error") != "not running" and not (said.get("page") and said.get("all_sent") and said.get("chars") == 0)


def mac_draft() -> bool:
    """Something he has not sent is in TenthLegion.app; also True when that cannot be read (a closed window, no permission)."""
    try:
        sys.path.append(str(TENTHLEGION / "tools"))
        import wincap
        said = wincap.call("typed", "local.tenthlegion.app")
    except (ImportError, OSError, subprocess.SubprocessError):
        return True
    return unsent(said)


def left_mac_app(away=300, limit=12 * 3600, step=15, sleep=time.sleep) -> bool:
    """Waits until he has not been in TenthLegion.app for AWAY s and left no draft there: a restart takes the window and the draft
 from him. With a draft he is given AWAY s more each time.
 False after LIMIT s; the new build is in place by then and runs from the app's next start."""
    out = 0
    for _ in range(int(limit / step)):
        out = 0 if mac_app_front() else out + step
        if out >= away:
            if not mac_draft():
                return True
            out = 0
        sleep(step)
    return False


def note_install():
    """An install kills the running app: noted so the app's next exit report names it (web/crashlog.py)."""
    sys.path.insert(0, str(TENTHLEGION / "dispatch"))
    try:
        import phoneguard
        phoneguard.note("autoupdate: iosapp/build.sh", who="autoupdate")
    except Exception:
        pass


def account_ready() -> bool:
    sys.path.insert(0, str(HERE))
    try:
        import asc
        return not asc.missing(asc.load_apple())
    except Exception:
        return False


def ios_mode() -> str:
    return "testflight" if account_ready() else "free"


def status() -> list:
    st, now = baseline(load()), time.time()
    lines = [i18n.t("server.autoupdate.web_latest")]
    m = st.get("mac", {})
    mac_ok = m.get("hash") == source_hash("mac") and MAC_APP.exists()
    lines.append(i18n.t("server.autoupdate.mac_label") + (i18n.t("server.autoupdate.latest") if mac_ok else i18n.t("server.autoupdate.mac_pending")))
    i = st.get("ios", {})
    exp = profile_expiry()
    left = i18n.t("server.autoupdate.sign_left", v1=(exp - now) / 86400) if exp else ""
    if ios_mode() == "testflight":
        lines.append(i18n.t("server.autoupdate.iphone_label") + (i18n.t("server.autoupdate.iphone_latest_tf") if i.get("hash") == source_hash("ios") else i18n.t("server.autoupdate.iphone_pending_tf")))
    else:
        same = i.get("hash") == source_hash("ios")
        lines.append(i18n.t("server.autoupdate.iphone_dev_label") + (i18n.t("server.autoupdate.up_to_date") if same else i18n.t("server.autoupdate.iphone_dev_pending")) + left
                     + i18n.t("server.autoupdate.iphone_dev_note"))
    return lines


def spawn(end: str):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as out:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "apply", end], stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(WS))


def running(st: dict, end: str) -> bool:
    pid = st.get(end, {}).get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def tick() -> list:
    """What is due, started in the background; returns lines for the chat (results of finished runs, asks)."""
    if INERT:
        return []
    st, now, say = baseline(load()), time.time(), []
    for end in ("mac", "ios"):
        e = st.setdefault(end, {})
        if e.get("result") and not e.get("told"):
            say.append(e["result"])
            e["told"] = True
    if not running(st, "mac") and st["mac"].get("hash") != source_hash("mac") and st["mac"].get("failed_hash") != source_hash("mac"):
        spawn("mac")
    i = st["ios"]
    if not running(st, "ios"):
        changed = i.get("hash") != source_hash("ios") and i.get("failed_hash") != source_hash("ios")
        if ios_mode() == "testflight":
            if changed:
                spawn("ios")
        else:
            exp = profile_expiry()
            due = changed or (exp is not None and exp - now < RENEW_DAYS * 86400)
            if due and phone_in_use():
                pass                # installing kills the app under his hands: next tick
            elif due and iphone_reachable():
                spawn("ios")
            elif due and exp is not None and exp - now < RENEW_DAYS * 86400 and now - i.get("nagged", 0) > NAG_EVERY:
                left = max(0.0, (exp - now) / 3600)
                say.append(i18n.t("server.autoupdate.dev_expiring", left=left))
                i["nagged"] = now
    save(st)
    return say


# xcodebuild queues on the Mac-wide heavy lock with the agents' simulators
HEAVY = [sys.executable, str(TENTHLEGION / "dispatch" / "heavylock.py"), "run", "--"]


def apply(end: str) -> int:
    st = load()
    e = st.setdefault(end, {})
    e.update(pid=os.getpid(), started=time.time(), result=None, told=False)
    save(st)
    want = source_hash(end)
    if end == "mac":
        r = subprocess.run(HEAVY + ["bash", str(TENTHLEGION / "web" / "macapp" / "build.sh")], cwd=str(WS))
        ok = r.returncode == 0
        if ok and subprocess.run(["pgrep", "-x", "AI Legion"], capture_output=True).returncode == 0 and left_mac_app():
            subprocess.run(["osascript", "-e", 'tell application id "local.tenthlegion.app" to quit'], capture_output=True)
            time.sleep(2)
            subprocess.run(["open", "-g", str(MAC_APP), "--args", "--quiet"])
        msg = i18n.t("server.autoupdate.mac_updated") if ok else i18n.t("server.autoupdate.mac_failed")
    else:
        if ios_mode() == "testflight":
            r = subprocess.run(HEAVY + ["bash", str(HERE / "release.sh")], cwd=str(WS),
                               env={**os.environ, "TENTHLEGION_IOS_PUBLIC": "0"})      # his own build: pages from the Mac
            ok = r.returncode == 0
            msg = i18n.t("server.autoupdate.tf_uploaded") if ok else i18n.t("server.autoupdate.tf_failed")
        else:
            moved = set_aside_profiles(time.time())
            gate = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve()))} clear-to-install"
            r = subprocess.run(HEAVY + ["bash", str(TENTHLEGION / "web" / "iosapp" / "build.sh")], cwd=str(WS),
                               env={**os.environ, "TENTHLEGION_IOS_GATE": gate})
            ok = r.returncode == 0
            if r.returncode not in (0, IN_USE):
                put_back(moved)
            if r.returncode == IN_USE:      # nothing failed: the next tick installs it
                st = load()
                st.setdefault(end, {}).update(pid=None, finished=time.time(), result=None, told=True)
                save(st)
                print(datetime.now().isoformat(timespec="seconds"), end, "app in front, install put off", flush=True)
                return IN_USE
            exp = profile_expiry()
            until = datetime.fromtimestamp(exp).strftime("%m/%d %H:%M") if exp else "?"
            msg = (i18n.t("server.autoupdate.dev_reinstalled", until=until) if ok
                   else i18n.t("server.autoupdate.dev_failed"))
    st = load()
    e = st.setdefault(end, {})
    e.update(pid=None, finished=time.time(), result=msg, told=False)
    if ok:
        e["hash"], e["failed_hash"] = want, None
    else:
        e["failed_hash"] = want        # do not retry the same sources every hour; a new change tries again
    save(st)
    print(datetime.now().isoformat(timespec="seconds"), end, msg, flush=True)
    return 0 if ok else 1


def main(argv) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        print("\n".join(status()))
        return 0
    if cmd == "tick":
        for line in tick():
            print(line)
        return 0
    if cmd == "clear-to-install":       # build.sh asks right before installing: the build may have queued for minutes
        if phone_in_use():
            return 1
        note_install()
        return 0
    if cmd == "apply" and len(argv) > 1 and argv[1] in ("mac", "ios"):
        return apply(argv[1])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
