# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Everyday enterprise capabilities on the kernel primitives (docs/11_ENTERPRISE_CAPABILITIES.md).

Content-addressed files, CAD leases, reproducible reports and audited exports. Authority never lives
here: writes still go through change sets (intents attach_file, update_file, add_review_comment,
disposition_comment, sync_cad_structure, accept_extracted_properties); this module provides the
supporting reads, blob storage, leases, reports and the export path with its disclosure ledger.
"""
import csv
import hashlib
import io
import json
import zipfile

from . import policy as P
from .errors import Denied, InvalidRequest, NotFound
from .hashing import canon, h

LEDGER_LOCK_KEY = 0x4C4544     # serializes disclosure-ledger appends across processes


# ------------------------------------------------------------------------------------------- blobs
def put_blob(k, data, media_type="application/octet-stream", principal=None):
    """Store bytes content-addressed; idempotent. Uploading records possession by `principal`: knowing a
    hash is never enough to attach (and so to read) content someone else uploaded."""
    if not isinstance(data, (bytes, bytearray)):
        raise InvalidRequest("blob data must be bytes")
    digest = hashlib.sha256(data).hexdigest()
    k.db.execute("INSERT INTO blobs(hash, size, media_type, data) VALUES (?,?,?,?) ON CONFLICT(hash) DO NOTHING",
                 (digest, len(data), media_type, bytes(data)))
    if principal is not None:
        k.db.execute("INSERT INTO blob_grants(hash, principal) VALUES (?,?) ON CONFLICT DO NOTHING",
                     (digest, principal))
    return digest


def blob_meta(k, digest):
    row = k.db.execute("SELECT size, media_type FROM blobs WHERE hash=?", (digest,)).fetchone()
    return {"size": row[0], "media_type": row[1]} if row else None


def may_use_blob(k, digest, chain):
    """True if someone in the actor chain uploaded the bytes, or can already read them through a visible
    representation (re-using a file one may read is fine; borrowing one by hash is not)."""
    marks = ",".join("?" * len(chain))
    if k.db.execute(f"SELECT 1 FROM blob_grants WHERE hash=? AND principal IN ({marks})",
                    (digest, *chain)).fetchone():
        return True
    d, view = k.directory(), k.view()
    readers = [p for p in chain if d.kind(p) in ("human", "agent")]
    for (eid,) in k.db.execute("SELECT entity_id FROM assertions WHERE prop='content_hash' AND value=? "
                               "AND to_csn IS NULL", (json.dumps(digest),)).fetchall():
        owner = view.props(eid, record=False).get("of")
        if owner and readers and all(k._visible(d, k.read_chain(p), view, owner) for p in readers):
            return True
    return False


def _blob_bytes(k, digest):
    row = k.db.execute("SELECT data FROM blobs WHERE hash=?", (digest,)).fetchone()
    if row is None:
        raise NotFound("not found")
    data = bytes(row[0])
    if hashlib.sha256(data).hexdigest() != digest:
        raise InvalidRequest(f"blob {digest[:12]} failed integrity check")
    return data


def verify_blobs(k):
    bad = []
    for digest, data in k.db.execute("SELECT hash, data FROM blobs").fetchall():
        if hashlib.sha256(bytes(data)).hexdigest() != digest:
            bad.append(digest)
    return bad


def missing_blobs(k):
    """Content hashes referenced by any representation version whose bytes are gone."""
    rows = k.db.execute("SELECT DISTINCT a.value FROM assertions a LEFT JOIN blobs b ON b.hash = "
                        "substr(a.value, 2, length(a.value) - 2) WHERE a.prop='content_hash' AND b.hash IS NULL"
                        ).fetchall()
    return sorted(json.loads(r[0]) for r in rows)


def get_file(k, principal, rep_ref, csn=None):
    """Read a file through the owner's read-path policy; the hash is verified on every read."""
    d, chain, view = k.directory(), k.read_chain(principal), k.view(csn)
    rep = k._resolve_ref(view, rep_ref)
    meta = view.meta(rep)
    if meta is None or meta["type"] != "Representation":
        raise NotFound("not found")
    p = view.props(rep, record=False)
    if not k._visible(d, chain, view, p["of"]):
        raise NotFound("not found")
    return {"representation": rep, "name": p.get("name"), "format": p["format"], "role": p["role"],
            "content_hash": p["content_hash"], "bytes": _blob_bytes(k, p["content_hash"])}


