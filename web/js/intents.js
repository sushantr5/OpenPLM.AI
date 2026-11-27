// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Declarative forms for the engine's intents. A form only shapes parameters; the engine validates, authorizes
// and computes obligations when the intent is drafted into a change set.
import { h } from "./dom.js";

const VIEW = { name: "view", label: "View", type: "text", placeholder: "engineering or manufacturing@A", default: "engineering" };

export const INTENTS = {
  create_part: {
    title: "Create a part", fields: [
      { name: "type", label: "Type", type: "select", options: ["MechanicalPart", "Assembly", "Document", "ManufacturingKit"], default: "MechanicalPart" },
      { name: "part_number", label: "Part number", type: "text", required: true, placeholder: "P-310" },
      { name: "name", label: "Name", type: "text", required: true, into: "assertions" },
      { name: "program", label: "Program", type: "text", default: "program:X" },
      { name: "mass", label: "Mass (kg)", type: "number", into: "assertions", quantity: "kg" },
      { name: "material", label: "Material", type: "text", into: "assertions" },
    ],
  },
  set_attributes: {
    title: "Edit properties", fields: [
      { name: "entity", label: "Item", type: "ref", required: true },
      { name: "__props", label: "Properties", type: "props" },
    ],
  },
  add_usage: {
    title: "Add a BOM line", fields: [
      { name: "parent", label: "Parent", type: "ref", required: true },
      { name: "child", label: "Child (part number or rel:TAG)", type: "text", required: true },
      { name: "qty", label: "Quantity", type: "number", required: true, default: 1 },
      { name: "slot", label: "Find number", type: "text" },
      VIEW,
      { name: "eff_from", label: "Effective from unit", type: "int" },
      { name: "eff_date_from", label: "Effective from date", type: "date" },
    ],
  },
  remove_usage: { title: "Remove a BOM line", fields: [{ name: "usage", label: "BOM line id", type: "text", required: true }] },
  supersede_part: {
    title: "Supersede a part", fields: [
      { name: "old", label: "Old part", type: "ref", required: true },
      { name: "new", label: "New part", type: "text", required: true },
      { name: "parents", label: "In assemblies (comma separated)", type: "list", required: true },
      { name: "eff_date_from", label: "Effective from date", type: "date" },
      { name: "eff_from", label: "or from unit", type: "int" },
      { name: "interchangeability", label: "Interchangeability", type: "select", options: ["TWO_WAY", "ONE_WAY", "NONE"], default: "TWO_WAY" },
    ],
  },
  release: {
    title: "Release", fields: [
      { name: "definition", label: "Item", type: "ref", required: true },
      VIEW,
      { name: "accountable_to", label: "Accountable to EBOM release (plant views)", type: "text", placeholder: "A-10:engineering:B" },
    ],
  },
  derive_mbom: {
    title: "Derive a plant MBOM", fields: [
      { name: "root", label: "Assembly", type: "ref", required: true },
      { name: "plant", label: "Plant", type: "text", required: true, placeholder: "A" },
      { name: "ebom_release", label: "From EBOM release", type: "text", required: true, placeholder: "A-10:engineering:B" },
      { name: "rules", label: "Plant rules (JSON: part number → kit or @station:X)", type: "json", required: true },
    ],
  },
  create_change: {
    title: "Create a change", fields: [
      { name: "number", label: "Change number", type: "text", required: true, placeholder: "ECN-204" },
      { name: "title", label: "Title", type: "text", required: true },
      { name: "reason", label: "Reason", type: "textarea", required: true, wide: true },
      { name: "program", label: "Program", type: "text", default: "program:X" },
      { name: "process", label: "Process", type: "text", default: "cm-basic" },
      { name: "coordinator", label: "Coordinator team", type: "text", default: "team:change-office" },
    ],
  },
  add_change_line: {
    title: "Add a line", fields: [
      { name: "change", label: "Change", type: "ref", required: true },
      { name: "item", label: "Item", type: "text", required: true },
      { name: "action", label: "Action", type: "select", options: ["revise", "supersede", "add", "remove", "release", "obsolete"], default: "revise" },
      { name: "views", label: "Views (comma separated)", type: "list", default: "engineering" },
      { name: "subject", label: "Subject (supersede)", type: "text" },
      { name: "replacement", label: "Replacement (supersede)", type: "text" },
      { name: "eff_date_from", label: "Effective from date", type: "date" },
    ],
  },
  record_change_evidence: {
    title: "Record evidence", fields: [
      { name: "change", label: "Change", type: "ref", required: true },
      { name: "kind", label: "Kind", type: "select", options: ["impact_analysis", "verification", "not_applicable"], default: "impact_analysis" },
      { name: "line", label: "Line (for line evidence)", type: "lineselect" },
      { name: "view", label: "View (for not applicable)", type: "text" },
      { name: "result", label: "Result", type: "select", options: ["", "pass", "fail"], default: "" },
      { name: "text", label: "Evidence", type: "textarea", wide: true, required: true },
    ],
  },
  advance_change: {
    title: "Advance", fields: [
      { name: "change", label: "Change", type: "ref", required: true },
      { name: "transition", label: "Transition", type: "text", required: true },
    ],
  },
};

