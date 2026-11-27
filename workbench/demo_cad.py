# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The demo's CAD-managed assembly (docs/18 in the research workspace): ASM-500 with four parts, every one holding its
native FreeCAD model, a STEP and a preview rendition, all in the system of record's vault.

The files come from cad/fixtures (built once by `python -m agenthost.cad fixtures cad/fixtures`, with FreeCAD), so
building the demo record needs no FreeCAD. They enter the record the way a designer's check-in would: files uploaded to
the vault, attached as representations, masses accepted from the models with provenance, the BOM synced from the
assembly model, and the assembly model's references pinning its component files. Then everything is released (rev A).
"""
import json
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(HERE, "cad", "fixtures")
PARTS = ("P-501", "P-502", "P-503", "F-501")
ASSEMBLY = "ASM-500"
PLANT_A_AGENT = "agent:mbom-planner#45"           # plant A's planning agent, sponsored by its planner j.ortiz
RULES_A50 = ("Plant A rules mfg-rules-a@4 for ASM-500: the base plate (P-501) and the angle brackets (P-502) are "
             "kitted in K-50; spacer tubes (P-503) and all fasteners (F-*) are installed at final station A-3.")
RULES_B50 = ("Plant B rules mfg-rules-b@2 for ASM-500: plant B builds ASM-500 in one assembly cell; every component is "
             "installed at station B-2.")
MBOM_A = {"P-501": "K-50", "P-502": "K-50", "P-503": "@station:A-3", "F-501": "@station:A-3"}
MBOM_B = {pn: "@station:B-2" for pn in PARTS}


def available():
    return os.path.exists(os.path.join(FIXTURES, "manifest.json"))


def _upload(k, EN, principal, name, media):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return EN.put_blob(k, f.read(), media, principal=principal)


def _files(k, EN, principal, pn, tool):
    """Native model, STEP and preview of one item, as attach_file intents (renditions cite the model and recipe)."""
    native = _upload(k, EN, principal, f"{pn}.FCStd", "application/x-freecad")
    step = _upload(k, EN, principal, f"{pn}.step", "model/step")
    png = _upload(k, EN, principal, f"{pn}.png", "image/png")
    intents = [("attach_file", {"entity": pn, "content_hash": step, "format": "step", "role": "rendition",
                                "name": f"{pn}.step", "derived_from": [native], "recipe": f"{tool} export_step"}),
               ("attach_file", {"entity": pn, "content_hash": png, "format": "png", "role": "rendition",
                                "name": f"{pn}.png", "derived_from": [native], "recipe": f"{tool} preview"})]
    return native, intents


def build_assembly(b, k, eng, approver):
    from sor import enterprise as EN
    with open(os.path.join(FIXTURES, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    tool, items = manifest["tool"], manifest["items"]
    view = None
    # 1. The parts: created from their models' PLM attributes, each with its native model and renditions; the mass
    #    is the model's (FreeCAD measured it), cited to the exact file and tool.
    intents = []
    for pn in PARTS:
        a = items[pn]["attributes"]
        intents.append(("create_part", {"type": "MechanicalPart", "part_number": pn, "program": "program:X",
                                        "assertions": {"name": a["name"], "material": a["material"]}}))
        native, renditions = _files(k, EN, eng, pn, tool)
        intents.append(("attach_file", {"entity": pn, "content_hash": native, "format": "fcstd", "role": "native",
                                        "name": f"{pn}.FCStd", "relationship": "specification"}))
        intents += renditions
        intents.append(("accept_extracted_properties", {"definition": pn, "derived_from": native, "tool": tool,
                                                        "properties": {"mass": {"value": items[pn]["mass_kg"],
                                                                                "unit": "kg"}}}))
    b.step(eng, intents, [approver], purpose="ASM-500 parts from their FreeCAD models")
    view = k.view()
    native_rep = {pn: next(r for r in EN.representations_of(view, view.find_by_pn(pn)) if r["role"] == "native")
                  for pn in PARTS}
    # 2. The assembly: its model references the component files by hash (CAD closure); the BOM follows the model.
    a = items[ASSEMBLY]
    native, renditions = _files(k, EN, eng, ASSEMBLY, tool)
    comps = a["components"]
    refs = [{"representation": native_rep[c["part_number"]]["id"], "content_hash": native_rep[c["part_number"]]["content_hash"]}
            for c in comps]
    b.step(eng, [("create_part", {"type": "Assembly", "part_number": ASSEMBLY, "program": "program:X",
                                  "assertions": {"name": a["attributes"]["name"]}}),
                 ("attach_file", {"entity": ASSEMBLY, "content_hash": native, "format": "fcstd", "role": "native",
                                  "name": f"{ASSEMBLY}.FCStd", "relationship": "specification", "references": refs}),
                 *renditions,
                 ("sync_cad_structure", {"definition": ASSEMBLY, "components": [
                     {"child": c["part_number"], "qty": c["qty"]} for c in comps]})],
           [approver], purpose="ASM-500 assembly model and BOM from FreeCAD")
    # 3. Release the parts, then the assembly: the releases seal every file hash, and the assembly's release checks
    #    that its model references exactly the component files it pins.
    b.step(eng, [("release", {"definition": pn}) for pn in PARTS], [approver], purpose="release ASM-500 parts")
    b.step(eng, [("release", {"definition": ASSEMBLY})], [approver], purpose="release ASM-500")


def plant_boms(b):
    """Both plants build ASM-500, each by its own rules (documents in the record): plant A kits the plate and brackets
    and fastens at station A-3; plant B builds it in one cell. Both MBOMs are released against ASM-500 rev A."""
    b.step("human:e.mueller", [
        ("create_part", {"type": "Document", "part_number": "DOC-RULES-A50", "program": "program:X",
                         "assertions": {"name": "Plant A rules mfg-rules-a@4 (ASM-500)", "text": RULES_A50,
                                        "external": False}}),
        ("create_part", {"type": "Document", "part_number": "DOC-RULES-B50", "program": "program:X",
                         "assertions": {"name": "Plant B rules mfg-rules-b@2 (ASM-500)", "text": RULES_B50,
                                        "external": False}})], ["human:r.chen"], purpose="plant rules for ASM-500")
    b.step("human:j.ortiz", [
        ("create_part", {"type": "ManufacturingKit", "part_number": "K-50", "program": "program:X", "plant": "plant:A",
                         "assertions": {"name": "Base plate and bracket kit"}}),
        ("derive_mbom", {"root": ASSEMBLY, "plant": "A", "ebom_release": "ASM-500:engineering:A", "rules": MBOM_A})],
        ["human:m.ali"], purpose="plant A MBOM for ASM-500")
    b.step("human:j.ortiz", [("release", {"definition": ASSEMBLY, "view": "manufacturing@A",
                                          "accountable_to": "ASM-500:engineering:A"})], ["human:m.ali"], erp=True,
           purpose="release plant A MBOM for ASM-500")
    b.step("human:b.kumar", [("derive_mbom", {"root": ASSEMBLY, "plant": "B", "ebom_release": "ASM-500:engineering:A",
                                              "rules": MBOM_B})], ["human:b.weber"], purpose="plant B MBOM for ASM-500")
    b.step("human:b.kumar", [("release", {"definition": ASSEMBLY, "view": "manufacturing@B",
                                          "accountable_to": "ASM-500:engineering:A"})], ["human:b.weber"], erp=True,
           purpose="release plant B MBOM for ASM-500")


def ecn_205(b, eng, cm, board, advance):
    """A change for an agent to implement in CAD: the angle bracket's sensor hole goes from 6.6 mm to 9 mm (M8)."""
    b.step(eng, [("create_change", {"number": "ECN-205", "title": "Angle bracket: M8 sensor mounting hole",
                                    "reason": "The new sensor housing mounts with M8 screws. P-502's mounting hole "
                                              "becomes 9.0 mm (M8 clearance, medium fit); nothing else changes.",
                                    "program": "program:X", "process": "cm-basic",
                                    "coordinator": "team:change-office"}),
                 ("add_change_line", {"change": "ECN-205", "item": "P-502", "action": "revise",
                                      "views": ["engineering"]})], purpose="ECN-205: create")
    advance("ECN-205", "submit")
    b.step(eng, [("record_change_evidence", {"change": "ECN-205", "kind": "impact_analysis",
                                             "text": "P-502 is used twice in ASM-500 only; the hole is not an "
                                                     "interface to other parts. Mass changes slightly."})],
           ["human:r.chen"], purpose="ECN-205: impact")
    b.step(cm, [("set_attributes", {"entity": "ECN-205", "assertions": {"classification": "minor", "track": "full"}})],
           purpose="ECN-205: classify")
    advance("ECN-205", "propose")
    advance("ECN-205", "approve", cm, board[:2])
