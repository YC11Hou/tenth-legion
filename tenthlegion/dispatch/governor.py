# SPDX-License-Identifier: MIT
"""Resource governor: how many dispatched agents run at once is decided by this Mac's live headroom, not
by a fixed number; when the machine is struggling some agents are paused (frozen, not cancelled) and brought back
by themselves once it has room again.

Once several agents ran at once and a 16 GB Mac lagged:
dispatch has no queue on purpose, so nothing looked at the machine.
His rule: allocation follows the computer's own performance and memory; when it cannot keep up, park some agents
for a while instead of dispatching less, and when the computer gets bigger the limit grows by itself.

1. Measure (every watcher tick, free): physical RAM, available memory (free + inactive + speculative pages, the same
 formula as the global CLAUDE.md), the kernel's memory-pressure level, swap use, the 1-minute load average and the
 core count; plus each live job's process tree (claude and everything it started): resident memory and CPU.
2. Judge, with every threshold a fraction of this machine's own size so a bigger Mac gets a higher ceiling with no
 edit: `tight` (available < RESERVE, kernel pressure critical, warn while one more agent would push available under
 RESERVE, paging to disk >= PAGING_TIGHT, load >= LOAD_MAX x cores whatever the idle CPU, or load >= LOAD_HIGH x
 cores with no idle left), `room` (pressure not critical, available >= 1.25 x RESERVE + START_NEED,
 load <= LOAD_OK x cores), otherwise `hold` (hysteresis against flapping).
 Paging is the rate pages move to and from the swap file, never how full that file is: macOS grows and shrinks it
 with its use, so its fill sits near 85% whatever is swapped (ending 14 agents took swap from
 9.3 / 11.0 to 6.9 / 8.0 GB, 2.4 GB less, and the fill rose from 85% to 87%: still "thrashing", agents still
 frozen, while 0-17 pages/s moved). Paging and load per core are verdicts of their own (2026-11-29, load 198).
 Pressure warn alone is not a verdict: a 16 GB Mac once sat at warn all morning with ~3 GB available
 and one agent running, so a rule keyed on warn held every second job and never released it.
3. Act, at most one action per ACT_GAP_SEC so each step's effect shows before the next:
 1. tight -> pause one running agent: SIGSTOP its whole tree (it keeps its memory and its place, uses no CPU, and
 its idle pages are what macOS compresses or swaps first). Unasked Initiative work goes first, then the newest.
 At least MIN_ACTIVE agents always keep running, so work never stops altogether.
 2. room -> resume one paused agent (SIGCONT), the user's work before Initiative, oldest first; a paused agent stays
 paused at least MIN_PAUSE_SEC.
 11. Heavy lock: simulators / xcodebuild / XCUITest run for one
 agent at a time; a heavy run starts only while judge is not tight for heavylock.NEED, and the job holding the
 lock is paused last (freezing it would stall every agent queued behind it). `dispatch.py governor` shows it.
 While others queue, the holder (its job also found by a pid-only tests/run.py holder's environment)
 is paused last, and a frozen holder never keeps the queue waiting (item 13: resumed with room, else revoked).
 13. Freeze until enough, recognise outside stops, never let a frozen holder stall a lock (five tests/run.py, load 434, the service starved while the governor froze one agent per 45 s, and jobs
 stopped from a terminal still showed "running"): tight freezes down to capacity in one tick; severe (severe_why:
 load per core at LOAD_SEVERE, pressure critical, paging at PAGING_FULL, the service starving per core/starve.py)
 freezes every agent that may be frozen at once (pinned ones and MIN_ACTIVE excepted); a job whose claude is
 SIGSTOPped with no pause record (stopped_ext) is shown as paused (external SIGSTOP), not counted running, never
 resumed by the governor. Locks (held_locks: heavy = heavylock.py, testrun = runlock.py): a holder frozen (by
 the governor, by hand, from outside) while others queue is resumed when there is room and
 the governor froze it, else its run is ended (revoke, heavylock.revoke) so the lock goes on and a frozen agent
 never boots a simulator again when continued; `dispatch.py pause` on a holder frees its lock the same way.
 emergency is the service's starvation self-check's freeze: every non-pinned agent at once. While the service
 starves nothing frozen is let go, and while any agent is stopped from outside or the Mac is past the severe
 line the "nobody runs, one always runs" rule is off (under an outside stopper it let one go each
 tick into load 152).
 12. Strays (a job frozen at 21% CPU, orphaned test servers at ppid 1): what a job started that left
 its claude tree (setsid'd test page servers, Playwright WebKit, automation Chrome) carries DISPATCH_JOB in its
 environment; process_table reads it with the one `ps -E` call, and pause / hold / refreeze stop those processes
 with the tree and resume continues them (strays; never a dispatch worker it launched or another job's process).
 10. Park = what a pause becomes (the user a freeze is for a very short
 wait only, a longer one ends the process and continues the session later). A frozen tree keeps its memory: its
 pages only go to the compressor and swap. Whatever froze it and whatever the verdict, a tree frozen
 park_after seconds has its claude ended (park), the job kept live with `paused.kind == "park"` and its
 `manual` / `for` unchanged; its worker waits like a held start and, once let go by the same rules, continues in
 the same session (dispatch.work, PARK_RESUME). All that are due go in one tick, outside ACT_GAP_SEC. Until
 then every --for pause was left out and one was parked per gap: a dozen held memory for 1 to 9 hours.
 Making way for another job is parked after MAKE_WAY_PARK_SEC, the rest after PARK_AFTER_SEC. A step that is
 writing (writers: git commit / push..., a held *.lock file, a Notes write, a redeploy) is continued alone and
 finishes first, at most WRITE_MAX_SEC. An open permission dialog is never parked.
 14. Few and finished instead of many and frozen (the user 22 agents live, 18 of them 101 h old and
 89 h of it frozen): a start needs real room for one more (START_NEED, agents still starting counted: starting) and
 its turn in the line (in_line, lineup.py: whom he waits on at hand, what he said is urgent, what he handed over, then
 by how near its matter is to closed, waiting counted), also when the Mac is merely not tight. The long wait of rule 4
 never overcommits: overdue needs real room for one more as well. On CPU load alone agents are lowered first,
 and then only those that really burn CPU are frozen. place = where each waiting job stands, for the panel.
 A frozen first one never shuts the line (seven rounds of room with nobody let go): going on takes no
 memory it holds already, and in its minimum pause only what it lacks of START_NEED is kept for it before the next.
 retell judges the reason shown beside it again once a minute (2026-12-16: "a priority job runs" stood for hours).
 15. A cap on agents open at once, running and frozen together (open_cap / full;; room alone let one more in whenever the Mac had a quiet minute, and everything begun stayed
 open). At the cap a new or closed one waits in the line of 14 and starts by itself when a place is free; one already
 open goes on as before; nothing is ended for the cap. One more place for a job he is waiting on at hand or a relief job.
 A job marked urgent starts the moment it is dispatched, past the cap and whatever the line (rush), and `prio` lets any
 held one go at once.
 One that only waits for a result (only_waits) takes no place until it is woken; memory and CPU are measured, so what
 its session keeps still counts there. How fast the week's quota goes never lowers how many run.
 16. What he is told is what happened: ps timed out at load 462, so "resumed" reached no process, the
 record was cleared and the panel then blamed an outside SIGSTOP. resume keeps the record while the process tree
 cannot be read; a round without a process table does nothing. A pause for a low weekly quota is judged again by a
 fresh reading of the account signed in now (requota); one that also waits for a job keeps waiting for it.
 17. What he handed over himself goes first and stops last. Of the 129 times his were frozen on 12/22-23, 76 stood beside a running job only
 marked urgent, 10 beside a lower one, 18 more were only short of room for one MORE. Now: while a lower agent runs, his
 keep going, also when severe (that one stops first, his the round after); with none left his stop only for a Mac short
 in itself (judge at need 0). A start of his that has no room freezes running lower agents for it (step_back), counts
 HIS_NEED beside the whole reserve and never waits for a storm longer than HIS_WAIT_SEC. Those frozen for it
 go on in the same process once it is up, unless their memory is what it lacks (19 b). It still waits while memory is under the
 reserve and freezing gives too little back: a SIGSTOP returns nothing by itself.
 18. In his test or interview (examtime.silence) nothing starts and nothing waiting or paused goes on, whatever room there is
 and whoever asks (two heavy jobs were paused for his interview, the place went to a queued one,
 which logged another user in on his Mac): fits / admit hold a start, decide leaves what waits as it is, resume, the
 one way out of every pause, refuses. Only what he names meanwhile goes (named; `resume JOB --said "<his words>"`).
 What runs and could move his screen or load the Mac is stopped by the next tick: a job with a tool that takes the front, a browser,
 simulator, build or another user's session in its processes, a Mac-wide lock, BUSY_CPU or HOG_FRAC. The rest goes on.
 Its record says `exam`; a pause by hand, for another job or at the front gate keeps its own. The first tick after the
 end lets go by the usual rules. State: exam.json, no memory of its own.
 19. His new job gets going, a short one is finished first, making way has an end (M0195, 2026-12-25; ten of his sixteen new ones
 took over a minute on 12/24, ef8c made way 473 min, c811 waited for a lock held by one paused for it):
 a. A start of his (fresh) or a short job of his (quick: estimated and so far at work under QUICK_SEC) ends a lower one for its
 place when places are short (place_for), session kept; with none lower it has one place past the cap (spot),
 and where that is not to be had a start takes the place of an older one of his (older). The memory
 rules stay (over_total, over_share, just_ended for any but the one ended for it): his_fit judges the start, give_way / relieve bring the count down again. What it lacks is said (lacks).
 b. A lower one frozen for it ACT_GAP_SEC ago that gave too little back is ended: a SIGSTOP returns no memory by itself.
 c. `pause --for` ends when that job ends, is itself paused HAND_BACK_SEC, or after MAKE_WAY_MAX_SEC (give_back): the job then
 stands in the line. Meanwhile nothing lower goes on (behind). A line he took off standing is never handed back.
 d. A lock whose holder is paused goes to the next at once (yield_locks, frozen_holds).
 e. Nothing lower starts or goes on while one of his stands in the line (his_first), an urgent one included: his goes first or
 nobody does; its place, its memory and the overdue rule wait too. A start of his does not wait ENDED_WAIT_SEC out (cooling),
 only for the memory measured. Nobody at work for IDLE_FILL_SEC: one lower one goes on alone meanwhile. DEMAND_FULL,
 OPEN_MIN and one ended a round stay as they are.
 20. AI Legion's own budget (budget, M0007 2026-12-26): RAM less what his apps, macOS and other programs really hold. Past it a lower
 start waits unless it fits beside the agents at work (over_budget; what he handed over, is at, or brings the load down does
 not), a frozen session is ended after OVER_PARK_SEC, a browser whose job's session ended is closed (idle_browsers).
 No agent at work is ended for the budget; give_way and relieve stay the only ones that do that.
 b. A job a transcription he waits for runs in (speaking) is neither lowered, frozen nor ended while the Mac is only under the
 reserve; the others are. A real shortage (speech_fits) stops it like any other. 2.2 of 2.4 GB, only his left,
 frozen after two minutes and ended with its 2.5 GB, the transcription gone; 22:12:47: ended at 5.4 GB, before proofreading.
 3. A job about to start while the machine is tight does not launch its claude yet (admit, called by the worker):
 it waits as a held start and is released like a paused one. A new agent is the costliest moment (claude plus
 its MCP servers), so holding it frees real memory where freezing a running one cannot.
 4. No endless wait: a held start or auto-paused agent of the user's waits at most HOLD_MAX_SEC, then it runs anyway
 unless the machine is in real danger (pressure critical, available < RESERVE_MIN / 2, paging >= PAGING_FULL, or a
 lagging CPU:); one let through this
 way is not paused again for HOLD_MAX_SEC. Initiative work keeps waiting.
 5. Priority tiers (the Timeline's main line first, standing projects middle, AI Legion's own changes
 last): 0 = urgent (`dispatch.py run --urgent`, `dispatch.py prio JOB`, what the user hands over in chat himself,
 router new / follow and the chat session's own `run` / `follow` (a fix he asked for sat
 held 10 min behind a standing line), or its project is what the Timeline's running in-progress row routes to, read
 every FOCUS_TTL), 1 = high (registry row `priority: high`, e.g. a project watching a job site
 replies,), 2 = normal (default), 3 = low (`priority: low`; the AI Legion workspace itself by
 default), 4 = Initiative. Tier 0 is first in line; since 12/19 it too starts only with room for one more (
 a Mac that does not slow down comes first, urgent work too) and is paused only after every lower tier; while a tier-0 job runs,
 normal and lower tiers start only when there is room (they do not cut in) and the overdue release waits for
 them, while a high one still comes back after HOLD_MAX_SEC; pausing takes the highest tier number first.
 9. Never frozen (pinned, pin): only a job serving his current own ◐ row (row named in its task, or its project is
 the main line), one the user marked urgent (`--new "urgent: ..."`, the router's open-now split, `prio`, an explicit
 `--urgent`, or a task handed over in chat whose head says urgent: said_urgent), or a relief job that brings the load down (closing browsers, stopping a test loop, ending stray
 processes: RELIEF_RE on the head of its task), or a hot matter (hot / mark_hot, a hard deadline
 within 48 h in the matter's tasks or follow-ups, or a follow-up in his own words within 2 h; a project's jobs of
 the last day are one matter, AI Legion's own workspace excepted). Other tier-0 work he handed over in chat stays first in line but
 is frozen, newest first and after every lower tier, when the Mac is really tight, and waits as a held start
 while tight (with every job handed over in chat marked unfreezable, only AI Legion's own job
 was left to freeze under heavy load - and it was the very job closing browsers and test loops). A pinned job
 frozen earlier is resumed on the next tick. Also pinned: a job the user is waiting on at hand (`present`: his follow
 answers its open question in pending's asks, or says ready / I'm here / tapping now (PRESENT_RE);
 a login continuation sat held 3 min while the user held the phone for a 60 s push). A continuation (follow on
 an ended job) inherits its job's pins (carried_pin).
 6. Making way is a pause, never a kill: the tree is SIGSTOPped with `manual` set; it resumes by itself once OTHER (or, without --for,
 every other running agent) has ended, or at once with `dispatch.py resume JOB`; room / overdue never touch it.
 OTHER counts as running while a continuation of it runs (or it failed / was lost < CARRY_GRACE ago), and an
 urgent follow (router, chat) into the paused job never lifts the pause (prioritize).
 7. Front gate (frontgate.py): a job whose foreground call waits at the gate carries a manual pause with gate=True
 (`dispatch.py pause JOB --front` sets the same by hand, hand=True); it resumes once the gate opens, or once the
 job is exempt (frontgate.serves: it serves what the user is doing, or is urgent; `prio` lifts it at once),
 a hand-set one only by `resume` / `front allow`.
 8. A job serving what the user is doing now (frontgate.serves: his own ◐ row named in its task, or an open /
 hand-over ask he gave in chat) is marked urgent (tier 0) when it starts (fits) and on every tick
 (mark_serving), so it is never held or frozen for room.
4. The worker (dispatch.work / work_terminal) reads the job's `paused` field: frozen time does not count toward the
 run cap (Deadline), the stall detector or the startup fallback. abort / kill_tree send SIGCONT so a frozen tree
 dies at once. One chat line per pause / resume / held start to the chat the job came from; the task panel row
 shows the pause in place of the "now doing" label.
Record on the job: `paused` = {since, why, kind: run | start, rss_mb, told} while paused; `paused_secs` total;
`paused_log` (last PAUSE_LOG). State: state/dispatch/governor.json (last action, last snapshot).
`dispatch.py governor [--dry]` prints the snapshot, capacity, each job's footprint and what a tick would do.
DISPATCH_GOVERNOR=0 turns it off. Python 3.9 compatible (imported by the AI Legion service).
"""
from __future__ import annotations

import ctypes
import functools
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import frontgate  # noqa: E402 
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))   # tenthlegion/: core.i18n
import eta  # noqa: E402 (how long a job has really run)
import lineup  # noqa: E402 (the order of the waiting line)
from core import examtime  # noqa: E402 (is he in a test / an interview)
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 (interface language of the chat lines)
from core import localtz  # noqa: E402 record clock (config record_timezone)
from core import steady  # noqa: E402 the state file is rewritten every few seconds

TZ = localtz.STORE
GB = 1 << 30
RESERVE_FRAC, RESERVE_MIN = 0.15, 2 * GB     # memory kept free for the user's own apps: 15% of RAM, at least 2 GB
# Where these lines come from (tenthlegion/state/media/load/samples-20261216.jsonl, one merge batch on
# 10 cores, every 5 s): under load 20 the web page answered within 18 ms; past it, with the CPU 0% idle for 2 min, up to 7160 ms.
# With 10% or more idle it always answered within 25 ms. Stop new work at 1.3 x cores and lower agents at 1.6 x even with idle CPU.
# The same 164 units again under these lines (09:33:55-09:38:00): load at most 17.3, web at most 20 ms, 125 units done in the
# time in which the old gate did 35 at load 102.
LOAD_HIGH = float(os.environ.get("DISPATCH_LOAD_HIGH") or 1.3)   # x cores: past this his foreground lags
LOAD_OK = float(os.environ.get("DISPATCH_LOAD_OK") or 0.9)       # x cores: below this another agent fits
# Pages/s to and from the swap file. A 16 KB page read takes about 0.1 ms on this SSD: 1500/s keeps a waiting app off the
# CPU 15% of the time. This Mac's mean over 35 h was 100/s, a busy evening 0-1400 (2026-12-15).
PAGING_TIGHT = float(os.environ.get("DISPATCH_PAGING_TIGHT") or 1500)
PAGING_FULL = 4 * PAGING_TIGHT
# Pages/s taken out of the memory compressor: memory is short long before anything reaches the swap file (
# 10,000 a second and WeChat answering in 0.3-0.4 s while every other measure said room; 1,000 once it was over)
DECOMP_TIGHT = float(os.environ.get("DISPATCH_DECOMP_TIGHT") or 8000)
DECOMP_BATCH = DECOMP_TIGHT * 0.6
SWAP_FULL = float(os.environ.get("DISPATCH_SWAP_FULL") or 0.85)   # of the swap file: nearly full
FSEV_TIGHT = float(os.environ.get("DISPATCH_FSEV_TIGHT") or 50)  # fseventsd %CPU: a file-event storm (110%)
FSEV_BATCH = FSEV_TIGHT * 0.6                                     # no further batch work past this
LOAD_MAX = float(os.environ.get("DISPATCH_LOAD_MAX") or 1.6)     # x cores: past this tight even with idle CPU, and no test run starts
LOAD_SEVERE = float(os.environ.get("DISPATCH_LOAD_SEVERE") or 3.0)   # x cores: past this every agent that may be frozen is, at once
PIN_FULL = int(os.environ.get("DISPATCH_PIN_FULL") or 2)   # never-freeze jobs kept at full speed while tight; the rest wait
RUNAWAY_SEC = float(os.environ.get("DISPATCH_RUNAWAY_SEC") or 300)   # a scan an agent left running this long is lowered
RUNAWAY_CPU = 50.0
SCAN_RE = re.compile(r"(^|/)(grep|egrep|rg|ugrep|ag|ack|find|fd|du|mdfind|locate)$")
PRIO_DARWIN_PROCESS, PRIO_DARWIN_BG = 4, 0x1000
IDLE_MIN = float(os.environ.get("DISPATCH_IDLE_MIN") or 20)    # % CPU idle: above this a high load is niced agents queued, not lag
IDLE_ROOM = float(os.environ.get("DISPATCH_IDLE_ROOM") or 30)  # % CPU idle: over LOAD_OK another agent (hours) starts only above this
IDLE_FREE = float(os.environ.get("DISPATCH_IDLE_FREE") or 40)   # % CPU idle: from here load1 up to LOAD_MAX is an echo (4.6 threads at work, a page answered in 34 ms)
IDLE_BATCH = float(os.environ.get("DISPATCH_IDLE_BATCH") or 20)   # % CPU idle: a test unit (seconds, niced) starts only above this
ACT_GAP_SEC = float(os.environ.get("DISPATCH_GOV_GAP") or 45)
WAY_END_SEC = 12.0           # frozen for a start of his, memory still short and nothing else to freeze: ended this long after, not ACT_GAP_SEC
WAY_NEXT_SEC = 4.0           # one ended for it: its place and memory are back, so the next round may take the next (6ba8)
SOON_SEC, SOON_FOR = 5.0, 120.0   # rounds this close together while a start of his has stood less than SOON_FOR
MIN_PAUSE_SEC = float(os.environ.get("DISPATCH_GOV_MIN_PAUSE") or 120)
HOLD_MAX_SEC = float(os.environ.get("DISPATCH_GOV_HOLD_MAX") or 600)   # the user's held start never waits longer
PARK_AFTER_SEC = float(os.environ.get("DISPATCH_GOV_PARK") or 600)   # frozen this long: end its session
# --for pauses of December 2026 (20): 15% were over within 60 s, none more within 300 s, median 69 min. Past a minute it is long.
ENDED_WAIT_SEC, JUST_IN_MB = 300, 1024
BOUNCE_SEC = 60              # frozen again this soon after it was let go: it does not fit beside what runs, its session is ended
MAKE_WAY_PARK_SEC = float(os.environ.get("DISPATCH_GOV_PARK_WAY") or 60)
MAKE_WAY_MAX_SEC = float(os.environ.get("DISPATCH_GOV_WAY_MAX") or 1800)   # `pause --for` at most this long (12/24: 473 min)
HAND_BACK_SEC = 60.0         # the job it makes way for is paused itself this long: the room is of no use to it
QUICK_SEC = float(os.environ.get("DISPATCH_QUICK_MIN") or 20) * 60   # a job of his this short goes before his longer ones
WRITE_MAX_SEC = float(os.environ.get("DISPATCH_GOV_WRITE_MAX") or 600)   # a write in progress delays a park at most this long
FROZEN = ("run", "park")     # paused kinds whose time does not count toward the run cap or the stall clocks
FOCUS_TTL = 300              # how long the Timeline's running row (the main line) is cached
TIERS = {"high": 1, "normal": 2, "low": 3}
TIMELINE = Path(__file__).resolve().parents[2] / "skills" / "timeline"
MIN_ACTIVE = 1
JOB_DEFAULT = 600 << 20      # an agent's typical footprint before any has been measured
JOB_CLAMP = (300 << 20, 8 * GB)
# What a start or a continuation takes, the one figure for giving out, the line and what is kept beside the reserve. Every start
# measured - (29 jobs, 47 of 173 starts), first 10 min: typical use median 280 MB, 77 % at most 600; peak
# median 450, p75 782 (tests; the reserve, loadgate and the freeze carry those). The line used the running jobs' median until 12/23.
START_NEED = JOB_DEFAULT
OPEN_FRAC = 0.20             # of RAM: what agents can have beside his apps, AI Legion and macOS (12/16: 3.1-3.9 of 16 GB, 4 reads)
# What the whole Mac asks for against its RAM: his apps, macOS and all of ours, without file cache (`asked_of`). 18 of
# 16 GB with six agents, 2 GB of it theirs, while `available` said 4 GB and room for more; nothing had counted it before. Every 5 s under 18 GB 2,200 pages a second
# came back out of the compressor, over it 4,500. His apps, macOS and AI Legion alone ask for 16.3: 1.08 leaves two or three agents.
DEMAND_FULL = float(os.environ.get("DISPATCH_DEMAND_FULL") or 1.08)
# AI Legion's own budget (M0007, 2026-12-26): RAM less what his apps, macOS and other programs hold, from the guard's line a minute
# (batchguard.mem.jsonl). 12/25-26, bursts over 10 s an hour outside the night: ours 4-5 GB 5, 6 GB 10, 9 GB 18, while 0 to 5
# agents made no order at all: what they weigh together counts, not how many they are. With his apps at 10.8 of 16 GB nothing is
# left on paper, so agents keep BUDGET_MIN of RAM: two of the usual size, or one that runs tests.
BUDGET_MIN = float(os.environ.get("DISPATCH_BUDGET_MIN") or 0.10)
MEM_NOTE_SEC = 300           # an older line says nothing: only the other rules hold then
IDLE_FILL_SEC = 180.0        # nobody at work this long although one of his waits: one lower goes on meanwhile
OVER_PARK_SEC = 300          # past it a frozen agent is ended after this long, whatever froze it (12/24-26: 123 of 137 freezes were over by then)
IDLE_BROWSER_SEC = 1800      # past it the browser of a job whose session ended this long ago is closed
OPEN_MIN = 2                 # places left however much his apps ask for (12/24-25: 2 open 19 first bursts an hour, 5 open 39)
OPEN_MAX = int(os.environ.get("DISPATCH_OPEN_MAX") or 0)    # agents open at once, 0 = OPEN_FRAC of RAM / START_NEED (16 GB: 5)
WAIT_SETTLE_SEC, WAIT_CPU = 60, 5.0   # an ended turn this old whose tree uses less % CPU than this only waits
BUSY_CPU = 30.0              # % CPU of a tree that is worth freezing when only the CPU is short
BROWSER_ASK_SEC, BROWSER_ASKS = 600, 3   # a job is asked to tidy its own grown browser this far apart, this often at most
SPEECH_KEEP_SEC = 120.0      # a stopped transcription that had run this long is not ended for a start: it would begin anew
HOG_FRAC = 0.125             # of RAM: a tree this big loses its pin while memory is short (16 GB: 2 GB)
PAUSE_LOG = 10
RETELL_SEC = 60               # how often a held start's reason is judged again
STALE_SEC = 90               # no governor tick for this long = no service running: a held start re-judges itself
CARRY_GRACE = 180            # a --for target that stopped unfinished this recently may still be resumed (liveness)
PRESSURE = {1: "normal", 2: "warn", 4: "critical"}


