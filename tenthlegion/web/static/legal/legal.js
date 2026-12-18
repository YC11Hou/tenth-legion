// SPDX-License-Identifier: MIT
// One language at a time: the address says which (#en / #zh), else the one the page next door was set to, else English. Without script both stay.
(() => {
  const saved = () => { try { return localStorage.getItem("jv-lang") || ""; } catch { return ""; } };
  const titles = document.title.split(" · ");
  function show() {
    const zh = (/^#(en|zh)$/.exec(location.hash) || ["", saved().startsWith("zh") ? "zh" : "en"])[1] === "zh";
    document.documentElement.lang = zh ? "zh-CN" : "en";
    document.title = titles[zh ? 1 : 0];
    for (const id of ["en", "zh"]) document.getElementById(id).hidden = (id === "zh") !== zh;
    for (const e of document.querySelectorAll("hr")) e.hidden = true;
    for (const a of document.querySelectorAll("nav a")) {
      if (a.hash === "#en" || a.hash === "#zh") a.hidden = (a.hash === "#zh") === zh;
      else { a.dataset.names = a.dataset.names || a.textContent; a.textContent = a.dataset.names.split(" · ")[zh ? 1 : 0]; a.hash = zh ? "#zh" : "#en"; }
    }
    scrollTo(0, 0);
  }
  addEventListener("hashchange", show);
  show();
})();
