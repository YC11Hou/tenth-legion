// SPDX-License-Identifier: MIT
// The user's own modules (core/modules.py): their pages beside the app's own (js/pages.js), each in a sandboxed frame that talks
// only to this file, the forms they ask for, and their rows in Settings (js/desk.js). With no module on, only its section in Settings runs, where one is turned on.
// Uses app.js globals at call time: $, esc, api, toast, sheet, closeSheet, loadErr, S, go.
"use strict";

const Modules = (() => {
  const CALM = 8000, OPENING = "jv-module-opening", PAGE = (id) => "m-" + id, root = document.documentElement;
  let rows = [], seen = "", box = null, samples = [], asking = null, failed = false, busy = false, open = null;
  const live = () => rows.filter((m) => m.phase === "on" && m.page);
  const mark = (v) => { try { v ? sessionStorage.setItem(OPENING, v) : sessionStorage.removeItem(OPENING); } catch { /* private storage */ } };
  const marked = () => { try { return sessionStorage.getItem(OPENING); } catch { return null; } };

  // ---- which pages there are ----
  function take(list) {
    rows = list || [];
    const on = live();
    Pages.extend(on.map((m) => ({ page: PAGE(m.id), name: m.name, icon: m.icon, entry: m.entry })));
    const keep = new Set(on.map((m) => "page-" + PAGE(m.id)));
    for (const s of [...document.querySelectorAll(".module-page")]) if (!keep.has(s.id)) s.remove();
    for (const m of on) if (!document.getElementById("page-" + PAGE(m.id))) {
      const s = document.createElement("section");
      s.id = "page-" + PAGE(m.id); s.className = "page module-page"; s.hidden = true;
      $("main").append(s);
    }
    if (open && !keep.has("page-" + PAGE(open.id))) open = null;
  }
  function boot(list, s) { if (list) take(list); seen = s || ""; }
  // The event stream names a new state of the modules (turned on in chat, on another device): read them again.
  // SEEN is the state the rows on screen came with, so a change missed while loading or a read that failed is caught up by the next event.
  function stamp(s) { if ((s || "") !== seen) refresh(); }
  async function refresh() {
    try { settle(await api("/api/modules")); failed = false; } catch { failed = true; }
    paint();
  }
  function settle(r) {
    const was = JSON.stringify(live().map((m) => [m.id, m.name, m.pin]));
    samples = r.samples || []; seen = r.mods || "";
    take(r.items);
    if (JSON.stringify(live().map((m) => [m.id, m.name, m.pin])) === was) return;
    const here = S.page && S.page.startsWith("m-");
    if (here && !Pages.of(S.page)) go("today");
    else if (S.page) { if (here) open = null; TabBar.select(S.page); show(S.page); }
  }

  // ---- one module's page ----
  const part = (id) => document.getElementById("page-" + PAGE(id));
  const oops = (id, why, again = "ui.app.retry") => { const el = part(id); if (!el) return;
    el.innerHTML = `<div class="load-err" role="alert"><b>${t("ui.modules.failed")}</b><span>${esc(why)}</span><button type="button" class="btn ghost" data-again>${t(again)}</button></div>`;
    el.querySelector("[data-again]").onclick = () => { mark(""); load(id); }; };
  function show(page) {
    if (!page.startsWith("m-")) { if (open) close(); return; }
    const id = page.slice(2);
    if (open && open.id === id) return;
    if (open) close();
    if (marked() === id) return oops(id, t("ui.modules.stuck"), "ui.modules.openAnyway");
    load(id);
  }
  // A page left behind is taken down: it can neither use the Mac nor hold anything open in the background.
  function close() { clearTimeout(open.timer); const el = part(open.id); if (el) el.innerHTML = ""; open = null; mark(""); }
  async function load(id) {
    if (open) clearTimeout(open.timer);
    const me = open = { id, frame: null, timer: 0, bad: "" };
    part(id).innerHTML = `<p class="empty loading">${t("ui.modules.loading")}</p>`;
    try { me.got = await api(`/api/modules/${id}`); } catch (e) { if (open === me) oops(id, e.message); return; }
    if (open === me) draw(me);
  }
  function draw(me) {
    const el = part(me.id), { module: m, setup, data, html } = me.got;
    if (setup.length && !data.ready && !me.got.own_start) {
      el.innerHTML = `<form class="card mo-first" novalidate><h2>${esc(m.name)}</h2><p class="muted">${m.note ? esc(m.note) + " " : ""}${t("ui.modules.setupNote")}</p>${fieldsHtml(setup, {})}
        <p class="mo-err" role="alert" hidden></p><button class="btn primary">${t("ui.modules.save")}</button></form>`;
      wire(el.querySelector("form"), setup, async (item) => { me.got.data = await api(`/api/modules/${me.id}`, { ops: [{ op: "setup", item }] }); if (open === me) draw(me); });
      return;
    }
    if (!html) { el.innerHTML = `<div class="card mo-first"><h2>${esc(m.name)}</h2><p class="muted">${esc(m.note)}</p><button type="button" class="btn">${t("ui.desk.settings")}</button></div>`;
      el.querySelector("button").onclick = () => askSetup(me); return; }
    fence();
    el.innerHTML = `<p class="mo-bad" role="alert" hidden></p>`;
    trouble(me);
    const f = me.frame = document.createElement("iframe");
    f.className = "mo-frame"; f.title = m.name; f.setAttribute("sandbox", "allow-scripts"); f.referrerPolicy = "no-referrer";
    const look = looks(), sprite = document.querySelector("body > svg[hidden]").outerHTML;
    f.srcdoc = `<!doctype html><html lang="${I18N.lang}" data-form="${look.form}"${look.theme ? ` data-theme="${look.theme}"` : ""}><head>` + html.replace("<body>", () => "<body>" + sprite);
    let loads = 0;
    f.onload = () => { if (++loads > 1 && open === me) { report(me, t("ui.modules.left")); oops(me.id, t("ui.modules.left")); open = { id: me.id }; } };
    mark(me.id);
    me.timer = setTimeout(() => { if (open === me) { report(me, t("ui.modules.silent")); oops(me.id, t("ui.modules.silent")); } mark(""); }, CALM);
    el.append(f);
  }
  const looks = () => ({ form: root.dataset.form || "desktop", theme: root.dataset.theme || "" });
  // No frame of this page may go to another site from now on, so a module cannot carry its data out by moving its own frame.
  let fenced = false;
  function fence() {
    if (fenced) return;
    fenced = true;
    const c = document.createElement("meta");
    c.httpEquiv = "Content-Security-Policy"; c.content = "frame-src 'self'";
    document.head.append(c);
  }
  function report(me, why) {
    if (me.bad === why) return;
    me.bad = why;
    api(`/api/modules/${me.id}`, { problem: why }).catch(() => {});
  }

  // ---- what the frame may ask for ----
  const DO = {
    ready(me) {
      clearTimeout(me.timer); mark("");
      const { module: m, texts, data } = me.got;
      me.frame.contentWindow.postMessage({ jvModule: 1, init: { id: m.id, name: m.name, lang: I18N.lang, texts, data } }, "*");
      setTimeout(() => { if (open === me && !me.bad && m.why) api(`/api/modules/${me.id}`, { problem: "" }).catch(() => {}); }, 1500);
    },
    height(me, h) { me.frame.style.height = `${Math.min(Math.max(+h || 0, 40), 60000)}px`; },
    error(me, why) {
      const p = part(me.id).querySelector(".mo-bad");
      p.hidden = false; p.textContent = t("ui.modules.pageError", { why: String(why).slice(0, 300) });
      report(me, String(why).slice(0, 300));
    },
    async write(me, ops) { me.got.data = await api(`/api/modules/${me.id}`, { ops }); push(me); return me.got.data; },
    async act(me, o) { me.got.data = await api(`/api/modules/${me.id}`, { act: o.name, args: o.args || {} }); push(me); return me.got.data; },
    toast(me, text) { toast(String(text).slice(0, 200)); },
    setup: (me) => askSetup(me),
    ask: (me, o) => ask(me, { ...o, fields: Array.isArray(o.fields) ? o.fields.slice(0, 60) : [] }, async (v) => v),
    form(me, o) {
      const all = me.got.fields[o.list], item = o.item || {}, only = o.only;
      if (!all) throw new Error(`no list ${o.list}`);
      const fields = all.filter((f) => !only || only.includes(f.key));
      const blank = item.id ? Object.fromEntries(fields.map((f) => [f.key, null])) : {};
      return ask(me, { ...o, fields, values: item }, (v) => DO.write(me, [{ op: item.id ? "change" : "add", list: o.list, id: item.id, item: { ...blank, ...v, ...o.with } }]).then(() => v));
    },
  };
  const push = (me) => { trouble(me); me.frame?.contentWindow?.postMessage({ jvModule: 1, data: me.got.data }, "*"); };
  // What the module's own program could not work out stands above its page until it can again.
  function trouble(me) {
    const p = part(me.id)?.querySelector(".mo-bad"), why = me.got.data.trouble;
    if (!p || (!why && !me.trouble)) return;
    me.trouble = !!why; p.hidden = !why; p.textContent = why || "";
  }
  // The Timeline changed: a page that reads it gets its data again.
  async function timeline() {
    const me = open;
    if (!me?.frame || !me.got?.module.permissions.some((p) => p.key === "timeline")) return;
    try { const data = await api(`/api/modules/${me.id}?data=1`); if (open === me) { me.got.data = data; push(me); } } catch { /* the next change reads it again */ }
  }
  const askSetup = (me) => ask(me, { title: me.got.module.name, fields: me.got.setup, values: me.got.data.setup || {} },
    async (item) => { me.got.data = await api(`/api/modules/${me.id}`, { ops: [{ op: "setup", item }] }); push(me); return item; });
  addEventListener("message", async (e) => {
    const me = open, m = e.data;
    if (!me || !me.frame || e.source !== me.frame.contentWindow || !m || m.jvModule !== 1 || !Object.prototype.hasOwnProperty.call(DO, m.op)) return;
    const back = (x) => { if (m.n && open === me) me.frame.contentWindow.postMessage({ jvModule: 1, re: m.n, ...x }, "*"); };
    try { back({ value: await DO[m.op](me, m.args ?? {}) }); } catch (err) { back({ error: err.message || "error" }); if (["write", "act"].includes(m.op)) toast(err.message, true); }
  });
  new MutationObserver(() => open?.frame?.contentWindow?.postMessage({ jvModule: 1, look: looks() }, "*")).observe(root, { attributes: true, attributeFilter: ["data-theme", "data-form"] });

  // ---- forms: one renderer for setup questions and for what a page asks ----
  const seg = (f, opts, v) => `<div class="dk-seg mo-seg" role="radiogroup" data-key="${esc(f.key)}" aria-label="${esc(f.label)}">${opts.map(([o, l]) =>
    `<button type="button" role="radio" aria-checked="${v === o}" data-v="${esc(o)}">${esc(l)}</button>`).join("")}</div>`;
  function control(f, v) {
    const val = v === undefined || v === null ? "" : String(v), at = `data-key="${esc(f.key)}" aria-label="${esc(f.label || f.key)}"`;
    if (f.type === "yesno") return seg(f, [["true", t("ui.modules.yes")], ["false", t("ui.modules.no")]], val);
    if (f.type === "choice") {
      const opts = (f.options || []).map((o) => (typeof o === "string" ? [o, o] : [String(o.value), String(o.label)]));
      return opts.length <= 4 && opts.reduce((s, o) => s + o[1].length, 0) < 36 ? seg(f, opts, val)
        : `<span class="sel"><select ${at}><option value="">${t("ui.modules.choose")}</option>${opts.map(([o, l]) => `<option value="${esc(o)}"${o === val ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></span>`;
    }
    if (f.type === "long") return `<textarea rows="3" ${at}>${esc(val)}</textarea>`;
    const kind = f.type === "date" ? 'type="date"' : f.type === "whole" ? 'inputmode="numeric"' : f.type === "number" ? 'inputmode="decimal"' : "";
    return `<input ${kind} autocomplete="off" ${at} value="${esc(val)}">`;
  }
  const fieldsHtml = (fields, values) => fields.map((f) => `<div class="mo-field" data-field="${esc(f.key)}"><b>${esc(f.label || f.key)}</b>${control(f, values[f.key])}${f.hint ? `<small>${esc(f.hint)}</small>` : ""}</div>`).join("");
  // SAVE gets the answers as typed; what the Mac refuses stays in the form, said in words.
  function wire(form, fields, save) {
    const get = (k) => { const c = [...form.querySelectorAll("[data-key]")].find((x) => x.dataset.key === k);
      return !c ? "" : c.matches(".mo-seg") ? c.querySelector('[aria-checked="true"]')?.dataset.v || "" : c.value.trim(); };
    const shown = (f) => !f.when || (shown(fields.find((x) => x.key === f.when.field) || {}) && [].concat(f.when.is).map(String).includes(get(f.when.field)));
    const sync = () => fields.forEach((f) => { [...form.querySelectorAll(".mo-field")].find((x) => x.dataset.field === f.key).hidden = !shown(f); });
    form.addEventListener("click", (e) => { const b = e.target.closest(".mo-seg button"); if (!b) return;
      b.parentElement.querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b))); sync(); });
    form.addEventListener("input", sync);
    sync();
    form.onsubmit = async (e) => {
      e.preventDefault();
      const err = form.querySelector(".mo-err"), go_ = form.querySelector("button.primary"), out = {};
      for (const f of fields) if (shown(f) && get(f.key) !== "") out[f.key] = get(f.key);
      const missing = fields.filter((f) => f.required && shown(f) && !(f.key in out)).map((f) => f.label.replace(/[?\uFF1F]$/, ""));
      go_.disabled = true; err.hidden = true;
      try { if (missing.length) throw new Error(t("ui.modules.missing", { labels: missing.join(", ") })); await save(out); }
      catch (x) { err.textContent = x.message; err.hidden = false; }
      go_.disabled = false;
    };
  }
  // The app's sheet with a module's questions; resolves to the answers, or null when it is closed.
  function ask(me, o, save) {
    return new Promise((done) => {
      let over = false;
      const end = (v) => { if (!over) { over = true; watch.disconnect(); done(v); } };
      sheet(`<h3>${esc(o.title || me.got.module.name)}</h3><form class="mo-form" novalidate>${o.text ? `<p class="muted">${esc(o.text)}</p>` : ""}${fieldsHtml(o.fields, o.values || {})}<p class="mo-err" role="alert" hidden></p>
        <div class="two"><button type="button" class="btn" data-no>${t("ui.modules.cancel")}</button><button class="btn primary">${esc(o.button || t(o.fields.length ? "ui.modules.save" : "ui.modules.ok"))}</button></div></form>`);   // cancel left, the action right, as every dialog (M0003, 12/18)
      const form = $("#sheet-body .mo-form"), watch = new MutationObserver(() => { if ($("#sheet").hidden || !form.isConnected) end(null); });
      watch.observe($("#sheet"), { attributes: true, attributeFilter: ["hidden"] }); watch.observe($("#sheet-body"), { childList: true });
      form.querySelector("[data-no]").onclick = closeSheet;
      wire(form, o.fields, async (v) => { const r = await save(v); end(r); closeSheet(); });
    });
  }

  // ---- settings ----
  const perms = (m) => (m.permissions.length ? `<small>${t("ui.modules.may")}</small><ol>${m.permissions.map((p) => `<li>${esc(p.text)}</li>`).join("")}</ol>` : `<small>${t("ui.modules.mayNothing")}</small>`);
  // One control at a time (a switch above Cancel / Open did the same thing twice): the switch, or while it asks
  // what the module may do, only Cancel and Open.
  function row(m, i) {
    const state = m.sample ? "sample" : m.phase, on = m.phase === "on";
    const move = (d, at) => `<button type="button" class="mo-move ${d}" data-move="${d}" aria-label="${t("ui.modules." + d)}" title="${t("ui.modules." + d)}"${at ? " disabled" : ""}>${Icon("down")}</button>`;
    return `<div class="dk-set mo-row" data-id="${esc(m.id)}" data-phase="${state}"><div class="mo-what"><b>${Icon(m.icon)}<span>${esc(m.name)}</span></b>${m.note ? `<small>${esc(m.note)}</small>` : ""}
        <small class="mo-state" role="status"><i></i><span>${t("ui.modules." + state)}${m.why ? ` · ${esc(m.why)}` : ""}</span></small></div>
      ${m.sample || asking === m.id ? "" : move("up", i === 0) + move("down", i === rows.length - 1)}
      ${asking === m.id ? "" : `<button type="button" class="dk-switch" role="switch" aria-checked="${on}" aria-label="${esc(m.name)}"${m.phase === "broken" || busy ? " disabled" : ""}><i></i></button>`}
      ${asking === m.id ? `<div class="mo-ask">${perms(m)}<div class="mo-keys"><button type="button" class="dk-pill dk-go" data-cancel>${t("ui.modules.cancel")}</button><button type="button" class="dk-pill dk-go mo-yes" data-yes>${t("ui.modules.turnOn")}</button></div></div>` : ""}</div>`;
  }
  function paint() {
    if (!box || !box.isConnected) return;
    box.innerHTML = failed ? `<div class="dk-set"><div><small>${t("ui.modules.reread")}</small></div></div>` : rows.map(row).join("") + samples.map(row).join("");
  }
  async function change(b) {
    busy = true; paint();
    try { settle(await api("/api/modules", b)); asking = null; } catch (e) { toast(e.message, true, 6000); await refresh(); }
    busy = false; paint();
  }
  function mount(el) {
    box = el;
    if (!el) { asking = null; return; }
    paint();
    refresh();
    el.addEventListener("click", (e) => {
      const b = e.target.closest("button"), id = b?.closest(".mo-row")?.dataset.id, m = [...rows, ...samples].find((x) => x.id === id);
      if (!m) return;
      e.stopPropagation();
      if (b.dataset.move) {
        const ids = rows.map((x) => x.id), i = ids.indexOf(id), j = i + (b.dataset.move === "up" ? -1 : 1);
        [ids[i], ids[j]] = [ids[j], ids[i]];
        change({ op: "order", ids });
      } else if ("yes" in b.dataset) change({ op: "enable", id, pin: m.pin });
      else if ("cancel" in b.dataset) { asking = null; paint(); }
      else if (m.phase === "on") change({ op: "disable", id });
      else { asking = asking === id ? null : id; paint(); }
    });
  }
  return { boot, stamp, show, mount, timeline };
})();
