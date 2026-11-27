// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Work queue for my teams: items from reactions, the change driver and escalations. Completing an item records who
// did it; it never changes the record by itself.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link, itemLink } from "../router.js";
import { badge, tag, card, table, when, button, dialog, toast, errorText, notice, person, kv } from "../ui.js";
import { who } from "../format.js";

export async function render(ctx) {
  const closed = ctx.query.closed === "1";
  const rows = await get("/api/work", closed ? { closed: "1" } : {});
  const reload = () => ctx.navigate("/work", { closed: closed ? "1" : undefined, t: Date.now() });
  const claim = async (w) => { try { await post(`/api/work/${w.id}/claim`); toast("Claimed"); ctx.refreshCounts(); reload(); } catch (e) { toast(errorText(e), "bad"); } };
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Work"),
      h("div.sub", {}, `Teams: ${(ctx.state.me.teams || []).map((t) => t.split(":")[1]).join(", ") || "none"}. Items come from reactions, the change driver and escalations.`)),
      h("label.row.small", {}, h("input", { type: "checkbox", checked: closed, onchange: (e) => ctx.navigate("/work", { closed: e.target.checked ? "1" : undefined }) }), "Show closed")),
    card(null, table({ rows, empty: "No work for your teams.", rowClass: (w) => (w.overdue ? "late" : ""),
      columns: [
        { label: "Task", render: (w) => h("div", {}, w.task, h("div.small.muted", {},
          w.change_number ? h("a", { href: link("/changes/" + w.change_number) }, w.change_number) : null,
          w.part_number ? [" · ", h("a", { href: itemLink(w.part_number) }, w.part_number)] : null)) },
        { label: "Kind", render: (w) => tag(w.kind || "task", w.kind === "escalation" ? "warn" : "neutral") },
        { label: "Team", render: (w) => tag(w.team.split(":")[1]) },
        { label: "State", render: (w) => (w.overdue ? badge("overdue", "Overdue") : badge(w.state)) },
        { label: "Claimed by", render: (w) => h("div", {}, w.claimed_by ? person(w.claimed_by) : "—",
          w.run ? h("div.small", {}, h("a", { href: link("/runs/" + w.run.id) }, "agent run"), " ", badge(w.run.state)) : null) },
        { label: "Due", render: (w) => when(w.due), nowrap: true },
        { label: "", render: (w) => ["open", "claimed"].includes(w.state) ? h("div.row", {},
          w.state === "open" ? button("Claim", { size: "sm", onclick: () => claim(w) }) : null,
          w.kind !== "escalation" && !(w.claimed_by || "").startsWith("agent:") ? button("Delegate to an agent…", { size: "sm", onclick: () => delegateDialog(ctx, w) }) : null,
          button("Complete", { size: "sm", onclick: () => completeDialog(ctx, w, reload) })) : (w.note ? h("span.small.muted", {}, w.note) : null) },
      ] }), { flush: true }));
}

