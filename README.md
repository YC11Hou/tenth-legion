<p><img src="docs/screenshots/cover.png" alt="Tenth Legion. You give the order. The legion gets it done. On iPhone, Mac, the web, voice, Discord and Telegram; beside it the chat on a Mac and on a phone, with two agents at work." width="100%"></p>

You give the order. The legion gets it done. Tenth Legion is a team of AI agents that lives on your Mac, led by one commander, and the commander is the only one you talk to. **It is not an assistant that waits for a prompt: it stays on all day, watches what comes in, and comes to you first.**

1. **It commands.** Say roughly what you want. It finds the right project, briefs the agents, sets several to work at once, follows them through, and calls the job done only when the result passes its checks.
2. **It takes the initiative.** When you say nothing, it still checks your messages and uses idle time for work worth doing.
3. **It learns how you work.** It has memory, and it evolves itself.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/team-dark.svg">
  <img src="docs/team-light.svg" alt="You give one order from iPhone, Mac, the web, voice, Discord or Telegram. The commander also keeps watch on mail, messages and MCP sources. It sends three agents out at the same time, each in its own project folder, judges each against a checklist, sends one back to fix what is missing, plans the next step, and reports to you." width="100%">
</picture></p>

<p><a href="#7-install">Install</a> · <a href="#6-how-it-is-built">How it is built</a> · <a href="#11-license">License</a></p>

<p><i>Early release. What has been tested and what has not is under <a href="#8-status">Status</a>.</i></p>

## 1. It commands

<p><img src="docs/demo.gif" alt="One order becomes two jobs; one agent is sent back because the total was not checked, then both report" width="100%"></p>

*The real page in one take, on demo data. The agents' work is scripted to fit half a minute.*

You talk to the commander and to no one else. It runs both ends of the work.

**Hand-off.** Describe what you want, as roughly as you like. The commander works out which project it belongs to and puts an agent to work in that folder. You never look for the folder or write a prompt. Every agent receives the same five-part brief:

<table>
  <tr><th width="200" align="left">Part</th><th width="800" align="left">What it carries</th></tr>
  <tr><td valign="top">Request</td><td valign="top">What you asked for, in your own words</td></tr>
  <tr><td valign="top">Background</td><td valign="top">What led to it, taken from the conversation</td></tr>
  <tr><td valign="top">Problem</td><td valign="top">What is wrong or missing right now</td></tr>
  <tr><td valign="top">Goal</td><td valign="top">What has to be true when the work is done</td></tr>
  <tr><td valign="top">Rules</td><td valign="top">The standing rules every agent works under</td></tr>
</table>

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/chat-dark.png">
  <img src="docs/screenshots/chat-light.png" alt="One message becomes two jobs in two projects; the panel on the right shows every agent, its checklist and what waits for you" width="100%">
</picture></p>

**Oversight.** The commander keeps a live record of every agent and checks each result against a checklist written before the start. It judges on evidence: files, command output, screenshots. What falls short goes back with the gaps named, and a job that was cut off is picked up again. That is what keeps long work on course.

**It keeps going.** A finished step is not the end. The commander holds what came back against your original words, decides the next step, writes it into the record and hands it out, hour after hour, until the matter is done or needs something only you can give. If four plans in a row move nothing, it stops and tells you what it tried.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/job-dark.png">
  <img src="docs/screenshots/job-light.png" alt="An agent at work: its acceptance checklist, what it is doing now and its reasoning" width="100%">
</picture></p>

Memory, swap and load decide how many agents run at once, so the Mac stays yours to use. Sending, cancelling, declining and force-pushing stop at a gate that checks you gave the order.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/approval-dark.png">
  <img src="docs/screenshots/approval-light.png" alt="An agent stopped at a force push, with Deny and Allow" width="100%">
</picture></p>

<a id="watch"></a>

## 2. It takes the initiative

**It stays informed.** New mail, SMS and iMessages are read within about a minute. Every hour outside quiet hours, a full round goes through mail, messages and reminders. Connect more through MCP, list them in `skills/daily-check/SKILL.md`, and they join the same round. You get the conclusion, the deadline in your own time zone, and the next step, without asking. Matters still open are looked at again every few minutes, checked, planned again and picked up, whether or not you have said anything since.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/day-dark.png">
  <img src="docs/screenshots/day-light.png" alt="A day in one chat: a morning report, an urgent mail, and a finished task, each opened by the commander" width="100%">
