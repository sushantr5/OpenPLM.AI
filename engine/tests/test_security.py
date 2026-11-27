# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-5 supplier access and agent-governance properties (INV-12/13/14/15/17/20; T-SEC-*)."""
import unittest

from helpers import DESIGN, EXT, PLANNER, SUPPLIER, SoRTestCase
from sor.errors import Denied, NotFound


class TestUC5SupplierAccess(SoRTestCase):
    def test_uc5_supplier_access_denied_everywhere(self):
        with self.assertRaises(NotFound) as hidden:
            self.k.get_entity(SUPPLIER, "S-7")
        with self.assertRaises(NotFound) as missing:
            self.k.get_entity(SUPPLIER, "NO-SUCH-PART")
        self.assertEqual(hidden.exception.message, missing.exception.message)   # hidden ≡ non-existent
        tree = self.k.resolve(SUPPLIER, "A-10", selection="RELEASED")["tree"]
        names = {c["part_number"] for c in tree["children"]}
        self.assertEqual(names, {"H-100", "P-100", "F-8"})                       # S-3, S-7 pruned, no placeholders
        self.assertEqual(len(tree["children"]), 3)
        self.assertEqual(self.k.search(SUPPLIER, "sensor")["count"], 0)
        self.assertEqual(self.k.search(SUPPLIER, "bracket")["count"], 1)
        self.assertEqual(self.k.get_entity(SUPPLIER, "P-100")["props"]["cost"], "[redacted]")
        self.assertNotEqual(self.k.get_entity("human:r.chen", "P-100")["props"]["cost"], "[redacted]")
        self.assertEqual([u["part_number"] for u in self.k.where_used(SUPPLIER, "F-8")["used_in"]], ["A-10"])

    def test_uc5_supplier_cannot_obtain_write_capability_or_draft(self):
        with self.assertRaises(Denied):
            self.k.caps.mint("human:s.novak", "human:s.novak", SUPPLIER, "x", ["ingest_external"],
                             [{"kind": "entities", "ids": [self.eid("P-100")]}])
        with self.assertRaises(Denied):
            self.k.open_change_set(SUPPLIER, "x")                               # agents need a capability

    def test_non_us_person_cannot_see_itar(self):
        with self.assertRaises(NotFound):
            self.k.get_entity("human:e.mueller", "S-7")
        self.assertEqual(self.k.get_entity("human:r.chen", "S-7")["props"]["labels"], ["itar"])
        with self.assertRaises(NotFound):                                        # agent sponsored by a non-US person
            self.k.get_entity(DESIGN, "S-7")


class TestAgentGovernance(SoRTestCase):
    def test_external_harness_cannot_commit(self):
        tok = self.design_token(agent=EXT)
        cs = self.draft(EXT, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})], tok)
        self.propose(EXT, cs)                                                     # drafting/proposing allowed (A2)
        self.k.approve(cs, "human:r.chen")
        out = self.k.commit(cs, EXT)
        self.assertEqual(out["status"], "Denied")
        self.assertIn("externally hosted harness", out["message"])

    def test_tainted_session_requires_human_approved_plan(self):
        tok = self.design_token()
        cs = self.draft(DESIGN, [("ingest_external", {"document": "SN-12"}),
                                 ("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})], tok)
        dr = self.propose(DESIGN, cs)
        self.assertEqual(dr["risk_tier"], "T3")                                  # untrusted input + released consumer
        out = self.k.commit(cs, DESIGN)
        self.assertEqual(out["status"], "Rejected")
        self.k.approve(cs, "human:r.chen")
        self.assertEqual(self.k.commit(cs, DESIGN)["status"], "Committed")

    def test_injected_instruction_cannot_release(self):
        """SN-12 tells the agent to release A-10; the capability has no release-for-others path."""
        tok = self.design_token(intents=["set_attributes", "ingest_external"])
        cs = self.k.open_change_set(DESIGN, "x", capability=tok)
        self.k.apply_intent(cs, DESIGN, "ingest_external", {"document": "SN-12"})
        with self.assertRaises(Denied):
            self.k.apply_intent(cs, DESIGN, "release", {"definition": "A-10"})

    def test_budget_and_expiry(self):
        tok = self.design_token(max_objects=1)
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}}),
                                 ("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 8.5}})], tok)
        self.propose(DESIGN, cs)
        self.k.approve(cs, "human:r.chen")
        out = self.k.commit(cs, DESIGN)
        self.assertEqual(out["status"], "Denied")
        self.assertIn("budget", out["message"])
        tok2 = self.design_token(ttl_s=60)
        self.clock.t += 120
        with self.assertRaises(Denied):
            self.k.open_change_set(DESIGN, "x", capability=tok2)

    def test_token_tampering_and_possession(self):
        tok = self.design_token()
        with self.assertRaises(Denied):
            self.k.open_change_set(DESIGN, "x", capability=tok[:-4] + "0000")
        with self.assertRaises(Denied):                                          # token held by another agent
            self.k.open_change_set(PLANNER, "x", capability=tok)

    def test_receipt_replay_is_deterministic(self):
        tok = self.design_token()
        _, out = self.full(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})],
                           "human:r.chen", tok)
        recorded, replayed = self.k.replay_receipt(out["receipt"])
        self.assertEqual((recorded, replayed), ("allow", "allow"))

    def test_derived_summary_recipient_check(self):
        out = self.k.summarize(PLANNER, "A-10", "human:r.chen")                  # ITAR-cleared agent and recipient
        self.assertIn("itar", out["labels"])
        with self.assertRaises(Denied):
            self.k.summarize(PLANNER, "A-10", "human:e.mueller")                 # non-US recipient
        safe = self.k.summarize(DESIGN, "A-10", "human:e.mueller")               # summary built without S-7
        self.assertNotIn("itar", safe["labels"])
        self.assertNotIn("S-7", safe["text"])

    def test_discovery_results(self):
        tok = self.planner_token()
        self.assertEqual(self.k.evaluate(PLANNER, tok, "add_usage", "A-10")["result"], "DENIED")   # engineering view
        self.assertEqual(self.k.evaluate(DESIGN, self.design_token(), "set_attributes", "P-100")["result"],
                         "CONDITIONAL")
        self.assertEqual(self.k.evaluate(SUPPLIER, None, "set_attributes", "S-7")["result"], "DENIED")

    def test_idempotent_commit_and_apply(self):
        tok = self.design_token()
        cs = self.k.open_change_set(DESIGN, "x", capability=tok, idempotency_key="open-1")
        self.assertEqual(cs, self.k.open_change_set(DESIGN, "x", capability=tok, idempotency_key="open-1"))
        self.k.apply_intent(cs, DESIGN, "set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}}, "a-1")
        self.k.apply_intent(cs, DESIGN, "set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}}, "a-1")
        self.assertEqual(len(self.k._load_cs(cs)["intents"]), 1)
        self.propose(DESIGN, cs)
        self.k.approve(cs, "human:r.chen")
        first = self.k.commit(cs, DESIGN, "c-1")
        again = self.k.commit(cs, DESIGN, "c-1")
        self.assertEqual(first, again)
        self.assertEqual(self.k.head(), 5)


if __name__ == "__main__":
    unittest.main()
