// SPDX-License-Identifier: MIT
// Incognito chat (web/incognito.py): the header's mask button opens a full-screen conversation that is never saved.
// The room id lives only in this closure (no storage), so a refresh or a closed tab cannot find it again; closing ends
// the room on the Mac at once (also when the page goes away) and its messages are dropped there too.
// Uses app.js globals: $, esc, md, api, toast.
"use strict";

const Incognito = (() => {
  const MASK = Icon("mask");
  const BACK = Icon("left");
  let box = null, room = null, v = -1, polling = false, sending = false, msgs = [];

  function view() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "incognito";
    box.className = "inc";
    box.hidden = true;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", t("ui.incognito.title"));
    // Header: a back key (closing ends the room) and the title; composer: the chat's capsule with only what this room
    // can do (text + send: no attachments, dictation or call here).
    box.innerHTML = `<header class="inc-top"><div class="inc-bar">
        <button type="button" class="inc-back" title="${t("ui.incognito.exitTitle")}" aria-label="${t("ui.incognito.exitLabel")}">${BACK}</button>
        <div class="inc-title"><b>${t("ui.incognito.title")}</b><span>${t("ui.incognito.note")}</span></div><i class="inc-pad" aria-hidden="true"></i></div></header>
      <div class="inc-scroll"><div class="inc-list"></div></div>
      <form class="inc-dock" autocomplete="off"><div class="composer"><div class="compose-row">
        <textarea rows="1" enterkeyhint="send" placeholder="${t("ui.incognito.placeholder")}"></textarea>
        <button class="send" aria-label="${t("ui.incognito.send")}">${Icon("send")}</button>
      </div></div></form>`;
    document.body.appendChild(box);
    const ta = $("textarea", box);
    $(".inc-back", box).onclick = close;
    $(".inc-dock", box).onsubmit = (e) => { e.preventDefault(); send(); };
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); }
    });
    // Less room (the keyboard came): the last line stays in sight for whoever was at the end, as in the chat.
    const sc = $(".inc-scroll", box);
    let end = true;
    sc.addEventListener("scroll", () => { end = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 40; }, { passive: true });
    new ResizeObserver(() => { if (end) sc.scrollTop = sc.scrollHeight; }).observe(sc);
    ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 160) + "px"; });
    return box;
  }

  function paint(busy, step) {
    const list = $(".inc-list", view());
    const empty = `<div class="inc-empty"><span class="inc-mark">${MASK}</span><h2>${t("ui.incognito.title")}</h2><p>${t("ui.incognito.note")}</p></div>`;
    const rows = msgs.map((m) => m.role === "user"
      ? `<div class="msg user">${esc(m.text).replace(/\n/g, "<br>")}<span class="ts">${esc(m.ts)}</span></div>`
      : `<div class="msg tenthlegion">${md(m.text)}<span class="ts">${esc(m.ts)}</span></div>`).join("");
    const live = busy ? `<div class="inc-live"><i></i><span>${esc(step || t("ui.incognito.thinking"))}</span></div>` : "";
    list.innerHTML = msgs.length || busy ? rows + live : empty;
    const sc = $(".inc-scroll", box);
    sc.scrollTop = sc.scrollHeight;
  }

  async function poll() {
    if (polling) return;
    polling = true;
    const mine = room;
    while (room && room === mine) {
      try {
        const r = await api(`/api/incognito/${encodeURIComponent(room)}?v=${v}`, undefined, { timeout: 40000, tries: 1 });
        if (room !== mine) break;
        v = r.v;
        msgs = r.msgs;
        paint(r.busy, r.step);
      } catch (e) {
        if (room !== mine) break;
        if (/ended|400/.test(String(e.message || e))) { toast(t("ui.incognito.ended"), true); reset(); break; }
        await new Promise((ok) => setTimeout(ok, 2000));
      }
    }
    polling = false;
  }

  async function send() {
    const ta = $("textarea", view());
    const text = ta.value.trim();
    if (!text || sending || !room) return;
    sending = true;
    $(".send", box).classList.add("busy");
    try {
      const r = await api(`/api/incognito/${encodeURIComponent(room)}`, { text });
      ta.value = "";
      ta.style.height = "auto";
      v = r.v;
      msgs = r.msgs;
      paint(r.busy, r.step);
      poll();
    } catch (e) {
      toast(t("ui.incognito.sendFailed", { error: e.message || e }), true);
    } finally {
      sending = false;
      $(".send", box).classList.remove("busy");
    }
  }

  async function open() {
    if (room) { view().hidden = false; return; }
    try {
      const r = await api("/api/incognito", {});
      room = r.id;
      v = r.v;
      msgs = [];
      view().hidden = false;
      document.documentElement.dataset.incognito = "on";
      paint(false, "");
      poll();
      setTimeout(() => $("textarea", box).focus(), 50);
    } catch (e) {
      toast(t("ui.incognito.openFailed", { error: e.message || e }), true);
    }
  }

  function reset() {
    room = null;
    v = -1;
    msgs = [];
    if (box) { box.hidden = true; $(".inc-list", box).innerHTML = ""; $("textarea", box).value = ""; }
    delete document.documentElement.dataset.incognito;
  }

  // Ends the room on the Mac too, also while the page is being closed or reloaded. A beacon is for http(s) pages only: on
  // the iPhone app's tenthlegion:// it throws, and there only a keepalive request still leaves a closing page.
  function close() {
    const id = room;
    reset();
    if (!id) return;
    let told = false;
    try { told = navigator.sendBeacon("/api/incognito/end", new Blob([JSON.stringify({ id })], { type: "application/json" })); }
    catch { /* no beacon here: the request below */ }
    if (!told) api("/api/incognito/end", { id }, { keepalive: true, tries: 3 }).catch(() => {});   // ending twice is harmless
  }

  function wire() {
    const b = $("#btn-incognito");
    if (!b) return;
    b.innerHTML = MASK;
    b.hidden = false;
    b.onclick = () => (room && !box.hidden ? close() : open());
    window.addEventListener("pagehide", () => { if (room) close(); });
  }

  return { wire, open, close, active: () => !!room, _state: () => ({ room, v, msgs: msgs.length, polling }) };
})();