</picture></p>

**It finds work worth doing.** When you are away and the Mac has room to spare, it uses what it has learned to choose something valuable to you, works on it, and puts the result in your morning report. This work stays in one sealed folder: it sends nothing and spends nothing.

What a day can look like:

<table>
  <tr><th width="110" align="left">When</th><th width="890" align="left">What happens</th></tr>
  <tr><td valign="top"><b>07:30</b></td><td valign="top">The morning report is waiting: mail and messages worth your time, what is due, and what the agents did overnight.</td></tr>
  <tr><td valign="top"><b>09:12</b></td><td valign="top">A mail lands that cannot wait. You get what it wants, by when, and the next step. Give the order and the reply is written.</td></tr>
  <tr><td valign="top"><b>12:40</b></td><td valign="top">You give one order from your phone with two unrelated jobs in it. Two agents start at once, each in the project it belongs to.</td></tr>
  <tr><td valign="top"><b>14:05</b></td><td valign="top">One agent comes back with the job half right. The commander sends it back with what is missing, and reports when it holds up.</td></tr>
  <tr><td valign="top"><b>16:30</b></td><td valign="top">A step needs your face, your payment or your signature. That is when the commander comes to you, with everything before that step already done.</td></tr>
  <tr><td valign="top"><b>02:00</b></td><td valign="top">You are asleep and the Mac is idle. The commander picks something worth doing, has an agent work on it in its own folder, and puts the result in the morning report.</td></tr>
</table>

## 3. It learns how you work

It grows in two ways: memory and self-evolution.

- **Memory** is what it knows: your preferences, the facts that matter, past work and its conclusions. Every conversation, device and agent shares it.
- **Self-evolution** is how it works: it improves its own workflows, checks and code, and a code change that does not start is rolled back.

**Every correction you make becomes a lesson.** It recognizes the correction by itself, writes down what went wrong, why, and what to do from now on, then decides where the lesson goes: something to remember goes into memory, something to do differently goes to self-evolution. You should not have to say it twice.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/memory-dark.png">
  <img src="docs/screenshots/memory-light.png" alt="Standing rules learned from corrections, each with its date and where it applies" width="100%">
</picture></p>

You can read, edit or switch off every entry. Agents work inside the projects you already have, with your own apps and MCP servers. Orders can come from the web, the iPhone app, the Mac app, Discord, Telegram or voice, and all of them share one memory.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/phone-dark.png">
    <img src="docs/screenshots/phone-light.png" alt="The same conversation on a phone" width="32%">
  </picture>
</p>

## 4. What sets it apart

1. **Say it roughly, to one commander.** You never pick an agent, a folder or a prompt. The commander finds the project folder the work belongs to and hands the agent one standard brief in five parts: your request in your own words, the background, the problem, the goal and the rules. What comes back is judged against a checklist and against what you asked for, not on the agent's word.
2. **It works before you ask.** Every hour outside quiet hours it goes through every source you have connected, and when the Mac is idle it picks work worth doing for you and gets it done. The results are in your morning report.

## 5. Every screen

The pages and panels of the app in seven groups, on invented demo data. Full size: <a href="docs/screenshots/tour-light.png">light</a> · <a href="docs/screenshots/tour-dark.png">dark</a>.

<p><a href="docs/screenshots/tour-light.png"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/tour-dark.png">
  <img src="docs/screenshots/tour-light.png" alt="All screens in seven groups. Chat and agents: chat, an agent at work, an approval, answers with pictures and files, the picture viewer, the file viewer. Conversations and voice: voice call, voice chat, incognito chat, search, all chats, commands. Every day: today, week, goals with what counted towards them, hourly check, work done unasked, adding a to-do. Memory and self-evolution: standing preferences, adding one, project routing. Setup and settings: first run, all settings, passkey sign-in, appearance, shortcuts, the Mac out of reach. iPhone and Mac apps: devices in the Mac menu bar, letting a new device in, pairing on the iPhone. On the phone: chat, menu, an agent at work, today, hourly check, voice call." width="100%">
</picture></a></p>

