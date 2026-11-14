// Item page (object page): identity header with configuration context, tabs, and actions offered by the engine's own
// discovery. Every change starts a change set; nothing is edited in place.
import { h, mount } from "../dom.js";
import { get, post, enc } from "../api.js";
import { link, itemLink } from "../router.js";
import { value, viewLabel, stateLabel, qualification, who, date, effectivity } from "../format.js";
import { badge, tag, labels, card, empty, table, tabs, kv, treegrid, chain, person, when, button, dialog, toast, errorText, notice, loading } from "../ui.js";
import { intentForm, INTENTS } from "../intents.js";

const ACTIONS = [["set_attributes", "Edit properties"], ["add_usage", "Add BOM line"], ["supersede_part", "Supersede"], ["release", "Release"]];

export async function render(ctx) {
  const { params, query, state, navigate } = ctx;
  const ref = params.ref;
  const asOf = state.asOf ? { as_of: state.asOf } : {};
  const item = await get(`/api/items/${enc(ref)}`, asOf);
  const pn = item.props.part_number || item.id;
  const tab = query.tab || "overview";
  const latest = {};
  for (const r of item.releases) latest[r.view] = r;
  const isDef = ["MechanicalPart", "Assembly", "Document", "ManufacturingKit"].includes(item.type);

  const actionBar = h("div.row");
  if (!state.asOf && isDef) {
    for (const [intent, label] of ACTIONS) {
      const a = item.actions[intent];
      if (!a || a.result === "DENIED") continue;
      const needs = a.result === "CONDITIONAL" ? (a.obligations || []).filter((o) => o.kind === "approval").map((o) => qualification(o.qualification)) : [];
      const hint = [needs.length ? `needs a signature: ${needs.join(", ")}` : "no signature needed", a.requires_change ? "only under an approved change" : null].filter(Boolean).join("; ");
      actionBar.append(button(label, { kind: intent === "set_attributes" ? "primary" : "", title: hint,
        onclick: () => draftDialog(ctx, item, intent) }));
    }
    if (!actionBar.children.length) actionBar.append(h("span.muted.small", {}, "You may read this item but not change it."));
  }

  const head = h("div.page-head", {},
    h("div.title", {},
      h("div.eyebrow", {}, h("span", {}, item.type), item.props.program ? tag(item.props.program.replace("program:", "program ")) : null,
        labels(item.props.labels), item.props.plant ? tag(item.props.plant) : null),
      h("h1", {}, pn, h("span.muted", { style: { fontWeight: 500 } }, item.props.name ? ` · ${item.props.name}` : "")),
      h("div.row", { style: { marginTop: "8px" } }, Object.keys(latest).length ? Object.values(latest).map((r) =>
        h("a", { href: link("/releases/" + r.tag) }, badge("Committed", `${viewLabel(r.view)} ${r.label}`, "good"))) : tag("not released"),
        h("span.small.muted", {}, `record at commit ${item.csn}`))),
    actionBar);

  const counts = { structure: null, releases: item.releases.length, changes: item.changes.length, files: item.files.length };
  const bar = tabs([
    { id: "overview", label: "Overview" },
    { id: "structure", label: "Structure" },
    { id: "where", label: "Where used" },
    { id: "releases", label: "Releases", count: counts.releases },
    { id: "changes", label: "Changes", count: counts.changes },
    { id: "files", label: "Files", count: counts.files },
    { id: "history", label: "History" },
  ], tab, (t) => navigate("/items/" + enc(ref), { tab: t }));
  const body = h("div", { role: "tabpanel", "aria-labelledby": `tab-${tab}` }, loading());
  fill(body, tab, item, ctx, asOf).catch((e) => mount(body, notice(e.status === 404 ? "warn" : "bad", e.status === 404 ? "Not found" : "Could not load", errorText(e))));
  return h("div", {}, head, bar, body);
}

