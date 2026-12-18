// SPDX-License-Identifier: MIT
// "Which AI runs Tenth Legion" in All settings (/setup/all#ai): every way in by kind, connect one, a real test message, choose it
// per role. Over /api/ai (web/ai_api.py); a key goes from its field straight there and is never shown again.
"use strict";

const AiConnect = (() => {
  const OPEN = ["plan", "key"], ROLES = ["chat", "dispatch", "judge"];
  let st = null, root = null, open = "", find = "", tested = "", said = null, busy = false, typed = {}, asking = false;
  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v; else if (v !== false && v != null) e.setAttribute(k, v);
    e.append(...kids.flat().filter((k) => k || k === 0));
    return e;
  };
  const call = async (body) => {
    const r = await fetch("/api/ai", body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { cache: "no-store" });
    if (r.status === 401) throw new Error("login");
    return r.json();
  };
  const option = (id) => st.options.find((o) => o.id === id);
  const using = (o) => ROLES.filter((r) => st.current[r].provider === o.id);
  function status(o) {
    const u = st.ui, roles = using(o);
    if (roles.length) return [u.in_use.replace("{roles}", roles.map((r) => u["role." + r]).join(u.sep)), "yes"];
    if (!o.installed) return [u.missing, ""];
    if (o.kind === "cli") return o.signed_in ? [u.signed, "yes"] : [u.unsigned, ""];
    return o.has_key ? [u.saved, "yes"] : o.signed_in ? [u.ready, "yes"] : [u.needs, ""];
  }

  function form(o) {
    const u = st.ui, err = el("p", { class: "ai-err", role: "alert" }, said && !said.ok ? said.error : "");
    const field = (label, input) => el("label", {}, label, input);
    const key = o.accepts_key && el("input", { type: "password", autocomplete: "off", placeholder: o.has_key ? u.saved : false });
    if (key && typed.key) key.value = typed.key;          // the property, never the attribute: the key is not in the page's markup
    const url = (o.needs_url || o.group === "custom") && el("input", { type: "text", autocomplete: "off", autocapitalize: "off", placeholder: o.url_hint || "https://", value: typed.base_url || (o.group !== "cloud" && o.base_url) || false });
    const model = o.kind === "key" && el("input", { type: "text", autocomplete: "off", autocapitalize: "off", value: typed.model || o.model || false, list: "ai-models" });
    const login = o.kind === "cli" && (!o.installed || !o.signed_in) && el("p", { class: "why" }, o.installed ? u.sign_in + " " : u.install + " ",
      el("code", {}, o.installed ? o.login : o.install || o.login));
    const test = el("button", { type: "submit", class: "main", disabled: busy }, busy ? u.testing : u.test);
    const body = el("form", { class: "ai-form" }, el("p", { class: "why" }, o.need), login,
      key && field(o.free_key ? u.key_opt : u.key, key), url && field(o.group === "cloud" ? u.place : u.url, url), model && field(u.model, model),
      model && el("datalist", { id: "ai-models" }, o.models.map((m) => el("option", { value: m }))),
      o.key_url && el("a", { href: o.key_url, target: "_blank", rel: "noopener" }, o.free_key ? u.docs : u.get_key),
      o.lose.length && el("details", {}, el("summary", {}, u.lose), el("ol", {}, o.lose.map((x) => el("li", {}, x)))), err,
      el("div", { class: "ai-act" }, test, o.saved && !busy && !asking && el("button", { type: "button", class: "ai-alt ai-del", onclick: () => { asking = true; said = null; paint(); } }, u.remove)),
      asking && forget(o), (tested === o.id || o.tested) && !busy && !(said && !said.ok) && choose(o));
    body.onsubmit = async (e) => {
      e.preventDefault();
      const given = Object.fromEntries([["key", key], ["base_url", url], ["model", model]].filter(([, x]) => x && x.value.trim()).map(([k, x]) => [k, x.value.trim()]));
      busy = true; said = null; tested = ""; asking = false; typed = given; paint();
      try {
        said = await call({ do: "test", id: o.id, ...given });       // saved by the test, and only when it was answered
        if (said.ok) { tested = o.id; typed = {}; }
        st = await call();
      } catch (x) { said = { ok: false, error: x.message === "login" ? u.signed_out : u.offline }; }
      busy = false; paint();
    };
    return body;
  }

  function forget(o) {
    const u = st.ui;
    return el("div", { class: "ai-forget", role: "group" }, el("p", {}, u.remove_ask), el("button", { type: "button", class: "ai-alt ai-del", onclick: async () => {
      try { said = await call({ do: "remove", id: o.id }); st = await call(); } catch { said = { ok: false, error: u.offline }; }
      asking = false; tested = ""; typed = {}; paint();
    } }, u.remove_sure), el("button", { type: "button", class: "ai-alt", onclick: () => { asking = false; paint(); } }, u.cancel));
  }

  function choose(o) {
    const u = st.ui, now = using(o), can = ROLES.filter((r) => r !== "dispatch" || !o.talk_only);
    const boxes = can.map((r) => el("input", { type: "checkbox", value: r, checked: now.includes(r) || !now.length ? "" : false }));
    return el("div", { class: "ai-use" }, el("p", {}, u.ok), can.map((r, n) => el("label", {}, boxes[n], u["role." + r])),
      el("button", { type: "button", class: "main", onclick: async () => {
        const roles = boxes.filter((b) => b.checked).map((b) => b.value);
        if (!roles.length) return;
        try { said = await call({ do: "choose", id: o.id, roles }); st = await call(); } catch { said = { ok: false, error: u.offline }; }
        paint();
      } }, u.use));
  }

  function line(o) {
    const [text, cls] = status(o);
    return el("div", { class: "ai-row", "data-ai": o.id }, el("button", { type: "button", class: "ai-head", "aria-expanded": String(open === o.id), onclick: () => {
      if (busy) return;
      open = open === o.id ? "" : o.id; said = null; tested = ""; typed = {}; asking = false; paint();
    } }, el("b", {}, o.name), o.recommended && el("i", {}, st.ui.recommended), el("span", { class: "state " + cls }, text)), open === o.id && form(o));
  }

  function shut(c) {
    const alt = option(c.instead);
    return el("div", { class: "ai-row" }, el("div", { class: "ai-head" }, el("b", {}, c.name)), el("p", { class: "why" }, c.why + " ", el("a", { href: c.terms, target: "_blank", rel: "noopener" }, st.ui.terms_link)),
      el("button", { type: "button", class: "ai-alt", onclick: () => { open = alt.id; find = ""; said = null; typed = {}; asking = false; paint(); root.querySelector(`[data-ai="${alt.id}"]`).scrollIntoView({ block: "center" }); } }, st.ui.instead.replace("{name}", alt.name)));
  }

  function list() {
    const q = find.trim().toLowerCase(), hit = (x) => !q || (x.name + " " + x.id).toLowerCase().includes(q);
    const was = Object.fromEntries([...root.querySelectorAll("details[data-group]")].map((d) => [d.dataset.group, d.open]));
    return st.groups.map((g) => {
      const rows = g.id === "closed" ? st.closed.filter(hit).map(shut) : st.options.filter((o) => o.group === g.id && hit(o)).map(line);
      const show = q || (was[g.id] ?? OPEN.includes(g.id)) || option(open)?.group === g.id;
      return rows.length && el("details", { class: "ai-group", "data-group": g.id, open: show ? "" : false }, el("summary", {}, g.name, el("small", {}, String(rows.length))), rows);
    }).filter(Boolean);
  }

  function paint() {
    const u = st.ui, box = el("div", { class: "ai-list" });
    const search = el("input", { type: "search", placeholder: u.find, "aria-label": u.find, value: find, oninput: (e) => { find = e.target.value; box.replaceChildren(...list()); } });
    box.append(...list());
    root.replaceChildren(el("dl", { class: "ai-now" }, ROLES.map((r) => el("div", {}, el("dt", {}, u["role." + r]), el("dd", {}, option(st.current[r].provider)?.name || st.current[r].provider)))), search, box);
  }

  async function mount(box) {
    root = box;
    try { st = await call(); paint(); } catch { /* the page around it says when one is signed out */ }
  }
  return { mount };
})();
