// SPDX-License-Identifier: MIT
// Chat images on a phone. Three sizes of each: the tile (<= 45 KB, `s=t`) is what a row, a card and every picture shows first,
// the small copy (<= 150 KB, `s=p`) follows for a picture that stands alone, the original only for the one open in the viewer.
// A few are asked for at once, the opened one before all others; over the app's relay the Base sends them one after another
// in one window (link/base.py Line), so a message he sends and its receipt wait behind a fraction of a second of pictures.
// Kept on the device by name: nothing comes down twice. Until 2027-01-02 each came alone in 16 KB pieces, a round trip each:
// ten pictures in 97 s; on 2026-12-15 two screenshots came down eight times each in four minutes.
"use strict";

const Pics = (() => {
  const BLANK = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const MEDIA = /^\/api\/media\/[^?#]+\.(png|jpe?g|webp|heic|bmp|tiff?)$/i;
  const KEEP = 300, FULL_KEEP = 40, FULL_MAX = 8 << 20, TRIES = 8;
  const PACED = location.protocol === "tenthlegion:", SLOTS = PACED ? 6 : 1;    // requests at once; no Base paces a phone's browser:
  const WHOLE = 1 << 18, PIECE = PACED ? 1 << 16 : 48 << 10;              // there nothing but a tile comes in more than a PIECE
  const OPEN = 0, TILE = 1, SHARP = 2;                         // who goes first
  const ready = new Map(), doing = new Map(), big = new Map();   // url -> blob URL / "copy|url" -> promise / url -> the original on its way
  const same = new Set(), best = new Set(), half = new Map();    // the copy is the original / the small copy is here / pieces of an original left half way
  let seen = null;
  const on = () => window.tenthlegionShell === "ios" || document.documentElement.dataset.form === "phone";
  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

  // The attributes of an <img> for URL (already escaped by nobody: raw in, escaped out). ALONE: wide enough for the small copy.
  function attrs(url, alone) {
    const u = esc(url);
    if (!on() || !MEDIA.test(url)) return `src="${u}" loading="lazy"`;
    const more = alone && !best.has(url) && !same.has(url);
    return `src="${ready.get(url) || BLANK}" data-full="${u}"` + (ready.has(url) && !more ? "" : ` data-pic="${u}"`) + (more ? " data-alone" : "");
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
  async function keep(url, buf, type, own) {
    await tx("readwrite", (s) => s.put({ buf, type, own, at: Date.now() }, url));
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
  const wait = [];
  let busy = 0;
  function next() {
    while (busy < SLOTS && wait.length) {
      let i = 0;
      wait.forEach((j, k) => { if (j.rank < wait[i].rank) i = k; });
      const j = wait.splice(i, 1)[0];
      busy++;
      j.run().then(j.ok, j.no).finally(() => { busy--; next(); });
    }
  }
  const inTurn = (rank, url, run) => new Promise((ok, no) => { wait.push({ rank, url, run, ok, no }); next(); });

  async function piece(url, query, at, n, rank, signal) {
    for (let k = 1; ; k++) {
      try {
        return await inTurn(rank, url, async () => {
          signal?.throwIfAborted();
          const r = await fetch(`${url}?${query}at=${at}&n=${n}`, { credentials: "same-origin", signal });
          if (!r.ok) throw Object.assign(new Error(`HTTP ${r.status}`), { gone: r.status >= 400 && r.status < 500 });
          const buf = new Uint8Array(await r.arrayBuffer());
          if (!buf.length) throw new Error("empty piece");
          return { buf, total: +r.headers.get("X-Total") || 0, type: r.headers.get("Content-Type") || "image/jpeg", own: r.headers.get("X-Original") === "1" };
        });
      } catch (e) {
        if (signal?.aborted || e.gone || k >= TRIES) throw e;
        await pause(Math.min(500 * 2 ** k, 8000));      // the link is being swapped: go on from the same byte
      }
    }
  }
  // The first piece tells how long it is, the others are asked for together. GOT keeps what came when the rest is given up.
  async function pull(url, query, n, rank, signal, got = new Map()) {
    const take = async (at) => { if (!got.has(at)) got.set(at, await piece(url, query, at, n, rank, signal)); return got.get(at); };
    const first = await take(0), rest = [];
    for (let at = first.buf.length; at < first.total; at += n) rest.push(take(at));
    const parts = [first, ...(await Promise.all(rest))];
    if (parts.reduce((sum, p) => sum + p.buf.length, 0) !== first.total) { got.clear(); throw new Error("not whole"); }
    return Object.assign(new Blob(parts.map((p) => p.buf), { type: first.type }), { own: first.own });
  }

  // One copy of URL ("t" / "p"), from the device or the Mac; resolves to its blob URL.
  function copy(url, which, rank) {
    const key = `${which}|${url}`, at = which === "p" ? url : `${url}?tile`;
    if (rank === OPEN) wait.forEach((j) => { if (j.url === url) j.rank = OPEN; });
    if (!doing.has(key)) doing.set(key, (async () => {
      const had = await tx("readonly", (s) => s.get(at));
      let blob = had && had.buf && Object.assign(new Blob([had.buf], { type: had.type }), { own: had.own });
      if (!blob) {
        blob = await pull(url, `s=${which}&`, PACED || which === "t" ? WHOLE : PIECE, rank);
        blob.arrayBuffer().then((b) => keep(at, b, blob.type, blob.own)).catch(() => {});
      }
      if (blob.own) same.add(url);
      if (which === "p") best.add(url);
      if (which === "p" || !best.has(url)) ready.set(url, URL.createObjectURL(blob));
      return ready.get(url);
    })().finally(() => doing.delete(key)));
    return doing.get(key);
  }
  // The first thing to show of URL: what the device has, else its tile.
  async function load(url, rank = TILE) {
    if (ready.has(url)) return ready.get(url);
    const had = await tx("readonly", (s) => s.getKey(url));
    return ready.get(url) || copy(url, had ? "p" : "t", rank);
  }
  const sharp = (url, rank = SHARP) => (best.has(url) || same.has(url) ? Promise.resolve(ready.get(url)) : copy(url, "p", rank));

  // The original, for the image viewer; kept on the device once here. HOLD: wanted also when the viewer moves on (saving).
  function full(url, hold) {
    if (same.has(url) && ready.has(url)) return Promise.resolve(ready.get(url));
    if (!big.has(url)) {
      const at = `${url}?full`, stop = new AbortController(), job = { stop, hold: false, done: false };
      const got = half.get(url) || new Map();
      half.delete(url); half.set(url, got);
      while (half.size > 4) half.delete(half.keys().next().value);
      job.src = tx("readonly", (s) => s.get(at)).then((had) => {
        if (had && had.buf) return new Blob([had.buf], { type: had.type });
        return pull(url, "", PIECE, OPEN, stop.signal, got).then((b) => { b.arrayBuffer().then((buf) => keepFull(at, buf, b.type)).catch(() => {}); return b; });
      }).then((b) => { job.done = true; half.delete(url); return URL.createObjectURL(b); });
      job.src.catch(() => { if (big.get(url) === job) big.delete(url); });
      big.set(url, job);
      while (big.size > 4) { const [k, old] = big.entries().next().value; big.delete(k); old.src.then(URL.revokeObjectURL, () => {}); }
    }
    if (hold) big.get(url).hold = true;
    return big.get(url).src;
  }
  // The viewer went on to another picture: this one's original gives the link free, what came of it is kept for his return.
  function leave(url) {
    const job = big.get(url);
    if (!job || job.done || job.hold) return;
    big.delete(url);
    job.stop.abort();
  }

  // ------------------------------------------------------------ only what is (nearly) on screen
  const again = (img) => setTimeout(() => { if (img.isConnected && seen) { seen.unobserve(img); seen.observe(img); } }, 15000);
  function put(url, src, last) {
    document.querySelectorAll("img[data-pic]").forEach((x) => {
      if (x.dataset.pic !== url) return;
      if (last || !("alone" in x.dataset)) { x.removeAttribute("data-pic"); delete x.dataset.alone; }
      if (x.src !== src) x.src = src;
    });
  }
  async function show(img) {
    const url = img.dataset.pic;
    if (!url) return;
    try {
      put(url, await load(url), best.has(url) || same.has(url));
      if ("alone" in img.dataset) put(url, await sharp(url), true);
    } catch { again(img); }
  }
  function watch(root) {
    if (root.nodeType !== 1) return;
    if (root.matches("img[data-pic]")) seen.observe(root);
    root.querySelectorAll("img[data-pic]").forEach((x) => seen.observe(x));
  }
  // The rest of a row comes with its first picture: what lies past the row's edge meets no screen, he would wait at every swipe.
  const ROW = 12;
  function row(img) {
    const all = [...(img.closest(".rich-strip")?.querySelectorAll("img") || [])], i = all.indexOf(img);
    return all.slice(i + 1, i + ROW).filter((x) => x.dataset.pic);
  }
  seen = new IntersectionObserver((es) => {
    const now = es.filter((e) => e.isIntersecting).map((e) => e.target);
    for (const x of new Set([...now, ...now.flatMap(row)])) { seen.unobserve(x); show(x); }
  }, { rootMargin: "400px 0px" });
  new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach(watch))).observe(document.documentElement, { childList: true, subtree: true });

  return { on, attrs, load, sharp, full, leave, clear, BLANK, at: (url) => ready.get(url) };
})();
