// SPDX-License-Identifier: MIT
// AI Legion web page: one view layer over /api (Timeline, memory, chat). No build step, no framework.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hm = (t) => +t.slice(0, 2) * 60 + +t.slice(3, 5);
const fmt = (m) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
// Collapse the doubled blank of adjacent full-width punctuation (closing bracket, full stop, comma, opening bracket) by halving the first glyph; input must be escaped HTML.
const cjk = (h) => String(h).replace(/([\u300D\u300F\uFF09\u3011\u300B\u3009\uFF0C\u3001\u3002\uFF1B\uFF1A\uFF01\uFF1F])(?=[\u300C\u300E\uFF08\u3010\u300A\u3008\u300D\u300F\uFF09\u3011\u300B\u3009\uFF0C\u3001\u3002\uFF1B\uFF1A\uFF01\uFF1F])/g, '<span class="pk">$1</span>');
const WD = [t("ui.app.wdSun"), t("ui.app.wdMon"), t("ui.app.wdTue"), t("ui.app.wdWed"), t("ui.app.wdThu"), t("ui.app.wdFri"), t("ui.app.wdSat")];

const CHAT_FIRST = 20, CHAT_ALL = { timeout: 120000, tries: 2 };   // newest messages at once, the rest in the background
const CHAT_WHOLE = 120;   // messages a page without a limit brings (server.py CHAT_PAGE)
const CHAT_STEP = 50, GAP_MAX = 400;   // messages per page of a backlog; more than GAP_MAX missed: the device's old ones go, never a silent hole
const lite = () => (Pics.on() ? "&lite=1" : "");   // a phone's answers: older traces folded (lean.py lite)
const SEND_TIMEOUT = 15000, SEND_TRIES = 4, SSE_STALE = 45000;
const DOOR_CHUNK = 256 * 1024, DOOR_TIMEOUT = 20000, DOOR_REFRESH = 600000;
const CHUNK = 64 * 1024, CHUNK_TIMEOUT = 45000, CHUNK_TRIES = 8, SHRINK_OVER = 300 * 1024, SHRINK_SIDE = 2000, SHRINK_Q = .8;
const S = { page: "today", acting: false, week: null, weekDate: null, day: null, chatSeen: 0, chat: [], jobs: {}, prefs: null };

// App-like fixed scale: iOS ignores user-scalable=no, so cancel pinch gestures here (ctrl+wheel = trackpad pinch).
["gesturestart", "gesturechange", "gestureend"].forEach((t) => document.addEventListener(t, (e) => e.preventDefault(), { passive: false }));
document.addEventListener("touchmove", (e) => { if (e.touches.length > 1) e.preventDefault(); }, { passive: false });
document.addEventListener("wheel", (e) => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });

// ---------------------------------------------------------------- api

const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

// The phone's one relay socket carries every request in turn: a 64 KB piece of a picture in front of the catch-up or a message
// holds them for seconds on a slow uplink. Asks a person
// waits on go through hold; an upload sends its next piece only once none is out (at most LANE_HOLD), and a retry asleep in
// its backoff wakes when the page comes back to the front (wake), not up to 8 s later.
const LANE_HOLD = 4000;
const Lane = (() => {
  let busy = 0;
  const waiters = [], naps = [];
  const free = () => { if (!busy) waiters.splice(0).forEach((f) => f()); };
  return {
    hold: (p) => { busy++; return Promise.resolve(p).finally(() => { busy--; free(); }); },
    clear: () => (busy ? new Promise((ok) => { waiters.push(ok); setTimeout(ok, LANE_HOLD); }) : Promise.resolve()),
    nap: (ms) => new Promise((ok) => { const t = setTimeout(ok, ms); naps.push(() => { clearTimeout(t); ok(); }); }),
    wake: () => naps.splice(0).forEach((f) => f()),
    uploading: 0,
  };
})();

// One request with a deadline over headers and body: on a lossy path a stalled connection must fail, not hang for minutes.
async function attempt(path, opt, timeout, signal) {
  const c = new AbortController(), t = timeout && setTimeout(() => c.abort(), timeout);
  if (signal) signal.addEventListener("abort", () => c.abort());
  try {
    const r = await fetch(path, { credentials: "same-origin", ...opt, signal: c.signal });
    if (r.status >= 502 && r.status <= 504) throw new Error(`HTTP ${r.status}`);   // the relay lost the Mac for a moment
    return { r, data: await r.json().catch((e) => { if (c.signal.aborted) throw e; return {}; }) };
  } finally { clearTimeout(t); }
}

// Reads retry by themselves; a POST only when its caller says it is safe to repeat (chat: the server drops repeats by cid).
async function api(path, body, { timeout = body === undefined ? 30000 : 0, tries = body === undefined ? 3 : 1, onRetry, signal, keepalive = false } = {}) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, keepalive };
  for (let n = 1; ; n++) {
    if (body !== undefined) opt.body = JSON.stringify(body.cid ? { ...body, try: n } : body);
    let got;
    try { got = await attempt(path, opt, timeout, signal); }
    catch (e) {
      if (n >= tries) throw new Error(t("ui.app.netUnstable"));
      if (onRetry) onRetry(n);
      await sleep(1000 * n);
      continue;
    }
    if (got.r.status === 401) { showLogin(); throw new Error(t("ui.app.signInFirst")); }
    if (!got.r.ok) throw Object.assign(new Error(got.data.error || t("ui.app.httpErr", { n: got.r.status })), { empty: !!got.data.empty });
    return got.data;
  }
}

function toast(text, err = false, ms = 3200) {
  const t = $("#toast");
  t.textContent = text; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), ms);
}

// The owner's name and how AI Legion addresses him (config `owner`, served as <meta> by server.py owner_meta); empty = neutral.
const OWNER = Object.fromEntries(["name", "address"].map((k) => [k, document.querySelector(`meta[name="jv-owner-${k}"]`)?.content || ""]));
const hail = (who, tail) => (who ? t("ui.app.hail", { who, tail }) : tail);

// the user's local zone (the week view's `tz`, from tenthlegion/core/localtz.py); the device's own zone until the week has loaded.
// His wall clock: the week view's zone, else the last one it gave (kept on the device), else the device's own zone; never a
// fixed record-clock zone.
const zones = new Map();   // checked once each: every message's clock time asks
const zoneOk = (z) => { if (!zones.has(z)) { let ok; try { ok = !!z && !!new Intl.DateTimeFormat("en", { timeZone: z }); } catch { ok = false; } zones.set(z, ok); } return zones.get(z); };
const localTz = () => [S.week && S.week.tz, (() => { try { return localStorage.getItem("jv.tz"); } catch { return null; } })()]
  .find(zoneOk) || [Intl.DateTimeFormat().resolvedOptions().timeZone].find(zoneOk) || "UTC";
const sgtNow = () => {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: localTz(), year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(new Date()).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, h: +p.hour, m: +p.minute, s: +p.second, hms: `${p.hour}:${p.minute}:${p.second}` };
};
// A chat stamp (naive, on the record clock: js/clock.js, localtz.STORE) as HH:MM on his wall clock.
let hmFormat = null;   // one formatter per zone: a new one for every message was a large part of a chat redraw
const wallHm = (ts) => {
  const t = Clock.parse(ts), tz = localTz();
  if (isNaN(t)) return ts.slice(11, 16);
  if (!hmFormat || hmFormat.tz !== tz) hmFormat = { tz, f: new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) };
  return hmFormat.f.format(t);
};

// ---------------------------------------------------------------- auth (passkeys)

const b64u = { enc: (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""),
  dec: (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0)) };

function credJSON(c) {
  const r = c.response, out = { id: c.id, rawId: b64u.enc(c.rawId), type: c.type, clientExtensionResults: c.getClientExtensionResults(),
    authenticatorAttachment: c.authenticatorAttachment || undefined, response: { clientDataJSON: b64u.enc(r.clientDataJSON) } };
  if (r.attestationObject) { out.response.attestationObject = b64u.enc(r.attestationObject); out.response.transports = r.getTransports ? r.getTransports() : []; }
  if (r.authenticatorData) { out.response.authenticatorData = b64u.enc(r.authenticatorData); out.response.signature = b64u.enc(r.signature);
    out.response.userHandle = r.userHandle ? b64u.enc(r.userHandle) : undefined; }
  return out;
}

async function login() {
  try {
    const { nonce, options: o } = await api("/api/auth/login/options", {});
    o.challenge = b64u.dec(o.challenge);
    (o.allowCredentials || []).forEach((c) => (c.id = b64u.dec(c.id)));
    const cred = await navigator.credentials.get({ publicKey: o });
    if ((await api("/api/auth/login/verify", { nonce, credential: credJSON(cred) })).setup) return location.assign("/setup");
    start();
  } catch (e) { $("#login-msg").textContent = t("ui.app.loginFailed", { msg: e.message }); }
}

async function enroll() {
  try {
    const code = $("#enroll-code").value.trim(), label = $("#enroll-label").value.trim() || (/iPhone/.test(navigator.userAgent) ? "iPhone" : "Mac");
    const { nonce, options: o } = await api("/api/auth/register/options", { code });
    o.challenge = b64u.dec(o.challenge); o.user.id = b64u.dec(o.user.id);
    (o.excludeCredentials || []).forEach((c) => (c.id = b64u.dec(c.id)));
    const cred = await navigator.credentials.create({ publicKey: o });
    const done = await api("/api/auth/register/verify", { nonce, credential: credJSON(cred), label });
    if (done.setup) return location.assign("/setup");   // a fresh install goes on to first-run setup
    toast(OWNER.name ? t("ui.app.enrolled", { name: OWNER.name }) : t("ui.app.enrolledBare"));
    start();
  } catch (e) { $("#login-msg").textContent = t("ui.app.enrollFailed", { msg: e.message }); }
}

function showLogin() { $("#app").hidden = true; $("#login").hidden = false; }

// ---------------------------------------------------------------- navigation

function go(page) {
  if (!Pages.of(page)) page = Phone.home();       // an old bookmark or an older app may name a page this version lacks
  selectDraft(page === "chat" ? Convs.id : null);
  S.page = page;
  $("#app").dataset.page = page;
  TabBar.select(page);
  $$(".page").forEach((p) => (p.hidden = p.id !== "page-" + page));
  $("#dock").hidden = !["today", "chat", "week"].includes(page);
  // the phone's composer also holds the dictation mic: its work-page hint stays on one line there
  const narrow = typeof Phone !== "undefined" && Phone.isPhone();
  $("#say").placeholder = page === "chat" ? Voice.hint() || t("ui.app.sayChat") : narrow ? t("ui.app.sayNarrow") : t("ui.app.sayWide");
  if (page === "chat") { $("#chat-badge").hidden = true; renderChat(); scrollChat(); }
  else renderJump();
  if (page === "heartbeat") Heartbeat.load();
  if (page === "initiative") Initiative.load();
  if (page === "memory") loadPrefs();
  Modules.show(page);
  if (page === "week") renderWeek();
  if (page === "today") {
    if (S.week && !todayView()) loadWeek(S.day || undefined).then(renderToday).catch((e) => toast(e.message, true));
    else renderToday();
  }
  history.replaceState(null, "", "#" + page);
}

// ---------------------------------------------------------------- timeline data

async function loadWeek(date) {
  if (!S.week && !S.weekErr) { $("#rows").innerHTML = `<li class="empty loading">${t("ui.app.loadingTimeline")}</li>`; $("#week").innerHTML = `<p class="empty loading">${t("ui.app.loadingTimeline")}</p>`; }
  try { S.week = await api("/api/timeline/week" + (date ? `?date=${date}` : "")); }
  catch (e) { S.weekErr = e.message || t("ui.app.loadFailed"); S.weekEmpty = e.empty; weekRetry(); renderWeekErr(); throw e; }
  S.weekErr = null;
  S.weekDate = date || null;
  try { if (zoneOk(S.week.tz)) localStorage.setItem("jv.tz", S.week.tz); } catch { /* private storage */ }
  return S.week;
}

// A week that failed to load is said on Today and Week (never an empty page with a bare clock) and fetched again by itself.
function renderWeekErr() {
  if (S.week || !S.weekErr) return;
  if (S.weekEmpty) {                                   // nothing is wrong: the log is not started yet
    $("#rows").innerHTML = `<li class="empty">${esc(S.weekErr)}</li>`;
    $("#week").innerHTML = `<p class="empty">${esc(S.weekErr)}</p>`;
    return;
  }
  const card = loadErr(t("ui.app.timelineErr"), S.weekErr, "week", t("ui.app.retryEvery15"));
  $("#rows").innerHTML = card;
  $("#week").innerHTML = card;
}
function weekRetry() {
  clearTimeout(weekRetry.t);
  weekRetry.t = setTimeout(() => { if (!S.week) loadWeek(S.weekDate || undefined).then(renderAll).catch(() => {}); }, 15000);
}
// One error card for every page whose data failed to load (Today / Week / Heartbeat / Initiative / Memory), with a retry button.
const loadErr = (title, msg, page, note = "") => `<div class="load-err" role="alert"><b>${esc(title)}</b><span>${esc(msg || t("ui.app.loadFailed"))}</span>${note ? `<span>${esc(note)}</span>` : ""}
    <button type="button" class="btn ghost" data-retry="${page}">${t("ui.app.retry")}</button></div>`;
const RETRY = { week: () => loadWeek(S.weekDate || undefined).then(renderAll).catch(() => {}), prefs: () => loadPrefs(),
  heartbeat: () => Heartbeat.load(), initiative: () => Initiative.load() };
document.addEventListener("click", (e) => { const b = e.target.closest("[data-retry]"); if (b && RETRY[b.dataset.retry]) RETRY[b.dataset.retry](); });

// A Notes day header "Tue (12/8)" shown as "Tue 12/8": no half-width brackets in the Chinese UI.
const mdy = (iso) => `${+iso.slice(5, 7)}/${+iso.slice(8, 10)}`;
const dayHd = (h) => String(h || "").replace(/\s*\((\d+\/\d+)\)/, " $1");
const todayView = () => S.week && S.week.days.find((d) => d.date === (S.day || sgtNow().date));

// One Timeline write in flight at a time: a second tap while the first is still writing is dropped, not queued.
async function act(action, args, date) {
  if (S.acting) return;
  S.acting = true;
  try {
    const r = await api("/api/timeline/action", { action, date: date || S.day || sgtNow().date, args });
    S.week = r.week;
    toast(confirmText(action, args, r.lines));
    renderAll();
  } catch (e) { toast(e.message, true, 5000); }
  finally { S.acting = false; }
}

function confirmText(action, a, lines) {
  const n = a.name ? window.t("ui.app.quoted", { name: a.name.replace(/\uFF08.*$/, "") }) : window.t("ui.app.currentTask");
  const t = a.time || "";
  return { start: window.t("ui.app.cStart", { n, time: t }), done: window.t("ui.app.cDone", { n, time: t }),
    pause: window.t("ui.app.cPause", { n, time: t }), drop: window.t("ui.app.cDrop", { n }),
    move: window.t("ui.app.cMove", { n, slot: a.slot }), add: window.t("ui.app.cAdd", { n }),
    log: window.t("ui.app.cLog", { n, begin: a.begin, end: a.end }) }[action] || (lines || []).join(window.t("ui.app.listSep")) || window.t("ui.app.cOk");
}

// ---------------------------------------------------------------- today

function statusLine(d, now) {
  const run = d.running[0], left = d.remaining, next = d.next;
  const time = fmt(now.h * 60 + now.m);
  const parts = [OWNER.name ? t("ui.app.slGreet", { name: esc(OWNER.name), time }) : t("ui.app.slTime", { time })];
  if (!d.today) return t("ui.app.slPastDay", { day: dayHd(d.header), done: d.counts.done, hours: Math.round(d.worked_minutes / 6) / 10 });
  if (run) parts.push(t("ui.app.slRunning", { task: cjk(esc(run.base)), m: run.elapsed }));
  else parts.push(t("ui.app.slIdle"));
  if (left) parts.push(next ? t("ui.app.slLeftNext", { left, slot: next.slot.slice(0, 5), task: cjk(esc(next.base)) }) : t("ui.app.slLeft", { left }));
  else parts.push(t("ui.app.slAllDone"));
  return cjk(parts.join(""));
}

function rowTimes(r) {
  if (r.status === "todo") return r.slot ? r.slot.replace("-", "–") : "—";
  return r.segs.map(([a, b]) => `${a}–${b || `<span class="now-t">${t("ui.app.segNow")}</span>`}`).join("<br>") || (r.done_at ? `–${r.done_at}` : "—");
}

// Display order follows what actually happened: started rows by their first real start, todo rows by plan.
function rowKey(r) {
  const t = r.segs.length ? r.segs[0][0] : r.slot ? r.slot.slice(0, 5) : r.done_at;
  return t ? hm(t) : 9999;
}

function flagHtml(f) {
  if (!f || f === "✕") return "";
  const cls = { [t("ui.pat.flagOnTime")]: "ok", [t("ui.pat.flagGrace")]: "grace", [t("ui.pat.flagLate")]: "late" }[f] || "";
  return `<span class="flag ${cls}">${esc(f)}</span>`;
}

function rowHtml(r, overdue) {
  const acts = {
    todo: `<button class="btn primary small" data-a="start">${t("ui.app.start")}</button><button class="btn small" data-a="done">${t("ui.app.done")}</button><button class="btn ghost small icon" data-a="more" aria-label="${t("ui.app.more")}">⋯</button>`,
    running: `<button class="btn primary small" data-a="done">${t("ui.app.done")}</button><button class="btn amber small" data-a="pause">${t("ui.app.pause")}</button><button class="btn ghost small icon" data-a="more" aria-label="${t("ui.app.more")}">⋯</button>`,
    paused: `<button class="btn primary small" data-a="start">${t("ui.app.resume")}</button>`,
    done: "",
  }[r.status];
  const dash = (x) => x.replace("-", "–");
  const meta = [r.plan ? t("ui.app.metaPlan", { slot: dash(r.plan) }) : "", r.slot && r.status !== "todo" ? t("ui.app.metaSlot", { slot: dash(r.slot) }) : "", r.minutes ? t("ui.app.metaActual", { m: r.minutes }) : "",
    r.status === "running" && r.elapsed != null ? t("ui.app.metaElapsed", { m: r.elapsed }) : ""].filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("");
  const due = overdue ? `<span class="flag due">${t("ui.app.slotPassed")}</span>` : "";
  const notes = (r.name.match(/[\uFF08(][^\uFF08\uFF09()]*[\uFF09)]/g) || []).map((x) => x.slice(1, -1).replace(/^[✅⏸️\s]+/u, "").trim()).filter(Boolean);
  return `<li class="row ${r.status}${overdue ? " overdue" : ""}" data-idx="${r.idx}"><div class="t">${rowTimes(r)}</div><span class="dot"></span>
    <div class="card"><div class="name">${cjk(esc(r.base || r.name))}</div>${notes.length ? `<div class="notes">${notes.map((x) => cjk(esc(x.replace(/(\d:\d\d)-(\d)/g, "$1–$2")))).join("<br>")}</div>` : ""}<div class="meta">${meta}${flagHtml(r.flag)}${due}</div>${acts ? `<div class="acts">${acts}</div>` : ""}</div></li>`;
}

