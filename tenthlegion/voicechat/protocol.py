# SPDX-License-Identifier: MIT
"""The link between the listener (mic + speaker) and the Voice channel in the service: JSON lines on a unix socket.

listener -> service: {"type": "say", "id": str, "text": str, "date": epoch}
service -> listener: {"type": "thinking"} | {"type": "speak", "text": str, "kind": "reply|route|report"} | {"type": "idle"}
Python 3.9, stdlib only, so both halves (service python 3.9 and the listener's venv) import it.
"""
import json
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from core import home as jvhome  # noqa: E402 (the data root)

SOCKET_NAME = "link.sock"


def socket_path(state_dir=None):
    base = Path(state_dir) if state_dir else jvhome.state()
    return base / "voicechat" / SOCKET_NAME


def encode(msg) -> bytes:
    return json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n"


def lines(sock):
    """Yield each decoded message from SOCK until it closes; malformed lines are skipped."""
    buf = b""
    while True:
        try:
            data = sock.recv(65536)
        except OSError:
            return
        if not data:
            return
        buf += data
        while b"\n" in buf:
            raw, buf = buf.split(b"\n", 1)
            try:
                yield json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
