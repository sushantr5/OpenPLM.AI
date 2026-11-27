# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""UC-1 object creation, UC-7 schema extension, extensible types, schema interpretability (INV-01, 18, 19)."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor.errors import Denied, Rejected

P200 = {"type": "MechanicalPart", "part_number": "P-200", "program": "program:X",
        "assertions": {"name": "Bracket, reinforced", "material": "Al 7075-T6",
                       "mass": {"value": 0.42, "unit": "kg"}, "thickness_mm": 6.0, "hole_pattern": "2xM6@40"},
        "citations": {"material": "DS-7075"}}


def variant(**changes):
    p = {**P200, "assertions": dict(P200["assertions"]), "citations": dict(P200["citations"])}
    for k, v in changes.items():
        if k in ("material", "mass", "name"):
            if v is None:
                p["assertions"].pop(k)
            else:
                p["assertions"][k] = v
        else:
            p[k] = v
    return p


class TestUC1ObjectCreation(SoRTestCase):
    def test_uc1_object_creation(self):
        tok = self.design_token()
        cs = self.draft(DESIGN, [("create_part", P200),
                                 ("add_relationship", {"rel_type": "specification", "from": "P-200", "to": "SPEC-BRK-7"})], tok)
        dr = self.propose(DESIGN, cs)
        self.assertEqual(dr["risk_tier"], "T1")
        self.assertEqual(dr["obligations"][0]["qualification"], ["member", "program:X"])
        with self.assertRaises(Denied):                       # sponsor of the authoring agent: SoD
            self.k.approve(cs, "human:e.mueller")
        with self.assertRaises(Denied):                       # agents never approve
            self.k.approve(cs, DESIGN)
        self.k.approve(cs, "human:r.chen")
        out = self.k.commit(cs, DESIGN)
        self.assertEqual(out["status"], "Committed", out)
        ent = self.k.get_entity("human:r.chen", "P-200")
        self.assertEqual(ent["props"]["material"], "Al 7075-T6")
        self.assertTrue(ent["id"].startswith("e:"))           # opaque identity; part number is an attribute
        blame = self.k.blame("P-200", "material")
        self.assertEqual(blame["chain"], ["human:e.mueller", DESIGN])
        self.assertEqual(blame["cited"], "DS-7075")
        self.assertEqual(blame["integrity"], "agent-authored")
        self.assertEqual(blame["approvers"], ["human:r.chen"])
        recorded, replayed = self.k.replay_receipt(out["receipt"])
        self.assertEqual(recorded, replayed)

    def _dry(self, params, token=None):
        tok = token or self.design_token()
        cs = self.draft(DESIGN, [("create_part", params)], tok)
        return self.k.dry_run(cs, DESIGN)

    def test_uc1_missing_required_property(self):
        rules = {f["rule"] for f in self._dry(variant(mass=None))["findings"]}
        self.assertIn("shape.required", rules)

    def test_uc1_wrong_unit(self):
        rules = {f["rule"] for f in self._dry(variant(mass={"value": 0.9, "unit": "lb"}))["findings"]}
        self.assertIn("shape.unit", rules)

    def test_uc1_agent_material_requires_citation(self):
        rules = {f["rule"] for f in self._dry(variant(citations={}))["findings"]}
        self.assertIn("citation.required", rules)

    def test_uc1_outside_capability_scope(self):
        tok = self.design_token()
        cs = self.k.open_change_set(DESIGN, "x", capability=tok)
        with self.assertRaises(Denied):
            self.k.apply_intent(cs, DESIGN, "create_part", variant(program="program:Y", part_number="Y-1"))

    def test_uc1_duplicate_part_number(self):
        rules = {f["rule"] for f in self._dry(variant(part_number="P-100"))["findings"]}
        self.assertIn("unique.part_number", rules)

    def test_roles_via_group_membership(self):
        d = self.k.directory()
        self.assertTrue(d.has("human:e.mueller", "member", "program:X"))   # via group:design-x role
        self.k.update_directory(lambda dd: dd.data["groups"]["group:design-x"].remove("human:e.mueller"),
                                revoke=["principal:human:e.mueller"])
        with self.assertRaises(Denied):
            cs = self.k.open_change_set("human:e.mueller", "x")
            self.k.apply_intent(cs, "human:e.mueller", "create_part", variant(citations={}))


