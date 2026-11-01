// Work queue for my teams: items from reactions, the change driver and escalations. Completing an item records who
// did it; it never changes the record by itself.
import { h, mount } from "../dom.js";
import { get, post } from "../api.js";
import { link, itemLink } from "../router.js";
import { badge, tag, card, table, when, button, dialog, toast, errorText, notice, person } from "../ui.js";

export async function render(ctx) {
  const closed = ctx.query.closed === "1";
  const rows = await get("/api/work", closed ? { closed: "1" } : {});
  const reload = () => ctx.navigate("/work", { closed: closed ? "1" : undefined, t: Date.now() });
  const claim = async (w) => { try { await post(`/api/work/${w.id}/claim`); toast("Claimed"); ctx.refreshCounts(); reload(); } catch (e) { toast(errorText(e), "bad"); } };
  return h("div", {},
    h("div.page-head", {}, h("div.title", {}, h("h1", {}, "Work"),
      h("div.sub", {}, `Teams: ${(ctx.state.me.teams || []).map((t) => t.split(":")[1]).join(", ") || "none"}. Items come from reactions, the change driver and escalations.`)),
      h("label.row.small", {}, h("input", { type: "checkbox", checked: closed, onchange: (e) => ctx.navigate("/work", { closed: e.target.checked ? "1" : undefined }) }), "Show closed")),
    card(null, table({ rows, empty: "No work for your teams.", rowClass: (w) => (w.overdue ? "late" : ""),
      columns: [
        { label: "Task", render: (w) => h("div", {}, w.task, h("div.small.muted", {},
          w.change_number ? h("a", { href: link("/changes/" + w.change_number) }, w.change_number) : null,
          w.part_number ? [" · ", h("a", { href: itemLink(w.part_number) }, w.part_number)] : null)) },
        { label: "Kind", render: (w) => tag(w.kind || "task", w.kind === "escalation" ? "warn" : "neutral") },
        { label: "Team", render: (w) => tag(w.team.split(":")[1]) },
        { label: "State", render: (w) => (w.overdue ? badge("overdue", "Overdue") : badge(w.state)) },
        { label: "Claimed by", render: (w) => (w.claimed_by ? person(w.claimed_by) : "—") },
        { label: "Due", render: (w) => when(w.due), nowrap: true },
        { label: "", render: (w) => ["open", "claimed"].includes(w.state) ? h("div.row", {},
          w.state === "open" ? button("Claim", { size: "sm", onclick: () => claim(w) }) : null,
          button("Complete", { size: "sm", onclick: () => completeDialog(ctx, w, reload) })) : (w.note ? h("span.small.muted", {}, w.note) : null) },
      ] }), { flush: true }));
}

function completeDialog(ctx, w, reload) {
  const cs = h("input", { id: "w-cs", placeholder: "cs:… (optional)" });
  const note = h("textarea", { id: "w-note", placeholder: "What was done" });
  const status = h("div");
  const d = dialog({ title: "Complete work item", intro: "Name the committed change set that did the work, if any. Completing never satisfies a guard by itself: only data in the record does.",
    body: h("div.stack", {}, h("div", {}, w.task), h("div.field", {}, h("label", { for: "w-cs" }, "Result change set"), cs),
      h("div.field", {}, h("label", { for: "w-note" }, "Note"), note), status),
    actions: [button("Cancel", { onclick: () => d.close() }), button("Complete", { kind: "primary", onclick: async () => {
      try { await post(`/api/work/${w.id}/complete`, { change_set: cs.value.trim() || null, note: note.value.trim() || null }); d.close(); toast("Completed"); ctx.refreshCounts(); reload(); }
      catch (e) { mount(status, notice("bad", "Could not complete it", errorText(e))); }
    } })] });
}
