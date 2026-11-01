// Run a short change set from a page action: open, add steps, check; commit straight away when the engine needs
// no signature, otherwise submit it and open the change set page so the signers can be seen.
import { post } from "./api.js";
import { toast, errorText } from "./ui.js";

export async function quickChange(ctx, { purpose, change, intents }) {
  try {
    const { change_set: cs } = await post("/api/changesets", { purpose, change });
    for (const [intent, params] of intents) await post(`/api/changesets/${cs}/intents`, { intent, params });
    const dr = await post(`/api/changesets/${cs}/dry-run`);
    if (dr.state !== "Proposed") {
      toast("The check found problems: see the change set", "bad");
      ctx.navigate("/changesets/" + cs);
      return { change_set: cs, state: dr.state };
    }
    await post(`/api/changesets/${cs}/submit`);
    const needs = dr.obligations.filter((o) => o.kind === "approval");
    if (!needs.length && !dr.obligations.length) {
      const out = await post(`/api/changesets/${cs}/commit`);
      ctx.refreshCounts();
      if (out.status === "Committed") { toast(`Committed at commit ${out.csn}`, "good"); return { change_set: cs, committed: true }; }
      toast(`${out.status}: ${out.message || ""}`, "bad");
      ctx.navigate("/changesets/" + cs);
      return { change_set: cs, state: out.status };
    }
    toast("Submitted: it needs signatures before commit");
    ctx.refreshCounts();
    ctx.navigate("/changesets/" + cs);
    return { change_set: cs, state: "UnderReview" };
  } catch (e) {
    toast(errorText(e), "bad");
    throw e;
  }
}
