// SPDX-License-Identifier: MIT
// Task panel (subagent panel): a tray pinned above the chat composer listing the dispatched agents still running - project . number N,
// one-line task, status, elapsed — fed by GET /api/chat `panel`, /api/jobs and SSE {"type": "jobs"} (dispatch's own
// records, see web/jobs.py). A row, a job card or a job mentioned in a reply opens that job's sheet (task, result or
// latest progress, and the job's own terminal (term.js) or, for a job run the -p way, its trace). Uses app.js globals at
// call time: $, $$, esc, md, dur, sheet, closeSheet, api, toast, S, Trace, Term.
// Summary (dispatch/progress.py): every live row carries what its agent is doing now and its checklist count; a terminal sheet
// shows the agent's own chain of thought behind the chain-of-thought button beside Details.
// Permission approval (dispatch/approval.py): an agent held on a permission dialog shows "awaiting your approval" on its row and an Allow / Deny bar
// at the top of its sheet; a new request also pops a toast, so nobody has to notice it in the terminal.
// Used / Remaining: every live row and sheet shows time used and the remaining-time
// estimate, counted down here between server refreshes; the basis and range sit in its tooltip.
// Side rail: from 1180 px on a desktop the panel is a right-hand column beside the chat (css/shell.css),
// always unfolded; below that it stays the tray above the composer.
// Standing: each agent is listed once (and "Running" read
// as the same thing twice). Standing is a kind, running a state: a standing line whose round is live is that round's row under
// Running, tagged "Standing · <line>" (heartbeat and round in its tooltip); only lines with no live round (waiting, paused,
// off-hours, capped, error, a stale heartbeat) get a row of their own under standing-by. A line taken off standing (offline,
// `standing off`) is kept out of the counts and listed last, muted, under the offline heading.
"use strict";

