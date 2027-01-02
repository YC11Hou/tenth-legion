// SPDX-License-Identifier: MIT
// Incognito chat (web/incognito.py): the header's mask button opens a full-screen conversation that is never saved.
// The room id lives only in this closure (no storage), so a refresh or a closed tab cannot find it again; closing ends
// the room on the Mac at once (also when the page goes away) and its messages are dropped there too.
// Uses app.js globals: $, esc, md, api, toast.
"use strict";

const Incognito = (() => {
  const MASK = Icon("mask");
  const BACK = Icon("left");
  let box = null, room = null, v = -1, polling = false, sending = false, msgs = [], atts = [], jobs = [], ai = "", end = true;

  function view() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "incognito";
    box.className = "inc";
    box.hidden = true;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", t("ui.incognito.title"));
    // Header: a back key (closing ends the room) and the title; composer: the chat's capsule with what this room
    // can do (files, text, send: no dictation or call here). The second AI's key and line are js/named.js's own.
    box.innerHTML = `<header class="inc-top"><div class="inc-bar">
        <button type="button" class="inc-back" title="${t("ui.incognito.exitTitle")}" aria-label="${t("ui.incognito.exitLabel")}">${BACK}</button>
        <div class="inc-title"><b>${t("ui.incognito.title")}</b><span>${t("ui.incognito.note")}</span></div><i class="inc-pad" aria-hidden="true"></i><button type="button" class="inc-btn inc-ai" hidden>${Named.KEY}</button></div></header>
      <div class="ai-line" role="status" hidden></div>
      <div class="inc-scroll"><div class="inc-list"></div></div>
      <form class="inc-dock" autocomplete="off"><div class="composer"><div class="att-tray" hidden></div><div class="compose-row">
        <label class="attach" role="button" tabindex="0" aria-label="${t("ui.index.attach")}">${Icon("plus")}<input type="file" class="pick" aria-hidden="true" tabindex="-1" multiple accept="${$("#file-pick").accept}"></label>
        <textarea rows="1" enterkeyhint="send" placeholder="${t("ui.incognito.placeholder")}"></textarea>
        <button class="send" aria-label="${t("ui.incognito.send")}">${Icon("send")}</button>
      </div></div></form>`;
    document.body.appendChild(box);
    const ta = $("textarea", box);
    $(".inc-back", box).onclick = close;
    $(".inc-dock", box).onsubmit = (e) => { e.preventDefault(); send(); };
    const pick = $(".pick", box);
    pick.onchange = () => { add([...pick.files]); pick.value = ""; };
    $(".attach", box).onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick.click(); } };
    $(".att-tray", box).onclick = (e) => { const b = e.target.closest(".rm"); if (b) drop(b.closest(".att").dataset.k); };
    // Files pasted or dropped here stay here: the page behind takes them for the chat.
    const mine = (e, dt) => { const f = [...(dt ? dt.files : [])]; if (!f.length) return; e.preventDefault(); e.stopPropagation(); add(f); };
    box.addEventListener("paste", (e) => mine(e, e.clipboardData));
    box.addEventListener("drop", (e) => mine(e, e.dataTransfer));
    for (const k of ["dragenter", "dragover"]) box.addEventListener(k, (e) => { e.preventDefault(); e.stopPropagation(); });
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); }
    });
    // Less room (the keyboard came): the last line stays in sight for whoever was at the end, as in the chat.
    const sc = $(".inc-scroll", box);
    sc.addEventListener("scroll", () => { end = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 40; }, { passive: true });
    new ResizeObserver(() => { if (end) sc.scrollTop = sc.scrollHeight; }).observe(sc);
    ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 160) + "px"; });
    return box;
  }

  // ---- files: up by the chat's own way, then at once into the room's folder, which goes with the room
  function add(files) {
    const id = room;
    for (const f of files) {
      if (atts.length >= MAX_ATTS) { toast(t("ui.app.maxAtts", { n: MAX_ATTS }), true); break; }
      if (f.size > MAX_FILE) { toast(t("ui.app.tooBig", { name: f.name || t("ui.app.file") }), true); continue; }
      const img = (f.type || "").startsWith("image/");
      const a = { key: Math.random().toString(36).slice(2), name: f.name || (img ? "image.png" : "file"), state: "up", url: img ? URL.createObjectURL(f) : "" };
      a.done = shrink(f, a).then((b) => upload(a, b)).then((d) => api(`/api/incognito/${encodeURIComponent(id)}/file`, { id: d.id, name: a.name }))
        .then((d) => { a.id = d.key; a.state = "ok"; })
        .catch((e) => { a.state = "err"; if (room === id) toast(t("ui.app.uploadFailed", { msg: e.message }), true, 5000); })
        .finally(() => { if (atts.includes(a)) tray(); });
      atts.push(a);
    }
    tray();
  }

  function drop(key) {
    const a = atts.find((x) => x.key === key);
    if (a && a.url) URL.revokeObjectURL(a.url);
    atts = atts.filter((x) => x.key !== key);
    tray();
  }

  function tray() {
    const el = $(".att-tray", box);
    el.hidden = !atts.length;
    el.innerHTML = trayHtml(atts);
    $(".composer", box).classList.toggle("has-att", !!atts.length);
  }

  // ---- the second AI, for this room alone (core/chatai.py)
  async function flip() {
    const a = Named.one(), next = ai ? "" : a && a.id, id = room;
    if (!a || !id) return;
    try {
      const r = await api(`/api/incognito/${encodeURIComponent(id)}/ai`, { ai: next });
      if (room === id) { take(r); toast(t(next ? "ui.incognito.saidOn" : "ui.incognito.saidOff", { name: a.name }) + (next ? t("ui.named.pictures") : ""), false, 6000); }
    } catch (e) { toast(String(e.message || e), true, 6000); }
  }

  function take(r) {
    if (r.v < v) return;                // an answer overtaken on the way
    v = r.v;
    msgs = r.msgs;
    jobs = r.jobs || [];
    ai = r.ai || "";
    paint(r.busy, r.step, r.mind);
  }

  function paint(busy, step, mind) {
    Named.draw($(".inc-ai", view()), $(".ai-line", box), !!ai, "ui.named.note", flip);
    if (ai) document.documentElement.dataset.incNamed = ai; else delete document.documentElement.dataset.incNamed;
    const list = $(".inc-list", view());
    const empty = `<div class="inc-empty"><span class="inc-mark">${MASK}</span><h2>${t("ui.incognito.title")}</h2><p>${t("ui.incognito.note")}</p><p>${t("ui.incognito.can")}</p><p>${t("ui.incognito.work")}</p><p>${t("ui.incognito.left")}</p></div>`;
    const rows = msgs.map((m) => m.role === "user"
      ? `<div class="msg user">${(m.files || []).map((n) => `<span class="inc-file">${Icon("file")}<span>${esc(n)}</span></span>`).join("")}${esc(m.text).replace(/\n/g, "<br>")}<span class="ts">${esc(m.ts)}</span></div>`
      : `<div class="msg tenthlegion">${md(m.text)}<span class="ts">${esc(m.ts)}</span></div>`).join("");
    const live = busy ? `<div class="inc-live"><i></i><span>${esc(step || t("ui.incognito.thinking"))}</span></div>${mind ? `<div class="inc-mind">${esc(mind)}</div>` : ""}` : "";
    const live2 = jobs.map((j) => `<div class="inc-live"><i></i><span>${esc(t("ui.incognito.job", { project: j.project, step: j.step }))}</span></div>`).join("");
    list.innerHTML = msgs.length || busy ? rows + live + live2 : empty;
    const sc = $(".inc-scroll", box), th = $(".inc-mind", box);
    if (th) th.scrollTop = th.scrollHeight;
    if (end) sc.scrollTop = sc.scrollHeight;        // whoever reads further up stays there
  }

  async function poll() {
    if (polling) return;
    polling = true;
    const mine = room;
    while (room && room === mine) {
      try {
        const r = await api(`/api/incognito/${encodeURIComponent(room)}?v=${v}`, undefined, { timeout: 40000, tries: 1 });
        if (room !== mine) break;
        take(r);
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
    if (!text && !atts.length || sending || !room) return;
    sending = true;
    $(".send", box).classList.add("busy");
    try {
      const id = room, sent = atts.slice();
      await Promise.all(sent.map((a) => a.done));
      if (sent.some((a) => a.state === "err")) throw new Error(t("ui.incognito.fileFailed"));
      const r = await api(`/api/incognito/${encodeURIComponent(id)}`, { text, files: sent.map((a) => a.id) });
      if (room !== id) return;
      ta.value = "";
      ta.style.height = "auto";
      for (const a of sent) drop(a.key);
      end = true;
      take(r);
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
      view().hidden = false;
      document.documentElement.dataset.incognito = "on";
      take(r);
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
    jobs = [];
    ai = "";
    for (const a of atts.slice()) drop(a.key);
    delete document.documentElement.dataset.incNamed;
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

  return { wire, open, close, add, drop, get atts() { return atts; }, active: () => !!room, _state: () => ({ room, v, msgs: msgs.length, polling }) };
})();
