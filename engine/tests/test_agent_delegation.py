# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Delegating a work item to an agent (docs/17): the capability is shaped by the item, the agent works only through
the MCP surface, it never signs, and the record (not the agent) closes the work."""
import unittest

from sor.errors import Denied, InvalidRequest
from sor.mcp_server import Server
from test_changes import EBOM_B, PLANTS, ChangeTestCase

AGENT = "agent:mbom-planner#44"
INTENTS = ["derive_mbom", "release", "add_usage", "allocate"]


class DelegationCase(ChangeTestCase):
    """ECN-201 in implementation with plant B's work item open, and plant B's MBOM agent."""

    def setUp(self):
        super().setUp()
        self.k.update_directory(lambda d: d.add_agent(AGENT, "agentcfg:mbom-planner@3.1", "human:b.kumar", "org:acme"))
        self.configure()
        self.to_implementation()
        self.driver.resync()
        self.engineering()
        self.plant("A")
        self.driver.on_events()
        self.item = self.work(team="team:plant-b", state="open")[0]

    def call(self, server, tool, args):
        res = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}})["result"]
        return res["structuredContent"], res["isError"]


class AgentDelegationTest(DelegationCase):

    def test_the_work_item_shapes_the_capability_and_the_record_closes_it(self):
        k = self.k
        token = self.queue.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)
        cap = k.caps.verify(token)[0]
        self.assertEqual(cap["write_scope"], [{"kind": "view", "root": self.eid("A-10"), "view": "manufacturing@B"}])
        self.assertEqual((cap["work_item"], cap["requester"], cap["sponsor"]), (self.item["id"], "human:b.kumar",
                                                                                 "human:b.kumar"))
        self.assertEqual(self.queue.get(self.item["id"])["claimed_by"], AGENT)
        s = Server(k, AGENT, token)
        task, err = self.call(s, "my_task", {})
        self.assertFalse(err)
        self.assertEqual((task["change"], task["team"], task["task"]),
                         ("ECN-201", "team:plant-b", "release A-10 in manufacturing@B under ECN-201"))
        cs = self.call(s, "open_change_set", {"purpose": "ECN-201 plant B", "change": "ECN-201"})[0]["change_set"]
        rules = PLANTS["B"][2]
        for intent, params in (("derive_mbom", {"root": "A-10", "plant": "B", "ebom_release": EBOM_B, "rules": rules}),
                               ("release", {"definition": "A-10", "view": "manufacturing@B",
                                            "accountable_to": EBOM_B})):
            self.assertFalse(self.call(s, "apply_intent", {"change_set": cs, "intent": intent, "params": params})[1])
        self.assertEqual(self.call(s, "dry_run", {"change_set": cs})[0]["state"], "Proposed")
        self.call(s, "submit_for_review", {"change_set": cs})
        with self.assertRaises(Denied):
            k.approve(cs, AGENT)                                         # agents never sign
        with self.assertRaises(Denied):
            k.approve(cs, "human:b.kumar")                               # nor does the delegator stand in
        k.approve(cs, "human:b.weber")
        conf, err = self.call(s, "request_external_confirmation", {"change_set": cs})
        self.assertFalse(err, conf)
        self.assertTrue(conf["confirmation"]["ok"])
        out, err = self.call(s, "commit_change_set", {"change_set": cs})
        self.assertEqual(out["status"], "Committed", out)
        self.driver.on_events()
        done = self.queue.get(self.item["id"])
        self.assertEqual((done["state"], done["result"]), ("done", cs))

    def test_delegation_is_refused_outside_the_team_the_ceiling_or_an_open_item(self):
        q = self.queue
        with self.assertRaises(Denied):
            q.delegate(self.item["id"], "human:j.ortiz", AGENT, INTENTS)              # not in team:plant-b
        with self.assertRaises(Denied):
            q.delegate(self.item["id"], "human:b.kumar", "agent:mbom-planner#42", INTENTS)   # sponsor in plant A
        with self.assertRaises(Denied):
            q.delegate(self.item["id"], "human:b.kumar", AGENT, ["create_part"])       # beyond the ceiling
        with self.assertRaises(Denied):
            q.delegate(self.item["id"], "human:b.kumar", "human:b.weber", INTENTS)     # not an agent
        q.cancel(self.item["id"], "human:b.kumar", "done elsewhere")
        with self.assertRaises(InvalidRequest):
            q.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)

    def test_the_agent_stays_inside_its_view_and_the_kill_switch_holds(self):
        k = self.k
        token = self.queue.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)
        s = Server(k, AGENT, token)
        cs = self.call(s, "open_change_set", {"purpose": "ECN-201 plant B", "change": "ECN-201"})[0]["change_set"]
        out, err = self.call(s, "apply_intent", {"change_set": cs, "intent": "set_attributes",
                                                 "params": {"entity": "H-100", "assertions": {"material": "Mg AZ91"}}})
        self.assertTrue(err)
        self.assertEqual(out["status"], "Denied")                       # not in its intents, not in its view
        out, err = self.call(s, "apply_intent", {"change_set": cs, "intent": "add_usage", "params": {
            "parent": "A-10", "child": "K-1", "view": "manufacturing@A", "qty": 1}})
        if not err:                                                      # drafting may succeed; deciding does not
            dr, _ = self.call(s, "dry_run", {"change_set": cs})
            self.assertNotEqual(dr["state"], "Proposed")
            self.assertFalse(dr["authorization"]["allowed"])
        else:
            self.assertEqual(out["status"], "Denied")                    # plant A is outside manufacturing@B
        # Someone else's change set: the agent may not ask ERP on its behalf.
        other = k.open_change_set("human:b.kumar", "by hand", change="ECN-201")
        out, err = self.call(s, "request_external_confirmation", {"change_set": other})
        self.assertTrue(err)
        self.assertEqual(out["status"], "Denied")
        # The kill switch: a revoked capability commits nothing, even an approved change set.
        cs2 = self.call(s, "open_change_set", {"purpose": "ECN-201 plant B", "change": "ECN-201"})[0]["change_set"]
        self.call(s, "apply_intent", {"change_set": cs2, "intent": "derive_mbom", "params": {
            "root": "A-10", "plant": "B", "ebom_release": EBOM_B, "rules": PLANTS["B"][2]}})
        self.assertEqual(self.call(s, "dry_run", {"change_set": cs2})[0]["state"], "Proposed")
        self.call(s, "submit_for_review", {"change_set": cs2})
        k.approve(cs2, "human:b.weber")
        k.caps.revoke(k.caps.verify(token)[0]["id"])
        out, err = self.call(s, "commit_change_set", {"change_set": cs2})
        self.assertTrue(err)
        self.assertEqual(out["status"], "Denied")


class AgentSurfaceReviewFixesTest(DelegationCase):
    """Final review of docs/17 (17 §7.1): the agent surface reads only what the agent may read, the new write tools need
    a live capability, and nobody delegates work about an item they cannot see."""

    def test_history_and_change_set_status_are_mediated(self):
        k = self.k
        token = self.queue.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)
        design = Server(k, "agent:design-asst#1", self.design_token())          # not cleared for ITAR item S-7
        out, err = self.call(design, "history", {"ref": "S-7"})
        self.assertEqual((err, out["status"]), (True, "NotFound"))
        other = k.open_change_set("human:b.kumar", "by hand", change="ECN-201")
        out, err = self.call(Server(k, AGENT, token), "change_set_status", {"change_set": other})
        self.assertEqual((err, out["status"]), (True, "NotFound"))                # not the agent's change set

    def test_the_new_write_tools_need_a_live_capability(self):
        k = self.k
        token = self.queue.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)
        s = Server(k, AGENT, token)
        cs = self.call(s, "open_change_set", {"purpose": "ECN-201 plant B", "change": "ECN-201"})[0]["change_set"]
        for tool in ("request_external_confirmation", "abandon_change_set"):
            out, err = self.call(Server(k, AGENT, None), tool, {"change_set": cs})
            self.assertEqual((err, out["status"]), (True, "Denied"))              # no token, no effect
        k.caps.revoke(k.caps.verify(token)[0]["id"])
        out, err = self.call(s, "abandon_change_set", {"change_set": cs})
        self.assertEqual((err, out["status"]), (True, "Denied"))                  # revoked: no effect either
        self.assertNotEqual(k._load_cs(cs)["state"], "Abandoned")

    def test_work_about_a_hidden_item_cannot_be_delegated_and_hidden_changes_stay_unnamed(self):
        from sor import workspace as W
        from sor.errors import NotFound
        k, v = self.k, self.k.view()
        k.db.execute("INSERT INTO work_items(id, reaction, version, subject, part_number, team, task, facets, csn, "
                     "change_set, state, updated, change_id, kind) VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,'reaction')",
                     ("work:00000000000000a2", "probe", 1, v.find_by_pn("S-7"), "S-7", "group:design-x",
                      "requalify S-7", "[]", k.head(), None, k.now(), None))
        with self.assertRaises(NotFound):
            self.queue.delegate("work:00000000000000a2", "human:e.mueller", "agent:design-asst#1", ["set_attributes"])
        self.assertTrue(all(a["change_number"] is None for a in W.activity(k, "human:s.novak")))


class IntentDiscoveryTest(DelegationCase):
    """docs/17 §9: a real agent could not learn intent parameters, and a missing one was an internal error."""

    def test_describe_intents_shows_what_the_capability_allows_and_bad_parameters_are_named(self):
        token = self.queue.delegate(self.item["id"], "human:b.kumar", AGENT, INTENTS)
        s = Server(self.k, AGENT, token)
        out, err = self.call(s, "describe_intents", {})
        self.assertFalse(err)
        self.assertEqual(sorted(out["intents"]), sorted(INTENTS))
        derive = out["intents"]["derive_mbom"]["params"]
        self.assertEqual(sorted(n for n, p in derive.items() if p["required"]), ["ebom_release", "plant", "root", "rules"])
        cs = self.call(s, "open_change_set", {"purpose": "plant B", "change": "ECN-201"})[0]["change_set"]
        out, err = self.call(s, "apply_intent", {"change_set": cs, "intent": "derive_mbom",
                                                 "params": {"root": "A-10", "view": "manufacturing@B"}})
        self.assertTrue(err)
        self.assertEqual(out["status"], "InvalidRequest")
        self.assertIn("missing ebom_release, plant, rules", out["message"])
        self.assertIn("unknown view", out["message"])
        out, err = self.call(s, "apply_intent", {"change_set": cs, "intent": "derive_mbom", "params": {
            "root": "A-10", "plant": "B", "ebom_release": "A-10:engineering:B", "rules": "all at B-1"}})
        self.assertEqual(out["status"], "InvalidRequest")                 # a wrong form, not an internal error
        self.assertNotIn("e:", out["message"])

if __name__ == "__main__":
    unittest.main()


class ChangeIntentSpecTest(DelegationCase):
    """A real analyst agent passed its impact analysis as "summary"; without a specification the engine dropped it
    silently. Change intents now have specifications, so a wrong parameter is refused and the right one named."""

    def test_evidence_with_a_wrong_parameter_is_refused_and_the_right_one_named(self):
        from sor import intent_specs as SPEC
        for intent in ("create_change", "add_change_line", "record_change_evidence", "advance_change"):
            self.assertIn("params", SPEC.describe([intent])[intent])
        msg = SPEC.check("record_change_evidence", {"change": "ECN-1", "kind": "impact_analysis", "summary": "x"})
        self.assertIn("summary", msg)
        self.assertIn("text", msg)
        self.assertIsNone(SPEC.check("record_change_evidence", {"change": "ECN-1", "kind": "impact_analysis",
                                                                "text": "findings"}))
