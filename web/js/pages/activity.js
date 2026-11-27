// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Activity: recent commits the reader may see (every touched item visible, or the reader acted).
import { h } from "../dom.js";
import { get } from "../api.js";
import { link, itemLink } from "../router.js";
import { card, table, chain, when, person, tag } from "../ui.js";

export async function render(ctx) {
  const rows = await get("/api/activity", { limit: 60 });
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Activity"),
      h("div.sub", {}, "Commits to the record, newest first. Each is hash-chained to the one before."))),
    card(null, table({ rows, empty: "No activity you can see.", onRow: (a) => ctx.navigate("/changesets/" + a.change_set),
      columns: [
        { label: "Commit", key: "csn", align: "right" },
        { label: "Change", render: (a) => h("div", {}, h("a", { href: link("/changesets/" + a.change_set) }, a.purpose),
          a.change_number ? h("div.small", {}, h("a", { href: link("/changes/" + a.change_number) }, a.change_number)) : null) },
        { label: "By", render: (a) => chain(a.chain) },
        { label: "Signed by", render: (a) => (a.approvers.length ? a.approvers.map((p) => person(p)) : h("span.muted", {}, "—")) },
        { label: "Released", render: (a) => a.releases.map((r) => h("a", { href: itemLink(r) }, tag(r, "good"))) },
        { label: "When", render: (a) => when(a.at), nowrap: true },
      ] }), { flush: true }));
}