def representations_of(view, entity, visible=None):
    """An item's current files. With `visible` (owner -> bool for the reader), a reference to a file of an item the
    reader may not see is shown only as hidden: its id and hash would reveal that the item exists."""
    out = []
    for r in view.entities_with("of", entity, "Representation"):
        p = view.props(r, record=False)
        if p.get("status") != "obsolete":
            row = {"id": r, "role": p["role"], "format": p["format"], "name": p.get("name"),
                   "content_hash": p["content_hash"], "size": p.get("size")}
            if p.get("references"):
                row["references"] = p["references"] if visible is None else [
                    ref if visible(view.props(ref["representation"], record=False).get("of")) else {"hidden": True}
                    for ref in p["references"]]
            if p.get("recipe"):                     # a rendition says how it was made, and from what
                row["recipe"], row["derived_from"] = p["recipe"], p.get("derived_from")
            out.append(row)
    return sorted(out, key=lambda x: x["id"])


# ------------------------------------------------------------------------------------------- leases
def lease_holder(k, rep):
    row = k.db.execute("SELECT holder, expires FROM leases WHERE representation=?", (rep,)).fetchone()
    if row and row[1] > k.now():
        return {"holder": row[0], "expires": row[1]}
    return None


def acquire_lease(k, principal, rep_ref, ttl_s=3600, capability=None):
    """Exclusive, expiring edit lease on a native (non-mergeable) representation (03 Q6, 11 §4.2)."""
    d, view = k.directory(), k.view()
    rep = k._resolve_ref(view, rep_ref)
    meta = view.meta(rep)
    if meta is None or meta["type"] != "Representation"             or not k._visible(d, k.read_chain(principal), view, view.props(rep, record=False)["of"]):
        raise NotFound("not found")                 # no "denied, and why" for an item the caller may not see
    chain, hops = k._chain(d, principal, capability)
    decision = P.authorize_write(d, chain, ["update_file"], [k._target_ctx(view, rep)], hops, k.now(), False)
    if not decision["allowed"]:
        raise Denied("; ".join(decision["reasons"]))
    current = lease_holder(k, rep)
    if current and current["holder"] != principal:
        raise Denied(f"representation leased by {current['holder']}")
    k.db.execute("INSERT INTO leases(representation, holder, expires) VALUES (?,?,?) "
                 "ON CONFLICT(representation) DO UPDATE SET holder=excluded.holder, expires=excluded.expires",
                 (rep, principal, k.now() + ttl_s))
    return {"representation": rep, "holder": principal, "expires": k.now() + ttl_s}


def release_lease(k, principal, rep):
    current = lease_holder(k, rep)
    if current and current["holder"] != principal:
        raise Denied("only the lease holder may release it")
    k.db.execute("UPDATE leases SET expires=0 WHERE representation=?", (rep,))


# ------------------------------------------------------------------------------------------- reports
def _flatten(tree, level=0, parent_qty=1, rows=None, labels=None):
    rows = [] if rows is None else rows
    labels = set() if labels is None else labels
    for c in tree["children"]:
        rolled = parent_qty * c["qty"]
        labels.update(c.get("labels") or [])
        rows.append({"level": level + 1, "part_number": c.get("part_number"), "name": c.get("name"),
                     "qty": c["qty"], "rolled_qty": rolled, "pinned": c.get("pinned"), "station": c.get("station")})
        _flatten(c, level + 1, rolled, rows, labels)
    return rows, labels


