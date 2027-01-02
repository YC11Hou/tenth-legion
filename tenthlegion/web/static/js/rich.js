// SPDX-License-Identifier: MIT
// Rich replies (tenthlegion/core/rich.py): a AI Legion message's `![caption](rich:N)` placeholders become the stored media
// in m.rich[N] — images (tap to enlarge), rendered pages in a sandboxed frame, audio / video players, file cards and
// entity cards (poster beside title / facts / link chips, like Grok's and ChatGPT's knowledge panels).
// A file card opens the file inside the page (viewer below), except a PDF: that opens in the system's own PDF viewer
// (iOS's on the phone, the browser's on the computer; TenthLegion.app hands it to the default browser), never one of ours.
// It opens through a signed link (/info "open") because the home-screen app's new window is a Safari without the
// login cookie. Uses app.js globals: esc, toast.
"use strict";

const Rich = (() => {
  const TOKEN = /\u0002(\d+)\u0002/g;
  const SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms";   // = server.py SANDBOX_CSP
  const heights = new Map();          // page url -> last reported height, so a re-render does not jump
  const infos = new Map();            // file url -> /info answer (or the pending promise), so a re-render shows it at once
  const docIcon = Icon("file");
  const chevron = Icon("right");
  const saveIcon = Icon("save");
  const shareIcon = Icon("share");
  const closeIcon = Icon("close");
  const FAMILY = { pdf: "pdf", doc: "word", docx: "word", pages: "word", xls: "sheet", xlsx: "sheet", csv: "sheet", numbers: "sheet",
    ppt: "slide", pptx: "slide", key: "slide", zip: "archive", tar: "archive", gz: "archive", "7z": "archive", rar: "archive" };

  const extOf = (name) => (/\.([A-Za-z0-9]{1,8})$/.exec(name || "") || [])[1]?.toLowerCase() || "";
  const label = (ext) => ({ pdf: "PDF", doc: "Word", docx: "Word", xls: "Excel", xlsx: "Excel", ppt: "PPT", pptx: "PPT", md: "MD", txt: "TXT" }[ext]
    || (ext ? ext.toUpperCase().slice(0, 4) : "FILE"));

  // Decimal units, as Finder and the iPhone Files app show them (8 753 075 B = 8.8 MB).
  function bytes(n) {
    if (!(n >= 0)) return "";
    if (n < 1000) return `${n} B`;
    const u = ["KB", "MB", "GB"];
    let v = n / 1000, i = 0;
    while (v >= 1000 && i < u.length - 1) { v /= 1000; i += 1; }
    return `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
  }

  // "PDF / 50 pages / 8.7 MB": what the card and the viewer header say under the name.
  const meta = (inf, ext) => [inf?.label || label(ext), inf?.pages ? t("ui.rich.pages", { n: inf.pages }) : "", inf ? bytes(inf.size) : ""].filter(Boolean).join(" · ");

  // The file name a save gets: the caption (what AI Legion called it) with the stored file's extension.
  function saveName(it) {
    const ext = extOf(it.name || it.url), cap = String(it.caption || "").trim().replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_");
    if (!cap) return it.name || "file";
    return ext && !cap.toLowerCase().endsWith("." + ext) ? `${cap}.${ext}` : cap;
  }

  function info(url) {
    let have = infos.get(url);
    if (have && !(have instanceof Promise) && have.open_until && have.open_until * 1000 < Date.now() + 3600e3) {
      infos.delete(url);              // the signed link runs out within the hour: ask for a fresh one
      have = null;
    }
    if (have) return have instanceof Promise ? have : Promise.resolve(have);
    const p = fetch(`${url}/info`, { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : null)).catch(() => null)
      .then((inf) => { if (inf) infos.set(url, inf); else infos.delete(url); return inf; });
    infos.set(url, p);
    return p;
  }

  // Fill in type / pages / size on every card for URL once /info answers (cards are re-rendered with innerHTML).
  function fillCards(url) {
    info(url).then((inf) => {
      if (!inf) return;
      document.querySelectorAll(".rich-file[data-url]").forEach((a) => {
        if (a.dataset.url === url) a.querySelector(".rf-meta").textContent = meta(inf, extOf(url));
      });
      ahead();
    });
  }

  // The iPhone app keeps files itself (iosapp/FileReader.swift): a tap opens its reader, and the cards on screen are named
  // to it, the newest first, so on Wi-Fi they are on the phone before he taps.
  const keeps = () => location.protocol === "tenthlegion:" && typeof Native !== "undefined" && !!Native.can?.("files");
  const conv = () => (typeof Convs !== "undefined" && Convs.id) || "";
  // A PDF's first page goes ahead of all that, the moment its card is on the page: a small picture the reader shows at the
  // tap while the file itself comes (web/firstpage.py, 2026-12-31).
  const named = new Set();
  let naming = 0;
  function firstPages() {
    if (!keeps() || naming) return;
    naming = setTimeout(() => {
      naming = 0;
      const list = [];
      for (const a of [...document.querySelectorAll("#chat .rich-file[data-url]")].reverse()) {
        const url = a.dataset.url, key = `${conv()} ${url}`;
        if (extOf(url) !== "pdf" || named.has(key)) continue;
        named.add(key);
        if (!list.includes(url)) list.push(url);
        if (list.length >= 12) break;
      }
      if (list.length) Native.post({ files: { pictures: list, conv: conv() } });
    }, 60);
  }
  let soon = 0;
  function ahead() {
    if (!keeps()) return;
    clearTimeout(soon);
    soon = setTimeout(() => {
      const seen = new Set(), list = [];
      for (const a of [...document.querySelectorAll("#chat .rich-file[data-url]")].reverse()) {
        const url = a.dataset.url, inf = infos.get(url);
        if (seen.has(url) || !inf || inf instanceof Promise) continue;
        seen.add(url);
        list.push({ url, name: saveName({ url, name: a.dataset.name, caption: a.dataset.cap }), size: inf.size });
        if (list.length >= 12) break;
      }
      if (list.length) Native.post({ files: { ahead: list, conv: conv() } });
    }, 800);
  }

  // A trailing note such as a full-width bracketed "(2026-11-13)" never breaks in the middle when the name wraps.
  const nameHtml = (t) => esc(t).replace(/[\uFF08(][^\uFF08()\uFF09]{1,16}[\uFF09)]/g, (m) => `<span class="rf-keep">${m}</span>`);

  function fileCard(it) {
    const ext = extOf(it.name || it.url), inf = infos.get(it.url), known = inf && !(inf instanceof Promise);
    const title = it.caption || it.name || t("ui.rich.file");
    queueMicrotask(() => { firstPages(); if (known) ahead(); else fillCards(it.url); });
    return `<a class="rich rich-file" href="${esc(it.url)}" data-url="${esc(it.url)}" data-name="${esc(it.name || "")}" data-cap="${esc(it.caption || "")}"
      role="button" aria-label="${t("ui.rich.openFile", { name: esc(title) })}"><span class="rf-icon" data-family="${FAMILY[ext] || "doc"}">${docIcon}<b>${esc(label(ext))}</b></span>
      <span class="rf-text"><span class="rf-name">${nameHtml(title)}</span><span class="rf-meta">${esc(known ? meta(inf, ext) : label(ext))}</span></span>
      <span class="rf-go">${chevron}</span></a>`;
  }

  const arrow = Icon("open");
  const webUrl = (u) => (/^https?:\/\/[^\s"'<>`]+$/i.test(String(u || "")) ? String(u) : "");
  const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } };

  // An entity card: the poster is AI Legion's own stored copy (no hotlink); links open outside, without a referrer.
  function card(it) {
    const c = it.card || {}, links = (c.links || []).filter((x) => webUrl(x.url));
    const img = it.url ? `<img class="rc-poster rich-zoom" ${Pics.attrs(it.url)} alt="${esc(c.title || "")}">` : "";
    const shots = (c.gallery || []).filter((g) => /^\/api\/media\//.test(g.url || ""));
    const chip = (x) => `<a class="rc-link" href="${esc(webUrl(x.url))}" target="_blank" rel="noopener noreferrer" title="${esc(host(x.url))}"><span>${esc(x.label || host(x.url))}</span>${arrow}</a>`;
    return `<article class="rich rich-card${img ? "" : " no-img"}">${img}<div class="rc-body">
      <div class="rc-title">${esc(c.title || it.caption || "")}</div>${c.subtitle ? `<div class="rc-sub">${keepWords(c.subtitle)}</div>` : ""}
      ${c.text ? `<p class="rc-text">${esc(c.text)}</p>` : ""}</div>${links.length ? `<div class="rc-links">${links.map(chip).join("")}</div>` : ""}
      ${shots.length ? `<div class="rich-strip">${shots.map((g) => shot(g.url, g.caption)).join("")}</div>` : ""}</article>`;
  }

  // "First Last / First Last" names: lines break only between space-separated words, never inside a name.
  const keepWords = (t) => String(t).trim().split(/\s+/).map((w) => `<span class="rc-nb">${esc(w)}</span>`).join(" ");
  // A caption's trailing year is set apart and muted: <title> 1979.
  const capHtml = (cap) => esc(cap).replace(/\s*[\uFF08(]?((?:19|20)\d{2})[\uFF09)]?$/, (m, y) => (m.length < cap.length ? ` <span class="rs-year">${y}</span>` : m));

  // One tile of a horizontal strip: one height, a 2:3 (portrait) or 3:2 (landscape) frame picked from the image itself
  // and remembered, so a re-render never changes a tile's width; caption under it; tap to enlarge.
  const shapes = new Map();
  const shot = (url, cap) => `<figure class="rs-item"><img class="rich-zoom${shapes.get(url) === "wide" ? " wide" : ""}" ${Pics.attrs(url)} alt="${esc(cap || "")}">${cap ? `<figcaption>${capHtml(cap)}</figcaption>` : ""}</figure>`;
  document.addEventListener("load", (e) => {
    const img = e.target;
    if (!(img instanceof HTMLImageElement) || !img.closest(".rs-item") || img.dataset.pic) return;
    const shape = img.naturalWidth > img.naturalHeight * 1.1 ? "wide" : "tall";
    shapes.set(img.dataset.full || img.getAttribute("src"), shape);
    img.classList.toggle("wide", shape === "wide");
  }, true);

  // Images written one after another (only whitespace between) sit side by side, like ChatGPT's image row.
  function gallery(m, ids) {
    const items = ids.split(",").map((i) => m.rich[i]).filter(Boolean);
    return `<div class="rich rich-strip rich-gallery">${items.map((it) => shot(it.url, it.caption)).join("")}</div>`;
  }

  function block(it) {
    if (!it) return "";
    if (it.kind === "card") return card(it);
    const url = esc(it.url), cap = esc(it.caption || "");
    if (it.kind === "image") {
      return `<figure class="rich rich-img"><img ${Pics.attrs(it.url, true)} alt="${cap}">${cap ? `<figcaption>${cap}</figcaption>` : ""}</figure>`;
    }
    if (it.kind === "page") {
      const h = heights.get(it.url);
      return `<figure class="rich rich-page"><div class="rp-head"><span class="rp-title">${cap || t("ui.rich.page")}</span>
        <a href="${url}" target="_blank" rel="noopener">${t("ui.rich.newWindow")}</a></div>
        <iframe src="${url}" sandbox="${SANDBOX}" loading="lazy" referrerpolicy="no-referrer" title="${cap || t("ui.rich.page")}"${h ? ` style="height:${h}px"` : ""}></iframe></figure>`;
    }
    if (it.kind === "video") return `<figure class="rich rich-av">${Clips.html(it.url)}${cap ? `<figcaption>${cap}</figcaption>` : ""}</figure>`;
    if (it.kind === "audio") return `<figure class="rich rich-av"><audio src="${url}" controls preload="metadata"></audio>${cap ? `<figcaption>${cap}</figcaption>` : ""}</figure>`;
    return fileCard(it);
  }

  // A block's HTML without what the page has meanwhile put on the live element itself (a frame's reported height, a phone
  // picture that has arrived, a tile's shape): differing only there it is the same block and stays.
  const same = (h) => h.replace(/(<iframe\b[^>]*?) style="height:\d+px"/g, "$1")
    .replace(/src="[^"]*" (data-full="[^"]*")(?: data-pic="[^"]*")?(?: data-alone(?:="")?)?/g, "$1").replace(/(<img class="rich-zoom) wide"/g, '$1"');

  // ---- where he is in each video / audio, for a player that had to be built anew (another conversation opened, the page
  // reloaded, WebKit starts a new element black at 00:00; the user). One still on the page is never touched.
  const AV = ".rich-av video, .rich-av audio", PLACES = "jv-media-places", KEEP_PLACES = 50;
  const begun = new WeakSet(), places = new Map();
  try { for (const [k, v] of JSON.parse(sessionStorage.getItem(PLACES) || "[]")) places.set(k, v); } catch { /* private or damaged storage */ }
  const avKey = (el) => `${el.closest("[data-mid]")?.dataset.mid || ""} ${el.dataset.full || el.getAttribute("src")}`;
  const isAv = (el) => el instanceof HTMLMediaElement && el.matches(AV);
  const playing = () => [...document.querySelectorAll(AV)].some((v) => !v.paused && !v.ended);

  function note({ target: el }) {
    if (!isAv(el) || !begun.has(el)) return;
    const k = avKey(el);
    places.delete(k);   // the newest last, so the oldest goes first
    places.set(k, { t: el.currentTime, ended: el.ended, vol: el.volume, muted: el.muted, rate: el.playbackRate, playing: !el.paused && !el.ended, at: Date.now() });
    if (places.size > KEEP_PLACES) places.delete(places.keys().next().value);
  }
  ["timeupdate", "seeked", "play", "pause", "ended", "volumechange", "ratechange"].forEach((n) => document.addEventListener(n, note, true));

  document.addEventListener("loadedmetadata", ({ target: el }) => {
    if (!isAv(el) || begun.has(el)) return;
    const p = places.get(avKey(el));
    begun.add(el);
    if (!p) return;
    el.volume = p.vol; el.muted = p.muted; el.playbackRate = p.rate;
    if (p.ended && !el.paused) return;   // he already pressed play on it: from the beginning
    el.currentTime = p.ended ? el.duration : Math.min(p.t, el.duration);
    if (p.playing && Date.now() - p.at < 1500) el.play().catch(() => {});   // it was cut off by the rebuild just now
  }, true);
  addEventListener("pagehide", () => { try { if (places.size) sessionStorage.setItem(PLACES, JSON.stringify([...places])); } catch { /* private storage */ } });

  // RENDER turns markdown into HTML; media tokens pass through it untouched and are swapped in afterwards.
  function html(m, render) {
    if (!m.rich || !m.rich.length) return render(m.text);
    const marked = String(m.text || "").replace(/!\[[^\]\n]*\]\(rich:(\d+)\)/g, (_, i) => `\u0002${i}\u0002`)
      .replace(/\u0002\d+\u0002(?:\s*\u0002\d+\u0002)+/g, (run) => {
        // Only the images that follow one another are grouped; a card or page before them stays its own block.
        const segs = [];
        for (const i of run.match(/\d+/g)) {
          const last = segs[segs.length - 1], img = m.rich[i]?.kind === "image";
          if (img && last?.img) last.ids.push(i); else segs.push({ img, ids: [i] });
        }
        if (!segs.some((x) => x.img && x.ids.length > 1)) return run;
        return segs.map((x) => (x.ids.length > 1 ? `\u0003${x.ids.join(",")}\u0003` : `\u0002${x.ids[0]}\u0002`)).join("\n\n");
      });
    return render(marked)
      .replace(/<p>\u0003([\d,]+)\u0003<\/p>/g, (_, ids) => gallery(m, ids))
      .replace(/\u0003([\d,]+)\u0003/g, (_, ids) => gallery(m, ids))
      .replace(/<p>\u0002(\d+)\u0002<\/p>/g, (_, i) => block(m.rich[i]))
      .replace(TOKEN, (_, i) => block(m.rich[i]));
  }

  // ---- the file viewer: full-screen sheet over the page with the file's pages, a save / share button and close ----
  let fv = null, current = null, blob = null, loading = null;

  function viewer() {
    if (fv) return fv;
    fv = document.createElement("div");
    fv.className = "fv";
    fv.hidden = true;
    fv.setAttribute("role", "dialog");
    fv.setAttribute("aria-modal", "true");
    fv.innerHTML = `<header class="fv-bar"><button type="button" class="fv-btn fv-x" aria-label="${t("ui.rich.close")}">${closeIcon}</button>
      <div class="fv-title"><b></b><small></small></div><button type="button" class="fv-btn fv-save" aria-label="${t("ui.rich.download")}">${saveIcon}<span></span></button></header>
      <div class="fv-body"></div>`;
    document.body.appendChild(fv);
    fv.querySelector(".fv-x").onclick = close;
    fv.querySelector(".fv-save").onclick = save;
    return fv;
  }

  // Phones (touch, Web Share with files) save through the share sheet ("Save to Files"); elsewhere a plain download.
  const viaShare = () => !!(navigator.canShare && matchMedia("(pointer: coarse)").matches
    && navigator.canShare({ files: [new File([""], "x.pdf", { type: "application/pdf" })] }));

  function setSave(text, busy = false) {
    const b = fv.querySelector(".fv-save");
    b.querySelector("span").textContent = text;
    b.classList.toggle("busy", busy);
  }

  // In the iPhone app's relay mode (tenthlegion://) a shell without the in-app viewer hands the link to iOS, which has no app
  // for tenthlegion://: give it the signed web address instead.
  // `Native` is a top-level const in native.js, never a window property: ask it by name (simulator run).
  const shellOpens = () => typeof Native !== "undefined" && !!Native.can?.("openFile");
  // The shell's QuickLook needs the file itself, not the browser viewer page (`view=1`, simulator run).
  const linkOpen = (inf) => {
    if (location.protocol !== "tenthlegion:" || !inf?.open) return inf?.open;
    return shellOpens() ? inf.open.replace(/([?&])view=1(&|$)/, (m, a, b) => (b ? a : "")) : inf.open_web || inf.open;
  };
  const nativeUrl = (it, inf) => { const u = linkOpen(inf) || it.url; return `${u}${u.includes("?") ? "&" : "?"}as=${encodeURIComponent(saveName(it))}`; };

  // Open the PDF in the system viewer from within the tap (a later, script-made open is blocked as a pop-up).
  function openNative(it, inf) {
    if (!inf?.open || inf.open_until * 1000 < Date.now() + 60e3) return false;
    const a = Object.assign(document.createElement("a"), { href: nativeUrl(it, inf), target: "_blank", rel: "noopener" });
    document.body.appendChild(a);
    a.click();
    a.remove();
    return true;
  }

  async function open(it) {
    if (keeps()) { Native.post({ file: { url: it.url, name: saveName(it), conv: conv() } }); return; }
    const known = infos.get(it.url);
    if (extOf(it.name || it.url) === "pdf" && openNative(it, known instanceof Promise ? null : known)) return;
    viewer();
    current = it;
    blob = null;
    loading = null;
    const ext = extOf(it.name || it.url), title = it.caption || it.name || window.t("ui.rich.file");
    fv.querySelector(".fv-title b").textContent = title;
    fv.querySelector(".fv-title small").textContent = meta(infos.get(it.url) instanceof Promise ? null : infos.get(it.url), ext);
    const share = viaShare();
    fv.querySelector(".fv-save").innerHTML = `${share ? shareIcon : saveIcon}<span></span>`;
    fv.querySelector(".fv-save").setAttribute("aria-label", share ? window.t("ui.rich.share") : window.t("ui.rich.download"));
    setSave("");
    fv.querySelector(".fv-save").disabled = false;
    fv.querySelector(".fv-save").hidden = false;
    const body = fv.querySelector(".fv-body");
    body.innerHTML = `<div class="fv-wait">${window.t("ui.rich.opening")}</div>`;
    body.scrollTop = 0;
    fv.hidden = false;
    document.documentElement.classList.add("fv-open");
    const inf = await info(it.url);
    if (current !== it) return;
    if (!inf) { failed(it, ext); return; }
    fv.querySelector(".fv-title small").textContent = meta(inf, ext);
    if (inf?.preview === "pdf") {
      // The link was not ready at the tap: one more tap on a real link opens the system viewer.
      body.innerHTML = `<div class="fv-empty"><span class="rf-icon" data-family="pdf">${docIcon}<b>PDF</b></span><p>${esc(title)}</p>
        <small>${esc(meta(inf, ext))}</small><a class="fv-open" href="${esc(nativeUrl(it, inf))}" target="_blank" rel="noopener">${window.t("ui.rich.open")}</a></div>`;
    } else if (inf?.preview === "image") {
      body.innerHTML = `<figure class="fv-sheet ok fv-solo"><img alt="${esc(title)}" src="${esc(it.url)}"></figure>`;
    } else if (inf?.preview === "text" && inf.size <= 2 * 1024 * 1024) {
      const t = await fetch(it.url, { credentials: "same-origin" }).then((r) => (r.ok ? r.text() : null)).catch(() => null);
      if (current !== it) return;
      if (t == null) failed(it, ext); else body.innerHTML = `<pre class="fv-text">${esc(t)}</pre>`;
    } else {
      body.innerHTML = empty(it, inf, ext);
    }
  }

  // Not readable now (the Mac or the file is gone): say so with a Retry pill; nothing to share, so the key goes.
  function failed(it, ext) {
    fv.querySelector(".fv-save").hidden = true;
    const body = fv.querySelector(".fv-body");
    body.innerHTML = `<div class="fv-empty fv-err"><span class="rf-icon" data-family="${FAMILY[ext] || "doc"}">${docIcon}<b>${esc(label(ext))}</b></span>
      <p>${esc(it.caption || it.name || t("ui.rich.file"))}</p><small>${t("ui.rich.readFailed")}</small>
      <button type="button" class="fv-retry">${t("ui.rich.retry")}</button></div>`;
    body.querySelector(".fv-retry").onclick = () => { infos.delete(it.url); open(it); };
  }

  const empty = (it, inf, ext) => `<div class="fv-empty"><span class="rf-icon" data-family="${FAMILY[ext] || "doc"}">${docIcon}<b>${esc(label(ext))}</b></span>
    <p>${esc(it.caption || it.name || t("ui.rich.file"))}</p><small>${esc(meta(inf, ext))} · ${t("ui.rich.noPreview")}</small></div>`;

  function close() {
    if (!fv || fv.hidden) return;
    fv.hidden = true;
    current = null;
    fv.querySelector(".fv-body").innerHTML = "";
    document.documentElement.classList.remove("fv-open");
  }

  // Fetch the whole file once (with progress on the button), then hand it to the share sheet. iOS only opens the sheet
  // inside a tap: when the download outlived the tap, the button turns into "Share" and the next tap opens it at once.
  function download(it) {
    if (loading) return loading;
    loading = new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();
      x.open("GET", it.url);
      x.responseType = "blob";
      x.onprogress = (e) => { if (current === it && e.lengthComputable) setSave(`${Math.floor((e.loaded / e.total) * 100)}%`, true); };
      x.onload = () => (x.status === 200 ? resolve(x.response) : reject(new Error(`HTTP ${x.status}`)));
      x.onerror = () => reject(new Error("network"));
      x.send();
    });
    loading.catch(() => { loading = null; });
    return loading;
  }

  async function save() {
    const it = current;
    if (!it) return;
    if (!viaShare()) {
      const link = (href) => { const a = Object.assign(document.createElement("a"), { href, download: saveName(it) }); document.body.appendChild(a); a.click(); a.remove(); };
      const plain = `${it.url}?dl=1&as=${encodeURIComponent(saveName(it))}`;
      if (window.tenthlegionShell) return link(plain);        // TenthLegion.app takes the download itself (macapp/Downloads.swift)
      // A browser never answers a download link from its cache; bytes fetched like any file it does (2026-12-30).
      try {
        const data = blob || await download(it), url = URL.createObjectURL(data);
        if (current === it) { blob = data; setSave(""); }
        link(url);
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } catch { link(plain); }
      return;
    }
    try {
      const data = blob || await download(it);
      if (current !== it) return;
      blob = data;
      const file = new File([data], saveName(it), { type: data.type || "application/octet-stream" });
      setSave("");
      await navigator.share({ files: [file], title: saveName(it) });
    } catch (e) {
      if (current !== it) return;
      if (e && e.name === "NotAllowedError" && blob) setSave(t("ui.rich.share"), true);
      else if (!(e && e.name === "AbortError")) { setSave(""); if (typeof toast === "function") toast(t("ui.rich.fetchFailed"), true); }
    }
  }

  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a.rich-file[data-url]");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
    e.preventDefault();
    open({ url: a.dataset.url, name: a.dataset.name, caption: a.dataset.cap, kind: "file" });
  });
  // Esc closes the viewer before anything under it (app.js closes the lightbox / sheet only when not prevented).
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && fv && !fv.hidden) { e.preventDefault(); e.stopPropagation(); close(); }
  }, true);

  // Pages report their content height (rich.py RESIZE_JS); fit the frame that sent it.
  addEventListener("message", (e) => {
    if (!e.data || e.data.tenthlegionRich !== "height") return;
    const f = [...document.querySelectorAll(".rich-page iframe")].find((x) => x.contentWindow === e.source);
    if (!f) return;
    const h = Math.max(120, Math.min(900, Math.ceil(+e.data.h || 0)));
    heights.set(f.getAttribute("src"), h);
    f.style.height = `${h}px`;
  });

  return { html, same, playing, open, close, info, viewing: () => !!(fv && !fv.hidden) };
})();
