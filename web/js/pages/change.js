// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// A change (ECN): the stage path, what the next transition still needs (each guard named), lines with their status per
// view, evidence, the timeline of transitions with signatures and dissent, work items and the sealed record.
import { h, mount } from "../dom.js";
import { get, enc } from "../api.js";
import { link, itemLink } from "../router.js";
import { stateLabel, viewLabel, qualification, who, dateTime, date } from "../format.js";
import { badge, tag, card, empty, table, kv, chain, person, when, button, dialog, notice, requirements, stagePath, timeline } from "../ui.js";
import { intentForm } from "../intents.js";
import { quickChange } from "../flow.js";

export async function render(ctx) {
  const { params, state, navigate } = ctx;
  const s = await get(`/api/changes/${enc(params.ref)}`, state.asOf ? { as_of: state.asOf } : {});
  const st = s.path.find((p) => p.stage === s.stage) || {};
  const readOnly = Boolean(state.asOf) || st.final;
  const me = state.me;
  const editable = ["draft", "analysis"].includes(s.stage);
  const reload = () => navigate("/changes/" + s.number, { t: Date.now() });

  const actions = h("div.row");
  if (!readOnly) {
    if (editable) actions.append(button("Add line", { onclick: () => lineDialog(ctx, s, reload) }));
    actions.append(button("Record evidence", { onclick: () => evidenceDialog(ctx, s, reload) }));
    if (editable && me.relations.some(([r]) => r === "configuration_management")) actions.append(button("Classify", { onclick: () => classifyDialog(ctx, s, reload) }));
  }

  const head = h("div.page-head", {},
    h("div.title", {},
      h("div.eyebrow", {}, "Change", tag(s.process), s.program ? tag(s.program.replace("program:", "program ")) : null,
        s.classification ? tag(s.classification, s.classification === "major" ? "warn" : "neutral") : tag("unclassified"),
        s.track ? tag(`${s.track} track`) : null),
      h("h1", {}, s.number, h("span.muted", { style: { fontWeight: 500 } }, s.title ? ` · ${s.title}` : "")),
      h("div.row", { style: { marginTop: "6px" } },
        s.due ? (s.overdue ? badge("overdue", `Overdue since ${date(s.due)}`) : h("span.small.muted", {}, `Stage due ${date(s.due)}`)) : null,
        s.coordinator ? h("span.small.muted", {}, `coordinated by ${s.coordinator.split(":")[1]}`) : null,
        h("span.small.muted", {}, `record at commit ${s.csn}`))),
    actions);

  const next = [...s.next].sort((a, b) => Number(b.forward) - Number(a.forward)).map((n) => {
    const items = [
      ...n.guards.map((g) => ({ name: g.guard.replace(/_/g, " "), tone: g.status === "satisfied" ? "good" : g.status === "warning" ? "warn" : "bad",
        status: g.status, why: g.reasons })),
      ...n.approvals.map((a) => ({ name: `Signature: ${qualification(a.qualification)}${a.quorum > 1 ? ` × ${a.quorum}` : ""}`, tone: "neutral",
        status: "pending", statusLabel: "At transition", why: ["Signed on the transition's change set"] })),
    ];
    const blocked = n.guards.some((g) => g.status === "unsatisfied");
    const go = readOnly ? null : n.pending_change_set
      ? h("a.btn", { href: link("/changesets/" + n.pending_change_set) }, "Open pending transition")
      : button(n.forward ? `${cap(n.transition)} →` : `${cap(n.transition)} change…`, { kind: n.forward && !blocked ? "primary" : "", disabled: blocked,
        title: blocked ? "A guard is not satisfied: see the list" : `Move to ${n.to}`,
        onclick: () => confirmTransition(s, n, () => quickChange(ctx, { purpose: `${s.number}: ${n.transition}`, change: s.number, intents: [["advance_change", { change: s.number, transition: n.transition }]] }).then((o) => o.committed && reload()).catch(() => {})) });
    return h("div.stack-sm", {}, h("div.row", {}, h("h3", {}, `${cap(n.transition)} → ${n.to}`), n.forward ? tag("next", "info") : null, h("span.spacer"), go),
      requirements(items.length ? items : [{ name: "No guards", tone: "good", status: "satisfied", why: [] }]));
  });

  const lines = card("Lines", s.lines.length ? table({ rows: s.lines, columns: [
    { label: "Line", render: (l) => h("div", {}, h("strong", {}, l.action), " ",
      l.action === "supersede" ? h("span", {}, h("a", { href: itemLink(l.subject) }, l.subject), " → ", h("a", { href: itemLink(l.replacement) }, l.replacement), " in ") : null,
      h("a", { href: itemLink(l.item) }, l.item), l.effectivity.eff_date_from ? h("div.small.muted", {}, `from ${l.effectivity.eff_date_from}`) : null) },
    { label: "Status per view", render: (l) => h("div.stack-sm", {}, Object.entries(l.views).map(([v, e]) => h("div.row", {},
      h("span.small", { style: { width: "92px" } }, viewLabel(v)), badge(e.status),
      e.release ? h("a.small", { href: link("/releases/" + e.release) }, e.release) : null,
      e.reason ? h("span.small.muted", {}, e.reason) : null,
      e.work ? h("span.small", {}, e.work.overdue ? badge("overdue", "overdue") : null, ` ${e.work.team.split(":")[1]} · ${e.work.state}`) : null))) },
  ] }) : empty("No lines you can see."), { flush: true, count: s.lines.length });

  const evidence = card("Evidence", table({ rows: s.evidence, empty: "No evidence yet.", columns: [
    { label: "Kind", render: (e) => tag(e.kind.replace(/_/g, " ")) },
    { label: "Line / view", render: (e) => [e.line ? (s.lines.find((l) => l.line === e.line)?.item || "line") : "whole change", e.view ? ` · ${viewLabel(e.view)}` : ""].join("") },
    { label: "Result", render: (e) => e.result ? badge(e.result === "pass" ? "satisfied" : "unsatisfied", e.result) : "—" },
  ] }), { flush: true, count: s.evidence.length });

  const tl = card("Timeline", timeline([...s.transitions].reverse().map((t) => ({
    title: `${cap(t.by)} → ${t.stage}`, when: t.at, tone: t.by === "approve" || t.by === "close" ? "good" : t.by === "reject" || t.by === "cancel" ? "bad" : "info",
    meta: `commit ${t.csn}`,
    detail: h("div.stack-sm", {}, h("div.row", {}, h("span.muted", {}, "by"), chain(t.chain), h("a.small", { href: link("/changesets/" + t.change_set) }, "change set")),
      t.signatures.length ? h("div.row", {}, h("span.muted", {}, "signed"), t.signatures.map(([a, m]) => h("span.row", {}, person(a), m === "dissent" ? tag("dissent", "bad") : null))) : null),
  }))));

  const work = card("Work", table({ rows: s.work, empty: "No work items.", columns: [
    { label: "Task", key: "task" }, { label: "Team", render: (w) => (w.team || "").split(":")[1] || "—" },
    { label: "Kind", render: (w) => tag(w.kind || "task", w.kind === "escalation" ? "warn" : "neutral") },
    { label: "State", render: (w) => (w.overdue ? badge("overdue", "Overdue") : badge(w.state)) },
    { label: "Due", render: (w) => when(w.due), nowrap: true },
  ] }), { flush: true, count: s.work.filter((w) => w.state === "open" || w.state === "claimed").length,
    foot: h("span.muted", {}, "Created and closed by the change driver from unmet guards. Closing a task never satisfies a guard.") });

  const record = s.record ? card("Sealed change record", kv([["Sealed at commit", String(s.record.csn)], ["Hash", h("code", {}, s.record.hash)]]),
    { foot: h("span.muted", {}, "Recomputed and checked with the commit history by Verify.") }) : null;

  return h("div", {}, head,
    h("div", { style: { marginBottom: "16px" } }, stagePath(s.path, s.stage, { overdue: s.overdue, finalStage: st.final })),
    h("div.split", {},
      h("div.stack", {}, readOnly ? null : card("Next", next.length ? h("div.stack", {}, next) : empty("Nothing can move from here.")), lines, evidence, work),
      h("div.stack", {}, tl, record)));
}

