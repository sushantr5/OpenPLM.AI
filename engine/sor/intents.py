# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Intent catalog: typed engineering operations (03 Q12).

Each intent executes against a View (base snapshot + overlay of earlier intents in the change set) and
emits ops. Created entity ids are derived from (change set, intent index, local name), so replay on a
new base is deterministic. Preconditions raise PreconditionFailed: Rejected while drafting, Conflicted on
replay. Optional generic preconditions: params["expects"] = {"<ref>.<prop>": value}.
"""
import datetime

from .errors import PreconditionFailed, InvalidRequest
from .hashing import h
from . import enterprise as EN
from . import policy as P
from . import schema as S


class IntentContext:
    def __init__(self, view, cs, index, kernel):
        self.view = view
        self.cs = cs
        self.index = index
        self.k = kernel
        self.ops = []
        self._dir = None

    def new_id(self, local):
        return "e:" + h(self.cs["id"], self.index, local)[:16]

    def emit(self, op):
        self.ops.append(op)
        self.view.apply(op)

    def create(self, type_, props, cited=None, local=None, domain=None):
        eid = self.new_id(local or f"{type_}:{len(self.ops)}")
        self.emit({"op": "create", "id": eid, "type": type_, "domain": domain or self.cs["domain"]})
        for key in sorted(props):
            if props[key] is not None:
                self.emit({"op": "set", "id": eid, "prop": key, "value": props[key],
                           "cited": (cited or {}).get(key)})
        return eid

    def set(self, eid, prop, value, cited=None):
        self.emit({"op": "set", "id": eid, "prop": prop, "value": value, "cited": cited})

    def readable(self, eid):
        """Write-path mediation: an entity the actor chain may not read is unknown, exactly as on the read path,
        so drafting an intent is no oracle for hidden items (docs/16 §6)."""
        if self.cs["chain"] == ["svc:bootstrap"]:
            return True
        if self._dir is None:
            self._dir = self.k.directory()
        return self.k._visible(self._dir, self.cs["chain"], self.view, eid)

    def ref(self, ref):
        if not isinstance(ref, str):
            raise PreconditionFailed("reference must be a string")
        if ref.startswith("rel:"):
            rel = self.view.release(ref[4:])
            self.require(rel is not None and self.readable(rel["definition"]), f"unknown release {ref}")
            return ref
        if ref.startswith("e:"):
            self.require(self.view.meta(ref) is not None and self.readable(ref), f"unknown entity {ref}")
            return ref
        eid = self.view.find_by_pn(ref)
        self.require(eid is not None and self.readable(eid), f"unknown part number {ref}")
        return eid

    def release(self, tag):
        """A release the actor chain may read, or 'unknown': release tags are guessable, so they get the same
        mediation as part numbers."""
        rel = self.view.release(tag) if isinstance(tag, str) else None
        self.require(rel is not None and self.readable(rel["definition"]), f"reference.release_only: {tag} is not a release")
        return rel

    def entity(self, ref):
        """A reference that must name an entity (not a release)."""
        eid = self.ref(ref)
        self.require(not eid.startswith("rel:"), f"{ref} is a release reference; an entity is required")
        return eid

    def require(self, cond, message, **details):
        if not cond:
            raise PreconditionFailed(message, **details)


# ------------------------------------------------------------------------------------ intents

def create_part(ix, p):
    type_ = p["type"]
    doc = ix.view.schema()
    tdef = doc["types"].get(type_)
    ix.require(tdef is not None, f"shape.unknown_type: {type_}")
    ix.require(not tdef.get("system"), f"{type_} cannot be created directly")
    props = dict(p.get("assertions", {}))
    props.update({"part_number": p["part_number"], "program": p.get("program"),
                  "labels": p.get("labels"), "plant": p.get("plant")})
    eid = ix.create(type_, props, cited=p.get("citations"), local=p["part_number"],
                    domain=p.get("domain"))
    ix.emit({"op": "pn", "domain": p.get("domain") or ix.cs["domain"], "pn": p["part_number"], "id": eid})
    return eid


MANAGED_TYPES = ("Representation", "ReviewComment")     # changed only through their dedicated intents


def set_attributes(ix, p):
    eid = ix.entity(p["entity"])
    type_ = ix.view.meta(eid)["type"]
    ix.require(type_ not in MANAGED_TYPES, f"{type_} is changed only through its dedicated intents")
    ix.view.record(eid, p["assertions"])  # approvals bind to the state of the facets being edited
    for key in sorted(p["assertions"]):
        ix.set(eid, key, p["assertions"][key], (p.get("citations") or {}).get(key))


CORE_USAGE_PROPS = ("parent", "child", "view", "qty", "slot", "eff_from", "eff_to", "eff_date_from", "eff_date_to",
                    "station", "source")


def add_usage(ix, p):
    parent = ix.ref(p["parent"])
    child = ix.ref(p["child"])
    extra = dict(p.get("properties") or {})               # tenant-defined BOM-line properties (schema-checked)
    ix.require(not set(extra) & set(CORE_USAGE_PROPS), "properties may not override core usage fields")
    props = {"parent": parent, "child": child, "view": p.get("view", "engineering"), "qty": p["qty"],
             "slot": p.get("slot"), "eff_from": p.get("eff_from"), "eff_to": p.get("eff_to"),
             "eff_date_from": p.get("eff_date_from"), "eff_date_to": p.get("eff_date_to"),
             "station": p.get("station")}
    ix.require(p.get("source") in (None, "manual"), "source may only be 'manual' (a line no CAD model takes over); "
                                                  "CAD-owned lines come from sync_cad_structure")
    props["source"] = p.get("source")
    props.update(extra)
    local = f"usage:{parent}:{child}:{p.get('slot')}:{p.get('eff_from')}"
    if p.get("eff_date_from") is not None:
        local += f":{p['eff_date_from']}"
    return ix.create("Usage", props, local=local)


def remove_usage(ix, p):
    u = ix.ref(p["usage"])
    ix.require(ix.view.meta(u)["type"] == "Usage", "not a usage")
    ix.set(u, "status", "obsolete")


def change_effectivity(ix, p):
    """Unit range and date range are independent pairs: passing either key of a pair sets that whole pair."""
    u = ix.entity(p["usage"])
    ix.require(ix.view.meta(u)["type"] == "Usage", "not a usage")
    if "eff_from" in p or "eff_to" in p or not ({"eff_date_from", "eff_date_to"} & set(p)):
        ix.set(u, "eff_from", p.get("eff_from"))
        ix.set(u, "eff_to", p.get("eff_to"))
    if {"eff_date_from", "eff_date_to"} & set(p):
        ix.set(u, "eff_date_from", p.get("eff_date_from"))
        ix.set(u, "eff_date_to", p.get("eff_date_to"))


def _supersede_by_date(ix, p, old, new):
    start = p["eff_date_from"]
    ix.require(S.is_date(start), "eff_date_from must be a date YYYY-MM-DD")
    day_before = (datetime.date.fromisoformat(start) - datetime.timedelta(days=1)).isoformat()
    found = 0
    for parent_ref in p["parents"]:
        parent = ix.ref(parent_ref)
        for u in ix.view.usages_of_parent(parent, "engineering"):
            up = ix.view.props(u)
            if up["child"] != old:
                continue
            if up.get("eff_date_to") is not None and up["eff_date_to"] < start:
                continue
            ix.require(up.get("eff_date_from") is None or up["eff_date_from"] < start,
                       f"the usage of {p['old']} only starts on {up.get('eff_date_from')}")
            found += 1
            ix.set(u, "eff_date_to", day_before)
            ix.create("Usage", {"parent": parent, "child": new, "view": "engineering", "qty": up["qty"],
                                "slot": up.get("slot"), "eff_from": up.get("eff_from"), "eff_to": up.get("eff_to"),
                                "eff_date_from": start, "eff_date_to": up.get("eff_date_to")},
                      local=f"supersede:{u}")
    return found


def supersede_part(ix, p):
    old, new = ix.ref(p["old"]), ix.ref(p["new"])
    ix.require(ix.view.latest_release(old, "engineering") is not None, "supersede requires a released old part")
    ix.require(("eff_from" in p) != ("eff_date_from" in p), "give exactly one of eff_from (unit) or eff_date_from (date)")
    if "eff_date_from" in p:
        found = _supersede_by_date(ix, p, old, new)
        ix.require(found > 0, "no active usage of the old part in the given parents")
        ix.create("Lineage", {"kind": "supersedes", "old": old, "new": new,
                              "interchangeability": p.get("interchangeability", "NONE")}, local="lineage")
        return
    eff_from = p["eff_from"]
    found = 0
    for parent_ref in p["parents"]:
        parent = ix.ref(parent_ref)
        for u in ix.view.usages_of_parent(parent, "engineering"):
            up = ix.view.props(u)
            if up["child"] != old:
                continue
            if up.get("eff_to") is not None and up["eff_to"] < eff_from:
                continue
            found += 1
            ix.set(u, "eff_to", eff_from - 1)
            ix.create("Usage", {"parent": parent, "child": new, "view": "engineering", "qty": up["qty"],
                                "slot": up.get("slot"), "eff_from": eff_from, "eff_to": up.get("eff_to")},
                      local=f"supersede:{u}")
    ix.require(found > 0, "no active usage of the old part in the given parents")
    ix.create("Lineage", {"kind": "supersedes", "old": old, "new": new,
                          "interchangeability": p.get("interchangeability", "NONE")}, local="lineage")


def add_relationship(ix, p):
    doc = ix.view.schema()
    rt = doc["relationship_types"].get(p["rel_type"])
    ix.require(rt is not None, f"unknown relationship type {p['rel_type']}")
    frm, to = ix.ref(p["from"]), ix.ref(p["to"])
    ix.require(ix.view.meta(frm)["type"] in rt["from"], "relationship source type not allowed")
    ix.require(ix.view.meta(to)["type"] in rt["to"], "relationship target type not allowed")
    return ix.create("Relationship", {"rel_type": p["rel_type"], "from": frm, "to": to},
                     local=f"rel:{p['rel_type']}:{frm}:{to}")


def add_characteristic(ix, p):
    d = ix.ref(p["definition"])
    return ix.create("Characteristic", {"definition": d, "name": p["name"], "nominal": p["nominal"],
                                        "tolerance": p.get("tolerance"), "method": p.get("method")},
                     local=f"char:{d}:{p['name']}")


def allocate(ix, p):
    tag = p["ebom_release"]
    ix.release(tag)
    flat = ix.k.flatten_release(tag)
    ix.require(p["ebom_usage"] in {f["usage"] for f in flat}, "EBOM usage not in release")
    mu = ix.ref(p["mbom_usage"])
    return ix.create("Allocation", {"mbom_usage": mu, "ebom_release": tag, "ebom_usage": p["ebom_usage"]},
                     local=f"alloc:{mu}:{p['ebom_usage']}")


def derive_mbom(ix, p):
    """Desired-state intent: make a plant MBOM account for an EBOM release under the plant's rules.

    First run: builds kit usages, MBOM lines (pinned to released EBOM items) and allocations. Re-run against a
    newer EBOM release: unchanged lines stay; quantity, station, find number and effectivity are updated in
    place; a line whose pinned release changed is replaced; lines whose EBOM usage disappeared are obsoleted;
    allocations to the new release are recorded. Plant-only lines (no allocation) are left untouched.
    """
    root = ix.entity(p["root"])
    view = "manufacturing@" + p["plant"]
    tag = p["ebom_release"]
    rel = ix.release(tag)
    hidden = [u for u in rel["manifest"]["usages"] if u["parent"] == rel["definition"] and u.get("pin")
              and not ix.readable(ix.view.release(u["pin"])["definition"])]
    ix.require(not hidden, "the release has lines you may not read: someone cleared to read them derives this MBOM")
    kit_usage, parents = {}, [root]
    for u in ix.view.usages_of_parent(root, view):
        child = ix.view.props(u)["child"]
        if (ix.view.meta(child) or {}).get("type") == "ManufacturingKit":
            kit_usage[child] = u
            parents.append(child)
    lines = {}                                  # EBOM usage -> current MBOM line accounting for it
    for parent in parents:
        for u in sorted(ix.view.usages_of_parent(parent, view)):
            for a in ix.view.entities_with("mbom_usage", u, "Allocation"):
                lines.setdefault(ix.view.props(a)["ebom_usage"], u)
    wanted = set()
    for usage in rel["manifest"]["usages"]:
        if usage["parent"] != rel["definition"]:
            continue
        wanted.add(usage["usage"])
        child_pn = ix.k.release_part_number(usage["pin"])
        rule = p["rules"].get(child_pn)
        ix.require(rule is not None, f"no plant rule for {child_pn}")
        if rule.startswith("@station:"):
            parent, station = root, rule.split(":", 1)[1]
        else:
            kit = ix.entity(rule)
            if kit not in kit_usage:
                kit_usage[kit] = ix.create("Usage", {"parent": root, "child": kit, "view": view, "qty": 1},
                                           local=f"kit:{kit}")
            parent, station = kit, None
        desired = {"qty": usage["qty"], "station": station, "slot": usage.get("slot"),
                   "eff_from": usage.get("eff_from"), "eff_to": usage.get("eff_to"),
                   "eff_date_from": usage.get("eff_date_from"), "eff_date_to": usage.get("eff_date_to")}
        mu = lines.get(usage["usage"])
        if mu is not None:
            cur = ix.view.props(mu)
            if cur["parent"] != parent or cur["child"] != "rel:" + usage["pin"]:
                ix.set(mu, "status", "obsolete")          # identity changed (new pin or kit): replace the line
                mu = None
            else:
                for key, value in desired.items():
                    if cur.get(key) != value:
                        ix.set(mu, key, value)
        if mu is None:
            mu = ix.create("Usage", dict(desired, parent=parent, child="rel:" + usage["pin"], view=view),
                           local=f"mbom:{usage['usage']}")
        if not any(ix.view.props(a, record=False)["ebom_release"] == tag
                   for a in ix.view.entities_with("mbom_usage", mu, "Allocation")):
            ix.create("Allocation", {"mbom_usage": mu, "ebom_release": tag, "ebom_usage": usage["usage"]},
                      local=f"alloc:{usage['usage']}")
    for ebom_usage, mu in sorted(lines.items()):
        if ebom_usage not in wanted:
            ix.set(mu, "status", "obsolete")


def release(ix, p):
    d = ix.entity(p["definition"])
    view = p.get("view", "engineering")
    nodes = [d]
    if view.startswith("manufacturing@"):               # kits are inside the MBOM release manifest
        nodes += sorted(n for n in ix.k.descendants_in(ix.view, d, view)
                        if (ix.view.meta(n) or {}).get("type") == "ManufacturingKit")
    for n in nodes:
        for r in ix.view.entities_with("of", n, "Representation"):
            ix.view.props(r)    # approvals bind to the released file content via the read set (docs/11 §3)
    ix.emit({"op": "release", "definition": d, "view": view,
             "accountable_to": p.get("accountable_to")})


def link_external(ix, p):
    e = ix.ref(p["entity"])
    return ix.create("ExternalLink", {"entity": e, "system": p["system"], "external_id": p["external_id"]},
                     local=f"ext:{e}:{p['system']}:{p['external_id']}")


def ingest_external(ix, p):
    doc = ix.ref(p["document"])
    if ix.view.props(doc).get("external"):
        ix.emit({"op": "taint", "source": doc})


def schema_change(ix, p):
    try:
        S.apply_ops(ix.view.schema(), p["ops"])
    except InvalidRequest as e:
        raise PreconditionFailed(e.message)
    ix.emit({"op": "schema", "ops": p["ops"]})


def revert(ix, p):
    ops = ix.k.committed_ops(p["change_set"]) if isinstance(p.get("change_set"), str) else None
    touched = {o.get("id") or o.get("definition") for o in ops or [] if o["op"] in ("create", "set", "release")}
    ix.require(ops is not None and all(ix.readable(e) for e in touched if ix.view.meta(e)),
               "unknown or uncommitted change set")
    csn = ix.k.commit_csn(p["change_set"])
    created = {o["id"] for o in ops if o["op"] == "create"}
    conflicts = []
    for o in ops:
        if o["op"] == "set" and o["id"] not in created:
            current = ix.view.get(o["id"], o["prop"])
            if current != o["value"]:
                conflicts.append({"entity": o["id"], "prop": o["prop"], "expected": o["value"], "actual": current})
    snapshot = ix.k.view(csn)
    for eid in sorted(created):
        if ix.view.props(eid) != snapshot.props(eid, record=False):
            later = ix.k.modified_after(eid, csn)
            conflicts.append({"entity": eid, "dependent_change_set": later and later["change_set"]})
    if conflicts:
        raise PreconditionFailed("dependent changes since the reverted commit", conflicts=conflicts)
    for o in ops:
        if o["op"] == "set" and o["id"] not in created:
            ix.set(o["id"], o["prop"], ix.k.value_before(o["id"], o["prop"], csn))
    for eid in sorted(created):
        ix.set(eid, "status", "obsolete")


# ------------------------------------------------------------------ documents, reviews, CAD (docs/11)
FILE_ROLES = ("native", "rendition", "markup", "evidence", "attachment")


def _possessed(ix, digest):
    """Knowing a hash is not authority: someone in the chain must have uploaded the bytes, or be able to read them."""
    meta = EN.blob_meta(ix.k, digest)
    ix.require(meta is not None and EN.may_use_blob(ix.k, digest, ix.cs["chain"]),
               "file content not available to this actor: upload it first")
    return meta


def _references(ix, refs):
    """CAD closure: the component files a model references, each pinned by content hash (docs/18 §5.4)."""
    out = []
    for r in refs or []:
        rep = ix.entity(r["representation"])
        ix.require((ix.view.meta(rep) or {}).get("type") == "Representation", "a reference names a file representation")
        ix.require(isinstance(r.get("content_hash"), str) and len(r["content_hash"]) == 64,
                   "a reference pins the component file's content hash")
        out.append({"representation": rep, "content_hash": r["content_hash"]})
    return sorted(out, key=lambda x: x["representation"]) or None


def attach_file(ix, p):
    owner = ix.entity(p["entity"])
    meta = _possessed(ix, p["content_hash"])
    role = p.get("role", "attachment")
    ix.require(role in FILE_ROLES, f"unknown file role {role}")
    return ix.create("Representation", {
        "of": owner, "role": role, "format": p["format"], "name": p.get("name"), "content_hash": p["content_hash"],
        "size": meta["size"], "relationship": p.get("relationship", "attachment"),
        "derived_from": p.get("derived_from"), "recipe": p.get("recipe"),
        "references": _references(ix, p.get("references"))},
        local=f"rep:{owner}:{p.get('name')}:{role}")


def update_file(ix, p):
    rep = ix.entity(p["representation"])
    ix.require(ix.view.meta(rep)["type"] == "Representation", "not a representation")
    props = ix.view.props(rep)
    meta = _possessed(ix, p["content_hash"])
    if props["role"] == "native":
        # Non-mergeable files: drafting needs the edit lease. Once the change set left draft it is re-run at every
        # review, signature and commit, possibly long after the lease expired or the agent's run ended; it stays
        # valid unless someone else has taken the lease since (then their edit and this one would collide).
        lease = EN.lease_holder(ix.k, rep)
        if ix.cs.get("state", "Draft") == "Draft":
            ix.require(lease is not None and lease["holder"] == ix.cs["principal"],
                       "native authored files are non-mergeable: the edit lease is required")
        else:
            ix.require(lease is None or lease["holder"] == ix.cs["principal"],
                       f"the file was checked out by {lease and lease['holder']} after this change set was drafted")
    ix.set(rep, "content_hash", p["content_hash"])
    ix.set(rep, "size", meta["size"])
    for key in ("recipe", "derived_from"):
        if key in p:
            ix.set(rep, key, p[key])
    if "references" in p:
        ix.set(rep, "references", _references(ix, p["references"]))


def add_review_comment(ix, p):
    rep = ix.entity(p["target"])
    ix.require(ix.view.meta(rep)["type"] == "Representation", "comments anchor to a file representation")
    anchor = ix.view.props(rep)["content_hash"]
    return ix.create("ReviewComment", {"target": rep, "content_hash": anchor, "page": p.get("page"),
                                       "region": p.get("region"), "text": p["text"], "disposition": "open"},
                     local=f"cmt:{rep}:{h(p['text'])[:12]}")


def disposition_comment(ix, p):
    c = ix.entity(p["comment"])
    ix.require(ix.view.meta(c)["type"] == "ReviewComment", "not a review comment")
    ix.require(p["disposition"] in ("accepted", "rejected", "deferred"), "invalid disposition")
    ix.set(c, "disposition", p["disposition"])
    ix.set(c, "disposition_reason", p.get("reason"))


def sync_cad_structure(ix, p):
    """Desired state: the engineering lines a CAD model owns follow its components (docs/18 §5.3). Lines added by
    hand (a bag of bolts, adhesive, software) are never touched; a manual line for a component the model now contains
    is adopted rather than duplicated (a line marked source "manual", such as a spares bag, is never taken over; two
    candidates are refused as ambiguous). Lines whose effectivity ends (the old part of a supersede) are the record's history, not the model's
    current state, and are left alone."""
    d = ix.entity(p["definition"])
    current, manual = {}, {}
    for u in sorted(ix.view.usages_of_parent(d, "engineering")):
        up = ix.view.props(u)
        if up.get("status") == "obsolete" or not _open_ended(up):
            continue
        (current if up.get("source") == "cad" else manual).setdefault(up["child"], []).append(u)
    wanted = {}
    for comp in p["components"]:
        child = ix.ref(comp["child"])
        ix.require(child not in wanted, f"component {comp['child']} listed twice; give its total quantity")
        wanted[child] = comp
    for child, comp in wanted.items():
        if child not in current and child in manual:
            plain = [u for u in manual[child] if ix.view.props(u).get("source") != "manual"]
            ix.require(len(plain) <= 1, f"{comp['child']} has {len(plain)} hand-made lines; which one the model owns is "
                                        f"ambiguous: remove the extra lines, or mark lines the model must leave alone "
                                        f"as source 'manual'")
            if plain:                               # adopt the hand-made line: the model owns it now
                current[child] = plain
                ix.set(plain[0], "source", "cad")
        if child in current:
            keep, *extra = current[child]          # one usage per component carries the CAD quantity
            if ix.view.props(keep)["qty"] != comp["qty"]:
                ix.set(keep, "qty", comp["qty"])
            for u in extra:
                ix.set(u, "status", "obsolete")
        else:
            ix.create("Usage", {"parent": d, "child": child, "view": "engineering", "qty": comp["qty"],
                                "slot": comp.get("slot"), "source": "cad"}, local=f"cad:{d}:{child}")
    for child, usages in current.items():
        if child not in wanted:
            for u in usages:
                ix.set(u, "status", "obsolete")


def _open_ended(up):
    """A line with no end of effectivity: the latest design, which the model describes. Lines that end (the old part
    of a supersede, up to a unit or a date) are history and stay as they are. Independent of the clock, so a replay
    decides the same way."""
    return up.get("eff_to") is None and up.get("eff_date_to") is None


def accept_extracted_properties(ix, p):
    """Values extracted from an authored file enter with derivation provenance as their citation."""
    d = ix.entity(p["definition"])
    src = p["derived_from"]
    reps = [r for r in ix.view.entities_with("of", d, "Representation")
            if ix.view.props(r).get("content_hash") == src]
    ix.require(reps, "derived_from must be the content of a representation of this definition")
    cite = f"derived:{p['tool']}:{src[:16]}"
    for key in sorted(p["properties"]):
        ix.set(d, key, p["properties"][key], cite)


CATALOG = {
    "create_part": create_part, "set_attributes": set_attributes, "add_usage": add_usage,
    "remove_usage": remove_usage, "change_effectivity": change_effectivity, "supersede_part": supersede_part,
    "add_relationship": add_relationship, "add_characteristic": add_characteristic, "allocate": allocate,
    "derive_mbom": derive_mbom, "release": release, "link_external": link_external,
    "ingest_external": ingest_external, "schema_change": schema_change, "revert": revert,
    "attach_file": attach_file, "update_file": update_file, "add_review_comment": add_review_comment,
    "disposition_comment": disposition_comment, "sync_cad_structure": sync_cad_structure,
    "accept_extracted_properties": accept_extracted_properties,
}
from . import changes as _changes  # noqa: E402  change objects and transitions (docs/15)
CATALOG.update(_changes.INTENTS)


def _effect_value(name, spec, props):
    if name == "default":
        return spec["value"] if props.get(spec["prop"]) is None else None
    if name == "copy":
        return props.get(spec["from"])
    fields = S.template_fields(spec["text"])
    if any(props.get(f) is None for f in fields):
        return None
    return spec["text"].format_map({f: props[f] for f in fields})


def derive(ix):
    """Derivation rules (docs/12 §3): same entity, closed vocabulary, one pass, provenance in the diff.

    Rule ops are ordinary ops of this intent: authorized as the actor's change, bound by the approval and
    replayed at commit. Registration forbids chains, so the pass is order-independent.
    """
    rules = ix.view.schema().get("rules", {}).get("derivations")
    if not rules:
        return
    created = {o["id"] for o in ix.ops if o["op"] == "create"}
    written = {}
    for o in ix.ops:
        if o["op"] == "set":
            written.setdefault(o["id"], set()).add(o["prop"])
    for eid in sorted(created | set(written)):
        meta = ix.view.meta(eid)
        props = ix.view.props(eid, record=False)
        for r in rules:
            if r["type"] != meta["type"]:
                continue
            if (r["on"] == "create" and eid not in created) or \
                    (r["on"] == "set" and not written.get(eid, set()) & set(r["props"])):
                continue
            if any(props.get(k) != v for k, v in (r.get("when") or {}).items()):
                continue
            used = set(r.get("when") or {}) | {s for e in r["effects"] for n, sp in e.items()
                                               for s in ([sp["from"]] if n == "copy" else
                                                         S.template_fields(sp["text"]) if n == "template" else [])}
            ix.view.record(eid, used)
            for effect in r["effects"]:
                (name, spec), = effect.items()
                value = _effect_value(name, spec, props)
                if value is not None and props.get(spec["prop"]) != value:
                    ix.set(eid, spec["prop"], value, f"rule:{r['id']}@{r['version']}")


def execute(view, cs, intents, kernel):
    """Run all intents in order on `view`. Returns the emitted ops."""
    return [op for chunk in execute_detailed(view, cs, intents, kernel) for op in chunk]


def execute_detailed(view, cs, intents, kernel):
    """Like execute, but returns one list of ops per intent."""
    per_intent = []
    for index, intent in enumerate(intents):
        fn = CATALOG.get(intent["intent"])
        if fn is None:
            raise InvalidRequest(f"unknown intent {intent['intent']}")
        ix = IntentContext(view, cs, index, kernel)
        for key, expected in (intent["params"].get("expects") or {}).items():
            ref, prop = key.rsplit(".", 1)
            if cs["chain"] != ["svc:bootstrap"] and prop in P.redacted_props(kernel.directory(), cs["chain"]):
                raise PreconditionFailed(f"no precondition on {prop}: you may not read it")   # no value oracle
            actual = view.get(ix.ref(ref), prop)
            if actual != expected:
                raise PreconditionFailed("precondition changed", ref=ref, prop=prop,
                                         expected=expected, actual=actual, intent_index=index)
        fn(ix, intent["params"])
        derive(ix)
        per_intent.append(ix.ops)
    return per_intent
