// SPDX-License-Identifier: MIT
// Goals: shows what goals.py worked out (module.view) and sends back what the user decides. No progress is computed here.
const { t, esc, icon, date, number } = module;
const $ = (id) => document.getElementById(id);
const FEW = 3, AUTO = ["days", "hours", "times"], ASKED = ["name", "judge", "target", "match", "unit", "words"];
const span = (a, b) => `${date(a)} – ${date(b)}`;
const some = (n, one, many) => t(n === 1 ? one : many, { n: number(n) });
const wide = new Set();                                   // goals whose whole list is unfolded
let ending = null;                                        // while the results are looked through: {reached, carry, next, early}
let pick = { length: "", unit: "", own: "", ownUnit: "day", limit: "", most: "", start: "" }, wrong = "";

const amount = (v, g) => g.judge === "hours" ? some(v, "{n} hour", "{n} hours") : g.judge === "days" ? some(v, "{n} day", "{n} days")
  : g.judge === "times" ? some(v, "{n} time", "{n} times") : number(v) + (g.unit ? " " + g.unit : "");
const count = (g) => (g.value == null ? "" : t("{n} of {all}", { n: number(g.value), all: amount(g.target, g) }));
const keep = (text) => `<span class="keep">${esc(text)}</span>`;       // breaks before or after, never inside
const mins = (m) => (m ? t("{n} min", { n: number(m) }) : "");

// What counted, newest first: finished Timeline entries, then what was logged by hand.
function evidence(g, live) {
  const rows = [...g.rows.map((r) => ({ ...r, row: 1 })), ...g.log.map((l) => ({ id: l.id, day: l.day, out: !!l.outside, outside: l.outside,
    name: [l.amount !== undefined ? amount(l.amount, g) : "", l.note || ""].filter(Boolean).join(" · ") || t("Logged by hand") }))].sort((a, b) => (a.day < b.day ? 1 : a.day > b.day ? -1 : 0));
  if (!rows.length) return AUTO.includes(g.judge) && live ? `<p class="muted small">${t("Nothing counted yet. Finished entries in your Timeline with one of these words count: {words}", { words: esc(g.match) })}</p>` : "";
  const few = live && !wide.has(g.id) ? rows.slice(0, FEW) : rows, hidden = rows.length - few.length + (g.more || 0);
  const act = (r) => !live ? "" : r.row ? `<button class="mini" data-do="${r.out ? "back" : "out"}" data-day="${r.day}" data-name="${esc(r.name)}" data-out="${r.out || ""}" title="${t(r.out ? "Count it again" : "Do not count this")}" aria-label="${t(r.out ? "Count it again" : "Do not count this")}">${r.out ? t("Count it again") : icon("close")}</button>`
    : `<button class="mini" data-do="unlog" data-log="${r.id}" title="${t("Remove")}" aria-label="${t("Remove")}">${icon("close")}</button>`;
  return `<ul class="rows">${few.map((r) => `<li class="${r.out ? "off" : ""}"><time>${date(r.day)}</time><span class="what">${esc(r.name)}</span><span class="mins">${r.outside ? t("Not in this period") : mins(r.minutes)}</span>${act(r)}</li>`).join("")}</ul>`
    + (hidden > 0 && live ? `<button class="link" data-do="all">${t("Show all {n}", { n: number(rows.length) })}</button>` : hidden > 0 ? `<p class="muted small">${t("and {n} more", { n: number(hidden) })}</p>` : "");
}

function card(g) {
  const hand = g.value == null, met = ending ? ending.reached.has(g.id) : g.met;
  const bar = hand ? "" : `<div class="bar" role="img" aria-label="${esc(count(g))}"><i style="width:${Math.max(0, Math.min(100, (g.value / g.target) * 100))}%"></i></div>`;
  const foot = ending
    ? `<div class="verdict"><div class="seg" role="radiogroup" aria-label="${esc(g.name)}">${[[1, "Reached"], [0, "Not reached"]].map(([v, l]) => `<button role="radio" aria-checked="${met === !!v}" data-do="${v ? "yes" : "no"}">${t(l)}</button>`).join("")}</div>
        <label><input type="checkbox" data-do="carry"${ending.carry.has(g.id) ? " checked" : ""}>${t("Take into the next period")}</label></div>`
    : `<div class="tools"><button class="btn" data-do="log">${icon("plus")}${t("Log by hand")}</button>
        <button class="btn icon" data-do="edit" aria-label="${t("Edit")}" title="${t("Edit")}">${icon("rename")}</button><button class="btn icon" data-do="remove" aria-label="${t("Remove")}" title="${t("Remove")}">${icon("trash")}</button></div>`;
  return `<article class="card goal${met ? " met" : ""}" data-id="${g.id}"><div class="top">
      <button class="check" data-do="done" role="checkbox" aria-checked="${met}" aria-label="${esc(g.name)}"${hand && !ending ? "" : " disabled"}>${icon("done")}</button><h3>${esc(g.name)}</h3><span class="count">${esc(count(g))}</span></div>
    <div class="more">${bar}${g.judge === "words" ? `<p class="muted">${t("Done when:")} ${esc(g.words)}</p>` : ""}${evidence(g, true)}</div>${foot}</article>`;
}

