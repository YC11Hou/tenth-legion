// SPDX-License-Identifier: MIT
// Feature switches in Settings (core/features.py: GET /api/features, POST /api/features/<key>): one row per heavy feature
// with a true state (off / opening / on / closing / did not open + why). desk.js mounts them into the section each names.
"use strict";

const Features = (() => {
  const MOVING = ["starting", "stopping"];
  let items = null, failed = false, timer = 0, box = null, asked = 0;
  const line = (f) => t(`ui.features.${f.phase}`, { why: esc(f.why || t("ui.features.noReason")) });
  const row = (f) => `<div class="dk-set ft-row" data-feature="${esc(f.key)}" data-phase="${esc(f.phase)}"><div><b>${esc(f.name)}</b><small>${esc(f.note)}</small>` +
    `<small class="ft-state" role="status"><i></i><span>${line(f)} · ${esc(f.memory)}</span></small></div>` +
    `<button type="button" class="dk-switch" role="switch" aria-checked="${!!f.on}" aria-label="${esc(f.name)}"${f.phase === "stopping" ? " disabled" : ""}><i></i></button></div>`;

  function paint() {
    if (!box || !box.isConnected) return;
    const held = document.activeElement?.closest?.(".ft-row")?.dataset.feature, tab = box.dataset.features;
    const html = items ? items.filter((f) => f.tab === tab).map(row).join("")
      : `<div class="dk-set"><div><small>${t(failed ? "ui.features.unread" : "ui.desk.loading")}</small></div></div>`;
    if (box.dataset.html === html) return;
    box.dataset.html = html; box.innerHTML = html;
    if (held) [...box.querySelectorAll(".ft-row")].find((r) => r.dataset.feature === held)?.querySelector("button").focus();
  }
  const put = (f) => { items = (items || []).map((x) => (x.key === f.key ? f : x)); };

  // Read while its section is on screen: every second while something moves, else every 5 s (another device may switch it).
  async function read() {
    clearTimeout(timer);
    if (!box || !box.isConnected || !box.offsetParent) return;
    const mine = ++asked;
    try {
      const got = (await api("/api/features")).items || [];
      if (mine !== asked) return;
      for (const f of got) {
        const was = items?.find((x) => x.key === f.key);
        if (was?.phase === "starting" && f.phase === "failed") toast(`${f.name}: ${t("ui.features.failed", { why: f.why || t("ui.features.noReason") })}`, true, 6000);
      }
      items = got; failed = false;
    } catch { failed = true; if (mine !== asked) return; }
    paint();
    timer = setTimeout(read, items?.some((f) => MOVING.includes(f.phase)) ? 1000 : 5000);
  }

  async function flip(key) {
    const f = items?.find((x) => x.key === key);
    if (!f) return;
    const on = !f.on;
    asked++; clearTimeout(timer);                       // an answer on its way from before the tap is stale
    put({ ...f, on, phase: on ? "starting" : "stopping", why: "" });
    paint();
    try {
      const r = await api(`/api/features/${encodeURIComponent(key)}`, { on });
      put(r.item);
      if (r.item.warn) toast(r.item.warn, false, 6000);
    } catch (e) { put(f); toast(e.message || t("ui.features.unread"), true); }
    paint();
    timer = setTimeout(read, 800);
  }

  // The settings pane was repainted: BOX is its <div data-features="section">.
  function mount(el) {
    box = el;
    if (!el) return clearTimeout(timer);
    el.addEventListener("click", (e) => { const b = e.target.closest(".dk-switch"); if (b) { e.stopPropagation(); flip(b.closest(".ft-row").dataset.feature); } });
    paint();
    setTimeout(read, 0);
  }
  return { mount };
})();
