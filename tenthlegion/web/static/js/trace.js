// SPDX-License-Identifier: MIT
// Execution traces for the chat: every step is attributed to its actor - AI Legion, a subagent it started
// (AI Legion > subtask n / opus) or a dispatched project agent (daily-review / agent 7), each with its own chip colour.
// Tool calls read as in Claude Code's transcript (Name(argument), ⎿ result); a file edit shows its diff (diff.js), open;
// a command its first output lines; TodoWrite its checklist. Uses app.js globals at call time: esc, md, dur, and S.jobs (dispatched jobs' views by id, fed by /api/chat and SSE).
// Running jobs no message links to are not drawn here: the task panel (jobs.js) lists every job.
"use strict";

const Trace = (() => {
  const STATUS = { queued: t("ui.trace.stQueued"), running: t("ui.trace.stRunning"), done: t("ui.trace.stDone"), failed: t("ui.trace.stFailed"), aborted: t("ui.trace.stAborted") };
  const full = new Set();   // ids of thinking / narration steps the reader opened in full; kept across every redraw
  const isLive = (j) => j && (j.status === "running" || j.status === "queued");
  // An agent's name as the page shows it: the Chinese page drops the English "agent" tail;
  // the full name stays the trace's key and the tooltip (M0003, 12/18).
  const TAIL = (() => { try { return new RegExp(t("ui.pat.actorTail")); } catch { return /(?!)/; } })();
  const shown = (s) => String(s || "").replace(TAIL, "").replace(/^AI Legion(?= ›|$)/, () => t("ui.app.name"));   // the assistant's id in the records, its name on the page
  const chip = (text, cls, title) => `<span class="actor ${cls}" title="${esc(title || text)}">${esc(shown(text))}</span>`;
  const jobActor = (j) => j.actor || (j.seq ? t("ui.trace.jobAgentNo", { project: j.project || t("ui.trace.project"), n: j.seq }) : t("ui.trace.jobAgent", { project: j.project || t("ui.trace.project") }));
  const jobChip = (j) => chip(jobActor(j), "");   // the job id stays out of the chat, tooltip too (M0003 12/21); its sheet shows it

  // A job view as received (header + optional steps); `t0` is its start on this device's clock, for live timers.
  function norm(j, old) {
    const skew = j.now ? Live.skew(`job:${j.id}:${j.started}`, j.now) : 0;   // fixed per job: a later update never moves its clock
    const out = { ...(old || {}), ...j, t0: j.started - skew };
    if (!j.steps && old && old.steps) out.steps = old.steps;
    if (j.tail && j.steps && old && (old.steps || []).length) {      // only the newest steps came: added to those held here
      const ids = new Set(j.steps.map((s) => s.id));
      out.steps = old.steps.filter((s) => !ids.has(s.id)).concat(j.steps);
      out.omitted = old.omitted || 0;
    }
    return out;
  }

  function jobStats(j) {
    const el = isLive(j) && !j.paused ? `<span class="mono" data-jel="${j.t0}">${Clock.spent(Live.secs(j.t0, 60))}</span>` : Clock.spent(j.secs);
    return [j.n ? t(j.n === 1 ? "ui.trace.calls_one" : "ui.trace.calls", { n: j.n }) : "", el, j.cost ? `$${(+j.cost).toFixed(2)}` : ""].filter(Boolean).join(" · ");
  }

  // Jobs whose steps are being drawn right now: one of them met again inside (a job that names itself, or two that name each
  // other) is only its header, else the drawing never ends.
  const inside = new Set();

  // One kind of task card in the chat: the header alone, its steps in its sheet (jobs.js) and in
  // its own tab of the live card. mode "pin": the card under a reply while it runs; "line": the same header as one flat
  // 20 px row of a step inside the reasoning box or a folded trace, so the box keeps its line grid and holds no card.
  function job(j, mode) {
    const st = j.status || "queued", m = mode === "pin" ? "pin" : "line";
    return `<div class="job ${st}${m === "line" ? " line" : ""}" data-job="${esc(j.id)}" data-mode="${m}" data-t0="${j.t0 || 0}">
      <div class="job-hd" data-open-job="${esc(j.id)}" role="button" tabindex="0">${jobChip(j)}<span class="jst ${st}">${STATUS[st] || st}</span><span class="dur">${jobStats(j)}</span></div></div>`;
  }

  // Traces stored before 2026-10-29 carry Chinese labels / outcomes; read them as Claude Code's names and ⎿ texts.
  // The legacy Chinese words live in the language pack (ui.pat.traceOld, the same in every language).
  const OLD = (() => { try { return JSON.parse(t("ui.pat.traceOld")); } catch { return {}; } })();
  const rx = (k) => new RegExp(OLD[k] || "(?!)");
  const OLD_LABEL = (OLD.labels || []).map(([re, name]) => [new RegExp(re), name]);
  const plural = (n, w) => `${n} ${w}${+n === 1 ? "" : "s"}`;
  function cc(s) {
    let label = s.label || "", arg = s.arg || "", out = s.out || "";
    if (s.kind === "agent" && rx("agent").test(label)) { arg = s.desc || label.replace(rx("agentStrip"), ""); label = s.arg || "Task"; }
    else {
      const hit = OLD_LABEL.find(([re]) => re.test(label));
      if (hit) label = hit[1];
      else if (rx("mcp").test(label)) label = label.replace(rx("mcpParse"), "$1 - $2 (MCP)");
    }
    let m;
    if ((m = rx("outLines").exec(out))) out = plural(m[1], "line");
    else if (out === OLD.noOut) out = "(No content)";
    else if ((m = rx("readLines").exec(out))) out = `Read ${plural(m[1], "line")}`;
    else if (out === OLD.image) out = "Read image";
    else if (out === OLD.read) out = "Read file";
    else if ((m = rx("wrote").exec(out))) out = `Wrote ${plural(m[1], "line")} to ${arg}`;
    else if (rx("edit").test(out)) {
      const a = rx("added").exec(out), d = rx("removed").exec(out);
      out = `Updated ${arg} with ` + [a && plural(a[1], "addition"), d && plural(d[1], "removal")].filter(Boolean).join(" and ");
    } else if (out === OLD.written) out = "Done";
    else if ((m = rx("files").exec(out))) out = `Found ${plural(m[1], "file")}`;
    else if ((m = rx("doneCalls").exec(out))) out = `Done (${plural(m[1], "tool use")})`;
    else if (out === OLD.interrupted) out = "Interrupted by user";
    else if (out === OLD.error) out = "Error";
    return zh({ label, arg, out });
  }

  // What he reads is Chinese: Claude Code's tool names and ⎿ texts, display only.
  const ZH_TOOL = {
    Explore: "ui.trace.toolExplore", Bash: "ui.trace.toolBash", Read: "ui.trace.toolRead", Edit: "ui.trace.toolEdit",
    MultiEdit: "ui.trace.toolMultiEdit", Update: "ui.trace.toolUpdate", Write: "ui.trace.toolWrite", NotebookEdit: "ui.trace.toolNotebookEdit",
    Grep: "ui.trace.toolGrep", Glob: "ui.trace.toolGlob", Search: "ui.trace.toolSearch", WebFetch: "ui.trace.toolWebFetch",
    Fetch: "ui.trace.toolFetch", WebSearch: "ui.trace.toolWebSearch", "Web Search": "ui.trace.toolWebSearch2", Agent: "ui.trace.toolAgent",
    Task: "ui.trace.toolTask", "general-purpose": "ui.trace.toolGeneralPurpose", Plan: "ui.trace.toolPlan", "Update Todos": "ui.trace.toolUpdateTodos",
    TodoWrite: "ui.trace.toolTodoWrite", Skill: "ui.trace.toolSkill", ToolSearch: "ui.trace.toolToolSearch", SendMessage: "ui.trace.toolSendMessage", "Task Output": "ui.trace.toolTaskOutput",
    TaskOutput: "ui.trace.toolTaskOutput2", BashOutput: "ui.trace.toolBashOutput", "Kill Shell": "ui.trace.toolKillShell", KillShell: "ui.trace.toolKillShell2" };
  // ⎿ texts arrive in Claude Code's English; only a Chinese interface rewrites them (the English one shows them as they are).
  const ZH_OUT = [[/^(\d+) lines?$/, "ui.trace.outLines"], [/^(\d+) results?$/, "ui.trace.outResults"], [/^Read (\d+) lines?$/, "ui.trace.outReadLines"], [/^\(No content\)$/, "ui.trace.outNoContent"], [/^Read image$/, "ui.trace.outReadImage"],
    [/^Read file$/, "ui.trace.outReadFile"], [/^Wrote (\d+) lines? to .*$/s, "ui.trace.outWrote"], [/^Done$/, "ui.trace.outDone"], [/^Found (\d+) files?$/, "ui.trace.outFound"],
    [/^Done \((\d+) tool uses?\)$/, "ui.trace.outDoneSteps"], [/^Done \((\d+) tool uses? · (.*)\)$/, "ui.trace.outDoneIn"], [/^Interrupted( by user)?$/, "ui.trace.outInterrupted"], [/^Error$/, "ui.trace.outError"], [/^Error: (.*)$/s, "ui.trace.outErrorWhy"], [/^Running in background$/, "ui.trace.outBackground"]];
  const zhOut = () => !window.I18N || window.I18N.lang !== "en";
  function zh(v) {
    let { label, arg, out } = v, m;
    label = (ZH_TOOL[label] && t(ZH_TOOL[label])) || label.replace(/^(\S+) - (\S+) \(MCP\)$/, "$1 · $2").replace(/^mcp__([^_]+)__(.+)$/, "$1 · $2");
    if (!zhOut()) { /* English interface: Claude Code's own ⎿ text */ }
    else if ((m = /^Updated .* with (.*)$/s.exec(out))) out = m[1].replace(/(\d+) additions?/, (_, n) => t("ui.trace.outAdded", { n })).replace(/(\d+) removals?/, (_, n) => t("ui.trace.outRemoved", { n })).replace(" and ", " · ");
    else { const hit = ZH_OUT.find(([re]) => re.test(out)); if (hit) out = out.replace(hit[0], (_, n, d) => t(hit[1], { n, d })); }
    if (zhOut() && (m = /^pattern: (".*?")(?:, path: "(.*)")?$/s.exec(arg))) arg = m[2] ? t("ui.trace.argWhere", { what: m[1], where: m[2] }) : m[1];
    return { label, arg: arg === label ? "" : arg, out };   // a word with a duplicated parenthesized echo says it once
  }

  // The ⎿ line as Claude Code prints it: a command shows its first output lines, then "… +N lines".
  function outcome(s, out) {
    const found = /^(\d+) results?$/.exec(s.out || ""), m = found || new RegExp(`^(\\d+) (?:${OLD.lineUnit || "(?!)"}|lines?)$`).exec(out);
    if (!s.pre || s.state === "err" || !m) return `<div class="out" title="${esc(out)}"><span class="el">⎿</span>${esc(out)}</div>`;
    const shown = s.pre.split("\n"), total = +m[1];
    const more = total > shown.length ? `<span class="more">${t(found ? "ui.trace.moreResults" : "ui.trace.moreLines", { n: total - shown.length })}</span>` : "";
    return `<div class="out pre"><span class="el">⎿</span><span class="ln">${shown.map((x) => `<span>${esc(x) || " "}</span>`).join("")}${more}</span></div>`;
  }

  // TodoWrite's list as Claude Code draws it: ☐ pending, ☐ in progress (bold), ☒ done (struck through).
  const todos = (list) => `<ul class="todos">${list.map(([st, t]) => `<li class="${esc(st)}"><span class="bx">${st === "completed" ? "☒" : "☐"}</span>${esc(t)}</li>`).join("")}</ul>`;

  // The trace reads like Claude Code's own transcript: "● Name(argument)" per tool call with its ⎿ result, "● text"
  // for narration, "∴ Thinking…" for thinking that has text; a subagent's calls nest under it, a dispatch under its job.
  // o.job: the job whose steps these are.
  function steps(list, o = {}) {
    if (!o.job || inside.has(o.job)) return drawn(list, o);
    inside.add(o.job);
    try { return drawn(list, o); } finally { inside.delete(o.job); }
  }
  function drawn(list, o) {
    const live = !!o.live, keep = o.keep || 8, root = o.root || "AI Legion";
    // a step still "run" in an ended trace was cut off (timeout, abort): show it as interrupted, not as a live timer
    //...except a background subagent of AI Legion's own reply (o.bg): it outlives the turn and keeps reporting into it
    list = o.ended ? list.map((s) => (s.state === "run" && !(o.bg && s.bg) ? { ...s, state: "err", out: s.kind === "tool" || s.kind === "agent" ? "Interrupted" : s.out } : s)) : list;
    const ids = new Set(list.map((s) => s.id)), kids = {}, subNo = {};
    let subs = 0;
    for (const s of list) {
      if (s.parent && s.parent !== s.id && ids.has(s.parent)) (kids[s.parent] = kids[s.parent] || []).push(s);
      if (s.kind === "agent") subNo[s.id] = s.sub || ++subs;   // traces stored before numbering: by start order
    }
    const shown = (s) => !(s.kind === "think" && s.state !== "run" && !s.text && !s.none);   // a finished thought with no text says nothing
    let top = list.filter((s) => !(s.parent && s.parent !== s.id && ids.has(s.parent)) && shown(s));
    const onPath = new Set();   // a parent loop in live steps (once a stack overflow) must not recurse forever
    const hidden = (live ? Math.max(0, top.length - keep) : 0) + (live ? o.hidden || 0 : 0);
    if (live && top.length > keep) top = top.slice(-keep);
    const mid = (t) => (/^[~/]/.test(t) && t.length > 56 ? t.split("/")[0] + "/…/" + t.split("/").slice(-2).join("/") : t);   // keep the file name
    const head = (label, arg) => `<span class="lb">${esc(label)}</span>${arg ? `<code class="arg" title="${esc(arg)}">(${esc(mid(arg)).replace(/\//g, "/<wbr>")})</code>` : ""}`;   // a path breaks after a slash, not mid-name
    const li = (s, by) => {
      const who = esc(s.by || by), sid = `data-sid="${esc(s.id)}"`, wide = full.has(s.id) ? " full" : "";
      if (s.kind === "think" && s.none) return `<li class="st think none" ${sid} data-by="${who}"><i class="dot"></i><div class="body"><div class="hd"><span class="lb">${t("ui.trace.noThinking")}</span><span class="why">${t("ui.trace.noThinkingWhy")}</span></div></div></li>`;
      if (s.kind === "think") {
        const run = s.state === "run";
        const el = run && o.t0 ? Live.secs(o.t0 + s.t) : 0;   // drawn with its value: a live card redraws faster than the 1 s ticker
        const lb = run ? `${t("ui.trace.thinking")}<span class="dur" data-run="${s.t}">${el >= 2 ? dur(el) : ""}</span>` : s.dur != null ? t("ui.trace.thoughtFor", { d: thought(s.dur) }) : t("ui.trace.process");
        const body = s.text ? `<div class="think-box"><div class="tx md">${md(s.text)}</div></div>` : "";
        return `<li class="st think ${s.state}${wide}" ${sid} data-by="${who}"><i class="dot"></i><div class="body"><div class="hd"><span class="lb">${lb}</span>${run ? "" : `<span class="chev" aria-hidden="true"></span>`}</div>${body}</div></li>`;
      }
      if (s.kind === "text") return `<li class="st text ${s.state}${wide}" ${sid} data-by="${who}"><i class="dot"></i><div class="body"><div class="tx md">${md(s.text)}</div></div></li>`;
      const k = (kids[s.id] || []).filter((x) => shown(x) && !onPath.has(x.id)), calls = k.filter((x) => x.kind !== "think" && x.kind !== "text");
      const v = cc(s);
      const out = s.state === "run" ? (s.kind === "agent" ? (s.bg ? `<div class="out"><span class="el">⎿</span>${t("ui.trace.inBackground")}</div>` : "") : `<div class="out"><span class="el">⎿</span>${t("ui.trace.inProgress")} <span class="dur" data-run="${s.t}"></span></div>`)
        : v.out ? outcome(s, v.out) : "";
      if (s.kind === "agent") {
        const as = s.as || `${s.by || by} › ${t("ui.trace.subtask", { n: subNo[s.id] })} · ${s.model || "opus"}`;
        const few = live ? k.slice(-2) : k, gone = k.length - few.length, goneCalls = calls.filter((x) => !few.includes(x)).length;   // its thinking and text too
        onPath.add(s.id);
        const sub = k.length ? `<ol class="steps nested sub">${gone ? `<li class="st more"><i class="dot"></i><div class="body"><span class="lb">+${goneCalls ? t(goneCalls === 1 ? "ui.trace.moreCallOne" : "ui.trace.moreCalls", { n: goneCalls }) : t(gone === 1 ? "ui.trace.moreStepOne" : "ui.trace.moreSteps", { n: gone })}</span></div></li>` : ""}${few.map((x) => li(x, as)).join("")}</ol>` : "";
        onPath.delete(s.id);
        return `<li class="st agent ${s.state}" ${sid} data-by="${who}" data-as="${esc(as)}"><i class="dot"></i><div class="body"><div class="hd">${head(v.label, v.arg)}${chip(as, "sub")}</div>
          ${s.task ? `<div class="task" title="${esc(s.task)}">${esc(s.task)}</div>` : ""}${sub}${out}</div></li>`;
      }
      const jobs = (s.jobs || []).filter(o.row || ((id) => !holder.has(id))).map((id) => job(S.jobs[id] || { id, status: "queued", project: "", t0: 0 }, "line")).join("");
      return `<li class="st ${s.kind} ${s.state}${s.dispatch || jobs ? " dispatch" : ""}" ${sid} data-by="${who}"><i class="dot"></i><div class="body"><div class="hd">${head(v.label, v.arg)}</div>
        ${out}${s.todos ? todos(s.todos) : ""}${s.diff ? Diff.html(s.diff, s.id) : ""}${jobs}</div></li>`;
    };
    return (hidden ? `<li class="st more"><i class="dot"></i><div class="body"><span class="lb">${t("ui.trace.earlierSteps", { n: hidden })}</span></div></li>` : "") + top.map((s) => li(s, root)).join("");
  }

  // Job ids a message's trace links to (its dispatch steps).
  const linked = (t) => ((t && t.steps) || []).flatMap((s) => s.jobs || []);
  // One card per task in a conversation (M0003 12/22: a running job stood in the reasoning box, under its reply and again under
  // every later reply that touched it): the newest message that links it has the card, a pin under the reply while it runs,
  // one flat row in the reasoning box once it ended; the job's own report, headed by the job, is that card itself.
  let holder = new Map();
  const hold = (list) => { holder = new Map(list.flatMap((m) => [...linked(m.trace), ...(m.job ? [m.job.id] : [])].map((id) => [id, m.id]))); };
  const holds = (m, id) => !holder.has(id) || holder.get(id) === m.id;
  const rowIn = (m) => (id) => holds(m, id) && !isLive(S.jobs[id]) && !(m.job && m.job.id === id);

  // The folded trace on a message: AI Legion's own turn, or (on a dispatch report) the reporting job's.
  // LAZY (the chat list): the steps are left out until their box comes within a screen of the reader (near) or a folded
  // report is opened. The chat's reasoning box has one fixed height, so nothing moves; off screen they were 62 % of the page's
  // elements, and every root style change restyled them all.
  const stepsOf = (m) => {
    const t = m.trace, j = m.job && norm(m.job, S.jobs[m.job.id]);
    return steps(whole(m) || t.steps, { ended: !j || !isLive(j), bg: !j, root: j ? jobActor(j) : t.actor || "AI Legion", job: j && j.id, row: rowIn(m) });
  };
  // What the left-out steps would show, so a changed trace still replaces its block (app.js paintChat).
  const sign = (m, t = m.trace) => { let h = t.lite || 0; for (const c of t.steps.map((s) => [s.id, s.state, (s.text || "").length, s.out, (s.jobs || []).map((id) => { const j = S.jobs[id] || {}; return [id, j.status, j.n, !!j.steps, rowIn(m)(id)]; })].join()).join("|")) h = (h * 31 + c.charCodeAt(0)) | 0; return h; };
  // A phone's list brings older traces folded (lean.py lite): the steps come when the card is read, and stay for this page.
  const later = new Map(), asked = new Map(), laterKey = (m) => `${m.id} ${m.trace.lite} ${m.trace.n}`;
  const whole = (m) => (m.trace.lite ? later.get(laterKey(m)) : m.trace.steps);
  const note = (ol, k) => { ol.innerHTML = `<li class="st more"><i class="dot"></i><div class="body"><span class="lb">${window.t(k)}</span></div></li>`; };
  // New messages go first, then one card at a time, so a slow link never carries steps nobody reads yet; NOW: he tapped it.
  let turns = Promise.resolve();
  const ready = async () => { for (let n = 0; n < 100 && (S.gap || !S.caught); n++) await new Promise((ok) => setTimeout(ok, 100)); };
  const inReach = (el) => { const b = (el.closest(".msg") || el).getBoundingClientRect(); return el.isConnected && b.bottom > -innerHeight && b.top < 2 * innerHeight; };
  async function bring(m, ol, now) {
    const key = laterKey(m), conv = Convs.id, sel = `ol[data-box="${CSS.escape(String(m.id))}"][data-lazy]`;
    note(ol, "ui.trace.stepsLoading");
    if (now ? asked.get(key) === "sent" : asked.has(key)) return;
    asked.set(key, now ? "sent" : "waits");
    const get = async () => {
      if (!now && asked.get(key) !== "waits") return;      // tapped meanwhile
      if (!now && (conv !== Convs.id || ![...document.querySelectorAll(sel)].some(inReach))) {      // scrolled past: asked when near again
        asked.delete(key);
        document.querySelectorAll(sel).forEach((x) => near && near.observe(x.closest(".msg") || x));
        return;
      }
      asked.set(key, "sent");
      let off = false;
      try { later.set(key, (await api(`/api/chat/trace?conv=${encodeURIComponent(conv)}&id=${encodeURIComponent(m.id)}`)).steps); } catch { off = true; }
      asked.delete(key);
      document.querySelectorAll(sel).forEach((x) => {
        if (!off) { fill(x); settle(x); return; }
        note(x, "ui.trace.stepsOff");      // out of reach: said in the card, a tap asks again
        x.onclick = () => { x.onclick = null; fill(x, true); };
      });
    };
    if (now) return get();
    turns = turns.then(ready).then(get).catch(() => {});
  }
  // The same message again, folded this time: what the page already holds of it stays.
  const kept = (m, old) => (m.trace && m.trace.lite && old && old.trace && !old.trace.lite && old.trace.n === m.trace.n && (old.trace.steps || []).length === m.trace.lite ? { ...m, trace: old.trace } : m);
  function fill(ol, now) {
    const m = S.chat.find((x) => String(x.id) === ol.dataset.box);
    if (!m || !m.trace) return;
    if (!whole(m)) return void bring(m, ol, now === true);
    ol.innerHTML = stepsOf(m);
    ol.onclick = null;
    delete ol.dataset.lazy;
  }
  const near = typeof IntersectionObserver === "function" && new IntersectionObserver((es) => es.forEach(({ target, isIntersecting }) => {
    if (!isIntersecting) return;
    near.unobserve(target);
    keepPlace(() => { target.querySelectorAll(".tbox[data-lazy]").forEach(fill); settle(target); });
  }), { root: document.body, rootMargin: "100% 0px" });
  const unfold = (e) => { const d = e.target.closest && e.target.closest("details.trace"); if (d) d.querySelectorAll(":scope > ol[data-lazy]").forEach((ol) => fill(ol, true)); };
  document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("summary")) unfold(e); }, true);
  document.addEventListener("toggle", unfold, true);

  // facts in a row, each led by its separator: trace.css hides the one a line starts with; the fold arrow keeps to the last fact
  const line = (s) => s.split(" · ").map((x, i, all) => `<span class="fact${i === all.length - 1 ? " tail" : ""}"><i>${i ? " · " : ""}</i><span>${x}</span></span>`).join("");

  function disclosure(m, open, lazy) {
    const t = m.trace, j = m.job && norm(m.job, S.jobs[m.job.id]);
    const edits = t && t.edits ? Diff.sum(...t.edits) : Diff.total(t && t.steps), plus = edits ? ` · ${edits}` : "";
    const head = j ? `${jobChip(j)}<span class="sum facts">${line(`${window.t("ui.trace.trace")} · ${STATUS[j.status] || j.status} · ${jobStats(j)}${plus}`)}</span>`
      : `${chip((t && t.actor) || "AI Legion", "tenthlegion")}<span class="sum facts">${line(`<b class="thought">${window.t(mulled(t) ? "ui.trace.thoughtFor" : "ui.trace.workedFor", { d: thought(mindSecs(t)) })}</b>${t && t.n ? ` · ${window.t(t.n === 1 ? "ui.trace.calls_one" : "ui.trace.calls", { n: t.n })}` : ""}${plus}${t && (t.lite ? t.none : t.steps && t.steps[0] && t.steps[0].none) ? ` · ${window.t("ui.trace.noThinking")}` : ""}`)}</span>`;
    if (!t || !(t.lite || (t.steps || []).length)) return j ? `<div class="trace-line">${head}</div>` : "";
    const list = `<ol class="steps${j ? "" : " tbox"}" data-box="${esc(m.id)}"${near && (lazy && !(j && open) || t.lite) ? ` data-lazy="${sign(m)}" style="--n:${t.lite || t.steps.length}"></ol>` : `>${stepsOf(m)}</ol>`}`;
    // AI Legion's own reasoning is the same fixed box as the live card, never folded, headed by a plain line 
    if (!j) return `<div class="trace mind" data-id="${m.id}" role="group" aria-label="${window.t("ui.trace.process")}"><div class="mind-sum">${head}</div>
      ${list}</div>`;
    return `<details class="trace" data-id="${m.id}"${open ? " open" : ""}><summary>${head}</summary>
      ${list}</details>`;
  }

  // Live job cards under the message that dispatched them, while they run.
  function pins(m) {
    const live = [...new Set(linked(m.trace))].filter((id) => holds(m, id)).map((id) => S.jobs[id]).filter(isLive);
    return live.length ? `<div class="pins">${live.map((j) => job(j, "pin")).join("")}</div>` : "";
  }

  // One SSE {"type": "job"} event; returns true when only the job's own blocks need redrawing.
  function apply(ev) {
    if (ev.op === "start" || ev.op === "sync") {
      const known = !!S.jobs[ev.job.id];
      S.jobs[ev.job.id] = norm(ev.job, S.jobs[ev.job.id]);
      return known;
    }
    const id = ev.op === "step" ? ev.id : ev.job.id, j = S.jobs[id];
    if (!j) return false;
    if (ev.op === "step") {
      j.steps = j.steps || [];
      const i = j.steps.findIndex((s) => s.id === ev.step.id);
      if (i >= 0) j.steps[i] = ev.step; else j.steps.push(ev.step);
      j.n = ev.n ?? j.n;
      return true;
    }
    const was = j.status;
    S.jobs[id] = norm(ev.job, j);
    return was === ev.job.status;
  }

  // All reads, then all writes, then one settle: a card written and measured in turn restyled the whole chat once per card
  //. A card in a skipped (off-screen) message is only marked, drawn once it shows.
  function redraw(ids) {
    const els = [].concat(ids).flatMap((id) => $$(`[data-job="${CSS.escape(id)}"]`)), off = els.map(skipped);
    draw(els.filter((el, i) => !off[i] || ((el.dataset.late = "1"), false)));
  }
  function draw(els) {
    const fresh = els.filter((el) => el.isConnected && S.jobs[el.dataset.job]).map((el) => {
      const at = el.parentNode, i = [...at.children].indexOf(el);
      for (let up = at.closest("[data-job]"); up; up = up.parentElement && up.parentElement.closest("[data-job]")) inside.add(up.dataset.job);      // where it stands now
      try { el.outerHTML = job(S.jobs[el.dataset.job], el.dataset.mode); } finally { inside.clear(); }
      return at.children[i];
    });
    fresh.filter((el) => el && el.isConnected).forEach(settle);
  }

  // A tap on a thinking / narration step opens or closes its full text; the choice survives redraws. Thinking folds only
  // from its head line and only once it ended (its box is for reading and scrolling).
  const foldable = (li, target) => !li.classList.contains("think") || (!li.classList.contains("run") && !!(target && target.closest(".hd")));
  function toggle(li, target) {
    if (target && !foldable(li, target)) return;
    const id = li.dataset.sid;
    li.classList.toggle("full") ? full.add(id) : full.delete(id);
    settle(li);
  }

  // As ChatGPT counts "Thought for": until the answer began (server.py post_reply records it), else the whole turn.
  const mindSecs = (t) => (t && t.mind != null ? t.mind : (t && t.secs) || 0);

  // A trace with real thinking in it (not only the no-thinking marker).
  const mulled = (t) => !!(t && (t.think || (t.steps || []).some((s) => s.kind === "think" && !s.none)));

  // thought for 12 s / 1 min 5 s, as ChatGPT / Grok fold a finished thought.
  const thought = (d) => { const n = Math.max(1, Math.round(+d || 0)); return n < 60 ? window.t("ui.trace.secs", { n }) : window.t("ui.trace.minSecs", { m: Math.floor(n / 60), s: n % 60 }); };

  // Thinking boxes scroll inside themselves: a live one follows its newest line until the reader scrolls it up, and every
  // redraw (a new box each time) puts it back where the reader left it. Keyed by step id.
  const pos = new Map();
  document.addEventListener("scroll", (e) => {
    const b = e.target;
    if (!b.classList || !b.isConnected) return;
    const key = b.classList.contains("tbox") ? "box:" + b.dataset.box : b.classList.contains("think-box") && b.closest("[data-sid]") ? b.closest("[data-sid]").dataset.sid : null;
    if (key) pos.set(key, { top: b.scrollTop, end: b.scrollHeight - b.clientHeight - b.scrollTop <= 4 + (b.backed || 0) });   // its own stop on a whole line (halfLine) still counts as the end
  }, true);
  // An off-screen (content-visibility skipped) box is not measured, which would resize its message above the reader.
  const skipped = (b) => !!b.checkVisibility && !b.checkVisibility({ contentVisibilityAuto: true });
  document.addEventListener("contentvisibilityautostatechange", (e) => {
    if (e.skipped || !e.target.querySelector) return;
    const late = [...e.target.querySelectorAll("[data-late]")];
    if (late.length) keepPlace(() => draw(late));
    settle(e.target);
  }, true);
  // A reasoning box follows its newest line until the reader scrolls it up; one never scrolled shows its newest lines.
  function settleBoxes(root) {
    const boxes = [...(root.matches && root.matches(".tbox") ? [root] : []), ...root.querySelectorAll(".tbox")];
    const wait = boxes.filter((b) => b.dataset.lazy != null).map((b) => [b, b.closest(".msg") || b]).map(([b, k]) => [b, k, k.getBoundingClientRect()]);
    wait.forEach(([b, k, r]) => (r.height && r.bottom > 0 && r.top < innerHeight ? fill(b) : near.observe(k)));
    boxes.forEach((b) => {
      if (b.dataset.lazy != null) return;
      const p = pos.get("box:" + b.dataset.box);
      if (skipped(b) || !b.clientHeight) return;
      const to = !p || (p.end && b.classList.contains("following")) ? b.scrollHeight : p.top, g = parseFloat(getComputedStyle(b).lineHeight) || 0;
      // following the end stops on a line (P-03); the reader's own place is restored exactly, so nothing moves under his finger
      b.scrollTop = g && to === b.scrollHeight ? Math.min(b.scrollHeight - b.clientHeight, Math.round(to / g) * g) : to;
      b.backed = to === b.scrollHeight && !b.classList.contains("following") ? Math.min(halfLine(b), g || Infinity) : 0;
      b.scrollTop -= b.backed;   // a live box keeps its newest line flush with the bottom under its 2em fade
    });
  }
  // At its end a finished box whose steps are not whole lines high (a step's padding) can stop with a line across the top of
  // its text area, the top padding band (hidden by the mask) cutting off its upper half: back up
  // until that line starts at the text area's top, as far as the room under the last line allows, so nothing at the bottom is cut.
  function halfLine(b) {
    const bt = b.getBoundingClientRect().top + b.clientTop, edge = bt + (parseFloat(getComputedStyle(b).paddingTop) || 0), end = bt + b.clientHeight;
    const w = document.createTreeWalker(b, NodeFilter.SHOW_TEXT), r = document.createRange();
    let up = 0, low = -Infinity, n;
    while ((n = w.nextNode())) {
      if (!n.data.trim()) continue;
      r.selectNodeContents(n);
      for (const f of r.getClientRects()) {
        if (!f.height || f.height >= 40) continue;
        low = Math.max(low, f.bottom);
        if (f.top < edge - 0.5 && f.bottom > edge + 0.5) up = Math.max(up, Math.ceil(edge - f.top));
      }
    }
    return Math.max(0, Math.min(up, Math.floor(end - low)));
  }
  // The reply that replaces the live card takes over the card's box position, so the line read stays in view.
  const adopt = (from, to) => { const p = pos.get("box:" + from); if (p && !pos.has("box:" + to)) pos.set("box:" + to, p); };
  function settle(root) {
    if (!root) return;
    settleBoxes(root);
    root.querySelectorAll("details.trace[open] > ol[data-lazy]:empty").forEach(fill);
    root.querySelectorAll(".st.think .think-box").forEach((b) => {
      const li = b.closest("[data-sid]"), p = li && pos.get(li.dataset.sid);
      if (skipped(b) || !b.clientHeight) return;
      b.scrollTop = li.classList.contains("run") && (!p || p.end) ? b.scrollHeight : p ? p.top : 0;
    });
  }

  return { norm, kept, hold, job, steps, disclosure, pins, apply, redraw, chip, shown, linked, cc, toggle, foldable, settle, thought, mulled, adopt };
})();
