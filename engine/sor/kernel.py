# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Engineering kernel and commit authority (Option A).

SQLite gives serializable execution (one writer at a time via BEGIN IMMEDIATE), which stands in for
"ordered admission + serializable safety net" (05 §6). Every authoritative check runs inside the commit
transaction (ADR-036): replay, authorization incl. revocation, scope and budget, invariants, obligations,
approval binding. History, receipts and outbox are written in the same transaction.
"""
import datetime
import json
import secrets
import time

from . import changes as CH
from . import enterprise as EN
from . import intent_specs as SPEC
from . import intents as I
from . import policy as P
from . import schema as S
from . import validation as V
from .backends import backoff, open_backend
from .capability import CapabilityService
from .errors import (Conflicted, Denied, InvalidRequest, NotFound, PreconditionFailed, Rejected,
                     SoRError, Stale)
from .hashing import canon, h, merkle_root
from .identity import Directory

READ_ONLY_STATES = {"Committed", "Abandoned"}
# Entities that describe another entity are visible only if what they describe is (docs/16 §6): a characteristic,
# file, relationship or change line on an ITAR part is ITAR data too.
ANCHORS = {"Characteristic": ("definition",), "Representation": ("of",), "ReviewComment": ("target",),
           "Relationship": ("from", "to"), "Lineage": ("old", "new"), "ExternalLink": ("entity",),
           "Allocation": ("mbom_usage", "ebom_usage"), "ChangeLine": ("change", "item", "subject", "replacement"),
           "ChangeEvidence": ("change", "line")}


class View:
    """Snapshot of main at `csn` plus an overlay of draft ops (a change-set branch)."""

    def __init__(self, kernel, csn, ops=()):
        self.k = kernel
        self.csn = csn
        self.created, self.overlay, self.pn_overlay = {}, {}, {}
        self.schema_overlay = None
        self._schema = None
        self._head = None
        self.taint = []
        self.reads = set()
        self.pending = {}                 # releases earlier in the same change set (validation only), tag -> row
        for op in ops:
            self.apply(op)

    def with_pending(self):
        """A copy that may collect the change set's own releases while they are validated in order, so a structure
        is released in one change set children first (commit writes them in the same order, docs/18 §5.4)."""
        import copy
        v = copy.copy(self)
        v.pending = dict(self.pending)
        return v

    def apply(self, op):
        kind = op["op"]
        if kind == "create":
            self.created[op["id"]] = {"type": op["type"], "domain": op["domain"]}
        elif kind == "set":
            self.overlay.setdefault(op["id"], {})[op["prop"]] = op["value"]
        elif kind == "pn":
            self.pn_overlay[op["pn"]] = op["id"]
        elif kind == "schema":
            self.schema_overlay, _ = S.apply_ops(self.schema(), op["ops"])
        elif kind == "taint":
            self.taint.append(op["source"])

    def meta(self, eid):
        if eid in self.created:
            return self.created[eid]
        row = self.k.db.execute("SELECT domain, type FROM entities WHERE id=? AND created_csn<=?",
                                  (eid, self.csn)).fetchone()
        return {"domain": row[0], "type": row[1]} if row else None

    def db_props(self, eid):
        rows = self.k.db.execute(
            "SELECT prop, value FROM assertions WHERE entity_id=? AND from_csn<=? AND (to_csn IS NULL OR to_csn>?)",
            (eid, self.csn, self.csn)).fetchall()
        return {p: json.loads(v) for p, v in rows}

    def props(self, eid, record=True):
        base = {} if eid in self.created else self.db_props(eid)
        base.update(self.overlay.get(eid, {}))
        if record and eid not in self.created:
            self.reads.add(eid)
        return base

    def get(self, eid, prop):
        return self.props(eid).get(prop)

    def labels_now(self, eid):
        """Security labels are evaluated as of now: a label added after this snapshot still protects it."""
        own = self.props(eid, record=False).get("labels") or []
        if self._head is None:
            self._head = self.k.head()
        if self.csn >= self._head:
            return sorted(set(own))
        now = View(self.k, self._head).props(eid, record=False).get("labels") or []
        return sorted(set(own) | set(now))

    def record(self, eid, props):
        """Record a read of the facets holding `props`: approvals bind per facet (docs/12 §6), so edits of
        different facets of one entity neither conflict nor stale each other's approvals."""
        if eid in self.created:
            return
        doc, type_ = self.schema(), self.meta(eid)["type"]
        for prop in props:
            self.reads.add(f"{eid}#{S.group_of(doc, type_, prop)}")

    def schema(self):
        if self.schema_overlay is not None:
            return self.schema_overlay
        if self._schema is None:
            self._schema = self.k.schema_at(self.csn)
        return self._schema

    def find_by_pn(self, pn):
        if pn in self.pn_overlay:
            return self.pn_overlay[pn]
        row = self.k.db.execute("SELECT entity_id FROM part_numbers WHERE pn=? AND csn<=? ORDER BY domain",
                                  (pn, self.csn)).fetchone()
        return row[0] if row else None

    def _by_prop(self, prop, value):
        rows = self.k.db.execute(
            "SELECT entity_id FROM assertions WHERE prop=? AND value=? AND from_csn<=? AND (to_csn IS NULL OR to_csn>?)",
            (prop, json.dumps(value), self.csn, self.csn)).fetchall()
        ids = {r[0] for r in rows}
        for eid, props in self.overlay.items():
            if props.get(prop) == value:
                ids.add(eid)
        return sorted(ids)

    def usages_of_parent(self, parent, view):
        out = []
        for u in self._by_prop("parent", parent):
            m = self.meta(u)
            if m and m["type"] == "Usage":
                p = self.props(u, record=False)
                if p.get("parent") == parent and p.get("view") == view and p.get("status") != "obsolete":
                    out.append(u)
        return out

    def usages_with_child(self, child):
        out = []
        for u in self._by_prop("child", child):
            m = self.meta(u)
            if m and m["type"] == "Usage" and self.props(u, record=False).get("status") != "obsolete":
                out.append(u)
        return out

    def entities_with(self, prop, value, type_):
        return [e for e in self._by_prop(prop, value) if (self.meta(e) or {}).get("type") == type_]

    def release(self, tag):
        return self.pending.get(tag) or self.k.release_row(tag, self.csn)

    def latest_release(self, definition, view):
        mine = [r for r in self.pending.values() if r["definition"] == definition and r["view"] == view]
        if mine:
            return mine[-1]
        row = self.k.db.execute(
            "SELECT tag FROM releases WHERE definition=? AND view=? AND csn<=? ORDER BY csn DESC LIMIT 1",
            (definition, view, self.csn)).fetchone()
        return self.k.release_row(row[0], self.csn) if row else None


