# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-4 multi-agent collaboration and the brief's concurrency scenarios S1, S2, S4, S7 (INV-08/09/15)."""
import threading
import unittest

from helpers import DESIGN, EBOM_A, PLANNER, PLANT_RULES, QUALITY, SoRTestCase
from sor.errors import Denied, Rejected
from sor.kernel import Kernel


def thickness(value):
    return ("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": value}})


class TestConcurrency(SoRTestCase):
    def _approved(self, principal, intents, token, approver="human:r.chen"):
        cs = self.draft(principal, intents, token)
        self.propose(principal, cs)
        self.k.approve(cs, approver)
        return cs

    def test_s1_same_object_write_write_conflict(self):
        tok = self.design_token()
        a = self._approved(DESIGN, [thickness(5.5)], tok)
        b = self._approved(DESIGN, [thickness(6.5)], tok)
        self.assertEqual(self.k.commit(a, DESIGN)["status"], "Committed")
        out = self.k.commit(b, DESIGN)
        self.assertEqual(out["status"], "Conflicted", out)
        self.assertEqual(out["conflicts"][0]["type"], "write_write")
        self.assertEqual(self.k.head_prop(self.eid("P-100"), "thickness_mm"), 5.5)   # no lost update

    def test_s1_threads_exactly_one_wins(self):
        tok = self.design_token()
        a = self._approved(DESIGN, [thickness(5.5)], tok)
        b = self._approved(DESIGN, [thickness(6.5)], tok)
        results = {}

        def run(name, cs):
            k = Kernel(self.db, now=self.clock)
            results[name] = k.commit(cs, DESIGN)["status"]
            k.close()
        threads = [threading.Thread(target=run, args=(n, c)) for n, c in (("a", a), ("b", b))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results.values()), ["Committed", "Conflicted"])
        self.assertTrue(self.k.verify_history()["ok"])

    def test_s2_write_skew_cycle_rejected(self):
        _, out = self.full("human:e.mueller", [
            ("create_part", {"type": "Assembly", "part_number": "X-1", "program": "program:X", "assertions": {"name": "X1"}}),
            ("create_part", {"type": "Assembly", "part_number": "X-2", "program": "program:X", "assertions": {"name": "X2"}})],
            "human:r.chen")
        self.assertEqual(out["status"], "Committed")
        tok = self.design_token()
        a = self._approved(DESIGN, [("add_usage", {"parent": "X-1", "child": "X-2", "qty": 1})], tok)
        b = self._approved(DESIGN, [("add_usage", {"parent": "X-2", "child": "X-1", "qty": 1})], tok)
        self.assertEqual(self.k.commit(a, DESIGN)["status"], "Committed")
        out = self.k.commit(b, DESIGN)                       # each acyclic alone; together a cycle
        self.assertEqual(out["status"], "Rejected", out)
        self.assertEqual(out["findings"][0]["rule"], "structure.acyclic")

    def test_s2_effectivity_overlap_rejected(self):
        tok = self.design_token()
        a = self._approved(DESIGN, [("add_usage", {"parent": "A-10", "child": "H-100", "qty": 1, "slot": "60",
                                                   "eff_from": 1, "eff_to": 100})], tok)
        b = self._approved(DESIGN, [("add_usage", {"parent": "A-10", "child": "P-100", "qty": 1, "slot": "60",
                                                   "eff_from": 50, "eff_to": 200})], tok)
        self.assertEqual(self.k.commit(a, DESIGN)["status"], "Committed")
        out = self.k.commit(b, DESIGN)
        self.assertEqual(out["status"], "Rejected")
        self.assertEqual(out["findings"][0]["rule"], "effectivity.non_overlap")

    def test_s4_authorization_lost_mid_task(self):
        tok = self.planner_token()
        cs = self._approved(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                        "rules": PLANT_RULES})], tok, "human:m.ali")
        self.k.update_directory(lambda d: d.unassign_role("human:j.ortiz", "PlantPlanner@A"),
                                revoke=["principal:human:j.ortiz"])
        out = self.k.commit(cs, PLANNER)                      # gateway caches are irrelevant: checked in-tx
        self.assertEqual(out["status"], "Denied", out)
        with self.assertRaises(Denied):
            self.k.apply_intent(cs, PLANNER, "add_usage", {"parent": "A-10", "child": "K-1",
                                                           "view": "manufacturing@A", "qty": 1})
        self.assertEqual(self.k.head(), 4)                    # nothing partial reached main

    def test_s4_capability_revoked(self):
        tok = self.design_token()
        cs = self._approved(DESIGN, [thickness(5.5)], tok)
        self.k.caps.revoke(tok.split(".")[0])
        self.assertEqual(self.k.commit(cs, DESIGN)["status"], "Denied")

    def test_s7_undo_with_dependent_change(self):
        self.create_p200()
        tok = self.design_token()
        cs7, out7 = self.full(DESIGN, [("supersede_part", {"old": "P-100", "new": "P-200", "parents": ["A-10"],
                                                            "eff_from": 1001})], "human:r.chen", tok)
        self.assertEqual(out7["status"], "Committed")
        new_usage = next(u for u in self.k.view().usages_with_child(self.eid("P-200")))
        cs8, out8 = self.full(DESIGN, [("set_attributes", {"entity": new_usage, "assertions": {"qty": 3}})],
                              "human:r.chen", tok)
        self.assertEqual(out8["status"], "Committed")
        cs = self.k.open_change_set(DESIGN, "defect DR-91", capability=tok)
        with self.assertRaises(Rejected) as ctx:              # dependent change surfaces, nothing is overwritten
            self.k.apply_intent(cs, DESIGN, "revert", {"change_set": cs7})
        self.assertEqual(ctx.exception.details["conflicts"][0]["dependent_change_set"], cs8)
        _, r8 = self.full(DESIGN, [("revert", {"change_set": cs8})], "human:r.chen", tok)
        self.assertEqual(r8["status"], "Committed", r8)
        _, r7 = self.full(DESIGN, [("revert", {"change_set": cs7})], "human:r.chen", tok)
        self.assertEqual(r7["status"], "Committed", r7)
        kids = {c["part_number"] for c in self.k.resolve("human:r.chen", "A-10", unit=2000)["tree"]["children"]}
        self.assertIn("P-100", kids)
        self.assertNotIn("P-200", kids)
        self.assertTrue(self.k.verify_history()["ok"])        # history preserved: CS7, CS8 and both reverts
        self.assertIsNotNone(self.k.commit_csn(cs7))


