// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// User management dashboard (docs/16 §5). Every change is a request: grants wait for a second admin, removals apply at
// once, accounts are disabled (never deleted), and every applied operation lands in a hash-chained directory log.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link } from "../router.js";
import { who, qualification, date, dateTime, relative } from "../format.js";
import { badge, tag, card, empty, table, kv, person, when, button, dialog, toast, errorText, notice, tabs } from "../ui.js";

const SECTIONS = [["overview", "Overview"], ["people", "People"], ["agents", "Agents"], ["groups", "Groups"], ["roles", "Roles"],
  ["requests", "Requests"], ["log", "Directory log"]];

export async function render(ctx) {
  const section = ctx.params.section || "overview";
  if (!ctx.state.me.admin) return notice("warn", "Administration needs admin(platform)", "Ask a platform admin.");
  const bar = tabs(SECTIONS.map(([id, label]) => ({ id, label })), section, (id) => ctx.navigate(id === "overview" ? "/admin" : "/admin/" + id));
  const views = { overview, people, agents, groups, roles, requests, log };
  const body = await views[section](ctx);
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("div.eyebrow", {}, "Governance"), h("h1", {}, "User management"),
      h("div.sub", {}, "Grants need a second admin; removals apply at once. Accounts are disabled, never deleted, and ids are never reused.")),
      button("Add person", { kind: "primary", onclick: () => addPersonDialog(ctx) })),
    bar, body);
}

// ------------------------------------------------------------------ requests: the only way to change the directory
async function request(ctx, ops, reason, reload) {
  try {
    const out = await post("/api/admin/requests", { ops, reason });
    toast(out.state === "applied" ? "Applied (removals apply at once) and logged" : "Requested: a second admin must approve it", out.state === "applied" ? "good" : "");
    reload ? reload() : refresh(ctx);
  } catch (e) { toast(errorText(e), "bad"); }
}

function refresh(ctx) {
  const [path, qs] = location.hash.slice(1).split("?");
  ctx.navigate(path, { ...Object.fromEntries(new URLSearchParams(qs || "")), t: Date.now() });   // keep the selection
}

function reasonDialog(ctx, title, intro, ops, opts = {}) {
  const reason = h("textarea", { id: "r-reason", placeholder: "Why (kept in the request and the log)" });
  const d = dialog({ title, intro, body: h("div.stack", {}, opts.body || null, h("div.field", {}, h("label", { for: "r-reason" }, "Reason"), reason)),
    actions: [button("Cancel", { onclick: () => d.close() }), button(opts.ok || "Submit request", { kind: opts.danger ? "danger" : "primary",
      onclick: async () => { const o = typeof ops === "function" ? ops() : ops; if (!o) return; d.close(); await request(ctx, o, reason.value.trim()); } })] });
}

