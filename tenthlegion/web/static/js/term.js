// SPDX-License-Identifier: MIT
// Terminal of a dispatched job: the agent runs in the real Claude Code terminal (dispatch/terminal.py) and this plays
// that terminal's raw bytes (GET /api/jobs/<id>/tty) in xterm.js as they were printed, with nothing parsed or restyled.
// One terminal lives at a time (the open job sheet); its element survives the sheet's re-renders. Global: Terminal (vendor).
//
// Every device parses the bytes at the PTY's own grid (Claude Code's cursor moves address that grid, so any other
// grid garbles its redraws). How it is shown depends on the device:
// - a computer (mouse, wide window) sizes the shared PTY to its box and shows the xterm.js grid itself;
// - a phone, a tablet or any box narrower than the grid shows the same buffer as "flow" text: one block per
// terminal line, colours kept, wrapped by the browser to the box width and scrolled natively. Such devices
// never resize the PTY (it is one per job and Claude Code never re-wraps printed output).
"use strict";

const Term = (() => {
  const FONT = 12.5, PHONE_FONT = 11;                   // FONT: the size of code blocks everywhere in the app (.msg pre)
  const MIN_COLS = 40, MIN_ROWS = 16;                   // the smallest PTY the worker accepts (dispatch/terminal.py)
  const phone = () => innerWidth <= 640;
  // The device that may size the shared PTY: a computer (fine pointer that hovers) with a window wider than a phone.
  const sizer = () => !phone() && matchMedia("(hover: hover) and (pointer: fine)").matches;
  // Opening a job loads the recording's digest (?digest=1: over 90% of a recording is spinner redraws, dropped by the
  // server, jobs.tty_digest). It starts from the digest's latest part and fetches the rest when the reader scrolls to its top
  // (more): the phone's way in carries 20-35 KB/s (tenthlegion/README.md 4.2.5), and a long recording kept a computer waiting
  // 4-7 s (2026-12-17).
  const TAIL = 64 * 1024, FILL = 8 * TAIL, MORE_PX = 240;
  // A stalled request on the phone's lossy link must not freeze the terminal: each fetch is cut after FETCH_MS and
  // retried with backoff; after FAILS_SHOWN misses in a row the slot says so and a tap retries at once.
  const FETCH_MS = 15000, FAILS_SHOWN = 3;
  const SETTLE_MS = 2500;   // longest the terminal stays hidden while it loads and takes this window's size
  const base = () => phone() ? PHONE_FONT : FONT;
  const FONTS = 'ui-monospace, Menlo, "PingFang SC", monospace';   // ui-monospace = SF Mono, the face Terminal uses
  let cur = null;      // {id, el, term, off, live, timer, busy, flow, fl}
  // macOS Terminal-style dark palette; Claude Code's own accents are 24-bit colours and pass through untouched.
  const THEME = { background: "#1c1c1e", foreground: "#e5e5e7", cursor: "#1c1c1e", selectionBackground: "#3a4a63",
    black: "#1c1c1e", red: "#ff6b6b", green: "#5fd38d", yellow: "#f2c55c", blue: "#6aa8ff", magenta: "#d68bf0", cyan: "#5ccfe6", white: "#d6d6d8",
    brightBlack: "#6e6e73", brightRed: "#ff8a8a", brightGreen: "#7ee2a6", brightYellow: "#ffd479", brightBlue: "#8cbcff",
    brightMagenta: "#e2a8f5", brightCyan: "#82def0", brightWhite: "#ffffff" };
  const ANSI = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"];
  const PAL = [...ANSI.map((k) => THEME[k]), ...ANSI.map((k) => THEME["bright" + k[0].toUpperCase() + k.slice(1)])];

  function make(id, tty) {
    const el = document.createElement("div");
    el.className = "jterm";
    const term = new Terminal({ cols: tty.cols, rows: tty.rows, disableStdin: true, cursorBlink: false, scrollback: 100000,
      fontFamily: FONTS, fontSize: FONT, lineHeight: 1.2, theme: THEME, allowProposedApi: true,      // term.unicode (Unicode 11 widths) is a proposed API
      windowOptions: { setWinSizeChars: true } });   // lets the size-mark handler below see CSI 8 t (xterm.js gates it)
    // Unicode 11 widths (an emoji is two cells), as Claude Code lays its lines out: with xterm.js's default v6 table
    // a line after an emoji ran one cell off and kept a stray letter of the previous frame.
    if (typeof Unicode11Addon !== "undefined") { term.loadAddon(new Unicode11Addon.Unicode11Addon()); term.unicode.activeVersion = "11"; }
    el.classList.add("loading");
    const fl = document.createElement("div");
    fl.className = "jflow";
    fl.innerHTML = "<div></div><div></div>";        // settled lines (scrollback, append-only), then the live screen
    el.appendChild(fl);
    const c = { id, el, term, off: -1, live: false, timer: 0, busy: false, opened: false, tail: TAIL, pin: true, sizing: false,
      marks: !!tty.marks, replay: !!tty.replay, flow: false, fl: { el: fl, fixed: 0, cols: 0, type: "", dirty: true } };
    // A cleared scrollback (CSI 3 J) or a new grid (the PTY resized) changes settled lines: the flow view rebuilds.
    term.parser.registerCsiHandler({ final: "J" }, (p) => { if (p[0] === 3) c.fl.dirty = true; return false; });
    term.onScroll(() => { if (atTop(c)) more(c); });
    el.addEventListener("wheel", (e) => { if (e.deltaY < 0 && atTop(c)) more(c); }, { passive: true });
    term.onResize(() => { c.fl.dirty = true; requestAnimationFrame(() => c === cur && c.opened && setFlow(c, choose(c))); });   // re-pick the view only
    // A size mark in the recording (dispatch/terminal.py: CSI 8; rows; cols t where the PTY was resized): the grid
    // changes at that very byte, so what Claude Code printed at each width is parsed at that width.
    term.parser.registerCsiHandler({ final: "t" }, (p) => {
      if (p[0] !== 8 || !(p[1] >= MIN_ROWS / 2 && p[2] >= MIN_COLS / 2)) return false;
      if (p[2] !== term.cols || p[1] !== term.rows) term.resize(p[2], p[1]);
      return true;
    });
    return c;
  }

  // The terminal is shown once its latest output is in and the grid has this window's size, so opening it never
  // flashes a half-loaded or wrong-sized screen; SETTLE_MS caps the wait.
  function reveal(c, force) {
    if (!c.el.classList.contains("loading") || !force && (c.off < 0 || c.sizing)) return;
    c.el.classList.remove("loading");
    fit();
  }

  // Touch scrolling of the xterm.js grid (it only scrolls by wheel): a vertical drag moves the scrollback a line per
  // cell height, and leaves the gesture to the page at the end. The flow view scrolls natively.
  function touch(c) {
    let y = null, acc = 0;
    c.el.addEventListener("touchstart", (e) => { y = e.touches.length === 1 && !c.flow ? e.touches[0].clientY : null; acc = 0; }, { passive: true });
    c.el.addEventListener("touchmove", (e) => {
      if (y === null || c.flow || e.touches.length !== 1) return;
      const b = c.term.buffer.active, ch = c.el.querySelector(".xterm-screen").offsetHeight / c.term.rows || 14;
      acc += y - e.touches[0].clientY;
      y = e.touches[0].clientY;
      const n = Math.trunc(acc / ch);
      if ((acc < 0 && b.viewportY > 0) || (acc > 0 && b.viewportY < b.baseY)) e.preventDefault();
      if (n) { c.term.scrollLines(n); acc -= n * ch; }
    }, { passive: false });
    c.el.addEventListener("touchend", () => { y = null; }, { passive: true });
  }

  // The font is fixed per device (the app's code size, a little smaller on a phone), so nothing moves as output arrives.
  function fit() {
    if (!cur || !cur.opened || !cur.el.parentElement) return;
    const want = base();
    cur.fl.el.style.fontSize = want + "px";
    if (Math.abs(want - cur.term.options.fontSize) > 0.05) { cur.term.options.fontSize = want; requestAnimationFrame(fit); }
    else if (cur.pin) cur.el.parentElement.scrollTop = 1e9;
  }

  // The columns and rows that fill this box at the device's font; null before the first paint.
  function box(c) {
    const slot = c.el.parentElement, screen = c.el.querySelector(".xterm-screen"), cs = getComputedStyle(c.el);
    if (!slot || !screen || !screen.offsetWidth) return null;
    const k = base() / c.term.options.fontSize;
    const cw = screen.offsetWidth / c.term.cols * k, ch = screen.offsetHeight / c.term.rows * k;
    return { cols: Math.floor((slot.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 2) / cw),
             rows: Math.floor((slot.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom) - 2) / ch) };
  }

  // ---- the flow view: the xterm.js buffer as wrapped HTML lines ----
  const hex = (v) => "#" + v.toString(16).padStart(6, "0");
  function c256(n) {
    if (n < 16) return PAL[n];
    if (n < 232) { const v = [0, 95, 135, 175, 215, 255]; n -= 16; return `rgb(${v[(n / 36) | 0]},${v[((n / 6) | 0) % 6]},${v[n % 6]})`; }
    const g = 8 + (n - 232) * 10;
    return `rgb(${g},${g},${g})`;
  }
  function colour(cell, fg) {
    if (fg ? cell.isFgRGB() : cell.isBgRGB()) return hex(fg ? cell.getFgColor() : cell.getBgColor());
    if (fg ? cell.isFgPalette() : cell.isBgPalette()) {
      const n = fg ? cell.getFgColor() : cell.getBgColor();
      return c256(fg && cell.isBold() && n < 8 ? n + 8 : n);   // xterm.js draws bold ANSI colours bright
    }
    return null;
  }
  function style(cell) {
    let fg = colour(cell, true), bg = colour(cell, false);
    if (cell.isInverse()) [fg, bg] = [bg || THEME.background, fg || THEME.foreground];
    let s = "";
    if (cell.isInvisible()) s += "color:transparent;"; else if (fg) s += `color:${fg};`;
    if (bg) s += `background:${bg};`;
    if (cell.isBold()) s += "font-weight:600;";
    if (cell.isDim()) s += "opacity:.5;";
    if (cell.isItalic()) s += "font-style:italic;";
    if (cell.isUnderline() || cell.isStrikethrough())
      s += `text-decoration:${cell.isUnderline() ? "underline " : ""}${cell.isStrikethrough() ? "line-through" : ""};`;
    return s;
  }
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;" }, esc = (t) => t.replace(/[&<>]/g, (m) => ESC[m]);
  const RULE = /^\s*([─━═╌╍┄┅┈┉-])\1{7,}\s*$/, MAX_INDENT = 16, BAND_MARGIN = 8;
  const LEAD = /^\s*(?:[⎿⏺●•│├└✻✶✳✢✽·*❯>]\s+)?/;   // a wrapped line continues under its text, past a tree / bullet glyph
  const blank = (cell) => (cell.getChars() || " ") === " " && !cell.isBgRGB() && !cell.isBgPalette() && !cell.isInverse();

  // One terminal line (rows Y..Z-1, the later ones soft-wrapped continuations) as a <div>. Trailing blanks are dropped;
  // a background that runs to the right edge (a diff line) becomes the whole block's, so it spans the box as it does
  // the grid.
  function lineHTML(b, y, z, cell) {
    let out = "", band = "";
    const text = b.getLine(y) ? b.getLine(y).translateToString(true) : "";
    const rule = RULE.test(text), ind = rule ? 0 : Math.min(MAX_INDENT, LEAD.exec(text)[0].length);
    for (let r = y; r < z; r++) {
      const line = b.getLine(r);
      if (!line) continue;
      let end = line.length;
      if (r === z - 1) {
        // Claude Code pads a diff row with its background to a few cells short of the edge (its right margin), so
        // the band is the background of the last non-blank cell when that is a space within BAND_MARGIN of the edge.
        let last = end;
        while (last > 0 && last > end - BAND_MARGIN) { line.getCell(last - 1, cell); if (!blank(cell)) break; last--; }
        if (last > 0) line.getCell(last - 1, cell);
        if (last > 0 && (cell.getChars() || " ") === " " && (cell.isBgRGB() || cell.isBgPalette()) && !cell.isInverse()) band = colour(cell, false);
        const bandKey = band ? style(cell) : null;
        end = Math.min(end, 2 * line.translateToString(true).length + 2);
        while (end > 0) {
          line.getCell(end - 1, cell);
          if (!(blank(cell) || bandKey && (cell.getChars() || " ") === " " && style(cell) === bandKey)) break;
          end--;
        }
      }
      let run = "", key = null;
      for (let x = 0; x < end; x++) {
        line.getCell(x, cell);
        if (!cell.getWidth()) continue;
        const k = style(cell), ch = cell.getChars() || " ";
        if (r === y && x < ind && ch.charCodeAt(0) > 127) {   // a tree / bullet glyph: exactly one cell, so the indent lines up
          if (run) out += key ? `<span style="${key}">${run}</span>` : run;
          out += `<span class="c1"${k ? ` style="${k}"` : ""}>${esc(ch)}</span>`;
          run = ""; key = null;
          continue;
        }
        if (k !== key) { if (run) out += key ? `<span style="${key}">${run}</span>` : run; run = ""; key = k; }
        run += esc(ch);
      }
      if (run) out += key ? `<span style="${key}">${run}</span>` : run;
    }
    // A rule (Claude Code's input box border, a separator) is one row clipped to the box, never wrapped into several;
    // other lines wrap with a hanging indent under their first text, so a wrapped tree or diff line keeps its column.
    if (rule) return `<div class="rule"${band ? ` style="background:${band}"` : ""}>${out}</div>`;
    const st = (band ? `background:${band};` : "") + (ind ? `padding-left:${ind}ch;text-indent:-${ind}ch;` : "");
    return `<div${st ? ` style="${st}"` : ""}>${out}</div>`;
  }
  function linesHTML(b, from, to, cell) {
    let html = "";
    for (let y = from; y < to;) {
      let z = y + 1;
      while (z < to && b.getLine(z) && b.getLine(z).isWrapped) z++;
      html += lineHTML(b, y, z, cell);
      y = z;
    }
    return html;
  }

  // Settled lines (scrolled off the PTY's screen, which Claude Code no longer touches) are appended once; the live
  // screen below them is redrawn on every update, its trailing empty rows dropped.
  function render(c) {
    const b = c.term.buffer.active, F = c.fl, [done, live] = F.el.children, cell = b.getNullCell();
    const slot = c.el.parentElement, st = slot ? slot.scrollTop : 0;   // a reader scrolled back stays where they are
    if (F.dirty || F.cols !== c.term.cols || F.type !== b.type || b.baseY < F.fixed) {
      done.textContent = ""; F.fixed = 0; F.cols = c.term.cols; F.type = b.type; F.dirty = false;
    }
    let end = b.baseY;
    while (end > F.fixed && b.getLine(end) && b.getLine(end).isWrapped) end--;
    if (end > F.fixed) { done.insertAdjacentHTML("beforeend", linesHTML(b, F.fixed, end, cell)); F.fixed = end; }
    let last = b.length;
    while (last > F.fixed) {
      const line = b.getLine(last - 1);
      if (!line || line.translateToString(true) !== "" || line.isWrapped) break;
      line.getCell(line.length - 1, cell);
      if (!blank(cell)) break;
      last--;
    }
    live.innerHTML = linesHTML(b, F.fixed, last, cell);
    if (slot && !c.pin && slot.scrollTop !== st) slot.scrollTop = st;
  }

  // Which view this device shows: the grid when its PTY follows this box (a computer, live resizable job) or when the
  // grid fits the box at the device's font; otherwise the flow view.
  function choose(c) {
    if (c.replay) return !sizer();     // drawn from a log: plain lines, laid out for whatever box shows them
    if (sizer() && c.resizable && c.live) return false;
    const b = box(c);
    return b ? b.cols < c.term.cols : c.flow;
  }
  function setFlow(c, on) {
    if (on === c.flow) { if (on) render(c); return; }
    c.flow = on;
    c.el.classList.toggle("flow", on);
    if (on) { c.fl.dirty = true; render(c); } else { c.fl.el.children[0].textContent = ""; c.fl.el.children[1].textContent = ""; c.term.refresh(0, c.term.rows - 1); }
    fit();
  }

  // Pick the view; a computer showing a live job whose worker can resize its PTY (tty.resizable) asks for the
  // columns and rows that fill this box, so Claude Code lays its output out for this window instead of a fixed width.
  function adapt() {
    const c = cur;
    if (!c || !c.opened) return;
    setFlow(c, choose(c));
    if (c.replay && !c.flow) {
      const b = box(c);
      if (b && (b.cols !== c.term.cols || b.rows !== c.term.rows)) c.term.resize(Math.max(MIN_COLS, b.cols), Math.max(MIN_ROWS, b.rows));
    }
    if (c.flow || !c.resizable || !c.live || !sizer()) return reveal(c);
    const b = box(c);
    if (!b) return;
    const cols = Math.max(MIN_COLS, b.cols), rows = Math.max(MIN_ROWS, b.rows);
    if (cols === c.term.cols && rows === c.term.rows) return reveal(c);
    clearTimeout(c.sizeTimer);
    c.sizing = true;
    c.sizeTimer = setTimeout(async () => {
      try {
        const r = await fetch(`/api/jobs/${encodeURIComponent(c.id)}/tty/size`, { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cols, rows, phone: false }) });
        // A recording with size marks brings the new grid at the byte it took effect (fetched now); an older one
        // is resized here.
        if (r.ok && c === cur) { if (c.marks) { clearTimeout(c.timer); c.timer = 0; pull(); } else { c.term.resize(cols, rows); fit(); } }
      } catch (e) { /* offline: the next resize retries */ }
      setTimeout(() => { c.sizing = false; reveal(c); }, c.marks ? 900 : 400);   // Claude Code's redraw at the new width lands first
    }, c.off < 0 ? 0 : 300);
  }

  // A screen taller than the window scrolls, kept at the bottom (the live line) unless the reader scrolled up.
  // The sheet re-renders into a fresh slot (scrollTop 0), so the reader's place is kept here and put back (attach).
  function follow(slot) {
    slot.onscroll = () => {
      if (!cur) return;
      cur.pin = slot.scrollTop + slot.clientHeight >= slot.scrollHeight - 4;
      cur.st = slot.scrollTop;
      if (!cur.pin && slot.scrollTop < MORE_PX) more(cur);
    };
  }

  // The reader reached the top of a recording cut to its tail: replace it by the whole digest, keeping the line they are
  // on. A tail that fills no screen first takes a longer one (FILL): a whole one can keep the server busy 1-6 s.
  function more(c, tail = 0) {
    if (!c.cut || c.busy) return;
    c.cut = false;
    c.tail = tail;
    c.redo = true;       // what is on screen stays until the whole digest is here (pull)
    clearTimeout(c.timer);
    c.timer = 0;
    c.off = -1;
    pull();
  }

  // The grid scrolls inside xterm.js, not in the slot: reaching its first line asks for the rest too.
  const atTop = (c) => { const b = c.term.buffer.active; return c === cur && c.cut && !c.flow && b.baseY > 0 && b.viewportY === 0 && !c.el.classList.contains("loading"); };

  async function ask(c, q) {
    const ctl = new AbortController(), cut = setTimeout(() => ctl.abort(), FETCH_MS);
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(c.id)}/tty?${q}`, { credentials: "same-origin", cache: "no-store", signal: ctl.signal });
      return { r, raw: r.ok ? await r.arrayBuffer() : null };
    } finally { clearTimeout(cut); }
  }

  async function pull() {
    const c = cur;
    if (!c || c.busy) return;
    c.busy = true;
    try {
      const first = c.off < 0;
      const early = c.early;
      c.early = null;
      const { r, raw } = await (early || ask(c, first ? `digest=1&tail=${c.tail}` : `from=${c.off}`));
      if (c !== cur) { c.busy = false; return; }
      c.fails = 0;
      failed(c, false);
      if (r.ok) {
        const buf = new Uint8Array(raw), size = +r.headers.get("X-Tty-Size") || 0;
        const from = +r.headers.get("X-Tty-From") || 0;
        if (first && c.redo) {
          const b = c.term.buffer.active, slot = c.el.parentElement;
          c.redo = false;
          c.keep = slot ? slot.scrollHeight - slot.scrollTop : null;
          c.keepRows = c.flow ? null : b.baseY - b.viewportY;
          c.term.reset();
          c.fl.dirty = true;
        }
        if (first) {
          const next = r.headers.get("X-Tty-Next");
          c.off = next === null ? from + buf.length : +next;
          c.cut = from > 0;
          const g = /^(\d+)x(\d+)$/.exec(r.headers.get("X-Tty-Grid") || "");   // a tail: the grid its first byte was printed at
          if (g) c.term.resize(+g[1], +g[2]);
          if (from > 0) c.term.write("\x1b[2m" + t("ui.term.scrollForMore") + "\x1b[0m\r\n");
        }
        // Shown once every byte so far is in (a long recording comes in several chunks), never midway through it.
        const done = () => {
          if (c !== cur) return;
          if (c.flow) render(c);
          const slot = c.el.parentElement;
          if (c.pin && slot) slot.scrollTop = 1e9;
          if (c.off < size) return;
          if (slot) slot.classList.toggle("tty-wait", !size && c.live);
          if (slot && c.keep != null) { slot.scrollTop = slot.scrollHeight - c.keep; c.keep = null; }
          const b = c.term.buffer.active;
          if (c.keepRows != null) { c.term.scrollToLine(Math.max(0, b.baseY - c.keepRows)); c.keepRows = null; }
          reveal(c);
          if (slot && c.cut && !c.busy && (c.flow ? slot.scrollHeight < 1.5 * slot.clientHeight : b.baseY < c.term.rows / 2)) more(c, c.tail < FILL ? FILL : 0);
        };
        if (buf.length) { if (!first) c.off += buf.length; c.term.write(buf, done); } else done();
        if (c.off < size) { c.busy = false; return pull(); }
      } else if (first) { c.off = 0; reveal(c); }
    } catch (e) {
      // Timed out or the link dropped: retry (1, 2, 4, 8 s) whether or not the job still runs, and say so after a few.
      c.busy = false;
      if (c !== cur) return;
      c.fails = (c.fails || 0) + 1;
      if (c.fails >= FAILS_SHOWN) failed(c, true);
      c.timer = setTimeout(() => { c.timer = null; pull(); }, Math.min(1000 * 2 ** (c.fails - 1), 8000));
      return;
    }
    c.busy = false;
    if (c === cur && c.live) c.timer = setTimeout(pull, 1000);
  }

  // The slot tells a reader the network failed instead of showing an empty box; a tap retries now.
  function failed(c, on) {
    const slot = c.el.parentElement;
    if (!slot) return;
    slot.classList.toggle("tty-failed", on);
    if (on && !slot.dataset.retry) {
      slot.dataset.retry = "1";
      slot.addEventListener("click", () => {
        if (!slot.classList.contains("tty-failed") || cur !== c) return;
        clearTimeout(c.timer); c.timer = null; c.fails = 0; failed(c, false); pull();
      });
    }
  }

  // Put job J's terminal into SLOT (an element of the freshly painted sheet) and keep it fed while J runs.
  function attach(slot, j) {
    if (!slot || !j.tty || typeof Terminal === "undefined") return false;
    if (!cur || cur.id !== j.id || cur.replay !== !!j.tty.replay) {
      stop();
      cur = make(j.id, j.tty);
      cur.early = ask(cur, `digest=1&tail=${TAIL}`);   // on its way while the terminal is being set up
      cur.early.catch(() => {});                       // pull meets the failure and retries
    }
    // The first open waits until the sheet is on screen: xterm.js adds its style sheets and measures twice, each a restyle of
    // the whole page.
    if (!cur.opened && !cur.drawn) {
      const c = cur;
      slot.appendChild(c.el);
      c.next = j;
      if (!c.due) c.due = requestAnimationFrame(() => setTimeout(() => { c.drawn = true; if (c === cur && c.el.parentElement) attach(c.el.parentElement, c.next); }, 0));
      return true;
    }
    const moved = cur.el.parentElement !== slot;
    slot.appendChild(cur.el);
    if (moved && !cur.pin && cur.st) slot.scrollTop = cur.st;
    follow(slot);
    if (!cur.opened) {
      cur.term.open(cur.el); cur.opened = true; touch(cur);
      cur.el.appendChild(cur.fl.el);   // after xterm.js's own element
      const c = cur;
      setTimeout(() => c === cur && c.off >= 0 && reveal(c, true), SETTLE_MS);   // nothing in yet: keep "loading"
    }
    else if (!cur.flow) cur.term.refresh(0, cur.term.rows - 1);
    fit();
    const wasLive = cur.live;
    cur.live = j.status === "running" || j.status === "queued";
    cur.resizable = !!j.tty.resizable;
    cur.el.classList.toggle("fill", cur.resizable && cur.live);   // a grid sized to the box sits centred in it
    cur.marks = !!j.tty.marks;      // with size marks the recording itself sets the grid; else the record holds the PTY size
    if (!cur.marks && !cur.replay && (j.tty.cols !== cur.term.cols || j.tty.rows !== cur.term.rows)) cur.term.resize(j.tty.cols, j.tty.rows);
    adapt();   // the view before the first paint, so a narrow screen never lays out the wide grid
    requestAnimationFrame(adapt);
    if (!cur.timer && !cur.busy) pull();
    else if (cur.live && !wasLive) pull();
    return true;
  }

  function stop() {
    if (!cur) return;
    clearTimeout(cur.timer);
    cur.term.dispose();
    cur = null;
  }

  addEventListener("resize", () => { fit(); adapt(); });
  // Another device may have resized the PTY meanwhile: coming back to this page takes it back to this window.
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { fit(); adapt(); } });
  // Resolves when the terminal being opened has its first bytes: at once when there is none, 300 ms at most.
  const first = () => (cur && cur.early ? Promise.race([cur.early.catch(() => {}), new Promise((ok) => setTimeout(ok, 300))]) : Promise.resolve());
  return { attach, stop, fit, first };
})();
