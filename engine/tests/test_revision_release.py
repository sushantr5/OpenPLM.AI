# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-2 revision of released data, UC-6 release management, immutability and tamper evidence (INV-02/04/05/07/16)."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor.errors import Denied


class TestUC2Revision(SoRTestCase):
    def test_uc2_revise_released_component(self):
        before = self.k.release_row("P-100:engineering:A")
        tok = self.design_token()
        cs, out = self.full(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})],
                            "human:r.chen", tok)
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(out["risk_tier"], "T2")                         # released consumer → design authority
        after = self.k.release_row("P-100:engineering:A")
        self.assertEqual(before["merkle_root"], after["merkle_root"])    # released content untouched (INV-02)
        self.assertEqual(after["manifest"]["nodes"][after["definition"]]["props"]["thickness_mm"], 5.0)
        cs, out = self.full(DESIGN, [("release", {"definition": "P-100"})], "human:r.chen", tok)
        self.assertEqual(out["releases"], ["P-100:engineering:B"])
        tree = self.k.resolve("human:r.chen", "A-10", selection="RELEASED")["tree"]
        pins = {c["part_number"]: c["pinned"] for c in tree["children"]}
        self.assertEqual(pins["P-100"], "P-100:engineering:A")          # A-10/A still pins P-100/A (INV-05/07)

    def test_uc2_sponsor_cannot_approve(self):
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})],
                        self.design_token())
        self.propose(DESIGN, cs)
        with self.assertRaises(Denied):
            self.k.approve(cs, "human:e.mueller")

    def test_uc2_interface_change_requires_supersede(self):
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"hole_pattern": "2xM8@40"}})],
                        self.design_token())
        rules = {f["rule"] for f in self.k.dry_run(cs, DESIGN)["findings"]}
        self.assertIn("interchangeability.requires_new_identity", rules)

    def test_stale_approval_after_diff_change(self):
        tok = self.design_token()
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})], tok)
        self.propose(DESIGN, cs)
        self.k.approve(cs, "human:r.chen")
        self.k.apply_intent(cs, DESIGN, "set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 7.0}})
        self.k.dry_run(cs, DESIGN)
        out = self.k.commit(cs, DESIGN)
        self.assertEqual(out["status"], "Stale", out)

    def test_stale_approval_after_read_set_change(self):
        """A concurrent commit to what the approver saw invalidates the approval (read-set-bound, I-29)."""
        tok = self.design_token()
        cs1 = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})], tok)
        self.propose(DESIGN, cs1)
        self.k.approve(cs1, "human:r.chen")
        _, other = self.full("human:e.mueller", [("set_attributes", {"entity": "P-100",
                                                                      "assertions": {"name": "Bracket, std"}})],
                             "human:r.chen")
        self.assertEqual(other["status"], "Committed")
        self.assertEqual(self.k.commit(cs1, DESIGN)["status"], "Stale")

    def test_storage_rejects_mutation_of_history(self):
        db = self.k.db
        with self.assertRaises(db.DatabaseError):
            db.execute("UPDATE assertions SET value='\"x\"'")   # current and historical versions
        with self.assertRaises(db.DatabaseError):
            db.execute("DELETE FROM assertions")
        with self.assertRaises(db.DatabaseError):
            db.execute("UPDATE releases SET merkle_root='x'")
        with self.assertRaises(db.DatabaseError):
            db.execute("DELETE FROM commits")


class TestUC6Release(SoRTestCase):
    def _supersede(self):
        self.create_p200()
        tok = self.design_token()
        cs, out = self.full(DESIGN, [("supersede_part", {"old": "P-100", "new": "P-200", "interchangeability": "ONE_WAY",
                                                          "parents": ["A-10"], "eff_from": 1001})], "human:r.chen", tok)
        self.assertEqual(out["status"], "Committed", out)
        return tok

    def test_uc6_release_and_immutability(self):
        tok = self._supersede()
        cs = self.draft(DESIGN, [("release", {"definition": "A-10"})], tok)
        findings = self.k.dry_run(cs, DESIGN)["findings"]
        self.assertIn("release.closure", {f["rule"] for f in findings})  # P-200 not released yet
        _, out = self.full(DESIGN, [("release", {"definition": "P-200"})], "human:r.chen", tok)
        self.assertEqual(out["releases"], ["P-200:engineering:A"])
        cs = self.draft(DESIGN, [("release", {"definition": "A-10"})], tok)
        dr = self.propose(DESIGN, cs)
        self.assertEqual(dr["obligations"][0]["qualification"], ["design_authority", "program:X"])
        with self.assertRaises(Denied):
            self.k.approve(cs, DESIGN)
        with self.assertRaises(Denied):
            self.k.approve(cs, "human:e.mueller")
        self.k.approve(cs, "human:r.chen")
        out = self.k.commit(cs, DESIGN)
        self.assertEqual(out["releases"], ["A-10:engineering:B"])
        # Effectivity-resolved configurations are reproducible: unit 1000 → P-100, unit 1001 → P-200.
        u1000 = self.k.resolve("human:r.chen", "A-10", selection="RELEASED", unit=1000)["tree"]
        u1001 = self.k.resolve("human:r.chen", "A-10", selection="RELEASED", unit=1001)["tree"]
        self.assertIn("P-100", {c["part_number"] for c in u1000["children"]})
        self.assertNotIn("P-200", {c["part_number"] for c in u1000["children"]})
        self.assertIn("P-200", {c["part_number"] for c in u1001["children"]})
        self.assertTrue(self.k.verify_history()["ok"])

    def test_tamper_detection(self):
        self.assertTrue(self.k.verify_history()["ok"])
        self.k.anchor_pending()
        # Simulate a DBA-level attacker who bypasses the kernel's storage guards.
        self.k.db.drop_trigger("t_assert_upd", "assertions")
        self.k.db.execute("UPDATE assertions SET value='\"Mg AZ91\"' WHERE prop='material' AND to_csn IS NULL "
                            "AND entity_id=(SELECT entity_id FROM part_numbers WHERE pn='H-100')")
        report = self.k.verify_history()
        self.assertFalse(report["ok"])
        kinds = {p["problem"] for p in report["problems"]}
        self.assertIn("stored assertions differ from committed ops", kinds)
        self.assertIn("release content differs from its Merkle root", kinds)


if __name__ == "__main__":
    unittest.main()
