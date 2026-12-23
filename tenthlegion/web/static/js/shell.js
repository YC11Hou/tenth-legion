// SPDX-License-Identifier: MIT
// Desktop shell: the sidebar folds to a column of icons and unfolds, as in the ChatGPT desktop app (css/shell.css).
// Every visit starts folded, icons only; loaded in <head> so that is on <html> before the first paint.
"use strict";

const Shell = (() => {
  const root = document.documentElement;
  root.dataset.side = "closed";
  // Behind another window WebKit runs no transition and reports no resize: a row picked then would keep its old fill (design.css
  // drops them all while away), and a scrollbar that came with new messages would leave the composer off the column's axis.
  const grown = new MutationObserver(() => gutter());
  const away = () => {
    root.toggleAttribute("data-away", document.hidden);
    grown.disconnect();
    if (!document.body) return;
    gutter();
    if (document.hidden) grown.observe(document.body, { childList: true, subtree: true, characterData: true });
  };
  document.addEventListener("visibilitychange", away);
  away();
  // Every form opens on the chat, as ChatGPT / Grok do (DESIGN.md 11.1); a #page link still opens that page.
  if (!location.hash) history.replaceState(history.state, "", location.pathname + location.search + "#chat");
  try { const t = localStorage.getItem("jv.theme"); if (t === "light" || t === "dark") root.dataset.theme = t; } catch { /* no storage: follow the system */ }
  // The browser's status bar takes the page's own --bg, also when a theme chosen in settings differs from the system's.
  const statusBar = () => {
    if (!document.body) return;
    const bg = getComputedStyle(document.body).backgroundColor;
    for (const m of document.querySelectorAll('meta[name="theme-color"]')) m.content = bg;
  };
  new MutationObserver(statusBar).observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", statusBar);
  addEventListener("DOMContentLoaded", statusBar);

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

  // Folded rows show their name beside the icon as soon as the pointer or the keyboard is on them.
  function hoverNames() {
    const nav = document.querySelector("nav.tabs"), tip = document.createElement("div");
    if (!nav) return;
    tip.className = "side-tip"; tip.hidden = true; tip.setAttribute("aria-hidden", "true");
    document.body.append(tip);
    let at = null;
    const hide = () => { if (at) at.title = at.dataset.tip; at = null; tip.hidden = true; };
    const show = (e) => {
      const b = e.target.closest?.("button");
      if (b === at) return;
      hide();
      if (!b || root.dataset.side !== "closed" || !matchMedia("(min-width: 768px)").matches || !b.title) return;
      if (e.type === "focusin" && !b.matches(":focus-visible")) return;
      const r = b.getBoundingClientRect();
      at = b; b.dataset.tip = b.title; b.removeAttribute("title");   // the system's own title would come up a second later, twice the same words
      tip.textContent = b.dataset.tip; tip.style.left = `${r.right + 12}px`; tip.style.top = `${r.top + r.height / 2}px`; tip.hidden = false;
    };
    nav.addEventListener("pointerover", (e) => e.pointerType !== "touch" && show(e));
    nav.addEventListener("focusin", show);
    for (const ev of ["pointerleave", "focusout", "click"]) nav.addEventListener(ev, hide);
  }

  function wire() {
    away();
    for (const b of document.querySelectorAll(".tabs button[data-entry]")) b.title = Pages.tip(Pages.ENTRIES.find((e) => e.id === b.dataset.entry));
    hoverNames();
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
