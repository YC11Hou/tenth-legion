// SPDX-License-Identifier: MIT
// Which front end this page is, said to the Mac once per load, and the move off an old one (the user the send key
// was fixed on the Mac, nothing told whether his iPhone ran it). The iPhone app answers "/" from its own copy and fetches the
// new one behind it, so a page can be old from its first second and a plain reload can bring the same old page back. README 4.2.10.
"use strict";

const Fresh = (() => {
  const KEY = "jv-page-ok", LOOKS = [0, 2, 5, 14, 29, 59, 89, 119];   // seconds before each look at the app's own copy: ~70 files on a slow link take minutes
  const cached = location.protocol === "tenthlegion:";
  let own = null, asking = false, moved = false, tries = 0, looked = 0;

  // A page's identity: its scripts and styles with the mtime stamp the server puts on each (server.py versioned_index).
  const pick = (urls) => urls.map((u) => /^\/static\/((?:js|css)\/[^?]+)\?v=(\d+)/.exec(u || "")).filter(Boolean).map((m) => m[1] + "=" + m[2]).sort().join(" ");
  const here = () => own ?? (own = pick([...document.querySelectorAll("script[src],link[href]")].map((e) => e.getAttribute("src") || e.getAttribute("href"))));
  const parsed = new Promise((done) => (document.readyState === "loading" ? addEventListener("DOMContentLoaded", done, { once: true }) : done())).then(here);
  const newest = (sig) => Math.max(0, ...sig.split(" ").map((x) => +x.split("=")[1] || 0));
  async function page(path) {
    const r = await fetch(path, { cache: "no-store", credentials: "same-origin" });
    return r.ok ? pick([...(await r.text()).matchAll(/(?:src|href)="(\/static\/[^"]+)"/g)].map((m) => m[1])) : "";
  }

  function device() {
    const iphone = /iPhone/.test(navigator.userAgent), shell = window.tenthlegionShell;
    if (shell === "ios") return iphone ? "iphone-app" : "ios-app";
    if (shell) return "mac-app";
    return iphone ? (navigator.standalone ? "iphone-homescreen" : "iphone-web") : "desktop-web";
  }
  const stamp = (v) => new Date(v * 1000).toLocaleString("sv-SE", { timeZone: "Asia/Singapore" });   // the record clock, as the log's own lines

  function say(kind, more) {
    const sig = here(), of = (f) => +((sig.match(new RegExp("js/" + f + "\\.js=(\\d+)")) || [])[1] || 0);
    const body = { kind, dev: device(), page: newest(sig), built: sig ? stamp(newest(sig)) : "bundled", app: of("app"), voice: of("voice"), phone: of("phone"), ...more };
    fetch("/api/client/metrics", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {});
  }
  const report = () => parsed.then(() => say("page-load", { how: performance.getEntriesByType("navigation")[0]?.type || "" }));

  // The Mac's front end is V: true if this page is an older one. Asks for the page itself ("?now" always reaches the Mac),
  // and only when V was not already found to be this page. Throws when the Mac cannot be asked.
  async function old(v) {
    const sig = await parsed;
    if (!sig) return false;   // no stamps: the App Store build's own page files, which never come from the Mac
    try { if (localStorage.getItem(KEY) === v + " " + sig) return false; } catch { /* private storage: ask */ }
    const live = await page("/?now=" + v);
    if (!live) throw new Error("no page");
    if (live !== sig) { say("page-old", { live: newest(live), liveBuilt: stamp(newest(live)) }); return true; }
    try { localStorage.setItem(KEY, v + " " + sig); } catch { /* asked again next time */ }
    return false;
  }

  // Would a reload bring another page than this one? In a browser always. In the iPhone app once its own copy has moved, which it
  // does only when every file of the new page is there; each look also makes the app fetch again, so a download the link cut is
  // taken up. After the last of LOOKS it is spent: asked anew on the next return.
  function ready() {
    if (!cached || moved) return true;
    if (!asking && tries < LOOKS.length && Date.now() - looked >= LOOKS[tries] * 1000) {
      asking = true; tries++;
      page("/").then((kept) => { moved = !!kept && kept !== here(); }).catch(() => {}).finally(() => { asking = false; looked = Date.now(); });
    }
    return moved;
  }
  const spent = () => cached && !moved && !asking && tries >= LOOKS.length;
  return { report, old, ready, spent, again: () => { tries = 0; } };
})();
