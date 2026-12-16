// SPDX-License-Identifier: MIT
// Heartbeat tab: the newest heartbeat round as a report of separate cards, from GET /api/heartbeat (core/hb_report.py).
// No polling: read on opening the tab and on the refresh button; a new round arrives as one SSE event (app.js).
// Uses app.js globals at call time: $, esc, api, toast, md, cjk, S, WD.
"use strict";

const Heartbeat = (() => {
  let view = null, loading = false;
  const ICON = {
    arrived: Icon("done"),
    urgent: Icon("clock"),
    alert: Icon("alert"),
    mail: Icon("mail"),
    whatsapp: Icon("chat"),
    imessage: Icon("sms"),
    wechat: Icon("wechat"),
    waiting: Icon("target"),
    calendar: Icon("plan"),
    reminders: Icon("bell"),
    cost: Icon("money"),
    other: Icon("file"),
    "job-radar": Icon("radar"),
    "timeline-plan": Icon("list"),
    refresh: Icon("refresh"),
  };
  const MARK = Icon("back");
  const CHANNELS = ["mail", "whatsapp", "imessage", "wechat"], FOLLOW = ["waiting", "calendar", "reminders", "cost"];
  const tone = (h) => Icon.marks(cjk(h));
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
      box.innerHTML = `<div class="hb-empty"><span class="hb-empty-ic">${MARK}</span><h2>${t("ui.heartbeat.noReport")}</h2><p role="status">${t("ui.heartbeat.nextAuto", { time: clock(view.next) })}</p>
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
