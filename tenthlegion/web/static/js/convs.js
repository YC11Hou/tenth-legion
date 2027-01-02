// SPDX-License-Identifier: MIT
/* Conversations: the Recent list for the phone drawer and the desktop sidebar, the View all panel (search, archive),
 row menus and the rename / delete dialogs. The only global is Convs; app.js wires it through init / mount / refresh. */
const Convs = (() => {
  "use strict";
  const HOME = "home", KEY = "jv.conv", SEEN_KEY = "jv.conv.seen", API = "/api/conversations";
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode: memory only */ } },
  };
  const ICON = {
    chev: Icon("right", "cv-ic"),
    x: Icon("close", "cv-ic"),
    search: Icon("search", "cv-ic"),
    more: Icon("more", "cv-ic"),
    pen: Icon("rename", "cv-ic"),
    trash: Icon("trash", "cv-ic"),
    archive: Icon("archive", "cv-ic"),
    plus: Icon("plus", "cv-ic"),
  };
  const BUCKETS = [t("ui.convs.today"), t("ui.convs.yesterday"), t("ui.convs.last7Days"), t("ui.convs.older")];
  const WEEK = [t("ui.convs.sun"), t("ui.convs.mon"), t("ui.convs.tue"), t("ui.convs.wed"), t("ui.convs.thu"), t("ui.convs.fri"), t("ui.convs.sat")];

  let cur = store.get(KEY) || HOME, navigation = 0;
  let items = [], ais = [];
  let loaded = false;
  let hooks = {};
  const mounts = [];
  const unread = new Set();
  let seen = {};
  try { seen = JSON.parse(store.get(SEEN_KEY) || "{}") || {}; } catch { seen = {}; }
  let timer = 0, pending = null, settle = null;
  let panel = null, menu = null;
  const layers = [];

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const enc = encodeURIComponent;
  const formNow = () => document.documentElement.dataset.form || (matchMedia("(max-width: 600px)").matches ? "phone" : "desktop");
  const titleOf = (it) => (it && it.id === HOME && (it.title || "AI Legion") === "AI Legion" ? t("ui.app.name") : (it && it.title) || t("ui.convs.newChatTitle"));
  const fail = (e) => { const m = (e && e.message) || String(e); if (typeof toast === "function") toast(m, true); else console.warn("[convs]", m); };
  const buzz = (k) => { try { hooks.buzz && hooks.buzz(k); } catch { /* optional */ } };

  // Server stamps are naive, on the record clock (js/clock.js); shown in the viewer's own zone.
  function when(ts) {
    if (!ts) return null;
    const d = new Date(Clock.parse(ts));
    return isNaN(d) ? null : d;
  }
  const dayOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  function bucket(d) {
    if (!d) return 3;
    const n = Math.round((dayOf(new Date()) - dayOf(d)) / 864e5);
    return n <= 0 ? 0 : n === 1 ? 1 : n < 7 ? 2 : 3;
  }
  function rel(d) {
    if (!d) return "";
    const b = bucket(d), now = new Date(), p = (n) => String(n).padStart(2, "0");
    if (b === 0) return `${p(d.getHours())}:${p(d.getMinutes())}`;
    if (b === 1) return t("ui.convs.yesterday");
    if (b === 2) return WEEK[d.getDay()];
    return d.getFullYear() === now.getFullYear() ? t("ui.convs.monthDay", { m: d.getMonth() + 1, d: d.getDate() }) : `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
  }

  // A read still in flight when the page goes (reload, TenthLegionHeal) is aborted: WebKit reports a cut fetch as a page error.
  const leaving = new AbortController();
  addEventListener("pagehide", () => leaving.abort());
  async function call(path, method = "GET", body) {
    const opt = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
    if (method === "GET") opt.signal = leaving.signal;
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    let j = {};
    try { j = await r.json(); } catch { /* empty body */ }
    if (!r.ok || (j && j.error)) throw new Error((j && j.error) || t("ui.convs.requestFailed", { status: r.status }));
    return j || {};
  }

  // Home first, then newest activity first (the server's order, kept for local edits).
  function order(list) {
    return list.slice().sort((a, b) => (a.id === HOME ? -1 : b.id === HOME ? 1 : String(b.last_active || b.created || "").localeCompare(String(a.last_active || a.created || ""))));
  }
  const find = (id) => items.find((x) => x.id === id) || (panel && panel.arch.find((x) => x.id === id)) || null;
  const live = () => items.filter((x) => !x.archived_at);

  function saveSeen() { store.set(SEEN_KEY, JSON.stringify(seen)); }
  function noteSeen() {
    let dirty = false;
    for (const it of items) {
      const was = seen[it.id];
      if (it.id === cur || was === undefined) {
        if (was !== it.last_active) { seen[it.id] = it.last_active || ""; dirty = true; }
        if (it.id === cur) unread.delete(it.id);
      } else if (it.last_active && it.last_active > was) unread.add(it.id);
    }
    if (dirty) saveSeen();
  }

  function refresh() {
    if (!pending) pending = new Promise((res) => { settle = res; });
    const p = pending;
    clearTimeout(timer);
    timer = setTimeout(load, 250);
    return p;
  }
  async function load() {
    const done = settle, requested = cur;
    pending = null; settle = null;
    try {
      const j = await call(`${API}?keep=${enc(requested)}`);
      // The server omits empty chats except the requested one. An older response cannot decide
      // that the newly selected chat disappeared. Keep local unsent chats reachable in Recent.
      if (cur !== requested) { if (done) done(items.slice()); return; }
      const rows = Array.isArray(j.items) ? j.items : [];
      ais = Array.isArray(j.ais) ? j.ais : [];
      const listed = new Set(rows.map((it) => it.id));
      const local = items.filter((it) => it.id !== cur && !it.n && !it.archived_at && !listed.has(it.id) && hooks.hasDraft?.(it.id));
      items = order(rows.concat(local));
      if (!loaded) tellKept(rows);
      loaded = true;
      noteSeen();
      paint();
      if (panel) paintPanel();
      changed();
      if (cur !== HOME && !items.some((x) => x.id === cur)) gone(cur);
    } catch (e) {
      // The list API is out of reach (old service, network, restart): the main chat still shows, never an empty Recent.
      console.warn("[convs] list:", e.message);
      if (!items.some((x) => x.id === HOME)) { items = order([{ id: HOME, title: "AI Legion" }, ...items]); paint(); changed(); }
      clearTimeout(timer); timer = setTimeout(load, 15000);
    }
    if (done) done(items.slice());
  }

  // Once a page: the iPhone app drops the files of conversations deleted on another device.
  async function tellKept(rows) {
    if (!Native.can("files")) return;
    try {
      const j = await call(`${API}?archived=1`);
      Native.post({ files: { keep: [HOME, ...rows, ...(j.items || [])].map((x) => x.id || x) } });
    } catch { /* the next page load tells it */ }
  }

  const changed = () => { try { document.dispatchEvent(new CustomEvent("convs:change")); } catch { /* old engines */ } };
  // The current conversation vanished from the live list (e.g. deleted on another device): stay only if it is archived.
  async function gone(id) {
    const request = navigation;
    try {
      const j = await call(`${API}?archived=1`);
      if (navigation === request && cur === id && !(j.items || []).some((x) => x.id === id && x.archived_at)) open(HOME);
    } catch (e) { console.warn("[convs] check:", e.message); }
  }

  // ---- the Recent list (phone drawer / desktop sidebar) ----
  function rowHtml(it, form, opts = {}) {
    const on = it.id === cur, home = it.id === HOME, title = titleOf(it);
    const isUnread = !on && unread.has(it.id);
    let trail = "", say = title;
    if (home) say += t("ui.convs.sayHome");
    if (opts.time) trail = `<span class="cv-time">${esc(rel(when(opts.arch ? it.archived_at : it.last_active)))}</span>`;
    else if (it.busy) { trail = '<i class="cv-busy" aria-hidden="true"></i>'; say += t("ui.convs.sayBusy"); }
    else if (isUnread) { trail = '<i class="cv-dot" aria-hidden="true"></i>'; say += t("ui.convs.sayUnread"); }
    const tag = home && !opts.arch ? `<span class="cv-tag">${t("ui.convs.mainTag")}</span>` : "";
    const more = form === "desktop" && !opts.arch ? `<button type="button" class="cv-more" aria-label="${esc(t("ui.convs.moreFor", { title }))}" aria-haspopup="menu">${ICON.more}</button>` : "";
    const acts = opts.arch ? `<span class="cv-iacts"><button type="button" class="cv-ibtn" data-act="restore">${t("ui.convs.restore")}</button><button type="button" class="cv-ibtn bad" data-act="purge">${t("ui.convs.purge")}</button></span>` : "";
    return `<div class="cv-item${on ? " on" : ""}${opts.arch ? " cv-arch" : ""}" role="listitem">`
      + `<button type="button" class="cv-row" data-id="${esc(it.id)}"${on ? ' aria-current="true"' : ""} aria-label="${esc(say)}">`
      + `<span class="cv-t">${esc(title)}</span>${tag}${trail}</button>${more}${acts}</div>`;
  }
  function render(m) {
    if (!loaded && !items.length) { m.el.innerHTML = ""; return; }   // the fallback home row (load) shows before the list
    const list = live();
    const shown = list.slice(0, m.limit);
    if (!shown.some((x) => x.id === cur)) { const c = list.find((x) => x.id === cur); if (c) shown.push(c); }
    m.el.innerHTML = `<div class="cv-label" id="${m.lid}">${t("ui.convs.recent")}</div>`
      + `<div class="cv-group" role="list" aria-labelledby="${m.lid}">${shown.map((it) => rowHtml(it, m.form)).join("")}</div>`
      + `<button type="button" class="cv-all"><span>${t("ui.convs.viewAll")}</span>${ICON.chev}</button>`;
    if (menu && menu.id) { const r = m.el.querySelector(`.cv-row[data-id="${CSS.escape(menu.id)}"]`); if (r) r.parentElement.classList.add("menu-open"); }
  }
  function paint() { for (const m of mounts) if (m.el.isConnected) render(m); }

  function mount(el, opt = {}) {
    if (!el) return;
    const form = opt.form === "phone" ? "phone" : "desktop";
    const limit = opt.limit || (form === "phone" ? 8 : 30);
    let m = mounts.find((x) => x.el === el);
    if (m) { m.form = form; m.limit = limit; }
    else {
      m = { el, form, limit, lid: `cv-l${mounts.length + 1}` };
      mounts.push(m);
      el.addEventListener("click", (e) => {
        if (e.target.closest(".cv-all")) { openAll(); return; }
        const mo = e.target.closest(".cv-more");
        if (mo) { const id = mo.parentElement.querySelector(".cv-row").dataset.id; const r = mo.getBoundingClientRect(); rowMenu(id, "desktop", { x: r.left, y: r.bottom + 4, btn: mo }); return; }
        const row = e.target.closest(".cv-row[data-id]");
        if (row) open(row.dataset.id);
      });
      bindPress(el, () => m.form);
    }
    el.classList.add("cv-list", form === "phone" ? "cv-phone" : "cv-desk");
    el.classList.remove(form === "phone" ? "cv-desk" : "cv-phone");
    render(m);
  }

  // Long press (touch) and right-click both open the row menu; the click a long press leaves behind is swallowed.
  function bindPress(root, formOf) {
    let t = 0, sx = 0, sy = 0, fired = null, firedAt = 0;
    const stop = () => clearTimeout(t);
    root.addEventListener("pointerdown", (e) => {
      const row = e.target.closest(".cv-row[data-id]");
      if (!row || e.pointerType === "mouse" || row.closest(".cv-arch")) return;
      sx = e.clientX; sy = e.clientY; stop();
      t = setTimeout(() => {
        fired = row; firedAt = Date.now(); buzz("medium");
        const r = row.getBoundingClientRect();
        rowMenu(row.dataset.id, formOf(), { x: Math.min(sx, r.right - 8), y: r.bottom + 4 });
      }, 500);
    });
    root.addEventListener("pointermove", (e) => { if (Math.hypot(e.clientX - sx, e.clientY - sy) > 10) stop(); });
    for (const ev of ["pointerup", "pointercancel", "pointerleave"]) root.addEventListener(ev, stop);
    root.addEventListener("scroll", stop, { capture: true, passive: true });
    root.addEventListener("click", (e) => {
      if (fired && Date.now() - firedAt < 1500 && e.target.closest(".cv-row") === fired) { e.preventDefault(); e.stopImmediatePropagation(); }
      fired = null;
    }, true);
    root.addEventListener("contextmenu", (e) => {
      const row = e.target.closest(".cv-row[data-id]");
      if (!row || row.closest(".cv-arch")) return;
      e.preventDefault();
      if (Date.now() - firedAt < 1500) return;
      const r = row.getBoundingClientRect(), kb = !e.clientX && !e.clientY;
      rowMenu(row.dataset.id, formOf(), kb ? { x: r.left + 12, y: r.bottom + 4 } : { x: e.clientX, y: e.clientY });
    });
  }

  // ---- overlay plumbing: Esc closes the top layer, focus returns where it was ----
  function onKey(e) {
    if (e.key !== "Escape" || !layers.length) return;
    e.preventDefault(); e.stopPropagation();
    layers[layers.length - 1]();
  }
  function pushLayer(close) {
    if (!layers.length) document.addEventListener("keydown", onKey, true);
    layers.push(close);
    return () => {
      const i = layers.indexOf(close);
      if (i >= 0) layers.splice(i, 1);
      if (!layers.length) document.removeEventListener("keydown", onKey, true);
    };
  }
  function overlay(cls, html) {
    const el = document.createElement("div");
    el.className = cls;
    el.innerHTML = html;
    document.body.appendChild(el);
    return el;
  }
  function leave(el, then) {
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.classList.add("cv-out");
    setTimeout(() => { el.remove(); if (then) then(); }, reduce ? 0 : 160);
  }

  // ---- row menu: popover (desktop) or iOS action sheet (phone) ----
  function rowMenu(id, form, at) {
    const it = find(id);
    if (!it) return;
    const acts = [{ k: "rename", label: t("ui.convs.rename"), icon: ICON.pen }];
    if (id !== HOME) acts.push({ k: "archive", label: t("ui.convs.archive"), icon: ICON.archive });   // it only moves to "Archived", so it is called that
    const pick = (k) => (k === "rename" ? rename(it) : archive(it));
    if (form === "phone") sheet(it, acts, pick); else popover(id, acts, at, pick);
  }
  function closeMenu() { if (menu) menu.close(); }

  function popover(id, acts, at, pick) {
    closeMenu();
    const back = document.activeElement;
    const el = overlay("cv-pop", acts.map((a) => `<button type="button" role="menuitem" class="cv-mi${a.bad ? " bad" : ""}" data-k="${a.k}">${a.icon}<span>${a.label}</span></button>`).join(""));
    el.setAttribute("role", "menu");
    el.setAttribute("aria-label", t("ui.convs.chatActions"));
    const w = el.offsetWidth, h = el.offsetHeight;
    el.style.left = `${Math.max(8, Math.min(at.x, innerWidth - w - 8))}px`;
    el.style.top = `${at.y + h > innerHeight - 8 ? Math.max(8, at.y - h - (at.btn ? at.btn.offsetHeight + 8 : 0)) : at.y}px`;
    const owners = [...document.querySelectorAll(`.cv-row[data-id="${CSS.escape(id)}"]`)].map((r) => r.parentElement);
    owners.forEach((o) => o.classList.add("menu-open"));
    if (at.btn) at.btn.setAttribute("aria-expanded", "true");
    const outside = (e) => { if (!el.contains(e.target) && e.target !== at.btn && !(at.btn && at.btn.contains(e.target))) close(); };
    const onScroll = (e) => { if (!el.contains(e.target)) close(); };
    let pop = null;
    function close(refocus = true) {
      if (!menu || menu.el !== el) return;
      menu = null; pop();
      document.removeEventListener("pointerdown", outside, true);
      removeEventListener("scroll", onScroll, true);
      removeEventListener("resize", close);
      document.querySelectorAll(".cv-item.menu-open").forEach((o) => o.classList.remove("menu-open"));
      if (at.btn) at.btn.removeAttribute("aria-expanded");
      el.remove();
      if (refocus && back && back.focus && back.isConnected) back.focus({ preventScroll: true });
    }
    pop = pushLayer(close);
    menu = { el, id, close };
    document.addEventListener("pointerdown", outside, true);
    addEventListener("scroll", onScroll, true);
    addEventListener("resize", close);
    el.addEventListener("click", (e) => { const b = e.target.closest(".cv-mi"); if (b) { close(false); pick(b.dataset.k); } });
    el.addEventListener("keydown", (e) => {
      const bs = [...el.querySelectorAll(".cv-mi")], i = bs.indexOf(document.activeElement);
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); bs[(i + (e.key === "ArrowDown" ? 1 : bs.length - 1)) % bs.length].focus(); }
      else if (e.key === "Tab") close();
    });
    el.querySelector(".cv-mi").focus({ preventScroll: true });
  }

  function sheet(it, acts, pick) {
    closeMenu();
    const el = overlay("cv-scrim cv-sheet-scrim",
      `<div class="cv-acts" role="menu" aria-label="${esc(titleOf(it))}"><div class="cv-ag"><div class="cv-ah">${esc(titleOf(it))}</div>`
      + acts.map((a) => `<button type="button" role="menuitem" class="cv-act${a.bad ? " bad" : ""}" data-k="${a.k}">${a.label}</button>`).join("")
      + `</div><div class="cv-ag"><button type="button" class="cv-act cv-cancel" data-k="">${t("ui.convs.cancel")}</button></div></div>`);
    let pop = null;
    function close() { if (!menu || menu.el !== el) return; menu = null; pop(); leave(el); }
    pop = pushLayer(close);
    menu = { el, id: it.id, close };
    el.addEventListener("click", (e) => {
      const b = e.target.closest(".cv-act");
      if (b) { close(); if (b.dataset.k) pick(b.dataset.k); }
      else if (!e.target.closest(".cv-acts")) close();
    });
  }

  // ---- dialogs: rename (input) and confirms ----
  function dialog({ title, body = "", input = null, ok = t("ui.convs.ok"), bad = false }) {
    return new Promise((resolve) => {
      const back = document.activeElement;
      const n = Date.now().toString(36);
      const el = overlay(`cv-scrim cv-center${formNow() === "phone" ? " cv-on-phone" : ""}`,
        `<div class="cv-dlg" role="dialog" aria-modal="true" aria-labelledby="cv-dt-${n}"${body ? ` aria-describedby="cv-db-${n}"` : ""}>`
        + `<h2 class="cv-dt" id="cv-dt-${n}">${esc(title)}</h2>`
        + (body ? `<p class="cv-db" id="cv-db-${n}">${esc(body)}</p>` : "")
        + (input !== null ? `<input class="cv-in" type="text" maxlength="80" autocomplete="off" enterkeyhint="done" aria-label="${esc(title)}" value="${esc(input)}">` : "")
        + `<div class="cv-btns"><button type="button" class="cv-btn" data-v="0">${t("ui.convs.cancel")}</button><button type="button" class="cv-btn ${bad ? "danger" : "primary"}" data-v="1">${esc(ok)}</button></div></div>`);
      const inp = el.querySelector(".cv-in"), okb = el.querySelector('[data-v="1"]');
      let pop = null;
      const sync = () => { if (inp) okb.disabled = !inp.value.trim(); };
      function close(v) {
        pop();
        leave(el);
        if (back && back.focus && back.isConnected) back.focus({ preventScroll: true });
        resolve(v);
      }
      pop = pushLayer(() => close(null));
      el.addEventListener("click", (e) => {
        const b = e.target.closest(".cv-btn");
        if (b) { if (b.dataset.v === "1") { if (inp && !inp.value.trim()) return; close(inp ? inp.value.trim() : true); } else close(null); }
        else if (e.target === el) close(null);
      });
      if (inp) {
        inp.addEventListener("input", sync);
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing && inp.value.trim()) { e.preventDefault(); close(inp.value.trim()); } });
        sync();
        inp.focus({ preventScroll: true });
        inp.select();
      } else el.querySelector('[data-v="0"]').focus({ preventScroll: true });
    });
  }

  function replace(it) {
    if (!it || !it.id) return;
    const i = items.findIndex((x) => x.id === it.id);
    if (it.archived_at) { if (i >= 0) items.splice(i, 1); }
    else if (i >= 0) items[i] = { ...items[i], ...it }; else items.push(it);
    items = order(items);
    if (panel) {
      const k = panel.arch.findIndex((x) => x.id === it.id);
      if (it.archived_at) { if (k >= 0) panel.arch[k] = it; else panel.arch.unshift(it); } else if (k >= 0) panel.arch.splice(k, 1);
    }
  }
  function repaintAll() { paint(); if (panel) paintPanel(); changed(); }

  async function rename(it) {
    const v = await dialog({ title: t("ui.convs.renameTitle"), input: titleOf(it), ok: t("ui.convs.save") });
    if (!v || v === titleOf(it)) return;
    try {
      const j = await call(`${API}/${enc(it.id)}`, "PATCH", { title: v });
      replace(j.item || { ...it, title: v, title_auto: false });
      repaintAll();
      refresh();
    } catch (e) { fail(e); }
  }
  async function archive(it) {
    if (it.id === HOME) return;
    const ok = await dialog({ title: t("ui.convs.archiveTitle"), body: t("ui.convs.archiveBody", { title: titleOf(it) }), ok: t("ui.convs.archive") });
    if (!ok) return;
    try {
      const j = await call(`${API}/${enc(it.id)}`, "PATCH", { archived: true });
      replace(j.item || { ...it, archived_at: new Date().toISOString().slice(0, 19) });
      if (cur === it.id) open(HOME); else repaintAll();
      refresh();
    } catch (e) { fail(e); }
  }
  async function restore(it) {
    try {
      const j = await call(`${API}/${enc(it.id)}`, "PATCH", { archived: false });
      replace(j.item || { ...it, archived_at: null });
      repaintAll();
      refresh();
    } catch (e) { fail(e); }
  }
  async function purge(it) {
    const ok = await dialog({ title: t("ui.convs.purge"), body: t("ui.convs.purgeBody"), ok: t("ui.convs.purge"), bad: true });
    if (!ok) return;
    try {
      await call(`${API}/${enc(it.id)}`, "DELETE");
      Native.post({ files: { forget: it.id } });      // its files kept on the phone go with it (iosapp/FileReader.swift)
      if (typeof Pics !== "undefined") Pics.clear();
      if (panel) panel.arch = panel.arch.filter((x) => x.id !== it.id);
      if (cur === it.id) open(HOME); else repaintAll();
      refresh();
    } catch (e) { fail(e); }
  }

  // ---- switching ----
  // MID: a message to show once its history is in (a search hit), handed to the page's jump hook.
  function open(id, mid) {
    if (!id) return;
    navigation++;
    const prev = cur;
    const it = find(id);
    unread.delete(id);
    if (it) { seen[id] = it.last_active || ""; saveSeen(); }
    cur = id;
    store.set(KEY, id);
    repaintAll();
    if (id !== prev) {
      try { hooks.switched && hooks.switched(id, prev); } catch (e) { console.warn("[convs] switched:", e); }
      refresh();
    }
    if (mid) { try { hooks.jump && hooks.jump(id, mid); } catch (e) { console.warn("[convs] jump:", e); } }
  }
  async function newChat() {
    const request = ++navigation;
    const c = items.find((x) => x.id === cur);
    if (c && c.id !== HOME && !c.n && !c.archived_at && !hooks.hasDraft?.(cur)) return cur;   // already on an empty new chat
    try {
      const j = await call(API, "POST", {});
      const it = j.item;
      if (!it || !it.id) throw new Error(t("ui.convs.newFailed"));
      replace(it);
      if (navigation === request) open(it.id);   // A later selection wins over a slow create.
      else repaintAll();
      return it.id;
    } catch (e) { fail(e); return null; }
  }
  function mark(id) {
    if (id && id !== cur && !unread.has(id)) { unread.add(id); paint(); if (panel) paintPanel(); }
    refresh();
  }

  // ---- View all: phone full-screen sheet / desktop modal ----
  function openAll(opt = {}) {
    if (panel) {
      if (typeof opt.q === "string") { panel.input.value = opt.q; onQuery(); }
      if (opt.focus) panel.input.focus();
      return;
    }
    closeMenu();
    const phone = formNow() === "phone";
    const back = document.activeElement;
    const el = overlay(`cv-scrim cv-pscrim ${phone ? "cv-pphone" : "cv-pdesk"}`,
      `<section class="cv-panel" role="dialog" aria-modal="true" aria-labelledby="cv-ptitle">`
      + `<header class="cv-ph"><h2 id="cv-ptitle">${t("ui.convs.allChats")}</h2><button type="button" class="cv-x" aria-label="${t("ui.convs.close")}">${ICON.x}</button></header>`
      + `<label class="cv-search">${ICON.search}<input type="search" placeholder="${t("ui.convs.searchAll")}" autocomplete="off" autocorrect="off" spellcheck="false" enterkeyhint="search" aria-label="${t("ui.convs.searchAll")}">`
      + `<button type="button" class="cv-clear" aria-label="${t("ui.convs.clear")}" hidden>${ICON.x}</button></label>`
      + `<div class="cv-seg" role="tablist" aria-label="${t("ui.convs.categories")}"><button type="button" role="tab" data-tab="live">${t("ui.convs.chats")}</button><button type="button" role="tab" data-tab="arch">${t("ui.convs.archived")}</button></div>`
      + `<div class="cv-pbody" aria-live="polite"></div></section>`);
    const input = el.querySelector("input"), body = el.querySelector(".cv-pbody");
    Edges.rows(body, ".cv-row, .cv-hit, .cv-glabel");
    panel = { el, input, body, tab: opt.tab === "arch" ? "arch" : "live", q: "", hits: null, arch: [], archLoaded: false, seq: 0, t: 0, phone, form: phone ? "phone" : "desktop" };
    let pop = null;
    panel.close = () => {
      if (!panel || panel.el !== el) return;
      clearTimeout(panel.t);
      closeMenu();
      panel = null; pop();
      leave(el);
      if (back && back.focus && back.isConnected) back.focus({ preventScroll: true });
    };
    pop = pushLayer(panel.close);
    el.querySelector(".cv-x").addEventListener("click", panel.close);
    el.addEventListener("click", (e) => { if (e.target === el) panel.close(); });
    el.querySelector(".cv-seg").addEventListener("click", (e) => {
      const b = e.target.closest("[data-tab]");
      if (b && panel.tab !== b.dataset.tab) { panel.tab = b.dataset.tab; body.scrollTop = 0; paintPanel(); }
    });
    el.querySelector(".cv-clear").addEventListener("click", (e) => { e.preventDefault(); input.value = ""; onQuery(); input.focus(); });
    input.addEventListener("input", onQuery);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) { const f = body.querySelector(".cv-hit, .cv-row"); if (f) { e.preventDefault(); f.click(); } }
    });
    body.addEventListener("click", (e) => {
      const act = e.target.closest(".cv-ibtn");
      if (act) { const it = find(act.closest(".cv-item").querySelector(".cv-row").dataset.id); if (it) (act.dataset.act === "restore" ? restore : purge)(it); return; }
      const mo = e.target.closest(".cv-more");
      if (mo) { const r = mo.getBoundingClientRect(); rowMenu(mo.parentElement.querySelector(".cv-row").dataset.id, "desktop", { x: r.left, y: r.bottom + 4, btn: mo }); return; }
      const hit = e.target.closest(".cv-hit");
      if (hit) { const c = hit.dataset.conv, mid = hit.dataset.mid; panel.close(); open(c, mid); return; }
      const row = e.target.closest(".cv-row[data-id]");
      if (row) { const id = row.dataset.id; panel.close(); open(id); }
    });
    bindPress(body, () => panel ? panel.form : formNow());
    loadArch();
    paintPanel();
    if (typeof opt.q === "string" && opt.q) { input.value = opt.q; onQuery(); }
    if (opt.focus || !phone) input.focus({ preventScroll: true });
  }
  const openSearch = (q) => openAll({ q: typeof q === "string" ? q : "", focus: true });

  async function loadArch() {
    try {
      const j = await call(`${API}?archived=1`);
      if (!panel) return;
      panel.arch = (Array.isArray(j.items) ? j.items : []).filter((x) => x.archived_at)
        .sort((a, b) => String(b.archived_at).localeCompare(String(a.archived_at)));
      panel.archLoaded = true;
      paintPanel();
    } catch (e) { if (panel) { panel.archLoaded = true; paintPanel(); } console.warn("[convs] archived:", e.message); }
  }

  function onQuery() {
    const q = panel.input.value.trim();
    panel.el.querySelector(".cv-clear").hidden = !panel.input.value;
    clearTimeout(panel.t);
    if (q === panel.q) return;
    panel.q = q; panel.hits = null;
    paintPanel();
    if (!q) return;
    const seq = ++panel.seq;
    panel.t = setTimeout(async () => {
      try {
        const j = await call(`${API}/search?q=${enc(q)}`);
        if (panel && panel.seq === seq) { panel.hits = Array.isArray(j.items) ? j.items : []; paintPanel(); }
      } catch (e) { if (panel && panel.seq === seq) { panel.hits = []; paintPanel(); } console.warn("[convs] search:", e.message); }
    }, 250);
  }

  function snip(s, at, len) {
    s = String(s || "");
    if (!(at >= 0) || at >= s.length) return Icon.dots(esc(s));
    return Icon.dots(Icon.marks(esc(s.slice(0, at)) + "<mark>" + esc(s.slice(at, at + len)) + "</mark>" + esc(s.slice(at + len))));
  }
  function grouped(list, key, rowOpts, pinHome) {
    const groups = [[], [], [], []];
    let html = "";
    for (const it of list) {
      if (pinHome && it.id === HOME) continue;
      groups[bucket(when(it[key]))].push(it);
    }
    const home = pinHome && list.find((x) => x.id === HOME);
    if (home) html += `<div class="cv-glabel">${t("ui.convs.pinned")}</div><div class="cv-group" role="list">${rowHtml(home, panel.form, rowOpts)}</div>`;
    groups.forEach((g, i) => { if (g.length) html += `<div class="cv-glabel">${BUCKETS[i]}</div><div class="cv-group" role="list">${g.map((it) => rowHtml(it, panel.form, rowOpts)).join("")}</div>`; });
    return html;
  }
  function paintPanel() {
    if (!panel) return;
    const { el, body, q, tab } = panel;
    el.querySelector(".cv-seg").hidden = !!q;
    el.querySelectorAll("[data-tab]").forEach((b) => { const on = b.dataset.tab === tab; b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1; });
    el.classList.toggle("cv-q", !!q);
    if (q) { body.innerHTML = searchHtml(q); return; }
    if (tab === "arch") {
      if (!panel.archLoaded) { body.innerHTML = `<p class="cv-hint">${t("ui.convs.loading")}</p>`; return; }
      body.innerHTML = panel.arch.length ? grouped(panel.arch, "archived_at", { time: true, arch: true }, false)
        : `<div class="cv-empty"><b>${t("ui.convs.noArchived")}</b><span>${t("ui.convs.noArchivedHint")}</span></div>`;
      return;
    }
    if (!loaded) { body.innerHTML = `<p class="cv-hint">${t("ui.convs.loading")}</p>`; return; }
    const list = live();
    body.innerHTML = list.length ? grouped(list, "last_active", { time: true }, true) : `<p class="cv-hint">${t("ui.convs.noChats")}</p>`;
  }
  function searchHtml(q) {
    const lq = q.toLowerCase();
    const pool = [...live(), ...panel.arch];
    const titles = pool.filter((it) => titleOf(it).toLowerCase().includes(lq)).slice(0, 8);
    let html = "";
    if (titles.length) {
      html += `<div class="cv-glabel">${t("ui.convs.chats")}</div><div class="cv-group" role="list">` + titles.map((it) => {
        const t = titleOf(it), at = t.toLowerCase().indexOf(lq), arch = !!it.archived_at;
        return `<div class="cv-item${it.id === cur ? " on" : ""}" role="listitem"><button type="button" class="cv-row" data-id="${esc(it.id)}"${it.id === cur ? ' aria-current="true"' : ""}>`
          + `<span class="cv-t">${snip(t, at, q.length)}</span>${arch ? `<span class="cv-tag">${window.t("ui.convs.archived")}</span>` : ""}<span class="cv-time">${esc(rel(when(arch ? it.archived_at : it.last_active)))}</span></button></div>`;
      }).join("") + "</div>";
    }
    if (panel.hits === null) return html + `<p class="cv-hint">${t("ui.convs.searchingMessages")}</p>`;
    if (panel.hits.length) {
      html += `<div class="cv-glabel">${t("ui.convs.messages")}<span class="cv-n">${panel.hits.length}</span></div><div class="cv-group">` + panel.hits.map((h) => {
        const who = h.role === "user" ? t("ui.convs.you") + " · " : "";   // AI Legion is the one who answers anyway: its name beside a title often "AI Legion" only repeated it (12/18 C119)
        return `<button type="button" class="cv-hit" data-conv="${esc(h.conv)}" data-mid="${esc(h.id)}">`
          + `<span class="cv-hl"><b>${esc(titleOf({ id: h.conv, title: h.title }))}</b>${h.archived ? `<span class="cv-tag">${t("ui.convs.archived")}</span>` : ""}`
          + `<small>${who}${esc(rel(when(h.ts)))}</small></span><span class="cv-snip">${snip(h.snippet, h.at, q.length)}</span></button>`;
      }).join("") + "</div>";
    }
    if (!titles.length && !panel.hits.length) html = `<div class="cv-empty"><b>${t("ui.convs.notFound", { q: esc(q) })}</b><span>${t("ui.convs.notFoundHint")}</span></div>`;
    return html;
  }

  // Optional "New chat" button (Claude iOS pins one at the drawer's bottom; ChatGPT puts one on top of the sidebar).
  function mountNew(el, opt = {}) {
    if (!el) return;
    const phone = (opt.form || formNow()) === "phone";
    el.innerHTML = `<button type="button" class="cv-new ${phone ? "cv-new-phone" : "cv-new-desk"}">${ICON.plus}<span>${esc(opt.label || t("ui.convs.newChat"))}</span></button>`;
    el.querySelector(".cv-new").addEventListener("click", () => newChat());
  }

  // Install before the cached chat appears. The first refresh still waits for authentication.
  function init(h = {}) { hooks = h || {}; }

  return {
    get id() { return cur; },
    get title() { return titleOf(items.find((x) => x.id === cur) || { id: cur }); },
    get items() { return live(); },
    get ais() { return ais; },     // the named AIs one conversation may be switched to (js/named.js)
    async setAi(id, ai) {
      const { item } = await call(`${API}/${enc(id)}`, "PATCH", { ai });
      items = order([...items.filter((x) => x.id !== id), item]);
      repaintAll();
    },
    current() { return items.find((x) => x.id === cur) || null; },
    init, refresh, mount, mountNew, open, newChat, mark, openAll, openSearch,
    closeAll() { closeMenu(); if (panel) panel.close(); },
  };
})();
