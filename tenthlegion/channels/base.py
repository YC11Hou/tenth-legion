# SPDX-License-Identifier: MIT
"""The Channel interface and transport-neutral helpers (proxy-aware urlopen, fence-safe message splitting, multipart)."""

import json
import logging
import mimetypes
import re
import urllib.request
import uuid

from core import i18n

log = logging.getLogger("tenthlegion.channels")


def urlopen(req, timeout):
    # urllib.request.urlopen caches the system proxy seen at first use; toggling the VPN later then
    # breaks every send with "Connection refused", so read the current proxy settings on each call.
    return urllib.request.build_opener().open(req, timeout=timeout)


def split_message(text, limit):
    """Cut at newlines, never inside a code fence: an open fence is closed and reopened across chunks."""
    text = text.strip()
    if not text:
        return []
    chunks, fence = [], None
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        head, text = text[:cut], text[cut:].lstrip("\n")
        for m in re.finditer(r"^```(\S*)", head, flags=re.M):
            fence = None if fence is not None else m.group(1)
        if fence is not None:
            head += "\n```"
            text = f"```{fence}\n" + text
            fence = None
        chunks.append(head)
    chunks.append(text)
    return chunks


def multipart(fields, files):
    """Encode FIELDS {name: str} and FILES [(field, filename, bytes)] as multipart/form-data -> (body, content type)."""
    boundary = "tenthlegion" + uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    for k, name, data in files:
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                   f"Content-Type: {ctype}\r\n\r\n".encode("utf-8") + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    tmp.replace(path)


class Channel:
    name = "base"
    retries = False        # run outlives an outage by itself, so being unreachable at start is no reason to stop the service

    def run(self, on_message):
        """Block, delivering each inbound message dict to on_message. Raise to make the service restart."""
        raise NotImplementedError

    def send(self, chat_id, text):
        raise NotImplementedError

    def send_quiet(self, chat_id, text):
        """A reply that must raise no notification banner; channels without the choice send it."""
        self.send(chat_id, text)

    def send_rich(self, chat_id, reply):
        """A reply with media (core.rich.Reply); channels that cannot attach files name the stored paths instead."""
        self.send(chat_id, reply.plain(refs=True))

    def send_report(self, chat_id, text, job, reply=None):
        """A finished dispatch job's report (core.ops.dispatch_watcher); the web page also shows the job's trace. REPLY:
 the same report as a core.rich Reply when it attaches files (the report the job wrote), sent with them."""
        if reply is not None and reply.media:
            self.send_rich(chat_id, reply)
        else:
            self.send(chat_id, text)

    def send_route(self, chat_id, text, rec, options):
        """Where the router sent a message (core.router.notice) plus one-tap reroute to OPTIONS (project names or
 "tenthlegion"); channels without buttons show the /reroute command instead."""
        self.send(chat_id, text + i18n.t("server.base.reroute_hint", id=rec['id'], join='|'.join(options)))

    def typing(self, chat_id):
        pass

    def progress(self, chat_id, event):
        """Live turn progress: {"type": "start"} once, then thinking / text / tool / tool_done steps, then
 {"type": "end", "has_reply": bool} right before the reply is sent. Channels that cannot show it ignore it."""
        pass

    def routed(self, chat_id, msg):
        """MSG was handed entirely to project agents (core.chat route): no reply of the chat session will follow."""
        pass

    def settle(self, chat_id):
        """The conversation is idle (core.chat tick): drop any live turn still shown, whatever path forgot to end it."""
        pass

    def has_pending(self):
        """Messages taken in but not yet handed to the chat worker (core.ops.code_reloader waits for them)."""
        return False

    def download(self, att, dest_dir):
        raise NotImplementedError

    def probe(self):
        """Return a one-line identity string, raising if the token is bad."""
        raise NotImplementedError

    @property
    def chat_id(self):
        """Where user conversation happens and where ad-hoc sends go."""
        raise NotImplementedError

    @property
    def heartbeat_chat_id(self):
        return self.chat_id

    def heartbeat_updated(self):
        """The stored heartbeat report changed (core/heartbeat.py); only a channel with a report view cares."""