function renderToday() {
  if (!S.week) return;
  const now = sgtNow(), d = todayView();
  $("#btn-back-today").hidden = !S.day || S.day === now.date;
  if (!d) { $("#rows").innerHTML = `<p class="empty">${t("ui.app.dayNotInWeek")}</p>`; return; }
  $("#day-title").textContent = d.today ? t("ui.app.todayPlan") : dayHd(d.header);
  $("#broadcast").innerHTML = statusLine(d, now);
  const c = d.counts;
  $("#counters").innerHTML = `<span class="chip">${t("ui.app.chipLeft")} <b>${d.remaining}</b></span><span class="chip${c.running ? " run" : ""}">${t("ui.app.chipRunning")} <b>${c.running}</b></span>
    <span class="chip">${t("ui.app.chipDone")} <b>${c.done}</b></span><span class="chip">${t("ui.app.chipPaused")} <b>${c.paused}</b></span><span class="chip">${t("ui.app.chipTracked")} <b>${(d.worked_minutes / 60).toFixed(1)}h</b></span>`;
  const rows = [...d.rows].sort((a, b) => rowKey(a) - rowKey(b));
  const nowMin = now.h * 60 + now.m;
  let html = "", placed = !d.today;
  for (const r of rows) {
    if (!placed && rowKey(r) > nowMin) { html += `<li class="now-line"><span>${t("ui.app.nowAt", { time: fmt(nowMin) })}</span></li>`; placed = true; }
    html += rowHtml(r, d.today && r.status === "todo" && r.slot && hm(r.slot.slice(6)) <= nowMin);
  }
  if (!placed) html += `<li class="now-line"><span>${t("ui.app.nowAt", { time: fmt(nowMin) })}</span></li>`;
  $("#rows").innerHTML = rows.length ? html : `<p class="empty">${t("ui.app.noTasksToday")}</p>`;
  $("#day-notes").innerHTML = (d.summary ? `<div class="card"><b>${t("ui.app.summary")}</b>${esc(d.summary)}</div>` : "") +
    (d.review ? `<div class="card"><b>${t("ui.app.review")}</b>${esc(d.review)}</div>` : "");
  drawDial(d, now);
  tickClock();
}

function arcPath(cx, cy, r, a0, a1) {
  const p = (a) => [cx + r * Math.sin(a), cy - r * Math.cos(a)];
  const [x0, y0] = p(a0), [x1, y1] = p(a1);
  return `M${x0.toFixed(2)},${y0.toFixed(2)} A${r},${r} 0 ${a1 - a0 > Math.PI ? 1 : 0} 1 ${x1.toFixed(2)},${y1.toFixed(2)}`;
}

function drawDial(d, now) {
  // A 300° gauge open at the bottom: thin inner lane = plan, thick outer track = actual work (amber while running), hour ticks outside.
  const svg = $("#dial"), cx = 180, cy = 180, R = 122, RP = 104, nowMin = now.h * 60 + now.m;
  const times = d.rows.flatMap((r) => [...(r.slot ? [hm(r.slot.slice(0, 5)), hm(r.slot.slice(6))] : []), ...r.segs.flatMap(([a, b]) => [hm(a), b ? hm(b) : nowMin])]);
  const lo = Math.min(8 * 60, ...times.map((t) => Math.floor(t / 60) * 60)), hi0 = Math.max(20 * 60, ...times.map((t) => Math.ceil(t / 60) * 60));
  const hi = hi0 + ((hi0 - lo) % 120);   // even hour count, so labels land on both ends and the midpoint sits at 12 o'clock
  const span = hi - lo, gap = Math.PI / 3;
  const ang = (m) => -Math.PI + gap / 2 + ((Math.min(Math.max(m, lo), hi) - lo) / span) * (2 * Math.PI - gap);
  const pt = (a, r) => [(cx + r * Math.sin(a)).toFixed(1), (cy - r * Math.cos(a)).toFixed(1)];
  const minArc = 0.035;   // radians: very short stretches stay visible as a clean mark instead of a sliver
  const arc = (a0, a1, r, color, width, opacity = 1, cap = "butt", cls = "") => {
    let x0 = ang(a0), x1 = ang(a1);
    if (x1 - x0 < minArc) { const m = (x0 + x1) / 2; x0 = m - minArc / 2; x1 = m + minArc / 2; }
    return `<path class="${cls}" d="${arcPath(cx, cy, r, x0, x1)}" style="stroke:${color}" stroke-opacity="${opacity}" stroke-width="${width}" fill="none" stroke-linecap="${cap}"/>`;
  };
  let g = arc(lo, hi, R, "var(--track)", 14) + arc(lo, hi, RP, "var(--track)", 4, 1, "round");
  for (let m = lo; m <= hi; m += 60) {
    const a = ang(m), major = (m - lo) % 120 === 0, [x0, y0] = pt(a, R + 10), [x1, y1] = pt(a, R + (major ? 15 : 13));
    g += `<line x1="${x0}" y1="${y0}" x2="${x1}" y2="${y1}" style="stroke:var(--text-3);stroke-width:var(--line-icon)" stroke-opacity="${major ? 0.95 : 0.65}" stroke-linecap="round"/>`;
    if (major) {
      const [tx, ty] = pt(a, R + 31);
      g += `<text x="${tx}" y="${(+ty + 4.2).toFixed(1)}" text-anchor="middle" class="rg-h" style="fill:var(--text-2)" >${String(m / 60).padStart(2, "0")}</text>`;
    }
  }
  for (const r of d.rows) if (r.slot) g += arc(hm(r.slot.slice(0, 5)), hm(r.slot.slice(6)), RP, "var(--plan)", 4, 1, "round");
  for (const r of d.rows) for (const [a, b] of r.segs) {
    const run = r.status === "running" && !b;
    g += arc(hm(a), b ? hm(b) : nowMin, R, run ? "var(--live)" : r.status === "paused" ? "var(--idle)" : "var(--ink)", 14, run ? 1 : 0.92, "butt", run ? "arc-run" : "");
  }
  if (d.today) {
    const a = ang(nowMin), [x1, y1] = pt(a, R);
    g += `<circle cx="${x1}" cy="${y1}" r="9" style="fill:var(--live)" fill-opacity=".22"/><circle cx="${x1}" cy="${y1}" r="5" style="fill:var(--live);stroke:var(--surface);stroke-width:var(--line-data)"/>`;
  }
  svg.innerHTML = g;
  const run = d.running[0];
  $("#center-task").textContent = run ? run.base : d.today ? (d.next ? t("ui.app.centerNext", { task: d.next.base }) : t("ui.app.centerIdle")) : dayHd(d.header);
  $("#center-sub").classList.toggle("idle", !run);
  $("#center-sub").textContent = run ? t("ui.app.centerRunning", { m: run.elapsed }) : d.next && d.today ? d.next.slot.replace("-", "–") : "";
}

function tickClock() {
  const n = sgtNow();
  $("#clock").innerHTML = `${n.hms.slice(0, 5)}<span class="sec">:${n.hms.slice(6)}</span>`;
  $("#top-date").innerHTML = `<span class="mono">${mdy(n.date)}</span> ${WD[new Date(n.date + "T12:00:00").getDay()]}`;
}

// ---------------------------------------------------------------- sheets (time edit, reslot, add)

function sheet(html, bind) {
  $("#sheet-body").innerHTML = html;
  $("#sheet").hidden = false;
  bind && bind($("#sheet-body"));
}
const closeSheet = () => { $("#sheet").hidden = true; Jobs.closed(); };
const closeLightbox = () => Lightbox.close();

// A time is typed as 24-hour HH:MM in a plain field: the system time field follows the device locale and showed "12:30 PM" (M0003, 12/18).
const timeIn = (id, v = "", hint = "09:30") => `<input type="text" class="hhmm" id="${id}" value="${esc(v)}" inputmode="numeric" maxlength="5" placeholder="${t("ui.app.timeHintAt", { time: hint })}" autocomplete="off" spellcheck="false" pattern="([01][0-9]|2[0-3]):[0-5][0-9]">`;
// The end field's example follows the start: half an hour after it (14:30 -> "e.g. 15:00"), never an example earlier than the start.
const endHint = (a) => { const v = hhmm(a); if (!v) return "10:00"; const [h, m] = v.split(":").map(Number); return fmt(Math.min(h * 60 + m + 30, 23 * 60 + 59)); };
// What a time field holds, as HH:MM (930 -> 09:30, 9 -> 09:00), or "" when it is empty or no time of day.
function hhmm(el) {
  const d = String(el?.value || "").replace(/\D/g, "");
  if (!d) return "";
  const [h, m] = d.length <= 2 ? [+d, 0] : [+d.slice(0, d.length - 2), +d.slice(-2)];
  return h < 24 && m < 60 ? fmt(h * 60 + m) : "";
}
document.addEventListener("input", (e) => {
  const el = e.target;
  if (!el.classList?.contains("hhmm")) return;
  const d = el.value.replace(/\D/g, "").slice(0, 4);
  el.value = d.length > 2 ? `${d.slice(0, 2)}:${d.slice(2)}` : d;
  const end = el.id === "s-a" && document.getElementById("s-b");
  if (end) end.placeholder = t("ui.app.timeHintAt", { time: endHint(el) });
});
document.addEventListener("focusout", (e) => { const el = e.target; if (el.classList?.contains("hhmm") && el.value) el.value = hhmm(el) || el.value; });
// The two ends of a slot, each under its name.
const slotFields = (a = "", b = "") => `<div class="two"><label class="tfield"><span>${t("ui.app.slotStart")}</span>${timeIn("s-a", a)}</label><label class="tfield"><span>${t("ui.app.slotEnd")}</span>${timeIn("s-b", b, endHint({ value: a }))}</label></div>`;

function moreSheet(r) {
  const now = sgtNow(), t = fmt(now.h * 60 + now.m);
  if (r.status === "todo") {
    const [a, b] = r.slot ? [r.slot.slice(0, 5), r.slot.slice(6)] : [t, fmt(Math.min(now.h * 60 + now.m + 30, 1439))];
    sheet(`<h3>${esc(r.name)}</h3><p class="muted small">${window.t("ui.app.moreTodoHint")}</p>
      ${slotFields(a, b)}
      <button class="btn primary wide" id="s-move">${window.t("ui.app.moveHere")}</button>
      <div class="two">${timeIn("s-st", t)}<button class="btn" id="s-start">${window.t("ui.app.startAt")}</button></div>
      <button class="btn danger wide" id="s-drop">${window.t("ui.app.deleteTodo")}</button><button class="btn ghost wide" id="s-x">${window.t("ui.app.cancel")}</button>`, (el) => {
      $("#s-move", el).onclick = () => { const a = hhmm($("#s-a")), b = hhmm($("#s-b")); if (!a || !b) return; closeSheet(); act("move", { name: r.name, slot: `${a}-${b}` }); };
      $("#s-start", el).onclick = () => { const at = hhmm($("#s-st")); if (!at) return; closeSheet(); act("start", { name: r.name, time: at }); };
      $("#s-drop", el).onclick = () => { closeSheet(); act("drop", { name: r.name }); };
      $("#s-x", el).onclick = closeSheet;
    });
  } else if (r.status === "running") {
    sheet(`<h3>${esc(r.base)}</h3><p class="muted small">${window.t("ui.app.runHint")}</p>
      <input id="s-note" placeholder="${window.t("ui.app.notePh")}">${timeIn("s-t", t)}
      <div class="two"><button class="btn primary" id="s-done">${window.t("ui.app.done")}</button><button class="btn amber" id="s-pause">${window.t("ui.app.pause")}</button></div>
      <button class="btn ghost wide" id="s-x">${window.t("ui.app.cancel")}</button>`, (el) => {
      const go = (action) => { const at = hhmm($("#s-t")); if (!at) return; closeSheet(); act(action, { name: r.name, time: at, note: $("#s-note").value.trim() || undefined }); };
      $("#s-done", el).onclick = () => go("done"); $("#s-pause", el).onclick = () => go("pause"); $("#s-x", el).onclick = closeSheet;
    });
  }
}

function addSheet() {
  sheet(`<h3>${t("ui.app.addTodo")}</h3><input id="s-name" placeholder="${t("ui.app.taskName")}"><p class="muted small">${t("ui.app.slotOptional")}</p>
    ${slotFields()}
    <button class="btn primary wide" id="s-ok">${S.day && S.day !== sgtNow().date ? t("ui.app.addToDay") : t("ui.app.addToToday")}</button><button class="btn ghost wide" id="s-x">${t("ui.app.cancel")}</button>`, (el) => {
    $("#s-ok", el).onclick = () => {
      const name = $("#s-name").value.trim(), a = hhmm($("#s-a")), b = hhmm($("#s-b"));
      if (!name) return;
      closeSheet(); act("add", { name, slot: a && b ? `${a}-${b}` : undefined });
    };
    $("#s-x", el).onclick = closeSheet;
    $("#s-name").focus();
  });
}

// ---------------------------------------------------------------- week

function renderWeek() {
  if (!S.week) return;
  const w = S.week, now = sgtNow();
  $("#wk-title").textContent = t("ui.app.weekTitle", { n: w.note.week, from: mdy(w.note.start), to: mdy(w.note.end) });
  const lo = 8 * 60, span = 12 * 60;
  $("#week").innerHTML = w.days.map((d) => {
    const bars = d.rows.flatMap((r) => r.segs.map(([a, b]) => {
      const x0 = (hm(a) - lo) / span * 100, x1 = ((b ? hm(b) : now.h * 60 + now.m) - lo) / span * 100;
      const c = r.status === "running" ? "var(--live)" : r.status === "paused" ? "var(--idle)" : "var(--text-3)";
      return `<i style="left:${Math.max(0, x0)}%;width:${Math.max(1.6, x1 - x0)}%;background:${c}"></i>`;
    })).join("");
    const rows = [...d.rows].sort((a, b) => rowKey(a) - rowKey(b)).slice(0, 8).map((r) =>
      `<div class="r-${r.status === "running" ? "run" : r.status}"><i class="g"></i><span class="tm">${r.status === "todo" ? (r.slot ? r.slot.slice(0, 5) : "") : r.segs.length ? r.segs[0][0] : r.done_at || ""}</span><span>${cjk(esc(r.base))}</span></div>`).join("");
    const cnt = [[d.counts.done, t("ui.app.wkDone")], [d.counts.running, t("ui.app.wkRunning")], [d.counts.todo, t("ui.app.wkTodo")]].filter(([n]) => n).map(([n, l]) => `<b>${n}</b> ${l}`).join(" · ");
    return `<div class="card wday ${d.today ? "today" : ""}" data-date="${d.date}"><div class="wh"><b>${dayHd(d.header)}${d.today ? `<em>${t("ui.app.today")}</em>` : ""}</b>
      <span class="cnt">${cnt || t("ui.app.nothingPlanned")}</span></div>${bars ? `<div class="bar">${bars}</div><div class="bar-ax"><span style="left:0">08</span><span style="left:33.333%">12</span><span style="left:66.667%">16</span><span style="left:100%">20</span></div>` : '<div style="height:var(--sp-2)"></div>'}
      <div class="wrows">${rows || `<span class="muted small">${t("ui.app.empty")}</span>`}${d.rows.length > 8 ? `<span class="more small">${t("ui.app.moreRows", { n: d.rows.length - 8 })}</span>` : ""}</div>
      ${d.summary ? `<div class="sum">${t("ui.app.summary")}${cjk(esc(d.summary))}</div>` : ""}</div>`;
  }).join("");
}

