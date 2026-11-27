// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Releases: immutable, hashed snapshots, newest first.
import { h } from "../dom.js";
import { get } from "../api.js";
import { link, itemLink } from "../router.js";
import { viewLabel } from "../format.js";
import { card, table, when, tag } from "../ui.js";

export async function render(ctx) {
  const rows = await get("/api/releases", { limit: 100 });
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Releases"),
      h("div.sub", {}, "Each release pins its whole structure and is sealed by a Merkle root. Releases are never edited."))),
    card(null, table({ rows, empty: "No releases you can see.", onRow: (r) => ctx.navigate("/releases/" + r.tag),
      columns: [
        { label: "Release", render: (r) => h("a", { href: link("/releases/" + r.tag) }, h("strong", {}, r.tag)) },
        { label: "Item", render: (r) => h("a", { href: itemLink(r.part_number) }, r.part_number) },
        { label: "View", render: (r) => tag(viewLabel(r.view)) },
        { label: "Revision", key: "label" },
        { label: "Commit", key: "csn", align: "right" },
        { label: "When", render: (r) => when(r.at), nowrap: true },
      ] }), { flush: true }));
}
