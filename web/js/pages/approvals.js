// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Approvals: the worklist of change sets that need this person's signature, with the reason for each.
import { h } from "../dom.js";
import { get } from "../api.js";
import { link } from "../router.js";
import { qualification } from "../format.js";
import { badge, tag, card, table, chain, when, notice } from "../ui.js";

export async function render(ctx) {
  const rows = await get("/api/inbox");
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Approvals"),
      h("div.sub", {}, "Change sets that need your signature: you hold a qualification an obligation still needs, you are not in the actor chain, and you may read everything they touch."))),
    ctx.state.me.kind !== "human" ? notice("info", "Only people sign") : null,
    card(null, table({ rows, empty: "Nothing needs your signature right now.", onRow: (r) => ctx.navigate("/changesets/" + r.change_set),
      columns: [
        { label: "Change set", render: (r) => h("div", {}, h("a", { href: link("/changesets/" + r.change_set) }, r.purpose),
          h("div.small.muted", {}, r.intents.join(", "))) },
        { label: "Change", render: (r) => r.change_number ? h("a", { href: link("/changes/" + r.change_number) }, r.change_number) : "—" },
        { label: "Needs you as", render: (r) => r.needs_you_for.map((q) => tag(qualification(q), "info")) },
        { label: "Drafted by", render: (r) => chain(r.chain) },
        { label: "Risk", render: (r) => tag(r.risk_tier || "—", r.risk_tier === "T3" ? "bad" : r.risk_tier === "T2" ? "warn" : "neutral") },
        { label: "Signed", render: (r) => String(r.signed), align: "right" },
        { label: "State", render: (r) => badge(r.state) },
        { label: "Waiting", render: (r) => when(r.opened_at), nowrap: true },
      ] }), { flush: true }));
}