async function shiftWeek(delta) {
  const base = new Date((S.week ? S.week.note.start : sgtNow().date) + "T12:00:00");
  base.setDate(base.getDate() + delta * 7);
  const iso = `${base.getFullYear()}-${String(base.getMonth() + 1).padStart(2, "0")}-${String(base.getDate()).padStart(2, "0")}`;   // local, not UTC (a day early in zones ahead of UTC)
  try { await loadWeek(iso); renderWeek(); } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- memory

async function loadPrefs() {
  if (!S.prefs) $("#mem").innerHTML = `<p class="empty loading">${t("ui.app.loadingMemory")}</p>`;
  try { S.prefs = await api("/api/prefs"); renderPrefs(); }
  catch (e) { if (S.prefs) toast(e.message, true); else $("#mem").innerHTML = loadErr(t("ui.app.memoryErr"), e.message, "prefs"); }
}

const scopeName = (s) => { const k = "ui.app.scope." + s, name = t(k); return name === k ? s : name; };
function renderPrefs() {
  const p = S.prefs, all = $("#mem-all").checked;
  if (!$("#pref-cat").options.length) {
    $("#pref-cat").innerHTML = Object.entries(p.categories).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
    $("#pref-scopes").innerHTML = p.scopes.map((s) => `<label><input type="checkbox" value="${s}">${esc(scopeName(s))}</label>`).join("");
  }
  const items = p.items.filter((x) => all || x.status === "active");
  $("#mem-count").textContent = `${typeof Phone !== "undefined" && Phone.isPhone() ? "" : "· "}${t("ui.app.activeCount", { n: p.items.filter((x) => x.status === "active").length })}`;
  $("#mem").innerHTML = Object.entries(p.categories).map(([k, title]) => {
    const list = items.filter((x) => x.category === k).sort((a, b) => b.date.localeCompare(a.date));
    if (!list.length) return "";
    return `<div class="mem-cat">${esc(title.replace(/^\S+\s/, ""))}</div>` + list.map((x) => `<div class="card pref ${x.status !== "active" ? "off" : ""}" data-id="${x.id}" style="margin-bottom:var(--sp-2)">
      <div class="rule">${cjk(esc(x.rule))}</div>
      <div class="meta"><span class="pid">${x.id}</span><span class="nb">${x.date}</span><span class="tag">${esc(x.source)}</span>${x.scopes.map((s) => `<span class="tag">${esc(scopeName(s))}</span>`).join("")}${x.status !== "active" ? `<span class="nb">${x.status === "superseded" ? t("ui.app.supersededBy", { id: x.superseded_by }) : t("ui.app.retired")}</span>` : ""}</div>
      ${x.status === "active" ? `<div class="acts"><button class="btn ghost small" data-p="edit">${t("ui.app.rewrite")}</button><button class="btn ghost danger small" data-p="retire">${t("ui.app.retire")}</button></div>` : ""}</div>`).join("");
  }).join("");
}

async function prefOp(body, msg) {
  try { await api("/api/prefs", body); toast(msg); await loadPrefs(); } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- chat

// Every block (heading.md-h, list.md-l, table, code) is cut out on its own, so a paragraph never wraps a list or ends in a
// stray <br>: the reply is a flat run of sibling blocks with one spacing rhythm and a selection that reads as one.
// Lists of any depth: an item indented past the one above it opens a list inside it, an indented plain line goes on with its item.
const MD_ITEM = /^([ \t]*)([-\u2022*+]|\d+\.) +(\S.*)$/;
function mdLists(s, own) {
  const out = [], lines = s.split("\n");
  const close = (run) => {
    let i = 0;
    const level = (ind) => {
      let html = "";
      while (i < run.length && run[i].ind >= ind) {
        const { ord, n } = run[i];
        let lis = "", count = 0;
        while (i < run.length && run[i].ind >= ind && run[i].ord === ord) {
          const it = run[i++];
          let sub = "";
          while (i < run.length && run[i].ind > it.ind + 1) sub += level(run[i].ind);
          lis += `<li>${it.text}${sub}</li>`;
          count++;
        }
        // The marker column is as wide as the list's widest number (--md-d digits), so "10." never wraps inside it.
        const start = Math.max(n, 1), digits = String(start + count - 1).length;
        const vars = [start > 1 ? `--md-s:${start - 1}` : "", digits > 1 ? `--md-d:${digits}` : ""].filter(Boolean).join(";");
        html += ord ? `<ol class="md-l"${start > 1 ? ` start="${start}"` : ""}${vars ? ` style="${vars}"` : ""}>${lis}</ol>` : `<ul class="md-l">${lis}</ul>`;
      }
      return html;
    };
    return own(level(0));
  };
  let run = null;
  lines.forEach((line, at) => {
    const m = line.match(MD_ITEM), ind = m ? m[1].replace(/\t/g, "    ").length : 0;
    if (m && (run || ind < 4)) { (run = run || []).push({ ind, ord: /\d/.test(m[2]), n: parseInt(m[2], 10) || 0, text: m[3] }); return; }
    if (run && !line.trim() && MD_ITEM.test(lines[at + 1] || "")) return;
    if (run && /^(?: {2,}|\t)\S/.test(line)) { run[run.length - 1].text += "<br>" + line.trim(); return; }
    if (run) { out.push(close(run)); run = null; }
    out.push(line);
  });
  if (run) out.push(close(run));
  return out.join("\n");
}

function md(src) {
  const blocks = [];
  const own = (html) => `\n\n${html}\n\n`;
  let s = String(src || "").replace(/```(\w*)\n([\s\S]*?)```/g, (_, l, code) => own(`\u0000${blocks.push(l === "diff" ? Diff.fence(code) : codeBlock(l, code)) - 1}\u0000`));
  s = esc(s);
  s = s.replace(/^((?:\|.*\|\s*\n?)+)/gm, (tbl) => {
    const rows = tbl.trim().split("\n").filter((r) => !/^\|\s*:?-+/.test(r));
    return own("<table>" + rows.map((r, i) => "<tr>" + r.trim().replace(/^\||\|$/g, "").split("|").map((c) => `<${i ? "td" : "th"}>${c.trim()}</${i ? "td" : "th"}>`).join("") + "</tr>").join("") + "</table>");
  });
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*(?=\S)([^*\n]+)\*/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(?:^&gt; ?.*(?:\n|$))+/gm, (m) => own(`<blockquote>${m.trim().split("\n").map((l) => l.replace(/^&gt; ?/, "")).join("<br>")}</blockquote>`))
    .replace(/^(#{1,6}) (.*)$/gm, (_, n, t) => own(`<p class="md-h${n.length > 2 ? " sub" : ""}"><b>${t}</b></p>`))
    .replace(/^<b>((?:(?!<\/?b>).)+)<\/b>([\uFF1A:]?)[ \t]*$/gm, (line, t, colon, at, all) => (all.trim() === line.trim() ? line : own(`<p class="md-h sub"><b>${t}${colon}</b></p>`)))
    .replace(/^(?:---+|\*\*\*+|___+)[ \t]*$/gm, () => own('<hr class="md-hr">'));
  s = mdLists(s, own);
  s = Icon.marks(autolink(s));
  s = s.split(/\n{2,}/).map((p) => p.replace(/^\n+|\n+$/g, "")).filter((p) => p.trim())
    .map((p) => (/^(<(ul|ol|table|pre|blockquote|hr|p class="md-h[ "])|\u0000\d+\u0000$)/.test(p) ? p : `<p>${p.replace(/\n/g, "<br>")}</p>`)).join("");
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[i]);
}

// Bare URLs and <url> autolinks (already escaped to &lt;url&gt;) outside <a> / <code> become clickable links;
// a URL stops at whitespace or non-ASCII, and trailing punctuation / quotes are left outside the link.
function autolink(html) {
  const url = /&lt;(https?:\/\/[!-~]+?)&gt;|https?:\/\/[!-;=?-~]+/g;
  const tail = /(?:[.,;:!?)\]}'*]|&gt;|&quot;|&#39;)+$/;
  let skip = 0;
  return html.split(/(<[^>]+>)/).map((part) => {
    if (part.startsWith("<")) { if (/^<(a|code)[\s>]/i.test(part)) skip++; else if (/^<\/(a|code)>/i.test(part)) skip--; return part; }
    if (skip) return part;
    return part.replace(url, (all, inner) => {
      const href = inner || all.replace(tail, "");
      const rest = inner ? "" : all.slice(href.length);
      return `<a href="${href}" target="_blank" rel="noopener noreferrer">${href}</a>${rest}`;
    });
  }).join("");
}

const MAX_FILE = 20 * 1024 * 1024, MAX_ATTS = 10;
Object.assign(S, { atts: [], turn: null, jobs: {}, openTraces: new Set(), sseOpened: false, stick: true, touching: false, chatTop: 0, unseen: 0 });
const dur = (s) => { s = Math.max(0, Math.round(s)); return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`; };
const NEAR_BOTTOM = 80;
const nearBottom = () => document.body.scrollHeight - document.body.scrollTop - document.body.clientHeight < NEAR_BOTTOM;
// skew is fixed per turn (Live.skew): a poll bringing the same turn again with another latency never moves its clocks.
const newTurn = (t = {}) => { const o = { started: Date.now() / 1000, now: Date.now() / 1000, n: 0, steps: [], ...t }; return { ...o, skew: t.now ? Live.skew(`turn:${o.started}`, t.now) : 0 }; };

function attsHtml(atts) {
  if (!atts || !atts.length) return "";
  return `<div class="atts">${atts.map((a) => a.kind === "Image" && a.url
    ? `<img ${Pics.attrs(a.url)} alt="${esc(a.name)}">`
    : `<span class="file">${Icon("file")}${esc(a.name)}</span>`).join("")}</div>`;
}

// The answer as ChatGPT / Grok stream it: each lane's answer (mind.js) is drawn under the reasoning box as the reply
// itself and revealed a few characters per frame (the server sends 0.2 s batches), so it flows in instead of jumping.
// `shown` maps an answer step to how much of it is on screen; the reply that ends the turn waits until it is all out.
// Only an unambiguous foreground round from this device. Never send message text or a client id.
let replyClock = null;
function timeReply(item) {
  const c = replyClock;
  if (!c) return;
  if (item.role === "user") {
    if (item.cid !== c.cid || item.inserted) replyClock = null;
    else if (!c.id) { c.id = item.id; c.ack = Math.round(performance.now() - c.start); }
    return;
  }
  if (!c.id || !item.trace || item.notice || item.job || item.voice || c.done != null) return;
  if (S.turn && Mind.lanes(S.turn).some((lane) => lane !== "main")) { replyClock = null; return; }
  c.done = Math.round(performance.now() - c.start);
  c.reply = item.id;
  visibleReply();
}
function visibleReply() {
  const c = replyClock;
  if (!c?.id || c.checking || (c.first != null && c.done == null)) return;
  c.checking = true;
  // Recheck after a paint opportunity. A hidden tab, a held answer and a trace are not visible output.
  requestAnimationFrame(() => requestAnimationFrame(() => {
    c.checking = false;
    if (replyClock !== c) return;
    if (document.hidden || S.page !== "chat") { replyClock = null; return; }
    if (c.first == null) {
      const el = c.reply ? document.querySelector('.msg.tenthlegion[data-mid="' + CSS.escape(c.reply) + '"] > :is(p,ul,ol,pre,blockquote,h1,h2,h3)')
        : document.querySelector('#turn .answer[data-lane="main"]:not(.held)');
      const r = el?.getBoundingClientRect();
      if (r?.width && r.height && r.bottom > 0 && r.top < innerHeight && r.left < innerWidth && r.right > 0 && el.textContent.trim())
        c.first = Math.round(performance.now() - c.start);
    }
    if (c.done == null) return;
    replyClock = null;
    fetch("/api/client/metrics", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "replyTiming", id: c.id, ack: c.ack, first: c.first ?? null, done: c.done }) }).catch(() => {});
  }));
}
document.addEventListener("visibilitychange", () => { if (document.hidden) replyClock = null; });

const Typer = { shown: new Map(), frame: 0, waits: [] };
const typed = (st) => (Typer.shown.has(st.id) ? Math.min(Typer.shown.get(st.id), st.text.length) : st.text.length);
// Several lanes answering at once: each slot names its lane. Held text (not final yet) is faded with its reason.
const answerHtml = (a, many) => `<div class="answer${a.st.state === "run" && !a.held ? " run" : ""}${a.held ? " held" : ""}" data-sid="${esc(a.st.id)}" data-lane="${esc(a.lane)}"${many ? ` data-label="${esc(Mind.chains(S.turn).find((c) => c.lane === a.lane).label)}"` : ""}${a.note ? ` data-note="${esc(a.note)}"` : ""}>${md(a.st.text.slice(0, a.held ? a.st.text.length : typed(a.st)))}</div>`;

function typeOn() {
  const live = S.turn ? Mind.answers(S.turn).filter((a) => !a.held && Typer.shown.has(a.st.id) && Typer.shown.get(a.st.id) < a.st.text.length) : [];
  if (!live.length || document.hidden) {
    Typer.frame = 0;
    live.forEach((a) => Typer.shown.set(a.st.id, a.st.text.length));
    for (const [id, n] of Typer.shown) if (n === Infinity) Typer.shown.delete(id);   // flushed: shown in full from now on
    const w = Typer.waits.splice(0);
    if (w.length) live.forEach((a) => paintAnswer(a.st));
    w.forEach((f) => f());
    return;
  }
  live.forEach((a) => {
    const n = Typer.shown.get(a.st.id), left = a.st.text.length - n;
    Typer.shown.set(a.st.id, n + Math.max(1, Math.ceil(left / 14)));   // a 0.2 s batch drains in about 14 frames; a backlog catches up faster
    paintAnswer(a.st);
  });
  Typer.frame = requestAnimationFrame(typeOn);
}

// Everything out at once and the waiting reply let through.
function typeFlush() {
  if (!Typer.waits.length) return;
  if (Typer.frame) cancelAnimationFrame(Typer.frame);
  for (const id of Typer.shown.keys()) Typer.shown.set(id, Infinity);
  typeOn();
}

function paintAnswer(st) {
  const el = S.page === "chat" && $(`#turn .answer[data-sid="${CSS.escape(st.id)}"]`);
  if (!el || el.classList.contains("held")) return renderTurn();
  el.innerHTML = md(st.text.slice(0, typed(st)));
  visibleReply();
  followChat();
}

// FROM: how much of it was already on screen before this piece (a card restored by a reload shows all it has at once).
function typeAnswer(st, from = 0) {
  if (!st) return;
  if (!Typer.shown.has(st.id)) Typer.shown.set(st.id, Math.min(from, st.text.length));
  if (!Typer.frame) Typer.frame = requestAnimationFrame(typeOn);
}

// Following, the card shows the latest steps only; a reader scrolled up gets every step, so none rolls away under him.
function turnHtml() {
  const t = S.turn;
  if (!t) return "";
  const ans = Mind.answers(t);
  const top = t.steps.filter((s) => !s.parent), run = [...top].reverse().find((s) => s.state === "run");
  const cur = t.pending ? window.t("ui.app.turnSent") : t.ending ? window.t("ui.app.turnEnding") : t.recheck && Object.keys(t.recheck).length && !run ? window.t("ui.app.turnRecheck") : !run ? window.t("ui.app.turnWorking")
    : run.kind === "think" ? window.t("ui.app.turnThinking") : run.kind === "text" ? window.t("ui.app.turnReplying") : ((v) => (v.arg ? `${v.label}(${v.arg})` : v.label))(Trace.cc(run));
  return `<div id="turn" class="msg tenthlegion turn" data-t0="${t.started - t.skew}"><div class="turn-head"><span class="pulse"></span>${Trace.chip(t.actor || "AI Legion", "tenthlegion")}<span class="cur">${esc(cur).replace(/\//g, "/<wbr>")}</span>
    <span class="el">${t.n ? window.t("ui.app.turnCalls", { n: t.n }) : ""}<span class="mono" data-el>${dur(Live.secs(t.started - t.skew))}</span></span></div>
    ${Mind.html(t, { stick: S.stick })}${ans.map((a) => answerHtml(a, ans.length > 1)).join("")}</div>`;
}

// Redraw the live card at most 8 times a second (streamed pieces, a dispatched job's steps in one of its tabs).
let turnFrame = 0;
const soonTurn = () => { if (!turnFrame) turnFrame = setTimeout(() => { turnFrame = 0; renderTurn(); }, 120); };

// A fenced block as ChatGPT sets it: a head with the language and a copy key over the code.
function codeBlock(lang, code) {
  const icon = Icon("copy");
  return `<div class="codeblk"><div class="code-hd"><span>${esc(lang || t("ui.app.code"))}</span><button type="button" class="code-cp" aria-label="${t("ui.app.copyCode")}">${icon}<span>${t("ui.app.copy")}</span></button></div><pre><code>${codeLines(code)}</code></pre></div>`;
}
// One block per line with a hanging indent, so a long line that wraps (narrow phone) goes on under its own indent, not at the left edge (M0003, 12/18).
function codeLines(code) {
  return String(code).replace(/\n$/, "").split("\n").map((l) => {
    const lead = (l.match(/^[ \t]*/) || [""])[0], ind = [...lead].reduce((n, c) => n + (c === "\t" ? 4 : 1), 0);
    return `<span class="cl"${ind ? ` style="--ind:${ind}ch"` : ""}>${esc(l)}</span>`;
  }).join("");
}
async function copyCode(btn) {
  const box = btn.closest(".codeblk")?.querySelector("code"), lines = box ? [...box.querySelectorAll(".cl")] : [];
  const code = lines.length ? lines.map((e) => e.textContent).join("\n") : box?.textContent;
  if (code == null) return;
  try { await navigator.clipboard.writeText(code); } catch { return toast(t("ui.app.copyFailed"), true); }
  btn.classList.add("done");
  btn.lastElementChild.textContent = t("ui.app.copied");
  toast(t("ui.app.copied"), false, 1400);   // the same feedback as copying a reply
  setTimeout(() => { btn.classList.remove("done"); btn.lastElementChild.textContent = t("ui.app.copy"); }, 1400);
}
document.addEventListener("click", (e) => { const cc = e.target.closest?.(".code-cp"); if (cc) copyCode(cc); });   // replies, job sheets, voice log

// Copy a reply's text, as the ChatGPT / Grok message actions do (the icon turns into a tick for a moment).
const COPY_BTN = `<button type="button" class="act-copy" aria-label="${t("ui.app.copy")}" title="${t("ui.app.copy")}">${Icon("copy")}</button>`;
async function copyReply(btn) {
  const m = S.chat.find((x) => x.id === btn.closest("[data-mid]")?.dataset.mid);
  if (!m) return;
  try { await navigator.clipboard.writeText(m.text); } catch { return toast(t("ui.app.copyFailed"), true); }
  if (typeof Phone !== "undefined") Phone.buzz("light");
  btn.classList.add("done");
  toast(t("ui.app.copied"), false, 1400);   // ChatGPT: the tick plus a "Message copied" notice under the header
  setTimeout(() => btn.classList.remove("done"), 1400);
}

// The reasoning box opened or closed by a tap slides open (one short animation, not on every streamed redraw).
function unfoldSoon() {
  const r = document.documentElement;
  r.classList.add("mind-anim");
  clearTimeout(unfoldSoon.t);
  unfoldSoon.t = setTimeout(() => r.classList.remove("mind-anim"), 320);
}

// A message spoken or answered in a voice turn (the wake phrase on the phone, the Mac listener) carries this mark.
const VTAG = `<span class="vtag" role="img" aria-label="${t("ui.app.voiceTag")}">${Icon("wave")}</span>`;

// A one-line status notice (longrun milestones "🛰 [project] background task…", governor pause / resume "⏸ / ▶️ this Mac…") is no answer: ChatGPT keeps such lines out of
// the conversation, so it shows as one small centred grey line without the emoji and the bracketed project tag.
const NOTICE = new RegExp(String.raw`^(?:\p{Extended_Pictographic}\uFE0F?\s*\[[^\]\n]{1,40}\]\s*(?:${t("ui.pat.noticeBg")})|[\u23F8\u23F9\u25B6]\uFE0F?\s.*(?:${t("ui.pat.noticeGov")}))`, "u");
const isNotice = (m) => !m.trace && !m.job && !(m.atts || []).length && !m.rich && typeof m.text === "string" && m.text.length < 400 && !m.text.includes("\n") && NOTICE.test(m.text);
const noticeText = (t) => t.replace(/^[\u23F8\u23F9\u25B6]\uFE0F?\s*/u, "").replace(/^\p{Extended_Pictographic}\uFE0F?\s*\[([^\]]+)\]\s*/u, "$1 · ");

