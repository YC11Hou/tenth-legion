// SPDX-License-Identifier: MIT
// The one table of pages for every form: which pages share an entry in the sidebar / drawer, in which order, under which name
// (DESIGN.md 4.1). An entry with several pages switches between them in the header (#page-seg); every page keeps its own #address.
"use strict";

const Pages = (() => {
  const label = (p) => t("ui.index.nav" + p[0].toUpperCase() + p.slice(1));
  const ENTRIES = [
    { id: "chat", pages: ["chat"] },
    { id: "plan", pages: ["today", "week"] },
    { id: "back", pages: ["heartbeat", "initiative", "memory"] },
  ].map((e) => ({ ...e, name: e.id === "chat" ? label("chat") : t("ui.pages." + e.id) }));
  const added = new Map();                                            // pages of the user's modules (js/modules.js): "m-<id>" -> {name, icon}
  const nameOf = (p) => (added.has(p) ? added.get(p).name : label(p));
  const of = (page) => ENTRIES.find((e) => e.pages.includes(page)) || null;
  // Hover text: the entry and what is inside it, so a folded icon says everything it holds.
  const tip = (e) => (e.pages.length > 1 ? `${e.name}: ${e.pages.map(nameOf).join(" / ")}` : e.name);

  // ROWS [{page, name, icon, entry}] follow an entry's own pages, in their order; none = the entries as they are above.
  function extend(rows) {
    for (const e of ENTRIES) e.pages = e.pages.filter((p) => !added.has(p));
    added.clear();
    for (const r of rows) { added.set(r.page, r); (ENTRIES.find((e) => e.id === r.entry) || ENTRIES[1]).pages.push(r.page); }
    if (seg) delete seg.dataset.entry;
  }

  // Added pages that do not fit the header (or come after MOST) go behind one "more" button, which then names the open one.
  const MOST = 6;
  let menu = null;
  function fit() {
    const more = seg?.querySelector("[data-more]");
    if (!more || seg.hidden) return;
    const all = [...seg.querySelectorAll("[data-seg]")], extra = all.filter((b) => added.has(b.dataset.seg)), on = all.find((b) => b.getAttribute("aria-selected") === "true");
    const tell = () => { const inside = on?.hidden; more.hidden = !extra.some((b) => b.hidden); more.classList.toggle("on", !!inside);
      more.innerHTML = inside ? `<span>${on.innerHTML}</span>` : Icon("more"); };
    extra.forEach((b) => { b.hidden = all.indexOf(b) >= MOST; });
    more.classList.remove("tight");
    tell();
    for (const b of extra.reverse()) { if (seg.scrollWidth <= seg.clientWidth + 1) break; if (!b.hidden) { b.hidden = true; tell(); } }
    more.classList.toggle("tight", seg.scrollWidth > seg.clientWidth + 1);      // only then may the open page's name be cut short
  }
  const shut = () => { if (!menu) return; menu.remove(); menu = null; seg.querySelector("[data-more]")?.setAttribute("aria-expanded", "false"); };
  function openMore(btn) {
    if (menu) return shut();
    menu = document.createElement("div");
    menu.className = "seg-menu"; menu.setAttribute("role", "menu");
    menu.innerHTML = [...seg.querySelectorAll("[data-seg][hidden]")].map((b) => `<button type="button" role="menuitem" data-to="${b.dataset.seg}"${b.getAttribute("aria-selected") === "true" ? ' aria-current="true"' : ""}>${Icon(added.get(b.dataset.seg).icon)}<span>${b.innerHTML}</span></button>`).join("");
    document.body.append(menu);
    const r = btn.getBoundingClientRect();
    menu.style.top = `${r.bottom + 8}px`;
    menu.style.left = `${Math.max(12, Math.min(r.left, innerWidth - menu.offsetWidth - 12))}px`;
    btn.setAttribute("aria-expanded", "true");
    menu.addEventListener("click", (e) => { const b = e.target.closest("[data-to]"); if (b) { shut(); pick(b.dataset.to); } });
    menu.addEventListener("keydown", (e) => {
      const d = { ArrowUp: -1, ArrowDown: 1 }[e.key], rows = [...menu.children];
      if (d) { e.preventDefault(); rows[(rows.indexOf(document.activeElement) + d + rows.length) % rows.length].focus(); }
    });
    menu.querySelector("button").focus({ preventScroll: true });
  }
  addEventListener("pointerdown", (e) => { if (menu && !menu.contains(e.target) && !e.target.closest("[data-more]")) shut(); }, true);
  addEventListener("keydown", (e) => { if (menu && e.key === "Escape") { e.stopPropagation(); shut(); seg.querySelector("[data-more]").focus(); } }, true);

  let seg = null, pick = () => {};
  function mount(el, onPick) {
    seg = el; pick = onPick;
    new ResizeObserver(() => { if (added.size) { shut(); fit(); } }).observe(el.parentElement);
    el.addEventListener("click", (e) => { const b = e.target.closest("[data-more]"); if (b) openMore(b); });
    el.addEventListener("click", (e) => { const b = e.target.closest("[data-seg]"); if (b && b.getAttribute("aria-selected") !== "true") pick(b.dataset.seg); });
    el.addEventListener("keydown", (e) => {
      const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key], all = [...el.querySelectorAll("[data-seg]:not([hidden])")], i = all.indexOf(document.activeElement);
      if (!d || i < 0) return;
      e.preventDefault();
      const to = all[(i + d + all.length) % all.length].dataset.seg;
      pick(to);
      el.querySelector(`[data-seg="${to}"]`)?.focus();
    });
  }
  // Drawn once per entry, then only the selected mark moves.
  function show(page) {
    if (!seg) return;
    const e = of(page), many = !!e && e.pages.length > 1;
    seg.hidden = !many;
    if (!many) return;
    if (seg.dataset.entry !== e.id) {
      seg.dataset.entry = e.id;
      seg.setAttribute("aria-label", e.name);
      seg.innerHTML = e.pages.map((p) => `<button type="button" role="tab" data-seg="${p}" aria-controls="page-${p}">${nameOf(p).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`)}</button>`).join("")
        + (e.pages.some((p) => added.has(p)) ? `<button type="button" class="seg-more" data-more hidden aria-haspopup="menu" aria-expanded="false" aria-label="${t("ui.modules.more")}" title="${t("ui.modules.more")}"></button>` : "");
    }
    seg.classList.toggle("fits", e.pages.some((p) => added.has(p)));
    seg.querySelectorAll("[data-seg]").forEach((b) => { const on = b.dataset.seg === page; b.setAttribute("aria-selected", String(on)); b.tabIndex = on ? 0 : -1; });
    fit();
  }

  return { ENTRIES, of, tip, label: nameOf, mount, show, extend };
})();