// ------------------------------------------------------------------ overview
async function overview(ctx) {
  const o = await get("/api/admin/overview");
  const me = ctx.state.me.principal;
  const tile = (n, label, toneName, href) => h(href ? "a.card.tile" : "div.card.tile", { href, class: n && toneName ? toneName : "", style: href ? { color: "inherit" } : null },
    h("div.num", {}, String(n)), h("div.lbl", {}, label));
  const c = o.counts;
  const tiles = h("div.grid", { style: { gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", marginBottom: "16px" } },
    tile(c.active, "active people", "", "#/admin/people"), tile(c.disabled, "disabled", "", "#/admin/people"),
    tile(c.external, "external (suppliers)", "warn"), tile(c.non_us, "non-US people", "warn"),
    tile(c.agents, "agents", "", "#/admin/agents"), tile(c.live_capabilities, "live capabilities", "", "#/agents"),
    tile(o.pending.length, "pending requests", "warn", "#/admin/requests"), tile(o.review_due.length, "reviews due", "warn"),
    tile(o.dormant.length, "dormant 90+ days", "warn"), tile(o.sod_conflicts.length, "SoD flags", "bad"),
    tile(o.orphaned_agents.length, "orphaned agents", "bad", "#/admin/agents"), tile(o.time_bound.length, "time-bound grants", ""));

  const pending = card("Pending requests", table({ rows: o.pending, empty: "No pending requests.", columns: [
    { label: "Request", render: (r) => h("div", {}, describeOps(r.ops), r.reason ? h("div.small.muted", {}, r.reason) : null) },
    { label: "By", render: (r) => person(r.requester) },
    { label: "When", render: (r) => when(r.at), nowrap: true },
    { label: "", render: (r) => decideButtons(ctx, r, me) },
  ] }), { flush: true, count: o.pending.length });

  const privileged = card("Privileged and approval-capable", table({ rows: o.privileged, empty: "None.", columns: [
    { label: "Person", render: (p) => h("a", { href: link("/admin/people", { p: p.principal }) }, person(p.principal)) },
    { label: "Holds", render: (p) => h("div.chips", {}, p.relations.map((r) => tag(qualification(r), "info"))) },
    { label: "Time-bound", render: (p) => { const g = o.time_bound.filter((t) => t.subject === p.principal); return g.length ? g.map((t) => tag(`${t.role} until ${date(t.until)}`, "warn")) : h("span.muted", {}, "standing"); } },
  ] }), { flush: true, count: o.privileged.length });

  const reviews = card("Access reviews due", o.review_due.length ? h("div.stack-sm", {}, o.review_due.map((p) => h("div.row", {},
    h("a", { href: link("/admin/people", { p }) }, person(p)), h("span.spacer"),
    p === ctx.state.me.principal ? h("span.small.muted", {}, "another admin reviews your access") : button("Attest", { size: "sm", title: "Record that this person's access was reviewed and is still right",
      onclick: () => request(ctx, [{ op: "attest", principal: p, note: "periodic review" }], "periodic access review") }))))
    : empty("Every active principal was reviewed in the last 90 days."), { count: o.review_due.length,
    foot: h("span.muted", {}, "Review every 90 days (SOX / ISO 27001 A.5.18 practice). Dormant: no commit or signature in 90 days.") });

  const sod = card("Separation-of-duties flags", o.sod_conflicts.length ? table({ rows: o.sod_conflicts, columns: [
    { label: "Person", render: (x) => person(x.principal) },
    { label: "Holds both", render: (x) => x.holds.map((r) => tag(qualification(r), "bad")) },
  ] }) : empty("No flagged combinations."), { flush: true, foot: h("span.muted", {}, "Flagged for review, not blocked: the engine keeps every signer outside the actor chain of what they sign.") });

  const itar = card("Export control (ITAR)", kv([
    ["ITAR-labelled items", String(o.itar.labelled_items)],
    ["Potential exposure", o.itar.non_us_people.length ? h("div", {}, o.itar.non_us_people.map((p) => h("div", {}, person(p))),
      h("div.small.muted", {}, "Non-US people while ITAR items exist. Labels hide those items from them; this is not a release.")) : "none"],
    ["Actual disclosures to non-US", o.itar.actual_disclosures_to_non_us.length ? badge("overdue", String(o.itar.actual_disclosures_to_non_us.length)) : badge("satisfied", "none recorded")],
  ]));

  const risky = card("Watch list", kv([
    ["Dormant", o.dormant.length ? h("div.chips", {}, o.dormant.map((p) => h("a", { href: link("/admin/people", { p }) }, tag(who(p))))) : "none"],
    ["Orphaned agents", o.orphaned_agents.length ? h("div.chips", {}, o.orphaned_agents.map((p) => tag(who(p), "bad"))) : "none"],
    ["Expiring capabilities (7 days)", o.expiring_capabilities.length ? o.expiring_capabilities.map((x) => h("div.small", {}, `${who(x.holder)} · ${relative(x.exp)}`)) : "none"],
  ]));

  const recent = card("Recent directory changes", logTable(o.recent), { flush: true, action: h("a.small", { href: "#/admin/log" }, "Full log") });

  return h("div", {}, tiles, h("div.grid", {}, pending, h("div.grid.grid-2", {}, privileged, reviews), h("div.grid.grid-3", {}, sod, itar, risky), recent));
}

function decideButtons(ctx, r, me) {
  if (r.state !== "pending") return badge(r.state === "applied" ? "done" : r.state === "rejected" ? "rejected" : "cancelled", r.state);
  const decide = (decision) => async () => {
    try { await post(`/api/admin/requests/${r.id}/decide`, { decision }); toast(`Request ${decision === "approve" ? "approved and applied" : decision === "cancel" ? "cancelled" : "rejected"}`, "good"); refresh(ctx); }
    catch (e) { toast(errorText(e), "bad"); }
  };
  if (r.requester === me) return h("div.row", {}, h("span.small.muted", {}, "needs a second admin"), button("Cancel", { size: "sm", kind: "ghost", onclick: decide("cancel") }));
  return h("div.row", {}, button("Approve", { size: "sm", kind: "primary", onclick: decide("approve") }), button("Reject", { size: "sm", onclick: decide("reject") }));
}

function describeOps(ops) {
  const text = (o) => ({
    add_person: `add ${who(o.principal)}${o.us_person ? " (US person)" : ""}`, add_agent: `add agent ${who(o.principal)} sponsored by ${who(o.sponsor)}`,
    assign_role: `grant ${o.role} to ${who(o.subject)}${o.until ? ` until ${date(o.until)}` : ""}`, unassign_role: `remove ${o.role} from ${who(o.subject)}`,
    add_member: `add ${who(o.principal)} to ${o.group}`, remove_member: `remove ${who(o.principal)} from ${o.group}`, create_group: `create ${o.group}`,
    define_role: `define role ${o.role}`, disable: `disable ${who(o.principal)}`, set_attribute: `set ${o.attr} of ${who(o.principal)} to ${o.value}`,
    set_contract: `contract ${o.contract} for ${o.org}`, attest: `attest access of ${who(o.principal)}`,
    define_agent_config: `define ${o.config}: may draft ${(o.ceiling || []).join(", ")}${o.harness === "external" ? " (external harness)" : ""}${o.itar_allowed ? " · ITAR cleared" : ""}`,
    set_agent_config: `move ${who(o.principal)} to ${o.config}`,
  }[o.op] || o.op);
  return h("div", {}, ops.map((o) => h("div", {}, text(o))));
}

function logTable(rows) {
  return table({ rows, empty: "No directory changes yet.", columns: [
    { label: "#", key: "seq", align: "right" },
    { label: "Operation", render: (e) => h("div", {}, h("strong", {}, e.op.replace(/_/g, " ")), " ", e.target ? who(e.target) : "", e.detail.role ? ` · ${e.detail.role}` : "", e.detail.group ? ` · ${e.detail.group}` : "",
      e.detail.expired ? tag("expired", "warn") : null) },
    { label: "Requested by", render: (e) => person(e.actor) },
    { label: "Approved by", render: (e) => (e.approver ? person(e.approver) : h("span.muted", {}, e.op === "attest" || ["unassign_role", "remove_member", "disable"].includes(e.op) ? "not needed" : "—")) },
    { label: "When", render: (e) => when(e.at), nowrap: true },
    { label: "Directory hash", render: (e) => h("code", { title: `before ${e.before_hash}\nafter ${e.after_hash}` }, e.after_hash.slice(0, 10) + "…") },
  ] });
}

// ------------------------------------------------------------------ people and the person ("why") panel
async function people(ctx) {
  const d = await get("/api/admin/directory");
  const sel = ctx.query.p;
  const list = card(null, table({ rows: d.people, onRow: (p) => ctx.navigate("/admin/people", { p: p.principal }),
    rowClass: (p) => (p.principal === sel ? "selected" : ""), columns: [
      { label: "Person", render: (p) => h("div.row", {}, person(p.principal), p.disabled ? badge("revoked", "disabled") : null) },
      { label: "Org", render: (p) => (p.org === "org:acme" ? "acme" : tag(p.org.replace("org:", ""), "warn")) },
      { label: "US person", render: (p) => (p.attrs.us_person ? "yes" : tag("no", "itar")) },
      { label: "Roles", render: (p) => h("div.chips", {}, p.roles.map((r) => tag(r, p.expiring_roles[r] ? "warn" : "neutral", p.expiring_roles[r] ? `until ${date(p.expiring_roles[r])}` : undefined)),
        Object.entries(p.via_groups).flatMap(([g, rs]) => rs.map((r) => tag(`${r} via ${g.split(":")[1]}`)))) },
      { label: "Privileged", render: (p) => (p.privileged.length ? tag(String(p.privileged.length), "info") : "—"), align: "right" },
      { label: "Last activity", render: (p) => when(p.last_activity), nowrap: true },
      { label: "Review", render: (p) => (p.review_due ? badge("warning", "due") : when(p.last_review)), nowrap: true },
    ] }), { flush: true });
  const person_ = d.people.find((p) => p.principal === sel);
  return person_ ? h("div.split", {}, list, personPanel(ctx, person_, d)) : list;
}

function personPanel(ctx, p, d) {
  const roleSel = h("select", { id: "g-role" }, d.roles.filter((r) => !p.roles.includes(r.role)).map((r) => h("option", { value: r.role }, `${r.role}${r.privileged ? " (privileged)" : ""}`)));
  const until = h("input", { type: "date", id: "g-until" });
  const groupSel = h("select", { id: "g-group" }, d.groups.filter((g) => !g.members.includes(p.principal)).map((g) => h("option", { value: g.group }, g.group)));
  const sources = p.relations.map(([rel, obj]) => {
    const direct = p.roles.filter((r) => (d.roles.find((x) => x.role === r)?.relations || []).some(([a, b]) => a === rel && b === obj));
    const viaG = Object.entries(p.via_groups).filter(([, rs]) => rs.some((r) => (d.roles.find((x) => x.role === r)?.relations || []).some(([a, b]) => a === rel && b === obj))).map(([g]) => g);
    return h("div.row", {}, tag(qualification([rel, obj]), p.privileged.some(([a, b]) => a === rel && b === obj) ? "info" : "neutral"),
      h("span.small.muted", {}, [direct.length ? `role ${direct.join(", ")}` : null, viaG.length ? `via ${viaG.join(", ")}` : null].filter(Boolean).join(" · ") || "direct relation"));
  });
  const disabled = p.disabled;
  return card(h("span.row", {}, person(p.principal), disabled ? badge("revoked", "disabled") : null), h("div.stack", {},
    kv([["Organization", p.org], ["US person", p.attrs.us_person ? "yes" : "no"], ["Last activity", p.last_activity ? dateTime(p.last_activity) : "never"],
      ["Last review", p.last_review ? dateTime(p.last_review) : "never"], ["Groups", Object.keys(p.via_groups).join(", ") || "—"]]),
    h("div.stack-sm", {}, h("h3", {}, "Effective access, and why"), sources.length ? sources : empty("No relations: this person can read but not write or sign.")),
    disabled ? notice("warn", "Disabled", "Ids are never reused; past signatures stay attributable.") : h("div.stack-sm", {},
      h("h3", {}, "Change access"),
      h("div.form-grid", {}, h("div.field", {}, h("label", { for: "g-role" }, "Grant role"), roleSel), h("div.field", {}, h("label", { for: "g-until" }, "Until (optional)"), until)),
      h("div.row", {}, button("Request grant", { onclick: () => reasonDialog(ctx, `Grant ${roleSel.value} to ${who(p.principal)}`, "A second admin must approve a grant.",
        () => [{ op: "assign_role", subject: p.principal, role: roleSel.value, ...(until.value ? { until: Date.parse(until.value + "T23:59:59Z") / 1000 } : {}) }]) })),
      h("div.field", {}, h("label", { for: "g-group" }, "Add to group"), groupSel),
      h("div.row", {}, button("Request membership", { onclick: () => reasonDialog(ctx, `Add ${who(p.principal)} to ${groupSel.value}`, "Group membership grants the group's roles: a second admin must approve.",
        () => [{ op: "add_member", group: groupSel.value, principal: p.principal }]) })),
      p.roles.length || Object.keys(p.via_groups).length ? h("div.stack-sm", {}, h("h3", {}, "Remove (applies at once)"),
        p.roles.map((r) => h("div.row", {}, tag(r), h("span.spacer"), button("Remove role", { size: "sm", kind: "ghost", onclick: () => reasonDialog(ctx, `Remove ${r} from ${who(p.principal)}`, "Removals apply at once and are logged.",
          [{ op: "unassign_role", subject: p.principal, role: r }], { ok: "Remove" }) }))),
        Object.keys(p.via_groups).map((g) => h("div.row", {}, tag(g), h("span.spacer"), button("Leave group", { size: "sm", kind: "ghost", onclick: () => reasonDialog(ctx, `Remove ${who(p.principal)} from ${g}`, "Removals apply at once and are logged.",
          [{ op: "remove_member", group: g, principal: p.principal }], { ok: "Remove" }) })))) : null,
      h("div.row", {}, p.principal === ctx.state.me.principal ? null : button("Attest access", { onclick: () => request(ctx, [{ op: "attest", principal: p.principal, note: "reviewed" }], "access review") }), h("span.spacer"),
        button("Disable", { kind: "danger", onclick: () => reasonDialog(ctx, `Disable ${who(p.principal)}`,
          "Disabling applies at once. The engine refuses this person's reads, drafts, signatures and commits from the next decision on, including change sets already drafted. It cannot be undone; ids are never reused.",
          [{ op: "disable", principal: p.principal }], { ok: "Disable", danger: true }) })))));
}

function addPersonDialog(ctx) {
  const id = h("input", { id: "a-id", placeholder: "human:firstname.lastname" });
  const name = h("input", { id: "a-name", placeholder: "Display name" });
  const org = h("input", { id: "a-org", value: "org:acme" });
  const us = h("input", { type: "checkbox", id: "a-us" });
  const group = h("input", { id: "a-group", placeholder: "group:design-x (optional)" });
  const status = h("div");
  const d = dialog({ title: "Add a person (joiner)", intro: "Adding a person is a grant: a second admin must approve it. US-person status is checked for ITAR access; record how it was verified in the reason.",
    body: h("div.stack", {}, h("div.form-grid", {}, h("div.field", {}, h("label", { for: "a-id" }, "Id *"), id), h("div.field", {}, h("label", { for: "a-name" }, "Display name"), name),
      h("div.field", {}, h("label", { for: "a-org" }, "Organization"), org), h("div.field", {}, h("label", { for: "a-group" }, "Initial group"), group)),
      h("label.row", { for: "a-us" }, us, "US person (verified)"), status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Request", { kind: "primary", onclick: async () => {
      if (!/^human:[a-z0-9._-]+$/.test(id.value.trim())) { mount(status, notice("bad", "Ids look like human:firstname.lastname")); return; }
      const ops = [{ op: "add_person", principal: id.value.trim(), org: org.value.trim() || "org:acme", us_person: us.checked, display_name: name.value.trim() || null }];
      if (group.value.trim()) ops.push({ op: "add_member", group: group.value.trim(), principal: id.value.trim() });
      d.close(); await request(ctx, ops, "joiner");
    } })] });
}