// Two or more notices in a row are one line that opens to the single ones (the user six of them pushed the
// conversation off the screen). The block is keyed by its first notice, so one more landing in the run keeps it open.
const openRuns = new Set();
function noticeRun(run) {
  const id = run[0].id, n = (re) => run.filter((m) => re.test(m.text)).length, off = n(/^[\u23F8\u23F9]/u), on = n(/^\u25B6/u);
  const what = [t("ui.app.noticeRun", { n: run.length }), off ? t("ui.app.noticePaused", { n: off }) : "", on ? t("ui.app.noticeResumed", { n: on }) : ""].filter(Boolean).join(" · ");
  const a = wallHm(run[0].ts), z = wallHm(run[run.length - 1].ts);
  return `<div class="msg tenthlegion notice run" data-mid="${esc(id)}"><details data-run-id="${esc(id)}"${openRuns.has(id) ? " open" : ""}><summary><span class="nt">${what}</span><span class="ts">${a === z ? a : `${a}–${z}`}</span>`
    + `${Icon("down")}</summary><ul>${run.map((m) => `<li><span class="ts">${wallHm(m.ts)}</span><span>${esc(noticeText(m.text))}</span></li>`).join("")}</ul></details></div>`;
}
document.addEventListener("toggle", (e) => { const id = e.target.dataset?.runId; if (id) openRuns[e.target.open ? "add" : "delete"](id); }, true);
// A message's words as drawn last time, by message id: every redraw of the chat turned the whole history from markdown into
// HTML again (130 ms a time, three or four times for one message sent, 2026-12-17).
const drawnText = new Map(), DRAWN_MAX = 3000;
let chatNames = null;
function said(text, m, names) {
  const n = names || Jobs.names(), was = drawnText.get(m.id), jobs = Trace.linked(m.trace).join();
  if (was && was.text === text && was.n === n && was.ts === m.ts && was.jobs === jobs) return was.html;
  const plain = was && was.text === text ? was.plain : md(text), html = Jobs.linkify(plain, m, n);
  drawnText.delete(m.id);
  drawnText.set(m.id, { text, n, ts: m.ts, jobs, plain, html });
  if (drawnText.size > DRAWN_MAX) drawnText.delete(drawnText.keys().next().value);
  return html;
}
function chatParts(list) {
  chatNames = Jobs.names();
  const out = [];
  for (let i = 0; i < list.length; i++) {
    let z = i;
    while (z < list.length && list[z].role !== "user" && isNotice(list[z])) z++;
    if (z - i > 1) { out.push(noticeRun(list.slice(i, z))); i = z - 1; } else out.push(msgHtml(list[i], true));
  }
  return out;
}

function msgHtml(m, lazy) {   // lazy: the chat list, whose traces are drawn as they come near (trace.js fill)
  if (m.role === "user") {
    // a message still in the outbox (outbox.js): spinner, or a red "!" to tap, on the left of the bubble
    const ob = !m.ob ? "" : m.ob === "err" ? `<button type="button" class="ob-st err" data-ob="${esc(m.cid)}" aria-label="${t("ui.app.obRetryAria")}" title="${esc(t("ui.app.obRetryTitle", { err: m.obErr || t("ui.app.obNotSent") }))}">!</button>`
      : `<span class="ob-st spin" role="img" aria-label="${t("ui.app.sending")}"></span>`;
    return `<div class="msg user${m.inserted ? " inserted" : ""}${m.ob ? " ob-" + m.ob : ""}" data-mid="${esc(m.id)}" data-cid="${esc(m.cid || "")}">${ob}${attsHtml(m.atts)}${m.text ? `<div class="tx">${esc(m.text).replace(/\n/g, "<br>")}</div>` : ""}
      <span class="ts">${m.voice ? VTAG : ""}${m.inserted ? `<span class="ins">${t("ui.app.inserted")}</span>` : ""}${wallHm(m.ts)}</span></div>`;
  }
  if (isNotice(m)) return `<div class="msg tenthlegion notice" data-mid="${esc(m.id)}"><span class="nt">${esc(noticeText(m.text))}</span><span class="ts">${wallHm(m.ts)}</span></div>`;
  return `<div class="msg tenthlegion${m.job ? " report" : ""}" data-mid="${esc(m.id)}">${Trace.disclosure(m, S.openTraces.has(m.id), lazy === true)}${Rich.html(m, (t) => said(t, m, lazy === true && chatNames))}${Reroute.html(m)}${Trace.pins(m)}<span class="ts">${m.text ? COPY_BTN : ""}${m.voice ? VTAG : ""}${wallHm(m.ts)}${(m.text && window.ReportReply?.btn) || ""}</span></div>`;
}

// The line a reader is on, as a chain of keyed blocks from the message down to the deepest step that crosses the top
// edge (message → step → nested step / job). Keys survive any redraw, so the same line is found again afterwards.
const ANCHOR_KEYS = "[data-mid], #turn, [data-sid], [data-job]";
const keyOf = (k) => (k.id === "turn" ? "#turn" : k.dataset.mid != null ? `[data-mid="${CSS.escape(k.dataset.mid)}"]`
  : k.dataset.sid != null ? `[data-sid="${CSS.escape(k.dataset.sid)}"]` : `[data-job="${CSS.escape(k.dataset.job)}"]`);
// A block inside a reasoning box (.tbox) is never an anchor: the box scrolls inside itself; the same key outside it is.
const outBox = (scope, key) => [...scope.querySelectorAll(key)].find((k) => !k.closest(".tbox")) || null;
function anchorAt(box, line) {
  const chain = [];
  let scope = [...box.children];
  if (!scope.some((k) => k.matches(ANCHOR_KEYS))) scope = [...box.querySelectorAll(ANCHOR_KEYS)];   // a sheet: keyed blocks sit deeper
  for (;;) {
    const hit = scope.find((k) => k.matches(ANCHOR_KEYS) && k.getBoundingClientRect().bottom > line);
    if (!hit) break;
    chain.push({ key: keyOf(hit), y: hit.getBoundingClientRect().top });
    scope = [...hit.querySelectorAll(ANCHOR_KEYS)].filter((k) => !k.closest(".tbox"));   // a reasoning box scrolls inside itself: its block is the anchor
  }
  return chain;
}

// Puts the deepest anchor still on the page back where it was; a block that moved is found by its key anywhere in the
// box, the live turn that became a reply is that reply; failing all that to the distance from the bottom (or, with keepTop, the offset).
function holdPlace(scroller, box, line, keepTop = false) {
  const chain = anchorAt(box, line), left = scroller.scrollHeight - scroller.scrollTop;
  return () => {
    let el = null, y = 0, scope = box;
    for (const a of chain) {
      const k = outBox(scope, a.key) || outBox(box, a.key) || (a.key === "#turn" ? box.querySelector(".msg.tenthlegion:last-child") : null);
      if (!k || !k.getClientRects().length) continue;
      el = k; y = a.y; scope = k;
    }
    const by = el ? el.getBoundingClientRect().top - y : keepTop ? 0 : scroller.scrollHeight - left - scroller.scrollTop, was = scroller.scrollTop;
    if (by) scroller.scrollTop += by;
    return by - (scroller.scrollTop - was);   // what the page was too short to move: the reader was clamped by that much
  };
}

// A reader above the bottom keeps the line they are on while what is around it changes (Safari has no scroll anchoring).
function keepPlace(paint) {
  if (S.stick || S.page !== "chat") return paint();
  const back = chatHold();
  paint();
  layOut(laidOut.takeRecords(), false);   // laid out before the hold measures, not a frame later under the reader
  holdChat(back);
}

const chatHold = () => holdPlace(document.body, $("#chat"), $(".top").getBoundingClientRect().bottom);

// Puts the reader back; a page that got shorter under him (a long card turned into its reply, a narration folded) would
// clamp the offset to its new end, so a spacer under the chat makes up the shortfall (only while he reads higher up: it is
// given back as soon as it is out of sight, so a reader at the bottom never sees it). Then the line is re-taken, for the
// next change that comes without a redraw (a late image, a block's first layout) — see the ResizeObserver in wireChat.
function holdChat(back) {
  const body = document.body, short = back();
  if (short > 1) { padChat(short); body.scrollTop += short; } else padChat();
  S.chatTop = body.scrollTop;
  retake();
}

// The reader's line and the offset it was taken at: a hold is only replayed while the offset is still that one (or clamped below it).
const retake = () => { S.held = chatHold(); S.heldAt = document.body.scrollTop; };

// The spacer only grows by a shortfall; whatever of it is out of sight below the screen is given back at once.
function padChat(add = 0) {
  const body = document.body, was = S.pad || 0;
  const pad = add > 0 ? was + add : Math.max(0, was - Math.max(0, body.scrollHeight - body.scrollTop - body.clientHeight));
  if (pad === was) return;
  S.pad = pad;
  $("#chat").style.paddingBottom = pad ? `calc(var(--compose-x, 0px) + ${pad}px)` : "";
}

// A block minus what the 1 s ticker rewrites anyway (job elapsed text, start jitter), so ticking never replaces blocks.
// A start within a second of the last one is the same start: rounded, one near.5 flipped with every few ms of jitter.
const CLOCK_AT = /(data-(?:jel|t0)=")(-?[\d.]+)/g;
const chatKey = (h) => Rich.same(h).replace(CLOCK_AT, "$1").replace(/(data-jel="[^"]*">)[^<]*/g, "$1");
const clocksAt = (h) => [...h.matchAll(CLOCK_AT)].map((m) => +m[2]);
const sameBlock = (x, y) => { if (x === y) return true; if (chatKey(x) !== chatKey(y)) return false; const was = clocksAt(x); return clocksAt(y).every((v, i) => Math.abs(v - was[i]) < 1); };

// A changed message that holds a video, audio, page preview or image is brought up to date in place: only its parts that
// differ are swapped, the others keep their elements. A step of the job a reply had dispatched changes that reply's HTML, and
// replacing the block put a new player, black at 00:00, where he had just watched one.
// WAS / NOW: the block's old and new HTML. False: nothing of the kind in it, or not the shape the old HTML had.
const HELD = "video, audio, iframe, img";
function patchBlock(el, was, now) {
  if (!el.querySelector(HELD)) return false;
  const [a, b] = [was, now].map((h) => { const t = document.createElement("template"); t.innerHTML = h; return t.content; });
  return a.childElementCount === 1 && b.childElementCount === 1 && patchNode(el, a.firstElementChild, b.firstElementChild);
}
const heldIn = (n) => (n.nodeType === 1 ? [...(n.matches(HELD) ? [n] : []), ...n.querySelectorAll(HELD)].map((x) => x.tagName + (x.dataset.full || x.getAttribute("src"))).join(" ") : "");
function patchNode(el, a, b) {
  const live = [...el.childNodes], old = [...a.childNodes], next = [...b.childNodes];
  if (a.tagName !== b.tagName || live.length !== old.length) return false;
  const src = (n) => (n.nodeType === 1 ? n.outerHTML : n.data), os = old.map(src), ns = next.map(src), oh = old.map(heldIn), nh = next.map(heldIn);
  let lo = 0, hi = 0;
  while (lo < Math.min(old.length, next.length) && sameBlock(os[lo], ns[lo])) lo++;
  while (hi < Math.min(old.length, next.length) - lo && sameBlock(os[old.length - 1 - hi], ns[next.length - 1 - hi])) hi++;
  // Between the equal ends: the pairing, in order, that keeps the most, media before anything else (longest common subsequence).
  const n = old.length - hi - lo, m = next.length - hi - lo, best = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  const worth = (i, j) => (sameBlock(os[lo + i], ns[lo + j]) ? (oh[lo + i] ? 2000 : 1) : oh[lo + i] && oh[lo + i] === nh[lo + j] && old[lo + i].tagName === next[lo + j].tagName ? 1000 : 0);
  const w = Array.from({ length: n }, (_, i) => Array.from({ length: m }, (_, j) => worth(i, j)));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) best[i][j] = Math.max(best[i + 1][j], best[i][j + 1], w[i][j] ? w[i][j] + best[i + 1][j + 1] : 0);
  const pair = new Map();   // new part -> the old part that stays for it
  for (let k = 0; k < lo; k++) pair.set(k, k);
  for (let k = 1; k <= hi; k++) pair.set(next.length - k, old.length - k);
  for (let i = 0, j = 0; i < n && j < m;) {
    if (w[i][j] && best[i][j] === w[i][j] + best[i + 1][j + 1]) pair.set(lo + j++, lo + i++);
    else if (best[i][j] === best[i + 1][j]) i++; else j++;
  }
  for (const [j, i] of pair) if (!sameBlock(os[i], ns[j]) && !patchNode(live[i], old[i], next[j])) pair.delete(j);
  const stay = new Set(pair.values());
  live.forEach((x, i) => stay.has(i) || x.remove());
  for (let j = next.length - 1, ref = null; j >= 0; j--) ref = pair.has(j) ? live[pair.get(j)] : el.insertBefore(next[j], ref);
  for (const name of new Set([...a.getAttributeNames(), ...b.getAttributeNames()])) {
    if (a.getAttribute(name) === b.getAttribute(name)) continue;
    if (b.hasAttribute(name)) el.setAttribute(name, b.getAttribute(name)); else el.removeAttribute(name);
  }
  return true;
}

// One block per message; only the blocks that changed are replaced. Unchanged ones keep their DOM, so nothing reparses,
// no image reloads and the page height never collapses under a reader.
function paintChat(parts) {
  const box = $("#chat"), old = S.chatParts;
  S.chatParts = parts;
  if (!old || old.length !== box.children.length) { box.innerHTML = parts.join(""); return; }
  const max = Math.min(old.length, parts.length);
  let a = 0, z = 0;
  while (a < max && sameBlock(old[a], parts[a])) a++;
  while (z < max - a && sameBlock(old[old.length - 1 - z], parts[parts.length - 1 - z])) z++;
  if (a === old.length && a === parts.length) return;
  if (old.length === parts.length) {   // same count: swap only the blocks that differ, never the unchanged ones between them
    const kids = [...box.children], diff = [];
    for (let i = a; i < parts.length - z; i++) if (!sameBlock(old[i], parts[i])) diff.push(i);
    const hs = diff.map((i) => kids[i].offsetHeight);   // all reads first: one layout, not one per swapped block
    diff.forEach((i, n) => {
      if (patchBlock(kids[i], old[i], parts[i])) return;
      kids[i].insertAdjacentHTML("afterend", parts[i]);
      const fresh = kids[i].nextElementSibling;
      kids[i].remove();
      sized(fresh, hs[n]);
    });
    if (box.children.length !== parts.length) box.innerHTML = parts.join("");
    return;
  }
  if (mergeChat(box, old, parts, a, z)) return;
  const kids = [...box.children], after = kids[old.length - z], html = parts.slice(a, parts.length - z).join("");
  const gone = kids.slice(a, old.length - z), hs = gone.map((k) => k.offsetHeight);
  gone.forEach((k) => k.remove());
  if (after) after.insertAdjacentHTML("beforebegin", html); else box.insertAdjacentHTML("beforeend", html);
  if (box.children.length !== parts.length) { box.innerHTML = parts.join(""); return; }
  [...box.children].slice(a, parts.length - z).forEach((k, i) => sized(k, hs[i]));
}

// A different count (a message or the live card came or went): the blocks between the unchanged ends are matched by message
// key, so only the changed, new or gone ones are touched. Before, every block after the first changed one (a job pill moved
// on in place) was rebuilt and repainted on screen whenever a turn started. False: not keyed.
const blockKey = (h) => { const m = /^\s*<div\b[^>]*?\s(?:id="(turn)"|data-mid="([^"]*)")/.exec(h); return m ? m[1] || m[2] : null; };
function mergeChat(box, old, parts, a, z) {
  const kids = [...box.children], tail = kids[old.length - z] || null;
  const mid = kids.slice(a, old.length - z), was = old.slice(a, old.length - z), want = parts.slice(a, parts.length - z);
  const keys = was.map(blockKey), wk = want.map(blockKey);
  if ([...keys, ...wk].some((k) => !k) || new Set(keys).size !== keys.length || new Set(wk).size !== wk.length) return false;
  const at = new Map(keys.map((k, i) => [k, i])), hs = mid.map((k) => k.offsetHeight), kept = new Set(), fresh = new Map();
  const nodes = want.map((h, n) => {
    const i = at.get(wk[n]);
    if (i !== undefined && sameBlock(was[i], h)) { kept.add(i); return mid[i]; }
    if (i !== undefined && patchBlock(mid[i], was[i], h)) { kept.add(i); return mid[i]; }
    const t = document.createElement("template");
    t.innerHTML = h;
    const el = t.content.firstElementChild;
    if (el && i !== undefined) fresh.set(el, hs[i]);
    return t.content.childElementCount === 1 ? el : null;
  });
  if (nodes.some((n) => !n)) return false;
  mid.forEach((k, i) => kept.has(i) || k.remove());
  let ref = tail;
  for (let n = nodes.length - 1; n >= 0; n--) { if (!nodes[n].isConnected || nodes[n].nextElementSibling !== ref) box.insertBefore(nodes[n], ref); ref = nodes[n]; }
  fresh.forEach((h, el) => sized(el, h));
  if (box.children.length !== parts.length) box.innerHTML = parts.join("");
  return true;
}

// A new block is laid out at content-visibility's 96 px placeholder until the next frame; it starts at the height of
// the block it replaced instead, so the page neither shrinks under the reader nor clamps the offset.
function sized(el, h) {
  if (h) el.style.containIntrinsicSize = `auto ${h}px`;
}

// content-visibility skips an off-screen block at 96 px; one never laid out (just inserted, prerendered on a hidden page,
// history loaded above) or changed while skipped took its real height only once scrolled into reach, above the reader,
// throwing the text under his finger by hundreds of px. Every inserted or changed block is laid
// out once, so contain-intrinsic-size: auto remembers its real height for whenever it is skipped again.
function layOut(records, held = true) {
  const box = $("#chat"), blocks = new Set(), added = new Set();
  for (const r of records) {
    if (r.target === box) r.addedNodes.forEach((n) => n.nodeType === 1 && added.add(n));
    else if (isClock(r.target)) continue;   // a ticking clock's text never moves a block: forcing every off-screen block once a second spun WebContent at 100 %
    else { const el = r.target.nodeType === 1 ? r.target : r.target.parentElement, k = el && el.closest("#chat > *"); if (k) blocks.add(k); }
  }
  // A block already on screen that changed inside is drawn and sized by the browser itself: forcing it switched its rendering
  // back and forth, and the 1 s ticker (a job pill's elapsed time) did so twice a second, the whole reply flickering (the user
  //). A block just inserted is always forced: it can sit on screen only until the reader's line is put back.
  added.forEach((el) => blocks.delete(el));
  added.forEach(force);
  // A changed block off screen (a running agent's card far up, a step every second or two) is laid out with the others
  // changed in the same few seconds, not once per step: each forcing relays the whole chat twice (
  // 14 agents: 20 % → 8 % CPU). Only a redraw under a reader scrolled up (keepPlace, held = false) lays it out at once.
  const off = [...blocks].filter((el) => !onScreen(el));
  if (!held) return off.forEach(force);
  off.forEach((el) => changedOff.add(el));
  if (changedOff.size && !changedOff.t) changedOff.t = setTimeout(flushOff, 3000);
}
const changedOff = new Set();
function flushOff() {
  clearTimeout(changedOff.t); changedOff.t = 0;
  const els = [...changedOff].filter((el) => !onScreen(el));
  changedOff.clear();
  els.forEach(force);
}
// The reader starting to move (finger, wheel, keys, scrollbar) gets every pending block at its real height first.
["touchstart", "wheel", "keydown", "pointerdown"].forEach((t) => document.addEventListener(t, () => changedOff.size && flushOff(), { capture: true, passive: true }));
function force(el) {
  if (!el.isConnected) return;
  el.style.contentVisibility = "visible";
  el.dataset.lay = (+el.dataset.lay || 0) + 1;
  unskip.unobserve(el);
  unskip.observe(el);
}
const onScreen = (el) => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; };
// The chat's live clocks (wireChat's 1 s ticker, mind.js's header clock): their text is all the ticker writes.
const CLOCKS = "[data-jel], [data-run], [data-el], [data-since]";
const isClock = (n) => { const el = n.nodeType === 1 ? n : n.parentElement; return !!(el && el.matches(CLOCKS)); };
// A clock inside a block content-visibility skips is not drawn: it is set when the block comes into view, not every second.
const drawn = (x) => !x.checkVisibility || x.checkVisibility({ contentVisibilityAuto: true });
function tickClocks(root, now, put) {
  root.querySelectorAll("[data-jel]").forEach((x) => drawn(x) && put(x, Clock.spent(Live.secs(+x.dataset.jel, 60, now))));
  // a running step's timer counts from its trace's start (AI Legion's turn or the job it belongs to)
  root.querySelectorAll("[data-run]").forEach((x) => {
    const box = x.closest("[data-t0]");
    if (!box || !drawn(x)) return;
    const t = Live.secs(+box.dataset.t0 + +x.dataset.run, 1, now);
    put(x, t >= 2 ? dur(t) : "");
  });
}
// Once a forced block has a real size it may be skipped again: a frame later, unless it was forced anew meanwhile.
const unskip = new ResizeObserver((es) => es.forEach(({ target: el, contentRect: r }) => {
  if (!r.height) return;   // still on a hidden page: stays forced until it is laid out
  unskip.unobserve(el);
  const n = el.dataset.lay;
  requestAnimationFrame(() => { if (el.dataset.lay === n) { el.style.contentVisibility = ""; delete el.dataset.lay; } });
}));
const laidOut = new MutationObserver(layOut);

