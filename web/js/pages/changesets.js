// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// My change sets: open drafts of mine and of the agents I sponsor, and a way to start a new one.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link } from "../router.js";
import { badge, tag, card, table, person, when, button, dialog, toast, errorText, notice } from "../ui.js";

export async function render(ctx) {
  const rows = await get("/api/changesets");
  const me = ctx.state.me.principal;
  const start = button("New change set", { kind: "primary", onclick: () => newDialog(ctx) });
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "My change sets"),
      h("div.sub", {}, "Drafts are private branches. Nothing reaches the record until a change set is checked, signed and committed.")), start),
    card(null, table({ rows, empty: "No open change sets.", onRow: (r) => ctx.navigate("/changesets/" + r.change_set),
      columns: [
        { label: "Purpose", render: (r) => h("div", {}, h("a", { href: link("/changesets/" + r.change_set) }, r.purpose),
          h("div.small.muted", {}, r.intents.join(", ") || "no steps yet")) },
        { label: "Change", render: (r) => r.change_number ? h("a", { href: link("/changes/" + r.change_number) }, r.change_number) : "—" },
        { label: "Drafted by", render: (r) => r.principal === me ? "you" : person(r.principal) },
        { label: "State", render: (r) => badge(r.state) },
        { label: "Risk", render: (r) => r.risk_tier ? tag(r.risk_tier) : "—" },
        { label: "Signed", render: (r) => `${r.signed} / ${r.obligations.filter((o) => o.kind === "approval").length}`, align: "right" },
        { label: "Behind", render: (r) => (r.behind_head ? `${r.behind_head} commits` : "current"), align: "right" },
        { label: "Opened", render: (r) => when(r.opened_at), nowrap: true },
      ] }), { flush: true }));
}

export function newDialog(ctx, preset = {}) {
  const purpose = h("input", { id: "n-purpose", value: preset.purpose || "", required: true, placeholder: "What and why, e.g. thicker wall on H-100" });
  const change = h("input", { id: "n-change", value: preset.change || "", placeholder: "ECN-201 (optional)" });
  const status = h("div");
  const ok = button("Open change set", { kind: "primary", onclick: async () => {
    if (!purpose.value.trim()) { mount(status, notice("bad", "A purpose is required")); return; }
    try {
      const { change_set } = await post("/api/changesets", { purpose: purpose.value.trim(), change: change.value.trim() || undefined });
      d.close(); ctx.refreshCounts(); ctx.navigate("/changesets/" + change_set); toast("Change set opened: add steps");
    } catch (e) { mount(status, notice("bad", "Could not open it", errorText(e))); }
  } });
  const d = dialog({ title: "New change set", intro: "Bind it to a change to touch released content within that change's lines.",
    body: h("div.stack", {}, h("div.field", {}, h("label", { for: "n-purpose" }, "Purpose *"), purpose),
      h("div.field", {}, h("label", { for: "n-change" }, "Under change"), change), status),
    actions: [button("Cancel", { onclick: () => d.close() }), ok] });
}
