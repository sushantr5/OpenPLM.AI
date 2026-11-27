// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Pure formatting helpers (no DOM), unit-tested with `node --test`.

export function who(principal) {
  if (!principal) return "";
  const [kind, rest] = principal.split(":", 2);
  if (!rest) return principal;
  if (kind === "agent") return rest.replace(/#\d+$/, "") + " (agent)";
  if (kind === "svc") return rest + " (service)";
  return rest;
}

export function initials(principal) {
  const name = who(principal).replace(/\s*\(.*\)$/, "");
  const parts = name.split(/[.\-_ ]+/).filter(Boolean);
  return ((parts[0]?.[0] || "?") + (parts[1]?.[0] || "")).toUpperCase();
}

export function qualification(q) {
  if (!q) return "";
  if (!Array.isArray(q)) return String(q);
  const [rel, obj] = q;
  const role = rel.replace(/_/g, " ");
  const scope = (obj || "").replace(/^(program|plant):/, "");
  return scope && scope !== "platform" ? `${role} · ${scope}` : role;
}

export function date(ts) {
  if (ts === null || ts === undefined) return "";
  const d = new Date(ts * 1000);
  return d.toISOString().slice(0, 10);
}

export function dateTime(ts) {
  if (ts === null || ts === undefined) return "";
  return new Date(ts * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
}

export function relative(ts, now = Date.now() / 1000) {
  if (ts === null || ts === undefined) return "";
  const s = Math.round(now - ts);
  const future = s < 0;
  const a = Math.abs(s);
  const units = [["d", 86400], ["h", 3600], ["min", 60]];
  for (const [u, n] of units) {
    if (a >= n) {
      const v = Math.floor(a / n);
      return future ? `in ${v} ${u}` : `${v} ${u} ago`;
    }
  }
  return future ? "in a moment" : "just now";
}

// Tone of a state for badges: one vocabulary across change sets, changes, guards and work items.
const TONES = {
  Committed: "good", Approved: "good", satisfied: "good", implemented: "good", done: "good", closed: "good",
  active: "good", ALLOWED: "good",
  Proposed: "info", UnderReview: "info", open: "info", claimed: "info", pending: "neutral", Draft: "neutral",
  CONDITIONAL: "info", not_applicable: "neutral", cancelled: "neutral", Abandoned: "neutral", expired: "neutral",
  warning: "warn", Stale: "warn", Conflicted: "warn", overdue: "bad",
  unsatisfied: "bad", Rejected: "bad", Denied: "bad", DENIED: "bad", revoked: "bad", rejected: "bad",
  // agent runs (agenthost): derived from the run's activity stream
  queued: "neutral", running: "info", waiting_review: "warn", handed_back: "warn", stopped: "neutral",
  failed: "bad", interrupted: "warn",
};

export function tone(state) {
  return TONES[state] || "neutral";
}

export function stateLabel(state) {
  const labels = { UnderReview: "Under review", not_applicable: "Not applicable", ALLOWED: "Allowed",
    CONDITIONAL: "Needs approval", DENIED: "Not allowed", waiting_review: "Waiting for signatures",
    handed_back: "Handed back", running: "Working" };
  if (labels[state]) return labels[state];
  if (!state) return "";
  return String(state).charAt(0).toUpperCase() + String(state).slice(1).replace(/_/g, " ");
}

export function value(v) {
  if (v === null || v === undefined || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.map((x) => (x && typeof x === "object" ? item(x) : x)).join(", ") : "—";
  if (typeof v === "object" && "value" in v) return `${v.value} ${v.unit || ""}`.trim();
  if (typeof v === "object") return JSON.stringify(v);
  if (typeof v === "boolean") return v ? "yes" : "no";
  return String(v);
}

// One element of a list value: a CAD file reference reads as "file e:… @ hash"; anything else as JSON.
function item(x) {
  if (x.hidden) return "a hidden file";
  if (x.representation && x.content_hash) return `${x.representation} @ ${x.content_hash.slice(0, 12)}`;
  return value(x);
}

export function plural(n, word, many) {
  return `${n} ${n === 1 ? word : many || word + "s"}`;
}

export function viewLabel(view) {
  if (!view) return "";
  if (view === "engineering") return "Engineering";
  const m = /^manufacturing@(.+)$/.exec(view);
  return m ? `Plant ${m[1]}` : view;
}

export function effectivity(e) {
  if (!e) return "";
  const parts = [];
  if (e.eff_from !== undefined || e.eff_to !== undefined) parts.push(`units ${e.eff_from ?? 1}–${e.eff_to ?? "∞"}`);
  if (e.eff_date_from || e.eff_date_to) {
    if (e.eff_date_from && e.eff_date_to) parts.push(`${e.eff_date_from} to ${e.eff_date_to}`);
    else if (e.eff_date_from) parts.push(`from ${e.eff_date_from}`);
    else parts.push(`until ${e.eff_date_to}`);
  }
  return parts.join(", ");
}