def _change_set_visible(k, d, chain, view, principal, cs, ops):
    """A change set is listed only to its actors, or to readers who may see every entity it touches."""
    if principal in cs["chain"]:
        return True
    if ops is not None:
        ids = {o.get("id") or o.get("definition") for o in ops if o.get("id") or o.get("definition")}
    else:
        ids = {x for x in cs.get("keyset") or [] if x.startswith("e:")}
    ids = {e for e in ids if view.meta(e)}
    return bool(ids) and all(k._visible(d, chain, view, e) for e in ids)


def report(k, principal, kind, ref=None, view_name="engineering", selection="WORKING", unit=None, csn=None,
           recipient=None, date=None, as_of=None):
    """Deterministic, mediated, labelled report at an explicit csn (or the csn current at `as_of`);
    identical inputs → identical report_hash."""
    head = k.head()
    if as_of is not None:
        csn = k._as_of(csn, as_of)
    csn = head if csn is None else csn
    if csn > head:
        raise InvalidRequest(f"csn {csn} is in the future (head {head}); reports are reproducible only up to head")
    params = {"ref": ref, "view": view_name, "selection": selection, "unit": unit}
    if date is not None:
        params["date"] = date
    labels = set()
    d, chain = k.directory(), k.read_chain(principal)
    if kind == "bom":
        res = k.resolve(principal, ref, view_name, selection, unit, csn=csn, date=date)
        rows, labels = _flatten(res["tree"])
        labels.update(res["tree"].get("labels") or [])
    elif kind == "where_used":
        view = k.view(csn)
        eid = k._resolve_ref(view, ref)
        if not k._visible(d, chain, view, eid):
            raise NotFound("not found")
        labels.update(view.labels_now(eid))
        refs = {eid} | {"rel:" + r[0] for r in k.db.execute(
            "SELECT tag FROM releases WHERE definition=? AND csn<=?", (eid, csn))}
        found = set()
        for r in refs:
            for u in view.usages_with_child(r):
                p = view.props(u, record=False)
                if k._visible(d, chain, view, p["parent"]):
                    labels.update(view.labels_now(p["parent"]))
                    found.add((view.props(p["parent"], record=False).get("part_number"), p["view"], p["qty"]))
        rows = [{"used_in": pn, "view": v, "qty": q} for pn, v, q in sorted(found)]
    elif kind == "audit_trail":
        view = k.view(csn)
        eid = k._resolve_ref(view, ref)
        if not k._visible(d, chain, view, eid):
            raise NotFound("not found")
        labels.update(view.labels_now(eid))
        redact = P.redacted_props(d, chain)
        rows = [{"csn": r["csn"], "prop": r["prop"], "value": "[redacted]" if r["prop"] in redact else r["value"],
                 "change_set": r["change_set"], "purpose": r["purpose"], "chain": r["chain"],
                 "approvers": r["approvers"], "integrity": r["integrity"]} for r in k.history(eid) if r["csn"] <= csn]
    elif kind == "change_status":
        view, rows = k.view(), []
        for cs_id, data, state in k.db.execute("SELECT id, data, state FROM change_sets ORDER BY id").fetchall():
            cs = json.loads(data)
            committed = k.commit_csn(cs_id)
            if committed is not None and committed > csn:
                continue
            if state == "Committed" and committed is None:
                continue
            if not cs.get("chain") or not _change_set_visible(k, d, chain, view, principal, cs,
                                                              k.committed_ops(cs_id) if committed else None):
                continue
            rows.append({"change_set": cs_id, "state": "Committed" if committed is not None else state,
                         "purpose": cs.get("purpose"), "risk_tier": cs.get("risk_tier"),
                         "open_obligations": [] if committed is not None else cs.get("obligations", [])})
        params["note"] = "open change sets reflect live state; committed ones are reproducible by csn"
    else:
        raise InvalidRequest(f"unknown report kind {kind}")
    if recipient is not None and not P.recipient_may_receive(d, recipient, labels):
        raise Denied(f"recipient {recipient} not eligible for labels {sorted(labels)}")
    out = {"kind": kind, "params": params, "csn": csn, "rows": rows, "labels": sorted(labels),
           "principal": principal, "policy": P.POLICY_VERSION}
    out["report_hash"] = h(kind, params, csn, rows)
    return out