class Kernel:
    MAX_COMMIT_ATTEMPTS = 12

    def __init__(self, target, now=None, pg_mode=None):
        """`target` is a SQLite file path or a postgresql:// URL (see backends.py)."""
        self.db = open_backend(target, pg_mode)
        self.db.init_schema()
        self.stats = {"serialization_retries": 0}
        self._now = now or time.time
        self.caps = CapabilityService(self)
        self.external = {}
        if self.db.execute("SELECT COUNT(*) FROM schema_versions").fetchone()[0] == 0:
            self.db.execute("INSERT INTO schema_versions(version, doc, csn) VALUES (1, ?, 0)",
                              (canon(S.INITIAL_SCHEMA),))
            self.db.execute("INSERT INTO directory(id, doc) VALUES (1, ?)", (canon(Directory().to_json()),))
            self.meta_set("bootstrap_open", "1")

    # ================================================================ basics
    def close(self):
        self.db.close()

    def now(self):
        return self._now()

    def meta_get(self, k):
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    def meta_set(self, k, v):
        self.db.execute("INSERT INTO meta(k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def head(self):
        return self.db.execute("SELECT COALESCE(MAX(csn), 0) FROM commits").fetchone()[0]

    def schema_at(self, csn):
        row = self.db.execute("SELECT doc FROM schema_versions WHERE csn<=? ORDER BY version DESC LIMIT 1",
                                (csn,)).fetchone()
        return json.loads(row[0])

    @staticmethod
    def to_timestamp(when):
        """'YYYY-MM-DD' means the end of that day (UTC); an ISO datetime without a zone is UTC; numbers are epoch s."""
        if isinstance(when, (int, float)) and not isinstance(when, bool):
            return float(when)
        try:
            s = str(when)
            if len(s) == 10:
                d = datetime.date.fromisoformat(s)
                return datetime.datetime(d.year, d.month, d.day, 23, 59, 59, 999999,
                                         tzinfo=datetime.timezone.utc).timestamp()
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except ValueError:
            raise InvalidRequest(f"not a date or datetime: {when!r}")

    def csn_at(self, when):
        """The commit that was current at `when`: the last one recorded at or before it (0 = before any commit)."""
        return self.db.execute("SELECT COALESCE(MAX(csn), 0) FROM commits WHERE at <= ?",
                               (self.to_timestamp(when),)).fetchone()[0]

    def _as_of(self, csn, as_of):
        """Map a read's time coordinate to a commit; a csn beyond head is refused (it would not be repeatable)."""
        if as_of is not None:
            if csn is not None:
                raise InvalidRequest("give either csn or as_of, not both")
            return self.csn_at(as_of)
        if csn is not None and (isinstance(csn, bool) or not isinstance(csn, int) or not 0 <= csn <= self.head()):
            raise InvalidRequest(f"csn must be an integer from 0 to head ({self.head()})")
        return csn

    def view(self, csn=None):
        return View(self, self.head() if csn is None else csn)

    def head_prop(self, eid, prop):
        return self.view().props(eid, record=False).get(prop)

    # ================================================================ directory & revocation register
    def directory(self):
        return Directory(json.loads(self.db.execute("SELECT doc FROM directory WHERE id=1").fetchone()[0]))

    def update_directory(self, mutate, revoke=()):
        """Administrative directory change; revocation keys get their epoch advanced (04 §4.5)."""
        d = self.directory()
        mutate(d)
        self.db.execute("UPDATE directory SET doc=? WHERE id=1", (canon(d.to_json()),))
        for key in revoke:
            self._bump(key, revoked=False)

    def _bump(self, key, revoked):
        row = self.db.execute("SELECT epoch, revoked FROM revocations WHERE key=?", (key,)).fetchone()
        epoch = (row[0] if row else 0) + 1
        flag = 1 if revoked or (row and row[1]) else 0
        self.db.execute("INSERT INTO revocations(key, epoch, revoked) VALUES (?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET epoch=excluded.epoch, revoked=excluded.revoked", (key, epoch, flag))

    def revoke_key(self, key):
        self._bump(key, revoked=True)

    def is_revoked(self, key):
        row = self.db.execute("SELECT revoked FROM revocations WHERE key=?", (key,)).fetchone()
        return bool(row and row[0])

    def epochs(self, keys):
        out = {}
        for k in keys:
            row = self.db.execute("SELECT epoch FROM revocations WHERE key=?", (k,)).fetchone()
            out[k] = row[0] if row else 0
        return out

    # ================================================================ graph helpers
    def descendants_in(self, view, root, view_name):
        seen, stack = set(), [root]
        while stack:
            node = stack.pop()
            for u in view.usages_of_parent(node, view_name):
                child = view.props(u, record=False)["child"]
                if not child.startswith("rel:") and child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

    def descendants(self, root, view_name):
        return self.descendants_in(self.view(), root, view_name)

    def ancestors_in(self, view, node, view_name):
        seen, stack = set(), [node]
        while stack:
            n = stack.pop()
            for u in view.usages_with_child(n):
                p = view.props(u, record=False)
                if p["view"] == view_name and p["parent"] not in seen:
                    seen.add(p["parent"])
                    stack.append(p["parent"])
        return seen

    def pn_owner(self, domain, pn):
        row = self.db.execute("SELECT entity_id FROM part_numbers WHERE domain=? AND pn=?", (domain, pn)).fetchone()
        return row[0] if row else None

    def release_row(self, tag, csn=None):
        row = self.db.execute("SELECT tag, definition, view, label, csn, manifest, merkle_root FROM releases WHERE tag=?",
                                (tag,)).fetchone()
        if not row or (csn is not None and row[4] > csn):
            return None
        return {"tag": row[0], "definition": row[1], "view": row[2], "label": row[3], "csn": row[4],
                "manifest": json.loads(row[5]), "merkle_root": row[6]}

    def release_part_number(self, tag):
        rel = self.release_row(tag)
        return rel["manifest"]["nodes"][rel["definition"]]["props"].get("part_number")

    def flatten_release(self, tag, path=()):
        rel = self.release_row(tag)
        out = []
        for u in rel["manifest"]["usages"]:
            p = list(path) + [u["usage"]]
            out.append({"usage": u["usage"], "path": p, "pin": u["pin"]})
            if u["pin"] and self.release_row(u["pin"])["view"] == "engineering":
                out += self.flatten_release(u["pin"], p)
        return out

    def committed_ops(self, cs_id):
        row = self.db.execute("SELECT ops FROM commits WHERE change_set=?", (cs_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def commit_csn(self, cs_id):
        row = self.db.execute("SELECT csn FROM commits WHERE change_set=?", (cs_id,)).fetchone()
        return row[0] if row else None

    def modified_after(self, eid, csn):
        row = self.db.execute("SELECT change_set, from_csn FROM assertions WHERE entity_id=? AND from_csn>? LIMIT 1",
                                (eid, csn)).fetchone()
        return {"change_set": row[0], "csn": row[1]} if row else None

    def value_before(self, eid, prop, csn):
        row = self.db.execute("SELECT value FROM assertions WHERE entity_id=? AND prop=? AND to_csn=?",
                                (eid, prop, csn)).fetchone()
        return json.loads(row[0]) if row else None

    # ================================================================ change sets
    def _load_cs(self, cs_id):
        row = self.db.execute("SELECT data, state FROM change_sets WHERE id=?", (cs_id,)).fetchone()
        if not row:
            raise NotFound(f"unknown change set {cs_id}")
        cs = json.loads(row[0])
        cs["state"] = row[1]
        return cs

    def _save_cs(self, cs):
        data = {k: v for k, v in cs.items() if k != "state"}
        self.db.execute("INSERT INTO change_sets(id, data, state) VALUES (?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET data=excluded.data, state=excluded.state",
                          (cs["id"], canon(data), cs["state"]))

    def _idem_get(self, key, request_hash):
        if not key:
            return None
        row = self.db.execute("SELECT request_hash, outcome FROM idempotency WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        if row[0] != request_hash:
            raise InvalidRequest("idempotency key reused with a different request")
        return json.loads(row[1])

    def _idem_put(self, key, request_hash, outcome):
        if key:
            self.db.execute("INSERT INTO idempotency(key, request_hash, outcome) VALUES (?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET request_hash=excluded.request_hash, outcome=excluded.outcome",
                              (key, request_hash, canon(outcome)))

    def _chain(self, d, principal, capability):
        kind = d.kind(principal)
        if kind is None:
            raise Denied(f"unknown principal {principal}")
        if kind == "agent":
            if not capability:
                raise Denied("agents act only with a purpose-bound capability")
            hops = self.caps.verify(capability)
            if hops[-1]["holder"] != principal:
                raise Denied("capability not held by this agent (proof of possession failed)")
            chain = []
            for p in (hops[0]["requester"], hops[0]["sponsor"]):
                if p not in chain:
                    chain.append(p)
            for hop in hops:
                if hop["holder"] not in chain:
                    chain.append(hop["holder"])
            return chain, hops
        return [principal], []

    def read_chain(self, principal):
        d = self.directory()
        if d.kind(principal) is None:
            raise Denied(f"unknown principal {principal}")
        if self.is_revoked(f"principal:{principal}"):
            raise Denied(f"{principal} is disabled")          # a disabled principal reads nothing (docs/16 §5)
        if d.kind(principal) == "agent":
            return [d.attr(principal, "sponsor"), principal]
        return [principal]

    def open_change_set(self, principal, purpose, capability=None, domain="acme-core", idempotency_key=None,
                        change=None):
        """`change` binds the change set to a change object (docs/15 §3.1): a reference the kernel checks, which
        change.authorized requires for any commit to released content of a controlled program."""
        rh = h("open", principal, purpose, domain) if change is None else h("open", principal, purpose, domain, change)
        prior = self._idem_get(idempotency_key, rh)
        if prior:
            return prior["change_set"]
        d = self.directory()
        chain, hops = self._chain(d, principal, capability)
        cid = None
        if change is not None:
            view = self.view()
            cid = CH.find_change(view, change)
            if cid is None or not self._visible(d, self.read_chain(principal), view, cid):
                raise NotFound(f"unknown change {change}")
        cs = {"id": "cs:" + secrets.token_hex(6), "domain": domain, "base_csn": self.head(), "purpose": purpose,
              "change": cid,
              "principal": principal, "chain": chain, "capability": capability,
              "cap_root": hops[0]["id"] if hops else None, "intents": [], "diff_hash": None,
              "read_set_digest": None, "plan_hash": None, "rendering_hash": None, "evidence_hash": None,
              "obligations": [], "risk_tier": None, "state": "Draft", "opened_at": self.now()}
        self._save_cs(cs)
        self._idem_put(idempotency_key, rh, {"change_set": cs["id"]})
        return cs["id"]

    def _exec(self, cs, csn, intents=None):
        view = View(self, csn)
        ops = I.execute(view, cs, cs["intents"] if intents is None else intents, self)
        return view, ops

    def apply_intent(self, cs_id, principal, intent, params, idempotency_key=None):
        rh = h("apply", cs_id, principal, intent, params)
        prior = self._idem_get(idempotency_key, rh)
        if prior:
            return prior
        cs = self._load_cs(cs_id)
        if cs["principal"] != principal:
            raise Denied("only the change-set owner may draft into it")
        if cs["state"] in READ_ONLY_STATES:
            raise InvalidRequest(f"change set is {cs['state']}")
        if intent not in I.CATALOG:
            raise InvalidRequest(f"unknown intent {intent}")
        problem = SPEC.check(intent, params)             # name missing or unknown parameters (docs/17 §9)
        if problem:
            raise InvalidRequest(problem)
        candidate = cs["intents"] + [{"intent": intent, "params": params}]
        try:
            view = View(self, cs["base_csn"])
            chunks = I.execute_detailed(view, cs, candidate, self)
            ops = [op for chunk in chunks for op in chunk]
        except PreconditionFailed as e:
            raise Rejected(f"intent precondition failed: {e.message}", **e.details)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            # a malformed parameter value: say which intent, never echo internals (a key may be an entity id)
            raise InvalidRequest(f"{intent}: a parameter is missing or has the wrong form ({type(e).__name__}); "
                                 f"see describe_intents")
        created = [{"id": o["id"], "type": o["type"]} for o in chunks[-1] if o["op"] == "create"]
        d = self.directory()
        trial = dict(cs, intents=candidate)
        decision, _ = self._authorize(d, trial, ops, view, for_commit=False)
        if not decision["allowed"]:
            raise Denied("; ".join(decision["reasons"]))
        cs["intents"] = candidate
        cs["state"] = "Draft"
        self._save_cs(cs)
        out = {"change_set": cs_id, "intent_index": len(candidate) - 1, "ops": len(ops),
               "created": created, "tainted": bool(view.taint)}
        self._idem_put(idempotency_key, rh, out)
        return out

    # ================================================================ authorization, targets, obligations
    def _targets(self, view, ops):
        targets, seen, prior_seen, prior_view = [], {}, set(), None
        doc = view.schema()
        owners = doc.get("groups") or {}
        for o in ops:
            if o["op"] == "schema":
                targets.append({"kind": "schema", "entity": "schema"})
            elif o["op"] == "release":
                d = o["definition"]
                p = view.props(d, record=False)
                targets.append({"kind": "release", "entity": d, "program": p.get("program"), "view": o["view"],
                                "ancestors": sorted(self.ancestors_in(view, d, o["view"]) | {d}),
                                "labels": p.get("labels") or []})
            elif o["op"] in ("create", "set"):
                t = seen.get(o["id"])
                if t is None:
                    t = seen[o["id"]] = self._target_ctx(view, o["id"])
                    targets.append(t)
                if owners:                     # facet ownership (docs/12 §6): who owns each written fact
                    group = S.group_of(doc, t["type"], o["prop"]) if o["op"] == "set" else ""
                    if group in owners:
                        t.setdefault("owned", {})[group] = owners[group]["owner"]
                    else:
                        t["unowned"] = True
                if (o["op"] == "set" and o["id"] not in view.created and o["id"] not in prior_seen
                        and (o["prop"] in ("program", "labels", "plant")
                             or S.prop_spec(doc, t["type"], o["prop"]).get("type") == "ref")):
                    # Authority-relevant edit: the change needs authority over the prior state as well,
                    # so nobody can move or relabel data out of a scope they do not govern.
                    prior_seen.add(o["id"])
                    prior_view = prior_view or View(self, view.csn)
                    prior = self._target_ctx(prior_view, o["id"])
                    if any(prior[k] != t[k] for k in ("program", "root", "view", "ancestors")) or \
                            set(prior["labels"]) != set(t["labels"]):
                        prior["prior_state"] = True
                        targets.append(prior)
        return targets

    def _target_ctx(self, view, eid):
        meta = view.meta(eid)
        p = view.props(eid, record=False)
        t = {"kind": "entity", "entity": eid, "type": meta["type"], "labels": list(p.get("labels") or [])}
        anchor, vname = eid, "engineering"
        if meta["type"] == "Usage":
            anchor, vname = p["parent"], p["view"]
            child = p["child"]
            if not child.startswith("rel:") and view.meta(child):
                t["labels"] += view.props(child, record=False).get("labels") or []
        elif meta["type"] == "Allocation":
            mu = view.props(p["mbom_usage"], record=False)
            anchor, vname = mu["parent"], mu["view"]
        elif meta["type"] in ("Relationship",):
            anchor = p["from"]
        elif meta["type"] == "Characteristic":
            anchor = p["definition"]
        elif meta["type"] == "ExternalLink":
            anchor = p["entity"]
        elif meta["type"] == "Representation":
            anchor = p["of"]
        elif meta["type"] == "ReviewComment":
            anchor = view.props(p["target"], record=False)["of"]
        elif meta["type"] == "Lineage":
            anchor = p["old"]
        elif meta["type"] == "ManufacturingKit":
            vname = "manufacturing@" + (p.get("plant") or "plant:?").split(":", 1)[1]
        elif meta["type"] in ("ChangeLine", "ChangeEvidence"):
            anchor = p["change"]               # program and labels of the change, plus those of the line's item
            line = eid if meta["type"] == "ChangeLine" else p.get("line")
            if line and view.meta(line):
                item = view.props(line, record=False).get("item")
                if item and view.meta(item):
                    t["labels"] += view.props(item, record=False).get("labels") or []
            if meta["type"] == "ChangeEvidence" and p.get("view"):
                vname = p["view"]              # plant evidence is written by that plant's roles
        ap = view.props(anchor, record=False) if anchor != eid else p
        if anchor != eid and (view.meta(anchor) or {}).get("type") == "ManufacturingKit":
            vname = "manufacturing@" + (ap.get("plant") or "plant:?").split(":", 1)[1]
        t["labels"] += ap.get("labels") or []
        t["program"] = ap.get("program")
        t["view"] = vname
        t["root"] = anchor
        t["ancestors"] = sorted(self.ancestors_in(view, anchor, vname) | {anchor})
        return t

    def _authorize(self, d, cs, ops, view, for_commit):
        chain = cs["chain"]
        intents = sorted({i["intent"] for i in cs["intents"]})
        targets = self._targets(view, ops)
        if chain == ["svc:bootstrap"]:
            ok = self.meta_get("bootstrap_open") == "1"
            decision = {"allowed": ok, "reasons": ["bootstrap seed" if ok else "bootstrap closed"]}
            cap_chain, epochs = [], {}
        else:
            keys = [f"principal:{p}" for p in chain]
            for p in chain:
                if d.kind(p) == "agent":
                    keys.append(f"agentcfg:{d.attr(p, 'config')}")
            for k in keys:
                if self.is_revoked(k):
                    return {"allowed": False, "reasons": [f"revoked: {k}"]}, None
            epochs = self.epochs(keys)
            cap_chain = self.caps.verify(cs["capability"]) if cs.get("capability") else []
            decision = P.authorize_write(d, chain, intents, targets, cap_chain, self.now(), for_commit)
        payload = {"decision": "allow" if decision["allowed"] else "deny", "reasons": decision["reasons"],
                   "policy": P.POLICY_VERSION, "chain": chain, "change": cs.get("change"),
                   "intents": intents, "targets": targets,
                   "capability_chain": cap_chain, "directory": d.to_json(), "epochs": epochs,
                   "snapshot_csn": view.csn, "for_commit": for_commit, "now": self.now(),
                   "ruleset": V.ruleset_hash()}
        return decision, payload

    def replay_receipt(self, receipt_id):
        """Re-evaluate a recorded decision from its receipt (INV-20). Returns (recorded, replayed)."""
        row = self.db.execute("SELECT payload FROM receipts WHERE id=?", (receipt_id,)).fetchone()
        payload = json.loads(row[0])
        if payload["chain"] == ["svc:bootstrap"]:
            return payload["decision"], payload["decision"]
        d = Directory(payload["directory"])
        dec = P.authorize_write(d, payload["chain"], payload["intents"], payload["targets"],
                                payload["capability_chain"], payload["now"], payload["for_commit"])
        return payload["decision"], ("allow" if dec["allowed"] else "deny")

    def _obligations(self, view, ops, cs, targets):
        if cs["chain"] == ["svc:bootstrap"]:
            return [], "T0"
        quals, external = [], []
        released_consumer = False

        def add(q):
            if q not in quals:
                quals.append(q)
        doc = view.schema()
        for t in targets:
            if t["kind"] == "entity" and t["entity"] in view.created and \
                    doc["types"].get(t.get("type"), {}).get("annotation"):
                continue          # creating an annotation (comment, markup) is coordination-free; editing is not
            if t["kind"] == "schema":
                add(["admin", "platform"])
                continue
            if t.get("type") in CH.CHANGE_TYPES:
                continue          # the stage model computes these approvals (below)
            for group, owner in sorted((t.get("owned") or {}).items()):
                add([owner, t["program"]])
            if t.get("owned") and not t.get("unowned"):
                continue          # only owned facets changed: their owners approve; not an engineering change
            plant = P.plant_of_view(t.get("view"))
            if t["kind"] == "release":
                if plant:
                    add(["manufacturing_authority", plant])
                    external.append({"kind": "external_confirmation", "system": "ERP",
                                     "condition": f"material masters exist for {t['entity']} at {plant}"})
                else:
                    add(["design_authority", t["program"]])
                released_consumer = True
                continue
            if plant:
                add(["manufacturing_authority", plant])
                continue
            if t["root"] in view.created:
                add(["member", t["program"]])
            elif view.latest_release(t["root"], "engineering") is not None:
                add(["design_authority", t["program"]])
                released_consumer = True
            else:
                add(["member", t["program"]])
        change_obligations, transition = CH.obligations(view, ops)
        if view.taint and not quals and not change_obligations:
            add(["member", targets[0].get("program")] if targets else ["admin", "platform"])
        obligations = [{"kind": "approval", "qualification": q, "independent_of_chain": True} for q in quals] + external
        obligations += [o for o in change_obligations if o not in obligations]
        released_consumer = released_consumer or transition       # a disposition authorizes released changes
        if not obligations:
            tier = "T0"
        elif released_consumer and view.taint:
            tier = "T3"
        elif released_consumer or external:
            tier = "T2"
        else:
            tier = "T1"
        return obligations, tier

    def _reactions(self, view, ops):
        """Work requested by declared reactions on this change's post-state (docs/12 §4)."""
        reactions = view.schema().get("rules", {}).get("reactions")
        if not reactions:
            return []
        created = {o["id"] for o in ops if o["op"] == "create"}
        written = {}
        for o in ops:
            if o["op"] == "set":
                written.setdefault(o["id"], set()).add(o["prop"])
        released = {(o["definition"], o["view"]) for o in ops if o["op"] == "release"}
        out = []
        for r in reactions:
            if r["on"] == "release":
                subjects = sorted(d for d, v in released if v == r.get("view", "engineering"))
            elif r["on"] == "create":
                subjects = sorted(created)
            else:
                subjects = sorted(e for e, props in written.items() if props & set(r.get("props") or []))
            for eid in subjects:
                if (view.meta(eid) or {}).get("type") != r["type"]:
                    continue
                p = view.props(eid, record=False)
                if all(p.get(k) == v for k, v in (r.get("when") or {}).items()):
                    out.append({"reaction": r["id"], "version": r["version"], "subject": eid,
                                "part_number": p.get("part_number"), "team": r["team"], "task": r["task"],
                                "facets": r.get("facets") or []})
        return out

    def keyset(self, view, ops, cs):
        """Scheduling keys for ordered admission (05 §6.2): write set plus declared invariant read scope.

        Two change sets with disjoint key sets cannot conflict through any declared invariant, so the
        admission scheduler may run them concurrently; SSI catches anything undeclared.
        """
        keys = set()
        for o in ops:
            if o["op"] in ("create", "set"):
                keys.add(o["id"])
                meta = view.meta(o["id"])
                if meta and meta["type"] == "Usage":
                    p = view.props(o["id"], record=False)
                    keys.add("parent:" + p["parent"])                 # effectivity / acyclic per parent
                    if not p["child"].startswith("rel:"):
                        keys.add("struct:" + p["child"])              # acyclic reads child descendants
                elif meta and meta["type"] == "Allocation":
                    keys.add(view.props(o["id"], record=False)["mbom_usage"])
            elif o["op"] == "release":
                keys.add("release:" + o["definition"])
            elif o["op"] == "pn":
                keys.add("pn:" + o["pn"])
            elif o["op"] == "schema":
                keys.add("*")                                           # exclusive
        if cs.get("cap_root"):
            keys.add("cap:" + cs["cap_root"])                           # budget aggregation per capability
        return sorted(keys)

    def _read_digest(self, reads, csn):
        v = View(self, csn)
        out = []
        for r in sorted(reads):
            eid, facet, group = r.partition("#")
            props = v.db_props(eid)
            if facet:
                type_ = (v.meta(eid) or {}).get("type")
                props = {p: x for p, x in props.items() if S.group_of(v.schema(), type_, p) == group}
            out.append((r, props))
        return h(out)

    def _impact(self, view, ops):
        affected = set()
        for o in ops:
            if o["op"] in ("create", "set"):
                m = view.meta(o["id"])
                if m and m["type"] == "Usage":
                    affected |= self.ancestors_in(view, view.props(o["id"], record=False)["parent"], "engineering")
                    affected.add(view.props(o["id"], record=False)["parent"])
                elif m and m["type"] in S.DEFINITION_TYPES:
                    affected |= self.ancestors_in(view, o["id"], "engineering")
        return sorted(view.props(a, record=False).get("part_number") or a for a in affected)

    # ================================================================ dry-run, review, approval
    def render(self, cs, ops, findings, obligations):
        lines = [f"Change set {cs['id']} - purpose: {cs['purpose']}", f"Actor chain: {' -> '.join(cs['chain'])}"]
        for i, it in enumerate(cs["intents"]):
            lines.append(f"  {i + 1}. {it['intent']} {canon({k: v for k, v in it['params'].items() if k != 'citations'})}")
        lines.append(f"Diff: {len(ops)} ops")
        for f in findings:
            lines.append(f"  FINDING {f['rule']}: {f['message']}")
        for o in obligations:
            lines.append(f"  OBLIGATION {o['kind']} {o.get('qualification') or o.get('system')}")
        return "\n".join(lines)

    def dry_run(self, cs_id, principal):
        cs = self._load_cs(cs_id)
        if cs["principal"] != principal:
            raise Denied("only the change-set owner may dry-run it")
        if cs["state"] in READ_ONLY_STATES:
            raise InvalidRequest(f"change set is {cs['state']}")
        try:
            view, ops = self._exec(cs, cs["base_csn"])
        except PreconditionFailed as e:
            raise Rejected(f"intent precondition failed: {e.message}", **e.details)
        d = self.directory()
        decision, _ = self._authorize(d, cs, ops, view, for_commit=False)
        findings = V.run(self, view, ops, any(d.kind(p) == "agent" for p in cs["chain"]),
                         cs["chain"] == ["svc:bootstrap"], cs)
        targets = self._targets(view, ops)
        obligations, tier = self._obligations(view, ops, cs, targets)
        cs.update({"diff_hash": h(ops), "plan_hash": h(cs["intents"]),
                   "read_set_digest": self._read_digest(view.reads, cs["base_csn"]),
                   "obligations": obligations, "risk_tier": tier, "tainted": bool(view.taint),
                   "keyset": self.keyset(view, ops, cs)})
        rendering = self.render(cs, ops, findings, obligations)
        impact = self._impact(view, ops)
        files = [{"representation": e, **{key: view.props(e, record=False).get(key)
                                          for key in ("name", "role", "content_hash")}}
                 for e in sorted(view.reads) if "#" not in e and (view.meta(e) or {}).get("type") == "Representation"]
        reactions = self._reactions(view, ops)     # the work this change will request (docs/12 §4)
        evidence = {"diff_hash": cs["diff_hash"], "findings": findings, "obligations": obligations,
                    "risk_tier": tier, "impact": impact, "authorization": decision, "ruleset": V.ruleset_hash(),
                    "files": files,           # the exact file content reviewers see (docs/11 §3)
                    "reactions": reactions}
        cs["rendering_hash"] = h(rendering)
        cs["evidence_hash"] = h(evidence)
        cs["state"] = "Proposed" if (not V.errors(findings) and decision["allowed"]) else "Draft"
        self._save_cs(cs)
        return {"change_set": cs_id, "state": cs["state"], "diff": ops, "findings": findings,
                "obligations": obligations, "risk_tier": tier, "impact": impact, "authorization": decision,
                "rendering": rendering, "files": files, "reactions": reactions, "plan_hash": cs["plan_hash"], "diff_hash": cs["diff_hash"],
                "evidence_hash": cs["evidence_hash"], "read_set_digest": cs["read_set_digest"]}

    def submit(self, cs_id, principal):
        cs = self._load_cs(cs_id)
        if cs["principal"] != principal:
            raise Denied("only the change-set owner may submit it")
        if cs["state"] != "Proposed":
            raise InvalidRequest("submit requires a clean dry-run (state Proposed)")
        cs["state"] = "UnderReview"
        self._save_cs(cs)
        return {"change_set": cs_id, "state": "UnderReview", "obligations": cs["obligations"]}

    MEANINGS = ("approval", "dissent")      # a dissent is recorded with the change set and never counts

    def approve(self, cs_id, approver, meaning="approval", reauthenticated=True, expect=None):
        """Sign a change set. `expect` holds the hashes of the version the signer reviewed (e.g. {"diff_hash": ...,
        "rendering_hash": ...}); if the change set changed since, the signature is refused rather than bound to a
        version the signer never saw. A signer must be enabled and able to read everything the change set touches."""
        d = self.directory()
        if d.kind(approver) != "human":
            raise Denied("only humans may approve or sign (agents never approve)")
        if not reauthenticated:
            raise Denied("signing requires re-authentication")
        if self.is_revoked(f"principal:{approver}"):
            raise Denied(f"{approver} is disabled")
        if meaning not in self.MEANINGS:
            raise InvalidRequest(f"meaning must be one of {list(self.MEANINGS)}")
        cs = self._load_cs(cs_id)
        if cs["state"] not in ("UnderReview", "Approved"):
            raise InvalidRequest("change set is not under review")
        if approver in cs["chain"]:
            raise Denied("separation of duties: approver is in the actor chain")
        for key, value in (expect or {}).items():
            if key not in ("diff_hash", "rendering_hash", "plan_hash", "evidence_hash") or cs.get(key) != value:
                raise Stale("the change set changed since you reviewed it: review it again before signing")
        try:
            view, ops = self._exec(cs, cs["base_csn"])
        except PreconditionFailed:
            raise Stale("the change set no longer applies to the record it was drafted on")
        touched = {o["id"] for o in ops if o["op"] in ("create", "set")} | {o["definition"] for o in ops if o["op"] == "release"}
        if not all(self._visible(d, [approver], view, e) for e in touched):
            raise NotFound("not found")                 # a signer must be able to read what they sign
        quals = [o["qualification"] for o in cs["obligations"]
                 if o["kind"] == "approval" and approver not in o.get("excluding", ())]
        if not any(P.approval_qualified(d, approver, q) for q in quals):
            raise Denied("approver holds none of the required qualifications (or authored the change)")
        bound = {k: cs[k] for k in ("plan_hash", "diff_hash", "read_set_digest", "rendering_hash", "evidence_hash")}
        for prior in self._approvals(cs_id):          # one signature per signer per version: no sign-and-dissent
            if prior["approver"] == approver and prior["bound"]["diff_hash"] == bound["diff_hash"] \
                    and prior["bound"]["read_set_digest"] == bound["read_set_digest"]:
                raise InvalidRequest(f"you already {'dissented on' if prior['meaning'] == 'dissent' else 'signed'} "
                                     f"this version")
        self.db.execute("INSERT INTO approvals(change_set, approver, meaning, bound, at) VALUES (?,?,?,?,?)",
                          (cs_id, approver, meaning, canon(bound), self.now()))
        satisfied = self._unmet_approvals(d, cs, self._approvals(cs_id), bound) == []
        cs["state"] = "Approved" if satisfied else "UnderReview"
        self._save_cs(cs)
        return {"change_set": cs_id, "state": cs["state"], "bound": bound}

    def _approvals(self, cs_id):
        rows = self.db.execute("SELECT approver, meaning, bound FROM approvals WHERE change_set=?", (cs_id,)).fetchall()
        return [{"approver": r[0], "meaning": r[1], "bound": json.loads(r[2])} for r in rows]

    def _unmet_approvals(self, d, cs, approvals, current):
        """An obligation needs `quorum` distinct qualified approvers whose signatures still bind, outside the actor
        chain and outside its `excluding` list (a change's author, docs/15). A 'dissent' is recorded, never counted."""
        unmet = []
        valid = [a for a in approvals if a["bound"]["diff_hash"] == current["diff_hash"]
                 and a["bound"]["read_set_digest"] == current["read_set_digest"]
                 and a["approver"] not in cs["chain"] and a["meaning"] != "dissent"
                 and not self.is_revoked(f"principal:{a['approver']}")]      # a disabled signer no longer counts
        for o in cs["obligations"]:
            if o["kind"] == "approval" and len({a["approver"] for a in valid if a["approver"] not in o.get(
                    "excluding", ()) and P.approval_qualified(d, a["approver"], o["qualification"])}) < o.get("quorum", 1):
                unmet.append(o)
        return unmet

    def confirm_external(self, cs_id, system, principal=None):
        if principal is not None and self._load_cs(cs_id)["principal"] != principal:
            raise Denied("only the change-set owner asks for an external confirmation")
        adapter = self.external.get(system)
        if adapter is None:
            raise InvalidRequest(f"no adapter for {system}")
        try:
            data = adapter.check_ready(cs_id)
        except ConnectionError as e:
            raise Rejected(f"{system} unavailable: {e}")
        self.db.execute("INSERT INTO external_confirmations(change_set, system, data) VALUES (?,?,?)",
                          (cs_id, system, canon(data)))
        return data

    def abandon(self, cs_id, principal):
        cs = self._load_cs(cs_id)
        d = self.directory()
        sponsor = d.kind(cs["principal"]) == "agent" and d.attr(cs["principal"], "sponsor") == principal
        if cs["principal"] != principal and not sponsor:
            raise Denied("only the owner (or an agent's sponsor) may abandon")
        if cs["state"] in READ_ONLY_STATES:
            raise InvalidRequest(f"change set is {cs['state']}")
        cs["state"] = "Abandoned"
        self._save_cs(cs)

    # ================================================================ commit (the only authoritative step)
    def _write_write(self, ops, base, head, created):
        conflicts = []
        for (eid, prop) in sorted({(o["id"], o["prop"]) for o in ops if o["op"] == "set"}):
            if eid in created:
                continue
            row = self.db.execute(
                "SELECT change_set, from_csn FROM assertions WHERE entity_id=? AND prop=? AND from_csn>? AND from_csn<=?",
                (eid, prop, base, head)).fetchone()
            if row:
                conflicts.append({"type": "write_write", "entity": eid, "prop": prop, "theirs": row[0], "csn": row[1]})
        return conflicts

    def commit(self, cs_id, principal, idempotency_key=None):
        rh = h("commit", cs_id, principal)
        prior = self._idem_get(idempotency_key, rh)
        if prior:
            return prior
        for attempt in range(self.MAX_COMMIT_ATTEMPTS):
            try:
                return self._commit_attempt(cs_id, principal, idempotency_key, rh)
            except self.db.Retryable:
                self.db.rollback()
                self.stats["serialization_retries"] += 1
                backoff(attempt)
        return {"status": "RetryableAbort", "message": f"serialization retries exhausted ({self.MAX_COMMIT_ATTEMPTS})"}

    def _commit_attempt(self, cs_id, principal, idempotency_key, rh):
        self.db.begin_write(self)
        try:
            outcome = self._commit_tx(cs_id, principal)
            self._idem_put(idempotency_key, rh, outcome)
            self.db.commit()
            return outcome
        except SoRError as e:
            self.db.rollback()
            outcome = e.to_dict()
            try:
                cs = self._load_cs(cs_id)
                if e.code in ("Conflicted", "Stale") and cs["state"] not in READ_ONLY_STATES:
                    cs["state"] = e.code          # owner must replan / re-approve
                    self._save_cs(cs)
                # Rejected / Denied leave the state unchanged: fix the cause and retry.
            except NotFound:
                pass
            return outcome
        except self.db.Retryable:
            raise
        except Exception:
            self.db.rollback()
            raise

    def _commit_tx(self, cs_id, principal):
        cs = self._load_cs(cs_id)
        if cs["principal"] != principal:
            raise Denied("only the change-set owner may commit it")
        bootstrap = cs["chain"] == ["svc:bootstrap"]
        if cs["state"] not in ("Proposed", "UnderReview", "Approved") and not bootstrap:
            raise InvalidRequest(f"commit requires a dry-run first (state {cs['state']})")
        head = self.db.snapshot_head(self)
        try:
            view, ops = self._exec(cs, head)
        except PreconditionFailed as e:
            if head > cs["base_csn"]:
                raise Conflicted(f"replay on csn {head} failed: {e.message}", **e.details)
            raise Rejected(f"intent precondition failed: {e.message}", **e.details)
        if head > cs["base_csn"]:
            ww = self._write_write(ops, cs["base_csn"], head, set(view.created))
            if ww:
                raise Conflicted("write-write conflict with commits since base", conflicts=ww)
        current = {"diff_hash": h(ops), "read_set_digest": self._read_digest(view.reads, head)}
        approvals = self._approvals(cs_id)
        d = self.directory()
        if approvals and not any(a["bound"]["diff_hash"] == current["diff_hash"]
                                 and a["bound"]["read_set_digest"] == current["read_set_digest"] for a in approvals):
            raise Stale("approvals no longer bind: diff or approval read-set changed",
                        approved=approvals[-1]["bound"], current=current)
        decision, receipt = self._authorize(d, cs, ops, view, for_commit=True)
        if not decision["allowed"]:
            raise Denied("; ".join(decision["reasons"]))
        if cs.get("cap_root"):
            root = self.caps.verify(cs["capability"])[0]
            new_entities = {o["id"] for o in ops if o["op"] in ("create", "set")}
            used = {r[0] for r in self.db.execute("SELECT entity_id FROM cap_usage WHERE root=?", (root["id"],))}
            if len(used | new_entities) > root["max_objects"]:
                raise Denied(f"capability budget exceeded ({len(used | new_entities)} > {root['max_objects']})")
        has_agent = any(d.kind(p) == "agent" for p in cs["chain"])
        findings = V.errors(V.run(self, view, ops, has_agent, bootstrap, cs))
        if findings:
            raise Rejected("validation failed", findings=findings)
        targets = self._targets(view, ops)
        cs["obligations"], tier = self._obligations(view, ops, cs, targets)
        unmet = [] if bootstrap else self._unmet_approvals(d, cs, approvals, current)
        for o in cs["obligations"]:
            if o["kind"] == "external_confirmation":
                rows = self.db.execute("SELECT data FROM external_confirmations WHERE change_set=? AND system=?",
                                         (cs_id, o["system"])).fetchall()
                if not any(json.loads(r[0]).get("ok") and json.loads(r[0])["valid_until"] > self.now() for r in rows):
                    unmet.append(o)
        if view.taint and not approvals and not bootstrap:
            unmet.append({"kind": "approval", "reason": "tainted session requires an approved plan"})
        if unmet:
            raise Rejected("obligations unsatisfied", unmet=unmet)
        # ------------------------------------------------------------- write
        csn, prev_hash = self.db.sequence(self)       # the only globally serial step (05 §6)
        at = self.now()
        self._write_ops(ops, cs, csn, has_agent)
        releases = self._write_releases(ops, csn)
        seals = CH.write_seals(self, View(self, csn), ops, at, cs_id)       # sealed change records (docs/15 §3.8)
        receipt_id = "rcpt:" + h(receipt)[:16]
        self.db.execute("INSERT INTO receipts(id, change_set, payload) VALUES (?,?,?)",
                          (receipt_id, cs_id, canon(receipt)))
        prev_hash = prev_hash or h("genesis")
        ops_hash, receipts_hash = h(ops), CH.anchor(receipt_id, seals)
        commit_hash = h(prev_hash, csn, cs_id, ops_hash, receipts_hash)
        self.db.execute("INSERT INTO commits(csn, change_set, ops, ops_hash, receipts_hash, prev_hash, hash, at) "
                          "VALUES (?,?,?,?,?,?,?,?)",
                          (csn, cs_id, canon(ops), ops_hash, receipts_hash, prev_hash, commit_hash, at))
        self.db.execute("INSERT INTO outbox(csn, event, payload) VALUES (?,?,?)",
                          (csn, "ChangeCommitted", canon({"csn": csn, "change_set": cs_id, "commit_hash": commit_hash})))
        for rel in releases:
            self.db.execute("INSERT INTO outbox(csn, event, payload) VALUES (?,?,?)",
                              (csn, "ReleasePublished", canon(rel)))
        for work in self._reactions(view, ops):
            self.db.execute("INSERT INTO outbox(csn, event, payload) VALUES (?,?,?)",
                              (csn, "WorkRequested", canon(dict(work, csn=csn, change_set=cs_id,
                                                                change=cs.get("change")))))
        if cs.get("cap_root"):
            for eid in {o["id"] for o in ops if o["op"] in ("create", "set")}:
                self.db.execute("INSERT INTO cap_usage(root, entity_id) VALUES (?,?) ON CONFLICT DO NOTHING", (cs["cap_root"], eid))
        cs.update({"state": "Committed", "committed_csn": csn, "risk_tier": tier})
        self._save_cs(cs)
        return {"status": "Committed", "change_set": cs_id, "csn": csn, "commit_hash": commit_hash,
                "receipt": receipt_id, "releases": [r["tag"] for r in releases], "risk_tier": tier}

    def _write_ops(self, ops, cs, csn, has_agent):
        doc = self.schema_at(csn - 1)
        schema_changed = False
        for o in ops:
            if o["op"] == "schema":
                doc, _ = S.apply_ops(doc, o["ops"])
                doc["version"] = self.schema_at(csn - 1)["version"] + 1
                schema_changed = True
        if schema_changed:
            self.db.execute("INSERT INTO schema_versions(version, doc, csn) VALUES (?,?,?)",
                              (doc["version"], canon(doc), csn))
        schema_ver = doc["version"]
        final, cited = {}, {}
        for o in ops:
            if o["op"] == "create":
                self.db.execute("INSERT INTO entities(id, domain, type, created_csn, schema_ver) VALUES (?,?,?,?,?)",
                                  (o["id"], o["domain"], o["type"], csn, schema_ver))
            elif o["op"] == "set":
                final[(o["id"], o["prop"])] = o["value"]
                cited[(o["id"], o["prop"])] = o.get("cited")
            elif o["op"] == "pn":
                try:
                    self.db.execute("INSERT INTO part_numbers(domain, pn, entity_id, csn) VALUES (?,?,?,?)",
                                      (o["domain"], o["pn"], o["id"], csn))
                except self.db.IntegrityError:
                    raise Rejected("part number not available", rule="unique.part_number")
        integrity = "agent-authored" if has_agent else "human-authored"
        for (eid, prop), value in sorted(final.items()):
            self.db.execute("UPDATE assertions SET to_csn=? WHERE entity_id=? AND prop=? AND to_csn IS NULL",
                              (csn, eid, prop))
            self.db.execute("INSERT INTO assertions(entity_id, prop, value, cited, integrity, schema_ver, change_set, "
                              "from_csn, to_csn) VALUES (?,?,?,?,?,?,?,?,NULL)",
                              (eid, prop, json.dumps(value), cited[(eid, prop)], integrity, schema_ver, cs["id"], csn))

    # ================================================================ releases
    MANIFEST_FORMAT = 3       # 3: usages carry date effectivity; 2: nodes carry representation hashes; 1: before

    def _build_manifest(self, view, definition, view_name, accountable_to, findings, fmt=MANIFEST_FORMAT):
        nodes, usages = {}, []

        def visit(dfn):
            nodes[dfn] = {"props": {k: v for k, v in view.props(dfn, record=False).items() if v is not None},
                          "type": view.meta(dfn)["type"]}
            if fmt >= 2:
                nodes[dfn]["representations"] = EN.representations_of(view, dfn)   # file hashes in the closure
            for u in view.usages_of_parent(dfn, view_name):
                p = view.props(u, record=False)
                child, pin = p["child"], None
                if child.startswith("rel:"):
                    pin = child[4:]
                elif view_name.startswith("manufacturing@") and (view.meta(child) or {}).get("type") == "ManufacturingKit":
                    visit(child)
                else:
                    rel = view.latest_release(child, "engineering")
                    if rel is None:
                        pn = view.props(child, record=False).get("part_number", child)
                        findings.append(("release.closure", u, f"child {pn} is not released"))
                    else:
                        pin = rel["tag"]
                entry = {"usage": u, "parent": dfn, "child": child, "pin": pin, "qty": p["qty"],
                         "slot": p.get("slot"), "eff_from": p.get("eff_from"), "eff_to": p.get("eff_to"),
                         "station": p.get("station")}
                if fmt >= 3:
                    entry.update(eff_date_from=p.get("eff_date_from"), eff_date_to=p.get("eff_date_to"))
                usages.append(entry)
        visit(definition)
        self._cad_closure(view, nodes, usages, findings)
        if view_name.startswith("manufacturing@"):
            if not accountable_to:
                findings.append(("accountability.required", definition, "MBOM release must name accountable_to EBOM release"))
            else:
                allocated = set()
                for u in usages:
                    for a in view.entities_with("mbom_usage", u["usage"], "Allocation"):
                        ap = view.props(a, record=False)
                        if ap["ebom_release"] == accountable_to:
                            allocated.add(ap["ebom_usage"])
                for f in self.flatten_release(accountable_to):
                    if not any(x in allocated for x in f["path"]):
                        findings.append(("accountability.incomplete", f["usage"],
                                         f"EBOM usage {f['usage']} ({f['pin']}) has no allocation in this MBOM"))
        leaves = [h("node", n, nodes[n]) for n in nodes] + [h("usage", u) for u in usages]
        manifest = {"definition": definition, "view": view_name, "nodes": nodes, "usages": usages,
                    "accountable_to": accountable_to}
        if fmt >= 2:
            manifest["format"] = fmt
        return manifest, merkle_root(leaves)

    def _cad_closure(self, view, nodes, usages, findings):
        """A released model must reference exactly the component files the release pins (docs/18 §5.4): an assembly
        model built against component file X may not be released over a child release whose model is Y. A component
        pinned more than once (rev A for early units, rev B later) is checked against every pin. A reference outside
        the structure is reported without naming it: the releaser may not be able to see that item."""
        pinned = {}
        for u in usages:
            if u["pin"]:
                rel = view.release(u["pin"])
                if rel:
                    pinned.setdefault(rel["definition"], []).append(
                        (u["pin"], rel["manifest"]["nodes"].get(rel["definition"], {})))
        for dfn, node in nodes.items():
            for rep in node.get("representations") or []:
                for ref in rep.get("references") or []:
                    target = view.props(ref["representation"], record=False)
                    owner, name = target.get("of"), target.get("name") or ref["representation"]
                    if owner in pinned:
                        holders = [(f"release {pin}", n) for pin, n in pinned[owner]]
                    elif owner in nodes:
                        holders = [("the record", nodes[owner])]
                    else:
                        findings.append(("cad.closure", rep["id"], f"{rep.get('name')} references a file of an item "
                                                                   f"that is not in this structure"))
                        continue
                    for where, holder in holders:
                        if "representations" not in holder:
                            findings.append(("cad.closure", rep["id"],
                                             f"{rep.get('name')} references {name}, but {where} predates file pinning: "
                                             f"release that component again"))
                            continue
                        actual = next((r["content_hash"] for r in holder["representations"]
                                       if r["id"] == ref["representation"]), None)
                        if actual != ref["content_hash"]:
                            findings.append(("cad.closure", rep["id"],
                                             f"{rep.get('name')} references {name} at {ref['content_hash'][:12]}, but "
                                             f"{where} holds {str(actual)[:12]}: update the model's references"))

    def release_findings(self, view, op):
        """Findings for one release op. With a view from View.with_pending(), the release is then recorded as pending
        there, so later releases in the same change set pin it as commit will."""
        findings = []
        manifest, root = self._build_manifest(view, op["definition"], op["view"], op.get("accountable_to"), findings)
        n = self.db.execute("SELECT COUNT(*) FROM releases WHERE definition=? AND view=? AND csn<=?",
                            (op["definition"], op["view"], view.csn)).fetchone()[0]
        n += sum(1 for r in view.pending.values() if r["definition"] == op["definition"] and r["view"] == op["view"])
        label = chr(ord("A") + n)
        pn = manifest["nodes"][op["definition"]]["props"].get("part_number", op["definition"])
        tag = f"{pn}:{op['view']}:{label}"
        view.pending[tag] = {"tag": tag, "definition": op["definition"], "view": op["view"], "label": label,
                             "csn": view.csn, "manifest": manifest, "merkle_root": root}
        return findings

    def _write_releases(self, ops, csn):
        out = []
        view = View(self, csn)
        for o in ops:
            if o["op"] != "release":
                continue
            findings = []
            manifest, root = self._build_manifest(view, o["definition"], o["view"], o.get("accountable_to"), findings)
            if findings:
                raise Rejected("release validation failed", findings=findings)
            n = self.db.execute("SELECT COUNT(*) FROM releases WHERE definition=? AND view=?",
                                  (o["definition"], o["view"])).fetchone()[0]
            label = chr(ord("A") + n)
            pn = manifest["nodes"][o["definition"]]["props"].get("part_number", o["definition"])
            tag = f"{pn}:{o['view']}:{label}"
            self.db.execute("INSERT INTO releases(tag, definition, view, label, csn, manifest, merkle_root) "
                              "VALUES (?,?,?,?,?,?,?)", (tag, o["definition"], o["view"], label, csn,
                                                        canon(manifest), root))
            out.append({"tag": tag, "definition": o["definition"], "view": o["view"], "merkle_root": root,
                        "label": label})
        return out

    # ================================================================ principal-facing reads (complete mediation)
    def _visible(self, d, chain, view, eid):
        meta = view.meta(eid)
        if meta is None:
            return False
        props = view.props(eid, record=False)
        if meta["type"] == "Usage":
            parent_ok = self._visible(d, chain, view, props["parent"])
            child = props["child"]
            if child.startswith("rel:"):
                rel = view.release(child[4:])
                child_ok = rel is not None and self._visible(d, chain, view, rel["definition"])
            else:
                child_ok = self._visible(d, chain, view, child)
            return parent_ok and child_ok
        if P.read_tier(d, chain, dict(props, labels=view.labels_now(eid))) != "content":
            return False
        for prop in ANCHORS.get(meta["type"], ()):
            ref = props.get(prop)
            if isinstance(ref, str) and ref.startswith("e:") and view.meta(ref) and not self._visible(d, chain, view, ref):
                return False
        return True

    def _resolve_ref(self, view, ref):
        if ref.startswith("e:"):
            return ref
        eid = view.find_by_pn(ref)
        if eid is None:
            raise NotFound("not found")
        return eid

    def get_entity(self, principal, ref, csn=None, as_of=None):
        csn = self._as_of(csn, as_of)
        d, chain, view = self.directory(), self.read_chain(principal), self.view(csn)
        eid = self._resolve_ref(view, ref)
        if not self._visible(d, chain, view, eid):
            raise NotFound("not found")
        props = view.props(eid, record=False)
        for p in P.redacted_props(d, chain):
            if p in props:
                props[p] = "[redacted]"
        return {"id": eid, "type": view.meta(eid)["type"], "props": props, "csn": view.csn}

    def resolve(self, principal, ref, view_name="engineering", selection="WORKING", unit=None, csn=None,
                date=None, as_of=None):
        """Resolve a structure under a configuration context: selection, unit and/or date effectivity, and the
        record as of a commit or a date (three time axes, 03 Q7: record time, effectivity, world validity)."""
        csn = self._as_of(csn, as_of)
        if date is not None and not S.is_date(date):
            raise InvalidRequest("date must be YYYY-MM-DD")
        d, chain, view = self.directory(), self.read_chain(principal), self.view(csn)
        root = self._resolve_ref(view, ref)
        if not self._visible(d, chain, view, root):
            raise NotFound("not found")
        trace = []
        redact = P.redacted_props(d, chain)

        def node_props(props, dfn):
            labels = sorted(set(props.get("labels") or []) | set(view.labels_now(dfn)))   # labels as of now
            out = {k: ("[redacted]" if k in redact else v) for k, v in props.items()
                   if k in ("part_number", "name", "material", "mass", "cost", "thickness_mm", "plant")}
            if labels:
                out["labels"] = labels
            return out

        def from_release(tag, depth=0):
            rel = view.release(tag)
            m = rel["manifest"]
            props = m["nodes"][rel["definition"]]["props"]
            labels = sorted(set(props.get("labels") or []) | set(view.labels_now(rel["definition"])))
            if P.read_tier(d, chain, dict(props, labels=labels)) != "content":
                return None
            return manifest_node(m, rel["definition"], tag, depth)

        def manifest_node(m, dfn, tag, depth):
            node = {"id": dfn, "pinned": tag, "type": m["nodes"][dfn].get("type"),
                    **node_props(m["nodes"][dfn]["props"], dfn), "children": []}
            if dfn == m["definition"]:                    # the release's own item carries its label
                node["revision"] = tag.rsplit(":", 1)[-1]
            for u in m["usages"]:
                if u["parent"] != dfn or not _eff(u):
                    continue
                if u["pin"]:
                    child = from_release(u["pin"], depth + 1)
                else:
                    child = manifest_node(m, u["child"], tag, depth + 1)
                if child is None:
                    continue
                trace.append({"usage": u["usage"], "selected": u["pin"] or u["child"], "by": f"pinned in {tag}"})
                node["children"].append({"qty": u["qty"], "station": u.get("station"), **_effectivity(u), **child})
            return node

        def _effectivity(u):
            """The line's effectivity, when it has one, so a reader sees why two lines share a slot."""
            eff = {key: u.get(key) for key in ("eff_from", "eff_to", "eff_date_from", "eff_date_to") if u.get(key) is not None}
            return {"effectivity": eff} if eff else {}

        def _eff(u):
            if unit is not None and not ((u.get("eff_from") is None or u["eff_from"] <= unit) and
                                         (u.get("eff_to") is None or unit <= u["eff_to"])):
                return False
            if date is not None and not ((u.get("eff_date_from") is None or u["eff_date_from"] <= date) and
                                         (u.get("eff_date_to") is None or date <= u["eff_date_to"])):
                return False
            return True

        def working(dfn, depth=0):
            props = view.props(dfn, record=False)
            node = {"id": dfn, "type": (view.meta(dfn) or {}).get("type"), **node_props(props, dfn), "children": []}
            latest = view.latest_release(dfn, view_name) or view.latest_release(dfn, "engineering")
            if latest:                                    # the working item's last released label (work may follow)
                node["revision"] = latest["label"]
            for u in view.usages_of_parent(dfn, view_name):
                up = view.props(u, record=False)
                if not _eff(up) or not self._visible(d, chain, view, u):
                    continue
                child = up["child"]
                if child.startswith("rel:"):
                    sub = from_release(child[4:], depth + 1)
                    by = "release reference"
                else:
                    sub = working(child, depth + 1)
                    by = "WORKING"
                if sub is None:
                    continue
                trace.append({"usage": u, "selected": child, "by": by})
                node["children"].append({"qty": up["qty"], "station": up.get("station"), **_effectivity(up), **sub})
            return node

        def order(n):
            if n is None:
                return None
            n["children"].sort(key=lambda c: (str(c.get("part_number")), str(c.get("station"))))
            for c in n["children"]:
                order(c)
            return n

        if selection == "RELEASED":
            rel = view.latest_release(root, view_name)
            if rel is None:
                raise NotFound(f"no release of {ref} in view {view_name}")
            tree = from_release(rel["tag"])
        elif selection == "WORKING":
            tree = working(root)
        else:
            raise InvalidRequest("selection must be WORKING or RELEASED")
        trace.sort(key=lambda t: str(t["selected"]))
        return {"root": root, "view": view_name, "selection": selection, "unit": unit, "date": date,
                "as_of": as_of, "csn": view.csn, "tree": order(tree), "trace": trace}

    def search(self, principal, text):
        d, chain, view = self.directory(), self.read_chain(principal), self.view()
        rows = self.db.execute(
            "SELECT DISTINCT entity_id FROM assertions WHERE prop IN ('name','part_number') AND to_csn IS NULL "
            "AND lower(value) LIKE ?", (f"%{text.lower()}%",)).fetchall()
        out = []
        for (eid,) in rows:
            if self._visible(d, chain, view, eid):
                p = view.props(eid, record=False)
                out.append({"id": eid, "part_number": p.get("part_number"), "name": p.get("name")})
        return {"results": sorted(out, key=lambda r: r["part_number"] or ""), "count": len(out), "csn": view.csn}

    def where_used(self, principal, ref):
        d, chain, view = self.directory(), self.read_chain(principal), self.view()
        eid = self._resolve_ref(view, ref)
        if not self._visible(d, chain, view, eid):
            raise NotFound("not found")
        refs = {eid} | {"rel:" + r[0] for r in self.db.execute("SELECT tag FROM releases WHERE definition=?", (eid,))}
        parents = set()
        for r in refs:
            for u in view.usages_with_child(r):
                p = view.props(u, record=False)
                if self._visible(d, chain, view, p["parent"]):
                    parents.add((p["parent"], p["view"]))
        return {"entity": eid, "used_in": [{"id": p, "view": v, "part_number": view.props(p, record=False).get("part_number")}
                                           for p, v in sorted(parents)]}

    def summarize(self, principal, ref, recipient):
        """Deterministic derived artifact with label propagation and recipient check (INV-17)."""
        res = self.resolve(principal, ref)
        labels, lines = set(), []

        def walk(n, depth):
            labels.update(n.get("labels") or [])
            lines.append("  " * depth + f"{n.get('part_number')} {n.get('name')}")
            for c in n["children"]:
                walk(c, depth + 1)
        walk(res["tree"], 0)
        d = self.directory()
        if not P.recipient_may_receive(d, recipient, labels):
            raise Denied(f"recipient {recipient} not eligible for labels {sorted(labels)}")
        return {"labels": sorted(labels), "text": "\n".join(lines), "derived_from_csn": res["csn"]}

    def evaluate(self, principal, capability, intent, target_ref):
        """Discovery (03 Q15): ALLOWED / CONDITIONAL / DENIED for an intent on a visible target."""
        d = self.directory()
        view = self.view()
        try:
            eid = self._resolve_ref(view, target_ref)
            if not self._visible(d, self.read_chain(principal), view, eid):
                raise NotFound("not found")
            chain, hops = self._chain(d, principal, capability)
        except (NotFound, Denied) as e:
            return {"intent": intent, "target": target_ref, "result": "DENIED", "reason": e.message}
        t = self._target_ctx(view, eid)
        dec = P.authorize_write(d, chain, [intent], [t], hops, self.now(), for_commit=False)
        if not dec["allowed"]:
            return {"intent": intent, "target": target_ref, "result": "DENIED", "reason": dec["reasons"][0]}
        fake = {"chain": chain}
        obligations, tier = self._obligations(view, [], fake, [t])
        cc = view.schema().get("change_control")
        requires_change = bool(cc) and CH._controlled(self, view, cc, t)     # change.authorized (docs/15 §3.3)
        if obligations or requires_change:
            out = {"intent": intent, "target": target_ref, "result": "CONDITIONAL", "obligations": obligations,
                   "risk_tier": tier}
            if requires_change:
                out["requires_change"] = True       # only under a change in implementation whose lines cover it
            return out
        return {"intent": intent, "target": target_ref, "result": "ALLOWED"}

    # ================================================================ history, provenance, verification
    def history(self, ref):
        view = self.view()
        eid = self._resolve_ref(view, ref)
        rows = self.db.execute(
            "SELECT a.from_csn, a.prop, a.value, a.cited, a.integrity, a.change_set FROM assertions a "
            "WHERE a.entity_id=? ORDER BY a.from_csn, a.prop", (eid,)).fetchall()
        out = []
        for csn, prop, value, cited, integrity, cs_id in rows:
            cs = self._load_cs(cs_id)
            out.append({"csn": csn, "prop": prop, "value": json.loads(value), "cited": cited, "integrity": integrity,
                        "change_set": cs_id, "purpose": cs["purpose"], "chain": cs["chain"],
                        "approvers": [a["approver"] for a in self._approvals(cs_id)]})
        return out

    def blame(self, ref, prop):
        return [r for r in self.history(ref) if r["prop"] == prop][-1]

    def anchor_pending(self):
        """Append unanchored commit hashes to the transparency log (hash-chained heads)."""
        rows = self.db.execute("SELECT csn, hash FROM commits WHERE csn NOT IN (SELECT csn FROM tlog) ORDER BY csn").fetchall()
        for csn, ch in rows:
            prev = self.db.execute("SELECT head FROM tlog ORDER BY seq DESC LIMIT 1").fetchone()
            head = h(prev[0] if prev else "tlog-genesis", ch)
            self.db.execute("INSERT INTO tlog(csn, commit_hash, head) VALUES (?,?,?)", (csn, ch, head))
        return len(rows)

    def is_anchored(self, csn):
        return self.db.execute("SELECT 1 FROM tlog WHERE csn=?", (csn,)).fetchone() is not None

    def verify_history(self):
        """Independent verification: hash chain, content vs recorded ops, release Merkle roots, tlog."""
        problems = []
        prev = h("genesis")
        for csn, cs_id, ops_json, ops_hash, receipts_hash, prev_hash, chash in self.db.execute(
                "SELECT csn, change_set, ops, ops_hash, receipts_hash, prev_hash, hash FROM commits ORDER BY csn").fetchall():
            ops = json.loads(ops_json)
            if prev_hash != prev or h(ops) != ops_hash or h(prev_hash, csn, cs_id, ops_hash, receipts_hash) != chash:
                problems.append({"csn": csn, "problem": "commit hash chain broken"})
            final = {}
            for o in ops:
                if o["op"] == "set":
                    final[(o["id"], o["prop"])] = o["value"]
            stored = {(e, p): json.loads(v) for e, p, v in self.db.execute(
                "SELECT entity_id, prop, value FROM assertions WHERE from_csn=?", (csn,)).fetchall()}
            if stored != final:
                problems.append({"csn": csn, "problem": "stored assertions differ from committed ops"})
            prev = chash
        for tag, definition, view_name, csn, manifest_json, root in self.db.execute(
                "SELECT tag, definition, view, csn, manifest, merkle_root FROM releases").fetchall():
            findings = []
            stored = json.loads(manifest_json)
            manifest, recomputed = self._build_manifest(View(self, csn), definition, view_name,
                                                        stored.get("accountable_to"), findings,
                                                        fmt=stored.get("format", 1))
            if recomputed != root or h(manifest) != h(json.loads(manifest_json)):
                problems.append({"release": tag, "problem": "release content differs from its Merkle root"})
        problems += CH.verify_records(self)
        for digest in EN.verify_blobs(self):
            problems.append({"blob": digest, "problem": "file content differs from its hash"})
        for digest in EN.missing_blobs(self):
            problems.append({"blob": digest, "problem": "referenced file content is missing"})
        if not EN.verify_disclosures(self):
            problems.append({"problem": "disclosure ledger chain broken"})
        prev = "tlog-genesis"
        for csn, ch, head in self.db.execute("SELECT csn, commit_hash, head FROM tlog ORDER BY seq").fetchall():
            if h(prev, ch) != head:
                problems.append({"tlog_csn": csn, "problem": "transparency log chain broken"})
            prev = head
        return {"ok": not problems, "problems": problems, "commits": self.head()}

    def validate_all_schema_versions(self):
        """INV-19: every entity's current state validates under the schema version it was written with."""
        bad = []
        view = self.view()
        for eid, type_ in self.db.execute("SELECT id, type FROM entities").fetchall():
            ver = self.db.execute("SELECT MAX(schema_ver) FROM assertions WHERE entity_id=? AND to_csn IS NULL",
                                    (eid,)).fetchone()[0]
            if ver is None:
                continue
            doc = json.loads(self.db.execute("SELECT doc FROM schema_versions WHERE version=?", (ver,)).fetchone()[0])
            props = {k: v for k, v in view.props(eid, record=False).items() if v is not None}
            if S.validate_props(doc, type_, props):
                bad.append(eid)
        return bad
