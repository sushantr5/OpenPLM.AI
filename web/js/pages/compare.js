// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Compare one structure under two configuration contexts (e.g. last year vs today), under the reader's permissions.
import { h, mount } from "../dom.js";
import { get } from "../api.js";
import { itemLink } from "../router.js";
import { value, viewLabel } from "../format.js";
import { card, table, tag, button, notice, errorText, empty, kv } from "../ui.js";

function contextForm(prefix, q) {
  const f = (name, attrs) => h("input", { id: `${prefix}-${name}`, value: q[`${prefix}_${name}`] || "", ...attrs });
  const sel = h("select", { id: `${prefix}-selection` }, ["RELEASED", "WORKING"].map((s) => h("option", { value: s, selected: (q[`${prefix}_selection`] || "RELEASED") === s }, s)));
  const fields = { view: f("view", { placeholder: "engineering" }), selection: sel, as_of: f("as_of", { type: "date" }), date: f("date", { type: "date" }),
    unit: f("unit", { type: "number" }) };
  const el = h("div.form-grid", {},
    h("div.field", {}, h("label", { for: `${prefix}-view` }, "View"), fields.view),
    h("div.field", {}, h("label", { for: `${prefix}-selection` }, "Selection"), sel),
    h("div.field", {}, h("label", { for: `${prefix}-as_of` }, "Record as of"), fields.as_of),
    h("div.field", {}, h("label", { for: `${prefix}-date` }, "Effective on"), fields.date),
    h("div.field", {}, h("label", { for: `${prefix}-unit` }, "Unit"), fields.unit));
  const read = () => Object.fromEntries(Object.entries(fields).map(([k, i]) => [k, i.value.trim()]).filter(([, v]) => v));
  return { el, read };
}

export async function render(ctx) {
  const q = ctx.query;
  const root = h("input", { id: "c-root", value: q.root || "A-10", placeholder: "A-10" });
  const left = contextForm("l", q), right = contextForm("r", { r_selection: "WORKING", ...q });
  const mode = h("select", { id: "c-mode" }, [["lines", "Lines"], ["totals", "Rolled-up totals"]].map(([v, l]) => h("option", { value: v, selected: (q.mode || "lines") === v }, l)));
  const run = () => {
    const query = { root: root.value.trim(), mode: mode.value };
    for (const [k, v] of Object.entries(left.read())) query[`l_${k}`] = v;
    for (const [k, v] of Object.entries(right.read())) query[`r_${k}`] = v;
    ctx.navigate("/compare", query);
  };
  let result = empty("Choose a structure and two contexts.", "For example: the released structure as of last year, against today's.");
  if (q.root) {
    const ctxOf = (p) => { const o = {}; for (const k of ["view", "selection", "as_of", "date", "unit"]) if (q[`${p}_${k}`]) o[k] = k === "unit" ? Number(q[`${p}_${k}`]) : q[`${p}_${k}`]; return o; };
    try {
      const c = await get("/api/compare", { root: q.root, mode: q.mode || "lines", left: JSON.stringify(ctxOf("l")), right: JSON.stringify(ctxOf("r")) });
      const keyCol = { label: "Line", render: (x) => h("a", { href: itemLink(x.part_number || x.key) }, x.key) };
      result = h("div.stack", {},
        h("div.grid.grid-3", {}, ...[["Added", c.summary.added, "good"], ["Removed", c.summary.removed, "bad"], ["Changed", c.summary.changed, "warn"]].map(([l, n, t]) =>
          h("div.card.tile", { class: n ? t : "" }, h("div.num", {}, String(n)), h("div.lbl", {}, l)))),
        card("Added", table({ rows: c.added, empty: "Nothing added.", columns: [keyCol, { label: "Qty", key: "qty", align: "right" }] }), { flush: true }),
        card("Removed", table({ rows: c.removed, empty: "Nothing removed.", columns: [keyCol, { label: "Qty", key: "qty", align: "right" }] }), { flush: true }),
        card("Changed", table({ rows: c.changed, empty: "Nothing changed.", columns: [keyCol,
          { label: "Differences", render: (x) => h("div", {}, Object.entries(x.changes).map(([f, v]) => h("div.small", {}, h("code", {}, f), " ",
            f === "props" ? Object.entries(v).map(([p, [a, b]]) => `${p}: ${value(a)} → ${value(b)}`).join("; ") : `${value(v[0])} → ${value(v[1])}`))) }] }), { flush: true }),
        h("div.small.muted", {}, `Left resolved at commit ${c.left.resolved_csn}, right at commit ${c.right.resolved_csn}. Compare hash ${c.compare_hash.slice(0, 16)}…  Lines you may not see appear on neither side.`));
    } catch (e) { result = notice(e.status === 404 ? "warn" : "bad", e.status === 404 ? "Not found in one of the contexts" : "Compare failed", errorText(e)); }
  }
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Compare configurations"),
      h("div.sub", {}, "One structure under two contexts: the record as of a date, the date or unit it applies to, working or released."))),
    card(null, h("div.stack", {},
      h("div.form-grid", {}, h("div.field", {}, h("label", { for: "c-root" }, "Structure"), root), h("div.field", {}, h("label", { for: "c-mode" }, "Mode"), mode)),
      h("div.grid.grid-2", {}, h("div.stack-sm", {}, h("h3", {}, "Left"), left.el), h("div.stack-sm", {}, h("h3", {}, "Right"), right.el)),
      h("div", {}, button("Compare", { kind: "primary", onclick: run })))),
    h("div", { style: { marginTop: "16px" } }, result));
}
