// SPDX-License-Identifier: MIT
// First-run setup wizard: one group per screen, every question skippable, an editable summary (core/onboard.py).
(() => {
  const $ = (id) => document.getElementById(id);
  let st = null, at = 0;
  const api = async (body) => {
    const r = await fetch("/api/onboard", body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
    if (r.status === 401) {   // signed out: one link to the page that can sign in, no buttons
      $("ob-back").hidden = $("ob-next").hidden = true;
      $("ob-group").replaceChildren(el("a", { href: "/" }, $("ob-group").dataset.login));
      throw new Error("login");
    }
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.status);
    return j;
  };
  const shown = (v) => Array.isArray(v) ? v.join(", ") : (v === null || v === undefined || v === "" ? "-" : String(v));
  const word = (q, v) => (q.labels || {})[String(v)] || shown(v);
  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v; else e.setAttribute(k, v);
    for (const k of kids) e.append(k);
    return e;
  };
  // a run of numbers with strokes (09:00-12:00, 3/9) goes into class "num", so words beside it keep their own hyphens
  const nums = (text) => String(text).split(/(\d[\d:.]*(?:[-\u2013/]\d[\d:.]*)+)/).map((x, i) => (i % 2 ? el("span", { class: "num" }, x) : x));

  function field(q) {
    const id = "q-" + q.key.replace(/\W/g, "-");
    const box = el("div", { class: "q" }, el("label", { for: id }, q.ask), el("div", { class: "why" }, ...nums(q.why ?? "")));
    if (q.kind === "ai") { const list = el("div"); AiConnect.mount(list); box.append(list); return box; }
    if (q.kind === "check") {   // a status with its fix, nothing to save
      box.append(el("div", { class: "row" }, el("span", { class: "state " + q.status }, (st.ui["status." + q.status] || q.status)),
        el("span", { class: "grow" })), el("div", { class: "why" }, el("code", {}, q.fix)));
      return box;
    }
    const cur = q.value !== null && q.value !== undefined && q.value !== "" ? q.value : (q.detected !== undefined && q.detected !== "" ? q.detected : q.default);
    let input;
    if (q.options.length) {
      input = el("select", { id });
      for (const o of q.options) { const opt = el("option", { value: String(o) }, word(q, o)); if (String(o) === String(cur)) opt.selected = true; input.append(opt); }
    } else {
      input = el("input", { id, type: q.kind === "secret" ? "password" : q.kind === "number" ? "number" : "text", value: q.kind === "secret" ? "" : shown(cur) === "-" ? "" : shown(cur), autocomplete: "off" });
    }
    input.dataset.key = q.key;
    const mark = el("span", { class: "saved" });
    const hint = [], named = (v) => word(q, v);
    if (q.detected !== undefined && q.detected !== "" && q.detected !== null) hint.push(`${st.ui.detected}: ${named(q.detected)}`);
    hint.push(`${st.ui.default}: ${named(q.default)}`);
    box.append(input, el("div", { class: "row" }, el("span", { class: "grow" }, ...nums(hint.join(" · "))), mark,
      el("button", { class: "skip", type: "button", onclick: async () => { const r = await api({ key: q.key, skip: true }); input.value = shown(r.value) === "-" ? "" : shown(r.value); mark.textContent = st.ui.saved; } }, st.ui.skip)));
    return box;
  }

  async function save() {
    for (const q of st.groups[at].questions) if ((q.kind === "check" || q.kind === "ai") && !q.answered && !st.done) await api({ seen: q.key });
    for (const input of $("ob-group").querySelectorAll("[data-key]")) {
      if (input.type === "password" && !input.value) continue;
      const q = st.groups[at].questions.find((x) => x.key === input.dataset.key);
      if (!input.value && (q.value === null || q.value === undefined || q.value === "")) { await api({ key: q.key, skip: true }); continue; }
      await api({ key: input.dataset.key, value: input.value });
    }
  }

  function render() {
    const g = st.groups[at], last = at === st.groups.length - 1;
    document.documentElement.lang = st.language;
    document.title = $("ob-title").textContent = st.ui.title;
    $("ob-chat").textContent = st.ui.chat;
    $("ob-chat").hidden = st.done;   // the conversation exists only until setup is finished
    $("ob-step").textContent = st.ui.step.replace("{n}", at + 1).replace("{total}", st.groups.length);
    const sec = $("ob-group");
    sec.replaceChildren(el("h2", {}, g.title), el("p", {}, g.intro));
    if (g.id === "summary") {
      const t = el("table", { class: "sum" });
      st.groups.forEach((grp, gi) => grp.questions.forEach((q) => {
        if (grp.id === "summary") return;
        t.append(el("tr", {}, el("td", {}, q.ask), el("td", {}, q.status ? (st.ui["status." + q.status] || q.status) : word(q, q.value)),
          el("td", {}, el("button", { type: "button", onclick: () => { at = gi; render(); } }, st.ui.edit))));
      }));
      sec.append(t, el("p", { class: "note" }, st.not_asked));
    } else {
      for (const q of g.questions) sec.append(field(q));
      if (g.id === "system" || g.id === "mcp") sec.append(el("button", { class: "skip", type: "button", onclick: load }, st.ui.recheck));
    }
    $("ob-back").textContent = st.ui.back;
    $("ob-back").hidden = at === 0;
    $("ob-next").hidden = false;
    $("ob-next").textContent = last ? st.ui.finish : st.ui.next;
    window.scrollTo(0, 0);
  }

  async function load() {
    st = await api();
    const hop = parseInt(location.hash.slice(1), 10);   // /setup#5 opens one group (settings link to an item)
    const named = st.groups.findIndex((g) => "#" + g.id === location.hash);   // and /setup/all#ai by name
    if (!load.done) at = named >= 0 ? named : hop >= 1 && hop <= st.groups.length ? hop - 1 : at;
    load.done = true;
    render();
  }

  $("ob-back").onclick = () => { if (at > 0) { at -= 1; render(); } };
  $("ob-next").onclick = async () => {
    const btn = $("ob-next"); btn.disabled = true;
    try {
      if (st.groups[at].id === "summary") {
        await api({ finish: true });
        $("ob-group").textContent = st.ui.done;
        setTimeout(() => { location.href = "/"; }, 900);
        return;
      }
      const wasLang = st.groups[at].id === "language";
      await save();
      const here = st.groups[at], had = here.questions.length;
      st = await api();   // a language change re-labels every following screen
      if (st.groups[at].questions.length <= had) at += 1;   // an answer opened one more question here: show it first
      if (wasLang) document.documentElement.lang = st.language;
      render();
    } catch (e) { if (e.message !== "login") alert(e.message); } finally { btn.disabled = false; }
  };
  load().catch(() => {});
})();
