// SPDX-License-Identifier: MIT
// Runs first inside a module's sandboxed frame: `module`, the only way out of it (js/modules.js answers). The frame has no
// cookies, no network and no access to the app around it; everything below is a message to the app, which checks it.
"use strict";

const module = (() => {
  const waits = new Map(), asks = [];
  let n = 0, words = {}, ready = false;
  const M = { id: "", name: "", lang: "en", today: "", now: "", setup: null, lists: {}, view: null, timeline: [] };
  const send = (op, args) => new Promise((ok, no) => { waits.set(++n, { ok, no }); parent.postMessage({ jvModule: 1, n, op, args }, "*"); });
  const take = (data) => { Object.assign(M, { setup: data.setup, lists: data.lists || {}, today: data.today, now: data.now, view: data.view || null, timeline: data.timeline || [] }); for (const f of asks) f(M); };
  addEventListener("message", (e) => {
    const m = e.data;
    if (e.source !== parent || !m || m.jvModule !== 1) return;
    if (m.init) { Object.assign(M, { id: m.init.id, name: m.init.name, lang: m.init.lang }); words = m.init.texts || {}; ready = true; take(m.init.data); }
    if (m.data) take(m.data);
    if (m.look) Object.assign(document.documentElement.dataset, m.look);
    const w = waits.get(m.re);
    if (w) { waits.delete(m.re); if (m.error) w.no(new Error(m.error)); else w.ok(m.value); }
  });
  const oops = (why) => parent.postMessage({ jvModule: 1, op: "error", args: String(why || "error").slice(0, 300) }, "*");
  // WebKit hides an inline script's error text in a frame like this one ("Script error."), so callbacks say theirs themselves.
  let told = "";
  const safe = (fn) => (typeof fn !== "function" ? fn : function (...a) { try { return fn.apply(this, a); } catch (e) { oops(told = e && e.message || e); throw e; } });
  addEventListener("error", (e) => { if (!told || e.message !== "Script error.") oops(e.message); told = ""; });
  for (const k of ["setTimeout", "setInterval", "requestAnimationFrame"]) { const real = window[k]; window[k] = (fn, ...a) => real.call(window, safe(fn), ...a); }
  addEventListener("unhandledrejection", (e) => oops(e.reason && e.reason.message || e.reason));
  for (const k of ["RTCPeerConnection", "webkitRTCPeerConnection", "WebTransport"]) try { delete window[k]; } catch { /* not there */ }
  let tall = 0;
  const size = () => { const h = Math.ceil(document.body.getBoundingClientRect().height); if (h !== tall) parent.postMessage({ jvModule: 1, op: "height", args: (tall = h) }, "*"); };
  addEventListener("DOMContentLoaded", () => { new ResizeObserver(size).observe(document.body); size(); parent.postMessage({ jvModule: 1, op: "ready" }, "*"); });

  const t = (text, vars) => String(words[text] || text).replace(/\{(\w+)\}/g, (m, k) => (vars && k in vars ? String(vars[k]) : m));
  const write = (ops) => send("write", ops);
  return Object.assign(M, {
    on(fn) { asks.push(fn = safe(fn)); if (ready) fn(M); },                                     // now and after every change of the data
    write,                                                                             // [{op, list, id, item}], all or none
    add: (list, item) => write([{ op: "add", list, item }]),
    change: (list, id, item) => write([{ op: "change", list, id, item }]),
    remove: (list, id) => write([{ op: "remove", list, id }]),
    act: (name, args) => send("act", { name, args }),                                   // an action of the module's own program
    form: (o) => send("form", o),                                                      // the app's own form on a list: {title, list, item, only, with}
    ask: (o) => send("ask", o),                                                        // free questions: {title, text, fields, values, button} -> answers or null
    editSetup: () => send("setup"),
    toast: (text) => send("toast", text),
    t, esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    icon: (name) => `<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-${name}"/></svg>`,
    date: (iso, o = { month: "short", day: "numeric" }) => new Intl.DateTimeFormat(M.lang, { ...o, timeZone: "UTC" }).format(new Date(iso + "T00:00:00Z")),
    number: (v) => new Intl.NumberFormat(M.lang, { maximumFractionDigits: 2 }).format(v),
  });
})();
