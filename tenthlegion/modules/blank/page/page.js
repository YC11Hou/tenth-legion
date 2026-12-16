// `module` is the app's kit: data, forms, icons (docs/modules.md). Drawn again after every change, also one made in chat.
const { t, esc, icon } = module;
const $ = (id) => document.getElementById(id);

module.on(() => {
  $("title").textContent = module.name;
  $("add").innerHTML = icon("plus") + t("Add");
  $("list").innerHTML = module.lists.entries.map((e) => `<div class="card row"><span class="grow">${esc(e.text)}</span>
    <button class="btn icon" data-remove="${e.id}" aria-label="${t("Remove")}">${icon("trash")}</button></div>`).reverse().join("")
    || `<p class="empty">${t("Nothing here yet")}</p>`;
});
$("add").onclick = () => module.form({ title: t("Add"), list: "entries" });
$("list").onclick = (e) => { const b = e.target.closest("[data-remove]"); if (b) module.remove("entries", b.dataset.remove); };
