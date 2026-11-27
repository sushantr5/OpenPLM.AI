// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// A change set as a pull request: the diff by object, the named requirements (obligations with signers, findings,
// external confirmations), impact and requested work, and exactly what a signature binds to.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link, itemLink } from "../router.js";
import { value, qualification, stateLabel, who, plural } from "../format.js";
import { badge, tag, card, empty, table, tabs, kv, chain, person, button, dialog, toast, errorText, notice, requirements } from "../ui.js";
import { INTENTS, intentForm } from "../intents.js";

const EDITABLE = ["Draft", "Proposed", "Stale", "Conflicted"];
const REVISABLE = ["UnderReview", "Approved"];      // adding a step withdraws it from review: signatures go stale

export async function render(ctx) {
  const { params, query, state, navigate } = ctx;
  const id = params.cs;
  const r = await get(`/api/changesets/${id}`);
  if (r.error) return notice("warn", "This change set no longer applies", r.error);
  const me = state.me.principal;
  const owner = r.principal === me;
  const ownerSide = owner;                        // only the owner drafts into a change set (an agent's sponsor reads it)
  const tab = query.tab || "changes";
  const reload = () => navigate("/changesets/" + id, { tab, t: Date.now() });

  const approvals = r.obligations.filter((o) => o.kind === "approval");
  const unmet = approvals.filter((o) => !o.met);
  const external = r.obligations.filter((o) => o.kind === "external_confirmation");
  const errors = r.findings.filter((f) => f.severity === "error");
  const warnings = r.findings.filter((f) => f.severity !== "error");
  const mayCommit = owner && ["Proposed", "UnderReview", "Approved"].includes(r.state) && !unmet.length && !errors.length;
  const mine = r.approvals.find((a) => a.approver === me && a.binds);     // one signature per signer per version
  const maySign = !mine && !r.you_are_actor && ["UnderReview", "Approved"].includes(r.state) && approvals.some((o) => o.you_may_sign && !o.signers.includes(me));
  const agentDraft = r.principal.startsWith("agent:");

  const act = async (label, fn, after) => {
    try {
      const out = await fn();
      const failed = out && ((out.status && out.status !== "Committed") || out.state === "Draft");
      toast(after ? after(out) : `${label}: done`, failed ? "bad" : "good");
      ctx.refreshCounts(); reload();
    }
    catch (e) { toast(errorText(e), "bad"); }
  };
  const actions = h("div.row");
  if (ownerSide && REVISABLE.includes(r.state))
    actions.append(button("Revise", { title: "Add a step: the change set goes back to draft and must be checked and signed again", onclick: () => addStep(ctx, r, reload) }));
  if (ownerSide && EDITABLE.includes(r.state)) {
    actions.append(button("Add a step", { onclick: () => addStep(ctx, r, reload) }));
    actions.append(button("Check", { title: "Dry run: validate, compute obligations and risk", onclick: () => act("Check", () => post(`/api/changesets/${id}/dry-run`),
      (out) => out.state === "Proposed" ? "Check passed: ready to submit" : `Check found ${plural(out.findings.filter((f) => f.severity === "error").length, "blocking finding")}`) }));
  }
  if (owner && r.state === "Proposed") actions.append(button("Submit for signature", { kind: "primary", onclick: () => act("Submit", () => post(`/api/changesets/${id}/submit`), () => approvals.length ? "Submitted: the signers see it in their approvals" : "Submitted") }));
  if (owner && external.length && ["UnderReview", "Approved", "Proposed"].includes(r.state))
    for (const x of external.filter((o) => !o.confirmed)) actions.append(button(`Confirm ${x.system} readiness`, { onclick: () => act("Confirmation", () => post(`/api/changesets/${id}/confirm-external`, { system: x.system }), () => `${x.system} confirmed readiness`) }));
  if (maySign) {
    actions.append(button("Dissent", { kind: "danger", onclick: () => signDialog(ctx, r, "dissent", reload) }));
    actions.append(button("Sign", { kind: "primary", onclick: () => signDialog(ctx, r, "approval", reload) }));
  }
  if (owner && ["UnderReview", "Approved", "Proposed"].includes(r.state))
    actions.append(button("Commit", { kind: mayCommit ? "primary" : "", disabled: !mayCommit, title: mayCommit ? "Ask the engine to commit; every check runs again" : "See requirements",
      onclick: () => act("Commit", () => post(`/api/changesets/${id}/commit`), (out) => out.status === "Committed" ? `Committed at commit ${out.csn}${out.releases?.length ? ` · released ${out.releases.join(", ")}` : ""}`
        : `${out.status}: ${out.message || ""}${out.unmet?.length ? ` (waiting for ${out.unmet.map((u) => u.qualification ? qualification(u.qualification) : u.system).join(", ")})` : ""}`) }));
  if (owner && !["Committed", "Abandoned"].includes(r.state))
    actions.append(button("Abandon", { kind: "ghost", onclick: () => act("Abandon", () => post(`/api/changesets/${id}/abandon`), () => "Abandoned") }));

  const head = h("div.page-head", {},
    h("div.title", {},
      h("div.eyebrow", {}, "Change set", h("code", {}, r.change_set), r.change_number ? h("a", { href: link("/changes/" + r.change_number) }, tag(r.change_number, "info")) : null,
        badge(r.state), r.risk_tier ? tag(`risk ${r.risk_tier}`, r.risk_tier === "T3" ? "bad" : r.risk_tier === "T2" ? "warn" : "neutral", "Risk tier computed by the engine") : null),
      h("h1", {}, r.purpose),
      h("div.row", { style: { marginTop: "6px" } }, h("span.muted.small", {}, "by"), chain(r.chain),
        r.committed_csn ? h("span.small.muted", {}, `committed at commit ${r.committed_csn}`) : h("span.small.muted", {}, `drafted on commit ${r.base_csn}`))),
    actions);

  const notes = [];
  if (agentDraft) notes.push(notice("info", `Drafted by an agent: ${who(r.principal)}`, `It acts for ${who(r.chain[0])} under a purpose-bound capability and cannot sign. Values it wrote carry its citations; check them. Only the agent adds steps or submits; its sponsor can stop it on the Agents page.`));
  if (!r.committed_csn && r.head > r.base_csn) notes.push(notice("warn", `The record moved ${plural(r.head - r.base_csn, "commit")} since this was drafted`, "Commit replays it on the latest record. If anything it read has changed, signatures go stale and it must be signed again."));
  if (mine) notes.push(notice("info", mine.meaning === "dissent" ? "You dissented on this version" : "You signed this version",
    "One signature per person per version. If the author revises it, you can sign the new version."));
  if (r.state === "Stale") notes.push(notice("warn", "Signatures no longer bind", "What was signed changed. Check again and resubmit; signers must sign the new version."));
  if (r.state === "Conflicted") notes.push(notice("bad", "Conflicts with a later commit", "Abandon and draft again from the current record."));
  if (r.rendering_matches === false) notes.push(notice("bad", "What is shown no longer matches what was submitted", "Do not sign. Ask the author to check and resubmit."));

  const reqItems = [
    ...approvals.map((o) => ({ name: `Signature: ${qualification(o.qualification)}${o.quorum > 1 ? ` × ${o.quorum}` : ""}`,
      tone: o.met ? "good" : "bad", status: o.met ? "satisfied" : "unsatisfied", statusLabel: o.met ? "Signed" : "Waiting",
      why: [o.signers.length ? `Signed by ${o.signers.map(who).join(", ")}` : "No valid signature yet", o.for ? `for ${o.for.replace("evidence:", "evidence ")}` : null,
        o.you_may_sign && !o.met ? "You may sign this" : null].filter(Boolean) })),
    ...external.map((o) => ({ name: `${o.system} readiness`, tone: o.confirmed ? "good" : "warn", status: o.confirmed ? "satisfied" : "pending",
      statusLabel: o.confirmed ? "Confirmed" : "Before commit", why: [o.condition, o.confirmed && o.valid_until ? `valid until ${new Date(o.valid_until * 1000).toLocaleString()}` : null].filter(Boolean) })),
    ...errors.map((f) => ({ name: f.rule, tone: "bad", status: "Rejected", statusLabel: "Blocking", why: [f.message] })),
    ...warnings.map((f) => ({ name: f.rule, tone: "warn", status: "warning", statusLabel: "Warning", why: [f.message] })),
  ];
  if (!reqItems.length) reqItems.push({ name: "No signatures or checks pending", tone: "good", status: "satisfied", statusLabel: "Ready", why: ["The engine requires nothing more before commit."] });

  const sigList = r.approvals.length ? h("div.stack-sm", {}, r.approvals.map((a) => h("div.row", {}, person(a.approver),
    a.meaning === "dissent" ? badge("Rejected", "Dissent") : badge("Approved", "Signed"), a.binds ? null : badge("Stale", "Stale")))) : empty("No signatures yet.");

  const side = h("div.stack", {},
    r.agent_run ? agentCard(r.agent_run) : null,
    card("Requirements", requirements(reqItems), { foot: h("span.muted", {}, "The engine re-checks all of these at commit.") }),
    card("Signatures", sigList, { count: r.approvals.length }),
    card("Impact", r.impact.length ? h("div.chips", {}, r.impact.map((pn) => h("a", { href: itemLink(pn) }, tag(pn)))) : empty("No assemblies above the changed items."),
      { foot: h("span.muted", {}, "Assemblies whose structure includes what changes.") }),
    r.reactions.length ? card("Work it will request", h("ul", {}, r.reactions.map((x) => h("li", {}, `${x.team}: ${x.task}`)))) : null);

  const bar = tabs([{ id: "changes", label: "Changes", count: r.entities.length + r.releases.length }, { id: "steps", label: "Steps", count: r.intents.length },
    { id: "sign", label: "What a signature binds" }], tab, (t) => navigate("/changesets/" + id, { tab: t }));
  let main;
  if (tab === "steps") main = card("Steps (intents)", table({ rows: r.intents.map((x, i) => ({ ...x, i: i + 1 })), empty: "No steps yet. Add one.",
    columns: [{ label: "#", key: "i", align: "right" }, { label: "Intent", render: (x) => h("strong", {}, INTENTS[x.intent]?.title || x.intent) },
      { label: "Parameters", render: (x) => h("code", {}, JSON.stringify(x.params)) }] }), { flush: true });
  else if (tab === "sign") main = h("div.stack", {}, card("What a signature binds", h("div.stack-sm", {},
    h("p", {}, "A signature binds to this exact diff and to everything the change set read. If either changes before commit, the signature stops counting."),
    r.rendering ? h("pre.render", {}, r.rendering) : empty("Committed: the record holds the result."),
    r.rendering_matches === true ? badge("satisfied", "Matches what was submitted") : r.rendering_matches === false ? badge("Rejected", "Does not match") : null)));
  else main = h("div.stack", {}, r.entities.length || r.releases.length ? [...r.entities.map((e) => diffEntity(e, r.change_set)), ...r.releases.map((x) => h("div.diff-entity", {},
    h("header", {}, tag("release", "good"), h("strong", {}, x.label), h("span.muted", {}, `in ${x.view}`), x.accountable_to ? h("span.small.muted", {}, `accountable to ${x.accountable_to}`) : null)))]
    : empty("No changes yet.", ownerSide ? "Add a step to start." : ""));

  return h("div", {}, head, notes.length ? h("div.stack-sm", { style: { marginBottom: "16px" } }, notes) : null,
    h("div.split", {}, h("div", {}, bar, main), side));
}

