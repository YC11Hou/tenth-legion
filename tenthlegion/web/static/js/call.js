// A phone call with Tenth Legion (web/call.py): the phone is only a microphone and a speaker. The mic streams as 8 kHz mu-law
// (8 KB/s: the phone-to-Mac leg can be as slow as 9 KB/s) over one WebSocket; the Mac cuts utterances, runs Whisper, talks to Tenth Legion and sends its voice back as AAC.
// Barge-in is decided here, on the phone's own level meter, so playback stops the instant he speaks (no round trip).
// Opened by the Call button beside the mic, or by /#call (the the wake phrase Shortcut opens that). Uses app.js globals: $, toast.
"use strict";

const Call = (() => {
  const RATE = 8000, SEND_MS = 80, BARGE_FRAMES = 3, ECHO_MS = 400, FLOOR = 0.02, ECHO_RATIO = 2.5;
  let ws = null, ctx = null, stream = null, node = null, src = null, box = null, open = false;
  let muted = false, bye = false, out = [], pending = 0, playing = null, playT0 = 0, echo = [], loud = 0, loudT0 = 0, acc = [], accN = 0;
  let wanted = location.hash === "#call";
  if (wanted) history.replaceState(null, "", "#chat");      // #call is not a page of its own

  const MIC = '<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/>';
  const MIC_OFF = '<path d="M2 2l20 20M18.9 13.4A7 7 0 0 0 19 12v-2M5 10v2a7 7 0 0 0 11.6 5.3M15 9.3V5a3 3 0 0 0-5.9-.6M9 9v3a3 3 0 0 0 5.1 2.1M12 19v3"/>';
  const supported = () => !!(navigator.mediaDevices?.getUserMedia && window.WebSocket && (window.AudioContext || window.webkitAudioContext));

  function view() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "call";
    box.className = "call";
    box.hidden = true;
    box.innerHTML = `<div class="c-card" role="dialog" aria-label="${t("ui.call.callTenthLegion")}">
      <div class="c-seal" aria-hidden="true"><span class="seal">T</span><i class="c-ring"></i></div>
      <div class="c-state">${t("ui.call.connecting")}</div>
      <div class="c-lines"><p class="c-me"></p><p class="c-jv"></p></div>
      <button type="button" class="c-start btn primary" hidden>${t("ui.call.start")}</button>
      <div class="c-keys"><button type="button" class="c-mute" aria-pressed="false" aria-label="${t("ui.call.mute")}"><svg viewBox="0 0 24 24" aria-hidden="true">${MIC}</svg></button>
      <button type="button" class="c-end" aria-label="${t("ui.call.hangUp")}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 15.5c5-4.7 13-4.7 18 0l-2.4 2.4-3.4-1.6v-2.6a12 12 0 0 0-6.4 0v2.6l-3.4 1.6z"/></svg></button></div></div>`;
    document.body.appendChild(box);
    $(".c-end", box).onclick = hangup;
    $(".c-mute", box).onclick = () => setMute(!muted);
    $(".c-start", box).onclick = () => { $(".c-start", box).hidden = true; begin(); };
    return box;
  }

  const state = (t, mode) => { const b = view(); $(".c-state", b).textContent = t; b.dataset.mode = mode || ""; };
  const line = (who, t) => { $(who === "me" ? ".c-me" : ".c-jv", view()).textContent = t; };
  const send = (m) => { if (ws && ws.readyState === 1) ws.send(typeof m === "string" ? m : JSON.stringify(m)); };

  // Muted: the mic still runs (the stream keeps its clock) but only silence goes out, and he cannot barge in.
  function setMute(on) {
    muted = on;
    const k = $(".c-mute", view());
    k.setAttribute("aria-pressed", String(on));
    k.setAttribute("aria-label", on ? t("ui.call.unmute") : t("ui.call.mute"));
    $("svg", k).innerHTML = on ? MIC_OFF : MIC;
  }

  // The permission lives under the app in the iPhone app, under Safari in the browser.
  const micHint = () => (document.documentElement.dataset.native === "ios" || window.tenthlegionShell === "ios"
    ? t("ui.call.noMicApp") : t("ui.call.noMicSafari"));

  async function begin() {
    bye = false;
    setMute(false);
    view().hidden = false;
    open = true;
    state(t("ui.call.connecting"));
    try {
      const C = window.AudioContext || window.webkitAudioContext;
      ctx = ctx || new C();
      if (ctx.state === "suspended") await ctx.resume().catch(() => {});
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
      if (ctx.state === "suspended") await ctx.resume().catch(() => {});
      if (ctx.state !== "running") { state(t("ui.call.tapToStart")); $(".c-start", box).hidden = false; return; }
    } catch (e) {
      state(e && e.name === "NotAllowedError" ? micHint() : t("ui.call.micFailed", { error: e.message || e }), "err");
      return;
    }
    src = ctx.createMediaStreamSource(stream);
    node = ctx.createScriptProcessor(2048, 1, 1);
    node.onaudioprocess = (ev) => capture(ev.inputBuffer.getChannelData(0));
    src.connect(node);
    node.connect(ctx.destination);           // a ScriptProcessor only runs while connected; it writes silence
    connect();
  }

  function connect() {
    ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/voice/call?codec=ulaw8k`);
    ws.binaryType = "arraybuffer";
    ws.onmessage = (ev) => { try { onMsg(typeof ev.data === "string" ? JSON.parse(ev.data) : unframe(ev.data)); } catch (e) { /* not ours */ } };
    ws.onclose = () => { if (open) { state(t("ui.call.reconnecting"), "err"); setTimeout(() => open && connect(), 1500); } };
  }

  // Tenth Legion's voice comes as one binary message: "JVA1", 4-byte JSON length, JSON, AAC bytes (web/call.py frame_audio).
  function unframe(buf) {
    const v = new DataView(buf), n = v.getUint32(4), meta = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, n)));
    return { ...meta, bytes: buf.slice(8 + n) };
  }

  function onMsg(m) {
    if (m.type === "ready") state(t("ui.call.listening"), "listen");
    else if (m.type === "listening") state(t("ui.call.hearing"), "talk");
    else if (m.type === "heard") { if (m.text) line("me", m.text); state(m.text ? t("ui.call.thinking") : t("ui.call.missed"), m.text ? "think" : "listen"); }
    else if (m.type === "stop") stopAudio();
    else if (m.type === "bye") { bye = true; state(t("ui.call.bye"), "listen"); if (!playing && !pending && !out.length) setTimeout(hangup, 2500); }
    else if (m.type === "audio") play(m);
  }

  // G.711 mu-law of one sample in [-1, 1].
  function ulaw(v) {
    let x = Math.round(Math.max(-1, Math.min(1, v)) * 32635);
    const sign = x < 0 ? 0x80 : 0;
    if (sign) x = -x;
    x += 0x84;
    let exp = 7;
    for (let m = 0x4000; (x & m) === 0 && exp > 0; m >>= 1) exp--;
    return ~(sign | (exp << 4) | ((x >> (exp + 3)) & 0x0f)) & 0xff;
  }

  // Mic: average down to 8 kHz (a box filter against aliasing), mu-law, send every 80 ms; watch the level for barge-in.
  function capture(buf) {
    const step = ctx.sampleRate / RATE, n = Math.floor(buf.length / step), pcm = new Uint8Array(n);
    let sum = 0;
    for (let i = 0; i < n; i++) {
      const a = Math.floor(i * step), b = Math.max(a + 1, Math.floor((i + 1) * step));
      let v = 0;
      for (let k = a; k < b; k++) v += buf[k];
      v = muted ? 0 : v / (b - a);
      pcm[i] = ulaw(v);
      sum += v * v;
    }
    watch(Math.sqrt(sum / Math.max(1, n)));
    acc.push(pcm);
    accN += n;
    if (accN >= RATE * SEND_MS / 1000) {
      const all = new Uint8Array(accN);
      let o = 0;
      for (const a of acc) { all.set(a, o); o += a.length; }
      acc = []; accN = 0;
      if (ws && ws.readyState === 1) ws.send(all.buffer);
    }
  }

  function watch(level) {
    if (!playing) { loud = 0; return; }
    const t = performance.now();
    if (t - playT0 < ECHO_MS) { echo.push(level); return; }   // how loud our own voice still comes through
    const s = [...echo].sort((a, b) => a - b), thr = Math.max(FLOOR, ECHO_RATIO * (s[Math.floor(.9 * (s.length - 1))] || 0));
    if (level >= thr) { if (!loud) loudT0 = t; loud++; } else loud = 0;
    if (loud >= BARGE_FRAMES) {
      stopAudio();
      send({ type: "barged", ms: Math.round(performance.now() - loudT0) });
      state(window.t("ui.call.hearing"), "talk");
    }
  }

  // Speaker: lines play in order; a barge-in or the server's stop drops all of them.
  async function play(m) {
    if (m.text && m.kind === "say") line("jv", m.text);
    pending++;
    try {
      const bytes = m.bytes || Uint8Array.from(atob(m.b64), (c) => c.charCodeAt(0)).buffer;
      const audio = await ctx.decodeAudioData(bytes);
      out.push(audio);
    } catch (e) { /* undecodable: skip it */ }
    pending--;
    if (!playing) next();
  }

  function next() {
    const a = out.shift();
    if (!a) {
      if (playing !== null) { playing = null; send({ type: "playing", on: false }); if (open && !pending) state(t("ui.call.listening"), "listen"); }
      if (bye && !pending) hangup();          // he dismissed Tenth Legion: hang up once the goodbye is said
      return;
    }
    const s = ctx.createBufferSource();
    s.buffer = a;
    s.connect(ctx.destination);
    s.onended = () => { if (playing === s) { playing = false; next(); } };
    const was = !!playing;
    playing = s;
    playT0 = performance.now();
    echo = [];
    s.start();
    if (!was) send({ type: "playing", on: true });
    state(t("ui.call.speaking"), "speak");
  }

  function stopAudio() {
    out = [];
    const s = playing;
    playing = null;
    if (s) { try { s.stop(); } catch (e) { /* already ended */ } }
  }

  function hangup() {
    open = false;
    send({ type: "bye" });
    stopAudio();
    if (ws) ws.close();
    ws = null;
    if (node) node.disconnect();
    if (src) src.disconnect();
    if (stream) stream.getTracks().forEach((t) => t.stop());
    node = src = stream = null;
    if (box) box.hidden = true;
  }

  function wire() {
    const b = $("#btn-call");
    if (!supported()) { if (b) b.hidden = true; return; }
    if (b) { b.hidden = false; b.onclick = () => (open ? hangup() : begin()); }
    document.addEventListener("visibilitychange", () => { if (document.hidden && open) hangup(); });
    if (wanted) { wanted = false; begin(); }
  }

  return { wire, begin, hangup, active: () => open, _state: () => ({ open, playing: !!playing, queued: out.length }) };
})();
