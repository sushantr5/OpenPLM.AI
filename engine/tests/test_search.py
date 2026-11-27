# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Search at scale (docs/13): permission-aware index projection, quick search, facets, saved queries."""
import unittest

from helpers import PLANNER, QUALITY, SUPPLIER, SoRTestCase
from sor import search as SR
from sor.errors import Denied, InvalidRequest, NotFound, Rejected
from sor.mcp_server import Server

QUERY = {"name": "released-parts-by-program", "description": "Released mechanical parts above a mass",
         "type": "MechanicalPart",
         "params": {"program": {"type": "str"}, "min_kg": {"type": "number", "default": 0.0}},
         "where": [{"prop": "status", "op": "=", "value": "released"},
                   {"prop": "program", "op": "=", "param": "program"},
                   {"prop": "mass", "op": ">=", "param": "min_kg"}],
         "sort": "part_number", "limit": 50}


class SearchTest(SoRTestCase):
    def setUp(self):
        super().setUp()
        self.proj = SR.SearchProjector(self.k)
        self.proj.sync()

    def pns(self, result):
        return [r["part_number"] for r in result["rows"]]

    def add_shared(self, ops):
        cs, out = self.full("human:admin1", [("schema_change", {"ops": ops})], "human:admin2")
        self.assertEqual(out["status"], "Committed", out)

    def test_projection_is_incremental_and_mirrors_read_inputs(self):
        k = self.k
        self.create_p200()
        self.assertEqual(self.proj.sync()["indexed"], 1)                 # only what changed since the cursor
        rows = {r[0]: r for r in k.db.execute(
            "SELECT part_number, status, label_class, readers FROM search_index").fetchall()}
        self.assertEqual((rows["H-100"][1], rows["P-200"][1]), ("released", "working"))
        self.assertEqual(rows["S-7"][2], "itar")
        self.assertIn("org:supplier-x", str(rows["P-100"][3]))             # supplier contract → reader token
        self.assertNotIn("org:supplier-x", str(rows["SH-1"][3]))

    def test_quick_search_is_permission_filtered(self):
        k = self.k
        self.assertEqual(self.pns(SR.quick_search(k, "human:r.chen", "sensor")), ["S-7"])
        for who in ("human:e.mueller", SUPPLIER):                          # non-US engineer, supplier agent
            hidden = SR.quick_search(k, who, "sensor")
            missing = SR.quick_search(k, who, "no-such-thing")
            self.assertEqual((hidden["rows"], hidden["count"]), (missing["rows"], missing["count"]))   # hidden ≡ missing
        self.assertEqual(self.pns(SR.quick_search(k, "human:s.novak", "bracket")), ["P-100"])
        self.assertEqual(SR.quick_search(k, "human:s.novak", "shaft")["count"], 0)   # outside the contract
        self.assertEqual(self.pns(SR.quick_search(k, "human:r.chen", "H-1")), ["H-100"])  # part-number prefix
        self.assertEqual(SR.quick_search(k, QUALITY, "sensor")["count"], 0)   # agent config not cleared for itar

    def test_facets_count_only_permitted_items(self):
        k = self.k
        self.add_shared([{"op": "add_query", "query": {"name": "all-parts", "type": "MechanicalPart", "where": []}}])
        SR.SearchProjector(k).sync()
        full = SR.run_query(k, "human:r.chen", "all-parts", facets=["status"])
        supplier = SR.run_query(k, "human:s.novak", "all-parts", facets=["status"])
        self.assertEqual(sum(c for _, c in full["facets"]["status"]), full["count"])
        self.assertEqual(sum(c for _, c in supplier["facets"]["status"]), supplier["count"])
        self.assertLess(supplier["count"], full["count"])
        self.assertEqual(set(self.pns(supplier)), {"F-8", "H-100", "P-100"})   # exactly the contract's parts

    def test_shared_saved_query_is_governed_and_parameterized(self):
        k = self.k
        cs = k.open_change_set("human:e.mueller", "my query")
        with self.assertRaises(Denied):                                     # shared queries need an admin
            k.apply_intent(cs, "human:e.mueller", "schema_change", {"ops": [{"op": "add_query", "query": QUERY}]})
        for bad, why in (({"prop": "colour", "op": "=", "value": "red"}, "unknown property"),
                         ({"prop": "name", "op": ">=", "value": "a"}, "does not fit")):
            cs = k.open_change_set("human:admin1", "bad query")
            with self.assertRaises(Rejected) as ctx:
                k.apply_intent(cs, "human:admin1", "schema_change", {"ops": [{"op": "add_query", "query": dict(
                    QUERY, name="bad", where=[bad])}]})
            self.assertIn(why, ctx.exception.message)
        self.add_shared([{"op": "add_query", "query": QUERY}])
        SR.SearchProjector(k).sync()
        p = {"program": "program:X", "min_kg": 0.1}
        self.assertEqual(self.pns(SR.run_query(k, "human:r.chen", QUERY["name"], p)), ["H-100", "P-100", "S-7", "SH-1"])
        self.assertEqual(self.pns(SR.run_query(k, "human:e.mueller", QUERY["name"], p)), ["H-100", "P-100", "SH-1"])
        self.assertEqual(self.pns(SR.run_query(k, "human:s.novak", QUERY["name"], p)), ["H-100", "P-100"])
        self.assertEqual(self.pns(SR.run_query(k, QUALITY, QUERY["name"], p)), ["H-100", "P-100", "SH-1"])
        self.assertEqual(self.pns(SR.run_query(k, "human:r.chen", QUERY["name"], {"program": "program:X"}))[-1], "SH-1")
        for params in ({}, {"program": "program:X", "min_kg": "heavy"}, {"program": "program:X", "colour": "x"}):
            with self.assertRaises(InvalidRequest):
                SR.run_query(k, "human:r.chen", QUERY["name"], params)
        self.add_shared([{"op": "replace_query", "query": dict(QUERY, sort="-mass")}])
        r = SR.run_query(k, "human:r.chen", QUERY["name"], p)
        self.assertEqual((r["version"], r["source"], self.pns(r)[0]), (2, "shared", "H-100"))
        # agents run shared queries through MCP, under their own read permissions
        via = Server(k, PLANNER, self.planner_token()).call("run_query", {"name": QUERY["name"], "params": p})
        self.assertIn("S-7", self.pns(via))                                 # planner config is itar-cleared

    def test_personal_queries_are_private_and_safe(self):
        k = self.k
        mine = {"name": "my-search", "params": {"text": {"type": "str"}},
                "where": [{"prop": "name", "op": "contains", "param": "text"}]}
        self.assertEqual(SR.save_personal(k, "human:e.mueller", mine)["version"], 1)
        self.assertEqual(SR.save_personal(k, "human:e.mueller", mine)["version"], 2)
        self.assertEqual(self.pns(SR.run_query(k, "human:e.mueller", "my-search", {"text": "Bracket"})),
                         ["K-1", "P-100", "SPEC-BRK-7"])                     # no type filter: kit, part, document
        with self.assertRaises(NotFound):
            SR.run_query(k, "human:r.chen", "my-search", {"text": "Bracket"})
        self.assertEqual([q["name"] for q in SR.list_queries(k, "human:e.mueller")], ["my-search"])
        self.assertEqual(SR.list_queries(k, "human:r.chen"), [])
        evil = SR.run_query(k, "human:e.mueller", "my-search", {"text": "'; DROP TABLE search_index; --"})
        self.assertEqual(evil["rows"], [])
        self.assertGreater(k.db.execute("SELECT count(*) FROM search_index").fetchone()[0], 0)
        with self.assertRaises(InvalidRequest):
            SR.save_personal(k, "human:e.mueller", dict(mine, where=[{"prop": "colour", "op": "=", "value": 1}]))

    def test_results_report_index_state_and_final_check_catches_staleness(self):
        k = self.k
        self.add_shared([{"op": "add_query", "query": QUERY}])
        SR.SearchProjector(k).sync()
        p = {"program": "program:X", "min_kg": 0.1}
        first = SR.run_query(k, "human:e.mueller", QUERY["name"], p)
        self.assertFalse(first["stale"])
        self.assertEqual(SR.run_query(k, "human:e.mueller", QUERY["name"], p)["result_hash"], first["result_hash"])
        # H-100 becomes itar in the record; the index has not caught up yet
        _, out = self.full("human:q.nguyen", [("set_attributes", {"entity": "H-100",
                                                                  "assertions": {"labels": ["itar"]}})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        stale = SR.run_query(k, "human:e.mueller", QUERY["name"], p)
        self.assertTrue(stale["stale"])
        self.assertNotIn("H-100", self.pns(stale))                          # the final check against the record
        self.assertEqual(stale["dropped_by_final_check"], 1)
        SR.SearchProjector(k).sync()
        fresh = SR.run_query(k, "human:e.mueller", QUERY["name"], p)
        self.assertEqual((fresh["stale"], fresh["dropped_by_final_check"]), (False, 0))
        self.assertNotIn("H-100", self.pns(fresh))
        self.assertNotEqual(fresh["result_hash"], first["result_hash"])


if __name__ == "__main__":
    unittest.main()