const Jobs = (() => {
  const STATUS = { queued: t("ui.jobs.stQueued"), running: t("ui.jobs.stRunning"), done: t("ui.jobs.stDone"), failed: t("ui.jobs.stFailed"), aborted: t("ui.jobs.stAborted") };
  const live = (r) => r.status === "running" || r.status === "queued";
  // The agents every form lists and counts: live and begun (web/jobs.py phase). One not begun stays in rows for links only.
  const listed = () => rows.filter((r) => live(r) && r.phase !== "queued");
  const pref = (k, d) => { try { const v = localStorage.getItem("jv.jobs." + k); return v === null ? d : v === "1"; } catch (e) { return d; } };
  const save = (k, v) => { try { localStorage.setItem("jv.jobs." + k, v ? "1" : "0"); } catch (e) { /* private mode */ } };
  // Phone: the agent strip starts as one row, his own fold remembered apart from the desktop's.
  const phoneForm = window.tenthlegionShell === "ios" || matchMedia("(max-width: 600px)").matches, OPEN_KEY = phoneForm ? "openPhone" : "open";
  let rows = [], held = [], standing = [], offline = [], sched = [], open = pref(OPEN_KEY, !phoneForm), cur = null, refetch = 0, infoOpen = false, chainOpen = pref("chain", false), stepsOpen = pref("steps", false), stepsTop = null;
  let listAt = 0;               // when a list last came from the server (ms); 0 = none yet, so an empty panel is not "no agents"
  // The list cannot be had since lostAt (event stream dropped, /api/jobs failed), no list since: after LOST_MS the one shown is old.
  const LOST_MS = 4000;
  let lostAt = 0, lostTimer = 0, goodAt = 0;   // goodAt: the last moment the list was known to be right
  let chainTop = null;          // where he scrolled the chain to; null = follow the newest line
  const asked = new Set();      // requests already announced (job id + time)
  const railMq = matchMedia("(min-width: 1180px)");
  const rail = () => railMq.matches && document.documentElement.dataset.native !== "ios";
  // The rail folds by itself: open while an agent runs, folded once none does (held steps alone wait
  // behind the header's "Agent" button). The user's own fold / unfold holds until the running count next crosses zero.
  let railMan = null, wasRunning = null;
  let lastDock = "";            // the dock as last drawn, minus its ticking clocks (render skips an identical redraw)
  // <html data-rail> = "on" (shown) / "fold" (folded, header button) / "off" (no rail: other page, narrow window, nothing
  // listed); css/shell.css reserves the width from it. A flag, not:has: WebKit does not restyle:root:has(.app[data-page=…])
  // when the page attribute changes. cut = a page switch or the first data: the width lands at once (css.rail-cut), only a
  // fold or an agent starting / finishing slides.
  function syncRail(cut = false) {
    const el = $("#jobs-dock"), app = $("#app"), root = document.documentElement, on = listed().length || sOn();
    const shown = !!el && rail() && !el.hidden && !!app && !app.hidden && app.dataset.page === "chat";
    const v = !shown ? "off" : (railMan ?? on > 0) ? "on" : "fold";
    if (root.dataset.rail !== v) {
      if (cut) root.classList.add("rail-cut");
      root.dataset.rail = v;
      if (cut) { void document.body.offsetWidth; requestAnimationFrame(() => root.classList.remove("rail-cut")); }
    }
    const b = $("#rail-open");
    if (b) b.innerHTML = `${on ? '<span class="pulse"></span>' : ""}<span>${t("ui.jobs.agentsTitle")}</span><b>${on || standing.length || held.length || sched.length}</b>`;
  }
  function foldRail(open) { railMan = open; syncRail(); }

  const aiTag = (r) => (r.ai ? `<span class="jd-fu jd-ai">${esc(r.ai)}</span>` : "");   // he put this one job on another AI
  const label = (r) => r.actor || (r.seq ? t("ui.jobs.agentNo", { project: r.project, n: r.seq }) : t("ui.jobs.agent", { project: r.project }));   // same words as the chat's job chips
  // The server's clock minus this device's, read once as a row comes in: read again at a later redraw, every age fell back to what it was then.
  const skew = (r) => Live.skew(`row:${r.kind || ""}:${r.id || r.job || ""}`, r.now);
  const t0 = (r) => r.started - skew(r);   // start on this device's clock
  const mins = Clock.spent;
  const elapsed = (r) => (live(r) && !r.paused ? `<span class="mono" data-jel="${t0(r)}">${mins(Live.secs(t0(r), 60))}</span>` : mins(r.secs || 0));
  const used = (r) => `<span class="jd-k">${live(r) ? t("ui.jobs.usedLive") : t("ui.jobs.usedDone")}</span>${elapsed(r)}`;

  // Remaining time: coarse on purpose (history errs by a factor of about two), so minutes round to 5 past ten and to 10
  // past an hour. A passed estimate reads "almost done" until the next refresh moves it.
  const local = (t, r) => t - skew(r);
  function left(s, bare = false) {
    if (s <= 0) return t("ui.jobs.almostDone");
    const m = Math.round(s / 60), about = (d) => (bare ? d : t("ui.jobs.about", { d }));
    if (m < 1) return t("ui.jobs.underMin");
    if (m < 60) return about(t("ui.jobs.min", { n: m < 10 ? m : Math.round(m / 5) * 5 }));
    const r10 = Math.round(m / 10) * 10, h = Math.floor(r10 / 60), mm = r10 % 60;
    return about(mm ? t("ui.jobs.hourMin", { h, m: mm }) : t("ui.jobs.hour", { h }));
  }
  const ETA_STATE = { wrap: [t("ui.jobs.etaWrap"), t("ui.jobs.etaWrapTip")], over: [t("ui.jobs.etaOver"), t("ui.jobs.etaOverTip")],
    none: [t("ui.jobs.etaNone"), t("ui.jobs.etaNoneTip")], paused: [t("ui.jobs.etaPaused"), t("ui.jobs.etaPausedTip")],
    queued: [t("ui.jobs.etaQueued"), t("ui.jobs.etaQueuedTip")] };
  function eta(r) {
    const e = live(r) && !r.ask && r.eta;
    if (!e || e.state === "none" && !(e.n >= 3) || !ETA_STATE[e.state] && e.state !== "est") return "";   // no history at all: say nothing (P-27)
    const why = e.basis ? "\n" + t("ui.jobs.basis", { basis: e.basis }) : "";
    if (e.state !== "est") {
      const [txt, tip] = ETA_STATE[e.state] || ETA_STATE.none;
      if (waits(r)) return "";   // its line says its place (nowLine)
      const head = e.state === "paused" || e.state === "queued" ? "" : `<span class="jd-k">${t("ui.jobs.remaining")}</span>`;
      return `<span class="jd-eta ${e.state}" title="${esc(tip + why)}">${head}${txt}</span>`;
    }
    const now = Date.now() / 1000, [lo, hi] = [e.lo, e.hi].map((t) => Math.max(1, Math.round((local(t, r) - now) / 60)));
    const span = hi < 60 ? t("ui.jobs.rangeMin", { lo, hi }) : t("ui.jobs.range", { lo: left(lo * 60, true), hi: left(hi * 60, true) });
    return `<span class="jd-eta" title="${esc(t("ui.jobs.etaTip", { span }) + why)}"><span class="jd-k">${t("ui.jobs.remaining")}</span><span data-jeta="${local(e.end, r)}">${left(local(e.end, r) - now)}</span></span>`;
  }

  // A paused agent: its place in the one line (web/jobs.py phase), never hours.
  const ahead = (r) => (r.ahead ? t("ui.jobs.ahead", { n: r.ahead }) : t("ui.jobs.nextUp"));
  const waits = (r) => r.phase === "paused";
  // What is left, over every listed row: closed processes count, so the sum never shrinks because memory was freed.
  // SHORT: the phone's one-line status strip, which always says just how many are left, light or dark; the drawer, the rail
  // and the desktop panel, with room, add how many are under way and how many wait (M0003 round 3, 12/18: two wordings, one cut).
  function total(SHORT = false) {
    const on = listed(), wait = SHORT ? 0 : on.filter(waits).length;
    const half = (x) => `<span class="jd-half">${x}</span>`;       // a narrow panel breaks between the halves only
    const head = t("ui.jobs.totalHead", { n: on.length });         // its space stays outside: a half drops one at its end
    return on.length ? wait ? half(head.trimEnd()) + head.slice(head.trimEnd().length) + half(t("ui.jobs.totalSplit", { doing: on.length - wait, wait })) : half(t("ui.jobs.total", { n: on.length })) : "";
  }
  const stateOf = (r) => (waits(r) ? `<span class="jst waits ${r.phase}">${t("ui.jobs.stPaused")}</span>` : `<span class="jst ${r.status}">${STATUS[r.status] || r.status}</span>`);

  // The standing line whose live round R is (its row then carries the line), or null.
  const lineOf = (r) => standing.find((s) => s.job === r.id && (s.status === "standing-running" || s.status === "standing-held")) || null;
  function stTag(r) {
    const s = lineOf(r);
    if (!s) return "";
    const beat = s.beat ? t("ui.jobs.beatAgo", { d: dur(Date.now() / 1000 - local(s.beat, s)) }) : t("ui.jobs.noBeat");
    const tip = t("ui.jobs.lineTip", { project: s.project, line: s.line, n: s.today || 0, hours: s.hours ? t("ui.jobs.onDuty", { hours: s.hours }) : t("ui.jobs.allDay"), beat });
    return `<span class="jd-fu jd-st-tag" title="${esc(tip)}">${t("ui.jobs.standingTag", { line: esc(s.line) })}</span>`;
  }
  // A row's name in two parts, so a long project name gives way and the number stays in view.
  function rowName(name, title) {
    name = typeof Trace !== "undefined" ? Trace.shown(name) : name;
    const i = name.indexOf(" \u00b7 "), [head, tail] = i < 0 ? [name, ""] : [name.slice(0, i), name.slice(i)];
    return `<span class="actor" title="${esc(title)}"><span class="an">${esc(head)}</span><span class="ax">${esc(tail)}</span></span>`;
  }
  // A task as a row shows it: whitespace folded, one spelling of Token; the rail clamps every task to the same two lines and
  // the browser ends the second with one "…".
  function brief(s) {
    return String(s || "").replace(/\s+/g, " ").replace(/(?<![A-Za-z])tokens?(?![A-Za-z])/gi, "Token").trim();
  }
  function row(r) {
    return `<li class="jd-row ${r.status} dot-${r.ask ? "warn" : r.status === "failed" ? "bad" : waits(r) || r.status !== "running" ? "idle" : "run"}${r.ask ? " asking" : ""}" data-open-job="${esc(r.id)}" role="button" tabindex="0" title="${esc(r.task)}">
      ${rowName(label(r), t("ui.jobs.chipTitle", { label: label(r), id: r.id }))}<span class="jd-task">${r.ask ? `<span class="jd-ask">${t("ui.jobs.awaitApproval")}</span>` : ""}${stTag(r)}${(r.followups || []).length ? `<span class="jd-fu">${t("ui.jobs.followupsN", { n: r.followups.length })}</span>` : ""}${aiTag(r)}${esc(brief(r.task))}</span>
      ${stateOf(r)}${waits(r) || inRail ? "" : `<span class="jd-el" title="${t("ui.jobs.usedTime")}">${used(r)}</span>`}${nowLine(r, inRail && !waits(r) ? `<span class="jd-el" title="${t("ui.jobs.usedTime")}">${used(r)}</span>` : "")}</li>`;
  }

  // A held tail step (pending item, dispatch/pending.py): what is left, what it waits on; opening it opens the job it came from.
  // Its chip names it a step of that job, never a second agent of the same number; a resumed step is listed by the server
  // only while the job it went back into is live, and then names that job.
  const HELD = { "pending-open": t("ui.jobs.held"), "pending-resumed": t("ui.jobs.heldResumed"), "pending-stuck": t("ui.jobs.heldStuck") };
  // Its first clause stands on the row whole; the full words are its tooltip and its sheet.
  const head = (s) => { const m = String(s || "").match(/^(.{6,}?)[\uff0c\uff1b\u3002,;]/); return m ? m[1] : String(s || ""); };
  function heldRow(r) {
    const why = r.who === "user" ? t("ui.jobs.needsYou") : r.blocked ? t("ui.jobs.blockedOn", { what: esc(r.blocked) }) : r.status === "pending-resumed" ? t("ui.jobs.resumedBy", { job: esc(r.job) }) : t("ui.jobs.resumeSoon");
    const heldEl = `<span class="jd-el" title="${t("ui.jobs.heldFor")}"><span class="mono" data-jel="${r.started}">${mins(Live.secs(r.started, 60))}</span></span>`;
    const src = r.seq ? t("ui.jobs.heldSrcNo", { project: r.project, n: r.seq }) : t("ui.jobs.heldSrc", { project: r.project });
    return `<li class="jd-row held ${r.status} dot-${r.who === "user" ? "warn" : "idle"}" data-open-job="${esc(r.job)}" role="button" tabindex="0" title="${esc(r.task)}">
      ${rowName(src, t("ui.jobs.heldTitle", { id: r.id, job: r.job }))}<span class="jd-task"><span class="jd-held">${HELD[r.status] || t("ui.jobs.held")}</span>${esc(head(r.task))}</span>
      ${inRail ? "" : heldEl}<span class="jd-now"><span class="jd-doing">${why}</span>${inRail ? heldEl : ""}</span></li>`;
  }

  // A standing line: its state in words, a dot (green pulse = running, grey = idle, amber / red = needs a look) and
  // the heartbeat age, ticking live; a line whose round runs (or is frozen by the governor) opens that round's sheet.
  const sOn = () => standing.filter((s) => s.status === "standing-running").length;
  function when(t, r) {
    const WALL = { timeZone: localTz(), hour12: false };   // his wall clock (app.js localTz)
    const LOC = (window.I18N && window.I18N.lang) || "zh-CN";
    const d = new Date(t * 1000), day = (x) => x.toLocaleDateString(LOC, WALL);
    const hm = d.toLocaleTimeString(LOC, { ...WALL, hour: "2-digit", minute: "2-digit" });
    return day(d) === day(new Date((r.now || Date.now() / 1000) * 1000)) ? hm : `${d.toLocaleDateString(LOC, { ...WALL, month: "numeric", day: "numeric" })} ${hm}`;
  }
  function standingState(r) {
    const st = r.status.slice(9), at = (t, txt) => (t ? `${txt} ${when(t, r)}` : txt);
    if (st === "running") return ["run", t("ui.jobs.stRunning") + (r.seq ? t("ui.jobs.seqSuffix", { n: r.seq }) : ""), t("ui.jobs.sRunningTip")];
    if (st === "held") return ["warn", t("ui.jobs.sHeld"), t("ui.jobs.sHeldTip")];
    if (st === "waiting") return ["idle", at(r.next, t("ui.jobs.sWaiting")), t("ui.jobs.sWaitingTip")];
    if (st === "restarting") return ["warn", t("ui.jobs.sRestarting"), t("ui.jobs.sRestartingTip")];
    if (st === "paused") return ["idle", t("ui.jobs.sPaused", { time: when(r.paused_until, r) }), t("ui.jobs.sPausedTip")];
    if (st === "off") return ["idle", t("ui.jobs.sOff"), t("ui.jobs.sOffTip", { project: r.project, line: r.line })];
    if (st === "off-hours") return ["idle", t("ui.jobs.sOffHours", { at: (r.hours || "").split("-")[0].trim() || t("ui.jobs.onTime") }), t("ui.jobs.sOffHoursTip", { hours: r.hours })];
    if (st === "error") return ["bad", t("ui.jobs.sError"), `${r.error || t("ui.jobs.unknownError")}${r.next ? "\n" + t("ui.jobs.retryAt", { time: when(r.next, r) }) : ""}`];
    if (st === "stale") return ["bad", t("ui.jobs.sStale"), t("ui.jobs.sStaleTip")];
    return ["idle", st, ""];
  }
  function standingRow(r) {
    const [tone, txt, tip] = standingState(r), go = r.job && (r.status === "standing-running" || r.status === "standing-held");
    const off = r.status === "standing-off", beat = r.beat ? t("ui.jobs.beatAgo", { d: `<span class="mono" data-jago="${local(r.beat, r)}">${dur(Live.secs(local(r.beat, r)))}</span>` }) : t("ui.jobs.noBeat");
    const meta = off ? "" : [beat, t("ui.jobs.todayRound", { n: r.today || 0 }), r.hours ? t("ui.jobs.onDuty", { hours: esc(r.hours) }) : t("ui.jobs.allDay")].map((x) => `<span class="jd-seg">${x}</span>`).join(" ");
    const el = r.since && go ? `<span class="mono" data-jel="${local(r.since, r)}">${mins(Live.secs(local(r.since, r), 60))}</span>` : "";
    return `<li class="jd-row standing ${r.status} dot-${tone}"${go ? ` data-open-job="${esc(r.job)}" role="button" tabindex="0"` : ""} title="${esc(t("ui.jobs.namedTip", { name: `${r.project} · ${r.line}`, tip }) + (r.task ? `\n${r.task}` : ""))}">
      ${rowName(`${r.project} · ${r.line}`, t("ui.jobs.standingId", { id: r.id }) + (r.job ? t("ui.jobs.taskSuffix", { id: r.job }) : ""))}<span class="jd-task"><span class="jd-sst ${tone}">${esc(txt)}</span></span>
      <span class="jd-el" title="${t("ui.jobs.roundRan")}">${el}</span><span class="jd-now"><span class="jd-doing"><span class="jd-segs">${meta}</span></span></span></li>`;
  }

  // A timed dispatch (scheduled dispatch, dispatch/scheduled.py, `run --at`): kept on disk, the service starts it at its scheduled time
  // (or at once after a restart that missed it); cancel with dispatch.py scheduled cancel ID.
  function schedRow(r) {
    const bad = r.status === "scheduled-failed", txt = bad ? t("ui.jobs.schedFailed") : r.status === "scheduled-firing" ? t("ui.jobs.schedFiring") : t("ui.jobs.schedAt", { time: when(r.at, r) });
    const tip = bad ? r.error || t("ui.jobs.unknownError") : t("ui.jobs.schedTip", { id: r.id });
    return `<li class="jd-row standing ${r.status} dot-${bad ? "bad" : "idle"}" title="${esc(t("ui.jobs.namedTip", { name: r.project, tip }) + `\n${r.task}`)}">
      ${rowName(r.project, t("ui.jobs.schedId", { id: r.id }))}<span class="jd-task"><span class="jd-sst ${bad ? "bad" : "idle"}">${esc(txt)}</span></span>
      <span class="jd-el"></span><span class="jd-now"><span class="jd-doing">${esc(r.task)}</span></span></li>`;
  }

  // The row's second line: the brief's now-doing (before the first brief, the agent's own latest words), n/m, and the
  // remaining time at its right end, under the time used.
  // The rail (INRAIL) puts time used beside time left on one left-aligned line (used no longer sits alone at the right).
  let inRail = false;
  function nowLine(r, usedEl = "") {
    if (waits(r)) {
      const n = r.brief || {};
      return `<span class="jd-now" title="${esc(n.doing || "")}">${n.of ? bar(n.done, n.of) : ""}<span class="jd-doing">${ahead(r)}${t("ui.jobs.notePaused")}</span></span>`;
    }
    const b = r.brief || {}, rem = eta(r);
    if (!(b.doing || b.said) && !rem && !usedEl) return "";
    // An agent's own latest words stand in until the brief comes, but only in the page's language: an English sentence in the
    // Chinese page read as a slip (M0003, 12/18), so there the row says it is at work until the Chinese brief catches up.
    const said = b.said && (!/^zh/.test((window.I18N && window.I18N.lang) || "zh") || /[\u3400-\u9fff]/.test(b.said)) ? `<i>${esc(b.said)}</i>` : b.said ? t("ui.jobs.atWork") : "";
    const text = b.doing ? Icon.marks(esc(b.doing)) : said;   // the Chinese brief once there is one; it catches up within a minute
    return `<span class="jd-now">${b.of ? bar(b.done, b.of) : ""}<span class="jd-doing">${text}</span>${usedEl}${rem}</span>`;
  }
  const bar = (n, of) => `<span class="jb-bar" title="${t("ui.jobs.checklist", { n, of })}"><i style="width:${Math.round((100 * n) / of)}%"></i></span><span class="jb-n">${n}/${of}</span>`;
  const ago = (t) => window.t("ui.jobs.ago", { d: `<span data-jago="${t}">${dur(Live.secs(t))}</span>` });

  // The bar a held permission dialog puts at the top of the sheet: what it wants to run and the two answers.
  function askHtml(j) {
    const a = live(j) && j.ask;
    if (!a) return "";
    const what = [a.tool, a.detail].filter(Boolean).join(" · ") || a.question || t("ui.jobs.anAction");
    return `<div class="jt-ask" role="alert"><div class="ja-tx"><b>${t("ui.jobs.agentWaits")}</b><span class="mono">${esc(what)}</span>${a.question && a.question !== what ? `<span class="muted">${esc(a.question)}</span>` : ""}</div>
      <button type="button" class="ja-no" data-answer="no">${t("ui.jobs.deny")}</button><button type="button" class="ja-yes" data-answer="yes">${t("ui.jobs.allow")}</button></div>`;
  }

  async function answer(id, choice, btn) {
    btn.closest(".jt-ask").querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      await api(`/api/jobs/${encodeURIComponent(id)}/answer`, { choice });
      toast(choice === "yes" ? t("ui.jobs.allowed") : t("ui.jobs.denied"));
    } catch (e) { toast(t("ui.jobs.notDelivered", { error: e.message }), true); }
    reload();
  }

  const chainBox = (p, chain, tail, meta) => `<div class="jb-chainbox"><h5>${t("ui.jobs.chainHead")}${p.more ? t("ui.jobs.chainMore", { n: p.more }) : ""}</h5>
        ${chain || tail ? `<ol class="jb-chain">${chain}${tail}</ol>` : `<p class="muted small">${t("ui.jobs.noOutput")}</p>`}
        ${meta ? `<p class="jb-meta">${meta}</p>` : ""}</div>`;

  // The chain-of-thought pane of a terminal sheet: same look and place as the details pane (.jt-info), opened by the button beside it.
  function chainHtml(j) {
    const p = j.brief;
    if (!p) return "";
    const b = p.brief || {}, ch = p.chain || [];
    const calls = (n, tools) => (n ? `<span class="jb-calls">${t(n === 1 ? "ui.jobs.calls_one" : "ui.jobs.calls", { n })}${tools && tools.length ? ` · ${esc(tools.join(t("ui.jobs.listSep")))}` : ""}</span>` : "");
    const chain = ch.map((x) => `<li class="${x.k}">${calls(x.calls, x.tools)}<div class="jb-tx"><span class="jb-k">${x.k === "think" ? "∴" : "●"}</span>${esc(x.text)}</div></li>`).join("");
    const tail = live(j) && p.since ? `<li class="now"><span class="jb-calls"><span class="pulse"></span>${t("ui.jobs.since", { n: p.since, last: esc(p.last) })}</span></li>` : "";
    const meta = [b.at ? t("ui.jobs.briefUpdated", { ago: ago(b.at) }) : "", p.active && live(j) ? t("ui.jobs.lastAction", { ago: ago(p.active) }) : "", b.error ? t("ui.jobs.briefFailed") : ""].filter(Boolean).join(" · ");
    return `<div class="jt-info jt-chain"${chainOpen ? "" : " hidden"}>${chainBox(p, chain, tail, meta)}</div>`;
  }

  // The same colour hash trace.js gives a project's chip.

  function render() {
    const el = $("#jobs-dock");
    if (!el) return;
    const on = listed(), first = wasRunning === null, run = on.length || sOn();   // the other rows are there only so replies can link to them
    if (wasRunning !== null && (wasRunning > 0) !== (run > 0)) railMan = null;   // started or all done: back to automatic
    wasRunning = run;
    el.hidden = !on.length && !held.length && !standing.length && !sched.length && !(typeof Ledger !== "undefined" && Ledger.n);   // an offline line alone does not open the dock
    if (el.hidden) { el.innerHTML = ""; lastDock = ""; syncRail(first); return; }
    const side = rail(), unfold = open || side;
    inRail = side;
    const ids = new Set(on.map((r) => r.id)), idle = standing.filter((s) => !(s.job && ids.has(s.job) && lineOf({ id: s.job })));   // a live round is listed once, as its job
    const sec = (name, n) => ((side || standing.length || offline.length || sched.length) && n ? `<li class="jd-sec" aria-hidden="true">${name}<span>${n}</span></li>` : "");
    const list = unfold ? `<ol class="jd-list">${side && on.length ? `<li class="jd-sec jd-total">${total()}</li>` : sec(t("ui.jobs.secLive"), on.length)}${on.map(row).join("")}${sec(t("ui.jobs.secStandby"), idle.length)}${idle.map(standingRow).join("")}${sec(t("ui.jobs.held"), held.length)}${held.map(heldRow).join("")}${sec(t("ui.jobs.secSched"), sched.length)}${sched.map(schedRow).join("")}${sec(t("ui.jobs.secOff"), offline.length)}${offline.map(standingRow).join("")}</ol>` : "", old = $(".jd-list", el), top = old ? old.scrollTop : 0;
    const ledger = typeof Ledger !== "undefined" ? Ledger.bar() : "";   // what he handed over (js/overseer.js)
    const asks = on.filter((r) => r.ask).length;
    const head = [asks ? `<span class="jd-ask">${t("ui.jobs.nAsk", { n: asks })}</span>` : "", total(document.documentElement.dataset.form === "phone"), idle.length ? t("ui.jobs.nStandby", { n: idle.length }) : "", held.length ? t("ui.jobs.nHeld", { n: held.length }) : "", sched.length ? t("ui.jobs.nSched", { n: sched.length }) : ""].filter(Boolean).map((p, i) => `<span class="jd-part">${i ? " · " : ""}${p}</span>`).join("")
      || (typeof Ledger !== "undefined" && Ledger.n ? `${t("ui.overseer.title")} · ${t("ui.overseer.nOpen", { n: Ledger.n })}` : "");   // matters on the ledger and no agent: the strip says so instead of standing empty
    const html = side
      ? `<div class="jd-head jd-rail-head" title="${head.replace(/<[^>]*>/g, "")}"><span class="jd-title">${t("ui.jobs.agentsTitle")}</span>${run ? '<span class="pulse"></span>' : ""}<button type="button" class="rail-toggle" id="rail-close" aria-label="${t("ui.jobs.foldRail")}" title="${t("ui.jobs.foldRail")}">${Icon("rail")}</button></div>${ledger}${list}`
      : `<div class="jd-head" role="button" tabindex="0" aria-expanded="${open}">${run ? '<span class="pulse"></span>' : ""}<b>${head}</b><i class="jd-chev"></i></div>${unfold ? ledger : ""}${list}`;
    // Unchanged apart from the clocks the 1 s ticker rewrites anyway: keep the DOM (no re-blur of the glass, no layout).
    const key = html.replace(/(data-(?:jel|jeta)="[^"]*">)[^<]*/g, "$1");
    if (key !== lastDock || !el.firstChild) { el.innerHTML = html; lastDock = key; }
    el.classList.toggle("open", unfold);
    el.classList.toggle("rail", side);
    syncRail(first);
    if (top && $(".jd-list", el)) $(".jd-list", el).scrollTop = top;   // a redraw keeps the reader's place in a long list
    listEdge($(".jd-list", el));
    if (!el.dataset.edge) { el.dataset.edge = "1"; el.addEventListener("scroll", (e) => e.target.matches?.(".jd-list") && listEdge(e.target), true); }
  }
  // A row the list's bottom edge would cut is hidden from its top down with a short fade above it, so the strip ends on
  // whole rows like the drawer; none when scrolled to the end.
  function listEdge(l) {
    if (!l) return;
    const on = l.scrollHeight - l.scrollTop - l.clientHeight > 2, edge = l.getBoundingClientRect().bottom;
    const cut = on && [...l.children].map((e) => e.getBoundingClientRect()).find((r) => r.height && r.top < edge && r.bottom > edge - 1);
    l.toggleAttribute("data-more", on);
    l.style.setProperty("--jd-fade", `${cut ? Math.max(0, Math.round(edge - cut.top)) : 0}px`);
  }

  // The event stream sends only the rows that changed and the order of all (web/lean.py): merged into the last full list.
  // A row that stays keeps counting on this device's clock: its server `now` is moved on by the time since it came.
  let all = [];
  function patched(ev) {
    if (!listAt) return null;       // no list yet: the next full answer brings it
    const past = (Date.now() - listAt) / 1000, has = new Map(all.map((r) => [r.id, r.now ? { ...r, now: r.now + past } : r]));
    (ev.rows || []).forEach((r) => has.set(r.id, r));
    return (ev.order || []).map((id) => has.get(id)).filter(Boolean);
  }
  const changed = () => document.dispatchEvent(new CustomEvent("jobs:change"));   // the phone's open drawer redraws its rows (phone.js)
  function lose(heardAt = 0) {   // heardAt: the event stream's last word (a list without changes is right until then)
    if (lostAt) return;
    lostAt = Date.now(); goodAt = Math.max(listAt, heardAt);
    lostTimer = setTimeout(changed, LOST_MS + 50);
  }
  function setRows(items) {
    if (!Array.isArray(items)) return;   // an answer without a list says nothing about the agents
    listAt = Math.max(Date.now(), listAt + 1);
    lostAt = 0; clearTimeout(lostTimer);
    all = items;
    items.forEach(skew);
    held = (items || []).filter((r) => r.kind === "pending");
    standing = (items || []).filter((r) => r.kind === "standing" && r.status !== "standing-off");
    offline = (items || []).filter((r) => r.kind === "standing" && r.status === "standing-off");
    sched = (items || []).filter((r) => r.kind === "scheduled");
    rows = (items || []).filter((r) => r.kind !== "pending" && r.kind !== "standing" && r.kind !== "scheduled");
    for (const r of rows) {
      const k = r.ask && live(r) ? `${r.id}@${r.ask.at}` : "";
      if (k && !asked.has(k)) asked.add(k);   // told on the strip under the chat (render: head), never by a banner over the chat (M0003, 12/18)
    }
    render();
    if (typeof Ledger !== "undefined") Ledger.poke();
    if (cur) {
      const r = rows.find((x) => x.id === cur.id);
      if (r && (r.status !== cur.status || r.cost !== cur.cost || (r.brief && cur.brief && r.brief.key !== cur.brief.key)
        || (r.ask || {}).at !== (cur.ask || {}).at)) reload();
    }
    changed();
  }

  // ------------------------------------------------------------ one job's sheet

  // One sheet for every job: who / status / time with Details and Chain of Thought folded, the task on one
  // line, then the terminal. A round without a recording has its log drawn into the same terminal (dispatch/replay.py).
  function sheetHtml(j) {
    const nf = (j.followups || []).length, stats = [used(j), eta(j), j.cost ? `$${(+j.cost).toFixed(2)}` : ""].filter(Boolean).join(" · ");
    return `<div class="jsheet tty" data-sheet-job="${esc(j.id)}" data-t0="${t0(j)}">
      <div class="job-hd">${Trace.chip(label(j), "")}<span class="jst ${j.status}">${STATUS[j.status] || j.status}</span>${aiTag(j)}<span class="dur">${stats}</span>
        <button type="button" class="jt-more" aria-expanded="${infoOpen}">${t("ui.jobs.details")}${nf ? t("ui.jobs.followupsSuffix", { n: nf }) : ""}</button>${j.brief ? `<button type="button" class="jt-more jt-chainbtn" aria-expanded="${chainOpen}">${t("ui.jobs.chain")}${(j.brief.chain || []).length ? ` · ${j.brief.chain.length}` : ""}</button>` : ""}${(j.steps || []).length ? `<button type="button" class="jt-more jt-stepsbtn" aria-expanded="${stepsOpen}">${t("ui.jobs.steps")}</button>` : ""}</div>
      <div class="jt-task">${esc((j.title || j.task).split("\n")[0])}</div>
      <div class="jt-info"${infoOpen ? "" : " hidden"}><div class="js-pre">${esc(j.task)}</div>${followups(j)}
        <div class="jid">${esc(j.id)}${j.session ? t("ui.jobs.sessionSuffix", { id: esc(j.session.slice(0, 8)) }) : ""}${j.model ? ` · ${esc(j.model)}` : ""}</div></div>
      ${chainHtml(j)}${stepsHtml(j)}${askHtml(j)}
      <div class="jterm-slot"></div></div>`;
  }

  // Every step the agent and its parallel helpers took, drawn as in a reply's trace: the same for every AI, also where the
  // recorded terminal folds a helper's work away. Drawn only while it is open.
  function stepsHtml(j) {
    const more = j.omitted ? `<li class="st more"><i class="dot"></i><div class="body"><span class="lb">${t("ui.trace.earlierSteps", { n: j.omitted })}</span></div></li>` : "";
    if (!stepsOpen || !(j.steps || []).length) return `<div class="jt-info jt-steps" hidden></div>`;
    return `<div class="jt-info jt-steps"><ol class="steps tbox">${more}${Trace.steps(j.steps, { ended: !live(j), root: label(j), job: j.id })}</ol></div>`;
  }

  // Supplements merged into this job (dispatch.py follow), oldest first, with whether its agent has them yet.
  const FU_VIA = { hook: t("ui.jobs.viaHook"), resume: t("ui.jobs.viaResume") };
  function followups(j) {
    const f = j.followups || [], d = j.decision || {};
    const why = d.kind === "new" && d.why ? `<p class="muted small">${t("ui.jobs.newWhy", { why: esc(d.why) })}</p>` : d.kind === "follow" ? `<p class="muted small">${t("ui.jobs.followOf", { of: esc(d.of) })}</p>` : "";
    if (!f.length) return why ? `<section>${why}</section>` : "";
    const hm = (t) => new Date(t * 1000).toLocaleTimeString((window.I18N && window.I18N.lang) || "zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: localTz() });
    const state = (x) => !x.delivered ? (live(j) ? t("ui.jobs.fuWaiting") : t("ui.jobs.fuUndelivered")) : String(x.via || "").startsWith("continued:")
      ? t("ui.jobs.fuContinued", { link: `<a class="joblink" data-open-job="${esc(x.via.slice(10))}" href="#chat" role="button">${esc(x.via.slice(10))}</a>` }) : FU_VIA[x.via] || t("ui.jobs.fuMerged");
    return `<section><h4>${t("ui.jobs.fuHead", { n: f.length })}</h4>${why}<ol class="js-fu">${f.map((x) => `<li><span class="mono">#${x.n} ${x.at ? hm(x.at) : ""}</span>
      <span class="js-fu-st${x.delivered ? "" : " wait"}">${state(x)}</span><div class="js-pre">${esc(x.text)}</div></li>`).join("")}</ol></section>`;
  }

  // Every refetch redraws the sheet: what he unfolded stays unfolded and the line he is reading stays put (same keyed
  // anchors as the chat), instead of the sheet snapping back to its header.
  function paint(j) {
    const body = $("#sheet-body"), same = !$("#sheet").hidden && $(`[data-sheet-job="${CSS.escape(j.id)}"]`, body);
    const back = same ? holdPlace(body, same, body.getBoundingClientRect().top, true) : null, top = body.scrollTop;
    sheet(sheetHtml(j), (el) => {
      const more = $(".jt-more:not(.jt-chainbtn, .jt-stepsbtn)", el);
      more.onclick = () => { infoOpen = !infoOpen; $(".jt-info:not(.jt-chain, .jt-steps)", el).hidden = !infoOpen; more.setAttribute("aria-expanded", infoOpen); fit(); };
      wireChain(el);
      wireSteps(el, j);
      el.querySelectorAll("[data-answer]").forEach((b) => (b.onclick = () => answer(j.id, b.dataset.answer, b)));
      Term.attach($(".jterm-slot", el), j);
    });
    if (same) { body.scrollTop = top; back(); }
  }

  // Fold / unfold the pane (remembered; the terminal refits to the room left) and keep the chain on its newest line
  // unless he scrolled up in it; the checklist above it never scrolls away.
  const fit = () => { if (typeof Term !== "undefined" && Term.fit) Term.fit(); };
  function wireChain(el) {
    const btn = $(".jt-chainbtn", el), pane = $(".jt-chain", el), box = $(".jb-chainbox", el);
    const place = () => box && (box.scrollTop = chainTop == null ? 1e9 : chainTop);
    if (btn && pane) btn.onclick = () => {
      chainOpen = !chainOpen; save("chain", chainOpen);
      pane.hidden = !chainOpen; btn.setAttribute("aria-expanded", chainOpen);
      if (chainOpen) place();
      fit();
    };
    if (box) box.onscroll = () => { chainTop = box.scrollHeight - box.scrollTop - box.clientHeight < 8 ? null : box.scrollTop; };
    if (chainOpen) place();
  }

  // Newest step in view until he scrolls up; a tap on a long text opens it.
  function wireSteps(el, j) {
    const btn = $(".jt-stepsbtn", el), pane = $(".jt-steps", el);
    if (!btn || !pane) return;
    btn.onclick = () => { stepsOpen = !stepsOpen; stepsTop = null; save("steps", stepsOpen); paint(j); fit(); };
    pane.onclick = (e) => { const st = e.target.closest(".st.text"); if (st && pane.contains(st)) Trace.toggle(st); };
    pane.scrollTop = stepsTop == null ? (live(j) ? 1e9 : 0) : stepsTop;
    pane.onscroll = () => { stepsTop = live(j) && pane.scrollHeight - pane.scrollTop - pane.clientHeight < 8 ? null : pane.scrollTop; };
  }

  async function show(id) {
    try {
      const { job } = await api("/api/jobs/" + encodeURIComponent(id));
      if (cur && cur.id !== id && cur.pending !== id) return;
      cur = job;
      paint(job);
    } catch (e) { toast(/no such job/i.test(e.message) ? t("ui.jobs.noSuchJob") : t("ui.jobs.openFailed", { error: e.message }), true); }
  }

  function openJob(id) {
    cur = { id, pending: id };
    const r = rows.find((x) => x.id === id) || S.jobs[id];
    if (r && r.tty) Term.soon(id);   // before the sheet is drawn
    if (r && r.task !== undefined) paint({ steps: [], ...r, task: r.task || "" });
    // The terminal's first bytes go before the folded details: asked for together, each made the other wait on the server.
    Term.first().then(() => cur && cur.id === id && cur.pending === id && show(id));
  }

  // A live job changed while its sheet is open: refetch at most every 1.5 s.
  function reload() {
    if (!cur || $("#sheet").hidden || !$(`[data-sheet-job="${CSS.escape(cur.id)}"]`)) return;
    if (refetch) return;
    refetch = setTimeout(() => { refetch = 0; if (cur && !$("#sheet").hidden) show(cur.id); }, 1500);
  }

  function close() { closeSheet(); }
  function closed() { cur = null; infoOpen = false; chainTop = stepsTop = null; Term.stop(); }   // every way of closing the sheet ends here, so a late fetch cannot reopen it

  // ------------------------------------------------------------ mentions in replies → links

  // Job ids and "<project> number N" in a rendered AI Legion message become links to that job. A number is resolved among
  // the jobs this message dispatched first, then the job of that project and number started closest before the message.
  let index = null;
  // Every agent a text can name, with the pattern that finds them: the same object until one is added or renamed, so a
  // caller keeps what it drew with it (app.js said).
  function names() {
    const known = new Map();
    for (const r of rows.concat(Object.values(S.jobs || {}))) if (r && r.id && !known.has(r.id)) known.set(r.id, r);
    const sig = [...known.values()].map((r) => `${r.id} ${r.project} ${r.seq} ${r.started}`).join("\n");
    if (index && index.sig === sig) return index;
    const projects = [...new Set([...known.values()].map((r) => r.project).filter(Boolean))].sort((a, b) => b.length - a.length);
    const alt = projects.map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    return index = { sig, known, re: new RegExp(`(J\\d{8}-\\d{6}-[0-9a-f]{4})${alt ? `|(${alt})\\s*(?:·\\s*)?#?(\\d{1,3})${window.t("ui.pat.jobSeqTail")}` : ""}`, "gi") };
  }

  function linkify(html, m, { known, re } = names()) {
    if (!known.size || html.search(re) < 0) return html;
    const mine = new Set(Trace.linked(m.trace));
    const at = Clock.parse(m.ts || "") / 1000 || Date.now() / 1000;
    const find = (proj, seq) => {
      const c = [...known.values()].filter((r) => r.project && r.project.toLowerCase() === proj.toLowerCase() && +r.seq === +seq);
      return c.find((r) => mine.has(r.id)) || c.filter((r) => (r.started || 0) <= at + 120).sort((a, b) => b.started - a.started)[0] || c[0];
    };
    let inLink = 0;
    return html.split(/(<[^>]+>)/).map((part) => {
      if (part.startsWith("<")) { if (/^<a[\s>]/i.test(part)) inLink++; else if (/^<\/a>/i.test(part)) inLink--; return part; }
      if (inLink) return part;
      return part.replace(re, (all, id, proj, seq) => {
        const j = id ? known.get(id) || { id } : find(proj, seq);
        return j ? `<a class="joblink" data-open-job="${esc(j.id)}" href="#chat" role="button">${all}</a>` : all;
      });
    }).join("");
  }

  // ------------------------------------------------------------ wiring

  function wire() {
    const toggle = (e) => {
      if (e.target.closest("#rail-close")) { foldRail(false); return true; }
      if (e.target.closest("#rail-open")) { foldRail(true); return true; }
      if (e.target.closest(".jd-head") && !rail()) { open = !open; save(OPEN_KEY, open); render(); return true; }
      const t = e.target.closest("[data-open-job]");
      if (t) { e.preventDefault(); openJob(t.dataset.openJob); return true; }
      return false;
    };
    document.addEventListener("click", (e) => { if (e.target.closest("#app")) toggle(e); });
    setTimeout(() => Term.ahead(), 2500);   // once the page has settled
    // A row the mouse rests on, or is pressed, is about to be opened: its terminal's first bytes are fetched already.
    let rest = 0;
    const near = (e) => {
      clearTimeout(rest);
      const row = e.target.closest && e.target.closest("[data-open-job], [data-job-open]"), id = row && (row.dataset.openJob || row.dataset.jobOpen);
      if (!id || !(rows.find((x) => x.id === id) || S.jobs[id] || {}).tty) return;
      if (e.type === "pointerdown") Term.soon(id);
      else if (e.pointerType === "mouse") rest = setTimeout(() => Term.soon(id), 50);
    };
    document.addEventListener("pointerover", near, { passive: true });
    document.addEventListener("pointerdown", near, { passive: true });
    railMq.addEventListener("change", render);
    if ($("#app")) new MutationObserver(() => syncRail(true)).observe($("#app"), { attributes: true, attributeFilter: ["data-page", "hidden"] });
    document.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === " ") && e.target.closest && e.target.closest(".jd-head, [data-open-job]")) toggle(e) && e.preventDefault();
    });
    Live.every((now) => {   // the panel's clocks on the shared live timer: each step shown at its own whole minute / second
      // Written only when the text changes: an unchanged write still dirties layout every second.
      const put = (x, t) => { if (x.textContent !== t) x.textContent = t; };
      $$("#jobs-dock [data-jel], .jsheet [data-jel]").forEach((x) => put(x, mins(Live.secs(+x.dataset.jel, 60, now))));
      $$("#jobs-dock [data-jago], .jsheet [data-jago]").forEach((x) => put(x, dur(Live.secs(+x.dataset.jago, 1, now))));
      $$("#jobs-dock [data-jeta], .jsheet [data-jeta]").forEach((x) => put(x, left(+x.dataset.jeta - now)));
    });
    setInterval(() => {
      Term.warm($$("#jobs-dock [data-open-job], [data-job-open]"), (e) => rows.find((r) => r.tty && r.id === (e.dataset.openJob || e.dataset.jobOpen)));
    }, 1000);
  }

  // SSE {"type": "job"} for the job whose sheet is open: its steps moved on.
  function onJob(ev) {
    const id = ev.op === "step" ? ev.id : ev.job && ev.job.id;
    if (cur && id === cur.id && live(cur)) reload();
  }

  return { t0, total, waits, nowLine, brief, setRows, patched, render, openJob, linkify, names, wire, onJob, closed, listed, get rows() { return rows; }, lose, get goodAt() { return goodAt; }, get at() { return listAt; }, get lost() { return !!lostAt && Date.now() - lostAt >= LOST_MS; } };
})();
