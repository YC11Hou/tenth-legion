// SPDX-License-Identifier: MIT
// Web Push for the browser and the home-screen web app (iOS 16.4+): Tenth Legion's new messages pop on the lock screen like
// WeChat. Subscribes once permission is granted and posts the subscription on every load (the
// server dedupes by endpoint); asks with a small bar while permission is undecided; a tapped notification opens its
// conversation (sw.js posts {type: "open"} or opens /?c=<id>). Native shells have their own notifications: nothing here.
const Push = (() => {
  "use strict";
  const SNOOZE = "jv.push.later", WEEK = 7 * 864e5;
  const root = document.documentElement;
  const standalone = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const ios = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const supported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const shell = () => !!root.dataset.native || !!window.tenthlegionShell;   // set by Native.start (js/native.js)
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private storage: asked again next load */ } },
  };
  let key = "", bar = null, state = "idle";

  // base64url VAPID public key -> the raw bytes PushManager.subscribe takes.
  function bytes(b64) {
    const s = atob((b64 + "===".slice((b64.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(s, (c) => c.charCodeAt(0));
  }
  function same(buf, want) {
    if (!buf) return false;
    const a = new Uint8Array(buf);
    return a.length === want.length && a.every((x, i) => x === want[i]);
  }
  const post = (path, body) => fetch(path, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  // Subscribe (or renew one made with another server key) and tell the server; quiet on failure, retried next load.
  async function subscribe() {
    if (!key) return false;
    try {
      const reg = await navigator.serviceWorker.ready, want = bytes(key);
      let sub = await reg.pushManager.getSubscription();
      if (sub && !same(sub.options && sub.options.applicationServerKey, want)) { await sub.unsubscribe().catch(() => {}); sub = null; }
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: want });
      const r = await post("/api/push/sub", { sub: sub.toJSON(), form: root.dataset.form || "desktop", standalone: standalone() });
      state = r.ok ? "on" : "failed";
      return r.ok;
    } catch (e) {
      state = "failed";
      console.warn("[push]", e);
      return false;
    }
  }

  function hide() { if (bar) { bar.remove(); bar = null; } }

  // The ask bar: Enable is the user gesture iOS needs for requestPermission; Later snoozes it for a week.
  function ask() {
    if (bar || Date.now() - (+store.get(SNOOZE) || 0) < WEEK) return;
    bar = document.createElement("div");
    bar.className = "push-ask";
    bar.setAttribute("role", "status");
    bar.innerHTML = `<span class="pa-text">${t("ui.push.askText")}</span>`
      + `<button type="button" class="pa-later">${t("ui.push.later")}</button><button type="button" class="pa-on">${t("ui.push.turnOn")}</button>`;
    bar.querySelector(".pa-later").addEventListener("click", () => { store.set(SNOOZE, String(Date.now())); hide(); });
    bar.querySelector(".pa-on").addEventListener("click", async () => {
      let p = "default";
      try { p = await Notification.requestPermission(); } catch (e) { console.warn("[push]", e); }
      hide();
      if (p === "granted") subscribe();
    });
    document.body.appendChild(bar);
  }

  // A notification tapped while no page was open lands on /?c=<id>: open it once the conversations are in, drop the query.
  function fromQuery() {
    const c = new URLSearchParams(location.search).get("c");
    if (!c) return;
    const t0 = Date.now();
    (function wait() {
      const app = document.getElementById("app");
      if (typeof Convs !== "undefined" && app && !app.hidden && Convs.items.length) {
        if (Convs.id !== c) Convs.open(c);
        history.replaceState(null, "", location.pathname + location.hash);
        return;
      }
      if (Date.now() - t0 < 300000) setTimeout(wait, 250);
    })();
  }

  // He is reading: the badge and the notifications still on the lock screen are stale.
  async function clearShown() {
    try { navigator.clearAppBadge && navigator.clearAppBadge().catch(() => {}); } catch { /* not supported */ }
    try {
      const reg = await navigator.serviceWorker.getRegistration();
      if (reg && reg.getNotifications) (await reg.getNotifications()).forEach((n) => n.close());
    } catch { /* best effort */ }
  }

  async function start() {
    fromQuery();
    if (shell() || !supported()) return;
    navigator.serviceWorker.addEventListener("message", (e) => {
      const d = e.data || {};
      if (d.type === "open" && d.conv && typeof Convs !== "undefined" && Convs.id !== d.conv) Convs.open(d.conv);
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) clearShown(); });
    if (!document.hidden) clearShown();
    if (ios() && !standalone()) return;   // iPhone Safari: push exists only for the home-screen web app
    try {
      const r = await fetch("/api/push/key", { credentials: "same-origin" });
      if (!r.ok) return;
      key = (await r.json()).key || "";
    } catch { return; }
    if (!key) return;
    if (Notification.permission === "granted") subscribe();
    else if (Notification.permission === "default" && standalone()) ask();   // asked only in the home-screen app, never over a desktop page
  }

  start();
  return { subscribe, ask, hide, get state() { return state; }, get bar() { return bar; } };
})();