class TestUC7SchemaExtension(SoRTestCase):
    OPS = [{"op": "add_facet", "name": "Casting", "props": {
               "alloy_grade": {"type": "str", "vocabulary": ["A356", "A380"]},
               "draft_angle_deg": {"type": "number"}, "heat_treatment": {"type": "str"}}},
           {"op": "add_type", "name": "CastingPart", "extends": "MechanicalPart", "facets": ["Casting"]},
           {"op": "add_relationship_type", "name": "cast_from", "from": ["CastingPart"], "to": ["Document"],
            "cardinality": "0..1"}]
    CASTING = {"type": "CastingPart", "part_number": "C-1", "program": "program:X",
               "assertions": {"name": "Cast cover", "mass": {"value": 0.8, "unit": "kg"},
                              "alloy_grade": "A356", "draft_angle_deg": 1.5}}

    def test_uc7_schema_extension(self):
        cs = self.k.open_change_set("human:e.mueller", "x")
        with self.assertRaises(Rejected):                                   # unknown type before the schema change
            self.k.apply_intent(cs, "human:e.mueller", "create_part", self.CASTING)
        cs = self.draft("human:admin1", [("schema_change", {"ops": self.OPS})])
        dr = self.propose("human:admin1", cs)
        self.assertEqual(dr["obligations"][0]["qualification"], ["admin", "platform"])
        with self.assertRaises(Denied):                                     # dual control
            self.k.approve(cs, "human:admin1")
        self.k.approve(cs, "human:admin2")
        self.assertEqual(self.k.commit(cs, "human:admin1")["status"], "Committed")
        self.assertEqual(self.k.schema_at(self.k.head())["version"], 2)
        _, out = self.full("human:e.mueller", [("create_part", self.CASTING)], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(self.k.validate_all_schema_versions(), [])        # INV-19 for all records

    def test_vocabulary_enforced(self):
        cs = self.draft("human:admin1", [("schema_change", {"ops": self.OPS})])
        self.propose("human:admin1", cs)
        self.k.approve(cs, "human:admin2")
        self.k.commit(cs, "human:admin1")
        bad = dict(self.CASTING, assertions=dict(self.CASTING["assertions"], alloy_grade="Unobtainium"))
        cs = self.draft("human:e.mueller", [("create_part", bad)])
        self.assertIn("shape.type", {f["rule"] for f in self.k.dry_run(cs, "human:e.mueller")["findings"]})

    def test_lossy_schema_change_requires_human_and_keeps_history_valid(self):
        tok = self.design_token()
        cs = self.k.open_change_set(DESIGN, "x", capability=tok)
        with self.assertRaises(Denied):                                     # agents cannot propose schema ops here
            self.k.apply_intent(cs, DESIGN, "schema_change",
                                {"ops": [{"op": "remove_property", "type": "MechanicalPart", "prop": "thickness_mm"}]})
        cs = self.draft("human:admin1", [("schema_change", {"ops": [
            {"op": "remove_property", "type": "MechanicalPart", "prop": "thickness_mm"}]})])
        self.propose("human:admin1", cs)
        self.assertEqual(self.k.commit(cs, "human:admin1")["status"], "Rejected")   # needs second admin
        self.k.approve(cs, "human:admin2")
        self.assertEqual(self.k.commit(cs, "human:admin1")["status"], "Committed")
        self.assertEqual(self.k.validate_all_schema_versions(), [])        # old records valid under their version

    def test_make_required_without_backfill_rejected(self):
        cs = self.k.open_change_set("human:admin1", "x")
        with self.assertRaises(Rejected):
            self.k.apply_intent(cs, "human:admin1", "schema_change",
                                {"ops": [{"op": "make_required", "type": "MechanicalPart", "prop": "thickness_mm"}]})


if __name__ == "__main__":
    unittest.main()