function diffEntity(e, cs) {
  const props = Object.entries(e.created ? e.props : e.changed).sort(([a], [b]) => a.localeCompare(b));
  const isPart = e.label && !e.label.startsWith("e:") && ["MechanicalPart", "Assembly", "Document", "ManufacturingKit", "Change"].includes(e.type);
  return h("div.diff-entity", {},
    h("header", {}, e.created ? tag("new", "good") : tag("changed", "info"), h("strong", {}, isPart ? h("a", { href: e.type === "Change" ? link("/changes/" + e.label) : itemLink(e.label) }, e.label) : e.label),
      h("span.muted.small", {}, e.type), h("span.spacer"), h("span.small.muted", {}, plural(props.length, "property", "properties"))),
    props.length ? h("table", {}, h("tbody", {}, props.map(([p, v]) => h("tr", {}, h("td.prop", {}, p),
      h("td", {}, e.created ? null : h("span.del", { title: v.before_label ? String(v.before) : null }, v.before_label ?? value(v.before)), e.created ? null : " → ",
        h("span.ins", { title: v.after_label ? String(v.after) : null }, v.after_label ?? value(v.after)),
        v.cited ? h("div.small.muted", {}, "cited: ", h("code", {}, v.cited)) : null))))) : null,
    e.type === "Representation" ? fileChange(e, cs) : null);
}

