// SPDX-License-Identifier: MIT
// File-change diffs in execution traces (built by tenthlegion/core/diffs.py), shown open like Claude Code's terminal: line
// number, +/− sign, green / red rows, the changed words of a replaced line marked darker; the "+N −M" bar folds it.
// Folded diffs stay folded across re-renders. Used by trace.js for AI Legion's turns, folded traces and dispatched jobs
// alike, and by md for ```diff blocks in replies. Uses app.js globals: esc.
"use strict";

const Diff = (() => {
  const shut = new Set();             // keys (tool_use ids) of folded diffs

  // Changed span of each line in a "−" run paired in order with the "+" run after it: common prefix / suffix trimmed,
  // kept only when the two lines are mostly alike (a rewritten line stays all-new, like Claude Code shows it).
  function words(lines) {
    const span = lines.map(() => null);
    for (let i = 0; i < lines.length; ) {
      let a = i; while (a < lines.length && lines[a][0] === "-") a++;
      let b = a; while (b < lines.length && lines[b][0] === "+") b++;
      if (a > i && b > a) {
        for (let k = 0; k < Math.min(a - i, b - a); k++) {
          const x = lines[i + k][1], y = lines[a + k][1];
          let p = 0; while (p < x.length && p < y.length && x[p] === y[p]) p++;
          let q = 0; while (q < x.length - p && q < y.length - p && x[x.length - 1 - q] === y[y.length - 1 - q]) q++;
          if ((p + q) * 2 >= Math.max(x.length, y.length) && (p + q < x.length || p + q < y.length)) {
            span[i + k] = [p, x.length - q]; span[a + k] = [p, y.length - q];
          }
        }
      }
      i = b > i ? b : i + 1;
    }
    return span;
  }

  const code = (x, sp) => (sp && sp[1] > sp[0] ? `${esc(x.slice(0, sp[0]))}<mark>${esc(x.slice(sp[0], sp[1]))}</mark>${esc(x.slice(sp[1]))}` : esc(x)) || " ";
  const row = (cls, no, sign, html) => `<div class="dl ${cls}"><span class="no">${no ?? ""}</span><span class="sg">${sign}</span><span class="cd">${html}</span></div>`;

  function rows(d) {
    return (d.hunks || []).map((h, i) => {
      let o = h.o, n = h.n;
      const span = words(h.lines);
      const lines = h.lines.map(([t, x], k) => {
        const no = t === "-" ? o : n;
        if (t !== "+" && o != null) o++;
        if (t !== "-" && n != null) n++;
        return row(t === "+" ? "add" : t === "-" ? "del" : "ctx", no, t === " " ? "" : t === "-" ? "−" : "+", code(x, span[k]));
      }).join("");
      return (i ? `<div class="dl gap"><span class="no"></span><span class="sg"></span><span class="cd">⋯</span></div>` : "") + lines;
    }).join("");
  }

  // The one "+N −M" of a file's bar and of a turn's summary: a side with nothing in it is left out.
  function stat(add, del) {
    const side = (cls, sign, n) => (n ? `<span class="d-n ${cls}">${sign}${n}</span>` : ""), both = [side("d-add", "+", add), side("d-del", "−", del)].filter(Boolean);
    return both.length ? `<span class="d-stat">${both.join(" ")}</span>` : "";
  }

  function html(d, key) {
    if (!d) return "";
    const more = d.cut ? `<div class="diff-more">${t("ui.diff.moreLines", { n: d.cut })}</div>` : "";
    return `<details class="diff" data-k="${esc(key)}"${shut.has(key) ? "" : " open"}><summary>
      ${stat(d.add, d.del)}<span class="d-lb">${d.new ? t("ui.diff.newFile") : t("ui.diff.changed")}</span></summary>
      <div class="diff-body"><div class="diff-rows">${rows(d)}</div></div>${more}</details>`;
  }

  // "changed N files +a -d" for a trace's summary line; files are told apart by the step's argument (the path).
  function total(steps) {
    const ed = (steps || []).filter((s) => s.diff);
    if (!ed.length) return "";
    const files = new Set(ed.map((s) => s.arg || s.id)).size;
    return sum(files, ed.reduce((a, s) => a + s.diff.add, 0), ed.reduce((a, s) => a + s.diff.del, 0));
  }
  function sum(files, add, del) {
    return `<span class="d-sum">${t(files === 1 ? "ui.diff.filesChangedOne" : "ui.diff.filesChanged", { n: files })} ${stat(add, del)}</span>`;
  }

  // A ```diff block in a reply (unified diff text): headers grey, @@ lines blue, +/− rows as in the trace.
  function fence(src) {
    const ls = String(src).replace(/\n$/, "").split("\n"), body = [];
    const tagged = ls.map((x) => (/^(\+\+\+|---) |^diff |^index /.test(x) ? ["h", x] : /^@@/.test(x) ? ["@", x] : [x[0] === "+" || x[0] === "-" ? x[0] : " ", x.slice(1)]));
    const span = words(tagged);
    tagged.forEach(([t, x], k) => body.push(t === "h" || t === "@" ? row(t === "h" ? "hdr" : "hunk", "", "", esc(x) || " ")
      : row(t === "+" ? "add" : t === "-" ? "del" : "ctx", "", t === " " ? "" : t === "-" ? "−" : "+", code(x, span[k]))));
    return `<div class="diff fence"><div class="diff-body"><div class="diff-rows">${body.join("")}</div></div></div>`;
  }

  document.addEventListener("toggle", (e) => {
    const d = e.target;
    if (d.matches && d.matches("details.diff")) d.open ? shut.delete(d.dataset.k) : shut.add(d.dataset.k);
  }, true);

  return { html, total, sum, stat, fence };
})();
