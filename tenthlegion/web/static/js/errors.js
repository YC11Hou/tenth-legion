// SPDX-License-Identifier: MIT
// A page error said to the Mac (the user "Maximum call stack size exceeded" stood 8 s on his screen and no
// log knew of it): message, file and line, whole stack, page, conversation and front-end version, to POST /api/client/error
// (web/crashlog.py drops what could carry chat words, writes it down and tells Tenth Legion). The same error goes once a minute with
// a count, at most MAX a load; one the Mac could not take (it was restarting) waits here and goes later. Loaded before every
// other script, so what breaks while they load is said too; the notice he sees stays app.js's.
"use strict";

const PageErrors = (() => {
  const KEY = "jv-page-errors", MAX = 20, HOLD = 10, GAP = 60e3, SOON = 3e3, SLOW = 300e3;
  const seen = new Map();      // error -> {at, more}: when it was last said, how often since
  let held = [], n = 0, wait = SOON, timer = 0, busy = false;
  try { held = JSON.parse(sessionStorage.getItem(KEY)) || []; } catch { /* private storage */ }

  const safe = (f) => { try { return f() || ""; } catch { return ""; } };      // S / Convs: not there yet, or their script never ran
  const keep = () => { try { sessionStorage.setItem(KEY, JSON.stringify(held)); } catch { /* private storage */ } };
  const later = (ms) => { clearTimeout(timer); timer = setTimeout(send, ms); };
  const version = () => Math.max(0, ...[...document.scripts].map((s) => +(/[?&]v=(\d+)/.exec(s.src) || [])[1] || 0));

  function note(kind, message, err, file = "", line = 0, col = 0) {
    const stack = String(safe(() => err.stack)).slice(0, 16000), key = `${kind} ${message} ${file}:${line}`, now = Date.now(), was = seen.get(key);
    if (was && now - was.at < GAP) { was.more++; return; }
    if (n >= MAX) return;
    n++;
    seen.set(key, { at: now, more: 0 });
    held.push({ kind, message: String(message).slice(0, 1000), file, line, col, stack, at: now, more: was ? was.more : 0, page: safe(() => S.page), conv: safe(() => Convs.id),
      ui: version(), shell: window.tenthlegionShell || "", form: document.documentElement.dataset.form || "" });
    held = held.slice(-HOLD);
    keep();
    later(0);
  }

  async function send() {
    if (busy || !held.length) return;
    busy = true;
    const one = held[0];
    let gone = false;
    try {
      const r = await fetch("/api/client/error", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(one) });
      gone = r.ok || (r.status >= 400 && r.status < 500 && r.status !== 401);      // refused for good; 401: after he signs in
    } catch { /* the Mac is out of reach */ }
    busy = false;
    if (gone) { held = held.filter((x) => x !== one); keep(); wait = SOON; } else wait = Math.min(wait * 2, SLOW);
    if (held.length) later(gone ? 0 : wait);
  }

  // The ResizeObserver notice is the browser's own report of a late layout, not a fault (app.js shows none either).
  addEventListener("error", (e) => { if (!/ResizeObserver loop/.test(e.message || "")) note("error", e.message || "", e.error, e.filename, e.lineno, e.colno); });
  addEventListener("unhandledrejection", (e) => note("rejection", safe(() => `${e.reason.name}: ${e.reason.message}`) || String(e.reason), e.reason));
  addEventListener("online", () => later(0));
  if (held.length) later(SOON);
  return { get held() { return held.length; } };
})();
