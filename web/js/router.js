// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Hash router: #/items/A-10?tab=structure -> { name: "item", params: { ref: "A-10" }, query: { tab: "structure" } }.
// Pure parsing (no DOM) so it can be unit-tested.

const ROUTES = [
  ["home", /^\/?$/],
  ["home", /^\/home$/],
  ["search", /^\/search$/],
  ["item", /^\/items\/(?<ref>[^/]+)$/],
  ["changesets", /^\/changesets$/],
  ["changeset", /^\/changesets\/(?<cs>cs:[0-9a-f]+)$/],
  ["approvals", /^\/approvals$/],
  ["changes", /^\/changes$/],
  ["change", /^\/changes\/(?<ref>[^/]+)$/],
  ["work", /^\/work$/],
  ["releases", /^\/releases$/],
  ["release", /^\/releases\/(?<tag>[^/]+)$/],
  ["compare", /^\/compare$/],
  ["agents", /^\/agents$/],
  ["run", /^\/runs\/(?<id>run:[0-9a-f]+)$/],
  ["admin", /^\/admin(?:\/(?<section>[a-z-]+))?$/],
  ["activity", /^\/activity$/],
];

export function parse(hash) {
  const raw = (hash || "").replace(/^#/, "");
  const [path, qs] = raw.split("?", 2);
  const query = Object.fromEntries(new URLSearchParams(qs || ""));
  for (const [name, rx] of ROUTES) {
    const m = rx.exec(path || "/");
    if (m) {
      const params = {};
      for (const [k, v] of Object.entries(m.groups || {})) if (v !== undefined) params[k] = decodeURIComponent(v);
      return { name, params, query, path: path || "/" };
    }
  }
  return { name: "notfound", params: {}, query, path };
}

export function link(path, query) {
  const q = query ? new URLSearchParams(Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString() : "";
  return "#" + path + (q ? "?" + q : "");
}

export function itemLink(ref, query) {
  return link("/items/" + encodeURIComponent(ref), query);
}
