# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Governed directory administration (docs/16 §5): four eyes for grants, immediate removals, disabled-not-deleted
accounts, ids never reused, a hash-chained directory log, access reviews and separation-of-duties flags."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor import admin as AD
from sor.errors import Denied, InvalidRequest


class AdminTest(SoRTestCase):
    def test_grants_need_a_second_admin_and_removals_apply_at_once(self):
        k = self.k
        with self.assertRaises(Denied):
            AD.propose(k, "human:e.mueller", [{"op": "add_person", "principal": "human:n.new"}])
        req = AD.propose(k, "human:admin1", [{"op": "add_person", "principal": "human:n.new", "us_person": True},
                                             {"op": "add_member", "group": "group:design-x",
                                              "principal": "human:n.new"}], "joiner: design engineer")
        self.assertEqual((req["state"], req["needs_second"]), ("pending", True))
        self.assertIsNone(k.directory().principal("human:n.new"))                   # nothing applied yet
        with self.assertRaises(Denied):
            AD.decide(k, "human:admin1", req["request"], "approve")                 # not by the requester
        self.assertEqual(AD.decide(k, "human:admin2", req["request"], "approve")["state"], "applied")
        self.assertIn("human:n.new", k.directory().data["groups"]["group:design-x"])
        entries = AD.log(k, "human:admin2")
        self.assertEqual([(e["op"], e["actor"], e["approver"]) for e in entries],
                         [("add_member", "human:admin1", "human:admin2"), ("add_person", "human:admin1", "human:admin2")])
        # Removing access applies at once, and the kernel honours it at the next decision.
        cs = self.draft("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})])
        self.propose("human:e.mueller", cs)
        out = AD.propose(k, "human:admin2", [{"op": "unassign_role", "subject": "human:r.chen",
                                              "role": "DesignAuthority@X"}], "mover: leaves the program")
        self.assertEqual(out["state"], "applied")
        with self.assertRaises(Denied):
            k.approve(cs, "human:r.chen")
        # An admin never approves a change to their own access.
        own = AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "human:admin2",
                                              "role": "DesignAuthority@X"}])
        with self.assertRaises(Denied):
            AD.decide(k, "human:admin2", own["request"], "approve")
        self.assertEqual(AD.decide(k, "human:admin2", own["request"], "reject", "no")["state"], "rejected")

    def test_disable_is_immediate_and_ids_are_never_reused(self):
        k = self.k
        cs = self.draft("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})])
        self.propose("human:e.mueller", cs)
        k.approve(cs, "human:r.chen")
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "disable", "principal": "human:admin1"}])
        self.assertEqual(AD.propose(k, "human:admin1", [{"op": "disable", "principal": "human:e.mueller",
                                                         "reason": "leaver"}])["state"], "applied")
        out = k.commit(cs, "human:e.mueller")
        self.assertEqual(out["status"], "Denied")                                    # drafted before, refused now
        with self.assertRaises(Denied):
            k.get_entity("human:e.mueller", "A-10")                                  # and reads nothing
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "add_person", "principal": "human:e.mueller"}])
        ov = AD.overview(k, "human:admin2")
        self.assertIn("agent:design-asst#1", ov["orphaned_agents"])                  # sponsor disabled
        people = {p["principal"]: p for p in AD.directory_view(k, "human:admin2")["people"]}
        self.assertTrue(people["human:e.mueller"]["disabled"])
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "agent:design-asst#1",
                                            "role": "DesignEngineer@X"}])            # roles are never for agents

    def test_overview_reviews_conflicts_and_verified_log(self):
        k = self.k
        ov = AD.overview(k, "human:admin1")
        self.assertEqual(ov["counts"]["people"], 9)
        self.assertEqual((ov["counts"]["external"], ov["counts"]["non_us"]), (1, 2))
        self.assertIn({"principal": "human:r.chen", "relations": [["design_authority", "program:X"]]}, ov["privileged"])
        self.assertIn("human:e.mueller", ov["review_due"])
        self.assertEqual(ov["sod_conflicts"], [])
        AD.propose(k, "human:admin1", [{"op": "attest", "principal": "human:e.mueller", "note": "access confirmed"}])
        self.assertNotIn("human:e.mueller", AD.overview(k, "human:admin1")["review_due"])
        req = AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "human:m.ali", "role": "PlantPlanner@A"}])
        AD.decide(k, "human:admin2", req["request"], "approve")
        self.assertEqual(AD.overview(k, "human:admin1")["sod_conflicts"],
                         [{"principal": "human:m.ali", "holds": [["planner", "plant:A"],
                                                                 ["manufacturing_authority", "plant:A"]]}])
        self.assertTrue(AD.verify(k, "human:admin1")["ok"])
        guard = "t_directory_log_guard" if k.db.name == "postgres" else "t_directory_log_upd"
        k.db.drop_trigger(guard, "directory_log")
        k.db.execute("UPDATE directory_log SET target='human:someone' WHERE op='attest'")
        out = AD.verify(k, "human:admin1")
        self.assertEqual((out["ok"], out["directory_log_ok"]), (False, False))


