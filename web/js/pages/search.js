// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Search: a list report over items the reader may see. Hidden items never appear, not even as a count.
import { h } from "../dom.js";
import { get } from "../api.js";
import { itemLink } from "../router.js";
import { stateLabel } from "../format.js";
import { card, table, empty, tag, button } from "../ui.js";

export async function render(ctx) {
  const q = (ctx.query.q || "").trim();
  const input = h("input", { type: "search", value: q, placeholder: "Part number or name", "aria-label": "Search", style: { flex: "1", minWidth: "240px" } });
  const go = () => ctx.navigate("/search", { q: input.value.trim() });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
  let results = empty("Type a part number or a name.", "Search covers items you may see; hidden items never appear.");
  if (q) {
    const res = await get("/api/search", { q, limit: 50 });
    results = card(`${res.count}${res.count_capped ? "+" : ""} result${res.count === 1 ? "" : "s"}`, table({ rows: res.rows, empty: "No item found.",
      onRow: (r) => ctx.navigate("/items/" + encodeURIComponent(r.part_number || r.entity_id)),
      columns: [
        { label: "Part number", render: (r) => h("a", { href: itemLink(r.part_number || r.entity_id) }, h("strong", {}, r.part_number)) },
        { label: "Name", key: "name" },
        { label: "Type", render: (r) => tag(r.type) },
        { label: "Status", render: (r) => r.status ? stateLabel(r.status) : "—" },
      ] }), { flush: true });
    setTimeout(() => input.focus(), 0);
  }
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Search"))),
    h("div.row", { style: { marginBottom: "16px" } }, input, button("Search", { kind: "primary", onclick: go })),
    results);
}
