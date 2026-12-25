// SPDX-License-Identifier: MIT
// Ledger panel (general ledger): what the user handed over and how each matter stands, one line on top of the Agent panel and a sheet
// behind it (GET /api/overseer, overseer/page.py; a matter's words, requirements and proofs on unfolding it).
// No polling: read at start, on return to the foreground and when the job list changes, at most every GAP ms.
// Uses app.js globals at call time: $, $$, esc, cjk, api, sheet, closeSheet, toast; Jobs.render / Jobs.openJob.
"use strict";

const Ledger = (() => {
  const GAP = 20000;
  let data = null, at = 0, timer = 0;
  const stamp = (iso) => (iso ? `${+String(iso).slice(5, 7)}/${+String(iso).slice(8, 10)} ${String(iso).slice(11, 16)}` : "");
  const group = (key) => ((data && data.groups.find((g) => g.key === key)) || { rows: [] }).rows;

  function bar() {
    if (!data || !data.open) return "";
    const him = group("him").length, stuck = data.backlog || 0;
    const tail = [him ? t("ui.overseer.nHim", { n: him }) : "", stuck ? t("ui.overseer.nStuck", { n: stuck }) : ""].filter(Boolean).join(" · ");
    return `<button type="button" class="ov-bar" data-ledger><b>${t("ui.overseer.title")}</b><span>${t("ui.overseer.nOpen", { n: data.open })}${data.inner ? t("ui.overseer.nSplit", { his: data.his, inner: data.inner }) : ""}${tail ? ` · ${tail}` : ""}</span></button>`;
  }

  function row(r) {
    const next = r.status === "done" ? "" : r.status !== "him" && r.him ? t("ui.overseer.needsHim", { what: r.him }) : r.next ? t("ui.overseer.next", { who: r.who_label, what: r.next }) : "";
    const left = r.status === "done" ? (r.closed ? t("ui.overseer.doneAt", { at: stamp(r.closed.at), abbr: data.abbr }) : "") : r.left ? t("ui.overseer.left", { what: r.left }) : "";
    return `<li class="ov-row"><details data-matter="${esc(r.id)}"><summary><span class="ov-pill ${r.status}">${esc(r.label)}</span>
      <span class="ov-main"><b>${cjk(esc(r.title))}</b>${left ? `<span>${cjk(esc(left))}</span>` : ""}${next ? `<span>${cjk(esc(next))}</span>` : ""}</span>
      <span class="ov-n">${r.met}/${r.total}</span></summary><div class="ov-body"></div></details></li>`;
  }

  function matter(m) {
    const said = m.said.map((s) => `<blockquote><time>${stamp(s.at)} ${esc(data.abbr)}</time>${cjk(esc(s.words))}</blockquote>`).join("");
    const reqs = m.reqs.map((q) => `<li><span class="ov-pill ${q.state}">${esc(q.label)}</span><div><b>${cjk(esc(q.text))}</b>${q.proof ? `<p>${stamp(q.proof.at)} ${cjk(esc(q.proof.how || ""))}${q.proof.result ? ` → ${cjk(esc(q.proof.result))}` : ""}</p>` : ""}</div></li>`).join("");
    const jobs = m.jobs.map((id) => `<a class="joblink" data-open-job="${esc(id)}" href="#chat" role="button">${esc(id)}</a>`).join(" ");
    const plans = m.plans.map((p) => `<li><time>${stamp(p.at)}</time> ${esc(p.act)}${p.method ? ` · ${cjk(esc(p.method))}` : ""}${p.back ? ` → ${cjk(esc(p.back))}` : ""}</li>`).join("");
    return `<h4>${t("ui.overseer.said")}</h4>${said}<h4>${t("ui.overseer.reqs")}</h4><ol class="ov-reqs">${reqs}</ol>${plans ? `<h4>${t("ui.overseer.plans")}</h4><ul class="ov-plans">${plans}</ul>` : ""}${jobs ? `<h4>${t("ui.overseer.jobs")}</h4><p class="ov-jobs">${jobs}</p>` : ""}`;
  }

  function open() {
    if (!data) return;
    const parts = data.groups.filter((g) => g.rows.length).map((g) => {
      const body = `<ol class="ov-list">${g.rows.map(row).join("")}</ol>`;
      return g.key === "done" ? `<details class="ov-done"><summary>${t("ui.overseer.g_done")}<i>${g.rows.length}</i></summary>${body}</details>`
        : `<h3>${t("ui.overseer.g_" + g.key)}<i>${g.rows.length}</i></h3>${body}`;
    }).join("");
    sheet(`<div class="ov-sheet"><h2>${t("ui.overseer.title")}</h2><p class="ov-sub">${t("ui.overseer.sub", { n: data.open, at: `<span class="num">${stamp(data.at)}</span>`, abbr: esc(data.abbr) })}</p>${parts}
      <button class="btn wide" id="s-x">${t("ui.overseer.close")}</button></div>`, (el) => {
      $("#s-x", el).onclick = closeSheet;
      $$("details[data-matter]", el).forEach((d) => (d.ontoggle = () => fill(d)));
      $(".ov-sheet", el).addEventListener("click", (e) => {
        const j = e.target.closest("[data-open-job]");
        if (j) { e.preventDefault(); e.stopPropagation(); Jobs.openJob(j.dataset.openJob); }
      });
    });
  }

  async function fill(d) {
    const box = $(".ov-body", d);
    if (!d.open || box.firstChild) return;
    box.innerHTML = `<p class="ov-sub">${t("ui.overseer.loading")}</p>`;
    try { box.innerHTML = matter(await api("/api/overseer/" + encodeURIComponent(d.dataset.matter))); }
    catch (e) { box.innerHTML = ""; d.open = false; toast(e.message, true); }
  }

  async function load() {
    at = Date.now();
    try { data = await api("/api/overseer"); } catch { return; }       // offline: the last read stays
    if (typeof Jobs !== "undefined") Jobs.render();
  }
  function poke() {
    if (timer || document.hidden) return;
    timer = setTimeout(() => { timer = 0; load(); }, Math.max(0, at + GAP - Date.now()));
  }

  document.addEventListener("visibilitychange", poke);
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-ledger]");
    if (b) { e.preventDefault(); open(); }
  });
  return { bar, poke, open, get n() { return data ? data.open : 0; } };
})();
