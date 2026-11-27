# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Principal-facing work views for a user interface (docs/16): inbox, drafts, the reviewer's view of what they sign,
record lists, team work and the capability kill switch. All of them mediated like the kernel's own reads."""
import unittest

from helpers import DESIGN, SoRTestCase
from sor import workspace as W
from sor.errors import Denied, InvalidRequest, NotFound, Rejected, Stale
from test_changes import ChangeTestCase

DA2 = "human:d.lang"


class WorkspaceTest(SoRTestCase):
    def setUp(self):
        super().setUp()

        def extra(d):
            d.add_principal(DA2, "human", org="org:acme", us_person=False)    # qualified, but not ITAR-cleared
            d.assign_role(DA2, "DesignAuthority@X")
        self.k.update_directory(extra)

    def under_review(self, principal, intents, token=None):
        cs = self.draft(principal, intents, token)
        self.propose(principal, cs)
        return cs

    def test_inbox_lists_what_needs_my_signature(self):
        k = self.k
        cs = self.under_review("human:e.mueller", [("set_attributes", {"entity": "H-100",
                                                                       "assertions": {"thickness_mm": 9.0}})])
        rows = W.inbox(k, "human:r.chen")
        self.assertEqual([(r["change_set"], r["needs_you_for"]) for r in rows],
                         [(cs, [["design_authority", "program:X"]])])
        self.assertEqual(W.inbox(k, "human:e.mueller"), [])            # the author is in the actor chain
        self.assertEqual(W.inbox(k, "human:q.nguyen"), [])             # a member, but not a design authority
        self.assertEqual([r["change_set"] for r in W.inbox(k, DA2)], [cs])
        k.approve(cs, "human:r.chen")
        self.assertEqual(W.inbox(k, "human:r.chen"), [])
        self.assertEqual(W.inbox(k, DA2), [])                          # the obligation is met
        # A qualified reviewer who may not read what the change touches never sees it in the inbox.
        itar = self.under_review("human:r.chen", [("set_attributes", {"entity": "S-7",
                                                                      "assertions": {"thickness_mm": 1.5}})])
        self.assertEqual(W.inbox(k, DA2), [])
        with self.assertRaises(NotFound):
            W.review(k, DA2, itar)

    def test_review_shows_what_you_sign_without_changing_state(self):
        k = self.k
        cs = self.under_review("human:e.mueller", [("set_attributes", {"entity": "H-100",
                                                                       "assertions": {"thickness_mm": 9.0}})])
        r = W.review(k, "human:r.chen", cs)
        self.assertEqual(r["state"], "UnderReview")
        self.assertEqual(k._load_cs(cs)["state"], "UnderReview")       # reading changes nothing
        h100 = next(e for e in r["entities"] if e["label"] == "H-100")
        self.assertEqual(h100["changed"], {"thickness_mm": {"before": 8.0, "after": 9.0, "cited": None}})
        self.assertEqual([(o["qualification"], o["met"], o["you_may_sign"]) for o in r["obligations"]],
                         [(["design_authority", "program:X"], False, True)])
        self.assertTrue(r["rendering_matches"])
        self.assertEqual(r["impact"], ["A-10"])
        with self.assertRaises(NotFound):
            W.review(k, "human:s.novak", cs)                           # neither an actor nor qualified
        with self.assertRaises(NotFound):
            W.review(k, "human:j.ortiz", cs)
        k.approve(cs, "human:r.chen")
        self.assertEqual(k.commit(cs, "human:e.mueller")["status"], "Committed")
        after = W.review(k, "human:r.chen", cs)
        self.assertEqual((after["state"], after["obligations"][0]["signers"]), ("Committed", ["human:r.chen"]))
        self.assertEqual(next(e for e in after["entities"] if e["label"] == "H-100")["changed"]["thickness_mm"]["before"],
                         8.0)

    def test_my_change_sets_include_my_agents_drafts(self):
        k = self.k
        mine = self.draft("human:e.mueller", [("set_attributes", {"entity": "P-100", "assertions": {"thickness_mm": 5.5}})])
        agent = self.draft(DESIGN, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 8.5}})],
                           self.design_token())
        rows = {r["change_set"]: r for r in W.my_change_sets(k, "human:e.mueller")}
        self.assertEqual(set(rows), {mine, agent})
        self.assertEqual(rows[agent]["principal"], DESIGN)
        self.assertEqual(W.my_change_sets(k, "human:r.chen"), [])
        k.abandon(mine, "human:e.mueller")
        self.assertEqual([r["change_set"] for r in W.my_change_sets(k, "human:e.mueller")], [agent])

    def test_record_lists_are_mediated(self):
        k = self.k
        us = {r["part_number"] for r in W.releases(k, "human:r.chen")}
        non_us = {r["part_number"] for r in W.releases(k, "human:e.mueller")}
        self.assertIn("S-7", us)
        self.assertNotIn("S-7", non_us)
        self.assertEqual(us - non_us, {"S-7"})
        # The seed commit touching S-7 is hidden from a non-US reader; the library commit is not.
        self.assertTrue(any(a["purpose"] == "seed: product A-10" for a in W.activity(k, "human:r.chen")))
        self.assertFalse(any(a["purpose"] == "seed: product A-10" for a in W.activity(k, "human:e.mueller")))
        self.assertTrue(any(a["purpose"] == "seed: library" for a in W.activity(k, "human:e.mueller")))
        self.assertEqual({a["purpose"] for a in W.activity(k, "human:s.novak")},          # contract parts only
                         {"seed: library", "seed: release A-10"})

    def test_item_overview_actions_come_from_the_kernel(self):
        k = self.k
        o = W.item_overview(k, "human:e.mueller", "A-10")
        self.assertEqual((o["props"]["part_number"], o["views"]), ("A-10", ["engineering"]))
        self.assertEqual([r["tag"] for r in o["releases"]], ["A-10:engineering:A"])
        self.assertEqual(o["actions"]["set_attributes"]["result"], "CONDITIONAL")     # released: design authority
        self.assertEqual(o["actions"]["set_attributes"]["obligations"][0]["qualification"],
                         ["design_authority", "program:X"])
        self.assertEqual(W.item_overview(k, "human:s.novak", "A-10")["actions"]["set_attributes"]["result"], "DENIED")
        self.assertEqual(W.item_overview(k, "human:e.mueller", "P-100")["spec"]["cost"]["group"], "cost")
        with self.assertRaises(NotFound):
            W.item_overview(k, "human:e.mueller", "S-7")                              # ITAR: not found
        self.do_mbom()
        self.assertEqual(W.item_overview(k, "human:e.mueller", "A-10")["views"], ["engineering", "manufacturing@A"])
        past = W.item_overview(k, "human:e.mueller", "A-10", csn=4)
        self.assertEqual((past["views"], past["actions"]), (["engineering"], {}))    # history is read-only

    def test_intents_are_no_oracle_for_hidden_items(self):
        k = self.k
        messages = []
        for pn in ("S-7", "S-999"):                     # an ITAR item the engineer may not read, and no item at all
            for intent, params in (("set_attributes", {"entity": pn, "assertions": {}}),
                                   ("add_usage", {"parent": "A-10", "child": pn, "qty": 1})):
                cs = k.open_change_set("human:e.mueller", "probe")
                with self.assertRaises(Rejected) as ctx:
                    k.apply_intent(cs, "human:e.mueller", intent, params)
                messages.append(ctx.exception.message.replace(pn, "<pn>"))
        self.assertEqual(messages[:2], messages[2:])                       # indistinguishable
        cs = k.open_change_set("human:r.chen", "probe")
        k.apply_intent(cs, "human:r.chen", "set_attributes", {"entity": "S-7", "assertions": {}})   # cleared reader

    def test_data_about_hidden_items_is_hidden_and_cannot_be_signed(self):
        k = self.k
        cs = self.under_review("human:q.nguyen", [("add_characteristic", {"definition": "S-7", "name": "detector gain",
                                                                          "nominal": 42.5, "tolerance": 0.1})])
        self.assertEqual(W.inbox(k, DA2), [])                                  # qualified, but not ITAR-cleared
        with self.assertRaises(NotFound):
            W.review(k, DA2, cs)
        with self.assertRaises(NotFound):
            k.approve(cs, DA2)                                                 # a signer must read what they sign
        k.approve(cs, "human:r.chen")
        self.assertEqual(k.commit(cs, "human:q.nguyen")["status"], "Committed")
        char = next(o["id"] for o in k.committed_ops(cs) if o["op"] == "create")
        with self.assertRaises(NotFound):
            k.get_entity("human:e.mueller", char)                              # inherits the part's label
        self.assertNotIn(cs, [a["change_set"] for a in W.activity(k, "human:e.mueller")])

    def test_a_signature_binds_only_to_the_version_reviewed(self):
        k = self.k
        cs = self.under_review("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"name": "Housing v2"}})])
        seen = W.review(k, "human:r.chen", cs)["bound"]
        k.apply_intent(cs, "human:e.mueller", "set_attributes", {"entity": "H-100", "assertions": {"material": "Mg AZ91"}})
        self.propose("human:e.mueller", cs)
        with self.assertRaises(Stale):
            k.approve(cs, "human:r.chen", expect=seen)
        k.approve(cs, "human:r.chen", expect=W.review(k, "human:r.chen", cs)["bound"])     # after a fresh review

    def test_more_intents_are_no_oracle_and_closed_states_stay_closed(self):
        k = self.k
        eng = "human:e.mueller"
        cases = [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": "A-10:engineering:A", "rules": {}},
                  "lines you may not read"),
                 ("allocate", {"ebom_release": "S-7:engineering:A", "ebom_usage": "e:0", "mbom_usage": "A-10"}, "is not a release"),
                 ("allocate", {"ebom_release": "Z-9:engineering:A", "ebom_usage": "e:0", "mbom_usage": "A-10"}, "is not a release")]
        seed_product = k.db.execute("SELECT change_set FROM commits WHERE csn=2").fetchone()[0]       # touches S-7
        cases += [("revert", {"change_set": seed_product}, "unknown or uncommitted change set"),
                  ("revert", {"change_set": "cs:000000000000"}, "unknown or uncommitted change set")]
        seen = []
        for intent, params, message in cases:
            cs = k.open_change_set(eng, "probe")
            with self.assertRaises(Rejected) as ctx:
                k.apply_intent(cs, eng, intent, params)
            self.assertIn(message, ctx.exception.message)
            seen.append(ctx.exception.message.replace(str(params.get("ebom_release") or params.get("change_set")), "<ref>"))
        self.assertNotIn("S-7", seen[0])                          # derive names no hidden line
        self.assertEqual((seen[1], seen[3]), (seen[2], seen[4]))   # hidden and absent read the same
        for guess in (0, 4.1):                                 # the supplier sees cost redacted: no value oracle
            cs = k.open_change_set("human:s.novak", "probe")
            with self.assertRaises(Rejected) as ctx:
                k.apply_intent(cs, "human:s.novak", "set_attributes", {"entity": "P-100", "assertions": {},
                                                                       "expects": {"P-100.cost": guess}})
            self.assertIn("no precondition on cost", ctx.exception.message)
        cs = self.under_review(eng, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 8.5}})])
        with self.assertRaises(Denied):
            k.confirm_external(cs, "ERP", principal="human:r.chen")           # only the owner asks
        k.approve(cs, "human:r.chen")
        k.commit(cs, eng)
        with self.assertRaises(InvalidRequest):
            k.abandon(cs, eng)                                                 # committed stays committed

    def test_a_disabled_signer_neither_signs_nor_counts(self):
        from sor import admin as AD
        k = self.k
        cs = self.under_review("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 8.5}})])
        k.approve(cs, "human:r.chen")
        AD.propose(k, "human:admin1", [{"op": "disable", "principal": "human:r.chen"}])
        with self.assertRaises(Denied):
            k.approve(cs, "human:r.chen")
        out = k.commit(cs, "human:e.mueller")
        self.assertEqual((out["status"], out["message"]), ("Rejected", "obligations unsatisfied"))

    def test_capabilities_and_kill_switch(self):
        k = self.k
        tok = self.design_token()
        cap = tok.split(".", 1)[0]
        self.assertEqual([(c["id"], c["status"]) for c in W.capabilities(k, "human:e.mueller")], [(cap, "active")])
        self.assertEqual(W.capabilities(k, "human:j.ortiz"), [])
        self.assertEqual(len(W.capabilities(k, "human:admin1")), 1)      # a platform admin sees every capability
        cs = self.draft(DESIGN, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 8.5}})], tok)
        self.propose(DESIGN, cs)
        k.approve(cs, "human:r.chen")
        with self.assertRaises(Denied):
            W.revoke_capability(k, "human:j.ortiz", cap)
        W.revoke_capability(k, "human:e.mueller", cap)
        self.assertEqual(W.capabilities(k, "human:e.mueller")[0]["status"], "revoked")
        out = k.commit(cs, DESIGN)
        self.assertEqual(out["status"], "Denied")                        # revoked before commit: refused at commit
        self.assertIn("revoked", out["message"])


