# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The two-plant engineering flow (demo/two_plants.py) as a regression test: EBOM with part and BOM-line
properties, a data gate, two differently structured plant MBOMs, ECN purposes and a later supersede."""
import os
import sys
import unittest

from helpers import SoRTestCase

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo"))

import two_plants  # noqa: E402


class TwoPlantFlowTest(SoRTestCase):
    def test_two_plant_flow_end_to_end(self):
        k = self.k
        res = two_plants.run(k, out=lambda *a: None)
        # every step either committed or (once, by design) stayed a draft on the drawing gate
        drafts = [s for s in res["steps"] if s["outcome"].get("status") != "Committed"]
        self.assertEqual([s["title"] for s in drafts], ["Design: release the parts"])
        self.assertIn("gate:gate.drawing", {f["rule"] for f in res["blocked"]["dry_run"]["findings"]})
        # change notices group the work
        self.assertEqual((len(res["by_ecn"]["ECN-101"]), len(res["by_ecn"]["ECN-102"])), (9, 7))
        v = k.view()
        a20 = v.find_by_pn("A-20")

        # part properties and BOM-line properties
        self.assertEqual(v.props(v.find_by_pn("P-300"), record=False)["finish"], "anodized")
        p300_line = next(u for u in v.usages_of_parent(a20, "engineering")
                         if v.props(u, record=False)["child"] == v.find_by_pn("P-300"))
        line = v.props(p300_line, record=False)
        self.assertEqual((line["torque_nm"], line["ref_designators"], line["eff_to"]), (9.5, ["BR1", "BR2"], 1000))

        # two plants, two structures
        def children(parent, view):
            out = {}
            for u in v.usages_of_parent(parent, view):
                p = v.props(u, record=False)
                name = p["child"][4:].split(":")[0] if p["child"].startswith("rel:") else \
                    v.props(p["child"], record=False)["part_number"]
                out.setdefault(name, []).append(p)
            return out
        top_a, top_b = children(a20, "manufacturing@A"), children(a20, "manufacturing@B")
        self.assertEqual(sorted(top_a), ["KA-20-1", "KA-20-2"])
        self.assertEqual(sorted(top_b), ["C-243", "KB-20-1", "S-30"])
        self.assertEqual(top_b["S-30"][0]["station"], "B-2")
        self.assertEqual(top_b["C-243"][0]["operation"], "OP05 apply threadlocker")   # plant-only line survives
        # re-derive is desired state: no duplicated lines, bracket lines split by effectivity
        kit_a = children(v.find_by_pn("KA-20-1"), "manufacturing@A")
        self.assertEqual({n: len(ls) for n, ls in kit_a.items()}, {"P-300": 1, "P-301": 1, "F-8": 1, "P-310": 1})
        self.assertEqual((kit_a["P-300"][0]["eff_to"], kit_a["P-310"][0]["eff_from"]), (1000, 1001))

        # what each plant builds per unit, from the released MBOMs
        b = res["builds"]
        self.assertEqual(b[("A", 1000)], ["F-8×8", "P-300×2", "P-301×1", "S-30×1"])
        self.assertEqual(b[("A", 1001)], ["F-8×8", "P-301×1", "P-310×2", "S-30×1"])
        self.assertEqual(b[("B", 1001)], ["C-243×1", "F-8×8", "P-301×1", "P-310×2", "S-30×1"])

        # releases, ERP delivery, work items, provenance, verification
        self.assertEqual(res["erp_boms"], ["A-20:engineering:A", "A-20:engineering:B", "A-20:manufacturing@A:A",
                                           "A-20:manufacturing@A:B", "A-20:manufacturing@B:A",
                                           "A-20:manufacturing@B:B"])
        self.assertEqual(sorted((i["team"], i["state"]) for i in res["work_items"]),
                         [("team:plant-a", "done")] * 2 + [("team:plant-b", "done")] * 2)
        plant_b_line = next(u for u in v.usages_of_parent(v.find_by_pn("KB-20-1"), "manufacturing@B")
                            if v.props(u, record=False)["child"].startswith("rel:P-310"))
        blame = k.blame(plant_b_line, "qty")
        self.assertEqual((blame["chain"], blame["approvers"]),
                         (["human:b.kumar", two_plants.AGENT_B], ["human:b.weber"]))
        self.assertTrue(res["verify"]["ok"], res["verify"]["problems"])


if __name__ == "__main__":
    unittest.main()
