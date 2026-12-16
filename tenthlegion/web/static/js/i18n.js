// SPDX-License-Identifier: MIT
// Interface language for the page (loaded before every other script): window.t(key, vars) over i18n/<lang>/ui.json and
// window.I18N = {lang, set(lang)}. The server inlines the table (window.JV_I18N) so the first paint is already right.
"use strict";

(() => {
  const LANGS = ["en", "zh-CN"], LK = "jv-lang", TK = "jv-i18n-ui";
  const ok = (v) => (LANGS.includes(v) ? v : "");
  const get = (k) => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
  const put = (k, v) => { try { if (localStorage.getItem(k) !== v) localStorage.setItem(k, v); } catch { /* private storage */ } };
  const inline = window.JV_I18N || null, meta = document.querySelector('meta[name="jv-lang"]');
  const lang = ok(inline && inline.lang) || ok(meta && meta.content) || ok(get(LK)) || "en";
  let table = inline && inline.lang === lang && inline.ui ? inline.ui : null;
  if (!table) {
    // No inlined table (a test page, an old server): the cached copy, else one synchronous read before anything renders.
    try { const c = JSON.parse(get(TK) || "null"); if (c && c.lang === lang) table = c.ui; } catch { /* broken cache */ }
    try {
      const x = new XMLHttpRequest();
      x.open("GET", `/static/i18n/${lang}/ui.json`, false);
      x.send();
      if (x.status === 200) table = JSON.parse(x.responseText);
    } catch { /* offline: keep the cached copy */ }
  }
  table = table || {};
  put(LK, lang);
  // offline.html (same origin) reads this copy when the Mac is out of reach.
  setTimeout(() => put(TK, JSON.stringify({ lang, ui: table })), 0);
  document.documentElement.lang = lang;

  function t(key, vars) {
    const text = Object.prototype.hasOwnProperty.call(table, key) ? table[key] : key;
    if (!vars) return text;
    return text.replace(/\{(\w+)\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m));
  }

  // Strings CSS draws (content: var(--ui-css-…)) come from the same table.
  const root = document.documentElement.style;
  for (const k of Object.keys(table)) if (k.startsWith("ui.css.")) root.setProperty("--" + k.replace(/\./g, "-"), JSON.stringify(table[k]));

  // The server fills {{ui.*}} in index.html; a server still on older code leaves them, so fill them here instead.
  document.addEventListener("DOMContentLoaded", () => {
    // Older server: no inlined table and its <meta jv-lang> sits after this script, so the guess may be wrong; once.
    const late = ok((document.querySelector('meta[name="jv-lang"]') || {}).content);
    if (!inline && late && late !== lang) {
      put(LK, late);
      try { if (!sessionStorage.getItem("jv-lang-fix") && get(LK) === late) { sessionStorage.setItem("jv-lang-fix", "1"); location.reload(); return; } }
      catch { /* no storage: keep this language for this load */ }
    }
    if (!document.body || !document.body.innerHTML.includes("{{ui.")) return;
    const fill = (s) => s.replace(/\{\{(ui\.[\w.]+)\}\}/g, (m, k) => t(k));
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.nodeValue.includes("{{ui.")) n.nodeValue = fill(n.nodeValue);
    for (const el of document.querySelectorAll("[aria-label*='{{ui.'], [title*='{{ui.'], [placeholder*='{{ui.']"))
      for (const a of ["aria-label", "title", "placeholder"]) if (el.hasAttribute(a)) el.setAttribute(a, fill(el.getAttribute(a)));
  }, { once: true });

  async function set(next) {
    if (!ok(next)) throw new Error("unknown language " + next);
    const r = await fetch("/api/settings/language", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ language: next }) });
    if (!r.ok) throw new Error("language not saved: " + r.status);
    put(LK, next);
    location.reload();
  }

  window.t = t;
  window.I18N = { lang, langs: { en: "English", "zh-CN": "简体中文" }, set };   // i18n: endonyms, the same in every language
})();
