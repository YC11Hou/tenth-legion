// The one table of pages for every form: which pages share an entry in the sidebar / drawer, in which order, under which name
// (DESIGN.md 4.1). An entry with several pages switches between them in the header (#page-seg); every page keeps its own #address.
"use strict";

const Pages = (() => {
  const label = (p) => (p === "cycle" ? "Cycle" : t("ui.index.nav" + p[0].toUpperCase() + p.slice(1)));
  const ENTRIES = [
    { id: "chat", pages: ["chat"] },
    { id: "plan", pages: ["today", "week", "cycle"] },
    { id: "back", pages: ["heartbeat", "initiative", "memory"] },
  ].map((e) => ({ ...e, name: e.id === "chat" ? label("chat") : t("ui.pages." + e.id) }));
  const of = (page) => ENTRIES.find((e) => e.pages.includes(page)) || null;
  // Hover text: the entry and what is inside it, so a folded icon says everything it holds.
  const tip = (e) => (e.pages.length > 1 ? `${e.name}: ${e.pages.map(label).join(" / ")}` : e.name);

  let seg = null, pick = () => {};
  function mount(el, onPick) {
    seg = el; pick = onPick;
    el.addEventListener("click", (e) => { const b = e.target.closest("[data-seg]"); if (b && b.getAttribute("aria-selected") !== "true") pick(b.dataset.seg); });
    el.addEventListener("keydown", (e) => {
      const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key], all = [...el.querySelectorAll("[data-seg]")], i = all.indexOf(document.activeElement);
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
      seg.innerHTML = e.pages.map((p) => `<button type="button" role="tab" data-seg="${p}" aria-controls="page-${p}">${label(p)}</button>`).join("");
    }
    seg.querySelectorAll("[data-seg]").forEach((b) => { const on = b.dataset.seg === page; b.setAttribute("aria-selected", String(on)); b.tabIndex = on ? 0 : -1; });
  }

  return { ENTRIES, of, tip, label, mount, show };
})();