function renderChat() {
  const list = S.chat.filter(VoiceLog.inMain);
  Trace.hold(list);
  const parts = chatParts(list.concat(Outbox.items())), turn = turnHtml();   // voice turns live in their own window (voicelog.js)
  // Before the first answer lands (no cached list, e.g. iOS reclaimed the app) the chat is loading, not empty.
  if (!parts.length && !S.turn && !S.chatReady) parts.push(`<div class="chat-loading" role="status" aria-live="polite">${t("ui.app.loadingChat")}</div>`);
  if (!parts.length && !S.turn) parts.push(`<div class="chat-hello"><span class="hello-mark" aria-hidden="true"><img src="/static/icons/seal.svg" alt="" style="display:block;width:100%;height:100%;border-radius:inherit"></span><h2>${OWNER.address ? t("ui.app.helloTo", { who: esc(OWNER.address) }) : t("ui.app.hello")}</h2><p class="empty">${Convs.id === "home" ? t("ui.app.helloHome") : t("ui.app.helloNew")}</p></div>`);
  if (turn) parts.push(turn);
  keepPlace(() => { paintChat(parts); Trace.settle($("#chat")); });
  ChatCache.save();   // the next cold start paints this at once (chatcache.js)
}

function renderTurn() {
  if (S.page !== "chat") return;
  const el = $("#turn");
  if (el && S.turn && S.chatParts) keepPlace(() => {   // the card's own element stays: swapping a child of #chat restyles its siblings, every message
    const t = document.createElement("template");
    t.innerHTML = S.chatParts[S.chatParts.length - 1] = turnHtml();
    const fresh = t.content.firstElementChild;
    el.dataset.t0 = fresh.dataset.t0;
    el.replaceChildren(...fresh.childNodes);
    Trace.settle(el);
  });
  else renderChat();
  visibleReply();
  followChat();
}

// Opening or closing anything is reading, not a request to follow: following stops for that tap and comes back only if
// the page still ends on screen afterwards, so a card opened at the bottom is not chased down to its end.
function readerToggles() {
  if (S.page !== "chat") return;
  retake();
  S.stick = false;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    S.chatTop = document.body.scrollTop;
    if (nearBottom()) { S.stick = true; S.unseen = 0; }
    renderJump();
  }));
}

