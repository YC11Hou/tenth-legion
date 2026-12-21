// SPDX-License-Identifier: MIT
// Desktop interaction (browser ≥768 px and TenthLegion.app), after the ChatGPT / Grok desktop apps (tenthlegion/web/DESIGN.md 11):
// Cmd+K search over every conversation (convs.js), New chat (Cmd+Shift+O) and Recent in the sidebar, its search row and footer (connection state + settings dialog:
// appearance, voice-log placement, shortcuts, connection). The phone form has its own drawer (phone.js) with the same search and items.
"use strict";

const Desk = (() => {
  const root = document.documentElement, $ = (s, el = document) => el.querySelector(s);
  const desktop = () => root.dataset.form !== "phone" && root.dataset.native !== "ios" && innerWidth >= 768;
  const ICON = {
    search: Icon("search"), find: Icon("find"),
    gear: Icon("gear"),
    x: Icon("close"),
    chat: Icon("chat"),
    compose: Icon("compose"),
  };
  let dlg = null, menu = null, sel = 0;

  // ---- ⌘K search over every conversation (GET /api/conversations/search, convs.js): no words = the recent conversations,
  // words = matching titles first, then matching messages newest first; a hit opens that conversation on the message ----
  let seq = 0, timerQ = 0;
  const when = (ts) => esc(String(ts || "").slice(5, 16).replace("T", " "));
  async function paintHits() {
    const raw = $("#dk-q").value.trim(), k = raw.toLowerCase(), out = $("#dk-found"), mine = ++seq;
    sel = 0;
    if (!k) {
      const rows = Convs.items.slice(0, 12);
      out.innerHTML = rows.length ? `<p class="dk-sec">${t("ui.desk.recent")}</p>` + rows.map((c, i) => `<button type="button" class="dk-hit dk-conv${i ? "" : " on"}" data-conv="${esc(c.id)}">${ICON.chat}<span>${esc(c.title)}</span></button>`).join("")
        : `<p class="dk-hint">${t("ui.desk.searchHint")}</p>`;
      return;
    }
    const titles = Convs.items.filter((c) => (c.title || "").toLowerCase().includes(k)).slice(0, 5);
    let found = [];
    try { found = (await api(`/api/conversations/search?q=${encodeURIComponent(raw)}`)).items || []; } catch (e) { found = []; }
    if (mine !== seq) return;
    const conv = (c) => `<button type="button" class="dk-hit dk-conv" data-conv="${esc(c.id)}">${ICON.chat}<span>${esc(c.title)}</span></button>`;
    const msg = (h) => {
      const t = h.snippet, at = h.at, end = at + raw.length;
      return `<button type="button" class="dk-hit" data-conv="${esc(h.conv)}" data-hit="${esc(h.id)}"><small>${esc(h.title)}${h.role === "user" ? ` · ${window.t("ui.desk.you")}` : h.title === "Tenth Legion" ? "" : " · Tenth Legion"} · ${when(h.ts)}${h.archived ? window.t("ui.desk.archivedSuffix") : ""}</small>`
        + `<span>${Icon.marks(`${esc(t.slice(0, at))}<mark>${esc(t.slice(at, end))}</mark>${esc(t.slice(end))}`)}</span></button>`;
    };
    out.innerHTML = titles.length || found.length
      ? (titles.length ? `<p class="dk-sec">${t("ui.desk.chats")}</p>${titles.map(conv).join("")}` : "") + (found.length ? `<p class="dk-sec">${t("ui.desk.messages")}</p>${found.map(msg).join("")}` : "")
      : `<p class="dk-hint">${t("ui.desk.noResults", { q: esc(raw) })}</p>`;
    out.querySelector(".dk-hit")?.classList.add("on");
  }
  const typed = () => { clearTimeout(timerQ); timerQ = setTimeout(paintHits, 140); };
  function move(d) {
    const rows = [...document.querySelectorAll("#dk-found .dk-hit")];
    if (!rows.length) return;
    rows[sel]?.classList.remove("on");
    sel = (sel + d + rows.length) % rows.length;
    rows[sel].classList.add("on");
    rows[sel].scrollIntoView({ block: "nearest" });
  }
  function jump(b) {
    closeSearch();
    Convs.open(b.dataset.conv, b.dataset.hit || null);
  }
  function openSearch() {
    if (!dlg) {
      dlg = document.createElement("div");
      dlg.id = "dk-search"; dlg.className = "dk-scrim"; dlg.hidden = true;
      dlg.innerHTML = `<div class="dk-dialog" role="dialog" aria-modal="true" aria-label="${t("ui.desk.searchChats")}"><label class="dk-field">${ICON.search}<input id="dk-q" type="search" placeholder="${t("ui.desk.searchAll")}" autocomplete="off"><kbd>esc</kbd></label><div id="dk-found" class="dk-found"></div></div>`;
      document.body.append(dlg);
      $("#dk-q").addEventListener("input", typed);
      const found = $("#dk-found"), more = () => {
        found.toggleAttribute("data-more", found.scrollHeight - found.scrollTop - found.clientHeight > 2);
        const up = found.scrollTop > 2, edge = found.getBoundingClientRect().top + found.clientTop;   // scrolled: the row the top edge cuts is hidden whole
        found.toggleAttribute("data-up", up);
        const over = up && [...found.querySelectorAll(".dk-hit, .dk-sec, .dk-hint")].map((e) => e.getBoundingClientRect()).find((r) => r.height && r.top < edge && r.bottom > edge);
        found.style.setProperty("--dk-top", `${over ? Math.round(over.bottom - edge) + 2 : 0}px`);
        const foot = found.getBoundingClientRect().bottom - found.clientTop, under = [...found.querySelectorAll(".dk-hit, .dk-sec, .dk-hint")].map((e) => e.getBoundingClientRect()).find((r) => r.height && r.top < foot && r.bottom > foot);
        found.style.setProperty("--dk-bot", `${under ? Math.ceil(foot - under.top) : 0}px`);   // and the one the bottom edge cuts
      };
      found.addEventListener("scroll", more, { passive: true });   // the row the edge cuts fades out; at the end nothing fades (M0003)
      // The list ends on a whole row (12/18 review: the bottom row showed half): measured at the dialog's full height, the list
      // is cut back to the last row that fits, so the dialog is a little shorter instead of slicing a row; scrolling shows the rest.
      const fit = () => {
        const box = found.parentElement, st = found.scrollTop, atEnd = st > 0 && found.scrollHeight - st - found.clientHeight <= 2;   // keep the reader's place: clearing the height clamps scrollTop
        box.style.height = ""; found.style.flex = ""; found.style.height = "";
        const lim = found.clientHeight, pad = parseFloat(getComputedStyle(found).paddingBottom) || 0, top = found.getBoundingClientRect().top - found.scrollTop;
        if (found.scrollHeight <= lim + 2) return more();
        let end = 0;
        for (const el of found.querySelectorAll(".dk-hit, .dk-hint")) { const b = el.getBoundingClientRect().bottom - top; if (b + pad <= lim + 0.5) end = b; }
        if (end) { found.style.flex = "none"; found.style.height = Math.ceil(end + pad) + "px"; box.style.height = "auto"; }
        found.scrollTop = atEnd ? found.scrollHeight : st;
        more();
      };
      new MutationObserver(fit).observe(found, { childList: true });
      addEventListener("resize", () => { if (!dlg.hidden) fit(); });
      $("#dk-q").addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); move(e.key === "ArrowDown" ? 1 : -1); }
        else if (e.key === "Enter" && !e.isComposing) { const on = $("#dk-found .dk-hit.on"); if (on) jump(on); }
      });
      dlg.addEventListener("click", (e) => { const h = e.target.closest(".dk-hit"); if (h) jump(h); else if (e.target === dlg) closeSearch(); });
    }
    closeMenu();
    dlg.hidden = false;
    $("#dk-q").value = "";
    paintHits();
    $("#dk-q").focus();
  }
  function closeSearch() { if (dlg) dlg.hidden = true; }

  // ---- settings: a modal with a section list on the left and rows on the right (Grok / ChatGPT settings) ----
  const THEME = "jv.theme", SECTIONS = [["look", t("ui.desk.secLook")], ["voice", t("ui.desk.secVoice")], ["keys", t("ui.desk.secKeys")], ["link", t("ui.desk.secLink")], ["modules", t("ui.modules.title")], ["about", t("ui.desk.secAbout")]];
  let tab = "look", about = null;
  // About: the build the Mac runs (commit, when it went live) and whether this page already loaded that front end; S.ui is
  // the front-end version this page was served with (app.js onUi), so a differing one means a newer one waits for idle.
  function loadAbout() {
    fetch("/api/about", { cache: "no-store" }).then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then((a) => { about = a; }, () => { about = { err: true }; }).then(() => { if (menu && !menu.hidden && tab === "about") paintMenu(); });
  }
  // One legal page in a full-window sheet over the app (an iframe of the same origin), so the iPhone shell never leaves its page.
  const legalSheet = (f) => sheet(`/static/legal/${f}.html#${window.I18N.lang === "en" ? "en" : "zh"}`, window.t("ui.desk." + f));
  function sheet(src, title) {
    const box = document.createElement("div");
    box.className = "legal-sheet";
    box.innerHTML = `<div>` +
      `<button type="button" class="dk-pill dk-go">${window.t("ui.desk.close")}</button></div><iframe title="${title}" src="${src}"></iframe>`;
    box.querySelector("button").onclick = () => box.remove();
    document.body.appendChild(box);
  }
  function theme(v) {
    try { v === "auto" ? localStorage.removeItem(THEME) : localStorage.setItem(THEME, v); } catch { /* private mode: this visit only */ }
    if (v === "auto") delete root.dataset.theme; else root.dataset.theme = v;
    paintMenu();
  }
  const row = (title, note, ctl) => `<div class="dk-set"><div><b>${title}</b>${note ? `<small>${note}</small>` : ""}</div>${ctl}</div>`;
  const toggle = (act, on) => `<button type="button" class="dk-switch" role="switch" aria-checked="${on}" data-act="${act}"><i></i></button>`;
  function pane() {
    const t = root.dataset.theme || "auto", on = $("#live")?.classList.contains("on");
    if (tab === "look") return row(window.t("ui.desk.theme"), window.t("ui.desk.themeNote"),
      `<div class="dk-seg" role="radiogroup">${[["auto", window.t("ui.desk.themeAuto")], ["light", window.t("ui.desk.themeLight")], ["dark", window.t("ui.desk.themeDark")]].map(([v, l]) =>
        `<button type="button" role="radio" aria-checked="${t === v}" data-theme-set="${v}">${l}</button>`).join("")}</div>`) +
      row(window.t("ui.desk.language"), window.t("ui.desk.languageNote"),
        `<div class="dk-seg" role="radiogroup">${Object.entries(I18N.langs).map(([v, l]) =>
          `<button type="button" role="radio" aria-checked="${I18N.lang === v}" data-lang-set="${v}">${l}</button>`).join("")}</div>`);
    if (tab === "voice") return `<div data-features="voice"></div>` + (typeof VoiceLog === "undefined" ? row(window.t("ui.desk.voiceChat"), window.t("ui.desk.noVoice"), "") :
      row(window.t("ui.desk.voiceMerge"), window.t("ui.desk.voiceMergeNote"), toggle("voice-merge", !VoiceLog.split())));
    if (tab === "modules") return `<div data-modules></div>`;
    if (tab === "keys" && root.dataset.form === "phone") return row(window.t("ui.desk.shortcuts"), window.t("ui.desk.shortcutsPhone"), "");
    if (tab === "keys") return [[window.t("ui.desk.searchChats"), "⌘K"], [window.t("ui.desk.keySidebar"), "⌘⇧S"], [window.t("ui.desk.keySend"), "↩︎"], [window.t("ui.desk.keyNewline"), "⇧↩︎"], [window.t("ui.desk.keyClose"), "esc"]]
      .map(([a, k]) => row(a, "", `<kbd>${k}</kbd>`)).join("");
    if (tab === "about") {
      // Privacy policy and terms (static/legal/, readable without login; App Review 5.1.1(i)): shown whatever the version read gives.
      const legal = [["privacy", window.t("ui.desk.privacy"), window.t("ui.desk.privacyNote")], ["terms", window.t("ui.desk.terms"), window.t("ui.desk.termsNote")]]
        .map(([f, t, n]) => row(t, n, `<button type="button" class="dk-pill dk-go" data-legal="${f}">${window.t("ui.desk.view")}</button>`)).join("");
      if (!about) return row(window.t("ui.desk.version"), window.t("ui.desk.loading"), "") + legal;
      if (about.err || !about.head) return row(window.t("ui.desk.version"), window.t("ui.desk.versionFailed"), "") + legal;
      const fresh = typeof S === "undefined" || !S.ui || S.ui === about.ui;
      return row(window.t("ui.desk.macVersion"), window.t("ui.desk.commit", { head: about.head }) + (about.up ? window.t("ui.desk.liveSince", { up: about.up }) : ""), `<code class="dk-ver">${about.head}</code>`) +
        row(window.t("ui.desk.thisPage"), fresh ? window.t("ui.desk.fresh") : window.t("ui.desk.stale"),
          `<span class="dk-pill${fresh ? "" : " off"}"><i></i>${fresh ? window.t("ui.desk.latest") : window.t("ui.desk.pending")}</span>`) + legal;
    }
    const device = (window.tenthlegionShellCaps || []).includes("settings")   // the iPhone app's own pairing page lives here too
      ? row(window.t("ui.desk.device"), window.t("ui.desk.deviceNote"), `<button type="button" class="dk-pill dk-go" data-act="device">${window.t("ui.desk.open")}</button>`) : "";
    const ai = row(window.t("ui.desk.ai"), window.t("ui.desk.aiNote"), `<button type="button" class="dk-pill dk-go" data-act="ai">${window.t("ui.desk.open")}</button>`);
    return ai + device + row(window.t("ui.desk.connection"), on ? window.t("ui.desk.connOk") : window.t("ui.desk.connDown"),
      `<span class="dk-pill${on ? "" : " off"}"><i></i>${on ? window.t("ui.desk.connected") : window.t("ui.desk.disconnected")}</span>`);
  }
  function paintMenu() {
    if (!menu) return;
    $(".dk-nav", menu).innerHTML = SECTIONS.map(([k, l]) => `<button type="button" data-tab="${k}" aria-current="${k === tab}">${l}</button>`).join("");
    const nav = $(".dk-nav", menu), cur = $("[aria-current=true]", nav);
    if (nav.scrollWidth > nav.clientWidth) nav.scrollLeft = cur.offsetLeft - (nav.clientWidth - cur.offsetWidth) / 2;   // a phone's tab strip: the chosen tab in view
    $(".dk-pane h2", menu).textContent = SECTIONS.find(([k]) => k === tab)[1];
    $(".dk-rows", menu).innerHTML = pane();
    Features.mount($(".dk-rows [data-features]", menu));
    Modules.mount($(".dk-rows [data-modules]", menu));
  }
  function openMenu(at) {
    if (!menu) {
      menu = document.createElement("div");
      menu.id = "dk-menu"; menu.className = "dk-scrim"; menu.hidden = true;
      menu.innerHTML = `<div class="dk-dialog dk-settings" role="dialog" aria-modal="true" aria-label="${t("ui.desk.settings")}"><nav class="dk-nav"></nav>
        <section class="dk-pane"><header><h2></h2><button type="button" class="dk-x" aria-label="${t("ui.desk.close")}">${ICON.x}</button></header><div class="dk-rows"></div></section></div>`;
      document.body.append(menu);
      menu.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (e.target === menu || b?.classList.contains("dk-x")) return closeMenu();
        if (!b) return;
        if (b.dataset.tab) { tab = b.dataset.tab; if (tab === "about") loadAbout(); paintMenu(); }
        else if (b.dataset.themeSet) theme(b.dataset.themeSet);
        else if (b.dataset.langSet && b.dataset.langSet !== I18N.lang) I18N.set(b.dataset.langSet).catch(() => typeof toast === "function" && toast(t("ui.desk.languageFailed"), true));
        else if (b.dataset.act === "voice-merge") { VoiceLog.setSplit(!VoiceLog.split()); paintMenu(); }
        else if (b.dataset.legal) legalSheet(b.dataset.legal);
        else if (b.dataset.act === "ai") sheet("/setup/all#ai", t("ui.desk.ai"));
        else if (b.dataset.act === "device") { closeMenu(); typeof Native !== "undefined" && Native.post && Native.post({ settings: true }); }
      });
    }
    closeSearch();
    if (at) tab = at;
    if (tab === "about" || !about) loadAbout();
    menu.classList.toggle("dk-now", document.hidden || !document.hasFocus());   // opened by the app itself in a window behind others: no one sees a fade, and it would not run
    menu.hidden = false;   // shown first: the tab strip is measured when painted
    paintMenu();
    $("#dk-gear")?.setAttribute("aria-expanded", "true");
    $(".dk-nav [aria-current=true]", menu)?.focus();
  }
  function closeMenu() { if (menu && !menu.hidden) { menu.hidden = true; $("#dk-gear")?.setAttribute("aria-expanded", "false"); } }

  // ---- sidebar: search row under the head, footer with the connection state and the settings button ----
  function build() {
    const nav = $("nav.tabs"), head = $(".side-head", nav);
    if (!nav || !head || $("#dk-find")) return;
    const find = document.createElement("button");
    find.type = "button"; find.id = "dk-find"; find.className = "dk-row"; find.title = t("ui.desk.searchTitle");
    find.innerHTML = `${ICON.find}<span>${t("ui.desk.searchChats")}</span><kbd>⌘K</kbd>`;
    find.onclick = openSearch;
    const fresh = document.createElement("button");
    fresh.type = "button"; fresh.id = "dk-new"; fresh.className = "dk-row"; fresh.title = t("ui.desk.newChatTitle");
    fresh.innerHTML = `${ICON.compose}<span>${t("ui.desk.newChat")}</span><kbd>⌘⇧O</kbd>`;
    fresh.onclick = () => Convs.newChat();
    head.after(fresh, find);
    // Recent fills the rest of the sidebar under the pages (ChatGPT); picking one shows the chat
    const recent = document.createElement("div");
    recent.className = "dk-recent"; recent.id = "dk-recent";
    nav.append(recent);
    Convs.mount(recent, { form: "desktop", limit: 40 });
    recent.addEventListener("click", (e) => {
      if (e.target.closest("button, [role=button]") && !e.defaultPrevented) setTimeout(() => { if (!document.querySelector(".cv-panel:not([hidden]), .cv-modal:not([hidden])") && S.page !== "chat") go("chat"); }, 0);
    });
    const foot = document.createElement("div");
    foot.className = "dk-foot";
    foot.innerHTML = `<span class="dk-state"><i></i><span>${t("ui.desk.connecting")}</span></span><button type="button" id="dk-gear" class="dk-gear" aria-label="${t("ui.desk.settings")}" aria-haspopup="dialog" aria-expanded="false" title="${t("ui.desk.settings")}">${ICON.gear}</button>`;
    nav.append(foot);
    $("#dk-gear").onclick = (e) => { e.stopPropagation(); menu && !menu.hidden ? closeMenu() : openMenu(); };
    const live = $("#live"), state = () => {
      const on = live.classList.contains("on");
      foot.classList.toggle("off", !on);
      $(".dk-state > span", foot).textContent = on ? t("ui.desk.connected") : t("ui.desk.disconnected");
    };
    if (live) { new MutationObserver(state).observe(live, { attributes: true, attributeFilter: ["class"] }); state(); }
  }

  function wire() {
    build();
    // the chat header names the open conversation; an untitled new one shows "Tenth Legion"
    const top = $(".top"), title = () => { const t = typeof Convs !== "undefined" && (Convs.current() || {}).title; if (top) top.dataset.title = t && t !== "New chat" ? t : "Tenth Legion"; };
    document.addEventListener("convs:change", title);
    title();
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.code === "KeyK" && desktop()) { e.preventDefault(); dlg && !dlg.hidden ? closeSearch() : openSearch(); }
      else if ((e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey && e.code === "KeyO" && desktop()) { e.preventDefault(); Convs.newChat(); }
      else if (e.key === "Escape") { if (dlg && !dlg.hidden) { e.stopPropagation(); closeSearch(); } if (menu && !menu.hidden) { e.stopPropagation(); closeMenu(); } }
    }, true);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();

  return { ICON, openSearch, closeSearch, openMenu, closeMenu, theme };
})();