// ------------------------------------------------------------------ agents, groups, roles, requests, log
async function agents(ctx) {
  const d = await get("/api/admin/directory");
  const using = (c) => d.agents.filter((a) => a.config === c).length;
  const configs = card("Agent configurations", table({ rows: d.agent_configs, empty: "No configurations.", columns: [
    { label: "Configuration", render: (c) => h("code", {}, c.config) },
    { label: "May ever draft (ceiling)", render: (c) => h("div.chips", {}, (c.ceiling || []).map((i) => tag(i))) },
    { label: "Harness", render: (c) => h("div.small", {}, c.harness === "external" ? "external: drafts and proposes only" : "hosted: may commit after signatures") },
    { label: "Export control", render: (c) => c.itar_allowed ? tag("ITAR cleared", "itar") : h("span.small.muted", {}, "not cleared") },
    { label: "Agents", key: "agents", render: (c) => String(using(c.config)), align: "right" },
  ] }), { flush: true, action: button("Define a configuration", { size: "sm", onclick: () => configDialog(ctx, d) }),
    foot: h("span.muted", {}, "A configuration is the ceiling of what its agents may ever draft. Versions are immutable: a wider ceiling is a new version, approved by a second admin.") });
  const list = card("Agents", table({ rows: d.agents, empty: "No agents registered.", columns: [
    { label: "Agent", render: (a) => h("div.row", {}, person(a.principal), a.disabled ? badge("revoked", "disabled") : null) },
    { label: "Sponsor", render: (a) => h("div.row", {}, person(a.sponsor), a.sponsor_disabled ? badge("revoked", "sponsor disabled") : null) },
    { label: "Configuration", render: (a) => h("div", {}, h("code", {}, a.config), h("div.small.muted", {}, `${a.harness} harness${a.itar_allowed ? " · ITAR cleared" : ""}`)) },
    { label: "May use", render: (a) => h("div.small", {}, (a.ceiling || []).join(", ")) },
    { label: "Last action", render: (a) => when(a.last_activity), nowrap: true },
    { label: "", render: (a) => a.disabled ? null : h("div.row", {},
      button("Change configuration…", { size: "sm", onclick: () => moveDialog(ctx, d, a) }),
      button("Kill switch", { size: "sm", kind: "danger", title: "Disable this agent: every capability it holds stops working at the next decision",
        onclick: () => reasonDialog(ctx, `Disable ${who(a.principal)}`, "The agent is disabled at once; its capabilities and drafts stop working.", [{ op: "disable", principal: a.principal }], { ok: "Disable agent", danger: true }) })) },
  ] }), { flush: true, action: button("Register an agent", { kind: "primary", size: "sm", onclick: () => registerAgentDialog(ctx, d) }),
    foot: h("span.muted", {}, "Roles are never assigned to agents: they act through purpose-bound capabilities (see Agents) and never sign.") });
  return h("div.stack", {}, configs, list);
}

