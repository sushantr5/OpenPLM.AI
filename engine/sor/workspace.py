# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Principal-facing work views for a user interface (docs/16): inbox, drafts, a reviewer's view of what they sign,
changes, releases, activity, team work and agent capabilities.

Every function takes the reading principal and mediates as the kernel's own reads do: an entity the reader may not
see is absent, and a list never reveals that something hidden exists. A UI built on these holds no authority of its
own: writes still go through change sets, approvals and commit; these functions only read.
"""
import json
import re

from . import changes as CH
from . import enterprise as EN
from . import policy as P
from . import schema as S
from . import validation as V
from .errors import Denied, NotFound, PreconditionFailed
from .hashing import h

OPEN = ("Draft", "Proposed", "UnderReview", "Approved", "Stale", "Conflicted")


def _ctx(k, principal):
    return k.directory(), k.read_chain(principal), k.view()


def _change_no(k, d, chain, view, cid):
    """A change's number, only for a reader who may see the change (a hidden ECN is not named anywhere)."""
    if not cid or not view.meta(cid) or not k._visible(d, chain, view, cid):
        return None
    return view.props(cid, record=False).get("part_number")


def _visible_pns(k, d, chain, view, pns):
    """Part numbers the reader may see; a hidden one is dropped (impact lists name ancestors, docs/17 §6)."""
    out = []
    for pn in pns:
        eid = pn if str(pn).startswith("e:") else view.find_by_pn(pn)
        if eid and view.meta(eid) and k._visible(d, chain, view, eid):
            out.append(pn)
    return out


def _label(view, eid):
    if eid.startswith("rel:"):
        return eid[4:]
    p = view.props(eid, record=False)
    return p.get("part_number") or p.get("name") or eid


def _namer(k, d, chain, view):
    """Readable names for what a reviewer sees (review finding: an MBOM diff was a wall of ids). A BOM line reads
    "A-10 → P-200 ×2 @ B-1", an allocation names the two lines it ties, a pinned release "P-200 rev A". Mediated:
    anything the reader may not see is "a hidden item", never its number."""
    cache = {}

    def visible(eid):
        return bool(view.meta(eid)) and k._visible(d, chain, view, eid)

    def name(value, depth=0):
        if not isinstance(value, str):
            return None
        if value in cache:
            return cache[value]
        out = None
        if value.startswith("rel:"):
            parts = value[4:].rsplit(":", 2)
            rel = k.release_row(value[4:])
            if rel is not None and not visible(rel["definition"]):
                out = "a hidden item"
            elif len(parts) == 3:
                out = f"{parts[0]} rev {parts[2]}" + ("" if parts[1] == "engineering" else f" ({parts[1]})")
        elif value.startswith("e:") and view.meta(value):
            if not visible(value):
                out = "a hidden item"
            else:
                t, p = view.meta(value).get("type"), view.props(value, record=False)
                if t == "Usage" and depth < 2:
                    where = f" @ {p['station']}" if p.get("station") else ""
                    out = f"{name(p.get('parent'), depth + 1)} → {name(p.get('child'), depth + 1)} ×{p.get('qty', 1)}{where}"
                elif t == "Allocation" and depth < 2:
                    out = f"{name(p.get('ebom_usage'), depth + 1)} ⇒ {name(p.get('mbom_usage'), depth + 1)}"
                else:
                    out = p.get("part_number") or p.get("name") or value
        cache[value] = out
        return out
    return name


def _summary(k, cs, state, view, d, chain):
    change = cs.get("change")
    return {"change_set": cs["id"], "state": state, "purpose": cs.get("purpose"), "principal": cs["principal"],
            "chain": cs["chain"], "intents": [i["intent"] for i in cs.get("intents") or []],
            "risk_tier": cs.get("risk_tier"), "opened_at": cs.get("opened_at"), "base_csn": cs.get("base_csn"),
            "change": change, "change_number": _change_no(k, d, chain, view, change),
            "obligations": [{"qualification": o.get("qualification") or o.get("system"), "kind": o["kind"],
                             "quorum": o.get("quorum", 1)} for o in cs.get("obligations") or []]}


def _bound(a, cs):
    return a["bound"]["diff_hash"] == cs.get("diff_hash") and a["bound"]["read_set_digest"] == cs.get("read_set_digest")


