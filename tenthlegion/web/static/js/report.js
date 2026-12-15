// "Report this reply" (App Store guideline 1.2): the flag beside copy under a reply of Tenth Legion opens a small dialog, a reason
// and an optional note, saved on the owner's own Base (POST /api/report, web/report_api.py). Nothing is sent to anyone; once it is
// saved, "Contact the developer" opens a mail he sends himself, shown only when config `support_email` is set.
"use strict";

window.ReportReply = (() => {
  const REASONS = ["harmful", "wrong", "privacy", "other"], NOTE_MAX = 1000;
  const btn = `<button type="button" class="act-report" aria-label="${t("ui.report.title")}" title="${t("ui.report.title")}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 21V4.5M6 5h11.5l-2.6 4 2.6 4H6"/></svg></button>`;
  let box = null, back = null;

  function close() {
    if (!box) return;
    const el = box;
    box = null;
    document.removeEventListener("keydown", onKey, true);
    el.classList.add("cv-out");
    setTimeout(() => el.remove(), matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 160);
    if (back?.isConnected) back.focus({ preventScroll: true });
  }
  // Esc closes this dialog only; Tab stays inside it.
  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); return close(); }
    if (e.key !== "Tab") return;
    const all = [...box.querySelectorAll("input, textarea, a[href], button:not(:disabled)")], a = document.activeElement;
    const end = e.shiftKey ? all[0] : all[all.length - 1];
    if (!box.contains(a) || a === end) { e.preventDefault(); (e.shiftKey ? all[all.length - 1] : all[0]).focus(); }
  }

  function open(mid) {
    if (box || !mid) return;
    back = document.activeElement;
    box = document.createElement("div");
    box.className = `cv-scrim cv-center rp${document.documentElement.dataset.form === "phone" ? " cv-on-phone" : ""}`;
    box.innerHTML = `<form class="cv-dlg" role="dialog" aria-modal="true" aria-labelledby="rp-t"><h2 class="cv-dt" id="rp-t">${t("ui.report.title")}</h2>`
      + `<p class="cv-db">${t("ui.report.where")}</p><div class="rp-why" role="radiogroup" aria-label="${t("ui.report.why")}">`
      + REASONS.map((r) => `<label><input type="radio" name="reason" value="${r}"><span>${t("ui.report." + r)}</span></label>`).join("")
      + `</div><textarea class="cv-in" rows="3" maxlength="${NOTE_MAX}" aria-label="${t("ui.report.note")}" placeholder="${t("ui.report.note")}"></textarea>`
      + `<div class="cv-btns"><button type="button" class="cv-btn" data-x>${t("ui.report.cancel")}</button><button type="submit" class="cv-btn primary" disabled>${t("ui.report.save")}</button></div></form>`;
    document.body.appendChild(box);
    document.addEventListener("keydown", onKey, true);
    const el = box, form = el.firstElementChild, go = form.querySelector("[type=submit]");
    el.addEventListener("click", (e) => { if (e.target === el || e.target.closest("[data-x]")) close(); });
    form.addEventListener("change", () => { go.disabled = !form.reason.value; });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (go.disabled) return;
      const reason = form.reason.value, note = form.querySelector("textarea").value.trim();
      go.disabled = true;
      try { done(el, await api("/api/report", { id: mid, reason, note }, { timeout: 15000 }), mid, reason, note); }
      catch (err) { go.disabled = false; toast(err.message || t("ui.report.failed"), true); }
    });
    form.querySelector("input").focus({ preventScroll: true });
  }

  // Saved: say so, and offer the mail only where the Base names an address for it.
  function done(el, r, mid, reason, note) {
    if (box !== el) return;
    const body = `${t("ui.report.why")}: ${t("ui.report." + reason)}\n${note ? note + "\n" : ""}\n${t("ui.report.mailHint")}\n`;
    const mail = r.support_email ? `mailto:${encodeURIComponent(r.support_email).replace("%40", "@")}?subject=${encodeURIComponent(t("ui.report.mailSubject"))}&body=${encodeURIComponent(body)}` : "";
    el.firstElementChild.innerHTML = `<h2 class="cv-dt" id="rp-t" role="status">${t("ui.report.saved")}</h2><p class="cv-db">${t("ui.report.savedNote")}${mail ? t("ui.report.mailOffer") : ""}</p>`
      + `<div class="cv-btns">${mail ? `<a class="cv-btn" href="${esc(mail)}">${t("ui.report.contact")}</a>` : ""}<button type="button" class="cv-btn primary" data-x>${t("ui.report.done")}</button></div>`;
    el.querySelector("[data-x]").focus({ preventScroll: true });
  }

  document.addEventListener("click", (e) => { const b = e.target.closest?.(".act-report"); if (b) open(b.closest("[data-mid]")?.dataset.mid); });
  return { btn, open };
})();
