// SPDX-License-Identifier: MIT
// Hold to talk in the composer, as in WeChat: on a phone press and hold the empty input box, on a computer hold the mic
// button (or click it once to start and once to stop). Sliding up cancels. The microphone goes up in numbered 100 ms
// mu-law pieces over plain POSTs (/api/chat/voice/rec/*, any route: the app's relay, Funnel, LAN) to the Mac, which
// passes it to Doubao's online recogniser (web/voice.py Recordings): the words show as they are said, each sentence is
// fixed once its pause is heard, and there is no length limit. On release they land in the box to edit and send. On a
// weak or dead network the recording is kept on the device and finished by itself once the network is back.
// A box with text in it, or with the keyboard up, stays the system's own.
// Uses app.js globals at call time: $, sleep, toast, setSay, sendKey, attempt.
"use strict";

const Voice = (() => {
  const HOLD_MS = 350, SLOP_PX = 10, CANCEL_PX = 80, MIN_MS = 600, QUIET = .012, BARS = 24;
  const SEND_MS = 100, SLOW_S = 2.5, DONE_MS = 12000, WARM_MS = 5000, BATCH = 30, REQ_MS = 8000, END_MS = 15000, SAVE_MS = 5000, SEND_MAX = 2500;
  let st = "idle";         // idle -> starting -> live -> sending -> idle
  let box = null, stream = null, ctx = null, src = null, node = null, ticker = 0, t0 = 0, peak = null, rate = 16000;
  let wanted = false, drop = false, latched = false, levels = [], pad = null;
  let rec = null, held = [], warmed = null, acc = [], accN = 0, note = "", saved = 0, after = null;
  let said = null, kinds = new Map(), boxed = 0;      // the last recording whose words reached the box, and the kinds of input since it was empty

  const supported = () => !!(navigator.mediaDevices?.getUserMedia && (window.AudioContext || window.webkitAudioContext));
  const coarse = () => matchMedia("(pointer: coarse)").matches;
  const clock = (ms) => { const s = Math.floor(ms / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const here = () => (coarse() ? t("ui.voice.herePhone") : t("ui.voice.hereComputer"));
  const heard = () => (rec ? textOf(rec) : "");

  function panel() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "voice";
    box.className = "voice";
    box.hidden = true;
    box.setAttribute("role", "status");
    box.innerHTML = `<div class="v-card"><div class="v-text" hidden><span class="v-done"></span><span class="v-live"></span></div><div class="v-row"><div class="v-bars">${"<i></i>".repeat(BARS)}</div><div class="v-time mono"></div></div><div class="v-tip"></div></div>`;
    document.body.appendChild(box);
    return box;
  }

  function show(mode, tip) {
    const b = panel();
    b.hidden = false;
    b.dataset.mode = mode;
    $(".v-tip", b).textContent = tip;
  }

  const hide = () => { if (box) box.hidden = true; sendKey(); };

  // Fixed sentences in full colour, the one being said a little lighter: it can still change.
  function words() {
    const t = $(".v-text", panel());
    $(".v-done", t).textContent = rec ? (rec.finals || []).join("") : "";
    $(".v-live", t).textContent = rec ? rec.partial || "" : "";
    t.hidden = !heard();
    t.scrollTop = t.scrollHeight;
    sendKey();
  }

  function liveTip() {
    if (drop) return show("cancel", t("ui.voice.releaseCancel"));
    if (note) return show("live", note);
    show("live", latched ? t("ui.voice.tapToEnd") : t("ui.voice.releaseToText"));
  }

  function setDrop(on) {
    if (on === drop) return;
    drop = on;
    if (st === "live") liveTip();
  }

  function ulaw(v) {
    let x = Math.round(Math.max(-1, Math.min(1, v)) * 32635);
    const sign = x < 0 ? 0x80 : 0;
    if (sign) x = -x;
    x += 0x84;
    let exp = 7;
    for (let m = 0x4000; (x & m) === 0 && exp > 0; m >>= 1) exp--;
    return ~(sign | (exp << 4) | ((x >> (exp + 3)) & 0x0f)) & 0xff;
  }

  // Mic: average down to 16 kHz (8 kHz once the uplink falls behind), mu-law, send every 100 ms; the bars show the level.
  function capture(buf) {
    const step = ctx.sampleRate / rate, n = Math.floor(buf.length / step), out = new Uint8Array(n);
    let sum = 0;
    for (let i = 0; i < n; i++) {
      const a = Math.floor(i * step), b = Math.max(a + 1, Math.floor((i + 1) * step));
      let v = 0;
      for (let k = a; k < b; k++) v += buf[k];
      v /= b - a;
      out[i] = ulaw(v);
      sum += v * v;
    }
    meter(Math.sqrt(sum / Math.max(1, n)));
    acc.push(out);
    accN += n;
    if (accN < rate * SEND_MS / 1000) return;
    const all = new Uint8Array(accN);
    let o = 0;
    for (const x of acc) { all.set(x, o); o += x.length; }
    acc = []; accN = 0;
    rec.pieces.push({ data: all, rate });          // each piece carries the rate it was recorded at
    if (rate === 16000 && (rec.pieces.length - rec.acked) * SEND_MS / 1000 > SLOW_S) rate = 8000;   // a slow uplink: half the bytes
    if (Date.now() - saved > SAVE_MS) { saved = Date.now(); store.put(rec); }
    pump(rec);
  }

  function meter(rms) {
    peak = Math.max(peak || 0, rms);
    levels.push(rms);
    levels.shift();
    panel().classList.add("metered");
    box.querySelectorAll(".v-bars i").forEach((b, i) => { b.style.transform = `scaleY(${Math.min(1, .1 + levels[i] * 7).toFixed(3)})`; });
  }

  function quiet() {
    clearInterval(ticker);
    if (node) { node.onaudioprocess = null; node.disconnect(); }
    if (src) src.disconnect();
    if (ctx) ctx.close().catch(() => {});
    if (stream) stream.getTracks().forEach((t) => t.stop());
    ctx = stream = src = node = null;
    panel().classList.remove("metered");
  }

  // ---------------------------------------------------------------- transport
  // Plain POSTs, never a WebSocket: the iPhone app's page lives at tenthlegion://app and reaches the Mac only through the relay's
  // request frames (link/PROTOCOL.md 5), so a WebSocket never left the phone (hold-to-talk could not be transcribed
  // text"). Pieces are numbered and kept on the device until the Mac acknowledges them; one request at a time carries what
  // it lacks (a slow link sends bigger batches); every answer brings the words so far (web/voice.py Recordings).
  const newId = () => "r" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  const codecOf = (r) => (r === 8000 ? "ulaw8k" : "ulaw16k");
  const textOf = (r) => (r.finals || []).join("") + (r.partial || "");
  const secsOf = (r) => r.pieces.reduce((n, p) => n + p.data.length / p.rate, 0);

  function make(id) {
    return { owner: draftOwner, id: id || newId(), pieces: [], acked: 0, again: false, finals: [], partial: "", busy: false, fails: 0, last: 0,
             ended: false, text: undefined, err: "", base: "", shown: "", heardShown: "", sent: false, t0: Date.now(), tries: 0, gone: false };
  }

  async function post(op, q, body, ms) {
    const got = await attempt(`/api/chat/voice/rec/${op}?` + new URLSearchParams(q), { method: "POST", body: body || "" }, ms);
    if (got.r.status === 401) { if (typeof showLogin === "function") showLogin(); throw new Error(t("ui.voice.signIn")); }
    if (got.r.status !== 200 && got.r.status !== 409) throw new Error(got.data.error || t("ui.app.httpErr", { n: got.r.status }));
    return got;
  }

  function take(r, code, s) {
    if (code === 409 && !s.next && r.acked > 0) r.again = true;       // the Mac no longer has it: all again from the start
    if (typeof s.next === "number") r.acked = Math.min(s.next, r.pieces.length);
    if (!r.again || textOf(s).length >= textOf(r).length) { r.finals = s.finals || []; r.partial = s.partial || ""; }
    r.err = s.error || "";
    if (s.done) { r.text = s.text || ""; r.send = !!s.send; }     // send: the words are a command, not a draft
  }

  // Sends what the Mac lacks, then (once released) asks for the last words; stops at the first failure, retried later.
  async function pump(r) {
    if (r.busy || r.gone || r.text !== undefined) return;
    if (r.fails && Date.now() - r.last < Math.min(400 * r.fails, 3000)) return later(r);
    r.busy = true;
    if (held.includes(r)) paintHeld();
    try {
      while (!r.gone && r.text === undefined) {
        const q = { id: r.id };
        if (r.again) q.again = "1";
        let op = "", body = null;
        if (r.acked < r.pieces.length) {
          const rate0 = r.pieces[r.acked].rate, batch = [];
          for (let k = r.acked; k < r.pieces.length && batch.length < BATCH && r.pieces[k].rate === rate0; k++) batch.push(r.pieces[k].data);
          Object.assign(q, { seq: r.acked, codec: codecOf(rate0), lens: batch.map((b) => b.length).join(",") });
          body = new Uint8Array(batch.reduce((n, b) => n + b.length, 0));
          let o = 0;
          for (const b of batch) { body.set(b, o); o += b.length; }
          body = body.buffer;               // an ArrayBuffer: WebKit hands a Blob body to the app's tenthlegion:// handler as empty
          op = "audio";
        } else if (r.ended) { op = "end"; q.total = r.pieces.length; }
        else break;
        let got;
        try { got = await post(op, q, body, op === "end" ? END_MS : REQ_MS); }
        catch (e) { r.fails++; r.last = Date.now(); r.netErr = e.message; trouble(r); break; }
        r.fails = 0;
        take(r, got.r.status, got.data);
        trouble(r);
        if (r === rec && st === "live") words();
      }
    } finally { r.busy = false; if (held.includes(r)) paintHeld(); }
    if (r.text !== undefined) return landed(r);
    if (r.fails || (r.ended && r.acked >= r.pieces.length && !r.busy && r !== rec)) later(r);
  }

  // Retried on a timer that backs off, and at once when the phone says it is online or the page comes back.
  function later(r) {
    if (r.timer || r.gone) return;
    const ms = r === rec && st === "live" ? Math.min(400 * r.fails, 3000) : Math.min(2000 * 2 ** Math.min(r.tries++, 2), 8000);
    r.timer = setTimeout(() => { r.timer = 0; pump(r); }, ms);
  }

  const nudge = () => { for (const r of [rec, ...held]) if (r && !r.gone) { clearTimeout(r.timer); r.timer = 0; r.fails = 0; pump(r); } };

  function trouble(r) {
    if (r !== rec || st !== "live") return;
    const was = note;
    note = r.fails ? t("ui.voice.netSaved", { here: here() }) : r.err ? t("ui.voice.asrDropped") : "";
    if (note !== was) liveTip();
  }

  // ---------------------------------------------------------------- recordings kept on the device
  // Every recording is written to IndexedDB while it is made and until its words are in the box, so a dead network, a
  // closed app or a reload loses none of it; it is sent again by itself when the network is back.
  const store = (() => {
    let db = null;
    const open = () => db || (db = new Promise((ok, no) => {
      const q = indexedDB.open("tenthlegion-voice", 1);
      q.onupgradeneeded = () => q.result.createObjectStore("clips");
      q.onsuccess = () => ok(q.result);
      q.onerror = () => no(q.error);
    }));
    const tx = (mode, fn) => open().then((d) => new Promise((ok, no) => {
      const t = d.transaction("clips", mode), q = fn(t.objectStore("clips"));
      t.oncomplete = () => ok(q.result);
      t.onerror = () => no(t.error);
    })).catch(() => null);
    const put = (r) => {
      const n = r.pieces.reduce((a, p) => a + p.data.length, 0), buf = new Uint8Array(n);
      let o = 0;
      for (const p of r.pieces) { buf.set(p.data, o); o += p.data.length; }
      return tx("readwrite", (s) => s.put({ owner: r.owner, id: r.id, t0: r.t0, ended: r.ended, base: r.base, shown: r.shown, heardShown: r.heardShown, sent: r.sent,
        lens: r.pieces.map((p) => p.data.length), rates: r.pieces.map((p) => p.rate), buf: buf.buffer }, r.id));
    };
    const all = () => tx("readonly", (s) => s.getAll()).then((v) => v || []);
    return { put, all, del: (id) => tx("readwrite", (s) => s.delete(id)) };
  })();

  function revive(v) {
    const r = make(v.id), buf = new Uint8Array(v.buf);
    let o = 0;
    v.lens.forEach((n, i) => { r.pieces.push({ data: buf.slice(o, o + n), rate: v.rates[i] }); o += n; });
    Object.assign(r, { owner: v.owner === undefined ? "home" : v.owner, t0: v.t0, ended: true, base: v.base || "", shown: v.shown || "", heardShown: v.heardShown || "", sent: !!v.sent });
    return r;
  }

  function hold(r, why) {
    if (r.gone || held.includes(r)) return;
    held.push(r);
    r.ended = true;
    store.put(r);
    paintHeld();
    if (why) toast(why, true, 7000);
    later(r);
  }

  function forget(r) {
    r.gone = true;
    clearTimeout(r.timer);
    held = held.filter((x) => x !== r);
    store.del(r.id);
    paintHeld();
  }

  // Send pressed while words are still coming: the recording ends, its last words land in the box, then go sends the box;
  // not back within SEND_MAX (a weak network), what is shown goes. False: nothing to wait for.
  function thenSend(go) {
    if (rec && rec.owner !== draftOwner) return false;
    if (after) return true;
    if (st === "live") finish(false);
    if (st !== "sending") return false;
    after = go;
    setTimeout(() => { if (after === go) sendNow(); }, SEND_MAX);
    return true;
  }
  function sendNow() { const go = after; after = null; if (go) go(); }

  // The box was sent with a recording's words in it: when its final words come, only what was said after those is still his to send.
  function taken(text) {
    for (const r of [rec, ...held]) if (r && r.owner === draftOwner && r.heardShown && text.includes(r.heardShown)) { r.sent = true; store.put(r); }
  }
  // How TEXT came into the box, for the service log: "hold:<recording>" = its words were said into this page's mic, else
  // "keys:" and each kind of input with the most characters one of them added. The system's own dictation shows only there.
  function source(text) {
    const r = [rec, ...held].find((x) => x && x.owner === draftOwner && x.heardShown && text.includes(x.heardShown));
    const id = r ? r.id : said && said.text && text.includes(said.text) ? said.id : "";
    const keys = [...kinds].slice(0, 3).map(([k, n]) => `${k}-${n}`).join(",");
    said = null;
    boxed = 0;
    kinds.clear();
    return id ? `hold:${id}` : `keys:${keys}`;
  }
  function noteInput(e) {
    const n = $("#say").value.length - boxed, k = String(e.inputType || "set").replace(/\W/g, "").slice(0, 24);
    boxed += n;
    if (!boxed) return kinds.clear();
    kinds.set(k, Math.max(kinds.get(k) || 0, n));
  }
  function unsent(r, text) {
    const rest = text.startsWith(r.heardShown) ? text.slice(r.heardShown.length) : "";
    if (/[\p{L}\p{N}]/u.test(rest)) setSay(join(draftBox(r.owner).value.trimEnd(), rest), r.owner);
  }

  // The words are back: into the box, in place of what was shown while talking (if it is still there as it was).
  function landed(r) {
    if (r === rec && st === "sending") { settle(); return sendNow(); }
    if (r === rec) return;
    const say = draftBox(r.owner), text = r.text || "";
    if (!text && r.err) return failed(r);
    forget(r);
    report(r, "late");
    if (r.sent) return unsent(r, text);
    if (text) said = { id: r.id, text };
    if (!text) return toast(t("ui.voice.noSpeech"), true, 6000);
    if (r.shown && say.value === r.shown) setSay(join(r.base, text), r.owner);
    else if (r.heardShown && say.value.includes(r.heardShown)) setSay(say.value.replace(r.heardShown, text), r.owner);
    else setSay(join(say.value.trimEnd(), text), r.owner);
    toast(t("ui.voice.recovered"), false, 5000);
  }

  // Neither Doubao nor the Mac's own Whisper gave words: the audio stays, tried again as a new recording (twice by
  // itself, then by the retry button), never dropped without the user's word.
  function failed(r) {
    const why = r.err;
    report(r, "failed");
    store.del(r.id);
    Object.assign(r, { id: newId(), text: undefined, again: false, acked: 0, finals: [], partial: "", err: "" });
    r.auto = (r.auto || 0) + 1;
    if (!held.includes(r)) held.push(r);
    store.put(r);
    paintHeld();
    toast(t("ui.voice.notTranscribed", { why, here: here() }), true, 7000);
    if (r.auto <= 2) later(r);
  }

  function paintHeld() {
    let el = $("#voice-held");
    if (!held.length) { if (el) el.hidden = true; return; }
    if (!el) {
      el = document.createElement("div");
      el.id = "voice-held";
      el.className = "voice-held";
      el.setAttribute("role", "status");
      const row = $("#dock .compose-row");
      row.parentNode.insertBefore(el, row);
      el.addEventListener("click", (e) => {
        const b = e.target.closest("button"), r = b && held.find((x) => x.id === b.dataset.id);
        if (!r) return;
        if (b.dataset.act === "drop") forget(r);
        else { r.tries = 0; r.fails = 0; clearTimeout(r.timer); r.timer = 0; pump(r); }
      });
    }
    el.hidden = false;
    el.innerHTML = held.map((r) => `<div class="vh-item" data-id="${r.id}">${Icon("mic")}`
      + `<span class="vh-txt">${t("ui.voice.held", { time: clock(secsOf(r) * 1000), state: r.busy ? t("ui.voice.transcribing") : t("ui.voice.autoOnline") })}</span>`
      + `<button type="button" data-act="retry" data-id="${r.id}">${t("ui.voice.retry")}</button><button type="button" data-act="drop" data-id="${r.id}" aria-label="${t("ui.voice.deleteLabel")}">${t("ui.voice.delete")}</button></div>`).join("");
  }

  // One line per recording in the service log (client metrics), so a failure that never reached the Mac is still seen.
  function report(r, how) {
    const body = { kind: how === "ready" ? "voice-ready" : "dictation", how, v: 2, held: held.length, id: r.id, secs: +secsOf(r).toFixed(1), pieces: r.pieces.length, acked: r.acked,
                   fails: r.fails, again: r.again, chars: (r.text || "").length, err: r.err || r.netErr || "", ms: Date.now() - r.t0,
                   page: location.protocol === "tenthlegion:" ? "app-link" : location.protocol.replace(":", "") };
    attempt("/api/client/metrics", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, 8000).catch(() => {});
  }

  // Opening Doubao takes 1.5-2.5 s, so the recording is opened at the first touch (before the hold is certain) or when the
  // pointer reaches the mic button; unused, the Mac lets it go by itself.
  function warm() {
    if (st !== "idle" || !supported() || (warmed && Date.now() - warmed.t < WARM_MS)) return;
    warmed = { id: newId(), t: Date.now() };
    post("open", { id: warmed.id }, null, REQ_MS).catch(() => {});
  }

  async function begin() {
    if (st !== "idle") return;
    st = "starting";
    drop = false;
    peak = null;
    note = ""; acc = []; accN = 0; rate = 16000; saved = Date.now();
    rec = make(warmed && Date.now() - warmed.t < WARM_MS ? warmed.id : null);
    warmed = null;
    levels = new Array(BARS).fill(0);
    words();
    show("wait", t("ui.voice.openingMic"));
    if (!rec.pieces.length) post("open", { id: rec.id }, null, REQ_MS).catch(() => {});    // Doubao opens while the mic does
    try {
      const C = window.AudioContext || window.webkitAudioContext;
      ctx = new C();
      ctx.resume().catch(() => {});
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (ctx.state === "suspended") await ctx.resume().catch(() => {});
    } catch (e) {
      quiet();
      dropClip();
      wanted = latched = false;
      return toast(e.name === "NotAllowedError" ? t("ui.voice.micDenied") : t("ui.voice.micFailed", { error: e.message }), true, 5000);
    }
    if (!wanted) { quiet(); return dropClip(); }
    st = "live";
    t0 = Date.now();
    src = ctx.createMediaStreamSource(stream);
    node = ctx.createScriptProcessor(2048, 1, 1);
    node.onaudioprocess = (ev) => { if (st === "live") capture(ev.inputBuffer.getChannelData(0)); };
    src.connect(node);
    node.connect(ctx.destination);           // a ScriptProcessor only runs while connected; it writes silence
    if (navigator.vibrate) navigator.vibrate(15);
    const tick = () => { $(".v-time", box).textContent = clock(Date.now() - t0); };
    tick();
    liveTip();
    ticker = setInterval(tick, 250);
  }

  function finish(cancel) {
    wanted = latched = false;
    if (st === "starting") return hide();
    if (st !== "live") return;
    drop = cancel;
    stopped();
  }

  // Cancelled, too short or silent: the recording goes everywhere, the Mac's copy too.
  function dropClip() {
    const r = rec;
    rec = null;
    st = "idle";
    hide();
    if (!r) return;
    r.gone = true;
    clearTimeout(r.timer);
    store.del(r.id);
    post("cancel", { id: r.id }, null, REQ_MS).catch(() => {});
  }

  // Recording over: the rest of the audio goes up, then "end"; the Mac answers with every word once the last is fixed.
  // Words seen while talking go into the box at once; the end only corrects them. Not back within DONE_MS (a weak or
  // dead network): the recording stays on the device, the page is free again, and it finishes by itself later.
  function stopped() {
    const ms = Date.now() - t0, loud = peak === null || peak >= QUIET;
    if (accN && !drop) { const all = new Uint8Array(accN); let o = 0; for (const x of acc) { all.set(x, o); o += x.length; } rec.pieces.push({ data: all, rate }); }
    acc = []; accN = 0;
    quiet();
    if (drop) return dropClip();
    if (ms < MIN_MS) { dropClip(); return toast(t("ui.voice.tooShort")); }
    if (!loud && !heard()) { dropClip(); return toast(t("ui.voice.noSound")); }
    const r = rec, say = draftBox(r.owner);
    r.base = say.value.trimEnd();
    r.ended = true;
    if (heard()) { r.heardShown = heard(); r.shown = join(r.base, r.heardShown); setSay(r.shown, r.owner); }
    store.put(r);
    st = "sending";
    show("busy", r.fails ? t("ui.voice.reuploading") : t("ui.voice.finishing"));
    clearTimeout(r.timer); r.timer = 0;
    if (!r.busy) { r.fails = Math.min(r.fails, 1); r.last = 0; }
    pump(r);
    setTimeout(() => {
      if (rec !== r || st !== "sending") return;
      st = "idle";
      rec = null;
      hide();
      hold(r, t("ui.voice.heldNet", { time: clock(secsOf(r) * 1000), here: here() }));
      report(r, "held");
    }, DONE_MS);
  }

  const join = (base, t) => (base ? `${base} ${t}` : t);

  function settle() {
    const r = rec;
    if (st !== "sending" || !r) return;
    rec = null;
    st = "idle";
    hide();
    const say = draftBox(r.owner), text = r.text || "";
    if (!text && r.err) return failed(r);
    forget(r);
    report(r, r.again || r.fails ? "retried" : "ok");
    // A spoken command goes out by itself, but only fresh (a held recording's never does, see landed) and alone in the box.
    if (text) said = { id: r.id, text };
    if (r.send && !r.sent && !r.base && say.value === r.shown && r.owner === draftOwner && !S.atts.length) {
      setSay(text, r.owner);
      after = null;
      sendBox(true);
      return sync();
    }
    if (r.sent) unsent(r, text);
    else if (text && (!r.shown || say.value === r.shown)) setSay(join(r.base, text), r.owner);
    else if (text && r.heardShown && say.value.includes(r.heardShown)) setSay(say.value.replace(r.heardShown, text), r.owner);
    else if (!text && !r.shown) toast(r.err ? t("ui.voice.failedWhy", { error: r.err }) : t("ui.voice.missed"), !!r.err, 5000);
    if (!coarse() && text && r.owner === draftOwner) say.focus();   // on a phone the keyboard stays down, so the words and the send button are in view
    sync();
  }

  // Phone: a clear pad over the box while the box is empty and the keyboard is down, so iOS's own long press on a text
  // field (loupe, selection, paste menu) never starts. A tap on it opens the keyboard; a box with words has no pad at all.
  function sync() {
    if (pad) pad.hidden = !supported() || !coarse() || !!$("#say").value || document.activeElement === $("#say");
  }

  function wirePad(say) {
    pad = document.createElement("div");
    pad.id = "say-pad";
    pad.className = "say-pad";
    say.after(pad);
    let timer = 0, x = 0, y = 0, hold = false, moved = false;
    const disarm = () => { clearTimeout(timer); timer = 0; };
    const release = (cancel) => { hold = false; finish(cancel); };
    pad.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1 || st !== "idle") return;
      moved = false;
      warm();
      ({ clientX: x, clientY: y } = e.touches[0]);
      timer = setTimeout(() => { timer = 0; hold = wanted = true; begin(); }, HOLD_MS);
    }, { passive: true });
    pad.addEventListener("touchmove", (e) => {
      const t = e.touches[0];
      if (timer && Math.hypot(t.clientX - x, t.clientY - y) > SLOP_PX) { disarm(); moved = true; }
      if (hold) { e.preventDefault(); setDrop(y - t.clientY > CANCEL_PX); }
    }, { passive: false });
    pad.addEventListener("touchend", (e) => {
      e.preventDefault();
      if (hold) return release(drop);
      const tap = timer && !moved;
      disarm();
      if (tap) say.focus();
    });
    pad.addEventListener("touchcancel", () => { disarm(); if (hold) release(true); });
    pad.addEventListener("click", () => say.focus());
    pad.addEventListener("contextmenu", (e) => e.preventDefault());
    say.addEventListener("focus", sync);
    say.addEventListener("blur", sync);
    say.addEventListener("input", sync);
    say.addEventListener("input", noteInput);
    sync();
  }

  // Computer: hold the button, or click it once to start and once to stop.
  function wireButton(btn) {
    let at = 0, y = 0, down = false;
    btn.hidden = !supported();   // touch too: tap to start, tap again to finish, like ChatGPT's dictation mic
    btn.addEventListener("pointerenter", warm);
    btn.addEventListener("pointerdown", (e) => {
      if (e.button) return;
      e.preventDefault();
      if (latched) return finish(false);
      if (st !== "idle") return;
      btn.setPointerCapture(e.pointerId);
      at = Date.now(); y = e.clientY; down = wanted = true;
      begin();
    });
    btn.addEventListener("pointermove", (e) => { if (down) setDrop(y - e.clientY > CANCEL_PX); });
    btn.addEventListener("pointerup", () => {
      if (!down) return;
      down = false;
      if (Date.now() - at < HOLD_MS) { latched = true; if (st === "live") liveTip(); } else finish(drop);
    });
    btn.addEventListener("click", (e) => {     // the keyboard's Enter / Space
      if (e.detail) return;
      if (st === "idle") { latched = wanted = true; begin(); } else finish(false);
    });
  }

  // The same hold on the iPhone app's native box (glassdock.js): AT = down / move / up / cancel, AWAY = slid up far enough to drop it.
  function native(at, away) {
    if (at === "down") { if (st === "idle") { warm(); wanted = true; begin(); } }
    else if (at === "move") setDrop(away);
    else finish(at === "cancel" || away);
  }

  function wire() {
    wirePad($("#say"));
    wireButton($("#btn-voice"));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && (st === "starting" || st === "live")) { e.preventDefault(); finish(true); } });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden && st === "live") { toast(t("ui.voice.backgrounded"), true, 6000); finish(false); }
      else if (!document.hidden) nudge();
    });
    addEventListener("online", nudge);
    // Recordings an earlier page left unfinished (no network, the app closed): finished now, their words into the box.
    store.all().then((list) => {
      for (const v of list) { if (!held.some((r) => r.id === v.id) && (!rec || rec.id !== v.id)) { const r = revive(v); held.push(r); pump(r); } }
      paintHeld();
      // One line per phone page load, so the Mac log shows which voice transport his device runs (read back passively).
      if (location.protocol === "tenthlegion:" || coarse()) report({ id: "", pieces: [], acked: 0, fails: 0, again: false, t0: Date.now() }, "ready");
    });
  }

  return { wire, sync, native, active: () => st !== "idle", hint: () => "", held: () => held.length, nudge, saying: () => (rec && rec.owner === draftOwner && !rec.sent ? heard() : ""), thenSend, taken, source };
})();
