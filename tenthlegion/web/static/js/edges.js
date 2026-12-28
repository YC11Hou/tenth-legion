// SPDX-License-Identifier: MIT
// What a scroller's edge would cut in half is hidden whole (M0003 12/22): one rule for every list and for the page under
// its header and over the composer band, in all four forms.
// Edges.rows(el, SELECTOR) a list of rows: sets --edge-top / --edge-bot, design.css "a cut row" masks by them
// Edges.under(line, root) px below LINE that the text line, chip or card part LINE runs through still needs to be covered
// Edges.over(line, root) the same above LINE
// A block too tall to hide (a long card, bubble, code block, a picture) is closed at the edge with its own corners and line (lips)
// Edges.page wires the page: its covers are the.edge in.top and in #dock (design.css "page edges")
"use strict";

const Edges = (() => {
  const HEADS = ".cv-glabel, .dk-sec";
  function rows(el, sel) {
    const mark = () => {
      const box = el.getBoundingClientRect(), top = box.top + el.clientTop, foot = top + el.clientHeight;
      const rs = [...el.querySelectorAll(sel)].map((e) => [e.getBoundingClientRect(), e.matches(HEADS)]).filter(([r]) => r.height);
      const over = el.scrollTop > 0 && rs.map(([r]) => r).find((r) => r.top < top - 0.5 && r.bottom > top + 0.5);
      let i = rs.findIndex(([r]) => r.bottom > foot + 0.5);
      if (i > 0 && rs[i - 1][1]) i--;   // a heading whose rows are all out goes with them
      const under = i >= 0 && rs[i][0].top < foot - 0.5 && rs[i][0];
      el.toggleAttribute("data-edge", !!(over || under));
      el.style.setProperty("--edge-top", `${over ? Math.ceil(over.bottom - top) : 0}px`);
      el.style.setProperty("--edge-bot", `${under ? Math.ceil(foot - under.top) : 0}px`);
    };
    el.addEventListener("scroll", mark, { passive: true });
    new MutationObserver(mark).observe(el, { childList: true, subtree: true });
    new ResizeObserver(mark).observe(el);
    return mark;
  }

  // Small things that are whole or gone (a one-line bubble or card too, never its words glued to the cut); a text line is measured by its own glyph box.
  const PIECES = "svg, img, button, input, .actor, .jst, .job-hd, .jd-row", SHELLS = ".msg.user > .tx, .job, .tbox", MAX = 72;
  const under = (line, root) => cut(line, root, 1), over = (line, root) => cut(line, root, -1);
  // WAY 1 covers downwards, -1 upwards: upwards is the same sum on the page turned over (y -> -y).
  function cut(line, root, way) {
    const near = [], shells = [], range = document.createRange(), from = line - (way < 0 ? MAX : 0), to = line + (way < 0 ? 0 : MAX);
    const put = (list, a, b) => list.push(way < 0 ? [-b, -a] : [a, b]);
    // Only branches the MAX px beside LINE touch are walked; a scroller inside shows nothing outside its own box.
    (function walk(node, lo, hi) {
      for (const n of node.childNodes) {
        if (n.nodeType === 3) {
          if (!n.data.trim()) continue;
          range.selectNodeContents(n);
          for (const r of range.getClientRects()) if (r.height && r.bottom > lo && r.top < hi) put(near, Math.max(r.top, lo), Math.min(r.bottom, hi));
        } else if (n.nodeType === 1) {
          const r = n.getBoundingClientRect();
          if (r.height && (r.bottom <= from || r.top >= to)) continue;
          if (n.checkVisibility && !n.checkVisibility()) continue;   // never by contentVisibilityAuto: a page behind another window calls all of it skipped
          if (r.height && r.height <= MAX && n.matches(`${PIECES}, ${SHELLS}`)) put(near, r.top, r.bottom);
          if (n.matches(SHELLS)) put(shells, r.top, r.bottom);
          if (n.matches(".tbox, pre")) walk(n, Math.max(lo, r.top + parseFloat(getComputedStyle(n).paddingTop)), Math.min(hi, r.bottom));
          else if (n.localName !== "svg") walk(n, lo, hi);
        }
      }
    })(root, -Infinity, Infinity);
    line *= way;
    let y = line;
    for (let more = true; more;) {
      more = false;
      for (const [a, b] of near) if (a < y - 0.5 && b > y + 0.5) { y = b; more = true; }
      // a bubble, card or box left with no words of its own below the cut goes with them
      for (const [top, foot] of shells) if (top < y - 0.5 && foot > y + 0.5 && foot - y <= MAX && !near.some(([a, b]) => a >= y - 0.5 && b <= foot + 0.5)) { y = foot; more = true; }
      if (y - line > MAX) return 0;   // something tall (a picture): it runs under the edge as before
    }
    return Math.ceil(y - line);
  }

  // Tall blocks the page's edge runs through. PAD: room between a closed edge and the words inside; GAP: under the header; SLIVER: a card's rest too low to be told as one, gone whole; a picture stays to its last px.
  const TALL = ".msg.user > .tx, .job, .tbox, .codeblk, .rich-img img, .atts img, .rich-av video, .rich-page", PAD = 8, GAP = 8, SLIVER = 48;
  const crossing = (y, root) => [...root.querySelectorAll(TALL)].map((e) => [e, e.getBoundingClientRect()]).filter(([, r]) => r.width && r.top < y - 0.5 && r.bottom > y + 0.5);
  const bare = (e) => e.matches("img, video, .rich-page");
  // Where a page edge at LINE lets the page show again (COVER px past it) and the block closed there, if one is still cut.
  function close(line, root, way) {
    const shown = (r, y) => (way > 0 ? r.bottom - y : y - r.top), gap = way > 0 ? GAP : 0;
    let cover = cut(line, root, way);
    for (let n = 0; n < 4; n++) {
      const y = line + way * cover, hit = crossing(y, root);
      if (!hit.length) return { cover };
      const low = hit.find(([e, r]) => !bare(e) && shown(r, y) < SLIVER);
      if (low) { cover = Math.ceil(way * ((way > 0 ? low[1].bottom : low[1].top) - line)); cover += cut(line + way * cover, root, way); continue; }
      const [e, r] = hit[0];
      if (bare(e)) {   // the room under the header is given up before the picture is
        const deep = Math.max(cover, Math.min(gap, Math.floor(shown(r, line) / 4)));
        return { cover: deep, e, r, pad: 0, rest: shown(r, line + way * deep) };
      }
      const pad = PAD, from = gap + pad;
      const deep = from + cut(line + way * from, root, way), rest = shown(r, line + way * deep);
      if (rest < SLIVER) { cover = Math.ceil(way * ((way > 0 ? r.bottom : r.top) - line)); continue; }
      return { cover: deep, e, r, pad, rest };
    }
    return { cover };
  }
  // The closed edge itself: a strip as wide as the block with its corners, line and ground; page ground outside the corners.
  function lip(edge, at) {
    let el = edge.querySelector(".lip");
    if (!at.e) { if (el) el.remove(); return; }
    if (!el) el = edge.appendChild(Object.assign(document.createElement("i"), { className: "lip" }));
    const c = getComputedStyle(at.e), box = edge.getBoundingClientRect(), put = (k, v) => el.style.setProperty(k, v);
    put("left", `${at.r.left - box.left}px`); put("width", `${at.r.width}px`);
    put("--at", `${at.cover - at.pad}px`); put("--pad", `${at.pad}px`); put("--r", `${Math.min(parseFloat(c.borderTopLeftRadius) || 0, at.rest / 2)}px`);
    put("--line", `${c.borderTopWidth} ${c.borderTopStyle} ${c.borderTopColor}`);
    put("--ink", at.pad ? c.backgroundColor : "transparent");
    put("--own", c.boxShadow === "none" ? "0 0 0 0 transparent" : c.boxShadow);
  }

  // On the move the page fades out at both edges; at rest (data-rest) the line each edge cuts is covered whole. While the
  // back-to-bottom arrow shows, the band under the page is taller by its place (data-jump), so no words ever run behind it.
  function page() {
    const top = document.querySelector(".top"), dock = document.getElementById("dock"), jump = document.getElementById("to-bottom"), body = document.body;
    const cover = (bar) => bar.appendChild(Object.assign(document.createElement("i"), { className: "edge" })), low = cover(dock), high = cover(top);
    let rest = 0;
    const settle = () => {
      const now = document.querySelector(".page:not([hidden])");
      if (!now) return;
      const none = { cover: 0 };
      const upper = body.scrollTop > 4 && high.getClientRects().length ? close(top.getBoundingClientRect().bottom, now, 1) : none;
      const lower = !dock.hidden && low.getClientRects().length ? close(low.getBoundingClientRect().top, now, -1) : none;
      top.style.setProperty("--cut", `${upper.cover}px`);
      dock.style.setProperty("--cut", `${lower.cover}px`);
      lip(high, upper); lip(low, lower);
      [top, dock].forEach((bar) => bar.toggleAttribute("data-rest", true));
    };
    const later = () => { clearTimeout(rest); rest = setTimeout(settle, 120); };
    const moving = () => { [top, dock].forEach((bar) => bar.removeAttribute("data-rest")); later(); };
    const place = () => { dock.toggleAttribute("data-jump", !jump.hidden); later(); };
    body.addEventListener("scroll", moving, { passive: true });
    addEventListener("resize", later);
    document.addEventListener("visibilitychange", later);
    if (window.visualViewport) visualViewport.addEventListener("resize", later);
    new MutationObserver(place).observe(jump, { attributes: true, attributeFilter: ["hidden"] });
    const sizes = new ResizeObserver(later);   // a page switched to, a reply that grew, a taller band
    document.querySelectorAll(".page").forEach((p) => sizes.observe(p));
    sizes.observe(dock);
    place();
  }
  return { rows, under, over, page };
})();