// Build a form for `intent` with fixed values (e.g. the item the page is about). Returns { el, read() } where read()
// returns the params object or throws an Error naming the first missing field.
export function intentForm(intent, fixed = {}, ctx = {}) {
  const spec = INTENTS[intent];
  const inputs = {};
  const grid = h("div.form-grid");
  for (const f of spec.fields) {
    if (f.type === "ref" && fixed[f.name] !== undefined) {
      grid.append(h("div.field", {}, h("span.label", {}, f.label), h("div", {}, h("strong", {}, ctx.label || fixed[f.name]))));
      continue;
    }
    if (f.type === "props") {
      const rows = h("div.stack-sm");
      const props = Object.entries(ctx.spec || {}).filter(([p, s]) => !["part_number", "program", "labels", "plant", "status"].includes(p) && !s.system);
      const addRow = (prop = "", val = "") => {
        // Without the item's property list (e.g. "Add a step" before an item is known) the name is typed.
        const sel = props.length ? h("select", { "aria-label": "Property" }, h("option", { value: "" }, "Choose a property…"),
          props.map(([p, s]) => h("option", { value: p, selected: p === prop }, `${p}${s.group ? ` (${s.group})` : ""}`)))
          : h("input", { "aria-label": "Property", value: prop, placeholder: "property, e.g. thickness_mm" });
        const input = h("input", { "aria-label": "Value", value: val, placeholder: "new value" });
        const row = h("div.row", {}, sel, input, h("button.btn.ghost.sm", { type: "button", onclick: () => row.remove() }, "Remove"));
        row._read = () => {
          if (!sel.value) return null;
          const s = (ctx.spec || {})[sel.value] || {};
          return [sel.value, coerce(input.value, s)];
        };
        rows.append(row);
      };
      addRow();
      inputs.__props = rows;
      grid.append(h("div.field.wide", {}, h("span.label", {}, f.label), rows,
        h("div", {}, h("button.btn.ghost.sm", { type: "button", onclick: () => addRow() }, "+ Another property"))));
      continue;
    }
    let input;
    const id = `f-${intent}-${f.name}`;
    const value = fixed[f.name] ?? f.default ?? "";
    if (f.type === "select") input = h("select", { id }, f.options.map((o) => h("option", { value: o, selected: o === value }, o || "—")));
    else if (f.type === "lineselect") input = h("select", { id }, h("option", { value: "" }, "— whole change —"),
      (ctx.lines || []).map((l) => h("option", { value: l.line }, `${l.action} ${l.item}`)));
    else if (f.type === "textarea" || f.type === "json") input = h("textarea", { id, placeholder: f.placeholder || (f.type === "json" ? "{\"H-100\": \"K-1\"}" : "") }, typeof value === "object" ? JSON.stringify(value) : value);
    else input = h("input", { id, type: f.type === "number" || f.type === "int" ? "number" : f.type === "date" ? "date" : "text",
      step: f.type === "number" ? "any" : null, value, placeholder: f.placeholder || null, required: f.required || null });
    inputs[f.name] = input;
    grid.append(h("div.field", { class: f.wide || f.type === "json" || f.type === "textarea" ? "wide" : "" },
      h("label", { for: id }, f.label + (f.required ? " *" : "")), input));
  }
  function read() {
    const params = {};
    for (const f of spec.fields) {
      if (f.type === "ref" && fixed[f.name] !== undefined) { params[f.name] = fixed[f.name]; continue; }
      if (f.type === "props") {
        const assertions = {};
        for (const row of inputs.__props.children) { const r = row._read && row._read(); if (r) assertions[r[0]] = r[1]; }
        if (!Object.keys(assertions).length) throw new Error("Choose at least one property to change");
        params.assertions = assertions;
        continue;
      }
      const raw = inputs[f.name].value.trim();
      if (!raw) { if (f.required) throw new Error(`${f.label} is required`); continue; }
      let v = raw;
      if (f.type === "number") v = Number(raw);
      if (f.type === "int") v = parseInt(raw, 10);
      if (f.type === "list") v = raw.split(",").map((x) => x.trim()).filter(Boolean);
      if (f.type === "json") { try { v = JSON.parse(raw); } catch { throw new Error(`${f.label} is not valid JSON`); } }
      if (f.quantity) v = { value: Number(raw), unit: f.quantity };
      if (f.into) { params[f.into] = params[f.into] || {}; params[f.into][f.name] = v; } else params[f.name] = v;
    }
    return params;
  }
  return { el: grid, read };
}

export function coerce(raw, spec) {
  const t = (spec || {}).type;
  if (raw === "") return null;
  if (t === "number") return Number(raw);
  if (t === "int") return parseInt(raw, 10);
  if (t === "bool") return raw === "true" || raw === "yes";
  if (t === "quantity") return { value: Number(raw), unit: spec.unit || "" };
  if (t === "list") return raw.split(",").map((x) => x.trim()).filter(Boolean);
  if (!t && /^-?\d+(\.\d+)?$/.test(raw.trim())) return Number(raw);   // a typed property with no schema at hand
  return raw;
}
