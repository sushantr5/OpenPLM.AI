# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Ordered admission (ADR-038): scheduler semantics and concurrent commits through the CommitAuthority."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor.admission import AdmissionScheduler, CommitAuthority
from sor.kernel import Kernel


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TestScheduler(unittest.TestCase):
    def test_disjoint_run_together_conflicting_wait_fifo(self):
        s = AdmissionScheduler(max_parallel=4)
        s.submit("a", {"x"}); s.submit("b", {"x", "y"}); s.submit("c", {"z"}); s.submit("d", {"y"})
        self.assertEqual(s.next_runnable(), "a")
        self.assertEqual(s.next_runnable(), "c")       # b conflicts with running a; c is disjoint
        self.assertIsNone(s.next_runnable())           # d conflicts with earlier waiting b: no overtaking
        s.done("a")
        self.assertEqual(s.next_runnable(), "b")
        s.done("b")
        self.assertEqual(s.next_runnable(), "d")

    def test_aging_barrier_and_exclusive_key(self):
        clock = FakeClock()
        s = AdmissionScheduler(max_parallel=4, aging_s=1.0, clock=clock)
        s.submit("big", {"p1", "p2"}); s.submit("small", {"q"})
        s.running["other"] = frozenset({"p1"})
        clock.t = 2.0                                    # "big" has waited past the aging threshold
        self.assertIsNone(s.next_runnable())            # small may not overtake the aged big one
        s.done("other")
        self.assertEqual(s.next_runnable(), "big")
        s2 = AdmissionScheduler(max_parallel=4)
        s2.submit("schema", {"*"}); s2.submit("e", {"e"})
        self.assertEqual(s2.next_runnable(), "schema")
        self.assertIsNone(s2.next_runnable())            # exclusive key blocks everything


class TestCommitAuthority(SoRTestCase):
    def test_concurrent_admission_commits_all_and_serializes_conflicts(self):
        tok = self.design_token()
        parts = ["H-100", "P-100", "SH-1", "B-2"]
        disjoint = []
        for i, pn in enumerate(parts):
            cs = self.draft(DESIGN, [("set_attributes", {"entity": pn, "assertions": {"thickness_mm": 10.0 + i}})], tok)
            self.propose(DESIGN, cs); self.k.approve(cs, "human:r.chen"); disjoint.append(cs)
        same = []
        for v in (1.0, 2.0):
            cs = self.draft(DESIGN, [("set_attributes", {"entity": "S-3", "assertions": {"name": f"Shaft sub-assy {v}"}})], tok)
            self.propose(DESIGN, cs); self.k.approve(cs, "human:r.chen"); same.append(cs)
        self.assertIn("cap:" + tok.split(".")[0], self.k._load_cs(disjoint[0])["keyset"])
        ca = CommitAuthority(lambda: Kernel(self.db, now=self.clock), workers=4)
        try:
            futs = [ca.submit(cs, DESIGN) for cs in disjoint + same]
            results = [f.result(timeout=60)["status"] for f in futs]
        finally:
            ca.close()
        # Same capability → same key → serialized: no engine aborts, all disjoint edits commit.
        self.assertEqual(results[:4], ["Committed"] * 4)
        self.assertEqual(sorted(results[4:]), ["Committed", "Conflicted"])   # same attribute, same base
        self.assertTrue(self.k.verify_history()["ok"])


if __name__ == "__main__":
    unittest.main()
