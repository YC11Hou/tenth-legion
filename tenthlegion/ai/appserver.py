# SPDX-License-Identifier: MIT
"""One program driven over stdio, JSON lines both ways: `codex app-server`, and (acp.Peer) any Agent Client Protocol program."""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections import deque

START_S = 60
END = object()


class RpcError(RuntimeError):
    """The server refused a request, ended, or did not answer in time."""


class Lost(RpcError):
    """The program no longer has the conversation it was asked to go on with."""


class AppServer:
    NAME, TAIL, HEAD = "Codex", ("app-server",), {}         # HEAD: what every line this program reads must carry

    def __init__(self, program: str, flags: list, cwd: str, env: dict):
        self.proc = subprocess.Popen([program, *flags, *self.TAIL], cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.inbox, self.early, self.errs, self.n = queue.Queue(), deque(), deque(maxlen=40), 0
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=lambda: self.errs.extend(self.proc.stderr), daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                continue
        self.inbox.put(END)

    def hello(self):
        self.ask("initialize", {"clientInfo": {"name": "tenthlegion", "title": "Tenth Legion", "version": "1"}}, START_S)
        self._write({"method": "initialized"})

    def _write(self, d: dict):
        try:
            self.proc.stdin.write(json.dumps({**self.HEAD, **d}) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise RpcError(self.tail() or f"{self.NAME} ended")

    def send(self, method: str, params: dict) -> int:
        """Sends a request without waiting; its answer comes through next."""
        self.n += 1
        self._write({"id": self.n, "method": method, "params": params})
        return self.n

    def ask(self, method: str, params: dict | None = None, timeout: float = START_S) -> dict:
        """The result of one request; what else arrives meanwhile is kept for next."""
        mine, until = self.send(method, params or {}), time.monotonic() + timeout
        while True:
            d = self._take(until - time.monotonic())
            if d is None:
                raise RpcError(f"{self.NAME} did not answer {method} in {timeout:.0f} s")
            if d is END:
                raise RpcError(self.tail() or f"{self.NAME} ended")
            if d.get("id") == mine and "method" not in d:
                if d.get("error"):
                    raise RpcError(self.words(d["error"]))
                return d.get("result") or {}
            self.early.append(d)

    def resume(self, method: str, params: dict, timeout: float) -> dict:
        """Goes on with a kept conversation; Lost when the program does not know it any more."""
        try:
            return self.ask(method, params, timeout)
        except RpcError as e:
            if re.search(r"not found|no rollout|unknown (session|thread)|no such (session|thread)|does not exist", str(e), re.I):
                raise Lost(str(e))
            raise

    def next(self, timeout: float):
        """The next message: a notification, a late answer, END, or None when nothing came."""
        return self.early.popleft() if self.early else self._take(timeout)

    def _take(self, timeout: float):
        try:
            d = self.inbox.get(timeout=max(timeout, 0))
        except queue.Empty:
            return None
        if d is END:
            self.inbox.put(END)
        elif "id" in d and "method" in d:       # it asks for an approval or an answer: nobody is there, the gate decides
            self._write({"id": d["id"], **self.reply(d)})
            return {}
        return d

    def reply(self, d: dict) -> dict:
        return {"error": {"code": -32601, "message": "not available in Tenth Legion"}}

    @staticmethod
    def words(error: dict) -> str:
        return str(error.get("message") or "refused")

    def tail(self) -> str:
        return " ".join("".join(self.errs).split())[-300:]

    def stop(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.proc.poll() is not None:
                return
            try:
                os.killpg(self.proc.pid, sig)
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                return