async function fill(body, tab, item, ctx, asOf) {
  const ref = item.props.part_number || item.id;
  if (tab === "overview") return mount(body, overview(item));
  if (tab === "structure") return mount(body, await structure(item, ctx, asOf));
  if (tab === "where") {
    const w = await get(`/api/items/${enc(ref)}/where-used`);
    return mount(body, card("Used in", table({ rows: w.used_in, empty: "Not used in any assembly you can see.",
      columns: [{ label: "Parent", render: (u) => h("a", { href: itemLink(u.part_number || u.id) }, u.part_number || u.id) },
        { label: "View", render: (u) => viewLabel(u.view) }] }), { flush: true }));
  }
  if (tab === "releases") {
    return mount(body, card("Releases", table({ rows: [...item.releases].reverse(), empty: "Not released.",
      columns: [{ label: "Release", render: (r) => h("a", { href: link("/releases/" + r.tag) }, r.tag) },
        { label: "View", render: (r) => viewLabel(r.view) }, { label: "Commit", key: "csn", align: "right" },
        { label: "When", render: (r) => when(r.at), nowrap: true }] }), { flush: true }));
  }
  if (tab === "changes") {
    return mount(body, card("Changes naming this item", table({ rows: item.changes, empty: "No change names this item.",
      onRow: (c) => ctx.navigate("/changes/" + c.number),
      columns: [{ label: "Change", render: (c) => h("a", { href: link("/changes/" + c.number) }, c.number) }, { label: "Title", key: "title" },
        { label: "Line", render: (c) => `${c.action}${c.role !== "item" ? ` (as ${c.role})` : ""}` },
        { label: "Views", render: (c) => (c.views || []).map(viewLabel).join(", ") }, { label: "Stage", render: (c) => badge("open", stateLabel(c.stage), "info") }] }), { flush: true }));
  }
  if (tab === "files") {
    return mount(body, card("Files", table({ rows: item.files, empty: "No files.",
      columns: [{ label: "Name", render: (f) => f.name || f.id }, { label: "Role", key: "role" }, { label: "Format", key: "format" },
        { label: "Size", render: (f) => (f.size ? `${f.size} B` : "—"), align: "right" },
        { label: "Content hash", render: (f) => h("code", { title: f.content_hash }, (f.content_hash || "").slice(0, 16) + "…") }] }), { flush: true }));
  }
  if (tab === "history") {
    const r = await get(`/api/items/${enc(ref)}/history`);
    const rows = [...r.rows].reverse();
    return mount(body, card("History", table({ rows, empty: "No history.",
      columns: [{ label: "Commit", key: "csn", align: "right" }, { label: "Property", render: (x) => h("code", {}, x.prop) },
        { label: "Value", render: (x) => value(x.value) },
        { label: "Change set", render: (x) => h("div", {}, h("a", { href: link("/changesets/" + x.change_set) }, x.purpose || x.change_set)) },
        { label: "By", render: (x) => h("div.row", {}, chain(x.chain), x.integrity === "agent-authored" ? tag("agent-authored", "agent") : null) },
        { label: "Approved by", render: (x) => x.approvers.length ? x.approvers.map((a) => person(a)) : h("span.muted", {}, "—") }] }),
      { flush: true, foot: h("span.muted", {}, "Every value is kept with the commit, actor chain and approvers that produced it. Nothing is overwritten.") }));
  }
}

