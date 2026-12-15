// Desktop shell: the sidebar folds to a column of icons and unfolds, as in the ChatGPT desktop app (css/shell.css).
// Every visit starts folded, icons only; loaded in <head> so that is on <html> before the first paint.
"use strict";

const Shell = (() => {
  const root = document.documentElement;
  root.dataset.side = "closed";
  // Every form opens on the chat, as ChatGPT / Grok do (DESIGN.md 11.1); a #page link still opens that page.
  if (!location.hash) history.replaceState(history.state, "", location.pathname + location.search + "#chat");
  try { const t = localStorage.getItem("jv.theme"); if (t === "light" || t === "dark") root.dataset.theme = t; } catch { /* no storage: follow the system */ }

  function set(open) {
    root.dataset.side = open ? "open" : "closed";
    for (const b of document.querySelectorAll(".side-toggle")) b.setAttribute("aria-expanded", String(open));
    // Hand focus to the other toggle so a keyboard user is not left on a control that just slid away.
    const to = document.querySelector(open ? "#side-close" : "#side-open");
    if (document.activeElement?.classList.contains("side-toggle") && to) to.focus();
  }
  const toggle = () => set(root.dataset.side === "closed");

  // A classic scrollbar (mouse attached) narrows the scrolling body but not the fixed bars (composer, agent panel, toast):
  // --sbw moves their centre onto the message column's axis, between the sidebar and the scrollbar. Measured on the body's
  // own box, so the right margin the agent rail takes (--rail) is not counted as scrollbar.
  function gutter() {
    const b = document.body, w = `${Math.max(0, b.offsetWidth - b.clientWidth)}px`;
    if (root.style.getPropertyValue("--sbw") !== w) root.style.setProperty("--sbw", w);
  }

  function wire() {
    gutter();
    for (const b of document.querySelectorAll(".tabs button[data-page]")) b.title ||= b.querySelector("span")?.textContent || "";
    addEventListener("resize", gutter);
    if (typeof ResizeObserver === "function") new ResizeObserver(gutter).observe(document.body);
    for (const b of document.querySelectorAll(".side-toggle")) {
      b.setAttribute("aria-expanded", String(root.dataset.side !== "closed"));
      b.addEventListener("click", toggle);
      b.addEventListener("keydown", (e) => { if (!(e.metaKey || e.ctrlKey)) e.stopPropagation(); });   // arrow keys stay with the tabs; ⌘⇧S still folds
    }
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey && e.code === "KeyS") { e.preventDefault(); toggle(); }
    });
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.add("side-ready")));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();

  return { set, toggle, get open() { return root.dataset.side !== "closed"; } };
})();
