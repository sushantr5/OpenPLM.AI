# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Business rules, reactions and cross-team process steps (docs/12): derivations, work items, gates, facets."""
import unittest

from helpers import SoRTestCase
from sor.errors import Denied, InvalidRequest, Rejected
from sor.process import WorkQueue

PROCUREMENT = "agent:procure#7"
UOM_RULE = {"id": "part.uom_default", "version": "1.0", "on": "create", "type": "MechanicalPart",
            "effects": [{"default": {"prop": "uom", "value": "EA"}}]}
DISPLAY_RULE = {"id": "part.display_name", "version": "1.0", "on": "set", "props": ["name"], "type": "MechanicalPart",
                "effects": [{"template": {"prop": "display_name", "text": "{part_number} {name}"}}]}
SOURCING_REACTION = {"id": "procurement.sourcing", "version": "1.0", "on": "create", "type": "MechanicalPart",
                     "when": {"make_buy": "buy"}, "team": "team:procurement", "task": "assign supplier",
                     "facets": ["sourcing"]}
SOURCING_GATE = {"id": "gate.sourcing", "version": "1.0", "type": "MechanicalPart", "view": "engineering",
                 "when": {"make_buy": "buy"}, "require": ["supplier"]}
CONFIG = [
    {"op": "add_property", "type": "MechanicalPart", "prop": "make_buy",
     "spec": {"type": "str", "vocabulary": ["make", "buy"]}},
    {"op": "add_property", "type": "MechanicalPart", "prop": "uom", "spec": {"type": "str"}},
    {"op": "add_property", "type": "MechanicalPart", "prop": "display_name", "spec": {"type": "str"}},
    {"op": "add_property", "type": "MechanicalPart", "prop": "supplier", "spec": {"type": "str", "group": "sourcing"}},
    {"op": "add_property", "type": "MechanicalPart", "prop": "supplier_pn",
     "spec": {"type": "str", "group": "sourcing"}},
    {"op": "set_group_owner", "group": "sourcing", "owner": "procurement"},
    {"op": "add_rule", "kind": "derivation", "rule": UOM_RULE},
    {"op": "add_rule", "kind": "derivation", "rule": DISPLAY_RULE},
    {"op": "add_rule", "kind": "reaction", "rule": SOURCING_REACTION},
    {"op": "add_rule", "kind": "gate", "rule": SOURCING_GATE},
]


def part(pn, make_buy="buy", **extra):
    a = {"name": f"Part {pn}", "mass": {"value": 0.01, "unit": "kg"}, "make_buy": make_buy}
    a.update(extra)
    return ("create_part", {"type": "MechanicalPart", "part_number": pn, "program": "program:X", "assertions": a})


