// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Development sign-in: choose a person from the directory. There is no authentication in the workbench; the
// engine still decides everything that person may read, draft, sign or commit.
import { h } from "../dom.js";
import { get, post } from "../api.js";
import { who, qualification } from "../format.js";
import { avatar, notice, tag, toast, errorText, legalNotice } from "../ui.js";

const PERSONAS = {
  "human:e.mueller": "Design engineer (non-US)", "human:r.chen": "Design authority", "human:j.ortiz": "Plant A planner",
  "human:k.lee": "Plant A planner", "human:m.ali": "Plant A manufacturing authority", "human:q.nguyen": "Quality",
  "human:admin1": "Platform admin", "human:admin2": "Platform admin", "human:s.novak": "Supplier (external)",
  "human:b.one": "Change board", "human:b.two": "Change board", "human:b.three": "Change board",
  "human:c.meyer": "Configuration management", "human:b.kumar": "Plant B planner", "human:b.weber": "Plant B manufacturing authority",
};

export async function render({ onSignedIn }) {
  const { principals } = await get("/api/session/principals");
  const pick = async (p) => {
    try { await post("/api/session", { principal: p }); onSignedIn(); } catch (e) { toast(errorText(e), "bad"); }
  };
  return h("div.signin", {},
    h("div.row", {}, h("span.brand-mark", { "aria-hidden": "true", style: { width: "34px", height: "34px" } }, h("span")),
      h("div", {}, h("h1", {}, "OpenPLM.AI"), h("div.muted", {}, "The agent-native PLM system of record"))),
    h("div", { style: { marginTop: "16px" } }, notice("warn", "Development sign-in",
      "Choose who you are. There is no password: this is a local research tool. What you see and may do is decided by the engine for that person.")),
    h("div.people", {}, principals.map((p) => h("button.person-card", { onclick: () => pick(p.principal), disabled: p.disabled },
      avatar(p.principal, true),
      h("div", {}, h("strong", {}, who(p.principal)), p.disabled ? tag("disabled", "bad") : null,
        h("div.roles", {}, PERSONAS[p.principal] || p.roles.join(", ") || "no roles"),
        h("div.roles", {}, p.org !== "org:acme" ? p.org.replace("org:", "") : p.teams.map((t) => t.split(":")[1]).join(", ")))))),
    legalNotice());
}
