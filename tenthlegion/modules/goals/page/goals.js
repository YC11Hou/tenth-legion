// Goals for a period the user defines. Nothing is assumed: the app asks the setup questions before this page opens.
const { t, esc, icon, date, number } = module;
const $ = (id) => document.getElementById(id);
const DAY = 86400000, LOGS = 5;
const utc = (iso) => new Date(iso + "T00:00:00Z"), iso = (d) => d.toISOString().slice(0, 10);

// The last day of a period: its length counted from the first day; a month ends the day before the same date.
function lastDay(start, length, unit) {
  const d = utc(start);
  if (unit !== "month") return iso(new Date(+d + (length * (unit === "week" ? 7 : 1) - 1) * DAY));
  const to = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + length, 1));
  const days = new Date(Date.UTC(to.getUTCFullYear(), to.getUTCMonth() + 1, 0)).getUTCDate();
  to.setUTCDate(Math.min(d.getUTCDate(), days));
  return iso(new Date(+to - DAY));
}
const current = () => module.lists.goals.filter((g) => !g.period);
const logs = (g) => module.lists.log.filter((l) => l.goal === g.id);
const sum = (g) => Math.round(logs(g).reduce((n, l) => n + (l.amount || 0), 0) * 1e6) / 1e6;
const met = (g) => (g.judge === "number" ? sum(g) >= g.target : g.done === true);
const full = () => module.setup.limit === "some" && current().length >= module.setup.most;
const amount = (n, g) => number(n) + (g.unit ? " " + g.unit : "");
const span = (a, b) => `${date(a)} – ${date(b)}`;

function card(g) {
  const ok = met(g), n = sum(g), all = logs(g).slice(-LOGS).reverse();
  const how = g.judge === "number"
    ? `<div class="bar" role="img" aria-label="${esc(amount(n, g))}"><i style="width:${Math.max(0, Math.min(100, (n / g.target) * 100))}%"></i></div><p class="muted small">${t("{n} of {all}", { n: number(n), all: esc(amount(g.target, g)) })}</p>`
    : g.judge === "words" ? `<p class="muted">${t("Done when:")} ${esc(g.words)}</p>` : "";
  return `<article class="card goal${ok ? " met" : ""}" data-id="${g.id}"><div class="top">
      <button class="check" data-do="done" role="checkbox" aria-checked="${ok}" aria-label="${esc(g.name)}"${g.judge === "number" ? " disabled" : ""}>${icon("done")}</button><h3>${esc(g.name)}</h3></div>
    <div class="more">${how}${all.length ? `<ul class="logs">${all.map((l) => `<li><time>${date(l.day || l.at.slice(0, 10))}</time><span>${[l.amount !== undefined ? esc(amount(l.amount, g)) : "", esc(l.note || "")].filter(Boolean).join(" · ")}</span></li>`).join("")}</ul>` : ""}</div>
    <div class="tools"><button class="btn" data-do="log">${icon("plus")}${t("Progress")}</button>
      <button class="btn icon" data-do="edit" aria-label="${t("Edit")}" title="${t("Edit")}">${icon("rename")}</button><button class="btn icon" data-do="remove" aria-label="${t("Remove")}" title="${t("Remove")}">${icon("trash")}</button></div></article>`;
}

function draw() {
  const s = module.setup, end = lastDay(s.start, s.length, s.unit), goals = current(), past = [...module.lists.earlier].reverse();
  const days = Math.round((utc(end) - utc(s.start)) / DAY) + 1, at = Math.round((utc(module.today) - utc(s.start)) / DAY) + 1;
  $("title").textContent = span(s.start, end);
  $("when").textContent = at < 1 ? t("Not started yet") : at > days ? t("This period is over") : t("Day {at} of {days}", { at, days });
  $("setup").innerHTML = icon("gear"); $("setup").title = t("Change the set-up"); $("setup").setAttribute("aria-label", t("Change the set-up"));
  $("next").textContent = t("Next period");
  $("add").innerHTML = icon("plus") + t("Add goal");
  $("goals").innerHTML = goals.map(card).join("") || `<p class="empty">${t("No goals in this period yet")}</p>`;
  $("earlier").innerHTML = past.length ? `<h3 class="label">${t("Earlier periods")}</h3>` + past.map((p) => {
    const was = module.lists.goals.filter((g) => g.period === p.number);
    return `<section class="card past"><h3>${span(p.start, p.end)}</h3><ul>${was.map((g) => `<li><span>${esc(g.name)}</span><span>${g.judge === "number" ? `${number(sum(g))} / ${esc(amount(g.target, g))} · ` : ""}${met(g) ? t("Done") : t("Not done")}</span></li>`).join("") || `<li class="muted">${t("No goals")}</li>`}</ul></section>`;
  }).join("") : "";
}
module.on(draw);

const ASKED = ["name", "judge", "target", "unit", "words"];
$("setup").onclick = () => module.editSetup();
$("add").onclick = () => (full() ? module.toast(t("You set at most {n} at a time. Remove one first, or change the set-up.", { n: module.setup.most }))
  : module.form({ title: t("Add goal"), list: "goals", only: ASKED }));

// Closes the current period and opens the one the user names, with the goals they say yes to; their progress starts again.
$("next").onclick = async () => {
  const s = module.setup, goals = current(), number_ = module.lists.earlier.length + 1;
  const a = await module.ask({ title: t("Next period"), button: t("Start"), fields: [{ key: "start", label: t("First day of the period"), type: "date", required: true },
    ...goals.map((g) => ({ key: "g" + g.id, label: t("Carry over: {name}", { name: g.name }), type: "yesno" }))] });
  if (!a) return;
  if (a.start <= s.start) return module.toast(t("The next period must start after {day}", { day: date(s.start) }));
  const planned = lastDay(s.start, s.length, s.unit), before = iso(new Date(+utc(a.start) - DAY));
  await module.write([{ op: "add", list: "earlier", item: { number: number_, start: s.start, end: planned < before ? planned : before } },
    ...goals.map((g) => ({ op: "change", list: "goals", id: g.id, item: { period: number_ } })),
    ...goals.filter((g) => a["g" + g.id] === "true").map((g) => ({ op: "add", list: "goals", item: Object.fromEntries(ASKED.filter((k) => g[k] !== undefined).map((k) => [k, g[k]])) })),
    { op: "setup", item: { ...s, start: a.start } }]);
};

$("goals").onclick = async (e) => {
  const b = e.target.closest("[data-do]"), g = b && module.lists.goals.find((x) => x.id === b.closest(".goal").dataset.id);
  if (!g) return;
  const act = b.dataset.do;
  if (act === "done") await module.change("goals", g.id, { done: !met(g) });
  if (act === "edit") await module.form({ title: t("Edit"), list: "goals", item: g, only: ASKED });
  if (act === "log") await module.form({ title: g.name, list: "log", only: g.judge === "number" ? ["amount", "note", "day"] : ["note", "day"], with: { goal: g.id } });
  if (act === "remove" && await module.ask({ title: t("Remove this goal?"), text: g.name, fields: [], button: t("Remove") }))
    await module.write([{ op: "remove", list: "goals", id: g.id }, ...logs(g).map((l) => ({ op: "remove", list: "log", id: l.id }))]);
};