def enabled() -> bool:
    return os.environ.get("DISPATCH_GOVERNOR", "1") != "0"


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


def _sysctl(name, default=""):
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return default


def _vm_stat() -> str:
    try:
        return subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def swap_pages(text) -> int:
    """Pages moved to and from the swap file since boot, in vm_stat's TEXT."""
    return sum(int(n) for n in re.findall(r"^Swap(?:ins|outs):\s+(\d+)", text, re.M))


def decompressed(text) -> int:
    """Pages taken out of the memory compressor since boot, in vm_stat's TEXT."""
    return sum(int(n) for n in re.findall(r"^Decompressions:\s+(\d+)", text, re.M))


def paging(now, count, first, prev, key="swap_pages") -> float:
    """Pages/s swapped (KEY: which count of PREV): COUNT at NOW against the last tick's snapshot PREV (about 15 s, so a burst is averaged out), or
 against FIRST = (time, count) of this call when that is too old, too fresh or from before a reboot."""
    at, was = prev.get("at") or 0, prev.get(key)
    if was is None or not 2 <= now - at <= STALE_SEC or was > count:
        at, was = first
    return max(0, count - was) / max(now - at, 0.5)


def snapshot() -> dict:
    """This Mac right now (bytes, rates); the paging rate is measured since the last tick's snapshot."""
    t0, vm0 = time.time(), _vm_stat()
    total = int(_sysctl("hw.memsize", "0") or 0)
    ncpu = int(_sysctl("hw.ncpu", "1") or 1)
    level = int(_sysctl("kern.memorystatus_vm_pressure_level", "1") or 1)
    swap_used = swap_total = 0.0
    sw = _sysctl("vm.swapusage").replace("M", "").split()    # total = 9216.00M used = 7838.25M free =...
    for i, w in enumerate(sw):
        if w == "total" and i + 2 < len(sw):
            swap_total = float(sw[i + 2]) * (1 << 20)
        elif w == "used" and i + 2 < len(sw):
            swap_used = float(sw[i + 2]) * (1 << 20)
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = 0.0
    idle = cpu_idle()
    out, now = _vm_stat(), time.time()
    try:
        prev = json.loads((SERVICE_FILE.parent / "dispatch" / "governor.json").read_text()).get("snap") or {}
    except (OSError, ValueError, AttributeError):
        prev = {}
    return {"total": total, "avail": available(out), "asked": asked_of(out), "others": others_hold(now), "level": level, "swap_used": swap_used, "swap_total": swap_total,
            "load1": load1, "ncpu": ncpu, "idle": idle, "at": now, "fsevents": fsevents_cpu(), "guard": guarding(now), **foreground(now),
            "swap_pages": swap_pages(out), "paging": paging(now, swap_pages(out), (t0, swap_pages(vm0)), prev),
            "decomp_pages": decompressed(out), "decomp": paging(now, decompressed(out), (t0, decompressed(vm0)), prev, "decomp_pages")}


def available(out):
    page, pages = 16384, 0
    for line in out.splitlines():
        if "page size of" in line:
            page = int(line.split("page size of")[1].split()[0])
        elif line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
            pages += int(line.split(":")[1].strip().rstrip("."))
    return page * pages


FRONT_SEC = 0.25


def asked_of(text) -> int:
    """Bytes all processes and the kernel ask for, in vm_stat's TEXT: in memory (without file cache) and, uncompressed, in the
 compressor. 0 when it cannot be read."""
    got = [re.search(rf"^{name}:\s+(\d+)", text, re.M) for name in ("Anonymous pages", "Pages wired down", "Pages stored in compressor")]
    page = re.search(r"page size of (\d+)", text)
    return sum(int(m[1]) for m in got) * int(page[1] if page else 16384) if all(got) else 0


def others_hold(now=None) -> int:
    """Bytes his apps, macOS and everything else that is not AI Legion's hold (compressed and swapped pages too), by the guard's last
 line; 0 when there is no fresh one."""
    try:
        with open(SERVICE_FILE.parent / "batchguard.mem.jsonl", "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 2000))
            r = json.loads(f.read().decode("utf-8", "ignore").strip().splitlines()[-1])
        old = (time.time() if now is None else now) - time.mktime(time.strptime(r["at"], "%Y-%m-%d %H:%M:%S"))
        return int(r["asked_mb"] - r["ours_mb"]) << 20 if 0 <= old + 60 and old < MEM_NOTE_SEC else 0
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return 0


def foreground(now):
    """Reuse the watchdog from worker threads only. Expired probes cannot keep a batch waiting."""
    try:
        st = json.loads((SERVICE_FILE.parent / "starve.json").read_text())
        if 0 <= now - st["at"] <= 30:
            values = st["values"]
            lag = max((v for k in ("lag_loop", "lag_thread", "lag_pool", "web")
                       for v in [values.get(k)] if isinstance(v, (int, float)) and math.isfinite(v)), default=0)
            return dict(front_s=lag, starve=episode(st))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, NameError):
        pass
    return dict(front_s=None, starve="")


def constrained(snap):
    return snap.get("starve") or (snap.get("front_s") or 0) >= FRONT_SEC


def lag_short(snap) -> bool:
    """The service's lag is something freezing agents can fix: a CPU starvation episode (starve.py kind cpu), or a late
 probe while the CPU is busy. A lone late probe beside an idle CPU (347 ms at 74 % idle, load 0.3 per
 core) is the service's own wait, as starve.py calls it `stuck`: it froze jobhunt 2 and held a start he handed over."""
    if snap.get("starve"):
        return True
    if (snap.get("front_s") or 0) < FRONT_SEC:
        return False
    idle = snap.get("idle")
    return idle < IDLE_FREE if idle is not None else snap["load1"] >= LOAD_OK * max(1, snap["ncpu"])


def starving() -> str:
    return foreground(time.time())["starve"]


def episode(st):
    if not st.get("in_episode"):
        return ""
    return "; ".join((st.get("active") or {}).values()) or str(((st.get("episodes") or [{}])[-1]).get("why") or i18n.t("server.gov.starve_fallback"))


def guarding(now) -> bool:
    """The batch guard's process is at work (core/batchguard.py)."""
    try:
        return now - json.loads((SERVICE_FILE.parent / "batchguard.json").read_text())["at"] <= 15
    except (OSError, ValueError, KeyError, TypeError):
        return False