function past(p) {
  return `<details class="card past"><summary><h3>${span(p.start, p.end)}</h3><span class="muted">${p.goals.length ? t("{n} of {all} reached", { n: p.reached, all: p.goals.length }) : t("No goals")}</span>${icon("down")}</summary>
    ${p.goals.map((g) => `<div class="was"><div class="line"><span>${esc(g.name)}</span><span class="muted">${[count(g), t(g.met ? "Reached" : "Not reached")].filter(Boolean).map(keep).join(" · ")}</span></div>${evidence(g, false)}</div>`).join("")}</details>`;
}

// ---- the first time ----
const LENGTHS = [["1 week", "A week"], ["2 week", "Two weeks"], ["1 month", "A month"], ["own", "Another length"]];
const seg = (key, opts, v) => `<div class="seg" role="radiogroup" data-key="${key}">${opts.map(([o, l]) => `<button role="radio" aria-checked="${o === v}" data-v="${o}">${t(l)}</button>`).join("")}</div>`;
function begin() {
  $("begin").innerHTML = `<section class="card begin"><h2>${t("How long is a period, and how many goals do you want in it?")}</h2>
    <p class="muted">${t("You set goals for a period. What you finish in your Timeline moves them on, and at the end you look at the results and start the next one.")}</p>
    <div class="ask"><b>${t("Length")}</b>${seg("length", LENGTHS, pick.length)}
      ${pick.length === "own" ? `<div class="own"><input inputmode="numeric" data-in="own" aria-label="${t("How long is a period?")}" value="${esc(pick.own)}">${seg("ownUnit", [["day", "Days"], ["week", "Weeks"], ["month", "Months"]], pick.ownUnit)}</div>` : ""}</div>
    <div class="ask"><b>${t("Goals at a time")}</b>${seg("limit", [["some", "At most a number"], ["any", "As many as I like"]], pick.limit)}
      ${pick.limit === "some" ? `<div class="own"><input inputmode="numeric" data-in="most" aria-label="${t("At most")}" value="${esc(pick.most)}"></div>` : ""}</div>
    <div class="ask"><b>${t("First day")}</b><input type="date" data-in="start" aria-label="${t("First day")}" value="${esc(pick.start || module.today)}"></div>
    ${wrong ? `<p class="bad" role="alert">${esc(wrong)}</p>` : ""}<button class="btn primary" data-go>${t("Start")}</button>
    <p class="say">${t("Or say it in the chat in one sentence.")}</p></section>`;
}
$("begin").oninput = (e) => { if (!e.target.dataset.in) return; pick[e.target.dataset.in] = e.target.value.trim(); wrong = ""; $("begin").querySelector(".bad")?.remove(); };
$("begin").onclick = async (e) => {
  const b = e.target.closest("button"), key = b?.closest(".seg")?.dataset.key;
  if (!b) return;
  if (key) { pick[key] = b.dataset.v; wrong = ""; begin(); if (b.dataset.v === "own") $("begin").querySelector("[data-in=own]").focus(); if (b.dataset.v === "some") $("begin").querySelector("[data-in=most]").focus(); return; }
  if (!pick.length || !pick.limit) { wrong = t("Choose a length and how many goals first."); return begin(); }
  const [length, unit] = pick.length === "own" ? [pick.own, pick.ownUnit] : pick.length.split(" ");
  try { await module.write([{ op: "setup", item: { length, unit, start: pick.start || module.today, limit: pick.limit, most: pick.limit === "some" ? pick.most : null } }]); wrong = ""; } catch (x) { wrong = x.message; begin(); }
};