function overview(item) {
  const groups = {};
  for (const [prop, v] of Object.entries(item.props)) {
    if (["labels"].includes(prop)) continue;
    const s = item.spec[prop] || {};
    const g = s.group || "";
    (groups[g] = groups[g] || []).push([prop, v, s]);
  }
  const facets = Object.entries(groups).sort(([a], [b]) => (a === "" ? -1 : b === "" ? 1 : a.localeCompare(b))).map(([g, props]) => {
    const owner = props[0][2].owner;
    return h("div.facet", {}, h("h4", {}, g ? `${g} facet` : "Properties", owner ? tag(`owned by ${owner}`, "info") : null),
      kv(props.sort(([a], [b]) => a.localeCompare(b)).map(([p, v, s]) => [p, h("span", {}, value(v), s.unit && typeof v !== "object" ? ` ${s.unit}` : "")])));
  });
  const missing = Object.entries(item.spec).filter(([p, s]) => s.required && (item.props[p] === undefined || item.props[p] === null)).map(([p]) => p);
  return h("div.grid.grid-2", {},
    h("div.stack", {}, facets, missing.length ? notice("warn", "Required properties missing", missing.join(", ")) : null),
    h("div.stack", {},
      card("Configuration", kv([["Views with a structure", item.views.map(viewLabel).join(", ") || "—"],
        ["Latest releases", item.releases.length ? [...new Set(item.releases.map((r) => r.view))].map((v) => {
          const r = [...item.releases].reverse().find((x) => x.view === v); return h("div", {}, h("a", { href: link("/releases/" + r.tag) }, r.tag));
        }) : "not released"],
        ["Read at commit", String(item.csn)]])),
      card("What you may do", actionsList(item.actions), { foot: h("span.muted", {}, "Decided by the engine for you, not by this page.") })));
}

function actionsList(actions) {
  const entries = Object.entries(actions || {});
  if (!entries.length) return empty("History is read-only.");
  return kv(entries.map(([intent, a]) => {
    const needs = (a.obligations || []).filter((o) => o.kind === "approval").map((o) => qualification(o.qualification));
    return [INTENTS[intent]?.title || intent.replace(/_/g, " "),
      h("span", {}, badge(a.result), needs.length ? h("span.small.muted", {}, ` needs ${needs.join(", ")}`) : null,
        a.requires_change ? h("div.small", {}, tag("needs an approved change", "warn", "Released content changes only under a change in implementation whose lines cover it")) : null,
        a.result === "DENIED" ? h("div.small.muted", {}, a.reason) : null)];
  }));
}

async function structure(item, ctx, asOf) {
  const { query, navigate } = ctx;
  const ref = item.props.part_number || item.id;
  // A plant kit has lines only in its plant's view: open there rather than on an empty engineering view.
  const plantView = item.type === "ManufacturingKit" ? item.views.find((v) => v !== "engineering") : null;
  const view = query.view || plantView || item.views[0] || "engineering";
  const selection = query.selection || "WORKING";
  const params = { view, selection, unit: query.unit, date: query.date, ...asOf };
  const go = (patch) => navigate("/items/" + enc(ref), { ...query, tab: "structure", ...patch });
  const viewSel = h("select", { "aria-label": "View", onchange: (e) => go({ view: e.target.value }) },
    (item.views.length ? item.views : ["engineering"]).map((v) => h("option", { value: v, selected: v === view }, viewLabel(v))));
  const seg = h("div.seg", { role: "group", "aria-label": "Selection" }, ["WORKING", "RELEASED"].map((s) =>
    h("button", { type: "button", "aria-pressed": String(s === selection), onclick: () => go({ selection: s }) }, s === "WORKING" ? "Working" : "Released")));
  const unit = h("input", { type: "number", placeholder: "unit", value: query.unit || "", "aria-label": "Unit effectivity", style: { width: "90px" } });
  const dt = h("input", { type: "date", value: query.date || "", "aria-label": "Date effectivity" });
  const apply = button("Apply", { size: "sm", onclick: () => go({ unit: unit.value, date: dt.value }) });
  const controls = h("div.row", {}, h("span.small.muted", {}, "View"), viewSel, seg, h("span.small.muted", {}, "Effectivity"), unit, dt, apply);
  let res;
  try {
    res = await get(`/api/items/${enc(ref)}/structure`, params);
  } catch (e) {
    return h("div.stack", {}, controls, notice("warn", "No structure", e.status === 404 ? "Nothing to show in this view and selection." : errorText(e)));
  }
  const toNode = (n, key) => ({ key, ref: n.part_number || n.id, cells: [
    h("span.row", {}, h("a", { href: itemLink(n.part_number || n.id) }, n.part_number || n.id), labels(n.labels)),
    n.name || "—", n.qty !== undefined ? String(n.qty) : "", effectivity(n.effectivity) || h("span.muted", {}, "always"), n.station || "",
    n.pinned ? h("code", {}, n.pinned) : h("span.muted", {}, "working"), value(n.material), n.mass ? value(n.mass) : "" ],
    children: (n.children || []).map((c, i) => toNode(c, `${key}.${i}`)) });
  const grid = treegrid({ label: `Structure of ${ref}`, columns: [{ label: "Part number" }, { label: "Name" }, { label: "Qty", align: "right" },
    { label: "Effective" }, { label: "Station" }, { label: "Resolved from" }, { label: "Material" }, { label: "Mass" }], nodes: (res.tree.children || []).map((c, i) => toNode(c, String(i))),
    onActivate: (n) => navigate("/items/" + enc(n.ref)) });
  return h("div.stack", {}, controls,
    card(h("span", {}, `${viewLabel(view)} · ${selection === "WORKING" ? "working" : "released"}`, query.unit ? ` · unit ${query.unit}` : "", query.date ? ` · on ${query.date}` : ""),
      res.tree.children && res.tree.children.length ? grid.el : empty("No lines in this configuration."),
      { flush: true, action: h("div.row", {}, button("Expand all", { size: "sm", kind: "ghost", onclick: grid.expandAll }), button("Collapse", { size: "sm", kind: "ghost", onclick: grid.collapseAll }),
        h("a.small", { href: link("/compare", { root: ref }) }, "Compare…")),
        foot: h("span.muted", {}, `Resolved at commit ${res.csn}. Arrow keys move, → expands, ← collapses, Enter opens. Lines you may not see are not shown.`) }));
}