const scrollChat = (smooth = false) => {
  S.stick = true;
  S.unseen = 0;
  renderJump();
  S.held = null;
  if (S.pad) { S.pad = 0; $("#chat").style.paddingBottom = ""; }
  document.body.scrollTo({ top: document.body.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  if (!smooth) S.chatTop = document.body.scrollTop;   // its own jump is not the reader scrolling down (stale chatTop re-armed a pull)
};

// New content is followed only by a reader already at the bottom, never under a finger on the screen.
function followChat() {
  if (S.page === "chat" && S.stick && !S.touching) scrollChat();
  else renderJump();
}

function renderJump() {
  const b = $("#to-bottom");
  b.hidden = S.page !== "chat" || S.stick;
  b.querySelector("span").textContent = S.unseen ? t(S.unseen === 1 ? "ui.app.unseenOne" : "ui.app.unseenN", { n: S.unseen }) : t("ui.app.toBottom");
  b.classList.toggle("has-new", !!S.unseen);
}

// Leaving the bottom counts the moment the reader pulls, before any redraw can put them back. Otherwise only the offset's
// direction counts: a page that grew (a late image) or got shorter also reads as "not at the bottom" or moves the offset.
function wireChatScroll() {
  const body = document.body;
  body.addEventListener("scroll", () => {
    if (S.page !== "chat") return;
    padChat();
    const top = body.scrollTop, near = nearBottom();
    if (top < S.chatTop && !near) S.stick = false;
    else if (top > S.chatTop && near) { S.stick = true; S.unseen = 0; }
    if (top !== S.chatTop) retake();   // only the reader's own moves re-take the line: a layout change seen here first is the ResizeObserver's to undo
    S.chatTop = top;
    renderJump();
  }, { passive: true });
  // a thinking box that can still scroll up takes the move itself (overscroll contained): that is not leaving the bottom
  const inBox = (e) => { const b = e.target.closest(".think-box, .tbox"); return !!b && b.scrollTop > 0 && b.scrollHeight > b.clientHeight; };
  body.addEventListener("wheel", (e) => { if (S.page === "chat" && e.deltaY < 0 && e.target.closest("#page-chat") && !inBox(e)) { S.stick = false; renderJump(); } }, { passive: true });
  const page = $("#page-chat");
  let y = 0;
  page.addEventListener("touchstart", (e) => { S.touching = true; y = e.touches[0].clientY; }, { passive: true });
  page.addEventListener("touchmove", (e) => {
    const now = e.touches[0].clientY;
    if (now > y && !inBox(e)) { S.stick = false; renderJump(); }
    y = now;
  }, { passive: true });
  const up = () => { S.touching = false; if (S.stick) followChat(); };
  page.addEventListener("touchend", up, { passive: true });
  page.addEventListener("touchcancel", up, { passive: true });
  $("#to-bottom").onclick = () => scrollChat(true);
}

// Build the chat while the page is idle, so the tap on Chat only has to show it.
function prerenderChat() {
  (window.requestIdleCallback || setTimeout)(() => { if (S.page !== "chat") renderChat(); });
}

// LIMIT asks for just the newest messages; items outside the answer (older history, a reply that arrived meanwhile) are kept.
async function loadChat(limit, opt) {
  const conv = Convs.id, seen = Jobs.at;   // the conversation on screen (convs.js); an answer for one switched away from is dropped
  let r;
  try { r = await api(`/api/chat?conv=${encodeURIComponent(conv)}` + (limit ? `&limit=${limit}` : "") + (Pics.on() ? "&brief=1" : "") + lite() + (opt === CHAT_ALL ? "&panel=0" : ""), undefined, opt); }
  catch (e) { if (conv === Convs.id && conv !== "home" && new RegExp(window.t("ui.pat.noConv")).test(e.message || "")) { Convs.open("home"); return; } throw e; }
  if (conv !== Convs.id || (r.conv && r.conv !== conv)) return;
  ChatCache.fresh();   // the cached list painted at start goes whole; this answer takes its place
  const held = new Map(S.chat.map((m) => [m.id, m]));
  r.items = r.items.map((m) => Trace.kept(m, held.get(m.id)));
  if (!limit || !S.gap || r.items.some((m) => m.id === S.gap.after)) S.gap = null;   // a whole page is in: no hole left to fill
  if (!limit) S.fetched = CHAT_WHOLE;
  const got = new Set(r.items.map((m) => m.id)), first = r.items[0], last = r.items[r.items.length - 1];
  const older = limit && first ? S.chat.filter((m) => !got.has(m.id) && m.ts <= first.ts) : [];
  const newer = last ? S.chat.filter((m) => !got.has(m.id) && m.ts >= last.ts && !older.includes(m)) : [];
  S.chat = older.concat(r.items, newer);
  S.chatReady = true;   // an answer is in: an empty list now really is an empty chat
  S.synced = chatConv();   // catchUp may now ask for what came after its newest message
  Outbox.seen(r.items);   // sent before a reload whose answer was lost: the history has them
  const jobs = Object.fromEntries(Object.entries(r.jobs || {}).map(([id, j]) => [id, Trace.norm(j, j.tail && S.jobs[id])]));
  S.jobs = limit ? { ...S.jobs, ...jobs } : { ...jobs, ...S.jobs };
  for (const [id, j] of Object.entries(jobs)) if (ChatCache.old(S.jobs[id])) S.jobs[id] = j;   // a stored view never outlives an answer
  if (opt !== CHAT_ALL) {   // the background history load can be a minute old on arrival: it must not undo live state
    S.turn = r.turn ? newTurn(r.turn) : r.pending ? newTurn({ pending: true }) : null;
    Typer.shown.clear();   // the restored card shows all it has; the reveal picks up from there
    if (Jobs.at === seen) Jobs.setRows(r.panel);   // the stream's list that came meanwhile is newer: a finished agent stays finished
  }
  if (S.page === "chat") renderChat();
  else prerenderChat();
  VoiceLog.refresh();
}

// Several messages at once (a catch-up): all are taken in, then the page is drawn once. Each used to redraw the whole chat:
// 120 of them held his phone for seconds, nothing on it reacting.
function onChatItems(items) {
  if (items.length < 2) return items.forEach((m) => onChatItem(m));
  if (Typer.frame && !document.hidden) {   // the answer being revealed ends first, as for one message
    if (!Typer.waits.length) setTimeout(typeFlush, 1500);
    Typer.waits.push(() => onChatItems(items));
    return;
  }
  items.forEach((m) => onChatItem(m, { quiet: true }));
  if (items.some((m) => m.role !== "user")) refreshWeek();
  if (S.page === "chat") { renderChat(); followChat(); } else prerenderChat();
}

// HOW.quiet: one of several, whoever calls draws them together.
function onChatItem(item, how) {
  const quiet = !!(how && how.quiet);
  // the answer still being revealed in the live card finishes first, then the reply takes its place without a jump
  if (item.role !== "user" && Typer.frame && !document.hidden && !S.chat.some((m) => m.id === item.id)) {
    if (!Typer.waits.length) setTimeout(typeFlush, 1500);   // a page frozen meanwhile (hidden tab, occluded app) gets it anyway
    Typer.waits.push(() => onChatItem(item));
    return;
  }
  const at = S.chat.findIndex((m) => m.id === item.id), fresh = at < 0;
  if (!fresh) item = Trace.kept(item, S.chat[at]);
  if (fresh) timeReply(item);
  if (item.cid) Outbox.seen([item]);
  if (fresh) S.chat.push(item);
  else S.chat[at] = item;   // the same reply again: its background subagents reported more steps (server.py _fold_bg)
  // A reply that ends the live card keeps the card's reasoning box where the reader had scrolled it (it never folds, 12/8).
  if (fresh && item.role !== "user" && item.trace && !item.job && S.turn) Trace.adopt("turn", item.id);
  VoiceLog.onItem(item, fresh);
  const shown = VoiceLog.inMain(item);
  if (fresh && item.role !== "user") {
    // the reply takes its own lane's text out of the card (mind.js); other lanes still answering keep theirs on screen
    const t = S.turn, lane = Mind.replyLane(t, item);
    if (lane) Mind.drop(t, lane);
    if (t && !item.notice && (t.pending || (t.ending && !(lane && t.steps.length)))) S.turn = null;   // a notice (server.py chat_outage) is no answer
    if (S.page !== "chat" && shown) { $("#chat-badge").hidden = false; toast(window.t("ui.app.replyToast", { text: item.text.slice(0, 120) }), false, 6000); }
    if (!quiet) refreshWeek();   // a reply often means AI Legion just wrote the Timeline
  }
  if (S.page === "chat" && fresh && !S.stick && shown) S.unseen++;
  if (quiet) return;
  if (S.page === "chat") {
    renderChat();
    followChat();
  } else prerenderChat();
}

// Text once on screen never vanishes from under the reader: a reply check that holds an answer for a rewrite ("recheck")
// keeps it, faded, until the new one replaces it in place; a lane that ends while others go on ("lane_end") keeps its
// text until its reply lands; a turn ending with nothing sent marks its text so for a moment.
function onTurn(ev) {
  S.turnHeard = Date.now();   // catchUp: an answer asked before this is older than what the stream just said
  if (ev.op === "start") { S.turn = newTurn(ev.turn); Typer.shown.clear(); S.mindOpen = null; S.mindTab = null; }
  else if (ev.op === "recheck") {
    if (!S.turn) return;
    S.turn.recheck = { ...S.turn.recheck, [ev.lane || "main"]: true };
  } else if (ev.op === "lane_end") {
    const t = S.turn;
    if (!t) return;
    Mind.leave(t, ev.lane, ev.has_reply);
    t.n = ev.n ?? t.n;
    const wait = ev.has_reply ? 8000 : Mind.answers(t).some((a) => a.lane === ev.lane) ? 2500 : 0;   // a reply that never lands
    setTimeout(() => { if (S.turn === t && t.left && t.left[ev.lane]) { Mind.drop(t, ev.lane); renderTurn(); } }, wait);
  } else if (ev.op === "end") {
    const t = S.turn;
    if (t && !ev.has_reply && Mind.answers(t).length) {
      Mind.leave(t, null, false);
      t.ending = true;
      setTimeout(() => { if (S.turn === t) { S.turn = null; renderTurn(); } }, 2500);
    } else if (!ev.has_reply || !t) S.turn = null;
    else {
      Mind.leave(t, null, true);
      t.ending = true;
      setTimeout(() => { if (S.turn === t && !Typer.waits.length) { S.turn = null; renderTurn(); } }, 8000);   // a reply waiting on the reveal ends it
    }
  } else if (ev.op === "delta") {
    const st = S.turn && S.turn.steps.find((s) => s.id === ev.id);
    if (!st || st.state !== "run") return;
    const from = (st.text || "").length;
    st.text = (st.text || "") + ev.text;
    if (Mind.isAnswer(S.turn, st)) return typeAnswer(st, from);
    // Streamed text arrives every few ms: draw it once per frame, not once per piece (phone scroll jank,).
    soonTurn();
    return;
  } else if (ev.op === "step") {
    if (!S.turn || S.turn.pending) { S.turn = newTurn(); Typer.shown.clear(); }
    const i = S.turn.steps.findIndex((s) => s.id === ev.step.id), was = i >= 0 && S.turn.steps[i].text;
    if (was && ev.step.kind === "text" && was.length > (ev.step.text || "").length && was.startsWith(ev.step.text || "")) ev.step.text = was;   // the server keeps 4000 characters, the page all it streamed
    if (i >= 0) S.turn.steps[i] = ev.step; else S.turn.steps.push(ev.step);
    S.turn.n = ev.n ?? S.turn.n;
    if (Mind.isAnswer(S.turn, ev.step)) typeAnswer(ev.step, was ? was.length : 0);
  }
  if (turnFrame) { clearTimeout(turnFrame); turnFrame = 0; }
  renderTurn();
}

// A dispatched job changed: redraw just its blocks, or the whole chat when it appears or starts / stops running.
function onJob(ev) {
  const inPlace = Trace.apply(ev), id = ev.id || ev.job.id;
  Jobs.onJob(ev);
  if (S.page !== "chat") return;
  // Steps of every running agent within 2 s (a start / status change: 250 ms) are drawn in one pass: each redraw measures the whole chat, and 16 agents'
  // steps one by one kept WebContent at 30-60 %. A job not drawable in place redraws the chat once.
  jobDraw.set(id, (jobDraw.has(id) ? jobDraw.get(id) : true) && inPlace);
  if (!inPlace && jobDraw.t && jobDraw.slow) { clearTimeout(jobDraw.t); jobDraw.t = 0; }
  if (!jobDraw.t) { jobDraw.slow = inPlace; jobDraw.t = setTimeout(drawJobs, inPlace ? 2000 : 250); }
}
const jobDraw = new Map();
function drawJobs() {
  jobDraw.t = 0;
  const q = [...jobDraw];
  jobDraw.clear();
  if (S.page !== "chat" || !q.length) return;
  if (q.every(([, inPlace]) => inPlace)) keepPlace(() => Trace.redraw(q.map(([id]) => id))); else renderChat();
  if (q.some(([id]) => Mind.hasJob(S.turn, id))) soonTurn();   // its tab in the live card's reasoning box
  followChat();
}

// The task panel changed (a job appeared, changed status or ended): redraw it, and the chat so mentions link to it.
// Only what Jobs.linkify reads (which jobs exist, their project / number / start) can change the chat: a status or
// elapsed-time change every 2 s no longer rebuilds 120 messages under a reader.
let panelKey = "";
function onPanel(items) {
  Jobs.setRows(items);
  if (S.page !== "chat") return;
  const key = Jobs.rows.map((r) => [r.id, r.project, r.seq, Math.round(r.started || 0)].join(":")).join("|");
  if (key === panelKey) return;
  panelKey = key;
  renderChat();
  followChat();
}

// GET /api/jobs until a list is in: one lost or slow answer no longer leaves the page without its agents (the user 
// local). Any list landing meanwhile (the stream's, a chat page's) ends it, and an answer older than that one is dropped.
const PANEL_DUE = 5000;
let panelAsk = null;
function askPanel() {
  const seen = Jobs.at;
  return panelAsk = panelAsk || (async () => {
    for (let n = 1; Jobs.at === seen && $("#login").hidden; n++) {
      try {
        const r = await api("/api/jobs", undefined, { timeout: Math.min(8000 * n, 30000), tries: 1 });
        if (Jobs.at === seen && Array.isArray(r.items)) return onPanel(r.items);
      } catch { /* lost on the way: asked again below */ }
      if (Jobs.at === seen) Jobs.lose(S.heardAt);
      if (Jobs.at === seen) await sleep(Math.min(1000 * 2 ** (n - 1), 15000));
    }
  })().finally(() => { panelAsk = null; });
}

// ---------------------------------------------------------------- composer (attachments, autosize)

// Composer growth + task panel: the chat keeps clear of everything the dock holds, also when only the panel changed.
const composeX = () => document.documentElement.style.setProperty("--compose-x", Math.max(0, $("#dock").offsetHeight - 52) + "px");

// Only the visible draft lives in the dock. Park the rest in page memory, never in storage or metrics.
// Today and Week share their own instruction box. Quoted text is part of the textarea value.
const drafts = new Map();
let draftOwner, composing = false, draftEpoch = 0;
function parked(owner) {
  if (!drafts.has(owner)) drafts.set(owner, { value: "", atts: [] });
  return drafts.get(owner);
}

function draftBox(owner) {
  return owner === draftOwner ? $("#say") : parked(owner);
}

function selectDraft(owner) {
  if (owner === draftOwner) return;
  const box = $("#say");
  if (draftOwner !== undefined) {
    if (composing || document.activeElement === box) box.blur();
    composing = false;
    Commands.close();
    if (box.value || S.atts.length) drafts.set(draftOwner, {
      value: box.value, atts: S.atts, start: box.selectionStart, end: box.selectionEnd
    });
  }
  const next = drafts.get(owner);
  drafts.delete(owner);
  draftOwner = owner;
  draftEpoch++;
  S.atts = next?.atts || [];
  box.value = next?.value || "";
  if (next?.start != null) box.setSelectionRange(next.start, next.end);
  renderTray();
}

function hasDraft(owner) {
  const d = drafts.get(owner);
  return owner === draftOwner ? !!($("#say").value || S.atts.length || composing || Voice.active()) : !!(d?.value || d?.atts.length);
}

function fitSay() {
  const t = $("#say");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 168) + "px";
  composeX();
  Voice.sync();
  sendKey();
}

// Every write to the box goes through here: typing and tray changes reach fitSay by their events, code calls setSay.
function setSay(text, owner = draftOwner) {
  if (owner !== draftOwner) { parked(owner).value = text; return; }
  $("#say").value = text;
  fitSay();
}

// The right key is always send: lit once there is something to send (text, files, words being dictated), grey and inert otherwise.
const sendable = () => !!($("#say").value.trim() || S.atts.length || Voice.saying());
function sendKey() {
  const ready = sendable();
  $("#dock .composer").classList.toggle("has-text", ready);
  $("#dock .send").setAttribute("aria-disabled", String(!ready));
}

function renderTray() {
  const tray = $("#att-tray");
  tray.hidden = !S.atts.length;
  tray.innerHTML = trayHtml(S.atts);
  fitSay();
}
const trayHtml = (atts) => atts.map((a) => `<div class="att ${a.state}" data-k="${a.key}">${a.url ? `<img src="${a.url}" alt="">` : `<span class="fic">${Icon("file")}</span><span class="fn">${esc(a.name)}</span>`}
    ${a.state === "up" ? `<span class="pct">${a.pct || 0}%</span>` : ""}<button type="button" class="rm" aria-label="${esc(t("ui.app.removeAtt", { name: a.name }))}">×</button></div>`).join("");

// The phone's way in carries about 9 KB/s (tenthlegion/README.md 4.2.7): big images go down to a size that fits it, with the Mac's own page left alone.
async function shrink(f, a) {
  if (!shrink.force && /^(127\.|localhost)/.test(location.hostname)) return f;
  if (!/^image\/(?!gif|svg)/.test(f.type || "") || f.size <= SHRINK_OVER) return f;
  try {
    const img = await createImageBitmap(f), k = Math.min(1, SHRINK_SIDE / Math.max(img.width, img.height));
    const c = Object.assign(document.createElement("canvas"), { width: Math.round(img.width * k), height: Math.round(img.height * k) });
    const g = c.getContext("2d");
    g.fillStyle = "white";
    g.fillRect(0, 0, c.width, c.height);
    g.drawImage(img, 0, 0, c.width, c.height);
    img.close();
    const b = await new Promise((ok) => c.toBlob(ok, "image/jpeg", SHRINK_Q));
    if (!b || b.size >= f.size) return f;
    a.name = a.name.replace(/\.[^.]*$/, "") + ".jpg";
    return b;
  } catch (e) { return f; }
}

// The page came in through the Funnel relay (server: funnel.route) and the upload tunnel is down: say once that it crawls.
const ROUTE_NOTE = t("ui.app.routeNote");

// Over the Funnel relay, pieces go through the Mac's free upload tunnel when it has one (server: tunnel.py, README 4.2.14).
async function sideDoor() {
  if (S.via !== "funnel") return null;
  if (sideDoor.at && Date.now() - sideDoor.at < DOOR_REFRESH) return sideDoor.got;
  sideDoor.at = Date.now();
  try { const d = await api("/api/chat/upload/route"); sideDoor.got = d.base ? d : null; } catch (e) { sideDoor.got = null; }
  return sideDoor.got;
}

// Sends the file piece by piece: a lost connection costs one piece, and the tray shows how far it got.
async function upload(a, b) {
  Lane.uploading++;
  try { return await uploadPieces(a, b); } finally { Lane.uploading--; }
}
async function uploadPieces(a, b) {
  const id = a.key.replace(/[^0-9a-z]/g, "") + Date.now().toString(36);
  let door = await sideDoor(), doorMiss = 0;
  if (!door && S.via === "funnel" && !S.routeNoted) { S.routeNoted = true; toast(ROUTE_NOTE, false, 7000); }
  for (let at = 0, miss = 0; ;) {
    if (!door) {
      await Lane.clear();
      if (miss) {   // the last piece was cut: it may have landed, only its answer lost; ask before resending it
        const q = new URLSearchParams({ id, at, name: a.name, last: "0", ask: "1" });
        const had = await attempt("/api/chat/upload/chunk?" + q, { method: "POST", body: new ArrayBuffer(0) }, CHUNK_TIMEOUT).catch(() => null);
        if (had && had.r.ok && had.data.files) return had.data.files[0];
        if (had && had.r.ok && Number.isInteger(had.data.size) && had.data.size <= b.size) at = had.data.size;
      }
    }
    const end = Math.min(at + (door ? DOOR_CHUNK : CHUNK), b.size), last = end >= b.size;
    const q = new URLSearchParams({ id, at, name: a.name, last: last ? "1" : "0" });
    // An ArrayBuffer, not a Blob: WebKit hands a Blob body to the iPhone app's tenthlegion:// handler as empty.
    const opt = { method: "POST", body: await b.slice(at, end).arrayBuffer() };
    if (door) { q.set("t", door.token); opt.credentials = "omit"; }
    let got;
    try { got = await attempt((door ? door.base : "") + "/api/chat/upload/chunk?" + q, opt, door ? DOOR_TIMEOUT : CHUNK_TIMEOUT); }
    catch (e) {
      if (door) { if (++doorMiss >= 2) { door = null; sideDoor.at = 0; } continue; }   // the tunnel failed: same piece over Funnel
      if (++miss >= CHUNK_TRIES) throw new Error(t("ui.app.netUnstable"));
      await Lane.nap(Math.min(1500 * miss, 8000));
      continue;
    }
    if (door && got.r.status === 403) { door = null; sideDoor.at = 0; continue; }   // a new tunnel or token since: ask again later
    if (got.r.status === 401) { showLogin(); throw new Error(t("ui.app.signInFirst")); }
    if (got.r.status === 409) { at = got.data.size; continue; }
    if (!got.r.ok) throw new Error(got.data.error || t("ui.app.httpErr", { n: got.r.status }));
    if (last) return got.data.files[0];
    at = end;
    miss = doorMiss = 0;
    const pct = $(`.att[data-k="${a.key}"] .pct`);
    if (pct) pct.textContent = (a.pct = Math.round(at * 100 / b.size)) + "%";
  }
}

// Voice keyboards that commit through the clipboard (WeType) restore the last screenshot after each paste: a pasted file already sent is not attached again.
const SENT_PASTES = "tenthlegion.sentPastes", SENT_PASTES_KEPT = 30;
let sentPastes = [];
try { sentPastes = JSON.parse(localStorage.getItem(SENT_PASTES)) || []; } catch (e) { /* private window: memory only */ }

async function fileKey(f) {
  try { return [...new Uint8Array(await crypto.subtle.digest("SHA-256", await f.arrayBuffer()))].map((x) => x.toString(16).padStart(2, "0")).join(""); }
  catch (e) { return `${f.type}:${f.size}`; }
}

function rememberPastes(atts) {
  const keys = atts.map((a) => a.paste).filter(Boolean);
  if (!keys.length) return;
  sentPastes = sentPastes.filter((k) => !keys.includes(k)).concat(keys).slice(-SENT_PASTES_KEPT);
  try { localStorage.setItem(SENT_PASTES, JSON.stringify(sentPastes)); } catch (e) { /* kept in memory */ }
}

function addFiles(files, pasteKeys = [], owner = draftOwner) {
  const tray = owner === draftOwner ? S.atts : parked(owner).atts;
  for (const [i, f] of files.entries()) {
    if (tray.length >= MAX_ATTS) { toast(t("ui.app.maxAtts", { n: MAX_ATTS }), true); break; }
    if (f.size > MAX_FILE) { toast(t("ui.app.tooBig", { name: f.name || t("ui.app.file") }), true); continue; }
    const img = (f.type || "").startsWith("image/");
    const a = { key: Math.random().toString(36).slice(2), name: f.name || (img ? "image.png" : "file"), state: "up", url: img ? URL.createObjectURL(f) : "", paste: pasteKeys[i] || "" };
    a.file = f;   // kept by the outbox (IndexedDB) while the message waits, so a reload can upload it again
    a.up = shrink(f, a).then((b) => upload(a, b));
    a.done = a.up.then((d) => { a.id = d.id; a.state = "ok"; })
      .catch((e) => { a.state = "err"; toast(t("ui.app.uploadFailed", { msg: e.message }), true, 5000); }).finally(() => { if (S.atts.includes(a)) renderTray(); });
    tray.push(a);
  }
  if (owner === draftOwner) renderTray();
}

// Images pasted or dropped on Today / Week are meant for AI Legion: switch to the chat and attach them there.
function attachHere(files, pasteKeys) {
  if (!files.length) return;
  if (S.page !== "chat") go("chat");
  addFiles(files, pasteKeys);
  $("#say").focus();
}

function dropAtt(key) {
  const a = S.atts.find((x) => x.key === key);
  if (a && a.url) URL.revokeObjectURL(a.url);
  S.atts = S.atts.filter((x) => x.key !== key);
  renderTray();
}

// A chat message goes into the outbox (outbox.js) and shows at once; the button and the box are free for the next one.
function submitDock(e) {
  e.preventDefault();
  if (composing || !sendable()) return;
  const epoch = draftEpoch;
  // A delayed voice submit must never send the next box, even after a round trip.
  if (!Voice.thenSend(() => { if (epoch === draftEpoch) sendBox(); })) sendBox();
}

function sendBox(command) {
  const tap = Date.now();
  const text = $("#say").value.trim(), slash = S.page !== "chat" && (command === true || text.startsWith("/"));   // commands always go to the chat
  const chat = S.page === "chat" || slash, atts = chat ? S.atts.slice() : [];
  if (S.page === "chat" && draftOwner !== Convs.id) return;
  if (!text && !atts.length) return;
  Voice.taken(text);
  if (!chat) return sayTimeline(text);
  S.atts = [];
  setSay("");
  renderTray();
  rememberPastes(atts);
  if (slash) go("chat");
  const start = performance.now(), sample = !replyClock && !S.turn && !Outbox.size && !document.hidden && !text.startsWith("/");
  const sent = Outbox.add(text, atts, tap);
  replyClock = sample ? { start, cid: sent.cid } : null;
  visibleSend(sent, "feedback");
  scrollChat();   // sending is the one moment the page goes to the bottom on its own
}

// The server has a queued message: the placeholder card, and dictation clean-up in its own conversation only.
function landed(r, text, conv, tap) {
  if (conv !== Convs.id) return;
  // iOS dictation can put the words back after the box was cleared; words typed again since the tap are his next draft.
  if (conv === draftOwner && !(S.typedAt > (tap || 0)) && $("#say").value.trim() === text) setSay("");
  if (!S.turn && !text.startsWith("/") && !r.dup) {
    const t = S.turn = newTurn({ pending: true });
    S.turnHeard = Date.now();
    setTimeout(() => { if (S.turn === t) { S.turn = null; renderTurn(); } }, 20000);   // nothing started: drop the placeholder
  }
  if (r.item) onChatItem(r.item);
  else renderChat();
}

// Typed on Today / Week: a Timeline instruction with its own answer; the same words in flight are not posted twice.
async function sayTimeline(text) {
  if (S.saying === text) return;
  S.saying = text;
  setSay("");
  // The same text sent again after a failure keeps its id: if the first try did land, it is not delivered twice.
  const cid = S.unsent && S.unsent.text === text ? S.unsent.cid : Math.random().toString(36).slice(2) + Date.now().toString(36);
  const retry = { timeout: SEND_TIMEOUT, tries: SEND_TRIES, onRetry: (n) => toast(t("ui.app.resending", { n: n + 1 })) };
  try {
    const r = await api("/api/timeline/say", { text, cid, date: S.day || sgtNow().date }, retry);
    S.unsent = null;
    if (draftBox(null).value.trim() === text) setSay("", null);
    if (r.dup) refreshWeek();
    else if (r.via === "direct") { S.week = r.week; toast(confirmText(r.action, r.args, r.lines)); renderAll(); }
    else toast(t("ui.app.handedOver"));
  } catch (err) {
    toast(err.message, true, 5000);
    // Phone-only failures (e.g. a stack overflow) are invisible on the Mac: send the stack to the server log.
    if (!(new RegExp(t("ui.pat.netError")).test(err.message || "") || err.message === t("ui.app.netUnstable"))) fetch("/api/client/metrics", { method: "POST", headers: { "Content-Type": "application/json" },   // i18n: data match on the error text
      body: JSON.stringify({ send_error: String(err.message), stack: String(err.stack || "").slice(0, 600), chat: S.chat.length, page: S.page, turn: !!S.turn }) }).catch(() => {});
    S.unsent = { text, cid };
    if (!draftBox(null).value.trim()) setSay(text, null);
  } finally { S.saying = null; }
}

function wireChat() {
  if (typeof ResizeObserver === "function") new ResizeObserver(composeX).observe($("#dock"));   // the agent panel opening / closing 
  const say = $("#say");
  $("#dock").onsubmit = submitDock;
  say.addEventListener("compositionstart", () => { composing = true; });
  say.addEventListener("compositionend", () => { composing = false; });
  say.addEventListener("blur", () => { composing = false; });   // an engine that misses compositionend never locks the send button
  say.addEventListener("keydown", () => { S.typedAt = Date.now(); }, true);
  say.addEventListener("input", fitSay);
  say.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); $("#dock").requestSubmit(); }
  });
  // Screenshots copied with ctrl-shift-cmd-4 are clipboard images, not files: read them from items, anywhere on the page.
  document.addEventListener("paste", async (e) => {
    const cd = e.clipboardData;
    const files = cd ? [...cd.items].filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean) : [];
    if (!files.length || !$("#sheet").hidden || $("#app").hidden) return;
    if (!cd.getData("text/plain")) e.preventDefault();
    const owner = Convs.id, epoch = draftEpoch;
    const keys = await Promise.all(files.map(fileKey)), fresh = files.map((f, i) => [f, keys[i]]).filter(([, k]) => !sentPastes.includes(k));
    if (fresh.length < files.length) toast(t("ui.app.pasteDup"), false, 5000);
    if (epoch !== draftEpoch) return addFiles(fresh.map(([f]) => f), fresh.map(([, k]) => k), owner);
    attachHere(fresh.map(([f]) => f), fresh.map(([, k]) => k));
  });
  $("#btn-attach").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file-pick").click(); } };
  let pickerOwner;
  $("#file-pick").onclick = () => { pickerOwner = draftOwner; };
  $("#file-pick").onchange = (e) => { addFiles([...e.target.files], [], pickerOwner); pickerOwner = undefined; e.target.value = ""; };
  $("#att-tray").onclick = (e) => { const b = e.target.closest(".rm"); if (b) dropAtt(b.parentElement.dataset.k); };
  const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  document.addEventListener("dragover", (e) => { if (!hasFiles(e)) return; e.preventDefault(); $("#drop-veil").hidden = false; });
  document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) $("#drop-veil").hidden = true; });
  document.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    $("#drop-veil").hidden = true;
    attachHere([...e.dataTransfer.files]);
  });
  $("#chat").addEventListener("toggle", (e) => {
    const d = e.target.closest && e.target.closest("details.trace");
    if (d) d.open ? S.openTraces.add(d.dataset.id) : S.openTraces.delete(d.dataset.id);
  }, true);
  $("#chat").addEventListener("click", (e) => {
    const ob = e.target.closest(".ob-st.err");
    if (ob) { Outbox.retry(ob.dataset.ob); return; }
    const tab = e.target.closest("#turn .mtab");
    if (tab) { readerToggles(); S.mindTab = tab.dataset.chain; S.mindOpen = true; renderTurn(); return; }
    const st = e.target.closest(".trace .st.think, .trace .st.text, #turn .st.think, #turn .st.text");
    if (st) { if (Trace.foldable(st, e.target)) { readerToggles(); Trace.toggle(st); } return; }
    const cp = e.target.closest(".act-copy");
    if (cp) { copyReply(cp); return; }
    if (e.target.closest("summary")) { readerToggles(); unfoldSoon(); }
    const img = e.target.closest(".atts img, .rich-img img, .rich-zoom");
    if (img) Lightbox.openFrom(img);
  });
  Lightbox.init();
  Live.every((now) => {
    if (S.page !== "chat") return;
    const el = S.turn && $("#turn [data-el]");
    // Written only when the text changes: each write is a #chat mutation laidOut reacts to (2026-12-14 lag).
    const put = (x, t) => { if (x.textContent !== t) x.textContent = t; };
    if (el) put(el, dur(Live.secs(S.turn.started - S.turn.skew, 1, now)));
    tickClocks($("#chat"), now, put);
  });
  // A block scrolled into reach shows its clocks right away, not up to a second later.
  document.addEventListener("contentvisibilityautostatechange", (e) => {
    if (!e.skipped && e.target.parentElement === $("#chat")) tickClocks(e.target, Date.now() / 1000, (x, t) => { if (x.textContent !== t) x.textContent = t; });
  }, true);
  new ResizeObserver(fitSay).observe($("#dock"));
  laidOut.observe($("#chat"), { childList: true, subtree: true, characterData: true });
  wireChatScroll();
  Edges.page();
  // Late images, a block's first layout, a reply laid out smaller than its card: a follower follows, a reader keeps his line
  // (WebKit does not anchor the body scroller, measured 11/25). The page's own height counts too: an iPhone's safe areas land after
  // the first layout, a phone turns, a window is resized, and the last reply then stood under the composer (12/17).
  const keep = () => {
    if (S.page !== "chat" || S.touching) return;
    if (S.stick) scrollChat();
    else if (S.held) {
      const b = document.body, at = b.scrollTop - S.heldAt;
      if (Math.abs(at) < 1 || (at < 0 && b.scrollHeight - b.scrollTop - b.clientHeight < 1)) holdChat(S.held); else retake();
    }
  };
  new ResizeObserver(keep).observe($("#chat"));
  const frame = new ResizeObserver(() => requestAnimationFrame(keep));
  frame.observe(document.body); frame.observe($("#app > .top"), { box: "border-box" });
  Voice.wire();
  Call.wire();
  Incognito.wire();
  Named.wire();
  VoiceLog.wire();
}

