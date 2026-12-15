// Phone form (phone browser and the iPhone app), laid out the way the ChatGPT / Grok iOS apps are: the chat is home, every
// other page and the running agents live in a side drawer that follows the finger, the composer sits on the bottom edge
// with send always at its right end; the voice call is a row of the drawer. <html data-form> is "phone" or "desktop" (set here in
// <head>, before the first paint); css/phone.css draws the phone form, desktop keeps css/shell.css. README 4.2.18.
// Uses app.js globals at call time: $, $$, go, S, esc, toast, Jobs, VoiceLog, Incognito, Call, wallHm.
"use strict";

const Phone = (() => {
  const root = document.documentElement;
  const narrow = matchMedia("(max-width: 600px)");
  const isPhone = () => root.dataset.native === "ios" || (root.dataset.native !== "mac" && narrow.matches);
  const form = () => { root.dataset.form = isPhone() ? "phone" : "desktop"; };
  form();
  narrow.addEventListener("change", () => { form(); if (!isPhone()) close(true); tellShell(); });

  const caps = () => window.tenthlegionShellCaps || [];
  // The shell is reached only through Native (static/js/native.js), the one page <-> shell interface.
  const post = (m) => typeof Native !== "undefined" && Native.post && Native.post(m);
  // A light tap on the shell's Taptic Engine (iPhone app build with the haptic cap); a short buzz elsewhere where supported.
  function buzz(kind = "light") {
    if (caps().includes("haptic")) post({ haptic: kind });
    else if (navigator.vibrate && root.dataset.native !== "ios") navigator.vibrate(kind === "light" ? 6 : 12);
  }

  const ICON = {
    menu: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h16M4 16h10"/></svg>',
    find: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 11.5a9 9 0 1 0-13.1 8.5L2.5 21.5 4 16.1"/><circle cx="15.5" cy="15.5" r="4"/><path d="m21.5 21.5-3-3"/></svg>',
    chat: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/></svg>',
    phone: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h3l2 5-2.5 1.5a11 11 0 0 0 6 6L15 14l5 2v3a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2"/></svg>',
    plus: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
    compose: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.4 3.6a2 2 0 0 1 2.9 2.9L7 18.8l-4 1 1-4Z"/></svg>',
    gear: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/></svg>',
  };
  const icon = (entry) => document.querySelector(`nav.tabs button[data-entry="${entry}"] svg`)?.outerHTML || "";

  let drawer, scrim, width = 300, open = 0, drag = null;

  // ---------------------------------------------------------------- the drawer

  function build() {
    drawer = document.createElement("aside");
    drawer.className = "m-drawer"; drawer.id = "m-drawer"; drawer.setAttribute("aria-label", t("ui.phone.nav")); drawer.inert = true;
    const act = (a, ic, name) => `<button type="button" class="md-item" data-act="${a}">${ic}<span>${name}</span></button>`;
    const canCall = typeof Call !== "undefined" && navigator.mediaDevices?.getUserMedia && window.WebSocket;
    // The sidebar's groups, order and names (js/pages.js): actions | pages, then Recents; the running agents follow (a rail on the computer).
    drawer.innerHTML = `<div class="md-scroll" id="md-list">
        <div class="md-group" data-sec="do">${act("new", ICON.compose, t("ui.phone.newChat"))}${act("search", ICON.find, t("ui.phone.searchChats"))}${canCall ? act("call", ICON.phone, t("ui.phone.voiceCall")) : ""}</div>
        <hr class="md-rule" aria-hidden="true">
        <div class="md-group" data-sec="pages">${Pages.ENTRIES.map((e) => `<button type="button" class="md-item" data-entry="${e.id}">${icon(e.id)}<span>${e.name}</span>${e.id === "chat" ? '<em class="md-dot" hidden></em>' : ""}</button>`).join("")}</div>
        <div class="md-recent" id="md-recent"></div>
        <div class="md-label" id="md-agents-h">Agent</div>
        <div class="md-group md-agents" id="md-agents"></div>
      </div>
      <div class="md-foot"><span class="md-state" id="md-state"></span>
        <button type="button" class="md-gear" data-act="settings" aria-label="${t("ui.phone.settings")}">${ICON.gear}</button></div>`;
    scrim = document.createElement("div");
    scrim.className = "m-scrim";
    document.body.append(scrim, drawer);
    drawer.addEventListener("click", onPick);
    scrim.addEventListener("click", () => close());
    // Recent (convs.js): picking a conversation shows the chat and puts the drawer away; View all opens over it.
    Convs.mount(drawer.querySelector("#md-recent"), { form: "phone", limit: 8 });
    drawer.querySelector("#md-recent").addEventListener("click", (e) => {
      if (!e.target.closest("button, [role=button]") || e.defaultPrevented) return;
      setTimeout(() => { close(); if (!document.querySelector(".cv-sheet:not([hidden]), .cv-panel:not([hidden])") && S.page !== "chat") go("chat"); }, 0);
    });
  }

  // Shown page, unread dot, the agents running now and the connection line: read fresh every time the drawer opens; the
  // agents again whenever a list lands while it is open (jobs.js jobs:change).
  function paint() {
    const page = $("#app")?.dataset.page;
    drawer.querySelectorAll("[data-entry]").forEach((b) => b.classList.toggle("on", b.dataset.entry === Pages.of(page)?.id));
    drawer.querySelector(".md-dot").hidden = $("#chat-badge")?.hidden !== false;
    paintAgents();
    const live = $("#live")?.classList.contains("on");
    $("#md-state").textContent = live ? t("ui.phone.connected") : t("ui.phone.connecting");
    $("#md-state").classList.toggle("off", !live);
    fit();
  }

  // As wide as its rows need, not a share of the screen: the widest row decides, between 216 px and the computer's 248 px (and
  // never over two thirds of a small phone); a longer title ends in "…", so the conversation beside it stays in sight.
  const MIN_W = 216, MAX_W = 248;
  function fit() {
    drawer.classList.add("md-fit");
    const need = Math.ceil(drawer.getBoundingClientRect().width);
    drawer.classList.remove("md-fit");
    width = Math.min(Math.max(MIN_W, need), MAX_W, Math.round(innerWidth * 2 / 3));
  }

  // No list yet reads "loading", never "none running"; an agent the resource governor froze is marked paused.
  let agentsHtml = "";
  function paintAgents() {
    const rows = (typeof Jobs !== "undefined" ? Jobs.rows || [] : []).filter((r) => r.status === "running" || r.status === "queued");
    const now = Date.now() / 1000, frozen = (r) => r.paused && r.status === "running", held = rows.filter(frozen).length, on = rows.length - held;
    const count = [on ? t("ui.phone.running", { n: on }) : "", held ? t("ui.phone.nPaused", { n: held }) : ""].filter(Boolean).join(" · ");
    $("#md-agents-h").innerHTML = `Agent${count ? `<span class="md-n">${count}</span>` : ""}`;
    const html = rows.length ? rows.map((r) => {
      const who = r.actor || `${r.project} · ${r.seq ? t("ui.phone.seqNo", { n: r.seq }) : ""}`;
      const t0 = r.paused ? now - (r.secs || 0) : r.started - ((r.now || now) - now);
      return `<button type="button" class="md-job" data-job-open="${esc(r.id)}"><i class="md-live${frozen(r) ? " held" : ""}" aria-hidden="true"></i><span class="md-jt"><b>${esc(who)}</b><small>${esc(r.task || "")}</small></span><span class="md-el">${frozen(r) ? `<b>${t("ui.phone.paused")}</b>` : ""}${t("ui.phone.minutes", { n: Math.max(1, Math.round((now - t0) / 60)) })}</span></button>`;
    }).join("") : `<p class="md-none">${t(typeof Jobs !== "undefined" && Jobs.at ? "ui.phone.noAgents" : "ui.phone.agentsLoading")}</p>`;
    if (html !== agentsHtml) $("#md-agents").innerHTML = agentsHtml = html;   // unchanged: the row under his finger stays
  }

  function onPick(e) {
    const b = e.target.closest("[data-entry], [data-act], [data-job-open]");
    if (!b) return;
    buzz("light");
    if (b.dataset.entry) { close(); const to = document.querySelector(`nav.tabs button[data-entry="${b.dataset.entry}"]`).dataset.page; if (S.page !== to) go(to); return; }   // the entry's last open page (tabbar.js)
    if (b.dataset.jobOpen) { close(); Jobs.openJob(b.dataset.jobOpen); return; }
    const a = b.dataset.act;
    close();
    if (a === "new") Convs.newChat();
    else if (a === "search") { close(true); Convs.openSearch(""); }
    else if (a === "voicelog") typeof VoiceLog !== "undefined" && VoiceLog.open();
    else if (a === "call") typeof Call !== "undefined" && Call.begin();
    else if (a === "settings") typeof Desk !== "undefined" ? Desk.openMenu() : post({ settings: true });   // the shared settings, as on the computer
  }

  // p: 0 closed. 1 open. Main content, header and composer slide right with the drawer (ChatGPT), never by more than its width.
  function set(p, animate) {
    open = Math.max(0, Math.min(1, p));
    root.classList.toggle("m-anim", !!animate);
    root.style.setProperty("--m-open", open.toFixed(4));
    root.style.setProperty("--m-dw", width + "px");
    if (open > 0) root.dataset.drawer = drag ? "drag" : "open";
  }

  function show() {
    if (!isPhone()) return;
    paint();
    drawer.inert = false;
    set(1, true);
    root.dataset.drawer = "open";
    buzz("light");
  }

  function close(instant) {
    if (!drawer) return;
    drawer.inert = true;
    if (document.activeElement && drawer.contains(document.activeElement)) document.activeElement.blur();
    set(0, !instant);
    const done = () => { if (open === 0) { delete root.dataset.drawer; root.classList.remove("m-anim"); } };
    if (instant) done(); else setTimeout(done, 300);
  }

  // ---------------------------------------------------------------- gestures

  // Where a sideways drag belongs to something else: content that scrolls sideways, overlays, the composer's text.
  const OWN = "pre, table, .mind-tabs, .att-tray, .lb-thumbs, .xterm, .msg .atts, input[type=range], textarea:focus";
  const covered = () => !!document.querySelector("#sheet:not([hidden]), #lightbox:not([hidden]), .voice:not([hidden]), .call:not([hidden]), .inc:not([hidden]), .vl:not([hidden]), .fv:not([hidden])");

  function wireGestures() {
    document.addEventListener("touchstart", (e) => {
      if (!isPhone() || e.touches.length !== 1 || ($("#app")?.hidden ?? true)) return;
      const t = e.touches[0], inDrawer = drawer.contains(e.target) || e.target === scrim;
      if (!open && (covered() || e.target.closest(OWN))) return;
      if (open && !inDrawer) return;
      drag = { x: t.clientX, y: t.clientY, t: performance.now(), from: open, on: false, vx: 0, lx: t.clientX, lt: performance.now() };
    }, { passive: true });
    document.addEventListener("touchmove", (e) => {
      if (!drag) return;
      const t = e.touches[0], dx = t.clientX - drag.x, dy = t.clientY - drag.y;
      if (!drag.on) {
        if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
        // Only a mostly sideways drag in the drawer's direction takes over; anything else is a scroll.
        if (Math.abs(dx) < Math.abs(dy) * 1.4 || (drag.from === 0 && dx < 0) || (drag.from === 1 && dx > 0)) { drag = null; return; }
        drag.on = true;
        if (drag.from === 0) paint();
        drawer.inert = false;
      }
      e.preventDefault();
      const now = performance.now();
      drag.vx = (t.clientX - drag.lx) / Math.max(1, now - drag.lt); drag.lx = t.clientX; drag.lt = now;
      set(drag.from + dx / width, false);
    }, { passive: false });
    const end = () => {
      if (!drag) return;
      const d = drag;
      drag = null;
      if (!d.on) return;
      // A flick decides by its direction; a slow drag by how far it got.
      const opening = Math.abs(d.vx) > 0.35 ? d.vx > 0 : open > 0.45;
      if (opening) show(); else close();
    };
    document.addEventListener("touchend", end, { passive: true });
    document.addEventListener("touchcancel", end, { passive: true });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && open) { e.preventDefault(); close(); } });
  }

  // ---------------------------------------------------------------- header and composer

  function wireHeader() {
    const top = $(".top");
    if (!top || $("#m-menu")) return;
    const menu = document.createElement("button");
    menu.type = "button"; menu.id = "m-menu"; menu.className = "m-menu"; menu.setAttribute("aria-label", t("ui.phone.openSidebar"));
    menu.setAttribute("aria-controls", "m-drawer");
    menu.innerHTML = ICON.menu + '<em class="m-badge" hidden></em>';
    menu.onclick = () => (open ? close() : show());
    const title = document.createElement("div");
    title.className = "m-title"; title.id = "m-title";
    top.prepend(menu, title);
    const seg = $("#page-seg");
    // ChatGPT iOS: a new-chat key at the header's right on the chat
    const fresh = document.createElement("button");
    fresh.type = "button"; fresh.id = "m-new"; fresh.className = "m-new"; fresh.setAttribute("aria-label", t("ui.phone.newChat"));
    fresh.innerHTML = ICON.compose;
    fresh.onclick = () => Convs.newChat();
    $(".top-right")?.prepend(fresh);
    const sync = () => {
      const page = $("#app").dataset.page;
      const cv = (Convs.current() || {}).title;
      title.textContent = page === "chat" ? (cv && cv !== window.t("ui.convs.newChatTitle") ? cv : "Tenth Legion") : Pages.of(page)?.name || "Tenth Legion";   // an untitled new chat shows the name, not "New chat" (P-40)
      title.hidden = !!seg && !seg.hidden;   // an entry with several pages shows its switch in the title's place
      fresh.hidden = page !== "chat";
      menu.querySelector(".m-badge").hidden = page === "chat" || $("#chat-badge")?.hidden !== false;
    };
    new MutationObserver(sync).observe($("#app"), { attributes: true, attributeFilter: ["data-page"] });
    if (seg) new MutationObserver(sync).observe(seg, { attributes: true, attributeFilter: ["hidden"] });
    if ($("#chat-badge")) new MutationObserver(sync).observe($("#chat-badge"), { attributes: true, attributeFilter: ["hidden"] });
    document.addEventListener("convs:change", sync);
    document.addEventListener("jobs:change", () => { if (open > 0) paintAgents(); });
    sync();
    // The header gains its hairline only once the page has scrolled under it (iOS large-title behaviour).
    const scrolled = () => root.classList.toggle("m-scrolled", document.body.scrollTop > 4);
    document.body.addEventListener("scroll", scrolled, { passive: true });
    scrolled();
  }

  function wireComposer() {
    const row = $("#dock .compose-row"), send = row?.querySelector(".send"), say = $("#say");
    if (!row || !say) return;
    // Attach reads as "+" on the phone (ChatGPT / Grok); the desktop keeps its paperclip, so both glyphs ride along and CSS picks.
    const clip = $("#btn-attach svg");
    if (clip && !$("#btn-attach .m-plus")) clip.insertAdjacentHTML("afterend", ICON.plus.replace("<svg ", '<svg class="m-plus" '));
    // Tapping send keeps the keyboard up (as ChatGPT / Grok do): without this the box lost focus on the press, the keyboard went
    // down and the band dropped with it before the tap ended, so the send could miss (33-native test2).
    const keep = (e) => { if (document.activeElement === say) e.preventDefault(); };
    send?.addEventListener("mousedown", keep);   // not pointerdown: under touch that also cancels the click
    // The band's real height (agent strip, attachments, a grown box): the page and the back-to-bottom button keep clear of it.
    // When the band grows or shrinks (agent strip folded / unfolded, a row added), the reading place stays put: a reader at the
    // bottom stays at the bottom (no blank above the band, nothing slid under it), one higher up keeps the same lines in view.
    let h0 = null;
    const band = () => {
      const h = $("#dock").hidden ? 0 : $("#dock").offsetHeight, body = document.body;
      if (h === h0) return;
      const atEnd = body.scrollHeight - body.scrollTop - body.clientHeight < 48;
      root.style.setProperty("--m-dock", h + "px");
      if (h0 !== null && isPhone()) { if (atEnd) body.scrollTop = body.scrollHeight; }
      h0 = h;
    };
    if (typeof ResizeObserver === "function") new ResizeObserver(band).observe($("#dock"));
    new MutationObserver(band).observe($("#dock"), { attributes: true, attributeFilter: ["hidden"] });
    band();
    $("#dock").addEventListener("submit", () => { if (send?.getAttribute("aria-disabled") !== "true") buzz("light"); }, true);
  }

  // The keyboard up: the composer sits on it instead of a home-indicator gap above it.
  let nativeKb = 0, nativeH = 0, kbNow = () => {};
  function setNativeKb(h, webH) {
    nativeKb = Math.max(0, Math.round(+h || 0));
    nativeH = Math.max(0, Math.round(+webH || 0));
    kbNow("native"); [120, 300].forEach((ms) => setTimeout(kbNow, ms));
  }
  function wireKeyboard() {
    const vv = window.visualViewport;
    if (!vv) return;
    // The layout viewport does not shrink for the keyboard in WKWebView: the band is lifted by the part of the layout viewport the
    // keyboard covers, so it never waits on WebKit scrolling the focused box into view (it lost that race on the first focus after
    // a cold start:).
    // The iPhone shell also reports the keyboard's own frame, accessory bar included, and its web view's height (Phone.nativeKb).
    // Newer WKWebViews shrink the layout viewport for the keyboard themselves, but now and then only by the keyboard, leaving the
    // form accessory bar out (innerHeight 546 instead of 478 on an iPhone Pro: the box 68 pt under the bar, 12/10-12/14 test6Keyboard
    // failures; inferred from their frames, not caught in a log): the band is lifted by what the reported frame still covers of the layout viewport, or by the visual viewport's gap.
    let lift0 = -1;
    const kb = (why) => {
      const up = isPhone() && (innerHeight - vv.height > 120 || nativeKb > 120);
      if (up) root.dataset.kb = "1"; else delete root.dataset.kb;
      const byNative = nativeKb - (nativeH ? Math.max(0, nativeH - innerHeight) : 0);
      const lift = up ? Math.max(0, Math.round(Math.max(innerHeight - vv.height - vv.offsetTop, byNative))) : 0;
      // Test-only keyboard numbers (the Debug shell's -TenthLegionKbTrace sets tenthlegionKbTrace; tests/33-native).
      if (window.tenthlegionKbTrace) post({ kbtrace: `${typeof why === "string" ? why : why?.type || "timer"} ih=${innerHeight} vvh=${Math.round(vv.height)} vvTop=${Math.round(vv.offsetTop)} nativeKb=${nativeKb} nativeH=${nativeH} lift=${lift} lift0=${lift0} say=${Math.round($("#say")?.getBoundingClientRect().top ?? -1)}` });
      if (lift === lift0) return;
      const body = document.body, atEnd = body.scrollHeight - body.scrollTop - body.clientHeight < 48;
      root.style.setProperty("--kb-lift", lift + "px");
      lift0 = lift;
      if (atEnd) body.scrollTop = body.scrollHeight;
    };
    kbNow = kb;
    vv.addEventListener("resize", kb);
    vv.addEventListener("scroll", kb);
    document.addEventListener("focusin", (e) => { if (e.target && e.target.id === "say") [0, 120, 300, 600].forEach((ms) => setTimeout(kb, ms)); });
    kb();
  }

  // The iPhone app hides its own tab bar: the drawer is the navigation now. Old builds read {app:false} as "hide the bar".
  function tellShell() {
    if (root.dataset.native !== "ios") return;
    const up = !($("#app")?.hidden ?? true);
    post({ tabs: !isPhone(), app: up && !isPhone() });
  }

  function wire() {
    build();
    wireHeader();
    wireComposer();
    wireGestures();
    wireKeyboard();
    if ($("#app")) new MutationObserver(tellShell).observe($("#app"), { attributes: true, attributeFilter: ["hidden", "data-page"] });
    // An old shell shows its bar again whenever the keyboard goes down: say it again once the viewport settles.
    let t = 0;
    window.visualViewport?.addEventListener("resize", () => { clearTimeout(t); t = setTimeout(tellShell, 350); });
    // The shell reports its bar's height in --native-tabs (TenthLegionApp publishBarHeight): a bar shown on the phone form for any
    // reason (keyboard down without a viewport resize, foreground, reload, relay reconnect; the user 
    // a navigation-bar overlap) is hidden again at once, not on the next lucky event.
    new MutationObserver(() => { if (isPhone() && parseInt(root.style.getPropertyValue("--native-tabs")) > 0) tellShell(); })
      .observe(root, { attributes: true, attributeFilter: ["style"] });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) tellShell(); });
    window.addEventListener("pageshow", tellShell);
    document.addEventListener("focusout", (e) => { if (e.target && e.target.id === "say") setTimeout(tellShell, 400); });
    tellShell();
    let sw = 0;
    window.addEventListener("hashchange", () => { root.classList.add("m-switch"); clearTimeout(sw); sw = setTimeout(() => root.classList.remove("m-switch"), 300); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();

  return { show, close, buzz, isPhone, nativeKb: setNativeKb, home: () => (isPhone() ? "chat" : "today"), get open() { return open > 0; } };
})();
