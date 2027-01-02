// SPDX-License-Identifier: MIT
// A second AI he may switch one conversation to (core/chatai.py: the server's list of them, none in most installs). One key in
// the header on the computer, one drawer row with a switch on the phone; while it is on, a line under the header says so on
// every form, names the third party, and switches back. The incognito room draws the same key and line for itself.
// Uses app.js globals: $, esc, api, toast; Convs, Icon, t.
"use strict";

const Named = (() => {
  const KEY = Icon("box"), ROOT = document.documentElement;
  let busy = false;

  const one = () => Convs.ais[0] || null;
  const on = () => { const a = one(); return !!a && (Convs.current() || {}).ai === a.id; };

  /** The key's state and the line under a header; the same words and shape in the chat and in an incognito room. */
  function draw(key, line, lit, note, flip) {
    const a = one();
    if (key) {
      key.hidden = !a;
      if (a) {
        key.setAttribute("aria-pressed", lit);
        key.setAttribute("aria-label", t(lit ? "ui.named.turnOff" : "ui.named.turnOn", { name: a.name }));
        key.title = key.getAttribute("aria-label");
        key.onclick = flip;
      }
    }
    line.hidden = !(a && lit);
    if (line.hidden) { line.innerHTML = ""; delete line.dataset.html; return; }
    const html = `<b>${esc(t("ui.named.on", { name: a.name }))}</b><span>${esc(t(note, { site: a.site }))}</span><button type="button" class="ai-off">${esc(t("ui.named.back"))}</button>`;
    if (line.dataset.html !== html) { line.innerHTML = html; line.dataset.html = html; }
    line.querySelector(".ai-off").onclick = flip;
  }

  function paint() {
    const a = one(), lit = on();
    draw($("#btn-named"), $("#ai-line"), lit, "ui.named.note", toggle);
    if (lit) ROOT.dataset.named = a.id; else delete ROOT.dataset.named;
    const row = $("#m-drawer [data-act=named]");
    if (row) {
      row.hidden = !a;
      if (a) { row.querySelector("span").textContent = a.name; row.setAttribute("aria-checked", lit); row.querySelector(".dk-switch").setAttribute("aria-checked", lit); }
    }
  }

  const said = (name, lit, more) => toast(t(lit ? "ui.named.saidOn" : "ui.named.saidOff", { name }) + (more ? t(more) : ""), false, lit ? 6000 : 4000);
  const clear = () => { if (ROOT.dataset.drawer) Phone.close(); };     // what follows is said on the page, not behind the drawer

  async function toggle() {
    const a = one(), id = Convs.id, next = on() ? "" : (a && a.id);
    if (!a || busy) return;
    busy = true;
    try {
      await Convs.setAi(id, next);
      paint();
      clear();
      said(a.name, !!next, next ? "ui.named.pictures" : "");
    } catch (e) {
      clear();
      toast(String(e.message || e), true, 6000);
    } finally { busy = false; }
  }

  function wire() {
    const b = $("#btn-named");
    if (b) b.innerHTML = KEY;
    document.addEventListener("convs:change", paint);
    paint();
  }

  return { wire, paint, toggle, draw, said, one, on, KEY };
})();