# ------------------------------------------------------------------------------------------- exports
def _record_disclosure(k, principal, recipient, purpose, manifest, labels):
    """Append to the hash-chained ledger; appends are serialized so concurrent exports cannot fork the chain."""
    manifest_hash, chain, label_list = h(manifest), canon(k.read_chain(principal)), canon(sorted(labels))
    for attempt in range(k.MAX_COMMIT_ATTEMPTS):
        k.db.begin_write(k)
        try:
            k.db.lock_xact(LEDGER_LOCK_KEY)
            prev = k.db.fresh("SELECT hash FROM disclosures ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = prev[0] if prev else h("disclosures-genesis")
            at = k.now()
            row_hash = h(prev_hash, at, principal, chain, recipient, purpose, label_list, manifest_hash)
            k.db.execute("INSERT INTO disclosures(at, principal, chain, recipient, purpose, labels, manifest, "
                         "manifest_hash, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (at, principal, chain, recipient, purpose, label_list, canon(manifest), manifest_hash,
                          prev_hash, row_hash))
            k.db.commit()
            return manifest_hash
        except k.db.Retryable:
            k.db.rollback()
        except Exception:
            k.db.rollback()
            raise
    raise InvalidRequest("disclosure ledger busy; retry the export")


def verify_disclosures(k):
    prev = h("disclosures-genesis")
    for at, principal, chain, recipient, purpose, labels, manifest, mhash, prev_hash, row_hash in k.db.execute(
            "SELECT at, principal, chain, recipient, purpose, labels, manifest, manifest_hash, prev_hash, hash "
            "FROM disclosures ORDER BY id").fetchall():
        if prev_hash != prev or h(json.loads(manifest)) != mhash or \
                h(prev, at, principal, chain, recipient, purpose, labels, mhash) != row_hash:
            return False
        prev = row_hash
    return True


def disclosures(k):
    return [{"at": r[0], "principal": r[1], "recipient": r[2], "purpose": r[3], "labels": json.loads(r[4]),
             "manifest_hash": r[5]} for r in k.db.execute(
        "SELECT at, principal, recipient, purpose, labels, manifest_hash FROM disclosures ORDER BY id").fetchall()]


def _mediate(k, principal, ref, recipient, view_name, selection, unit, withhold_controlled):
    """The one mediation every export uses: what the sender may see ∩ what the recipient could read directly.

    Items the recipient may not see are withheld; a withheld item with a control label (e.g. itar) refuses
    the whole export unless the sender explicitly withholds controlled content (fail-closed, never silent).
    Labels are evaluated as of now, including for released content (kernel resolve joins current labels).
    """
    d = k.directory()
    if d.kind(recipient) is None:
        raise Denied(f"unknown recipient {recipient}")
    res = k.resolve(principal, ref, view_name, selection, unit)
    redact = P.redacted_props(d, [recipient]) | P.redacted_props(d, k.read_chain(principal))
    items, labels, withheld = [], set(), []

    def visit(node, level, rolled):
        if P.read_tier(d, [recipient], node) != "content":
            if node is res["tree"]:
                raise Denied(f"recipient {recipient} may not receive {node.get('part_number')}")
            if node.get("labels") and not withhold_controlled:
                raise Denied(f"recipient {recipient} not eligible for labelled item {node.get('part_number')}")
            withheld.append({"id": node["id"], "part_number": node.get("part_number"),
                             "labels": node.get("labels") or []})
            return
        labels.update(node.get("labels") or [])
        props = {kk: ("[redacted]" if kk in redact else vv) for kk, vv in node.items() if kk != "children"}
        items.append({"level": level, "rolled_qty": rolled, "node": node, "props": props})
        for c in node["children"]:
            visit(c, level + 1, rolled * c["qty"])
    visit(res["tree"], 0, 1)
    if not P.recipient_may_receive(d, recipient, labels):
        raise Denied(f"recipient {recipient} not eligible for labels {sorted(labels)}")
    return res, items, labels, withheld, redact


