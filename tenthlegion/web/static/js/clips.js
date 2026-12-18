// SPDX-License-Identifier: MIT
// Videos in the chat (rich.js puts them there): cover, loading progress and a retry pill on every form, and inside the
// iPhone app the bytes themselves. The app's page is tenthlegion://, every request of it one round trip through the relay, and
// the system player reads such an address 4 to 8 bytes at a time, then frame by frame: at 0.4 s a trip it never got to
// play. So there the page asks the Mac for the film's parts (lean.py stream), fetches them
// in order as long reads and hands them to the player; a film that cannot be cut, or a shell without media source, is
// fetched whole and then played. Uses esc, t, Icon, Pics.
"use strict";

const Clips = (() => {
  const FED = location.protocol === "tenthlegion:", Source = window.ManagedMediaSource || window.MediaSource;
  const LOW = 20, AHEAD = 45, KEEP = 64 << 20, QUIET = 12e3, GIVE_UP = 20e3, ADRIFT = 3e3, STUCK = 1200, TICK = 300;
  // s loaded ahead: read on below LOW, up to AHEAD; bytes kept; ms without a byte: ask again / say so / put a clock that ran on back / start one that stands over a picture it has
  const kept = new Map();       // "url|part" -> bytes of a part, the oldest given up first
  const live = new WeakMap();   // video -> its run
  const uncut = new Set();      // films the player would not take in parts: fetched whole from then on
  let held = 0;

  const boxOf = (v) => v.closest(".rv"), urlOf = (v) => v.dataset.full || v.getAttribute("src");
  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const covers = (v, a, b) => { for (let i = 0; i < v.buffered.length; i++) if (v.buffered.start(i) <= a && v.buffered.end(i) >= b) return true; return false; };
  const loaded = (v) => { let s = 0; for (let i = 0; i < v.buffered.length; i++) s += v.buffered.end(i) - v.buffered.start(i); return s; };

  function html(url) {
    const u = esc(url), cover = Pics.on?.() ? `data-cover="${u}"` : `poster="${u}?s=p"`;
    return `<div class="rv" data-rv="${FED ? "idle" : ""}"><video ${FED ? `data-full="${u}"` : `src="${u}"`} ${cover}${FED ? ` preload="none"` : ` data-bar preload="metadata"`} playsinline></video>
      <button type="button" class="rv-go" aria-label="${t("ui.rich.playVideo")}"><span class="rv-ic">${Icon("play")}${Icon("refresh")}</span><span class="rv-say"></span></button></div>`;
  }

  // ------------------------------------------------------------ what he sees: idle (cover, play), wait (progress), fail (retry)
  function say(v, state, text = "") {
    const box = boxOf(v);
    if (!box) return;
    const go = box.querySelector(".rv-go"), name = state === "fail" ? t("ui.rich.retry") : state === "idle" ? t("ui.rich.playVideo") : text;
    if (box.dataset.rv !== state) box.dataset.rv = state;
    if (go.lastElementChild.textContent !== text) go.lastElementChild.textContent = text;
    if (go.getAttribute("aria-label") !== name) go.setAttribute("aria-label", name);
  }
  function fail(v, gone) {
    stop(v);
    v.pause();
    say(v, "fail", t(gone ? "ui.rich.videoGone" : "ui.rich.videoFailed"));
  }

  // From the tap to the first picture the cover stays over the player, at its size: without one the player is a small black box.
  function veil(v) {
    const box = boxOf(v), { width, height } = v.getBoundingClientRect();
    if (v.poster) box.style.backgroundImage = `url("${v.poster}")`;
    Object.assign(v.style, { width: `${width}px`, aspectRatio: `${width} / ${height}` });
    box.classList.add("veil");
  }
  function bare(v) {
    const box = boxOf(v);
    if (!box?.classList.contains("veil")) return;
    box.classList.remove("veil");
    box.style.backgroundImage = v.style.width = v.style.aspectRatio = "";
    v.controls = true;
  }

  // While he waits for a picture: how much has come, and after GIVE_UP without anything new the retry pill. The picture
  // is there once the film moves: a player cut off from the network may go on calling itself ready, its clock running
  // over a part it does not have, so the place he was at is kept beside it.
  const place = new WeakMap(), watched = new WeakMap();
  const idle = (v) => { clearInterval(watched.get(v)); watched.delete(v); if (v.readyState > 1) bare(v); if (boxOf(v)?.dataset.rv === "wait") say(v, ""); };
  function wait(v) {
    if (watched.has(v)) return;
    let low = Infinity, still = 0, ticks = 0, runs = 0, stuck = 0, was = v.currentTime;         // ticks, not the clock: the app asleep in the background is no silence
    const look = () => {
      const run = live.get(v), got = run ? run.bytes : loaded(v), now = v.currentTime, here = !v.seeking && v.readyState > 2 && covers(v, now + .3, now - .3);
      runs = here && now > was && now < was + 1 ? runs + 1 : 0;       // twice: one step may be only where a seek landed
      if (v.seeking || Math.abs(now - was) > 1) place.set(v, now);
      was = now;
      if (!v.isConnected || v.ended || (!v.seeking && v.readyState > 1 && (runs > 1 || v.paused))) return idle(v);
      stuck = here && !runs ? stuck + TICK : 0;
      if (stuck >= STUCK) { stuck = 0; v.currentTime = now + .05; v.play().catch(() => {}); }
      low = Math.min(low, got);       // the player alone, cut off, drops what it had and finds under a second of it again: nothing new
      if (got > low + (run ? 0 : 1)) { low = got; still = 0; } else still += TICK;
      if (still >= ADRIFT && !v.seeking && now > place.get(v) + 1 && !covers(v, now + .3, now - .3)) v.currentTime = was = place.get(v);
      const pct = run ? run.pct() : v.duration ? (loaded(v) / v.duration) * 100 : 0;
      if (ticks++ > 0 || v.readyState < 2) say(v, "wait", pct >= 1 ? t("ui.rich.videoLoadingPct", { pct: Math.min(99, Math.floor(pct)) }) : t("ui.rich.videoLoading"));
      if (still > GIVE_UP) { idle(v); fail(v); }
    };
    place.set(v, was);
    watched.set(v, setInterval(look, TICK));
    look();
  }

  // ------------------------------------------------------------ bytes: one long read, taken up where it broke off
  const gone = (r) => Object.assign(new Error(`HTTP ${r.status}`), { gone: true });
  async function read(run, url, from, to, take) {      // take(bytes) for every piece of [from, to)
    for (let tries = 0; !run.over && !run.turn && from < to;) {
      const stopper = run.stopper = new AbortController();
      let quiet = setTimeout(() => stopper.abort(), QUIET);
      try {
        const r = await fetch(url, { credentials: "same-origin", headers: { Range: `bytes=${from}-${to - 1}` }, signal: stopper.signal });
        if (r.status >= 400 && r.status < 500) throw gone(r);
        if (r.status !== 206) throw new Error(`HTTP ${r.status}`);
        for (const body = r.body.getReader(); ;) {
          const { done, value } = await body.read();
          if (done || run.turn) break;
          clearTimeout(quiet);
          quiet = setTimeout(() => stopper.abort(), QUIET);
          from += value.length; run.bytes += value.length; tries = 0;
          take(value);
        }
      } catch (e) {
        if (e.gone) throw e;
      } finally {
        clearTimeout(quiet);
      }
      if (run.bad) throw run.bad;
      if (!run.over && !run.turn && from < to) await pause(Math.min(400 * 2 ** tries++, 4000));
    }
    return from >= to;
  }
  function joined(chunks, size) {
    const all = new Uint8Array(size);
    let at = 0;
    for (const c of chunks) { all.set(c, at); at += c.length; }
    return all;
  }
  function keep(key, buf) {
    if (kept.has(key)) return;
    kept.set(key, buf);
    held += buf.length;
    for (const [k, b] of kept) { if (held <= KEEP || k === key) break; kept.delete(k); held -= b.length; }
  }

  // ------------------------------------------------------------ the app: parts into a media source
  const done = (sb) => (sb.updating ? new Promise((ok, no) => { sb.addEventListener("updateend", ok, { once: true }); sb.addEventListener("error", () => no(new Error("append")), { once: true }); }) : Promise.resolve());

  async function feed(v, run, ms, film, url) {
    if (ms.readyState !== "open") await new Promise((ok) => ms.addEventListener("sourceopen", ok, { once: true }));
    const sb = ms.addSourceBuffer(film.type), list = film.parts, last = list.length - 1, half = new Map(), queued = new Set();
    const append = async (buf) => {
      try { sb.appendBuffer(buf); } catch (e) {
        if (e.name !== "QuotaExceededError") throw e;
        sb.remove(0, Math.max(.1, v.currentTime - 5));     // full: what he has seen makes room (its bytes are kept)
        await done(sb);
        sb.appendBuffer(buf);
      }
      await done(sb);
    };
    const has = (i) => covers(v, list[i][0] + list[i][1] * .25, list[i][0] + list[i][1] * .75);      // its ends may sit a frame off the playlist's
    let tail = Promise.resolve();
    const put = (i, buf) => {            // appended one after another while the read goes on
      queued.add(i);
      tail = tail.then(async () => {
        if (run.over) return;
        await append(buf);
        if (!has(i)) throw new Error("not taken");
        const s = v.buffered.start(0);
        if (!i && v.currentTime < s && s > .1 && s < 1) v.currentTime = s + .02;      // a first picture that starts late (B-frames) is where it begins
      }).catch((e) => { run.bad = run.bad || e; run.stopper?.abort(); }).then(() => queued.delete(i));
    };
    const next = run.next = (ahead = LOW) => {
      const now = v.currentTime, from = now >= film.secs - .05 ? last + 1 : Math.max(0, list.findIndex(([s, d]) => now < s + d - .02));
      return list.findIndex(([s], i) => i >= from && s < now + ahead && !queued.has(i) && !has(i));
    };
    ms.duration = film.secs;
    await append(Uint8Array.from(atob(film.head), (c) => c.charCodeAt(0)));
    while (!run.over && v.isConnected) {
      run.turn = false;
      let i = run.want = next();
      if (run.bad) throw run.bad;
      if (i < 0) {
        if (!queued.size && ms.readyState === "open" && has(last)) ms.endOfStream();
        await new Promise((ok) => { run.wake = ok; setTimeout(ok, 1000); });
        continue;
      }
      if (kept.has(`${url}|${i}`)) { put(i, kept.get(`${url}|${i}`)); await tail; continue; }
      let to = i, part = half.get(i) || { chunks: [], n: 0 };
      while (to < last && list[to + 1][0] < v.currentTime + AHEAD && !has(to + 1) && !kept.has(`${url}|${to + 1}`)) to++;
      half.set(i, part);
      run.pct = () => (run.want < 0 ? 0 : (part.n / list[run.want][3]) * 100);
      await read(run, `${url}?s=f`, list[i][2] + part.n, list[to][2] + list[to][3], (b) => {
        while (b.length) {
          const bit = b.subarray(0, list[i][3] - part.n);
          part.chunks.push(bit); part.n += bit.length; b = b.subarray(bit.length);
          if (part.n < list[i][3]) break;
          const whole = joined(part.chunks, part.n);
          half.delete(i); keep(`${url}|${i}`, whole); put(i, whole);
          if (i === to) break;
          half.set(run.want = ++i, part = { chunks: [], n: 0 });
        }
      });
    }
  }

  async function whole(v, run, url, { size, mime }) {
    const all = [];
    run.pct = () => (run.bytes / size) * 100;
    if (await read(run, url, 0, size, (b) => all.push(b))) play(v, URL.createObjectURL(new Blob(all, { type: mime })));
  }

  // A new source under the player, started at once: the tap that led here has already allowed this element to play.
  function play(v, src) {
    const old = v.src;
    v.src = src;
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    v.play().catch((e) => { if (e.name === "NotAllowedError") { idle(v); say(v, "idle"); } });
  }

  function stop(v) {
    const run = live.get(v);
    if (!run) return;
    live.delete(v);
    run.over = true;
    run.stopper?.abort();
    run.wake?.();
  }

  async function start(v) {
    const url = v.dataset.full, run = { over: false, turn: false, bytes: 0, pct: () => 0 };
    stop(v);
    live.set(v, run);
    if (!v.controls) veil(v);
    v.disableRemotePlayback = true;      // a managed source plays only with it
    const ms = Source && new Source();
    if (ms) play(v, URL.createObjectURL(ms)); else v.load();      // inside the tap
    wait(v);
    try {
      const film = await facts(run, url);
      if (run.over || !film) return;
      if (ms && film.parts && !uncut.has(url) && Source.isTypeSupported(film.type)) {
        run.fed = true;
        try { return await feed(v, run, ms, film, url); } catch (e) { if (e.gone || run.over) throw e; }
        uncut.add(url);
        run.fed = run.bad = null;
      }
      await whole(v, run, url, film);
    } catch (e) {
      if (!run.over) { idle(v); fail(v, e.gone); }
    }
  }
  async function facts(run, url) {
    for (let tries = 0; !run.over; tries++) {
      const stopper = run.stopper = new AbortController(), quiet = setTimeout(() => stopper.abort(), QUIET);
      try {
        const r = await fetch(`${url}?s=v`, { credentials: "same-origin", signal: stopper.signal });
        if (r.status >= 400 && r.status < 500) throw gone(r);
        if (r.ok) return await r.json();
      } catch (e) {
        if (e.gone) throw e;
      } finally {
        clearTimeout(quiet);
      }
      await pause(Math.min(400 * 2 ** tries, 4000));
    }
    return null;
  }

  // ------------------------------------------------------------ events of every chat video
  const isClip = (v) => v instanceof HTMLVideoElement && !!boxOf(v);
  const on = (names, fn) => names.forEach((n) => document.addEventListener(n, (e) => isClip(e.target) && fn(e.target), true));
  on(["waiting", "seeking", "stalled", "play"], (v) => { if (!v.paused || v.seeking) wait(v); });
  on(["seeking", "timeupdate"], (v) => {
    if (!v.paused && !v.ended && v.currentTime > 0 && !covers(v, v.currentTime + .3, v.currentTime - .3)) wait(v);      // no event tells of this
    const run = live.get(v);
    if (!run) return;
    run.wake?.();
    if (v.seeking && run.want >= 0 && ![-1, run.want, run.want + 1].includes(run.next())) { run.turn = true; run.stopper?.abort(); }     // what he moved to comes first
  });
  on(["error"], (v) => {
    if (!v.error || !v.getAttribute("src")) return;
    idle(v);
    if (!live.get(v)?.fed) return fail(v);
    uncut.add(v.dataset.full);
    start(v);
  });

  document.addEventListener("click", (e) => {
    const go = e.target.closest?.(".rv-go");
    if (!go) return;
    const v = go.parentElement.querySelector("video"), at = boxOf(v).dataset.rv === "fail" ? place.get(v) : v.currentTime;
    if (at > 0 && !v.ended) v.addEventListener("loadedmetadata", () => { v.currentTime = at; }, { once: true });
    if (FED) return void start(v);
    v.load();
    v.play().catch(() => {});
    wait(v);
  });

  // A phone's covers come as its pictures do, but in one piece (<= 150 KB, seven trips otherwise): asked again when the link breaks, kept on the device.
  function cover(v) {
    const url = v.dataset.cover;
    Pics.load(url, 1 << 18).then((src) => { v.poster = src; }, () => setTimeout(() => { if (v.isConnected) { seen.unobserve(v); seen.observe(v); } }, 15000));
  }
  const seen = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { seen.unobserve(e.target); cover(e.target); } }), { rootMargin: "400px 0px" });
  const find = (n) => n.nodeType === 1 && [...(n.matches("video[data-cover]") ? [n] : []), ...n.querySelectorAll("video[data-cover]")].forEach((v) => seen.observe(v));
  // The player's own controls take 15-60 ms to set up: put on once the conversation that holds it is on screen, not in the switch to it.
  const bars = () => document.querySelectorAll("video[data-bar]").forEach((v) => { v.removeAttribute("data-bar"); v.controls = true; });
  let due = 0;
  const bar = (n) => { if (!due && n.nodeType === 1 && (n.matches("video[data-bar]") || n.querySelector("video[data-bar]"))) due = setTimeout(() => requestAnimationFrame(() => setTimeout(() => { due = 0; bars(); }))); };
  new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach((n) => { find(n); bar(n); }))).observe(document.documentElement, { childList: true, subtree: true });

  return { html, urlOf };
})();
