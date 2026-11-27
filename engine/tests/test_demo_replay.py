# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""End-to-end engineering task performed through the agent surface: replays the recorded agent decisions."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "demo"))

import agent_session  # noqa: E402


class TestAgentSessionReplay(unittest.TestCase):
    def test_end_to_end_mbom_task_through_agent_surface(self):
        tmp = tempfile.mkdtemp()
        try:
            out = agent_session.run(os.path.join(tmp, "replay.db"))
            self.assertEqual(out["mbom_commit"]["status"], "Committed")
            self.assertEqual(out["release"]["releases"], ["A-10:manufacturing@A:A"])
            self.assertEqual(out["sod_on_sponsor_approval"], "Denied")
            self.assertTrue(out["verify_ok"])
            self.assertIn("A-10:manufacturing@A:A", out["erp_releases"])   # delivered once per release
            self.assertEqual(out["erp_effects"], len(out["erp_releases"]))
            kits = {c["part_number"] for c in out["mbom_tree"]["children"]}
            self.assertEqual(kits, {"K-1", "K-2", "S-7"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
