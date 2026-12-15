// Voice log: the header's voice button opens a full-screen window that shows only the voice conversation (the wake phrase on
// the Mac, Hey Siri / the call on the phone). Purely a view: the messages are the same chat.jsonl items (marked m.voice by
// web_page.mark), sent and dispatched exactly as before. One switch decides where they show: split (default) keeps them
// here and out of the main chat; merged puts them back in the main chat as before. inMain is the only filter app.js uses.
// Live orb (Orb below): while the window is open it follows the Mac ear over /api/voice/meter (web/voicemeter.py) and
// shows listening / thinking / speaking with bars that move with the mic level, so the user sees at once whether Tenth Legion hears them.
// Uses app.js globals: $, esc, S, msgHtml, renderChat, Trace, Call.
"use strict";

const VoiceLog = (() => {
  const KEY = "jv.voice.split";
  const WAVE = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/></svg>`;
  let box = null, unseen = 0, parts = null;

  // Phase -> what the dock says. hearing is listening while the user's voice is coming in; off = no meter for a few seconds.
  const PHASES = {
    off: [t("ui.voicelog.phase_off"), t("ui.voicelog.phase_offNote")],
    idle: [t("ui.voicelog.phase_idle"), t("ui.voicelog.phase_idleNote")],
    listening: [t("ui.voicelog.phase_listening"), t("ui.voicelog.phase_listeningNote")],
    hearing: [t("ui.voicelog.phase_hearing"), t("ui.voicelog.phase_hearingNote")],
    thinking: [t("ui.voicelog.phase_thinking"), t("ui.voicelog.phase_thinkingNote")],
    speaking: [t("ui.voicelog.phase_speaking"), t("ui.voicelog.phase_speakingNote")],
  };
  const Orb = (() => {
    const N = 5, W = [0.55, 0.8, 1, 0.8, 0.55];
    let es = null, raf = 0, dock = null, bars = [], phase = "off", target = 0, lv = 0, retry = 0;
    const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

    function html() {
      return `<div class="vl-live" data-phase="off" aria-live="polite"><div class="vl-live-in">
        <div class="vl-orb" aria-hidden="true"><i class="vl-halo"></i><span class="vl-bars">${"<b></b>".repeat(N)}</span></div>
        <div class="vl-state"><b>${PHASES.off[0]}</b><span>${PHASES.off[1]}</span></div></div></div>`;
    }

    function setPhase(p) {
      if (!PHASES[p]) p = "off";
      if (p === phase) return;
      phase = p;
      dock.dataset.phase = p;
      $(".vl-state b", dock).textContent = PHASES[p][0];
      $(".vl-state span", dock).textContent = PHASES[p][1];
    }

    // One frame: mic level drives listening (and faintly waiting for wake); thinking runs a travelling wave, speaking a voiced bounce.
    function frame(t) {
      raf = still() ? 0 : requestAnimationFrame(frame);
      lv += (target - lv) * (target > lv ? 0.55 : 0.18);
      const k = t / 1000;
      bars.forEach((b, i) => {
        let h;
        if (phase === "speaking") h = 0.35 + 0.5 * Math.abs(Math.sin(k * 7.3 + i * 1.3)) * (0.6 + 0.4 * Math.sin(k * 2.1 + i));
        else if (phase === "thinking") h = 0.18 + 0.32 * Math.max(0, Math.sin(k * 5 - i * 0.9));
        else if (phase === "off") h = 0.12;
        else h = 0.14 + lv * W[i] * (phase === "idle" ? 0.45 : 0.86) * (0.85 + 0.15 * Math.sin(k * 11 + i * 2));
        b.style.transform = `scaleY(${Math.min(1, h).toFixed(3)})`;
      });
      dock.style.setProperty("--lv", (phase === "off" ? 0 : lv).toFixed(3));
    }

    function connect() {
      if (es || !window.EventSource) return;
      es = new EventSource("/api/voice/meter");
      es.onmessage = (e) => {
        retry = 0;
        let m;
        try { m = JSON.parse(e.data); } catch { return; }
        setPhase(m.s);
        target = Math.max(0, Math.min(1, +m.l || 0));
        if (still()) frame(performance.now());
      };
      es.onerror = () => {      // the browser retries by itself; after a few failures in a row show "not connected"
        if (++retry >= 3) { setPhase("off"); target = 0; }
      };
    }

    function start(root) {
      dock = $(".vl-live", root);
      bars = [...dock.querySelectorAll(".vl-bars b")];
      connect();
      if (!raf) raf = requestAnimationFrame(frame);
    }

    function stop() {
      if (es) { es.close(); es = null; }
      if (raf) cancelAnimationFrame(raf);
      raf = 0; target = 0; lv = 0; retry = 0;
      if (dock) setPhase("off");
    }

    return { html, start, stop, setPhase, phase: () => phase, live: () => !!es && es.readyState === 1, feed: (m) => { setPhase(m.s); target = +m.l || 0; } };
  })();

  // voice_channel tags Doubao's own lines and the old fast tiers in their text; any other Tenth Legion line in a voice turn
  // came from the main session (the brain: answers, reports, route notices) and also shows in the main chat, whole,
  // so a cut-off spoken answer can be read there. His words and Doubao's chat stay here only.
  const OWN = new RegExp(window.t("ui.pat.voiceOwn"));
  const brain = (m) => m.role !== "user" && !OWN.test((m.text || "").trim());
  const read = () => { try { return localStorage.getItem(KEY); } catch { return null; } };
  // phone: merged, the voice turns sit in the one chat with a voice mark; the desktop keeps its window switch
  const split = () => document.documentElement.dataset.form === "phone" ? read() === "1" : read() !== "0";
  const inMain = (m) => !(m.voice && split()) || brain(m);
  const items = () => (S.chat || []).filter((m) => m.voice);

  function setSplit(on) {
    try { localStorage.setItem(KEY, on ? "1" : "0"); } catch { /* private storage: this page view only */ }
    paintSwitch();
    renderChat();
    paint(true);
  }

  function view() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "voicelog";
    box.className = "vl";
    box.hidden = true;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", t("ui.voicelog.title"));
    box.innerHTML = `<header class="vl-top"><div class="vl-bar">
        <div class="vl-title"><span class="vl-chip">${WAVE}${t("ui.voicelog.chip")}</span><div><b>${t("ui.voicelog.title")}</b><span>${t("ui.voicelog.sub")}</span></div></div>
        <div class="vl-acts">
          <button type="button" class="vl-merge" role="switch" aria-checked="false" title="${t("ui.voicelog.mergeTitle")}"><i></i><span>${t("ui.voicelog.merge")}</span></button>
          <button type="button" class="vl-call" title="${t("ui.voicelog.callTitle")}" aria-label="${t("ui.voicelog.call")}" hidden><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.6 3.5h2.6l1.4 4.1-2 1.4a12 12 0 0 0 6.4 6.4l1.4-2 4.1 1.4v2.6a2 2 0 0 1-2.2 2A17 17 0 0 1 4.6 5.7a2 2 0 0 1 2-2.2z"/></svg></button>
          <button type="button" class="vl-x" title="${t("ui.voicelog.close")}" aria-label="${t("ui.voicelog.closeLabel")}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
        </div></div></header>
      <div class="vl-scroll"><div class="vl-list"></div></div>${Orb.html()}`;
    document.body.appendChild(box);
    $(".vl-x", box).onclick = close;
    $(".vl-merge", box).onclick = () => setSplit(!split());
    const call = $(".vl-call", box);
    call.hidden = !(navigator.mediaDevices?.getUserMedia && window.WebSocket);
    call.onclick = () => Call.begin();
    const list = $(".vl-list", box);
    // Same reading aids as the main chat: trace folds remembered, steps open, images in the viewer.
    list.addEventListener("toggle", (e) => {
      const d = e.target.closest && e.target.closest("details.trace");
      if (d) d.open ? S.openTraces.add(d.dataset.id) : S.openTraces.delete(d.dataset.id);
    }, true);
    list.addEventListener("click", (e) => {
      const st = e.target.closest(".trace .st.think, .trace .st.text");
      if (st) return Trace.toggle(st, e.target);
      const img = e.target.closest(".atts img, .rich-img img, .rich-zoom");
      if (img) Lightbox.openFrom(img);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !box.hidden && $("#lightbox").hidden && !e.defaultPrevented) { e.preventDefault(); close(); }
    });
    paintSwitch();
    return box;
  }

  function paintSwitch() {
    if (box) $(".vl-merge", box).setAttribute("aria-checked", String(!split()));
  }

  // FORCE redraws even when nothing changed (after the switch flips); otherwise only a changed list is redrawn.
  function paint(force) {
    if (!box || box.hidden) return;
    const sc = $(".vl-scroll", box), atEnd = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 40;
    const now = items().map(msgHtml);
    if (!force && parts && now.join("") === parts.join("")) return;
    parts = now;
    const note = split() ? "" : `<p class="vl-note">${t("ui.voicelog.merged")}</p>`;
    $(".vl-list", box).innerHTML = now.length ? note + now.join("") : `<div class="vl-empty">${WAVE}<h2>${t("ui.voicelog.empty")}</h2>
      <p>${t("ui.voicelog.emptyHow")}</p>
      <p>${t("ui.voicelog.emptySame")}</p></div>`;
    if (atEnd || force) sc.scrollTop = sc.scrollHeight;
  }

  function badge() {
    const b = $("#btn-voicelog");
    if (b) b.dataset.unseen = unseen ? "1" : "";
  }

  function open() {
    view().hidden = false;
    document.documentElement.dataset.voicelog = "on";
    unseen = 0;
    badge();
    parts = null;
    paint(true);
    Orb.start(box);
  }

  function close() {
    if (box) box.hidden = true;
    Orb.stop();
    delete document.documentElement.dataset.voicelog;
  }

  // A chat item arrived (app.js onChatItem): a voice one updates the window, or marks the button while it is closed.
  function onItem(item, fresh) {
    if (!item.voice) return;
    if (box && !box.hidden) return paint();
    if (fresh && item.role !== "user" && split()) { unseen++; badge(); }
  }

  function wire() {
    const b = $("#btn-voicelog");
    if (!b) return;
    b.hidden = false;
    b.onclick = () => (box && !box.hidden ? close() : open());
  }

  return { wire, open, close, inMain, brain, split, setSplit, onItem, refresh: () => paint(), orb: Orb,
    active: () => !!box && !box.hidden, _state: () => ({ open: !!box && !box.hidden, split: split(), n: items().length, unseen }) };
})();
