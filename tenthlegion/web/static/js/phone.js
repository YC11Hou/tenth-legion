// SPDX-License-Identifier: MIT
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
    menu: Icon("menu"),
    search: Icon("find"),
    phone: Icon("call"),
    compose: Icon("compose"),
    mask: Icon("mask"),
    gear: Icon("gear"),
  };

  let drawer, scrim, open = 0, drag = null;

  // ---------------------------------------------------------------- the drawer

  function build() {
    drawer = document.createElement("aside");
    drawer.className = "m-drawer"; drawer.id = "m-drawer"; drawer.setAttribute("aria-label", t("ui.phone.nav")); drawer.inert = true;
    const act = (a, ic, name) => `<button type="button" class="md-item" data-act="${a}">${ic}<span>${name}</span></button>`;
    const canCall = typeof Call !== "undefined" && Call.supported();
    // The sidebar's groups, order and names (js/pages.js): actions | pages, then Recents; the running agents follow (a rail on the computer).
    drawer.innerHTML = `<div class="md-scroll" id="md-list">
        <div class="md-group" data-sec="do">${act("new", ICON.compose, t("ui.phone.newChat"))}${act("incognito", ICON.mask, t("ui.incognito.title"))}<button type="button" class="md-item" data-act="named" role="switch" hidden>${Icon("box")}<span></span><b class="dk-switch" aria-hidden="true"><i></i></b></button>${act("search", ICON.search, t("ui.phone.searchChats"))}${canCall ? act("call", ICON.phone, t("ui.phone.voiceCall")) : ""}</div>
        <hr class="md-rule" aria-hidden="true">
        <div class="md-group" data-sec="pages">${Pages.ENTRIES.map((e) => `<button type="button" class="md-item" data-entry="${e.id}">${Icon(e.id)}<span>${e.name}</span>${e.id === "chat" ? '<em class="md-dot" hidden></em>' : ""}</button>`).join("")}</div>
        <div class="md-recent" id="md-recent"></div>
        <div class="md-label" id="md-agents-h"><span class="md-lt">${t("ui.jobs.agentsTitle")}</span></div>
        <div class="md-group md-agents" id="md-agents"></div>
      </div>
      <div class="md-foot"><span class="md-state" id="md-state"></span>
        <button type="button" class="md-gear" data-act="settings" aria-label="${t("ui.phone.settings")}">${ICON.gear}</button></div>`;
    scrim = document.createElement("div");
    scrim.className = "m-scrim";
    document.body.append(scrim, drawer);
    drawer.addEventListener("click", onPick);
    scrim.addEventListener("click", () => close());
    // A short screen shows fewer recent chats (the rest stay under "View all"), so "View all" is always fully visible above the list's edge.
    const list = drawer.querySelector(".md-scroll");
    const fit = () => {
      // The Agent heading and its first agent, whole, show in the first view too, as on the web page; the App's screen cut it (M0003, 12/18).
      const head = list.querySelector("#md-agents-h"), job = list.querySelector("#md-agents .md-job"), all = head && head.querySelector(".md-n") ? job || head : list.querySelector("#md-recent .cv-all"), rows = [...list.querySelectorAll("#md-recent .cv-row")];
      rows.forEach((r) => { if (r.dataset.fit) { r.hidden = false; delete r.dataset.fit; } });
      if (!all || !list.clientHeight) return;
      const edge = list.getBoundingClientRect().bottom - 18 + list.scrollTop;
      for (let shown = rows.filter((r) => !r.hidden); all.getBoundingClientRect().bottom > edge && shown.length > 3; shown = rows.filter((r) => !r.hidden)) {
        const r = shown.pop(); r.hidden = true; r.dataset.fit = "1";
      }
    };
    // A row the edge would cut is not shown at all: everything from its top down is clear, the 12px above it fade, so the list
    // ends on whole rows and room, the same on the phone page and in the App (M0003, 12/18 C81 / C82).
    const more = () => {
      const on = list.scrollHeight - list.scrollTop - list.clientHeight > 34, edge = list.getBoundingClientRect().bottom;
      list.toggleAttribute("data-more", on);
      const cut = on && [...list.querySelectorAll("#md-recent .cv-row, #md-recent .cv-all, #md-agents-h, #md-agents .md-job, #md-agents .md-none")]
        .find((e) => { const r = e.getBoundingClientRect(); return r.height && r.top < edge && r.bottom > edge - 12; });
      // the heading above a cut first row goes with it: the list never ends on a lone tasks heading (C195)
      const lone = cut && cut.parentElement?.id === "md-agents" && !cut.previousElementSibling ? list.querySelector("#md-agents-h") : cut;
      const box = lone && lone.getBoundingClientRect();
      list.style.setProperty("--md-fade", `${box ? Math.max(0, Math.round(edge - box.top) + 2) : 0}px`);
      const up = list.scrollTop > 2, head = list.getBoundingClientRect().top + list.clientTop;   // and the row under its top edge
      list.toggleAttribute("data-up", up);
      const over = up && [...list.querySelectorAll(".md-item, .md-rule, .md-label, #md-recent .cv-row, #md-recent .cv-all, #md-agents-h, #md-agents .md-job")]
        .map((e) => e.getBoundingClientRect()).find((r) => r.height && r.top < head && r.bottom > head);
      list.style.setProperty("--md-top", `${over ? Math.round(over.bottom - head) + 2 : 0}px`);
    };
    const lay = () => { fit(); fitPj(); more(); };
    layDrawer = lay;
    list.addEventListener("scroll", more, { passive: true });
    new ResizeObserver(lay).observe(list);
    new MutationObserver((m) => { if (m.some((x) => x.type === "childList")) requestAnimationFrame(lay); }).observe(list, { childList: true, subtree: true });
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
    drawer.dataset.page = page || "";
    drawer.querySelectorAll("[data-entry]").forEach((b) => b.classList.toggle("on", b.dataset.entry === Pages.of(page)?.id));
    drawer.querySelector(".md-dot").hidden = $("#chat-badge")?.hidden !== false;
    paintAgents();
    paintState();
  }

  function paintState() {
    const live = $("#live")?.classList.contains("on");
    $("#md-state").textContent = live ? t("ui.phone.connected") : t("ui.phone.connecting");
    $("#md-state").classList.toggle("off", !live);
  }

  // No list yet reads "loading", never "none running"; an agent the resource governor froze is marked paused. A list that can
  // no longer be had: its rows stay under the time they are from, an empty one says nothing about now (2026-12-16, seen in the app).
  const clock = (ms) => new Intl.DateTimeFormat("en-GB", { timeZone: localTz(), hour: "2-digit", minute: "2-digit", hour12: false }).format(ms);
  // Another project's name shows only whole: cut to 'evo…' or 'pr…' in the App's larger text it says nothing, so it is left out (C110).
  const fitPj = () => document.querySelectorAll("#md-agents .md-pj").forEach((e) => {
    e.hidden = false;
    if (e.clientWidth && e.scrollWidth > e.clientWidth + 1) e.hidden = true;
  });
  let agentsHtml = "", layDrawer = () => {};
  function paintAgents() {
    const rows = typeof Jobs !== "undefined" ? Jobs.listed() : [];
    const now = Date.now() / 1000, frozen = (r) => Jobs.waits(r), count = rows.length ? Jobs.total() : "";
    $("#md-agents-h").innerHTML = `<span class="md-lt">${t("ui.jobs.agentsTitle")}</span>${count ? `<span class="md-n">${count}</span>` : ""}`;
    const lost = typeof Jobs !== "undefined" && Jobs.lost, none = typeof Jobs !== "undefined" && Jobs.at ? "noAgents" : "agentsLoading";
    const note = (key, v) => `<p class="md-none" data-said="${key}">${t("ui.phone." + key, v)}</p>`;
    // A row as the desktop rail has it (M0003): the job's short name large, then one small line 'N no. · state · time used' (· project last).
    // The project most rows share goes unnamed; another one, or
    // every one when none has more rows than the rest, keeps it.
    const tally = [...rows.reduce((m, r) => m.set(r.project, (m.get(r.project) || 0) + 1), new Map())].sort((a, b) => b[1] - a[1]);
    const main = tally.length === 1 || (tally[0] && tally[0][1] > tally[1][1]) ? tally[0][0] : null;
    const html = rows.length ? (lost ? note("agentsStale", { time: clock(Jobs.goodAt) }) : "") + rows.map((r) => {
      let who = (typeof Trace !== "undefined" ? Trace.shown(r.actor) : (r.actor || "").replace(/ agent$/, "")) || `${r.project} · ${r.seq ? t("ui.phone.seqNo", { n: r.seq }) : ""}`;
      if (r.project === main && who.startsWith(`${r.project} \u00b7 `)) who = who.slice(r.project.length + 3);
      const t0 = r.paused ? now - (r.secs || 0) : Jobs.t0(r), state = frozen(r) ? "paused" : "doing";
      const word = t(state === "doing" ? "ui.jobs.stRunning" : "ui.jobs.stPaused");
      // A paused row keeps its place in line (next one / N ahead), only one at work shows time used (C109).
      const tail = state !== "doing" ? (r.ahead ? t("ui.phone.ahead", { n: r.ahead }) : t("ui.phone.next")) : Clock.spent(now - t0);
      // Another project's name goes last, so on a narrow phone it is what gets cut, never the number, state or place (C109, real App).
      const cut = who.indexOf(" \u00b7 "), no = cut > 0 ? who.slice(cut + 3) : who, pj = cut > 0 ? `<span class="md-pj">${esc(who.slice(0, cut))}</span>` : "";
      return `<button type="button" class="md-job" data-job-open="${esc(r.id)}" data-state="${state}"><i class="md-live${frozen(r) ? " held" : ""}" aria-hidden="true"></i><span class="md-jt"><b>${esc(r.task || who)}</b><small class="md-meta">${r.ai ? `<i class="md-ai">${esc(r.ai)}</i>` : ""}<span class="md-who">${esc(no)}</span><span class="md-st">${word}</span><span class="md-el">${tail}</span>${pj}</small></span></button>`;
    }).join("") : note(lost ? "agentsLost" : none);
    if (html !== agentsHtml) $("#md-agents").innerHTML = agentsHtml = html;   // unchanged: the row under his finger stays
    fitPj();
    clearTimeout(receiptDue);
    receiptDue = setTimeout(receipt, 400);   // once the drawer has come to rest
  }

  // What the Agent group shows, read off its own elements, for web/agentlog.py: his phone's word against the server's (2026-12-15
  // 11:02 "none running"). Ids, states and the fixed line only; sent when that changed or was not yet seen open. One that cannot
  // be sent now (the network is what went) waits here and goes with the next list; nothing on the page waits for it.
  const SAID = { noAgents: "none", agentsLoading: "loading", agentsLost: "lost", agentsStale: "stale" };
  let receiptDue = null, receiptKey = "", seenOpen = false, receipts = [], receiptOut = false;
  function receipt() {
    if (!isPhone() || ($("#app")?.hidden ?? true)) return;
    const agents = [...drawer.querySelectorAll("#md-agents .md-job")].map((b) => [b.dataset.jobOpen, b.dataset.state || "doing"]);
    const p = drawer.querySelector("#md-agents .md-none"), note = SAID[p?.dataset.said] || "", isOpen = open === 1 && !document.hidden;
    const head = ($("#md-agents-h").textContent.match(/\d+/g) || []).map(Number), key = JSON.stringify([agents, note, head]);
    if (key !== receiptKey || (isOpen && !seenOpen)) {
      receiptKey = key; seenOpen = isOpen;
      receipts = [...receipts, { at: Date.now(), agents, note, words: p?.textContent || "", head, open: isOpen, front: !document.hidden }].slice(-20);
    }
    sendReceipts();
  }
  async function sendReceipts() {
    if (receiptOut || !receipts.length) return;
    receiptOut = true;
    const batch = receipts;
    try {
      const r = await fetch("/api/client/agents", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(10000),
        body: JSON.stringify({ items: batch.map(({ at, ...x }) => ({ ...x, ago: Date.now() - at })) }) });
      if (r.ok || r.status === 400) receipts = receipts.filter((x) => !batch.includes(x));
    } catch { /* kept for the next list */ }
    receiptOut = false;
  }

  function onPick(e) {
    const b = e.target.closest("[data-entry], [data-act], [data-job-open]");
    if (!b) return;
    buzz("light");
    if (b.dataset.entry) { close(); const to = document.querySelector(`nav.tabs button[data-entry="${b.dataset.entry}"]`).dataset.page; if (S.page !== to) go(to); return; }   // the entry's last open page (tabbar.js)
    if (b.dataset.jobOpen) { close(); Jobs.openJob(b.dataset.jobOpen); return; }
    const a = b.dataset.act;
    if (a === "named") { Named.toggle(); return; }     // it closes the drawer itself, once the switch has moved
    close();
    if (a === "new") Convs.newChat();
    else if (a === "incognito") Incognito.open();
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
    if (open > 0) root.dataset.drawer = drag ? "drag" : "open";
    if (typeof GlassDock !== "undefined") GlassDock.slide(open, animate);   // the app's native controls go with the page
  }

  function show() {
    if (!isPhone()) return;
    paint();
    layDrawer();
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

  // Where a sideways drag belongs to something else: a row of pictures, content that scrolls sideways (also once at its end:
  // going back through ten pictures pulled the drawer out, the user), overlays, the composer's text.
  const OWN = "pre, table, .rich-strip, .mind-tabs, .att-tray, .lb-thumbs, .xterm, .msg .atts, input[type=range], textarea:focus";
  function ownsDrag(el) {
    if (el.closest(OWN)) return true;
    for (let x = el; x && x !== document.body; x = x.parentElement) {
      if (x.scrollWidth > x.clientWidth + 1 && /^(auto|scroll)$/.test(getComputedStyle(x).overflowX)) return true;
    }
    return false;
  }
  const covered = () => !!document.querySelector("#sheet:not([hidden]), #lightbox:not([hidden]), .voice:not([hidden]), .call:not([hidden]), .inc:not([hidden]), .vl:not([hidden]), .fv:not([hidden])");

  function wireGestures() {
    document.addEventListener("touchstart", (e) => {
      if (!isPhone() || e.touches.length !== 1 || ($("#app")?.hidden ?? true)) return;
      const t = e.touches[0], inDrawer = drawer.contains(e.target) || e.target === scrim;
      if (!open && (covered() || ownsDrag(e.target))) return;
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
        drag.width = Math.max(1, drawer.offsetWidth);
        if (drag.from === 0) paint();
        drawer.inert = false;
      }
      e.preventDefault();
      const now = performance.now();
      drag.vx = (t.clientX - drag.lx) / Math.max(1, now - drag.lt); drag.lx = t.clientX; drag.lt = now;
      set(drag.from + dx / drag.width, false);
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
      title.textContent = page === "chat" ? (cv && cv !== window.t("ui.convs.newChatTitle") && cv !== "AI Legion" ? cv : window.t("ui.app.name")) : Pages.of(page)?.name || window.t("ui.app.name");   // an untitled new chat shows the name, not "New chat" (P-40)
      title.hidden = !!seg && !seg.hidden;   // an entry with several pages shows its switch in the title's place
      fresh.hidden = page !== "chat";
      menu.querySelector(".m-badge").hidden = page === "chat" || $("#chat-badge")?.hidden !== false;
    };
    new MutationObserver(sync).observe($("#app"), { attributes: true, attributeFilter: ["data-page"] });
    if (seg) new MutationObserver(sync).observe(seg, { attributes: true, attributeFilter: ["hidden"] });
    if ($("#chat-badge")) new MutationObserver(sync).observe($("#chat-badge"), { attributes: true, attributeFilter: ["hidden"] });
    document.addEventListener("convs:change", sync);
    document.addEventListener("jobs:change", () => { if (isPhone()) paintAgents(); });
    if ($("#live")) new MutationObserver(() => { if (open > 0) paintState(); }).observe($("#live"), { attributes: true, attributeFilter: ["class"] });
    sync();
    // The header gains its hairline only once the page has scrolled under it (iOS large-title behaviour).
    const scrolled = () => root.classList.toggle("m-scrolled", document.body.scrollTop > 4);
    document.body.addEventListener("scroll", scrolled, { passive: true });
    scrolled();
  }

  function wireComposer() {
    const row = $("#dock .compose-row"), send = row?.querySelector(".send"), say = $("#say");
    if (!row || !say) return;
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
    if (typeof ResizeObserver === "function") new ResizeObserver(band).observe($("#dock"), { box: "border-box" });   // the home indicator's inset is padding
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
  function wireKeyboard() { const pin = () => { if (root.dataset.kb && root.dataset.native === "ios" && scrollY > 0) scrollTo(0, 0); }; addEventListener("scroll", pin, { passive: true });   // the App's WKWebView shrinks the page for the keyboard and also scrolls it, pushing the header under the clock: keep it at the top (12/18 C117)
    const vv = window.visualViewport;
    if (!vv) return;
    // The layout viewport does not shrink for the keyboard in WKWebView: the band is lifted by the part of the layout viewport the
    // keyboard covers, so it never waits on WebKit scrolling the focused box into view (it lost that race on the first focus after
    // a cold start:).
    // The iPhone shell also reports the keyboard's own frame, accessory bar included, and its web view's height (Phone.nativeKb).
    // Newer WKWebViews shrink the layout viewport for the keyboard themselves, but now and then only by the keyboard, leaving the
    // form accessory bar out (innerHeight 546 instead of 478 on an iPhone Pro: the box 68 pt under the bar, 12/10-12/14 test6Keyboard
    // failures; staged with the same numbers by tests/33-native test11): the band is lifted by what the reported frame still covers of the layout viewport, or by the visual viewport's gap.
    let lift0 = -1;
    const kb = (why) => {
      const up = isPhone() && (innerHeight - vv.height > 120 || nativeKb > 120);
      if (up) root.dataset.kb = "1"; else delete root.dataset.kb; pin();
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

  /** The same sideways drag begun on the app's native controls (glassdock.js): X = how far, VX = px per ms. */
  function pull({ at, x, vx }) {
    if (at === "down") { if (open || covered()) return; paint(); drawer.inert = false; }
    else if (at === "move") set(x / Math.max(1, drawer.offsetWidth), false);
    else if (Math.abs(vx) > 0.35 ? vx > 0 : open > 0.45) show();
    else close();
  }

  return { pull, show, close, buzz, isPhone, nativeKb: setNativeKb, home: () => (isPhone() ? "chat" : "today"), get open() { return open > 0; } };
})();