// ------------------------------------------------------------------ drafting a change from the item page
export function draftDialog(ctx, item, intent) {
  const pn = item.props.part_number || item.id;
  const fixedKey = { set_attributes: "entity", add_usage: "parent", supersede_part: "old", release: "definition" }[intent];
  const form = intentForm(intent, { [fixedKey]: item.id }, { label: pn, spec: item.spec });
  const purpose = h("input", { id: "cs-purpose", value: `${INTENTS[intent].title} of ${pn}`, required: true });
  const openChanges = item.changes.filter((c) => c.stage === "implementation");
  const change = h("select", { id: "cs-change" }, h("option", { value: "" }, "— not under a change —"),
    openChanges.map((c) => h("option", { value: c.number, selected: openChanges.length === 1 }, `${c.number} · ${c.title}`)));
  const status = h("div");
  const go = button("Draft and check", { kind: "primary", onclick: async () => {
    let params;
    try { params = form.read(); } catch (e) { mount(status, notice("bad", e.message)); return; }
    go.disabled = true;
    try {
      const { change_set } = await post("/api/changesets", { purpose: purpose.value.trim(), change: change.value || undefined });
      try { await post(`/api/changesets/${change_set}/intents`, { intent, params }); }
      catch (e) { await post(`/api/changesets/${change_set}/abandon`).catch(() => {}); throw e; }   // no orphan draft
      await post(`/api/changesets/${change_set}/dry-run`);
      d.close();
      ctx.refreshCounts();
      ctx.navigate("/changesets/" + change_set);
      toast("Drafted. Review the check, then submit for signature.");
    } catch (e) {
      go.disabled = false;
      mount(status, notice("bad", "The engine refused the draft", errorText(e)));
    }
  } });
  const d = dialog({ title: `${INTENTS[intent].title} · ${pn}`, wide: true,
    intro: "Drafting opens a change set. Nothing changes in the record until it is checked, signed by whoever the engine requires, and committed.",
    body: h("div.stack", {},
      h("div.form-grid", {}, h("div.field", {}, h("label", { for: "cs-purpose" }, "Purpose *"), purpose),
        h("div.field", {}, h("label", { for: "cs-change" }, "Under change"), change,
          h("span.hint", {}, openChanges.length ? "Released content changes only under a change in implementation." : "No change in implementation names this item."))),
      form.el, status),
    actions: [button("Cancel", { onclick: () => d.close() }), go] });
}
