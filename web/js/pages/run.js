// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// One agent run: what was delegated (frozen at delegation), the agent's activity stream, its hand-back checked against
// the record, and what the delegator may do (stop, instruct, revoke). The stream is the agent's account; the record
// is the truth. The page follows a live run by polling.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link } from "../router.js";
import { who, dateTime } from "../format.js";
import { badge, tag, card, kv, person, button, dialog, toast, errorText, notice, when, empty, requirements } from "../ui.js";

const ENDED = ["done", "handed_back", "stopped", "failed", "interrupted"];
const PLANNERS = { builtin: "Built-in planner (deterministic, no AI)", claude: "Claude (API)", "claude-code": "Claude Code agent (real model)" };

export async function render(ctx) {
  const id = ctx.params.id;
  let run = await get(`/api/agents/runs/${id}`);
  const root = h("div");
  let shown = "";
  const draw = () => {
    const key = `${run.state}:${run.events.length}`;
    if (key === shown) return;
    shown = key;
    mount(root, page(ctx, run, refresh));
  };
  const refresh = async () => { run = await get(`/api/agents/runs/${id}`); draw(); };
  draw();
  const poll = async () => {
    if (!document.body.contains(root) || ENDED.includes(run.state)) return;
    try { await refresh(); } catch { /* keep polling: the next tick may succeed */ }
    setTimeout(poll, run.state === "waiting_review" ? 3000 : 1000);
  };
  setTimeout(poll, 1000);
  return root;
}

function page(ctx, run, refresh) {
  const me = ctx.state.me.principal;
  const full = run.visibility === "full";
  const live = !ENDED.includes(run.state);
  const b = run.brief || {};
  const actions = h("div.row");
  if (live && (me === run.requester || me === run.sponsor || ctx.state.me.admin))
    actions.append(button("Stop", { kind: "danger", onclick: () => stopDialog(run, refresh) }));
  if (live && full && ["claude", "claude-code"].includes(run.planner))
    actions.append(button("Send an instruction", { onclick: () => instructDialog(run, refresh) }));
  if (run.change_set) actions.append(h("a.btn", { href: link("/changesets/" + run.change_set) }, "Open its change set"));

  const head = h("div.page-head", {},
    h("div.title", {},
      h("div.eyebrow", {}, "Agent run", h("code", {}, run.id), badge(run.state), live ? h("span.small.muted", {}, run.state === "waiting_review" ? "parked" : "live") : null),
      h("h1", {}, run.task || "Delegated work"),
      h("div.row", { style: { marginTop: "6px" } }, person(run.agent), h("span.muted.small", {}, "working for"), person(run.requester),
        run.sponsor !== run.requester ? [h("span.muted.small", {}, "sponsor"), person(run.sponsor)] : null)),
    actions);

  const notes = [];
  if (!full) notes.push(notice("info", "You see who did what and when, not what the agent read",
    "The full stream is shown to the person who delegated the work and to the agent's sponsor, when they are cleared for everything the agent may read."));
  if (run.state === "waiting_review") notes.push(notice("warn", "Waiting for a person to sign",
    "The agent cannot sign its own work. When the required signer signs the change set, the agent resumes; if they dissent or nobody signs, it stays parked."));
  if (run.state === "interrupted") notes.push(notice("warn", "Interrupted", "The agent host restarted during this run. Whatever the agent drafted or committed is in the record; delegate again to continue."));

  const hb = [...run.events].reverse().find((e) => e.kind === "handback");
  const checks = ([...run.events].reverse().find((e) => e.kind === "verified") || {}).checks || [];
  const boundaries = run.events.filter((e) => e.kind === "boundary");

  const side = h("div.stack", {},
    full ? card("Delegation", kv([
      ["Work item", h("span", {}, b.task, h("div.small.muted", {}, b.team, " · ", h("a", { href: link("/work") }, "Work")))],
      ["Change", b.change ? h("a", { href: link("/changes/" + b.change) }, b.change) : "—"],
      ["Planner", PLANNERS[run.planner] || run.planner],
      ["May draft", h("div.chips", {}, (b.capability?.intents || []).map((i) => tag(i)))],
      ["Where", scopeText(b.capability?.write_scope, b.part_number)],
      ["Budget", `${b.capability?.max_objects} objects`],
      ...(b.max_calls ? [["Tool calls", `at most ${b.max_calls}`]] : []),
      ["Expires", when(b.capability?.exp)],
      ["Capability", h("span", {}, h("code.small", {}, run.capability), " ", h("a.small", { href: link("/agents") }, "revoke on Agents"))],
      b.instructions ? ["Instructions", b.instructions] : null,
      ["Cannot", "sign or approve anything, act outside this scope, or exceed the budget"],
    ]), { foot: h("span.muted", {}, `Frozen at delegation, ${dateTime(b.delegated_at)}.`) }) : null,
    hb ? card("Hand-back", h("div.stack-sm", {},
      h("div.row", {}, tag(hb.outcome, hb.outcome === "committed" ? "good" : hb.outcome === "submitted" ? "info" : "warn")),
      full ? h("div", {}, h("div.small.muted", {}, "The agent's account: a claim, not a fact"), h("blockquote.account", {}, hb.summary)) : null,
      checks.length ? h("div", {}, h("div.small.muted", {}, "Checked against the record by the agent host"),
        requirements(checks.map((c) => ({ name: c.claim, tone: c.ok ? "good" : "bad", status: c.ok ? "satisfied" : "unsatisfied",
          statusLabel: c.ok ? "True" : "Not true", why: [`Record: ${c.actual}`] })))) : null,
      full && hb.questions?.length ? h("div", {}, h("div.small.muted", {}, "Questions for you"), h("ul", {}, hb.questions.map((q) => h("li", {}, q)))) : null)) : null,
    card("Boundaries", boundaries.length ? h("ul.stream-plain", {}, boundaries.map((e) => h("li", {}, tag(e.status || "refused", "bad"), " ", h("code", {}, e.tool), full && e.text ? ` · ${e.text}` : "")))
      : empty("No refused calls.", "Every call the agent made was within its capability."),
      { count: boundaries.length, foot: h("span.muted", {}, "Calls the engine refused. The agent cannot work around them.") }));

  const stream = card("Activity", run.events.length ? h("ol.stream", {}, run.events.map((e) => eventRow(e, full)))
    : empty("Starting…"), { count: run.events.length, flush: true,
      foot: h("span.muted", {}, "Typed events: the agent's notes are its own account; actions and checks come from the engine and the host.") });

  return h("div", {}, head, notes.length ? h("div.stack-sm", { style: { marginBottom: "16px" } }, notes) : null,
    h("div.split", {}, stream, side));
}

