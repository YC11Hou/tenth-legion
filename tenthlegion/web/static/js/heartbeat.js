// Heartbeat tab: the newest heartbeat round as a report of separate cards, from GET /api/heartbeat (core/hb_report.py).
// No polling: read on opening the tab and on the refresh button; a new round arrives as one SSE event (app.js).
// Uses app.js globals at call time: $, esc, api, toast, md, cjk, S, WD.
"use strict";

const Heartbeat = (() => {
  let view = null, loading = false;
  const svg = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  const ICON = {
    arrived: svg('<path d="M21 11.1V12a9 9 0 1 1-5.3-8.2"/><path d="m9 11 3 3L22 4"/>'),
    urgent: svg('<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>'),
    alert: svg('<path d="m10.3 3.9-8 13.9A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3.2l-8-13.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>'),
    mail: svg('<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 6L2 7"/>'),
    whatsapp: svg('<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>'),
    imessage: svg('<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'),
    wechat: svg('<path d="M14 9a2 2 0 0 1-2 2H6l-4 4V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2z"/><path d="M18 9h2a2 2 0 0 1 2 2v11l-4-4h-6a2 2 0 0 1-2-2v-1"/>'),
    waiting: svg('<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>'),
    calendar: svg('<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>'),
    reminders: svg('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a2 2 0 0 0 3.4 0"/>'),
    cost: svg('<path d="M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>'),
    other: svg('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h6"/>'),
    "job-radar": svg('<path d="M19.1 4.9A10 10 0 1 0 22 12"/><path d="M15.5 8.5A5 5 0 1 0 17 12"/><path d="m12 12 7-7"/>'),
    "timeline-plan": svg('<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>'),
    refresh: svg('<path d="M21 12a9 9 0 1 1-2.6-6.4L21 8"/><path d="M21 3v5h-5"/>'),
  };
  // heart-pulse, the same glyph as the Heartbeat nav item (DESIGN.md 6.3)
  const PULSE = svg('<path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/><path d="M3.22 12H9.5l.5-1 2 4.5 2-7 1.5 3.5h5.27"/>');
  const CHANNELS = ["mail", "whatsapp", "imessage", "wechat"], FOLLOW = ["waiting", "calendar", "reminders", "cost"];
  // The model's colour emoji would outshout the monochrome report; the source view keeps them.
  const tone = (h) => cjk(h).replace(/✅/g, '<span class="hb-tick">✓</span>').replace(/⚠️?/g, '<span class="hb-warn">⚠\uFE0E</span>');
  const inline = (s) => tone(md(s).replace(/^<p>/, "").replace(/<\/p>$/, ""));
  const clock = (iso) => iso.slice(11, 16);
  const stamp = (iso) => { const d = new Date(iso.slice(0, 10) + "T12:00:00"); return `${d.getMonth() + 1}/${d.getDate()} ${WD[d.getDay()]}`; };
  const quietLine = (s) => !s.items.length && new RegExp(`^(${window.t("ui.pat.hbQuiet")})`).test(s.body);

  function items(list) {
    return `<ul class="hb-items">${list.map((i) => `<li>${i.lead ? `<b>${inline(i.lead)}</b>` : ""}<span>${inline(i.text)}</span></li>`).join("")}</ul>`;
  }

  function card(s, order) {
    return `<article class="card hb-card ${s.kind}${quietLine(s) ? " calm" : ""}"${order === undefined ? "" : ` style="order:${order}"`}><h3>${ICON[s.kind] || ICON.other}<span>${cjk(esc(s.title))}</span></h3>
      ${s.note ? `<p class="hb-note">${cjk(esc(s.note))}</p>` : ""}${s.body ? `<div class="hb-body">${tone(md(s.body))}</div>` : ""}${s.items.length ? items(s.items) : ""}</article>`;
  }

  function stepCard(c) {
    return `<article class="card hb-card step"><h3>${ICON[c.name] || ICON.other}<span>${esc(c.label)}</span><time>${clock(c.at)}</time></h3>
      ${c.todos.length ? items(c.todos) : ""}${c.lead.map((b) => `<div class="hb-body">${tone(md(b))}</div>`).join("")}
      ${c.detail.length ? `<details class="hb-more"><summary>${t("ui.heartbeat.log")}</summary><div class="hb-body">${c.detail.map((b) => tone(md(b))).join("")}</div></details>` : ""}</article>`;
  }

  // Each card goes to the shorter column, estimated from its text; source order is kept for the phone's single column.
  function columns(list) {
    const cols = [[], []], load = [0, 0];
    list.forEach((s, i) => {
      const c = load[1] < load[0] ? 1 : 0;
      cols[c].push(card(s, i));
      load[c] += 90 + s.body.length + s.items.reduce((n, x) => n + 40 + x.text.length, 0);
    });
    return list.length ? cols.map((c) => `<div class="hb-col">${c.join("")}</div>`).join("") : "";
  }

  function group(title, html, cls = "") {
    return html ? `<h2 class="section-title">${title}</h2><div class="hb-group ${cls}">${html}</div>` : "";
  }

  function render() {
    const box = $("#hb"), r = view && view.report;
    if (!box || !view) return;
    const head = (title, sub, word = "") => `<header class="hb-head"><div><div class="hb-eyebrow">${t("ui.heartbeat.latest")}</div><h2>${title}</h2><p>${sub}</p></div>
      <button class="btn ghost small${word ? "" : " icon"}" id="hb-refresh" aria-label="${t("ui.heartbeat.fetchLatest")}" title="${t("ui.heartbeat.fetchLatest")}">${ICON.refresh}${word}</button></header>`;
    // Empty: the page's own icon in a 48 px circle, a title, one line and a filled "Refresh" pill (DESIGN.md 11.9).
    if (!r) {
      box.innerHTML = `<div class="hb-empty"><span class="hb-empty-ic">${PULSE}</span><h2>${t("ui.heartbeat.noReport")}</h2><p role="status">${t("ui.heartbeat.nextAuto", { time: clock(view.next) })}</p>
        <button class="hb-empty-go" id="hb-refresh" aria-label="${t("ui.heartbeat.fetchLatest")}">${t("ui.heartbeat.refresh")}</button></div>`;
      return;
    }
    const of = (kinds) => r.sections.filter((s) => kinds.includes(s.kind));
    const rest = r.sections.filter((s) => ![...CHANNELS, ...FOLLOW, "arrived", "urgent", "alert", "next"].includes(s.kind));
    const k = r.stats, tile = (n, label, hot) => `<div class="card hb-kpi${hot ? " hot" : ""}${!n ? " zero" : ""}"><b>${n ?? "–"}</b><span>${label}</span></div>`;
    const today = r.today ?? r.finished.slice(0, 10) === sgtNow().date, sub = `${today ? "" : stamp(r.finished) + " · "}${t("ui.heartbeat.updatedNext", { at: clock(r.finished), next: clock(view.next) })}`;
    box.innerHTML = head(`${r.when || clock(r.finished)} ${esc(r.title)}`, sub)
      + (r.stale ? `<p class="hb-stale">${t("ui.heartbeat.stale")}</p>` : "")
      + `<ul class="hb-run">${r.steps.map((s) => `<li class="${s.state}" title="${s.state === "skipped" ? t("ui.heartbeat.skipped") : s.state === "error" ? t("ui.heartbeat.stepError") : t("ui.heartbeat.ran")}"><i></i>${esc(s.label)}${s.state === "error" ? `<em>${t("ui.heartbeat.error")}</em>` : ""}</li>`).join("")}</ul>`
      + `<div class="hb-kpis">${tile(k.urgent, t("ui.heartbeat.kpiUrgent"), k.urgent > 0)}${tile(k.todos, t("ui.heartbeat.kpiTodos"))}${tile(k.reminders, t("ui.heartbeat.kpiReminders"))}${tile(k.mail, t("ui.heartbeat.kpiMail"))}</div>`
      + of(["next"]).map((s) => `<aside class="hb-next"><span>${t("ui.heartbeat.next")}</span><div>${cjk(md(s.body))}${s.items.length ? items(s.items) : ""}</div></aside>`).join("")
      + group(t("ui.heartbeat.gNeeds"), of(["arrived"]).concat(of(["urgent"])).map((s) => card(s)).join(""))
      + group(t("ui.heartbeat.gChannels"), columns(of(CHANNELS)), "two")
      + group(t("ui.heartbeat.gFollow"), columns([...of(FOLLOW), ...rest]), "two")
      + group(t("ui.heartbeat.gAuto"), r.cards.map(stepCard).join(""))
      + group(t("ui.heartbeat.gSystem"), of(["alert"]).map((s) => card(s)).join(""))
      + (r.source ? `<details class="card hb-source"><summary>${t("ui.heartbeat.source")}</summary><pre>${esc(r.source)}</pre></details>` : "");
  }

  async function load(manual) {
    if (loading) return;
    loading = true;
    const was = view && view.report && view.report.finished, btn = $("#hb-refresh");
    if (!view) $("#hb").innerHTML = `<p class="empty loading">${t("ui.heartbeat.loading")}</p>`;
    if (btn) btn.classList.add("spin");
    try {
      view = await api("/api/heartbeat");
      const open = $$("#hb details").map((d) => d.open);
      render();
      $$("#hb details").forEach((d, i) => { d.open = !!open[i]; });
      if (manual) toast(view.report && view.report.finished === was ? t("ui.heartbeat.alreadyLatest") : t("ui.heartbeat.updatedLatest"));
    } catch (e) {
      if (view) toast(e.message, true); else $("#hb").innerHTML = loadErr(t("ui.heartbeat.loadFailed"), e.message, "heartbeat");
    } finally {
      loading = false;
      const b = $("#hb-refresh");
      if (b) b.classList.remove("spin");
    }
  }

  // Pushed once per new report: an open tab refreshes itself, a closed one reads on the next visit anyway.
  const onNew = () => { if (S.page === "heartbeat") load(); };

  document.addEventListener("DOMContentLoaded", () => {
    const box = document.getElementById("hb");
    if (box) box.addEventListener("click", (e) => { if (e.target.closest("#hb-refresh")) load(true); });
  });
  return { load, onNew };
})();
