# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Parameters of the typed intents, as an agent (or a form) needs them (docs/17 §9).

A real agent run showed the gap: an agent could not learn what `derive_mbom` takes, and a missing parameter surfaced as
"internal error: KeyError". These specifications are read by the MCP tool `describe_intents` (filtered to what the
caller's capability allows) and checked before an intent runs, so a missing or unknown parameter is named in a clear
refusal. Every intent also accepts `expects` (preconditions: {"<ref>.<prop>": value}).
"""

STR, INT, NUM, OBJ, LIST = "string", "integer", "number", "object", "array"
COMMON = {"expects"}


def P(type_, description, required=False):
    return {"type": type_, "description": description, "required": required}


SPECS = {
    "create_part": {
        "summary": "Create an item (part, assembly, document, kit) with its first property values.",
        "params": {"type": P(STR, "item type, e.g. MechanicalPart, Assembly, Document, ManufacturingKit", True),
                   "part_number": P(STR, "new, unique part number", True),
                   "program": P(STR, "owning program, e.g. program:X"),
                   "assertions": P(OBJ, "property values, e.g. {\"name\": ..., \"mass\": {\"value\": 0.1, \"unit\": \"kg\"}}"),
                   "citations": P(OBJ, "per property, the source a value came from (document reference)"),
                   "labels": P(LIST, "labels such as [\"itar\"]"), "plant": P(STR, "plant of a kit, e.g. plant:A"),
                   "domain": P(STR, "data domain (rarely needed)")},
        "example": {"type": "MechanicalPart", "part_number": "P-310", "program": "program:X",
                    "assertions": {"name": "Spacer", "material": "Al 6061-T6", "mass": {"value": 0.01, "unit": "kg"}}}},
    "set_attributes": {
        "summary": "Change property values of an item.",
        "params": {"entity": P(STR, "part number or id", True),
                   "assertions": P(OBJ, "property -> new value", True),
                   "citations": P(OBJ, "per property, the source of the value")},
        "example": {"entity": "P-200", "assertions": {"thickness_mm": 6.5}}},
    "add_usage": {
        "summary": "Add a BOM line (usage) under a parent in a view.",
        "params": {"parent": P(STR, "parent part number or id", True),
                   "child": P(STR, "child part number, or a pinned release 'rel:<PN>:<view>:<rev>'", True),
                   "qty": P(NUM, "quantity", True),
                   "view": P(STR, "engineering (default) or manufacturing@<plant>"),
                   "slot": P(STR, "find number"), "station": P(STR, "assembly station (plant views)"),
                   "eff_from": P(INT, "first unit"), "eff_to": P(INT, "last unit"),
                   "eff_date_from": P(STR, "effective from date YYYY-MM-DD"),
                   "eff_date_to": P(STR, "effective until date YYYY-MM-DD"),
                   "properties": P(OBJ, "tenant-defined BOM-line properties"),
                   "source": P(STR, "\"manual\": a line a CAD model must never take over (e.g. a spares bag)")},
        "example": {"parent": "A-10", "child": "rel:F-8:engineering:A", "qty": 12, "view": "manufacturing@B",
                    "station": "B-1"}},
    "remove_usage": {"summary": "Remove a BOM line.", "params": {"usage": P(STR, "usage id", True)},
                     "example": {"usage": "e:..."}},
    "change_effectivity": {
        "summary": "Change a BOM line's unit or date effectivity.",
        "params": {"usage": P(STR, "usage id", True), "eff_from": P(INT, "first unit"), "eff_to": P(INT, "last unit"),
                   "eff_date_from": P(STR, "YYYY-MM-DD"), "eff_date_to": P(STR, "YYYY-MM-DD")},
        "example": {"usage": "e:...", "eff_date_from": "2027-07-01"}},
    "allocate": {
        "summary": "Record that a plant MBOM line implements a line of a released EBOM.",
        "params": {"mbom_usage": P(STR, "the MBOM usage id", True),
                   "ebom_release": P(STR, "EBOM release tag, e.g. A-10:engineering:B", True),
                   "ebom_usage": P(STR, "the EBOM usage id inside that release", True)},
        "example": {"mbom_usage": "e:...", "ebom_release": "A-10:engineering:B", "ebom_usage": "e:..."}},
    "derive_mbom": {
        "summary": "Make a plant's MBOM account for an EBOM release under the plant's rules (desired state): creates or "
                   "updates kit usages, MBOM lines pinned to the released items, and allocations. Re-running against a "
                   "newer release updates in place.",
        "params": {"root": P(STR, "the assembly's part number, e.g. A-10", True),
                   "plant": P(STR, "plant code, e.g. B (the view becomes manufacturing@B)", True),
                   "ebom_release": P(STR, "the EBOM release tag to follow, e.g. A-10:engineering:B", True),
                   "rules": P(OBJ, "for every top-level component part number of that release: a kit part number "
                                   "(e.g. \"K-1\") or \"@station:<id>\" (e.g. \"@station:B-1\"). Take them from the "
                                   "plant's manufacturing rules document (search for the plant's rules).", True)},
        "example": {"root": "A-10", "plant": "B", "ebom_release": "A-10:engineering:B",
                    "rules": {"H-100": "@station:B-1", "S-3": "@station:B-1"}}},
    "release": {
        "summary": "Release an item in a view (immutable, sealed). A plant MBOM release names the EBOM release it is "
                   "accountable to.",
        "params": {"definition": P(STR, "part number to release", True),
                   "view": P(STR, "engineering (default) or manufacturing@<plant>"),
                   "accountable_to": P(STR, "for a plant release: the EBOM release tag it implements")},
        "example": {"definition": "A-10", "view": "manufacturing@B", "accountable_to": "A-10:engineering:B"}},
    "ingest_external": {
        "summary": "Read an external document into the change set's context (marks the change set as tainted by "
                   "external content).",
        "params": {"document": P(STR, "document part number", True)}, "example": {"document": "SN-12"}},
    "supersede_part": {
        "summary": "Replace one part by another in parent assemblies, with effectivity and interchangeability.",
        "params": {"old": P(STR, "part number replaced", True), "new": P(STR, "replacement part number", True),
                   "parents": P(LIST, "parent assemblies", True), "eff_from": P(INT, "first unit"),
                   "eff_date_from": P(STR, "YYYY-MM-DD"), "interchangeability": P(STR, "TWO_WAY, ONE_WAY or NONE")},
        "example": {"old": "P-100", "new": "P-200", "parents": ["A-10"], "eff_date_from": "2027-07-01",
                    "interchangeability": "TWO_WAY"}},
    "add_characteristic": {
        "summary": "Add an inspection characteristic to an item.",
        "params": {"definition": P(STR, "part number", True), "name": P(STR, "characteristic", True),
                   "nominal": P(NUM, "nominal value", True), "tolerance": P(OBJ, "tolerance"),
                   "method": P(STR, "inspection method")},
        "example": {"definition": "H-100", "name": "bore diameter", "nominal": 22.0}},
    "add_review_comment": {
        "summary": "Comment on an item or file for review.",
        "params": {"target": P(STR, "part number or representation id", True), "text": P(STR, "comment", True),
                   "page": P(INT, "page"), "region": P(OBJ, "region on the page")},
        "example": {"target": "P-200", "text": "Check the hole pattern."}},
    "add_relationship": {
        "summary": "Relate two items (e.g. specification, alternate).",
        "params": {"from": P(STR, "from item", True), "to": P(STR, "to item", True),
                   "rel_type": P(STR, "relationship type", True)},
        "example": {"from": "P-200", "to": "SPEC-BRK-7", "rel_type": "specified_by"}},
    "revert": {"summary": "Revert a committed change set.", "params": {"change_set": P(STR, "change set id", True)},
               "example": {"change_set": "cs:..."}},
    "attach_file": {
        "summary": "Attach a file (already uploaded to the vault) to an item: its native CAD model, a rendition, "
                   "markup or evidence.",
        "params": {"entity": P(STR, "part number or id of the owning item", True),
                   "content_hash": P(STR, "sha-256 of the uploaded file", True),
                   "format": P(STR, "file format, e.g. fcstd, step, png, pdf", True),
                   "role": P(STR, "native, rendition, markup, evidence or attachment"),
                   "name": P(STR, "file name"),
                   "relationship": P(STR, "specification, reference, evidence or attachment"),
                   "derived_from": P(LIST, "for a rendition: the content hashes it was produced from"),
                   "recipe": P(STR, "for a rendition: tool@version and operation, e.g. freecad@1.1.3 export_step"),
                   "references": P(LIST, "for an assembly model: [{representation, content_hash}] of the component "
                                         "files it references (CAD closure)")},
        "example": {"entity": "P-502", "content_hash": "<sha-256>", "format": "png", "role": "rendition",
                    "name": "P-502.png", "derived_from": ["<sha-256 of the native model>"],
                    "recipe": "freecad@1.1.3 preview"}},
    "update_file": {
        "summary": "Point a file representation at new content (a new version). A native CAD model needs the edit "
                   "lease (check-out) first.",
        "params": {"representation": P(STR, "the representation id", True),
                   "content_hash": P(STR, "sha-256 of the uploaded new content", True),
                   "derived_from": P(LIST, "for a rendition: the new input hashes"),
                   "recipe": P(STR, "for a rendition: tool@version and operation"),
                   "references": P(LIST, "for an assembly model: the component files it now references")},
        "example": {"representation": "e:...", "content_hash": "<sha-256>"}},
    "sync_cad_structure": {
        "summary": "Make the engineering BOM lines a CAD assembly owns follow its components (lines added by hand "
                   "are kept).",
        "params": {"definition": P(STR, "the assembly's part number", True),
                   "components": P(LIST, "[{child: part number, qty: number, slot?: find number}] from the model", True)},
        "example": {"definition": "ASM-500", "components": [{"child": "P-501", "qty": 1}, {"child": "F-501", "qty": 4}]}},
    "accept_extracted_properties": {
        "summary": "Record values measured from the item's current model (mass, dimensions), citing the model file "
                   "and the tool.",
        "params": {"definition": P(STR, "part number", True),
                   "derived_from": P(STR, "content hash of the item's current native model", True),
                   "tool": P(STR, "tool@version that measured, e.g. freecad@1.1.3", True),
                   "properties": P(OBJ, "property -> value, e.g. {\"mass\": {\"value\": 0.034, \"unit\": \"kg\"}}", True)},
        "example": {"definition": "P-502", "derived_from": "<sha-256>", "tool": "freecad@1.1.3",
                    "properties": {"mass": {"value": 0.034, "unit": "kg"}}}},
    "create_change": {
        "summary": "Create a change (ECN/ECR) under a change process, in its first stage.",
        "params": {"number": P(STR, "new change number, e.g. ECN-207", True),
                   "title": P(STR, "short title"), "reason": P(STR, "why the change is needed"),
                   "program": P(STR, "owning program, e.g. program:X", True),
                   "process": P(STR, "change process, e.g. cm-basic"),
                   "coordinator": P(STR, "coordinating team, e.g. team:change-office"),
                   "classification": P(STR, "minor or major"), "track": P(STR, "fast or full"),
                   "labels": P(LIST, "labels such as [\"itar\"]")},
        "example": {"number": "ECN-207", "title": "Longer screws", "reason": "Thread engagement", "program": "program:X",
                    "process": "cm-basic", "coordinator": "team:change-office"}},
    "add_change_line": {
        "summary": "Add a line to a change: an item to revise, supersede, add, remove, release or obsolete, and the "
                   "views (engineering, manufacturing@<plant>) where it must be implemented.",
        "params": {"change": P(STR, "change number", True), "item": P(STR, "part number the line is about", True),
                   "action": P(STR, "revise, supersede, add, remove, release or obsolete", True),
                   "views": P(LIST, "views to implement in, e.g. [\"engineering\", \"manufacturing@A\"]"),
                   "subject": P(STR, "for supersede: the part replaced"),
                   "replacement": P(STR, "for supersede: the replacing part"),
                   "eff_from": P(INT, "first unit"), "eff_date_from": P(STR, "effective from date YYYY-MM-DD"),
                   "disposition": P(STR, "disposition of existing stock")},
        "example": {"change": "ECN-202", "item": "H-100", "action": "revise",
                    "views": ["engineering", "manufacturing@A"]}},
    "record_change_evidence": {
        "summary": "Record evidence on a change (an impact analysis, a verification, or that a line does not apply in a "
                   "view). The text is what reviewers read and sign.",
        "params": {"change": P(STR, "change number", True),
                   "kind": P(STR, "impact_analysis, verification or not_applicable", True),
                   "text": P(STR, "the evidence itself: findings, reasoning, sources (what reviewers read and sign)"),
                   "line": P(STR, "for line evidence: the change line id"),
                   "view": P(STR, "for not_applicable: the view"), "result": P(STR, "for verification: pass or fail")},
        "example": {"change": "ECN-202", "kind": "impact_analysis", "text": "H-100 is used once, in A-10 ..."}},
    "advance_change": {
        "summary": "Move a change to its next stage by a named transition; the stage model's guards and signatures "
                   "apply.",
        "params": {"change": P(STR, "change number", True), "transition": P(STR, "e.g. submit, propose", True)},
        "example": {"change": "ECN-202", "transition": "propose"}},
}


def describe(intents):
    """Specifications for the given intents (unknown ones say so)."""
    return {i: SPECS.get(i, {"summary": "no parameter description yet"}) for i in sorted(intents)}


def check(intent, params):
    """Return a refusal message when required parameters are missing or unknown ones are given, else None."""
    spec = SPECS.get(intent)
    if spec is None or not isinstance(params, dict):
        return None if isinstance(params, dict) else f"{intent}: parameters are an object"
    names = spec["params"]
    missing = sorted(n for n, s in names.items() if s["required"] and params.get(n) in (None, ""))
    unknown = sorted(set(params) - set(names) - COMMON)
    parts = []
    if missing:
        parts.append(f"missing {', '.join(missing)}")
    if unknown:
        parts.append(f"unknown {', '.join(unknown)} (it takes: {', '.join(sorted(names))})")
    return f"{intent}: " + "; ".join(parts) + ". See describe_intents." if parts else None
