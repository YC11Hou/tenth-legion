// SPDX-License-Identifier: MIT
// Tells the Mac whether this page is in front (visible and focused) and on which conversation, so phone notifications
// wait while he reads Tenth Legion on any device. Same file for
// desktop web, TenthLegion.app, phone web and the iPhone app.
const Presence = (() => {
  const page = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const BEAT = 20000;
  const front = () => !document.hidden && document.hasFocus();
  const conv = () => (typeof Convs !== "undefined" && Convs.id) || "home";
  let last = null;

  function send(leaving) {
    const f = leaving === true ? false : front();
    if (f === last && !f) return;
    last = f;
    const body = JSON.stringify({ page, front: f, conv: conv(), form: document.documentElement.dataset.form || "" });
    try {
      fetch("/api/presence", { method: "POST", credentials: "same-origin", keepalive: true,
                               headers: { "Content-Type": "application/json" }, body }).catch(() => {});
    } catch (e) { /* a report is best effort: a missed one only means a phone notification more */ }
  }

  document.addEventListener("visibilitychange", () => send());
  for (const ev of ["focus", "blur", "pageshow"]) addEventListener(ev, () => send());
  addEventListener("pagehide", () => send(true));
  setInterval(() => { if (front()) { last = null; send(); } }, BEAT);
  send();
  return { get front() { return front(); }, send };
})();