class WorkspaceChangesTest(ChangeTestCase):
    def test_changes_and_team_work(self):
        k = self.k
        self.configure()
        self.to_implementation()
        self.driver.resync()
        rows = W.changes(k, "human:e.mueller")
        self.assertEqual([(r["number"], r["stage"], r["lines"], r["overdue"]) for r in rows],
                         [("ECN-201", "implementation", 1, False)])
        self.assertEqual(rows[0]["stages"], ["draft", "analysis", "decision", "implementation", "verification"])
        self.assertEqual([w["team"] for w in W.my_work(k, "human:j.ortiz")], ["team:plant-a"])
        self.assertEqual([w["team"] for w in W.my_work(k, "human:e.mueller")], ["group:design-x"])
        self.assertEqual(W.my_work(k, "human:b.kumar")[0]["change_number"], "ECN-201")
        # Discovery says when released content needs an approved change, not only who must sign.
        actions = W.item_overview(k, "human:e.mueller", "H-100")["actions"]
        self.assertTrue(actions["set_attributes"].get("requires_change"))
        self.assertEqual(actions["set_attributes"]["obligations"][0]["qualification"], ["design_authority", "program:X"])
        self.day(31)
        self.assertTrue(W.my_work(k, "human:b.kumar")[0]["overdue"])
        self.assertTrue(W.changes(k, "human:r.chen")[0]["overdue"])



