// SPDX-License-Identifier: MIT
// Reach: can this device get to Tenth Legion's Mac? The page (web, iPhone app, TenthLegion.app) is served by the Mac itself, so when
// the Mac drops off the net nothing the Mac does can tell the user: this side has to.
// A failed send (outbox.js) or a broken event stream starts probing /api/auth/state; failing for cfg.confirm marks the
// Mac offline and a one-line banner at the top says so with the count waiting; a tap shows since when (his local time,
// labelled) and what happens next. A third-party probe tells "the Mac is gone" from "this phone has no network". Back online: the banner goes, the
// outbox is pushed at once, and once it has drained the server is told which queued messages it just got, so the chat's
// first line after the outage says how long it was down and which messages are being answered (server.py chat_outage).
const Reach = (() => {
  const KEY = "tenthlegion.reach";
  const cfg = { probeTimeout: 6000, gap: 3000, confirm: 15000, every: 10000, flap: 5000, keep: 30000, web: "https://captive.apple.com/hotspot-detect.html" };   // tests shorten it
  let st = { down: false, since: 0, kind: "", seen: 0, tz: "", abbr: "", sent: [] }, deps = null, timer = 0, fails = 0, first = 0, probing = false, upAt = 0;

  // Every answer of the Mac moves `seen`: alone it is stored once per cfg.keep. WebKit keeps every write in a log it cannot
  // shrink while the page is open (TenthLegion.app, 12/17: 33,000 writes in 35 h, 1 GB).
  let kept = "", keptSeen = 0;
  const save = (now) => {
    const s = JSON.stringify({ ...st, seen: 0 });
    if (s === kept && Math.abs(st.seen - keptSeen) < (now === true ? 1 : cfg.keep)) return;
    try { localStorage.setItem(KEY, JSON.stringify(st)); kept = s; keptSeen = st.seen; } catch (e) { /* private storage */ }
  };
  const read = () => { try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { return {}; } };
  const phone = () => window.tenthlegionShell === "ios" || /iPhone|iPad|Android/i.test(navigator.userAgent);
  const dev = () => (phone() ? t("ui.reach.devPhone") : t("ui.reach.devHere"));

  // HH:MM on his clock with its label (K-time-1); the zone comes from the server while it is reachable, kept for when it is not.
  function hm(ms) {
    const tz = st.tz || Intl.DateTimeFormat().resolvedOptions().timeZone || Clock.zone(), abbr = st.abbr || Clock.label(tz);
    try { return new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", hour12: false }).format(ms) + " " + abbr; }
    catch (e) { return new Date(ms).toTimeString().slice(0, 5); }
  }
  // Whole minutes down, floored; under one minute it is "just now".
  const ago = (ms) => (ms < 60000 ? t("ui.reach.justDropped") : t("ui.reach.minutesAgo", { m: Math.floor(ms / 60000) }));

  // ------------------------------------------------------------ banner
  // One line (what is down + how many wait); a tap opens the details (since when, what happens next, retry cadence).
  function paint() {
    const b = document.getElementById("mac-off");
    if (!b) return;
    if (!st.down) { b.hidden = true; return; }
    remember();
    save();
    wireBanner(b);
    const n = deps ? deps.queued() : 0, where = dev(), open = b.dataset.open === "1";
    const wait = n ? t(n === 1 ? "ui.reach.queuedOne" : "ui.reach.queuedN", { n, where }) : t("ui.reach.willQueue", { where });
    const tail = st.kind === "phone" ? t("ui.reach.tailPhone") : t("ui.reach.tailMac");
    const lastSeen = st.seen && st.since - st.seen > 120000 ? t("ui.reach.lastSeen", { time: hm(st.seen) }) : "";
    b.querySelector(".mo-title").textContent = st.kind === "phone" ? t("ui.reach.noNetwork", { where }) : t("ui.reach.macOffline");
    b.querySelector(".mo-n").textContent = n ? t("ui.reach.queuedCount", { n }) : "";
    b.querySelector(".mo-body").textContent = t(st.kind === "phone" ? "ui.reach.bodyPhone" : "ui.reach.bodyMac", { since: hm(st.since), wait, tail });
    b.querySelector(".mo-sub").textContent = t("ui.reach.sub", { ago: ago(Date.now() - st.since), s: Math.round(cfg.every / 1000), last: lastSeen });
    b.querySelector(".mo-body").hidden = b.querySelector(".mo-sub").hidden = !open;
    b.setAttribute("aria-expanded", String(open));
    b.dataset.kind = st.kind;
    b.hidden = false;
    place();
  }

  // The head becomes title + count + chevron once; tapping the strip folds the details in and out.
  function wireBanner(b) {
    if (b.dataset.wired) return;
    b.dataset.wired = "1";
    b.querySelector(".mo-head").innerHTML = `<span class="mo-title"></span><span class="mo-n"></span>`
      + Icon("down", "mo-chev");
    b.tabIndex = 0;
    const flip = () => { b.dataset.open = b.dataset.open === "1" ? "" : "1"; paint(); };
    b.addEventListener("click", flip);
    b.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
  }

  // Sticks right under the header, whatever its height on this device.
  function place() {
    const b = document.getElementById("mac-off"), top = document.querySelector("#app > header.top");
    if (b && top && !b.hidden) b.style.top = Math.round(top.getBoundingClientRect().height) + "px";
  }

  // A new outage starts folded. One that only a lone answer interrupted (gone again within cfg.flap) is the same one: the
  // details he had just opened stay open.
  function refold() {
    const b = document.getElementById("mac-off");
    if (b && first - upAt > cfg.flap) b.dataset.open = "";
  }

  // ------------------------------------------------------------ probing
  async function hit(url, opt) {
    const c = new AbortController(), t = setTimeout(() => c.abort(), cfg.probeTimeout);
    try { return await fetch(url, { cache: "no-store", ...opt, signal: c.signal }); } finally { clearTimeout(t); }
  }

  // The Mac answers itself: JSON from the service, not the relay's error page (502 / 530 HTML) nor a timeout.
  async function macUp() {
    try {
      const r = await hit("/api/auth/state", { credentials: "same-origin" });
      if (!r.ok || !/json/.test(r.headers.get("content-type") || "")) return false;
      const d = await r.json();
      if (d.tz) { st.tz = d.tz; st.abbr = d.tz_abbr || ""; }
      return true;
    } catch (e) { return false; }
  }

  // Any answer from the open internet (opaque is fine) means this device is online and the Mac is the one missing.
  async function webUp() {
    if (navigator.onLine === false) return false;
    try { await hit(cfg.web, { mode: "no-cors", credentials: "omit" }); return true; } catch (e) { return false; }
  }

  async function probe() {
    if (probing || !deps) return;
    probing = true;
    clearTimeout(timer);
    try {
      if (await macUp()) return fine();
      if (!fails) first = Date.now();   // a streak starts at its own first failed probe, never an older stamp
      fails++;
      if (fails >= 2 && Date.now() - first >= cfg.confirm) {   // not a restart of the service (a few seconds)
        const kind = (await webUp()) ? "mac" : "phone";
        // since: the last contact when the page was live (events every 20 s), else the first failure seen
        if (!st.down) { refold(); st.down = true; st.since = st.seen && first - st.seen < 45000 ? st.seen : first; }
        st.kind = kind;
        save();
        paint();
      }
      timer = setTimeout(probe, st.down ? cfg.every : cfg.gap);
    } finally { probing = false; }
  }

  // ------------------------------------------------------------ signals
  // Something failed to reach the Mac (a send, the event stream): find out, unless already on it.
  function trouble() {
    if (!deps || probing) return;
    if (!st.down && fails === 0) probe();
  }

  // The Mac answered (a probe, a send, an event): back to normal; an outage that just ended is reported once its queue drained.
  function fine() {
    st.seen = Date.now();
    fails = 0; first = 0;
    clearTimeout(timer);
    if (!st.down) { save(); return; }
    const out = { down: st.since, up: Date.now(), kind: st.kind };
    st.down = false;
    upAt = out.up;
    remember();
    // What waited out the outage here (also what the outbox already sent on reopening), after what a drop just before it left unreported.
    const left = st.sent || [], known = new Set(left.map((e) => e.cid));
    st.sent = left.concat((st.held || []).filter((e) => !known.has(e.cid)));
    st.held = [];
    save();
    paint();
    if (deps) deps.back(out);
    report(out);
  }

  // Every message seen waiting while down, kept by cid: a reopened page may send its queue before its own probe answers.
  function remember() {
    if (!deps) return;
    const have = new Set((st.held || []).map((e) => e.cid));
    st.held = (st.held || []).concat(deps.waiting().filter((e) => !have.has(e.cid)));
  }

  // The messages that waited out the outage, once delivered: their ids go to the server, which writes the one line.
  async function report(out, n = 0) {
    if (deps.queued() && n < 60) { setTimeout(() => report(out, n + 1), 1000); return; }   // let the outbox drain first
    const items = (st.sent || []).splice(0);
    save();
    if (!items.length) return;   // nothing waited: the banner going away says it all
    try { await deps.post("/api/chat/outage", { ...out, dev: dev(), items }); }
    catch (e) {
      st.sent = items.concat(st.sent || []);
      save();
      if (n < 60) setTimeout(() => report(out, n + 1), 5000);   // the server drops a repeat by its ids
    }
  }

  // His zone from the boot's own /api/auth/state answer: once the Mac is gone it cannot be asked.
  function zone(d) { if (d && d.tz) { load(); st.tz = d.tz; st.abbr = d.tz_abbr || ""; save(); } }

  // Stored state first, once: boot calls zone before init, and a save before the read would wipe an outage the
  // offline page (offline.html) recorded.
  let loaded = false;
  function load() { if (!loaded) { st = { ...st, ...read() }; loaded = true; } }

  // DEPS: { queued, waiting -> [{ cid, at }], back(outage), post(path, body) }.
  function init(d) {
    deps = d;
    load();
    if (st.down) { paint(); probe(); }
    addEventListener("online", () => { if (st.down || fails) probe(); });
    addEventListener("offline", trouble);
    addEventListener("resize", place);
    document.addEventListener("visibilitychange", () => { if (document.hidden) save(true); else if (st.down || fails) probe(); });
    addEventListener("pagehide", () => save(true));
    setInterval(() => { if (st.down) paint(); }, 30000);   // the minutes count up
  }

  return { init, zone, trouble, fine, paint, cfg, get down() { return st.down; }, get state() { return { ...st }; } };
})();
