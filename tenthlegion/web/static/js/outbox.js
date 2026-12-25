// SPDX-License-Identifier: MIT
// Outbox: every chat message the dock sends, kept on this device until the server has it (WeChat / iMessage style).
// A message shows at once as a bubble with a spinner on its left; the send button and the box stay free, so a burst
// typed offline is queued, not blocked. The queue lives in localStorage (files not yet uploaded in IndexedDB), so a
// reload, a closed app or hours offline lose nothing; it is sent strictly in order, one at a time, each with its own
// client id (`cid`) that the server stores on the item (server.py repeat_of), so a resend after a lost answer or a
// service restart is never delivered twice. A message that cannot go out shows a red "!" on its left: tap to resend.
// One file for the web page, the iPhone app and TenthLegion.app (all three load this page). Wired by app.js (Outbox.init).
const Outbox = (() => {
  const KEY = "tenthlegion.outbox", cfg = { errAfter: 12000, backoff: 2000, backoffMax: 30000, sendTimeout: 15000 };   // cfg: page tests shorten it
  let list = [], deps = null, busy = false, timer = 0, stall = 0, errTimer = 0;
  const live = new Map();   // att key -> { up: in-flight upload promise, url: preview object URL } (this page only)

  // ------------------------------------------------------------ storage
  const save = () => {
    try { localStorage.setItem(KEY, JSON.stringify(list.map(({ cid, conv, text, at, t, atts, dead, err, how, tries, client, fix }) => ({ cid, conv, text, at, t, atts, dead, err, how, tries, client, fix })))); }
    catch (e) { /* private window or full: the queue still lives in memory */ }
  };
  const read = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch (e) { return []; } };

  // Files not uploaded yet, by attachment key; a failure here only means a reload cannot resume that file.
  const idb = (() => {
    let db = null;
    const open = () => db || (db = new Promise((ok, no) => {
      const r = indexedDB.open("tenthlegion-outbox", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("files");
      r.onsuccess = () => ok(r.result);
      r.onerror = () => no(r.error);
    }));
    const tx = (mode, fn) => open().then((d) => new Promise((ok, no) => {
      const t = d.transaction("files", mode), q = fn(t.objectStore("files"));
      t.oncomplete = () => ok(q.result);
      t.onerror = () => no(t.error);
    })).catch(() => null);
    // Stored as bytes, not as a Blob: WebKit without blob storage (private / ephemeral stores) refuses a Blob but takes an ArrayBuffer.
    const put = async (k, f) => {
      try { const buf = await f.arrayBuffer(); return await tx("readwrite", (s) => s.put({ buf, type: f.type || "", name: f.name || "" }, k)); }
      catch (e) { return null; }
    };
    const get = (k) => tx("readonly", (s) => s.get(k)).then((v) => (v && v.buf ? new File([v.buf], v.name || "file", { type: v.type }) : null));
    return { put, get, del: (k) => tx("readwrite", (s) => s.delete(k)) };
  })();

  // ------------------------------------------------------------ view
  // A message spins while it is young or the queue moves; it turns red once the queue has been stuck cfg.errAfter past its own start.
  const since = (e) => Math.max(stall, e.added || 0);
  const failing = (e) => stall && Date.now() - since(e) > cfg.errAfter;
  const stateOf = (e) => (e.dead || failing(e) ? "err" : "send");

  // Item-shaped like a chat message (app.js msgHtml draws it), placed after the history and before AI Legion's live card.
  // Only the conversation on screen (Convs.id, convs.js) shows its queued bubbles; a message without one is the main chat's.
  const here = () => (typeof Convs !== "undefined" ? Convs.id : "home");
  function items() {
    return list.filter((e) => (e.conv || "home") === here()).map((e) => ({ id: "ob-" + e.cid, cid: e.cid, role: "user", text: e.text, ts: e.at, ob: stateOf(e), obErr: e.err || "",
      atts: e.atts.map((a) => ({ name: a.name, kind: a.kind, url: (live.get(a.key) || {}).url || (a.id ? "/api/media/" + a.id : "") })) }));
  }

  const paint = () => deps && deps.paint();

  // The "!" appears cfg.errAfter into a stall without any other event: repaint at the next such moment.
  function armErr() {
    clearTimeout(errTimer);
    const next = stall && Math.min(...list.filter((e) => !e.dead && !failing(e)).map((e) => since(e) + cfg.errAfter));
    if (next && isFinite(next)) errTimer = setTimeout(() => { paint(); armErr(); }, next - Date.now() + 50);
  }

  // ------------------------------------------------------------ queue
  // ATTS: the dock's tray entries ({ key, name, id?, state, up?, file?, url? }); called synchronously by the submit.
  function add(text, atts, tap = Date.now()) {
    const e = { cid: Math.random().toString(36).slice(2) + Date.now().toString(36), conv: here(), text, at: deps.now(), t: tap, added: Date.now(), tries: 0, dead: false, err: "",
      how: typeof Voice !== "undefined" && Voice.source ? Voice.source(text) : "",      // said into the page's mic, or by keys
      atts: atts.map((a) => ({ key: a.key, name: a.name, id: a.state === "ok" ? a.id : null, kind: a.url ? "Image" : "File" })),
      ...(typeof Device !== "undefined" ? { client: Device.client(), fix: Device.snapshot() } : {}) };   // which device, where (device.js)
    for (const a of atts) {
      live.set(a.key, { up: a.state === "ok" ? null : a.up, url: a.url || "" });
      if (a.state !== "ok" && a.file) idb.put(a.key, a.file);
    }
    list.push(e);
    save();
    paint();
    pump();
    return e;
  }

  function drop(e) {
    list = list.filter((x) => x !== e);
    for (const a of e.atts) {
      const l = live.get(a.key);
      if (l && l.url) setTimeout(() => URL.revokeObjectURL(l.url), 4000);   // the landed bubble shows the server copy by then
      live.delete(a.key);
      idb.del(a.key);
    }
    save();
  }

  // The server has these items (answer, event stream or history): their pending bubbles go.
  function seen(chatItems) {
    const got = new Set(chatItems.map((m) => m.cid).filter(Boolean)), gone = list.filter((e) => got.has(e.cid));
    for (const e of gone) {
      drop(e);
      if (deps.confirm) deps.confirm(e, "sync");
    }
    if (gone.length) { paint(); if (list.length) { clearTimeout(timer); pump(); } }   // the next one goes now, not after the backoff
    return gone.length;
  }

  // Tap on a red "!": that one (and the queue behind it) goes again now.
  function retry(cid) {
    const e = list.find((x) => x.cid === cid);
    if (!e) return;
    e.dead = false; e.err = "";
    stall = 0;
    save();
    paint();
    clearTimeout(timer);
    pump();
  }

  const net = (err) => new RegExp(`${window.t("ui.pat.netFail")}|sign in first|abort|fetch|load failed|network`, "i").test(String((err && err.message) || err));

  // One attachment's server id: the upload still running from the tray, else the file kept in IndexedDB sent again.
  async function upId(a) {
    const l = live.get(a.key);
    if (l && l.up) {
      try { const d = await l.up; l.up = null; return d.id; }
      catch (err) { l.up = null; if (!net(err)) throw err; }
    }
    const f = await idb.get(a.key);
    if (!f) throw Object.assign(new Error(t("ui.outbox.attachmentGone")), { dead: true });
    const att = { key: a.key, name: a.name }, d = await deps.upload(att, f);
    a.name = att.name;   // a big image went up as.jpg
    return d.id;
  }

  // "ok" | "net" (try again later, keep order) | "dead" (this one needs a tap; the rest go on).
  async function sendOne(e) {
    const t0 = Date.now();
    try {
      for (const a of e.atts) if (!a.id) { a.id = await upId(a); save(); }
    } catch (err) {
      if (err.dead || !net(err)) { e.err = err.message; return "dead"; }
      return "net";
    }
    e.tries++;
    save();   // the try count survives a reload
    let got;
    const posted = Date.now();
    try {
      got = await deps.attempt("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: e.text, cid: e.cid, conv: e.conv || "home", try: e.tries, attachments: e.atts.map((a) => ({ id: a.id, name: a.name })),
          client: e.client, fix: e.fix, typed: e.t, how: e.how }) }, cfg.sendTimeout);
    } catch (err) { if (deps.netFail) deps.netFail(); return "net"; }
    // A relay's own error page (5xx, no JSON from the service) means the Mac is not there: wait, do not mark it refused.
    if (got.r.status >= 500 && !got.data.error) { if (deps.netFail) deps.netFail(); return "net"; }
    if (deps.netOk) deps.netOk();   // the Mac answered (reach.js)
    if (got.r.status === 401) { deps.login(); return "net"; }
    if (!got.r.ok) { e.err = got.data.error || t("ui.app.httpErr", { n: got.r.status }); return "dead"; }
    const ack = Date.now();
    if (list.includes(e)) {
      drop(e);
      if (deps.confirm) deps.confirm(e, "http");
    }
    stall = 0;
    deps.landed(got.data, e.text, e.conv || "home", e.t || e.added);
    // The receipt, one line per message: tap -> the server's answer here (ms), of it waiting behind earlier ones (queue),
    // its pictures going up (up), the post itself (net); e.t is the tap, kept across a reload.
    if (deps.sent) deps.sent({ cid: e.cid, tap: e.t || e.added, ms: ack - (e.t || e.added), queue: Math.max(0, t0 - (e.t || e.added)), up: posted - t0,
      net: ack - posted, tries: e.tries, atts: e.atts.length });
    return "ok";
  }

  // Strictly in order: the first message not waiting on a tap goes; a network failure stops the queue until the next try.
  async function pump() {
    if (busy || !deps) return;
    busy = true;
    clearTimeout(timer);
    try {
      for (;;) {
        const e = list.find((x) => !x.dead);
        if (!e) break;
        const r = await sendOne(e);
        if (!list.includes(e)) { paint(); continue; }   // sent, or a stream confirmation won the race with a lost HTTP answer
        if (r === "dead") { e.dead = true; save(); paint(); continue; }
        if (r === "net") {
          if (!stall) stall = Date.now();
          e.fails = (e.fails || 0) + 1;
          timer = setTimeout(pump, Math.min(cfg.backoff * 2 ** Math.min(e.fails - 1, 5), cfg.backoffMax));
          armErr();
          paint();
          break;
        }
        paint();
      }
    } finally { busy = false; }
    if (!list.some((x) => !x.dead)) { stall = 0; clearTimeout(errTimer); }
  }

  // Pushed on at once: the network or the Mac came back, the page came to the front.
  function nudge() { if (list.length) { stall = stall && Date.now(); clearTimeout(timer); pump(); } }

  // The messages still waiting here and when each was queued (epoch ms), for reach.js's report after an outage.
  const waiting = () => list.map((e) => ({ cid: e.cid, at: e.t || e.added }));

  // DEPS: { attempt(path, opt, timeout), upload(att, blob), login, landed(data, text, conv, tap), paint, now, netFail?, netOk?, sent?(receipt) }.
  function init(d) {
    deps = d;
    list = read().map((e) => ({ ...e, added: Date.now(), atts: e.atts || [] }));
    // Files that were waiting in IndexedDB get a preview again after a reload.
    for (const e of list) for (const a of e.atts) if (!a.id && a.kind === "Image") idb.get(a.key).then((f) => {
      if (!f || live.has(a.key)) return;
      live.set(a.key, { up: null, url: URL.createObjectURL(f) });
      paint();
    });
    addEventListener("online", nudge);
    addEventListener("offline", () => { if (list.length) { stall = stall || Date.now(); armErr(); } });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) nudge(); });
    addEventListener("pageshow", nudge);
    // Another tab of this page sent or queued something: follow its queue.
    addEventListener("storage", (ev) => {
      if (ev.key !== KEY) return;
      const mine = new Set(list.map((e) => e.cid)), theirs = read();
      list = list.filter((e) => theirs.some((t) => t.cid === e.cid)).concat(theirs.filter((t) => !mine.has(t.cid)).map((t) => ({ ...t, added: Date.now(), atts: t.atts || [] })));
      paint();
    });
    if (list.length) { paint(); pump(); }
  }

  return { init, add, seen, retry, items, pump, nudge, waiting, cfg, get size() { return list.length; } };
})();