// A configuration fixes the intents its agents may ever draft. Defining one is a grant (four eyes); an existing
// version never changes, so every capability and receipt still names exactly the ceiling that applied.
function configDialog(ctx, d) {
  const id = h("input", { id: "cfg-id", placeholder: "agentcfg:change-analyst@1.0" });
  const boxes = d.intents.map((i) => h("label.check", {}, h("input", { type: "checkbox", name: "cfg-intent", value: i }), " ", i));
  const harness = h("select", { id: "cfg-harness" },
    h("option", { value: "sor-hosted" }, "Hosted by the system of record: may commit after the signatures"),
    h("option", { value: "external" }, "External harness: drafts and proposes only"));
  const itar = h("input", { type: "checkbox", id: "cfg-itar" });
  const reason = h("textarea", { id: "cfg-reason", placeholder: "Why (kept in the request and the log)" });
  const status = h("div");
  const dlg = dialog({ title: "Define an agent configuration", wide: true,
    intro: "The ceiling: the only intents agents with this configuration may ever draft. Each delegation grants a slice of it for one task. Agents never sign, hold roles or change the schema.",
    body: h("div.stack", {}, h("div.form-grid", {}, h("div.field", {}, h("label", { for: "cfg-id" }, "Configuration id *"), id),
      h("div.field", {}, h("label", { for: "cfg-harness" }, "Harness"), harness)),
      h("div.field.wide", {}, h("span.label", {}, "May ever draft *"), h("div.check-grid", {}, boxes)),
      h("label.check", {}, itar, " Cleared for export-controlled (ITAR) items"),
      h("div.field", {}, h("label", { for: "cfg-reason" }, "Reason"), reason), status),
    actions: [button("Cancel", { onclick: () => dlg.close() }), button("Request", { kind: "primary", onclick: async () => {
      const ceiling = boxes.map((b) => b.querySelector("input")).filter((x) => x.checked).map((x) => x.value);
      if (!/^agentcfg:[a-z0-9][a-z0-9-]*@[0-9]+(\.[0-9]+)*$/.test(id.value.trim())) { mount(status, notice("bad", "Configuration ids look like agentcfg:name@1.0")); return; }
      if (!ceiling.length) { mount(status, notice("bad", "Choose at least one intent")); return; }
      dlg.close();
      await request(ctx, [{ op: "define_agent_config", config: id.value.trim(), ceiling, harness: harness.value, itar_allowed: itar.checked }], reason.value.trim());
    } })] });
}

