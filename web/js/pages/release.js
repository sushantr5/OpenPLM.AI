// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// A release: its identity, Merkle root and the released structure (resolved under the reader's permissions).
import { h } from "../dom.js";
import { get, enc } from "../api.js";
import { link, itemLink } from "../router.js";
import { viewLabel, value, dateTime } from "../format.js";
import { card, kv, tag, badge, treegrid, empty, labels } from "../ui.js";

export async function render(ctx) {
  const r = await get(`/api/releases/${enc(ctx.params.tag)}`);
  const toNode = (n, key) => ({ key, ref: n.part_number || n.id, cells: [
    h("span.row", {}, h("a", { href: itemLink(n.part_number || n.id) }, n.part_number || n.id), labels(n.labels)), n.name || "—",
    n.qty !== undefined ? String(n.qty) : "", n.station || "", n.pinned ? h("code", {}, n.pinned) : "" ],
    children: (n.children || []).map((c, i) => toNode(c, `${key}.${i}`)) });
  const grid = treegrid({ label: `Released structure ${r.tag}`, columns: [{ label: "Part number" }, { label: "Name" }, { label: "Qty", align: "right" },
    { label: "Station" }, { label: "Pinned release" }], nodes: (r.tree.children || []).map((c, i) => toNode(c, String(i))),
    onActivate: (n) => ctx.navigate("/items/" + enc(n.ref)) });
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("div.eyebrow", {}, "Release", badge("Committed", "immutable", "good")),
      h("h1", {}, r.tag), h("div.sub", {}, `${viewLabel(r.view)} · revision ${r.label}`))),
    h("div.split", {},
      card("Released structure", r.tree.children && r.tree.children.length ? grid.el : empty("No lines."), { flush: true,
        foot: h("span.muted", {}, "Lines you may not see are not shown; the Merkle root covers the full release.") }),
      card("Identity", kv([["Item", h("a", { href: itemLink(r.tree.part_number || r.definition) }, r.tree.part_number || r.definition)],
        ["View", viewLabel(r.view)], ["Commit", String(r.csn)], ["When", dateTime(r.at)],
        ["Accountable to", r.accountable_to ? h("a", { href: link("/releases/" + r.accountable_to) }, r.accountable_to) : "—"],
        ["Merkle root", h("code", { style: { overflowWrap: "anywhere" } }, r.merkle_root)]]))));
}
