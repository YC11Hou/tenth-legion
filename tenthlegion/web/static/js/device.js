// SPDX-License-Identifier: MIT
// This page as a device endpoint (core/endpoints.py): which device and form it is (iPhone App, phone web, Mac App,
// desktop web) and, on a phone, its system location. The iPhone app's LocationSense hands fixes in through
// Device.native; phone web uses the browser's geolocation only once he has allowed it for this site. Every chat
// message carries client and the fix it was typed with (outbox.js), so a message queued offline still says where
// it was written. The Mac never reports a position: its location is not his. One file for all four forms.
"use strict";

const Device = (() => {
  const shell = window.tenthlegionShell || "", KEY = "tenthlegion.fix", RESEND_MS = 20000, MOVED_M = 30;
  let fix = null, status = "", sent = { at: 0, lat: 0, lon: 0, status: "", place: "" }, watch = 0;
  try { fix = JSON.parse(localStorage.getItem(KEY)) || null; } catch { fix = null; }

  const ua = navigator.userAgent;
  const phone = () => shell === "ios" || /iPhone|iPod|Android.*Mobile/.test(ua)
    || (typeof Phone !== "undefined" && Phone.isPhone && Phone.isPhone() && !/Macintosh/.test(ua));
  const model = () => (/iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android" : /Macintosh/.test(ua) ? "Mac" : "");
  const client = () => ({ shell: shell || (navigator.standalone ? "homescreen" : "browser"), form: phone() ? "phone" : "desktop",
    model: model(), caps: window.tenthlegionShellCaps || [] });
  const can = () => phone() && (shell === "ios" ? (window.tenthlegionShellCaps || []).includes("location") : !!navigator.geolocation);

  // Metres between two fixes (equirectangular: plenty for "did he move 30 m").
  function dist(a, b) {
    const k = Math.PI / 180, x = (b.lon - a.lon) * k * Math.cos(((a.lat + b.lat) / 2) * k), y = (b.lat - a.lat) * k;
    return Math.sqrt(x * x + y * y) * 6371000;
  }

  function post(body) {
    return fetch("/api/device/report", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client: client(), ...body }) }).then((r) => r.json()).catch(() => null);
  }

  // A new fix or permission state: sent at once when it moved, changed state, or RESEND_MS passed; the latest one is
  // also kept on the device for the next message (offline included).
  function take(f) {
    if (!f || typeof f !== "object") return;
    status = f.status || "granted";
    if (typeof f.lat === "number") {
      fix = { lat: f.lat, lon: f.lon, acc: f.acc, at: f.at || Date.now(), status, source: f.source || "gps",
        ...["alt", "speed", "course", "place", "street", "city", "region", "country", "cc"].reduce((o, k) => (f[k] != null && f[k] !== "" ? { ...o, [k]: f[k] } : o), {}) };
      try { localStorage.setItem(KEY, JSON.stringify(fix)); } catch { /* private storage: memory only */ }
    }
    const moved = fix && typeof f.lat === "number" ? dist(sent, fix) : 0;
    if (status === sent.status && Date.now() - sent.at < RESEND_MS && moved < MOVED_M && (f.place || "") === sent.place) return;
    sent = { at: Date.now(), lat: fix ? fix.lat : 0, lon: fix ? fix.lon : 0, status, place: f.place || "" };
    post({ location: typeof f.lat === "number" ? fix : { status } });
  }

  // Phone web: the browser's own location, only while the page is visible and only once he allowed it for the site.
  function browser() {
    if (shell || !phone() || !navigator.geolocation || !navigator.permissions) return;
    const on = () => {
      if (document.hidden || watch) return;
      watch = navigator.geolocation.watchPosition((p) => take({ lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy,
        alt: p.coords.altitude, speed: p.coords.speed, course: p.coords.heading, at: p.timestamp, source: "browser" }),
      (e) => { if (e.code === 1) take({ status: "denied" }); }, { enableHighAccuracy: true, maximumAge: 30000, timeout: 20000 });
    };
    const off = () => { if (watch) navigator.geolocation.clearWatch(watch); watch = 0; };
    navigator.permissions.query({ name: "geolocation" }).then((p) => {
      const go = () => (p.state === "granted" ? on() : off());
      p.onchange = go;
      go();
      document.addEventListener("visibilitychange", () => (document.hidden ? off() : p.state === "granted" && on()));
    }).catch(() => {});
  }

  // Ask the shell for a fix now (he starts typing: the message should carry where he is, not where he was).
  function fresh() {
    if (shell === "ios" && can() && typeof Native !== "undefined") Native.post({ location: "now" });
  }

  // The fix a message carries: only from a phone, and only one the device itself has.
  const snapshot = () => (phone() && fix ? { ...fix } : null);

  function start() {
    post({});   // hello: this endpoint and its form
    browser();
    document.addEventListener("focusin", (e) => { if (e.target && e.target.tagName === "TEXTAREA") fresh(); });
  }

  return { start, client, snapshot, fresh, native: take, can, phone };
})();

Device.start();
