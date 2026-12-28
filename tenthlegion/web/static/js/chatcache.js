// SPDX-License-Identifier: MIT
// Chat store on the device: the last state this device synced, kept in localStorage and written as messages land (a short
// debounce, at most once per cfg.every and only when it changed, since WebKit's log keeps each copy of up to 1.6 MB until the
// page is gone; flushed at once when the app goes to the background or the page is left, since iOS may then reclaim it).
// A cold start paints it at once as the real chat and app.js catches up from its newest message by sequence
// (GET /api/chat?after=…, a few hundred bytes), so only what is missing is appended: no stale list, no whole replace
//. Only server items are
// kept (never the outbox's queued bubbles, never the live card), the newest KEEP messages and the jobs they mention, under
// MAX characters. Incognito never reads or writes it.
// Uses app.js globals: S, $ (and Incognito, Convs). Wired by app.js: boot / start (restore), renderChat (save).
"use strict";

const ChatCache = (() => {
  // One cache per conversation (convs.js); the main one keeps the old key, so nothing cached before is lost.
  const BASE = "tenthlegion.chatcache", cfg = { keep: 40, max: 400 * 1024, wait: 150, every: 30000, ahead: 2000 };   // cfg: page tests shorten it
  const key = (c = typeof Convs !== "undefined" ? Convs.id : "home") => (c === "home" ? BASE : `${BASE}:${c}`);
  let timer = 0, shown = false, last = { key: "", s: "", at: -Infinity };
  const stored = new WeakSet();   // job views from the store: any server answer replaces them

  const good = (m) => !!m && typeof m === "object" && typeof m.id === "string" && typeof m.role === "string"
    && (m.text == null || typeof m.text === "string") && (m.ts == null || typeof m.ts === "string");
  const secret = () => typeof Incognito !== "undefined" && Incognito.active();
  // The newest messages of the conversations he is likely to open next, fetched while the page is idle: the first switch to
  // one waited 100-330 ms for the server (2026-12-17). In memory only, so the store's space stays for what he has opened.
  const near = new Map(), AHEAD = 13, AHEAD_PHONE = 4;
  let aheadTimer = 0, fetching = false;
  const lastTs = (v) => (v && v.items.length && v.items[v.items.length - 1].ts) || "";
  const read = (conv) => {
    const a = load(conv), b = near.get(conv || (typeof Convs !== "undefined" ? Convs.id : "home"));
    return b && lastTs(b) > lastTs(a) ? b : a;
  };
  function ahead() { clearTimeout(aheadTimer); aheadTimer = setTimeout(fetchAhead, cfg.ahead); }
  async function fetchAhead() {
    if (fetching || secret() || document.hidden || !S.chatReady || typeof Convs === "undefined") return;
    fetching = true;
    try {
      const list = Convs.items.filter((c) => c.n).sort((a, b) => String(b.last_active || "").localeCompare(String(a.last_active || "")));
      for (const c of list.slice(0, document.documentElement.dataset.form === "phone" ? AHEAD_PHONE : AHEAD)) {
        if (c.id === Convs.id || lastTs(read(c.id)) >= (c.last_active || "")) continue;
        const r = await api(`/api/chat?conv=${encodeURIComponent(c.id)}&limit=20&brief=1`, undefined, { tries: 1 });
        const items = (r.items || []).filter(good);
        if (!items.length || (r.conv && r.conv !== c.id)) continue;
        near.set(c.id, { items, jobs: Object.fromEntries(Object.entries(r.jobs || {}).map(([id, j]) => [id, Trace.norm(j)])) });
      }
    } catch (e) { /* out of reach: the switch asks the server itself */ }
    fetching = false;
  }
  document.addEventListener("convs:change", ahead);
  const load = (conv) => {
    try {
      // A damaged cache (bad JSON, foreign entries) is dropped item by item, never painted.
      const v = JSON.parse(localStorage.getItem(key(conv)));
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
    return true;
  }

  // Loading a URL ending in #chat scrolls to the #chat element once the page has loaded, which would leave a list already
  // drawn, kept here or just answered (no kept list: 2026-12-28), near its top: back to its end then, or to the message a
  // reload put him back on (S.placed), unless he has touched the page since.
  function settleAfterLoad() {
    let touched = false;
    const mark = () => (touched = true);
    ["pointerdown", "touchstart", "wheel", "keydown"].forEach((t) => addEventListener(t, mark, { passive: true, capture: true, once: true }));
    addEventListener("load", () => setTimeout(() => { if (!touched && S.page === "chat" && !placeBack(S.placed)) scrollChat(); }), { once: true });
  }
  if (document.readyState !== "complete") settleAfterLoad();

  // A server answer is in (loadChat): the stored list is merged into it by id there, nothing to drop here.
  function fresh() { shown = false; }

  // Switching conversation: Convs.id already names the new one, so a pending write of the old list is dropped, never
  // stored under the new key (at most CFG.EVERY of it; the server has it).
  function drop() { clearTimeout(timer); timer = 0; shown = false; }

  // Debounced: a burst of renders (streaming, a history load) writes once, CFG.WAIT after it or CFG.EVERY after the last write.
  function save() {
    if (secret()) return;
    clearTimeout(timer);
    timer = setTimeout(write, Math.max(cfg.wait, last.key === key() ? last.at + cfg.every - performance.now() : 0));
  }
  function flush() { if (timer) { clearTimeout(timer); timer = 0; write(); } }
  // Going to the background is where iOS may reclaim the app: what the page shows is on disk before that.
  document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });
  addEventListener("pagehide", flush);

  // The newest messages that fit, oldest dropped first, with the jobs their text refers to by id.
  function write() {
    clearTimeout(timer); timer = 0;
    if (secret() || !S.chatReady) return;   // nothing synced yet (a render before the store or the server answered): keep the store
    const cut = S.gap ? S.chat.findIndex((m) => m.id === S.gap.before) : 0;   // a backlog still on its way: only what is whole after it
    let items = S.chat.slice(Math.max(0, cut)).filter((m) => !m.ob).slice(-cfg.keep), s = "";
    for (; items.length; items = items.slice(1)) {
      const txt = JSON.stringify(items), jobs = {};
      for (const k of Object.keys(S.jobs)) if (txt.includes(JSON.stringify(k))) jobs[k] = S.jobs[k];
      s = JSON.stringify({ v: 1, items, jobs });
      if (s.length <= cfg.max) break;
    }
    if (!items.length) s = "";
    if (last.key === key() && last.s === s) return;
    last = { key: key(), s, at: performance.now() };
    try { if (s) localStorage.setItem(key(), s); else localStorage.removeItem(key()); }
    catch (e) { /* private window or full: the next cold start just waits for the server */ }
  }

  return { ahead, near, restore, fresh, save, write, flush, cfg, old: (j) => !!j && typeof j === "object" && stored.has(j), get stale() { return false; }, get KEY() { return key(); }, drop };
})();
