// SPDX-License-Identifier: MIT
// Routing overview on the Memory page: the project routing table from GET /api/projects (dispatch/registry.py), one row per
// project — name, one-line purpose, keywords / aliases, folder. Loaded when the panel opens; read-only.
// Uses app.js globals at call time: $, esc, api, toast.
"use strict";

const Routes = (() => {
  function row(p) {
    const words = [...p.aliases, ...p.routes];
    return `<li class="rt-row${p.auto ? " auto" : ""}"><div class="rt-head"><span class="rt-name">${esc(p.name)}</span>
      <span class="rt-purpose">${esc(p.purpose)}</span></div>
      ${words.length ? `<div class="rt-words">${words.map((w) => `<span class="tag">${esc(w)}</span>`).join("")}</div>` : ""}
      <div class="rt-path mono">${esc(p.path)}</div></li>`;
  }

  async function load() {
    try {
      const t = await api("/api/projects");
      $("#routes-count").textContent = window.t("ui.routes.count", { n: t.projects.length });
      $("#routes-body").innerHTML = (t.problems.length ? `<p class="rt-warn small">${t.problems.map(esc).join("<br>")}</p>` : "")
        + `<ol class="rt-list">${t.projects.map(row).join("")}</ol>`;
    } catch (e) { toast(e.message, true); }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const d = document.getElementById("routes");
    if (d) d.addEventListener("toggle", () => { if (d.open) load(); });
  });
  return { load };
})();