// A file a change set brings in or replaces: images side by side, other files as downloads (the engine decides who
// may review the change set, and so who may open these).
function fileChange(e, cs) {
  const hash = e.props.content_hash;
  if (!hash) return null;
  const name = e.label || "file";
  const url = (digest) => `/api/changesets/${cs}/files/${digest}`;
  const isImage = /\.png$/i.test(name) || (e.props.format && e.props.format.after === "png");
  if (isImage) return h("div.file-compare", {},
    hash.before ? h("figure", {}, h("img", { src: url(hash.before), alt: `${name} before` }), h("figcaption.small.muted", {}, "before")) : null,
    hash.before ? h("span.muted", {}, "→") : null,
    h("figure", {}, h("img", { src: url(hash.after), alt: `${name} after` }), h("figcaption.small.muted", {}, hash.before ? "after" : "new")));
  return h("div.file-compare.small", {},
    hash.before ? h("a", { href: url(hash.before), download: "" }, "download before") : null,
    h("a", { href: url(hash.after), download: "" }, hash.before ? "download after" : "download"));
}

function addStep(ctx, r, reload) {
  const names = Object.keys(INTENTS);
  const sel = h("select", { id: "step-intent" }, names.map((n) => h("option", { value: n }, INTENTS[n].title)));
  const holder = h("div");
  let form;
  const draw = () => { form = intentForm(sel.value, {}, {}); mount(holder, form.el); };
  sel.addEventListener("change", draw);
  draw();
  const status = h("div");
  const ok = button("Add and check", { kind: "primary", onclick: async () => {
    let params;
    try { params = form.read(); } catch (e) { mount(status, notice("bad", e.message)); return; }
    try {
      await post(`/api/changesets/${r.change_set}/intents`, { intent: sel.value, params });
      await post(`/api/changesets/${r.change_set}/dry-run`);
      d.close(); reload(); toast("Step added and checked");
    } catch (e) { mount(status, notice("bad", "The engine refused the step", errorText(e))); }
  } });
  const d = dialog({ title: "Add a step", wide: true, intro: "Each step is a typed intent. The engine validates and authorizes it as you add it.",
    body: h("div.stack", {}, h("div.field", {}, h("label", { for: "step-intent" }, "Intent"), sel), holder, status),
    actions: [button("Cancel", { onclick: () => d.close() }), ok] });
}

