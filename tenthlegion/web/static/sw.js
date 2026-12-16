// SPDX-License-Identifier: MIT
// Service worker (README 4.2.16): only for opening the page. When Tenth Legion's Mac is out of reach the page itself cannot
// load (it is served by the Mac), so a navigation that fails, hangs or gets the relay's error page is answered with the
// cached offline.html, which shows the offline banner and keeps a queue on the device. Nothing else is intercepted or
// cached. The server stamps VERSION with offline.html's mtime, so a changed page installs a new worker.
const VERSION = "__V__", CACHE = "tenthlegion-offline-" + VERSION, PAGE = "/static/offline.html", WAIT = 12000;
// A worker has no i18n.js: its one string is copied from i18n/<lang>/ui.json, the language from ?lang= (app.js registers it).
const LANG = (() => { try { return new URL(self.location.href).searchParams.get("lang") || ""; } catch (e) { return ""; } })()
  || ((self.navigator && self.navigator.language) || "").replace(/^zh.*/, "zh-CN");
const TEXT = { en: { "ui.sw.newMessage": "New message" }, "zh-CN": { "ui.sw.newMessage": "新消息" } };
const t = (k) => (TEXT[LANG] || TEXT.en)[k] || TEXT.en[k];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.add(new Request(PAGE, { cache: "reload" }))).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith("tenthlegion-offline-") && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;
  e.respondWith((async () => {
    try {
      const r = await Promise.race([fetch(e.request), new Promise((_, no) => setTimeout(() => no(new Error("slow")), WAIT))]);
      if ((r.status >= 502 && r.status <= 504) || r.status === 530) throw new Error("relay " + r.status);
      return r;
    } catch (err) {
      return (await caches.match(PAGE)) || Response.error();
    }
  })());
});

// Web Push (js/push.js): every push shows a notification (iOS demands it); shown / opened are acked, an ack never blocks it.
const ack = (id, event) => fetch("/api/push/ack", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ id, event, standalone: true }) }).catch(() => {});

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : "" }; }
  const conv = d.conv || "home", id = d.id || "";
  const shown = self.registration.showNotification(d.title || "Tenth Legion", { body: d.body || t("ui.sw.newMessage"), tag: d.tag || "tenthlegion-" + conv,
    renotify: true, data: { conv, id }, icon: "/static/icons/icon-180.png", badge: "/static/icons/icon-180.png" });
  const badge = self.navigator && self.navigator.setAppBadge ? self.navigator.setAppBadge(d.n || 1).catch(() => {}) : null;
  e.waitUntil(Promise.all([shown, badge, id ? ack(id, "shown") : null]));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const { conv = "home", id = "" } = e.notification.data || {};
  e.waitUntil(Promise.all([id ? ack(id, "opened") : null, (async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (wins.length) {
      const w = wins.find((c) => c.focused) || wins[0];
      try { await w.focus(); } catch (err) { /* focus can be refused; the message still opens the conversation */ }
      w.postMessage({ type: "open", conv });
      return;
    }
    await self.clients.openWindow("/?c=" + encodeURIComponent(conv) + "#chat");
  })()]));
});
