#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tenth Legion: standalone chat bot (Discord and/or Telegram) + hourly heartbeat, driven by Claude Code CLI.

One process does three things:
receive chat messages (transports live in channels/) and feed each one straight into a long-lived
`claude -p` stream (messages sent mid-task are read at the next step, like typing into the CLI), run the
heartbeat on a fixed schedule (context/HEARTBEAT.md, then the timeline-plan and job-radar skills), and deliver
every result back to the chat.

Entry point only (launchd ai.tenthlegion.bot, tenthlegionctl and HEARTBEAT.md name this file); the runtime is the core/
package and the transports are the channels/ package, see core/__init__.py for the module chain.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.main import main  # noqa: E402

if __name__ == "__main__":
    main()
