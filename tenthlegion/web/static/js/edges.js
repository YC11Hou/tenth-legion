// SPDX-License-Identifier: MIT
// What a scroller's edge would cut in half is hidden whole (M0003 12/22): one rule for every list and for the phone header.
// Edges.rows(el, SELECTOR) a list of rows: sets --edge-top / --edge-bot, design.css "a cut row" masks by them
// Edges.under(line, root) px below LINE that the text line, chip or card part LINE runs through still needs to be covered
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

  // Small things that are whole or gone; a text line is measured by its own glyph box.
  const PIECES = "svg, img, button, input, .actor, .jst, .job-hd, .jd-row", SHELLS = ".msg.user > .tx, .job, .tbox", MAX = 72;
  function under(line, root) {
    const near = [], shells = [], range = document.createRange();
    // Only branches the first MAX px below LINE touch are walked; a scroller inside shows nothing outside its own box.
    (function walk(node, lo, hi) {
      for (const n of node.childNodes) {
        if (n.nodeType === 3) {
          if (!n.data.trim()) continue;
          range.selectNodeContents(n);
          for (const r of range.getClientRects()) if (r.height && r.bottom > lo && r.top < hi) near.push([Math.max(r.top, lo), Math.min(r.bottom, hi)]);
        } else if (n.nodeType === 1) {
          const r = n.getBoundingClientRect();
          if (r.height && (r.bottom <= line || r.top >= line + MAX)) continue;
          if (n.checkVisibility && !n.checkVisibility({ contentVisibilityAuto: true })) continue;
          if (r.height && r.height <= MAX && n.matches(PIECES)) near.push([r.top, r.bottom]);
          if (n.matches(SHELLS)) shells.push([n, r]);
          if (n.matches(".tbox, pre")) walk(n, Math.max(lo, r.top + parseFloat(getComputedStyle(n).paddingTop)), Math.min(hi, r.bottom));
          else if (n.localName !== "svg") walk(n, lo, hi);
        }
      }
    })(root, -Infinity, Infinity);
    let y = line;
    for (let more = true; more;) {
      more = false;
      for (const [a, b] of near) if (a < y - 0.5 && b > y + 0.5) { y = b; more = true; }
      // a bubble, card or box left with no words of its own below the cut goes with them
      for (const [, r] of shells) if (r.top < y - 0.5 && r.bottom > y + 0.5 && r.bottom - y <= MAX && !near.some(([a, b]) => a >= y - 0.5 && b <= r.bottom + 0.5)) { y = r.bottom; more = true; }
      if (y - line > MAX) return 0;   // something tall (a picture): it runs under the header as before
    }
    return Math.ceil(y - line);
  }
  return { rows, under };
})();
