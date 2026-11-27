# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Configurations over time (doc 14): date effectivity, reads as of a date, and BOM compare between configurations.

The seed is committed on 2027-01-15 08:00 UTC (the test clock). Tests move the clock forward to make later commits,
so "last year" and "today" are real points on the record's timeline.
"""
import json
import unittest

from helpers import DESIGN, SoRTestCase
from sor import compare as CMP
from sor import enterprise as EN
from sor.errors import InvalidRequest, NotFound, Rejected
from sor.mcp_server import Server

DA2 = "human:d.lang"           # a second design authority, so r.chen's own changes can be approved
DAY = 86400.0


class TimeTravelTest(SoRTestCase):
    def setUp(self):
        super().setUp()

        def extra(d):
            d.add_principal(DA2, "human", org="org:acme", us_person=True)
            d.assign_role(DA2, "DesignAuthority@X")
        self.k.update_directory(extra)
        self.t0, self.seed_csn = self.clock.t, self.k.head()

    # ------------------------------------------------------------------ helpers
    def at_day(self, days):
        self.clock.t = self.t0 + days * DAY

    def commit(self, intents, author="human:r.chen", approver=DA2, token=None):
        _, out = self.full(author, intents, approver, token)
        self.assertEqual(out["status"], "Committed", out)
        return out

    def line(self, parent, child, view="engineering"):
        v = self.k.view()
        return next(u for u in v.usages_of_parent(self.eid(parent), view)
                    if v.props(u, record=False)["child"] == self.eid(child))

    def children(self, tree):
        return {c["part_number"]: c for c in tree["children"]}

    def last_year_to_today(self):
        """2027-01-15 seed; a year later: add P-200, P-100 qty 2→4, S-3 qty 1→2, drop the ITAR sensor S-7."""
        self.at_day(365)                                                  # 2028-01-15
        self.create_p200()
        self.commit([("add_usage", {"parent": "A-10", "child": "P-200", "qty": 1, "slot": "60"}),
                     ("set_attributes", {"entity": self.line("A-10", "P-100"), "assertions": {"qty": 4}}),
                     ("set_attributes", {"entity": self.line("A-10", "S-3"), "assertions": {"qty": 2}}),
                     ("remove_usage", {"usage": self.line("A-10", "S-7")})])

    # ------------------------------------------------------------------ as of a date (record time)
    def test_as_of_date_maps_to_the_commit_current_at_that_time(self):
        k = self.k
        self.assertEqual(k.csn_at("2027-01-14"), 0)                       # before any commit
        self.assertEqual(k.csn_at("2027-01-15"), self.seed_csn)          # a date means the end of that day (UTC)
        self.at_day(30)                                                   # 2027-02-14 08:00 UTC
        self.create_p200()
        later = k.head()
        self.assertEqual(k.csn_at("2027-02-13"), self.seed_csn)
        self.assertEqual(k.csn_at("2027-02-14"), later)
        self.assertEqual(k.csn_at("2027-02-14T07:59:59Z"), self.seed_csn)
        self.assertEqual(k.csn_at("2027-02-14T08:00:00Z"), later)
        self.assertEqual(k.csn_at("2027-02-14T08:00:00"), later)          # no zone means UTC
        self.assertEqual(k.csn_at("2027-02-14T08:30:00+01:00"), self.seed_csn)   # 07:30 UTC
        self.assertEqual(k.csn_at(self.t0 + 30 * DAY), later)             # epoch seconds
        self.assertEqual(k.get_entity("human:r.chen", "P-200", as_of="2027-02-14")["csn"], later)
        with self.assertRaises(NotFound):
            k.get_entity("human:r.chen", "P-200", as_of="2027-02-13")    # did not exist yet
        with self.assertRaises(NotFound):
            k.resolve("human:r.chen", "A-10", as_of="2027-01-14")         # before any data

    def test_bad_time_coordinates_are_refused(self):
        k = self.k
        for bad in ("last year", "2027-13-01", "2027-02-30", ""):
            with self.assertRaises(InvalidRequest, msg=bad):
                k.resolve("human:r.chen", "A-10", as_of=bad)
        with self.assertRaises(InvalidRequest):
            k.resolve("human:r.chen", "A-10", csn=self.seed_csn, as_of="2027-01-15")   # two time coordinates
        for csn in (k.head() + 1, -1, "3"):
            with self.assertRaises(InvalidRequest, msg=csn):
                k.get_entity("human:r.chen", "A-10", csn=csn)             # beyond head would not be repeatable
        with self.assertRaises(InvalidRequest):
            k.resolve("human:r.chen", "A-10", date="15.01.2027")

    def test_old_structure_as_of_last_year(self):
        self.last_year_to_today()
        old = self.k.resolve("human:r.chen", "A-10", as_of="2027-06-30")
        self.assertEqual(old["csn"], self.seed_csn)
        kids = self.children(old["tree"])
        self.assertEqual(set(kids), {"H-100", "S-3", "P-100", "F-8", "S-7"})
        self.assertEqual(kids["P-100"]["qty"], 2)
        now = self.children(self.k.resolve("human:r.chen", "A-10")["tree"])
        self.assertEqual(set(now), {"H-100", "S-3", "P-100", "F-8", "P-200"})
        self.assertEqual(now["P-100"]["qty"], 4)
        rep = EN.report(self.k, "human:r.chen", "bom", "A-10", as_of="2027-06-30")      # reports take as_of too
        self.assertEqual(rep["csn"], self.seed_csn)
        self.assertIn("S-7", {r["part_number"] for r in rep["rows"]})

    def test_classification_applies_to_old_configurations(self):
        """A part labelled ITAR today is hidden from non-US readers in last year's structure as well."""
        self.at_day(365)
        self.commit([("set_attributes", {"entity": "H-100", "assertions": {"labels": ["itar"]}})])
        old = self.children(self.k.resolve("human:e.mueller", "A-10", as_of="2027-06-30")["tree"])
        self.assertNotIn("H-100", old)
        self.assertIn("H-100", self.children(self.k.resolve("human:r.chen", "A-10", as_of="2027-06-30")["tree"]))

    # ------------------------------------------------------------------ date effectivity (design data)
    def test_supersede_by_date(self):
        self.create_p200()
        self.commit([("supersede_part", {"old": "P-100", "new": "P-200", "interchangeability": "ONE_WAY",
                                         "parents": ["A-10"], "eff_date_from": "2027-03-01"})],
                    author=DESIGN, approver="human:r.chen", token=self.design_token())
        v = self.k.view()
        old_line = v.props(self.line("A-10", "P-100"), record=False)
        new_line = v.props(self.line("A-10", "P-200"), record=False)
        self.assertEqual((old_line.get("eff_date_from"), old_line["eff_date_to"]), (None, "2027-02-28"))
        self.assertEqual((new_line["eff_date_from"], new_line.get("eff_date_to")), ("2027-03-01", None))
        self.assertEqual((new_line["slot"], new_line["qty"]), (old_line["slot"], old_line["qty"]))
        feb = self.children(self.k.resolve("human:r.chen", "A-10", date="2027-02-28")["tree"])
        mar = self.children(self.k.resolve("human:r.chen", "A-10", date="2027-03-01")["tree"])
        self.assertIn("P-100", feb)
        self.assertNotIn("P-200", feb)
        self.assertIn("P-200", mar)
        self.assertNotIn("P-100", mar)
        undated = self.children(self.k.resolve("human:r.chen", "A-10")["tree"])
        self.assertTrue({"P-100", "P-200"} <= set(undated))              # no date given: every line, as before
        lineage = v.entities_with("new", self.eid("P-200"), "Lineage")
        self.assertEqual(len(lineage), 1)

    def test_supersede_needs_exactly_one_effectivity_axis(self):
        self.create_p200()
        tok = self.design_token()
        for p in ({"eff_from": 1001, "eff_date_from": "2027-03-01"}, {}):
            cs = self.k.open_change_set(DESIGN, "test", capability=tok)
            with self.assertRaises(Rejected):
                self.k.apply_intent(cs, DESIGN, "supersede_part",
                                    {"old": "P-100", "new": "P-200", "parents": ["A-10"], **p})

    def test_overlap_needs_both_unit_and_date_overlap(self):
        self.create_p200()
        tok = self.design_token()
        p100 = self.line("A-10", "P-100")

        def rules(intents):
            cs = self.draft(DESIGN, intents, tok)
            return {f["rule"] for f in self.k.dry_run(cs, DESIGN)["findings"]}

        new = {"parent": "A-10", "child": "P-200", "qty": 2, "slot": "30"}
        # P-100 (slot 30) is open in units and dates, so a dated P-200 line in the same slot overlaps it
        self.assertIn("effectivity.non_overlap", rules([("add_usage", {**new, "eff_date_from": "2027-03-01"})]))
        # ending P-100 the day before removes the overlap
        self.assertNotIn("effectivity.non_overlap", rules([
            ("change_effectivity", {"usage": p100, "eff_date_to": "2027-02-28"}),
            ("add_usage", {**new, "eff_date_from": "2027-03-01"})]))
        # disjoint units, overlapping dates: no overlap
        self.assertNotIn("effectivity.non_overlap", rules([
            ("change_effectivity", {"usage": p100, "eff_from": 1, "eff_to": 1000}),
            ("add_usage", {**new, "eff_from": 1001})]))
        # overlapping units (500..1000) and overlapping dates (2027-03-01..): overlap
        self.assertIn("effectivity.non_overlap", rules([
            ("change_effectivity", {"usage": p100, "eff_from": 1, "eff_to": 1000}),
            ("add_usage", {**new, "eff_from": 500, "eff_date_from": "2027-03-01"})]))
        # malformed and empty ranges are findings, not crashes
        found = rules([("add_usage", {**new, "slot": "90", "eff_date_from": "2027-02-30"})])
        self.assertIn("shape.type", found)
        self.assertIn("effectivity.range", rules([("add_usage", {**new, "slot": "90", "eff_date_from": "2027-05-01",
                                                                 "eff_date_to": "2027-04-30"})]))

    def test_change_effectivity_sets_each_axis_independently(self):
        tok = self.design_token()
        u = self.line("A-10", "P-100")
        self.commit([("change_effectivity", {"usage": u, "eff_from": 1, "eff_to": 1000})],
                    author=DESIGN, approver="human:r.chen", token=tok)
        self.commit([("change_effectivity", {"usage": u, "eff_date_from": "2027-01-01", "eff_date_to": "2027-12-31"})],
                    author=DESIGN, approver="human:r.chen", token=tok)
        p = self.k.view().props(u, record=False)
        self.assertEqual((p["eff_from"], p["eff_to"], p["eff_date_from"], p["eff_date_to"]),
                         (1, 1000, "2027-01-01", "2027-12-31"))                 # dates did not clear units
        self.commit([("change_effectivity", {"usage": u, "eff_to": 2000})],
                    author=DESIGN, approver="human:r.chen", token=tok)
        p = self.k.view().props(u, record=False)
        self.assertEqual((p["eff_from"], p["eff_to"], p["eff_date_from"]), (None, 2000, "2027-01-01"))
        both = self.k.resolve("human:r.chen", "A-10", unit=1500, date="2028-01-01")   # unit in, date out
        self.assertNotIn("P-100", self.children(both["tree"]))
        self.assertIn("P-100", self.children(self.k.resolve("human:r.chen", "A-10", unit=1500,
                                                             date="2027-06-01")["tree"]))

    def test_released_configuration_keeps_date_effectivity(self):
        self.create_p200()
        tok = self.design_token()
        self.commit([("supersede_part", {"old": "P-100", "new": "P-200", "interchangeability": "ONE_WAY",
                                         "parents": ["A-10"], "eff_date_from": "2027-03-01"})],
                    author=DESIGN, approver="human:r.chen", token=tok)
        self.commit([("release", {"definition": "P-200"})], author=DESIGN, approver="human:r.chen", token=tok)
        self.commit([("release", {"definition": "A-10"})], author=DESIGN, approver="human:r.chen", token=tok)
        rel = self.k.release_row("A-10:engineering:B")
        self.assertEqual(rel["manifest"]["format"], 3)
        dated = [u for u in rel["manifest"]["usages"] if u.get("eff_date_from") or u.get("eff_date_to")]
        self.assertEqual(len(dated), 2)
        mar = self.children(self.k.resolve("human:r.chen", "A-10", selection="RELEASED", date="2027-03-01")["tree"])
        self.assertIn("P-200", mar)
        self.assertNotIn("P-100", mar)
        self.assertTrue(self.k.verify_history()["ok"], self.k.verify_history())

    # ------------------------------------------------------------------ compare two configurations
    def test_compare_last_year_with_today(self):
        self.last_year_to_today()
        out = CMP.compare_structures(self.k, "human:r.chen", "A-10", {"as_of": "2027-06-30"}, {})
        self.assertEqual(out["left"], {"as_of": "2027-06-30", "resolved_csn": self.seed_csn})
        self.assertEqual(out["right"]["resolved_csn"], self.k.head())
        self.assertEqual([a["key"] for a in out["added"]], ["A-10/P-200"])
        self.assertEqual([r["key"] for r in out["removed"]], ["A-10/S-7"])
        changed = {c["key"]: c["changes"] for c in out["changed"]}
        self.assertEqual(changed, {"A-10/P-100": {"qty": [2, 4]}, "A-10/S-3": {"qty": [1, 2]}})
        self.assertEqual(out["unchanged"], 4)                             # H-100, F-8, S-3/SH-1, S-3/B-2
        totals = CMP.compare_structures(self.k, "human:r.chen", "A-10", {"as_of": "2027-06-30"}, {}, mode="totals")
        tchanged = {c["key"]: c["changes"]["qty"] for c in totals["changed"]}
        self.assertEqual(tchanged["B-2"], [2, 4])                         # rolled up: 1×2 → 2×2
        self.assertEqual(tchanged["SH-1"], [1, 2])

    def test_compare_never_shows_what_the_caller_cannot_read(self):
        self.last_year_to_today()
        out = CMP.compare_structures(self.k, "human:e.mueller", "A-10", {"as_of": "2027-06-30"}, {})
        self.assertEqual(out["removed"], [])                              # S-7 was never visible to a non-US reader
        self.assertEqual([a["key"] for a in out["added"]], ["A-10/P-200"])
        text = json.dumps(out)
        self.assertNotIn("S-7", text)
        self.assertNotIn(self.eid("S-7"), text)

    def test_compare_is_reproducible_by_commit(self):
        self.last_year_to_today()
        head = self.k.head()
        left, right = {"as_of": "2027-06-30"}, {"csn": head}
        first = CMP.compare_structures(self.k, "human:r.chen", "A-10", left, right)
        name = self.k.get_entity("human:r.chen", "H-100")["props"]["name"]
        self.at_day(400)
        self.commit([("set_attributes", {"entity": "H-100", "assertions": {"name": "Housing, rev"}})])
        again = CMP.compare_structures(self.k, "human:r.chen", "A-10", left, right)
        self.assertEqual(first["compare_hash"], again["compare_hash"])
        moved = CMP.compare_structures(self.k, "human:r.chen", "A-10", left, {})
        self.assertNotEqual(first["compare_hash"], moved["compare_hash"])
        self.assertEqual({c["key"]: c["changes"] for c in moved["changed"]}["A-10/H-100"],
                         {"props": {"name": [name, "Housing, rev"]}})

    def test_compare_by_date_effectivity_and_released(self):
        self.create_p200()
        tok = self.design_token()
        self.commit([("supersede_part", {"old": "P-100", "new": "P-200", "interchangeability": "ONE_WAY",
                                         "parents": ["A-10"], "eff_date_from": "2027-03-01"})],
                    author=DESIGN, approver="human:r.chen", token=tok)
        by_date = CMP.compare_structures(self.k, "human:r.chen", "A-10", {"date": "2027-02-28"}, {"date": "2027-03-01"})
        self.assertEqual([r["key"] for r in by_date["removed"]], ["A-10/P-100"])
        self.assertEqual([a["key"] for a in by_date["added"]], ["A-10/P-200"])
        before = self.k.head()
        self.commit([("release", {"definition": "P-200"})], author=DESIGN, approver="human:r.chen", token=tok)
        self.commit([("release", {"definition": "A-10"})], author=DESIGN, approver="human:r.chen", token=tok)
        rel = CMP.compare_structures(self.k, "human:r.chen", "A-10", {"selection": "RELEASED", "csn": before},
                                     {"selection": "RELEASED"})
        self.assertEqual([a["key"] for a in rel["added"]], ["A-10/P-200"])   # A-10/B adds the dated P-200 line
        self.assertEqual(rel["removed"], [])
        with self.assertRaises(InvalidRequest):
            CMP.compare_structures(self.k, "human:r.chen", "A-10", {"when": "2027-01-01"}, {})
        with self.assertRaises(InvalidRequest):
            CMP.compare_structures(self.k, "human:r.chen", "A-10", {}, {}, mode="flat")

    def test_agents_use_time_travel_through_mcp(self):
        self.last_year_to_today()
        srv = Server(self.k, DESIGN, self.design_token())
        old = srv.call("resolve_structure", {"root": "A-10", "as_of": "2027-06-30"})
        self.assertEqual(old["csn"], self.seed_csn)
        self.assertEqual(self.children(old["tree"])["P-100"]["qty"], 2)
        diff = srv.call("compare_structures", {"root": "A-10", "left": {"as_of": "2027-06-30"}, "right": {}})
        self.assertEqual(diff["summary"], {"added": 1, "removed": 0, "changed": 2, "unchanged": 4})
        self.assertNotIn("S-7", json.dumps(diff))                         # the agent reads as its non-US sponsor


if __name__ == "__main__":
    unittest.main()