## 6. How it is built

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.svg">
  <img src="docs/architecture-light.svg" alt="Architecture: messages from any surface reach a router on your Mac; its own duties go to the chat session, project work goes through dispatch into a supervised loop of checklist, agent and verdict" width="100%">
</picture></p>

The chat and every agent are [Claude Code](https://docs.claude.com/en/docs/claude-code) sessions. Everything that makes them a command (routing, checking, gates, scheduling, memory) and the apps are in this repository.

<table>
  <tr><th width="560" align="left">Part</th><th width="440" align="left">Where</th></tr>
  <tr><td valign="top">Service, chat, router, heartbeat, setup</td><td valign="top"><code>tenthlegion/core/</code></td></tr>
  <tr><td valign="top">Dispatch, checking, gates, scheduling of agents</td><td valign="top"><code>tenthlegion/dispatch/</code></td></tr>
  <tr><td valign="top">Web page, iPhone app, Mac app</td><td valign="top"><code>tenthlegion/web/</code></td></tr>
  <tr><td valign="top">Encrypted link between phone and Mac</td><td valign="top"><code>tenthlegion/link/</code></td></tr>
  <tr><td valign="top">Work of its own while you are away</td><td valign="top"><code>tenthlegion/initiative/</code></td></tr>
  <tr><td valign="top">Voice</td><td valign="top"><code>tenthlegion/voicechat/</code></td></tr>
  <tr><td valign="top">Time log, preferences, reminders</td><td valign="top"><code>skills/</code></td></tr>
</table>

**Goals that keep themselves up to date.** Optional, and off until you turn it on in Settings > Modules. Say how long a period is and how many goals you want in it. Each goal counts days, hours or times from what you finish in your Timeline, a number you log, or your own word that it is done, and it shows the entries that counted. When the period ends you look at the results, correct what is wrong and take the goals you choose into the next one; earlier periods stay to look back on. Nothing is set beforehand, everything stays on your Mac, and turning it off again loses nothing.

**Add your own pages.** A module is one folder of yours: a page in the sidebar, the data it keeps, and what the commander should know about it. Put it in, turn it on in Settings, and it appears beside Today and Week. Updates never touch it, and a broken one only stops itself. Goals is one of them, so you can read how it is made. How to make one: [docs/modules.md](docs/modules.md).

## 7. Install

You need macOS 14 or later, [Claude Code](https://docs.claude.com/en/docs/claude-code) installed and signed in, and Apple's Command Line Tools (`xcode-select --install`), whose Python runs the service.

**One line.** Paste it into Terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh | bash
```

It checks the Mac first and names anything missing together with the command that installs it. Then it installs, starts the service, and prints the address and a one-time code. It never uses `sudo`. Everything goes into `~/.tenth-legion` (the program in `app`, your data in `data`), plus one background job in `~/Library/LaunchAgents`.

- **Update:** run the same line again. Your settings and data stay as they are. If it was cut off, the same line goes on.
- **Uninstall:** your data stays unless you add `--delete-data`.

```sh
curl -fsSL https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh | bash -s -- --uninstall
```

**Read the script first.** Download it, look at it, then run it:

```sh
curl -fsSLO https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh
less install.sh
bash install.sh
```

**By hand.** In a folder of your choice:

```sh
git clone https://github.com/YC11Hou/tenth-legion.git
cd tenth-legion
# Python packages for the service
./tenthlegionctl deps
# asks where to keep your data, starts the service, prints a one-time code
./tenthlegionctl install
```

A clone inside Desktop or Documents also needs Full Disk Access: `./tenthlegionctl fda` takes you through it. Xcode is needed only to build the apps, and a Cloudflare account only for the phone relay.

Then open the address it prints, normally <http://localhost:8787>, enter the code and register a passkey (`./tenthlegionctl web-enroll` in the program folder prints a new code). The commander takes it from there and sets itself up with you, in conversation.

<p><picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/setup-dark.png">
  <img src="docs/screenshots/setup-light.png" alt="First-run setup as a conversation: Tenth Legion proposes a folder and asks whether to create it there" width="100%">
</picture></p>

It looks before it asks, says why it wants to know, and takes "skip" for an answer. Language comes first (English or Simplified Chinese, for the whole interface). Folders are proposed one by one and created only after you agree. macOS permissions are explained and read back, and System Settings opens only when you press the button. System Integrity Protection stays on unless you decide otherwise. Prefer a form? **All settings** shows every question on one page, and `./tenthlegionctl setup` does the same in a terminal.

## 8. Status

This is the first public release, and it is early.

<table>
  <tr><th width="420" align="left"></th><th width="580" align="left">State</th></tr>
  <tr><td valign="top">Install, first sign-in, setup as a conversation, opening the page</td><td valign="top">Tested on 16 December 2026 with the one-line install in an empty home folder, up to the open page; updating and uninstalling as well</td></tr>
  <tr><td valign="top">Orders, agents, checklists, sending back, resuming, the morning report, reading mail and messages, work of its own while you are away, learning from your corrections</td><td valign="top">In daily use in the private setup this code comes from; not yet tested end to end in this build</td></tr>
  <tr><td valign="top">iPhone and Mac apps</td><td valign="top">Both built from this source on 16 December 2026; pairing with a real phone and push are not tested yet</td></tr>
  <tr><td valign="top">Other AI providers than Claude Code (the default)</td><td valign="top">Codex signed in with ChatGPT: tested with a real account. Codex with an API key, DeepSeek and other compatible addresses, local models: protocol tests only. A provider whose safety gates do not work may only read</td></tr>
</table>

Expect rough edges, and please [open an issue](https://github.com/YC11Hou/tenth-legion/issues) when you hit one.

## 9. How Tenth Legion differs

Other products put several agents on a job too. This is how Tenth Legion does it, next to what two of them document, as of 2026-12.

<table>
  <tr><th width="150" align="left"></th><th width="290" align="left">Tenth Legion</th><th width="280" align="left">OpenClaw</th><th width="280" align="left">OpenAI dots</th></tr>
  <tr><td valign="top">Who checks the work</td><td valign="top">The commander, against a checklist written before the start; what falls short is sent back</td><td valign="top"><a href="https://docs.openclaw.ai/tools/subagents/announce">The parent agent reviews the result and continues unfinished work</a></td><td valign="top">Not documented as a checklist</td></tr>
  <tr><td valign="top">How many run at once</td><td valign="top">Follows the Mac's free memory and load</td><td valign="top"><a href="https://docs.openclaw.ai/tools/subagents/operations">A set limit per session, 8 by default</a></td><td valign="top"><a href="https://learn.chatgpt.com/docs/dots">Background agents work in parallel</a>; limit not documented</td></tr>
  <tr><td valign="top">After a crash</td><td valign="top">The job is continued in its own session, a limited number of times</td><td valign="top"><a href="https://docs.openclaw.ai/tools/subagents/operations">A running child is not resumed after a crash</a></td><td valign="top">Not documented</td></tr>
  <tr><td valign="top">Where it runs</td><td valign="top">Your Mac</td><td valign="top"><a href="https://docs.openclaw.ai">Your own host</a></td><td valign="top"><a href="https://openai.com/index/introducing-dots/">Its own cloud computer; yours can be connected</a></td></tr>
  <tr><td valign="top">What you can change</td><td valign="top">Every rule, memory and line of code</td><td valign="top"><a href="https://docs.openclaw.ai/concepts/memory">Memory files you can edit</a></td><td valign="top"><a href="https://help.openai.com/en/articles/20001529">Custom rules; single memories cannot be viewed or edited</a></td></tr>
</table>

## 10. Your data

1. The repository holds code and `*.example.*` templates only. Your settings, chats, memory, preferences and time log are written to git-ignored files on your Mac. The time log can be kept in Apple Notes instead; only then is access to Notes asked for.
2. Conversations go to the AI account you connect. The relay passes ciphertext; Discord and Telegram, if you turn them on, see what passes through them.
3. If you work on the code, `./tenthlegionctl hooks` turns on a check that refuses commits with secrets or any identifier you list in `dev/tools/secrets-local.txt`.

Developing on it: see [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: see [SECURITY.md](SECURITY.md).

## 11. License

Copyright (c) 2026 Yuchen Hou.

Tenth Legion is open source under the [MIT License](LICENSE): use, change, share and sell it, as long as the copyright and license notice stay with it. Third-party components keep their own licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). One of them matters if you use Tenth Legion commercially: the pretrained wake-word models of the optional voice setup are not licensed for that.

*Screenshots show the real interface with invented demo data.*
