# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""ECN-201 across two plants (demo/change_process.py) as a regression test: an agent-drafted impact analysis, a
supersede refused before the decision, a board disposition with a dissent, per-plant work, an overdue plant
escalated to the coordinator, the join committed by the driver, and a sealed change record."""
import os
import sys
import unittest

from helpers import SoRTestCase

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo"))

import change_process  # noqa: E402


class ChangeProcessDemoTest(SoRTestCase):
    def test_ecn_201_across_two_plants(self):
        def wait(seconds):
            self.clock.t += seconds
        res = change_process.run(self.k, wait, out=lambda *a: None)
        self.assertEqual(({f["rule"] for f in res["early"]["findings"]}, res["early"]["state"]),
                         ({"change.authorized"}, "Draft"))            # no supersede before the decision
        final = res["final"]
        self.assertEqual(final["stage"], "closed")
        self.assertEqual([(t["by"], t["chain"]) for t in final["transitions"]],
                         [("create", ["human:e.mueller"]), ("submit", ["human:e.mueller"]),
                          ("propose", ["human:e.mueller"]), ("approve", ["svc:change-driver"]),
                          ("implemented", ["svc:change-driver"]), ("close", ["svc:change-driver"])])
        self.assertIn(["human:b.three", "dissent"], final["transitions"][3]["signatures"])
        self.assertEqual(final["transitions"][5]["signatures"], [["human:c.meyer", "approval"]])
        self.assertEqual({v: e["release"] for v, e in final["lines"][0]["views"].items()},
                         {"engineering": "A-10:engineering:B", "manufacturing@A": "A-10:manufacturing@A:A",
                          "manufacturing@B": "A-10:manufacturing@B:A"})
        overdue = res["overdue"]
        self.assertTrue(overdue["overdue"])
        self.assertEqual({v: e["status"] for v, e in overdue["lines"][0]["views"].items()},
                         {"engineering": "implemented", "manufacturing@A": "implemented",
                          "manufacturing@B": "pending"})
        self.assertEqual(res["work"], [("change", "done", 6), ("escalation", "done", 1)])
        self.assertEqual(res["analysis_chain"], ["human:e.mueller", "agent:change-analyst#3"])
        self.assertIsNotNone(final["record"])
        self.assertTrue(res["verify"]["ok"], res["verify"]["problems"])


if __name__ == "__main__":
    unittest.main()
