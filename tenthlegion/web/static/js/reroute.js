// SPDX-License-Identifier: MIT
// Router notices (core/router.py): a chat message saying which project's agent a message was dispatched to, with
// one-tap reroute buttons (another project or Tenth Legion itself) and a picker of every project; a tap posts
// /api/route {id, target}, the reply is a fresh notice. Uses app.js globals at call time: esc, api, toast.
"use strict";

const Reroute = (() => {
  const name = (t) => (t === "tenthlegion" ? window.t("ui.reroute.tenthlegionOwn") : t);

  function html(m) {
    const r = m.route;
    if (!r) return "";
    const taken = new Set((r.hops || []).map((h) => h.project));
    const rest = (r.all || []).filter((p) => !taken.has(p) && !(r.options || []).includes(p));
    return `<div class="rr" data-rr="${esc(r.id)}"><span class="rr-q">${t("ui.reroute.wrong")}</span>
      ${(r.options || []).map((t) => `<button type="button" class="rr-btn" data-rr-to="${esc(t)}">${esc(name(t))}</button>`).join("")}
      ${rest.length ? `<select class="rr-sel" aria-label="${t("ui.reroute.toOther")}"><option value="">${t("ui.reroute.other")}</option>${rest.map((p) => `<option>${esc(p)}</option>`).join("")}</select>` : ""}</div>`;
  }

  async function send(box, target) {
    if (!target || box.classList.contains("sent")) return;
    box.classList.add("sent");
    try {
      await api("/api/route", { id: box.dataset.rr, target });
      toast(t("ui.reroute.done", { name: name(target) }));
    } catch (e) {
      box.classList.remove("sent");
      toast(t("ui.reroute.failed", { error: e.message }), true);
    }
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest(".rr-btn");
    if (b) send(b.closest(".rr"), b.dataset.rrTo);
  });
  document.addEventListener("change", (e) => {
    if (e.target.matches(".rr-sel")) send(e.target.closest(".rr"), e.target.value);
  });
  return { html };
})();
