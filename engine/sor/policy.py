# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Deterministic policy decision point (PDP).

Layers modelled (04 §3): L1 relationships (Directory.has), L2 policy rules below (lifecycle-independent
here; lifecycle and immutability are kernel constants), L3 capability scope checks, L5 labels.
No probabilistic component participates (INV-20). Every decision is replayable from its inputs.
"""
from .hashing import h

POLICY_VERSION = "pdp-2026.10.25.1"
OWNER_ORG = "org:acme"


def policy_hash():
    return h(POLICY_VERSION)


def plant_of_view(view):
    if view and view.startswith("manufacturing@"):
        return "plant:" + view.split("@", 1)[1]
    return None


def humans_in(d, chain):
    return [p for p in chain if d.kind(p) in ("human", "service")]


def agents_in(d, chain):
    return [p for p in chain if d.kind(p) == "agent"]


CHANGE_TYPES = ("Change", "ChangeLine", "ChangeEvidence")


def human_can_write(d, human, ctx, intents=()):
    if d.kind(human) == "service" and d.attr(human, "bootstrap"):
        return True, "bootstrap"
    if ctx.get("kind") == "schema":
        return d.has(human, "admin", "platform"), "schema administration requires admin(platform)"
    if d.org(human) != OWNER_ORG:
        return False, "only owner-organization principals may write controlled data"
    prog = ctx.get("program")
    owned = ctx.get("owned") or {}
    for group, owner in sorted(owned.items()):         # facet ownership (docs/12 §6), in every view
        if prog is None or not d.has(human, owner, prog):
            return False, f"requires {owner}({prog}) to change the {group} facet"
    if owned and not ctx.get("unowned"):
        return True, "facet owner"
    plant = plant_of_view(ctx.get("view"))
    if ctx.get("type") in CHANGE_TYPES and prog is not None:          # change objects (docs/15)
        if d.has(human, "change_driver", prog):
            ok = ctx["type"] == "Change" and set(intents) <= {"advance_change"}
            return ok, "the change driver only advances changes"
        if not plant and d.has(human, "configuration_management", prog):
            return True, "configuration management"
    if plant:
        ok = d.has(human, "planner", plant) or d.has(human, "manufacturing_authority", plant)
        return ok, f"requires planner({plant})"
    if prog is None:
        return False, "target has no program"
    ok = d.has(human, "member", prog) or d.has(human, "design_authority", prog)
    return ok, f"requires member({prog})"


def selector_matches(sel, t):
    if sel.get("facets") is not None:                  # facet-scoped capability: owned facets only
        owned = set(t.get("owned") or {})
        if t.get("unowned") or not owned or not owned <= set(sel["facets"]):
            return False
    kind = sel.get("kind")
    if kind == "program":
        return t.get("kind") != "schema" and t.get("program") == sel["program"] and not plant_of_view(t.get("view"))
    if kind == "view":
        return t.get("view") == sel["view"] and sel["root"] in t.get("ancestors", [])
    if kind == "entities":
        ids = set(sel["ids"])
        return t.get("entity") in ids or bool(ids & set(t.get("ancestors", [])))
    if kind == "schema":
        return t.get("kind") == "schema"
    return False


def authorize_write(d, chain, intents, targets, cap_chain, now, for_commit):
    """Return {'allowed': bool, 'reasons': [...]} for a write by `chain` (actor chain)."""
    reasons = []
    humans = humans_in(d, chain)
    agents = agents_in(d, chain)
    if not humans:
        return {"allowed": False, "reasons": ["no accountable human or service in actor chain"]}
    for a in agents:
        cfg = d.agent_config(d.attr(a, "config"))
        if cfg is None:
            return {"allowed": False, "reasons": [f"{a}: unknown agent configuration"]}
        if d.attr(a, "sponsor") not in humans:
            return {"allowed": False, "reasons": [f"{a}: sponsor not in chain"]}
        for i in intents:
            if i not in cfg["ceiling"]:
                return {"allowed": False, "reasons": [f"{a}: intent {i} exceeds configuration ceiling"]}
        if for_commit and cfg["harness"] != "sor-hosted":
            return {"allowed": False, "reasons": [f"{a}: externally hosted harness may draft/propose only (autonomy <= A2)"]}
    if agents:
        if not cap_chain:
            return {"allowed": False, "reasons": ["agent write requires a purpose-bound capability"]}
        for depth, hop in enumerate(cap_chain):
            if hop["exp"] <= now:
                return {"allowed": False, "reasons": [f"capability hop {depth} expired"]}
            for i in intents:
                if i not in hop["intents"]:
                    return {"allowed": False, "reasons": [f"intent {i} not in capability hop {depth}"]}
            for t in targets:
                if not any(selector_matches(sel, t) for sel in hop["write_scope"]):
                    return {"allowed": False, "reasons": [f"target {t.get('entity') or t.get('kind')} outside capability scope (hop {depth})"]}
    for hu in humans:
        for t in targets:
            ok, why = human_can_write(d, hu, t, intents)
            if not ok:
                return {"allowed": False, "reasons": [f"{hu}: {why}"]}
    for t in targets:
        if "itar" in (t.get("labels") or []):
            for hu in humans:
                if d.kind(hu) == "human" and not d.attr(hu, "us_person", False):
                    return {"allowed": False, "reasons": [f"{hu}: itar-labelled target requires US-person status"]}
            for a in agents:
                if not d.agent_config(d.attr(a, "config"))["itar_allowed"]:
                    return {"allowed": False, "reasons": [f"{a}: configuration not cleared for itar"]}
    reasons.append("all layers permit")
    return {"allowed": True, "reasons": reasons}


def read_tier(d, chain, props):
    """'content' or 'hidden' (hidden is indistinguishable from not found)."""
    labels = props.get("labels") or []
    for p in humans_in(d, chain):
        if d.kind(p) == "service":
            continue
        if "itar" in labels and not d.attr(p, "us_person", False):
            return "hidden"
        org = d.org(p)
        if org != OWNER_ORG:
            pn = props.get("part_number")
            if pn is None or pn not in d.visible_part_numbers(org):
                return "hidden"
    for a in agents_in(d, chain):
        cfg = d.agent_config(d.attr(a, "config"))
        if "itar" in labels and not (cfg and cfg["itar_allowed"]):
            return "hidden"
    return "content"


def redacted_props(d, chain):
    """Property groups hidden from this chain (property-level protection)."""
    for p in humans_in(d, chain):
        if d.kind(p) == "human" and d.org(p) != OWNER_ORG:
            return {"cost"}
    return set()


def recipient_may_receive(d, recipient, labels):
    """Recipient-bound release check for derived outputs (INV-17)."""
    if "itar" in labels and not d.attr(recipient, "us_person", False):
        return False
    return True


def approval_qualified(d, approver, qualification):
    rel, obj = qualification
    if rel == "member":
        return d.has(approver, "member", obj) or d.has(approver, "design_authority", obj)
    return d.has(approver, rel, obj)
