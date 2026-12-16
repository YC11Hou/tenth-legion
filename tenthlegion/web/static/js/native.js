// SPDX-License-Identifier: MIT
// The page inside a native shell (TenthLegion.app, the iPhone app) or as a home-screen web app: tab sync with the shell,
// one viewport report per load (the only view of iOS layout without a cable) and the stale-icon notice. README 4.2.9.
"use strict";

const Native = (() => {
  const shell = window.tenthlegionShell || "";
  const bridge = window.webkit?.messageHandlers?.tenthlegion;
  const app = document.querySelector("#app"), badge = document.querySelector("#chat-badge");
  const tell = (m) => { if (shell === "ios" && bridge) bridge.postMessage(m); };

  function safeArea() {
    const d = document.createElement("div");
    d.style.cssText = "position:fixed;visibility:hidden;padding:env(safe-area-inset-top) 0 env(safe-area-inset-bottom) 0;";
    document.body.appendChild(d);
    const cs = getComputedStyle(d), out = { top: parseFloat(cs.paddingTop) || 0, bottom: parseFloat(cs.paddingBottom) || 0 };
    d.remove();
    return out;
  }

  function height(css) {
    const d = document.createElement("div");
    d.style.cssText = "position:fixed;visibility:hidden;width:1px;height:" + css;
    document.body.appendChild(d);
    const h = d.getBoundingClientRect().height;
    d.remove();
    return h;
  }

  // An icon added before the status-bar fix keeps black-translucent for life: the web view stays one status bar short.
  function stale(safe, tall = screen.height, inner = innerHeight, wide = innerWidth) {
    return !shell && navigator.standalone === true && inner > wide && safe.top > 20 && Math.abs(tall - inner - safe.top) <= 2;
  }

  function report() {
    const safe = safeArea(), old = stale(safe), tabs = document.querySelector(".tabs")?.getBoundingClientRect();
    const body = { shell: shell || (navigator.standalone ? "homescreen" : "browser"), screen: [screen.width, screen.height],
      inner: [innerWidth, innerHeight], vv: window.visualViewport ? [visualViewport.height, visualViewport.offsetTop] : null, safe,
      lvh: height("100lvh"), svh: height("100svh"), tabsBottom: tabs ? tabs.bottom : null, stale: old, ua: navigator.userAgent };
    fetch("/api/client/metrics", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {});
    if (!old) return;
    try {
      if (localStorage.getItem("jv-stale-icon")) return;
      localStorage.setItem("jv-stale-icon", "1");
    } catch { /* private storage: show it this once */ }
    toast(t("ui.native.staleIcon"), true);
  }

  // TenthLegion.app: the page covers the title bar, so the shell cannot tell header from content on its own. Every half second
  // the header band's height and the controls inside it go to the shell when they change; a press there that misses
  // every control moves the window.
  let dragSent = "", dragDue = false;
  // Measured right after a frame is drawn, when layout is already clean: measuring on a bare timer forced a full
  // relayout of the whole chat twice a second.
  function dragSoon() {
    if (dragDue || document.hidden) return;
    dragDue = true;
    requestAnimationFrame(() => setTimeout(() => { dragDue = false; dragZone(); }, 0));
  }
  function dragZone() {
    const h = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--headh")) || 52;
    // Every control in the band that is really on top (an overlay such as the incognito chat covers the header's own
    // buttons and brings its own), so a press on it reaches the page instead of moving the window.
    // A control in a block content-visibility skips is off screen, so never in the band: not measured (a long chat's copy keys).
    const holes = [...document.querySelectorAll("button, a[href], input, textarea, select, [role='button'], [tabindex]:not([tabindex='-1'])")]
      .filter((e) => !e.checkVisibility || e.checkVisibility({ contentVisibilityAuto: true }))
      .map((e) => [e, e.getBoundingClientRect()]).filter(([, r]) => r.width && r.height && r.top < h && r.bottom > 0)
      .filter(([e, r]) => e.contains(document.elementFromPoint(r.left + r.width / 2, Math.min(r.top + r.height / 2, h - 1))))
      .map(([, r]) => [r.left, r.top, r.width, r.height].map(Math.round));
    const msg = JSON.stringify({ drag: { h, holes } });
    if (msg !== dragSent && bridge) { dragSent = msg; bridge.postMessage(JSON.parse(msg)); }
  }

  function start() {
    if (shell) document.documentElement.dataset.native = shell;
    if (shell === "mac") {
      dragZone(); setInterval(dragSoon, 500); addEventListener("resize", dragZone);
      // An overlay shown or hidden changes which controls are on top: report at once (same task), not on the next 0.5 s tick.
      // Two observers: a second observe on the same target would replace the first one's options.
      new MutationObserver(dragZone).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden"] });
      new MutationObserver(dragZone).observe(document.body, { childList: true });   // overlays added to <body>, not the chat's churn
    }
    // "app" shows the shell's tab bar: off in the phone form, whose drawer (js/phone.js) is the navigation.
    const up = () => !app.hidden && !(typeof Phone !== "undefined" && Phone.isPhone());
    new MutationObserver(() => tell({ page: app.dataset.page, app: up() })).observe(app, { attributes: true, attributeFilter: ["data-page", "hidden"] });
    if (badge) new MutationObserver(() => tell({ unread: !badge.hidden })).observe(badge, { attributes: true, attributeFilter: ["hidden"] });
    tell({ page: app.dataset.page, app: up() });
    if (bridge && window.I18N) bridge.postMessage({ lang: I18N.lang });   // the shells' own strings follow the page's language
    if (shell === "ios" || navigator.standalone === true) setTimeout(report, 1500);
  }

  // What this shell can do natively (iOS: "openFile" = a tenthlegion:// file in a new window opens in QuickLook,).
  const can = (cap) => (window.tenthlegionShellCaps || []).includes(cap);
  return { start, stale, can, post: tell, open: (page) => go(page) };   // post: a message to the iPhone shell (phone.js)
})();

Native.start();