function scopeText(scope, pn) {
  return h("code.small", {}, (scope || []).map((s) => s.kind === "view" ? `${s.view} of ${pn || "its item"}` : s.kind === "program" ? s.program : s.kind).join(", ") || "—");
}

function eventRow(e, full) {
  const time = h("span.ev-time", { title: dateTime(e.t) }, new Date(e.t * 1000).toLocaleTimeString());
  const row = (cls, label, ...body) => h("li", { class: "ev " + cls }, h("div.ev-head", {}, h("span.ev-kind", {}, label), time), ...body);
  switch (e.kind) {
    case "brief": return row("brief", "Delegated", full ? h("div", {}, `${who(e.brief?.requester)} delegated "${e.brief?.task}" under capability ${e.brief?.capability?.id}.`) : null);
    case "thought": return row("thought", "Agent's note", full ? h("div.account", {}, e.text) : null);
    case "action": return row(e.ok ? "action" : "action refused", e.ok ? "Tool call" : "Refused",
      h("div", {}, h("code", {}, e.tool), full && e.summary ? h("span.muted", {}, " · " + e.summary) : null),
      full ? h("details.small", {}, h("summary", {}, "arguments and engine answer"),
        h("pre.render", {}, JSON.stringify(e.args, null, 1)), h("pre.render", {}, JSON.stringify(e.result, null, 1))) : null);
    case "boundary": return row("boundary", "Boundary", h("div", {}, h("code", {}, e.tool), " refused", full && e.text ? `: ${e.text}` : ` (${e.status})`));
    case "handback": return row("handback", `Hand-back · ${e.outcome}`, full ? h("div.account", {}, e.summary) : null);
    case "verified": return row("verified", "Checked against the record", full ? h("ul.checks", {}, (e.checks || []).map((c) =>
      h("li", { class: c.ok ? "ok" : "bad" }, c.ok ? "✓ " : "✗ ", c.claim, h("span.muted", {}, ` (record: ${c.actual})`)))) : null);
    case "human": return row("human", "Person", full ? h("div", {}, `${who(e.by || "")}: ${e.text}`) : null);
    case "system": return row("system", "Host", full ? h("div.muted", {}, e.text) : h("div.muted", {}, e.state || ""));
    case "error": return row("error", "Error", full ? h("div", {}, e.text) : null);
    default: return row("", e.kind);
  }
}

function stopDialog(run, refresh) {
  const reason = h("input", { id: "stop-reason", placeholder: "Why (shown in the run)" });
  const abandon = h("input", { type: "checkbox", id: "stop-abandon" });
  const status = h("div");
  const d = dialog({ title: "Stop this run", intro: "The agent makes no further calls. Work it already committed stays in the record; its draft stays unless you abandon it.",
    body: h("div.stack", {}, h("div.field", {}, h("label", { for: "stop-reason" }, "Reason"), reason),
      run.change_set ? h("label.row.small", {}, abandon, `Also abandon its draft ${run.change_set} (if not committed)`) : null, status),
    actions: [button("Keep running", { onclick: () => d.close() }), button("Stop", { kind: "danger", onclick: async () => {
      try { await post(`/api/agents/runs/${run.id}/stop`, { reason: reason.value.trim(), abandon: abandon.checked }); d.close(); toast("Stopped"); refresh(); }
      catch (e) { mount(status, notice("bad", "Could not stop it", errorText(e))); }
    } })] });
}

function instructDialog(run, refresh) {
  const text = h("textarea", { id: "ins-text", placeholder: "e.g. use station B-2 for the sensor module" });
  const status = h("div");
  const d = dialog({ title: "Send an instruction", intro: "The agent reads it after its current tool call. It cannot widen what the capability allows.",
    body: h("div.stack", {}, h("div.field", {}, h("label", { for: "ins-text" }, "Instruction"), text), status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Send", { kind: "primary", onclick: async () => {
      try { await post(`/api/agents/runs/${run.id}/instruct`, { text: text.value }); d.close(); toast("Sent"); refresh(); }
      catch (e) { mount(status, notice("bad", "Could not send it", errorText(e))); }
    } })] });
}