// ---------------------------------------------------------------- live updates

// A silently dead stream never fires onerror, so replies would stop arriving: the server pings every 20 s, a gap means reconnect.
// Back from the background (iOS suspends the app and drops its sockets) the stream is reopened at once and the chat caught up.
function watchEvents() {
  beginFront();
  const stale = () => { if (!document.hidden && S.es && Date.now() - S.sseAt > SSE_STALE) { streamMetric("down"); connectEvents(); } };
  setInterval(stale, 5000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { streamMetric("background"); S.hiddenAt = Date.now(); return; }
    beginFront();
    S.backAt = Date.now();
    S.uiOff = false; Fresh.again();
    if (S.hiddenAt && Date.now() - S.hiddenAt > SSE_SLEPT) connectEvents(); else stale();
    catchUp();
    Lane.wake();   // an upload asleep in its backoff goes on, after the catch-up (Lane.clear)
  });
  addEventListener("pageshow", () => catchUp());
  addEventListener("online", () => catchUp());
  setInterval(() => {   // the stream is only a fast path: without it the chat is still polled, quickly while a reply is due
    if (document.hidden || sseLive()) return;
    const due = S.turn || (S.chat.length && S.chat[S.chat.length - 1].role === "user");
    if (Date.now() - (S.syncAt || 0) >= (due ? SYNC_DUE : SYNC_IDLE)) catchUp();
  }, 500);
}

const SSE_SLEPT = 3000, SSE_LIVE = 25000, SYNC_DUE = 2500, SYNC_IDLE = 10000, SYNC_WAIT = 12000;
const sseLive = () => !!S.es && S.es.readyState === 1 && Date.now() - S.sseAt < SSE_LIVE;
const chatConv = () => (typeof Convs !== "undefined" ? Convs.id : "home");   // the conversation on screen (convs.js)

// One "what came after" question. Back from the background the first one often leaves on a socket the phone has already
// lost, and the page sat out its whole timeout: unanswered after 2 s it is asked once more, the first
// answer wins and the other is dropped. The opening sync and the catch-ups share the one in flight: two of them, each
// asking three times, filled a slow link with six copies of one answer, none of which ever arrived whole.
const SYNC_HEDGE = 2000;
let asking = null;
function askAfter(conv, id) {
  const key = `${conv} ${id}`;
  if (asking && asking.key === key) return asking.answer;
  const stops = [];
  let done = false;
  const ask = () => {
    const c = new AbortController();
    stops.push(c);
    const t0 = performance.now(), asked = Date.now(), won = stops.length;   // won: 1 = the first ask, 2 = the one sent again after SYNC_HEDGE
    return Lane.hold(api(`/api/chat?conv=${encodeURIComponent(conv)}&after=${encodeURIComponent(id)}` + (lite() && `&limit=${CHAT_FIRST}${lite()}`), undefined, { timeout: SYNC_WAIT, tries: 1, signal: c.signal }))
      .then((r) => Object.assign(r, { net: Math.round(performance.now() - t0), asked, won }));
  };
  const again = async () => { await sleep(SYNC_HEDGE); if (done) throw new Error("answered"); return ask(); };
  const mine = { key };
  mine.answer = Promise.any([ask(), again()]).catch((e) => { throw (e.errors && e.errors[0]) || e; })
    .finally(() => { done = true; stops.forEach((c) => c.abort()); if (asking === mine) asking = null; });
  asking = mine;
  return mine.answer;
}

// One answer to askAfter taken in, once however many asked for it (the opening sync and a catch-up share one); the number of
// messages it added. A phone gets the newest first: the ones between them and what the device held follow in fillGap.
function takeAfter(r, last) {
  if (r.added != null) return r.added;
  const t0 = performance.now(), before = S.chat.length;
  for (const [id, j] of Object.entries(r.jobs || {})) S.jobs[id] = Trace.norm(j, j.tail && S.jobs[id]);
  // Another backlog while one is still being filled: one hole again, from the first one's start to this one's end.
  if (r.more && r.items.length) S.gap = { after: S.gap ? S.gap.after : last.id, before: r.items[0].id, left: (r.left || 0) + (S.gap ? S.gap.left + before : 0) };
  onChatItems(r.items);
  r.drawn = Math.round(performance.now() - t0);
  S.took = { net: r.net, draw: r.drawn, won: r.won };
  S.fetched = (S.fetched || 0) + r.items.length;   // with fillGap: how many of the newest came from the server in a row
  return (r.added = S.chat.length - before);
}

// The backlog behind the newest messages, newest page first, each put in its place under a reader who does not move; sending
// and scrolling go on meanwhile. Cut off half way it goes on at the next catch-up. The page's own history load comes after.
let filling = null;
function fillGap() {
  if (filling) return filling;
  const conv = chatConv(), t0 = performance.now(), g = S.gap, seen = { n: 0, pages: 0, drawn: 0 };
  if (!g) return Promise.resolve();
  const hole = () => S.gap === g && conv === chatConv();
  const run = async () => {
    if (g.left > GAP_MAX) {
      const at = S.chat.findIndex((m) => m.id === g.before);
      if (at > 0) S.chat.splice(0, at);
      S.gap = null;
      renderChat();
      return loadChat(0, CHAT_ALL);
    }
    const page = (before) => api(`/api/chat?conv=${encodeURIComponent(conv)}&after=${encodeURIComponent(g.after)}&before=${encodeURIComponent(before)}&limit=${CHAT_STEP}${lite()}`);
    let next = page(g.before);
    while (hole()) {
      const r = await next;
      if (hole() && r.after && r.more && r.items.length) (next = page(r.items[0].id)).catch(() => {});   // on its way while this one is drawn
      const at = S.chat.findIndex((m) => m.id === g.before);
      if (!hole()) return;
      if (!r.after || at < 0) { S.gap = null; return loadChat(0, CHAT_ALL); }
      const t = performance.now(), inPage = new Set(r.items.map((m) => m.id)), held = new Map(S.chat.map((m) => [m.id, m]));
      for (const [id, j] of Object.entries(r.jobs || {})) S.jobs[id] = Trace.norm(j, j.tail && S.jobs[id]);
      const rest = (list) => list.filter((m) => !inPage.has(m.id));
      S.chat = [...rest(S.chat.slice(0, at)), ...r.items.map((m) => Trace.kept(m, held.get(m.id))), ...rest(S.chat.slice(at))];
      if (r.items.length) g.before = r.items[0].id;
      if (!r.more || !r.items.length) S.gap = null;
      if (S.page === "chat") { renderChat(); followChat(); } else prerenderChat();
      S.fetched = (S.fetched || 0) + r.items.length;
      seen.n += r.items.length; seen.pages++; seen.drawn += performance.now() - t;
    }
    report({ kind: "chat-filled", ms: Math.round(performance.now() - t0), added: seen.n, pages: seen.pages, draw: Math.round(seen.drawn) });
  };
  return (filling = run().finally(() => { filling = null; }).then(() => (S.gap && S.gap !== g && conv === chatConv() ? fillGap() : undefined)));
}

// Catch-up by sequence: the server's log decides what is in the
// chat; GET /api/chat?after=<newest id here> returns only what came after it (a few hundred bytes), so whatever the event
// stream missed while the app slept, the network switched or the stream was down lands within one round trip. One call at a
// time; a request made meanwhile runs once more after it. A log that no longer holds that id answers a fresh page instead.
function catchUp() {
  if (S.syncing && Date.now() - S.syncAt < SYNC_DUE) { S.syncAgain = true; return S.syncing; }   // one stuck on a socket the phone's sleep killed is not waited for
  const conv = chatConv(), last = S.synced === conv && [...S.chat].reverse().find((m) => m.id);
  if (!last) return Promise.resolve();
  S.syncAt = Date.now();
  const run = S.syncing = (async () => {
    const r = await askAfter(conv, last.id);
    if (conv !== chatConv() || (r.conv && r.conv !== conv)) return;
    if (!r.after) return loadChat(CHAT_FIRST);
    takeAfter(r, last);
    if (S.gap) fillGap().catch(() => {});
    else if (r.more) loadChat(0, CHAT_ALL).catch(() => {});
    // The answer's turn state stands unless the stream told something after it was asked: a stream that reopens never
    // replays the end it missed while the app slept.
    if (!sseLive() || (S.turnHeard || 0) <= r.asked) { syncTurn(r); renderTurn(); }
    if (!sseLive() && Date.now() - Jobs.at > SYNC_IDLE) askPanel();   // no stream to push the agents either
  })().catch(() => { S.syncAt = Date.now() - SYNC_IDLE; }).finally(() => {   // failed (socket being swapped): again on the next tick
    if (S.syncing !== run) return;
    S.syncing = null;
    if (S.syncAgain) { S.syncAgain = false; catchUp(); }
  });
  return S.syncing;
}

// The live card from the server's own state: none there ends ours (a sent message's placeholder keeps its own 20 s), another
// turn there replaces a stale one, the same turn keeps what this page streamed.
function syncTurn(r) {
  const t = S.turn;
  if (r.turn) {
    if (!t || t.pending || t.ending || Math.abs(t.started - r.turn.started) > 1) { S.turn = newTurn(r.turn); Typer.shown.clear(); }
  } else if (t && !t.ending && !t.pending && !r.pending) S.turn = null;
}

function connectEvents() {
  if (S.es) S.es.close(); else watchEvents();
  if (Jobs.at) Jobs.lose(S.heardAt);   // until this stream brings the agents: one that hangs never reports an error
  const es = S.es = new EventSource("/api/events?d=1");
  S.sseAt = Date.now();
  $("#live").classList.remove("on");
  es.onopen = () => {
    if (es !== S.es) return;
    streamMetric("open");
    S.sseAt = Date.now();
    Reach.fine();
    $("#live").classList.add("on");
    if (S.sseOpened) { catchUp(); refreshWeek(); }   // reconnected: what the chat and Timeline missed meanwhile
    S.sseOpened = true;
    const seen = Jobs.at;   // the server sends the agents on every open; a stream that did not is made up for
    setTimeout(() => { if (S.es === es && Jobs.at === seen) askPanel(); }, PANEL_DUE);
  };
  es.onerror = () => { if (es !== S.es) return; streamMetric("down"); $("#live").classList.remove("on"); Jobs.lose(S.heardAt); Reach.trouble(); if (Date.now() - (S.syncAt || 0) > SYNC_DUE) catchUp(); };
  es.onmessage = async (e) => {
    if (es !== S.es) return;
    S.sseAt = S.heardAt = Date.now();
    Reach.fine();
    const ev = JSON.parse(e.data);
    // Another conversation's message or live card: only its row in Recents changes (unread dot), never this chat (convs.js).
    if ((ev.type === "chat" || ev.type === "turn") && (ev.conv || "home") !== Convs.id) {
      if (ev.type === "chat" && ev.item && ev.item.role !== "user") Convs.mark(ev.conv || "home");
      return;
    }
    if (ev.type === "convs") Convs.refresh();
    else if (ev.type === "chat") onChatItem(ev.item);
    else if (ev.type === "turn") onTurn(ev);
    else if (ev.type === "job") onJob(ev);
    else if (ev.type === "jobs") {
      const rows = ev.items || Jobs.patched(ev);
      if (rows) onPanel(rows);
      if (rows && !ev.items && rows.length < (ev.order || []).length) askPanel();   // an older answer had replaced the list: agents this page never got are fetched, not left out
    }
    else if (ev.type === "timeline") { refreshWeek(); Modules.timeline(); }
    else if (ev.type === "heartbeat") Heartbeat.onNew();
    else if (ev.type === "ui") { streamMetric("beat"); onUi(ev.v); onLang(ev.lang); Modules.stamp(ev.mods); }
  };
}

// The server's front-end files changed since this page loaded: reload only when it cannot move anything he is looking at
// (nothing open or half-typed, no input for UI_IDLE, another page at its top with nothing unfolded there), checked again
// every few seconds. Coming back to the app counts as idle until he touches it. Opened traces come back after the reload. A chat scrolled up reloads too (the user a reader
// who never went back to the bottom never got the new page) unless a step is unfolded in it; placeBack then puts the
// message he was on back at the same height.
const UI_IDLE = 20000;
function onUi(v) {
  if (S.uiOff) return;
  if (!S.ui) return firstUi(v);
  if (v === S.ui || S.uiTimer) return;
  S.ui = v;
  swapPage();
}

// The interface language was changed on another device or in setup: this page follows the same way, once per switch.
function onLang(lang) {
  if (!lang || lang === I18N.lang) return;
  try { if (sessionStorage.getItem("jv-lang-swap") === lang) return; sessionStorage.setItem("jv-lang-swap", lang); } catch { return; }
  swapPage();
}

function swapPage() {
  if (S.uiTimer) return;
  S.uiTimer = setInterval(reloadIfIdle, 3000);
  reloadIfIdle();
}

// The first version the Mac names says nothing about this page: the iPhone app may have opened its old copy (fresh.js).
function firstUi(v) {
  if (S.uiAsk) return;
  S.uiAsk = Fresh.old(v).then((old) => { S.ui = v; if (old) swapPage(); }, () => {}).finally(() => { S.uiAsk = null; });   // not answered: asked again on the next ping
}

// Words or files not sent yet, in any conversation or an open incognito room: page memory only, gone with the page.
const pageUnsent = () => !!($("#say").value.trim() || S.atts.length || composing || [...drafts.values()].some((d) => d.value || d.atts.length) || Voice.active() || Incognito.active());

// TenthLegion.app is restarted by an update only while its box carries this class (web/release/autoupdate.py `unsent`, read by tools/wincap.swift).
if (window.tenthlegionShell === "mac") setInterval(() => $("#say").classList.toggle("all-sent", !pageUnsent()), 2000);

// Nothing on screen would be lost or interrupted by a fresh page (also asked by TenthLegion.app, macapp/StoreTrim.swift).
function pageIdle() {
  const page = $("#page-" + S.page), still = Date.now() - (S.inputAt || 0) > UI_IDLE || (S.inputAt || 0) < (S.backAt || 0);   // or untouched since he came back
  const atEnd = S.stick && nearBottom();
  const placed = S.page === "chat" ? atEnd || !$("#chat .st.full") : document.body.scrollTop < 8 && !(page && page.querySelector("details[open]"));
  if (!still || !placed || !$("#sheet").hidden || !$("#lightbox").hidden || Rich.viewing() || Rich.playing() || pageUnsent() || VoiceLog.active()) return false;
  return true;
}

function reloadIfIdle() {
  if (!pageIdle()) return;
  const atEnd = S.stick && nearBottom();
  if (!Fresh.ready()) {   // the app still holds the old copy; given up for now: asked anew when he comes back
    if (Fresh.spent()) { clearInterval(S.uiTimer); S.uiTimer = 0; S.ui = null; S.uiOff = true; }
    return;
  }
  try {
    sessionStorage.setItem("jv-open-traces", JSON.stringify([...S.openTraces]));
    sessionStorage.setItem("jv-reloaded", "1");   // the next cold open is this automatic reload, not one he made
    const line = $(".top").getBoundingClientRect().bottom;
    const on = S.page === "chat" && !atEnd && [...$$("#chat > [data-mid]")].find((m) => m.getBoundingClientRect().bottom > line);
    if (on) sessionStorage.setItem("jv-chat-place", JSON.stringify({ mid: on.dataset.mid, y: on.getBoundingClientRect().top }));
  } catch { /* private storage: reload anyway */ }
  clearInterval(S.uiTimer);   // once: no tick may run again on a page being torn down (its globals go first)
  location.reload();
}

// After such a reload: the message he was reading back at the height it had, following off. False while it is not loaded.
function placeBack(at) {
  const el = at && $(`#chat > [data-mid="${CSS.escape(at.mid)}"]`);
  if (!el) return false;
  S.placed = at;
  S.stick = false;
  el.style.contentVisibility = "visible";   // its real height, not the 96 px placeholder it has while off screen
  document.body.scrollTop += el.getBoundingClientRect().top - at.y;
  S.chatTop = document.body.scrollTop;
  retake();
  renderJump();
  return true;
}

function restoreOpenTraces() {
  try {
    (JSON.parse(sessionStorage.getItem("jv-open-traces") || "[]") || []).forEach((id) => S.openTraces.add(id));
    sessionStorage.removeItem("jv-open-traces");
  } catch { /* private storage */ }
}

async function refreshWeek() {
  try { await loadWeek(S.weekDate); renderAll(); } catch (e) { /* offline moment; next event retries */ }
}

