// SPDX-License-Identifier: MIT
// The iPhone app on iOS 26+ draws the composer, the agent strip, the back-to-bottom arrow and the header's round keys itself, as
// the system's Liquid Glass over the page (iosapp/GlassChrome.swift). The page's own elements stay as the one state (#say, #att-tray,
// #jobs-dock, #to-bottom, the header keys), out of sight: this file tells the shell what they hold and turns touches there into the
// same events here, so drafts, the outbox, files and dictation run through the code every other form uses. README 4.2.18.
"use strict";

const GlassDock = (() => {
  const root = document.documentElement, on = () => root.dataset.glassdock === "1";
  const $1 = (s) => document.querySelector(s);
  const HOLD_UP = 80;                      // same slide as voice.js CANCEL_PX
  const sent = {};                         // what the shell was last told, by part
  let epoch = 0, box, native = "", raw, due = false, focused = false, composing = false;

  const post = (m) => Native.post({ dock: m });
  function tell(part, value) {
    const s = JSON.stringify(value);
    if (sent[part] === s) return;
    sent[part] = s;
    post({ [part]: value });
  }

  // ---- the box: whoever writes it in code (setSay, a command, a draft put back) also writes the native one
  function put(text) {
    raw.set.call(this, text);
    if (this === box) later();
    if (this !== box || text === native) return;
    native = text;
    post({ text, epoch: ++epoch });
  }

  // The private room has the same native row, standing for its own box: one row, two boxes, and no word of one ever lands in the other.
  const room = () => { const el = $1("#incognito"); return el && !el.hidden ? el : null; };
  const IN_ROOM = new Set(["text", "focus", "send", "menu", "height", "paste", "pick", "file", "picked", "drop"]);      // the rest belongs to the chat behind it

  function own(el) {
    if (Object.hasOwn(el, "value")) return;
    Object.defineProperty(el, "value", { configurable: true, get() { return raw.get.call(this); }, set: put });
    el.focus = () => { paint(); if (el === box) post({ focus: true }); };
    el.blur = () => { if (el === box) post({ focus: false }); };
  }

  function turn() {
    const el = room()?.querySelector("textarea") || $1("#say");
    if (el === box) return;
    if (focused) { focus(false); post({ focus: false }); }
    own(el);
    box = el;
    native = raw.get.call(el);
    post({ text: native, epoch: ++epoch });
  }

  const fire = (type, Kind = Event, init = {}) => box.dispatchEvent(new Kind(type, { bubbles: type !== "focus" && type !== "blur", ...init }));

  function typed({ t, e, composing: open }) {
    turn();
    if (e !== epoch) return;               // typed over a text the page has replaced since
    if (open && !composing) fire("compositionstart", CompositionEvent);
    native = t;
    raw.set.call(box, t);
    if (typeof S !== "undefined") S.typedAt = Date.now();
    if (!open && composing) fire("compositionend", CompositionEvent);
    composing = open;
    fire("input", InputEvent, { isComposing: open });
    later();
  }

  function focus(now) {
    focused = now;
    if (!now && composing) { composing = false; fire("compositionend", CompositionEvent); }
    fire(now ? "focus" : "blur", FocusEvent);
  }

  // ---- what the shell shows, read off the page's own elements
  const small = new Map();                 // attachment key -> its picture, small, as base64
  function picture(a, img) {
    if (small.has(a.key) || !img) return small.get(a.key);
    const draw = () => {
      const c = Object.assign(document.createElement("canvas"), { width: 168, height: 168 }), k = Math.max(168 / img.naturalWidth, 168 / img.naturalHeight);
      const w = img.naturalWidth * k, h = img.naturalHeight * k;
      try {
        c.getContext("2d").drawImage(img, (168 - w) / 2, (168 - h) / 2, w, h);
        small.set(a.key, c.toDataURL("image/jpeg", 0.8).split(",")[1]);
      } catch { small.set(a.key, ""); }
      later();
    };
    if (img.complete && img.naturalWidth) draw(); else img.addEventListener("load", draw, { once: true });
    return small.get(a.key);
  }

  function files(atts, tray) {
    const now = atts.map((a) => ({ key: a.key, name: a.name, state: a.state, pct: a.pct || 0, remove: t("ui.app.removeAtt", { name: a.name }),
      picture: picture(a, $1(`${tray} .att[data-k="${a.key}"] img`)) || "" }));
    for (const k of small.keys()) if (!now.some((a) => a.key === k)) small.delete(k);
    return now;
  }

  // The unfolded list row by row, in the words the page's own rows hold; "key" finds the row again when it is tapped there.
  function list(el) {
    const word = (e, s) => (e.querySelector(s)?.textContent || "").replace(/\s+/g, " ").trim(), rows = [];
    const bar = el.querySelector("[data-ledger]");
    if (bar) rows.push({ key: "ledger", name: word(bar, "b"), side: word(bar, "span") });
    for (const e of el.querySelectorAll(".jd-list > li")) {
      if (e.classList.contains("jd-sec")) { rows.push({ head: [...e.childNodes].map((n) => n.textContent.trim()).filter(Boolean).join(" ") }); continue; }
      const tone = [...e.classList].find((c) => c.startsWith("dot-"));
      const tags = [...e.querySelectorAll(".jd-task > :is(.jd-ask, .jd-fu, .jd-held, .jd-sst)")].map((n) => n.textContent.trim());
      const rest = [...(e.querySelector(".jd-task")?.childNodes || [])].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
      rows.push({ key: e.dataset.openJob || "", tone: tone ? tone.slice(4) : "", name: word(e, ".actor"), side: word(e, ".jst.waits") || word(e, ".jd-el"),
        task: [...tags, rest].filter(Boolean).join(" \u00b7 "), now: [word(e, ".jb-n"), word(e, ".jd-doing")].filter(Boolean).join(" "), left: word(e, ".jd-eta") });
    }
    return rows;
  }

  function open(key) {
    const el = key === "ledger" ? $1("#jobs-dock [data-ledger]") : [...document.querySelectorAll("#jobs-dock [data-open-job]")].find((e) => e.dataset.openJob === key);
    el?.click();
  }

  function agents() {
    const el = $1("#jobs-dock"), head = el && !el.hidden && el.querySelector(".jd-head");
    if (!head) return { on: false };
    const b = head.querySelector("b"), ask = b.querySelector(".jd-ask"), parts = [...b.querySelectorAll(".jd-part")].filter((p) => !p.contains(ask));
    const words = (parts.length ? parts.map((p) => p.textContent) : [b.textContent.replace(ask?.textContent || "", "")]).map((x) => x.replace(/^[\s·]+|[\s·]+$/g, "")).filter(Boolean);
    const open = el.classList.contains("open");
    return { on: true, open, rows: open ? list(el) : [], running: !!head.querySelector(".pulse"), asks: ask?.textContent || "", parts: words };
  }

  function jump() {
    const b = $1("#to-bottom"), on = !b.hidden && !root.dataset.kb && !$1("#jobs-dock").classList.contains("open");
    return { on, text: on && b.classList.contains("has-new") ? b.querySelector("span").textContent : "" };
  }

  // Something else over the page there (a sheet, a viewer, a call): the controls stand back.
  const OWN = "#app, #dock, #incognito, .top, .m-scrim, .m-drawer";
  function clear(x, y) {
    const el = document.elementFromPoint(x, y);
    return !el || el === document.body || el === root || !!el.closest(OWN);
  }

  function header() {
    const seen = (id) => { const b = $1(id); return !!b && !b.hidden; }, title = $1("#m-title");
    if (room()) return { on: clear(innerWidth / 2, $1(".inc-top").getBoundingClientRect().bottom - 32), title: "", new: false, badge: false, back: true };
    return { on: clear(innerWidth / 2, $1(".top").getBoundingClientRect().bottom - 32), title: title && !title.hidden ? title.textContent : "",
      new: seen("#m-new"), badge: seen("#m-menu .m-badge"), back: false };
  }

  function paint() {
    due = false;
    if (!on()) return;
    turn();
    const up = Phone.isPhone() && !$1("#app").hidden, priv = room();
    tell("top", up ? header() : { on: false });
    tell("low", up && (priv || !$1("#dock").hidden) && clear(innerWidth / 2, innerHeight - 64));
    tell("ready", priv ? !!(box.value.trim() || Incognito.atts.length) : sendable());
    tell("plus", true);
    tell("mic", !priv && !$1("#btn-voice").hidden);
    tell("listening", Voice.active());
    tell("placeholder", box.placeholder);
    tell("files", priv ? files(Incognito.atts, "#incognito .att-tray") : files(S.atts, "#att-tray"));
    tell("agents", priv ? { on: false } : agents());
    tell("jump", priv ? { on: false, text: "" } : jump());
    const name = (id) => $1(id)?.getAttribute("aria-label") || "";
    tell("names", { menu: name(priv ? "#incognito .inc-back" : "#m-menu"), new: name("#m-new"), incognito: t("ui.incognito.title"), attach: name("#btn-attach"), mic: name("#btn-voice"), send: name(priv ? "#incognito .send" : "#dock .send"), bottom: t("ui.app.toBottom") });
  }

  // One look per frame however much changed. A frame may never come while the app is in the background: a timer stands in.
  function later() {
    if (due || !on()) return;
    due = true;
    if (document.hidden) setTimeout(paint, 200); else requestAnimationFrame(paint);
  }

  /** The drawer's place (phone.js set): 0 closed. 1 open; MS = the time its own transition takes. */
  function slide(part, animate) {
    if (!on()) return;
    const cs = getComputedStyle(root), wide = $1("#m-drawer")?.offsetWidth || 0, calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    post({ shift: { x: Math.round(part * wide * 10) / 10, part, ms: animate && !calm ? (parseFloat(cs.getPropertyValue("--t-move")) || 0.24) * 1000 : 0 } });
  }

  // ---- touches on the native controls
  function pointer(type, up) {
    const b = $1("#btn-voice");
    b.setPointerCapture = () => {};        // no real pointer stands behind it
    b.dispatchEvent(new PointerEvent(type, { bubbles: true, button: 0, clientY: 1000 - up }));
  }

  const asFile = (f) => new File([Uint8Array.from(atob(f.data), (c) => c.charCodeAt(0))], f.name, { type: f.type });

  function paste(list) {
    if (room()) return Incognito.add(list.map(asFile));
    const dt = new DataTransfer();
    for (const f of list) dt.items.add(asFile(f));
    document.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  }

  // Files of the native pickers, one message each, go through the page's own file box: its limits, upload and draft are the only ones.
  let picked = null, pickedIn = null;
  function pick() { picked = new DataTransfer(); pickedIn = room(); if (!pickedIn) $1("#file-pick").onclick(); }
  function file(f) {
    if (f.big) toast(t("ui.app.tooBig", { name: f.name }), true);
    else picked?.items.add(asFile(f));
  }
  function handPicked() {
    const files = picked?.files, pickBox = $1("#file-pick");
    picked = null;
    if (!files?.length || pickedIn !== room()) return;        // chosen for the other box: into neither
    if (pickedIn) return Incognito.add([...files]);
    pickBox.files = files;
    pickBox.dispatchEvent(new Event("change", { bubbles: true }));
  }

  const ACT = {
    text: typed, focus, paste, pull: (v) => Phone.pull(v),
    send: () => (room()?.querySelector(".inc-dock") || $1("#dock")).requestSubmit(),
    pick, file, picked: handPicked,
    drop: (key) => (room() ? Incognito.drop(key) : dropAtt(key)),
    mic: ({ at, up }) => pointer({ down: "pointerdown", move: "pointermove", up: "pointerup" }[at], up),
    hold: ({ at, up }) => Voice.native(at, up > HOLD_UP),
    agents: () => $1("#jobs-dock .jd-head")?.click(),
    row: open, bottom: () => $1("#to-bottom").click(),
    menu: () => $1(room() ? "#incognito .inc-back" : "#m-menu").click(), new: () => $1("#m-new").click(), incognito: () => Incognito.open(),
    height: (h) => root.style.setProperty("--gd", `${Math.round(h)}px`),
  };

  function start() {
    if (!Native.can("glassdock") || !$1("#say")) return;
    box = $1("#say");
    raw = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value");
    root.dataset.glassdock = "1";
    own(box);
    // A tap on the page puts the keyboard away, as a tap outside a web text box does.
    document.addEventListener("click", (e) => { if (focused && e.isTrusted && !e.target.closest(".cmd-pal")) box.blur(); }, true);
    const seen = new MutationObserver(later), look = (el, o) => el && seen.observe(el, o);
    look(document.body, { childList: true, subtree: false });
    // Looked at again once any move is over: a transition cut short ends without an event, and its layer still hid what came.
    // The room asks for the keyboard before the next frame may come: its box is taken over at once.
    new MutationObserver(() => { turn(); later(); setTimeout(later, 400); }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden"] });
    look($1("#app"), { attributes: true, attributeFilter: ["data-page"] });
    look($1("#dock"), { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class", "aria-disabled", "aria-label", "placeholder"] });
    look($1("#to-bottom"), { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class"] });
    look($1("#m-title"), { childList: true, characterData: true, subtree: true });
    look(root, { attributes: true, attributeFilter: ["data-kb", "data-form"] });
    addEventListener("resize", later);
    for (const end of ["animationend", "transitionend", "transitioncancel"]) document.addEventListener(end, later);      // what moved away may have hidden what came
    document.addEventListener("visibilitychange", later);
    native = box.value;
    post({ text: native, epoch: epoch = Date.now() });      // a page loaded anew starts over there too, above any epoch of the one before
    paint();
  }

  return { start, slide, on: (kind, value) => (!room() || IN_ROOM.has(kind)) && ACT[kind]?.(value), get active() { return on(); } };
})();

GlassDock.start();