// ---- a period ----
const put = (id, html) => { if ($(id).was !== html) $(id).innerHTML = $(id).was = html; };     // what stays the same stays unfolded and keeps the cursor
function draw() {
  const v = module.view;
  if (!v) return;                                         // the app says above this page why nothing could be worked out
  const p = v.period;
  $("begin").hidden = !!p; $("open").hidden = !p;
  if (!p) return begin();
  if (p.state === "over" && ending?.number !== p.number) look(false);
  if (p.state !== "over" && ending && (!ending.early || ending.number !== p.number)) ending = null;
  for (const g of ending ? v.goals : []) if (!ending.known.has(g.id) || !ending.touched.has(g.id)) { ending.known.has(g.id) || ending.carry.add(g.id); ending.known.add(g.id); g.met ? ending.reached.add(g.id) : ending.reached.delete(g.id); }
  $("title").textContent = span(p.start, p.end);
  put("when", p.state === "waiting" ? t("Not started yet") : p.state === "over" ? t("This period is over") : keep(t("Day {at} of {days}", { at: p.day, days: p.days })) + (v.goals.length ? " · " + keep(t("{n} of {all} reached", { n: v.reached, all: v.goals.length })) : ""));
  put("setup", icon("gear")); $("setup").title = t("Change the set-up"); $("setup").setAttribute("aria-label", t("Change the set-up"));
  put("add", icon("plus") + t("Add goal")); $("add").hidden = !!ending;
  put("closing", ending ? `<section class="card"><h3>${t("How did it go?")}</h3><p class="muted">${t("The results below come from what counted. Change what is wrong, choose what goes on, then start the next period.")}</p>
    <div class="end"><label>${t("First day of the next period")}<input type="date" id="next"></label><div class="go">${ending.early ? `<button class="btn" data-no>${t("Not yet")}</button>` : ""}<button class="btn primary" data-close>${t("Close and start the next")}</button></div></div></section>` : "");
  if (ending && $("next").value !== ending.next && document.activeElement !== $("next")) $("next").value = ending.next;
  put("goals", v.goals.map(card).join("") || `<p class="empty">${t("No goals in this period yet")}</p>`);
  put("foot", !ending && p.state === "running" && v.goals.length ? `<button class="link" data-early>${t("End this period early")}</button>` : "");
  put("earlier", v.earlier.length ? `<h3 class="label">${t("Earlier periods")}</h3>` + v.earlier.map(past).join("") : "");
}
function look(early) {
  const v = module.view;
  ending = { number: v.period.number, early, next: v.next, reached: new Set(), carry: new Set(), known: new Set(), touched: new Set() };
}
module.on(draw);

$("setup").onclick = () => module.editSetup();
$("add").onclick = () => (module.view.full ? module.toast(t("You set at most {n} at a time. Remove one first, or change the set-up.", { n: module.setup.most }))
  : module.form({ title: t("Add goal"), list: "goals", only: ASKED }));
$("foot").onclick = (e) => { if (e.target.closest("[data-early]")) { look(true); draw(); scrollTo(0, 0); } };
$("closing").oninput = (e) => { if (e.target.id === "next") ending.next = e.target.value; };
$("closing").onclick = async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if ("no" in b.dataset) { ending = null; return draw(); }
  const was = ending;
  b.disabled = true;
  try { await module.act("close", { period: was.number, next: was.next, reached: [...was.reached].join(), carry: [...was.carry].join() }); }
  catch { /* the app has said why */ } finally { b.disabled = false; }
};

$("goals").onclick = async (e) => {
  const b = e.target.closest("[data-do]"), g = b && module.view.goals.find((x) => x.id === b.closest(".goal").dataset.id);
  if (!g) return;
  const act = b.dataset.do;
  if (act === "yes" || act === "no") { ending.touched.add(g.id); act === "yes" ? ending.reached.add(g.id) : ending.reached.delete(g.id); draw(); }
  if (act === "carry") b.checked ? ending.carry.add(g.id) : ending.carry.delete(g.id);
  if (act === "all") { wide.add(g.id); draw(); }
  if (act === "out") await module.add("out", { goal: g.id, day: b.dataset.day, name: b.dataset.name });
  if (act === "back") await module.remove("out", b.dataset.out);
  if (act === "unlog") await module.remove("log", b.dataset.log);
  if (act === "done") await module.change("goals", g.id, { done: !g.met });
  if (act === "edit") await module.form({ title: t("Edit"), list: "goals", item: g, only: ASKED });
  if (act === "log") await module.form({ title: g.name, list: "log", item: { day: [module.view.period.start, module.today, module.view.period.end].sort()[1] }, only: ["number", "hours"].includes(g.judge) ? ["amount", "note", "day"] : ["note", "day"], with: { goal: g.id } });
  if (act === "remove" && await module.ask({ title: t("Remove this goal?"), text: g.name, fields: [], button: t("Remove") }))
    await module.write([{ op: "remove", list: "goals", id: g.id }, ...g.log.map((l) => ({ op: "remove", list: "log", id: l.id })), ...module.lists.out.filter((o) => o.goal === g.id).map((o) => ({ op: "remove", list: "out", id: o.id }))]);
};
