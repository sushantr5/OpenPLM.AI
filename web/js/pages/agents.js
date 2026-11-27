// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Agents: the capabilities I requested or sponsor (all of them for a platform admin), with a kill switch.
import { h } from "../dom.js";
import { get, post } from "../api.js";
import { link } from "../router.js";
import { badge, tag, card, table, when, person, button, dialog, toast, errorText, kv } from "../ui.js";

export async function render(ctx) {
  const [rows, runs] = await Promise.all([get("/api/capabilities"), get("/api/agents/runs")]);
  const me = ctx.state.me;
  const reload = () => ctx.navigate("/agents", { t: Date.now() });
  const revoke = (c) => {
    const d = dialog({ title: "Revoke capability", intro: "The agent loses this authority from the next decision on, including commits of change sets it already drafted.",
      body: kv([["Agent", person(c.holder)], ["Purpose", c.purpose], ["Intents", c.intents.join(", ")]]),
      actions: [button("Cancel", { onclick: () => d.close() }), button("Revoke", { kind: "danger", onclick: async () => {
        try { await post(`/api/capabilities/${c.id}/revoke`); d.close(); toast("Revoked", "good"); reload(); } catch (e) { toast(errorText(e), "bad"); }
      } })] });
  };
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Agents"),
      h("div.sub", {}, `Agents act only through purpose-bound, expiring capabilities and never sign. ${me.agents.length ? `You sponsor: ${me.agents.join(", ")}.` : "You sponsor no agents."} Delegate work from the Work page.`))),
    card("Runs", table({ rows: runs, empty: "No agent runs you delegated or sponsor. Delegate a work item from Work.",
      onRow: (r) => ctx.navigate("/runs/" + r.id),
      columns: [
        { label: "Agent", render: (r) => person(r.agent) },
        { label: "Task", render: (r) => h("a", { href: link("/runs/" + r.id) }, r.task || r.id) },
        { label: "For", render: (r) => person(r.requester) },
        { label: "State", render: (r) => badge(r.state) },
        { label: "Change set", render: (r) => r.change_set ? h("a", { href: link("/changesets/" + r.change_set) }, h("code.small", {}, r.change_set)) : "—" },
        { label: "Started", render: (r) => when(r.started), nowrap: true },
      ] }), { flush: true, count: runs.length }),
    card("Capabilities", table({ rows, empty: "No capabilities you requested or sponsor.",
      columns: [
        { label: "Agent", render: (c) => person(c.holder) },
        { label: "Purpose", key: "purpose" },
        { label: "May", render: (c) => h("div.chips", {}, c.intents.map((i) => tag(i))) },
        { label: "Scope", render: (c) => h("code.small", {}, (c.write_scope || []).map((s) => s.kind === "program" ? s.program : s.kind === "view" ? s.view : s.kind).join(", ")) },
        { label: "Sponsor", render: (c) => person(c.sponsor) },
        { label: "Status", render: (c) => badge(c.status) },
        { label: "Expires", render: (c) => when(c.exp), nowrap: true },
        { label: "", render: (c) => c.status === "active" ? button("Revoke", { size: "sm", kind: "danger", onclick: () => revoke(c) }) : null },
      ] }), { flush: true, foot: h("span.muted", {}, "Agents work through the MCP surface; their drafts appear in their sponsor's change sets.") }));
}