# ------------------------------------------------------------------------------------------- change sets
def _readable(k, d, chain, cs):
    """Whether the reader may see everything the change set touches, judged on its own draft, so items it creates
    count too (a new ITAR-labelled part is hidden from a non-US reviewer like an existing one)."""
    try:
        view, ops = k._exec(cs, cs["base_csn"])
    except PreconditionFailed:
        return False
    ids = {o["id"] for o in ops if o["op"] in ("create", "set")} | {o["definition"] for o in ops if o["op"] == "release"}
    return bool(ids) and all(k._visible(d, chain, view, e) for e in ids)


def inbox(k, principal):
    """Change sets under review that need this person's signature: they hold a qualification for an obligation
    still unmet, are outside the actor chain and the obligation's exclusions, have not signed the current version,
    and may read everything the change set touches."""
    d, chain, view = _ctx(k, principal)
    if d.kind(principal) != "human":
        return []
    out = []
    for cs_id, data, state in k.db.execute("SELECT id, data, state FROM change_sets WHERE state IN "
                                           "('UnderReview','Approved') ORDER BY id").fetchall():
        cs = json.loads(data)
        if principal in cs["chain"]:
            continue
        approvals = k._approvals(cs_id)
        if any(a["approver"] == principal and _bound(a, cs) for a in approvals):
            continue
        current = {"diff_hash": cs.get("diff_hash"), "read_set_digest": cs.get("read_set_digest")}
        need = [o for o in k._unmet_approvals(d, cs, approvals, current)
                if principal not in o.get("excluding", ()) and P.approval_qualified(d, principal, o["qualification"])]
        if need and _readable(k, d, chain, cs):
            row = _summary(k, cs, state, view, d, chain)
            row["needs_you_for"] = [o["qualification"] for o in need]
            row["signed"] = len({a["approver"] for a in approvals if _bound(a, cs)})
            out.append(row)
    return sorted(out, key=lambda r: r["opened_at"] or 0)


def my_change_sets(k, principal):
    """Open change sets this principal owns, or that an agent they sponsor owns."""
    d, chain, view = _ctx(k, principal)
    out = []
    for cs_id, data, state in k.db.execute("SELECT id, data, state FROM change_sets ORDER BY id").fetchall():
        if state not in OPEN:
            continue
        cs = json.loads(data)
        owner = cs["principal"]
        if owner == principal or (d.kind(owner) == "agent" and d.attr(owner, "sponsor") == principal):
            row = _summary(k, cs, state, view, d, chain)
            row["signed"] = len({a["approver"] for a in k._approvals(cs_id) if _bound(a, cs)})
            row["behind_head"] = k.head() - (cs.get("base_csn") or 0)
            out.append(row)
    return sorted(out, key=lambda r: -(r["opened_at"] or 0))


