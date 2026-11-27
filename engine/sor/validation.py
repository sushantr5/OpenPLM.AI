# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Invariant registry (05 §5). Deterministic rules evaluated on the post-state of a change set.

Each rule declares id, version, class and coordination class. The kernel runs every rule at commit
inside the serializable transaction; dry-run runs the same rules as advisory evidence.
"""
from .hashing import h
from . import schema as S

# Ownership registry: fact families owned by other systems (03 Q8). The SoR never writes them.
OWNERSHIP = {"cost": "ERP"}

RULES = []


def rule(rule_id, version, klass, coordination):
    def deco(fn):
        RULES.append({"id": rule_id, "version": version, "class": klass, "coordination": coordination, "fn": fn})
        return fn
    return deco


def ruleset_hash():
    return h([(r["id"], r["version"]) for r in RULES])


def _touched(ops):
    return sorted({o["id"] for o in ops if o["op"] in ("create", "set")})


@rule("shape", "1.0", "V1", "F")
def shape(ctx):
    out = []
    for eid in _touched(ctx.ops):
        meta = ctx.view.meta(eid)
        props = {k: v for k, v in ctx.view.props(eid, record=False).items() if v is not None}
        for rid, msg in S.validate_props(ctx.view.schema(), meta["type"], props):
            out.append((rid, eid, msg))
    return out


@rule("reference.immutable", "1.0", "V1", "F")
def reference_immutable(ctx):
    """A relationship's references are its identity: re-pointing one is a new relationship (create it), so an
    edit can never move a file, comment or usage out from under the authority that governed it."""
    out = []
    doc = ctx.view.schema()
    for o in ctx.ops:
        if o["op"] != "set" or o["id"] in ctx.view.created or o["prop"] in ("program", "plant"):
            continue
        type_ = ctx.view.meta(o["id"])["type"]
        if S.prop_spec(doc, type_, o["prop"]).get("type") == "ref":
            before = ctx.view.db_props(o["id"]).get(o["prop"])
            if before is not None and before != o["value"]:
                out.append(("reference.immutable", o["id"], f"{type_}.{o['prop']} cannot be re-pointed"))
    return out


@rule("citation.required", "1.0", "V1", "F")
def citation_required(ctx):
    out = []
    if not ctx.has_agent:
        return out
    doc = ctx.view.schema()
    for o in ctx.ops:
        if o["op"] != "set":
            continue
        spec = S.prop_spec(doc, ctx.view.meta(o["id"])["type"], o["prop"])
        if spec.get("citation_required") and not o.get("cited"):
            out.append(("citation.required", o["id"], f"agent-authored {o['prop']} needs a citation"))
    return out


@rule("ownership", "1.0", "V2", "F")
def ownership(ctx):
    return [("ownership", o["id"], f"{o['prop']} is owned by {OWNERSHIP[o['prop']]}; change it there")
            for o in ctx.ops if o["op"] == "set" and o["prop"] in OWNERSHIP and not ctx.bootstrap]


@rule("unique.part_number", "1.0", "V2", "C")
def unique_pn(ctx):
    out = []
    for o in ctx.ops:
        if o["op"] == "pn":
            owner = ctx.kernel.pn_owner(o["domain"], o["pn"])
            if owner is not None and owner != o["id"]:
                out.append(("unique.part_number", o["id"], "part number not available"))
    return out


@rule("reference", "1.0", "V2", "C")
def references(ctx):
    out = []
    for eid in _touched(ctx.ops):
        meta = ctx.view.meta(eid)
        if meta["type"] != "Usage":
            continue
        p = ctx.view.props(eid, record=False)
        parent_meta = ctx.view.meta(p["parent"])
        if parent_meta is None:
            out.append(("reference.exists", eid, "usage parent does not exist"))
            continue
        child = p["child"]
        if child.startswith("rel:"):
            if ctx.view.release(child[4:]) is None:
                out.append(("reference.exists", eid, f"release {child} does not exist"))
            continue
        child_meta = ctx.view.meta(child)
        if child_meta is None:
            out.append(("reference.exists", eid, "usage child does not exist"))
            continue
        if child_meta["domain"] != parent_meta["domain"]:
            out.append(("reference.release_only", eid, "cross-domain references must target a release"))
        if p["view"].startswith("manufacturing@") and child_meta["type"] != "ManufacturingKit":
            out.append(("reference.release_only", eid, "MBOM usages must reference released EBOM items (rel:...)"))
    return out


@rule("representation.blob", "1.0", "V2", "F")
def representation_blob(ctx):
    from . import enterprise as EN
    out = []
    for eid in _touched(ctx.ops):
        if ctx.view.meta(eid)["type"] == "Representation":
            p = ctx.view.props(eid, record=False)
            meta = EN.blob_meta(ctx.kernel, p.get("content_hash") or "")
            if meta is None:
                out.append(("representation.blob", eid, "referenced file content does not exist"))
            elif p.get("size") not in (None, meta["size"]):
                out.append(("representation.blob", eid, "recorded size differs from stored content"))
    return out


@rule("structure.qty", "1.0", "V3", "F")
def qty_positive(ctx):
    out = []
    for eid in _touched(ctx.ops):
        if ctx.view.meta(eid)["type"] == "Usage":
            q = ctx.view.props(eid, record=False).get("qty")
            if not isinstance(q, (int, float)) or q <= 0:
                out.append(("structure.qty", eid, "quantity must be positive"))
    return out


@rule("structure.acyclic", "1.0", "V3", "C")
def acyclic(ctx):
    out = []
    for eid in _touched(ctx.ops):
        if ctx.view.meta(eid)["type"] != "Usage":
            continue
        p = ctx.view.props(eid, record=False)
        if p.get("status") == "obsolete" or p["child"].startswith("rel:"):
            continue
        if p["child"] == p["parent"] or p["parent"] in ctx.kernel.descendants_in(ctx.view, p["child"], p["view"]):
            out.append(("structure.acyclic", eid, f"usage would make {p['parent']} a descendant of itself"))
    return out


def _units(p):
    lo, hi = p.get("eff_from"), p.get("eff_to")
    ok = all(v is None or (isinstance(v, int) and not isinstance(v, bool)) for v in (lo, hi))
    return (0 if lo is None else lo, 10 ** 9 if hi is None else hi) if ok else None


def _dates(p):
    lo, hi = p.get("eff_date_from"), p.get("eff_date_to")
    ok = all(v is None or S.is_date(v) for v in (lo, hi))      # malformed values are reported by the shape rule
    return (lo or "0000-01-01", hi or "9999-12-31") if ok else None


@rule("effectivity.range", "1.0", "V1", "F")
def effectivity_range(ctx):
    out = []
    for eid in _touched(ctx.ops):
        if ctx.view.meta(eid)["type"] != "Usage":
            continue
        p = ctx.view.props(eid, record=False)
        units, dates = _units(p), _dates(p)
        if units and units[0] > units[1]:
            out.append(("effectivity.range", eid, f"unit range {units[0]}..{units[1]} is empty"))
        if dates and dates[0] > dates[1]:
            out.append(("effectivity.range", eid, f"date range {dates[0]}..{dates[1]} is empty"))
    return out


@rule("effectivity.non_overlap", "1.1", "V3", "C")
def effectivity(ctx):
    out = []
    parents = set()
    for eid in _touched(ctx.ops):
        if ctx.view.meta(eid)["type"] == "Usage":
            p = ctx.view.props(eid, record=False)
            parents.add((p["parent"], p["view"]))
    for parent, view in sorted(parents):
        slots = {}
        for u in ctx.view.usages_of_parent(parent, view):
            p = ctx.view.props(u, record=False)
            units, dates = _units(p), _dates(p)
            if p.get("slot") and units and dates:
                slots.setdefault(p["slot"], []).append((u, *units, *dates))
        for slot, ranges in slots.items():
            ranges.sort(key=lambda r: (r[1], r[3]))
            for i, (u1, a1, b1, d1, e1) in enumerate(ranges):
                for (u2, a2, b2, d2, e2) in ranges[i + 1:]:
                    if a1 <= b2 and a2 <= b1 and d1 <= e2 and d2 <= e1:   # overlap in units and in dates
                        out.append(("effectivity.non_overlap", u2,
                                    f"slot {slot} overlaps {u1} for units {max(a1, a2)}..{min(b1, b2)}, "
                                    f"dates {max(d1, d2)}..{min(e1, e2)}"))
    return out


@rule("interchangeability", "1.0", "V4", "C")
def interchangeability(ctx):
    out = []
    doc = ctx.view.schema()
    for o in ctx.ops:
        if o["op"] != "set" or ctx.bootstrap:
            continue
        meta = ctx.view.meta(o["id"])
        if S.prop_spec(doc, meta["type"], o["prop"]).get("interface_defining") and \
                ctx.view.latest_release(o["id"], "engineering") is not None:
            out.append(("interchangeability.requires_new_identity", o["id"],
                        f"{o['prop']} is interface-defining on a released definition; use supersede_part"))
    return out


@rule("release.closure_accountability", "1.0", "V4/V6", "C")
def release_rules(ctx):
    out, view = [], ctx.view.with_pending()        # releases in order: a parent may pin a child released just before
    for o in ctx.ops:
        if o["op"] == "release":
            out += ctx.kernel.release_findings(view, o)
    return out


@rule("review.dispositioned", "1.0", "V4", "C")
def review_dispositioned(ctx):
    """Release gate: every review comment on the released content hash carries a disposition."""
    out = []
    for o in ctx.ops:
        if o["op"] != "release":
            continue
        for rep in ctx.view.entities_with("of", o["definition"], "Representation"):
            current = ctx.view.props(rep, record=False).get("content_hash")
            for c in ctx.view.entities_with("target", rep, "ReviewComment"):
                cp = ctx.view.props(c, record=False)
                if cp.get("content_hash") == current and cp.get("disposition") in (None, "open"):
                    out.append(("review.dispositioned", c, "open review comment on the released content"))
    return out


@rule("gate", "1.0", "V4", "C")
def gates(ctx):
    """Declared release gates (docs/12 §5): required data at a maturity step, never task status."""
    declared = ctx.view.schema().get("rules", {}).get("gates")
    out = []
    for o in ctx.ops if declared else ():
        if o["op"] != "release":
            continue
        meta, p = ctx.view.meta(o["definition"]), ctx.view.props(o["definition"], record=False)
        for g in declared:
            if g["type"] != meta["type"] or g.get("view", "engineering") != o["view"]:
                continue
            if any(p.get(k) != v for k, v in (g.get("when") or {}).items()):
                continue
            missing = [x for x in g["require"] if p.get(x) in (None, "")]
            if missing:
                out.append((f"gate:{g['id']}", o["definition"],
                            f"{p.get('part_number')} lacks {', '.join(missing)} ({g['id']}@{g['version']})"))
    return out


class RuleContext:
    def __init__(self, kernel, view, ops, has_agent, bootstrap, cs=None):
        self.kernel = kernel
        self.view = view
        self.ops = ops
        self.has_agent = has_agent
        self.bootstrap = bootstrap
        self.cs = cs              # the change set: its actor chain and the change it is bound to (docs/15)


def run(kernel, view, ops, has_agent, bootstrap=False, cs=None):
    """Findings are errors (they block) unless a rule marks one a warning: (rule, subject, message[, severity])."""
    ctx = RuleContext(kernel, view, ops, has_agent, bootstrap, cs)
    findings = []
    if not ops:                    # nothing to sign or commit: an empty change set is a mistake, not a change
        findings.append({"rule": "change.nonempty", "rule_version": 1, "subject": None, "severity": "error",
                         "message": "this change set changes nothing: add a step before checking it"})
    for r in RULES:
        for rid, subject, message, *severity in r["fn"](ctx):
            findings.append({"rule": rid, "rule_version": r["version"], "subject": subject,
                             "message": message, "severity": severity[0] if severity else "error"})
    return findings


def errors(findings):
    return [f for f in findings if f["severity"] == "error"]