class RulesTest(SoRTestCase):
    def setUp(self):
        super().setUp()

        def procurement_team(d):
            d.add_principal("human:p.buyer", "human", org="org:acme", us_person=True)
            d.add_principal("human:p.lead", "human", org="org:acme", us_person=True)
            d.define_role("Procurement@X", [["procurement", "program:X"]])
            d.add_group("team:procurement", ["human:p.buyer", "human:p.lead"])
            d.assign_role("team:procurement", "Procurement@X")
            d.add_agent_config("agentcfg:procurement@1.0", ["set_attributes"])
            d.add_agent(PROCUREMENT, "agentcfg:procurement@1.0", "human:p.buyer", "org:acme")
        self.k.update_directory(procurement_team)
        self.queue = WorkQueue(self.k)

    def configure(self, ops=CONFIG):
        """Rules are governed configuration: a schema change proposed by one admin, approved by another."""
        cs, out = self.full("human:admin1", [("schema_change", {"ops": ops})], "human:admin2")
        self.assertEqual(out["status"], "Committed", out)
        return cs

    def ops_cited_by_rules(self, diff):
        return {(o["prop"], o["value"], o["cited"]) for o in diff
                if o["op"] == "set" and (o.get("cited") or "").startswith("rule:")}

    # ------------------------------------------------------------------ derivations (stage B)
    def test_derivation_rules_visible_in_diff_and_bound(self):
        k = self.k
        self.configure()
        cs = self.draft("human:e.mueller", [part("F-9", name="Screw M4x10")])
        first = k.dry_run(cs, "human:e.mueller")
        dr = self.propose("human:e.mueller", cs)
        self.assertEqual(first["diff_hash"], dr["diff_hash"])                 # deterministic
        self.assertEqual(self.ops_cited_by_rules(dr["diff"]),
                         {("uom", "EA", "rule:part.uom_default@1.0"),
                          ("display_name", "F-9 Screw M4x10", "rule:part.display_name@1.0")})
        self.assertEqual([(r["reaction"], r["part_number"]) for r in dr["reactions"]],
                         [("procurement.sourcing", "F-9")])          # the approver sees the work it requests
        k.approve(cs, "human:r.chen")
        # The rule changes after approval: replay produces a different diff, so the approval no longer binds.
        self.configure([{"op": "replace_rule", "kind": "derivation",
                         "rule": dict(UOM_RULE, version="1.1", effects=[{"default": {"prop": "uom", "value": "PCE"}}])}])
        self.assertEqual(k.commit(cs, "human:e.mueller")["status"], "Stale")
        # Re-drafted under the new rule; a user-supplied value wins over a default.
        cs2 = self.draft("human:e.mueller", [part("F-9", name="Screw M4x10", uom="BOX")])
        dr2 = self.propose("human:e.mueller", cs2)
        self.assertEqual(self.ops_cited_by_rules(dr2["diff"]),
                         {("display_name", "F-9 Screw M4x10", "rule:part.display_name@1.0")})
        k.approve(cs2, "human:r.chen")
        self.assertEqual(k.commit(cs2, "human:e.mueller")["status"], "Committed")
        self.assertEqual(k.view().get(self.eid("F-9"), "uom"), "BOX")
        self.assertEqual(k.blame("F-9", "display_name")["cited"], "rule:part.display_name@1.0")
        # A later rename re-derives the value in the renaming change set itself.
        _, out = self.full("human:e.mueller", [("set_attributes", {"entity": "F-9",
                                                                   "assertions": {"name": "Screw M4x12"}})],
                           "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(k.view().get(self.eid("F-9"), "display_name"), "F-9 Screw M4x12")
        self.assertTrue(k.verify_history()["ok"])

    def test_derivation_rules_own_entity_only_and_run_as_actor(self):
        k = self.k
        self.configure()
        bad = [
            ({"id": "x.chain", "on": "set", "props": ["uom"],
              "effects": [{"copy": {"prop": "supplier_pn", "from": "uom"}}]}, "no chains"),
            ({"id": "x.loop", "on": "set", "props": ["name"],
              "effects": [{"template": {"prop": "name", "text": "{name}!"}}]}, "reads what it writes"),
            ({"id": "x.companion", "on": "create",
              "effects": [{"create": {"type": "Document", "part_number": "DRW-{part_number}"}}]},
             "triggering entity only"),
            ({"id": "x.duplicate", "on": "create", "effects": [{"default": {"prop": "uom", "value": "KG"}}]},
             "both write"),
            ({"id": "x.unknown", "on": "create", "effects": [{"default": {"prop": "colour", "value": "red"}}]},
             "unknown property"),
        ]
        for rule, message in bad:
            cs = k.open_change_set("human:admin1", f"register {rule['id']}")
            with self.assertRaises(Rejected) as ctx:
                k.apply_intent(cs, "human:admin1", "schema_change", {"ops": [{
                    "op": "add_rule", "kind": "derivation",
                    "rule": dict(rule, type="MechanicalPart", version="1.0")}]})
            self.assertIn(message, ctx.exception.message)
        # A rule is not a principal: its ops are authorized as the actor's change. Defaulting the
        # procurement-owned supplier is refused for an engineer, because the engineer could not write it.
        self.configure([{"op": "add_rule", "kind": "derivation", "rule": {
            "id": "part.supplier_tbd", "version": "1.0", "on": "create", "type": "MechanicalPart",
            "when": {"make_buy": "buy"}, "effects": [{"default": {"prop": "supplier", "value": "TBD"}}]}}])
        with self.assertRaises(Denied) as ctx:
            self.draft("human:e.mueller", [part("F-10")])
        self.assertIn("sourcing facet", ctx.exception.message)
        cs = self.draft("human:e.mueller", [part("P-410", make_buy="make")])     # rule does not fire
        self.propose("human:e.mueller", cs)

    # ------------------------------------------------------------------ reactions (stage D)
    def test_reaction_creates_work_item_once(self):
        k = self.k
        self.configure()
        _, out = self.full("human:e.mueller", [part("F-9"), part("F-11"), part("P-400", make_buy="make")],
                           "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        self.relay.run_once()                       # the ERP relay marks events delivered; the queue has its own cursor
        self.assertEqual(self.queue.pump(), 2)
        self.assertEqual(self.queue.pump(), 0)
        k.meta_set("workqueue_cursor", "0")          # redelivery after a crash between insert and cursor update
        self.assertEqual(self.queue.pump(), 0)
        items = self.queue.items(team="team:procurement")
        self.assertEqual(sorted(i["part_number"] for i in items), ["F-11", "F-9"])
        self.assertTrue(all(i["state"] == "open" and i["csn"] == out["csn"] and i["facets"] == ["sourcing"]
                            for i in items))
        # Work exists only for committed changes: a drafted, never-committed change requests nothing.
        cs = self.draft("human:e.mueller", [part("F-12")])
        self.propose("human:e.mueller", cs)
        k.abandon(cs, "human:e.mueller")
        self.assertEqual(self.queue.pump(), 0)
        with self.assertRaises(Denied):
            self.queue.claim(items[0]["id"], "human:e.mueller")           # not in the team
        self.queue.claim(items[0]["id"], "human:p.buyer")
        with self.assertRaises(InvalidRequest):
            self.queue.claim(items[0]["id"], "human:p.lead")              # already claimed

    # ------------------------------------------------------------------ facets
    def test_cross_team_facet_ownership(self):
        k = self.k
        self.configure()
        # P-100 is released. Procurement changes its sourcing facet: not an engineering change.
        cs = self.draft("human:p.buyer", [("set_attributes", {"entity": "P-100", "assertions": {
            "supplier": "Acme Brackets GmbH", "supplier_pn": "AB-100"}})])
        dr = self.propose("human:p.buyer", cs)
        self.assertEqual([o["qualification"] for o in dr["obligations"]], [["procurement", "program:X"]])
        self.assertEqual(dr["risk_tier"], "T1")
        with self.assertRaises(Denied):
            k.approve(cs, "human:r.chen")                                  # design authority is not the owner
        k.approve(cs, "human:p.lead")
        self.assertEqual(k.commit(cs, "human:p.buyer")["status"], "Committed")
        # Each team writes only its own facts.
        with self.assertRaises(Denied):
            self.draft("human:e.mueller", [("set_attributes", {"entity": "P-100", "assertions": {"supplier": "X"}})])
        with self.assertRaises(Denied):
            self.draft("human:p.buyer", [("set_attributes", {"entity": "P-100",
                                                             "assertions": {"material": "Al 7075-T6"}})])
        # Concurrent edits of different facets of one part: no write conflict, and approvals bind per facet.
        eng = self.draft("human:e.mueller", [("set_attributes", {"entity": "P-100",
                                                                 "assertions": {"thickness_mm": 5.5}})])
        proc = self.draft("human:p.buyer", [("set_attributes", {"entity": "P-100",
                                                                "assertions": {"supplier_pn": "AB-100-R2"}})])
        self.propose("human:e.mueller", eng)
        self.propose("human:p.buyer", proc)
        k.approve(eng, "human:r.chen")
        k.approve(proc, "human:p.lead")
        self.assertEqual(k.commit(eng, "human:e.mueller")["status"], "Committed")
        self.assertEqual(k.commit(proc, "human:p.buyer")["status"], "Committed")
        # Same facet: the second approval no longer binds, as before (I-29).
        a = self.draft("human:p.buyer", [("set_attributes", {"entity": "P-100", "assertions": {"supplier_pn": "R3"}})])
        b = self.draft("human:p.buyer", [("set_attributes", {"entity": "P-100", "assertions": {"supplier": "Beta"}})])
        self.propose("human:p.buyer", a)
        self.propose("human:p.buyer", b)
        k.approve(a, "human:p.lead")
        k.approve(b, "human:p.lead")
        self.assertEqual(k.commit(a, "human:p.buyer")["status"], "Committed")
        self.assertEqual(k.commit(b, "human:p.buyer")["status"], "Stale")
        self.assertTrue(k.verify_history()["ok"])

    # ------------------------------------------------------------------ gates (stage A at a maturity step)
    def test_release_gate_checks_data_not_tasks(self):
        k = self.k
        self.configure()
        _, out = self.full("human:e.mueller", [part("F-9")], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        self.queue.pump()
        item = self.queue.items()[0]
        # Closing the task without supplying the data does not open the gate.
        self.queue.complete(item["id"], "human:p.buyer", note="supplier agreed by phone")
        rel = self.draft("human:e.mueller", [("release", {"definition": "F-9"})])
        dr = k.dry_run(rel, "human:e.mueller")
        self.assertEqual(dr["state"], "Draft")
        self.assertIn("gate:gate.sourcing", {f["rule"] for f in dr["findings"]})
        # Supplying the data opens it, with or without a work item.
        _, out = self.full("human:p.buyer", [("set_attributes", {"entity": "F-9", "assertions": {"supplier": "Würth"}})],
                           "human:p.lead")
        self.assertEqual(out["status"], "Committed", out)
        _, out = self.full("human:e.mueller", [("release", {"definition": "F-9"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        # Make parts are not gated.
        self.full("human:e.mueller", [part("P-401", make_buy="make")], "human:r.chen")
        _, out = self.full("human:e.mueller", [("release", {"definition": "P-401"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)

    def test_agent_fulfils_work_item_through_change_set(self):
        k = self.k
        config_cs = self.configure()
        self.full("human:e.mueller", [part("F-9")], "human:r.chen")
        self.queue.pump()
        item = self.queue.items(team="team:procurement")[0]
        self.queue.claim(item["id"], PROCUREMENT)                          # works for its sponsor's team
        with self.assertRaises(Denied):
            self.queue.capability_for(item["id"], "human:e.mueller", PROCUREMENT, ["set_attributes"])
        tok = self.queue.capability_for(item["id"], "human:p.buyer", PROCUREMENT, ["set_attributes"])
        # Least privilege: the capability covers the subject's sourcing facet only.
        with self.assertRaises(Denied):
            self.draft(PROCUREMENT, [("set_attributes", {"entity": "P-100", "assertions": {"supplier": "X"}})], tok)
        with self.assertRaises(Denied):
            self.draft(PROCUREMENT, [("set_attributes", {"entity": "F-9", "assertions": {"name": "renamed"}})], tok)
        cs, out = self.full(PROCUREMENT, [("set_attributes", {
            "entity": "F-9", "assertions": {"supplier": "Würth", "supplier_pn": "0057 4 10"},
            "citations": {"supplier": "catalog:wuerth-2026#0057410"}})], "human:p.lead", tok)
        self.assertEqual(out["status"], "Committed", out)
        with self.assertRaises(InvalidRequest):
            self.queue.complete(item["id"], PROCUREMENT, change_set=config_cs)   # must touch the subject
        self.queue.complete(item["id"], PROCUREMENT, change_set=cs)
        done = self.queue.get(item["id"])
        self.assertEqual((done["state"], done["result"]), ("done", cs))
        blame = k.blame("F-9", "supplier")
        self.assertEqual((blame["chain"], blame["approvers"], blame["integrity"], blame["cited"]),
                         (["human:p.buyer", PROCUREMENT], ["human:p.lead"], "agent-authored",
                          "catalog:wuerth-2026#0057410"))
        with self.assertRaises(Denied):
            k.approve(cs, PROCUREMENT)                                     # agents never approve


if __name__ == "__main__":
    unittest.main()
