# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Schema registry: types, facets, properties and relationship types held as versioned data.

Schema changes are change sets built from a closed operator algebra (03 Q10). Each operator has a
compatibility class; lossy operators always need a qualified human approval.
"""
import copy
import datetime
import string

from .errors import InvalidRequest

BASE_PROPS = {
    "name": {"type": "str"},
    "part_number": {"type": "str"},
    "program": {"type": "ref"},
    "plant": {"type": "ref"},
    "labels": {"type": "list"},
    "status": {"type": "str"},
}

INITIAL_SCHEMA = {
    "version": 1,
    "facets": {},
    "types": {
        "MechanicalPart": {"props": {
            "name": {"type": "str", "required": True},
            "material": {"type": "str", "controlled": True, "citation_required": True},
            "mass": {"type": "quantity", "unit": "kg", "required": True},
            "hole_pattern": {"type": "str", "interface_defining": True},
            "thickness_mm": {"type": "number"},
            "cost": {"type": "number", "group": "cost"},
        }},
        "Assembly": {"props": {
            "name": {"type": "str", "required": True},
            "mass": {"type": "quantity", "unit": "kg"},
        }},
        "ManufacturingKit": {"props": {
            "name": {"type": "str", "required": True},
            "station": {"type": "str"},
        }},
        "Document": {"props": {
            "name": {"type": "str", "required": True},
            "text": {"type": "text"},
            "external": {"type": "bool"},
            "source": {"type": "str"},
        }},
        "Usage": {"system": True, "props": {
            "parent": {"type": "ref", "required": True},
            "child": {"type": "ref", "required": True},
            "view": {"type": "str", "required": True},
            "qty": {"type": "number", "required": True},
            "slot": {"type": "str"},
            "eff_from": {"type": "int"},
            "eff_to": {"type": "int"},
            "eff_date_from": {"type": "date"},
            "eff_date_to": {"type": "date"},
            "station": {"type": "str"},
            "source": {"type": "str", "vocabulary": ["cad", "manual"]},   # CAD-owned, or never CAD-owned (docs/18)
        }},
        "Allocation": {"system": True, "props": {
            "mbom_usage": {"type": "ref", "required": True},
            "ebom_release": {"type": "str", "required": True},
            "ebom_usage": {"type": "ref", "required": True},
        }},
        "Lineage": {"system": True, "props": {
            "kind": {"type": "str", "required": True},
            "old": {"type": "ref", "required": True},
            "new": {"type": "ref", "required": True},
            "interchangeability": {"type": "str"},
        }},
        "Relationship": {"system": True, "props": {
            "rel_type": {"type": "str", "required": True},
            "from": {"type": "ref", "required": True},
            "to": {"type": "ref", "required": True},
        }},
        "Characteristic": {"props": {
            "definition": {"type": "ref", "required": True},
            "name": {"type": "str", "required": True},
            "nominal": {"type": "number", "required": True},
            "tolerance": {"type": "number"},
            "method": {"type": "str"},
        }},
        "Representation": {"system": True, "props": {
            "of": {"type": "ref", "required": True},
            "role": {"type": "str", "required": True,
                     "vocabulary": ["native", "rendition", "markup", "evidence", "attachment"]},
            "format": {"type": "str", "required": True},
            "name": {"type": "str"},
            "content_hash": {"type": "str", "required": True},
            "size": {"type": "int"},
            "relationship": {"type": "str", "vocabulary": ["specification", "reference", "evidence", "attachment"]},
            "derived_from": {"type": "list"},
            "recipe": {"type": "str"},
            "references": {"type": "list"},     # CAD closure: component files this model references, by hash
        }},
        "ReviewComment": {"system": True, "annotation": True, "props": {
            "target": {"type": "ref", "required": True},
            "content_hash": {"type": "str", "required": True},
            "page": {"type": "int"},
            "region": {"type": "str"},
            "text": {"type": "text", "required": True},
            "disposition": {"type": "str", "vocabulary": ["open", "accepted", "rejected", "deferred"]},
            "disposition_reason": {"type": "str"},
        }},
        "ExternalLink": {"system": True, "props": {
            "entity": {"type": "ref", "required": True},
            "system": {"type": "str", "required": True},
            "external_id": {"type": "str", "required": True},
        }},
        # Change objects (docs/15 §3.1): coordination records in the record, written by the change intents.
        "Change": {"system": True, "props": {
            "title": {"type": "str"},
            "reason": {"type": "text"},
            "classification": {"type": "str", "vocabulary": ["minor", "major"]},
            "track": {"type": "str", "vocabulary": ["fast", "full", "emergency"]},
            "stage": {"type": "str", "required": True},
            "process": {"type": "str", "required": True},
            "coordinator": {"type": "str"},
        }},
        "ChangeLine": {"system": True, "props": {
            "change": {"type": "ref", "required": True},
            "item": {"type": "ref", "required": True},
            "action": {"type": "str", "required": True,
                       "vocabulary": ["revise", "supersede", "add", "remove", "release", "obsolete"]},
            "subject": {"type": "ref"},
            "replacement": {"type": "ref"},
            "views": {"type": "list", "required": True},
            "eff_from": {"type": "int"},
            "eff_date_from": {"type": "date"},
            "disposition": {"type": "str", "vocabulary": ["use_as_is", "rework", "scrap"]},
        }},
        "ChangeEvidence": {"system": True, "props": {
            "change": {"type": "ref", "required": True},
            "line": {"type": "ref"},
            "view": {"type": "str"},
            "kind": {"type": "str", "required": True},
            "result": {"type": "str", "vocabulary": ["pass", "fail"]},
            "text": {"type": "text"},
        }},
    },
    "relationship_types": {
        "specification": {"from": ["MechanicalPart", "Assembly"], "to": ["Document"], "cardinality": "0..*"},
    },
}

DEFINITION_TYPES = {"MechanicalPart", "Assembly", "ManufacturingKit", "Document"}


def effective_props(doc, type_name):
    t = doc["types"].get(type_name)
    if t is None:
        return None
    props = dict(BASE_PROPS)
    for facet in t.get("facets", []):
        props.update(doc["facets"][facet]["props"])
    props.update(t["props"])
    return props


def is_date(value):
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        datetime.date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _check_value(spec, value):
    kind = spec["type"]
    if value is None:
        return None
    if kind in ("str", "text", "ref") and not isinstance(value, str):
        return f"expected {kind}"
    if kind == "number" and not isinstance(value, (int, float)):
        return "expected number"
    if kind == "int" and not isinstance(value, int):
        return "expected int"
    if kind == "bool" and not isinstance(value, bool):
        return "expected bool"
    if kind == "list" and not isinstance(value, list):
        return "expected list"
    if kind == "date" and not is_date(value):
        return "expected a date YYYY-MM-DD"
    if kind == "quantity":
        if not (isinstance(value, dict) and isinstance(value.get("value"), (int, float))):
            return "expected quantity {value, unit}"
        if spec.get("unit") and value.get("unit") != spec["unit"]:
            return f"unit must be {spec['unit']}"
    if "vocabulary" in spec and value not in spec["vocabulary"]:
        return f"value not in vocabulary {spec['vocabulary']}"
    return None


def validate_props(doc, type_name, props):
    """Closed-world shape validation. Returns a list of (rule, message) findings."""
    findings = []
    eff = effective_props(doc, type_name)
    if eff is None:
        return [("shape.unknown_type", f"unknown type {type_name}")]
    for key, value in props.items():
        if key not in eff:
            findings.append(("shape.unknown_property", f"{type_name}.{key} is not declared"))
            continue
        err = _check_value(eff[key], value)
        if err:
            rule = "shape.unit" if "unit must be" in err else "shape.type"
            findings.append((rule, f"{type_name}.{key}: {err}"))
    for key, spec in eff.items():
        if spec.get("required") and props.get(key) is None:
            findings.append(("shape.required", f"{type_name}.{key} is required"))
    return findings


def prop_spec(doc, type_name, prop):
    eff = effective_props(doc, type_name) or {}
    return eff.get(prop, {})


def group_of(doc, type_name, prop):
    """The property group (facet) a prop belongs to; '' for ungrouped props."""
    return prop_spec(doc, type_name, prop).get("group") or ""


# ---------------------------------------------------------------- business rules (docs/12)

RULE_KINDS = {"derivation": "derivations", "reaction": "reactions", "gate": "gates"}
EFFECTS = ("default", "copy", "template")


def template_fields(text):
    return [f for _, f, _, _ in string.Formatter().parse(text) if f]


def _check_template(rid, text):
    for _, field, spec, conv in string.Formatter().parse(text):
        if field is not None and (spec or conv or not field.isidentifier()):
            raise InvalidRequest(f"rule {rid}: template fields are plain property names ({{{field}}})")


def _rule_type(doc, r):
    for key in ("id", "version", "type"):
        if not r.get(key):
            raise InvalidRequest(f"rule needs {key}")
    eff = effective_props(doc, r["type"])
    if eff is None:
        raise InvalidRequest(f"rule {r['id']}: unknown type {r['type']}")
    for p in list(r.get("when") or {}) + list(r.get("props") or []):
        if p not in eff:
            raise InvalidRequest(f"rule {r['id']}: unknown property {r['type']}.{p}")
    return eff


def check_rules(doc):
    """Registration-time constraints (docs/12 §3.2): known types and props, effects on the triggering
    entity only, no chains. Without chains a single pass is order-independent: no execSeq, no depth limit."""
    rules = doc.get("rules", {})
    writes, reads = {}, {}
    for r in rules.get("derivations", []):
        eff = _rule_type(doc, r)
        if r.get("on") not in ("create", "set") or (r["on"] == "set" and not r.get("props")):
            raise InvalidRequest(f"rule {r['id']}: trigger must be create, or set with props")
        r_reads, r_writes = set(r.get("when") or {}) | set(r.get("props") or []), set()
        for e in r.get("effects") or []:
            if len(e) != 1 or next(iter(e)) not in EFFECTS:
                raise InvalidRequest(f"rule {r['id']}: effects are default, copy or template on the triggering "
                                     f"entity only; composite operations are intents, follow-up work is a reaction")
            name, spec = next(iter(e.items()))
            if spec.get("prop") not in eff:
                raise InvalidRequest(f"rule {r['id']}: unknown property {r['type']}.{spec.get('prop')}")
            r_writes.add(spec["prop"])
            if name == "template":
                _check_template(r["id"], spec["text"])
            sources = [spec["from"]] if name == "copy" else template_fields(spec["text"]) if name == "template" else []
            for s in sources:
                if s not in eff:
                    raise InvalidRequest(f"rule {r['id']}: unknown property {r['type']}.{s}")
            r_reads.update(sources)
        if not r_writes:
            raise InvalidRequest(f"rule {r['id']}: no effects")
        if r_reads & r_writes:
            raise InvalidRequest(f"rule {r['id']} reads what it writes ({sorted(r_reads & r_writes)})")
        for p in r_writes:
            if (r["type"], p) in writes:
                raise InvalidRequest(f"rules {writes[(r['type'], p)]} and {r['id']} both write {r['type']}.{p}")
            writes[(r["type"], p)] = r["id"]
        reads[r["id"]] = (r["type"], r_reads)
    for rid, (t, r_reads) in reads.items():
        for p in sorted(r_reads):
            if (t, p) in writes:
                raise InvalidRequest(f"rule {rid} reads {t}.{p}, which rule {writes[(t, p)]} derives (no chains)")
    for r in rules.get("reactions", []):
        _rule_type(doc, r)
        if r.get("on") not in ("create", "set", "release") or not r.get("team") or not r.get("task"):
            raise InvalidRequest(f"reaction {r['id']}: needs on (create | set | release), team and task")
        for f in r.get("facets") or []:
            if f not in doc.get("groups", {}):
                raise InvalidRequest(f"reaction {r['id']}: facet {f} has no owner")
    for r in rules.get("gates", []):
        eff = _rule_type(doc, r)
        if not r.get("require") or any(p not in eff for p in r["require"]):
            raise InvalidRequest(f"gate {r['id']}: require must list declared properties")


# ---------------------------------------------------------------- operator algebra

def apply_ops(doc, ops):
    """Apply schema operators. Returns (new_doc, [compatibility classes])."""
    new = copy.deepcopy(doc)
    compat = []
    for op in ops:
        kind = op.get("op")
        if kind == "add_facet":
            if op["name"] in new["facets"]:
                raise InvalidRequest(f"facet {op['name']} exists")
            if any(s.get("required") for s in op["props"].values()):
                raise InvalidRequest("new facets may only add optional properties (FULL compatibility)")
            new["facets"][op["name"]] = {"props": op["props"]}
            compat.append("FULL")
        elif kind == "add_type":
            if op["name"] in new["types"]:
                raise InvalidRequest(f"type {op['name']} exists")
            for f in op.get("facets", []):
                if f not in new["facets"]:
                    raise InvalidRequest(f"unknown facet {f}")
            base = op.get("extends")
            props = dict(new["types"][base]["props"]) if base else {}
            props.update(op.get("props", {}))
            new["types"][op["name"]] = {"facets": op.get("facets", []), "props": props, "extends": base}
            compat.append("FULL")
        elif kind == "add_relationship_type":
            if op["name"] in new["relationship_types"]:
                raise InvalidRequest(f"relationship type {op['name']} exists")
            new["relationship_types"][op["name"]] = {
                "from": op["from"], "to": op["to"], "cardinality": op.get("cardinality", "0..*")}
            compat.append("FULL")
        elif kind == "add_property":
            spec = op["spec"]
            if spec.get("required"):
                raise InvalidRequest("adding a required property is FORWARD-incompatible; use make_required with backfill")
            new["types"][op["type"]]["props"][op["prop"]] = spec
            compat.append("FULL")
        elif kind == "make_required":
            if not op.get("backfill"):
                raise InvalidRequest("schema.forward_incompatible_without_backfill")
            new["types"][op["type"]]["props"][op["prop"]]["required"] = True
            compat.append("FORWARD")
        elif kind == "remove_property":
            props = new["types"][op["type"]]["props"]
            if op["prop"] not in props:
                raise InvalidRequest("unknown property")
            del props[op["prop"]]
            compat.append("LOSSY")
        elif kind in ("add_rule", "replace_rule", "remove_rule"):
            if op.get("kind") not in RULE_KINDS:
                raise InvalidRequest(f"rule kind must be one of {sorted(RULE_KINDS)}")
            bucket = new.setdefault("rules", {}).setdefault(RULE_KINDS[op["kind"]], [])
            rid = op["id"] if kind == "remove_rule" else op["rule"].get("id")
            exists = any(r["id"] == rid for r in bucket)
            if kind == "add_rule" and exists:
                raise InvalidRequest(f"rule {rid} exists (use replace_rule)")
            if kind != "add_rule" and not exists:
                raise InvalidRequest(f"unknown rule {rid}")
            bucket[:] = sorted([r for r in bucket if r["id"] != rid] + ([] if kind == "remove_rule" else [op["rule"]]),
                               key=lambda r: r["id"])
            check_rules(new)
            compat.append("BEHAVIOR")      # changes future diffs, never existing data
        elif kind in ("add_query", "replace_query", "remove_query"):
            from .search import validate_query                 # shared saved queries are governed config
            queries = new.setdefault("queries", {})
            name = op["name"] if kind == "remove_query" else op["query"].get("name")
            if kind == "add_query" and name in queries:
                raise InvalidRequest(f"query {name} exists (use replace_query)")
            if kind != "add_query" and name not in queries:
                raise InvalidRequest(f"unknown query {name}")
            if kind == "remove_query":
                del queries[name]
            else:
                qd = validate_query(new, dict(op["query"]))
                qd["version"] = (queries[name].get("version", 1) + 1) if name in queries else 1
                queries[name] = qd
            compat.append("BEHAVIOR")
        elif kind == "set_group_owner":
            new.setdefault("groups", {})[op["group"]] = {"owner": op["owner"]}
            compat.append("BEHAVIOR")
        elif kind == "add_process":
            from .changes import check_process                  # stage models are governed config (docs/15)
            proc = check_process(copy.deepcopy(op.get("process")))
            key = f"{proc['id']}@{proc['version']}"
            if key in new.setdefault("processes", {}):
                raise InvalidRequest(f"process {key} exists: stage model versions are immutable, add a new version")
            new["processes"][key] = proc
            compat.append("BEHAVIOR")
        elif kind == "set_change_control":
            from .changes import check_change_control
            new["change_control"] = check_change_control(op.get("config"))
            compat.append("BEHAVIOR")
        else:
            raise InvalidRequest(f"unknown schema operator {kind}")
    new["version"] = doc["version"] + 1
    return new, compat
