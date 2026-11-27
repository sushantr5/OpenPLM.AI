// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Home: "what is my turn", with the reason. Signatures first (occasional approvers land here), then work, drafts.
import { h } from "../dom.js";
import { get } from "../api.js";
import { link, itemLink } from "../router.js";
import { who, qualification, plural, viewLabel, stateLabel } from "../format.js";
import { badge, card, empty, table, tag, chain, when, person } from "../ui.js";

export async function render({ state, navigate }) {
  const d = await get("/api/home");
  const me = d.profile;
  const greeting = h("div.page-head", {}, h("div.title", {},
    h("div.eyebrow", {}, me.roles.length ? me.roles.join(" · ") : "no roles", me.us_person ? null : tag("non-US person", "itar")),
    h("h1", {}, `Good to see you, ${who(me.principal)}`),
    h("div.sub", {}, summary(d))));

  const inbox = card("Awaiting your signature", table({
    rows: d.inbox, empty: "Nothing needs your signature.", onRow: (r) => navigate("/changesets/" + r.change_set),
    columns: [
      { label: "Change set", render: (r) => h("div", {}, h("a", { href: link("/changesets/" + r.change_set) }, r.purpose),
        r.change_number ? h("div.small.muted", {}, r.change_number) : null) },
      { label: "Needs you as", render: (r) => r.needs_you_for.map((q) => tag(qualification(q), "info")) },
      { label: "By", render: (r) => chain(r.chain) },
      { label: "Risk", render: (r) => tag(r.risk_tier || "—", r.risk_tier === "T3" ? "bad" : r.risk_tier === "T2" ? "warn" : "neutral") },
      { label: "Opened", render: (r) => when(r.opened_at), nowrap: true },
    ] }), { count: d.inbox.length, flush: true, action: h("a.small", { href: "#/approvals" }, "All approvals") });

  const work = card("Work for your teams", table({
    rows: d.work, empty: "No open work for your teams.",
    columns: [
      { label: "Task", render: (w) => h("div", {}, w.task, w.change_number ? h("div.small", {}, h("a", { href: link("/changes/" + w.change_number) }, w.change_number)) : null) },
      { label: "Team", render: (w) => tag(w.team.split(":")[1]) },
      { label: "State", render: (w) => w.overdue ? badge("overdue", "Overdue") : badge(w.state) },
      { label: "Due", render: (w) => when(w.due), nowrap: true },
    ] }), { count: d.work.length, flush: true, action: h("a.small", { href: "#/work" }, "Work queue") });

  const drafts = card("Your change sets", table({
    rows: d.drafts, empty: "No open change sets.", onRow: (r) => navigate("/changesets/" + r.change_set),
    columns: [
      { label: "Purpose", render: (r) => h("div", {}, h("a", { href: link("/changesets/" + r.change_set) }, r.purpose),
        r.principal !== me.principal ? h("div.small", {}, "drafted by ", person(r.principal)) : null) },
      { label: "State", render: (r) => badge(r.state) },
      { label: "Signatures", render: (r) => `${r.signed} / ${r.obligations.filter((o) => o.kind === "approval").length}`, align: "right" },
    ] }), { count: d.drafts.length, flush: true, action: h("a.small", { href: "#/changesets" }, "All change sets") });

  const stages = {};
  for (const c of d.changes) (stages[c.stage] = stages[c.stage] || []).push(c);
  const changes = card("Changes", d.changes.length ? h("div.stack-sm", {}, d.changes.slice(0, 6).map((c) => h("div.row", {},
    h("a", { href: link("/changes/" + c.number) }, h("strong", {}, c.number)), h("span", {}, c.title),
    h("span.spacer"), c.overdue ? badge("overdue", "Overdue") : null, badge(c.final ? "closed" : "open", stateLabel(c.stage), c.final ? "neutral" : "info"))))
    : empty("No changes you can see."), { count: d.changes.length, action: h("a.small", { href: "#/changes" }, "All changes") });

  const releases = card("Recent releases", table({ rows: d.releases, empty: "No releases.",
    columns: [
      { label: "Release", render: (r) => h("a", { href: link("/releases/" + r.tag) }, r.tag) },
      { label: "View", render: (r) => viewLabel(r.view) },
      { label: "When", render: (r) => when(r.at), nowrap: true },
    ] }), { flush: true });

  const activity = card("Activity", table({ rows: d.activity.slice(0, 8), empty: "No activity you can see.",
    columns: [
      { label: "Change", render: (a) => h("div", {}, a.purpose, a.change_number ? h("div.small.muted", {}, a.change_number) : null) },
      { label: "By", render: (a) => chain(a.chain) },
      { label: "When", render: (a) => when(a.at), nowrap: true },
    ] }), { flush: true, action: h("a.small", { href: "#/activity" }, "All activity") });

  return h("div", {}, greeting,
    h("div.grid", {}, inbox, h("div.grid.grid-2", {}, work, drafts), h("div.grid.grid-3", {}, changes, releases, activity)));
}

function summary(d) {
  const parts = [];
  if (d.inbox.length) parts.push(`${plural(d.inbox.length, "change set")} waiting for your signature`);
  const late = d.work.filter((w) => w.overdue).length;
  if (d.work.length) parts.push(`${plural(d.work.length, "work item")} for your teams${late ? ` (${late} overdue)` : ""}`);
  if (d.drafts.length) parts.push(`${plural(d.drafts.length, "open change set")}`);
  return parts.length ? parts.join(" · ") : "Nothing is waiting for you.";
}
