#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""AI Legion: standalone chat bot (Discord and/or Telegram) + hourly heartbeat, driven by Claude Code CLI.

One process does three things:
receive chat messages (transports live in channels/) and feed each one straight into a long-lived
`claude -p` stream (messages sent mid-task are read at the next step, like typing into the CLI), run the
heartbeat on a fixed schedule (context/HEARTBEAT.md, then the timeline-plan and job-radar skills), and deliver
every result back to the chat.

Entry point only (launchd ai.tenthlegion.bot, tenthlegionctl and HEARTBEAT.md name this file); the runtime is the core/
package and the transports are the channels/ package, see core/__init__.py for the module chain.
"""
import os
import sys
from pathlib import Path


def lean_memory(env=None, execve=os.execve):
    """Start over once, same pid, with an allocator that gives freed memory back. macOS keeps freed large blocks for
 itself and only reads this switch at process start (2026-12-24: 160-190 MB of a 664-711 MB service was empty blocks;
 malloc_zone_pressure_relief frees nothing there). ~10 % more CPU in allocations; children inherit it."""
    env = os.environ if env is None else env
    if sys.platform != "darwin" or "MallocSpaceEfficient" in env:
        return
    try:
        execve(sys.executable, [sys.executable, *sys.argv], {**env, "MallocSpaceEfficient": "1"})
    except OSError:
        pass            # memory only: the service starts as it is


if __name__ == "__main__":
    lean_memory()       # before anything is loaded

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.main import main  # noqa: E402

if __name__ == "__main__":
    main()