def review(k, principal, cs_id):
    """What a reviewer signs (docs/16): the diff with before and after values, findings, obligations with their
    signatures, impact, the work it requests, and whether the rendering still matches the hash approvals bind to.
    Read-only: unlike dry_run it changes nothing. Readable by the change set's actors, the owning agent's sponsor,
    and anyone qualified to sign it, provided they may read everything it touches."""
    d, chain, _ = _ctx(k, principal)
    row = k.db.execute("SELECT data, state FROM change_sets WHERE id=?", (cs_id,)).fetchone()
    if row is None:
        raise NotFound("not found")
    cs, state = json.loads(row[0]), row[1]
    cs["state"] = state
    owner = cs["principal"]
    actor = principal in cs["chain"] or (d.kind(owner) == "agent" and d.attr(owner, "sponsor") == principal)
    qualified = any(o["kind"] == "approval" and principal not in o.get("excluding", ())
                    and P.approval_qualified(d, principal, o["qualification"]) for o in cs.get("obligations") or [])
    committed = k.commit_csn(cs_id)
    # Committed change sets are part of the history: anyone who may see one (the rule Activity uses, checked below)
    # can open it, not only its actors and signers (review finding: activity and history links were dead ends).
    if not (actor or committed is not None or (qualified and state in ("UnderReview", "Approved", "Stale"))):
        raise NotFound("not found")
    csn = committed if committed is not None else cs["base_csn"]
    try:
        view, ops = (k._exec(cs, cs["base_csn"]) if committed is None else (k.view(committed), k.committed_ops(cs_id)))
    except PreconditionFailed as e:
        if not actor:                       # the reason may name what a non-actor may not read
            raise NotFound("not found")
        return {"change_set": cs_id, "state": state, "error": f"no longer applies: {e.message}"}
    if not actor and not EN._change_set_visible(k, d, chain, view, principal, cs, ops):
        raise NotFound("not found")
    before = k.view(csn - 1 if committed is not None else cs["base_csn"])
    findings = [] if committed is not None else V.run(k, view, ops, any(d.kind(p) == "agent" for p in cs["chain"]),
                                                      cs["chain"] == ["svc:bootstrap"], cs)
    entities = {}
    for o in ops:
        if o["op"] == "create":
            entities.setdefault(o["id"], {"entity": o["id"], "type": o["type"], "created": True, "props": {}})
        elif o["op"] == "set":
            e = entities.setdefault(o["id"], {"entity": o["id"], "type": (view.meta(o["id"]) or {}).get("type"),
                                              "created": False, "props": {}})
            old = None if e["created"] else before.props(o["id"], record=False).get(o["prop"])
            e["props"][o["prop"]] = {"before": old, "after": o["value"], "cited": o.get("cited")}
    name = _namer(k, d, chain, view)
    for e in entities.values():
        e["label"] = name(e["entity"]) or _label(view, e["entity"])
        for v in e["props"].values():               # reference values read as names, not ids
            for side in ("before", "after"):
                label = name(v[side])
                if label and label != v[side]:
                    v[side + "_label"] = label
        e["changed"] = {p: v for p, v in e["props"].items() if v["before"] != v["after"]}
    releases = [{"definition": o["definition"], "label": _label(view, o["definition"]), "view": o["view"],
                 "accountable_to": o.get("accountable_to")} for o in ops if o["op"] == "release"]
    approvals = [{"approver": a["approver"], "meaning": a["meaning"], "binds": _bound(a, cs)}
                 for a in k._approvals(cs_id)]
    current = {"diff_hash": cs.get("diff_hash"), "read_set_digest": cs.get("read_set_digest")}
    unmet = k._unmet_approvals(d, cs, k._approvals(cs_id), current) if cs.get("diff_hash") else []
    obligations = []
    confirmations = {}
    for system, data in k.db.execute("SELECT system, data FROM external_confirmations WHERE change_set=?",
                                     (cs_id,)).fetchall():
        confirmations[system] = json.loads(data)          # the latest confirmation per system
    for o in cs.get("obligations") or []:
        if o["kind"] != "approval":
            conf = confirmations.get(o.get("system")) or {}
            confirmed = bool(conf.get("ok")) and (conf.get("valid_until") is None or conf["valid_until"] > k.now())
            condition = re.sub(r"e:[0-9a-f]{16}", lambda m: name(m.group(0)) or "a hidden item", o.get("condition") or "")
            obligations.append({"kind": o["kind"], "system": o.get("system"), "condition": condition,
                                "confirmed": confirmed, "valid_until": conf.get("valid_until")})
            continue
        signers = sorted({a["approver"] for a in approvals if a["binds"] and a["meaning"] != "dissent"
                          and a["approver"] not in o.get("excluding", ())
                          and P.approval_qualified(d, a["approver"], o["qualification"])})
        obligations.append({"kind": "approval", "qualification": o["qualification"], "quorum": o.get("quorum", 1),
                            "for": o.get("for"), "signers": signers, "met": o not in unmet,
                            "you_may_sign": principal not in cs["chain"] and principal not in o.get("excluding", ())
                            and P.approval_qualified(d, principal, o["qualification"])})
    rendering = k.render(cs, ops, findings, cs.get("obligations") or []) if committed is None else None
    return {"change_set": cs_id, "state": state, "purpose": cs.get("purpose"), "principal": owner,
            "chain": cs["chain"], "change": cs.get("change"),
            "change_number": _change_no(k, d, chain, view, cs.get("change")),
            "base_csn": cs["base_csn"], "head": k.head(), "committed_csn": committed,
            "intents": cs.get("intents") or [], "risk_tier": cs.get("risk_tier"),
            "entities": sorted(entities.values(), key=lambda e: (not e["created"], e["type"] or "", e["label"])),
            "releases": releases, "findings": findings, "obligations": obligations, "approvals": approvals,
            "impact": _visible_pns(k, d, chain, view, k._impact(view, ops)), "reactions": k._reactions(view, ops),
            "rendering": rendering,
            "rendering_matches": None if rendering is None or not cs.get("rendering_hash")
            else h(rendering) == cs["rendering_hash"],
            "bound": {key: cs.get(key) for key in ("diff_hash", "rendering_hash")},     # what a signature will bind
            "you_are_actor": principal in cs["chain"]}