class AdminLimitsTest(SoRTestCase):
    def test_time_bound_grants_expire_and_the_last_admin_stays(self):
        k = self.k
        until = self.clock.t + 3600
        req = AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "human:q.nguyen",
                                              "role": "DesignAuthority@X", "until": until}], "covering a vacation")
        AD.decide(k, "human:admin2", req["request"], "approve")
        self.assertTrue(k.directory().has("human:q.nguyen", "design_authority", "program:X"))
        self.assertEqual(AD.overview(k, "human:admin1")["time_bound"],
                         [{"subject": "human:q.nguyen", "role": "DesignAuthority@X", "until": until}])
        self.assertEqual(AD.expire(k), [])                                         # not yet
        self.clock.t = until + 1
        self.assertEqual(AD.expire(k), [["human:q.nguyen", "DesignAuthority@X"]])
        self.assertFalse(k.directory().has("human:q.nguyen", "design_authority", "program:X"))
        self.assertEqual(AD.log(k, "human:admin1", 1)[0]["actor"], "svc:directory")
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "human:q.nguyen",
                                            "role": "DesignAuthority@X", "until": 5}])          # in the past
        # The last active platform admin can be neither removed nor disabled.
        AD.propose(k, "human:admin1", [{"op": "disable", "principal": "human:admin2"}])
        with self.assertRaises(InvalidRequest) as ctx:
            AD.propose(k, "human:admin1", [{"op": "unassign_role", "subject": "human:admin1", "role": "PlatformAdmin"}])
        self.assertIn("last active platform admin", ctx.exception.message)

    def test_itar_exposure_separates_potential_from_actual(self):
        k = self.k
        itar = AD.overview(k, "human:admin1")["itar"]
        self.assertEqual(itar["labelled_items"], 1)                                 # S-7
        self.assertEqual(sorted(itar["non_us_people"]), ["human:e.mueller", "human:s.novak"])
        self.assertEqual(itar["actual_disclosures_to_non_us"], [])


class AdminReviewFixesTest(SoRTestCase):
    def setUp(self):
        super().setUp()

        def groups(d):
            d.add_group("team:platform", ["human:admin1", "human:admin2"])
            d.add_group("team:a|b", ["human:k.lee"])
        self.k.update_directory(groups)

    def test_no_admin_approves_a_widening_of_their_own_access_by_any_path(self):
        k = self.k
        via_group = AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": "team:platform",
                                                    "role": "DesignAuthority@X"}])
        with self.assertRaises(Denied):
            AD.decide(k, "human:admin2", via_group["request"], "approve")          # admin2 is in team:platform
        via_role = AD.propose(k, "human:admin1", [{"op": "define_role", "role": "PlatformAdmin",
                                                   "relations": [["admin", "platform"], ["quality", "program:X"]]}])
        with self.assertRaises(Denied):
            AD.decide(k, "human:admin2", via_role["request"], "approve")           # admin2 holds PlatformAdmin
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "attest", "principal": "human:admin1"}])

    def test_expiry_cannot_be_frozen(self):
        k = self.k
        until = self.clock.t + 60
        for subject, role in (("team:a|b", "Quality@X"), ("human:k.lee", "Quality@X")):
            req = AD.propose(k, "human:admin1", [{"op": "assign_role", "subject": subject, "role": role, "until": until}])
            AD.decide(k, "human:admin2", req["request"], "approve")
        self.clock.t = until + 1
        self.assertEqual(sorted(AD.expire(k)), [["human:k.lee", "Quality@X"], ["team:a|b", "Quality@X"]])
        self.assertFalse(k.directory().has("human:k.lee", "quality", "program:X"))

    def test_a_request_that_changes_nothing_is_refused_even_when_it_was_pending(self):
        k = self.k
        grant = [{"op": "assign_role", "subject": "human:k.lee", "role": "Quality@X"}]
        first, second = AD.propose(k, "human:admin1", grant), AD.propose(k, "human:admin1", grant)
        AD.decide(k, "human:admin2", first["request"], "approve")
        with self.assertRaises(InvalidRequest):
            AD.decide(k, "human:admin2", second["request"], "approve")         # it would log a grant that changes nothing
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "add_member", "group": "team:a|b", "principal": "human:k.lee"}])

    def test_verify_ties_the_directory_to_its_log(self):
        k = self.k
        AD.propose(k, "human:admin1", [{"op": "attest", "principal": "human:k.lee"}])
        self.assertTrue(AD.verify(k, "human:admin1")["ok"])
        k.update_directory(lambda d: d.assign_role("human:k.lee", "PlatformAdmin"))     # around the log
        self.assertFalse(AD.verify(k, "human:admin1")["directory_log_ok"])