function moveDialog(ctx, d, a) {
  const sel = h("select", { id: "mv-cfg" }, d.agent_configs.filter((c) => c.config !== a.config).map((c) => h("option", { value: c.config }, c.config.replace("agentcfg:", ""))));
  reasonDialog(ctx, `Change the configuration of ${who(a.principal)}`,
    "The capabilities it holds under the current configuration stop working; new delegations use the new ceiling. A second admin approves.",
    () => [{ op: "set_agent_config", principal: a.principal, config: sel.value }], { body: h("div.field", {}, h("label", { for: "mv-cfg" }, "New configuration"), sel) });
}

// Registering an agent is a grant: a second admin approves it. The configuration fixes what the agent may ever do
// (its ceiling); each delegation then grants a purpose-bound slice of that, and the sponsor stays accountable.
function registerAgentDialog(ctx, d) {
  const id = h("input", { id: "ag-id", placeholder: "agent:mbom-planner#44" });
  const cfgSel = h("select", { id: "ag-cfg" }, d.agent_configs.map((c) => h("option", { value: c.config }, c.config.replace("agentcfg:", ""))));
  const sponsorSel = h("select", { id: "ag-sponsor" }, d.people.filter((p) => !p.disabled).map((p) => h("option", { value: p.principal },
    `${who(p.principal)}${p.roles.length ? ` · ${p.roles.join(", ")}` : ""}`)));
  const ceiling = h("div");
  const drawCeiling = () => {
    const c = d.agent_configs.find((x) => x.config === cfgSel.value) || {};
    mount(ceiling, kv([["May ever draft", h("div.chips", {}, (c.ceiling || []).map((i) => tag(i)))],
      ["Harness", c.harness || "internal"], ["Export control", c.itar_allowed ? tag("ITAR cleared", "itar") : "not cleared"],
      ["Never", "sign or approve; hold roles; act without a capability its sponsor's team grants"]]));
  };
  cfgSel.addEventListener("change", drawCeiling);
  drawCeiling();
  const reason = h("textarea", { id: "ag-reason", placeholder: "Why (kept in the request and the log)" });
  const status = h("div");
  const dlg = dialog({ title: "Register an agent", wide: true,
    intro: "An agent is an identity with a sponsor and a configuration. Registering one is a grant: a second admin must approve it.",
    body: h("div.stack", {}, h("div.form-grid", {}, h("div.field", {}, h("label", { for: "ag-id" }, "Agent id *"), id),
      h("div.field", {}, h("label", { for: "ag-cfg" }, "Configuration"), cfgSel),
      h("div.field", {}, h("label", { for: "ag-sponsor" }, "Sponsor (accountable person)"), sponsorSel)), ceiling,
      h("div.field", {}, h("label", { for: "ag-reason" }, "Reason"), reason), status),
    actions: [button("Cancel", { onclick: () => dlg.close() }), button("Request", { kind: "primary", onclick: async () => {
      if (!/^agent:[a-z0-9._-]+#[0-9]+$/.test(id.value.trim())) { mount(status, notice("bad", "Agent ids look like agent:name#number")); return; }
      dlg.close();
      await request(ctx, [{ op: "add_agent", principal: id.value.trim(), config: cfgSel.value, sponsor: sponsorSel.value }], reason.value.trim());
    } })] });
}

async function groups(ctx) {
  const d = await get("/api/admin/directory");
  return card("Groups and teams", table({ rows: d.groups, columns: [
    { label: "Group", render: (g) => h("strong", {}, g.group) },
    { label: "Members", render: (g) => h("div.chips", {}, g.members.map((m) => h("a", { href: link("/admin/people", { p: m }) }, tag(who(m))))) },
    { label: "Roles it grants", render: (g) => h("div.chips", {}, g.roles.map((r) => tag(r, "info"))) },
  ] }), { flush: true });
}

async function roles(ctx) {
  const d = await get("/api/admin/directory");
  return card("Roles", table({ rows: d.roles, columns: [
    { label: "Role", render: (r) => h("div.row", {}, h("strong", {}, r.role), r.privileged ? tag("privileged", "info") : null) },
    { label: "Grants", render: (r) => h("div.chips", {}, r.relations.map((x) => tag(qualification(x)))) },
    { label: "Held by", render: (r) => h("div.chips", {}, r.holders.map((p) => h("a", { href: link("/admin/people", { p }) }, tag(who(p))))) },
  ] }), { flush: true, foot: h("span.muted", {}, "A role is a named bundle of relationships. Holders include members of groups the role is assigned to.") });
}

async function requests(ctx) {
  const rows = await get("/api/admin/requests");
  const me = ctx.state.me.principal;
  return card("Requests", table({ rows, empty: "No requests yet.", columns: [
    { label: "Request", render: (r) => h("div", {}, describeOps(r.ops), r.reason ? h("div.small.muted", {}, r.reason) : null) },
    { label: "By", render: (r) => person(r.requester) },
    { label: "Needs a second admin", render: (r) => (r.needs_second ? "yes" : "no (removal)") },
    { label: "Decided by", render: (r) => (r.decided_by ? person(r.decided_by) : "—") },
    { label: "When", render: (r) => when(r.at), nowrap: true },
    { label: "", render: (r) => decideButtons(ctx, r, me) },
  ] }), { flush: true });
}

async function log(ctx) {
  const rows = await get("/api/admin/log", { limit: 200 });
  const result = h("div");
  const verify = button("Verify history and log", { onclick: async () => {
    try {
      const v = await get("/api/admin/verify");
      mount(result, notice(v.ok ? "good" : "bad", v.ok ? `Verified: ${v.commits} commits, releases, change records and the directory log are intact` : "Verification found problems",
        v.ok ? null : v.problems.map((p) => p.problem).join("; ") + (v.directory_log_ok ? "" : " · directory log chain broken")));
    } catch (e) { mount(result, notice("bad", "Could not verify", errorText(e))); }
  } });
  return h("div.stack", {}, h("div.row", {}, verify, h("span.small.muted", {}, "Re-checks the commit hash chain, release Merkle roots, sealed change records and the directory log.")), result,
    card("Directory log", logTable(rows), { flush: true, foot: h("span.muted", {}, "Append-only and hash-chained. Each entry keeps the directory hash before and after.") }));
}
