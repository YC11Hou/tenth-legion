# SPDX-License-Identifier: MIT
"""Command line + service main loop: one receiver thread per channel, chat workers, dispatch watcher, heartbeat."""

import argparse
import sys
import threading
import time

from channels import build_channels, discord_setup
from initiative import Initiative

from .chat import ChatWorker
from .convhub import ConvHub
from .claude import ClaudeRunner
from .config import CONFIG_FILE, TENTHLEGION, STATE_DIR, load_config, log, read_json, setup_logging, sync_claude_bin, write_json
from .heartbeat import Heartbeat, broadcast, watchdog_tick
from .inboxwatch import InboxWatch
from . import deploy, examtime
from .nightly import Nightly
from .autopush import AutoPush
from . import mergeq
from .starve import Starve, freeze_agents
from .ccwatch import CCWatch
from .ops import (announce_restart, code_reloader, gated_broadcast, mainlines_keeper, release_keeper, token_keeper, veil_keeper, dispatch_watcher, grant_permissions, looks_keeper, overseer_keeper, reminder_keeper, standing_keeper,
                  start_net_backlog)
from . import backlog
from . import memsync
from . import spawn
from . import i18n, onboard, outlet
from .prompts import PromptBuilder
from .sessions import Sessions
from .timeline_auto import AutoRecord
from .timeline_voice import VoiceRecord
from .timeline_watch import SENDER, DetailWatch


def inbox_on(cfg) -> bool:
    """Inbox watch runs when turned on, and never before setup is done: a new install reads no message unasked (2026-12-18)."""
    return bool((cfg.get("inbox_watch") or {}).get("enabled", True) and (cfg.get("onboarding") or {}).get("done", True))


def details_sink(channels, workers, tag="timeline", sender=SENDER):
    """Where messages of the service itself (Timeline details, a page error) go: the web chat if it is on (it shares Discord's session), else the first channel."""
    target = next((c for c in channels if c.name == "web"), channels[0])
    worker = workers.get(getattr(target, "share_with", None)) or workers[target.name]
    key = getattr(target, "session_key", None) or target.chat_id

    def deliver(text):
        worker.q.put({"channel": target.name, "chat_id": target.chat_id, "session_key": key,
                      "message_id": f"{tag}-{int(time.time())}", "sender_id": tag, "sender": sender,
                      "date": time.time(), "text": text, "quoted": None, "attachments": []})
    return deliver


def watch_page_errors(channels, deliver):
    """A new error of the web page (web/crashlog.py PageErrors) becomes a message to Tenth Legion, who finds it before he has to tell."""
    for ch in channels:
        errors = getattr(getattr(ch, "app", None), "page_errors", None)
        if errors:
            errors.tell = lambda line, e=errors: deliver(e.brief(line))


def session_note(channels, workers):
    """A runtime note for the main session's next turn (no turn of its own): what the inbox watch pushed."""
    target = next((c for c in channels if c.name == "web"), channels[0])
    worker = workers.get(getattr(target, "share_with", None)) or workers[target.name]

    def note(text):
        with worker.lock:
            worker.route_notes.append(text)
        try:
            memsync.add_note(text)      # the other conversations hear it with their next message (core/memsync.py)
        except Exception:
            log.exception("memsync note failed")
    return note


class AllWorkers:
    """The main chat workers and every conversation's (core/convhub.py), read afresh on each pass: the reloader waits for
 all of them to be idle, the backlog keeper for none to be busy."""

    def __init__(self, workers, hub):
        self.workers, self.hub = workers, hub

    def __iter__(self):
        return iter(list(self.workers.values()) + (list(self.hub) if self.hub else []))


def start_conversations(cfg, channels, workers, runner, prompts, sessions):
    """The web page's other conversations (core/convs.py): their chat workers live in a ConvHub; the main one shares its
 lane ledger with them, and a conversation deleted for good drops its sessions. None without the web channel."""
    web = next((c for c in channels if c.name == "web"), None)
    if web is None or not hasattr(web, "app"):
        return None
    main_worker = workers.get(getattr(web, "share_with", None)) or workers.get("web")
    hub = ConvHub(cfg, web, runner, prompts, sessions)
    hub.ledger = main_worker.replies() if main_worker else None
    web.hub = hub
    web.app.on_purge = hub.purge
    return hub.start()


