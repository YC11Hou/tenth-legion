// SPDX-License-Identifier: MIT
// The record clock: the zone the server writes naive stamps in (chat.jsonl, job records; <meta name="jv-record-tz">,
// core/localtz.STORE). Clock.parse(naive) -> ms, Clock.now -> naive stamp, Clock.label(zone) -> short zone name.
"use strict";

const Clock = (() => {
  const KEY = "jv-record-tz";
  const ok = (z) => { try { return !!z && !!new Intl.DateTimeFormat("en", { timeZone: z }); } catch { return false; } };
  let found = "";
  // The meta sits after the scripts in <head>, so it is read on first use; kept on the device for offline.html.
  function zone() {
    if (found) return found;
    const m = document.querySelector('meta[name="jv-record-tz"]'), z = m && m.content;
    if (ok(z)) { found = z; try { localStorage.setItem(KEY, z); } catch { /* private storage */ } return z; }
    let kept = null;
    try { kept = localStorage.getItem(KEY); } catch { /* private storage */ }
    return ok(kept) ? kept : Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  }
  function parts(ms, z) {
    return Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: z, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(ms).map((x) => [x.type, x.value]));
  }
  // Minutes the zone is ahead of UTC at instant ms.
  function offset(ms, z) {
    const p = parts(ms, z);
    return (Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - Math.floor(ms / 1000) * 1000) / 60000;
  }
  // A naive "YYYY-MM-DD[T ]HH:MM[:SS]" on the record clock -> epoch ms (NaN when unreadable).
  function parse(naive) {
    const s = String(naive || "").replace(" ", "T"), z = zone();
    const asUtc = Date.parse(s.length === 16 ? s + ":00Z" : s + "Z");
    if (isNaN(asUtc)) return NaN;
    let t = asUtc - offset(asUtc, z) * 60000;
    const again = asUtc - offset(t, z) * 60000;   // across a DST change the second guess is the right one
    if (again !== t) t = again;
    return t;
  }
  function now() {
    const p = parts(Date.now(), zone());
    return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}`;
  }
  // A short label for a zone from Intl; a bare offset (GMT+8) when no locale names it.
  function label(z) {
    let off = "";
    for (const loc of ["en-US", "en-NZ", "en-GB", "en-AU", "en-SG", "en-IN"]) {
      try {
        const n = new Intl.DateTimeFormat(loc, { timeZone: z, timeZoneName: "short" }).formatToParts(Date.now()).find((x) => x.type === "timeZoneName");
        if (n && !/^(GMT|UTC)/.test(n.value)) return n.value;
        if (n && !off) off = n.value;
      } catch { /* unknown zone */ }
    }
    return off || z;
  }
  // Time a task has used, the one way it is written (card, panel, drawer, sheet): whole minutes, hours past sixty.
  function spent(secs) {
    const m = Math.floor(Math.max(0, +secs || 0) / 60), h = Math.floor(m / 60), t = window.t;
    return m < 1 ? t("ui.jobs.minUnder1") : m < 60 ? t("ui.jobs.min", { n: m }) : m % 60 ? t("ui.jobs.hourMin", { h, m: m % 60 }) : t("ui.jobs.hour", { h });
  }
  return { zone, parse, now, label, spent };
})();

// Live elapsed clocks (Thinking · N sec, the turn head, a running step, an agent's time): whole seconds floored from a base
// fixed per turn / job, drawn by ONE timer woken just past the next whole-second step of any clock, never a free 1 s
// interval with rounding (2026-12-18: a late tick or a redraw skipped or repeated a second, a poll's latency moved it back).
const Live = (() => {
  const skews = new Map(), painters = [];
  const now = () => Date.now() / 1000;
  let soon = Infinity, timer = 0;
  // The server's clock minus this device's for KEY: the largest seen (latency and a stored answer only make it smaller),
  // so a later poll never moves a running clock back.
  function skew(key, serverNow) {
    const s = serverNow ? serverNow - now() : 0, old = skews.get(key);
    if (old === undefined || s > old) { if (skews.size > 2000) skews.clear(); skews.set(key, s); }
    return skews.get(key);
  }
  // Whole STEP-second units since T0 (on this device's clock); notes when it next changes for the timer.
  function secs(t0, step = 1, at = now()) {
    const n = Math.max(0, Math.floor((at - t0) / step + 1e-6));
    soon = Math.min(soon, t0 + (n + 1) * step);
    return n * step;
  }
  function wake() {
    soon = Infinity;
    const at = now();
    painters.forEach((p) => { try { p(at); } catch (e) { setTimeout(() => { throw e; }); } });
    // the soonest step of a clock on screen, at most a second away, never closer than 50 ms to the last wake
    const wait = Math.min(Math.max(soon - now(), 0.05), 1);
    timer = setTimeout(wake, wait * 1000 + 3);
  }
  // PAINT(at) redraws its clocks through secs; every painter runs on the one timer.
  function every(paint) { painters.push(paint); clearTimeout(timer); timer = setTimeout(wake, 0); }
  return { skew, secs, every, now };
})();
