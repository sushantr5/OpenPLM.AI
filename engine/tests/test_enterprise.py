# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Everyday enterprise capabilities (docs/11): files, document review, CAD leases and sync, reports, exports."""
import hashlib
import io
import json
import unittest
import zipfile

from helpers import DESIGN, PLANNER, QUALITY, SoRTestCase
from sor import enterprise as EN
from sor.errors import Denied, InvalidRequest, NotFound, Rejected, SoRError
from sor.mcp_server import Server


class EnterpriseTest(SoRTestCase):
    # ------------------------------------------------------------------ helpers
    def new_document(self, pn, content, role="rendition", fmt="pdf"):
        digest = EN.put_blob(self.k, content, "application/pdf", principal="human:e.mueller")
        _, out = self.full("human:e.mueller", [
            ("create_part", {"type": "Document", "part_number": pn, "program": "program:X",
                             "assertions": {"name": f"Document {pn}"}}),
            ("attach_file", {"entity": pn, "content_hash": digest, "format": fmt, "role": role,
                             "name": f"{pn}.{fmt}", "relationship": "specification"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        return digest, EN.representations_of(self.k.view(), self.eid(pn))[0]["id"]

    def update_file(self, principal, rep, content, approver="human:r.chen", token=None):
        digest = EN.put_blob(self.k, content, principal=principal)
        _, out = self.full(principal, [("update_file", {"representation": rep, "content_hash": digest})],
                           approver, token)
        return digest, out

    def guard(self, table):
        return f"t_{table}_guard" if self.k.db.name == "postgres" else f"t_{table}_upd"

    # ------------------------------------------------------------------ documents
    def test_document_release_covers_file_hash(self):
        k = self.k
        v1, rep = self.new_document("SPEC-200", b"%PDF-1.7 bracket specification, issue 1")
        _, rel = self.full("human:e.mueller", [("release", {"definition": "SPEC-200"})], "human:r.chen")
        self.assertEqual(rel["status"], "Committed", rel)
        tag = rel["releases"][0]
        node = k.release_row(tag)["manifest"]["nodes"][self.eid("SPEC-200")]
        self.assertEqual([r["content_hash"] for r in node["representations"]], [v1])   # under the Merkle root
        # Revising the working file later does not change what was released.
        v2, out = self.update_file("human:e.mueller", rep, b"%PDF-1.7 bracket specification, issue 2")
        self.assertEqual(out["status"], "Committed", out)
        self.assertEqual(EN.get_file(k, "human:r.chen", rep)["content_hash"], v2)
        released = EN.get_file(k, "human:r.chen", rep, csn=rel["csn"])
        self.assertEqual(hashlib.sha256(released["bytes"]).hexdigest(), v1)
        self.assertEqual(k.release_row(tag)["manifest"]["nodes"][self.eid("SPEC-200")]["representations"][0]
                         ["content_hash"], v1)
        self.assertTrue(k.verify_history()["ok"])
        # A content hash without stored bytes cannot be attached.
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("attach_file", {"entity": "SPEC-200", "content_hash": "0" * 64,
                                                            "format": "pdf"})])
        # Stored bytes are append-only; a DBA-level forgery is detected by verification and on every read.
        with self.assertRaises(k.db.DatabaseError):
            k.db.execute("UPDATE blobs SET data=? WHERE hash=?", (b"forged", v1))
        k.db.drop_trigger(self.guard("blobs"), "blobs")
        k.db.execute("UPDATE blobs SET data=? WHERE hash=?", (b"forged", v1))
        self.assertIn({"blob": v1, "problem": "file content differs from its hash"}, k.verify_history()["problems"])
        with self.assertRaises(InvalidRequest):
            EN.get_file(k, "human:r.chen", rep, csn=rel["csn"])

    def test_review_approval_binds_file_content(self):
        k = self.k
        v1, rep = self.new_document("SPEC-201", b"%PDF review copy 1")
        cs = self.draft("human:e.mueller", [("release", {"definition": "SPEC-201"})])
        dr = self.propose("human:e.mueller", cs)
        self.assertEqual([(f["representation"], f["content_hash"]) for f in dr["files"]], [(rep, v1)])
        k.approve(cs, "human:r.chen")
        # The PDF is swapped after the reviewer signed: the approval no longer applies.
        v2, out = self.update_file("human:e.mueller", rep, b"%PDF review copy 2, changed after review")
        self.assertEqual(out["status"], "Committed", out)
        stale = k.commit(cs, "human:e.mueller")
        self.assertEqual(stale["status"], "Stale", stale)
        # Re-review: the evidence shows the new content, and the fresh approval binds it.
        cs2 = self.draft("human:e.mueller", [("release", {"definition": "SPEC-201"})])
        dr2 = self.propose("human:e.mueller", cs2)
        self.assertEqual([f["content_hash"] for f in dr2["files"]], [v2])
        k.approve(cs2, "human:r.chen")
        out = k.commit(cs2, "human:e.mueller")
        self.assertEqual(out["status"], "Committed", out)
        node = k.release_row(out["releases"][0])["manifest"]["nodes"][self.eid("SPEC-201")]
        self.assertEqual(node["representations"][0]["content_hash"], v2)

    def test_review_comments_and_dispositions(self):
        k = self.k
        v1, rep = self.new_document("SPEC-202", b"%PDF drawing for review")
        # Agent pre-review: comments are annotations (no approval obligation), authored under a capability.
        qtok = k.caps.mint("human:q.nguyen", "human:q.nguyen", QUALITY, "task:x/drawing-pre-review",
                           ["add_review_comment"], [{"kind": "program", "program": "program:X"}])
        _, c1 = self.full(QUALITY, [("add_review_comment", {"target": rep, "page": 2, "region": "B3",
                                                           "text": "Tolerance on hole 2 missing"})], None, qtok)
        self.assertEqual((c1["status"], c1["risk_tier"]), ("Committed", "T0"), c1)
        _, c2 = self.full("human:r.chen", [("add_review_comment", {"target": rep, "text": "Use ISO 2768-m"})], None)
        self.assertEqual(c2["status"], "Committed", c2)
        view = k.view()
        comments = view.entities_with("target", rep, "ReviewComment")
        self.assertEqual(len(comments), 2)
        self.assertEqual({view.props(c, record=False)["content_hash"] for c in comments}, {v1})   # anchored
        self.assertEqual(k.blame(comments[0], "text")["chain"][-1] in (QUALITY, "human:r.chen"), True)
        # Open comments on the content being released block the release.
        rel = self.draft("human:e.mueller", [("release", {"definition": "SPEC-202"})])
        dr = k.dry_run(rel, "human:e.mueller")
        self.assertEqual(dr["state"], "Draft")
        self.assertEqual(sorted(f["subject"] for f in dr["findings"] if f["rule"] == "review.dispositioned"),
                         sorted(comments))
        # Dispositions are assertions on the comments.
        by_text = {view.props(c, record=False)["text"]: c for c in comments}
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("disposition_comment", {"comment": by_text["Use ISO 2768-m"],
                                                                     "disposition": "maybe"})])
        # Creating a comment is coordination-free; a disposition gates the release, so it is reviewed.
        _, d = self.full("human:e.mueller", [
            ("disposition_comment", {"comment": by_text["Tolerance on hole 2 missing"], "disposition": "accepted",
                                     "reason": "added in issue 2"}),
            ("disposition_comment", {"comment": by_text["Use ISO 2768-m"], "disposition": "rejected",
                                     "reason": "company standard applies"})], "human:r.chen")
        self.assertEqual(d["status"], "Committed", d)
        self.assertEqual(k.view().get(by_text["Use ISO 2768-m"], "disposition_reason"), "company standard applies")
        _, out = self.full("human:e.mueller", [("release", {"definition": "SPEC-202"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)

    # ------------------------------------------------------------------ CAD
    def test_cad_lease_sync_and_extraction(self):
        k = self.k
        cad1 = EN.put_blob(k, b"NX-PRT ASM-300 v1", "application/x-nx-part", principal="human:e.mueller")
        _, out = self.full("human:e.mueller", [
            ("create_part", {"type": "Assembly", "part_number": "ASM-300", "program": "program:X",
                             "assertions": {"name": "Gearbox cover assembly"}}),
            ("create_part", {"type": "MechanicalPart", "part_number": "P-301", "program": "program:X",
                             "assertions": {"name": "Cover", "mass": {"value": 0.8, "unit": "kg"}}}),
            ("create_part", {"type": "MechanicalPart", "part_number": "P-302", "program": "program:X",
                             "assertions": {"name": "Gasket", "mass": {"value": 0.05, "unit": "kg"}}}),
            ("attach_file", {"entity": "ASM-300", "content_hash": cad1, "format": "nx-prt", "role": "native",
                             "name": "asm-300.prt"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        rep = EN.representations_of(k.view(), self.eid("ASM-300"))[0]["id"]
        tok = self.design_token(["update_file", "sync_cad_structure", "accept_extracted_properties"])
        # Check-out: an exclusive, expiring lease, authorized like the edit it protects.
        EN.acquire_lease(k, DESIGN, rep, ttl_s=600, capability=tok)
        with self.assertRaises(Denied):
            EN.acquire_lease(k, "human:e.mueller", rep)
        # Native authored files are non-mergeable: an edit without the lease is refused.
        stray = EN.put_blob(k, b"NX-PRT ASM-300 edited without the lease", principal="human:e.mueller")
        with self.assertRaises(Rejected):
            self.draft("human:e.mueller", [("update_file", {"representation": rep, "content_hash": stray})])
        # Check-in: new content, the EBOM follows the CAD assembly, extracted values carry derivation provenance.
        cad2 = EN.put_blob(k, b"NX-PRT ASM-300 v2: 2x P-301, 1x P-302", principal=DESIGN)
        _, out = self.full(DESIGN, [
            ("update_file", {"representation": rep, "content_hash": cad2}),
            ("sync_cad_structure", {"definition": "ASM-300", "components": [{"child": "P-301", "qty": 2},
                                                                            {"child": "P-302", "qty": 1}]}),
            ("accept_extracted_properties", {"definition": "ASM-300", "derived_from": cad2, "tool": "cad-extract@1",
                                             "properties": {"mass": {"value": 1.65, "unit": "kg"}}})],
            "human:r.chen", tok)
        self.assertEqual(out["status"], "Committed", out)
        tree = k.resolve("human:r.chen", "ASM-300")["tree"]
        self.assertEqual({c["part_number"]: c["qty"] for c in tree["children"]}, {"P-301": 2, "P-302": 1})
        self.assertEqual(k.blame("ASM-300", "mass")["cited"], f"derived:cad-extract@1:{cad2[:16]}")
        # Extraction must cite content that currently belongs to the definition.
        with self.assertRaises(Rejected):
            self.draft(DESIGN, [("accept_extracted_properties", {
                "definition": "ASM-300", "derived_from": cad1, "tool": "cad-extract@1",
                "properties": {"mass": {"value": 9.9, "unit": "kg"}}})], tok)
        # Desired state: a later CAD save with one component changes quantity and obsoletes the other usage.
        _, out = self.full(DESIGN, [("sync_cad_structure", {"definition": "ASM-300",
                                                            "components": [{"child": "P-301", "qty": 3}]})],
                           "human:r.chen", tok)
        self.assertEqual(out["status"], "Committed", out)
        tree = k.resolve("human:r.chen", "ASM-300")["tree"]
        self.assertEqual({c["part_number"]: c["qty"] for c in tree["children"]}, {"P-301": 3})
        # Cancel check-out / expiry: only the holder releases; an expired lease frees itself.
        with self.assertRaises(Denied):
            EN.release_lease(k, "human:e.mueller", rep)
        EN.release_lease(k, DESIGN, rep)
        EN.acquire_lease(k, "human:e.mueller", rep, ttl_s=60)
        self.clock.t += 61
        self.assertIsNone(EN.lease_holder(k, rep))
        EN.acquire_lease(k, DESIGN, rep, capability=tok)
        self.assertTrue(k.verify_history()["ok"])

    # ------------------------------------------------------------------ reports
    def test_report_is_reproducible_at_csn(self):
        k = self.k
        c0 = k.head()
        r1 = EN.report(k, "human:r.chen", "bom", "A-10")
        self.assertEqual(r1["csn"], c0)
        self.assertIn("S-7", {r["part_number"] for r in r1["rows"]})
        self.assertIn("itar", r1["labels"])                     # the label travels with the derived output
        self.create_p200()
        _, out = self.full("human:e.mueller", [("add_usage", {"parent": "A-10", "child": "P-200", "qty": 1,
                                                              "slot": "60"})], "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        r2 = EN.report(k, "human:r.chen", "bom", "A-10")
        self.assertNotEqual(r2["report_hash"], r1["report_hash"])
        again = EN.report(k, "human:r.chen", "bom", "A-10", csn=c0)
        self.assertEqual((again["report_hash"], again["rows"]), (r1["report_hash"], r1["rows"]))
        # Mediated: a non-US engineer's report at the same csn omits the itar item.
        eu = EN.report(k, "human:e.mueller", "bom", "A-10", csn=c0)
        self.assertNotIn("S-7", {r["part_number"] for r in eu["rows"]})
        self.assertNotIn("itar", eu["labels"])
        # Recipient-bound: an itar-labelled report cannot be addressed to a non-US recipient.
        with self.assertRaises(Denied):
            EN.report(k, "human:r.chen", "bom", "A-10", csn=c0, recipient="human:s.novak")
        self.assertEqual(EN.report(k, "human:r.chen", "bom", "A-10", csn=c0, recipient="human:m.ali")["report_hash"],
                         r1["report_hash"])
        # Other authoritative report kinds are reproducible the same way.
        wu = EN.report(k, "human:r.chen", "where_used", "F-8")
        self.assertIn("A-10", {r["used_in"] for r in wu["rows"]})
        trail_now = EN.report(k, "human:r.chen", "audit_trail", "P-200")
        self.assertIn("name", {r["prop"] for r in trail_now["rows"]})
        self.assertEqual(EN.report(k, "human:r.chen", "audit_trail", "P-200", csn=trail_now["csn"])["report_hash"],
                         trail_now["report_hash"])
        status = EN.report(k, "human:r.chen", "change_status", csn=c0)
        self.assertTrue(all(r["state"] == "Committed" for r in status["rows"]))
        with self.assertRaises(InvalidRequest):
            EN.report(k, "human:r.chen", "pivot", "A-10")
        # The agent surface (MCP tool `report`) returns the same reproducible report, mediated for the agent.
        via_mcp = Server(k, PLANNER, self.planner_token()).call("report", {"kind": "bom", "ref": "A-10", "csn": c0})
        self.assertEqual(via_mcp["report_hash"], EN.report(k, PLANNER, "bom", "A-10", csn=c0)["report_hash"])

    # ------------------------------------------------------------------ exports
    def test_export_package_mediated_and_recorded(self):
        k = self.k
        pdf = EN.put_blob(k, b"%PDF P-100 drawing", "application/pdf", principal="human:e.mueller")
        _, out = self.full("human:e.mueller", [("attach_file", {"entity": "P-100", "content_hash": pdf, "format": "pdf",
                                                                "role": "rendition", "name": "P-100.pdf"})],
                           "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        _, out = self.full("human:e.mueller", [("release", {"definition": "P-100"})], "human:r.chen")
        self.assertEqual(out["releases"], ["P-100:engineering:B"])
        _, out = self.full("human:e.mueller", [("release", {"definition": "A-10"})], "human:r.chen")
        self.assertEqual(out["releases"], ["A-10:engineering:B"])
        purpose = "quote request RFQ-77"
        # Export control is fail-closed: the itar item may not go to a non-US supplier contact.
        with self.assertRaises(Denied):
            EN.export_package(k, "human:r.chen", "A-10", "human:s.novak", purpose)
        self.assertEqual(EN.disclosures(k), [])
        with self.assertRaises(Denied):
            EN.export_package(k, "human:r.chen", "A-10", "human:nobody", purpose)
        # Explicitly withholding controlled content: the package is sender ∩ recipient visibility.
        pkg = EN.export_package(k, "human:r.chen", "A-10", "human:s.novak", purpose, withhold_controlled=True)
        m = pkg["manifest"]
        self.assertEqual({i["part_number"] for i in m["items"]}, {"A-10", "H-100", "P-100", "F-8"})
        self.assertEqual({w["part_number"] for w in pkg["withheld"]}, {"S-3", "S-7"})
        self.assertTrue(m["partial"])
        p100 = next(i for i in m["items"] if i["part_number"] == "P-100")
        self.assertEqual(p100["cost"], "[redacted]")
        self.assertEqual([f["content_hash"] for f in m["files"]], [pdf])        # from the pinned release
        z = zipfile.ZipFile(io.BytesIO(pkg["package"]))
        shipped = json.loads(z.read("manifest.json"))
        self.assertTrue(shipped["partial"])
        self.assertNotIn("withheld", shipped)
        self.assertNotIn("S-7", z.read("manifest.json").decode())             # withheld items are not named
        blob = next(n for n in z.namelist() if n.startswith("files/"))
        self.assertEqual(hashlib.sha256(z.read(blob)).hexdigest(), pdf)
        # The disclosure ledger records who sent what to whom, for which purpose; packages are reproducible.
        ledger = EN.disclosures(k)
        self.assertEqual(len(ledger), 1)
        self.assertEqual((ledger[0]["recipient"], ledger[0]["purpose"], ledger[0]["manifest_hash"]),
                         ("human:s.novak", purpose, pkg["manifest_hash"]))
        again = EN.export_package(k, "human:r.chen", "A-10", "human:s.novak", purpose, withhold_controlled=True)
        self.assertEqual(again["package_hash"], pkg["package_hash"])
        csv_out = EN.export_csv(k, "human:r.chen", "A-10", "human:m.ali", "plant A costing")
        self.assertIn("S-7", csv_out["csv"])
        self.assertEqual(len(EN.disclosures(k)), 3)
        self.assertTrue(EN.verify_disclosures(k))
        self.assertTrue(k.verify_history()["ok"])
        # The ledger is append-only; a forged entry breaks its hash chain.
        with self.assertRaises(k.db.DatabaseError):
            k.db.execute("UPDATE disclosures SET recipient='nobody'")
        k.db.drop_trigger(self.guard("disclosures"), "disclosures")
        k.db.execute("UPDATE disclosures SET purpose='internal only' WHERE id=(SELECT MIN(id) FROM disclosures)")
        self.assertFalse(EN.verify_disclosures(k))
        self.assertIn("disclosure ledger chain broken", {p["problem"] for p in k.verify_history()["problems"]})



class CadClosureTest(SoRTestCase):
    """docs/18 §5.3-5.4: a CAD sync never wipes hand-made BOM lines, and a released assembly model references exactly
    the component file versions its release pins."""

    def setUp(self):
        super().setUp()
        k, E = self.k, "human:e.mueller"
        self.files = {pn: EN.put_blob(k, f"FCStd {pn} v1".encode(), principal=E) for pn in ("ASM-600", "P-601")}
        self.ok(E, [("create_part", {"type": "Assembly", "part_number": "ASM-600", "program": "program:X",
                                     "assertions": {"name": "Demo assembly"}}),
                    ("create_part", {"type": "MechanicalPart", "part_number": "P-601", "program": "program:X",
                                     "assertions": {"name": "Plate", "mass": {"value": 0.2, "unit": "kg"}}}),
                    ("create_part", {"type": "MechanicalPart", "part_number": "P-602", "program": "program:X",
                                     "assertions": {"name": "Adhesive pad", "mass": {"value": 0.01, "unit": "kg"}}}),
                    ("attach_file", {"entity": "P-601", "content_hash": self.files["P-601"], "format": "fcstd",
                                     "role": "native", "name": "P-601.FCStd"})])
        self.plate_rep = EN.representations_of(k.view(), self.eid("P-601"))[0]["id"]
        self.ok(E, [("attach_file", {"entity": "ASM-600", "content_hash": self.files["ASM-600"], "format": "fcstd",
                                     "role": "native", "name": "ASM-600.FCStd",
                                     "references": [{"representation": self.plate_rep,
                                                     "content_hash": self.files["P-601"]}]}),
                    ("add_usage", {"parent": "ASM-600", "child": "P-602", "qty": 6})])            # a hand-made line
        self.asm_rep = EN.representations_of(k.view(), self.eid("ASM-600"))[0]["id"]

    def ok(self, principal, intents, approver="human:r.chen"):
        cs, out = self.full(principal, intents, approver)
        self.assertEqual(out["status"], "Committed", out)
        return cs

    def test_sync_keeps_hand_made_lines_and_adopts_a_matching_one(self):
        k = self.k
        self.ok("human:e.mueller", [("sync_cad_structure", {"definition": "ASM-600", "components": [
            {"child": "P-601", "qty": 1}]})])
        lines = {c["part_number"]: c["qty"] for c in k.resolve("human:r.chen", "ASM-600")["tree"]["children"]}
        self.assertEqual(lines, {"P-601": 1, "P-602": 6})                   # P-602 was added by hand: kept
        self.ok("human:e.mueller", [("sync_cad_structure", {"definition": "ASM-600", "components": [
            {"child": "P-601", "qty": 1}, {"child": "P-602", "qty": 4}]})])
        lines = {c["part_number"]: c["qty"] for c in k.resolve("human:r.chen", "ASM-600")["tree"]["children"]}
        self.assertEqual(lines, {"P-601": 1, "P-602": 4})                   # now the model owns P-602: adopted, once
        self.ok("human:e.mueller", [("sync_cad_structure", {"definition": "ASM-600", "components": [
            {"child": "P-601", "qty": 1}]})])
        lines = {c["part_number"]: c["qty"] for c in k.resolve("human:r.chen", "ASM-600")["tree"]["children"]}
        self.assertEqual(lines, {"P-601": 1})                              # a model-owned line follows the model

    def test_a_released_assembly_model_pins_its_component_files(self):
        k, E = self.k, "human:e.mueller"
        self.ok(E, [("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-601", "qty": 1}]}),
                    ("release", {"definition": "P-601"}), ("release", {"definition": "P-602"})])
        self.ok(E, [("release", {"definition": "ASM-600"})])                # references match P-601 rev A
        rel = k.release_row("ASM-600:engineering:A")
        refs = rel["manifest"]["nodes"][self.eid("ASM-600")]["representations"][0]["references"]
        self.assertEqual(refs, [{"representation": self.plate_rep, "content_hash": self.files["P-601"]}])
        # The plate's model changes and is released as rev B; the assembly model still references rev A's file.
        v2 = EN.put_blob(k, b"FCStd P-601 v2", principal=E)
        EN.acquire_lease(k, E, self.plate_rep)
        self.ok(E, [("update_file", {"representation": self.plate_rep, "content_hash": v2}),
                    ("release", {"definition": "P-601"})])
        cs = self.draft(E, [("release", {"definition": "ASM-600"})])
        dr = k.dry_run(cs, E)
        closure = [f for f in dr["findings"] if f["rule"] == "cad.closure"]
        self.assertEqual(len(closure), 1)
        self.assertIn("P-601.FCStd", closure[0]["message"])
        self.assertIn("P-601:engineering:B", closure[0]["message"])
        # Updating the assembly model's references (a new assembly file) makes the release consistent again.
        a2 = EN.put_blob(k, b"FCStd ASM-600 v2", principal=E)
        EN.acquire_lease(k, E, self.asm_rep)
        self.ok(E, [("update_file", {"representation": self.asm_rep, "content_hash": a2,
                                     "references": [{"representation": self.plate_rep, "content_hash": v2}]}),
                    ("release", {"definition": "ASM-600"})])
        self.assertEqual(k.release_row("ASM-600:engineering:B")["definition"], self.eid("ASM-600"))

    # ---------------------------------------------------------------- review fixes (docs/18 §7)
    def test_a_submitted_check_in_survives_its_lease_ending_but_not_someone_elses_edit(self):
        k, E = self.k, "human:e.mueller"
        v2 = EN.put_blob(k, b"FCStd P-601 v2", principal=E)
        EN.acquire_lease(k, E, self.plate_rep)
        cs = self.draft(E, [("update_file", {"representation": self.plate_rep, "content_hash": v2})])
        self.propose(E, cs)
        EN.release_lease(k, E, self.plate_rep)          # the agent's run ended, or the hour passed during review
        self.clock.t += 2 * 3600
        k.approve(cs, "human:r.chen")
        self.assertEqual(k.commit(cs, E)["status"], "Committed")
        # Drafted under the lease, but someone else checked the model out afterwards: the two edits would collide.
        v3 = EN.put_blob(k, b"FCStd P-601 v3", principal=E)
        EN.acquire_lease(k, E, self.plate_rep)
        cs = self.draft(E, [("update_file", {"representation": self.plate_rep, "content_hash": v3})])
        self.propose(E, cs)
        EN.release_lease(k, E, self.plate_rep)
        EN.acquire_lease(k, "human:r.chen", self.plate_rep)
        with self.assertRaises(SoRError):
            k.approve(cs, "human:r.chen")
            out = k.commit(cs, E)
            if out["status"] != "Committed":
                raise SoRError("not committed")

    def test_sync_leaves_superseded_history_and_refuses_an_ambiguous_takeover(self):
        k, E = self.k, "human:e.mueller"
        self.ok(E, [("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-601", "qty": 1}]}),
                    ("release", {"definition": "P-601"}), ("release", {"definition": "P-602"}),
                    ("create_part", {"type": "MechanicalPart", "part_number": "P-603", "program": "program:X",
                                     "assertions": {"name": "Plate, thicker", "mass": {"value": 0.25, "unit": "kg"}}})])
        self.ok(E, [("supersede_part", {"old": "P-601", "new": "P-603", "parents": ["ASM-600"], "eff_from": 11})])
        self.ok(E, [("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-603", "qty": 1}]})])

        def at(unit):
            return sorted((c["part_number"], c["qty"]) for c in
                          k.resolve("human:r.chen", "ASM-600", "engineering", "WORKING", unit)["tree"]["children"])
        self.assertEqual(at(5), [("P-601", 1), ("P-602", 6)])           # units 1-10 keep the old plate
        self.assertEqual(at(20), [("P-602", 6), ("P-603", 1)])          # the model's plate from unit 11, once
        # A second hand-made P-602 line without a find number: which one would the model own? Refused.
        self.ok(E, [("add_usage", {"parent": "ASM-600", "child": "P-602", "qty": 2})])
        cs = self.draft(E, [("add_review_comment", {"target": self.asm_rep, "text": "placeholder"})])
        with self.assertRaises(SoRError):
            k.apply_intent(cs, E, "sync_cad_structure", {"definition": "ASM-600", "components": [
                {"child": "P-603", "qty": 1}, {"child": "P-602", "qty": 4}]})
        # A spares bag marked manual stays hand-made beside the model's line.
        self.ok(E, [("add_usage", {"parent": "ASM-600", "child": "P-603", "qty": 1, "slot": "99", "source": "manual"}),
                    ("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-603", "qty": 2}]})])
        self.assertIn(("P-603", 2), at(20))
        self.assertIn(("P-603", 1), at(20))

    def test_files_of_hidden_items_stay_hidden_in_references_leases_and_findings(self):
        from sor import workspace as W
        k, E, R, Q = self.k, "human:e.mueller", "human:r.chen", "human:q.nguyen"   # e.mueller: no US person; S-7: ITAR
        secret = EN.put_blob(k, b"FCStd S-7", principal=Q)
        self.ok(Q, [("attach_file", {"entity": "S-7", "content_hash": secret, "format": "fcstd", "role": "native",
                                     "name": "S-7.FCStd"})])
        s7_rep = EN.representations_of(k.view(), self.eid("S-7"))[0]["id"]
        with self.assertRaises(NotFound):                          # not "denied: itar requires...": unknown
            EN.acquire_lease(k, E, s7_rep)
        a2 = EN.put_blob(k, b"FCStd ASM-600 with S-7", principal=Q)
        EN.acquire_lease(k, Q, self.asm_rep)
        self.ok(Q, [("update_file", {"representation": self.asm_rep, "content_hash": a2, "references": [
            {"representation": self.plate_rep, "content_hash": self.files["P-601"]},
            {"representation": s7_rep, "content_hash": secret}]})])
        EN.release_lease(k, Q, self.asm_rep)
        refs = next(f for f in W.item_overview(k, E, "ASM-600")["files"] if f["id"] == self.asm_rep)["references"]
        self.assertIn({"hidden": True}, refs)
        self.assertNotIn(s7_rep, str(refs))
        self.assertIn(s7_rep, str(next(f for f in W.item_overview(k, R, "ASM-600")["files"]
                                       if f["id"] == self.asm_rep)["references"]))
        self.ok(E, [("release", {"definition": "P-601"}), ("release", {"definition": "P-602"})])
        cs = self.draft(E, [("release", {"definition": "ASM-600"})])
        closure = [f for f in k.dry_run(cs, E)["findings"] if f["rule"] == "cad.closure"]
        self.assertTrue(closure)                              # P-601 and S-7 are both outside ASM-600's BOM here
        for f in closure:
            self.assertIn("not in this structure", f["message"])
            self.assertNotIn("S-7", f["message"])

    def test_a_component_pinned_twice_is_checked_against_both_pins(self):
        k, E = self.k, "human:e.mueller"
        self.ok(E, [("release", {"definition": "P-601"}), ("release", {"definition": "P-602"})])     # rev A, v1
        v2 = EN.put_blob(k, b"FCStd P-601 v2", principal=E)
        EN.acquire_lease(k, E, self.plate_rep)
        self.ok(E, [("update_file", {"representation": self.plate_rep, "content_hash": v2}),
                    ("release", {"definition": "P-601"})])                                         # rev B, v2
        a2 = EN.put_blob(k, b"FCStd ASM-600 v2", principal=E)
        EN.acquire_lease(k, E, self.asm_rep)
        for order in (("A", "B"), ("B", "A")):              # the result must not depend on the order of the lines
            cs = self.draft(E, [("update_file", {"representation": self.asm_rep, "content_hash": a2, "references": [
                {"representation": self.plate_rep, "content_hash": v2}]})] + [
                ("add_usage", {"parent": "ASM-600", "child": f"rel:P-601:engineering:{rev}", "qty": 1,
                               **({"eff_to": 10} if rev == "A" else {"eff_from": 11})}) for rev in order] + [
                ("release", {"definition": "ASM-600"})])
            closure = [f["message"] for f in k.dry_run(cs, E)["findings"] if f["rule"] == "cad.closure"]
            self.assertEqual(len(closure), 1, closure)
            self.assertIn("P-601:engineering:A", closure[0])     # units 1-10 pin rev A, whose file is v1
            k.abandon(cs, E)

    def test_a_cad_check_in_revises_and_releases_a_structure_in_one_change_set(self):
        """A designer's check-in: a changed part, a new part and the assembly that now uses both, released children
        first in one change set; validation pins what the commit will pin (docs/18 §5.4)."""
        k, E = self.k, "human:e.mueller"
        self.ok(E, [("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-601", "qty": 1}]}),
                    ("release", {"definition": "P-601"}), ("release", {"definition": "P-602"})])
        self.ok(E, [("release", {"definition": "ASM-600"})])
        v2, a2, bolt = (EN.put_blob(k, b, principal=E) for b in (b"FCStd P-601 v2", b"FCStd ASM-600 v2", b"FCStd F-9"))
        EN.acquire_lease(k, E, self.plate_rep)
        EN.acquire_lease(k, E, self.asm_rep)
        cs = k.open_change_set(E, "check-in")
        k.apply_intent(cs, E, "update_file", {"representation": self.plate_rep, "content_hash": v2})
        k.apply_intent(cs, E, "create_part", {"type": "MechanicalPart", "part_number": "F-9", "program": "program:X",
                                              "assertions": {"name": "Bolt", "mass": {"value": 0.02, "unit": "kg"}}})
        out = k.apply_intent(cs, E, "attach_file", {"entity": "F-9", "content_hash": bolt, "format": "fcstd",
                                                    "role": "native", "name": "F-9.FCStd"})
        bolt_rep = next(c["id"] for c in out["created"] if c["type"] == "Representation")
        k.apply_intent(cs, E, "update_file", {"representation": self.asm_rep, "content_hash": a2, "references": [
            {"representation": self.plate_rep, "content_hash": v2}, {"representation": bolt_rep, "content_hash": bolt}]})
        k.apply_intent(cs, E, "sync_cad_structure", {"definition": "ASM-600", "components": [
            {"child": "P-601", "qty": 1}, {"child": "F-9", "qty": 4}]})
        for pn in ("P-601", "F-9", "ASM-600"):
            k.apply_intent(cs, E, "release", {"definition": pn})
        dr = k.dry_run(cs, E)
        self.assertEqual((dr["state"], dr["findings"]), ("Proposed", []))
        k.submit(cs, E)
        k.approve(cs, "human:r.chen")
        self.assertEqual(k.commit(cs, E)["status"], "Committed")
        pins = sorted(u["pin"] for u in k.release_row("ASM-600:engineering:B")["manifest"]["usages"] if u["pin"])
        self.assertEqual(pins, ["F-9:engineering:A", "P-601:engineering:B", "P-602:engineering:A"])

    def test_a_structure_names_each_item_type_and_its_revision(self):
        k, E = self.k, "human:e.mueller"
        self.ok(E, [("sync_cad_structure", {"definition": "ASM-600", "components": [{"child": "P-601", "qty": 1}]}),
                    ("release", {"definition": "P-601"}), ("release", {"definition": "P-602"})])
        self.ok(E, [("release", {"definition": "ASM-600"})])
        work = k.resolve("human:r.chen", "ASM-600")["tree"]
        self.assertEqual((work["type"], work["revision"]), ("Assembly", "A"))
        kids = {c["part_number"]: c for c in work["children"]}
        self.assertEqual((kids["P-601"]["type"], kids["P-601"]["revision"]), ("MechanicalPart", "A"))
        rel = k.resolve("human:r.chen", "ASM-600", selection="RELEASED")["tree"]
        self.assertEqual((rel["type"], rel["revision"], rel["pinned"]), ("Assembly", "A", "ASM-600:engineering:A"))
        self.assertEqual({c["revision"] for c in rel["children"]}, {"A"})

if __name__ == "__main__":
    unittest.main()
