// SPDX-License-Identifier: MIT
// Interface icons: every shape is drawn once, as <symbol id="i-NAME"> at the top of index.html (grid and rules: DESIGN.md 6).
// Pages and scripts only name them, so one icon looks the same in the sidebar, the phone drawer, dialogs and empty states.
"use strict";

const Icon = (name, cls = "") => `<svg${cls ? ` class="${cls}"` : ""} viewBox="0 0 24 24" aria-hidden="true"><use href="#i-${name}"/></svg>`;

// Emoji that open or sit in a system line are drawn as the same line icons (colour only for done / needs a look / failed).
// The stored text keeps them: copying, Discord and notifications are unchanged. HTML is escaped text; code is left alone.
Icon.MARKS = [["✅✔", "done", "ok"], ["❌✖", "fail", "bad"], ["⚠🚨", "alert", "warn"], ["▶➡", "play"], ["⏸", "pause"], ["⏹🛑⛔", "halt"],
  ["⏳⏰⏱🕘🐢", "clock"], ["📦🗜", "box"], ["🔎🔍", "search"], ["🧭", "target"], ["📌", "pin"], ["🔒🔐", "lock"],
  ["🔑", "key"], ["📎", "clip"], ["🔊🗣🎙", "wave"], ["🌙", "moon"], ["☀", "sun"], ["🗑🧹", "trash"], ["📱🖥", "device"],
  ["🔁🔄", "refresh"], ["🔭🛰", "radar"], ["📨📩📬", "mail"], ["🔧", "gear"], ["🙋✋", "flag"], ["🤖", "back"]];
Icon.marks = (html) => {
  const of = Icon.of || (Icon.of = new Map(Icon.MARKS.flatMap(([set, name, tone]) => [...set].map((c) => [c, Icon(name, `mk-ic${tone ? " " + tone : ""}`)]))));
  const any = Icon.any || (Icon.any = new RegExp(`[${[...of.keys()].join("")}]\\uFE0F?`, "gu"));
  let code = 0;
  return String(html).split(/(<[^>]+>)/).map((part) => {
    if (part[0] === "<") { if (/^<(code|pre)[\s>]/i.test(part)) code++; else if (/^<\/(code|pre)>/i.test(part)) code--; return part; }
    return code ? part : part.replace(any, (m) => of.get([...m][0]));
  }).join("");
};
// A middle dot stays with the words after it, so no line that wraps ends on one; HTML is escaped text, a <mark> may stand between.
Icon.dots = (html) => String(html).replace(/·((?:<\/?mark>)*)( ?)/g, (m, tag, gap) => "·" + tag + (gap ? "\u00a0" : "\u2060"));
