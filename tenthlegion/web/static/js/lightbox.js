// SPDX-License-Identifier: MIT
// Image viewer (#lightbox), laid out like ChatGPT's: the image fitted between a top bar (counter 2 / 4, save, close) and a
// footer (caption, thumbnails), arrows on the sides. All images of the reply that was tapped form one set: arrows, ← / →,
// a swipe or a trackpad sideways swipe move through them, also while zoomed. Pinch / double tap /
// wheel zoom up to the original pixels by setting the image's real width (not a CSS scale) so text stays sharp.
const Lightbox = (() => {
  const box = () => document.getElementById("lightbox");
  const img = () => box().querySelector(".lb-img");
  const q = (s) => box().querySelector(s);
  const v = { s: 1, fit: 1, max: 1, x: 0, y: 0, nw: 0, nh: 0, sx: 0, sy: 0 };
  const pts = new Map();
  let set = [], at = 0, pinch = null, drag = null, lastTap = null, tapTimer = 0, down = null, slideTimer = 0, wheelX = 0, wheelAt = 0;
  const blobs = new Map();

  const view = () => ({ w: box().clientWidth, h: box().clientHeight });
  const zoomed = () => v.s > v.fit * 1.02;
  // the area the fitted image is centred in: below the bar, above the footer
  function area() {
    const { w, h } = view(), b = q(".lb-bar").getBoundingClientRect(), f = q(".lb-foot").getBoundingClientRect(), r = box().getBoundingClientRect();
    const t = Math.max(0, b.bottom - r.top), bt = Math.max(0, r.bottom - f.top);
    return { w, h, t, b: bt, ah: Math.max(80, h - t - bt) };
  }
  function clamp() {
    const { w, h, t, b, ah } = area(), iw = v.nw * v.s, ih = v.nh * v.s;
    v.x = iw <= w ? (w - iw) / 2 : Math.min(0, Math.max(w - iw, v.x));
    v.y = ih <= ah ? t + (ah - ih) / 2 : Math.min(t, Math.max(h - b - ih, v.y));
  }
  function paint() {
    clamp();
    const el = img();
    el.style.width = `${v.nw * v.s}px`;
    el.style.height = `${v.nh * v.s}px`;
    el.style.transform = `translate(${v.x + v.sx}px, ${v.y + v.sy}px)`;
    box().classList.toggle("zoomed", zoomed());
    const { t, ah } = area();
    box().style.setProperty("--lb-mid", `${Math.round(t + ah / 2)}px`);   // arrows level with the fitted image's centre
    box().style.setProperty("--lb-fade", String(Math.max(0.35, 1 - Math.abs(v.sy) / 400)));
  }
  // zoom to scale S keeping the image point under screen point (fx, fy) where it is
  function zoomTo(s, fx, fy) {
    s = Math.min(v.max, Math.max(v.fit, s));
    v.x = fx - (fx - v.x) * (s / v.s);
    v.y = fy - (fy - v.y) * (s / v.s);
    v.s = s;
    paint();
  }
  function measure() {
    const el = img();
    if (!el.naturalWidth) return;
    const { w, ah } = area(), pad = w < 600 ? 8 : 24;
    v.nw = el.naturalWidth; v.nh = el.naturalHeight;
    v.fit = Math.min(1, (w - 2 * pad) / v.nw, (ah - (w < 600 ? 0 : 2 * pad)) / v.nh);
    v.max = Math.max(1, v.fit * 4);   // 1 = one CSS px per image px: the original's full detail, larger than its device pixels
    v.s = v.fit; v.x = 0; v.y = 0;
    box().classList.add("zoomable");
    paint();
  }
  // double tap / double click: fit <-> three times the fit (at least the device-pixel original), centred on the tap
  function toggle(fx, fy) {
    if (zoomed()) return zoomTo(v.fit, fx, fy);
    zoomTo(Math.max(v.fit * 3, 1 / (devicePixelRatio || 1)), fx, fy);
  }
  const local = (e) => { const r = box().getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const onImage = (p) => p[0] >= v.x && p[0] <= v.x + v.nw * v.s && p[1] >= v.y && p[1] <= v.y + v.nh * v.s;

  // ---- the set: which image is shown, counter, caption, thumbnails, arrows ----
  function chrome() {
    const n = set.length, it = set[at] || {};
    box().classList.toggle("multi", n > 1);
    q(".lb-n").textContent = n > 1 ? `${at + 1} / ${n}` : "";
    q(".lb-cap").textContent = it.caption || "";
    q(".lb-prev").disabled = at <= 0;
    q(".lb-next").disabled = at >= n - 1;
    q(".lb-thumbs").querySelectorAll("button").forEach((b, i) => {
      b.classList.toggle("on", i === at);
      b.setAttribute("aria-current", i === at ? "true" : "false");
    });
    // keep the current thumbnail in view by scrolling the strip itself (scrollIntoView would also move the chat under it)
    const t = q(".lb-thumbs"), on = t.querySelector("button.on");
    if (on && t.scrollWidth > t.clientWidth) t.scrollLeft = on.offsetLeft - (t.clientWidth - on.offsetWidth) / 2;
  }
  function thumbs() {
    const t = q(".lb-thumbs");
    t.textContent = "";
    if (set.length < 2) return;
    set.forEach((it, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("aria-label", it.caption ? window.t("ui.lightbox.imageNCaption", { n: i + 1, caption: it.caption }) : window.t("ui.lightbox.imageN", { n: i + 1 }));
      const im = document.createElement("img");
      if (it.src) im.src = it.src; else { im.src = Pics.BLANK; im.dataset.pic = it.full; }      // on its way to the chat: one download for both
      im.alt = ""; im.loading = "lazy"; im.draggable = false;
      b.appendChild(im);
      b.onclick = (e) => { e.stopPropagation(); go(i - at); };
      t.appendChild(b);
    });
  }
  function show(i) {
    if (set[at] && set[at].full && at !== i) Pics.leave(set[at].full);
    at = i;
    const el = img();
    box().classList.remove("zoomable", "zoomed");
    v.sx = v.sy = 0;
    el.removeAttribute("style");
    el.onload = measure;
    el.alt = set[at].caption || "";
    const it = set[at];
    it.src = (it.full && Pics.at(it.full)) || it.src;
    if (it.src) el.src = it.src; else { v.nw = v.nh = 0; el.removeAttribute("src"); }
    chrome();
    sharper(it, el);
    if (it.src && el.complete && el.naturalWidth) measure();
    if (viaShare() && !set[at].full) blobOf(set[at].src);
  }
  // move by STEP images with a short slide; from a swipe the image is already partly off screen
  function go(step) {
    const to = at + step;
    if (!step || to < 0 || to >= set.length) { settle(); return false; }
    clearTimeout(slideTimer);
    const el = img(), { w } = view(), dir = step > 0 ? -1 : 1;
    el.classList.add("lb-slide");
    v.sx = dir * w * 0.6; v.sy = 0;
    el.style.opacity = "0";
    paint();
    slideTimer = setTimeout(() => {
      el.classList.remove("lb-slide");
      show(to);
      v.sx = -dir * w * 0.25;
      el.style.opacity = "0";
      if (v.nw) paint();
      requestAnimationFrame(() => requestAnimationFrame(() => {
        el.classList.add("lb-slide");
        v.sx = 0;
        el.style.opacity = "";
        if (v.nw) paint();
        slideTimer = setTimeout(() => el.classList.remove("lb-slide"), 220);
      }));
    }, 140);
    return true;
  }
  // a swipe that did not switch slides back into place
  function settle() {
    if (!v.sx && !v.sy) return;
    const el = img();
    el.classList.add("lb-slide");
    v.sx = v.sy = 0;
    paint();
    clearTimeout(slideTimer);
    slideTimer = setTimeout(() => el.classList.remove("lb-slide"), 220);
  }

  // ---- pointer: pinch, pan, swipe between images, swipe down to close, taps ----
  function onDown(e) {
    if (e.target.closest(".lb-ctl")) return;
    try { box().setPointerCapture(e.pointerId); } catch { /* a pointer the page did not see start */ }
    pts.set(e.pointerId, local(e));
    if (pts.size === 2) {
      const [a, b] = [...pts.values()];
      pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, s: v.s };
      drag = null; down = null; v.sx = v.sy = 0;
    } else if (pts.size === 1) {
      drag = { p: local(e), x: v.x, y: v.y, t: Date.now(), axis: null, over: 0 };
      down = { p: local(e), t: Date.now() };
    }
  }
  function onMove(e) {
    if (!pts.has(e.pointerId)) return;
    pts.set(e.pointerId, local(e));
    if (pinch && pts.size >= 2) {
      const [a, b] = [...pts.values()];
      zoomTo(pinch.s * Math.hypot(a[0] - b[0], a[1] - b[1]) / pinch.d, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
    } else if (drag) {
      const p = local(e), dx = p[0] - drag.p[0], dy = p[1] - drag.p[1];
      if (down && Math.hypot(dx, dy) > 8) down = null;
      if (zoomed()) {
        // pan; pushing past the image's edge pulls it with resistance and, far enough, moves to the next image
        v.x = drag.x + dx; v.y = drag.y + dy;
        const want = v.x;
        clamp();
        drag.over = set.length > 1 ? want - v.x : 0;
        v.sx = drag.over * 0.4;
        paint();
        return;
      }
      if (!drag.axis && Math.hypot(dx, dy) > 8) drag.axis = Math.abs(dx) >= Math.abs(dy) ? "x" : "y";
      if (drag.axis === "x") {
        const edge = (dx > 0 && at <= 0) || (dx < 0 && at >= set.length - 1);
        v.sx = edge ? dx * 0.3 : dx;
        v.sy = 0;
      } else if (drag.axis === "y") {
        v.sy = dy; v.sx = 0;
      }
      paint();
    }
  }
  function onUp(e) {
    if (!pts.has(e.pointerId)) return;
    pts.delete(e.pointerId);
    if (pts.size < 2) pinch = null;
    if (pts.size === 1) { const p = [...pts.values()][0]; drag = { p, x: v.x, y: v.y, t: Date.now(), axis: "pan", over: 0 }; return; }
    const d = drag;
    drag = null;
    if (d && e.type === "pointerup") {
      const p = local(e), dx = p[0] - d.p[0], dy = p[1] - d.p[1], ms = Math.max(1, Date.now() - d.t), { w } = view();
      if (zoomed()) {
        if (Math.abs(d.over) > 90) { go(d.over < 0 ? 1 : -1); return; }
        if (v.sx) settle();
      } else if (d.axis === "x") {
        const flick = Math.abs(dx) / ms > 0.5 && Math.abs(dx) > 30;
        if ((Math.abs(dx) > Math.max(60, w * 0.18) || flick) && go(dx < 0 ? 1 : -1)) return;
        settle();
        return;
      } else if (d.axis === "y") {
        if (dy > 110 || (dy > 40 && dy / ms > 0.6)) { close(); return; }
        settle();
        return;
      }
    } else if (v.sx || v.sy) settle();
    if (e.type !== "pointerup" || !down || Date.now() - down.t > 350) return;
    const p = down.p; down = null;
    if (lastTap && Date.now() - lastTap.t < 320 && Math.hypot(p[0] - lastTap.p[0], p[1] - lastTap.p[1]) < 40) {
      clearTimeout(tapTimer); lastTap = null;
      return toggle(p[0], p[1]);
    }
    lastTap = { p, t: Date.now() };
    // one tap beside the fitted image closes the viewer (ChatGPT: a click on the backdrop); on the image it waits for a double tap
    tapTimer = setTimeout(() => { lastTap = null; if (!zoomed() && !onImage(p)) close(); }, 320);
  }
  function onWheel(e) {
    if (e.target.closest(".lb-ctl")) return;
    e.preventDefault();
    const [fx, fy] = local(e);
    // a trackpad's sideways two-finger swipe on the fitted image moves through the set
    if (!e.ctrlKey && !zoomed() && set.length > 1 && Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
      if (Date.now() - wheelAt < 450) return;
      wheelX += e.deltaX;
      if (Math.abs(wheelX) > 60) { wheelAt = Date.now(); const s = wheelX > 0 ? 1 : -1; wheelX = 0; go(s); }
      return;
    }
    wheelX = 0;
    if (e.ctrlKey || !zoomed()) return zoomTo(v.s * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), fx, fy);
    v.x -= e.deltaX; v.y -= e.deltaY;
    paint();
  }
  function onKey(e) {
    if (box().hidden || e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); go(e.key === "ArrowRight" ? 1 : -1); }
    else if (e.key === "+" || e.key === "=") { e.preventDefault(); const { w, h } = view(); zoomTo(v.s * 1.5, w / 2, h / 2); }
    else if (e.key === "-") { e.preventDefault(); const { w, h } = view(); zoomTo(v.s / 1.5, w / 2, h / 2); }
  }

  // ---- save: a download on the Mac / desktop, the share sheet (Save Image -> Photos) on a phone ----
  const viaShare = () => !!(navigator.canShare && matchMedia("(pointer: coarse)").matches
    && navigator.canShare({ files: [new File([""], "x.jpg", { type: "image/jpeg" })] }));
  const media = (src) => /^\/api\/media\/[^?#]+$/.test(src.replace(location.origin, ""));
  function nameOf(it) {
    const path = ((it.full || it.src).split(/[?#]/)[0].split("/").pop() || "image").replace(/%[0-9a-f]{2}/gi, (m) => { try { return decodeURIComponent(m); } catch { return "_"; } });
    const ext = (/\.([a-z0-9]{2,5})$/i.exec(path) || [])[1] || "jpg";
    const cap = String(it.caption || "").replace(/[\\/:*?"<>|\n\r]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 60);
    return cap ? `${cap}.${ext}` : path;
  }
  // A phone's chat holds a small copy (pics.js): it shows at once, or as soon as it is here, and the original takes its place
  // when it has arrived; only for a picture he stays on, so leafing through ten does not fetch ten originals.
  const STAY = 300;
  async function sharper(it, el) {
    if (!it.full) return;
    const gone = () => set[at] !== it || box().hidden;
    if (!it.src) {
      try { it.src = await Pics.load(it.full, 0); } catch { /* the original may still come */ }
      if (gone()) return;
      if (it.src) el.src = it.src;
    }
    await new Promise((ok) => setTimeout(ok, STAY));
    if (gone()) return;
    Pics.full(it.full).then((src) => {
      if (gone() || el.src === src) return;
      el.onload = () => {
        if (!v.nw || !zoomed()) return measure();
        const k = el.naturalWidth / v.nw;
        v.nw = el.naturalWidth; v.nh = el.naturalHeight;
        v.s /= k; v.fit /= k; v.max = Math.max(1, v.fit * 4);
        paint();
      };
      el.src = src;
    }).catch(() => {});
  }
  function blobOf(src) {
    if (!blobs.has(src)) {
      const p = fetch(src, { credentials: "same-origin" }).then((r) => (r.ok ? r.blob() : Promise.reject(new Error(`HTTP ${r.status}`))));
      p.catch(() => blobs.delete(src));
      blobs.set(src, p);
      while (blobs.size > 12) blobs.delete(blobs.keys().next().value);
    }
    return blobs.get(src);
  }
  const say = (t, err) => { if (typeof toast === "function") toast(t, err); };
  async function save(e) {
    e?.stopPropagation();
    const it = set[at];
    if (!it) return;
    if (!viaShare()) {
      const a = document.createElement("a");
      const own = it.full || it.src;
      a.href = media(own) ? `${own}?dl=1&as=${encodeURIComponent(nameOf(it))}` : own;
      a.download = nameOf(it);
      document.body.appendChild(a);
      a.click();
      a.remove();
      return;
    }
    try {
      const data = await blobOf(it.full ? await Pics.full(it.full, true) : it.src);
      const file = new File([data], nameOf(it), { type: data.type || "image/jpeg" });
      await navigator.share({ files: [file] });
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (err && err.name === "NotAllowedError") say(t("ui.lightbox.readyTapAgain"));
      else say(t("ui.lightbox.fetchFailed"), true);
    }
  }

  // ---- open / close ----
  // open(src) shows one image; open([{src, caption}], i) a set starting at image I
  function open(items, i = 0) {
    set = (Array.isArray(items) ? items : [{ src: items }]).filter((x) => x && (x.src || x.full));
    if (!set.length) return;
    clearTimeout(slideTimer);
    img().classList.remove("lb-slide");
    thumbs();
    box().hidden = false;
    show(Math.min(Math.max(0, i), set.length - 1));
    // take the focus, so ← / → reach the viewer and not a focused tab bar or input under it
    box().focus({ preventScroll: true });
  }
  // every image of the message IMG sits in (attachments, single images, galleries, card posters and stills), IMG's own first shown
  const srcOf = (x) => (x.dataset.pic ? Pics.at(x.dataset.pic) || "" : x.currentSrc || x.src);   // "": still a placeholder, its tile is on the way
  const keyOf = (x) => x.dataset.full || srcOf(x);
  function openFrom(el, scope) {
    const root = scope || el.closest(".msg, [data-mid]") || el.parentElement;
    const seen = new Set(), items = [];
    root.querySelectorAll(".atts img, .rich-img img, .rich-zoom").forEach((x) => {
      const key = keyOf(x);
      if (!key || seen.has(key)) return;
      seen.add(key);
      items.push({ key, src: srcOf(x), full: x.dataset.full || "", caption: (x.closest("figure")?.querySelector("figcaption")?.textContent || x.alt || "").trim() });
    });
    const mine = keyOf(el);
    if (!seen.has(mine)) items.unshift({ key: mine, src: srcOf(el), full: el.dataset.full || "", caption: el.alt || "" });
    open(items, Math.max(0, items.findIndex((x) => x.key === mine)));
  }
  function close() {
    clearTimeout(tapTimer); clearTimeout(slideTimer); lastTap = null; pts.clear(); pinch = drag = down = null;
    if (box().contains(document.activeElement)) document.activeElement.blur();
    box().hidden = true;
    if (set[at] && set[at].full) Pics.leave(set[at].full);
    box().style.removeProperty("--lb-fade");
    box().style.removeProperty("--lb-mid");
  }
  function init() {
    const b = box();
    b.addEventListener("pointerdown", onDown);
    b.addEventListener("pointermove", onMove);
    b.addEventListener("pointerup", onUp);
    b.addEventListener("pointercancel", onUp);
    b.addEventListener("wheel", onWheel, { passive: false });
    b.addEventListener("gesturestart", (e) => e.preventDefault());   // iOS: no page zoom fighting the pinch
    b.addEventListener("dblclick", (e) => e.preventDefault());
    q(".lb-x").addEventListener("click", (e) => { e.stopPropagation(); close(); });
    q(".lb-save").addEventListener("click", save);
    q(".lb-prev").addEventListener("click", (e) => { e.stopPropagation(); go(-1); });
    q(".lb-next").addEventListener("click", (e) => { e.stopPropagation(); go(1); });
    document.addEventListener("keydown", onKey);
    addEventListener("resize", () => { if (!b.hidden) measure(); });
  }
  return { open, openFrom, close, init, go, save, name: () => (set[at] ? nameOf(set[at]) : ""), state: () => ({ ...v, i: at, n: set.length, zoomed: zoomed() }) };
})();
