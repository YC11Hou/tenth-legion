#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Refuse a commit whose index would undo recent commits (pre-commit gate).

Agents commit their own hunks through a temporary GIT_INDEX_FILE built from HEAD (`read-tree HEAD`). When that index
was built long ago (a commit frozen for hours, with indexes built hours earlier still pending), every
file other commits changed since is still at its old version there, so the commit silently reverts them (starve.py,
runlock.py deleted, governor.py rolled back). Signature: a staged path whose content (or absence) equals the version of
an earlier commit while HEAD has moved on from it.

 python3 dev/tools/stale_index.py exit 0 clean, 1 stale (lists path, the commit it would undo)
 ALLOW_REVERT=1 git commit... an intended revert
"""
import os
import subprocess
import sys

DEPTH = 40          # recent commits searched for the version the index still holds


def git(*args, ok=(0,)):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode in ok else None


def tree(rev) -> dict:
    """path -> blob id of every file in REV (one git call per commit, not per path)."""
    out = git("ls-tree", "-r", "--full-tree", rev) or ""
    return {line.split("\t", 1)[1]: line.split()[2] for line in out.splitlines() if "\t" in line}


def stale(depth=DEPTH) -> list:
    """[(path, commit that changed it after the index's version, subject)]."""
    changed = [p for p in (git("diff", "--cached", "--name-only", "--no-renames", "HEAD") or "").splitlines() if p]
    if not changed:
        return []
    staged = {}
    for line in (git("ls-files", "-s", "--", *changed) or "").splitlines():
        staged[line.split("\t", 1)[1]] = line.split()[1]
    revs = (git("rev-list", f"--max-count={depth + 1}", "--first-parent", "HEAD") or "").split()
    trees = [tree(r) for r in revs]
    out = []
    for path in changed:
        mine = staged.get(path)
        for i in range(len(revs) - 1):
            if trees[i + 1].get(path) == mine and trees[i].get(path) != mine:
                subj = (git("log", "-1", "--format=%h %s", revs[i]) or "").strip()
                out.append((path, revs[i][:10], subj[:90]))
                break
    return out


def main():
    if os.environ.get("ALLOW_REVERT") == "1":
        return 0
    hits = stale()
    for path, rev, subj in hits:
        print(f"stale index: {path} would go back to its version before {subj}")
    if hits:
        print("stale index: this index was built before those commits; rebuild it on HEAD (read-tree HEAD, then add only "
              "your own changes) — committing it would undo them (ALLOW_REVERT=1 for an intended revert)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