function signDialog(ctx, r, meaning, reload) {
  const highRisk = r.risk_tier === "T2" || r.risk_tier === "T3";
  const viewed = h("input", { type: "checkbox", id: "viewed" });
  const confirm = h("input", { type: "checkbox", id: "confirm" });
  const status = h("div");
  const ok = button(meaning === "dissent" ? "Record dissent" : "Sign", { kind: meaning === "dissent" ? "danger" : "primary", onclick: async () => {
    if (highRisk && !viewed.checked) { mount(status, notice("bad", "Mark that you reviewed every changed object first")); return; }
    if (!confirm.checked) { mount(status, notice("bad", "Confirm your signature")); return; }
    try {
      const out = await post(`/api/changesets/${r.change_set}/approve`, { meaning, confirm: true, expect: r.bound });
      d.close(); ctx.refreshCounts(); reload();
      toast(meaning === "dissent" ? "Dissent recorded (it does not count toward approval)" : out.state === "Approved" ? "Signed: all signatures are in" : "Signed: more signatures are needed", "good");
    } catch (e) { mount(status, notice("bad", "The engine refused the signature", errorText(e))); }
  } });
  const d = dialog({ title: meaning === "dissent" ? "Record a dissent" : "Sign this change set",
    intro: meaning === "dissent" ? "A dissent is recorded with the change set and in its history. It never counts toward approval."
      : "Your signature binds to this exact diff and to what it read. If either changes, it stops counting.",
    body: h("div.stack", {},
      kv([["Change set", r.purpose], ["Changes", plural(r.entities.length + r.releases.length, "object")], ["Risk tier", r.risk_tier || "—"],
        ["Drafted by", chain(r.chain)]]),
      highRisk ? h("label.row", { for: "viewed" }, viewed, "I reviewed every changed object") : null,
      h("label.row", { for: "confirm" }, confirm, meaning === "dissent" ? "I dissent from this change" : "I approve this change with my signature"),
      h("p.small.muted", {}, "Development sign-in: re-authentication is simulated here. A production edge asks you to authenticate again (21 CFR 11.200)."),
      status),
    actions: [button("Cancel", { onclick: () => d.close() }), ok] });
}

