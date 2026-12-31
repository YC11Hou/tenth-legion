// SPDX-License-Identifier: MIT
// Chat images on a phone: the column shows a small copy (<= 150 KB), the original is fetched only when one is opened.
// One image at a time, in small pieces (the next is asked for only when the last arrived), so a message he sends and its
// receipt never wait behind a picture; kept on the device by name, so opening the page again downloads nothing.
// two 1.3 MB screenshots came down eight times each in four minutes over the app's relay.
"use strict";

const Pics = (() => {
  const BLANK = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const MEDIA = /^\/api\/media\/[^?#]+\.(png|jpe?g|webp|heic|bmp|tiff?)$/i;
  const KEEP = 300, FULL_KEEP = 40, FULL_MAX = 8 << 20, TRIES = 8, FAST = 350, SLOW = 900, MIN = 16384, MAX = 131072;
  const ready = new Map(), doing = new Map(), big = new Map();   // url -> blob URL / promise / original's blob URL
  let size = 32768, line = Promise.resolve(), seen = null;
  const on = () => window.tenthlegionShell === "ios" || document.documentElement.dataset.form === "phone";
  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

  // The attributes of an <img> for URL (already escaped by nobody: raw in, escaped out).
  function attrs(url) {
    const u = esc(url);
    if (!on() || !MEDIA.test(url)) return `src="${u}" loading="lazy"`;
    return ready.has(url) ? `src="${ready.get(url)}" data-full="${u}"` : `src="${BLANK}" data-full="${u}" data-pic="${u}"`;
  }

  // ------------------------------------------------------------ kept on the device (bytes, as outbox.js: no Blob)
  let db = null;
  const open = () => db || (db = new Promise((ok, no) => {
    const r = indexedDB.open("tenthlegion-pics", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("pics").createIndex("at", "at");
    r.onsuccess = () => ok(r.result);
    r.onerror = () => no(r.error);
  }));
  const tx = (mode, fn) => open().then((d) => new Promise((ok, no) => {
    const t = d.transaction("pics", mode), q = fn(t.objectStore("pics"));
    t.oncomplete = () => ok(q && q.result);
    t.onerror = t.onabort = () => no(t.error);
  })).catch(() => null);
  async function keep(url, buf, type) {
    await tx("readwrite", (s) => s.put({ buf, type, at: Date.now() }, url));
    const n = await tx("readonly", (s) => s.count());
    if (n > KEEP) await tx("readwrite", (s) => {
      let left = n - KEEP * 0.8;
      s.index("at").openCursor().onsuccess = (e) => { const c = e.target.result; if (c && left-- > 0) { c.delete(); c.continue(); } };
    });
  }

  // Originals are large: the last FULL_KEEP opened, none past FULL_MAX.
  async function keepFull(at, buf, type) {
    if (buf.byteLength > FULL_MAX) return;
    await keep(at, buf, type);
    const all = (await tx("readonly", (s) => s.index("at").getAllKeys()) || []).filter((k) => k.endsWith("?full"));
    if (all.length > FULL_KEEP) await tx("readwrite", (s) => { all.slice(0, all.length - FULL_KEEP).forEach((k) => s.delete(k)); });
  }
  // A conversation was deleted: nothing here says whose picture is whose, and all of it can be fetched again.
  const clear = () => tx("readwrite", (s) => { s.clear(); });

  // ------------------------------------------------------------ fetching
  async function piece(url, query, at, whole) {
    for (let n = 1; ; n++) {
      const t0 = performance.now();
      try {
        const r = await fetch(`${url}?${query}at=${at}&n=${whole || size}`, { credentials: "same-origin" });
        if (r.status >= 400 && r.status < 500) throw Object.assign(new Error(`HTTP ${r.status}`), { gone: true });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const buf = new Uint8Array(await r.arrayBuffer()), ms = performance.now() - t0;
        if (whole) ; else if (ms < FAST) size = Math.min(MAX, size * 2); else if (ms > SLOW) size = Math.max(MIN, size / 2);
        return { buf, total: +r.headers.get("X-Total") || 0, type: r.headers.get("Content-Type") || "image/jpeg" };
      } catch (e) {
        if (e.gone || n >= TRIES) throw e;
        await pause(Math.min(500 * 2 ** n, 8000));      // the link is being swapped: go on from the same byte
      }
    }
  }
  async function pull(url, query, whole) {
    const parts = [];
    let at = 0, total = 1, type = "";
    while (at < total) {
      const p = await piece(url, query, at, whole);
      if (!p.buf.length) throw new Error("empty piece");
      parts.push(p.buf); at += p.buf.length; total = p.total; type = p.type;
    }
    return new Blob(parts, { type });
  }
  const inLine = (fn) => { const run = line.then(fn); line = run.catch(() => {}); return run; };

  function load(url, whole) {      // whole: bytes a request instead of what the link's speed says
    if (ready.has(url)) return Promise.resolve(ready.get(url));
    if (!doing.has(url)) doing.set(url, (async () => {
      const had = await tx("readonly", (s) => s.get(url));
      let blob = had && had.buf && new Blob([had.buf], { type: had.type });
      if (!blob) {
        blob = await inLine(() => pull(url, "s=p&", whole));
        blob.arrayBuffer().then((b) => keep(url, b, blob.type)).catch(() => {});
      }
      ready.set(url, URL.createObjectURL(blob));
      return ready.get(url);
    })().finally(() => doing.delete(url)));
    return doing.get(url);
  }
  // The original, for the image viewer: ahead of nothing, behind what is already on its way; kept on the device once here.
  function full(url) {
    if (!big.has(url)) {
      const at = `${url}?full`;
      const p = tx("readonly", (s) => s.get(at)).then((had) => {
        if (had && had.buf) return new Blob([had.buf], { type: had.type });
        return inLine(() => pull(url, "")).then((b) => { b.arrayBuffer().then((buf) => keepFull(at, buf, b.type)).catch(() => {}); return b; });
      }).then((b) => URL.createObjectURL(b));
      p.catch(() => big.delete(url));
      big.set(url, p);
      while (big.size > 4) { const [k, old] = big.entries().next().value; big.delete(k); old.then(URL.revokeObjectURL, () => {}); }
    }
    return big.get(url);
  }

  // ------------------------------------------------------------ only what is (nearly) on screen
  function show(img) {
    const url = img.dataset.pic;
    if (!url) return;
    load(url).then((src) => document.querySelectorAll("img[data-pic]").forEach((x) => {
      if (x.dataset.pic !== url) return;
      x.removeAttribute("data-pic");
      x.src = src;
    })).catch(() => setTimeout(() => { if (img.isConnected && seen) { seen.unobserve(img); seen.observe(img); } }, 15000));
  }
  function watch(root) {
    if (root.nodeType !== 1) return;
    if (root.matches("img[data-pic]")) seen.observe(root);
    root.querySelectorAll("img[data-pic]").forEach((x) => seen.observe(x));
  }
  seen = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { seen.unobserve(e.target); show(e.target); } }), { rootMargin: "400px 0px" });
  new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach(watch))).observe(document.documentElement, { childList: true, subtree: true });

  return { on, attrs, load, full, clear, get size() { return size; } };
})();
