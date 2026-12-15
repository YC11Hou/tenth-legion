// Initiative tab: what free-time work is doing, why it runs or waits, the reports of its latest two days, the
// quota it may use, its fronts, every task and its recent decisions, from GET /api/initiative (initiative/dashboard.py).
// Read on opening and on refresh; while the view is visible it rereads every 60 s (a job's progress moves).
// Uses app.js globals at call time: $, $$, esc, api, toast, cjk, S; Jobs.openJob for a task's terminal; a report's
// file opens through rich.js (a.rich-file: PDF in the system viewer, Markdown as text), whose links Rich.info prefetches.
"use strict";

const Initiative = (() => {
  let view = null, loading = false;
  const svg = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  const REFRESH = svg('<path d="M21 12a9 9 0 1 1-2.6-6.4L21 8"/><path d="M21 3v5h-5"/>');
  const hm = (iso) => (iso ? String(iso).slice(11, 16) : "–");
  const md = (iso) => (iso ? `${+String(iso).slice(5, 7)}/${+String(iso).slice(8, 10)}` : "");
  const when = (iso) => { if (!iso) return "–"; const d = String(iso).slice(0, 10) === view.now.slice(0, 10); return d ? hm(iso) : `${md(iso)} ${hm(iso)}`; };
  const pct = (n, d = 1) => (n === null || n === undefined ? "–" : `${(+n).toFixed(d).replace(/\.0$/, "")}%`);
  const dur = (m) => (m === null || m === undefined ? "" : m < 60 ? t("ui.initiative.minutes", { m }) : t("ui.initiative.hoursMinutes", { h: Math.floor(m / 60), m: m % 60 }));
  const MODE_CLS = { night: "night", idle: "away", active: "active" };

  // The week as one 0-100% bar: what was used (his, Initiative's), what stays his (reserve to the reset, a heavy rest of
  // today, the floor) and what is left for Initiative. The parts add up to 100 by construction (quota.pace).
  function budget(q) {
    const w = q.week, p = q.pace || {}, d = q.day || {};
    if (!w) return `<p class="ini-muted">${t("ui.initiative.quotaUnread")}</p>`;
    const own = Math.min(q.own_week || 0, w.used), his = w.used - own, floor = view.rules.min_week_remaining_pct;
    const reserve = Math.max(Math.min(p.reserve_pct || 0, w.remaining - floor), 0);
    const spare = Math.max(w.remaining - floor - reserve, 0), surge = Math.min(d.surge_pct || 0, spare), free = Math.max(spare - surge, 0);
    const parts = [["his", t("ui.initiative.partHis"), his], ["own", t("ui.initiative.partOwn"), own], ["reserve", t("ui.initiative.partReserve"), reserve],
      ["surge", t("ui.initiative.partSurge"), surge], ["floor", t("ui.initiative.partFloor"), floor], ["free", t("ui.initiative.partFree"), free]];
    const bar = parts.filter((x) => x[2] > 0.05).map(([k, l, v]) => `<i class="b-${k}" style="flex-grow:${v.toFixed(2)}" title="${l} ${pct(v)}"></i>`).join("");
    const legend = parts.map(([k, l, v]) => `<li><i class="b-${k}"></i><span>${l}</span><b>${pct(v)}</b></li>`).join("");
    const resets = w.resets ? t("ui.initiative.resets", { date: md(w.resets), time: hm(w.resets) }) : "";
    return `<div class="ini-bar" role="img" aria-label="${t("ui.initiative.weekSplit")}">${bar}</div><ul class="ini-legend">${legend}</ul>
      <p class="ini-foot">${t("ui.initiative.weekFoot", { used: pct(w.used, 0), left: pct(w.remaining, 0), resets, daysLeft: p.days_left !== undefined ? t("ui.initiative.daysLeft", { n: p.days_left }) : "", avg: pct(p.normal_pct_per_day), factor: view.rules.reserve_factor })}</p>`;
  }

  // The three daytime tests as a checklist, each with its numbers: the rule the user asked for, visible.
  function dayTests(q) {
    const d = q.day, r = view.rules;
    if (!d) return "";
    const row = (ok, title, detail) => `<li class="${ok ? "ok" : "no"}"><span class="ini-check">${ok ? "✓" : "✕"}</span><div><b>${title}</b><span>${detail}</span></div></li>`;
    const live = d.live_rate === null || d.live_rate === undefined;
    return `<ul class="ini-tests">
      ${row(d.today_his <= d.allow, t("ui.initiative.test1", { used: pct(d.today_his), allow: pct(d.allow) }), t("ui.initiative.test1Note", { avg: pct(q.pace && q.pace.normal_pct_per_day), gone: Math.round(d.day_gone * 100), slack: r.day_pace_slack }))}
      ${row(d.left_after_surge > 0, t("ui.initiative.test2", { left: pct(d.left_after_surge) }), t("ui.initiative.test2Note", { rate: r.surge_pct_per_hour, hours: d.surge_hours, surge: pct(d.surge_pct), spare: pct(d.spare_pct) }))}
      ${row(live || d.live_rate <= r.busy_burn_pct_per_hour, live ? t("ui.initiative.test3Unknown") : t("ui.initiative.test3", { rate: d.live_rate }), t("ui.initiative.test3Note", { rate: r.busy_burn_pct_per_hour }))}
    </ul><p class="ini-foot">${d.go ? t("ui.initiative.testsGo") : t("ui.initiative.testsWait")}${t("ui.initiative.testsFoot", { idle: r.day_idle_minutes, deep: r.deep_idle_minutes })}</p>`;
  }

  // Weekly use over the last two days, one line; spans where an Initiative job ran are shaded.
  function chart(series) {
    if (series.length < 2) return `<p class="ini-muted">${window.t("ui.initiative.noChart")}</p>`;
    // Drawn at the card's real width (no stretching), so labels keep their size on a phone.
    const W = Math.max(($("#ini").clientWidth || 640) - 34, 240), H = 150, L = 34, R = 10, T = 12, B = 22;
    const t = series.map((s) => (s.at.length === 16 ? Clock.parse(s.at) : Date.parse(s.at))), t0 = t[0], t1 = t[t.length - 1] || t0 + 1;
    const ys = series.map((s) => s.used), lo = Math.max(Math.floor(Math.min(...ys) / 5) * 5 - 5, 0), hi = Math.min(Math.ceil(Math.max(...ys) / 5) * 5 + 5, 100);
    const x = (v) => L + ((v - t0) / Math.max(t1 - t0, 1)) * (W - L - R), y = (v) => T + (1 - (v - lo) / Math.max(hi - lo, 1)) * (H - T - B);
    let shade = "";
    for (let i = 1; i < series.length; i++) if (series[i].ours || series[i - 1].ours) shade += `<rect x="${x(t[i - 1]).toFixed(1)}" y="${T}" width="${Math.max(x(t[i]) - x(t[i - 1]), 1).toFixed(1)}" height="${H - T - B}" class="ini-ours"/>`;
    const grid = [lo, (lo + hi) / 2, hi].map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="ini-grid"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${Math.round(v)}%</text>`).join("");
    const ticks = [];
    const step = W < 420 ? 43200000 : 21600000;   // 12 h ticks on a phone, 6 h on a wide card
    for (let h = Math.ceil(t0 / step) * step; h <= t1; h += step) {
      const d = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: localTz(), hourCycle: "h23", month: "numeric",
        day: "numeric", hour: "numeric" }).formatToParts(new Date(h)).map((q) => [q.type, +q.value]));   // his local zone (app.js)
      ticks.push(`<text x="${x(h)}" y="${H - 6}" text-anchor="middle">${d.hour ? String(d.hour).padStart(2, "0") + ":00" : `${d.month}/${d.day}`}</text>`);
    }
    const path = series.map((s, i) => `${i ? "L" : "M"}${x(t[i]).toFixed(1)},${y(s.used).toFixed(1)}`).join("");
    return `<div class="ini-chart" data-t0="${t0}" data-t1="${t1}" data-w="${W}"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${window.t("ui.initiative.chartLabel")}">
      ${shade}${grid}${ticks.join("")}<path d="${path}" class="ini-line"/><line class="ini-cross" y1="${T}" y2="${H - B}" hidden/><circle class="ini-dot" r="4" hidden/></svg>
      <div class="ini-tip" hidden></div></div>
      <ul class="ini-legend small"><li><i class="b-line"></i><span>${window.t("ui.initiative.legendUsed")}</span></li><li><i class="b-ours"></i><span>${window.t("ui.initiative.legendOurs")}</span></li></ul>`;
  }

  function hover(e) {
    const box = e.target.closest(".ini-chart");
    if (!box || !view) return;
    const s = view.series, r = box.getBoundingClientRect(), W = +box.dataset.w, L = 34, R = 10, T = 12, B = 22, H = 150;
    const fx = ((e.clientX - r.left) / r.width) * W, t0 = +box.dataset.t0, t1 = +box.dataset.t1;
    const at = t0 + ((fx - L) / (W - L - R)) * (t1 - t0);
    let best = 0;
    s.forEach((p, i) => { if (Math.abs(Clock.parse(p.at) - at) < Math.abs(Clock.parse(s[best].at) - at)) best = i; });
    const p = s[best], ys = s.map((q) => q.used), lo = Math.max(Math.floor(Math.min(...ys) / 5) * 5 - 5, 0), hi = Math.min(Math.ceil(Math.max(...ys) / 5) * 5 + 5, 100);
    const px = L + ((Clock.parse(p.at) - t0) / Math.max(t1 - t0, 1)) * (W - L - R), py = T + (1 - (p.used - lo) / Math.max(hi - lo, 1)) * (H - T - B);
    const cross = $(".ini-cross", box), dot = $(".ini-dot", box), tip = $(".ini-tip", box);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.hidden = false;
    dot.setAttribute("cx", px); dot.setAttribute("cy", py); dot.hidden = false;
    tip.hidden = false;
    tip.innerHTML = `<b>${md(p.at)} ${hm(p.at)}</b> ${t("ui.initiative.tipUsed", { used: p.used })}${p.ours ? "<br>" + t("ui.initiative.tipOurs") : ""}`;
    tip.style.left = Math.min(Math.max((px / W) * r.width, 70), r.width - 70) + "px";
  }

  function unhover(e) {
    const box = e.target.closest(".ini-chart");
    if (box) [".ini-cross", ".ini-dot", ".ini-tip"].forEach((s) => ($(s, box).hidden = true));
  }

  function taskRow(t) {
    const files = t.files && t.files.length ? `<p class="ini-files">${t.files.map((f) => `<code>${esc(f)}</code>`).join(" ")}</p>` : "";
    return `<li class="ini-task ${t.status}"><div class="ini-task-head"><span class="ini-pill ${t.status}">${esc(t.label)}</span>
      <b>${cjk(esc(t.title))}</b></div>
      <div class="ini-meta">${esc(t.topic || "")}/ · ${when(t.started)}${t.minutes !== null && t.minutes !== undefined ? ` · ${dur(t.minutes)}` : ""}${t.mode ? ` · ${{ night: window.t("ui.initiative.modeNight"), idle: window.t("ui.initiative.modeIdle"), active: window.t("ui.initiative.modeActive") }[t.mode] || esc(t.mode)}` : ""}
      ${t.job ? `<button type="button" class="ini-link" data-open-job="${esc(t.job)}">${window.t("ui.initiative.viewRun")}</button>` : ""}</div>
      ${t.result ? `<details class="ini-result"><summary><span class="clip">${cjk(esc(t.result.slice(0, 200)))}</span><span class="fold">${window.t("ui.initiative.collapse")}</span></summary><p>${cjk(esc(t.result))}</p>${files}</details>` : files}</li>`;
  }

  function running(list) {
    if (!list.length) return "";
    return list.map((t) => `<article class="card ini-live"><div class="ini-live-head"><span class="ini-pulse"></span><b>${cjk(esc(t.title))}</b>
      <button type="button" class="btn ghost small" data-open-job="${esc(t.job)}">${window.t("ui.initiative.viewTerminal")}</button></div>
      <div class="ini-meta">${esc(t.topic)}/ · ${window.t("ui.initiative.liveMeta", { front: cjk(esc(t.front || t.about || "")), at: hm(t.started), dur: dur(t.minutes) })}${t.model ? ` · ${esc(t.model)}` : ""}</div>
      ${t.need ? `<p class="ini-why"><span>${window.t("ui.initiative.gap")}</span>${cjk(esc(t.need))}</p>` : ""}
      ${t.progress ? `<pre class="ini-progress">${esc(t.progress)}</pre>` : `<p class="ini-muted">${window.t("ui.initiative.justStarted")}</p>`}</article>`).join("");
  }

  function fronts(list) {
    if (!list.length) return `<p class="ini-muted">${t("ui.initiative.noFronts")}</p>`;
    return `<div class="ini-fronts">${list.map((f) => `<article class="card ini-front${f.closed ? " closed" : ""}"><h3>${cjk(esc(f.name))}</h3>
      <p class="ini-meta">${f.deadline ? t("ui.initiative.deadline", { date: esc(f.deadline) }) : ""}${cjk(esc(f.next || ""))}</p>
      <p class="ini-dec">${f.closed ? t("ui.initiative.closed", { why: cjk(esc(f.closed)) }) : t("ui.initiative.decision", { what: cjk(esc(f.decision || "?")) })}</p>
      ${f.gaps.length ? `<ul class="ini-gaps">${f.gaps.map((g) => `<li><span class="ini-pill ${g.status}">${esc(g.label)}</span><span>${cjk(esc(g.title))}${g.covered_by ? `<em>${cjk(esc(g.covered_by))}</em>` : ""}</span></li>`).join("")}</ul>` : ""}
    </article>`).join("")}</div>`;
  }

  function decisions(list) {
    return `<ol class="ini-log">${list.map((d) => `<li class="${d.go ? "go" : "wait"}"><time>${when(d.at)}</time><span class="ini-mode ${MODE_CLS[d.mode] || ""}">${{ night: t("ui.initiative.modeNight"), idle: t("ui.initiative.modeIdle"), active: t("ui.initiative.modeActive") }[d.mode] || "—"}</span><span>${cjk(esc(d.reason))}${d.used !== null && d.used !== undefined ? `<em>${t("ui.initiative.weekPct", { used: d.used })}</em>` : ""}</span></li>`).join("")}</ol>`;
  }

  // The reports of the latest two days that have any (initiative/reports.py), one card per day: kind, topic, time,
  // title, the report's own one-line conclusion, its files (tap = full text) and, for an explore run, the prototype.
  const WEEK = t("ui.initiative.weekdays").split(",");
  const docIcon = svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>');
  function reports(r) {
    if (!r || !r.items.length) return "";
    const doc = (f, it) => (f.url ? `<a class="rich-file ini-doc" href="${esc(f.url)}" data-url="${esc(f.url)}" data-name="${esc(f.name)}" data-cap="${esc(it.title)}"
      role="button" aria-label="${t("ui.initiative.openDoc", { kind: f.ext === "pdf" ? " PDF" : " Markdown", title: esc(it.title) })}"><span class="rf-icon" data-family="${f.ext === "pdf" ? "pdf" : "doc"}">${docIcon}<b>${f.ext === "pdf" ? "PDF" : "MD"}</b></span><span>${t("ui.initiative.fullText")}</span></a>` : "");
    const item = (it) => `<li class="ini-rep"><div class="ini-rep-head"><span class="ini-pill ${it.kind}">${esc(it.kind_label)}</span>
        <span class="ini-rep-topic">${cjk(esc(it.topic_name))}</span><time>${hm(it.at)}</time></div>
      <b class="ini-rep-title">${cjk(esc(it.title))}</b>
      ${it.conclusion ? `<p class="ini-rep-line">${cjk(esc(it.conclusion))}</p>` : ""}
      <div class="ini-docs">${it.files.map((f) => doc(f, it)).join("")}</div>
      ${it.prototype ? `<p class="ini-proto"><span>${t("ui.initiative.prototype")}</span><code>INITIATIVE/${esc(it.prototype.rel)}</code></p>` : ""}</li>`;
    return r.days.map((d) => {
      const mine = r.items.filter((it) => it.day === d), wd = WEEK[new Date(`${d}T12:00:00Z`).getUTCDay()];
      return `<h3 class="ini-day">${t("ui.initiative.dayHead", { date: md(d), wd })}<span>${esc(r.abbr || "")} · ${t("ui.initiative.reportCount", { n: mine.length })}</span></h3><ol class="card ini-reps">${mine.map(item).join("")}</ol>`;
    }).join("");
  }

  function section(title, html, note = "") {
    return html ? `<h2 class="section-title">${title}${note ? `<span>${note}</span>` : ""}</h2>${html}` : "";
  }

  function render() {
    const box = $("#ini");
    if (!box || !view) return;
    const n = view.now_state, q = view.quota, st = view.stats, live = view.running.length;
    const title = live ? t("ui.initiative.doingN", { n: live }) : !view.enabled ? t("ui.initiative.off") : n.tripped ? t("ui.initiative.tripped") : n.allowed ? t("ui.initiative.allowed") : t("ui.initiative.paused");
    const tile = (v, label, hot) => `<div class="card hb-kpi${hot ? " hot" : ""}${!v ? " zero" : ""}"><b>${v}</b><span>${label}</span></div>`;
    box.innerHTML = `<header class="hb-head"><div><div class="hb-eyebrow">${t("ui.initiative.eyebrow")}</div><h2>${title}</h2>
        <p>${t("ui.initiative.checks", { last: when(n.at), next: hm(n.next_check) })} <code>${esc(view.home.split("/").slice(-2).join("/"))}</code></p></div>
        <button class="btn ghost small icon" id="ini-refresh" aria-label="${t("ui.initiative.refresh")}" title="${t("ui.initiative.refresh")}">${REFRESH}</button></header>
      <aside class="ini-now ${n.allowed || live ? "go" : "wait"}"><span class="ini-mode ${MODE_CLS[n.mode] || ""}">${esc(n.mode_label)}</span><p>${cjk(esc(n.reason || t("ui.initiative.noReason")))}</p></aside>
      <div class="hb-kpis">${tile(st.today_done, t("ui.initiative.kpiToday"))}${tile(st.week_done, t("ui.initiative.kpiWeek"))}${tile(st.pending, t("ui.initiative.kpiPending"))}${tile(pct(q.own_week), t("ui.initiative.kpiUse"), false)}</div>
      ${section(t("ui.initiative.secRunning"), running(view.running))}
      ${section(t("ui.initiative.secReports"), reports(view.reports), view.reports && view.reports.items.length ? t("ui.initiative.secReportsNote") : "")}
      ${section(t("ui.initiative.secBudget"), `<article class="card ini-card">${budget(q)}</article>`, q.read_at ? t("ui.initiative.readAt", { time: hm(q.read_at) }) : "")}
      ${section(t("ui.initiative.secDay"), dayTests(q) && `<article class="card ini-card">${dayTests(q)}</article>`)}
      ${section(t("ui.initiative.secChart"), `<article class="card ini-card">${chart(view.series)}</article>`)}
      ${section(t("ui.initiative.secDone"), view.tasks.length ? `<ol class="card ini-tasks">${view.tasks.map(taskRow).join("")}</ol>` : `<p class="ini-muted">${t("ui.initiative.noTasks")}</p>`, t("ui.initiative.taskCount", { n: view.tasks.length }))}
      ${section(t("ui.initiative.secQueue"), view.backlog.length ? `<ol class="card ini-tasks">${view.backlog.map(taskRow).join("")}</ol>` : "", t("ui.initiative.gapCount", { n: view.backlog.length }))}
      ${section(t("ui.initiative.secFronts"), fronts(view.fronts), t("ui.initiative.openFronts", { n: view.open_fronts }))}
      ${section(t("ui.initiative.secDecisions"), view.decisions.length ? `<article class="card ini-card">${decisions(view.decisions)}</article>` : "", t("ui.initiative.last40"))}
      ${view.trips.length ? section(t("ui.initiative.secTrips"), `<ol class="card ini-tasks">${view.trips.map((x) => `<li class="ini-task"><b>${t("ui.initiative.tripLine", { at: when(x.at), n: x.stopped })}</b><div class="ini-meta">${cjk(esc(x.why))}</div></li>`).join("")}</ol>`) : ""}`;
  }

  async function load(manual) {
    if (loading) return;
    loading = true;
    const btn = $("#ini-refresh");
    if (!view) $("#ini").innerHTML = `<p class="empty loading">${t("ui.initiative.loading")}</p>`;
    if (btn) btn.classList.add("spin");
    try {
      view = await api("/api/initiative");
      const open = $$("#ini details").map((d) => d.open);
      render();
      $$("#ini details").forEach((d, i) => { d.open = !!open[i]; });
      if (typeof Rich !== "undefined" && Rich.info) $$("#ini a.ini-doc[data-url]").forEach((a) => Rich.info(a.dataset.url));   // a PDF opens on the first tap
      if (manual) toast(t("ui.initiative.refreshed"));
    } catch (e) {
      if (view) toast(e.message, true); else $("#ini").innerHTML = loadErr(t("ui.initiative.loadFailed"), e.message, "initiative");
    } finally {
      loading = false;
      const b = $("#ini-refresh");
      if (b) b.classList.remove("spin");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const box = document.getElementById("ini");
    if (!box) return;
    setInterval(() => { if (S.page === "initiative" && !document.hidden) load(); }, 60000);
    box.addEventListener("click", (e) => {
      if (e.target.closest("#ini-refresh")) return load(true);
      const j = e.target.closest("[data-open-job]");
      if (j) Jobs.openJob(j.dataset.openJob);
    });
    let resized = 0;
    window.addEventListener("resize", () => { clearTimeout(resized); resized = setTimeout(() => { if (S.page === "initiative" && view) render(); }, 150); });
    box.addEventListener("pointermove", hover);
    box.addEventListener("pointerleave", unhover, true);
  });
  return { load };
})();