def fsevents_cpu():
    """fseventsd's %CPU now, None when ps cannot tell. Every file written under a watched tree costs it and every watcher
 (a merge batch's worktree inside the repo, ten Claude sessions watching it, 110% and a stuck screen)."""
    try:
        out = subprocess.run(["ps", "-Aco", "pcpu=,comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    vals = [float(m.group(1)) for m in re.finditer(r"^\s*([\d.]+)\s+fseventsd\s*$", out, re.M)]
    return max(vals) if vals else None


def cpu_idle():
    """% CPU idle over one second (iostat), None if unreadable. Agents run niced, so load 293 with 28 % idle
 is queued background work the foreground never waits for; only a busy CPU means lag."""
    try:
        out = subprocess.run(["iostat", "-n", "0", "-c", "2", "-w", "1"], capture_output=True, text=True, timeout=5).stdout
        return float(out.strip().splitlines()[-1].split()[2])
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def reserve(snap) -> float:
    return max(RESERVE_MIN, RESERVE_FRAC * snap["total"])


AGENT_NICE = int(os.environ.get("DISPATCH_AGENT_NICE") or 10)
STRAYS = ("/ms-playwright/",)    # test browsers' XPC helpers are started by launchd, so they miss a worker's nice


def nice_strays() -> int:
    """Renice agent-side processes outside any job tree (Playwright WebKit helpers) to AGENT_NICE; returns how many."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,nice=,command="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    n = 0
    for line in out.splitlines():
        f = line.split(None, 2)
        if len(f) == 3 and any(m in f[2] for m in STRAYS) and f[1].lstrip("-").isdigit() and int(f[1]) < AGENT_NICE:
            try:
                os.setpriority(os.PRIO_PROCESS, int(f[0]), AGENT_NICE)
                n += 1
            except (OSError, ValueError):
                continue
    return n


JOB_TAG = re.compile(r"(?:^|\s)DISPATCH_JOB=(\S+)")   # inbox.HOOK_ENV, as `ps -E` appends it after the arguments
SHARED = ("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")   # system daemons an osascript started (System Events): shared by all


class Table(dict):
    """pid -> (ppid, rss bytes, cpu %), plus `tags` (pid -> the DISPATCH_JOB in its environment) and `heads` (pid ->
 cmd_head). A plain dict (tests) has neither, so only the claude tree counts."""
    tags: dict = {}
    heads: dict = {}
    stats: dict = {}
    writes: set = frozenset()    # pids whose command writes a repository or a note (writing)
    browsers: set = frozenset()  # automation browsers: a Chrome with a debug port (mcps browser/registry.py closes idle ones)


QUOTA_WHY = re.compile(i18n.pattern("patterns.governor.quota"), re.I)
QUOTA_LOW, QUOTA_FRESH = 15, 20 * 60      # percent of the week left above which quota is no reason; seconds a reading stands


def process_table(envs=True) -> dict:
    """One `ps -E` call for the whole tick: the environment shows which job started a process that left its tree
 (ENVS False: the plain table, for a footprint only)."""
    fields = "pid=,ppid=,rss=,%cpu=,stat=" + (",command=" if envs else "")
    # A restricted worker may see no rows with -E. Preserve parent links and
    # write protection, but never treat command arguments as environment tags.
    for tagged in ((True, False) if envs else (False,)):
        cmd = ["ps", *(["-E"] if tagged else []), "-axo", fields]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if not result.returncode and result.stdout.strip():
            out = result.stdout
            break
    else:
        return {}
    table, tags, heads, stats, writes, browsers = Table(), {}, {}, {}, set(), set()
    for line in out.splitlines():
        f = line.split(None, 5)
        if len(f) >= 5:
            try:
                pid = int(f[0])
                table[pid] = (int(f[1]), int(f[2]) * 1024, float(f[3]))
            except ValueError:
                continue
            stats[pid] = f[4]
            cmd = f[5] if len(f) > 5 else ""
            if writing(cmd):
                writes.add(pid)
            tag = JOB_TAG.findall(cmd) if tagged and "DISPATCH_JOB=" in cmd else ()   # substring test first: 3x cheaper per table
            if tag:                                  # the environment comes last: a prompt naming the variable comes earlier
                tags[pid], heads[pid] = tag[-1], cmd_head(cmd)
            elif stats[pid][:1] == "T":              # no environment to read (/bin/sh and cat are protected): left_stopped
                heads[pid] = cmd_head(cmd)
            if " --remote-debugging-port=" in cmd and " --type=" not in cmd and "MacOS/" in cmd[:200]:
                browsers.add(pid)
    table.tags, table.heads, table.stats, table.writes, table.browsers = tags, heads, stats, writes, browsers
    table.live, table.phys = True, {}
    return table


GIT_WRITES = {"add", "am", "apply", "cherry-pick", "checkout", "commit", "fetch", "filter-repo", "gc", "merge", "mv", "pull",
              "push", "read-tree", "rebase", "reset", "restore", "revert", "rm", "stash", "switch", "tag", "update-index",
              "update-ref", "worktree"}
WRITE_SCRIPTS = ("notes-ops/note_write.py", "core/deploy.py", "core/mergeq.py")


def writing(cmd) -> bool:
    """CMD (a process's command line) is one write step that must not be cut: a git command that writes, a Notes write,
 a redeploy or a merge round."""
    words = cmd.split(None, 12)[:12]
    if not words:
        return False
    if os.path.basename(words[0]) != "git":
        return cmd_head(cmd).endswith(WRITE_SCRIPTS)
    skip = False
    for w in words[1:]:
        if skip:
            skip = False
        elif w in ("-c", "-C"):
            skip = True
        elif not w.startswith("-"):
            return w in GIT_WRITES
    return False


# Locks an AI runtime keeps open for its whole life, never a write step: every Codex app-server holds its arg0,
# thread-writer and maintenance locks, which let a frozen Codex job's whole tree run on.
RUNTIME_LOCK = re.compile(r"/\.codex/(?:tmp/arg0|thread-writer-locks/|\.sqlite-maintenance\.lock)|/codex-daemon-\d+/")


def lock_holders(pids) -> set:
    """Those of PIDS with a lock file open for writing (git's index.lock, the dispatch store, the ledger's `lock`,...). The test lanes'
 slot files do not count (a frozen holder's run is ended to free them, yield_lane) but the quick gate's does: it is
 over within a minute, and a frozen one kept every other agent's gate waiting."""
    try:
        out = subprocess.run(["lsof", "-nPw", "-a", "-d", "3-200", "-p", ",".join(map(str, pids)), "-F", "pan"],
                             capture_output=True, text=True, timeout=10).stdout if pids else ""
    except (OSError, subprocess.SubprocessError):
        return set()
    held, pid, mode = set(), 0, ""
    for line in out.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif line[:1] == "a":
            mode = line[1:].strip()
        elif line[:1] == "n" and mode in ("w", "u") and line.endswith((".lock", "/lock")) and (
                not os.path.basename(line).startswith("slot-") or "/slot-gate-" in line) and not RUNTIME_LOCK.search(line):
            held.add(pid)
    return held


def writers(root, pids, table) -> set:
    """The processes of a job's PIDS that are in the middle of a write, with everything they started; never the claude
 itself (ROOT)."""
    busy = (set(getattr(table, "writes", ())) & set(pids)) | lock_holders(pids)
    out = set()
    for p in busy - {root}:
        out |= set(tree(p, table))
    return out & set(pids) - {root}


def freeze(root, pids, table) -> set:
    """Stop a job's PIDS (ROOT = its claude) except those in the middle of a write or with a lock file open (writers),
 which go on and are stopped by a later tick (refreeze). Locks are looked up after the stop, when none can be taken
 any more. a child of mcps 1 was stopped holding dispatch's.lock, and every tick, park,
 run and follow waited behind it for 11 minutes. Every freeze goes through here."""
    signal_tree(pids, signal.SIGSTOP)
    busy = writers(root, pids, table)
    signal_tree(busy, signal.SIGCONT)
    return busy


def stopped(pid, table) -> bool:
    """PID is SIGSTOPped (state T) in TABLE."""
    return bool(pid) and getattr(table, "stats", {}).get(pid, "")[:1] == "T"


def stopped_ext(job, table) -> bool:
    """JOB's claude is SIGSTOPped though the governor never paused it (jobs frozen by a terminal's kill -STOP still showed "running" and counted as running agents)."""
    return not paused(job) and stopped(job.get("claude_pid"), table)


def tree(pid, table) -> list:
    """PID and all its descendants found in TABLE."""
    if not pid or pid not in table:
        return []
    kids = {}
    for p, (pp, _, _) in table.items():
        kids.setdefault(pp, []).append(p)
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def strays(job_id, table) -> list:
    """Processes JOB_ID started that left its claude tree (setsid'd test servers, browsers, ppid 1), found by the
 DISPATCH_JOB in their environment, with their descendants; never a dispatch worker it launched (another job's),
 a system daemon every agent shares (SHARED) nor anything carrying another job's id."""
    tags, heads = getattr(table, "tags", {}), getattr(table, "heads", {})
    if not job_id or not tags:
        return []
    kids = {}
    for p, (pp, _, _) in table.items():
        kids.setdefault(pp, []).append(p)
    own = lambda p: (tags.get(p, job_id) == job_id and "dispatch/dispatch.py" not in heads.get(p, "") and not re.search(r"dispatch/own(?:watch|heir)\.py", heads.get(p, ""))
                     and not heads.get(p, "").startswith(SHARED))
    out, seen = [], set()
    todo = [p for p, t in tags.items() if t == job_id and own(p) and p in table]
    while todo:
        p = todo.pop()
        if p not in seen and own(p):
            seen.add(p)
            out.append(p)
            todo += kids.get(p, [])
    return out


@functools.lru_cache(None)
def _libproc():
    return ctypes.CDLL("/usr/lib/libproc.dylib")


def phys_footprint(pid) -> int:
    """PID's physical footprint in bytes (0 if unreadable): ps rss leaves out GPU / Metal memory, so an mlx-whisper run
 holding gigabytes read as 73 MB."""
    buf = (ctypes.c_uint64 * 12)()
    try:
        if _libproc().proc_pid_rusage(int(pid), 0, ctypes.byref(buf)) != 0:   # RUSAGE_INFO_V0
            return 0
    except (OSError, AttributeError, ValueError, TypeError):
        return 0
    return int(buf[9])                                # after the 16-byte uuid and 7 counters: ri_phys_footprint


@functools.lru_cache(None)
def _tick_sec() -> float:
    """Seconds in one tick of the kernel's rusage clock (mach time: 125/3 ns on Apple silicon)."""
    base = (ctypes.c_uint32 * 2)()
    return base[0] / base[1] / 1e9 if _libc().mach_timebase_info(base) == 0 and base[1] else 1e-9


def group_use(pgid) -> tuple:
    """(CPU seconds so far, bytes now) of process group PGID, its ended children's CPU time included; (0, 0) when it is gone."""
    pids, buf, cpu, mem = (ctypes.c_int * 512)(), (ctypes.c_uint64 * 18)(), 0, 0
    try:
        n = _libproc().proc_listpgrppids(int(pgid), pids, ctypes.sizeof(pids))
        for pid in pids[:max(0, n)]:
            if pid and _libproc().proc_pid_rusage(pid, 1, ctypes.byref(buf)) == 0:      # RUSAGE_INFO_V1: [12], [13] = its reaped children
                cpu, mem = cpu + buf[2] + buf[3] + buf[12] + buf[13], mem + buf[9]
    except (OSError, AttributeError, ValueError, TypeError):
        return 0.0, 0
    return cpu * _tick_sec(), int(mem)


def mem_of(pid, table) -> int:
    """PID's memory: the larger of ps rss and its physical footprint, read once per table."""
    if not getattr(table, "live", False):            # a table built by hand (tests): its pids are not this Mac's
        return table[pid][1]
    seen = getattr(table, "phys", None)
    if seen is None:
        seen = {}
        try:
            table.phys = seen
        except AttributeError:                       # a plain dict table (tests): no cache
            pass
    if pid not in seen:
        seen[pid] = phys_footprint(pid)
    return max(table[pid][1], seen[pid])


def footprint(pid, table, job_id=None) -> dict:
    """PID's tree plus, given JOB_ID, the processes that job started outside it (strays)."""
    procs = tree(pid, table)
    have = set(procs)
    procs += [p for p in strays(job_id, table) if p not in have]
    return {"pids": procs, "rss": sum(mem_of(p, table) for p in procs), "cpu": sum(table[p][2] for p in procs)}


GUARD_CMD = ("tenthlegion/tenthlegion_bot.py", "tenthlegion/voicechat/")   # the service; the voice listener (listener / realtime)
# what the service starts that is not AI Legion itself: dispatch workers, and its batch runs (merge queue, night tests). Their
# trees counted as AI Legion, so the queue's own governor cases could stop nothing and read as "red on main"
NOT_TENTHLEGION = ("dispatch/dispatch.py", "core/mergeq.py", "core/nightly.py", "core/nightfix.py", "tests/run.py", "tests/gate.py")
SERVICE_FILE = jvhome.state("service.json")


def cmd_head(cmd) -> str:
    """The program and, for an interpreter, its script (the first *.py in the first 5 words), never the arguments: a claude command
 line carries its whole prompt, and a chat lane's prompt naming dispatch/dispatch.py read as a dispatch worker
 (lanes left unguarded), a job's prompt naming tenthlegion/voicechat/ as the voice listener (job never frozen)."""
    words = (cmd or "").split()
    if words and re.search(r"python|node", os.path.basename(words[0]), re.I):   # only an interpreter has a script
        for i, w in enumerate(words[:5]):
            if w.endswith(".py"):
                return " ".join(words[:i + 1])
    return words[0] if words else ""


def guarded(rows=None, svc=None) -> set:
    """AI Legion itself, never frozen: the service, its own children except NOT_TENTHLEGION
 (main chat session, heartbeat, router), the voice listener, and everything under those (aec helper). ROWS =
 [(pid, ppid, command)] for tests; a stale claude_pid reused by one of them is how it could land in a job's tree."""
    if rows is None:
        try:
            out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        rows = []
        for line in out.splitlines():
            f = line.split(None, 2)
            if len(f) >= 2 and f[0].isdigit() and f[1].isdigit():
                rows.append((int(f[0]), int(f[1]), f[2] if len(f) > 2 else ""))
    if svc is None:
        try:
            svc = int(json.loads(SERVICE_FILE.read_text()).get("pid") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            svc = 0
    cmd = {p: c for p, _, c in rows}
    kids = {}
    for p, pp, _ in rows:
        kids.setdefault(pp, []).append(p)
    head = {p: cmd_head(c) for p, c in cmd.items()}
    batch = {p for p, h in head.items() if any(g in h for g in NOT_TENTHLEGION)}
    roots = {p for p, h in head.items() if any(g in h for g in GUARD_CMD)} - batch
    if svc in cmd:
        roots |= {svc} | (set(kids.get(svc, [])) - batch)
    out, todo = {svc} & set(cmd), [r for r in roots if r != svc]
    while todo:
        p = todo.pop()
        if p not in out and p not in batch:          # nor is anything below one, svc read or not
            out.add(p)
            todo += kids.get(p, [])
    return out


OWNER_CPU = 30.0             # % CPU: a process this busy is named with its owner in the status and governor.json


def cpu_owners(table, jobs, guard=None) -> list:
    """[(owner, program, % CPU)] of the processes now over OWNER_CPU, busiest first: the job whose tree or DISPATCH_JOB
 they carry, 'tenthlegion' for the service and what it runs, else 'outside' (his apps, macOS). The load the governor reads
 is the whole Mac's; this says who makes it (the service at 67-95 % and WeChat at 70 % were read as
 nobody's while every agent was frozen)."""
    tags, heads = getattr(table, "tags", {}) or {}, getattr(table, "heads", {}) or {}
    own = {}
    for j in jobs:
        if j.get("status") in ("queued", "running"):
            for p in footprint(j.get("claude_pid"), table, j["id"])["pids"]:
                own.setdefault(p, f"{j.get('project')} {j.get('seq') or '?'}")
    guard = guarded() if guard is None else guard
    out = []
    for p, (_, _, cpu) in table.items():
        if cpu < OWNER_CPU:
            continue
        who = own.get(p) or ("tenthlegion" if p in guard else f"job {tags[p]}" if p in tags else "outside")
        words = [w.rsplit("/", 1)[-1] for w in (heads.get(p) or "").split()]
        name = words[1] if len(words) > 1 and re.match(r"(python[\d.]*|Python|node|bash|sh|zsh)$", words[0]) else words[0] if words else ""
        out.append((who, name or str(p), round(cpu)))
    return sorted(out, key=lambda r: -r[2])


def signal_tree(pids, sig):
    if sig == signal.SIGSTOP:
        g = guarded()
        pids = [p for p in pids if p not in g and p != os.getpid()]
    for p in pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass


def typical(sizes) -> float:
    """One agent's typical footprint: the median of the running ones, clamped; JOB_DEFAULT before any is measured."""
    s = sorted(x for x in sizes if x > 0)
    m = s[len(s) // 2] if s else JOB_DEFAULT
    return min(max(m, JOB_CLAMP[0]), JOB_CLAMP[1])


def mem_tight(snap, need=JOB_DEFAULT) -> str:
    """Why memory (not CPU) makes this Mac tight, '' if it does not: the memory lines of judge."""
    r, total, avail = reserve(snap), snap["total"] or 1, snap["avail"]
    mem = i18n.t("server.gov.mem", avail=f"{avail / GB:.1f}", total=f"{total / GB:.0f}")
    if snap["level"] >= 4:
        return i18n.t("server.gov.pressure_critical_mem", mem=mem)
    if avail < r:
        return mem
    if snap["level"] >= 2 and avail < r + need:
        return i18n.t("server.gov.mem_and", mem=mem, what=i18n.t("server.gov.pressure_warn"))
    if paging_of(snap) >= PAGING_TIGHT:
        return i18n.t("server.gov.thrashing", swap=paging_text(snap), mem=mem)
    if (snap.get("decomp") or 0) >= DECOMP_TIGHT:
        return i18n.t("server.gov.decompress", rate=f"{snap['decomp']:.0f}", line=f"{DECOMP_TIGHT:.0f}", mem=mem)
    swap_total = snap.get("swap_total") or 0
    if swap_total and snap.get("swap_used", 0) >= SWAP_FULL * swap_total and avail < r + need:
        # swap nearly full and no room for NEED beside the reserve: what starts now is paged out (6.84/8 GB)
        return i18n.t("server.gov.swap_full", mem=mem, used=f"{snap['swap_used'] / GB:.1f}", total=f"{swap_total / GB:.0f}")
    return ""


def paging_of(snap) -> float:
    return snap.get("paging") or 0.0


def paging_text(snap) -> str:
    return i18n.t("server.gov.swap", rate=f"{paging_of(snap) * 16384 / (1 << 20):.0f}", used=f"{snap['swap_used'] / GB:.1f}")


def judge(snap, need=JOB_DEFAULT):
    """('tight' | 'room' | 'hold', reason in Chinese). NEED = the memory one more agent would take."""
    r, total, avail = reserve(snap), snap["total"] or 1, snap["avail"]
    load_x = snap["load1"] / max(1, snap["ncpu"])
    mem = i18n.t("server.gov.mem", avail=f"{avail / GB:.1f}", total=f"{total / GB:.0f}")
    cpu = i18n.t("server.gov.cpu", load=f"{snap['load1']:.0f}", ncpu=snap['ncpu'], per=f"{load_x:.1f}")
    why = mem_tight(snap, need)
    if why:
        return "tight", why
    if (snap.get("fsevents") or 0) >= FSEV_TIGHT:         # core/batchguard.py stops the source within seconds, whoever it is
        return "hold" if snap.get("guard") else "tight", i18n.t("server.gov.fsevents", cpu=f"{snap['fsevents']:.0f}", line=f"{FSEV_TIGHT:.0f}")
    if load_x >= LOAD_MAX:
        return "tight", i18n.t("server.gov.cpu_over", cpu=cpu, max=f"{LOAD_MAX:g}")
    if lag_short(snap):
        return "tight", snap.get("starve") or f"{cpu} · {snap['front_s'] * 1000:.0f} ms"
    if lagging(snap):
        return "tight", cpu
    if snap.get("idle") is not None and snap["idle"] < IDLE_ROOM:
        return "hold", cpu
    if snap["level"] < 4 and avail >= 1.25 * r + need and (load_x <= LOAD_OK or (snap.get("idle") or 0) >= IDLE_ROOM and load_x < LOAD_HIGH):
        return "room", mem
    return "hold", mem


def decomp_burst(snap) -> bool:
    """One 5-s reading of pages coming back, the one before it under the line, beside free cores and free memory: an app of
 his waking up, gone before a wait could help. Two in a row count."""
    was = snap.get("decomp_was")
    return was is not None and was < DECOMP_BATCH and (snap.get("idle") or 0) >= IDLE_FREE and not constrained(snap) \
        and snap.get("avail", 0) >= reserve(snap) + 2 * JOB_CLAMP[0]


def over(snap) -> str:
    """Why no further batch work (a test unit, a benchmark) may start beside what runs now, '' when it may: one line for
 the merge queue's gate, the night run and the test lane (and load 72 and 163, both from a
 gate that never looked). QUEUE = processes wanting the CPU in the last 5 s, so a burst shows before load1 follows."""
    n, idle = max(1, snap["ncpu"]), snap.get("idle")
    if snap.get("level", 1) >= 4:
        return "memory pressure critical"
    if paging_of(snap) >= PAGING_TIGHT:
        return f"paging {paging_of(snap):.0f} pages/s (line {PAGING_TIGHT:.0f})"
    if (snap.get("decomp") or 0) >= DECOMP_BATCH and not decomp_burst(snap):
        return f"memory compressor: {snap['decomp']:.0f} pages/s taken out (line {DECOMP_BATCH:.0f})"
    if (snap.get("fsevents") or 0) >= FSEV_BATCH:
        return f"file events: fseventsd {snap['fsevents']:.0f}% CPU (line {FSEV_BATCH:.0f}%)"
    if constrained(snap):
        return "foreground probe delayed"
    if "avail" in snap and snap["avail"] < reserve(snap) + JOB_CLAMP[0]:
        return "foreground memory reserve"
    line = LOAD_HIGH * n
    if snap["load1"] >= line:
        return f"load {snap['load1']:.1f} on {n} cores (line {line:.0f})"
    if (snap.get("queue") or 0) >= line:
        return f"{snap['queue']:.0f} processes want the {n} cores (line {line:.0f})"
    if idle is not None and idle < IDLE_BATCH:
        return f"CPU {idle:.0f}% idle (line {IDLE_BATCH:.0f}%)"
    return ""


def halt(snap) -> str:
    """Why not even a light unit may start: his screen or a process of his would feel it ('' = a light one may)."""
    if snap.get("level", 1) >= 4:
        return "memory pressure critical"
    if paging_of(snap) >= PAGING_TIGHT:
        return f"paging {paging_of(snap):.0f} pages/s (line {PAGING_TIGHT:.0f})"
    if constrained(snap):
        return "foreground probe delayed"
    if "avail" in snap and snap["avail"] < reserve(snap):
        return "foreground memory reserve"
    if snap.get("idle") is not None and snap["idle"] < IDLE_BATCH:
        return f"CPU {snap['idle']:.0f}% idle (line {IDLE_BATCH:.0f}%)"
    return ""


@functools.lru_cache(None)
def _libc():
    return ctypes.CDLL(None)


@functools.lru_cache(None)
def _host(lib):
    return lib.mach_host_self()               # one send right for the process, not one per reading


def cpu_ticks():
    """[user, system, idle, nice] ticks of all cores since boot (host_statistics), None if unreadable."""
    try:
        lib = _libc()
        lib.mach_host_self.restype = ctypes.c_uint
        got, n = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
        return list(got) if lib.host_statistics(_host(lib), 3, got, ctypes.byref(n)) == 0 else None
    except (OSError, AttributeError, ctypes.ArgumentError):
        return None


UNIT_CORES = 2        # a page unit is a server, a browser and its helpers: about two cores at its start
# What batch units may hold together while the Mac is over a line that is not his screen's: of its cores, of its RAM. the
# Mac asked for 19 of 16 GB all day, his apps and macOS 14 of them, so 400 units of 0.3 core and 120 MB each went one at a time,
# 20 a round, and nothing went live. the Mac stuck on 3.5 GB of them: a fifth of that, no more than one heavy unit alone.
SIDE_CORES, SIDE_MEM = 0.3, 0.055
RAMP_SEC = 4.0        # until a started unit shows in the CPU and queue readings, its cores count as taken


class Pace:
    """What a batch runner asks before each start: room -> (how many may start now, why none), told of each start by
 began. Readings are at least EVERY s apart and cover the time since the last one. a display
 pulled out woke ~370 threads at once, the 1-min load said 39 for a minute beside a CPU 36-82% idle: an echo, not work."""
    EVERY, ECHO = 1.0, 2          # ECHO: 5-s counts in a row with few waiting and the CPU free before load1 alone stops holding

    def __init__(self, read=None):
        self.read, self.at, self.got = read or self.measure, time.time() - self.EVERY / 2, (0, "")
        self.ticks, self.load, self.pages, self.snap = cpu_ticks(), None, None, {}
        self.starts, self.quiet = [], 0

    def began(self, cores=UNIT_CORES):
        self.starts.append((time.time(), cores))

    def coming(self, now) -> float:
        """Cores the units started in the last RAMP_SEC have yet to take."""
        self.starts = [(t, c) for t, c in self.starts if now - t < RAMP_SEC]
        return sum(c * (1 - (now - t) / RAMP_SEC) for t, c in self.starts)

    def measure(self) -> dict:
        now, ticks, load1 = time.time(), cpu_ticks(), os.getloadavg()[0]
        s = dict(self.snap, load1=load1, ncpu=os.cpu_count() or 1, at=now)
        if ticks and self.ticks:
            d = [(b - a) & 0xffffffff for a, b in zip(self.ticks, ticks)]
            if sum(d):                                   # the kernel hands out one reading for up to a second
                s["idle"], self.ticks = 100.0 * d[2] / sum(d), ticks
        self.ticks = self.ticks or ticks
        if self.load is None or load1 != self.load:      # the kernel folds in a new count every 5 s: undo the average
            decay = math.exp(-5 / 60)
            s["queue_was"] = self.snap.get("queue")
            s["queue"] = load1 if self.load is None else max(0.0, (load1 - self.load * decay) / (1 - decay))
            self.load = load1
            free = s["queue"] <= LOAD_OK * s["ncpu"] and (s.get("idle") or 0) >= IDLE_ROOM
            self.quiet = self.quiet + 1 if free else 0
            s["quiet"] = self.quiet
        if self.pages is None or now - self.pages[0] >= 5:
            vm = _vm_stat()
            pages, out = swap_pages(vm), decompressed(vm)
            s.update(total=s.get("total") or int(_sysctl("hw.memsize", "0") or 0), avail=available(vm))
            s["paging"] = (pages - self.pages[1]) / (now - self.pages[0]) if self.pages else 0.0
            s["decomp_was"] = self.snap.get("decomp") if self.pages else None
            s["decomp"] = (out - self.pages[2]) / (now - self.pages[0]) if self.pages else 0.0
            s["asked"] = asked_of(vm)
            s["level"], self.pages = int(_sysctl("kern.memorystatus_vm_pressure_level", "1") or 1), (now, pages, out)
            s["fsevents"] = fsevents_cpu()
        s.update(foreground(now))
        self.snap = s
        return s

    def room(self, live=0) -> tuple:
        """LIVE: units at work now. With the whole Mac past DEMAND_FULL of its RAM they go one after another (a merge round took ours from 5.4 to 8.9 GB, the Mac to 20.3 of 16, and it stuck for 33 and 20 s)."""
        now = time.time()
        if now - self.at < self.EVERY:
            return (0, self.got[1])
        s, coming = self.read(), self.coming(now)
        n = max(1, s["ncpu"])
        why = over(s)
        cores = ((s["idle"] - IDLE_BATCH) / 100 * n) if s.get("idle") is not None else UNIT_CORES
        if "avail" in s:
            cores = min(cores, UNIT_CORES * ((s["avail"] - reserve(s)) // JOB_CLAMP[0]))
        spare = (min(cores, LOAD_HIGH * n - max(s["load1"], s.get("queue") or 0)) - coming) / UNIT_CORES
        if not why and spare < 1:
            why = f"{len(self.starts)} just started, {coming:.1f} cores pending" if coming else "insufficient free cores"
        n = int(spare)
        if not why and s.get("asked"):
            left = DEMAND_FULL * s["total"] - s["asked"] - len(self.starts) * JOB_CLAMP[0]
            n = min(n, max(0 if live else 1, int(left // JOB_CLAMP[0])))
            why = "" if n else f"the whole Mac asks for {s['asked'] / GB:.1f} of {s['total'] / GB:.0f} GB"
        self.at, self.got = now, (0 if why else n, why)
        return self.got


    def grant(self, cores=0.0, mem=0) -> tuple:
        """(cores, bytes, why not more, may one go at all) for further units beside those at work, which take CORES and MEM: each is
 weighed by what it takes, where room counts heads. Over a line of the whole Mac's (memory asked for, load, the
 compressor) light ones go on up to the side share; over one his screen feels (halt) none starts."""
        now = time.time()
        if now - self.at >= self.EVERY or not self.snap:
            self.at, self.snap = now, self.read()
        s, self.took = self.snap, [x for x in getattr(self, "took", []) if now - x[0] < RAMP_SEC]
        why = halt(s)
        if why:
            return 0.0, 0, why, False
        n, due = max(1, s["ncpu"]), [(1 - (now - t) / RAMP_SEC, c, m) for t, c, m in self.took]
        free = (s["idle"] - IDLE_BATCH) / 100 * n if s.get("idle") is not None else UNIT_CORES
        free = min(free, LOAD_HIGH * n - max(s["load1"], s.get("queue") or 0)) - sum(k * c for k, c, _ in due)
        room, tight = float("inf"), over(s)
        if s.get("total"):
            left = [s["avail"] - reserve(s)] + ([DEMAND_FULL * s["total"] - s["asked"]] if s.get("asked") else [])
            room = min(left) - sum(k * m for k, _, m in due)
            tight = tight or (f"the whole Mac asks for {s['asked'] / GB:.1f} of {s['total'] / GB:.0f} GB" if len(left) > 1 and left[1] < JOB_CLAMP[0] else "")
        side = SIDE_CORES * n - cores, SIDE_MEM * (s.get("total") or 16 * GB) - mem
        if tight:
            return max(0.0, side[0]), max(0, int(side[1])), tight, True
        return max(0.0, free, side[0]), max(0, side[1], room), "" if free >= 1 else "insufficient free cores", True

    def gave(self, cores, mem):
        """A unit taking about CORES and MEM has started on a grant."""
        self.took = [*getattr(self, "took", []), (time.time(), cores, mem)]


def capacity(snap, active, need) -> int:
    """How many agents this Mac could carry right now: the running ones plus what fits in today's headroom; when tight,
 fewer than run now (CPU: scaled down to LOAD_OK x cores), never under MIN_ACTIVE."""
    verdict = judge(snap, need)[0]
    if verdict == "tight":
        cap, load = active - 1, snap["load1"]
        if load > LOAD_OK * snap["ncpu"]:
            cap = min(cap, int(active * LOAD_OK * snap["ncpu"] / load))
        return max(MIN_ACTIVE, min(cap, active))
    if verdict == "hold":
        return active
    spare = snap["avail"] - 1.25 * reserve(snap)
    by_mem = int(spare // max(need, START_NEED)) if spare > 0 else 0   # a start is judged at START_NEED (with_starts)
    by_cpu = int(max(0.0, LOAD_OK * snap["ncpu"] - snap["load1"]) // 1.0)
    return active + max(0, min(by_mem, by_cpu))


# ---------------------------------------------------------------- job records

def paused(job) -> bool:
    return bool(job.get("paused"))


def frozen_secs(job, now=None) -> float:
    """Seconds this job's agent has spent frozen so far (they do not count toward its run cap)."""
    p = job.get("paused") or {}
    cur = max(0.0, (now or time.time()) - p.get("since_ts", now or time.time())) if p.get("kind") in FROZEN else 0.0
    return (job.get("paused_secs") or 0.0) + cur


def initiative(job) -> bool:
    return bool(job.get("confine"))      # only Initiative's unasked work runs confined


def urgent(job) -> bool:
    return bool(job.get("urgent")) or bool(job.get("focus"))


URGENT_HEAD_RE = re.compile(r"^[\s\u3010\[\uff08(]*(?:" + i18n.pattern("patterns.governor.urgent") + ")")


def said_urgent(job) -> bool:
    """the user said JOB is urgent: `prio` / --urgent (pressing), `--new "urgent: ..."`, the router's open-now split, or a task
 handed over in chat (urgent) whose head says urgent."""
    prompt = job.get("prompt") or ""
    return bool(job.get("pressing") or any(w in ((job.get("decision") or {}).get("why") or "") for w in i18n.pattern("patterns.governor.urgent").split("|"))
                or frontgate.OPEN_MARK in prompt or (job.get("urgent") and URGENT_HEAD_RE.match(prompt)))


RELIEF_HEAD = 160            # chars of the task head RELIEF_RE reads (background further down may only mention load)
RELIEF_RE = re.compile(i18n.pattern("patterns.governor.relief"), re.I)


def asked_at(job) -> float:
    """When he handed JOB over himself in chat (dispatch.submit `asked`), 0 if he did not."""
    try:
        return datetime.fromisoformat(job.get("asked") or "").replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def his(job) -> bool:
    """He handed JOB over himself (docstring 17). `urgent` alone is not that: most urgent jobs are the overseer's or continuations."""
    return bool(asked_at(job)) and not job.get("standing") and not initiative(job)


def named(job, since) -> bool:
    """He asked for JOB himself after SINCE: handed over or spoken to in chat (`asked`, `named`), or resumed on his words."""
    def at(x):
        try:
            return datetime.fromisoformat(x or "").replace(tzinfo=TZ).timestamp()
        except (TypeError, ValueError):
            return 0.0
    return not job.get("standing") and max(at(job.get("asked")), at(job.get("named"))) >= int(since)


def kept_still(job, exam=None) -> str:
    """Why JOB may not start or go on now ("" = it may): he is in a test or an interview and did not name it (docstring 18)."""
    exam = examtime.silence() if exam is None else exam
    if not exam or named(job, exam["start"]):
        return ""
    return i18n.t("server.gov.exam_hold", why=exam.get("why") or "")


def hold_still(d, job_id) -> bool:
    """A job about to launch claude waits instead when the silence began after it was let go."""
    job = d.read_job(job_id)
    why = "" if paused(job) else kept_still(job)
    if why:
        _mark(d, job_id, paused={"since": now_iso(), "since_ts": time.time(), "why": why, "kind": "start", "rss_mb": 0, "told": False})
    return bool(why)


SCREEN_CMD = re.compile(r"/Simulator\.app/|\bsimctl\b|\bxcodebuild\b|\bXCUITest|launchd_sim\b|Chrome\b.*--remote-debugging|playwright|"
                        r"\bscreencapture\b|\bosascript\b|\bcliclick\b", re.I)


def commands(pids) -> dict:
    """{pid: whole command line} of PIDS; the table keeps only the program."""
    if not pids:
        return {}
    try:
        out = subprocess.run(["ps", "-o", "pid=,command=", "-p", ",".join(map(str, pids))], capture_output=True, text=True, errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return {int(f[0]): f[1] for f in (line.split(None, 1) for line in out.splitlines()) if len(f) == 2}


def exam_stop(job, table, snap, locks=()) -> str:
    """Why a running JOB stops for his test or interview ("" = it is quiet and goes on)."""
    tools = sorted(set(job.get("mcp") or ()) & set(frontgate.FRONT_MCP))
    if tools:
        return i18n.t("server.gov.exam_screen", what=tools[0])
    fp = footprint(job.get("claude_pid"), table, job["id"])
    import sessionguard
    for p, cmd in commands([p for p in fp["pids"] if p != job.get("claude_pid")]).items():     # its own command line is its prompt
        if p in getattr(table, "browsers", ()) or SCREEN_CMD.search(" ".join(cmd.split()[:4])) or sessionguard.what(cmd):
            return i18n.t("server.gov.exam_screen", what=os.path.basename((cmd.split() or ["browser"])[0]))
    if job["id"] in locks:
        return i18n.t("server.gov.exam_load", what=i18n.t("server.gov.exam_lock"))
    if fp["cpu"] >= BUSY_CPU:
        return i18n.t("server.gov.exam_load", what=f"CPU {fp['cpu']:.0f}%")
    if fp["rss"] >= HOG_FRAC * snap["total"]:
        return i18n.t("server.gov.exam_load", what=f"{fp['rss'] / GB:.1f} GB")
    return ""


def lower(job) -> bool:
    """JOB makes way for his: not his, he is not at it right now, and it is not there to bring the load down."""
    return not his(job) and not at_hand(job) and not relief(job)


def fresh(job, now=None) -> bool:
    """He handed JOB over himself and it has not begun: it goes before all other work, past the open cap, and is held only while the Mac is truly short (10:59 mcps ninth
 behind eight urgent ones from 01:00-10:33, 11:55 machine-setup at the cap). However long it has waited: it lost its place
 after half an hour until 12/23."""
    return his(job) and not (job.get("started") and begun(job))


def quick(job, now=None) -> bool:
    """His and short: a few minutes' work by its project's record (`est`, dispatch.submit), and not at it longer than that already
."""
    est = job.get("est") or 0
    return his(job) and 0 < est <= QUICK_SEC and eta.used_secs(job, now) < QUICK_SEC


def lately(job, now=None) -> bool:
    """His, handed over within FRESH_SEC: of several of his the one he asked for last stops last (RESEARCH 3)."""
    return his(job) and (time.time() if now is None else now) - asked_at(job) <= FRESH_SEC


COMING_SEC = 300.0            # from being let go to the first event of its session: longer, and it is no start any more


def begun(job) -> bool:
    """JOB's session has come up: its first event is on record (dispatch.note_began; a record from before has its model)."""
    return bool(job.get("began") or job.get("model") or job.get("pace"))


def let_go(job) -> list:
    """The stamps at which JOB was let go: its start (kept as `let_go` once `started` is its first event) and its last resume."""
    return [x for x in (job.get("let_go") or job.get("started"), ((job.get("paused_log") or [{}])[-1]).get("until")) if x]


def coming(job, now=None) -> bool:
    """A job he handed over whose session is still coming up: never frozen meanwhile (2026-12-23 dad1: frozen 34 s after its
 start, ended, up 21 min later). At most COMING_SEC, so no kind of job is out of reach for good."""
    since = let_go(job)
    if not urgent(job) or begun(job) or not since:
        return False
    return (time.time() if now is None else now) - datetime.fromisoformat(max(since)).replace(tzinfo=TZ).timestamp() < COMING_SEC


def rush(job) -> bool:
    """This job is marked urgent and has not begun: it starts now, never counted against the cap. A continuation
 only inherits the mark (carried_pin) and one closed after it began has had its start: both keep to the line."""
    return said_urgent(job) and not (job.get("started") and begun(job)) and (job.get("decision") or {}).get("kind") != "follow"


def relief(job) -> bool:
    """A job sent to bring the load down (close browsers, stop a test loop, end stray processes): freezing it keeps
 the Mac stuck (a frozen job was the one stopping the say / WebKit test loop)."""
    return bool(job.get("relief")) or bool(RELIEF_RE.search((job.get("prompt") or "")[:RELIEF_HEAD]))


PRESENT_RE = re.compile(i18n.pattern("patterns.governor.present"), re.I)


PRESENT_CARRY_SEC = 2 * 3600   # a continuation inherits `present` only this long after he said he was at hand


def present_words(text) -> str:
    """The words in TEXT that say the user is at hand right now to do his part (approve a push, scan, click), '' if none."""
    m = PRESENT_RE.search(text or "")
    return m.group(0) if m else ""


HOT_DEADLINE_SEC = 48 * 3600   # a hard deadline this close: the matter is urgent
CHASE_SEC = 2 * 3600            # his own words on the matter this recently: he is chasing it
FRESH_SEC = float(os.environ.get("DISPATCH_FRESH_MIN") or 30) * 60   # he handed it over this recently: stopped last of his
HIS_NEED = JOB_CLAMP[0]         # beside the whole reserve, for a start of his: a new agent's median first 10 min is 280 MB
HIS_WAIT_SEC = 40.0            # his start waits this long for a storm / load to pass once nothing lower runs, never for less memory
WAIT_PAST_SEC = 24 * 3600       # the held starts the told waiting time is read from
TICK_SEC = 15                   # the dispatch watcher runs tick this often (core/ops.py)
ZONES = {w.lower(): tz for key, tz in (("patterns.governor.zone_beijing", "Asia/Shanghai"),
                                         ("patterns.governor.zone_uk", "Europe/London"),
                                         ("patterns.governor.zone_sg", "Asia/Singapore"))
         for w in i18n.pattern(key).split("|")}
DEADLINE_RE = re.compile(r"(?:" + i18n.pattern("patterns.governor.deadline") + r")[^\n\uff0c\u3002\uff1b;]{0,12}?(?P<zone>"
                         + "|".join(sorted(ZONES, key=len, reverse=True)) + r")?"
                         r"\s*(?:(?P<y>20\d\d)[-/\u5e74])?(?P<m>1[0-2]|0?[1-9])[/\u6708-](?P<d>3[01]|[12]\d|0?[1-9])\u65e5?"
                         r"(?:\s*[\uff08(][^\uff09)]{1,3}[\uff09)])?\s*(?:(?P<h>[01]?\d|2[0-3])[:\uff1a](?P<mi>[0-5]\d))?", re.I)
HIS_WORDS_RE = re.compile(i18n.pattern("patterns.governor.his_words"))


def _local_zone():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
        import localtz
        return localtz.zone()
    except Exception:                                # noqa: BLE001
        return TZ


def deadlines(text, now=None) -> list:
    """Hard deadlines written in TEXT, as epochs."""
    now = time.time() if now is None else now
    year = datetime.fromtimestamp(now, TZ).year
    out = []
    for m in DEADLINE_RE.finditer(text or ""):
        z = ZoneInfo(ZONES.get((m.group("zone") or "").lower(), "")) if m.group("zone") else _local_zone()
        try:
            at = datetime(int(m.group("y") or year), int(m.group("m")), int(m.group("d")),
                          int(m.group("h") or 23), int(m.group("mi") or 59), tzinfo=z).timestamp()
        except ValueError:
            continue
        out.append(at)
    return out


def chain_of(job, jobs, depth=8) -> list:
    """JOB and the jobs it continues (follow on an ended job, liveness resume, patrol push): one matter."""
    by_id, out, cur = {j["id"]: j for j in jobs}, [job], job
    for _ in range(depth):
        prev = ((cur.get("decision") or {}).get("of") or cur.get("follows") or (cur.get("liveness") or {}).get("from"))
        cur = by_id.get(prev) if prev else None
        if not cur or cur in out:
            break
        out.append(cur)
    return out


MATTER_SEC = 24 * 3600         # a project's jobs this recent are one matter (e.g. an interview project = its background check)


def same_matter(job, jobs, now) -> list:
    """The project's other jobs of the last MATTER_SEC: a project folder is one matter (a job may carry no deadline of its
 own, its siblings did). Not for AI Legion's own workspace, whose jobs are unrelated changes."""
    if job.get("cwd") and Path(job["cwd"]).resolve() == TIMELINE.parents[1]:
        return []
    out = []
    for j in jobs:
        try:
            ts = datetime.fromisoformat(j.get("created") or "").replace(tzinfo=TZ).timestamp()
        except ValueError:
            continue
        if j["id"] != job["id"] and j.get("project") == job.get("project") and now - ts <= MATTER_SEC:
            out.append(j)
    return out


def hot(job, jobs, now=None) -> str:
    """Why JOB's matter is urgent beyond its tier ('' if not): a hard deadline within HOT_DEADLINE_SEC written in the
 matter's tasks or follow-ups, or a follow-up in the user's own words within CHASE_SEC (he is chasing it; the task
 the user handed over alone is tier 0 only, else every chat job would be unfreezable again): a self-check job due soon was held at swap 84 %."""
    now = time.time() if now is None else now
    chain = chain_of(job, jobs) + same_matter(job, jobs, now)
    asked = [(f.get("text") or "", f.get("at")) for j in chain for f in j.get("followups") or [] if f.get("origin")]
    texts = [(j.get("prompt") or "", j.get("created")) for j in chain] + asked
    due = [at for t, _ in texts for at in deadlines(t, now) if 0 < at - now <= HOT_DEADLINE_SEC]
    if due:
        left = (min(due) - now) / 3600
        return i18n.t("server.gov.hot_deadline", hours=f"{left:.0f}")
    for t, at in asked:             # asked again after it was handed over; the hand-over itself is only tier 0
        try:
            ts = datetime.fromisoformat(at or "").replace(tzinfo=TZ).timestamp()
        except ValueError:
            continue
        if now - ts <= CHASE_SEC and HIS_WORDS_RE.search(t[:200]):
            return i18n.t("server.gov.hot_chasing")
    return ""


def mark_hot(d, jobs, now=None, dry=False) -> list:
    """Record on each live job whether its matter is hot (deadline / he is chasing), so pin reads it; returns jobs."""
    now = time.time() if now is None else now
    out = []
    for j in jobs:
        if j["status"] not in ("queued", "running") or j.get("standing") or initiative(j):
            out.append(j)
            continue
        why = hot(j, jobs, now)
        if why != ((j.get("hot") or {}).get("why") or ""):
            val = {"why": why, "at": now_iso()} if why else None
            j = dict(j, hot=val) if dry else _mark(d, j["id"], hot=val)
        out.append(j)
    return out


def carried_pin(job) -> dict:
    """The never-freeze marks a continuation of JOB inherits (follow on an ended job): the user marked it urgent, the user is waiting at
 hand, or it is a relief job; his ◐ row and the main line are re-read live, so they are not copied."""
    out = {}
    if said_urgent(job):
        out["pressing"] = True
    try:
        at = datetime.fromisoformat((job.get("present") or {}).get("at") or "").replace(tzinfo=TZ).timestamp()
    except ValueError:
        at = 0
    if time.time() - at < PRESENT_CARRY_SEC:     # he was at hand lately; hours later a continuation is ordinary work
        out["present"] = job["present"]
    if relief(job):
        out["relief"] = True
    return out


def pin(job) -> str:
    """Why JOB is never frozen ('' = it may be): relief, the user's in-progress row / main line, the user marked it urgent, or the user is waiting at hand
 to do their part (answered its question, said they were ready: the job held a few minutes while the user held the phone)."""
    if relief(job):
        return i18n.t("server.gov.pin_relief")
    if (job.get("hot") or {}).get("why"):
        return i18n.t("server.gov.pin_hot", why=job['hot']['why'])
    if job.get("present"):
        return i18n.t("server.gov.pin_present", why=(job['present'] or {}).get('why') or i18n.t("server.gov.pin_present_default"))
    if job.get("focus"):
        return i18n.t("server.gov.pin_focus")
    why = (job.get("serves") or {}).get("why") or ""
    if "◐" in why:
        return why
    if said_urgent(job):
        return i18n.t("server.gov.pin_said")
    return ""


def pinned(job) -> bool:
    return bool(pin(job))


def pin_rank(job) -> int:
    """Which pin keeps full speed first: relief, the user's main line / in-progress row, the user marked it urgent, the user is at hand, a hot matter."""
    if relief(job):
        return 0
    if job.get("focus") or "◐" in ((job.get("serves") or {}).get("why") or ""):
        return 1
    return 2 if said_urgent(job) else 3 if job.get("present") else 4


def kept(active) -> set:
    """Ids of the pinned jobs that stay at full speed while tight: at most PIN_FULL, strongest pin first, then the
 oldest. The rest are lowered and frozen like any other (six jobs
 pinned at once by an urgent mark / the user asked within two hours, swap 86 %, load 81 on 10 cores, and the governor did nothing)."""
    pins = sorted((j for j in active if pinned(j)), key=lambda j: (not his(j), pin_rank(j), j.get("started") or j["created"]))
    return {j["id"] for j in pins[:PIN_FULL]}


def background_tree(pids, on=True) -> int:
    """Darwin background (efficiency cores, throttled disk) on or off for PIDS; returns how many took it."""
    n = 0
    for pid in pids:
        try:
            os.setpriority(PRIO_DARWIN_PROCESS, pid, PRIO_DARWIN_BG if on else 0)
            n += 1
        except (OSError, ValueError):
            continue
    return n


def _secs(etime) -> int:
    """ps etime ([[dd-]hh:]mm:ss) in seconds."""
    days, _, rest = etime.strip().rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def runaways(table, rows=None) -> list:
    """[(pid, job id, program, seconds, cpu %)]: a scanning command an agent started (DISPATCH_JOB in its environment)
 that has burned CPU for RUNAWAY_SEC (two recursive grep -rnoiE ran 19-21 min at full speed)."""
    tags = getattr(table, "tags", {}) or {}
    hot = [p for p, row in table.items() if p in tags and row[2] >= RUNAWAY_CPU
           and SCAN_RE.search((getattr(table, "heads", {}) or {}).get(p, "").split(" ")[0])]
    if rows is None and hot:
        try:
            out = subprocess.run(["ps", "-o", "pid=,etime=", "-p", ",".join(map(str, hot))],
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        rows = {int(a): _secs(b) for a, b in (l.split() for l in out.splitlines() if len(l.split()) == 2)}
    rows = rows or {}
    return [(p, tags[p], table.heads[p].split(" ")[0].rsplit("/", 1)[-1], rows[p], table[p][2])
            for p in hot if rows.get(p, 0) >= RUNAWAY_SEC]


_THROTTLED = set()


def left_frozen(table, jobs) -> list:
    """[(pid, job id, program)]: a process an ended job started that left its tree (parent launchd) and is still
 SIGSTOPped; nothing resumes it any more (a fixture's endless sleep loop of an ended job frozen 1 h 40)."""
    tags, ended = getattr(table, "tags", {}) or {}, {j["id"] for j in jobs if j["status"] not in ("queued", "running")}
    return [(p, tags[p], (table.heads.get(p) or "").split(" ")[0].rsplit("/", 1)[-1])
            for p, row in table.items() if row[0] == 1 and tags.get(p) in ended and stopped(p, table)]


def end_left_frozen(table, jobs) -> list:
    """End each such process (TERM, then CONT so it can act on it): its job is over, its result has no reader."""
    by_id, lines = {j["id"]: j for j in jobs}, []
    for pid, jid, prog in left_frozen(table, jobs):
        try:
            os.kill(pid, signal.SIGTERM)
            os.kill(pid, signal.SIGCONT)
        except OSError:
            continue
        lines.append((by_id[jid].get("origin"), i18n.t("server.governor.ended_frozen", _label=_label(by_id[jid]), prog=prog, pid=pid)))
    return lines


LEFT_SEC, LEFT_HEADS = 600.0, ("/bin/", "/usr/bin/")     # longer than batchguard.HOLD_MAX_S, which stops commands of its own
_LEFT: dict = {}                                          # pid -> when it was first seen stopped with nobody to continue it


def left_stopped(table, jobs, now) -> list:
    """Stopped processes under launchd that nothing continues any more: started by a live job that is not paused, or a system
 program (its environment cannot be read, so strays never finds it) stopped LEFT_SEC. 2026-12-23: about 60 test clean-up
 shells up to 5 days old and two test browsers. A paused job's own, by itself or by a child, stays stopped."""
    tags, heads = getattr(table, "tags", {}) or {}, getattr(table, "heads", {}) or {}
    held = {j["id"]: bool(paused(j)) for j in jobs if j["status"] in ("queued", "running")}
    due = [p for p, row in table.items() if row[0] == 1 and stopped(p, table)
           and (held.get(tags[p]) is False if p in tags else heads.get(p, "").startswith(LEFT_HEADS))]
    due = [p for p in due if not any(held.get(tags.get(q)) for q in tree(p, table))]
    for p in set(_LEFT) - set(due):
        del _LEFT[p]
    return [p for p in due if now - _LEFT.setdefault(p, now) >= LEFT_SEC]


def parked_browsers(table, jobs) -> list:
    """Stopped automation browsers of the jobs whose session was ended for its memory (park). A stopped Chrome answers no
 close: one held 624 MB, and mcps' idle rule timed out on such ones 12 times (2026-12-23)."""
    ended = {j["id"] for j in jobs if (j.get("paused") or {}).get("kind") == "park"}
    return [p for p in getattr(table, "browsers", ()) if (getattr(table, "tags", {}) or {}).get(p) in ended and stopped(p, table)]


def continue_left(table, jobs, now) -> int:
    """Continue each with its tree: a clean-up shell then finishes and ends, a browser is closed by its own idle rule."""
    pids = [q for p in left_stopped(table, jobs, now) + parked_browsers(table, jobs) for q in tree(p, table)]
    signal_tree(pids, signal.SIGCONT)
    return len(pids)


def throttle_runaways(table, jobs) -> list:
    """Keep each runaway scan at darwin background (never killed: it finishes, only slower); one chat line each. Lowered
 again every round: a job raised to full speed raises its whole tree, the scan too (28 min at 90 %)."""
    by_id, lines = {j["id"]: j for j in jobs}, []
    for pid, jid, prog, secs, cpu in runaways(table):
        if not background_tree([pid]) or pid in _THROTTLED:
            continue
        _THROTTLED.add(pid)
        j = by_id.get(jid) or {"id": jid}
        lines.append((j.get("origin"), i18n.t("server.governor.throttled", v1=_label(j) if j.get('created') else jid, prog=prog, pid=pid, v4=secs // 60, cpu=cpu)))
    return lines


def browser_name(cmd) -> str:
    m = re.search(r"--user-data-dir=.*?/Chrome-Auto-(\S+)", cmd or "")
    return m[1] if m else ""


def idle_browsers(table, jobs, now, cmds=None, urls=None) -> list:
    """Names of the automation browsers to close past the budget: their job's session was ended IDLE_BROWSER_SEC ago, so nobody
 drives them, and opening one again brings its logins back. mcps keeps such a one for good (job "held": to 12/26,
 0.34 GB). A one-off profile (-blank) loses what it holds: only when it shows nothing but a sign-in or empty page."""
    since = {j["id"]: _stamp((j.get("paused") or {}).get("parked_at")) for j in jobs if (j.get("paused") or {}).get("kind") == "park"
             and j["status"] in ("queued", "running")}
    tags, out = getattr(table, "tags", {}) or {}, []
    mine = [p for p in getattr(table, "browsers", ()) if since.get(tags.get(p)) and now - since[tags[p]] >= IDLE_BROWSER_SEC]
    cmds = {p: row[2] for p, row in _ps_rows().items() if p in mine} if cmds is None and mine else cmds or {}
    for p in mine:
        name = browser_name(cmds.get(p))
        shown = (browser_pages() if urls is None else urls).get(name) if name else None
        if name and name not in KEEP_BROWSERS and ("-blank" not in name or shown is not None and all(
                re.match(r"about:|chrome:", u) or re.search(r"/(?:log-?in|sign-?in)\b[^/]*$", u, re.I) for u in shown)):
            out.append(name)
    return out


def big_browsers(table, jobs, now, cmds=None) -> list:
    """[(job, what to note on it)]: a job at work whose own automation browser grew to HOG_FRAC of RAM while something of his waits
 (jobhunt 1's read 7.8 GB back, 40 bursts, the guard named it and nobody could act). Only the job knows
 which tab is done with and which form is half filled, so it is asked (supervise.browser) and nothing here closes a page."""
    tags, by_id, most = getattr(table, "tags", {}) or {}, {j["id"]: j for j in jobs}, HOG_FRAC * (int(_sysctl("hw.memsize", "0") or 0) or 16 * GB)
    out = []
    for p in getattr(table, "browsers", ()):
        j = by_id.get(tags.get(p))
        if not j or j["status"] != "running" or paused(j) or not any(his(x) and waiting(x) and x["id"] != j["id"] for x in jobs):
            continue
        was, held = j.get("browser_ask") or {}, sum(mem_of(q, table) for q in tree(p, table))
        if held < most or was.get("n", 0) >= BROWSER_ASKS or now - was.get("at", 0) < BROWSER_ASK_SEC:
            continue
        name = browser_name((cmds or {}).get(p) or commands([p]).get(p))
        out.append((j, {"at": now, "n": was.get("n", 0) + 1, "mb": held >> 20, "name": name, "told": None}))
    return out


KEEP_BROWSERS = {"social-chrome", "jobhunt-comms", "ledger"}     # shared by every project (mcps browser/registry.py SHARED)
MCPS_BROWSER = Path(os.environ.get("MCPS_BROWSER_DIR") or Path.home() / "Desktop/Projects/mcps/browser")


def _stamp(at) -> float:
    try:
        return datetime.fromisoformat(at).replace(tzinfo=TZ).timestamp()
    except (TypeError, ValueError):
        return 0.0


def browser_pages() -> dict:
    """{instance: its pages} by mcps' register, renewed every five minutes."""
    try:
        reg = json.loads((Path.home() / "Library/Application Support/mcps/browser/registry.json").read_text())
        return {n: e.get("urls") for n, e in reg.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def close_browsers(names, _at={}, run=subprocess.Popen) -> list:
    """Close them one after the other in a process of its own through mcps' stop: continued first, logins kept, one that hangs
 is given up after its limit and the next one goes on. Each is asked once in ten minutes."""
    now, stop = time.time(), "import sys; sys.path.insert(0, sys.argv[1]); import registry; [registry.stop(n, False) for n in sys.argv[2:]]"
    names = [n for n in names if now - _at.get(n, 0) >= 600]
    if not names or not (MCPS_BROWSER / "registry.py").is_file():
        return []
    _at.update(dict.fromkeys(names, now))
    log = Path.home() / "Library/Logs/mcps/browser/reap.log"
    try:
        with open(log if log.parent.is_dir() else os.devnull, "a") as out:
            run([sys.executable, "-c", stop, str(MCPS_BROWSER), *names], stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    except OSError:
        return []
    return names


LOG_SCAN_SEC, LOG_SCAN_CPU = 60, 50.0
LEFT_BROWSER_SEC = 600
LEFT_BROWSER = re.compile(r"launch-server --browser .*/jv-ui-bs-")      # tests/4-ui/harness.py BrowserServer


def _ps_rows() -> dict:
    """{pid: (parent, seconds up, command)}; empty when ps gives nothing."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,etime=,command="], capture_output=True, text=True, errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return {int(f[0]): (int(f[1]), _secs(f[2]), f[3]) for f in (l.split(None, 3) for l in out.splitlines()) if len(f) == 4}


def left_browsers(rows=None, kill=os.kill) -> list:
    """Pids of test browsers whose test is gone (launchd's now, LEFT_BROWSER_SEC old), ended with what they started. They were
 stopped when their keeper was killed, so a TERM alone never reached them (2026-12-22 to 24: two, 39 h)."""
    rows = _ps_rows() if rows is None else rows
    got = [p for p, (up, secs, cmd) in rows.items() if up == 1 and secs >= LEFT_BROWSER_SEC and LEFT_BROWSER.search(cmd)]
    for p in got:
        for q in [k for k, row in rows.items() if row[0] == p] + [p]:
            try:
                kill(q, signal.SIGKILL)
            except OSError:
                continue
    return got


def left_sims(rows=None, taken=None, clear=None) -> bool:
    """Shut down a simulator booted LEFT_BROWSER_SEC ago that nobody holds or waits for: heavylock did it only for its next
 holder, so one left by an ended job kept 0.9 GB. Never beside his own Simulator or Xcode window."""
    rows = _ps_rows() if rows is None else rows
    if not any(cmd.startswith("launchd_sim ") and secs >= LEFT_BROWSER_SEC for _, secs, cmd in rows.values()) \
            or any(re.search(r"/(Simulator|Xcode)\.app/Contents/MacOS/(Simulator|Xcode)\b", cmd) for _, _, cmd in rows.values()):
        return False
    import heavylock
    if heavylock.holder() or heavylock.tickets() if taken is None else taken:
        return False
    (clear or heavylock._clear_sims)(lambda line: print(f"governor: {line}", file=sys.stderr))
    return True


def log_scans(end=False, rows=None, kill=os.kill) -> list:
    """[(pid, seconds)]: a `log show` one of AI Legion's own claudes left reading the system log, whoever started that claude: the
 heartbeat's and the overseer's carry no job tag, and an Apple program shows no environment (12 h of
 log at a full core for 6 min, seen by nobody). Lowered to background; END: ended, while the whole Mac is short of memory."""
    if rows is None:
        try:
            out = subprocess.run(["ps", "-axo", "pid=,ppid=,etime=,%cpu=,command="], capture_output=True, text=True, errors="replace", timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        rows = {int(f[0]): (int(f[1]), _secs(f[2]), float(f[3]), f[4]) for f in (l.split(None, 4) for l in out.splitlines()) if len(f) == 5}
    got = []
    for pid, (up, secs, cpu, cmd) in rows.items():
        if secs < LOG_SCAN_SEC or cpu < LOG_SCAN_CPU or not re.match(r"(?:/usr/bin/)?log\s+show\b", cmd):
            continue
        for _ in range(12):
            if up not in rows or re.match(r"\S*/claude\s", rows[up][3]):
                break
            up = rows[up][0]
        if up not in rows:                           # nobody of ours: his own Terminal
            continue
        got.append((pid, secs))
        if end:
            try:
                kill(pid, signal.SIGTERM)
            except OSError:
                pass
        else:
            background_tree([pid])
    return got


def tier(job) -> int:
    """0 urgent / the Timeline's main line, 1 high (a private project), 2 normal, 3 low (AI Legion's own changes), 4 Initiative."""
    if urgent(job):
        return 0
    if initiative(job):
        return 4
    if not job.get("priority") and job.get("cwd") and Path(job["cwd"]).resolve() == TIMELINE.parents[1]:
        return 3                                      # AI Legion's own workspace, from before priorities were recorded
    return TIERS.get(job.get("priority") or "normal", 2)


def _timeline_running() -> list:
    """Names of today's running (◐) Timeline rows that are his own: the front gate's reading of them, so Notes is asked once."""
    return frontgate.own_rows()


def focus_projects(d, now=None) -> list:
    """Projects the Timeline's running row routes to (cached FOCUS_TTL in governor.json): the user's main line."""
    now = time.time() if now is None else now
    f = read_state(d).get("focus") or {}
    if now - f.get("at", 0) < FOCUS_TTL or not hasattr(d, "route"):
        return f.get("projects") or []
    names = _timeline_running()
    projects = sorted({p["name"] for n in names for p in d.route(n) if p.get("registered", True)})
    st = read_state(d)
    st["focus"] = {"at": now, "names": names, "projects": projects}
    write_state(d, st)
    return projects


def mark_focus(d, jobs, now=None) -> list:
    """Set / clear each live job's `focus` from the Timeline's main line; returns the jobs as they now stand."""
    live = [j for j in jobs if j["status"] in ("queued", "running")]
    if len(live) < 2 and not any(j.get("focus") for j in live):
        return jobs                                   # nothing competes: no Notes read
    on = set(focus_projects(d, now))
    out = []
    for j in jobs:
        want = j["status"] in ("queued", "running") and j["project"] in on
        out.append(_mark(d, j["id"], focus=want) if bool(j.get("focus")) != want else j)
    return out


def _rows(d) -> list:
    """His own ◐ rows: read from the Timeline by the real dispatch module, the last cached read otherwise (tests)."""
    try:
        return frontgate.own_rows() if hasattr(d, "route") else frontgate.cached_rows()
    except Exception:                                # noqa: BLE001
        return []


def _serves(job, rows) -> str:
    try:
        return frontgate.serves(job, rows)
    except Exception:                                # noqa: BLE001 (a Timeline read error never blocks a start)
        return ""


def note_serves(d, job_id, why, **fields) -> dict:
    """Record on JOB why it was made urgent for serving what the user is doing now (frontgate.serves)."""
    return _mark(d, job_id, serves={"at": now_iso(), "why": why}, **fields)


def row_named(job, rows) -> str:
    """Why JOB serves his current own ◐ row (the row named in its task or follow-ups), '' otherwise; urgent or not."""
    if job.get("standing"):
        return ""
    text = "\n".join([job.get("prompt") or ""] + [f.get("text") or "" for f in job.get("followups") or []])
    for row in rows:
        try:
            if frontgate.names_row(row, text):
                return i18n.t("server.gov.serves_row", row=row)
        except Exception:                            # noqa: BLE001
            continue
    return ""


def mark_serving(d, jobs, now=None, dry=False) -> list:
    """Mark urgent each live job that serves what the user is doing now, and record (serves) which urgent ones serve his
 ◐ row, the ones pin keeps from freezing; returns the jobs as they now stand (DRY: in memory only)."""
    live = [j for j in jobs if j["status"] in ("queued", "running") and not j.get("standing")]
    if not live:
        return jobs
    rows = _rows(d)
    hit = {}
    for j in live:
        mine = "◐" in ((j.get("serves") or {}).get("why") or "")
        why = row_named(j, rows) if j.get("urgent") else _serves(j, rows)
        if why and not mine and ("◐" in why or not j.get("urgent")):
            hit[j["id"]] = why
    if dry:
        return [dict(j, serves={"why": hit[j["id"]]}, urgent=True) if j["id"] in hit else j for j in jobs]
    return [note_serves(d, j["id"], hit[j["id"]], urgent=True) if j["id"] in hit else j for j in jobs]


def manual(job) -> bool:
    return bool((job.get("paused") or {}).get("manual"))


def _jobs(d, also=()) -> list:
    """The records a round is judged by: live and recent ones, not the whole history (dispatch.recent_jobs)."""
    read = getattr(d, "recent_jobs", None)
    return read(also=also) if read else d.all_jobs()


def _state_path(d) -> Path:
    return Path(d.STATE) / "governor.json"


def read_state(d) -> dict:
    try:
        return json.loads(_state_path(d).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(d, st):
    p = _state_path(d)
    # Every waiting worker and the service write this file unlocked: a shared tmp name let one writer's
    # os.replace take another's tmp away; steady.put keeps writers apart.
    steady.put(p, json.dumps(st, ensure_ascii=False, indent=1))


def _mark(d, job_id, **fields):
    with d.locked():
        job = d.read_job(job_id)
        job.update(fields)
        d.write_job(job)
        return job


def _label(job) -> str:
    return i18n.t("server.gov.label", project=job['project'], seq=job.get('seq') or '?')


def crunch() -> dict:
    """The shortage of the whole Mac the batch guard has on record now: {at, n, last, over_s}, {} when there is none."""
    try:
        d = json.loads((SERVICE_FILE.parent / "batchguard.json").read_text())
        return (d.get("crunch") or {}) if time.time() - d["at"] <= 30 else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def at_mac(_c=[0.0, False]) -> bool:
    """His screen is on and unlocked (looked at every 30 s)."""
    if not enabled():
        return False
    if time.time() - _c[0] > 30:
        from core import batchguard
        try:
            _c[:] = [time.time(), not batchguard.away()]
        except (OSError, subprocess.SubprocessError):
            _c[:] = [time.time(), True]
    return _c[1]


def movable(jobs, table, now=None, small=False) -> list:
    """Agents that may be ended for room, their session kept: never one he is at, one just let in, one coming up, one held by hand,
 one with a question open, one others queue behind, or one that only waits for its own background work, which would be lost.
 A frozen one first, then lower ones, his short ones last, the largest first. SMALL: for its place, not its memory, one just
 let in as well. A lower one just let in stays only while no job of his would be ended in its stead (settled)."""
    now = time.time() if now is None else now
    held = [j for j in jobs if holds_place(j, table) and j.get("claude_pid") in table]
    line = heavy_line(table)
    size = {j["id"]: footprint(j["claude_pid"], table, j["id"])["rss"] for j in held}
    can = [j for j in held if not relief(j) and not at_hand(j) and not coming(j, now) and not manual(j) and not j.get("ask")
           and not stopped_ext(j, table) and not heavy_blocks(j, line)]
    can = can if small else settled(can, size, now)
    return sorted(can, key=lambda j: (paused(j), lower(j), not quick(j, now), size[j["id"]]), reverse=True)


def spot(job) -> bool:
    """JOB has a starting place kept for it: his, and not begun or short."""
    return fresh(job) or quick(job)


def place_for(job, jobs, table, now=None) -> list:
    """The lower agent to end so JOB, his, gets its place: [] when none may go."""
    return [j for j in movable(jobs, table, now) if lower(j) and j["id"] != job["id"]][:1] if spot(job) else []


def older(job, jobs, table, now=None) -> list:
    """With no lower one to end: the one of his own to end for JOB, a start of his at a full cap, [] when none may go. Long at
 work, not asked for within FRESH_SEC, not short; one paused goes first (4238, 15 min of work, waited
 while two of ten hours, frozen, kept both places and went on before it). Only a start takes one, so no two take turns."""
    if not fresh(job, now) or place_for(job, jobs, table, now):
        return []
    can = [j for j in movable(jobs, table, now, small=True) if j["id"] != job["id"]]
    return ([j for j in can if lower(j)] or [j for j in can if his(j) and not spot(j) and not lately(j, now)])[:1]


def spoke_long(job, table, now) -> bool:
    """A transcription stopped inside JOB had run SPEECH_KEEP_SEC before it was stopped."""
    from core import batchguard
    cmds = commands(footprint(job["claude_pid"], table, job["id"])["pids"])
    pids = [str(p) for p, cmd in cmds.items() if batchguard.speaks(cmd, lambda p=p: batchguard.folder(p))]
    if not pids:
        return False
    try:
        out = subprocess.run(["ps", "-o", "etime=", "-p", ",".join(pids)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return max(map(_secs, out.split()), default=0) - (now - job["paused"].get("since_ts", now)) >= SPEECH_KEEP_SEC


def idle_held(job, jobs, table, short, now=None) -> list:
    """The frozen agent to end for JOB, a start of his SHORT bytes away: it does no work and its memory alone is enough. A lower
 one, else one of his own long at work that holds HOG_FRAC of RAM: no session of his ends for less (53aa, frozen with 4.4 GB, was named to 98b5 as
 the one to make way and never ended: only a want of a place ended it, not a want of memory). A browser outside its session
 stays open and is not counted; one that would close with the session keeps it: a form may be half filled."""
    now = time.time() if now is None else now
    if not fresh(job, now):
        return []
    windows, hog = set(getattr(table, "browsers", ())), HOG_FRAC * (int(_sysctl("hw.memsize", "0") or 0) or 16 * GB)

    def gives(j):
        own = tree(j["claude_pid"], table)
        return 0 if windows & set(own) else sum(mem_of(p, table) for p in own)
    can = [j for j in movable(jobs, table, now) if j["id"] != job["id"] and (j.get("paused") or {}).get("kind") == "run"
           and not j["paused"].get("way") and now - j["paused"].get("since_ts", now) >= WAY_END_SEC
           and (lower(j) or his(j) and not spot(j) and not lately(j, now)) and gives(j) >= (short if lower(j) else max(short, hog))]
    return next(([j] for j in can if not spoke_long(j, table, now)), [])


def just_ended(jobs, now=None) -> bool:
    """One was ended for its memory less than ENDED_WAIT_SEC ago: while the shortage lasts nobody comes in at once, a start
 alone takes 500 MB back (app-store-account 1 ended and started again four times in two minutes)."""
    now = time.time() if now is None else now
    for j in jobs:
        p = j.get("paused") or {}
        try:
            if p.get("kind") == "park" and now - datetime.fromisoformat(p["parked_at"]).replace(tzinfo=TZ).timestamp() < ENDED_WAIT_SEC:
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


def at_work(jobs, table=None) -> bool:
    """Somebody is at work or being let go right now; one with a question open or only waiting for a result is not."""
    return any(j["status"] in ("queued", "running") and not paused(j) and not j.get("ask") and not (table and only_waits(j, table)) for j in jobs)


def cooling(job, jobs, now=None) -> bool:
    """JOB waits out the minutes after another was ended for memory (just_ended); one ended for JOB itself does not count. Not a
 start of his, nor one of his with nobody at work: for those the memory measured now decides (his_fit; a55d,
 b876, 11:15 1d7a stood 247 / 106 / 177 s for the clock alone). One of his that has begun and would go on beside
 another keeps to it: cee9 was let in five times and ended 5-7 s later each time."""
    if fresh(job, now) or his(job) and not at_work([j for j in jobs if j["id"] != job["id"]]):
        return False
    return bool(crunch()) and just_ended([j for j in jobs if (j.get("paused") or {}).get("way") != job["id"]], now)


def shared(jobs, table) -> int:
    """Bytes the open agents hold together, each with what it started (its browser too)."""
    return sum(footprint(j["claude_pid"], table, j["id"])["rss"] for j in jobs if is_open(j, table) and j.get("claude_pid") in table)


def over_share(jobs, table, total=None, job=None) -> bool:
    """He is at the Mac and one more agent would take all of ours past OPEN_FRAC of its RAM, counted as they really are: five
 places say nothing of an agent that grew to 1.3 GB. The first one always has its place, and so has JOB, a
 start of his, while fewer than OPEN_MIN are at work and it does not stick (relieve would end the other one for it): memory
 measured now decides then (his_fit; jobhunt 1's browser filled the share and e397 stood with room for it)."""
    if job and fresh(job) and not crunch() and sum(1 for j in jobs if j["id"] != job["id"] and holds_place(j, table)) < OPEN_MIN:
        return False
    if not any(is_open(j, table) and j.get("claude_pid") in table for j in jobs) or not at_mac():
        return False
    total = total or int(_sysctl("hw.memsize", "0") or 0) or 16 * GB
    return shared(jobs, table) + START_NEED > OPEN_FRAC * total


# services of ours that only grow, started again at once by launchd: {label: (command, MB)} (1578 MB after 4 days)
SWELLS = {"com.example.social-mcp": (r"/social-mcp-darwin-arm64 ", 500)}


def swollen(table, run=subprocess.run, _at={}) -> list:
    out = []
    for label, (cmd, most) in SWELLS.items():
        got = run(["/usr/bin/pgrep", "-U", str(os.getuid()), "-f", cmd], capture_output=True, text=True, timeout=5).stdout.split()
        mb = sum(mem_of(int(p), table) for p in got if int(p) in table) >> 20
        if mb < most or time.time() - _at.get(label, 0) < 1800 or any(table[int(p)][2] >= 5 for p in got if int(p) in table):
            continue                                 # at work: the next round looks again
        _at[label] = time.time()
        run(["/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=20)
        out.append((label, mb))
    return out


def over_total(jobs, table, snap, more=0, extra=0, but="") -> bool:
    """One more agent would take the whole Mac past DEMAND_FULL of its RAM, with OPEN_MIN (and EXTRA) at work already."""
    if not (snap or {}).get("asked"):
        return False
    n = more + sum(1 for j in jobs if j["id"] != but and holds_place(j, table))
    return n >= OPEN_MIN + extra and snap["asked"] + (starting(jobs, but) + more + 1) * START_NEED > DEMAND_FULL * snap["total"]


def budget(snap) -> tuple | None:
    """(bytes all of AI Legion may hold: RAM less what the others hold, bytes it holds), or None when it is not known."""
    if not (snap or {}).get("asked") or not snap.get("others"):
        return None
    return snap["total"] - snap["others"], max(0, snap["asked"] - snap["others"])


def past_budget(snap) -> bool:
    b = budget(snap)
    return bool(b) and b[1] > b[0]


def over_budget(jobs, table, snap, more=0, but="") -> bool:
    """One more agent does not fit into what the budget leaves them beside the service, browsers and the rest of ours, at least
 BUDGET_MIN of RAM. The first one always starts; nothing at work is ended for it."""
    b = budget(snap)
    held = [j for j in jobs if j["id"] != but and holds_place(j, table)]
    if not b or not held and not more:
        return False
    theirs = sum(footprint(j["claude_pid"], table, j["id"])["rss"] for j in held if j.get("claude_pid") in table)
    left = max(BUDGET_MIN * snap["total"], b[0] - max(0, b[1] - theirs))
    return theirs + (starting(jobs, but) + more + 1) * START_NEED > left


def give_way(jobs, table, snap, now=None) -> list:
    """At most one agent to end now, its session kept (it goes on by itself, park): the whole Mac asks for more than DEMAND_FULL of
 its RAM and more than OPEN_MIN are at work, or one of his waits for the place a lower one holds. Before it sticks, where
 relieve acts after. Who goes: movable."""
    now = time.time() if now is None else now
    if not (snap or {}).get("asked") or crunch():
        return []
    held, can = [j for j in jobs if holds_place(j, table) and j.get("claude_pid") in table], movable(jobs, table, now)
    if not (len(held) > OPEN_MIN and snap["asked"] > DEMAND_FULL * snap["total"]):
        his_turn = any(his(j) and waiting(j) and not manual(j) and over_total(jobs, table, snap, but=j["id"])
                       and his_fit(j, snap, starting(jobs, now=now), jobs, table, now) != "tight" for j in jobs)
        can = [j for j in can if lower(j)] if his_turn else []
    return can[:1]


def just_in(job, mb, now=None) -> bool:
    """JOB went on less than ENDED_WAIT_SEC ago and holds under JUST_IN_MB: ending it gives back less than its next start takes
 (his urgent one let in every 5 min and ended 6 to 9 s later, three times, no work done)."""
    now = time.time() if now is None else now
    try:
        at = max(datetime.fromisoformat(x).replace(tzinfo=TZ).timestamp() for x in let_go(job))
    except (TypeError, ValueError):
        return False
    return 0 <= now - at < ENDED_WAIT_SEC and mb < JUST_IN_MB


def settled(jobs, size, now=None) -> list:
    """JOBS that may be ended for memory (SIZE: bytes by id): without those just let in, whose end gives little back. When that
 leaves none but his, the lower ones just let in stay in the choice and go before his (40: 701e of his was
 ended for 482 MB while d13c, let in 222 s before with 177 MB, worked on 86 s). With none of his in question they are spared."""
    late = {j["id"] for j in jobs if just_in(j, size[j["id"]] / 2 ** 20, now)}
    out = [j for j in jobs if j["id"] not in late]
    return out if not out or any(map(lower, out)) else out + [j for j in jobs if j["id"] in late and lower(j)]


def relieve(d, table=None, _seen={}) -> list:
    """Give memory back while the whole Mac is short of it (crunch): frozen agents are ended at once whatever froze them, then
 with every further burst one running, lower ones first, the largest first, until one is left. Sessions are kept and go
 on by themselves (park). jobhunt 1, frozen to make way and by that never ended, kept its memory 42 min."""
    c = crunch()
    if not c or not enabled():
        return []
    tbl = process_table() if table is None else table
    if not tbl:
        return []
    now, why = time.time(), i18n.t("server.gov.crunch", n=c["n"], mins=max(1, round((time.time() - c["at"]) / 60)))
    lines = [(None, i18n.t("server.gov.swollen", label=label, mb=mb)) for label, mb in swollen(tbl)]
    lines += [(None, i18n.t("server.gov.log_scan", pid=pid, secs=secs)) for pid, secs in log_scans(end=True)] if table is None else []
    live = [j for j in speaking(_jobs(d), tbl) if j["status"] in ("queued", "running") and j.get("claude_pid") in tbl and not j.get("ask")]
    due = [j for j in live if (j.get("paused") or {}).get("kind") == "run"]
    up = [j for j in live if not paused(j) and not stopped_ext(j, tbl) and not relief(j)]
    if len(up) > 1 and (_seen.get("at"), _seen.get("n")) != (c["at"], c["n"]):
        _seen.update(at=c["at"], n=c["n"])
        held = {j["id"]: footprint(j["claude_pid"], tbl, j["id"])["rss"] for j in up}
        if any(j.get("_speech") for j in up) and speech_fits(snapshot()):    # 20 b; 22:12:47: the other one had just been let in, so it was the only choice
            up = [j for j in up if not j.get("_speech")]
        up = settled(up, held, now)
        if up:
            due.append(pause(d, max(up, key=lambda j: (lower(j), not at_hand(j), not quick(j), held[j["id"]])), why, tbl))
    return lines + park_all(d, [j for j in due if not finishing(j, tbl, now)], why, tbl)


def open_cap(total=None) -> int:
    """How many agents may be open (running or frozen) at once on this Mac."""
    total = total or int(_sysctl("hw.memsize", "0") or 0) or 16 * GB
    return 1 if crunch() else OPEN_MAX or max(2, int(OPEN_FRAC * total / START_NEED))


def is_open(job, table) -> bool:
    """JOB holds processes: running, frozen, or let go and still starting. Held starts and closed (parked) ones do not."""
    if job["status"] not in ("queued", "running") or (paused(job) and job["paused"].get("kind") != "run"):
        return False
    # an empty table is a ps that failed on a busy Mac, not a Mac without agents (12 open read as 0)
    return not table or (job.get("claude_pid") or job.get("pid")) in table


def only_waits(job, table, now=None) -> bool:
    """JOB ended its turn and waits for background results (a merge, an approval) with nothing at work: the supervisor's
 `waiting` names what is out, none of it a subagent, and its whole tree has used next to no CPU since WAIT_SETTLE_SEC
 (2216 waited for an approval and the merge queue while jobs stood in line). A test run or build
 burns CPU, a frozen one says nothing: both keep their place. A new turn drops `waiting` (dispatch.back_to_work)."""
    w = (job.get("supervise") or {}).get("waiting") or {}
    now = time.time() if now is None else now
    if not w.get("pending") or w.get("agents") or paused(job) or now - w.get("at", now) < WAIT_SETTLE_SEC or not job.get("claude_pid") in table:
        return False
    return footprint(job["claude_pid"], table, job["id"])["cpu"] < WAIT_CPU


def holds_place(job, table) -> bool:
    """JOB counts against the cap: open, and not merely waiting for a result."""
    return is_open(job, table) and not only_waits(job, table)


def full(job, jobs, table, total=None, more=0, snap=None) -> bool:
    """Would opening JOB pass the cap, with MORE opened in this same tick? A frozen one is open already: going on adds
 nothing. One place past the cap is kept for a job he is waiting on at hand, one that brings the load down, or a start of
 his / a short one of his that no lower agent can make room for (spot); a lower one goes first (place_for)."""
    if is_open(job, table) or rush(job) or at_hand(job) and crunch():
        return False
    kept_one = spot(job) and not place_for(job, jobs, table)
    if over_total(jobs, table, snap, more, extra=int(at_hand(job) or relief(job)), but=job["id"]):
        return True
    if not his(job) and not at_hand(job) and not relief(job) and over_budget(jobs, table, snap, more, job["id"]):
        return True
    share = over_share(jobs, table, total, job)
    if his(job) and not crunch() and not share:
        return False
    if share or cooling(job, jobs):
        return True
    n = more + sum(1 for j in jobs if j["id"] != job["id"] and holds_place(j, table) and not (his(job) and paused(j) and lower(j)))
    return n >= open_cap(total) + (at_hand(job) or relief(job) or kept_one)


def over_why(snap, n) -> str:
    return i18n.t("server.gov.over_total", asked=f"{snap['asked'] / GB:.1f}", total=f"{snap['total'] / GB:.0f}", n=n)


def budget_why(snap, n) -> str:
    own, held = budget(snap)
    return i18n.t("server.gov.over_budget", held=f"{held / GB:.1f}", own=f"{max(0, own) / GB:.1f}", n=n)


def share_why(jobs, table, snap, n) -> str:
    return i18n.t("server.gov.over_share", held=f"{shared(jobs, table) / GB:.1f}", need=f"{START_NEED / GB:.1f}",
                  line=f"{OPEN_FRAC * snap['total'] / GB:.1f}", pct=round(OPEN_FRAC * 100), n=n)


def lacks(job, jobs, snap, n, table) -> str:
    """What a start of his still lacks, in figures: the memory short of it with N others starting, and who holds the places."""
    short = reserve(snap) + HIS_NEED + n * START_NEED - snap["avail"]
    out = i18n.t("server.gov.lacks_mem", short=f"{short / GB:.1f}", need=f"{(short + snap['avail']) / GB:.1f}") if short > 0 else ""
    if cooling(job, jobs):
        return out + i18n.t("server.gov.lacks_calm", mins=round(ENDED_WAIT_SEC / 60))
    way = (idle_held(job, jobs, table, short) if short > 0 else []) or place_for(job, jobs, table) or (older(job, jobs, table) if full(dict(job, paused={"kind": "start"}), jobs, table, snap=snap) else [])
    if way:
        return out + i18n.t("server.gov.lacks_way", label=_label(way[0]))
    held = [j for j in jobs if j["id"] != job["id"] and holds_place(j, table)]
    return out + (i18n.t("server.gov.lacks_place", label=i18n.t("server.gov.list_sep").join(_label(j) for j in held)) if held else "")


def fits(d, job_id, measure=snapshot, table=None):
    """Priority sets queue order. Every start must fit after accounting for concurrent starts."""
    me = d.read_job(job_id)
    still = kept_still(me)
    if still:
        return False, still
    if not me.get("focus") and hasattr(d, "route") and me["project"] in focus_projects(d):
        me = _mark(d, job_id, focus=True)
    rows = _rows(d)
    why = row_named(me, rows) if me.get("urgent") else _serves(me, rows)
    if why and "◐" not in ((me.get("serves") or {}).get("why") or ""):
        me = note_serves(d, job_id, why, urgent=True)
    heat = hot(me, _jobs(d))
    if heat and heat != ((me.get("hot") or {}).get("why") or ""):
        me = _mark(d, job_id, hot={"why": heat, "at": now_iso()}, urgent=True)
    jobs = _jobs(d)
    others = [j for j in jobs if j["id"] != job_id and j["status"] in d.LIVE and j.get("claude_pid")
              and not paused(j) and d.pid_alive(j["claude_pid"])]
    tbl = process_table(envs=False) if table is None else table
    keys = in_line(jobs, asking=job_id)
    ahead = sum(1 for j in jobs if j["id"] != job_id and waiting(j) and keys[j["id"]]["key"] < keys[job_id]["key"])
    told = (lambda key: wait_told(jobs, key)) if urgent(me) else (lambda key: "")   # noqa: E731
    snap = measure()
    way = behind(me, jobs)
    if way:
        return False, i18n.t("server.gov.behind", label=_label(way))
    exam = examtime.silence() or {}
    way = his_first(me, jobs, still={j["id"] for j in jobs if kept_still(j, exam)}, last=read_state(d).get("last_action", 0), table=tbl)
    if way:
        return False, i18n.t("server.gov.behind_his", label=_label(way))
    n = starting(jobs, job_id)
    miss = lacks(me, jobs, snap, n, tbl) if spot(me) else ""
    if full(dict(me, paused={"kind": "start"}), jobs, tbl, snap=snap):
        if over_total(jobs, tbl, snap, but=job_id):
            return False, over_why(snap, ahead + 1) + miss + told("server.gov.over_total")
        if not his(me) and over_budget(jobs, tbl, snap, but=job_id):
            return False, budget_why(snap, ahead + 1) + miss + told("server.gov.over_budget")
        if over_share(jobs, tbl, snap["total"], me):
            return False, share_why(jobs, tbl, snap, ahead + 1) + miss + told("server.gov.over_share")
        return False, i18n.t("server.gov.open_full", cap=open_cap(), n=ahead + 1) + miss + told("server.gov.open_full")
    verdict, why = judge(snap, START_NEED)
    fits_in = his_fit(me, snap, n, jobs, tbl) if his(me) else judge(with_starts(snap, n + 1), 0)[0]
    first = rush(me) and (his(me) or not any(fresh(j) and waiting(j) for j in jobs if j["id"] != job_id))
    ok = fits_in == "room" and (not ahead or first) or go_now(me, fits_in, jobs, keys)
    if ok:
        return True, i18n.t("server.gov.fits_urgent") if urgent(me) else why
    if verdict == "tight" or urgent(me) and fits_in == "tight":
        return False, (i18n.t("server.gov.fits_urgent_tight", why=why) + miss + told("server.gov.fits_urgent_tight")) if urgent(me) else why
    if cut_in(me, others):
        return False, i18n.t("server.gov.fits_no_cut", why=why)
    return False, i18n.t("server.gov.fits_line", n=ahead + 1, why=why) + told("server.gov.fits_line")


WAIT_KEYS = ("server.gov.fits_urgent_tight", "server.gov.fits_line", "server.gov.open_full", "server.gov.over_total", "server.gov.over_budget",
             "server.gov.over_share")


def waited(jobs, key, now=None) -> list:
    """Seconds the urgent held starts of the last WAIT_PAST_SEC waited for the reason KEY (one of WAIT_KEYS, matched by its
 fixed head), oldest first."""
    now = time.time() if now is None else now
    head = i18n.t(key).split("{")[0]
    out = []
    for j in jobs:
        for x in (j.get("paused_log") or []) if urgent(j) else []:
            if x.get("kind") != "start" or not str(x.get("why") or "").startswith(head):
                continue
            try:
                a, b = (datetime.fromisoformat(x[k]).replace(tzinfo=TZ).timestamp() for k in ("since", "until"))
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= now - b <= WAIT_PAST_SEC:
                out.append(b - a)
    return out


def wait_told(jobs, key, now=None) -> str:
    """What an urgent job held for KEY waits for and about how long, said the moment it is held (M0195): the median of
 that reason's waits over the last day, or that it is judged again every round when there are too few of them."""
    w = sorted(waited(jobs, key, now))
    if len(w) < 3:
        return i18n.t("server.gov.wait_recheck", secs=int(TICK_SEC))
    m = w[len(w) // 2]
    return i18n.t("server.gov.wait_about", mins=max(1, round(m / 60)), n=len(w), secs=int(TICK_SEC))


def his_fit(job, snap, n, jobs, table, now=None) -> str:
    """The verdict on a start of his with N others still starting: HIS_NEED for its own, the reserve untouched. A storm, paging or
 load that does not go away with every lower agent stopped comes from elsewhere: past HIS_WAIT_SEC it goes all the same,
 unless the Mac is in danger (severe_why) or memory is short."""
    s = dict(with_starts(snap, n), avail=snap["avail"] - n * START_NEED - HIS_NEED)
    got = judge(s, 0)[0]
    if got != "tight" or s["avail"] < reserve(s) or severe_why(s) or lag_short(s):
        return got
    since = (job.get("paused") or {}).get("since_ts")
    long = since and (time.time() if now is None else now) - since >= HIS_WAIT_SEC
    return "hold" if long and not any(running_lower(j, table) for j in jobs) else got


def running_lower(job, table) -> bool:
    """A lower agent at work, one his could take the place of."""
    return job["status"] in ("queued", "running") and not paused(job) and lower(job) and job.get("claude_pid") in table \
        and not stopped_ext(job, table)


def step_back(jobs, table, short, now=None) -> list:
    """Running lower agents to freeze so a start of his gets room: those only waiting for a result first, then the lowest tier,
 newest first; as many as hold SHORT bytes, all of them when SHORT is None (load, a storm). Frozen only, never ended for it
 (park_after): a stopped agent's pages age into the inactive ones, which count as available."""
    can = sorted((j for j in jobs if running_lower(j, table)), key=lambda j: j.get("started") or j["created"], reverse=True)
    can.sort(key=lambda j: (not only_waits(j, table, now), urgent(j), -tier(j)))
    out = []
    for j in can:
        if short is not None and short <= 0:
            break
        out.append(j)
        short = None if short is None else short - footprint(j["claude_pid"], table, j["id"])["rss"]
    return out


def go_now(job, fits_in, jobs, keys) -> bool:
    """a job he handed over now (urgent) starts whenever its start leaves the Mac short of nothing (FITS_IN, the
 verdict with its own and every pending start counted, is not tight), not only with the margin queued work waits for;
 behind only another urgent one waiting longer, and while fewer than PIN_FULL urgent ones run (12/15: six handed
 over at once still queue). Truly tight (memory under the reserve, CPU short) it still waits."""
    rank = pinned if pinned(job) else urgent         # an urgent one counts only the urgent ones running beside it
    running = sum(1 for j in jobs if j["id"] != job["id"] and rank(j) and j["status"] == "running" and not paused(j)
                  and j.get("claude_pid"))
    return (urgent(job) and fits_in != "tight" and (running < PIN_FULL or his(job)) and not any(
        j["id"] != job["id"] and urgent(j) and waiting(j)
        and keys[j["id"]]["key"] < keys[job["id"]]["key"] for j in jobs))


def make_way(frozen, snap, starting_n, job, at_cap=False) -> list:
    """Frozen agents to end now (session kept) so JOB, urgent, can start: a SIGSTOP keeps all of an agent's memory and
 its place in the open count (jobhunt 2, 1176 MB). Unpinned, not urgent, largest first; one for a place
 (AT_CAP), else as many as its start needs in memory; [] when that would still not make room. Never for a job he handed
 over: for that others are only frozen (step_back)."""
    if his(job):
        return []
    can = sorted((j for j in frozen if j["id"] != job["id"] and j["paused"].get("kind") == "run"
                  and not urgent(j) and not pinned(j) and not j["paused"].get("way")),
                 key=lambda j: -(j["paused"].get("rss_mb") or 0))
    if at_cap:
        return can[:1]
    gone, s = [], dict(snap, avail=snap["avail"] - starting_n * START_NEED - START_NEED)
    for j in can:
        if not mem_tight(s, 0):
            break
        gone.append(j)
        s = dict(s, avail=s["avail"] + ((j["paused"].get("rss_mb") or 0) << 20))
    return gone if gone and not mem_tight(s, 0) else []


def at_hand(job) -> bool:
    """He is at it right now: he waits to do his part, or it is the row he is working on."""
    return bool(job.get("present") or job.get("focus") or "◐" in ((job.get("serves") or {}).get("why") or "") or job.get("_speech"))


def speaking(jobs, table, cmds=None) -> list:
    """JOBS, `_speech` on those a transcription he waits for runs in now, by the batch guard's judgement (batchguard.ranked, speaks)."""
    from core import batchguard
    could = [j for j in jobs if j["status"] in ("queued", "running") and not paused(j) and j.get("claude_pid") in table and batchguard.ranked(j)]
    pids = {j["id"]: footprint(j["claude_pid"], table, j["id"])["pids"] for j in could}
    cmds = commands(sorted({p for ps in pids.values() for p in ps})) if cmds is None else cmds
    on = {i for i, ps in pids.items() if any(batchguard.speaks(cmds[p], lambda p=p: batchguard.folder(p)) for p in ps if p in cmds)}
    return [dict(j, _speech=True) if j["id"] in on else j for j in jobs]


def speech_fits(snap) -> bool:
    """No real shortage, by the lines a transcription he waits for starts by (heavylock.speech_busy): until then it is not stopped."""
    import heavylock
    return snap["avail"] >= heavylock.SPEECH_FLOOR and paging_of(snap) < PAGING_TIGHT and not severe_why(snap)


def in_line(jobs, asking="") -> dict:
    """{id: entry with the sort `key`} of every live job of JOBS (module docstring 14, lineup.order). ASKING has no pause
 on record yet but is about to wait, so it stands in the line as well."""
    held = lambda j: "line" if j["id"] == asking or waiting(j) else "other" if paused(j) else ""   # noqa: E731
    return lineup.order([j for j in jobs if j["id"] == asking or j["status"] in ("queued", "running")],
                        lambda j: (hand(j), not pinned(j), tier(j)), held)


def his_first(job, jobs, now=None, last=0.0, still=(), table=None) -> dict | None:
    """The one of his in the line that JOB, lower, neither starts nor goes on before (M0195, 2026-12-30: 28 5940 before
 4bd3, 25 66c5 before cee9, 11:23:30 fcd2 before d912), whatever keeps that one: memory, a place, the minutes after
 an end. None when nothing of his waits (STILL and those held for his test do not count), or once nobody has been at work for
 IDLE_FILL_SEC: then one lower goes on, alone, so the Mac never stands idle for one that cannot go. LAST: the last action."""
    if not lower(job):
        return None
    now = time.time() if now is None else now
    line = [j for j in jobs if j["id"] != job["id"] and his(j) and waiting(j) and j["id"] not in still]
    if not line:
        return None
    if not at_work([j for j in jobs if j["id"] != job["id"]], table):
        ended = [_stamp(p.get("parked_at")) for p in (j.get("paused") or {} for j in jobs)]
        since = [(j.get("paused") or {}).get("since_ts") or 0 for j in line]
        if now - max([last, *ended, *since]) >= IDLE_FILL_SEC:
            return None
    return min(line, key=lambda j: (hand(j, now), j["created"]))


def hand(job, now=None) -> int:
    """How near JOB is to him: he is at it; short and just asked for; just asked for; short, or asked for and not begun; his; not his."""
    if at_hand(job):
        return 0
    if lately(job, now) and spot(job):
        return 1 if quick(job, now) else 2
    return 3 if spot(job) else 4 if his(job) else 5


def waiting(job) -> bool:
    """In the line for room: paused and not held for another job or by the front gate."""
    return job["status"] in ("queued", "running") and paused(job) and not manual(job)


def place(jobs) -> dict:
    """{job id: how many waiting jobs go before it} for every live paused job: the line first, then the ones that wait
 for another job to end."""
    held = [j for j in jobs if j["status"] in ("queued", "running") and paused(j)]
    keys = in_line(jobs) if held else {}
    return {j["id"]: n for n, j in enumerate(sorted(held, key=lambda j: (manual(j), keys[j["id"]]["key"])))}


def starting(jobs, but="", now=None) -> int:
    """Agents let go so recently that the Mac does not show their weight yet: no claude so far, or started or resumed
 less than ACT_GAP_SEC ago."""
    now = time.time() if now is None else now
    n = 0
    for j in jobs:
        if j["id"] == but or j["status"] not in ("queued", "running") or paused(j):
            continue
        since = let_go(j)
        ago = now - datetime.fromisoformat(max(since)).replace(tzinfo=TZ).timestamp() if since else 0
        n += not j.get("claude_pid") or 0 <= ago < ACT_GAP_SEC
    return n


def with_starts(snap, n) -> dict:
    """SNAP as it will be once N more agents have started."""
    return dict(snap, avail=snap["avail"] - n * START_NEED)


def admit(d, job_id, measure=snapshot, table=None) -> bool:
    """Called by a job's worker before it launches claude. True = start now; False = the machine is tight and another
 agent is running, so the job is recorded as a held start (the governor's tick releases it)."""
    if manual(d.read_job(job_id)):
        return False                                 # made way before it started: wait_admitted holds it
    if not enabled():
        return not hold_still(d, job_id)
    ok, why = fits(d, job_id, measure, table)
    if not ok:
        _mark(d, job_id, paused={"since": now_iso(), "since_ts": time.time(), "why": why, "kind": "start",
                                 "rss_mb": 0, "told": False})
    return ok


def retell(d, snap, table, now):
    """Why each held start waits, judged again once a minute: the job it made way for may have ended long ago."""
    for j in _jobs(d):
        p = j.get("paused") or {}
        if not waiting(j) or p.get("kind") != "start" or now - p.get("judged_ts", 0) < RETELL_SEC:
            continue
        ok, why = fits(d, j["id"], lambda: snap, table)
        with d.locked():                              # let go meanwhile: left alone
            job = d.read_job(j["id"])
            if (job.get("paused") or {}).get("since_ts") == p.get("since_ts"):
                job["paused"].update({"judged_ts": now}, **({} if ok else {"why": why}))
                d.write_job(job)


def overdue(job, snap, now=None) -> bool:
    """Age promotes a waiting job only when the projected snapshot has room."""
    p = job.get("paused") or {}
    now = time.time() if now is None else now
    return (bool(p) and not p.get("manual") and not initiative(job) and now - p.get("since_ts", now) >= HOLD_MAX_SEC
            and judge(snap if p.get("kind") == "run" else with_starts(snap, 1), 0)[0] == "room" and not snap.get("starve"))


def lagging(snap) -> bool:
    """Idle CPU reacts before load1. Use load1 alone only when idle is unavailable."""
    idle = snap.get("idle")
    return idle < IDLE_MIN if idle is not None else snap["load1"] >= LOAD_HIGH * max(1, snap["ncpu"])


def severe_why(snap) -> str:
    """Why this Mac is past freezing one at a time ('' if not): load per core at LOAD_SEVERE, memory pressure critical or
 paging at PAGING_FULL, or the service itself starving (core/starve.py). Every agent that may be frozen is, at once."""
    load_x = snap["load1"] / max(1, snap["ncpu"])
    if snap.get("starve"):
        return i18n.t("server.gov.severe_starve", why=snap['starve'])
    if snap["level"] >= 4:
        return i18n.t("server.gov.severe_pressure")
    if paging_of(snap) >= PAGING_FULL:
        return i18n.t("server.gov.severe_swap", swap=paging_text(snap))
    if load_x >= LOAD_SEVERE:
        return i18n.t("server.gov.severe_cpu", load=f"{snap['load1']:.0f}", ncpu=snap['ncpu'], max=f"{LOAD_SEVERE:g}")
    return ""


def cut_in(job, jobs) -> bool:
    """Would JOB cut in on a higher-priority job that is running?"""
    return tier(job) >= TIERS["normal"] and any(j["id"] != job["id"] and j["status"] in ("queued", "running")
                                                 and not paused(j) and tier(j) < tier(job) for j in jobs)


def let_through(job, now) -> bool:
    """Resumed because it waited too long, less than HOLD_MAX_SEC ago: not a pause victim again yet."""
    log = job.get("paused_log") or []
    if not log or i18n.t("server.governor.no_wait_mark") not in (log[-1].get("resumed") or ""):
        return False
    try:
        until = datetime.fromisoformat(log[-1]["until"]).replace(tzinfo=TZ).timestamp()
    except (KeyError, ValueError):
        return False
    return now - until < HOLD_MAX_SEC


def wait_admitted(d, job_id, poll=5.0, measure=snapshot, aside=None):
    """Block the worker while its job is a held start; returns once the governor releases it (or it was aborted).
 With no service ticking (governor.json older than STALE_SEC) the worker re-judges by itself, so it never hangs;
 with one it has nothing to judge, and ASIDE (dispatch.step_aside) swaps it for a small waiter."""
    while True:
        job = d.read_job(job_id)
        if not paused(job) or job["status"] not in d.LIVE:
            return
        if aside and time.time() - read_state(d).get("at", 0) <= STALE_SEC:
            aside()                                  # the tick ends every kind of wait, making way too (six
        elif kept_still(job):
            pass
        elif manual(job):                            # such workers, 310 MB each, read every record again each 5 s)
            if not his_off(d, job) and (hold_over(job, _jobs(d)) or give_back(job, _jobs(d))):
                if job["paused"].get("gate") or not enabled():      # off: what it made way for is over, no line to stand in
                    resume(d, job, i18n.t("server.governor.yield_over"))
                    return
                to_auto(d, job_id)                   # into the line: several jobs may have waited for the same one
        elif time.time() - read_state(d).get("at", 0) > STALE_SEC:
            if fits(d, job_id, measure)[0]:
                resume(d, job, i18n.t("server.governor.room"))
                return
            if overdue(job, measure()) and not cut_in(job, _jobs(d)) and not behind(job, _jobs(d)) and not his_first(job, _jobs(d)):
                resume(d, job, i18n.t("server.governor.queue_timeout"))
                return
        time.sleep(poll)


class Deadline:
    """The run cap as a Timer that does not count frozen time: fires FIRE once now >= DEADLINE + frozen seconds. A job
 still at work then (ALIVE true) is left alone until it goes quiet or MORE further seconds are used up (`spent`)."""

    def __init__(self, read, deadline, fire, poll=5.0, alive=None, more=0.0):
        self.read, self.deadline, self.fire, self.poll = read, deadline, fire, poll
        self.alive, self.more, self.spent = alive, more, False
        self._stop = threading.Event()
        self.daemon = True

    def _run(self):
        while not self._stop.is_set():
            try:
                job = self.read()
                extra = frozen_secs(job) + (job.get("paused_before") or 0.0)
            except Exception:                        # noqa: BLE001 (record briefly unreadable: keep the old cap)
                extra = 0.0
            left = self.deadline + extra - time.time()
            if left <= 0:
                self.spent = bool(self.more) and left + self.more <= 0
                if self.spent or not (self.alive and self.alive()):
                    self.fire()
                    return
                left = self.poll
            self._stop.wait(min(self.poll, left))

    def start(self):
        threading.Thread(target=self._run, name="dispatch-deadline", daemon=True).start()

    def cancel(self):
        self._stop.set()


class Frozen:
    """Inside the terminal worker: is the job frozen now, and how long was it frozen since the last poll (the loop
 shifts its stall / startup / idle clocks by that much). Reads the record at most every EVERY seconds."""

    EVERY = 2.0

    def __init__(self, read):
        self.read, self.now, self._at, self._since = read, False, 0.0, None

    def poll(self, t=None) -> float:
        t = time.time() if t is None else t
        if t - self._at >= self.EVERY:
            self._at = t
            try:
                p = self.read().get("paused") or {}
            except Exception:                        # noqa: BLE001
                p = {}
            self.now = p.get("kind") in FROZEN
        if self.now:
            gone, self._since = (t - self._since) if self._since else 0.0, t
            return gone
        self._since = None
        return 0.0


# ---------------------------------------------------------------- making way (manual pause) and priority

def chain_end(jid, jobs) -> dict:
    """The last job on JID's work: itself, or the end of its continuations ({} when not on record)."""
    by_id, last = {j["id"]: j for j in jobs}, {}
    for _ in range(20):
        j = by_id.get(jid)
        if not j:
            break
        last = j
        nxt = [f["via"].split(":", 1)[1] for f in j.get("followups") or [] if (f.get("via") or "").startswith("continued:")]
        jid = nxt[-1] if nxt else j.get("resumed_as") or (j.get("liveness") or {}).get("resumed_as")
        if j["status"] in ("queued", "running") or not jid:
            break
    return last


def give_back(job, jobs, now=None) -> str:
    """Why JOB, held to make way for another that is not over yet, goes back into the line now ('' = it goes on waiting): that one
 is paused itself, or MAKE_WAY_MAX_SEC are up (2026-12-24 ef8c: 473 min for a job that was mostly frozen)."""
    p, now = job.get("paused") or {}, time.time() if now is None else now
    if not manual(job) or p.get("gate") or not p.get("for"):
        return ""
    ice = chain_end(p["for"], jobs).get("paused") or {}
    if ice and now - max(ice.get("since_ts", now), p.get("since_ts", now)) >= HAND_BACK_SEC:
        return i18n.t("server.gov.back_frozen")
    if now - p.get("since_ts", now) >= MAKE_WAY_MAX_SEC:
        return i18n.t("server.gov.back_time", mins=round(MAKE_WAY_MAX_SEC / 60))
    return ""


def behind(job, jobs):
    """The job of a higher rank held to make way for a third one: until it is back, JOB, lower, does not go on in its place
 (two lower ones worked 53 min while ef8c stood). None when there is none, and for a job of his."""
    if his(job) or at_hand(job) or relief(job):
        return None
    rank = lambda j: (not his(j), tier(j))   # noqa: E731
    for h in jobs:
        p = h.get("paused") or {}
        if (h["status"] in ("queued", "running") and p.get("manual") and p.get("for") and not p.get("gate") and h["id"] != job["id"]
                and rank(job) > rank(h) and chain_end(p["for"], jobs).get("id") != job["id"]):
            return h
    return None


def his_off(d, job) -> bool:
    """JOB is a round of a standing line he took off or paused: nothing but his word brings it back."""
    if not job.get("standing"):
        return False
    try:
        import standing
        s = standing.load(d.STATE).get(job["standing"], {})
        return not standing.is_on(s) or bool(s.get("paused_until") and standing.parse(s["paused_until"]) > standing.now())
    except Exception:                                 # noqa: BLE001 (unreadable: left as it is, never thawed on a guess)
        return True


def carried_on(jid, jobs, now=None) -> bool:
    """Is the work of job JID still going: live, continued as a live job (follow on an ended job, liveness resume),
 or failed / lost less than CARRY_GRACE ago, so a liveness resume may still come (a job once waited on
 another, itself a continuation of a third)."""
    by_id = {j["id"]: j for j in jobs}
    now = time.time() if now is None else now
    for _ in range(20):
        j = by_id.get(jid)
        if not j:
            return False
        if j["status"] in ("queued", "running"):
            return True
        nxt = [f["via"].split(":", 1)[1] for f in j.get("followups") or [] if (f.get("via") or "").startswith("continued:")]
        nxt = nxt[-1] if nxt else j.get("resumed_as") or (j.get("liveness") or {}).get("resumed_as")
        if not nxt:
            try:
                ended = datetime.fromisoformat(j.get("finished") or "").replace(tzinfo=TZ).timestamp()
            except ValueError:
                ended = 0
            may_resume = j["status"] == "failed" or bool((j.get("liveness") or {}).get("lost"))   # never a AI Legion abort
            return may_resume and now - ended < CARRY_GRACE
        jid = nxt
    return True


def hold_over(job, jobs, now=None) -> bool:
    """A manual pause ends once the job it made way for and its continuations have ended (without one: once no other
 agent runs); a front-gate pause ends once the gate opens, or his words close it: the hook then denies the call
 instead of holding the job (frontgate.py 7)."""
    p = job.get("paused") or {}
    if p.get("session"):                             # another user's session: only once he is away (sessionguard.py)
        import sessionguard
        return not sessionguard.busy()
    if p.get("gate"):
        return not frontgate.status(now)["closed"] or (not p.get("hand") and (
            bool(frontgate.by_words(now)) or frontgate.exempt(job, frontgate.cached_rows())))
    live = {j["id"]: j for j in jobs if j["status"] in ("queued", "running")}
    if p.get("for"):
        return not carried_on(p["for"], jobs, now)
    return not any(j["id"] != job["id"] and not paused(j) for j in live.values())


def hold(d, job_id, why="", for_job=None, table=None, front=False) -> dict:
    """Make way: freeze JOB's whole tree (or keep a not-yet-started job from starting); nothing is killed. It comes
 back by itself (hold_over) or with `dispatch.py resume`."""
    job = d.read_job(job_id)
    if job["status"] not in d.LIVE:
        raise ValueError(f"{job_id} is {job['status']}, not live")
    if for_job and not carried_on(for_job, _jobs(d, (for_job,))):
        raise ValueError(f"--for {for_job} is not running: the pause would end at once")
    if front and frontgate.serves(job, frontgate.cached_rows()):   # LESSONS urgent work is never gated
        raise ValueError(i18n.t("server.governor.not_held", job_id=job_id, serves=frontgate.serves(job, frontgate.cached_rows())))
    if for_job and urgent(job) and not begun(job):   # 2026-12-23 1a37: held 3 s after its start, up 96 min later
        raise ValueError(i18n.t("server.governor.not_begun", job_id=job_id))
    tbl = process_table() if table is None else table
    running = bool(job.get("claude_pid")) and job["claude_pid"] in tbl
    fp = footprint(job.get("claude_pid"), tbl, job_id) if running else {"pids": [], "rss": 0}
    why = why or (i18n.t("server.gov.make_way_for", job=for_job) if for_job else i18n.t("server.gov.front_wait") if front
                  else i18n.t("server.gov.make_way"))
    rec = {"since": now_iso(), "since_ts": time.time(), "why": why, "kind": "run" if running else "park" if (job.get("paused") or {}).get("kind") == "park" else "start",
           "rss_mb": round(fp["rss"] / (1 << 20)), "told": True, "manual": True, "for": for_job}
    out = _mark(d, job_id, paused=dict(rec, gate=True, hand=True) if front else rec)   # on record before it stops
    freeze(job.get("claude_pid"), fp["pids"], tbl)
    yield_locks(job_id, tbl, every=True)             # making way frees what it held (12/14 c3c8), also for whoever comes later
    return out


def revoke_lock(name, why) -> dict:
    """End the run holding lock NAME (heavy / testrun) so the next waiter gets it (heavylock.revoke)."""
    import heavylock
    import runlock
    return heavylock.revoke(heavylock.LOCK if name == "heavy" else runlock.LOCK, why)


def emergency(d, why, table=None) -> list:
    """The service is starving (core/starve.py): freeze every agent that may be frozen at once (pinned ones and AI Legion
 itself excepted), and end the frozen holders' locked runs; [(origin, chat line)]."""
    tbl = process_table() if table is None else table
    lines, jobs = [], _jobs(d)
    keep = kept([j for j in jobs if j["status"] in ("queued", "running") and not paused(j) and not stopped_ext(j, tbl)
                 and j.get("claude_pid") in tbl])
    out = [j for j in jobs if j["status"] in ("queued", "running") and not paused(j) and j.get("claude_pid") in tbl]
    others = any(map(his, out)) and any(running_lower(j, tbl) for j in out)     # his stop only once nothing lower runs (next round)
    for job in jobs:
        if job["status"] not in ("queued", "running") or paused(job) or stopped_ext(job, tbl) or (
                his(job) if others else False) or job["id"] in keep and not (others and lower(job)):
            continue
        if not job.get("claude_pid") or job["claude_pid"] not in tbl:
            continue
        j = pause(d, job, i18n.t("server.gov.emergency_why", why=why), tbl)
        _mark(d, job["id"], paused=dict(j["paused"], told=True))
        lines.append((job.get("origin"), i18n.t("server.gov.emergency_line", label=_label(job), why=why)))
    frozen = {j["id"] for j in _jobs(d) if paused(j) or stopped_ext(j, tbl)}
    for name, owner, pid, queued in held_locks(tbl):
        if owner in frozen or stopped(pid, tbl):
            revoke_lock(name, i18n.t("server.gov.emergency_why", why=why))
    return lines


def to_auto(d, job_id, why="") -> dict:
    """Hand a manual pause to the governor: the job stays frozen and resumes by itself once there is room."""
    job = d.read_job(job_id)
    p = job.get("paused") or {}
    if not p or p.get("gate"):
        raise ValueError(f"{job_id} has no manual (non-gate) pause to hand over")
    if not p.get("manual"):
        return job                                    # the tick and the job's worker both see the wait end
    rec = {k: v for k, v in p.items() if k not in ("manual", "for", "hand")}
    return _mark(d, job_id, paused=dict(rec, why=why or i18n.t("server.gov.to_auto", why=p.get('why'))))


def yield_to(d, job) -> dict:
    """The live job of a higher tier that JOB's continuation should wait for, or None (stopped-job continuations)."""
    live = [j for j in _jobs(d) if j["status"] in d.LIVE and j["id"] != job["id"] and not paused(j)]
    above = sorted((j for j in live if tier(j) < tier(job)), key=lambda j: (tier(j), j["created"]))
    return above[0] if above else None


def held_start(for_job, why) -> dict:
    """The `paused` record of a job created already making way (never launched until FOR_JOB ends)."""
    return {"since": now_iso(), "since_ts": time.time(), "why": why, "kind": "start", "rss_mb": 0, "told": True,
            "manual": True, "for": for_job}


def prioritize(d, job_id, table=None, pressing=False, present=None) -> dict:
    """Raise queue priority without overriding resource or manual holds."""
    job = _mark(d, job_id, urgent=True, **({"pressing": True} if pressing else {}), **({"present": present} if present else {}))
    # The next governor round applies the priority with fresh readings, off the request path.
    if (job.get("paused") or {}).get("gate"):
        job = frontgate.lift(d, sys.modules[__name__], job_id, i18n.t("server.governor.urgent"))   # urgent now serves him: gate pause ends
    return job


# ---------------------------------------------------------------- the tick

def yield_locks(job_id, table, every=False):
    """JOB was just frozen: end at once its run on a lock others queue for, and its test run whoever waits (12/15: the lane stood
 still 3-6 min behind a frozen holder each time). EVERY: it is ended or makes way, so it keeps none (701e made
 way for c811 before c811 asked for the simulators' lock, then neither could go on). The agent runs it again once it is back."""
    for name, owner, _pid, queued in held_locks(table):
        if owner == job_id and (every or queued or name == "testrun"):
            revoke_lock(name, i18n.t("server.governor.yield_frozen", job_id=job_id))


def pause(d, job, why, table) -> dict:
    """Freeze JOB, its record written first: a stop nothing on record explains is never let go by itself.
 `way` on the record: the start of his it makes room for (step_back)."""
    fp = footprint(job.get("claude_pid"), table, job["id"])
    out = _mark(d, job["id"], paused={"since": now_iso(), "since_ts": time.time(), "why": why, "kind": "run",
                                      "rss_mb": round(fp["rss"] / (1 << 20)), "told": False,
                                      **({"exam": True} if job.get("_exam") else {}), **({"way": job["_way"]} if job.get("_way") else {}), **({"bounced": True} if job.get("_end") or bounced(job) else {})})
    freeze(job.get("claude_pid"), fp["pids"], table)
    yield_locks(job["id"], table)
    return out


def bounced(job, now=None) -> bool:
    """JOB was frozen, let go and is to be frozen again within BOUNCE_SEC (app-store-account 1 went on seven
 times for 17 s each, a gigabyte in and out of the compressor, no work done)."""
    last = (job.get("paused_log") or [{}])[-1]
    try:
        let_go = datetime.fromisoformat(last["until"]).replace(tzinfo=TZ).timestamp()
    except (KeyError, TypeError, ValueError):
        return False
    return last.get("kind") in ("run", "park") and 0 <= (time.time() if now is None else now) - let_go <= BOUNCE_SEC


def park_after(job) -> float:
    """Seconds JOB may stay frozen before its session is ended: making way for another job is known to take long. Never for one
 frozen to let a start of his in (`way`): it goes on by itself in the same process."""
    p = job.get("paused") or {}
    if p.get("bounced"):
        return 0
    return float("inf") if p.get("way") else MAKE_WAY_PARK_SEC if p.get("for") else PARK_AFTER_SEC


def park_due(job, table, now, short=False) -> bool:
    """JOB is paused past park_after and its claude still holds memory: frozen, or launched although it was held
 (a --for that came while its worker was writing the checklist, 2026-12-15 8699). SHORT: past the budget, an idle session
 goes first, so OVER_PARK_SEC is the most."""
    p = job.get("paused") or {}
    return (job["status"] in ("queued", "running") and p.get("kind") in ("run", "start") and not job.get("ask")
            and job.get("claude_pid") in table and now - p.get("since_ts", now) >= (min(park_after(job), OVER_PARK_SEC) if short else park_after(job)))


def finishing(job, table, now) -> set:
    """What a due job must still finish writing (writers), continued while its claude stays frozen; nothing once
 WRITE_MAX_SEC past its limit (git removes its own lock on SIGTERM)."""
    if now - job["paused"].get("since_ts", now) >= park_after(job) + WRITE_MAX_SEC:
        return set()
    busy = writers(job["claude_pid"], footprint(job["claude_pid"], table, job["id"])["pids"], table)
    signal_tree(busy, signal.SIGCONT)
    return busy


def park(d, job, why, table) -> dict:
    """End the claude tree of a job frozen long enough (SIGSTOP never gives memory or swap back) while the job stays
 live; its worker sees `paused.kind == "park"`, waits like a held start and continues in the same session once
 resumed (dispatch.work). Marked before the kill, so the worker never reads it as a crash. WHY is kept only by
 callers without a reason of their own on the pause."""
    p = job.get("paused") or {}
    j = _mark(d, job["id"], paused=dict(p, kind="park", parked_at=now_iso(), told=False,
                                        why=p.get("why") or why))
    pid = job.get("claude_pid")
    yield_locks(job["id"], table, every=True)
    if pid and pid in table and pid not in guarded():
        if hasattr(d, "kill_tree"):
            d.kill_tree(pid)
        else:
            pids = footprint(pid, table)["pids"]
            signal_tree(pids, signal.SIGTERM)
            signal_tree(pids, signal.SIGCONT)
    return j


def resume(d, job, why, table=None) -> dict:
    archived = getattr(getattr(d, "registry", None), "Archived", None)
    if archived:
        try:
            d.registry.check_job(job)
        except archived:
            return job    # an ended project is never thawed (M0181); the long-freeze park ends its processes later
    if job["status"] in ("queued", "running") and kept_still(job):
        return job        # whoever asks: nothing goes on during his test or interview but what he names
    p = job.get("paused") or {}
    if not p:                                         # stopped from outside (no record): continue it all the same
        tbl = table if table is not None else process_table()
        if stopped_ext(job, tbl):
            signal_tree(list(reversed(tree(job.get("claude_pid"), tbl))), signal.SIGCONT)
            signal_tree(strays(job["id"], tbl), signal.SIGCONT)
        return job
    if p.get("kind") in FROZEN:                       # a held start never ran: nothing to continue
        tbl = table if table is not None else process_table()
        if p.get("kind") == "run" and alive(job.get("claude_pid")) and job["claude_pid"] not in tbl:
            tbl = process_table()                     # ps timed out under load 465, so nobody got the
            if job["claude_pid"] not in tbl:          # SIGCONT, yet the record was cleared and he was told it went on
                return job
        if p.get("kind") == "run":
            signal_tree(list(reversed(tree(job.get("claude_pid"), tbl))), signal.SIGCONT)
        signal_tree(strays(job["id"], tbl), signal.SIGCONT)   # by its own tag, so also after a park or a stale claude_pid
    secs = frozen_secs(job) - (job.get("paused_secs") or 0.0)
    log = ((job.get("paused_log") or []) + [{"since": p.get("since"), "until": now_iso(), "kind": p.get("kind"),
                                             "why": p.get("why"), "resumed": why}])[-PAUSE_LOG:]
    return _mark(d, job["id"], paused=None, paused_secs=round((job.get("paused_secs") or 0.0) + secs, 1),
                 paused_log=log)


def alive(pid) -> bool:
    try:
        os.kill(int(pid or 0) or -1 << 30, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, OverflowError):
        return False


def quota_now():
    """The newest weekly reading (initiative/quota.py, every 5 min), only when fresh and taken on the account in use now."""
    try:
        import accountswitch
        with open(jvhome.state() / "initiative" / "quota.jsonl", "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4096))
            q = json.loads(fh.read().splitlines()[-1])
        age = time.time() - datetime.fromisoformat(q["at"]).timestamp()
        return q if q.get("ok") and q.get("account") and q["account"] == accountswitch.current()[:8] and age < QUOTA_FRESH else None
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def requota(d, jobs) -> list:
    """A pause by hand whose reason is a weekly quota that ran low is judged again by today's reading (was the account he had just left). Over: the reason is corrected, a pause that also waits for a job (`for`) keeps
 waiting for it, one that had no other reason goes to the governor, which starts it once there is room."""
    due = [j for j in jobs if (j.get("paused") or {}).get("manual") and not j["paused"].get("quota")
           and j["status"] in ("queued", "running") and QUOTA_WHY.search(j["paused"].get("why") or "")]
    q = quota_now() if due else None
    left = q["seven_day"]["remaining"] if q else 0
    if left < QUOTA_LOW:
        return []
    read, out = localtz.to_local(datetime.fromisoformat(q["at"])), {}
    at = f"{read:%H:%M} {localtz.abbr(read)}"
    for j in due:
        p = j["paused"]
        why = i18n.t("server.gov.quota_for" if p.get("for") else "server.gov.quota_free", left=left, at=at, job=p.get("for"))
        _mark(d, j["id"], paused=dict(p, why=why, quota={"at": q["at"], "remaining": left, "was": p.get("why")}))
        if not p.get("for"):
            to_auto(d, j["id"])
        key = json.dumps(j.get("origin"), sort_keys=True)
        out.setdefault(key, (j.get("origin"), []))[1].append(_label(j))
    return [(o, i18n.t("server.gov.quota_line", left=left, at=at, labels=i18n.t("server.liveness.sep").join(ls))) for o, ls in out.values()]


_judged = set()                 # the session pauses rejudge has looked at, once per service run


def rejudge(d, jobs) -> list:
    """A parked job that waits because one of its commands was taken for another user's session, or a lock of this one, is judged
 again once those rules have changed (sessionguard.cleared): no longer meant, it waits for room like any other. The ids."""
    import sessionguard
    out = []
    for j in jobs:
        p = j.get("paused") or {}
        key = (j["id"], p.get("since_ts"))
        if j["status"] not in ("queued", "running") or not p.get("session") or p.get("kind") != "park" or key in _judged or his_off(d, j):
            continue
        _judged.add(key)
        if sessionguard.cleared(j):
            rec = {k: v for k, v in p.items() if k not in ("manual", "for", "hand", "gate", "session", "calls", "rules")}
            _mark(d, j["id"], paused=dict(rec, why=i18n.t("server.gov.rejudged")))
            print(f"governor: {j['id']} judged again by the present rules: its command reaches nobody's session, it goes on once there is room", file=sys.stderr)
            out.append(j["id"])
    return out


def heavy_holder() -> str:
    """Job id holding the Mac-wide simulator / xcodebuild lock (heavylock.py), or ""."""
    return heavy_line()[0]


def heavy_line(table=None) -> tuple:
    """(job holding the heavy lock, how many others queue for it). tests/run.py writes only its pid: its job is the
 DISPATCH_JOB in that process's environment (TABLE's tags)."""
    try:
        import heavylock
        h = heavylock.holder() or {}
        owner = str(h.get("owner") or getattr(table, "tags", {}).get(int(h.get("pid") or 0), ""))
        return owner, sum(1 for t in heavylock.tickets() if t.get("owner") != owner) if owner else 0
    except Exception:                                 # noqa: BLE001 (a lock read never breaks a tick)
        return "", 0


def held_locks(table=None) -> list:
    """[(name, owner job id, holder pid, how many others queue)] for the Mac-wide FIFO locks: `heavy` (simulators /
 xcodebuild, heavylock.py) and `testrun` (one tests/run.py, runlock.py); a pid-only holder's job is the
 DISPATCH_JOB in its environment."""
    out = []
    try:
        import heavylock
        import runlock
        for name, lock, queue in (("heavy", heavylock.LOCK, heavylock.QUEUE), ("testrun", runlock.LOCK, runlock.QUEUE)):
            h = heavylock.holder(lock)
            if not h:
                continue
            pid = int(h.get("pid") or 0)
            owner = str(h.get("owner") or "")
            owner = owner if owner.startswith("J") else str(getattr(table, "tags", {}).get(pid, "") or owner)
            out.append((name, owner, pid, sum(1 for t in heavylock.tickets(queue) if t.get("owner") != owner)))
    except Exception:                                 # noqa: BLE001 (a lock read never breaks a tick)
        return []
    return out


LOCK_NAMES = {"heavy": i18n.t("server.governor.lock_heavy"), "testrun": i18n.t("server.governor.lock_testrun")}


def lock_name(name) -> str:
    """LOCK_NAMES[name] in the interface language (core/i18n.py)."""
    return i18n.t("server.gov.lock." + name)


def making_way(pid) -> bool:
    """The batch guard keeps PID standing for a transcription he waits for (batchguard.make_way) and lets it go on afterwards."""
    try:
        from core import batchguard
        return batchguard.makes_way(pid)
    except Exception:                                 # noqa: BLE001 (not known: a frozen holder like any other)
        return False


def frozen_holds(jobs, table, verdict, now) -> list:
    """Locks whose holder is frozen while others queue: [(action, job, why)]. With room and the holder frozen by the
 governor itself, its session still there, none of his waiting that it may not pass (his_first), it is resumed (heavy) and finishes; otherwise the holder's run is ended (revoke: the lock goes to
 the next waiter, and a frozen agent never boots a simulator again when continued; c3c8)."""
    by_id, out = {j["id"]: j for j in jobs}, []
    for name, owner, pid, queued in held_locks(table):
        j = by_id.get(owner)
        lane = name == "testrun"                      # a frozen holder never keeps it: no grace, no waiter needed
        if not (queued or lane) or (j and j["status"] not in ("queued", "running")) or (owner.startswith("J") and not j):
            continue                                  # a job of another state folder (a test's) is never ours to end
        p = (j or {}).get("paused") or {}
        if not (p.get("kind") in FROZEN or stopped(pid, table) or j is not None and stopped_ext(j, table)):
            continue
        if p.get("kind") not in FROZEN and making_way(pid):
            continue                                  # it stands for a transcription he waits for and goes on by itself (batchguard.make_way)
        why = i18n.t("server.gov.lock_frozen", lock=lock_name(name), n=queued)
        if j and p.get("kind") == "run" and not manual(j) and verdict == "room" and not lane and not his_first(j, jobs, now, table=table):
            out.append(("heavy", j, why))
        else:
            out.append(("revoke", dict(j or {"id": owner or f"pid{pid}"}, _lock=name), why))
    return out


def heavy_blocks(job, line) -> bool:
    """Freezing JOB would stall the queue: it holds the heavy lock and other agents wait for it (a job once frozen
 while holding it, 3-6 queued behind a stopped process)."""
    return bool(line[0]) and job["id"] == line[0] and line[1] > 0


LET_GO = ("resume", "release", "overdue", "unhold", "heavy", "clear")


def plan(snap, jobs, table, now, last_action):
    """What one tick does: [(action, job, why)] with action in pause / park / resume / release / overdue / unhold /
 clear / refreeze. Pure except for reading TABLE, so tests feed it any machine. Every pause that is due is parked in
 the same tick, whatever froze it and whatever the verdict, except one let go right now."""
    out, verdict, why = decide(snap, jobs, table, now, last_action)
    if not any(a in LET_GO or a in ("pause", "park") for a, _, _ in out):
        for j in give_way(jobs, table, snap, now):
            out.append(("park" if paused(j) else "pause", dict(j, _end=True), i18n.t(
                "server.gov.way_total", asked=f"{snap['asked'] / GB:.1f}", total=f"{snap['total'] / GB:.0f}")))
    going = {j["id"] for a, j, _ in out if a in LET_GO or a == "park"}
    return out + [("park", j, why) for j in jobs if park_due(j, table, now, past_budget(snap)) and j["id"] not in going], verdict, why


def decide(snap, jobs, table, now, last_action):
    """plan without the parks: who is let go, lowered or frozen."""
    live = [j for j in jobs if j["status"] in ("queued", "running")]
    out = [("clear", j, i18n.t("server.governor.ended")) for j in jobs if paused(j) and j["status"] not in ("queued", "running")]
    active = [j for j in live if not paused(j) and j.get("claude_pid") and j["claude_pid"] in table]
    frozen = [j for j in live if paused(j)]
    active = [j for j in active if not stopped_ext(j, table)]   # stopped from outside: not running, not ours to resume
    line = heavy_line(table) if frozen or len(active) > MIN_ACTIVE else ("", 0)
    need = START_NEED                                # what one more takes, never the size of those running (see START_NEED)
    verdict, why = judge(snap, need)
    exam = snap.get("exam") or {}                    # he is in a test or an interview: these stay as they are, whatever room there is
    still = {j["id"] for j in frozen if exam and not named(j, exam["start"])}
    holds = [h for h in frozen_holds(jobs, table, verdict, now) if h[0] != "heavy" or h[1]["id"] not in still]
    out += holds
    frozen = [j for j in frozen if j["id"] not in {h[1]["id"] for h in holds if h[0] == "heavy"}]
    out += [("refreeze", j, "") for j in frozen if j["paused"].get("kind") == "run"]   # children started meanwhile
    locks = {h[1] for h in held_locks(table)} if exam else ()
    loud = [(j, exam_stop(j, table, snap, locks)) for j in active if exam and not named(j, exam["start"])]
    loud = [(j, w) for j, w in loud if w]
    out += [("pause", dict(j, _exam=True), i18n.t("server.gov.exam_pause", why=exam.get("why") or "", what=w)) for j, w in loud]
    active = [j for j in active if j["id"] not in {v["id"] for v, _ in loud}]
    held = [j for j in frozen if manual(j) and not j.get("_off") and j["id"] not in still]
    out += [("unhold", j, i18n.t("server.governor.yield_end")) for j in held if hold_over(j, jobs)
            and not (j["paused"].get("kind") == "run" and his_first(j, jobs, now, last_action, still, table))]
    out += [("giveback", j, why) for j in held if not hold_over(j, jobs) for why in [give_back(j, jobs, now)] if why]
    frozen = [j for j in frozen if not manual(j) and j["id"] not in still and not behind(j, jobs)]
    back = {j["id"] for j in frozen if his_first(j, jobs, now, last_action, still, table)}     # these stay until his has gone on
    keep = kept(active)
    short_mem = mem_tight(snap, need) if verdict == "tight" else ""
    cpu_only = verdict == "tight" and not short_mem and not snap.get("starve")
    fps = {j["id"]: footprint(j["claude_pid"], table, j["id"]) for j in active} if verdict == "tight" else {}
    burning = {k for k, fp in fps.items() if fp["cpu"] >= BUSY_CPU} if cpu_only or severe_why(snap) else set()
    # a kept urgently needed job's mlx-whisper held GBs at load 5.6 per core while 19 MB agents were frozen
    burning |= {k for k, fp in fps.items() if fp["rss"] >= HOG_FRAC * snap["total"]} if short_mem else set()
    # Priority is a tie breaker, never immunity when a job itself is burning CPU
    # or the foreground has stalled. Preserve progress among idle waiters.
    mine, under = {j["id"] for j in active if his(j)}, {j["id"] for j in active if lower(j)}
    if lag_short(snap) or snap["level"] >= 4 or paging_of(snap) >= PAGING_FULL:
        keep = set()
    elif verdict == "tight":
        keep -= burning
        if len(keep) == len(active) and (lagging(snap) or mem_tight(snap, need)):
            keep = set()
    if verdict == "tight" and mine:                  # while a lower one runs, his do not stop, not even severe: that one goes
        if under:                                    # this round, his the next if it was not enough
            keep, burning = (keep - (under if under <= keep else set())) | mine, burning - mine
        elif not severe_why(snap) and judge(snap, 0)[0] != "tight":   # short only of room for one MORE (RESEARCH 3, 2.8 GB
            keep = keep | mine                               # of 2.4 kept, nothing lower running): no reason to stop his
            burning -= mine
    if snap["level"] < 4 and not snap.get("starve"):
        up = {j["id"] for j in active if coming(j, now)}
        keep, burning = keep | up, burning - up
    heard = {j["id"] for j in active if j.get("_speech")}
    if heard and speech_fits(snap):                  # 20 b: under the reserve it finishes in minutes; frozen it starts over 
        keep, burning = keep | heard, burning - heard
    if verdict == "tight":
        out += [("demote", j, why) for j in active if j["id"] not in keep or j["id"] in burning]   # unless they are the load
    # raised again with room, or at once on getting a full-speed slot: tight all day, a kept job lowered earlier never
    # came back
    out += [("undemote", j, why) for j in active
            if j.get("demoted") and (verdict == "room" or j["id"] in keep and j["id"] not in burning)]
    shut = lambda j: full(j, jobs, table, snap["total"], snap=snap)   # noqa: E731
    keys = in_line(jobs) if frozen else {}
    first = sorted((j for j in frozen if not shut(j)), key=lambda j: (not (his(j) or at_hand(j)), hand(j, now) if spot(j) else 4, not pinned(j), pin_rank(j) if pinned(j) else 0, keys[j["id"]]["key"]))   # at the cap only those open go on
    turn = lambda j, why: i18n.t("server.line.turn", why=why, line=lineup.why(keys[j["id"]], now))   # noqa: E731
    outside = any(stopped_ext(j, table) for j in live)
    if not snap.get("starve") and not lag_short(snap) and snap["level"] < 4 and paging_of(snap) < PAGING_FULL:
        n0 = starting(jobs, now=now)
        for j in sorted((j for j in frozen if urgent(j) and j["id"] not in back and j["paused"].get("kind") in ("start", "park", "run")),
                        key=lambda j: (not his(j), j["paused"].get("kind") == "start" or begun(j), keys[j["id"]]["key"])):
            if j["paused"].get("kind") == "run":     # frozen: its memory is still held, going on takes none 
                if not begun(j):                     # stopped while coming up (the Mac was starving): its start goes on now
                    return out + [("resume", j, turn(j, i18n.t("server.gov.fits_urgent")))], verdict, why
                calm = judge(snap, 0)[0] if his(j) else verdict      # as it is stopped: not for want of room for one more
                if now - j["paused"].get("since_ts", now) < MIN_PAUSE_SEC or calm == "tight":
                    break
                if go_now(j, calm, jobs, keys):
                    return out + [("resume", j, turn(j, i18n.t("server.gov.fits_urgent")))], verdict, why
                break
            fits_in = his_fit(j, snap, n0, jobs, table, now) if his(j) else judge(with_starts(snap, n0 + 1), 0)[0]
            if not shut(j) and go_now(j, fits_in, jobs, keys):
                return out + [("release" if j["paused"]["kind"] == "start" else "resume", j,
                               turn(j, i18n.t("server.gov.fits_urgent")))], verdict, why
            due = [v for v in frozen if v["paused"].get("way") == j["id"] and v["paused"].get("bounced")
                   and now - v["paused"].get("since_ts", now) < WAY_NEXT_SEC]        # one ended for it just now: judged once that shows
            gone = place_for(j, jobs, table, now) if (shut(j) or crunch()) and not due and not cooling(j, jobs, now) else []
            if not gone and shut(j) and fits_in != "tight" and not due and not cooling(j, jobs, now):
                gone = older(j, jobs, table, now)
            room = snap["avail"] - n0 * START_NEED - HIS_NEED - reserve(snap)
            # the only one at work, and its memory would not be enough: it works on
            vain = lambda out: his(j) and room < 0 and len(active) == 1 and sum(   # noqa: E731
                footprint(v["claude_pid"], table, v["id"])["rss"] for v in out if not paused(v)) < -room
            if gone and (paused(gone[0]) or not vain(gone)):      # its session is kept, its memory and place are back by the next round
                return out + [("park" if paused(v) else "pause", dict(v, _end=True, _way=j["id"]), i18n.t("server.gov.his_place", label=_label(j)))
                              for v in gone], verdict, why
            way = (make_way(frozen, snap, n0, j, at_cap=True) if shut(j) and fits_in != "tight" else
                   make_way(frozen, snap, n0, j) if mem_tight(with_starts(snap, n0 + 1), 0) else [])
            if way:
                return out + [("park", v, i18n.t("server.gov.fits_urgent")) for v in way], verdict, why
            if his(j) and fits_in == "tight":
                due = sum((v["paused"].get("rss_mb") or 0) << 20 for v in frozen if v["paused"].get("way") == j["id"]
                          and now - v["paused"].get("since_ts", now) < ACT_GAP_SEC)      # frozen for it just now: its pages are still ageing
                idle = idle_held(j, jobs, table, -room, now) if room < 0 and not due else []
                if idle:
                    return out + [("park", dict(v, _way=j["id"]), i18n.t("server.gov.his_place", label=_label(j))) for v in idle], verdict, why
                stop = step_back(jobs, table, None if room >= 0 else -room - due, now)
                if stop and not vain(stop):
                    return out + [("pause", dict(v, _way=j["id"]), i18n.t("server.gov.his_place", label=_label(j))) for v in stop], verdict, why
                more = step_back(jobs, table, -room, now) if room < 0 else []       # another could still be frozen: this one keeps its time
                aged = [v for v in frozen if v["paused"].get("way") == j["id"] and v["paused"].get("kind") == "run" and not v.get("ask")
                        and now - v["paused"].get("since_ts", now) >= (ACT_GAP_SEC if more and not vain(more) else WAY_END_SEC)]
                if spot(j) and room < 0 and aged:    # stopped for it and still too little: only ending it gives memory back
                    return out + [("park", v, i18n.t("server.gov.his_place", label=_label(j))) for v in aged], verdict, why
            break                                    # the first urgent one waits for room; none slips past it
    if verdict != "tight" and (outside or now - last_action < ACT_GAP_SEC or any(a == "heavy" for a, _, _ in holds)):
        return out, verdict, why
    projected = with_starts(snap, starting(jobs, now=now))
    late = [j for j in first if j["id"] not in back and not pinned(j) and overdue(j, projected, now) and not cut_in(j, jobs)]
    if first and pinned(first[0]):
        late = []
    if any(urgent(j) for j in first):                # what has room for a lower one has room for his
        late = [j for j in late if urgent(j)]
    if late:
        mins = round((now - late[0]["paused"].get("since_ts", now)) / 60)
        return out + [("overdue", late[0], turn(late[0], i18n.t("server.gov.overdue", mins=mins, why=why)))], verdict, why
    severe = severe_why(snap)
    victims = [j for j in active if j["id"] not in keep and (severe or (not let_through(j, now) and not heavy_blocks(j, line)))
               and (j.get("demoted") or severe or mem_tight(snap, need))]   # on CPU load: lowered first, frozen a round later
    if cpu_only and burning:                        # freezing an agent that only waits for the model frees no CPU (12/15
        victims = [j for j in victims if j["id"] in burning]   # 23:18: a kept one's tests at load 51, four idle ones frozen)
    if not severe and any(urgent(j) for j in victims):   # his go last, also when a lower one was just let through or is only
        low = [j for j in active if not urgent(j) and j["id"] not in keep and not heavy_blocks(j, line)   # being lowered this round
               and (j["id"] in burning or not (cpu_only and burning))]   # (fd47 frozen, two jobhunt lines went on)
        if low:
            victims = [j for j in low if j.get("demoted") or mem_tight(snap, need)]
    floor = 0 if snap.get("starve") or snap["level"] >= 4 else MIN_ACTIVE
    if verdict == "tight" and len(active) > floor and victims:
        heavy = line[0]                              # freezing the simulator holder stalls everyone queued behind it
        order = sorted(victims, key=lambda j: (not quick(j, now), not lately(j, now), -asked_at(j) if lately(j, now) else 0, j["id"] != heavy, j["id"] in burning, not pinned(j), tier(j),
                                               j.get("started") or j["created"]),
                       reverse=True)                 # the load itself first, then unpinned; pins past PIN_FULL after them
        # freeze until enough (load 434, one agent per 45 s): down to capacity, all of them when severe
        n = len(order) if severe else max(1, len(active) - capacity(snap, len(active), need))
        n = min(n, len(order), len(active) - floor)
        return out + [("pause", v, severe or why) for v in order[:n]], verdict, severe or why
    if verdict == "room" and not snap.get("starve"):
        kept_for = 0                                 # what frozen urgent ones ahead still need to go on 
        young = None                                 # his, frozen less than MIN_PAUSE_SEC ago
        for j in first:
            p = j["paused"]
            if p.get("kind") == "run" and now - p.get("since_ts", now) < MIN_PAUSE_SEC:
                young = young or (j if urgent(j) and j["id"] not in back else None)
                if pinned(j) or urgent(j):
                    kept_for += max(0, START_NEED - ((p.get("rss_mb") or 0) << 20))
                continue
            fits_in = with_starts(snap, starting(jobs, now=now) + (p.get("kind") != "run"))   # frozen: its memory is held already
            if judge(dict(fits_in, avail=fits_in["avail"] - kept_for), 0)[0] == "room":
                if young and (not urgent(j) or j["id"] in back):   # room for a lower one is room for his (fd47, 4b0d)
                    return out + [("resume", young, turn(young, why))], verdict, why
                if j["id"] in back:
                    break
                return out + [("release" if p.get("kind") == "start" else "resume", j, turn(j, why))], verdict, why
            break                                    # its turn: nobody smaller slips past it
    return out, verdict, why


def park_all(d, jobs, why, table) -> list:
    """Park JOBS at once (each kill waits for its processes to end); one chat line per chat they came from."""
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        done = list(pool.map(lambda j: park(d, j, why, table), jobs))
    by = {}
    for was, j in zip(jobs, done):
        _mark(d, j["id"], paused=dict(j["paused"], told=True))
        by.setdefault(json.dumps(was.get("origin"), sort_keys=True), []).append(was)
    sep = i18n.t("server.gov.list_sep")
    return [(js[0].get("origin"), i18n.t("server.gov.parked", label=sep.join(_label(j) for j in js),
                                         mb=sum(j["paused"].get("rss_mb") or 0 for j in js))) for js in by.values()]


def hurried(d, now=None) -> bool:
    """A start of his that has just been held stood at the last round: the watcher looks again after SOON_SEC (core/ops.py)."""
    return 0 < (read_state(d).get("soon") or 0) - (time.time() if now is None else now)


def tick(d, measure=snapshot, table=None, now=None, dry=False) -> list:
    """One governor round (the dispatch watcher calls it every 15 s). Returns [(origin, chat line)]."""
    if not enabled():
        return []
    now = time.time() if now is None else now
    st = read_state(d)
    snap, tbl = measure(), (process_table() if table is None else table)
    snap = dict(snap, exam=examtime.silence(now))
    if table is None and not tbl:                     # ps gave nothing (timed out under load): no decision rests on that
        return []
    if not dry and table is None:
        nice_strays()
    jobs = _jobs(d, set((getattr(tbl, "tags", {}) or {}).values()))      # an old job may have left processes behind
    jobs = mark_serving(d, jobs, now, dry=True) if dry else mark_serving(d, mark_focus(d, jobs, now), now)
    jobs = mark_hot(d, jobs, now, dry=dry)
    st = read_state(d)                                # mark_focus may have refreshed the focus cache
    lines = throttle_runaways(tbl, jobs) if not dry and table is None else []   # a scan left running: lowered
    lines += end_left_frozen(tbl, jobs) if not dry and table is None else []    # an ended job's frozen leftovers
    if not dry and table is None:
        continue_left(tbl, jobs, now)
        log_scans()
        rows = _ps_rows()
        left_browsers(rows)
        left_sims(rows)
        for j, ask in big_browsers(tbl, jobs, now, {p: r[2] for p, r in rows.items()}):
            _mark(d, j["id"], browser_ask=ask)
            print(f"governor: {j['id']} is asked to tidy its browser {ask['name']} ({ask['mb']} MB)", file=sys.stderr)
        if past_budget(snap):
            for name in close_browsers(idle_browsers(tbl, jobs, now, {p: r[2] for p, r in rows.items()})):
                print(f"governor: past the budget, idle browser {name} is closed", file=sys.stderr)
    old = [] if dry else [j for j in jobs if j["status"] in ("queued", "running") and not paused(j) and frontgate.legacy(j)]
    gate = frontgate.status() if old else {}
    for j in old if gate.get("closed") else []:      # launched before the gate hook: freeze it whole meanwhile
        try:
            hold(d, j["id"], i18n.t("server.gov.front_legacy", why=gate['why']), table=tbl, front=True)
        except (ValueError, OSError):
            continue
        lines.append((j.get("origin"), i18n.t("server.gov.front_line", label=_label(j), why=gate['why'])))
    jobs = _jobs(d) if old and gate.get("closed") else jobs
    told = [] if dry else requota(d, jobs)
    if told:
        lines, jobs = lines + told, mark_hot(d, _jobs(d), now, dry=True)
    if not dry and rejudge(d, jobs):
        jobs = mark_hot(d, _jobs(d), now, dry=True)
    jobs = speaking([dict(j, _off=True) if manual(j) and his_off(d, j) else j for j in jobs], tbl)
    actions, verdict, why = plan(snap, jobs, tbl, now, st.get("last_action", 0))
    due = [j for a, j, _ in actions if a == "park" and not dry and not finishing(j, tbl, now)]
    late = {j["id"] for a, j, _ in actions if a == "park"}    # parked here, or finishing a write: not stopped again
    lines += park_all(d, due, why, tbl)
    for act, job, reason in actions:
        if act == "park" and not dry or act == "refreeze" and job["id"] in late:
            continue
        if dry:
            if act not in ("refreeze", "clear", "demote", "undemote"):
                lines.append((job.get("origin"), i18n.t("server.governor.dry", act=act, v2=_label(job) if job.get('created') else job['id'], reason=reason)))
            continue
        if act == "refreeze":
            freeze(job.get("claude_pid"), footprint(job.get("claude_pid"), tbl, job["id"])["pids"], tbl)
        elif act == "clear":
            resume(d, job, reason, tbl)
        elif act in ("demote", "undemote"):
            on = act == "demote"
            background_tree(footprint(job.get("claude_pid"), tbl, job["id"])["pids"], on)
            if bool(job.get("demoted")) != on:
                _mark(d, job["id"], demoted=now_iso() if on else None)
        elif act == "pause":
            j = pause(d, job, reason, tbl)
            lines.append((job.get("origin"), i18n.t("server.gov.paused", why=reason, label=_label(job),
                                                    mb=j['paused']['rss_mb'])))
            j = _mark(d, job["id"], paused=dict(j["paused"], told=True))
            if job.get("_end") and not finishing(j, tbl, time.time()):    # ended, not only stopped: he waits for its place
                park(d, j, reason, tbl)
        elif act in ("resume", "release"):
            mins = max(1, round((now - (job["paused"].get("since_ts") or now)) / 60))
            if paused(resume(d, job, reason, tbl)):   # its processes could not be read: still frozen, next tick
                continue
            lines.append((job.get("origin"), i18n.t("server.gov.room", why=reason, label=_label(job)) +
                          (i18n.t("server.gov.room_resumed", mins=mins) if act == "resume" and job["paused"].get("kind") == "run"
                           else i18n.t("server.gov.room_continued", mins=mins) if act == "resume"
                           else i18n.t("server.gov.room_started", mins=mins))))
        elif act == "overdue":
            resume(d, job, i18n.t("server.governor.no_wait") + reason, tbl)
            lines.append((job.get("origin"), i18n.t("server.gov.overdue_line", label=_label(job), why=reason, what=(
                i18n.t("server.gov.overdue_start") if job["paused"].get("kind") == "start"
                else i18n.t("server.gov.overdue_resume")))))
        elif act == "giveback":
            to_auto(d, job["id"], reason)
            lines.append((job.get("origin"), i18n.t("server.gov.back_line", label=_label(job), why=reason)))
        elif act == "unhold" and job["paused"].get("kind") != "run" and not job["paused"].get("gate"):
            to_auto(d, job["id"])                     # its process is gone: it starts again when there is room, not with
            lines.append((job.get("origin"), i18n.t("server.gov.requeued", label=_label(job))))   # all that waited beside it
        elif act == "unhold":
            resume(d, job, reason, tbl)
            lines.append((job.get("origin"), i18n.t("server.gov.unhold_line", label=_label(job), why=job['paused'].get('why'))))
        elif act == "revoke":
            h = revoke_lock(job["_lock"], reason)
            if h:
                lines.append((job.get("origin"), i18n.t("server.gov.revoke_line", label=_label(job) if job.get('created')
                                                        else job['id'], lock=lock_name(job['_lock']), why=reason,
                                                        run=h.get('label', ''))))
        elif act == "heavy":
            resume(d, job, reason, tbl)
            lines.append((job.get("origin"), i18n.t("server.gov.heavy_line", label=_label(job), why=reason,
                                                    was=job['paused'].get('why'))))
        if act in ("pause", "resume", "release", "overdue"):
            st["last_action"] = now
    if not dry:
        gone = {j["id"] for a, j, _ in actions if a in LET_GO}
        st["soon"] = max((j["paused"].get("since_ts", 0) + SOON_FOR for j in jobs if fresh(j) and waiting(j) and j["id"] not in gone), default=0)
        # A release can precede the first notice. Never write the pre-release
        # pause back over the current job when marking a notice as delivered.
        for job in jobs:
            if not job.get("paused") or job["paused"].get("told"):
                continue
            job = d.read_job(job["id"])
            p = job.get("paused") or {}
            if p.get("gate") and not p.get("told") and job["status"] in ("queued", "running"):
                lines.append((job.get("origin"), i18n.t("server.gov.gate_told", label=_label(job), why=p.get('why'))))
                _mark(d, job["id"], paused=dict(p, told=True))
            elif p.get("kind") == "start" and not p.get("told") and job["status"] in ("queued", "running"):
                lines.append((job.get("origin"), i18n.t("server.gov.held_start", why=p.get('why'), label=_label(job))))
                _mark(d, job["id"], paused=dict(p, told=True))
        retell(d, snap, tbl, now)
        st.update(snap=snap, verdict=verdict, why=why, at=now,
                  running=sum(j.get("status") == "running" and not paused(j) for j in jobs),
                  planned=[a for a, _, _ in actions if a != "refreeze"],
                  busy=cpu_owners(tbl, jobs) if verdict == "tight" else [])
        write_state(d, st)
    return lines


def status_text(d, measure=snapshot, table=None) -> str:
    """`dispatch.py governor`: the machine, its capacity right now, each live job's footprint, and the verdict."""
    snap, tbl = measure(), (process_table() if table is None else table)
    live = [j for j in _jobs(d) if j["status"] in d.LIVE]
    active = [j for j in live if not paused(j) and j.get("claude_pid") in tbl and not stopped_ext(j, tbl)]
    need, size = START_NEED, typical(footprint(j["claude_pid"], tbl)["rss"] for j in active)
    verdict, why = judge(snap, need)
    keep = kept(active) if verdict != "tight" else set()
    rows = [i18n.t("server.governor.status_mac", v1=snap['total'] / GB, v2=snap['avail'] / GB, v3=reserve(snap) / GB, get=PRESSURE.get(snap['level'], snap['level']), v5=snap['swap_used'] / GB, v6=snap['swap_total'] / GB, load1=snap['load1'], ncpu=snap['ncpu']) + ("" if snap.get("idle") is None else i18n.t("server.governor.status_idle", idle=snap['idle'])),
            i18n.t("server.governor.status_verdict", verdict=verdict, why=why, v3=size / (1 << 20), capacity=capacity(snap, len(active), need), len=len(active), sum=sum((1 for j in live if paused(j))))
            + ("" if enabled() else i18n.t("server.governor.status_off")),
            i18n.t("server.governor.status_open", n=sum(1 for j in live if holds_place(j, tbl)), cap=open_cap(snap["total"]),
                   line=sum(1 for j in live if not is_open(j, tbl)))
            + (i18n.t("server.governor.status_waits", n=idle) if (idle := sum(1 for j in live if only_waits(j, tbl))) else "")
            + (i18n.t("server.governor.status_asked", asked=snap["asked"] / GB, line=DEMAND_FULL * snap["total"] / GB, n=OPEN_MIN) if snap.get("asked") else "")]
    own = budget(snap)
    if own:
        rows.append(i18n.t("server.governor.status_budget", held=own[1] / GB, own=max(0, own[0]) / GB, others=snap["others"] / GB, least=BUDGET_MIN * snap["total"] / GB))
    for j in live:
        fp = footprint(j.get("claude_pid"), tbl)
        p = j.get("paused") or {}
        state = (i18n.t("server.governor.status_paused", get={'start': i18n.t("server.governor.kind_start"), 'park': i18n.t("server.governor.kind_park")}.get(p.get('kind'), i18n.t("server.governor.kind_frozen")), since=p.get('since', '')[11:16], why=p.get('why'))
                 if p else i18n.t("server.governor.status_ext") if stopped_ext(j, tbl) else
                 i18n.t("server.governor.status_only_waits") if only_waits(j, tbl) else i18n.t("server.governor.status_demoted") if j.get("demoted") else i18n.t("server.governor.status_running"))
        lvl = (i18n.t("server.governor.lvl_never", pin=pin(j)) if j["id"] in keep else i18n.t("server.governor.lvl_urgent", pin=pin(j), PIN_FULL=PIN_FULL)
               if pinned(j) else
               (i18n.t("server.governor.tier_priority"), i18n.t("server.governor.tier_high"), i18n.t("server.governor.tier_normal"), i18n.t("server.governor.tier_low"), i18n.t("server.governor.tier_idle"))[tier(j)])
        rows.append(i18n.t("server.governor.status_row", _label=_label(j), id=j['id'], v3=fp['rss'] / (1 << 20), cpu=fp['cpu'], lvl=lvl, state=state))
    exam = examtime.silence()
    if exam:
        rows.append(i18n.t("server.gov.exam_line", why=exam.get("why") or "", n=sum(1 for j in live if paused(j) and kept_still(j, exam))))
    keys, spot = in_line(live), place(live)
    for j in sorted((j for j in live if j["id"] in spot), key=lambda j: spot[j["id"]]):
        rows.append(i18n.t("server.line.row", n=spot[j["id"]] + 1, label=_label(j), id=j["id"], line=lineup.why(keys[j["id"]]))
                    + (i18n.t("server.line.held", why=j["paused"].get("why")) if manual(j) else ""))
    try:
        import heavylock
        rows.append(heavylock.status_line())
        import runlock
        rows.append(runlock.status_line())
    except Exception as e:                            # noqa: BLE001
        rows.append(i18n.t("server.governor.heavy_unreadable", e=e))
    busy = cpu_owners(tbl, live)
    if busy:
        rows.append(i18n.t("server.governor.cpu_owners", rows=i18n.t("server.usage.sep").join(
            f"{w} · {n} {c}%" for w, n, c in busy[:8])))
    try:                                              # who holds the memory: agents are only part of it (usage.py)
        import usage
        rows += usage.lines(usage.breakdown(jobs=live))
    except Exception as e:                            # noqa: BLE001 (a display extra never breaks the status)
        rows.append(i18n.t("server.governor.usage_unreadable", e=e))
    return "\n".join(rows)
