// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Item page (object page): identity header with configuration context, tabs, and actions offered by the engine's own
// discovery. Every change starts a change set; nothing is edited in place.
import { h, mount } from "../dom.js";
import { get, post, enc } from "../api.js";
import { link, itemLink } from "../router.js";
import { value, viewLabel, stateLabel, qualification, who, date, effectivity } from "../format.js";
import { badge, tag, labels, card, empty, table, tabs, kv, treegrid, treeView, typeIcon, chain, person, when, button, dialog, toast, errorText, notice, loading } from "../ui.js";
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
    previewOf(item) ? h("a.thumb", { href: link("/items/" + enc(pn), { tab: "files" }), title: "Files" },
      h("img", { src: fileUrl(previewOf(item), state.asOf ? item.csn : null), alt: `Preview of ${pn}` })) : null,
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
    const byId = Object.fromEntries(item.files.map((f) => [f.id, f]));
    return mount(body, card("Files", table({ rows: item.files, empty: "No files.",
      columns: [
        { label: "", render: (f) => f.format === "png" ? h("img.file-thumb", { src: fileUrl(f, asOf.as_of ? item.csn : null), alt: f.name || "" }) : h("span.file-icon", {}, (f.format || "?").toUpperCase()) },
        { label: "Name", render: (f) => h("div", {}, h("a", { href: fileUrl(f, asOf.as_of ? item.csn : null), download: f.name || "" }, f.name || f.id),
          f.recipe ? h("div.small.muted", {}, `derived by ${f.recipe}`) : null,
          f.references?.length ? h("div.small.muted", {}, `references ${f.references.length} component files, pinned by hash`) : null) },
        { label: "Role", render: (f) => tag(f.role, f.role === "native" ? "info" : "neutral", f.role === "native" ? "The authored CAD model (only one person or agent edits it at a time)" : "Derived from the native model; regenerable") },
        { label: "Format", key: "format" },
        { label: "Size", render: (f) => (f.size ? `${(f.size / 1024).toFixed(1)} KB` : "—"), align: "right" },
        { label: "Checked out", render: (f) => f.lease ? h("span", {}, person(f.lease.holder), h("div.small.muted", {}, "until ", when(f.lease.expires))) : h("span.muted", {}, f.role === "native" ? "no" : "—") },
        { label: "Content hash", render: (f) => h("code", { title: f.content_hash }, (f.content_hash || "").slice(0, 12) + "…") }] }),
      { flush: true, foot: h("span.muted", {}, "Files live in the system of record's vault, addressed by content hash. A release seals the hashes of every file in its structure.") }));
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
  const layout = query.layout === "table" ? "table" : "tree";
  const layoutSeg = h("div.seg", { role: "group", "aria-label": "Layout" }, [["tree", "Tree"], ["table", "Table"]].map(([id, text]) =>
    h("button", { type: "button", "aria-pressed": String(id === layout), onclick: () => go({ layout: id }) }, text)));
  const controls = h("div.row", {}, layoutSeg, h("span.small.muted", {}, "View"), viewSel, seg, h("span.small.muted", {}, "Effectivity"), unit, dt, apply);
  let res;
  try {
    res = await get(`/api/items/${enc(ref)}/structure`, params);
  } catch (e) {
    return h("div.stack", {}, controls, notice("warn", "No structure", e.status === 404 ? "Nothing to show in this view and selection." : errorText(e)));
  }
  const title = h("span", {}, `${viewLabel(view)} · ${selection === "WORKING" ? "working" : "released"}`, query.unit ? ` · unit ${query.unit}` : "", query.date ? ` · on ${query.date}` : "");
  if (layout === "tree") return h("div.stack", {}, controls, structureTree(res, ref, view, title, ctx));
  const toNode = (n, key) => ({ key, ref: n.part_number || n.id, cells: [
    h("span.row", {}, h("a", { href: itemLink(n.part_number || n.id) }, n.part_number || n.id), labels(n.labels)),
    n.name || "—", n.qty !== undefined ? String(n.qty) : "", effectivity(n.effectivity) || h("span.muted", {}, "always"), n.station || "",
    n.pinned ? h("code", {}, n.pinned) : h("span.muted", {}, "working"), value(n.material), n.mass ? value(n.mass) : "" ],
    children: (n.children || []).map((c, i) => toNode(c, `${key}.${i}`)) });
  const grid = treegrid({ label: `Structure of ${ref}`, columns: [{ label: "Part number" }, { label: "Name" }, { label: "Qty", align: "right" },
    { label: "Effective" }, { label: "Station" }, { label: "Resolved from" }, { label: "Material" }, { label: "Mass" }], nodes: (res.tree.children || []).map((c, i) => toNode(c, String(i))),
    onActivate: (n) => navigate("/items/" + enc(n.ref)) });
  return h("div.stack", {}, controls,
    card(title,
      res.tree.children && res.tree.children.length ? grid.el : empty("No lines in this configuration."),
      { flush: true, action: h("div.row", {}, button("Expand all", { size: "sm", kind: "ghost", onclick: grid.expandAll }), button("Collapse", { size: "sm", kind: "ghost", onclick: grid.collapseAll }),
        h("a.small", { href: link("/compare", { root: ref }) }, "Compare…")),
        foot: h("span.muted", {}, `Resolved at commit ${res.csn}. Arrow keys move, → expands, ← collapses, Enter opens. Lines you may not see are not shown.`) }));
}


