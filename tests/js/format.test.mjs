// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Run: node --test tests/js
import test from "node:test";
import assert from "node:assert/strict";
import { who, initials, qualification, relative, tone, stateLabel, value, viewLabel, plural, effectivity } from "../../web/js/format.js";
import { parse, link, itemLink } from "../../web/js/router.js";

test("principals read as names", () => {
  assert.equal(who("human:e.mueller"), "e.mueller");
  assert.equal(who("agent:design-asst#1"), "design-asst (agent)");
  assert.equal(who("svc:change-driver"), "change-driver (service)");
  assert.equal(initials("human:e.mueller"), "EM");
  assert.equal(initials("human:admin1"), "A");
});

test("qualifications read as role and scope", () => {
  assert.equal(qualification(["design_authority", "program:X"]), "design authority · X");
  assert.equal(qualification(["admin", "platform"]), "admin");
  assert.equal(qualification(["manufacturing_authority", "plant:B"]), "manufacturing authority · B");
});

test("relative times, past and future", () => {
  assert.equal(relative(1000, 1000 + 3 * 86400 + 5), "3 d ago");
  assert.equal(relative(1000 + 7200, 1000), "in 2 h");
  assert.equal(relative(1000, 1010), "just now");
});

test("one tone vocabulary for every state", () => {
  assert.equal(tone("Committed"), "good");
  assert.equal(tone("unsatisfied"), "bad");
  assert.equal(tone("UnderReview"), "info");
  assert.equal(tone("Stale"), "warn");
  assert.equal(tone("something-new"), "neutral");
  assert.equal(stateLabel("UnderReview"), "Under review");
  assert.equal(stateLabel("CONDITIONAL"), "Needs approval");
});

test("values and views", () => {
  assert.equal(value({ value: 0.3, unit: "kg" }), "0.3 kg");
  assert.equal(value(null), "—");
  assert.equal(value(["itar"]), "itar");
  assert.equal(value([{ representation: "e:12ab", content_hash: "0123456789abcdef" }, { hidden: true }]),
    "e:12ab @ 0123456789ab, a hidden file");                   // CAD file references, not [object Object]
  assert.equal(viewLabel("manufacturing@B"), "Plant B");
  assert.equal(plural(1, "line"), "1 line");
  assert.equal(plural(2, "line"), "2 lines");
});

test("routes parse with params and query", () => {
  assert.deepEqual(parse("#/items/A-10?tab=structure"),
    { name: "item", params: { ref: "A-10" }, query: { tab: "structure" }, path: "/items/A-10" });
  assert.equal(parse("#/changesets/cs:0a1b2c").params.cs, "cs:0a1b2c");
  assert.equal(parse("").name, "home");
  assert.equal(parse("#/admin/users").params.section, "users");
  assert.equal(parse("#/nowhere").name, "notfound");
  assert.equal(link("/compare", { root: "A-10", x: null }), "#/compare?root=A-10");
  assert.equal(itemLink("ECN 1"), "#/items/ECN%201");
});

test("effectivity reads as units and dates", () => {
  assert.equal(effectivity({ eff_date_to: "2027-06-30" }), "until 2027-06-30");
  assert.equal(effectivity({ eff_date_from: "2027-07-01" }), "from 2027-07-01");
  assert.equal(effectivity({ eff_from: 1001 }), "units 1001–∞");
  assert.equal(effectivity(undefined), "");
});