class WorkbenchReviewFixesTest(SoRTestCase):
    """Second workbench review (docs/17 §6): one signature per signer per version, no empty change sets, readable
    MBOM diffs, committed change sets open to their readers, ERP confirmation shown, sponsors abandon agent drafts."""

    def test_one_signature_per_signer_per_version_and_no_empty_change_sets(self):
        k = self.k
        cs = self.draft("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})])
        self.propose("human:e.mueller", cs)
        k.approve(cs, "human:r.chen", meaning="dissent")
        with self.assertRaises(InvalidRequest):
            k.approve(cs, "human:r.chen")                      # no sign-and-dissent on the same version
        empty = k.open_change_set("human:e.mueller", "nothing")
        dr = k.dry_run(empty, "human:e.mueller")
        self.assertEqual(dr["state"], "Draft")
        self.assertEqual([f["rule"] for f in dr["findings"]], ["change.nonempty"])

    def test_an_mbom_diff_reads_as_lines_and_the_erp_requirement_says_when_it_is_met(self):
        from helpers import EBOM_A, PLANNER, PLANT_RULES
        k = self.k
        tok = self.planner_token()
        cs = self.draft(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                   "rules": PLANT_RULES})], tok)
        self.propose(PLANNER, cs)
        r = W.review(k, "human:m.ali", cs)
        labels = {e["label"] for e in r["entities"] if e["type"] == "Usage"}
        self.assertIn("K-1 → H-100 rev A ×1", labels)
        self.assertFalse(any(label.startswith("e:") for label in labels))
        alloc = next(e for e in r["entities"] if e["type"] == "Allocation")
        self.assertIn("⇒", alloc["label"])
        self.assertTrue(alloc["props"]["mbom_usage"]["after_label"].startswith("K-1 →")
                        or "→" in alloc["props"]["mbom_usage"]["after_label"])
        k.approve(cs, "human:m.ali")
        k.commit(cs, PLANNER)
        rel = self.draft(PLANNER, [("release", {"definition": "A-10", "view": "manufacturing@A",
                                                "accountable_to": EBOM_A})], tok)
        self.propose(PLANNER, rel)
        erp = next(o for o in W.review(k, "human:m.ali", rel)["obligations"] if o["kind"] == "external_confirmation")
        self.assertFalse(erp["confirmed"])
        self.assertNotIn("e:", erp["condition"])
        k.confirm_external(rel, "ERP")
        erp = next(o for o in W.review(k, "human:m.ali", rel)["obligations"] if o["kind"] == "external_confirmation")
        self.assertTrue(erp["confirmed"])

    def test_impact_names_only_assemblies_the_reader_may_see(self):
        k, q = self.k, "human:q.nguyen"
        self.full(q, [("create_part", {"type": "Assembly", "part_number": "S-9", "program": "program:X", "labels": ["itar"],
                                       "assertions": {"name": "Seeker head"}}),
                      ("create_part", {"type": "MechanicalPart", "part_number": "P-777", "program": "program:X",
                                       "assertions": {"name": "Washer", "material": "Steel",
                                                      "mass": {"value": 0.01, "unit": "kg"}}}),
                      ("add_usage", {"parent": "S-9", "child": "P-777", "qty": 1})], "human:r.chen")
        cs, out = self.full(q, [("set_attributes", {"entity": "P-777", "assertions": {"name": "Washer, M6"}})], "human:r.chen")
        self.assertEqual(out["status"], "Committed")
        self.assertIn("S-9", W.review(k, "human:r.chen", cs)["impact"])
        self.assertNotIn("S-9", W.review(k, "human:e.mueller", cs)["impact"])      # non-US: the ITAR parent is hidden

    def test_committed_change_sets_open_to_their_readers_and_sponsors_abandon_agent_drafts(self):
        k = self.k
        cs, out = self.full("human:e.mueller", [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})],
                            "human:r.chen")
        self.assertEqual(out["status"], "Committed")
        self.assertIn(cs, [a["change_set"] for a in W.activity(k, "human:q.nguyen")])
        self.assertEqual(W.review(k, "human:q.nguyen", cs)["state"], "Committed")   # neither actor nor signer
        draft = self.draft(DESIGN, [("create_part", {"type": "MechanicalPart", "part_number": "P-901",
                                                     "program": "program:X", "assertions": {
                                                         "name": "Spacer", "mass": {"value": 0.01, "unit": "kg"}}})],
                           self.design_token())
        with self.assertRaises(Denied):
            k.abandon(draft, "human:r.chen")                   # not its owner or sponsor
        k.abandon(draft, "human:e.mueller")                    # the agent's sponsor
        self.assertEqual(k._load_cs(draft)["state"], "Abandoned")

if __name__ == "__main__":
    unittest.main()