// An agent's change set: its hand-back (a claim), the agent host's check of that claim against the record, and the
// calls the engine refused. Reviewers judge the diff; this says how the draft came about.
function agentCard(a) {
  const checks = a.checks.map((c) => ({ name: c.claim, tone: c.ok ? "good" : "bad", status: c.ok ? "satisfied" : "unsatisfied",
    statusLabel: c.ok ? "True" : "Not true", why: [`Record: ${c.actual}`] }));
  return card("Drafted by an agent", h("div.stack-sm", {},
    h("div.row", {}, person(a.agent), h("span.small.muted", {}, "for"), person(a.requester), badge(a.state)),
    h("div.small.muted", {}, `Delegated work: ${a.task}`),
    a.handback?.summary ? h("div", {}, h("div.small.muted", {}, "The agent's account: a claim, not a fact"), h("blockquote.account", {}, a.handback.summary))
      : a.handback ? h("div.small.muted", {}, `Hand-back: ${a.handback.outcome}. The agent's own words are shown to the person who delegated the work.`) : null,
    checks.length ? h("div", {}, h("div.small.muted", {}, "Checked against the record by the agent host"), requirements(checks)) : null,
    a.boundaries.length ? notice("warn", `The agent hit ${plural(a.boundaries.length, "boundary", "boundaries")}`,
      a.boundaries.map((x) => `${x.tool}: ${x.status}${x.text ? ` (${x.text})` : ""}`).join("; "))
      : h("div.small.muted", {}, "No refused calls.")),
    { foot: a.run_visible ? h("a", { href: link("/runs/" + a.run) }, `See the whole run (${plural(a.actions, "tool call")})`)
      : h("span.muted", {}, "The full run is visible to the person who delegated it and to the agent's sponsor.") });
}