function renderAll() {
  if (S.page === "today") renderToday();
  if (S.page === "week") renderWeek();
}

// ---------------------------------------------------------------- wiring

function wire() {
  $("#btn-login").onclick = login;
  $("#btn-enroll").onclick = enroll;
  TabBar.init(go);
  $("#btn-add").onclick = addSheet;
  $("#btn-back-today").onclick = async () => { S.day = null; await loadWeek(); renderToday(); };
  $("#sheet").onclick = (e) => { if (e.target.id === "sheet") closeSheet(); };
  $("#sheet-x").onclick = closeSheet;
  // Esc closes the topmost overlay: the image viewer, then a sheet.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (!$("#lightbox").hidden) closeLightbox();
    else if (!$("#sheet").hidden) closeSheet();
  });
  $("#rows").onclick = (e) => {
    const b = e.target.closest("button[data-a]"), li = e.target.closest(".row");
    if (!b || !li) return;
    const r = todayView().rows.find((x) => x.idx === +li.dataset.idx);
    if (b.dataset.a === "more") return moreSheet(r);
    act(b.dataset.a, { name: r.name });
  };
  $("#week").onclick = async (e) => {
    const c = e.target.closest(".wday");
    if (!c) return;
    S.day = c.dataset.date === sgtNow().date ? null : c.dataset.date; go("today");
  };
  $("#wk-prev").onclick = () => shiftWeek(-1);
  $("#wk-next").onclick = () => shiftWeek(1);
  $("#mem-all").onchange = renderPrefs;
  $("#pref-add").onclick = () => {
    const rule = $("#pref-rule").value.trim();
    if (!rule) return;
    const scopes = $$("#pref-scopes input:checked").map((i) => i.value);
    prefOp({ op: "add", category: $("#pref-cat").value, rule, scopes }, t("ui.app.remembered")).then(() => ($("#pref-rule").value = ""));
  };
  $("#mem").onclick = (e) => {
    const b = e.target.closest("button[data-p]"), card = e.target.closest(".pref");
    if (!b || !card) return;
    const x = S.prefs.items.find((i) => i.id === card.dataset.id);
    if (b.dataset.p === "retire") {
      sheet(`<h3>${t("ui.app.retireQ", { id: x.id })}</h3><p>${esc(x.rule)}</p><input id="s-r" placeholder="${t("ui.app.reasonPh")}"><div class="two"><button class="btn danger" id="s-ok">${t("ui.app.retire")}</button><button class="btn ghost" id="s-x">${t("ui.app.cancel")}</button></div>`, (el) => {
        $("#s-ok", el).onclick = () => { closeSheet(); prefOp({ op: "retire", id: x.id, reason: $("#s-r").value }, t("ui.app.retiredId", { id: x.id })); };
        $("#s-x", el).onclick = closeSheet;
      });
    } else {
      sheet(`<h3>${t("ui.app.rewriteId", { id: x.id })}</h3><textarea id="s-rule" rows="4">${esc(x.rule)}</textarea><div class="two"><button class="btn primary" id="s-ok">${t("ui.app.save")}</button><button class="btn ghost" id="s-x">${t("ui.app.cancel")}</button></div>`, (el) => {
        $("#s-ok", el).onclick = () => { closeSheet(); prefOp({ op: "edit", id: x.id, rule: $("#s-rule").value.trim() }, t("ui.app.updatedId", { id: x.id })); };
        $("#s-x", el).onclick = closeSheet;
      });
    }
  };
  wireChat();
  Convs.init({ hasDraft, switched: switchConv, jump: jumpToMessage, buzz: (k) => typeof Phone !== "undefined" && Phone.buzz(k) });
  Jobs.wire();
  let shownDate = sgtNow().date;
  setInterval(() => {
    tickClock();
    const now = sgtNow();
    // Local midnight: drop a pinned day and refetch, so a page left open overnight lands on the new today.
    if (now.date !== shownDate) { shownDate = now.date; S.day = S.weekDate = null; refreshWeek(); return; }
    if (S.page === "today" && now.s === 0) renderToday();   // minute boundary: needle, elapsed, now-line
  }, 1000);
}

// The first history load is retried until it lands: a lost answer (roaming link, relay hop, service restart) must never
// leave the chat empty for good; only a login page stops it.
// With the device's store painted (chatcache.js) it only asks for what came after the store's newest message, appended in
// place, never a whole replace.
async function firstLoad() {
  let kind = "cold";
  try { if (sessionStorage.getItem("jv-reloaded")) kind = "reload"; sessionStorage.removeItem("jv-reloaded"); } catch { /* private storage */ }
  const t0 = performance.now(), stored = S.synced === chatConv() && S.chat.some((m) => m.id);
  if (stored) askPanel();   // the after= answer carries no panel; asked beside it, not once it is in (43 s on 12/15)
  for (let n = 1; ; n++) {
    try {
      const got = stored ? await syncFromStore() : null;
      if (got === null) await loadChat(CHAT_FIRST);
      return openMetric(kind, stored ? (got === null ? "store-reset" : "store") : "server", t0, got ? got.added : 0, { at: Math.round(performance.now()), tries: n, ...(got && { net: got.net, draw: got.draw }) });
    } catch (e) { if (!$("#login").hidden) throw e; await sleep(Math.min(1000 * n, 5000)); }
  }
}

// One catch-up from the store's newest message; the number of messages it added, or null when the server no longer holds
// that message (the caller loads the newest page then).
// Asked beside the sign-in check, not after it: one trip across the relay less until the newest message is up.
let early = null;
function askEarly() {
  const last = [...S.chat].reverse().find((m) => m.id);
  if (!last) return;
  early = { key: `${chatConv()} ${last.id}`, answer: askAfter(chatConv(), last.id) };
  early.answer.catch(() => {});
}
async function syncFromStore() {
  const conv = chatConv(), last = [...S.chat].reverse().find((m) => m.id), e = early;
  early = null;
  const r = await (e && e.key === `${conv} ${last.id}` ? e.answer.catch(() => askAfter(conv, last.id)) : askAfter(conv, last.id));
  if (conv !== chatConv() || (r.conv && r.conv !== conv)) return { added: 0 };
  if (!r.after) return null;
  const added = takeAfter(r, last);
  S.turn = r.turn ? newTurn(r.turn) : r.pending ? newTurn({ pending: true }) : null;
  ChatCache.fresh();
  renderTurn();
  return { added, net: r.net, draw: r.drawn };
}

// The longest time since the last report in which the page could not react (a busy main thread), measured for a minute after
// a start or a return to the front. A page in the background is frozen, not busy: that time never counts.
const Stall = (() => {
  let worst = 0, last = 0, timer = 0, end = 0;
  const tick = () => { if (!last) return; const n = performance.now(); worst = Math.max(worst, n - last - 100); last = n; };
  const stop = () => { clearInterval(timer); clearTimeout(end); last = 0; };
  const watch = () => { stop(); worst = 0; last = performance.now(); timer = setInterval(tick, 100); end = setTimeout(stop, 60000); };
  document.addEventListener("visibilitychange", () => (document.hidden ? stop() : watch()));
  return { watch, stop, take: () => { tick(); const w = Math.round(Math.max(0, worst)); worst = 0; return w; } };
})();
// Sample a painted frame. Never credit a hidden tab, offscreen bubble or a pending item as a delivered update.
function visibleSend(e, stage) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (document.hidden || S.page !== "chat") return;
    const bubble = document.querySelector('#chat [data-cid="' + CSS.escape(e.cid) + '"]');
    if (!bubble || (stage === "updated" && bubble.dataset.mid.startsWith("ob-"))) return;
    const box = bubble.getBoundingClientRect(), view = $("#chat").getBoundingClientRect();
    if (box.width && box.height && box.bottom > Math.max(0, view.top) && box.top < Math.min(innerHeight, view.bottom))
      report({ kind: stage, cid: e.cid, tap: e.t, ms: Date.now() - e.t });
  }));
}

let frontId = "", frontAt = 0, lastBeat = 0, broken = false;
function streamMetric(event) {
  if (!frontId || document.hidden && event !== "background") return;
  const now = Date.now(), gap = now - lastBeat;
  if (event === "down" && broken) return;
  if (event === "down") broken = true;
  if (event === "open" || event === "beat") {
    if (broken) event = "reconnect";
    broken = false;
    lastBeat = now;
  }
  report({ kind: "stream", event, gap, elapsed: now - frontAt });
  if (event === "background") frontId = "";
}
function beginFront() {
  if (document.hidden || frontId) return;
  frontId = Math.random().toString(36).slice(2) + Date.now().toString(36);
  lastBeat = frontAt = Date.now();
  broken = false;
  streamMetric("front");
}
// A disconnect can also lose its diagnostic. Replay bounded metadata on the next healthy request.
const missedMetrics = [], streamReports = [];
let sendingStreamReport = false;
async function postMetric(payload, retry) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    if (navigator.onLine === false) throw new Error("offline");
    const r = await fetch("/api/client/metrics", { method: "POST", keepalive: true, credentials: "same-origin",
      signal: controller.signal, headers: { "Content-Type": "application/json" }, body: payload });
    if (!r.ok) throw new Error("metrics");
    if (!retry && missedMetrics.length) postMetric(missedMetrics.shift(), true);
  } catch {
    if (missedMetrics.length < 24) missedMetrics.push(payload);
  } finally { clearTimeout(timer); }
}
// Leave connection slots available for the chat POST and catch-up when foreground events arrive together.
async function drainStreamReports() {
  if (sendingStreamReport) return;
  sendingStreamReport = true;
  try {
    while (streamReports.length) await postMetric(streamReports.shift(), false);
  } finally { sendingStreamReport = false; }
}
function report(body) {
  const payload = JSON.stringify({ dev: /iPhone/.test(navigator.userAgent) ? "iPhone" : "Mac", sid: frontId,
    stall: body.kind === "stream" ? 0 : Stall.take(), ...body });
  if (body.kind !== "stream") return postMetric(payload, false);
  if (streamReports.length < 24) streamReports.push(payload);
  drainStreamReports();
}

// Open / foreground -> newest message on screen, in ms, one line in tenthlegion.log per open (real-device proof, read passively).
// at: ms since the page began; net: from asking to the whole answer; won: 1 the first ask, 2 the one sent again 2 s later;
// draw: putting it on screen; stall: see Stall; away: ms out of sight; up: a picture was going up. Slow link or slow page is read off them.
function openMetric(kind, via, t0, added, parts) {
  const body = { kind: "chat-open", open: kind, via, ms: Math.round(performance.now() - t0), added, n: S.chat.length,
    shown: kind !== "foreground" ? (S.shownAt ? Math.round(S.shownAt) : null) : 0, ...parts };   // the stored chat is already up when returning
  report(body);
}
function watchForeground() {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { S.awayAt = performance.now(); return; }
    const t0 = performance.now(), before = S.chat.length, away = S.awayAt ? Math.round(t0 - S.awayAt) : null;
    S.took = null;
    setTimeout(() => Promise.resolve(S.syncing).then(() => openMetric("foreground", "sync", t0, S.chat.length - before,
      { at: Math.round(t0), away, up: Lane.uploading, ...(S.took || {}) })), 0);
  });
}

// The send button works from the moment the stored chat is up: it used to be wired only after the sign-in check had crossed
// the relay, and a message sent before that threw and was never shown (found 2026-12-17 in the cold-start benchmark).
let sendWired = false;
function wireSend() {
  if (sendWired) return;
  sendWired = true;
  // Messages queued while offline or before a reload go out first, in order (outbox.js).
  // A queued bubble is stamped on the record clock (js/clock.js), as the server stamps chat.jsonl.
  // The Mac out of reach (its own network down): a banner says so on this device; back, the queue goes at once (reach.js).
  Reach.init({ queued: () => Outbox.size, waiting: () => Outbox.waiting(), post: (p, b) => api(p, b),
    back: () => { Outbox.nudge(); connectEvents(); } });
  // a message going out is waited on: an upload holds its next piece until it is answered (Lane)
  Outbox.init({ attempt: (p, o, ms) => Lane.hold(attempt(p, o, ms)), upload, login: showLogin, landed, now: () => Clock.now(),
    confirm: (e, via) => {
      report({ kind: "confirmed", cid: e.cid, via, ms: Date.now() - e.t });
      visibleSend(e, "updated");
    },
    sent: (b) => report({ kind: "send", ...b }),
    // a send with no answer: the Mac may already have it (its answer was lost), the catch-up shows that and clears the "!"
    netFail: () => { Reach.trouble(); catchUp(); }, netOk: Reach.fine,
    paint: () => { Reach.paint(); if (S.page !== "chat") return prerenderChat(); renderChat(); followChat(); } });
}

async function start() {
  Stall.watch();
  $("#login").hidden = true; $("#app").hidden = false;
  restoreOpenTraces();
  Fresh.report();
  for (const t of ["pointerdown", "keydown", "wheel", "touchstart"]) addEventListener(t, () => (S.inputAt = Date.now()), { passive: true, capture: true });
  wireSend();
  Outbox.nudge();   // messages kept from before go out first; signed in anew, they go now
  Convs.refresh().catch(() => {});
  // Nothing waits for anything: the input box works while the week and the history are still on their way over a slow path.
  ChatCache.restore();
  connectEvents();
  go((location.hash || "").slice(1) || Phone.home());   // the phone form opens on the chat, as ChatGPT / Grok do
  let back = null;
  try { back = JSON.parse(sessionStorage.getItem("jv-chat-place") || "null"); sessionStorage.removeItem("jv-chat-place"); } catch { /* private storage */ }
  watchForeground();
  firstLoad().then(() => {
    if (S.page !== "chat") back = null;
    else if (placeBack(back)) back = null;
    else if (!back) scrollChat();
    return fillGap().then(() => (S.gap || (S.fetched || 0) < CHAT_WHOLE ? loadChat(0, CHAT_ALL) : null)).finally(() => { S.caught = true; });   // a backlog of a whole page is that page
  }).then(() => { ChatCache.ahead(); if (back && S.page === "chat" && !placeBack(back)) scrollChat(); }).catch(() => {});
  try {
    await loadWeek();
    renderAll();
  } catch (e) { if ($("#login").hidden && !e.empty) toast(e.message, true); }
}

// Another conversation opened (convs.js): its cached list shows at once, then its history; nothing of the last one stays.
function switchConv() {
  replyClock = null;
  selectDraft(Convs.id);
  ChatCache.drop();
  S.chat = []; S.gap = null; S.fetched = 0; S.turn = null; S.unseen = 0; S.stick = true;
  S.chatParts = null;   // nothing of the other chat stays: swapped whole, not measured and matched block by block
  Typer.shown.clear(); Typer.waits = [];
  ChatCache.restore();
  if (S.page !== "chat") go("chat"); else { renderChat(); scrollChat(); }
  S.convLoad = loadChat(CHAT_FIRST).then(() => { scrollChat(); return loadChat(0, CHAT_ALL); }).catch((e) => toast(e.message, true));
  return S.convLoad;
}

// A search hit (convs.js): the chat opens on that message once its history is in.
async function jumpToMessage(conv, id) {
  if (conv !== Convs.id) return;
  if (S.page !== "chat") go("chat");
  await (S.convLoad || Promise.resolve());
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const el = document.querySelector(`#chat [data-mid="${CSS.escape(id)}"]`);
    if (!el) return toast(t("ui.app.msgNotLoaded"), true);
    S.stick = false;
    el.scrollIntoView({ block: "center" });
    el.classList.add("m-flash");
    setTimeout(() => el.classList.remove("m-flash"), 1600);
  }));
}

// The ResizeObserver loop notice is a benign browser report (layout settled a frame later), not a fault worth a toast.
window.addEventListener("error", (e) => { if (!/ResizeObserver loop/.test(e.message || "")) toast(t("ui.app.pageError", { msg: e.message }), true, 8000); });
window.addEventListener("unhandledrejection", (e) => toast(t("ui.app.pageError", { msg: e.reason && e.reason.message || e.reason }), true, 8000));

// A page that dies while wiring has no event stream left to reload it (a deploy caught half written,):
// it tries again by itself, a few times, instead of staying blank until the app is killed.
function bootFailed(e) {
  toast(t("ui.app.bootRetry"), true, 5000);
  let n = 0;
  try { n = +sessionStorage.getItem("jv-boot-retry") || 0; sessionStorage.setItem("jv-boot-retry", n + 1); } catch { /* private storage: still retry */ }
  if (n < 10) setTimeout(() => location.reload(), 3000);
  throw e;
}

(async function boot() {
  // Opening the page while the Mac is out of reach shows the cached offline page (sw.js); TenthLegion.app is on the Mac itself.
  // Not under automation: it would carry the page's calls past the page tests' simulated cuts (they register it themselves).
  if ("serviceWorker" in navigator && !navigator.webdriver && document.documentElement.dataset.native !== "mac") navigator.serviceWorker.register("/sw.js?lang=" + encodeURIComponent(I18N.lang)).catch(() => {});
  if (/[?&]back=/.test(location.search)) history.replaceState(null, "", "/" + location.hash);   // the offline page's way back in
  try { wire(); } catch (e) { bootFailed(e); }
  try { sessionStorage.removeItem("jv-boot-retry"); } catch { /* private storage */ }
  tickClock();
  // the chat this device last saw shows at once, before the auth check crosses the relay (chatcache.js); no session hides it again
  if (((location.hash || "").slice(1) || Phone.home()) === "chat" && ChatCache.restore()) { $("#login").hidden = true; $("#app").hidden = false; wireSend(); go("chat"); askEarly(); }
  let st = null;
  // A service restart is not a logout: only a real answer may show the login page. No answer keeps asking, however long the
  // restart takes.
  for (let n = 1; !st; n++) {
    st = await fetch("/api/auth/state", { credentials: "same-origin", cache: "no-store" }).then((r) => r.json()).catch(() => null);
    if (!st) await sleep(Math.min(1500 * n, 5000));
  }
  S.via = st.via || "";
  Reach.zone(st);
  Modules.boot(st.modules, st.mods);
  if (st.authed) return start();
  // A passkey needs a host name: a fresh install opened by IP moves to localhost before its first registration.
  if (!st.enrolled && location.hostname === "127.0.0.1") return location.replace(location.href.replace("127.0.0.1", "localhost"));
  showLogin();
  if (!st.enrolled) { $("#btn-login").hidden = true; $("#login-msg").textContent = t("ui.app.firstVisit"); }
  $("#login-route").hidden = S.via !== "funnel";
  $("#enroll").open = !st.enrolled || st.enroll_open;
  if (!window.PublicKeyCredential) $("#login-msg").textContent = t("ui.app.noPasskey");
})();