def reached(ch) -> str:
    """The channel's own name once it answers. One that keeps trying by itself never takes the page and the rest down with it."""
    try:
        return f"{ch.probe()} online"
    except Exception as e:
        if not ch.retries:
            raise
        log.error("%s cannot be reached, the service goes on without it for now: %s", ch.name, e)
        return f"{ch.name} not reached yet"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--heartbeat-now", action="store_true", help="run one heartbeat in the foreground and exit")
    ap.add_argument("--print-prompt", action="store_true", help="print the generated system prompt and exit")
    ap.add_argument("--send", metavar="TEXT", help="send a test message to the first allowed chat and exit")
    ap.add_argument("--grant", action="store_true", help="trigger all macOS privacy prompts once and report")
    ap.add_argument("--heartbeat-dry-run", action="store_true",
                    help="run all heartbeat steps read-only; replies go to state/dryrun_last.json, not the chat")
    ap.add_argument("--watchdog", action="store_true", help="one watchdog tick (see watchdog_tick)")
    ap.add_argument("--probe", action="store_true", help="check every configured channel's token and exit")
    ap.add_argument("--web-enroll", action="store_true",
                    help="issue a one-time code (15 min) for registering a passkey on the web page; also sent to chat")
    ap.add_argument("--web-session", action="store_true",
                    help="mint a web session token for local debugging (curl -b jv_session=TOKEN)")
    ap.add_argument("--discord-setup", metavar="BOT_TOKEN",
                    help="bootstrap Discord: find the server, create channels, write the block into config.local.json")
    args = ap.parse_args()
    started = time.time()

    setup_logging()
    spawn.use()
    if args.discord_setup:
        path = CONFIG_FILE
        cfg = read_json(path, {})
        block = discord_setup(args.discord_setup)
        cfg["discord"] = block
        cfg["channels"] = ["discord"] + [c for c in cfg.get("channels", []) if c != "discord"]
        write_json(path, cfg)
        print(f"discord configured: server '{block['guild_name']}', owner {block['allowed_user_ids'][0]}, "
              f"#tenthlegion-chat={block['chat_channel_id']}, #tenthlegion-heartbeat={block['heartbeat_channel_id']}")
        print(f"channels now: {cfg['channels']}")
        return
    cfg = load_config()
    if args.web_enroll or args.web_session:
        sys.path.insert(0, str(TENTHLEGION / "web"))
        from server import WebApp
        app = WebApp(cfg, STATE_DIR / "web")
        if args.web_session:
            print(app.auth.new_session("cli-debug"))
            return
        first = not app.auth.state()["enrolled"]
        code = app.auth.new_enroll_code()
        where = f"{app.local} on this Mac" + (f" (or {app.origin} on another device)" if app.origin != app.local else "")
        print(f"passkey enrollment code: {code} (valid 15 min, one device)\nopen "
              f"{where if first else f'{app.origin} on the device'} and choose "
              + i18n.t("ui.index.enrollPasskey"))
        broadcast([c for c in build_channels(cfg) if c.name != "web"],
                  i18n.t("server.main.enroll", pin=code, origin=app.origin))
        return
    channels = backlog.guard_channels(build_channels(cfg))   # a send cut by the network is kept and resent
    prompts = PromptBuilder(cfg)
    runner = ClaudeRunner(cfg)

    if args.probe:
        for ch in channels:
            print(ch.probe())
        return

    if args.print_prompt:
        print(prompts.build(main_session=True, heartbeat=False))
        return
    if args.send:
        broadcast(channels, args.send)
        return
    if args.heartbeat_now:
        Heartbeat(cfg, channels, runner, prompts).run_once(forced=True)
        return
    if args.grant:
        grant_permissions(cfg, channels)
        return
    if args.heartbeat_dry_run:
        Heartbeat(cfg, channels, runner, prompts).run_dry()
        return
    if args.watchdog:
        watchdog_tick(cfg, channels, runner, prompts)
        return

    onboard.settle_timeline()
    sync_claude_bin(cfg)
    for ch in channels:
        log.info("%s, model=%s, workspace=%s", reached(ch), cfg["model"], cfg["workspace"])
    sessions = Sessions(cfg)
    announce_restart(channels, sessions)
    receivers, workers = [], {}
    for ch in sorted(channels, key=lambda c: hasattr(c, "share_with")):   # session owners first
        primary = workers.get(getattr(ch, "share_with", None))
        if primary:
            # A channel without its own session (the web page) joins the conversation of the one it shares with.
            primary.attach(ch)
            ch.session_key = primary.ch.chat_id
            worker = primary
        else:
            worker = ChatWorker(cfg, ch, runner, prompts, sessions)
            worker.start()
            workers[ch.name] = worker
        t = threading.Thread(target=ch.run, args=(worker.put,), name=f"recv-{ch.name}", daemon=True)
        t.start()
        receivers.append(t)
    hub = start_conversations(cfg, channels, workers, runner, prompts, sessions)   # Multiple conversations: one worker per conversation
    threading.Thread(target=dispatch_watcher, args=(channels,), name="dispatch-watcher", daemon=True).start()
    threading.Thread(target=standing_keeper, args=(channels,), name="standing-keeper", daemon=True).start()
    threading.Thread(target=examtime.run_watch, name="exam-watch", daemon=True).start()
    threading.Thread(target=reminder_keeper, args=(channels,), name="reminder-keeper", daemon=True).start()
    threading.Thread(target=overseer_keeper, args=(channels,), name="overseer-keeper", daemon=True).start()
    threading.Thread(target=looks_keeper, args=(channels,), name="looks-keeper", daemon=True).start()
    threading.Thread(target=veil_keeper, name="veil-keeper", daemon=True).start()   #: records veiled in place
    threading.Thread(target=token_keeper, args=(channels,), name="token-keeper", daemon=True).start()   # token use, weekly pace
    threading.Thread(target=mainlines_keeper, args=(prompts,), name="mainlines-keeper", daemon=True).start()   # main lines kept current
    threading.Thread(target=release_keeper, args=(channels, session_note(channels, workers)), name="release-keeper", daemon=True).start()   # major releases in his directions
    if cfg.get("timeline_details_watch", True):
        DetailWatch(cfg, details_sink(channels, workers)).start()
    watch_page_errors(channels, details_sink(channels, workers, "page-error", i18n.t("server.crashlog.sender")))
    if inbox_on(cfg):
        InboxWatch(cfg, channels, note=session_note(channels, workers)).start()   # new SMS / mail pushed in minutes
    if cfg.get("timeline_auto", True):
        AutoRecord(cfg).start()     # matters that pop up and get dispatched land in the Timeline by themselves
    if cfg.get("timeline_voice", True):
        VoiceRecord(cfg).start()    # voice work on a plan row opens and pauses that row by itself (core/timeline_voice.py)
    heartbeat = Heartbeat(cfg, channels, runner, prompts)
    initiative = Initiative(cfg, channels=channels)
    heartbeat.initiative_wake = initiative.wake
    heartbeat.start()
    Starve(cfg, channels, freeze=freeze_agents, watch_disk=True).start()   # starvation and a full disk (core/starve.py, core/disk.py)
    CCWatch(cfg).start()                # a menu-bar Control Center panel stuck closing is freed in seconds (core/ccwatch.py)
    every = AllWorkers(workers, hub)
    start_net_backlog(cfg, channels, every, heartbeat)   # Network backlog: collect, audit, finish
    initiative.start()
    Nightly(cfg, channels).start()      # the full benchmark suite once a night, failures to chat (core/nightly.py)
    AutoPush(cfg, channels).start()     # periodic GitHub push with privacy check, only with headroom
    mergeq.Keeper(lambda text: [gated_broadcast([c for c in channels if c.name != "web"] or channels, l, "mergeq") for l in outlet.queue_lines(text)]).start()   # handed-in branches go up together
    deploy.Service(started).ready()     # service.json: what redeploy reads back (pid, start, head), core/deploy.py
    if cfg.get("auto_reload", True):
        threading.Thread(target=code_reloader, args=(every, channels), kwargs={"started": started},
                         name="code-reloader", daemon=True).start()
    # A dead receiver (bad token, 15 min without a poll) ends the process so launchd restarts it.
    while all(t.is_alive() for t in receivers):
        time.sleep(5)
    log.error("a channel receiver stopped, exiting for launchd restart")
    sys.exit(1)