# ------------------------------------------------------------------------------------------- item page
ITEM_ACTIONS = ("set_attributes", "add_usage", "supersede_part", "release", "attach_file")


def item_overview(k, principal, ref, csn=None, as_of=None):
    """Everything an item page shows besides its structure: the entity, its property specs grouped by facet, the
    views it has a structure in, its releases, the changes whose lines name it, its files, and what the reader may
    do with it (the kernel's own discovery: ALLOWED / CONDITIONAL with obligations / DENIED)."""
    entity = k.get_entity(principal, ref, csn=csn, as_of=as_of)          # mediated: hidden reads as not found
    d, chain = k.directory(), k.read_chain(principal)
    view = k.view(entity["csn"])
    eid = entity["id"]
    doc = view.schema()
    spec = {}
    for prop, s in (S.effective_props(doc, entity["type"]) or {}).items():
        spec[prop] = {"type": s.get("type"), "group": s.get("group") or "", "required": bool(s.get("required")),
                      "vocabulary": s.get("vocabulary"), "unit": s.get("unit"),
                      "owner": (doc.get("groups") or {}).get(s.get("group") or "", {}).get("owner")}
    views = {"engineering"} if entity["type"] in S.DEFINITION_TYPES else set()
    for u in view.entities_with("parent", eid, "Usage"):
        if k._visible(d, chain, view, u):           # a view whose only lines are hidden is not shown
            views.add(view.props(u, record=False).get("view"))
    rels = []
    for tag, view_name, label, rcsn in k.db.execute(
            "SELECT tag, view, label, csn FROM releases WHERE definition=? AND csn<=? ORDER BY csn",
            (eid, entity["csn"])).fetchall():
        rels.append({"tag": tag, "view": view_name, "label": label, "csn": rcsn, "at": CH.commit_time(k, rcsn)})
        views.add(view_name)
    lines = []
    for prop in ("item", "replacement", "subject"):
        for ln in view.entities_with(prop, eid, "ChangeLine"):
            lp = view.props(ln, record=False)
            cid = lp.get("change")
            if lp.get("status") == "obsolete" or not cid or not k._visible(d, chain, view, cid) \
                    or not CH.line_visible(k, d, chain, view, ln):
                continue
            cp = view.props(cid, record=False)
            lines.append({"change": cid, "number": cp.get("part_number"), "title": cp.get("title"),
                          "stage": cp.get("stage"), "action": lp.get("action"), "role": prop, "views": lp.get("views")})
    actions = {} if csn is not None or as_of is not None else \
        {i: k.evaluate(principal, None, i, eid) for i in ITEM_ACTIONS}
    return {**entity, "spec": spec, "views": sorted(v for v in views if v), "releases": rels,
            "changes": sorted(lines, key=lambda x: x["number"] or ""),
            "files": EN.representations_of(view, eid, lambda o: bool(o) and k._visible(d, chain, view, o)),
            "actions": actions}


# ------------------------------------------------------------------------------------------- record lists
def changes(k, principal):
    """Change objects the principal may read, newest first, with stage, due time and visible line count."""
    d, chain, view = _ctx(k, principal)
    now, out = k.now(), []
    for (cid,) in k.db.execute("SELECT id FROM entities WHERE type='Change' ORDER BY created_csn DESC, id").fetchall():
        if not k._visible(d, chain, view, cid):
            continue
        p = view.props(cid, record=False)
        proc = CH.process_of(view, cid) or {"stages": {}}
        st = proc["stages"].get(p.get("stage"), {})
        due = CH.stage_due(k, view, cid, proc, p.get("stage")) if proc.get("stages") else None
        lines = [ln for ln, _ in CH.lines_of(view, cid) if CH.line_visible(k, d, chain, view, ln)]
        out.append({"change": cid, "number": p.get("part_number"), "title": p.get("title"), "stage": p.get("stage"),
                    "process": p.get("process"), "classification": p.get("classification"), "track": p.get("track"),
                    "program": p.get("program"), "coordinator": p.get("coordinator"), "final": bool(st.get("final")),
                    "due": due, "overdue": bool(due and not st.get("final") and now > due), "lines": len(lines),
                    "stages": [s for s in CH.stage_order(proc) if not proc["stages"][s].get("final")
                               or s == p.get("stage")] if proc.get("initial") else []})
    return out


