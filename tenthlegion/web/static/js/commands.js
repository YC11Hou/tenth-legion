// SPDX-License-Identifier: MIT
// Slash-command palette for the dock composer (#say): the same commands Discord registers, from GET /api/chat/commands.
// Self-contained: builds its own listbox inside #dock and takes keys in the capture phase before app.js's Enter-to-send.
"use strict";

const Commands = (() => {
  const P = { items: [], ta: null, box: null, open: false, list: [], at: -1, cycle: null, dismissed: null, mute: false, loaded: 0 };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function load() {
    if (Date.now() - P.loaded < 3000) return;
    P.loaded = Date.now();
    try {
      const r = await fetch("/api/chat/commands", { credentials: "same-origin" });
      if (r.ok) { P.items = (await r.json()).items || []; if (P.open && !P.cycle) refresh(); }
    } catch (e) { P.loaded = 0; }
  }

  // Candidates for the current text: "/par" → commands, "/restart co" → that command's options; null = no palette.
  function candidates(v) {
    let m = /^\/(\S*)$/.exec(v);
    if (m) {
      const q = m[1].toLowerCase(), pre = [], sub = [];
      for (const c of P.items) {
        const n = c.name.toLowerCase();
        if (n.startsWith(q)) pre.push(c);
        else if (q && (n.includes(q) || String(c.desc).toLowerCase().includes(q))) sub.push(c);
      }
      return pre.concat(sub).map((c) => ({ ...c, line: `/${c.name} ` }));
    }
    m = /^\/(\S+) (\S*)$/.exec(v);
    const c = m && P.items.find((x) => x.name === m[1].toLowerCase() && x.options && x.options.length);
    if (!c) return null;
    return c.options.filter((o) => o.startsWith(m[2].toLowerCase()))
      .map((o) => ({ name: `${c.name} ${o}`, desc: c.arg, kind: c.kind, line: `/${c.name} ${o}` }));
  }

  function refresh() {
    const v = P.ta.value;
    if (P.dismissed !== null && v === P.dismissed) return;
    P.dismissed = null;
    const list = v.startsWith("/") ? candidates(v) : null;
    if (!list) return close();
    if (!P.items.length) load();
    P.list = list;
    P.at = list.length ? 0 : -1;
    show();
  }

  function show() {
    P.open = true;
    let html = "", kind = "";
    P.list.forEach((c, i) => {
      if (c.kind !== kind) {
        html += `${kind ? "</div>" : ""}<div role="group" class="cmd-group" aria-label="${c.kind === "skill" ? t("ui.commands.skills") : t("ui.commands.builtin")}">` +
          `<div class="cmd-head" aria-hidden="true">${c.kind === "skill" ? t("ui.commands.skills") : t("ui.commands.builtin")}</div>`;
        kind = c.kind;
      }
      html += `<div role="option" id="cmd-opt-${i}" class="cmd-opt" data-i="${i}" aria-selected="false">` +
        `<span class="cmd-name">/${esc(c.name)}</span><span class="cmd-desc">${esc(c.desc)}</span></div>`;
    });
    P.box.innerHTML = html ? html + "</div>" : `<div class="cmd-empty">${P.items.length ? t("ui.commands.noMatch") : t("ui.commands.loading")}</div>`;
    P.box.hidden = false;
    P.ta.setAttribute("aria-expanded", "true");
    mark(true);
    fit();
    halo(); setTimeout(refit, 400);
  }

  // The list ends on a whole row (12/18 review: the last command showed half): measured at the CSS height cap, the panel
  // is cut back to the last row that fits; scrolling shows the rest.
  const refit = () => { if (P.box && !P.box.hidden) { fit(); halo(); } }; window.visualViewport?.addEventListener("resize", () => { refit(); requestAnimationFrame(refit); setTimeout(refit, 400); });   // again once the composer has moved up with the keyboard
  function fit() {
    const b = P.box;
    b.style.maxHeight = ""; b.style.removeProperty("--pal-slack");
    const r = b.getBoundingClientRect(), hdr = document.querySelector("header.top"), vv = window.visualViewport, edge = b.offsetHeight - b.clientHeight;
    const vtop = vv && vv.offsetTop + vv.height <= innerHeight + 1 ? vv.offsetTop : 0, safe = hdr ? parseFloat(getComputedStyle(hdr).paddingTop) || 0 : 0;   // never above the header's lower edge, nor under the status bar with the keyboard up (the App's WKWebView reports a page offset as offsetTop, 12/18)
    const ceil = hdr ? Math.max(hdr.getBoundingClientRect().bottom, vtop ? vtop + hdr.offsetHeight : safe) + (parseFloat(getComputedStyle(b).getPropertyValue("--sp-2")) || 0) : 0;
    const phone = document.documentElement.dataset.form === "phone", room = r.bottom - ceil - edge, lim = phone ? room : Math.min(b.clientHeight, room), pad = parseFloat(getComputedStyle(b).paddingBottom) || 0, top = r.top - b.scrollTop;
    if (phone ? b.scrollHeight <= b.clientHeight + 1 && b.scrollHeight <= lim + 2 : b.scrollHeight <= lim + 2 && lim >= b.clientHeight) return;   // phone: the room up to the header is the limit, not the CSS cap
    let end = 0;
    for (const el of b.querySelectorAll(".cmd-opt")) { const y = el.getBoundingClientRect().bottom - top; if (y + pad <= lim + 0.5) end = y; }   // ends on a command, never on a lone group heading
    if (!end) return;
    const slack = phone && end + pad < b.scrollHeight - 1 ? Math.max(0, Math.floor(room - (end + pad))) : 0;   // phone: the room up to the header is painted page colour, no strip of chat above it (12/18 C118)
    if (slack) b.style.setProperty("--pal-slack", slack + "px");
    b.style.maxHeight = Math.ceil(end + pad + edge) + "px";
  }

  // The palette's top edge never slices a line of text: the line it cuts is covered whole in the page colour (--halo on the
  // panel, read by its --sh-halo); an image or a gap between lines gets no cover at all (M0003, 12/18 C81-C84).
  function halo() {
    const b = P.box, chat = document.querySelector("#chat");
    if (!b || b.hidden || !chat) return;
    const top = b.getBoundingClientRect().top - new DOMMatrix(getComputedStyle(b).transform).m42, rg = document.createRange();   // where it lands, not mid slide-in
    let cut = 0;
    for (const m of chat.querySelectorAll(".msg")) {
      const r = m.getBoundingClientRect();
      if (r.bottom <= top || r.top >= top) continue;
      const w = document.createTreeWalker(m, NodeFilter.SHOW_TEXT);
      for (let n; (n = w.nextNode());) {
        if (!n.data.trim()) continue;
        rg.selectNodeContents(n);
        for (const q of rg.getClientRects()) if (q.top < top - 0.01 && q.bottom > top + 0.5) cut = Math.max(cut, top - q.top);   // even a sliver above the edge is covered whole
      }
    }
    b.style.setProperty("--halo", `${cut ? Math.ceil(cut) + 4 : 0}px`);
  }

  function mark(scroll) {
    P.box.querySelectorAll(".cmd-opt").forEach((el) => {
      const on = +el.dataset.i === P.at;
      el.setAttribute("aria-selected", on ? "true" : "false");
      el.classList.toggle("on", on);
      if (on && scroll) {
        const b = P.box, top = el.offsetTop - 6, bot = el.offsetTop + el.offsetHeight + 6 - b.clientHeight;
        if (b.scrollTop > top) b.scrollTop = top; else if (b.scrollTop < bot) b.scrollTop = bot;
      }
    });
    if (P.at >= 0) P.ta.setAttribute("aria-activedescendant", `cmd-opt-${P.at}`);
    else P.ta.removeAttribute("aria-activedescendant");
  }

  function close() {
    if (!P.open) return;
    P.open = false; P.cycle = null; P.list = []; P.at = -1;
    P.box.hidden = true;
    P.ta.setAttribute("aria-expanded", "false");
    P.ta.removeAttribute("aria-activedescendant");
  }

  // Put the chosen line in the textarea; keep the list open (frozen) so a further Tab cycles to the next one.
  function complete(i, keepOpen) {
    const c = P.list[i];
    if (!c) return;
    P.at = i;
    P.mute = true;
    P.ta.value = c.line;
    P.ta.setSelectionRange(c.line.length, c.line.length);
    P.ta.dispatchEvent(new Event("input", { bubbles: true }));
    P.mute = false;
    if (keepOpen && P.list.length > 1) { P.cycle = c.line; mark(true); }
    else { close(); P.ta.focus(); refresh(); }
  }

  function onKey(e) {
    if (e.target !== P.ta || e.isComposing || e.keyCode === 229) return;
    const k = e.key;
    if (!P.open) {
      if (k === "Tab" && !e.shiftKey && /^\/\S*$/.test(P.ta.value)) { P.dismissed = null; refresh(); if (P.open) take(e); else return; }
      else return;
    }
    if (k === "ArrowDown" || k === "ArrowUp") {
      if (!P.list.length) return;
      take(e);
      P.at = (P.at + (k === "ArrowDown" ? 1 : -1) + P.list.length) % P.list.length;
      return P.cycle ? complete(P.at, true) : mark(true);
    }
    if (k === "Tab") {
      if (!P.list.length) return;
      take(e);
      if (P.list.length === 1) return complete(0, false);
      const step = e.shiftKey ? -1 : 1;
      return complete(P.cycle ? (P.at + step + P.list.length) % P.list.length : Math.max(P.at, 0), true);
    }
    if (k === "Enter" && !e.shiftKey) {
      const c = P.list[P.at];
      if (c && c.line.trim() !== P.ta.value.trim()) { take(e); return complete(P.at, false); }
      return close();       // already a full command: fall through to app.js and send it
    }
    if (k === "Escape") { take(e); P.dismissed = P.ta.value; close(); }
  }

  function take(e) { e.preventDefault(); e.stopImmediatePropagation(); }

  function init() {
    P.ta = document.getElementById("say");
    const dock = document.getElementById("dock");
    if (!P.ta || !dock) return;
    P.box = Object.assign(document.createElement("div"), { id: "cmd-pal", className: "cmd-pal", hidden: true });
    P.box.setAttribute("role", "listbox");
    P.box.setAttribute("aria-label", t("ui.commands.slashCommands"));
    dock.prepend(P.box);
    P.ta.setAttribute("aria-autocomplete", "list");
    P.ta.setAttribute("aria-controls", "cmd-pal");
    P.ta.setAttribute("aria-expanded", "false");
    document.addEventListener("keydown", onKey, true);
    P.ta.addEventListener("input", () => { if (!P.mute) { P.cycle = null; refresh(); } });
    P.ta.addEventListener("compositionend", () => refresh());
    P.ta.addEventListener("focus", () => load());
    P.ta.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== P.ta) close(); }, 0));
    dock.addEventListener("submit", close, true);
    addEventListener("scroll", () => { if (!P.box.hidden) { if (scrollY) fit(); halo(); } }, { capture: true, passive: true });   // the page itself scrolls when the App's keyboard comes up: refit then
    P.box.addEventListener("animationend", halo);
    P.box.addEventListener("pointerdown", (e) => e.preventDefault());      // keep focus (and the iOS keyboard) in the textarea
    P.box.addEventListener("click", (e) => { const o = e.target.closest(".cmd-opt"); if (o) complete(+o.dataset.i, false); });
    P.box.addEventListener("mousemove", (e) => {
      const o = e.target.closest(".cmd-opt");
      if (o && +o.dataset.i !== P.at) { P.at = +o.dataset.i; mark(false); }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  return { load, close, get open() { return P.open; } };
})();