// Delegation: a capability shaped by the work item (purpose = the item, scope = its view), checked by the engine
// (team, sponsor, ceiling, write rights) when it is minted. The agent can draft and submit; it cannot sign.
async function delegateDialog(ctx, w) {
  let opts;
  try { opts = await get(`/api/work/${w.id}/delegation`); } catch (e) { toast(errorText(e), "bad"); return; }
  if (!opts.agents.length) { toast(`No agent is sponsored by someone in ${w.team}. An admin can add one.`, "bad"); return; }
  const agentSel = h("select", { id: "dg-agent" }, opts.agents.map((a) => h("option", { value: a.agent }, `${who(a.agent)} · ${a.config.replace("agentcfg:", "")} · sponsor ${who(a.sponsor)}`)));
  const intentsBox = h("div.chips");
  const drawIntents = () => {
    const a = opts.agents.find((x) => x.agent === agentSel.value);
    mount(intentsBox, a.ceiling.map((i) => h("label.row.small", { style: { gap: "4px" } },
      h("input", { type: "checkbox", value: i, checked: opts.suggested.includes(i) }), i)));
  };
  agentSel.addEventListener("change", drawIntents);
  drawIntents();
  const planners = h("div.stack-sm", {}, opts.planners.map((p, i) => h("label.row.small", { title: p.why || "" },
    h("input", { type: "radio", name: "dg-planner", value: p.name, checked: i === 0, disabled: !p.available }), p.label,
    p.available ? null : h("span.muted", {}, ` — ${p.why}`))));
  const budget = h("input", { id: "dg-budget", type: "number", min: "1", max: "500", value: "60" });
  const hours = h("input", { id: "dg-hours", type: "number", min: "0.25", max: "72", step: "0.25", value: "8" });
  const calls = h("input", { id: "dg-calls", type: "number", min: "1", max: "300", value: "80" });
  const notes = h("textarea", { id: "dg-notes", placeholder: "Optional: anything the agent should know (it cannot widen its authority)" });
  const status = h("div");
  const scope = opts.scope.view ? `${opts.scope.view} of ${opts.scope.root}` : (opts.scope.entities || []).join(", ");
  const d = dialog({ title: "Delegate to an agent", wide: true,
    intro: "You stay accountable for this work. The agent gets a capability for this item only; it drafts, checks and submits a change set, and a person with the required qualification signs it.",
    body: h("div.stack", {},
      kv([["Work item", w.task], ["Team", w.team], ["Where it may write", h("code", {}, scope)]]),
      h("div.field", {}, h("label", { for: "dg-agent" }, "Agent"), agentSel),
      h("div.field", {}, h("label", {}, "May draft (within its configuration)"), intentsBox),
      h("div.grid.grid-3", {}, h("div.field", {}, h("label", { for: "dg-budget" }, "Budget (objects it may touch)"), budget),
        h("div.field", {}, h("label", { for: "dg-calls" }, "Tool calls (at most)"), calls),
        h("div.field", {}, h("label", { for: "dg-hours" }, "Expires after (hours)"), hours)),
      h("div.field", {}, h("label", {}, "Planner"), planners),
      h("div.field", {}, h("label", { for: "dg-notes" }, "Instructions"), notes),
      notice("info", "What the agent cannot do", "Sign or approve anything, write outside the scope above, or exceed the budget. You or its sponsor can stop it or revoke the capability at any time."),
      status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Delegate", { kind: "primary", onclick: async () => {
      const intents = [...intentsBox.querySelectorAll("input:checked")].map((x) => x.value);
      const planner = (d.box.querySelector("input[name=dg-planner]:checked") || {}).value;
      try {
        const run = await post(`/api/work/${w.id}/delegate`, { agent: agentSel.value, intents, planner,
          max_objects: Number(budget.value), ttl_hours: Number(hours.value), max_calls: Number(calls.value),
          instructions: notes.value });
        d.close(); toast("Delegated: the agent is working", "good"); ctx.refreshCounts(); ctx.navigate("/runs/" + run.id);
      } catch (e) { mount(status, notice("bad", "Could not delegate", errorText(e))); }
    } })] });
}

function completeDialog(ctx, w, reload) {
  const cs = h("input", { id: "w-cs", placeholder: "cs:… (optional)" });
  const note = h("textarea", { id: "w-note", placeholder: "What was done" });
  const status = h("div");
  const d = dialog({ title: "Complete work item", intro: "Name the committed change set that did the work, if any. Completing never satisfies a guard by itself: only data in the record does.",
    body: h("div.stack", {}, h("div", {}, w.task), h("div.field", {}, h("label", { for: "w-cs" }, "Result change set"), cs),
      h("div.field", {}, h("label", { for: "w-note" }, "Note"), note), status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Complete", { kind: "primary", onclick: async () => {
      try { await post(`/api/work/${w.id}/complete`, { change_set: cs.value.trim() || null, note: note.value.trim() || null }); d.close(); toast("Completed"); ctx.refreshCounts(); reload(); }
      catch (e) { mount(status, notice("bad", "Could not complete it", errorText(e))); }
    } })] });
}