if __name__ == "__main__":
    unittest.main()


class AgentConfigurationTest(SoRTestCase):
    """An agent configuration (its ceiling) is defined and changed by admins under four eyes; versions are
    immutable, and moving an agent to a new version ends the capabilities minted under the old one."""

    def test_define_a_configuration_and_move_an_agent_to_it(self):
        k = self.k
        bad = [{"op": "define_agent_config", "config": "analyst", "ceiling": ["record_change_evidence"]},
               {"op": "define_agent_config", "config": "agentcfg:analyst@1.0", "ceiling": []},
               {"op": "define_agent_config", "config": "agentcfg:analyst@1.0", "ceiling": ["teleport"]},
               {"op": "define_agent_config", "config": "agentcfg:analyst@1.0", "ceiling": ["schema_change"]},
               {"op": "define_agent_config", "config": "agentcfg:design-asst@2.0", "ceiling": ["create_part"]}]
        for op in bad:
            with self.assertRaises(InvalidRequest, msg=str(op)):
                AD.propose(k, "human:admin1", [op])
        req = AD.propose(k, "human:admin1", [{"op": "define_agent_config", "config": "agentcfg:analyst@1.0",
                                              "ceiling": ["record_change_evidence", "add_change_line"]}])
        self.assertEqual(req["state"], "pending")                     # a widening: a second admin decides
        self.assertIsNone(k.directory().agent_config("agentcfg:analyst@1.0"))
        AD.decide(k, "human:admin2", req["request"], "approve")
        cfg = k.directory().agent_config("agentcfg:analyst@1.0")
        self.assertEqual(cfg["ceiling"], ["add_change_line", "record_change_evidence"])
        self.assertEqual((cfg["harness"], cfg["itar_allowed"]), ("sor-hosted", False))
        self.assertIn("agentcfg:analyst@1.0", [c["config"] for c in AD.directory_view(k, "human:admin1")["agent_configs"]])
        with self.assertRaises(InvalidRequest):                       # immutable: a new ceiling is a new version
            AD.propose(k, "human:admin1", [{"op": "define_agent_config", "config": "agentcfg:analyst@1.0",
                                            "ceiling": ["create_part"]}])
        # Moving an agent to another configuration ends the capabilities minted under the old ceiling.
        tok = self.design_token(["create_part"])
        part = ("create_part", {"type": "MechanicalPart", "part_number": "P-777", "program": "program:X",
                                "assertions": {"name": "Shim"}})
        self.k.dry_run(self.draft(DESIGN, [part], tok), DESIGN)       # works under design-asst@2.0
        req = AD.propose(k, "human:admin1", [{"op": "set_agent_config", "principal": DESIGN,
                                              "config": "agentcfg:analyst@1.0"}])
        AD.decide(k, "human:admin2", req["request"], "approve")
        self.assertEqual(k.directory().attr(DESIGN, "config"), "agentcfg:analyst@1.0")
        with self.assertRaises((Denied, InvalidRequest)):             # minted under the old ceiling: refused
            self.draft(DESIGN, [part], tok)
        self.assertFalse(k.is_revoked(f"principal:{DESIGN}"))      # not disabled: it may get new capabilities
        with self.assertRaises(InvalidRequest):
            AD.propose(k, "human:admin1", [{"op": "set_agent_config", "principal": "human:e.mueller",
                                            "config": "agentcfg:analyst@1.0"}])
