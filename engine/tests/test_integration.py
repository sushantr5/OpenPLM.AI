# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-8 cross-system digital thread: outbox, ERP outage, idempotent delivery, drift, ownership (INV-18, G8, G10)."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor.errors import Rejected


class TestUC8DigitalThread(SoRTestCase):
    def test_uc8_digital_thread_outbox_and_idempotency(self):
        cs, out = self.do_mbom()
        self.assertEqual(out["status"], "Committed", out)
        tag = out["releases"][0]
        self.erp.available = False                                # ERP outage after commit
        stats = self.relay.run_once()
        self.assertGreaterEqual(stats["failed"], 1)
        self.assertEqual(self.erp.effects, 0)
        self.assertEqual(self.k.release_row(tag)["tag"], tag)     # SoR truth not gated on ERP
        self.erp.available = True
        self.relay.run_once()
        self.assertTrue(self.k.is_anchored(self.k.commit_csn(cs)))   # anchor-before-publish
        effects = self.erp.effects
        self.assertIn(tag, self.erp.boms)
        self.assertIn("duplicate", self.relay.redeliver_all())   # ambiguous ack → redelivery
        self.assertEqual(self.erp.effects, effects)               # exactly-once effect
        self.assertEqual(self.relay.reconcile(), [])
        self.erp.boms[tag] = "edited-in-erp"                       # drift introduced downstream
        drift = self.relay.reconcile()
        self.assertEqual(drift[0]["finding"], "erp_drift")

    def test_erp_unavailable_before_commit(self):
        self.erp.available = False
        with self.assertRaises(Rejected):
            self.do_mbom()                                        # confirm_external fails: nothing committed
        self.erp.available = True

    def test_ownership_registry_blocks_foreign_fact(self):
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "P-100", "assertions": {"cost": 3.9}})],
                        self.design_token())
        self.assertIn("ownership", {f["rule"] for f in self.k.dry_run(cs, DESIGN)["findings"]})

    def test_external_links_with_provenance(self):
        self.create_p200()
        _, out = self.full("human:q.nguyen", [("link_external", {"entity": "P-200", "system": "QMS",
                                                                 "external_id": "NCR-55"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        hist = [r for r in self.k.history(self.k.view().find_by_pn("P-200"))]
        self.assertTrue(hist)


if __name__ == "__main__":
    unittest.main()
