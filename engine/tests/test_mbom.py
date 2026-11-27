# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-3 EBOM → Plant A MBOM: plant scope, release-only references, accountability, delegation (INV-07/14/18)."""
import unittest

from helpers import EBOM_A, PLANNER, PLANT_RULES, SUBPLANNER, SoRTestCase
from sor.errors import Denied, Rejected


class TestUC3Mbom(SoRTestCase):
    def test_uc3_ebom_to_mbom(self):
        cs, out = self.do_mbom()
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(out["releases"], ["A-10:manufacturing@A:A"])
        tree = self.k.resolve("human:m.ali", "A-10", "manufacturing@A", "RELEASED")["tree"]
        top = {c["part_number"]: c for c in tree["children"]}
        self.assertEqual(set(top), {"K-1", "K-2", "S-7"})
        self.assertEqual(top["S-7"]["station"], "FA-3")
        self.assertEqual({c["part_number"] for c in top["K-1"]["children"]}, {"H-100", "P-100", "F-8"})
        self.assertTrue(all(c["pinned"].endswith(":engineering:A") for c in top["K-1"]["children"]))

    def test_uc3_approver_must_be_independent_and_qualified(self):
        tok = self.planner_token()
        cs = self.draft(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                    "rules": PLANT_RULES})], tok)
        dr = self.propose(PLANNER, cs)
        self.assertEqual(dr["obligations"][0]["qualification"], ["manufacturing_authority", "plant:A"])
        for who in ("human:k.lee", "human:j.ortiz"):           # requester and sponsor are in the chain
            with self.assertRaises(Denied):
                self.k.approve(cs, who)
        with self.assertRaises(Denied):                        # not qualified for plant A
            self.k.approve(cs, "human:r.chen")
        self.k.approve(cs, "human:m.ali")
        self.assertEqual(self.k.commit(cs, PLANNER)["status"], "Committed")

    def test_uc3_erp_confirmation_required_for_mbom_release(self):
        cs, out = self.do_mbom(confirm_erp=False)
        self.assertEqual(out["status"], "Rejected")
        self.assertEqual(out["unmet"][0]["system"], "ERP")

    def test_uc3_planner_cannot_edit_ebom(self):
        tok = self.planner_token(intents=("set_attributes", "derive_mbom"))
        cs = self.k.open_change_set(PLANNER, "x", capability=tok)
        with self.assertRaises(Denied):
            self.k.apply_intent(cs, PLANNER, "set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})

    def test_uc3_allocation_must_reference_release(self):
        tok = self.planner_token()
        cs = self.k.open_change_set(PLANNER, "x", capability=tok)
        with self.assertRaises(Rejected):
            self.k.apply_intent(cs, PLANNER, "allocate", {"mbom_usage": "K-1", "ebom_release": "A-10",
                                                          "ebom_usage": "whatever"})

    def test_uc3_accountability_blocks_release(self):
        tok = self.planner_token()
        flat = self.k.flatten_release(EBOM_A)
        h100 = next(f["usage"] for f in flat if f["pin"] == "H-100:engineering:A")
        cs = self.draft(PLANNER, [("add_usage", {"parent": "A-10", "child": "K-1", "view": "manufacturing@A", "qty": 1})], tok)
        self.propose(PLANNER, cs)
        self.k.approve(cs, "human:m.ali")
        self.k.commit(cs, PLANNER)
        k1_usage = self.k.view().usages_of_parent(self.eid("A-10"), "manufacturing@A")[0]
        cs = self.draft(PLANNER, [
            ("add_usage", {"parent": "K-1", "child": "rel:H-100:engineering:A", "view": "manufacturing@A", "qty": 1}),
            ("release", {"definition": "A-10", "view": "manufacturing@A", "accountable_to": EBOM_A})], tok)
        findings = self.k.dry_run(cs, PLANNER)["findings"]
        self.assertIn("accountability.incomplete", {f["rule"] for f in findings})
        self.assertTrue(k1_usage and h100)

    def test_uc3_mbom_must_not_reference_working_ebom_items(self):
        tok = self.planner_token()
        cs = self.draft(PLANNER, [("add_usage", {"parent": "A-10", "child": "H-100", "view": "manufacturing@A",
                                                 "qty": 1})], tok)
        self.assertIn("reference.release_only", {f["rule"] for f in self.k.dry_run(cs, PLANNER)["findings"]})

    def test_delegation_attenuates_and_cannot_widen(self):
        parent = self.planner_token(delegation_depth=1)
        _, out = self.full(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                       "rules": PLANT_RULES})], "human:m.ali", parent)
        self.assertEqual(out["status"], "Committed", out)        # K-1, K-2 now lie inside A-10's Plant A structure
        k2 = self.eid("K-2")
        child = self.k.caps.attenuate(parent, SUBPLANNER, ["add_usage"], [{"kind": "entities", "ids": [k2]}],
                                      max_objects=10, ttl_s=3600)
        hops = self.k.caps.verify(child)
        self.assertEqual([h["holder"] for h in hops], [PLANNER, SUBPLANNER])
        with self.assertRaises(Denied):                                      # wider scope
            self.k.caps.attenuate(parent, SUBPLANNER, ["add_usage"], [{"kind": "program", "program": "program:X"}])
        with self.assertRaises(Denied):                                      # extra intent
            self.k.caps.attenuate(parent, SUBPLANNER, ["derive_mbom"], [{"kind": "entities", "ids": [k2]}])
        with self.assertRaises(Denied):                                      # depth exhausted at child
            self.k.caps.attenuate(child, SUBPLANNER, ["add_usage"], [{"kind": "entities", "ids": [k2]}])
        # Semantic subsumption at commit: the sub-agent may write under K-2 but not under K-1.
        cs = self.draft(SUBPLANNER, [("add_usage", {"parent": "K-2", "child": "rel:B-2:engineering:A",
                                                    "view": "manufacturing@A", "qty": 2, "slot": "spare"})], child)
        self.propose(SUBPLANNER, cs)
        self.k.approve(cs, "human:m.ali")
        self.assertEqual(self.k.commit(cs, SUBPLANNER)["status"], "Committed")
        cs2 = self.k.open_change_set(SUBPLANNER, "x", capability=child)
        with self.assertRaises(Denied):
            self.k.apply_intent(cs2, SUBPLANNER, "add_usage", {"parent": "K-1", "child": "rel:H-100:engineering:A",
                                                               "view": "manufacturing@A", "qty": 1})
        # Actor chain records every hop: requester, sponsor, parent agent, sub-agent.
        self.assertEqual(self.k._load_cs(cs)["chain"], ["human:k.lee", "human:j.ortiz", PLANNER, SUBPLANNER])


if __name__ == "__main__":
    unittest.main()
