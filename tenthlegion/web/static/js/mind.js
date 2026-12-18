// SPDX-License-Identifier: MIT
// Tenth Legion's live card, the way ChatGPT / Grok draw a turn: one fixed, foldable Thinking box, and the answer text below it.
// A turn can hold several chains of thought at once: lanes answering in parallel (main session, spare1, spare2), the
// subagents a lane started, the project agents it dispatched. Each chain is one tab in a bar on top of the box; the
// reader's tab is kept while others write (a live tab breathes). Each lane has its own answer slot: text once shown
// stays on screen until newer text of that lane replaces it in place, or its reply message lands; text held by a reply
// check for a rewrite stays as it is, faded with "checking...", until the reply lands. Uses app.js / trace.js globals at call time: esc, Trace, S.
"use strict";

const Mind = (() => {
  const laneName = (l) => (l === "main" ? window.t("ui.mind.laneMain") : /^spare\d+$/.test(l) ? window.t("ui.mind.laneSpare", { n: l.slice(5) }) : l === "voice" ? window.t("ui.mind.laneVoice") : l);
  const flat = (s) => String(s || "").replace(/\s+/g, "");

  // A step's lane is its top step's: the server tags a spare lane's own steps, a subagent's inherit it via `parent`.
  function laner(t) {
    const byId = new Map(t.steps.map((s) => [s.id, s]));
    const of = (s) => {
      for (let n = 0; s.parent && s.parent !== s.id && byId.has(s.parent) && n < 64; n++) s = byId.get(s.parent);
      return s.lane || "main";
    };
    return { byId, of, top: (s) => !s.parent || s.parent === s.id || !byId.has(s.parent) };
  }

  // Lanes in the order they first wrote into the card.
  function lanes(t) {
    const { of } = laner(t), out = [];
    t.steps.forEach((s) => { const l = of(s); if (!out.includes(l)) out.push(l); });
    return out;
  }

  // One slot per lane that has text to show: its current answer (its last top step, when it is text), else the text
  // it showed last (`held`) with the reason it is not final yet. Records what is on screen as a side effect.
  function answers(t) {
    if (!t) return [];
    const { byId, of, top } = laner(t), shown = (t.shownAns = t.shownAns || {}), out = [];
    for (const l of lanes(t)) {
      const mine = t.steps.filter((s) => top(s) && of(s) === l), last = mine[mine.length - 1];
      const left = t.left && t.left[l];
      // Held for a rewrite: the text on screen stays as it is until the final reply replaces it at once; a rewrite streamed
      // into the slot cleared and refilled it on every hold.
      const redo = t.recheck && t.recheck[l] && shown[l] && shown[l] !== (last && last.id) && byId.has(shown[l]);
      if (!redo && last && last.kind === "text" && (last.text || "").trim()) {
        if (shown[l] !== last.id) { shown[l] = last.id; if (t.recheck) delete t.recheck[l]; }
        out.push({ lane: l, st: last, held: left === "none", note: left === "none" ? window.t("ui.mind.notSent") : "" });
      } else if (shown[l] && byId.has(shown[l]) && (byId.get(shown[l]).text || "").trim()) {
        const note = left === "none" ? window.t("ui.mind.notSent") : t.recheck && t.recheck[l] ? window.t("ui.mind.checking") : window.t("ui.mind.stillWorking");
        out.push({ lane: l, st: byId.get(shown[l]), held: true, note });
      }
    }
    return out;
  }

  const isAnswer = (t, st) => answers(t).some((a) => !a.held && a.st === st);

  // Every chain in the card: lanes first, then subagents, then dispatched jobs. A lane's chain leaves out its answer slot.
  function chains(t) {
    if (!t) return [];
    const { byId, of } = laner(t), slots = new Set(answers(t).map((a) => a.st.id)), ls = lanes(t);
    const t0 = t.started - t.skew, root = t.actor || "Tenth Legion";
    const out = ls.map((l) => {
      const list = t.steps.filter((s) => of(s) === l && !slots.has(s.id));
      return { key: "lane:" + l, label: ls.length > 1 ? laneName(l) : root, list, root, t0, lane: l,
        live: !(t.left && t.left[l]) && t.steps.some((s) => of(s) === l && s.state === "run") };
    });
    let subs = 0;
    for (const s of t.steps) {
      if (s.kind !== "agent") continue;
      const no = s.sub || ++subs, kin = new Set([s.id]), list = [];
      for (const x of t.steps) if (x.parent && x.parent !== x.id && kin.has(x.parent) && byId.has(x.parent)) { kin.add(x.id); list.push(x); }
      const what = (Trace.cc(s).arg || "").replace(/\s+/g, " ").trim();
      out.push({ key: "sub:" + s.id, label: `${window.t("ui.mind.subtask", { n: no })}${what ? " · " + (what.length > 14 ? what.slice(0, 13) + "…" : what) : ""}`, list, t0,
        root: s.as || `${root} › ${window.t("ui.mind.subtask", { n: no })}`, live: s.state === "run", lane: of(s) });
    }
    const seen = new Set();
    for (const s of t.steps) for (const id of s.jobs || []) {
      const j = S.jobs[id];
      if (!j || seen.has(id)) continue;
      seen.add(id);
      const who = j.actor || (j.seq ? window.t("ui.mind.jobAgentNo", { project: j.project || window.t("ui.mind.project"), n: j.seq }) : window.t("ui.mind.jobAgent", { project: j.project || window.t("ui.mind.project") }));
      out.push({ key: "job:" + id, label: who, list: j.steps || [], root: who, t0: j.t0 || t0, job: id,
        live: j.status === "running" || j.status === "queued", lane: of(s) });
    }
    return out;
  }

  const hasJob = (t, id) => !!t && t.steps.some((s) => (s.jobs || []).includes(id));

  // The box never folds: one fixed box, live and after the answer.
  const isOpen = () => true;

  // The header, the tab bar (two or more chains) and the selected chain's steps in one fixed box.
  // Seconds as the header counts them while it works: "thinking . 3 s".
  const secs = (s) => { const n = Math.max(0, Math.round(s)); return n < 1 ? "" : n < 60 ? window.t("ui.mind.secs", { n }) : window.t("ui.mind.minSecs", { m: Math.floor(n / 60), s: n % 60 }); };
  const clock = (t) => `<span class="mind-n mind-el" data-since="${t.started - t.skew}">${secs(Date.now() / 1000 + t.skew - t.started)}</span>`;
  // An empty thought (no text yet) says nothing a header does not; the box appears with the first real step (P-01).
  const says = (s) => !(s.kind === "think" && !s.text && !s.none);

  function html(t, o = {}) {
    const cs = chains(t);
    const ans = answers(t).filter((a) => !a.held);
    // Nothing to show yet: ONE shimmering line "thinking . N s", no box.
    if (!cs.some((c) => c.list.some(says))) return ans.length || !t.started ? "" : `<div class="mind idle open" role="group" aria-label="${window.t("ui.mind.process")}"><div class="mind-hd open thinking"><span class="mind-lb">${window.t("ui.mind.thinking")}</span>${clock(t)}</div></div>`;
    const c = cs.find((x) => x.key === S.mindTab) || cs[0];
    const open = isOpen(t), live = cs.some((x) => x.live);
    const label = ans.length ? window.t(Trace.mulled(t) ? "ui.mind.thoughtFor" : "ui.mind.workedFor", { d: Trace.thought(ans[0].st.t || 0) })
      : live ? (t.steps.some((s) => s.kind === "think" && s.state === "run") ? window.t("ui.mind.thinking") : window.t("ui.mind.working")) : window.t(Trace.mulled(t) ? "ui.mind.thought" : "ui.mind.worked");
    const many = cs.length > 1 ? `<span class="mind-n">${window.t("ui.mind.chains", { n: cs.length })}${cs.filter((x) => x.live).length ? window.t("ui.mind.chainsWriting", { n: cs.filter((x) => x.live).length }) : ""}</span>` : "";
    const tabs = cs.length > 1 ? `<div class="mind-tabs" role="tablist">${cs.map((x) => `<button type="button" role="tab" class="mtab${x === c ? " on" : ""}${x.live ? " live" : ""}" aria-selected="${x === c}" data-chain="${esc(x.key)}"><i class="mdot" aria-hidden="true"></i>${esc(x.label)}</button>`).join("")}</div>` : "";
    const box = c.list.length
      ? `<ol class="steps tbox${c.live ? " following" : ""}${o.stick ? " capped" : ""}" data-box="${c === cs[0] ? "turn" : "turn:" + esc(c.key)}" data-t0="${c.t0}">${Trace.steps(c.list, { live: true, keep: o.stick ? 40 : Infinity, root: c.root, t0: c.t0, job: c.job })}</ol>`
      : `<div class="mind-empty">${c.live ? window.t("ui.mind.starting") : window.t("ui.mind.noSteps")}</div>`;
    // The header is a plain line, not a control: the box never folds, so nothing for a tap or an audit to hit.
    return `<div class="mind${open ? " open" : ""}${cs.length > 1 ? " multi" : ""}" role="group" aria-label="${window.t("ui.mind.process")}"><div class="mind-hd${open ? " open" : ""}${live && !ans.length ? " thinking" : ""}"><span class="mind-lb">${label}</span>${live && !ans.length ? clock(t) : ""}${many}</div><div class="mind-body">${tabs}${box}</div></div>`;
  }

  // A lane's turn ended while the card goes on (server.py _end_lane), or the whole card did: its text stays until its
  // reply lands ("reply") or a moment marked as not sent ("none").
  function leave(t, lane, reply) {
    t.left = t.left || {};
    (lane ? [lane] : lanes(t)).forEach((l) => { if (!t.left[l]) t.left[l] = reply ? "reply" : "none"; });
  }

  function drop(t, lane) {
    const { of } = laner(t);
    t.steps = t.steps.filter((s) => of(s) !== lane);
    [t.left, t.recheck, t.shownAns].forEach((m) => m && delete m[lane]);
    if (S.mindTab && !chains(t).some((c) => c.key === S.mindTab)) S.mindTab = null;
  }

  // Which lane a reply message belongs to: the one whose answer it starts with, else the first lane waiting for one.
  function replyLane(t, item) {
    if (!t || !item || item.job || item.route) return null;
    const txt = flat(item.text);
    for (const a of answers(t)) {
      const mine = flat(a.st.text);
      if (mine && txt && (txt.startsWith(mine.slice(0, 40)) || mine.startsWith(txt.slice(0, 40)))) return a.lane;
    }
    return Object.keys(t.left || {}).find((l) => t.left[l] === "reply") || null;
  }

  // The header's own clock, once a second (app.js's ticker keeps the hidden turn head's).
  setInterval(() => document.querySelectorAll("#turn [data-since]").forEach((x) => {
    const t = secs(Date.now() / 1000 - +x.dataset.since);
    if (x.textContent !== t) x.textContent = t;
  }), 1000);

  return { answers, isAnswer, chains, html, isOpen, leave, drop, replyLane, hasJob, lanes };
})();
