// SPDX-License-Identifier: MIT
// First-run setup as a conversation: draws what core/onboard_chat.py says and sends back one tap or one line at a time.
(() => {
  const $ = (id) => document.getElementById(id);
  const API = "/api/onboard/chat", phone = matchMedia("(pointer: coarse)").matches;
  let st = null, busy = false, retry = 0;

  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (k.startsWith("on")) e[k] = v; else if (v !== false && v !== undefined) e.setAttribute(k, v === true ? "" : v);
    e.append(...kids.filter((k) => k !== null && k !== undefined));
    return e;
  };

  async function call(url, body) {
    const r = await fetch(url, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { cache: "no-store" });
    if (r.status === 401) { signedOut(); throw new Error("login"); }
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || String(r.status));
    return j;
  }

  // The strings come with the conversation; before sign-in the page reads them from the same language pack.
  async function signedOut() {
    const lang = navigator.language.toLowerCase().startsWith("zh") ? "zh-CN" : "en";
    const pack = await fetch(`/static/i18n/${lang}/onboard.chat.json`).then((r) => r.json()).catch(() => ({}));
    const text = (k, d) => pack["onboard.chat.ui." + k] || d;
    $("su-title").textContent = text("title", "Set up Tenth Legion");
    $("su-form").hidden = $("su-all").hidden = $("su-later").hidden = $("su-wait").hidden = true;
    $("su-log").replaceChildren(el("div", { class: "su-jv" }, el("p", {}, text("signin", "Sign in first, then we can start."))));
    $("su-help").replaceChildren();
    $("su-chips").replaceChildren(el("a", { href: "/", class: "main" }, text("signin_go", "Sign in")));
  }

  // **bold** and `code` inside one line of text; everything else is plain text.
  const inline = (text) => text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean).map((p) =>
    p.startsWith("**") ? el("b", {}, p.slice(2, -2)) : p.startsWith("`") && p.length > 2 ? el("code", { class: p.length < 34 ? "one" : false }, p.slice(1, -1)) : p);
  // A long path or address breaks after a slash, not inside a word.
  const pathed = (text) => text.split(/(?<=\/)(?=[^/\s])/).flatMap((p, i) => (i ? [el("wbr"), p] : [p]));

  function paragraphs(text) {
    const out = [];
    for (const line of text.split("\n")) {
      const step = line.match(/^\d+\.\s+(.*)/);
      if (!step) { if (line) out.push(el("p", {}, ...inline(line))); continue; }
      if (!out.length || out[out.length - 1].tagName !== "OL") out.push(el("ol"));
      out[out.length - 1].append(el("li", {}, ...inline(step[1])));
    }
    return out;
  }

  function copy(text) {
    const b = el("button", { type: "button", onclick: async () => {
      try { await navigator.clipboard.writeText(text); } catch {   // no clipboard outside a secure page
        const t = el("textarea"); t.value = text; document.body.append(t); t.select(); document.execCommand("copy"); t.remove();
      }
      b.textContent = st.ui.copied; setTimeout(() => { b.textContent = st.ui.copy; }, 1500);
    } }, st.ui.copy);
    return b;
  }

  const wide = (text) => [...text].reduce((n, c) => n + (c > "\u2e80" ? 2 : 1), 0);

  function message(m) {
    if (m.who === "part") return el("div", { class: "su-part", role: "heading", "aria-level": "2" }, m.text);
    if (m.who === "user") return el("div", { class: "su-me" }, m.text);
    const box = el("div", { class: "su-jv" }, ...paragraphs(m.text));
    if (m.rows) box.append(el("dl", { class: "su-rows" }, ...m.rows.map(([k, v, href]) => el("div", { class: wide(k + v) > 52 ? "long" : false }, el("dt", {}, href ? el("a", { href, target: "_blank", rel: "noopener" }, k) : k), el("dd", {}, ...pathed(v))))));
    if (m.after) box.append(...paragraphs(m.after));
    for (const c of m.cmd ? m.cmd.split("\n") : []) box.append(el("div", { class: "su-cmd" }, el("pre", {}, ...pathed(c)), copy(c)));
    if (m.link) box.append(el("p", {}, el("a", { href: m.link, target: "_blank", rel: "noopener" }, m.label || st.ui.get_key)));
    if (m.why) box.append(el("p", { class: "su-why" }, m.why));
    return box;
  }

  function atEnd() { const s = $("su-scroll"); s.scrollTop = s.scrollHeight; below(); }
  const below = () => { const s = $("su-scroll"); $("su-down").hidden = !st || s.scrollHeight - s.clientHeight - s.scrollTop < 60; };
  $("su-scroll").addEventListener("scroll", below, { passive: true });
  $("su-down").onclick = () => $("su-scroll").scrollTo({ top: $("su-scroll").scrollHeight, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });

  function wait(on) {
    busy = on;
    document.body.classList.toggle("su-busy", on);
    clearTimeout(wait.t);
    if (on) wait.t = setTimeout(() => { $("su-wait").hidden = false; atEnd(); }, 250); else $("su-wait").hidden = true;
    ready();
  }

  const box = () => ($("su-secret").hidden ? $("su-say") : $("su-secret"));
  const ready = () => { $("su-send").disabled = busy || !box().value.trim(); };
  function note(text, bad) { $("su-note").hidden = !text; $("su-note").textContent = text || ""; $("su-note").classList.toggle("bad", !!bad); }

  function draw(next) {
    if (!next.open && !next.messages.length) { location.replace("/"); return; }
    const before = st ? st.messages.length && st.messages[st.messages.length - 1].id : 0;
    const whole = !st || !next.messages.some((m) => m.id === before);
    st = next;
    document.documentElement.lang = st.lang;
    document.title = $("su-title").textContent = st.ui.title;
    $("su-all").textContent = st.ui.all; $("su-later").textContent = st.ui.later;
    $("su-all").hidden = !st.open; $("su-later").hidden = !st.open || st.paused;
    const pct = st.progress.total ? 100 * (st.open ? st.progress.done : st.progress.total) / st.progress.total : 0;
    $("su-bar").firstElementChild.style.width = pct + "%";
    $("su-bar").setAttribute("aria-valuemax", st.progress.total); $("su-bar").setAttribute("aria-valuenow", st.progress.done);
    const log = $("su-log");
    for (const n of log.querySelectorAll("[data-sent]")) n.remove();
    if (whole) log.replaceChildren();
    const news = st.messages.filter((m) => whole || m.id > before).map(message);
    log.append(...news);
    $("su-chips").replaceChildren(...st.chips.map((c) => (c.href ? el("a", { href: c.href, class: c.main && "main" }, c.label)
      : el("button", { type: "button", class: c.main && "main", onclick: () => send({ chip: c.id }, c.label) }, c.label))));
    $("su-help").replaceChildren(...st.helpers.map((h) => el("button", { type: "button", onclick: () => send({ chip: h.id }, h.label) }, h.label)));
    const secret = st.input.kind === "secret";
    $("su-form").hidden = !st.open;
    $("su-say").hidden = secret; $("su-secret").hidden = !secret;
    $("su-say").placeholder = st.ui.placeholder; $("su-secret").placeholder = st.ui.secret_ph;
    $("su-say").setAttribute("aria-label", st.ui.placeholder); $("su-secret").setAttribute("aria-label", st.ui.secret_ph);
    $("su-send").setAttribute("aria-label", st.ui.send); $("su-down").setAttribute("aria-label", st.ui.down);
    note(secret ? st.ui.secret : "");
    keyCard();
    grow(); ready();
    if (news.length || whole) requestAnimationFrame(atEnd);
    if (!phone && st.open && !document.activeElement.closest(".su-key")) box().focus({ preventScroll: true });
  }

  // An AI key goes from this field straight to /api/ai; the conversation only learns that it was connected.
  function keyCard() {
    const f = $("su-key"), q = st.input;
    f.hidden = q.kind !== "aikey";
    if (f.hidden) { f.replaceChildren(); return; }
    const field = (type, more) => el("input", { type, autocomplete: "off", ...more });
    const url = q.url ? field(q.place ? "text" : "url", { placeholder: q.hint || false, value: q.base_url || false }) : null;
    const key = field("password");
    const model = field("text", { list: "su-models", value: q.model || false });
    const err = el("p", { class: "su-err", role: "alert" });
    const go = el("button", { class: "btn primary" }, st.ui.connect);
    const named = (text, input) => input && el("label", {}, text, input);
    f.replaceChildren(...[named(q.place ? st.ui.place_ph : st.ui.url_ph, url), named(q.need_key ? st.ui.key_ph : st.ui.key_opt, key), named(q.need_model ? st.ui.model_need : st.ui.model, model), el("datalist", { id: "su-models" }, ...(q.models || []).map((m) => el("option", { value: typeof m === "string" ? m : m.id }))), err, go].filter(Boolean));
    f.onsubmit = async (e) => {
      e.preventDefault();
      const missing = [q.need_key && key, q.url && url, q.need_model && model].find((x) => x && !x.value.trim());
      if (missing) { missing.focus(); return; }
      if (busy) return;
      wait(true); err.textContent = "";
      try {
        const r = await call("/api/ai", { do: "connect", id: q.option,
          ...Object.fromEntries([["key", key], ["base_url", url], ["model", model]].filter(([, x]) => x && x.value.trim()).map(([k, x]) => [k, x.value.trim()])) });
        if (r.ok === false) throw new Error(r.error);
        wait(false); key.value = "";
        await send({ connected: q.option }, null);
      } catch (x) { wait(false); if (x.message !== "login") err.textContent = x.message; }
    };
    if (!phone) (url || key).focus({ preventScroll: true });
  }

  async function send(body, shown) {
    if (busy || !st) return;
    if (shown) $("su-log").append(el("div", { class: "su-me", "data-sent": true }, shown));
    wait(true);
    if (shown) atEnd();
    try {
      const next = await call(API, { seq: st.seq, ...body });
      wait(false);
      if (next.stale && body.text) box().value = body.text; else if (body.text) box().value = "";
      draw(next);
    } catch (e) {
      wait(false);
      for (const n of $("su-log").querySelectorAll("[data-sent]")) n.remove();
      if (e.message !== "login") { note(st.ui.offline, true); load(); }
    }
  }

  async function load() {
    clearTimeout(retry);
    if (busy) return;
    try { draw(await call(API)); } catch (e) { if (e.message !== "login") { if (st) note(st.ui.offline, true); retry = setTimeout(load, 3000); } }
  }

  function grow() { const t = $("su-say"); t.style.height = "52px"; t.style.height = Math.min(148, Math.max(52, t.scrollHeight)) + "px"; }
  $("su-say").oninput = () => { grow(); ready(); };
  $("su-secret").oninput = ready;
  $("su-form").onsubmit = (e) => { e.preventDefault(); const v = box().value.trim(); if (v) send({ text: v }, $("su-secret").hidden ? v : null); };
  $("su-say").onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); $("su-form").requestSubmit(); } };
  $("su-later").onclick = () => send({ chip: "later" }, st.ui.later);
  // The keyboard of a phone covers the page instead of resizing it: follow the visible height.
  if (window.visualViewport) visualViewport.addEventListener("resize", () => { document.body.style.setProperty("--su-h", visualViewport.height + "px"); window.scrollTo(0, 0); atEnd(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && st && st.open) load(); });
  if (/^#\d+$/.test(location.hash)) location.replace("/setup/all" + location.hash);   // a link to one group of the form
  else load();
})();
