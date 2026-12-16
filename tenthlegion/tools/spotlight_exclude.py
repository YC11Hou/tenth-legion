#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Keep high-churn machine-record folders of this repo out of Spotlight.

Spotlight privacy exclusions live in the data volume's VolumeConfiguration.plist
(the same list System Settings > Spotlight > Search Privacy edits). Folders he
searches with mdfind (tenthlegion/state/evidence, tenthlegion/state/media) stay indexed.

 python3 tenthlegion/tools/spotlight_exclude.py status
 python3 tenthlegion/tools/spotlight_exclude.py apply
"""
import glob
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLIST = "/System/Volumes/Data/.Spotlight-V100/VolumeConfiguration.plist"
BACKUPS = REPO / "tenthlegion" / "state" / "backups"

# (repo-relative path or glob, reason); everything else stays indexed.
TARGETS = [
    ("tenthlegion/state/dispatch", "job records / logs / tty, ~9k files, hundreds rewritten per hour"),
    ("tenthlegion/state/logs", "service logs, appended continuously"),
    ("tenthlegion/state/veil", "encrypted backup snapshots, nothing searchable"),
    ("tenthlegion/state/link", "Base connector state, rewritten every few seconds"),
    ("tenthlegion/state/web/job_traces", "per-job trace dumps, ~1.6k machine files"),
    ("tenthlegion/state/ios-build*", "Xcode build products and derived data"),
    ("tests/private", "benchmark sandboxes, tens of thousands of throwaway files"),
    (".claude/worktrees", "agent worktrees, full repo copies created and removed often"),
    ("dev/export", "export copy: a whole repo copy rebuilt often"),
]


def sudo(*args, data=None):
    return subprocess.run(["sudo", "-n", *args], input=data, capture_output=True, check=True)


def read_config():
    return plistlib.loads(sudo("cat", PLIST).stdout)


def targets():
    out = []
    for pattern, reason in TARGETS:
        hits = [h for h in sorted(glob.glob(str(REPO / pattern))) if os.path.isdir(h)] \
            if any(c in pattern for c in "*?[") else []
        for p in hits or [str(REPO / pattern)]:
            out.append((p, reason))
    return out


def covered(path, exclusions):
    return any(path == e or path.startswith(e.rstrip("/") + "/") for e in exclusions)


def status(cfg=None):
    cfg = cfg or read_config()
    ex = list(cfg.get("Exclusions", []))
    for path, reason in targets():
        state = "absent" if not os.path.isdir(path) else ("yes" if covered(path, ex) else "NO")
        print(f"{state:6} {os.path.relpath(path, REPO):34} {reason}")
    others = [e for e in ex if not covered(e, [p for p, _ in targets()])]
    if others:
        print("other exclusions:", *others, sep="\n  ")
    return ex


def apply():
    cfg = read_config()
    ex = list(cfg.get("Exclusions", []))
    missing = [p for p, _ in targets() if os.path.isdir(p) and not covered(p, ex)]
    if not missing:
        print("nothing to add")
        return status(cfg)
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = BACKUPS / f"VolumeConfiguration.plist.{stamp}.bak"
    backup.write_bytes(plistlib.dumps(cfg, fmt=plistlib.FMT_XML))
    cfg["Exclusions"] = ex + missing
    with tempfile.NamedTemporaryFile(dir=BACKUPS, suffix=".plist", delete=False) as tmp:
        tmp.write(plistlib.dumps(cfg, fmt=plistlib.FMT_XML))
    try:
        sudo("cp", tmp.name, PLIST)
        sudo("chown", "root:wheel", PLIST)
        sudo("chmod", "600", PLIST)
    finally:
        os.unlink(tmp.name)
    # mds reads the exclusion list at start; launchd restarts it at once.
    subprocess.run(["sudo", "-n", "killall", "mds"], capture_output=True)
    print(f"backup: {backup}")
    print("added:", *missing, sep="\n  ")
    return status(read_config())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd not in ("status", "apply"):
        sys.exit("usage: spotlight_exclude.py status|apply")
    {"status": status, "apply": apply}[cmd]()