function cap(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : ""; }

function lineDialog(ctx, s, reload) {
  const form = intentForm("add_change_line", { change: s.number }, { label: s.number });
  const status = h("div");
  const d = dialog({ title: `Add a line to ${s.number}`, wide: true, body: h("div.stack", {}, form.el, status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Add line", { kind: "primary", onclick: async () => {
      let p; try { p = form.read(); } catch (e) { mount(status, notice("bad", e.message)); return; }
      try { const o = await quickChange(ctx, { purpose: `${s.number}: add line`, intents: [["add_change_line", p]] }); d.close(); if (o.committed) reload(); } catch { /* toast shown */ }
    } })] });
}

function evidenceDialog(ctx, s, reload) {
  const form = intentForm("record_change_evidence", { change: s.number }, { label: s.number, lines: s.lines });
  const status = h("div");
  const d = dialog({ title: `Record evidence on ${s.number}`, wide: true,
    intro: "Evidence is recorded by the role the stage model names and signed by the role it requires.",
    body: h("div.stack", {}, form.el, status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Record", { kind: "primary", onclick: async () => {
      let p; try { p = form.read(); } catch (e) { mount(status, notice("bad", e.message)); return; }
      try { const o = await quickChange(ctx, { purpose: `${s.number}: ${p.kind}`, intents: [["record_change_evidence", p]] }); d.close(); if (o.committed) reload(); } catch { /* toast shown */ }
    } })] });
}

function classifyDialog(ctx, s, reload) {
  const cls = h("select", { id: "c-class" }, ["minor", "major"].map((v) => h("option", { value: v, selected: v === s.classification }, v)));
  const track = h("select", { id: "c-track" }, ["fast", "full"].map((v) => h("option", { value: v, selected: v === s.track }, v)));
  const d = dialog({ title: `Classify ${s.number}`, intro: "The classification decides who must approve. You are recorded as the classifier.",
    body: h("div.form-grid", {}, h("div.field", {}, h("label", { for: "c-class" }, "Classification"), cls), h("div.field", {}, h("label", { for: "c-track" }, "Track"), track)),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Classify", { kind: "primary", onclick: async () => {
      try { const o = await quickChange(ctx, { purpose: `${s.number}: classify`, intents: [["set_attributes", { entity: s.number, assertions: { classification: cls.value, track: track.value } }]] }); d.close(); if (o.committed) reload(); } catch { /* toast */ }
    } })] });
}

// A transition is a change to the record (and a backward one is hard to undo): say what it does before drafting it.
function confirmTransition(s, n, go) {
  const d = dialog({ title: `${n.forward ? cap(n.transition) : cap(n.transition) + " " + s.number}?`,
    intro: n.forward ? `Moves ${s.number} to ${n.to}. The engine checks every guard again and asks for the signatures it needs.`
      : `Moves ${s.number} to ${n.to}. This is not the next step of the change; it needs the signatures listed and is recorded on the change for good.`,
    body: h("div", {}, `${s.number} · ${s.title}`),
    actions: [button("Keep it as it is", { onclick: () => d.close() }), button(`${cap(n.transition)} → ${n.to}`, { kind: n.forward ? "primary" : "danger", onclick: () => { d.close(); go(); } })] });
}
