// SPDX-License-Identifier: MIT
// Tenth Legion tab bar: an iOS 26 style Liquid Glass selector. The pill can be tapped, dragged or flicked across tabs;
// it follows the finger with spring physics, lifts into a magnifying lens while pressed and snaps on release.
// Taps and keys glide by CSS transition, which the compositor runs, so a page rendering at the same time cannot stall it.
// On wide windows tabbar.css turns the bar into a sidebar and hides the pill: selection is then instant.
"use strict";

const TabBar = (() => {
  const nav = document.querySelector("nav.tabs");
  const tabs = [...nav.querySelectorAll("button[data-page]")];
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const pill = document.createElement("span"), lens = document.createElement("span");
  let onSelect = () => {}, now = "", index = 0, slots = [], ready = false;
  // Springs: x follows the target position, lift goes 0 (resting) to 1 (pressed lens).
  const sx = { v: 0, x: 0, to: 0, k: 420, c: 30 }, sl = { v: 0, x: 0, to: 0, k: 520, c: 26 };
  let drag = null, raf = 0, last = 0, gliding = 0;
  const GLIDE = "transform .34s cubic-bezier(.3, 1.3, .5, 1)";
  const still = () => reduce.matches || pill.offsetParent === null;   // reduced motion, or the sidebar (pill hidden)

  // Pill + lens: the lens holds a tinted copy of the tab row, so whatever lies under the pill shows magnified and in accent.
  pill.className = "tab-pill"; pill.setAttribute("aria-hidden", "true");
  lens.className = "tab-lens";
  tabs.forEach((b) => {
    const g = document.createElement("span");
    g.className = "tab-ghost"; g.innerHTML = b.innerHTML;
    g.querySelectorAll("em, [id]").forEach((n) => (n.tagName === "EM" ? n.remove() : n.removeAttribute("id")));
    lens.appendChild(g);
  });
  pill.appendChild(lens);
  nav.prepend(pill);
  nav.setAttribute("role", "tablist");
  nav.setAttribute("aria-label", t("ui.tabbar.pages"));
  tabs.forEach((b, i) => { b.setAttribute("role", "tab"); b.id ||= "tab-" + b.dataset.entry; b.setAttribute("aria-controls", "page-" + b.dataset.page); b.dataset.i = i; });
  const entryOf = (page) => tabs.findIndex((b) => b.dataset.entry === Pages.of(page)?.id);

  function measure() {
    const nr = nav.getBoundingClientRect();
    slots = tabs.map((b) => { const r = b.getBoundingClientRect(); return { l: r.left - nr.left, w: r.width }; });
    const cs = getComputedStyle(nav), inset = parseFloat(cs.getPropertyValue("--pill-x")) || 0;
    const w = slots[0].w - 2 * inset;
    nav.style.setProperty("--pill-w", w + "px");
    lens.style.width = nr.width + "px"; lens.style.height = nr.height + "px";
    return { w, inset, top: pill.offsetTop, h: pill.offsetHeight };
  }
  let geo = { w: 0, inset: 0, top: 0, h: 0 };
  const home = (i) => slots[i].l + geo.inset;
  const lo = () => home(0), hi = () => home(tabs.length - 1);
  // iOS-style rubber band past the first/last tab.
  const band = (x) => { const a = lo(), b = hi(), d = 0.55 * geo.w; return x < a ? a - d * (1 - 1 / ((a - x) / d + 1)) : x > b ? b + d * (1 - 1 / ((x - b) / d + 1)) : x; };
  const nearest = (x) => slots.reduce((best, s, i) => (Math.abs(home(i) - x) < Math.abs(home(best) - x) ? i : best), 0);

  function paint(whole = false) {
    const lift = Math.max(0, sl.x), speed = Math.min(1, Math.abs(sx.v) / 2600);
    const scx = 1 + 0.16 * lift + 0.14 * speed, scy = 1 + 0.26 * lift - 0.08 * speed, mag = 1 + 0.12 * lift;
    pill.style.transform = `translate3d(${sx.x}px,0,0) scale(${scx},${scy})`;
    // Counter-scale the lens so the content is magnified uniformly by `mag` however the pill squashes.
    lens.style.transformOrigin = `${sx.x + geo.w / 2}px ${geo.top + geo.h / 2}px`;
    lens.style.transform = `translate3d(${-sx.x}px,${-geo.top}px,0) scale(${mag / scx},${mag / scy})`;
    nav.style.setProperty("--lift", lift.toFixed(3));
    // Cut the pill's footprint out of the real tabs so only the lens copy shows there (no doubled icons).
    const live = nearest(sx.x), half = (geo.w * scx) / 2, mid = sx.x + geo.w / 2;
    tabs.forEach((b, i) => { b.classList.toggle("near", i === live);
      const cut = (v) => (whole ? "0px" : Math.max(0, Math.min(slots[i].w, v - slots[i].l)).toFixed(2) + "px");
      b.style.setProperty("--ha", cut(mid - half)); b.style.setProperty("--hb", cut(mid + half)); });
  }

  function step(t) {
    const dt = Math.min(0.032, (t - (last || t)) / 1000) || 0.016; last = t;
    for (const s of drag && drag.moved ? [sl] : [sx, sl]) { const a = s.k * (s.to - s.x) - s.c * s.v; s.v += a * dt; s.x += s.v * dt; }
    if (drag && drag.moved) sx.v = drag.v;
    paint();
    const idle = !drag && [sx, sl].every((s) => Math.abs(s.to - s.x) < 0.3 && Math.abs(s.v) < 4);
    if (idle) { sx.x = sx.to; sl.x = sl.to; sx.v = sl.v = 0; paint(); raf = 0; last = 0; return; }
    raf = requestAnimationFrame(step);
  }
  const kick = () => { if (still()) { sx.x = sx.to; sl.x = sl.to; sx.v = sl.v = 0; paint(); return; } if (!raf) raf = requestAnimationFrame(step); };

  // Settle on the target through a compositor transition; the tabs stay uncut meanwhile (the lens copy lies exactly over them).
  function glide() {
    cancelAnimationFrame(raf); raf = 0; last = 0;
    sx.x = sx.to; sl.x = sl.to = 0; sx.v = sl.v = 0;
    if (still()) return paint();
    pill.style.transition = lens.style.transition = GLIDE;
    paint(true);
    clearTimeout(gliding); gliding = setTimeout(land, 380);
  }
  function land() { gliding = 0; pill.style.transition = lens.style.transition = ""; paint(); }
  // A press during a glide picks the pill up where it is on screen, not where it is heading.
  function hold() {
    if (!gliding) return;
    sx.x = new DOMMatrixReadOnly(getComputedStyle(pill).transform).m41;
    clearTimeout(gliding); gliding = 0; pill.style.transition = lens.style.transition = "";
  }

  function mark(i) {
    index = i;
    tabs.forEach((b, j) => { const on = j === i; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); b.tabIndex = on ? 0 : -1; });
  }

  // Programmatic selection (go, hash routing): animate unless this is the first layout.
  function select(page, animate = ready) {
    const i = Math.max(0, entryOf(page));
    now = page;
    if (Pages.of(page)) { tabs[i].dataset.page = page; tabs[i].setAttribute("aria-controls", "page-" + page); }   // the entry reopens on this page
    mark(i);
    Pages.show(page);
    if (!slots.length) geo = measure();
    sx.to = home(i);
    if (!animate) { sx.x = sx.to; sx.v = 0; paint(); ready = true; return; }
    glide();
  }

  // The pill sets off in this frame; the page renders right after it, so a slow page never holds the pill back.
  function commit(i) {
    const was = index, page = tabs[i].dataset.page;
    sx.to = home(i); glide(); mark(i);
    if (i === was) return;
    if (still()) return onSelect(page);
    requestAnimationFrame(() => setTimeout(() => { if (index === i) onSelect(page); }, 0));
  }

  nav.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || drag || still() && !reduce.matches) return;   // sidebar rows are plain buttons: the click selects
    hold();
    const nr = nav.getBoundingClientRect(), px = e.clientX - nr.left;
    const onPill = px >= sx.x && px <= sx.x + geo.w;
    drag = { id: e.pointerId, x0: e.clientX, grab: onPill ? px - sx.x : geo.w / 2, moved: false, v: 0, t: e.timeStamp, px: e.clientX, left: nr.left,
      tab: tabs.indexOf(e.target.closest("button[data-page]")) };
    nav.setPointerCapture(e.pointerId); nav.classList.add("dragging");
    sl.to = 1;
    if (onPill) { sx.to = sx.x; } else { sx.to = band(px - drag.grab); }
    kick();
  });
  nav.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (Math.abs(e.clientX - drag.x0) > 6) drag.moved = true;
    const dt = Math.max(1, e.timeStamp - drag.t);
    drag.v = 0.7 * drag.v + 0.3 * ((e.clientX - drag.px) / dt) * 1000;
    drag.t = e.timeStamp; drag.px = e.clientX;
    if (!drag.moved) return;
    // While dragging the pill sits on the finger; the spring only smooths the lift.
    sx.to = sx.x = band(e.clientX - drag.left - drag.grab);
    kick();
  });
  function release(e, cancelled) {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag; drag = null; nav.classList.remove("dragging");
    if (e.timeStamp - d.t > 80) d.v = 0;
    sx.v = d.v;
    if (cancelled) return commit(index);
    if (!d.moved) return commit(d.tab >= 0 ? d.tab : index);
    // A flick carries the pill on by its velocity (projected ~120 ms), but at most one tab past where it was let go.
    const here = nearest(sx.x), aim = nearest(sx.x + d.v * 0.12);
    commit(Math.max(here - 1, Math.min(here + 1, aim)));
  }
  nav.addEventListener("pointerup", (e) => release(e, false));
  nav.addEventListener("pointercancel", (e) => release(e, true));
  nav.addEventListener("lostpointercapture", (e) => release(e, true));
  // Keyboard: Enter/Space arrive as detail-0 clicks; arrows / Home / End move focus and select (automatic activation).
  nav.addEventListener("click", (e) => { const b = e.target.closest("button[data-page]"); if (b && (e.detail === 0 || !drag && pill.offsetParent === null)) commit(tabs.indexOf(b)); });
  nav.addEventListener("keydown", (e) => {
    const k = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1, Home: -Infinity, End: Infinity }[e.key];
    if (k === undefined) return;
    e.preventDefault();
    const i = Math.max(0, Math.min(tabs.length - 1, index + (Number.isFinite(k) ? k : k > 0 ? tabs.length : -tabs.length)));
    tabs[i].focus(); commit(i);
  });
  nav.addEventListener("contextmenu", (e) => e.preventDefault());

  new ResizeObserver(() => { geo = measure(); sx.x = sx.to = home(index); sx.v = 0; paint(); }).observe(nav);
  window.addEventListener("hashchange", () => { const p = location.hash.slice(1); if (Pages.of(p) && p !== now) onSelect(p); });

  return { init(fn) { onSelect = fn; Pages.mount(document.getElementById("page-seg"), fn); }, select, get index() { return index; } };
})();
