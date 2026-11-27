# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Multi-step change processes (docs/15): change objects, a declared stage model with guarded transitions,
change-scoped authorization, the join as a computed predicate, a driver without authority, the mediated status read
model and the sealed change record."""
import copy
import json
import unittest

from helpers import DESIGN, PLANT_RULES, SoRTestCase
from sor import changes as CH
from sor.changes import ChangeDriver
from sor.errors import Denied, InvalidRequest, Rejected
from sor.hashing import canon
from sor.kernel import Kernel
from sor.mcp_server import Server
from sor.process import WorkQueue

DAY = 86400.0
BOARD = ("human:b.one", "human:b.two", "human:b.three")
CM = "human:c.meyer"                   # configuration management: classifies, coordinates, signs closure
DA2 = "human:d.lang"                   # a second design authority (approves r.chen's own work)
ENG = "human:e.mueller"
VIEWS = ["engineering", "manufacturing@A", "manufacturing@B"]
TEAMS = {"engineering": "group:design-x", "manufacturing@A": "team:plant-a", "manufacturing@B": "team:plant-b"}
CONTROL = {"programs": ["program:X"], "teams": TEAMS, "coordinator": "team:change-office"}
EBOM_B = "A-10:engineering:B"
PLANTS = {"A": ("human:j.ortiz", "human:m.ali", dict(PLANT_RULES, **{"P-200": "K-1"})),
          "B": ("human:b.kumar", "human:b.weber",
                {pn: "@station:B-1" for pn in ("H-100", "P-100", "P-200", "F-8", "S-3", "S-7")})}


def organisation(d):
    for p in BOARD + (CM, DA2, "human:b.kumar", "human:b.weber"):
        d.add_principal(p, "human", org="org:acme", us_person=True)
    d.define_role("ChangeBoard@X", [["change_board", "program:X"]])
    d.define_role("ConfigMgmt@X", [["configuration_management", "program:X"]])
    d.define_role("PlantPlanner@B", [["planner", "plant:B"]])
    d.define_role("PlantMfgAuthority@B", [["manufacturing_authority", "plant:B"]])
    for p in BOARD:
        d.assign_role(p, "ChangeBoard@X")
    d.assign_role(CM, "ConfigMgmt@X")
    d.assign_role(DA2, "DesignAuthority@X")
    d.assign_role("human:b.kumar", "PlantPlanner@B")
    d.assign_role("human:b.weber", "PlantMfgAuthority@B")
    d.add_group("team:plant-a", ["human:j.ortiz", "human:k.lee"])
    d.add_group("team:plant-b", ["human:b.kumar"])
    d.add_group("team:quality", ["human:q.nguyen"])
    d.add_group("team:change-office", [CM])
    d.add_principal(CH.DRIVER, "service", org="org:acme")
    d.add_relation(CH.DRIVER, "change_driver", "program:X")


class ChangeTestCase(SoRTestCase):
    def setUp(self):
        super().setUp()
        self.k.update_directory(organisation)
        self.driver = ChangeDriver(self.k)
        self.queue = WorkQueue(self.k)
        self.t0 = self.clock.t
        self.create_p200()
        self.ok(ENG, [("release", {"definition": "P-200"})], ["human:r.chen"])

    # ------------------------------------------------------------------ helpers
    def configure(self, ops=None):
        ops = ops or [{"op": "add_process", "process": CH.CM_BASIC},
                      {"op": "set_change_control", "config": CONTROL}]
        _, out = self.full("human:admin1", [("schema_change", {"ops": ops})], "human:admin2")
        self.assertEqual(out["status"], "Committed", out)

    def day(self, n):
        self.clock.t = self.t0 + n * DAY

    def run_cs(self, principal, intents, approvers=(), change=None, erp=False, dissent=()):
        k = self.k
        cs = k.open_change_set(principal, "test", change=change)
        for name, params in intents:
            k.apply_intent(cs, principal, name, params)
        dr = k.dry_run(cs, principal)
        self.assertEqual(dr["state"], "Proposed", dr["findings"] or dr["authorization"])
        k.submit(cs, principal)
        for a in approvers:
            k.approve(cs, a)
        for a in dissent:
            k.approve(cs, a, meaning="dissent")
        if erp:
            k.confirm_external(cs, "ERP")
        return cs, k.commit(cs, principal)

    def ok(self, principal, intents, approvers=(), **kw):
        cs, out = self.run_cs(principal, intents, approvers, **kw)
        self.assertEqual(out["status"], "Committed", out)
        return cs

    def findings(self, principal, intents, change=None):
        """Draft and dry-run; return the rules of the findings (drafting is always allowed)."""
        cs = self.k.open_change_set(principal, "test", change=change)
        for name, params in intents:
            self.k.apply_intent(cs, principal, name, params)
        dr = self.k.dry_run(cs, principal)
        return {f["rule"] for f in dr["findings"]}, dr

    def advance(self, transition, number="ECN-201", principal=ENG, approvers=(), **kw):
        return self.ok(principal, [("advance_change", {"change": number, "transition": transition})], approvers,
                       change=number, **kw)

    def new_change(self, number="ECN-201", lines=None):
        lines = lines if lines is not None else [{"item": "A-10", "action": "supersede", "subject": "P-100",
                                                  "replacement": "P-200", "views": VIEWS,
                                                  "eff_date_from": "2027-07-01"}]
        self.ok(ENG, [("create_change", {"number": number, "title": "P-200 replaces P-100 in A-10",
                                         "reason": "P-100 cracks in the fatigue test", "program": "program:X",
                                         "process": "cm-basic", "coordinator": "team:change-office"})]
                + [("add_change_line", dict(line, change=number)) for line in lines])

    def to_decision(self, number="ECN-201"):
        self.advance("submit", number)
        self.ok(ENG, [("record_change_evidence", {"change": number, "kind": "impact_analysis",
                                                  "text": "where used: A-10 only; built in plants A and B"})],
                ["human:r.chen"])
        self.ok(CM, [("set_attributes", {"entity": number,
                                         "assertions": {"classification": "major", "track": "full"}})])
        self.advance("propose", number)

    def to_implementation(self, number="ECN-201", lines=None):
        self.new_change(number, lines)
        self.to_decision(number)
        return self.advance("approve", number, CM, BOARD[:2], dissent=BOARD[2:])

    def engineering(self, number="ECN-201"):
        self.ok(ENG, [("supersede_part", {"old": "P-100", "new": "P-200", "parents": ["A-10"],
                                          "eff_date_from": "2027-07-01", "interchangeability": "TWO_WAY"})],
                ["human:r.chen"], change=number)
        return self.ok(ENG, [("release", {"definition": "A-10"})], ["human:r.chen"], change=number)

    def plant(self, plant, number="ECN-201", ebom=EBOM_B):
        planner, authority, rules = PLANTS[plant]
        self.ok(planner, [("derive_mbom", {"root": "A-10", "plant": plant, "ebom_release": ebom, "rules": rules})],
                [authority], change=number)
        return self.ok(planner, [("release", {"definition": "A-10", "view": f"manufacturing@{plant}",
                                              "accountable_to": ebom})], [authority], change=number, erp=True)

    def not_applicable(self, view="manufacturing@B", number="ECN-201"):
        line = self.line(number)
        return self.ok("human:b.kumar", [("record_change_evidence", {
            "change": number, "kind": "not_applicable", "line": line, "view": view,
            "text": "plant B builds A-10 only until 2027-06; no units after the effective date"})], ["human:b.weber"])

    def line(self, number="ECN-201", item="A-10"):
        v = self.k.view()
        cid = CH.find_change(v, number)
        return next(e for e, p in CH.lines_of(v, cid) if p["item"] == self.eid(item))

    def status(self, principal="human:r.chen", number="ECN-201", **kw):
        return CH.change_status(self.k, principal, number, **kw)

    def views(self, s, item="A-10"):
        return {v: e["status"] for ln in s["lines"] if ln["item"] == item for v, e in ln["views"].items()}

    def guard(self, s, transition, guard):
        n = next(n for n in s["next"] if n["transition"] == transition)
        return next(g for g in n["guards"] if g["guard"] == guard)

    def work(self, number="ECN-201", **match):
        cid = CH.find_change(self.k.view(), number)
        return [w for w in self.queue.items() if w["change_id"] == cid and all(w[k] == v for k, v in match.items())]


class ChangeProcessTest(ChangeTestCase):
    # ------------------------------------------------------------------ change.authorized (docs/15 §3.3)
    def test_commit_to_released_item_needs_an_implementing_change(self):
        k = self.k
        # Approved before change control is switched on, committed after: the check runs at commit.
        early = self.draft(ENG, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})])
        self.propose(ENG, early)
        k.approve(early, "human:r.chen")
        self.configure()
        out = k.commit(early, ENG)
        self.assertEqual(out["status"], "Rejected")
        self.assertEqual({f["rule"] for f in out["findings"]}, {"change.authorized"})
        # Drafting stays free; without a change the dry run says why, so it cannot even go for approval.
        rules, dr = self.findings(ENG, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})])
        self.assertEqual((rules, dr["state"]), ({"change.authorized"}, "Draft"))
        self.assertIn("H-100 (engineering) is released", dr["findings"][0]["message"])
        # New items are free until their first release; the first release itself needs no change.
        self.ok(ENG, [("create_part", {"type": "MechanicalPart", "part_number": "P-210", "program": "program:X",
                                       "assertions": {"name": "Spacer", "mass": {"value": 0.01, "unit": "kg"}}}),
                      ("set_attributes", {"entity": "P-210", "assertions": {"thickness_mm": 2.0}})], ["human:r.chen"])
        self.ok(ENG, [("release", {"definition": "P-210"})], ["human:r.chen"])
        # Bound to a change that is not yet approved: refused.
        self.new_change(lines=[{"item": "A-10", "action": "revise", "views": ["engineering"]}])
        rules, dr = self.findings(ENG, [("add_usage", {"parent": "A-10", "child": "P-210", "qty": 2, "slot": "60"})],
                                  change="ECN-201")
        self.assertEqual(rules, {"change.authorized"})
        self.assertIn("is in stage draft", dr["findings"][0]["message"])
        self.to_decision()
        rules, dr = self.findings(ENG, [("advance_change", {"change": "ECN-201", "transition": "approve"}),
                                        ("add_usage", {"parent": "A-10", "child": "P-210", "qty": 2, "slot": "60"})],
                                  change="ECN-201")
        self.assertIn("change.authorized", rules)               # the disposition and the work are two commits
        self.advance("approve", principal=CM, approvers=BOARD[:2])
        # Approved, but only for A-10 in engineering: H-100 and plant A's MBOM are outside its lines.
        rules, dr = self.findings(ENG, [("set_attributes", {"entity": "H-100", "assertions": {"thickness_mm": 9.0}})],
                                  change="ECN-201")
        self.assertIn("H-100 (engineering) is not within the lines of ECN-201", dr["findings"][0]["message"])
        rules, dr = self.findings("human:j.ortiz", [("derive_mbom", {
            "root": "A-10", "plant": "A", "ebom_release": "A-10:engineering:A", "rules": PLANT_RULES})], change="ECN-201")
        self.assertEqual(rules, {"change.authorized"})
        self.assertIn("A-10 (manufacturing@A) is not within the lines", dr["findings"][0]["message"])
        # Within the line: the edit and the release commit, with the design authority's approval as before.
        self.ok(ENG, [("add_usage", {"parent": "A-10", "child": "P-210", "qty": 2, "slot": "60"})], ["human:r.chen"],
                change="ECN-201")
        cs = self.ok(ENG, [("release", {"definition": "A-10"})], ["human:r.chen"], change="ECN-201")
        self.assertEqual(self.views(self.status()), {"engineering": "implemented"})
        self.assertEqual(self.status()["lines"][0]["views"]["engineering"]["change_set"], cs)
        # The design authority's approval alone was never enough: change control is a separate invariant.
        self.assertTrue(k.verify_history()["ok"])

    # ------------------------------------------------------------------ the stage model (docs/15 §3.2)
    def test_transitions_are_explicit_and_guarded(self):
        k = self.k
        self.configure()
        self.ok(ENG, [("create_change", {"number": "ECN-301", "title": "Thicker housing", "program": "program:X",
                                         "process": "cm-basic", "coordinator": "team:change-office"})])
        self.assertEqual(self.status(number="ECN-301")["process"], "cm-basic@1.0")      # pinned at creation
        rules, _ = self.findings(ENG, [("create_change", {"number": "ECN-302", "title": "t", "reason": "r",
                                                          "program": "program:X", "process": "cm-basic"}),
                                       ("add_change_line", {"change": "ECN-302", "item": "H-100", "action": "revise"}),
                                       ("advance_change", {"change": "ECN-302", "transition": "submit"})])
        self.assertEqual(rules, {"change.one_step"})               # each step is its own commit
        # Guards name what is missing; nothing moves by itself.
        rules, dr = self.findings(ENG, [("advance_change", {"change": "ECN-301", "transition": "submit"})])
        self.assertEqual(rules, {"guard:fields", "guard:lines"})
        self.assertIn("reason is not set", " ".join(f["message"] for f in dr["findings"]))
        # The stage is written only by a transition: not by set_attributes, not by a revert.
        rules, _ = self.findings(ENG, [("set_attributes", {"entity": "ECN-301", "assertions": {"stage": "implementation"}})])
        self.assertEqual(rules, {"change.stage_by_transition"})
        cs = k.open_change_set(ENG, "skip ahead")
        with self.assertRaises(Rejected) as ctx:
            k.apply_intent(cs, ENG, "advance_change", {"change": "ECN-301", "transition": "approve"})
        self.assertIn("is in stage draft; approve starts from decision", ctx.exception.message)
        self.ok(ENG, [("set_attributes", {"entity": "ECN-301", "assertions": {"reason": "fatigue margin"}}),
                      ("add_change_line", {"change": "ECN-301", "item": "H-100", "action": "revise"})])
        self.advance("submit", "ECN-301")
        # Classification is set by configuration management, and the track must fit it.
        rules, _ = self.findings(ENG, [("set_attributes", {"entity": "ECN-301", "assertions": {"classification": "minor"}})])
        self.assertEqual(rules, {"change.classify_role"})
        self.ok(CM, [("set_attributes", {"entity": "ECN-301", "assertions": {"classification": "major", "track": "fast"}})])
        rules, dr = self.findings(ENG, [("advance_change", {"change": "ECN-301", "transition": "propose"})])
        self.assertEqual(rules, {"guard:evidence", "guard:track_allowed"})
        self.ok(CM, [("set_attributes", {"entity": "ECN-301", "assertions": {"track": "full"}})])
        self.ok(ENG, [("record_change_evidence", {"change": "ECN-301", "kind": "impact_analysis",
                                                  "text": "H-100 only"})], ["human:r.chen"])
        self.advance("propose", "ECN-301")
        # The disposition: two board approvals; a dissent is recorded and does not count.
        cs = k.open_change_set(CM, "board decision", change="ECN-301")
        k.apply_intent(cs, CM, "advance_change", {"change": "ECN-301", "transition": "approve"})
        dr = self.propose(CM, cs)
        self.assertEqual([(o["qualification"], o["quorum"]) for o in dr["obligations"]],
                         [(["change_board", "program:X"], 2)])
        self.assertEqual(dr["risk_tier"], "T2")
        with self.assertRaises(Denied):
            k.approve(cs, CH.DRIVER)                                  # services and agents never approve
        k.approve(cs, BOARD[0])
        with self.assertRaises(InvalidRequest):
            k.approve(cs, BOARD[1], meaning="reject")                 # meanings are approval or dissent
        k.approve(cs, BOARD[2], meaning="dissent")
        out = k.commit(cs, CM)
        self.assertEqual((out["status"], out["message"]), ("Rejected", "obligations unsatisfied"))
        k.approve(cs, BOARD[1])
        self.assertEqual(k.commit(cs, CM)["status"], "Committed")
        rules, _ = self.findings("human:r.chen", [("revert", {"change_set": cs})])
        self.assertIn("change.stage_by_transition", rules)
        # Past the decision, the scope is fixed.
        rules, _ = self.findings(CM, [("add_change_line", {"change": "ECN-301", "item": "P-100", "action": "revise"}),
                                      ("set_attributes", {"entity": "ECN-301", "assertions": {"track": "fast"}})])
        self.assertEqual(rules, {"change.scope_frozen"})
        # Each step is its own commit, with its time, signers and meanings.
        s = self.status(number="ECN-301")
        self.assertEqual([(t["by"], t["stage"]) for t in s["transitions"]],
                         [("create", "draft"), ("submit", "analysis"), ("propose", "decision"),
                          ("approve", "implementation")])
        self.assertEqual(s["transitions"][-1]["signatures"],
                         [[BOARD[0], "approval"], [BOARD[2], "dissent"], [BOARD[1], "approval"]])
        self.assertEqual(k.blame("ECN-301", "stage")["cited"], "transition:approve")
        self.assertEqual(k.blame("ECN-301", "classification")["chain"], [CM])            # who classified
        # The driver may advance changes, nothing else.
        with self.assertRaises(Denied):
            self.draft(CH.DRIVER, [("set_attributes", {"entity": "ECN-301", "assertions": {"title": "x"}})])
        self.assertTrue(k.verify_history()["ok"])

    # ------------------------------------------------------------------ lines and the join (docs/15 §3.4)
    def test_join_is_computed_from_releases_under_the_change(self):
        k = self.k
        self.do_mbom()                                      # plant A already has an MBOM release from before
        self.configure()
        self.to_implementation()
        self.assertEqual(self.views(self.status()), {v: "pending" for v in VIEWS})   # earlier releases do not count
        eng = self.engineering()
        plant_a = self.plant("A")
        s = self.status()
        self.assertEqual(self.views(s), {"engineering": "implemented", "manufacturing@A": "implemented",
                                         "manufacturing@B": "pending"})
        self.assertEqual(s["lines"][0]["views"]["manufacturing@A"]["release"], "A-10:manufacturing@A:B")
        self.assertEqual(s["lines"][0]["views"]["engineering"]["change_set"], eng)
        rules, dr = self.findings(ENG, [("advance_change", {"change": "ECN-201", "transition": "implemented"})])
        self.assertEqual(rules, {"guard:lines_implemented"})
        self.assertIn("A-10 not released in manufacturing@B under ECN-201", dr["findings"][0]["message"])
        # Ticking the task off does not satisfy the join: only data in the record under this change does.
        self.driver.resync()
        item = self.work(item_key=f"impl|{self.line()}|manufacturing@B")[0]
        self.queue.complete(item["id"], "human:b.kumar", note="done by phone")
        self.assertEqual(self.guard(self.status(), "implemented", "lines_implemented")["status"], "unsatisfied")
        # Plant B's owner marks the view not applicable; its manufacturing authority signs.
        self.not_applicable()
        s = self.status()
        self.assertEqual(self.views(s)["manufacturing@B"], "not_applicable")
        self.assertEqual(self.guard(s, "implemented", "lines_implemented")["status"], "satisfied")
        out = self.driver.resync()[CH.find_change(k.view(), "ECN-201")]
        self.assertEqual((out["proposal"]["transition"], out["proposal"]["status"]), ("implemented", "Committed"))
        self.assertEqual(self.status()["stage"], "verification")
        self.assertEqual(self.status()["lines"][0]["views"]["manufacturing@A"]["change_set"], plant_a)
        self.assertTrue(k.verify_history()["ok"])

    def test_evidence_edit_makes_board_approval_stale(self):
        k = self.k
        self.configure()
        self.new_change()
        self.to_decision()
        cid = CH.find_change(k.view(), "ECN-201")
        first = self.driver.resync()[cid]["proposal"]            # the driver drafts the disposition, never signs it
        self.assertEqual(first["status"], "UnderReview")
        cs1 = first["change_set"]
        self.assertEqual(self.status()["next"][0]["pending_change_set"], cs1)
        for member in BOARD[:2]:
            k.approve(cs1, member)
        # The impact analysis changes after the board signed: their approvals bound the old version.
        evidence = self.status()["evidence"][0]["evidence"]
        self.ok(ENG, [("set_attributes", {"entity": evidence, "assertions": {
            "text": "where used: A-10 and A-20; built in plants A and B"}})], ["human:r.chen"])
        again = self.driver.resync()[cid]["proposal"]
        self.assertEqual(k._load_cs(cs1)["state"], "Abandoned")    # the commit attempt was Stale: redrafted
        cs2 = again["change_set"]
        self.assertNotEqual(cs1, cs2)
        self.assertEqual(self.status()["stage"], "decision")
        for member in BOARD[:2]:
            k.approve(cs2, member)
        done = self.driver.resync()[cid]["proposal"]
        self.assertEqual((done["change_set"], done["status"]), (cs2, "Committed"))
        s = self.status()
        self.assertEqual((s["stage"], s["transitions"][-1]["change_set"]), ("implementation", cs2))
        self.assertEqual(s["transitions"][-1]["chain"], [CH.DRIVER])
        self.assertTrue(k.verify_history()["ok"])

    # ------------------------------------------------------------------ the driver (docs/15 §3.6)
    def test_driver_reconciles_work_and_tolerates_missed_events(self):
        k = self.k
        self.configure()
        self.to_implementation()
        # Every event so far is missed: the event path sees nothing, the periodic resync recovers.
        k.meta_set(ChangeDriver.CURSOR, str(k.db.execute("SELECT MAX(id) FROM outbox").fetchone()[0]))
        self.assertEqual(self.driver.on_events(), {})
        self.assertEqual(self.work(), [])
        self.driver.resync()
        items = self.work(state="open")
        self.assertEqual(sorted((i["team"], i["kind"]) for i in items),
                         [("group:design-x", "change"), ("team:plant-a", "change"), ("team:plant-b", "change")])
        entered = k.db.execute("SELECT MAX(at) FROM commits").fetchone()[0]
        self.assertTrue(all(i["due"] == entered + 30 * DAY for i in items))
        self.driver.resync()
        ChangeDriver(k).resync()                              # a restarted driver: still no duplicates
        self.assertEqual(len(self.work()), 3)
        # Events drive it from here: releases close items with their result, a waived view cancels its item.
        rel = self.engineering()
        self.driver.on_events()
        eng = self.work(team="group:design-x")[0]
        self.assertEqual((eng["state"], eng["result"]), ("done", rel))
        self.not_applicable()
        self.driver.on_events()
        b = self.work(team="team:plant-b")[0]
        self.assertEqual(b["state"], "cancelled")
        self.assertTrue(b["note"].startswith("not applicable: plant B builds"))
        self.plant("A")
        out = self.driver.on_events()
        self.assertEqual(next(iter(out.values()))["proposal"]["status"], "Committed")   # implemented
        self.assertEqual(self.status()["stage"], "verification")
        self.driver.on_events()
        verify = self.work(state="open")
        self.assertEqual([(i["team"], i["subject"]) for i in verify], [("team:quality", self.eid("A-10"))])
        self.assertTrue(verify[0]["task"].startswith("ECN-201: record verification evidence with result pass"))

    def test_overdue_escalates_without_moving_authority(self):
        k = self.k
        self.configure()
        self.to_implementation()
        self.driver.resync()
        self.engineering()
        self.plant("A")
        self.driver.on_events()
        directory = canon(k.directory().to_json())
        self.day(31)                                               # implementation is due in 30 days
        self.driver.resync()
        s = self.status()
        self.assertTrue(s["overdue"])
        b = next(e for e in s["lines"][0]["views"].values() if e["status"] == "pending")["work"]
        self.assertTrue(b["overdue"])
        esc = self.work(kind="escalation", state="open")
        self.assertEqual([e["team"] for e in esc], ["team:change-office"])
        self.assertIn("overdue since", esc[0]["task"])
        self.assertIn("team:plant-b", esc[0]["task"])
        self.assertIn("OVERDUE", CH.render_status(s))
        # Escalation is more work for the coordinator, not authority: plant B's release still needs plant B.
        self.assertEqual(canon(k.directory().to_json()), directory)
        planner, authority, rules = PLANTS["B"]
        cs = k.open_change_set(planner, "plant B", change="ECN-201")
        k.apply_intent(cs, planner, "derive_mbom", {"root": "A-10", "plant": "B", "ebom_release": EBOM_B, "rules": rules})
        dr = self.propose(planner, cs)
        self.assertEqual([o["qualification"] for o in dr["obligations"]], [["manufacturing_authority", "plant:B"]])
        with self.assertRaises(Denied):
            k.approve(cs, CM)
        k.approve(cs, authority)
        self.assertEqual(k.commit(cs, planner)["status"], "Committed")
        self.ok(planner, [("release", {"definition": "A-10", "view": "manufacturing@B", "accountable_to": EBOM_B})],
                [authority], change="ECN-201", erp=True)
        self.driver.on_events()
        self.assertEqual([(e["state"], e["note"]) for e in self.work(kind="escalation")],
                         [("done", "resolved: the overdue work is no longer open")])
        self.assertEqual(self.status()["stage"], "verification")

    # ------------------------------------------------------------------ status read model (docs/15 §3.5)
    def test_change_status_is_mediated(self):
        k = self.k
        self.configure()
        self.new_change(lines=[{"item": "A-10", "action": "revise", "views": ["engineering"]}])
        # The ITAR sensor needs a line too; a non-US engineer cannot even name it.
        with self.assertRaises(Rejected):
            self.draft(ENG, [("add_change_line", {"change": "ECN-201", "item": "S-7", "action": "revise"})])
        self.ok("human:r.chen", [("add_change_line", {"change": "ECN-201", "item": "S-7", "action": "revise"})])
        self.to_decision()
        self.advance("approve", principal=CM, approvers=BOARD[:2])
        self.ok(ENG, [("add_usage", {"parent": "A-10", "child": "P-200", "qty": 1, "slot": "60"})], ["human:r.chen"],
                change="ECN-201")
        self.ok(ENG, [("release", {"definition": "A-10"})], ["human:r.chen"], change="ECN-201")
        self.driver.resync()
        full = self.status("human:r.chen")
        self.assertEqual([ln["item"] for ln in full["lines"]], ["A-10", "S-7"])
        self.assertEqual(self.guard(full, "implemented", "lines_implemented")["reasons"],
                         ["S-7 not released in engineering under ECN-201"])
        # A reader without ITAR clearance sees the change, but not the S-7 line, its work or its reasons.
        for reader in (ENG, None):
            if reader is None:
                s = Server(k, DESIGN, self.design_token()).call("change_status", {"change": "ECN-201"})
            else:
                s = self.status(reader)
            self.assertEqual([ln["item"] for ln in s["lines"]], ["A-10"])
            self.assertEqual(self.guard(s, "implemented", "lines_implemented"),
                             {"guard": "lines_implemented", "status": "unsatisfied",
                              "reasons": ["not satisfied (details restricted)"]})
            self.assertNotIn("S-7", json.dumps(s))
            self.assertEqual(s["work"], [])            # the only open item is the S-7 release
        self.assertEqual([w["subject"] for w in full["work"]], [self.eid("S-7")])   # A-10 was released first
        # The same mediation applies to dry-run findings.
        _, dr = self.findings(ENG, [("advance_change", {"change": "ECN-201", "transition": "implemented"})])
        self.assertEqual([f["message"] for f in dr["findings"]], ["implemented: not satisfied (details restricted)"])
        # A supplier outside the program cannot find the change at all.
        with self.assertRaises(Exception) as ctx:
            self.status("human:s.novak")
        self.assertEqual(type(ctx.exception).__name__, "NotFound")
        # Reproducible at a csn: before the release, A-10 was pending.
        before = self.status("human:r.chen", csn=k.head() - 1)
        self.assertEqual(self.views(before), {"engineering": "pending"})

    # ------------------------------------------------------------------ closure (docs/15 §3.8)
    def test_closed_change_record_verifies(self):
        k = self.k
        self.configure()
        self.to_implementation()
        cid = CH.find_change(k.view(), "ECN-201")
        self.engineering()
        self.plant("A")
        self.plant("B")
        self.assertEqual(self.driver.on_events()[cid]["proposal"]["status"], "Committed")
        self.driver.on_events()
        self.ok("human:q.nguyen", [("record_change_evidence", {
            "change": "ECN-201", "kind": "verification", "line": self.line(), "result": "pass",
            "text": "first article inspected in plants A and B"})], ["human:r.chen"])
        proposal = self.driver.on_events()[cid]["proposal"]
        self.assertEqual(proposal["status"], "UnderReview")
        k.approve(proposal["change_set"], CM)
        self.assertEqual(self.driver.resync()[cid]["proposal"]["status"], "Committed")
        s = self.status()
        self.assertEqual(s["stage"], "closed")
        row = k.db.execute("SELECT csn, manifest, hash FROM change_records WHERE change_id=?", (cid,)).fetchone()
        self.assertEqual(s["record"], {"csn": row[0], "hash": row[2]})
        manifest = json.loads(row[1])
        record = manifest["record"]
        self.assertEqual([t["by"] for t in record["transitions"]],
                         ["create", "submit", "propose", "approve", "implemented", "close"])
        self.assertEqual({v: e["release"] for v, e in record["lines"][0]["views"].items()},
                         {"engineering": "A-10:engineering:B", "manufacturing@A": "A-10:manufacturing@A:A",
                          "manufacturing@B": "A-10:manufacturing@B:A"})
        self.assertEqual(sorted(e["kind"] for e in record["evidence"]), ["impact_analysis", "verification"])
        self.assertIn([BOARD[2], "dissent"], record["transitions"][3]["signatures"])
        self.assertEqual({w["state"] for w in manifest["work"]}, {"done"})
        self.assertTrue(k.verify_history()["ok"], k.verify_history()["problems"])
        # Closed is final.
        rules, _ = self.findings("human:q.nguyen", [("record_change_evidence", {
            "change": "ECN-201", "kind": "verification", "line": self.line(), "result": "fail"})])
        self.assertEqual(rules, {"change.scope_frozen"})
        cs = k.open_change_set(CM, "reopen")
        with self.assertRaises(Rejected):
            k.apply_intent(cs, CM, "advance_change", {"change": "ECN-201", "transition": "cancel"})
        # The binding to the change is read from the commit receipt, not from the mutable change-set row.
        rel_cs = s["lines"][0]["views"]["manufacturing@B"]["change_set"]
        data = json.loads(k.db.execute("SELECT data FROM change_sets WHERE id=?", (rel_cs,)).fetchone()[0])
        k.db.execute("UPDATE change_sets SET data=? WHERE id=?", (canon(dict(data, change=None)), rel_cs))
        self.assertEqual(self.views(self.status())["manufacturing@B"], "implemented")
        self.assertTrue(k.verify_history()["ok"])
        # Tampering with the signatures behind the record, or with the record itself, is detected.
        k.db.execute("UPDATE approvals SET meaning='approval' WHERE meaning='dissent'")
        self.assertIn("change record differs from the record at its csn",
                      [p["problem"] for p in k.verify_history()["problems"]])
        k.db.execute("UPDATE approvals SET meaning='dissent' WHERE approver=?", (BOARD[2],))
        self.assertTrue(k.verify_history()["ok"])
        guard = "t_change_records_guard" if k.db.name == "postgres" else "t_change_records_upd"
        k.db.drop_trigger(guard, "change_records")
        forged = dict(manifest, work=[])
        k.db.execute("UPDATE change_records SET manifest=?, hash=? WHERE change_id=?",
                     (canon(forged), CH.h(forged), cid))
        self.assertEqual([p["problem"] for p in k.verify_history()["problems"]],
                         ["change records do not match their commit's anchor"])
        if k.db.name != "postgres":
            k.db.drop_trigger("t_change_records_del", "change_records")
        k.db.execute("DELETE FROM change_records WHERE change_id=?", (cid,))
        self.assertEqual([p["problem"] for p in k.verify_history()["problems"]],
                         ["change records do not match their commit's anchor"])

    # ------------------------------------------------------------------ versions (docs/15 §3.2)
    def test_stage_model_version_is_pinned_and_migration_is_governed(self):
        k = self.k
        self.configure()
        bad = copy.deepcopy(CH.CM_BASIC)
        bad["version"] = "9.0"
        bad["transitions"]["close"]["guards"] = [{"expression": "lines.all(l -> l.verified)"}]
        reserved = copy.deepcopy(CH.CM_BASIC)
        reserved["version"] = "9.1"
        reserved["transitions"]["create"] = reserved["transitions"].pop("approve")
        reserved["stages"]["decision"]["forward"] = "create"
        for proc, message in ((bad, "closed vocabulary"), (CH.CM_BASIC, "versions are immutable"),
                              (reserved, "reserved for the change intents")):
            cs = k.open_change_set("human:admin1", "register process")
            with self.assertRaises(Rejected) as ctx:
                k.apply_intent(cs, "human:admin1", "schema_change", {"ops": [{"op": "add_process", "process": proc}]})
            self.assertIn(message, ctx.exception.message)
        self.new_change("ECN-401", lines=[{"item": "H-100", "action": "revise"}])
        # Version 1.1 adds an effectiveness review: verified, then at least 30 days, then close.
        v11 = copy.deepcopy(CH.CM_BASIC)
        v11["version"] = "1.1"
        v11["evidence"]["effectiveness_review"] = {"by": ["quality", "{program}"],
                                                   "approval": ["design_authority", "{program}"], "team": "team:quality"}
        v11["stages"]["verification"]["forward"] = "verified"
        v11["stages"]["effectiveness"] = {"forward": "close", "due": "P60D"}
        v11["transitions"]["verified"] = {"from": ["verification"], "to": "effectiveness", "driver": "commit",
                                          "guards": v11["transitions"]["close"]["guards"]}
        v11["transitions"]["close"]["from"] = ["effectiveness"]
        v11["transitions"]["close"]["guards"] = [{"elapsed": {"days": 30}},
                                                 {"evidence": {"kind": "effectiveness_review"}}]
        v11["transitions"]["cancel"]["from"].append("effectiveness")
        self.configure([{"op": "add_process", "process": v11}])
        self.new_change("ECN-402", lines=[{"item": "P-100", "action": "revise"}])
        self.assertEqual(self.status(number="ECN-401")["process"], "cm-basic@1.0")      # running: stays pinned
        self.assertEqual(self.status(number="ECN-402")["process"], "cm-basic@1.1")      # new: latest version
        # Moving a running change is a governed intent: an admin approves; a missing stage needs a map.
        rules, _ = self.findings(CM, [("set_attributes", {"entity": "ECN-401", "assertions": {"process": "cm-basic@1.1"}})])
        self.assertEqual(rules, {"change.stage_by_transition"})
        cs = k.open_change_set(CM, "migrate")
        with self.assertRaises(Rejected) as ctx:                      # a migration never moves a change forward
            k.apply_intent(cs, CM, "migrate_change", {"change": "ECN-401", "to_process": "cm-basic@1.1",
                                                      "stage_map": {"draft": "implementation"}})
        self.assertIn("keeps its name", ctx.exception.message)
        cs, out = self.run_cs(CM, [("migrate_change", {"change": "ECN-401", "to_process": "cm-basic@1.1"})])
        self.assertEqual((out["status"], out["unmet"][0]["qualification"]), ("Rejected", ["admin", "platform"]))
        k.approve(cs, "human:admin1")
        self.assertEqual(k.commit(cs, CM)["status"], "Committed")
        s = self.status(number="ECN-401")
        self.assertEqual((s["process"], s["stage"]), ("cm-basic@1.1", "draft"))
        self.assertEqual(k.blame("ECN-401", "process")["cited"], "migrate:cm-basic@1.0->cm-basic@1.1")
        self.assertTrue(k.verify_history()["ok"])


    # ------------------------------------------------------------------ regressions found by the code review
    def test_author_cannot_sign_or_classify_own_change(self):
        k = self.k
        self.configure()

        def every_hat(d):
            d.assign_role(ENG, "ChangeBoard@X")
            d.assign_role(ENG, "ConfigMgmt@X")
        k.update_directory(every_hat)
        self.new_change()
        self.advance("submit")
        self.ok(ENG, [("record_change_evidence", {"change": "ECN-201", "kind": "impact_analysis", "text": "A-10"})],
                ["human:r.chen"])
        rules, dr = self.findings(ENG, [("set_attributes", {"entity": "ECN-201",
                                                            "assertions": {"classification": "minor", "track": "fast"}})])
        self.assertEqual(rules, {"change.classify_role"})
        self.assertIn("the author of ECN-201 does not classify it", dr["findings"][0]["message"])
        self.ok(CM, [("set_attributes", {"entity": "ECN-201", "assertions": {"classification": "major", "track": "full"}})])
        self.advance("propose")
        cid = CH.find_change(k.view(), "ECN-201")
        cs = self.driver.resync()[cid]["proposal"]["change_set"]      # the driver's chain does not name the author
        with self.assertRaises(Denied):
            k.approve(cs, ENG)
        k.approve(cs, BOARD[0])
        self.assertEqual(k._load_cs(cs)["state"], "UnderReview")
        k.approve(cs, BOARD[1])
        self.assertEqual(self.driver.resync()[cid]["proposal"]["status"], "Committed")

    def test_change_scope_holds_program_and_evidence_roles(self):
        k = self.k
        self.configure()
        k.update_directory(lambda d: d.add_relation(ENG, "member", "program:Y"))
        self.new_change(lines=[{"item": "A-10", "action": "revise", "views": ["engineering"]}])
        # A change covers one program, fixed at creation: its approvals come from that program's roles.
        rules, dr = self.findings(ENG, [("set_attributes", {"entity": "ECN-201", "assertions": {"program": "program:Y"}})])
        self.assertEqual(rules, {"change.scope"})
        self.assertIn("fixed at creation", dr["findings"][0]["message"])
        rules, dr = self.findings(ENG, [("add_change_line", {"change": "ECN-201", "item": "F-8", "action": "revise"})])
        self.assertEqual(rules, {"change.scope"})
        self.assertIn("F-8 belongs to program:LIB", dr["findings"][0]["message"])
        self.to_decision()
        self.advance("approve", principal=CM, approvers=BOARD[:2])
        self.ok(ENG, [("add_usage", {"parent": "A-10", "child": "P-200", "qty": 1, "slot": "60"})], ["human:r.chen"],
                change="ECN-201")
        self.ok(ENG, [("release", {"definition": "A-10"})], ["human:r.chen"], change="ECN-201")
        self.driver.resync()
        self.assertEqual(self.status()["stage"], "verification")
        self.ok("human:q.nguyen", [("record_change_evidence", {"change": "ECN-201", "kind": "verification",
                                                               "line": self.line(), "result": "fail"})], ["human:r.chen"])
        # Editing evidence needs the role that records it: an engineer cannot turn a fail into a pass.
        evidence = next(e["evidence"] for e in self.status()["evidence"] if e["kind"] == "verification")
        rules, _ = self.findings(ENG, [("set_attributes", {"entity": evidence, "assertions": {"result": "pass"}})])
        self.assertEqual(rules, {"change.evidence_role"})
        self.assertEqual(self.guard(self.status(), "close", "evidence")["status"], "unsatisfied")

    def test_driver_isolates_failures_and_keeps_hidden_details_out_of_tasks(self):
        k = self.k
        self.configure()
        self.new_change(lines=[{"item": "A-10", "action": "revise", "views": ["engineering"]}])
        self.ok("human:r.chen", [("add_change_line", {"change": "ECN-201", "item": "S-7", "action": "revise"})])
        self.ok("human:r.chen", [("create_change", {"number": "ECN-202", "title": "Sensor connector", "reason": "EMC",
                                                    "program": "program:X", "process": "cm-basic"}),
                                 ("add_change_line", {"change": "ECN-202", "item": "S-7", "action": "revise"})])
        self.new_change("ECN-203", lines=[{"item": "H-100", "action": "revise"}])
        self.to_decision()
        self.to_decision("ECN-203")
        c201, c203 = (CH.find_change(k.view(), n) for n in ("ECN-201", "ECN-203"))
        # The driver loses its relation: drafting fails for one change, the other still gets its work.
        k.update_directory(lambda d: d.remove_relation(CH.DRIVER, "change_driver", "program:X"))
        out = self.driver.resync()
        self.assertEqual(out[c203]["proposal"]["status"], "Denied")
        self.assertEqual([w["item_key"] for w in self.work("ECN-201", state="open")], ["guard|no_conflicts"])
        self.assertEqual([w["item_key"] for w in self.work("ECN-203", state="open")], ["approve|approve"])
        # The coordinator's task names the guard, not the conflict on the hidden S-7 line.
        self.assertNotIn("S-7", self.work("ECN-201", state="open")[0]["task"])
        self.assertNotIn("S-7", json.dumps(self.status(ENG)))
        self.assertEqual(self.guard(self.status("human:r.chen"), "approve", "no_conflicts")["reasons"],
                         ["ECN-202 (stage draft) also changes S-7 in engineering"])
        k.update_directory(lambda d: d.add_relation(CH.DRIVER, "change_driver", "program:X"))
        self.assertEqual(self.driver.resync()[c203]["proposal"]["status"], "UnderReview")

    def test_database_from_before_change_processes_opens(self):
        if self.pg_schema:
            self.skipTest("upgrade of a SQLite file")
        import os
        import sqlite3
        path = os.path.join(self.tmp, "old.db")
        old = sqlite3.connect(path)
        old.executescript("CREATE TABLE work_items(id TEXT PRIMARY KEY, reaction TEXT, version TEXT, subject TEXT, "
                          "part_number TEXT, team TEXT, task TEXT, facets TEXT, csn INTEGER, change_set TEXT, "
                          "state TEXT, claimed_by TEXT, result TEXT, note TEXT, updated REAL);"
                          "INSERT INTO work_items(id, state) VALUES ('work:old', 'open');")
        old.close()
        k2 = Kernel(path, now=self.clock)
        try:
            cols = {r[1] for r in k2.db.execute("PRAGMA table_info(work_items)")}
            self.assertTrue({"change_id", "kind", "item_key", "due"} <= cols)
            self.assertEqual(k2.db.execute("SELECT state FROM work_items WHERE id='work:old'").fetchone()[0], "open")
            self.assertTrue(k2.verify_history()["ok"])
        finally:
            k2.close()


if __name__ == "__main__":
    unittest.main()