class TestUC4MultiAgent(SoRTestCase):
    def test_uc4_multi_agent_change(self):
        self.create_p200()
        q_tok, d_tok = self.quality_token(), self.design_token()
        q = self.draft(QUALITY, [("add_characteristic", {"definition": "P-200", "name": "thickness",
                                                         "nominal": 6.0, "tolerance": 0.1, "method": "CMM",
                                                         "expects": {"P-200.thickness_mm": 6.0}})], q_tok)
        self.propose(QUALITY, q)
        with self.assertRaises(Denied):
            self.k.approve(q, "human:q.nguyen")                # sponsor of the quality agent
        with self.assertRaises(Denied):
            self.k.approve(q, DESIGN)                          # agents never approve
        self.k.approve(q, "human:r.chen")
        _, d = self.full(DESIGN, [("set_attributes", {"entity": "P-200", "assertions": {"thickness_mm": 6.2}})],
                         "human:r.chen", d_tok)
        self.assertEqual(d["status"], "Committed")
        out = self.k.commit(q, QUALITY)                         # replay: precondition no longer holds
        self.assertEqual(out["status"], "Conflicted", out)
        self.assertEqual(out["actual"], 6.2)
        # Quality agent replans against the new nominal; accountability is per agent and per change set.
        q2, out2 = self.full(QUALITY, [("add_characteristic", {"definition": "P-200", "name": "thickness",
                                                               "nominal": 6.2, "tolerance": 0.1, "method": "CMM",
                                                               "expects": {"P-200.thickness_mm": 6.2}})],
                             "human:r.chen", q_tok)
        self.assertEqual(out2["status"], "Committed")
        chains = {r["chain"][-1] for r in self.k.history("P-200")}
        self.assertIn(DESIGN, chains)


if __name__ == "__main__":
    unittest.main()