// The structure as a tree: the item at the root, every line a node with its type, revision, quantity, station and
// effectivity; the selected node's details beside it (preview, properties, its place in the structure).
const previews = new Map();
function structureTree(res, ref, view, title, ctx) {
  const plant = view.startsWith("manufacturing@");
  const rev = (n) => n.revision ? tag(`rev ${n.revision}`, n.pinned ? "info" : "neutral",
    n.pinned ? `Released ${n.pinned}` : `Last released revision ${n.revision}; the working item may have changed since`)
    : n.type === "ManufacturingKit" ? null : tag("not released", "warn");      // a kit is released with its plant MBOM
  const toNode = (n, key, path, total) => {
    const pn = n.part_number || n.id;
    const here = [...path, pn];
    const qty = n.qty === undefined ? 1 : n.qty;
    const eff = effectivity(n.effectivity);
    const label = h("span.tv-label", {}, typeIcon(n.type), h("span.tv-pn", {}, pn), n.name ? h("span.tv-name", {}, n.name) : null,
      n.qty !== undefined ? h("span.tv-qty", { title: "Quantity in its parent" }, `×${n.qty}`) : null, rev(n),
      plant && n.station ? tag(`@ ${n.station}`, "neutral", "Station") : null, eff ? tag(eff, "warn", "Effectivity") : null, labels(n.labels));
    return { key, ref: pn, node: n, path: here, total: total * qty, label, search: `${pn} ${n.name || ""}`,
      children: (n.children || []).map((c, i) => toNode(c, `${key}.${i}`, here, total * qty)) };
  };
  const root = toNode(res.tree, "root", [], 1);
  const details = h("div.tv-details");
  const tree = treeView({ label: `Structure of ${ref}`, nodes: [root], onSelect: (t) => showDetails(details, t, ctx, plant),
    onOpen: (t) => ctx.navigate("/items/" + enc(t.ref)) });
  const findBox = h("input.tv-find", { type: "search", placeholder: "Find in structure", "aria-label": "Find in structure" });
  const found = h("span.small.muted");
  findBox.addEventListener("input", () => { const n = tree.find(findBox.value); found.textContent = findBox.value.trim() ? `${n} found` : ""; });
  const head = h("div.row", {}, findBox, found);
  const treeCard = card(title, h("div.tv-wrap", {}, tree.el), { flush: true,
    action: h("div.row", {}, button("Expand all", { size: "sm", kind: "ghost", onclick: tree.expandAll }), button("Collapse", { size: "sm", kind: "ghost", onclick: tree.collapseAll }),
      h("a.small", { href: link("/compare", { root: ref }) }, "Compare…")),
    foot: h("span.muted", {}, `Resolved at commit ${res.csn}. Click a node for its details; double-click or Enter opens it. Arrow keys move, → expands, ← collapses. Lines you may not see are not shown.`) });
  queueMicrotask(() => tree.select("root"));
  return h("div.stack", {}, head, h("div.tv-layout", {}, treeCard, details));
}

async function showDetails(box, t, ctx, plant) {
  const n = t.node;
  const pn = t.ref;
  const img = h("div.tv-preview");
  const facts = [["Type", n.type || "—"],
    ["Revision", n.pinned ? h("span", {}, `${n.revision || "—"} · `, h("code", {}, n.pinned)) : n.revision ? `${n.revision} (last released; working item)` : "not released"],
    ["Name", n.name || "—"], ["Material", value(n.material)], ["Mass", n.mass ? value(n.mass) : "—"]];
  if (t.path.length > 1) {
    facts.push(["Quantity", `${n.qty ?? 1} in ${t.path[t.path.length - 2]}`]);
    if (t.path.length > 2) facts.push(["Total in " + t.path[0], String(t.total)]);
    facts.push(["Effective", effectivity(n.effectivity) || "always"]);
    if (plant) facts.push(["Station", n.station || "—"]);
  }
  if ((n.children || []).length) facts.push(["Lines below", String(n.children.length)]);
  mount(box, card(h("span.row", {}, typeIcon(n.type), h("strong", {}, pn)), h("div.stack", {}, img,
    h("div.tv-path", {}, t.path.map((p, i) => [i ? h("span.muted", {}, " › ") : null, h("a", { href: itemLink(p) }, p)])),
    kv(facts), labels(n.labels)),
    { action: h("div.row", {}, h("a.btn.sm", { href: itemLink(pn) }, "Open item"),
      h("a.btn.sm.ghost", { href: link("/items/" + enc(pn), { tab: "where" }) }, "Where used")) }));
  try {
    if (!previews.has(pn)) previews.set(pn, get(`/api/items/${enc(pn)}`).then((it) =>
      (it.files || []).find((f) => f.format === "png" && f.role === "rendition") || null).catch(() => null));
    const png = await previews.get(pn);
    if (png && box.contains(img)) mount(img, h("img", { src: `/api/files/${png.id}/content`, alt: `Preview of ${pn}`, loading: "lazy" }));
    else if (box.contains(img)) img.remove();
  } catch { img.remove(); }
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

// The item's preview image (a PNG rendition), and the mediated URL of any of its files.
function previewOf(item) {
  return (item.files || []).find((f) => f.role === "rendition" && f.format === "png");
}

function fileUrl(f, csn) {
  return `/api/files/${f.id}/content${csn ? `?csn=${csn}` : ""}`;   // "as of": the file as it was at that commit
}