def releases(k, principal, limit=50):
    d, chain, view = _ctx(k, principal)
    out = []
    for tag, definition, view_name, label, csn in k.db.execute(
            "SELECT tag, definition, view, label, csn FROM releases ORDER BY csn DESC, tag").fetchall():
        if k._visible(d, chain, view, definition):
            out.append({"tag": tag, "definition": definition, "part_number": _label(view, definition),
                        "view": view_name, "label": label, "csn": csn, "at": CH.commit_time(k, csn)})
            if len(out) >= limit:
                break
    return out


def activity(k, principal, limit=30):
    """Recent commits whose every touched entity the principal may read (or in which they acted)."""
    d, chain, view = _ctx(k, principal)
    out = []
    for csn, cs_id, ops_json, at in k.db.execute(
            "SELECT csn, change_set, ops, at FROM commits ORDER BY csn DESC").fetchall():
        rc = CH.receipt(k, cs_id) or {}
        ops = json.loads(ops_json)
        ids = {o.get("id") or o.get("definition") for o in ops if o.get("id") or o.get("definition")}
        ids = {e for e in ids if view.meta(e)}
        if principal not in (rc.get("chain") or []) and not (ids and all(k._visible(d, chain, view, e) for e in ids)):
            continue
        cs = k._load_cs(cs_id)
        out.append({"csn": csn, "at": at, "change_set": cs_id, "purpose": cs.get("purpose"),
                    "chain": rc.get("chain") or cs["chain"], "intents": rc.get("intents") or [],
                    "approvers": [a["approver"] for a in k._approvals(cs_id) if a["meaning"] != "dissent"],
                    "entities": len(ids), "releases": [_label(view, o["definition"]) for o in ops if o["op"] == "release"],
                    "change_number": _change_no(k, d, chain, view, rc.get("change"))})
        if len(out) >= limit:
            break
    return out


def teams_of(k, principal):
    d = k.directory()
    if d.kind(principal) == "agent":
        principal = d.attr(principal, "sponsor")
    return sorted(set(d.groups_of(principal)))


def my_work(k, principal, include_closed=False):
    """Work items for the principal's teams (reactions, the change driver, escalations), mediated by subject."""
    d, chain, view = _ctx(k, principal)
    teams = set(teams_of(k, principal))
    cols = ("id", "team", "task", "subject", "part_number", "state", "claimed_by", "kind", "change_id", "due",
            "result", "note", "csn")
    now, out = k.now(), []
    for r in k.db.execute(f"SELECT {', '.join(cols)} FROM work_items ORDER BY csn, id").fetchall():
        w = dict(zip(cols, r))
        if w["team"] not in teams or (not include_closed and w["state"] not in ("open", "claimed")):
            continue
        if w["subject"] and view.meta(w["subject"]) and not k._visible(d, chain, view, w["subject"]):
            continue
        w["overdue"] = w["state"] in ("open", "claimed") and w["due"] is not None and now > w["due"]
        w["change_number"] = _change_no(k, d, chain, view, w["change_id"])
        out.append(w)
    return out


def capabilities(k, principal):
    """Agent capabilities the principal requested or sponsors, or every one for a platform admin."""
    d = k.directory()
    admin = d.has(principal, "admin", "platform")
    now, out = k.now(), []
    for cap_id, parent, payload in k.db.execute("SELECT id, parent, payload FROM capabilities ORDER BY id").fetchall():
        c = json.loads(payload)
        if not (admin or principal in (c.get("requester"), c.get("sponsor"))
                or d.attr(c.get("holder"), "sponsor") == principal):
            continue
        status = "revoked" if k.is_revoked(f"cap:{cap_id}") else ("expired" if c["exp"] <= now else "active")
        out.append({"id": cap_id, "parent": parent, "holder": c.get("holder"), "sponsor": c.get("sponsor"),
                    "requester": c.get("requester"), "purpose": c.get("purpose"), "intents": c.get("intents"),
                    "write_scope": c.get("write_scope"), "max_objects": c.get("max_objects"), "exp": c["exp"],
                    "work_item": c.get("work_item"), "status": status})
    return sorted(out, key=lambda c: (c["status"] != "active", -c["exp"]))


def revoke_capability(k, principal, cap_id):
    """Kill switch: the sponsor, the requester or a platform admin revokes a capability; it fails from the next
    decision on, including commits of change sets drafted under it."""
    if not any(c["id"] == cap_id for c in capabilities(k, principal)):
        raise Denied("only the capability's sponsor, requester or a platform admin may revoke it")
    k.caps.revoke(cap_id)
    return {"capability": cap_id, "status": "revoked"}
