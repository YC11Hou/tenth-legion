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
    halo();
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
        for (const q of rg.getClientRects()) if (q.top < top - 0.5 && q.bottom > top + 0.5) cut = Math.max(cut, top - q.top);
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
    addEventListener("scroll", () => { if (!P.box.hidden) halo(); }, { capture: true, passive: true });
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