def _zip_entry(z, name, data):
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))     # fixed timestamps: reproducible bytes
    info.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(info, data)


def export_package(k, principal, ref, recipient, purpose, view_name="engineering", selection="RELEASED",
                   unit=None, include_files=True, withhold_controlled=False):
    """The single export path: mediated read (sender ∩ recipient) → files → label join → recipient check →
    redaction → manifest → deterministic zip → disclosure ledger."""
    res, items, labels, withheld, redact = _mediate(k, principal, ref, recipient, view_name, selection, unit,
                                                    withhold_controlled)
    view = k.view(res["csn"])
    files = []
    if include_files:
        for item in items:
            node = item["node"]
            if node.get("pinned"):
                rel = k.release_row(node["pinned"])
                reps = rel["manifest"]["nodes"].get(node["id"], {}).get("representations", [])
            else:
                reps = representations_of(view, node["id"])
            for r in reps:
                if r["role"] in ("native", "rendition", "evidence", "attachment"):
                    files.append({"representation": r["id"], "of": node.get("part_number"), "name": r.get("name"),
                                  "role": r["role"], "content_hash": r["content_hash"]})
    manifest = {"root": res["root"], "view": view_name, "selection": selection, "unit": unit, "csn": res["csn"],
                "recipient": recipient, "purpose": purpose, "labels": sorted(labels),
                "items": [i["props"] for i in items], "files": files, "redacted": sorted(redact),
                "partial": bool(withheld)}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        _zip_entry(z, "manifest.json", json.dumps(manifest, indent=1, sort_keys=True))
        for f in files:
            _zip_entry(z, f"files/{f['content_hash'][:16]}_{f['name'] or 'file'}", _blob_bytes(k, f["content_hash"]))
    package = buf.getvalue()
    package_hash = hashlib.sha256(package).hexdigest()
    # The ledger keeps what left (package hash) and what was withheld; the package itself names neither.
    record = dict(manifest, withheld=withheld, package_hash=package_hash)
    manifest_hash = _record_disclosure(k, principal, recipient, purpose, record, labels)
    return {"manifest": manifest, "withheld": withheld, "manifest_hash": manifest_hash,
            "package_hash": package_hash, "package": package}


def export_csv(k, principal, ref, recipient, purpose, view_name="engineering", selection="RELEASED", unit=None,
               withhold_controlled=False):
    """CSV export of a structure through the same mediation, recipient checks and ledger as packages."""
    res, items, labels, withheld, redact = _mediate(k, principal, ref, recipient, view_name, selection, unit,
                                                    withhold_controlled)
    fields = ["level", "part_number", "name", "qty", "rolled_qty", "pinned", "station"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for item in items[1:]:                         # the root is the subject, not a line
        p = item["props"]
        w.writerow({"level": item["level"], "part_number": p.get("part_number"), "name": p.get("name"),
                    "qty": p.get("qty"), "rolled_qty": item["rolled_qty"], "pinned": p.get("pinned"),
                    "station": p.get("station")})
    text = buf.getvalue()
    manifest = {"kind": "structure_csv", "root": res["root"], "view": view_name, "selection": selection,
                "unit": unit, "csn": res["csn"], "recipient": recipient, "purpose": purpose,
                "rows": len(items) - 1, "csv_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "partial": bool(withheld), "withheld": withheld, "redacted": sorted(redact)}
    manifest_hash = _record_disclosure(k, principal, recipient, purpose, manifest, labels)
    return {"csv": text, "withheld": withheld, "manifest_hash": manifest_hash}
