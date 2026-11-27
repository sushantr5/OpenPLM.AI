# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Regression tests for the independent review of docs/11 and docs/12 code (findings R1–R15).

Each test reproduces a confirmed defect from the review and checks that it stays fixed.
"""
import threading
import unittest

from helpers import DESIGN, EBOM_A, PLANNER, PLANT_RULES, SoRTestCase
from sor import enterprise as EN
from sor.errors import Denied, InvalidRequest, NotFound, Rejected
from sor.kernel import Kernel, View
from sor.process import WorkQueue

DA2 = "human:d.lang"          # a second design authority, so r.chen's own changes can be approved


class HardeningTest(SoRTestCase):
    def setUp(self):
        super().setUp()

        def extra(d):
            d.add_principal(DA2, "human", org="org:acme", us_person=True)
            d.assign_role(DA2, "DesignAuthority@X")
            d.add_principal("human:y.member", "human", org="org:acme", us_person=True)
            d.define_role("DesignEngineer@Y", [["member", "program:Y"]])
            d.assign_role("human:y.member", "DesignEngineer@Y")
            d.add_principal("human:p.buyer", "human", org="org:acme", us_person=True)
            d.add_principal("human:p.lead", "human", org="org:acme", us_person=True)
            d.define_role("Procurement@X", [["procurement", "program:X"]])
            d.add_group("team:procurement", ["human:p.buyer", "human:p.lead"])
            d.assign_role("team:procurement", "Procurement@X")
        self.k.update_directory(extra)

    def guard(self, table):
        return f"t_{table}_guard" if self.k.db.name == "postgres" else f"t_{table}_upd"

    def attach(self, principal, entity, content, approver, role="rendition", name="file.pdf"):
        digest = EN.put_blob(self.k, content, "application/pdf", principal=principal)
        _, out = self.full(principal, [("attach_file", {"entity": entity, "content_hash": digest, "format": "pdf",
                                                        "role": role, "name": name})], approver)
        self.assertEqual(out["status"], "Committed", out)
        reps = EN.representations_of(self.k.view(), self.eid(entity))
        return digest, next(r["id"] for r in reps if r["content_hash"] == digest and r["role"] == role)

    def document(self, pn, principal="human:e.mueller", approver="human:r.chen"):
        _, out = self.full(principal, [("create_part", {"type": "Document", "part_number": pn, "program": "program:X",
                                                        "assertions": {"name": pn}})], approver)
        self.assertEqual(out["status"], "Committed", out)

    # R1 ------------------------------------------------------------------------------------------------------
    def test_r1_blob_hash_is_not_a_read_capability(self):
        secret, _ = self.attach("human:r.chen", "S-7", b"itar sensor schematic", DA2)
        self.document("MINE-1")
        with self.assertRaises(Rejected) as known:
            self.draft("human:e.mueller", [("attach_file", {"entity": "MINE-1", "content_hash": secret, "format": "pdf"})])
        with self.assertRaises(Rejected) as unknown:
            self.draft("human:e.mueller", [("attach_file", {"entity": "MINE-1", "content_hash": "f" * 64,
                                                            "format": "pdf"})])
        self.assertEqual(known.exception.message, unknown.exception.message)     # no existence oracle either
        # Re-using content one may legitimately read is fine.
        self.document("SPEC-SENSOR", principal="human:r.chen", approver=DA2)
        cs = self.draft("human:r.chen", [("attach_file", {"entity": "SPEC-SENSOR", "content_hash": secret,
                                                          "format": "pdf"})])
        self.propose("human:r.chen", cs)

    # R2 ------------------------------------------------------------------------------------------------------
    def test_r2_edits_cannot_move_data_out_of_its_authority(self):
        _, rep = self.attach("human:r.chen", "S-7", b"itar file", DA2)
        with self.assertRaises(Rejected):          # files are changed only through their dedicated intents
            self.draft("human:e.mueller", [("set_attributes", {"entity": rep, "assertions": {"of": self.eid("SPEC-BRK-7")}})])
        # A relationship's references are its identity.
        usage = next(u for u in self.k.view().usages_of_parent(self.eid("A-10"), "engineering")
                     if self.k.view().props(u, record=False)["child"] == self.eid("P-100"))
        cs = self.draft("human:r.chen", [("set_attributes", {"entity": usage, "assertions": {"parent": self.eid("S-3")}})])
        self.assertIn("reference.immutable", {f["rule"] for f in self.k.dry_run(cs, "human:r.chen")["findings"]})
        # Moving a part between programs needs authority over both programs.
        with self.assertRaises(Denied):
            self.draft("human:y.member", [("set_attributes", {"entity": "P-100", "assertions": {"program": "program:Y"}})])
        with self.assertRaises(Denied):
            self.draft("human:e.mueller", [("set_attributes", {"entity": "P-100", "assertions": {"program": "program:Y"}})])
        self.k.update_directory(lambda d: d.assign_role("human:r.chen", "DesignEngineer@Y"))
        cs = self.draft("human:r.chen", [("set_attributes", {"entity": "P-100", "assertions": {"program": "program:Y"}})])
        quals = [o["qualification"] for o in self.k.dry_run(cs, "human:r.chen")["obligations"]]
        self.assertIn(["design_authority", "program:X"], quals)
        self.assertTrue(any(q[1] == "program:Y" for q in quals), quals)
        # Removing a control label needs clearance for the labelled prior state; a reader without it cannot
        # even name the item (write-path mediation, docs/16 §6).
        with self.assertRaises(Rejected) as ctx:
            self.draft("human:e.mueller", [("set_attributes", {"entity": "S-7", "assertions": {"labels": []}})])
        self.assertIn("unknown part number S-7", ctx.exception.message)

    # R3 ------------------------------------------------------------------------------------------------------
    def test_r3_labels_added_after_release_still_protect(self):
        k = self.k
        self.attach("human:e.mueller", "H-100", b"%PDF housing drawing", "human:r.chen", name="h.pdf")
        _, out = self.full("human:e.mueller", [("release", {"definition": "H-100"})], "human:r.chen")
        self.assertEqual(out["releases"], ["H-100:engineering:B"])
        old_csn = out["csn"]
        _, out = self.full("human:r.chen", [("set_attributes", {"entity": "H-100", "assertions": {"labels": ["itar"]}})],
                           DA2)
        self.assertEqual(out["status"], "Committed", out)
        with self.assertRaises(Denied):
            EN.export_package(k, "human:r.chen", "H-100", "human:s.novak", "RFQ")
        with self.assertRaises(NotFound):
            k.resolve("human:e.mueller", "H-100", selection="RELEASED")
        with self.assertRaises(NotFound):
            k.get_entity("human:e.mueller", "H-100", csn=old_csn)
        self.assertEqual(EN.disclosures(k), [])

    # R4 ------------------------------------------------------------------------------------------------------
    def test_r4_csv_export_uses_recipient_mediation(self):
        k = self.k
        with self.assertRaises(Denied):
            EN.export_csv(k, "human:r.chen", "S-3", "human:s.novak", "RFQ")          # outside the contract
        with self.assertRaises(Denied):
            EN.export_csv(k, "human:r.chen", "A-10", "human:s.novak", "RFQ")         # itar item, fail-closed
        out = EN.export_csv(k, "human:r.chen", "A-10", "human:s.novak", "RFQ", withhold_controlled=True)
        for pn in ("SH-1", "B-2", "S-3", "S-7"):
            self.assertNotIn(pn, out["csv"])
        for pn in ("H-100", "P-100", "F-8"):
            self.assertIn(pn, out["csv"])
        self.assertEqual({w["part_number"] for w in out["withheld"]}, {"S-3", "S-7"})

    # R5 ------------------------------------------------------------------------------------------------------
    def test_r5_reports_are_mediated(self):
        k = self.k
        trail = EN.report(k, "human:s.novak", "audit_trail", "P-100")
        self.assertEqual({r["value"] for r in trail["rows"] if r["prop"] == "cost"}, {"[redacted]"})
        cs = self.draft("human:r.chen", [("set_attributes", {"entity": "S-7", "assertions": {"name": "Sensor v2"}})],
                        purpose="SECRET: redesign itar S-7")
        self.k.dry_run(cs, "human:r.chen")
        purposes = lambda who: {r["purpose"] for r in EN.report(k, who, "change_status")["rows"]}
        self.assertIn("SECRET: redesign itar S-7", purposes("human:r.chen"))
        self.assertNotIn("SECRET: redesign itar S-7", purposes("human:s.novak"))
        self.assertNotIn("SECRET: redesign itar S-7", purposes("human:e.mueller"))     # non-US: cannot see S-7
        wu = EN.report(k, "human:r.chen", "where_used", "S-7")
        self.assertIn("itar", wu["labels"])
        with self.assertRaises(Denied):
            EN.report(k, "human:r.chen", "where_used", "S-7", recipient="human:s.novak")

    # R6 / R9 -------------------------------------------------------------------------------------------------
    def test_r6_r9_comments_and_files_change_only_through_their_intents(self):
        self.document("SPEC-300")
        _, rep = self.attach("human:e.mueller", "SPEC-300", b"%PDF draft", "human:r.chen")
        _, out = self.full("human:r.chen", [("add_review_comment", {"target": rep, "text": "Wrong datum"})], None)
        comment = self.k.view().entities_with("target", rep, "ReviewComment")[0]
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("set_attributes", {"entity": comment,
                                                               "assertions": {"content_hash": "0" * 64}})])
        cs = self.draft("human:e.mueller", [("disposition_comment", {"comment": comment, "disposition": "rejected"})])
        self.assertTrue(self.k.dry_run(cs, "human:e.mueller")["obligations"])        # dispositions are reviewed
        # A native CAD lease cannot be bypassed through a generic edit.
        _, native = self.attach("human:e.mueller", "SPEC-300", b"native model", "human:r.chen", role="native",
                                name="m.prt")
        EN.acquire_lease(self.k, "human:q.nguyen", native)
        other = EN.put_blob(self.k, b"edited elsewhere", principal="human:e.mueller")
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("set_attributes", {"entity": native, "assertions": {"content_hash": other}})])
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("update_file", {"representation": native, "content_hash": other})])

    # R7 ------------------------------------------------------------------------------------------------------
    def test_r7_mbom_release_approval_binds_kit_files(self):
        k = self.k
        # Kit files are manufacturing data: a designer cannot change them, a planner can.
        wi = EN.put_blob(k, b"work instruction K-1 rev 1", principal="human:e.mueller")
        with self.assertRaises(Denied):
            self.draft("human:e.mueller", [("attach_file", {"entity": "K-1", "content_hash": wi, "format": "pdf"})])
        _, rep = self.attach("human:j.ortiz", "K-1", b"work instruction K-1 rev 1", "human:m.ali", name="wi.pdf")
        tok = self.planner_token()
        _, out = self.full(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                      "rules": PLANT_RULES})], "human:m.ali", tok)
        self.assertEqual(out["status"], "Committed", out)
        rel = self.draft(PLANNER, [("release", {"definition": "A-10", "view": "manufacturing@A",
                                                "accountable_to": EBOM_A})], tok)
        dr = self.propose(PLANNER, rel)
        self.assertIn(rep, {f["representation"] for f in dr["files"]})              # the approver sees the kit file
        k.approve(rel, "human:m.ali")
        k.confirm_external(rel, "ERP")
        digest = EN.put_blob(k, b"work instruction K-1 rev 2 (after approval)", principal="human:j.ortiz")
        _, out = self.full("human:j.ortiz", [("update_file", {"representation": rep, "content_hash": digest})],
                           "human:m.ali")
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(k.commit(rel, PLANNER)["status"], "Stale")

    # R8 ------------------------------------------------------------------------------------------------------
    def test_r8_facet_ownership_applies_in_plant_views(self):
        _, out = self.full("human:admin1", [("schema_change", {"ops": [
            {"op": "add_property", "type": "ManufacturingKit", "prop": "supplier",
             "spec": {"type": "str", "group": "sourcing"}},
            {"op": "set_group_owner", "group": "sourcing", "owner": "procurement"}]})], "human:admin2")
        self.assertEqual(out["status"], "Committed", out)
        with self.assertRaises(Denied):
            self.draft("human:j.ortiz", [("set_attributes", {"entity": "K-1", "assertions": {"supplier": "Kitting Co"}})])
        cs = self.draft("human:p.buyer", [("set_attributes", {"entity": "K-1", "assertions": {"supplier": "Kitting Co"}})])
        dr = self.propose("human:p.buyer", cs)
        self.assertEqual([o["qualification"] for o in dr["obligations"]], [["procurement", "program:X"]])

    # R10 -----------------------------------------------------------------------------------------------------
    def test_r10_releases_from_before_the_upgrade_still_verify(self):
        k = self.k
        row = k.release_row("F-8:engineering:A")
        legacy, root = k._build_manifest(View(k, row["csn"]), row["definition"], "engineering", None, [], fmt=1)
        self.assertNotIn("format", legacy)
        k.db.drop_trigger(self.guard("releases"), "releases")
        k.db.execute("UPDATE releases SET manifest=?, merkle_root=? WHERE tag=?",
                     (__import__("json").dumps(legacy, sort_keys=True, separators=(",", ":")), root, row["tag"]))
        self.assertTrue(k.verify_history()["ok"], k.verify_history()["problems"])

    # R11 -----------------------------------------------------------------------------------------------------
    def test_r11_ledger_serialized_fully_hashed_and_blobs_permanent(self):
        k = self.k
        errors = []

        def exporter(n):
            kk = Kernel(self.db, now=self.clock)
            try:
                for _ in range(n):
                    EN.export_csv(kk, "human:r.chen", "A-10", "human:m.ali", "costing")
            except Exception as e:          # noqa: BLE001 - surfaced below
                errors.append(e)
            finally:
                kk.close()
        threads = [threading.Thread(target=exporter, args=(4,)) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(EN.disclosures(k)), 8)
        self.assertTrue(EN.verify_disclosures(k))                                     # no forked chain
        k.db.drop_trigger(self.guard("disclosures"), "disclosures")
        k.db.execute("UPDATE disclosures SET labels='[]' WHERE id=(SELECT MIN(id) FROM disclosures)")
        self.assertFalse(EN.verify_disclosures(k))                                    # every column is hashed
        digest, _ = self.attach("human:e.mueller", "P-100", b"%PDF bracket", "human:r.chen")
        with self.assertRaises(k.db.DatabaseError):
            k.db.execute("DELETE FROM blobs WHERE hash=?", (digest,))
        if k.db.name == "postgres":
            k.db.drop_trigger("t_blobs_guard", "blobs")
        else:
            k.db.drop_trigger("t_blobs_del", "blobs")
        k.db.execute("DELETE FROM blobs WHERE hash=?", (digest,))
        self.assertIn({"blob": digest, "problem": "referenced file content is missing"},
                      k.verify_history()["problems"])

    # R12 -----------------------------------------------------------------------------------------------------
    def test_r12_cad_sync_handles_repeated_components(self):
        k = self.k
        _, out = self.full("human:e.mueller", [
            ("create_part", {"type": "Assembly", "part_number": "ASM-9", "program": "program:X",
                             "assertions": {"name": "Frame"}}),
            ("add_usage", {"parent": "ASM-9", "child": "P-100", "qty": 1, "slot": "10"}),
            ("add_usage", {"parent": "ASM-9", "child": "P-100", "qty": 1, "slot": "20"})], "human:r.chen")
        tok = self.design_token(["sync_cad_structure", "remove_usage"])
        sync3 = [("sync_cad_structure", {"definition": "ASM-9", "components": [{"child": "P-100", "qty": 3}]})]
        with self.assertRaises(Rejected):             # two hand-made lines: which one the model owns is ambiguous
            self.draft(DESIGN, sync3, tok)
        usage = sorted(k.view().usages_of_parent(self.eid("ASM-9"), "engineering"))[0]
        _, out = self.full(DESIGN, [("remove_usage", {"usage": usage})] + sync3, "human:r.chen", tok)
        self.assertEqual(out["status"], "Committed", out)
        kids = k.resolve("human:r.chen", "ASM-9")["tree"]["children"]
        self.assertEqual([(c["part_number"], c["qty"]) for c in kids], [("P-100", 3)])
        _, out = self.full(DESIGN, [("sync_cad_structure", {"definition": "ASM-9", "components": []})],
                           "human:r.chen", tok)
        self.assertEqual(k.resolve("human:r.chen", "ASM-9")["tree"]["children"], [])
        with self.assertRaises(Rejected):
            self.draft(DESIGN, [("sync_cad_structure", {"definition": "ASM-9", "components": [
                {"child": "P-100", "qty": 1}, {"child": "P-100", "qty": 2}]})], tok)

    # R13 -----------------------------------------------------------------------------------------------------
    def test_r13_bad_inputs_are_rejected_cleanly(self):
        cs = self.k.open_change_set("human:admin1", "rule with format spec")
        with self.assertRaises(Rejected):
            self.k.apply_intent(cs, "human:admin1", "schema_change", {"ops": [
                {"op": "add_property", "type": "MechanicalPart", "prop": "label_text", "spec": {"type": "str"}},
                {"op": "add_rule", "kind": "derivation", "rule": {
                    "id": "x.fmt", "version": "1.0", "on": "set", "props": ["thickness_mm"], "type": "MechanicalPart",
                    "effects": [{"template": {"prop": "label_text", "text": "{thickness_mm:.1f} mm"}}]}}]})
        for intent, params in (("set_attributes", {"entity": "rel:F-8:engineering:A", "assertions": {"name": "x"}}),
                               ("update_file", {"representation": "rel:F-8:engineering:A", "content_hash": "0" * 64}),
                               ("add_review_comment", {"target": "rel:F-8:engineering:A", "text": "x"})):
            with self.assertRaises(Rejected):
                self.draft("human:e.mueller", [(intent, params)])

    # R14 -----------------------------------------------------------------------------------------------------
    def test_r14_reports_reject_future_csn(self):
        with self.assertRaises(InvalidRequest):
            EN.report(self.k, "human:r.chen", "bom", "A-10", csn=self.k.head() + 5)

    # R15 -----------------------------------------------------------------------------------------------------
    def test_r15_work_item_transitions_are_conditional(self):
        _, out = self.full("human:admin1", [("schema_change", {"ops": [
            {"op": "add_rule", "kind": "reaction", "rule": {
                "id": "drawing.check", "version": "1.0", "on": "create", "type": "MechanicalPart",
                "team": "team:procurement", "task": "check"}}]})], "human:admin2")
        trigger, out = self.full("human:e.mueller", [("create_part", {
            "type": "MechanicalPart", "part_number": "P-777", "program": "program:X",
            "assertions": {"name": "Plate", "mass": {"value": 0.1, "unit": "kg"}}})], "human:r.chen")
        q = WorkQueue(self.k)
        q.pump()
        item = q.items()[0]
        with self.assertRaises(InvalidRequest):
            q.complete(item["id"], "human:p.buyer", change_set=trigger)          # the request is not the answer
        q.complete(item["id"], "human:p.buyer", note="checked")
        with self.assertRaises(InvalidRequest):
            q.cancel(item["id"], "human:p.lead", "late")                         # done stays done
        with self.assertRaises(InvalidRequest):
            q.claim(item["id"], "human:p.lead")


if __name__ == "__main__":
    unittest.main()
