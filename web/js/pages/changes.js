// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Changes (ECNs): a list report by stage, and a way to start one.
import { h, mount } from "../dom.js";
import { get } from "../api.js";
import { link } from "../router.js";
import { stateLabel } from "../format.js";
import { badge, tag, card, table, when, button, dialog, notice, empty } from "../ui.js";
import { intentForm } from "../intents.js";
import { quickChange } from "../flow.js";

export async function render(ctx) {
  const rows = await get("/api/changes");
  const stage = ctx.query.stage || "open";
  const stages = [...new Set(rows.map((r) => r.stage))];
  const filtered = rows.filter((r) => stage === "all" || (stage === "open" ? !r.final : stage === "overdue" ? r.overdue : r.stage === stage));
  const chips = h("div.chips", { role: "group", "aria-label": "Filter by stage" },
    [["open", "Open"], ["overdue", "Overdue"], ...stages.map((s) => [s, stateLabel(s)]), ["all", "All"]].map(([id, label]) =>
      h("button.chip", { type: "button", "aria-pressed": String(id === stage), onclick: () => ctx.navigate("/changes", { stage: id }) },
        label, " ", h("span.muted", {}, String(rows.filter((r) => id === "all" || (id === "open" ? !r.final : id === "overdue" ? r.overdue : r.stage === id)).length)))));
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Changes"),
      h("div.sub", {}, "Engineering changes and where each one stands. Stages move only by explicit, guarded transitions.")),
      button("New change", { kind: "primary", onclick: () => createDialog(ctx) })),
    h("div", { style: { marginBottom: "12px" } }, chips),
    card(null, table({ rows: filtered, empty: "No changes in this view.", onRow: (r) => ctx.navigate("/changes/" + r.number),
      columns: [
        { label: "Change", render: (r) => h("a", { href: link("/changes/" + r.number) }, h("strong", {}, r.number)) },
        { label: "Title", key: "title" },
        { label: "Stage", render: (r) => badge(r.final ? "closed" : "open", stateLabel(r.stage), r.final ? "neutral" : "info") },
        { label: "Due", render: (r) => r.overdue ? badge("overdue", "Overdue") : when(r.due), nowrap: true },
        { label: "Class", render: (r) => [r.classification ? tag(r.classification, r.classification === "major" ? "warn" : "neutral") : null, r.track ? tag(r.track) : null] },
        { label: "Lines", key: "lines", align: "right" },
        { label: "Coordinator", render: (r) => r.coordinator ? r.coordinator.split(":")[1] : "—" },
      ] }), { flush: true }));
}

function createDialog(ctx) {
  const change = intentForm("create_change");
  const line = intentForm("add_change_line", { change: "(this change)" }, { label: "this change" });
  const status = h("div");
  const ok = button("Create change", { kind: "primary", onclick: async () => {
    let cp, lp;
    try { cp = change.read(); lp = line.read(); } catch (e) { mount(status, notice("bad", e.message)); return; }
    lp.change = cp.number;
    try {
      const out = await quickChange(ctx, { purpose: `${cp.number}: create`, intents: [["create_change", cp], ["add_change_line", lp]] });
      d.close();
      if (out.committed) ctx.navigate("/changes/" + cp.number);
    } catch (e) { /* toast shown */ }
  } });
  const d = dialog({ title: "New change", wide: true, intro: "A change starts as a draft with at least one line. Submit it when the request is complete.",
    body: h("div.stack", {}, change.el, h("h3", {}, "First line"), line.el, status),
    actions: [button("Cancel", { onclick: () => d.close() }), ok] });
}
