// SPDX-License-Identifier: MIT
// Chat store on the device: the last state this device synced, kept in localStorage and written as every message lands (a
// short debounce, flushed at once when the app goes to the background or the page is left, since iOS may then reclaim it).
// A cold start paints it at once as the real chat and app.js catches up from its newest message by sequence
// (GET /api/chat?after=…, a few hundred bytes), so only what is missing is appended: no stale list, no whole replace
//. Only server items are
// kept (never the outbox's queued bubbles, never the live card), the newest KEEP messages and the jobs they mention, under
// MAX characters. Incognito never reads or writes it.
// Uses app.js globals: S, $ (and Incognito, Convs). Wired by app.js: boot / start (restore), renderChat (save).
"use strict";

const ChatCache = (() => {
  // One cache per conversation (convs.js); the main one keeps the old key, so nothing cached before is lost.
  const BASE = "tenthlegion.chatcache", cfg = { keep: 40, max: 400 * 1024, wait: 150 };   // cfg: page tests shorten it
  const key = () => { const c = typeof Convs !== "undefined" ? Convs.id : "home"; return c === "home" ? BASE : `${BASE}:${c}`; };
  let timer = 0, shown = false;
  const stored = new WeakSet();   // job views from the store: any server answer replaces them

  const good = (m) => !!m && typeof m === "object" && typeof m.id === "string" && typeof m.role === "string"
    && (m.text == null || typeof m.text === "string") && (m.ts == null || typeof m.ts === "string");
  const secret = () => typeof Incognito !== "undefined" && Incognito.active();
  const read = () => {
    try {
      // A damaged cache (bad JSON, foreign entries) is dropped item by item, never painted.
      const v = JSON.parse(localStorage.getItem(key()));
      if (!v || !Array.isArray(v.items)) return null;
      v.items = v.items.filter(good);
      if (!v.jobs || typeof v.jobs !== "object" || Array.isArray(v.jobs)) v.jobs = {};
      return v.items.length ? v : null;
    }
    catch (e) { return null; }
  };

  // Puts the stored chat into S.chat before anything has answered, as the synced state catchUp continues from;
  // true when the page shows it.
  function restore() {
    if (shown && S.chat.length) return true;
    if (S.chat.length || secret()) return false;
    const v = read();
    if (!v) return false;
    S.chat = v.items;
    for (const [k, j] of Object.entries(v.jobs)) if (!S.jobs[k]) { S.jobs[k] = j; stored.add(j); }
    S.synced = typeof Convs !== "undefined" ? Convs.id : "home";
    S.chatReady = true;
    S.shownAt = performance.now();   // ms from page start until the stored chat is on screen (chat-open metric)
    shown = true;
    if (document.readyState !== "complete") settleAfterLoad();
    return true;
  }

  // Loading a URL ending in #chat scrolls to the #chat element once the page has loaded, which would leave the cached
  // list near its top: back to its end then, or to the message a reload
  // put him back on (S.placed), unless he has touched the page since.
  function settleAfterLoad() {
    let touched = false;
    const mark = () => (touched = true);
    ["pointerdown", "touchstart", "wheel", "keydown"].forEach((t) => addEventListener(t, mark, { passive: true, capture: true, once: true }));
    addEventListener("load", () => setTimeout(() => { if (!touched && S.page === "chat" && !placeBack(S.placed)) scrollChat(); }), { once: true });
  }

  // A server answer is in (loadChat): the stored list is merged into it by id there, nothing to drop here.
  function fresh() { shown = false; }

  // Switching conversation: Convs.id already names the new one, so a pending write of the old list is dropped, never
  // stored under the new key (at most CFG.WAIT of it; the server has it).
  function drop() { clearTimeout(timer); timer = 0; shown = false; }

  // Debounced: a burst of renders (streaming, a history load) writes once, within CFG.WAIT of the last one.
  function save() {
    if (secret()) return;
    clearTimeout(timer);
    timer = setTimeout(write, cfg.wait);
  }
  function flush() { if (timer) { clearTimeout(timer); timer = 0; write(); } }
  // Going to the background is where iOS may reclaim the app: what the page shows is on disk before that.
  document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });
  addEventListener("pagehide", flush);

  // The newest messages that fit, oldest dropped first, with the jobs their text refers to by id.
  function write() {
    timer = 0;
    if (secret() || !S.chatReady) return;   // nothing synced yet (a render before the store or the server answered): keep the store
    let items = S.chat.filter((m) => !m.ob).slice(-cfg.keep), s = "";
    for (; items.length; items = items.slice(1)) {
      const txt = JSON.stringify(items), jobs = {};
      for (const k of Object.keys(S.jobs)) if (txt.includes(JSON.stringify(k))) jobs[k] = S.jobs[k];
      s = JSON.stringify({ v: 1, items, jobs });
      if (s.length <= cfg.max) break;
    }
    try { if (items.length) localStorage.setItem(key(), s); else localStorage.removeItem(key()); }
    catch (e) { /* private window or full: the next cold start just waits for the server */ }
  }

  return { restore, fresh, save, write, flush, cfg, old: (j) => !!j && typeof j === "object" && stored.has(j), get stale() { return false; }, get KEY() { return key(); }, drop };
})();
